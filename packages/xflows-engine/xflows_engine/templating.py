"""Template variables for node params (XP-2).

A placeholder is ``{root.path|filter:arg|filter}``:

- ``{input}`` / ``{input.a.0.b}`` — this node's input value. Paths walk dict
  keys and list indexes (``-1`` is the last item) and parse JSON text on the
  way, so a raw API response can be addressed directly.
- ``{nodes.<id>}`` / ``{nodes.<id>.path}`` — the value of a node wired
  *directly* into this one. On a fan-in each upstream stays addressable.
- ``{error}`` (the message) / ``{error.message|nodeId|componentId}`` — the
  failure delivered on an error edge.
- ``{now}`` — the current time, UTC; ``{now|tz:+04:00}`` converts it (also
  ``UTC``, an IANA name, or an offset in seconds such as ``14400``).
- ``{run.id}`` / ``{run.traceId}``.
- ``{config.<key>}`` — the node's runtime config. Secret-shaped keys resolve
  only where the node allows secrets (API Caller / HTTP headers).

Filters: ``json``, ``round[:n]``, ``add:n``, ``default:value`` (a literal
number, ``true``, ``false`` or ``null`` keeps its type),
``lookup:table``, ``upper``, ``lower``, ``url``, ``base64``, ``tz:zone``. An argument
starting with ``$`` is read as a path: ``{now|tz:$nodes.geo.results.0.timezone}``.

Aggregation filters (VP-5) read a list: ``count``, ``countby:<path>``,
``groupby:<path>``, ``sum[:path]``, ``uniq``. Their argument is a dotted path
**into each item** (``{nodes.sheet.records|countby:status}``), never a ``$``
scope path; counting is exact-match, so ``lookups`` do the folding first.

``{value|country}`` (VP-6) resolves a country name — English or Arabic, an
alias, part of a compound, or a six-letter typo — to
``{iso3, iso2, name, nameAr, method}`` or null, from the bundled table.

Anything that is not a placeholder with one of those roots — ``{name}``, JSON
braces — is left exactly as written, so templates written for the old
``{input}``-only substitution render the same.
"""

from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping
from urllib.parse import quote

from .context import SECRET_KEY_PATTERN, NodeExecutionContext

ROOTS = ("input", "nodes", "error", "now", "run", "config")

PLACEHOLDER_RE = re.compile(
    r"\{(?P<expr>(?:" + "|".join(ROOTS) + r")(?:\.[A-Za-z0-9_\-]+)*(?:\|[a-z_][a-z0-9_]*(?::[^|{}]*)?)*)\}"
)
_OFFSET_RE = re.compile(r"^([+-])(\d{2}):?(\d{2})$")


class TemplateError(ValueError):
    """A placeholder could not be rendered; the message names it."""


class _JsonLiteral(str):
    """Text produced by the ``json`` filter: already a JSON literal."""


@dataclass(slots=True)
class TemplateScope:
    input_payload: Mapping[str, Any]
    run_id: str = ""
    trace_id: str | None = None
    runtime_config: Mapping[str, Any] = field(default_factory=dict)
    lookups: Mapping[str, Any] = field(default_factory=dict)
    allow_secrets: bool = False
    now: datetime | None = None

    @classmethod
    def from_context(
        cls,
        input_payload: Mapping[str, Any],
        context: NodeExecutionContext,
        *,
        lookups: Mapping[str, Any] | None = None,
        allow_secrets: bool = False,
    ) -> "TemplateScope":
        return cls(
            input_payload=input_payload,
            run_id=context.run_id,
            trace_id=context.trace_id,
            runtime_config=context.runtime_config or {},
            lookups=lookups or {},
            allow_secrets=allow_secrets,
        )


def has_placeholders(template: str) -> bool:
    return bool(PLACEHOLDER_RE.search(template))


def render_text(template: str, scope: TemplateScope) -> str:
    """Render placeholders as text: strings as-is, structured values as JSON."""
    return PLACEHOLDER_RE.sub(lambda match: to_text(_evaluate(match.group("expr"), scope)), template)


def render_value(template: str, scope: TemplateScope) -> Any:
    """Render a param, keeping the value's type when it is exactly one placeholder.

    ``{nodes.llm}`` gives the node's object rather than its JSON text, so a param
    that wants structured data does not have to serialise and re-parse it.
    """
    match = PLACEHOLDER_RE.fullmatch(template.strip())
    if match is None:
        return render_text(template, scope)
    value = _evaluate(match.group("expr"), scope)
    return to_text(value) if isinstance(value, (_JsonLiteral, datetime)) else value


