export const API_BASE_URL = import.meta.env.VITE_API_BASE_URL || "http://localhost:10101";

async function parseResponse(response) {
  if (!response.ok) {
    const message = await response.text();
    throw new Error(message || `HTTP ${response.status}`);
  }
  return response.json();
}

export async function createWorkflow(payload) {
  const response = await fetch(`${API_BASE_URL}/workflows`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });

  if (response.status === 409) {
    return null;
  }
  return parseResponse(response);
}

export async function createProject(payload) {
  const response = await fetch(`${API_BASE_URL}/projects`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  return parseResponse(response);
}

export async function listProjects() {
  const response = await fetch(`${API_BASE_URL}/projects`);
  return parseResponse(response);
}

export async function getProject(projectId) {
  const response = await fetch(`${API_BASE_URL}/projects/${projectId}`);
  return parseResponse(response);
}

export async function updateProject(projectId, payload) {
  const response = await fetch(`${API_BASE_URL}/projects/${projectId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  return parseResponse(response);
}

export async function startRun(workflowId, input, metadata = {}) {
  const response = await fetch(`${API_BASE_URL}/workflows/${workflowId}/runs`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ input, metadata }),
  });
  return parseResponse(response);
}

export async function startProjectRun(projectId, payload) {
  const response = await fetch(`${API_BASE_URL}/projects/${projectId}/runs`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  return parseResponse(response);
}

export async function listProjectRuns(projectId) {
  const response = await fetch(`${API_BASE_URL}/projects/${projectId}/runs`);
  return parseResponse(response);
}

export async function getRun(runId) {
  const response = await fetch(`${API_BASE_URL}/runs/${runId}`);
  return parseResponse(response);
}

export async function getRunEventHistory(runId, afterId) {
  const params = new URLSearchParams();
  if (Number.isInteger(afterId)) {
    params.set("after_id", String(afterId));
  }
  const suffix = params.toString() ? `?${params.toString()}` : "";
  const response = await fetch(`${API_BASE_URL}/runs/${runId}/events/history${suffix}`);
  return parseResponse(response);
}

export async function listProjectTriggers(projectId) {
  const response = await fetch(`${API_BASE_URL}/projects/${projectId}/triggers`);
  return parseResponse(response);
}

export async function createProjectTrigger(projectId, payload) {
  const response = await fetch(`${API_BASE_URL}/projects/${projectId}/triggers`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  return parseResponse(response);
}

export async function updateProjectTrigger(projectId, triggerId, payload) {
  const response = await fetch(`${API_BASE_URL}/projects/${projectId}/triggers/${triggerId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  return parseResponse(response);
}

export async function getWorkflow(workflowId) {
  const response = await fetch(`${API_BASE_URL}/workflows/${workflowId}`);
  if (response.status === 404) return null;
  return parseResponse(response);
}

// XP-8: freeze the saved graph as wf_<projectId>_published for external callers.
export async function publishProject(projectId) {
  const response = await fetch(`${API_BASE_URL}/projects/${projectId}/publish`, { method: "POST" });
  return parseResponse(response);
}

// XP-6: the project's knowledge base documents.
export async function listKnowledge(projectId, collection) {
  const suffix = collection ? `?collection=${encodeURIComponent(collection)}` : "";
  const response = await fetch(`${API_BASE_URL}/projects/${projectId}/knowledge${suffix}`);
  return parseResponse(response);
}

export async function uploadKnowledge(projectId, payload) {
  const response = await fetch(`${API_BASE_URL}/projects/${projectId}/knowledge`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  return parseResponse(response);
}

// PDF, DOCX and PPTX: the file is the raw body, and the API extracts its text.
export async function uploadKnowledgeFile(projectId, file, collection) {
  const query = new URLSearchParams({ name: file.name, collection });
  const response = await fetch(`${API_BASE_URL}/projects/${projectId}/knowledge?${query}`, {
    method: "POST",
    headers: { "Content-Type": file.type || "application/octet-stream" },
    body: file,
  });
  return parseResponse(response);
}

export async function deleteKnowledge(projectId, docId) {
  const response = await fetch(`${API_BASE_URL}/projects/${projectId}/knowledge/${docId}`, {
    method: "DELETE",
  });
  return parseResponse(response);
}

export async function searchKnowledge(projectId, payload) {
  const response = await fetch(`${API_BASE_URL}/projects/${projectId}/knowledge/search`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  return parseResponse(response);
}

// Project files: templates selected on nodes and documents runs produce.
export async function uploadProjectFile(projectId, file, kind = "file") {
  const query = new URLSearchParams({ name: file.name, kind });
  const response = await fetch(`${API_BASE_URL}/projects/${projectId}/files?${query}`, {
    method: "POST",
    headers: { "Content-Type": file.type || "application/octet-stream" },
    body: file,
  });
  return parseResponse(response);
}

export async function listProjectFiles(projectId, kind) {
  const suffix = kind ? `?kind=${encodeURIComponent(kind)}` : "";
  const response = await fetch(`${API_BASE_URL}/projects/${projectId}/files${suffix}`);
  return parseResponse(response);
}

export async function deleteProjectFile(projectId, fileId) {
  const response = await fetch(`${API_BASE_URL}/projects/${projectId}/files/${fileId}`, {
    method: "DELETE",
  });
  return parseResponse(response);
}

export function projectFileHref(url) {
  return `${API_BASE_URL}${url}`;
}

// The API sends every run event as a *named* SSE event (`event: <type>`), so
// `onmessage` never fires for them and each type has to be subscribed by name.
// Keep this in sync with RunEvent.type in apps/api/app/models.py — a type
// missing here is silently dropped on the floor.
export const RUN_EVENT_TYPES = [
  "run_started",
  "node_started",
  "node_succeeded",
  "node_failed",
  "node_skipped",
  "node_routed_to_error",
  "run_awaiting_review",
  "signal_received",
  "run_succeeded",
  "run_failed",
];

export function streamRunEvents(runId, onEvent) {
  const source = new EventSource(`${API_BASE_URL}/runs/${runId}/events`);
  const handleEvent = (event) => {
    try {
      onEvent(JSON.parse(event.data));
    } catch {
      // Ignore malformed events and keep stream alive.
    }
  };
  source.onmessage = handleEvent;
  RUN_EVENT_TYPES.forEach((eventType) => source.addEventListener(eventType, handleEvent));
  source.onerror = () => {
    source.close();
  };
  return () => source.close();
}
