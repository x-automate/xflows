"""XP-15: which node failures are worth retrying (TC-XP15-01)."""

from __future__ import annotations

import json
import unittest

from xflows_engine.errors import HttpStatusError, NodeError, is_retryable, mark_failed_node, run_failure_message
from xflows_engine.templating import TemplateError


class RetryClassificationTests(unittest.TestCase):
    def test_config_and_data_errors_are_not_retried(self) -> None:
        for error in (
            ValueError("ApiCaller requires a URL"),
            TemplateError("{input|shout}: unknown filter"),
            json.JSONDecodeError("Expecting value", "x", 0),
            KeyError("collection"),
            TypeError("bad type"),
        ):
            with self.subTest(error=type(error).__name__):
                self.assertFalse(is_retryable(error))

    def test_transient_failures_are_retried(self) -> None:
        for error in (RuntimeError("LLM routing failed"), ConnectionError("refused"), TimeoutError("timed out"), OSError()):
            with self.subTest(error=type(error).__name__):
                self.assertTrue(is_retryable(error))

    def test_http_statuses(self) -> None:
        for status, retryable in ((400, False), (401, False), (403, False), (404, False), (422, False),
                                  (408, True), (425, True), (429, True), (500, True), (502, True), (503, True)):
            with self.subTest(status=status):
                self.assertEqual(is_retryable(HttpStatusError(status, f"HTTP {status}")), retryable)

    def test_explicit_flag_wins(self) -> None:
        self.assertTrue(is_retryable(NodeError("upstream busy", retryable=True)))
        self.assertFalse(is_retryable(NodeError("quota exhausted", retryable=False)))

    def test_run_failure_message_names_the_node(self) -> None:
        error = ValueError("ApiCaller requires a URL")
        self.assertEqual(run_failure_message(error), "ApiCaller requires a URL")
        mark_failed_node(error, "api_forecast", "ApiCaller")
        self.assertEqual(run_failure_message(error), "Node api_forecast (ApiCaller) failed: ApiCaller requires a URL")


if __name__ == "__main__":
    unittest.main()
