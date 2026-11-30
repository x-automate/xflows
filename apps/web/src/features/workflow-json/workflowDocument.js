import workflowSchema from "@xflows-spec/workflow.schema.json" with { type: "json" };
import { validateWorkflow } from "../workflow/hooks/useWorkflowValidation";
import { validateJsonSchema } from "./jsonSchema";

/**
 * The Import/Export tab's document model (XP-10).
 *
 * A project's workflow as one JSON document in the format of
 * workflow.schema.json — the same shape POST /workflows accepts and the
 * persona examples use. Build it from a project, parse and validate edited
 * text, and turn a valid document back into project updates.
 */

export const WORKFLOW_SCHEMA = workflowSchema;

const NODE_FIELDS = Object.keys(workflowSchema.$defs.node.properties);
const EDGE_FIELDS = Object.keys(workflowSchema.$defs.edge.properties);
// Accepted on import for portability, but owned by the API, not the project.
const SERVER_FIELDS = ["version", "status", "durable", "createdAt", "updatedAt"];

export function projectWorkflowId(projectId) {
  return `wf_${projectId}`;
}

export function publishedWorkflowId(projectId) {
  return `wf_${projectId}_published`;
}

function pick(source, fields) {
  const out = {};
  for (const field of fields) {
    if (source[field] !== undefined) out[field] = source[field];
  }
  return out;
}

/** The workflow document for a project, with only the fields the schema defines. */
export function buildWorkflowDocument(project) {
  const graph = project?.graph || {};
  const document = {
    $schema: workflowSchema.$id,
    id: projectWorkflowId(project.id),
    name: project.name || "Untitled workflow",
  };
  if (project.description) document.description = project.description;
  document.nodes = (graph.nodes || []).map((node) => pick(node, NODE_FIELDS));
  document.edges = (graph.edges || []).map((edge) => pick(edge, EDGE_FIELDS));
  const metadata = project.metadata?.workflowMetadata;
  if (metadata && typeof metadata === "object" && Object.keys(metadata).length) {
    document.metadata = metadata;
  }
  return document;
}

export function formatDocument(document) {
  return `${JSON.stringify(document, null, 2)}\n`;
}

/** Line and column (1-based) of a character offset. */
export function positionOf(text, offset) {
  const before = text.slice(0, Math.max(0, offset));
  const lines = before.split("\n");
  return { line: lines.length, column: lines[lines.length - 1].length + 1 };
}

function syntaxPosition(text, error) {
  const message = String(error?.message || "");
  const lineColumn = message.match(/line (\d+) column (\d+)/i);
  if (lineColumn) return { line: Number(lineColumn[1]), column: Number(lineColumn[2]) };
  const position = message.match(/position (\d+)/i);
  if (position) return positionOf(text, Number(position[1]));
  if (/unexpected end/i.test(message)) return positionOf(text, text.length);
  return null;
}

/**
 * Parse and validate editor text.
 *
 * Returns `{ document, errors, warnings }`. `errors` block Replace; each has a
 * `kind` (syntax | schema | graph) and a message, plus `path` (schema) or
 * `line`/`column` (syntax). `warnings` explain what Replace will ignore.
 */
export function checkWorkflowText(text, project) {
  let document;
  try {
    document = JSON.parse(text);
  } catch (error) {
    const where = syntaxPosition(text, error);
    const detail = String(error?.message || "Invalid JSON")
      .replace(/^JSON\.parse: /, "")
      .replace(/\s*\(line \d+ column \d+\)/i, "");
    return {
      document: null,
      errors: [
        {
          kind: "syntax",
          message: where ? `Line ${where.line}, column ${where.column}: ${detail}` : detail,
          ...(where || {}),
        },
      ],
      warnings: [],
    };
  }

  const errors = validateJsonSchema(document, workflowSchema).map((error) => ({
    kind: "schema",
    path: error.path,
    message: `${error.path} ${error.message}`,
  }));
  if (errors.length) return { document, errors, warnings: [] };

  for (const message of validateWorkflow(document.nodes, document.edges).errors) {
    errors.push({ kind: "graph", message });
  }

  const warnings = [];
  if (project && document.id !== projectWorkflowId(project.id)) {
    warnings.push(
      `id "${document.id}" is kept as "${projectWorkflowId(project.id)}" — a project always owns one workflow id.`
    );
  }
  const serverFields = SERVER_FIELDS.filter((field) => field in document);
  if (serverFields.length) {
    warnings.push(`${serverFields.join(", ")} ${serverFields.length > 1 ? "are" : "is"} set by the API and ignored on Replace.`);
  }
  return { document, errors, warnings };
}

/** Project updates that make the project match a valid document. */
export function documentToProjectUpdates(document, project) {
  const metadata = { ...(project?.metadata || {}) };
  if (document.metadata && Object.keys(document.metadata).length) {
    metadata.workflowMetadata = document.metadata;
  } else {
    delete metadata.workflowMetadata;
  }
  return {
    name: document.name,
    description: document.description ?? "",
    graph: {
      nodes: document.nodes.map((node) => pick(node, NODE_FIELDS)),
      edges: document.edges.map((edge) => pick(edge, EDGE_FIELDS)),
      // Sticky notes are editor-only and not part of the document; keep them.
      ...(project?.graph?.notes ? { notes: project.graph.notes } : {}),
    },
    metadata,
  };
}

/** A curl example for calling the published workflow (XP-8). */
export function invokeExample(apiBaseUrl, invokePath, sampleInput = "Hello") {
  const body = JSON.stringify({ input: sampleInput });
  return [
    `curl -X POST "${apiBaseUrl}${invokePath}?wait=30" \\`,
    `  -H "Authorization: Bearer $XFLOWS_TOKEN" \\`,
    `  -H "Content-Type: application/json" \\`,
    `  -d '${body.replace(/'/g, "'\\''")}'`,
  ].join("\n");
}