def render_json(template: str, scope: TemplateScope) -> str:
    """Render a JSON template so the result stays valid JSON.

    A placeholder inside a JSON string is escaped (quotes and newlines cannot
    break out of it); outside a string it becomes a JSON literal — a number,
    ``null``, a quoted string or an object.
    """
    parts: list[str] = []
    position = 0
    in_string = False
    escaped = False
    for match in PLACEHOLDER_RE.finditer(template):
        literal = template[position:match.start()]
        in_string, escaped = _scan_strings(literal, in_string, escaped)
        parts.append(literal)
        value = _evaluate(match.group("expr"), scope)
        if in_string:
            parts.append(json.dumps(to_text(value), ensure_ascii=False)[1:-1])
        elif isinstance(value, _JsonLiteral):
            parts.append(str(value))
        else:
            parts.append(to_json(value))
        position = match.end()
    parts.append(template[position:])
    return "".join(parts)


def to_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return str(value)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    return json.dumps(value, ensure_ascii=False, default=str)


def to_json(value: Any) -> str:
    if isinstance(value, datetime):
        return json.dumps(value.isoformat())
    return json.dumps(value, ensure_ascii=False, default=str)


def resolve_path(path: str, scope: TemplateScope) -> Any:
    """Resolve ``root.a.b`` against the scope (no filters)."""
    segments = path.split(".")
    root, rest = segments[0], segments[1:]
    payload = scope.input_payload
    if root == "input":
        return _walk(payload.get("value"), rest, path)
    if root == "nodes":
        if not rest:
            raise TemplateError("{nodes} needs a node id, e.g. {nodes.my_node}")
        return _walk(_upstream_value(payload, rest[0]), rest[1:], path)
    if root == "error":
        error = first_error(payload)
        if not rest:
            return error.get("message")
        return _walk(error, rest, path)
    if root == "now":
        if rest:
            raise TemplateError("{now} takes no path; convert it with |tz:<zone>")
        return scope.now or datetime.now(timezone.utc)
    if root == "run":
        return _walk({"id": scope.run_id, "traceId": scope.trace_id}, rest, path)
    if root == "config":
        if not rest:
            raise TemplateError("{config} needs a key, e.g. {config.riskApiBase}")
        key = rest[0]
        if SECRET_KEY_PATTERN.search(key) and not scope.allow_secrets:
            raise TemplateError(
                f"{{config.{key}}} is a secret; secrets can only be used in API Caller / HTTP headers"
            )
        return _walk((scope.runtime_config or {}).get(key), rest[1:], path)
    raise TemplateError(f"unknown placeholder root {root!r}")


def _evaluate(expr: str, scope: TemplateScope) -> Any:
    path, *filters = expr.split("|")
    try:
        value = resolve_path(path, scope)
        for raw in filters:
            name, _, arg = raw.partition(":")
            value = _apply_filter(name, arg, value, scope)
    except TemplateError as error:
        raise TemplateError(f"{{{expr}}}: {error}") from error
    return value


def first_error(payload: Mapping[str, Any]) -> dict[str, Any]:
    """The error envelope delivered to this node, or ``{}``.

    On a fan-in of error edges the envelopes sit in ``items`` (edge order);
    the first one is the failure that started the cascade.
    """
    error = payload.get("error")
    if isinstance(error, dict):
        return error
    for item in payload.get("items") or []:
        if isinstance(item, dict) and isinstance(item.get("error"), dict):
            return item["error"]
    return {}


def _upstream_value(payload: Mapping[str, Any], node_id: str) -> Any:
    if payload.get("sourceNodeId") == node_id:
        return payload.get("value")
    branches = payload.get("branches")
    sources = payload.get("branchSources")
    if isinstance(branches, dict) and isinstance(sources, dict):
        for edge_key, source in sources.items():
            if source == node_id and isinstance(branches.get(edge_key), dict):
                return branches[edge_key].get("value")
    wired = payload.get("upstreamIds")
    if isinstance(wired, list) and node_id not in wired:
        available = ", ".join(wired) or "none"
        raise TemplateError(f"node {node_id!r} is not wired into this node (wired: {available})")
    # Wired but not delivered (a skipped branch) — or no wiring info at all.
    return None


