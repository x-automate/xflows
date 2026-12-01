"""XP-12: a failed upstream skips the nodes that depend on its data (TC-XP12-01 .. 05)."""

from __future__ import annotations

import unittest

from xflows_engine import NodeGraphRunner


def node(node_id: str, component: str = "Step", **extra) -> dict:
    return {"id": node_id, "componentId": component, "params": {}, **extra}


def edge(edge_id: str, source: str, target: str, kind: str = "data", when: str | None = None) -> dict:
    data = {"id": edge_id, "source": source, "target": target, "kind": kind}
    if when is not None:
        data["when"] = when
    return data


async def run(nodes: list[dict], edges: list[dict], fail: set[str]):
    calls: list[str] = []

    async def execute(current: dict, payload: dict) -> dict:
        calls.append(current["id"])
        if current["id"] in fail:
            raise ValueError(f"{current['id']} failed")
        if payload.get("error"):
            return {"value": f"recovered from {payload['error']['nodeId']}"}
        return {"value": f"{current['id']}({payload.get('value', '')})"}

    outputs, _, statuses = await NodeGraphRunner(nodes=nodes, edges=edges, user_input="in").run(execute)
    return outputs, statuses, calls


class FailurePropagationTests(unittest.IsolatedAsyncioTestCase):
    # TC-XP12-01: the gauge shape — a fan-in must not run on its surviving half.
    async def test_fan_in_with_a_failed_upstream_is_skipped(self) -> None:
        nodes = [node("args", "Input"), node("geo"), node("forecast"), node("log"), node("out", "Output")]
        edges = [
            edge("e1", "args", "geo"),
            edge("e2", "geo", "forecast"),
            edge("e3", "args", "forecast"),
            edge("e4", "forecast", "out"),
            edge("e5", "geo", "log", "error"),
            edge("e6", "log", "out"),
        ]
        outputs, statuses, calls = await run(nodes, edges, fail={"geo"})
        self.assertEqual(statuses["geo"], "failed_routed")
        self.assertEqual(statuses["forecast"], "skipped")
        self.assertNotIn("forecast", calls)
        self.assertEqual(outputs["out"]["value"], "out(recovered from geo)")

    # TC-XP12-02: the skip carries on down the chain.
    async def test_skip_is_transitive(self) -> None:
        nodes = [node("args", "Input"), node("a"), node("b"), node("c"), node("log"), node("out", "Output")]
        edges = [
            edge("e1", "args", "a"),
            edge("e2", "a", "b"),
            edge("e3", "b", "c"),
            edge("e4", "args", "c"),
            edge("e5", "c", "out"),
            edge("e6", "a", "log", "error"),
            edge("e7", "log", "out"),
        ]
        _, statuses, calls = await run(nodes, edges, fail={"a"})
        self.assertEqual((statuses["b"], statuses["c"]), ("skipped", "skipped"))
        self.assertEqual(calls, ["args", "a", "log", "out"])

    # TC-XP12-03: the recovery path still rejoins the Output.
    async def test_error_branch_rejoins(self) -> None:
        nodes = [node("args", "Input"), node("gate"), node("log"), node("shape"), node("out", "Output")]
        edges = [
            edge("e1", "args", "gate"),
            edge("e2", "gate", "out"),
            edge("e3", "gate", "log", "error"),
            edge("e4", "log", "shape"),
            edge("e5", "shape", "out"),
        ]
        outputs, statuses, _ = await run(nodes, edges, fail={"gate"})
        self.assertEqual(statuses["shape"], "succeeded")
        self.assertEqual(outputs["out"]["value"], "out(shape(recovered from gate))")

    # TC-XP12-04: a merge after an untaken branch is not affected.
    async def test_router_merge_still_runs(self) -> None:
        nodes = [node("args", "Input"), node("left"), node("right"), node("merge"), node("out", "Output")]
        edges = [
            edge("e1", "args", "left", when="value == 'never'"),
            edge("e2", "args", "right"),
            edge("e3", "left", "merge"),
            edge("e4", "right", "merge"),
            edge("e5", "merge", "out"),
        ]
        outputs, statuses, _ = await run(nodes, edges, fail=set())
        self.assertEqual(statuses["left"], "skipped")
        self.assertEqual(statuses["merge"], "succeeded")
        self.assertEqual(outputs["out"]["value"], "out(merge(right(args(in))))")

    # TC-XP12-05: onError=continue passes data on and does not poison.
    async def test_on_error_continue_does_not_skip(self) -> None:
        nodes = [node("args", "Input"), node("soft", onError="continue"), node("next"), node("out", "Output")]
        edges = [edge("e1", "args", "soft"), edge("e2", "soft", "next"), edge("e3", "next", "out")]
        outputs, statuses, _ = await run(nodes, edges, fail={"soft"})
        self.assertEqual(statuses["soft"], "failed_continued")
        self.assertEqual(outputs["out"]["value"], "out(next(args(in)))")


if __name__ == "__main__":
    unittest.main()
