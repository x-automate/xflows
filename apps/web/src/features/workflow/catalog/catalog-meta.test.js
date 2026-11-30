import { describe, expect, it } from "vitest";
import {
  CATEGORY_COLORS,
  STATUS_META,
  XFLOWS_CATALOG,
  XFLOWS_ICONS,
  getComponentMeta,
  getRequiredProjectConfigs,
  isParamVisible,
  isPlaceable,
} from "./catalog-meta";

describe("catalog registry", () => {
  it("contains exactly the 51 known components", () => {
    expect(XFLOWS_CATALOG).toHaveLength(51);
  });

  it("gives every component a valid status", () => {
    for (const component of XFLOWS_CATALOG) {
      expect(STATUS_META[component.status], `${component.id} has invalid status`).toBeDefined();
    }
  });

  it("keeps category colors aligned with used categories", () => {
    for (const component of XFLOWS_CATALOG) {
      expect(CATEGORY_COLORS[component.category], `${component.id} missing color`).toBeDefined();
    }
  });

  it("gives every component an icon that exists", () => {
    for (const component of XFLOWS_CATALOG) {
      expect(component.icon, `${component.id} declares no icon`).toBeDefined();
      expect(
        XFLOWS_ICONS[component.icon],
        `${component.id} references unknown icon "${component.icon}"`
      ).toBeDefined();
    }
  });

  it("maps only working and partial components to backend execution", () => {
    const planned = XFLOWS_CATALOG.filter((component) => component.status === "planned");
    expect(planned.length).toBeGreaterThan(0);
    for (const component of planned) {
      expect(component.backendActivity).toBeDefined();
    }
  });
});

describe("isParamVisible", () => {
  const param = (name) => getComponentMeta("PowerPointTemplateInspect").params.find((item) => item.name === name);

  it("shows a param with no condition", () => {
    expect(isParamVisible({ name: "x", type: "text" })).toBe(true);
  });

  it("never shows a hidden param", () => {
    expect(isParamVisible({ name: "x", type: "hidden" })).toBe(false);
  });

  it("offers a file picker only where the node reads that file", () => {
    // The reported trap: a file chosen on Inspect while its source was upstream was ignored.
    expect(isParamVisible(param("templateId"), { templateSource: "upstream" })).toBe(false);
    expect(isParamVisible(param("templateBase64"), { templateSource: "upstream" })).toBe(false);
    expect(isParamVisible(param("templateUrl"), { templateSource: "upstream" })).toBe(false);
    expect(isParamVisible(param("templateId"), { templateSource: "project" })).toBe(true);
    expect(isParamVisible(param("templateUrl"), { templateSource: "url" })).toBe(true);
    expect(isParamVisible(param("templateBase64"), { templateSource: "base64" })).toBe(true);
  });

  it("gives every visibleWhen a real param and real values", () => {
    for (const component of XFLOWS_CATALOG) {
      const names = new Map((component.params || []).map((item) => [item.name, item]));
      for (const item of component.params || []) {
        for (const [name, allowed] of Object.entries(item.visibleWhen || {})) {
          const target = names.get(name);
          expect(target, `${component.id}.${item.name} depends on unknown ${name}`).toBeDefined();
          if (target.options) {
            for (const value of allowed) {
              expect(target.options, `${component.id}.${name} has no option ${value}`).toContain(value);
            }
          }
        }
      }
    }
  });
});

describe("isPlaceable", () => {
  it("allows working and partial components", () => {
    expect(isPlaceable(getComponentMeta("Input"))).toBe(true);
    expect(isPlaceable(getComponentMeta("HttpRequest"))).toBe(true);
  });

  it("allows the trigger and audit nodes now that they are wired end to end", () => {
    expect(isPlaceable(getComponentMeta("Webhook"))).toBe(true);
    expect(isPlaceable(getComponentMeta("XWSEventTrigger"))).toBe(true);
    expect(isPlaceable(getComponentMeta("XWSAudit"))).toBe(true);
    expect(isPlaceable(getComponentMeta("TraceLog"))).toBe(true);
  });

  it("rejects planned components", () => {
    expect(isPlaceable(getComponentMeta("ReActAgent"))).toBe(false);
    expect(isPlaceable(getComponentMeta("CodeExec"))).toBe(false);
  });

  // TC-XP5-06 / XP-6: the persona nodes are placeable data-flow nodes.
  it("allows the persona nodes: JSON Transform, Knowledge Base, full HTTP", () => {
    for (const id of ["JsonTransform", "KnowledgeBase", "HttpRequest", "ApiCaller"]) {
      expect(getComponentMeta(id).status, id).toBe("working");
      expect(isPlaceable(getComponentMeta(id)), id).toBe(true);
    }
    expect(getComponentMeta("KnowledgeBase").kind).toBe("transform");
    expect(getComponentMeta("VectorStore").status).toBe("partial");
    const apiParams = getComponentMeta("ApiCaller").params.map((param) => param.name);
    expect(apiParams).toEqual(["method", "url", "query", "headers", "body", "responseType"]);
    expect(getComponentMeta("ApiCaller").params.find((param) => param.name === "responseType").options).toEqual(["text", "json", "full"]);
  });
});

describe("getRequiredProjectConfigs", () => {
  it("collects project configs from provider and tracer nodes", () => {
    const nodes = [
      { id: "l1", componentId: "LiteLLM", params: {} },
      { id: "t1", componentId: "LangfuseTracer", params: {} },
    ];
    const required = getRequiredProjectConfigs(nodes);
    const keys = required.map((item) => item.key);
    expect(keys).toContain("litellmApiKey");
    expect(keys).toContain("langfuseSecretKey");
  });

  it("deduplicates keys across nodes", () => {
    const nodes = [
      { id: "l1", componentId: "LiteLLM", params: {} },
      { id: "l2", componentId: "LiteLLM", params: {} },
    ];
    const keys = getRequiredProjectConfigs(nodes).map((item) => item.key);
    expect(keys).toEqual([...new Set(keys)]);
  });
});
