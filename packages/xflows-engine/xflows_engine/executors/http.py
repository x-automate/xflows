"""Generic HTTP calls for ApiCaller and HttpRequest (XP-4, XP-16).

Nothing here knows about any particular API: method, URL, query, headers,
body, response handling, timeout and retries are all node configuration, so a
weather forecast, a risk-score service and an OAuth token endpoint are the
same node with different params.
"""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

from ..base import BaseNodeExecutor
from ..context import SECRET_KEY_PATTERN, NodeExecutionContext
from ..errors import HttpStatusError
from ..result import NodeExecutionResult
from ..templating import TemplateScope, render_json, render_text, to_text

_BODY_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
_CONFIG_REF_RE = re.compile(r"\{config\.([A-Za-z0-9_\-]+)")
_FORM_TYPE = "application/x-www-form-urlencoded"
_REDACTED = "***"


def _json_object_param(raw: Any, name: str, node_id: str) -> dict[str, Any]:
    if raw in (None, ""):
        return {}
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError as error:
            raise ValueError(f"node {node_id!r}: {name} must be a JSON object ({error.msg})") from error
    if not isinstance(raw, dict):
        raise ValueError(f"node {node_id!r}: {name} must be a JSON object")
    return raw


def _references_secret(template: Any) -> bool:
    return any(SECRET_KEY_PATTERN.search(key) for key in _CONFIG_REF_RE.findall(str(template)))


def _render_query(raw: Any, node_id: str, scope: TemplateScope) -> list[tuple[str, str, bool]]:
    """``[(key, value, is_secret)]``; a list value repeats the key."""
    pairs: list[tuple[str, str, bool]] = []
    for key, template in _json_object_param(raw, "query", node_id).items():
        items = template if isinstance(template, list) else [template]
        for item in items:
            if item is None:
                continue
            value = render_text(item, scope) if isinstance(item, str) else to_text(item)
            pairs.append((str(key), value, _references_secret(item)))
    return pairs


def _with_query(url: str, pairs: list[tuple[str, str]]) -> str:
    if not pairs:
        return url
    parts = urlsplit(url)
    merged = parse_qsl(parts.query, keep_blank_values=True) + pairs
    return urlunsplit(parts._replace(query=urlencode(merged, quote_via=quote, safe=",:@/")))


def _content_type(headers: dict[str, str]) -> str:
    return next((value for name, value in headers.items() if name.lower() == "content-type"), "")


def _render_body(template: Any, scope: TemplateScope, content_type: str) -> tuple[str, str]:
    """Return ``(body, default content type)``.

    A template starting with ``{`` or ``[`` is a JSON template (values escaped);
    sent as a form when the Content-Type header says so; otherwise text.
    """
    if isinstance(template, (dict, list)):
        template = json.dumps(template, ensure_ascii=False)
    text = str(template)
    if text.lstrip()[:1] not in ("{", "["):
        return render_text(text, scope), "text/plain; charset=utf-8"
    rendered = render_json(text, scope)
    if content_type.lower().startswith(_FORM_TYPE):
        try:
            fields = json.loads(rendered)
        except json.JSONDecodeError as error:
            raise ValueError(f"form body is not valid JSON ({error.msg})") from error
        if not isinstance(fields, dict):
            raise ValueError("a form body must be a JSON object of fields")
        return urlencode({key: to_text(value) for key, value in fields.items()}), _FORM_TYPE
    return rendered, "application/json"


def _parse_maybe_json(text: str, headers: dict[str, Any]) -> Any:
    content_type = next((str(value) for name, value in headers.items() if name.lower() == "content-type"), "")
    if "json" in content_type.lower() or text.lstrip()[:1] in ("{", "["):
        try:
            return json.loads(text)
        except (TypeError, ValueError):
            return text
    return text


def _timeout(node: dict[str, Any]) -> float | None:
    try:
        seconds = float(node["timeoutS"])
    except (KeyError, TypeError, ValueError):
        return None
    return seconds if seconds > 0 else None


