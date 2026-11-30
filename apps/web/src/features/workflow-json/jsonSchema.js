/**
 * A small JSON Schema validator for the keywords workflow.schema.json uses
 * (XP-10): type (incl. type arrays), required, properties,
 * additionalProperties, items, enum, pattern, minLength, maxLength, minimum,
 * minItems and local $ref ("#/$defs/..."). Keywords it does not know, such as
 * format or description, are ignored rather than rejected.
 *
 * Errors carry a JSON path like `$.nodes[2].componentId`, so the editor can
 * say where a document is wrong, not just that it is.
 */

function typeOf(value) {
  if (value === null) return "null";
  if (Array.isArray(value)) return "array";
  if (typeof value === "number") return Number.isInteger(value) ? "integer" : "number";
  return typeof value;
}

function matchesType(value, expected) {
  const actual = typeOf(value);
  if (expected === "number") return actual === "number" || actual === "integer";
  return actual === expected;
}

function resolveRef(root, ref) {
  if (!ref.startsWith("#/")) throw new Error(`Unsupported $ref ${ref}`);
  return ref
    .slice(2)
    .split("/")
    .reduce((node, key) => (node ? node[key] : undefined), root);
}

function childPath(path, key) {
  return typeof key === "number" ? `${path}[${key}]` : `${path}.${key}`;
}

function validateNode(value, schema, root, path, errors) {
  if (!schema || typeof schema !== "object") return;
  if (schema.$ref) {
    validateNode(value, resolveRef(root, schema.$ref), root, path, errors);
    return;
  }

  if (schema.type !== undefined) {
    const types = Array.isArray(schema.type) ? schema.type : [schema.type];
    if (!types.some((type) => matchesType(value, type))) {
      errors.push({ path, message: `must be ${types.join(" or ")}, got ${typeOf(value)}` });
      return;
    }
  }

  if (Array.isArray(schema.enum) && !schema.enum.some((option) => option === value)) {
    const options = schema.enum.map((option) => JSON.stringify(option)).join(", ");
    errors.push({ path, message: `must be one of ${options}` });
  }

  if (typeof value === "string") {
    if (schema.minLength !== undefined && value.length < schema.minLength) {
      errors.push({ path, message: `must be at least ${schema.minLength} characters` });
    }
    if (schema.maxLength !== undefined && value.length > schema.maxLength) {
      errors.push({ path, message: `must be at most ${schema.maxLength} characters` });
    }
    if (schema.pattern && !new RegExp(schema.pattern).test(value)) {
      errors.push({ path, message: `must match ${schema.pattern}` });
    }
  }

  if (typeof value === "number" && schema.minimum !== undefined && value < schema.minimum) {
    errors.push({ path, message: `must be ≥ ${schema.minimum}` });
  }

  if (Array.isArray(value)) {
    if (schema.minItems !== undefined && value.length < schema.minItems) {
      errors.push({ path, message: `must have at least ${schema.minItems} item(s)` });
    }
    if (schema.items) {
      value.forEach((item, index) =>
        validateNode(item, schema.items, root, childPath(path, index), errors)
      );
    }
  }

  if (typeOf(value) === "object") {
    for (const key of schema.required || []) {
      if (!(key in value)) errors.push({ path, message: `is missing required "${key}"` });
    }
    const properties = schema.properties || {};
    for (const [key, item] of Object.entries(value)) {
      if (properties[key]) {
        validateNode(item, properties[key], root, childPath(path, key), errors);
      } else if (schema.additionalProperties === false) {
        errors.push({ path: childPath(path, key), message: "is not allowed here" });
      } else if (typeof schema.additionalProperties === "object") {
        validateNode(item, schema.additionalProperties, root, childPath(path, key), errors);
      }
    }
  }
}

/** Validate `value` against `schema`; returns `[{path, message}]`, empty when valid. */
export function validateJsonSchema(value, schema) {
  const errors = [];
  validateNode(value, schema, schema, "$", errors);
  return errors;
}
