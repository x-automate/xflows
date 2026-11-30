// @vitest-environment jsdom
import { act, createElement } from "react";
import { createRoot } from "react-dom/client";
import { MemoryRouter, Outlet, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import ProjectRun from "./ProjectRun";

// XP-13: the Run page runs the latest saved graph and validates it.

globalThis.IS_REACT_ACT_ENVIRONMENT = true;

const STALE_URL = "https://api.open-meteo.com/v1";
const FIXED_URL = "https://api.open-meteo.com/v1/forecast";

function graph(url) {
  return {
    nodes: [
      { id: "inp", componentId: "Input", x: 0, y: 0, params: {} },
      { id: "api", componentId: "ApiCaller", x: 200, y: 0, params: { url } },
      { id: "out", componentId: "Output", x: 400, y: 0, params: {} },
    ],
    edges: [
      { id: "e1", source: "inp", target: "api", kind: "data" },
      { id: "e2", source: "api", target: "out", kind: "data" },
    ],
  };
}

// What ProjectLayout fetched when the project page opened.
const LOADED = { id: "p1", name: "Weather", configs: {}, metadata: {}, graph: graph(STALE_URL) };

let container;
let root;
let requests;

function saveLocally(project) {
  localStorage.setItem("xflows_projects", JSON.stringify({ p1: project }));
}

function render() {
  const Layout = () => createElement(Outlet, { context: { project: LOADED } });
  act(() => {
    root.render(
      createElement(
        MemoryRouter,
        { initialEntries: ["/project/p1/run/new"] },
        createElement(
          Routes,
          null,
          createElement(
            Route,
            { path: "/project/:projectId", element: createElement(Layout) },
            createElement(Route, { path: "run/:runId", element: createElement(ProjectRun) })
          )
        )
      )
    );
  });
}

function runButton() {
  return [...container.querySelectorAll("button")].find((button) => button.textContent === "Run flow");
}

beforeEach(() => {
  localStorage.clear();
  requests = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url, init = {}) => {
      requests.push({ url: String(url), body: init.body ? JSON.parse(init.body) : null });
      return new Response(JSON.stringify({ id: "run_1", status: "queued", input: "x" }), { status: 200 });
    })
  );
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
  vi.unstubAllGlobals();
});

describe("ProjectRun", () => {
  it("runs the latest saved graph, not the copy loaded when the page opened", async () => {
    saveLocally({ ...LOADED, graph: graph(FIXED_URL), configs: { weatherApiBaseUrl: "https://mirror" } });
    render();
    expect(runButton().disabled).toBe(false);
    await act(async () => {
      runButton().click();
    });
    const start = requests.find((request) => request.url.endsWith("/projects/p1/runs"));
    expect(start.body.workflow.nodes[1].params.url).toBe(FIXED_URL);
    expect(start.body.metadata.runtimeConfig).toEqual({ weatherApiBaseUrl: "https://mirror" });
  });

  it("refuses a graph the Flow tab would refuse", async () => {
    saveLocally({
      ...LOADED,
      graph: {
        nodes: [
          { id: "hook", componentId: "Webhook", x: 0, y: 0, params: {} },
          { id: "api", componentId: "ApiCaller", x: 200, y: 0, params: {} },
        ],
        edges: [],
      },
    });
    render();
    expect(runButton().disabled).toBe(true);
    const problems = container.querySelector('[aria-label="Validation problems"]').textContent;
    expect(problems).toContain("Workflow needs an Output node");
    expect(problems).toContain("is not connected");
    await act(async () => {
      runButton().click();
    });
    expect(requests.filter((request) => request.url.endsWith("/runs"))).toEqual([]);
  });
});
