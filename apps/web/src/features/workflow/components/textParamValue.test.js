import { describe, expect, it } from "vitest";
import { textParamValue } from "./textParamValue";

// TC-XP3-03: an object param is shown as JSON, never "[object Object]".
describe("textParamValue", () => {
  it("formats objects as JSON and passes strings through", () => {
    expect(textParamValue({ type: "object", required: ["a"] })).toBe(
      '{\n  "type": "object",\n  "required": [\n    "a"\n  ]\n}'
    );
    expect(textParamValue(["x"])).toBe('[\n  "x"\n]');
    expect(textParamValue("Answer: {input}")).toBe("Answer: {input}");
    expect(textParamValue(undefined)).toBe("");
    expect(textParamValue(null)).toBe("");
    expect(textParamValue(3)).toBe(3);
  });
});
