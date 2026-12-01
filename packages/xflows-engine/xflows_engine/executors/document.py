"""PowerPoint nodes. They resolve params and call a seam; rendering is in ``presentations``.

Three cooperating nodes:

- ``PowerPointTemplate``        - selects a template once (a project file, a URL
  or inline base64) so the two nodes below can share it.
- ``PowerPointTemplateInspect`` - lists the template's fields and tags, and the
  JSON Schema of the data that fills them, so an LLM can write to it.
- ``PowerPointReport``          - generates a deck (``generate``), fills a
  template (``fill_template``), or fills one and adds slides (``hybrid``).
"""

from __future__ import annotations

import json
from typing import Any

from ..base import BaseNodeExecutor
from ..context import NodeExecutionContext
from ..params import coerce_bool, coerce_int
from ..result import NodeExecutionResult
from ..schema_validation import parse_json_output
from ..templating import TemplateScope, render_json, render_text, render_value


def _parsed(raw: Any, scope: TemplateScope) -> Any:
    """A param's value: typed when it is one placeholder, JSON when it parses, else text."""
    value = render_value(raw, scope) if isinstance(raw, str) else raw
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return None
        parsed, error = parse_json_output(stripped)
        return parsed if error is None and isinstance(parsed, (dict, list)) else stripped
    return value


def _json_param(raw: Any, scope: TemplateScope, node_id: str, name: str, kind: type) -> Any:
    """A param that must be a JSON ``kind``; empty gives an empty one."""
    if isinstance(raw, kind):
        return raw
    value = _parsed(raw, scope) if raw not in (None, "") else None
    if value is None:
        return kind()
    if not isinstance(value, kind):
        expected = "object" if kind is dict else "array"
        hint = ""
        if isinstance(value, str) and '\\"' in value:
            hint = " Backslashes before the quotes belong only to a workflow JSON file; type plain quotes in the editor."
        elif isinstance(value, str) and "'" in value:
            hint = " JSON needs double quotes."
        raise ValueError(
            f"PowerPoint node {node_id!r}: {name} must be a JSON {expected}, but it rendered as "
            f"{str(value)[:120]!r}.{hint}"
        )
    return value


def _is_template_value(candidate: Any) -> bool:
    return isinstance(candidate, dict) and isinstance(candidate.get("template"), dict)


def _deliveries(input_payload: dict[str, Any]) -> list[Any]:
    """The value each upstream delivered: the one input, or every branch of a fan-in."""
    branches = input_payload.get("branches")
    if isinstance(branches, dict) and branches:
        return [branch.get("value") if isinstance(branch, dict) else None for branch in branches.values()]
    return [input_payload.get("value")]


def _upstream_template(input_payload: dict[str, Any]) -> dict[str, Any] | None:
    for value in _deliveries(input_payload):
        if _is_template_value(value):
            return value["template"]
    return None


def _resolve_template(
    source: str,
    params: dict[str, Any],
    scope: TemplateScope,
    node_id: str,
    input_payload: dict[str, Any],
    runtime_config: dict[str, Any],
) -> dict[str, Any] | None:
    if source == "upstream":
        template = _upstream_template(input_payload)
        if template is None:
            raise ValueError(
                f"PowerPoint node {node_id!r}: templateSource is upstream but no PowerPoint Template "
                "node is wired into this one. Wire it, or select the file on this node"
            )
        return template
    if source == "project":
        template_id = str(params.get("templateId") or runtime_config.get("reportTemplateId") or "").strip()
        if not template_id:
            raise ValueError(f"PowerPoint node {node_id!r}: no template selected. Choose a .pptx file on this node")
        return {"source": "project", "id": template_id}
    if source == "url":
        url = render_text(str(params.get("templateUrl") or ""), scope).strip()
        if not url:
            raise ValueError(f"PowerPoint node {node_id!r}: templateUrl is required for url templates")
        return {"source": "url", "url": url}
    if source == "base64":
        data = str(params.get("templateBase64") or "").strip()
        if not data:
            raise ValueError(
                f"PowerPoint node {node_id!r}: templateBase64 is empty. Select the file on this node "
                "(templateSource project) or paste its base64"
            )
        return {"source": "base64", "data": data}
    return None


def _source_param(params: dict[str, Any], default: str, allowed: set[str], node_id: str) -> str:
    source = str(params.get("templateSource") or default).strip().lower()
    if source not in allowed:
        raise ValueError(f"PowerPoint node {node_id!r}: templateSource must be one of {sorted(allowed)}")
    return source


def _data_param(params: dict[str, Any], scope: TemplateScope, input_payload: dict[str, Any]) -> Any:
    data = _parsed(params.get("data", "{input}"), scope)
    if data is None or _is_template_value(data):
        # On a fan-in {input} is the first edge's value, which may be the
        # Template node's reference; the data is whichever delivery is not.
        others = [value for value in _deliveries(input_payload) if value not in (None, "") and not _is_template_value(value)]
        return _parsed(others[0], scope) if others else None
    return data


class PowerPointTemplateExecutor(BaseNodeExecutor):
    """Selects a template once so Inspect and Report can share it."""

    component_ids = ("PowerPointTemplate",)

    async def execute(
        self,
        node: dict[str, Any],
        input_payload: dict[str, Any],
        context: NodeExecutionContext,
    ) -> NodeExecutionResult:
        params = node.get("params", {}) or {}
        node_id = str(node.get("id", ""))
        scope = TemplateScope.from_context(input_payload, context)
        source = _source_param(params, "project", {"project", "url", "base64", "upstream"}, node_id)
        template = _resolve_template(source, params, scope, node_id, input_payload, context.runtime_config or {})
        name = render_text(str(params.get("templateName") or params.get("name") or "template"), scope).strip()
        return NodeExecutionResult(
            value={"template": template, "name": name, "source": source},
            metadata={"powerPointTemplate": {"name": name, "source": source}},
        )


