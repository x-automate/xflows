import { describe, expect, it } from "vitest";
import {
  COLLECTION_PATTERN,
  KNOWLEDGE_ACCEPT,
  checkKnowledgeFile,
  contentTypeFor,
  formatBytes,
  isBinaryDocument,
} from "./knowledgeFiles";

// TC-XP6-09: the Knowledge tab refuses what the API would refuse.
describe("knowledge files", () => {
  it("accepts text documents and maps content types", () => {
    expect(checkKnowledgeFile({ name: "incidents.MD", size: 1200 })).toEqual({ ok: true });
    expect(contentTypeFor("incidents.md")).toBe("text/markdown");
    expect(contentTypeFor("scores.csv")).toBe("text/csv");
    expect(contentTypeFor("data.json")).toBe("application/json");
    expect(contentTypeFor("notes.txt")).toBe("text/plain");
  });

  it("accepts PDF, DOCX and PPTX, which are sent as raw bytes", () => {
    for (const name of ["brief.pdf", "Report.DOCX", "deck.pptx"]) {
      expect(checkKnowledgeFile({ name, size: 15 * 1024 * 1024 })).toEqual({ ok: true });
      expect(isBinaryDocument(name)).toBe(true);
    }
    expect(isBinaryDocument("notes.md")).toBe(false);
    expect(KNOWLEDGE_ACCEPT).toContain(".pdf");
  });

  it("refuses other formats and files over the limit for their kind", () => {
    expect(checkKnowledgeFile({ name: "noextension", size: 10 }).ok).toBe(false);
    expect(checkKnowledgeFile({ name: "photo.png", size: 10 }).reason).toMatch(/supported files are .*\.pdf/);
    expect(checkKnowledgeFile({ name: "old.doc", size: 10 }).reason).toMatch(/Save it as DOCX/);
    expect(checkKnowledgeFile({ name: "old.ppt", size: 10 }).reason).toMatch(/Save it as PPTX/);
    expect(checkKnowledgeFile({ name: "big.txt", size: 2 * 1024 * 1024 + 1 }).reason).toBe(
      "big.txt: 2.0 MB is over the 2 MB limit."
    );
    expect(checkKnowledgeFile({ name: "big.pdf", size: 20 * 1024 * 1024 + 1 }).reason).toBe(
      "big.pdf: 20.0 MB is over the 20 MB limit."
    );
  });

  it("formats sizes and validates collection names", () => {
    expect([formatBytes(512), formatBytes(2048), formatBytes(3 * 1024 * 1024), formatBytes(-1)]).toEqual([
      "512 B",
      "2.0 KB",
      "3.0 MB",
      "—",
    ]);
    expect(COLLECTION_PATTERN.test("traffic")).toBe(true);
    expect(COLLECTION_PATTERN.test("no spaces")).toBe(false);
  });
});
