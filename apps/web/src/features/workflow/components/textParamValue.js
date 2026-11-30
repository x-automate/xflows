/**
 * The text a textarea/text param shows (XP-3). Params imported from JSON can
 * hold objects (a Schema Validate schema, JSON Transform lookups); React would
 * render those as "[object Object]", and the first keystroke would save that
 * string. Show them as formatted JSON instead — the executors accept JSON text.
 */
export function textParamValue(value) {
  if (value === null || value === undefined) return "";
  if (typeof value === "object") return JSON.stringify(value, null, 2);
  return value;
}