class PowerPointReportExecutor(BaseNodeExecutor):
    component_ids = ("PowerPointReport",)

    async def execute(
        self,
        node: dict[str, Any],
        input_payload: dict[str, Any],
        context: NodeExecutionContext,
    ) -> NodeExecutionResult:
        params = node.get("params", {}) or {}
        node_id = str(node.get("id", ""))
        scope = TemplateScope.from_context(input_payload, context)

        mode = str(params.get("mode") or "generate").strip().lower()
        if mode not in {"generate", "fill_template", "hybrid"}:
            raise ValueError(f"PowerPointReport node {node_id!r}: mode must be generate/fill_template/hybrid")
        source = _source_param(params, "none", {"none", "project", "url", "base64", "upstream"}, node_id)
        template = _resolve_template(source, params, scope, node_id, input_payload, context.runtime_config or {})
        if template is None:
            # A wired Template node is used even if this node was left on "none".
            template = _upstream_template(input_payload)
        if template is not None and mode == "generate":
            mode = "hybrid"

        output = str(params.get("output") or "url").strip().lower()
        if output not in {"url", "base64", "metadata"}:
            raise ValueError(f"PowerPointReport node {node_id!r}: output must be url/base64/metadata")
        on_missing = str(params.get("onMissing") or "fail").strip().lower()
        if on_missing not in {"fail", "keep", "blank"}:
            raise ValueError(f"PowerPointReport node {node_id!r}: onMissing must be fail/keep/blank")

        if context.generate_presentation is None:
            raise RuntimeError(
                "PowerPointReport requires a generate_presentation seam on the execution context "
                "(provided by the API and the worker)"
            )

        slides = _parsed(params.get("slides", ""), scope) if params.get("slides") not in (None, "") else None
        images_raw = params.get("images")
        images = _json_param(
            render_json(images_raw, scope) if isinstance(images_raw, str) and images_raw.strip() else images_raw,
            scope, node_id, "images", dict,
        )
        file_name = render_text(str(params.get("fileName") or "report.pptx"), scope).strip() or "report.pptx"

        request = {
            "mode": mode,
            "template": template,
            "title": render_text(str(params.get("title", "Report")), scope).strip() or "Report",
            "subtitle": render_text(str(params.get("subtitle", "")), scope).strip(),
            "data": _data_param(params, scope, input_payload),
            "placeholderMap": _json_param(params.get("placeholderMap"), scope, node_id, "placeholderMap", dict),
            "slides": slides,
            "images": {str(key): value for key, value in images.items() if value},
            "onMissing": on_missing,
            "fileName": file_name,
            "output": output,
            "includeSummarySlide": coerce_bool(params.get("includeSummarySlide"), True),
            "summaryTitle": render_text(str(params.get("summaryTitle") or ""), scope).strip(),
            "theme": str(params.get("theme") or "default").strip().lower(),
        }
        result = await context.generate_presentation(request)
        if not isinstance(result, dict):
            raise ValueError(f"PowerPointReport node {node_id!r}: seam returned a non-dict result")

        metadata = {
            "powerPointReport": {
                "mode": mode,
                "fileName": result.get("fileName", file_name),
                "sizeBytes": result.get("sizeBytes"),
                "slideCount": result.get("slideCount"),
                "templateSource": source,
                "filled": len(result.get("filled") or []),
                "unfilled": result.get("unfilled") or [],
                "unusedKeys": result.get("unusedKeys") or [],
            }
        }
        return NodeExecutionResult(value=result, metadata=metadata)


class PowerPointTemplateInspectExecutor(BaseNodeExecutor):
    """Shows what a template contains so an LLM can write to it."""

    component_ids = ("PowerPointTemplateInspect",)

    async def execute(
        self,
        node: dict[str, Any],
        input_payload: dict[str, Any],
        context: NodeExecutionContext,
    ) -> NodeExecutionResult:
        params = node.get("params", {}) or {}
        node_id = str(node.get("id", ""))
        scope = TemplateScope.from_context(input_payload, context)
        source = _source_param(params, "upstream", {"project", "url", "base64", "upstream"}, node_id)
        template = _resolve_template(source, params, scope, node_id, input_payload, context.runtime_config or {})

        if context.inspect_presentation is None:
            raise RuntimeError("PowerPointTemplateInspect requires an inspect_presentation seam on the execution context")

        fields = str(params.get("fields") or "auto").strip().lower()
        if fields not in {"auto", "tags", "shapes", "all"}:
            raise ValueError(f"PowerPointTemplateInspect node {node_id!r}: fields must be auto/tags/shapes/all")
        result = await context.inspect_presentation(
            {"template": template, "maxSlides": coerce_int(params.get("maxSlides"), 50), "fields": fields}
        )
        if not isinstance(result, dict):
            raise ValueError(f"PowerPointTemplateInspect node {node_id!r}: seam returned a non-dict result")

        metadata = {
            "powerPointTemplateInspect": {
                "slideCount": result.get("slideCount"),
                "fieldMode": result.get("fieldMode"),
                "fieldCount": len(result.get("fields") or []),
                "placeholders": result.get("placeholders"),
                "templateSource": source,
            }
        }
        if str(params.get("output") or "json").strip().lower() == "text":
            return NodeExecutionResult(value=str(result.get("text", json.dumps(result, ensure_ascii=False))), metadata=metadata)
        return NodeExecutionResult(value=result, metadata=metadata)