def _walk(value: Any, segments: list[str], path: str) -> Any:
    for segment in segments:
        if isinstance(value, str):
            value = _parse_json_text(value)
        if isinstance(value, dict):
            value = value.get(segment)
        elif isinstance(value, list):
            try:
                value = value[int(segment)]
            except (ValueError, IndexError):
                return None
        else:
            return None
        if value is None:
            return None
    return value


def _parse_json_text(text: str) -> Any:
    stripped = text.strip()
    # Tolerate markdown code fences around JSON documents (LLM output often
    # arrives as ```json ... ```); their real payload often only starts after
    # the fence.
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if len(lines) >= 2:
            inner = "\n".join(lines[1:])
            if inner.strip().endswith("```"):
                inner = inner.strip()[:-3].strip()
            if inner.strip().startswith("{") or inner.strip().startswith("["):
                stripped = inner.strip()
    if not stripped or stripped[0] not in "[{":
        return None
    try:
        return json.loads(stripped)
    except ValueError:
        return None


def _apply_filter(name: str, arg: str, value: Any, scope: TemplateScope) -> Any:
    if name in ("count", "countby", "groupby", "sum", "uniq") and arg.startswith("$"):
        raise TemplateError(
            f"|{name} does not take a $ argument; its path addresses each item of the list"
        )
    if arg.startswith("$"):
        arg_value: Any = resolve_path(arg[1:], scope)
    else:
        arg_value = arg
    if name == "json":
        return _JsonLiteral(to_json(value))
    if name == "round":
        if value is None or value == "":
            return None
        digits = _int_arg(arg_value, name, default=0)
        rounded = round(_number(value, name), digits)
        return int(rounded) if digits == 0 else rounded
    if name == "add":
        if value is None or value == "":
            return None
        return _number(value, name) + _number(arg_value, name)
    if name == "default":
        if value is not None and value != "":
            return value
        return _scalar(arg_value) if not arg.startswith("$") else arg_value
    if name == "lookup":
        table = scope.lookups.get(str(arg_value)) if isinstance(scope.lookups, Mapping) else None
        if not isinstance(table, Mapping):
            raise TemplateError(f"unknown lookup table {arg_value!r}")
        return table.get(_lookup_key(value))
    if name == "upper":
        return to_text(value).upper()
    if name == "lower":
        return to_text(value).lower()
    if name == "url":
        return quote(to_text(value), safe="")
    if name == "base64":
        return base64.b64encode(to_text(value).encode("utf-8")).decode("ascii")
    if name in ("count", "countby", "groupby", "sum", "uniq"):
        return _aggregate(name, arg, value)
    if name == "tz":
        return _convert_timezone(value, arg_value)
    if name == "country":
        if value in (None, ""):
            return None
        from . import countries as _countries

        found = _countries.resolve_country(value)
        if found is None or not arg.strip():
            return found
        part = arg.strip()
        if part not in {"iso3", "iso2", "name", "nameAr", "method"}:
            raise TemplateError(f"|country has no field {part!r} (iso3, iso2, name, nameAr, method)")
        return found[part]
    raise TemplateError(f"unknown filter {name!r}")


def _aggregate(name: str, arg: str, value: Any) -> Any:
    """Count, sum, group and dedupe a list deterministically (VP-5).

    The argument is a dotted path **into each item** of the list (dict keys and
    list indexes), not a scope path: ``{nodes.sheet.records|countby:status}``.
    A ``$`` argument addresses the scope, which is not what these filters
    read, so it is refused rather than guessed at.
    """
    if arg.startswith("$"):
        raise TemplateError(
            f"|{name} does not take a $ argument; its path addresses each item of the list"
        )
    path = arg.strip()
    if name == "count":
        if isinstance(value, dict):
            return len(value)
        return len(_as_list(value, name))
    items = _as_list(value, name)
    if name == "uniq":
        seen: list[Any] = []
        result: list[Any] = []
        for item in items:
            key = _aggregate_key(item)
            if key not in seen:
                seen.append(key)
                result.append(item)
        return result
    if name in ("countby", "groupby") and not path:
        raise TemplateError(f"|{name} needs a path into each item, e.g. |{name}:status")
    if name == "sum":
        return _sum_items(items, path, name)
    counted: dict[Any, Any] = {}
    order: list[Any] = []
    for index, item in enumerate(items):
        key = _item_value(item, path, name, index) if path else item
        if name == "countby":
            if key not in counted:
                counted[key] = 0
                order.append(key)
            counted[key] += 1
        else:
            if key not in counted:
                counted[key] = []
                order.append(key)
            counted[key].append(item)
    return {key: counted[key] for key in order}