async def perform_http_call(
    node: dict[str, Any],
    input_payload: dict[str, Any],
    context: NodeExecutionContext,
    *,
    component: str,
) -> NodeExecutionResult:
    params = node.get("params", {}) or {}
    node_id = str(node.get("id", ""))
    method = str(params.get("method", "GET")).upper()
    response_type = str(params.get("responseType", "text") or "text").lower()
    scope = TemplateScope.from_context(input_payload, context)
    secret_scope = TemplateScope.from_context(input_payload, context, allow_secrets=True)

    # The URL template never takes secrets: it is reported in metadata and errors.
    base_url = render_text(str(params.get("url", "")), scope).strip()
    if not base_url:
        raise ValueError(f"{component} requires a URL")
    query = _render_query(params.get("query"), node_id, secret_scope)
    url = _with_query(base_url, [(key, value) for key, value, _ in query])
    shown_url = _with_query(base_url, [(key, _REDACTED if secret else value) for key, value, secret in query])

    headers = {
        str(name): render_text(str(value), secret_scope)
        for name, value in _json_object_param(params.get("headers"), "headers", node_id).items()
    }

    body: str | None = None
    default_type = ""
    body_template = params.get("body")
    if body_template not in (None, ""):
        if method not in _BODY_METHODS:
            raise ValueError(f"{component} node {node_id!r}: a body is not sent with {method}; use POST or PUT")
        body, default_type = _render_body(body_template, secret_scope, _content_type(headers))
    elif str(params.get("body_uses_input", "false")).lower() == "true" and method in _BODY_METHODS:
        value = input_payload.get("value", "")
        body = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        default_type = "text/plain; charset=utf-8" if isinstance(value, str) else "application/json"
    if body is not None and not _content_type(headers):
        headers["Content-Type"] = default_type

    # Optional seam arguments are passed only when used, so (method, url)
    # http_request callables keep working.
    options: dict[str, Any] = {}
    if headers:
        options["headers"] = headers
    if body is not None:
        options["body"] = body
    timeout = _timeout(node)
    if timeout is not None:
        options["timeout"] = timeout
    if response_type == "full":
        options["full"] = True

    try:
        response = await context.http_request(method, url, **options)
    except Exception as error:
        status = getattr(getattr(error, "response", None), "status_code", None)
        if isinstance(status, int):
            reason = getattr(getattr(error, "response", None), "reason_phrase", "") or ""
            raise HttpStatusError(
                status, f"HTTP {status} {reason}".rstrip() + f" from {method} {shown_url}"
            ) from error
        raise

    metadata: dict[str, Any] = {"status": "ok", "method": method, "url": shown_url}
    if headers:
        metadata["headerNames"] = sorted(headers)

    if response_type == "full":
        if not isinstance(response, dict):
            raise RuntimeError(f"{component}: the http_request seam does not support responseType 'full'")
        status = int(response.get("status", 0))
        response_headers = dict(response.get("headers") or {})
        metadata["httpStatus"] = status
        value: Any = {
            "status": status,
            "ok": 200 <= status < 300,
            "headers": response_headers,
            "body": _parse_maybe_json(str(response.get("text", "")), response_headers),
        }
        return NodeExecutionResult(value=value, metadata=metadata)

    value = response
    if response_type == "json":
        try:
            value = json.loads(response)
        except (TypeError, ValueError) as error:
            raise ValueError(
                f"{component} node {node_id!r}: response is not JSON ({error}); "
                f"starts with {str(response)[:80]!r}"
            ) from error
    return NodeExecutionResult(value=value, metadata=metadata)


class HttpRequestExecutor(BaseNodeExecutor):
    component_ids = ("HttpRequest",)

    async def execute(
        self,
        node: dict[str, Any],
        input_payload: dict[str, Any],
        context: NodeExecutionContext,
    ) -> NodeExecutionResult:
        return await perform_http_call(node, input_payload, context, component="HttpRequest")
