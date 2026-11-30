/**
 * A run's output is text; a workflow that produces a file returns it as JSON
 * with a download link and notes about what was filled.
 */

const SHOWN_BASE64_CHARS = 80;

function parsed(output) {
  if (output && typeof output === "object") return output;
  if (typeof output !== "string" || !output.trimStart().startsWith("{")) return null;
  try {
    return JSON.parse(output);
  } catch {
    return null;
  }
}

/** The file a run produced, or null: `{url, fileName, sizeBytes, slideCount, warnings}`. */
export function outputDocument(output) {
  const value = parsed(output);
  if (!value || typeof value.fileName !== "string") return null;
  if (typeof value.url !== "string" && typeof value.base64 !== "string") return null;
  return {
    url: typeof value.url === "string" ? value.url : null,
    fileName: value.fileName,
    mimeType: typeof value.mimeType === "string" ? value.mimeType : "",
    sizeBytes: value.sizeBytes,
    slideCount: value.slideCount,
    warnings: Array.isArray(value.warnings) ? value.warnings : [],
  };
}

/** A web page a run produced: openable in the browser, not just downloadable. */
export function isViewableHtml(document) {
  return (
    document.mimeType === "text/html" || document.fileName.toLowerCase().endsWith(".html")
  );
}

/** The output as shown to a person, without megabytes of base64 in the page. */
export function displayOutput(output) {
  const value = parsed(output);
  if (value && typeof value.base64 === "string" && value.base64.length > SHOWN_BASE64_CHARS) {
    return JSON.stringify(
      { ...value, base64: `${value.base64.slice(0, SHOWN_BASE64_CHARS)}… (${value.base64.length} characters)` },
      null,
      2
    );
  }
  if (typeof output === "string") return output;
  return JSON.stringify(output, null, 2);
}
