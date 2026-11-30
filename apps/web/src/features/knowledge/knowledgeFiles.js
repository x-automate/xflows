/**
 * Client-side checks for knowledge base uploads (XP-6). They mirror the API's
 * limits so a bad file is refused before it is read, with the same reason.
 *
 * Text files are sent as JSON; PDF, DOCX and PPTX are sent as the raw request
 * body and their text is extracted by the API.
 */

export const TEXT_EXTENSIONS = [".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".log"];
export const BINARY_EXTENSIONS = [".pdf", ".docx", ".pptx"];
export const KNOWLEDGE_EXTENSIONS = [...TEXT_EXTENSIONS, ...BINARY_EXTENSIONS];
export const KNOWLEDGE_ACCEPT = KNOWLEDGE_EXTENSIONS.join(",");
export const KNOWLEDGE_MAX_BYTES = 2 * 1024 * 1024;
export const KNOWLEDGE_BINARY_MAX_BYTES = 20 * 1024 * 1024;
export const COLLECTION_PATTERN = /^[A-Za-z0-9_.-]{1,64}$/;

const CONTENT_TYPES = {
  ".md": "text/markdown",
  ".markdown": "text/markdown",
  ".csv": "text/csv",
  ".tsv": "text/tab-separated-values",
  ".json": "application/json",
};

function extensionOf(name) {
  const dot = String(name || "").lastIndexOf(".");
  return dot >= 0 ? name.slice(dot).toLowerCase() : "";
}

export function contentTypeFor(name) {
  return CONTENT_TYPES[extensionOf(name)] || "text/plain";
}

/** PDF, DOCX and PPTX go to the API as raw bytes, not as text. */
export function isBinaryDocument(name) {
  return BINARY_EXTENSIONS.includes(extensionOf(name));
}

/** `{ ok: true }` or `{ ok: false, reason }` for a File-like `{ name, size }`. */
export function checkKnowledgeFile(file) {
  const extension = extensionOf(file?.name);
  if (!KNOWLEDGE_EXTENSIONS.includes(extension)) {
    const legacy = { ".doc": "DOCX", ".ppt": "PPTX" }[extension];
    const hint = legacy ? ` Save it as ${legacy} first.` : "";
    return {
      ok: false,
      reason: `${file?.name || "File"}: supported files are ${KNOWLEDGE_EXTENSIONS.join(" ")}.${hint}`,
    };
  }
  const binary = BINARY_EXTENSIONS.includes(extension);
  const limit = binary ? KNOWLEDGE_BINARY_MAX_BYTES : KNOWLEDGE_MAX_BYTES;
  if (file.size > limit) {
    return { ok: false, reason: `${file.name}: ${formatBytes(file.size)} is over the ${limit / (1024 * 1024)} MB limit.` };
  }
  return { ok: true };
}

export function formatBytes(bytes) {
  if (!Number.isFinite(bytes) || bytes < 0) return "—";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}
