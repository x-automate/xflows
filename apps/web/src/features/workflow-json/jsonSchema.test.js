import { describe, expect, it } from "vitest";
import { validateJsonSchema } from "./jsonSchema";

// TC-XP10-06: the subset of JSON Schema workflow.schema.json relies on.
const SCHEMA = {
  type: "object",
  required: ["id", "items"],
  additionalProperties: false,
  properties: {
    id: { type: "string", pattern: "^[a-z_]{3,8}$" },
    status: { type: "string", enum: ["draft", "published"] },
    note: { type: ["string", "null"], maxLength: 5 },
    count: { type: "integer", minimum: 1 },
    ratio: { type: "number" },
    items: { type: "array", minItems: 1, items: { $ref: "#/$defs/item" } },
    meta: { type: "object", additionalProperties: true },
  },
  $defs: {
    item: {
      type: "object",
      required: ["name"],
      additionalProperties: false,
      properties: { name: { type: "string", minLength: 1 }, kind: { enum: ["a", "b", null] } },
    },
  },
};

const VALID = { id: "wf_ok", status: "draft", note: null, count: 2, ratio: 2, items: [{ name: "x", kind: null }], meta: { any: 1 } };

describe("validateJsonSchema", () => {
  it("accepts a valid document", () => {
    expect(validateJsonSchema(VALID, SCHEMA)).toEqual([]);
  });

  it("reports type, required, pattern and enum errors with paths", () => {
    const errors = validateJsonSchema({ id: "No Caps!", status: "live", items: [] }, SCHEMA);
    expect(errors).toEqual([
      { path: "$.id", message: "must match ^[a-z_]{3,8}$" },
      { path: "$.status", message: 'must be one of "draft", "published"' },
      { path: "$.items", message: "must have at least 1 item(s)" },
    ]);
    expect(validateJsonSchema({ items: [{}] }, SCHEMA)).toEqual([
      { path: "$", message: 'is missing required "id"' },
      { path: "$.items[0]", message: 'is missing required "name"' },
    ]);
  });

  it("follows $ref, rejects additional properties and checks numbers", () => {
    const errors = validateJsonSchema(
      { ...VALID, extra: true, count: 0.5, note: "too long", items: [{ name: "", kind: "c", colour: 1 }] },
      SCHEMA
    );
    expect(errors.map((error) => `${error.path} ${error.message}`)).toEqual([
      "$.note must be at most 5 characters",
      "$.count must be integer, got number",
      "$.items[0].name must be at least 1 characters",
      '$.items[0].kind must be one of "a", "b", null',
      "$.items[0].colour is not allowed here",
      "$.extra is not allowed here",
    ]);
    expect(validateJsonSchema({ ...VALID, count: 0 }, SCHEMA)).toEqual([{ path: "$.count", message: "must be ≥ 1" }]);
  });

  it("treats integers as numbers and rejects the wrong root type", () => {
    expect(validateJsonSchema({ ...VALID, ratio: 3 }, SCHEMA)).toEqual([]);
    expect(validateJsonSchema([], SCHEMA)).toEqual([{ path: "$", message: "must be object, got array" }]);
  });
});
