"""Whether a node failure is worth retrying (XP-15).

Retries are for failures that can go away: a dropped connection, a timeout,
a rate limit, a server error. A missing URL, a schema violation or a 404 will
fail the same way every time, so retrying only delays the error branch.
"""

from __future__ import annotations

RETRYABLE_HTTP_STATUSES = frozenset({408, 425, 429})


class NodeError(Exception):
    """An executor failure that states whether a retry can help."""

    def __init__(self, message: str, *, retryable: bool) -> None:
        super().__init__(message)
        self.retryable = retryable


class HttpStatusError(NodeError):
    """A non-2xx HTTP response. Retryable for 408/425/429 and 5xx only."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message, retryable=status in RETRYABLE_HTTP_STATUSES or status >= 500)
        self.status = status


def is_retryable(error: BaseException) -> bool:
    """True unless the failure is known to be deterministic.

    An explicit ``retryable`` attribute wins. Otherwise configuration and data
    errors — the ``ValueError`` family (missing params, template and schema
    errors, invalid JSON), ``TypeError`` and ``LookupError`` — are not retried;
    anything unclassified (network errors, timeouts, runtime failures) is.
    """
    flag = getattr(error, "retryable", None)
    if isinstance(flag, bool):
        return flag
    return not isinstance(error, (ValueError, TypeError, LookupError))


def mark_failed_node(error: BaseException, node_id: str, component_id: str) -> None:
    """Record which node raised ``error`` so the run-level message can name it."""
    try:
        error.xflows_node_id = node_id  # type: ignore[attr-defined]
        error.xflows_component_id = component_id  # type: ignore[attr-defined]
    except (AttributeError, TypeError):
        pass


def run_failure_message(error: BaseException) -> str:
    """``Node <id> (<component>) failed: <reason>`` when the failing node is known."""
    message = str(error) or type(error).__name__
    node_id = getattr(error, "xflows_node_id", None)
    if node_id:
        return f"Node {node_id} ({getattr(error, 'xflows_component_id', '') or 'node'}) failed: {message}"
    return message
