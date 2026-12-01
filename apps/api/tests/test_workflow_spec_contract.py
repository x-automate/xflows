"""XP-9: the published workflow schema matches what the editor and the API use."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator

from app.models import WorkflowCreateRequest, WorkflowEdge, WorkflowNode

SPEC = Path(__file__).resolve().parents[3] / "packages" / "workflow-spec"
SCHEMA = json.loads((SPEC / "workflow.schema.json").read_text(encoding="utf-8"))
VALIDATOR = Draft202012Validator(SCHEMA)

# The shape the editor's STARTER flow and canvas produce: short edge ids, a
# provider nested in a container without a position, error and config edges,
# node policy fields and a when-predicate.
EDITOR_GRAPH = {
    "id": "wf_editor_shape",
    "name": "Editor shape",
    "nodes": [
        {"id": "n_in0001", "componentId": "Input", "x": 60, "y": 180, "params": {}},
        {"id": "n_llm001", "componentId": "LLM", "x": 420, "y": 160, "params": {}, "timeoutS": 30,
         "retry": {"attempts": 3, "backoffMs": 200}, "onError": "continue"},
        {"id": "n_prv001", "componentId": "OpenAIChat", "parent": "n_llm001",
         "params": {"model": "gpt-4o-mini", "temperature": 0.7}},
        {"id": "n_trc001", "componentId": "LangfuseTracer", "x": 420, "y": 40, "params": {}},
        {"id": "n_log001", "componentId": "ErrorLog", "x": 640, "y": 300, "params": {}},
        {"id": "n_out001", "componentId": "Output", "x": 680, "y": 180, "params": {}},
    ],
    "edges": [
        {"id": "e1", "source": "n_in0001", "target": "n_llm001", "kind": "data"},
        {"id": "e2", "source": "n_llm001", "target": "n_out001", "kind": "data", "when": "value != ''"},
        {"id": "e3", "source": "n_llm001", "target": "n_log001", "kind": "error"},
        {"id": "e4", "source": "n_trc001", "target": "n_llm001", "kind": "config", "slot": "tracer"},
    ],
}


def errors(document: dict) -> list[str]:
    return sorted(error.message for error in VALIDATOR.iter_errors(document))


class WorkflowSpecContractTests(unittest.TestCase):
    # TC-XP9-01
    def test_schema_fields_match_api_models(self) -> None:
        node_properties = set(SCHEMA["$defs"]["node"]["properties"])
        edge_properties = set(SCHEMA["$defs"]["edge"]["properties"])
        self.assertEqual(node_properties, set(WorkflowNode.model_fields))
        self.assertEqual(edge_properties, set(WorkflowEdge.model_fields))
        workflow_properties = set(SCHEMA["properties"]) - {"$schema", "version", "status", "createdAt", "updatedAt"}
        self.assertEqual(workflow_properties, set(WorkflowCreateRequest.model_fields))

    # TC-XP9-02
    def test_examples_validate(self) -> None:
        examples = sorted((SPEC / "examples").rglob("*.json"))
        self.assertGreaterEqual(len(examples), 3)
        for path in examples:
            with self.subTest(example=path.name):
                document = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(errors(document), [])
                WorkflowCreateRequest.model_validate(document)

    # TC-XP9-03
    def test_editor_shaped_graph_validates(self) -> None:
        self.assertEqual(errors(EDITOR_GRAPH), [])
        WorkflowCreateRequest.model_validate(EDITOR_GRAPH)

    # TC-XP9-04
    def test_schema_still_rejects_unknown_fields(self) -> None:
        unknown_node_field = json.loads(json.dumps(EDITOR_GRAPH))
        unknown_node_field["nodes"][0]["colour"] = "red"
        self.assertIn("Additional properties are not allowed ('colour' was unexpected)", errors(unknown_node_field))
        bad_id = json.loads(json.dumps(EDITOR_GRAPH))
        bad_id["id"] = "no spaces allowed"
        self.assertTrue(any("does not match" in message for message in errors(bad_id)))
        bad_kind = json.loads(json.dumps(EDITOR_GRAPH))
        bad_kind["edges"][0]["kind"] = "wire"
        self.assertTrue(any("is not one of" in message for message in errors(bad_kind)))
        no_nodes = {"id": "wf_x", "name": "x", "nodes": [], "edges": []}
        self.assertTrue(any("should be non-empty" in message for message in errors(no_nodes)))


if __name__ == "__main__":
    unittest.main()
