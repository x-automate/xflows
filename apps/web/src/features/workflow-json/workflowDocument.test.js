import { describe, expect, it } from "vitest";
import gaugeExample from "@xflows-spec/examples/personas/traffic-gauge-weather.workflow.json" with { type: "json" };
import qaExample from "@xflows-spec/examples/personas/traffic-report-qa.workflow.json" with { type: "json" };
import vipWeatherExample from "@xflows-spec/examples/personas/vip-protection-weather.workflow.json" with { type: "json" };
import kbSearchExample from "@xflows-spec/examples/personas/kb-files-search.workflow.json" with { type: "json" };
import {
  buildWorkflowDocument,
  checkWorkflowText,
  documentToProjectUpdates,
  formatDocument,
  invokeExample,
  positionOf,
} from "./workflowDocument";

const PROJECT = {
  id: "p1",
  name: "Traffic persona",
  description: "Main workflow",
  metadata: { active: true, workflowMetadata: { persona: "traffic" } },
  graph: {
    nodes: [
      { id: "n_in", componentId: "Input", x: 60, y: 180, params: {}, selected: true },
      { id: "n_llm", componentId: "LLM", x: 420, y: 160, params: {}, timeoutS: 30 },
      { id: "n_prov", componentId: "OpenAIChat", parent: "n_llm", params: { model: "gpt-4o-mini" } },
      { id: "n_out", componentId: "Output", x: 680, y: 180, params: {} },
    ],
    edges: [
      { id: "e1", source: "n_in", target: "n_llm", kind: "data" },
      { id: "e2", source: "n_llm", target: "n_out", kind: "data", hovered: true },
    ],
  },
};

describe("workflow document", () => {
  // TC-XP10-01
  it("builds a schema-valid document from a project and round-trips it", () => {
    const document = buildWorkflowDocument(PROJECT);
    expect(document.$schema).toBe("https://xflows.dev/schemas/workflow.schema.json");
    expect(document.id).toBe("wf_p1");
    expect(document.metadata).toEqual({ persona: "traffic" });
    expect(document.nodes[0]).toEqual({ id: "n_in", componentId: "Input", x: 60, y: 180, params: {} });
    expect(document.edges[1]).toEqual({ id: "e2", source: "n_llm", target: "n_out", kind: "data" });

    const text = formatDocument(document);
    const check = checkWorkflowText(text, PROJECT);
    expect(check.errors).toEqual([]);
    expect(check.warnings).toEqual([]);

    const updates = documentToProjectUpdates(check.document, PROJECT);
    expect(updates.name).toBe("Traffic persona");
    expect(updates.metadata).toEqual({ active: true, workflowMetadata: { persona: "traffic" } });
    const rebuilt = buildWorkflowDocument({ ...PROJECT, ...updates });
    expect(formatDocument(rebuilt)).toBe(text);
  });

  it("keeps the editor's sticky notes when a document replaces the graph", () => {
    const notes = [{ id: "note_a", x: 0, y: 0, w: 220, h: 140, text: "hi", color: "yellow" }];
    const project = { ...PROJECT, graph: { ...PROJECT.graph, notes } };
    const check = checkWorkflowText(formatDocument(buildWorkflowDocument(project)), project);
    expect(check.document.notes).toBeUndefined();
    expect(documentToProjectUpdates(check.document, project).graph.notes).toEqual(notes);
  });

  // TC-XP10-02
  it("reports JSON syntax errors with line and column", () => {
    expect(positionOf("ab\ncd", 4)).toEqual({ line: 2, column: 2 });
    const text = '{\n  "id": "wf_p1",\n  "name": "x"\n  "nodes": []\n}';
    const { errors, document } = checkWorkflowText(text, PROJECT);
    expect(document).toBeNull();
    expect(errors).toHaveLength(1);
    expect(errors[0].kind).toBe("syntax");
    expect(errors[0].line).toBe(4);
    expect(errors[0].message).toMatch(/^Line 4, column \d+: /);
  });

  // TC-XP10-03
  it("reports schema errors with a JSON path", () => {
    const document = buildWorkflowDocument(PROJECT);
    document.nodes[1].colour = "red";
    document.edges[0].kind = "wire";
    const { errors } = checkWorkflowText(JSON.stringify(document), PROJECT);
    expect(errors.map((error) => error.kind)).toEqual(["schema", "schema"]);
    expect(errors.map((error) => error.path)).toEqual(["$.nodes[1].colour", "$.edges[0].kind"]);
  });

  // TC-XP10-04
  it("applies the editor's graph rules", () => {
    const document = buildWorkflowDocument(PROJECT);
    document.nodes.push({ id: "n_out2", componentId: "Output", x: 1, y: 1, params: {} });
    document.edges.push({ id: "e3", source: "n_llm", target: "n_out2", kind: "data" });
    const { errors } = checkWorkflowText(JSON.stringify(document), PROJECT);
    expect(errors).toEqual([
      { kind: "graph", message: "Workflow has multiple Output nodes — only one terminal allowed." },
    ]);
  });

  // TC-XP10-05
  it("warns, without failing, about a foreign id and API-owned fields", () => {
    const { errors, warnings } = checkWorkflowText(JSON.stringify(qaExample), PROJECT);
    expect(errors).toEqual([]);
    expect(warnings).toEqual([
      'id "wf_traffic_report_qa" is kept as "wf_p1" — a project always owns one workflow id.',
      "version, status, createdAt, updatedAt are set by the API and ignored on Replace.",
    ]);
  });

  // TC-XP10-07
  it("accepts the persona examples", () => {
    for (const example of [qaExample, gaugeExample, vipWeatherExample, kbSearchExample]) {
      expect(checkWorkflowText(JSON.stringify(example), null).errors).toEqual([]);
    }
    const updates = documentToProjectUpdates(gaugeExample, PROJECT);
    expect(updates.graph.nodes.map((node) => node.id)).toContain("map_run");
    expect(updates.metadata.workflowMetadata.gauge.refreshSeconds).toBe(1800);
    expect(updates.metadata.active).toBe(true);
  });

  it("builds a curl example for the published workflow", () => {
    const curl = invokeExample("http://localhost:10101", "/workflows/wf_p1_published/runs", "it's busy?");
    expect(curl).toContain('curl -X POST "http://localhost:10101/workflows/wf_p1_published/runs?wait=30"');
    expect(curl).toContain(`-d '{"input":"it'\\''s busy?"}'`);
  });
});
