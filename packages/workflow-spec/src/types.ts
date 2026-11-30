export type WorkflowStatus = "draft" | "published" | "archived";

export interface WorkflowNode {
  id: string;
  componentId: string;
  /** Canvas position; providers nested in a container have none. */
  x?: number | null;
  y?: number | null;
  /** Container node id for a nested provider (e.g. LiteLLM inside LLM). */
  parent?: string | null;
  params: Record<string, unknown>;
  retry?: Record<string, unknown> | null;
  timeoutS?: number | null;
  onError?: string | null;
}

export type WorkflowEdgeKind = "data" | "error" | "config";

export interface WorkflowEdge {
  id: string;
  source: string;
  target: string;
  kind?: WorkflowEdgeKind | null;
  /** Container slot for a config edge: tracer, memory or tools. */
  slot?: string | null;
  /** Predicate on the source payload, e.g. `route == 'refund'`. */
  when?: string | null;
}

export interface WorkflowDefinition {
  $schema?: string;
  id: string;
  name: string;
  description?: string | null;
  version?: number;
  status?: WorkflowStatus;
  durable?: boolean;
  nodes: WorkflowNode[];
  edges: WorkflowEdge[];
  metadata?: Record<string, unknown>;
  createdAt?: string;
  updatedAt?: string;
}

export interface RunRequest {
  input: string;
  idempotencyKey?: string;
  metadata?: Record<string, unknown>;
  entryNodeId?: string;
}

export interface RunRecord {
  id: string;
  projectId?: string | null;
  workflowId: string;
  workflowVersion: number;
  status:
    | "queued"
    | "running"
    | "awaiting_review"
    | "succeeded"
    | "failed"
    | "cancelled"
    | "rejected"
    | "escalated";
  input: string;
  /** Text, or JSON text when `metadata.outputFormat` is "json". */
  output?: string | null;
  error?: string | null;
  metadata?: Record<string, unknown> & { outputFormat?: "json" | "text" };
  startedAt?: string;
  finishedAt?: string;
  traceId?: string;
}

export interface RunEvent {
  runId: string;
  type:
    | "run_started"
    | "node_started"
    | "node_succeeded"
    | "node_failed"
    | "node_skipped"
    | "node_routed_to_error"
    | "run_awaiting_review"
    | "signal_received"
    | "run_succeeded"
    | "run_failed";
  nodeId?: string;
  payload?: Record<string, unknown>;
  timestamp: string;
  traceId?: string;
}
