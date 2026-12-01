"""Coercing node params, which arrive as typed JSON or as text from the editor."""

from __future__ import annotations

from typing import Any


def coerce_bool(raw: Any, default: bool) -> bool:
    if isinstance(raw, bool):
        return raw
    if raw is None or raw == "":
        return default
    if isinstance(raw, str):
        return raw.strip().lower() in {"true", "1", "yes", "on"}
    return bool(raw)


def coerce_int(raw: Any, default: int) -> int:
    if raw is None or raw == "" or isinstance(raw, bool):
        return default
    try:
        return int(raw)
    except (TypeError, ValueError):
        try:
            return int(float(raw))
        except (TypeError, ValueError):
            return default


def coerce_float(raw: Any, default: float) -> float:
    if raw is None or raw == "" or isinstance(raw, bool):
        return default
    try:
        return float(raw)
    except (TypeError, ValueError):
        return default