def _sum_items(items: list[Any], path: str, name: str) -> Any:
    total: Any = 0
    for index, item in enumerate(items):
        current = _item_value(item, path, name, index, missing="none") if path else item
        if current is None:
            continue  # a missing value adds nothing (TC-VP5-03)
        total = total + _number(current, name)
    return total


def _aggregate_key(item: Any) -> Any:
    """A dedupe key: scalars by value, structures by their JSON text."""
    if isinstance(item, (dict, list)):
        return json.dumps(item, sort_keys=True, ensure_ascii=False, default=str)
    return item


def _as_list(value: Any, filter_name: str) -> list[Any]:
    if isinstance(value, (list, tuple)):
        return list(value)
    if isinstance(value, str):
        parsed = _parse_json_text(value)
        if isinstance(parsed, list):
            return parsed
    raise TemplateError(f"|{filter_name} needs a list, got {type(value).__name__}")


def _item_value(item: Any, path: str, filter_name: str, index: int, *, missing: str = "raise") -> Any:
    """A value at a dotted path into one list item.

    ``missing="raise"`` (countby/groupby) fails naming the item — a count with
    a hole is a wrong report. ``missing="none"`` (sum) lets the item add
    nothing.
    """
    current = item
    if isinstance(current, str):
        current = _parse_json_text(current)
    for segment in path.split("."):
        if isinstance(current, dict) and segment in current:
            current = current[segment]
        elif (
            isinstance(current, list)
            and re.fullmatch(r"-?\d+", segment)
            and -len(current) <= int(segment) < len(current)
        ):
            current = current[int(segment)]
        else:
            if missing == "none":
                return None
            raise TemplateError(f"|{filter_name} path {path!r} is missing on item {index}")
    if current is None:
        if missing == "none":
            return None
        raise TemplateError(f"|{filter_name} path {path!r} is missing on item {index}")
    return current


def _scalar(text: Any) -> Any:
    """A literal filter argument as JSON would read it: ``0`` → 0, ``true`` → True,
    ``null`` → None; anything else stays text. So ``"day": {input.day|default:0}``
    yields a number in a JSON template, and ``default:Dubai`` stays a string."""
    if not isinstance(text, str):
        return text
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    if re.fullmatch(r"-?\d+\.\d+", text):
        return float(text)
    return {"true": True, "false": False, "null": None}.get(text, text)


def _number(value: Any, filter_name: str) -> float:
    if isinstance(value, bool):
        raise TemplateError(f"|{filter_name} needs a number, got a boolean")
    if isinstance(value, (int, float)):
        return value
    try:
        text = str(value).strip()
        return int(text) if re.fullmatch(r"[+-]?\d+", text) else float(text)
    except (TypeError, ValueError):
        raise TemplateError(f"|{filter_name} needs a number, got {value!r}") from None


def _int_arg(arg: Any, filter_name: str, *, default: int) -> int:
    if arg in ("", None):
        return default
    try:
        return int(arg)
    except (TypeError, ValueError):
        raise TemplateError(f"|{filter_name} argument must be an integer, got {arg!r}") from None


def _lookup_key(value: Any) -> str:
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return to_text(value)


def _convert_timezone(value: Any, zone: Any) -> datetime:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            raise TemplateError(f"|tz needs a date-time, got {value!r}") from None
    if not isinstance(value, datetime):
        raise TemplateError(f"|tz needs a date-time, got {value!r}")
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(_parse_zone(str(zone or "")))


def _parse_zone(zone: str):
    zone = zone.strip()
    if zone.upper() in ("UTC", "Z"):
        return timezone.utc
    if re.fullmatch(r"[+-]?\d+", zone):
        # Seconds east of UTC, e.g. Open-Meteo's utc_offset_seconds.
        return timezone(timedelta(seconds=int(zone)))
    match = _OFFSET_RE.match(zone)
    if match:
        sign = -1 if match.group(1) == "-" else 1
        return timezone(sign * timedelta(hours=int(match.group(2)), minutes=int(match.group(3))))
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo(zone)
    except Exception:  # noqa: BLE001 - ZoneInfoNotFoundError, ValueError, missing tzdata
        raise TemplateError(
            f"|tz: unknown time zone {zone!r} (use UTC, +04:00, seconds like 14400, or an IANA name)"
        ) from None


def _scan_strings(text: str, in_string: bool, escaped: bool) -> tuple[bool, bool]:
    for char in text:
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
    return in_string, escaped
