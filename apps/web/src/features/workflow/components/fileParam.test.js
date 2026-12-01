import { describe, expect, it } from "vitest";
import { clearedFilePatch, fileMatchesAccept, selectedFilePatch } from "./fileParam";

const PARAM = { name: "templateId", nameParam: "templateName" };

describe("fileParam", () => {
  it("checks a file against the accepted extensions", () => {
    expect(fileMatchesAccept("brief.pptx", ".pptx,.potx")).toBe(true);
    expect(fileMatchesAccept("BRIEF.POTX", ".pptx,.potx")).toBe(true);
    expect(fileMatchesAccept("notes.pdf", ".pptx,.potx")).toBe(false);
    expect(fileMatchesAccept("anything.bin", "")).toBe(true);
  });

  it("keeps the uploaded file's id and name on the node", () => {
    expect(selectedFilePatch(PARAM, { id: "file_1", name: "brief.pptx" })).toEqual({
      templateId: "file_1",
      templateName: "brief.pptx",
    });
  });

  it("clears both when the file is removed", () => {
    expect(clearedFilePatch(PARAM)).toEqual({ templateId: "", templateName: "" });
  });

  it("works for a param with no display name", () => {
    expect(selectedFilePatch({ name: "fileId" }, { id: "file_1", name: "x" })).toEqual({ fileId: "file_1" });
    expect(clearedFilePatch({ name: "fileId" })).toEqual({ fileId: "" });
  });
});
