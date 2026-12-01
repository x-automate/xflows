"""XP-14 / XP-15 on the worker: real failure reasons, no retries for deterministic failures."""

from __future__ import annotations

import unittest
from typing import Any
from unittest import mock

from temporalio.exceptions import ActivityError, ApplicationError, RetryState
from temporalio.testing import ActivityEnvironment

from app import activities
from app.workflows import activity_failure_message


def activity_error(cause: BaseException) -> ActivityError:
    error = ActivityError(
        "Activity task failed",
        scheduled_event_id=5,
        started_event_id=6,
        identity="worker-1",
        activity_type="xflows.execute_node",
        activity_id="1",
        retry_state=RetryState.NON_RETRYABLE_FAILURE,
    )
    error.__cause__ = cause
    return error


class FailureMessageTests(unittest.TestCase):
    # TC-XP14-01
    def test_unwraps_activity_error_to_the_cause(self) -> None:
        cause = ApplicationError("HTTP 404 Not Found from GET https://api.open-meteo.com/v1", type="HttpStatusError")
        self.assertEqual(str(activity_error(cause)), "Activity task failed")
        self.assertEqual(
            activity_failure_message(activity_error(cause)),
            "HTTP 404 Not Found from GET https://api.open-meteo.com/v1",
        )
        self.assertEqual(activity_failure_message(RuntimeError("plain")), "plain")


class ActivityRetryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        async def no_event(*args: Any, **kwargs: Any) -> None:
            return None

        patcher = mock.patch.object(activities, "publish_event", no_event)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def run_node(self, node: dict, http=None) -> Any:
        if http is not None:
            patcher = mock.patch.object(activities, "_http_request", http)
            patcher.start()
            self.addCleanup(patcher.stop)
        return await ActivityEnvironment().run(activities.execute_node, node, {"value": ""}, "run_1", "trace_1", {})

    # TC-XP15-02
    async def test_activity_marks_config_errors_non_retryable(self) -> None:
        with self.assertRaises(ApplicationError) as caught:
            await self.run_node({"id": "api", "componentId": "ApiCaller", "params": {}})
        self.assertTrue(caught.exception.non_retryable)
        self.assertEqual(caught.exception.message, "ApiCaller requires a URL")
        self.assertEqual(caught.exception.type, "ValueError")

    async def test_http_404_is_final_but_503_is_retried(self) -> None:
        import httpx

        def failing(status: int):
            async def http(method: str, url: str, **options: Any) -> str:
                request = httpx.Request(method, url)
                response = httpx.Response(status, request=request)
                raise httpx.HTTPStatusError(f"error {status}", request=request, response=response)

            return http

        node = {"id": "api", "componentId": "ApiCaller", "params": {"url": "https://api.open-meteo.com/v1"}}
        with self.assertRaises(ApplicationError) as not_found:
            await self.run_node(node, failing(404))
        self.assertTrue(not_found.exception.non_retryable)
        self.assertEqual(not_found.exception.message, "HTTP 404 Not Found from GET https://api.open-meteo.com/v1")

        from xflows_engine.errors import HttpStatusError

        with self.assertRaises(HttpStatusError) as unavailable:  # plain re-raise: Temporal retries it
            await self.run_node(node, failing(503))
        self.assertEqual(unavailable.exception.status, 503)


if __name__ == "__main__":
    unittest.main()
