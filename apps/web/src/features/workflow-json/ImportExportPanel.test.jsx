// @vitest-environment jsdom
import { act, createElement } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import ImportExportPanel from "./ImportExportPanel";

// TC-XP10-08: edit → Replace saves; invalid JSON disables Replace; Publish.

globalThis.IS_REACT_ACT_ENVIRONMENT = true;

const PROJECT = {
  id: "p1",
  name: "Traffic persona",
  metadata: {},
  graph: {
    nodes: [
      { id: "n_in", componentId: "Input", x: 60, y: 180, params: {} },
      { id: "n_out", componentId: "Output", x: 680, y: 180, params: {} },
    ],
    edges: [{ id: "e1", source: "n_in", target: "n_out", kind: "data" }],
  },
};

let container;
let root;

function render(props) {
  act(() => {
    root.render(createElement(ImportExportPanel, { project: PROJECT, apiBaseUrl: "http://api", ...props }));
  });
}

function button(label) {
  return [...container.querySelectorAll("button")].find((item) => item.textContent === label);
}

function editor() {
  return container.querySelector('textarea[aria-label="Workflow JSON"]');
}

function type(text) {
  const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value").set;
  act(() => {
    setter.call(editor(), text);
    editor().dispatchEvent(new Event("input", { bubbles: true }));
  });
}

async function click(label) {
  await act(async () => {
    button(label).click();
  });
}

beforeEach(() => {
  sessionStorage.clear();
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
  vi.restoreAllMocks();
});

describe("ImportExportPanel", () => {
  it("shows the saved workflow as valid JSON with Replace disabled", () => {
    render({ onReplace: vi.fn(), onPublish: vi.fn() });
    const document = JSON.parse(editor().value);
    expect(document.id).toBe("wf_p1");
    expect(document.nodes).toHaveLength(2);
    expect(container.querySelector('[role="status"]').textContent).toContain("Valid · 2 nodes · 1 edges");
    expect(button("Replace workflow").disabled).toBe(true);
    expect(button("Revert").disabled).toBe(true);
  });

  it("disables Replace and lists problems for invalid JSON", () => {
    render({ onReplace: vi.fn(), onPublish: vi.fn() });
    type('{ "id": "wf_p1", ');
    expect(container.querySelector('[role="status"]').textContent).toContain("1 problem");
    expect(container.querySelector('[aria-label="Problems"]').textContent).toMatch(/syntax\s*Line 1, column/);
    expect(button("Replace workflow").disabled).toBe(true);
    expect(button("Publish saved workflow").disabled).toBe(true);
  });

  it("replaces the workflow with an edited document after confirming", async () => {
    vi.spyOn(window, "confirm").mockReturnValue(true);
    const onReplace = vi.fn().mockResolvedValue({ localOnly: false });
    render({ onReplace, onPublish: vi.fn() });
    const document = JSON.parse(editor().value);
    document.name = "Traffic persona v2";
    document.nodes.splice(1, 0, { id: "n_shape", componentId: "JsonTransform", x: 300, y: 180, params: { template: '{"v": {input}}' } });
    document.edges = [
      { id: "e1", source: "n_in", target: "n_shape", kind: "data" },
      { id: "e2", source: "n_shape", target: "n_out", kind: "data" },
    ];
    type(JSON.stringify(document, null, 2));
    expect(container.querySelector('[role="status"]').textContent).toContain("Valid · 3 nodes · 2 edges · unsaved edits");
    expect(sessionStorage.getItem("xflows_json_draft:p1")).toContain("Traffic persona v2");

    await click("Replace workflow");
    expect(window.confirm).toHaveBeenCalledOnce();
    expect(onReplace).toHaveBeenCalledOnce();
    const updates = onReplace.mock.calls[0][0];
    expect(updates.name).toBe("Traffic persona v2");
    expect(updates.graph.nodes.map((node) => node.id)).toEqual(["n_in", "n_shape", "n_out"]);
    expect(container.textContent).toContain("Workflow replaced.");

    // The page re-renders with the saved project; the editor now reads as saved.
    render({ project: { ...PROJECT, ...updates }, onReplace, onPublish: vi.fn() });
    expect(container.querySelector('[role="status"]').textContent).toContain("matches the saved workflow");
    expect(sessionStorage.getItem("xflows_json_draft:p1")).toBeNull();
  });

  it("does nothing when the confirmation is declined", async () => {
    vi.spyOn(window, "confirm").mockReturnValue(false);
    const onReplace = vi.fn();
    render({ onReplace, onPublish: vi.fn() });
    type(editor().value.replace("Traffic persona", "Renamed"));
    await click("Replace workflow");
    expect(onReplace).not.toHaveBeenCalled();
  });

  it("publishes and shows the published version and a curl example", async () => {
    const onPublish = vi.fn().mockResolvedValue({
      workflow: { id: "wf_p1_published", version: 3, status: "published" },
      invokePath: "/workflows/wf_p1_published/runs",
    });
    render({ onReplace: vi.fn(), onPublish });
    expect(container.textContent).toContain("Not published yet.");
    await click("Publish saved workflow");
    expect(onPublish).toHaveBeenCalledOnce();
    expect(container.querySelector('[data-testid="wj-published"]').textContent).toBe(
      "wf_p1_published · version 3 · published"
    );
    expect(container.querySelector(".wj-curl").textContent).toContain(
      'curl -X POST "http://api/workflows/wf_p1_published/runs?wait=30"'
    );
  });

  it("restores unsaved edits after switching tabs", () => {
    sessionStorage.setItem("xflows_json_draft:p1", '{"draft": true}');
    render({ onReplace: vi.fn(), onPublish: vi.fn() });
    expect(editor().value).toBe('{"draft": true}');
    expect(container.querySelector('[role="status"]').textContent).toContain("restored from this session");
  });
});
