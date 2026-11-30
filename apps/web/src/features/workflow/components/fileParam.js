/**
 * A `file` param uploads to the project and keeps a reference, so a template
 * stays out of the graph, the browser's local storage and workflow payloads.
 * The catalog names the param holding the id and, in `nameParam`, the one
 * holding the file's name for display.
 */

export function fileMatchesAccept(fileName, accept) {
  if (!accept) return true;
  const name = String(fileName || "").toLowerCase();
  return accept
    .split(",")
    .map((extension) => extension.trim().toLowerCase())
    .some((extension) => extension && name.endsWith(extension));
}

export function selectedFilePatch(param, record) {
  return {
    [param.name]: record.id,
    ...(param.nameParam ? { [param.nameParam]: record.name } : {}),
  };
}

export function clearedFilePatch(param) {
  return {
    [param.name]: "",
    ...(param.nameParam ? { [param.nameParam]: "" } : {}),
  };
}
