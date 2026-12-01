import { describe, expect, it } from "vitest";
import { displayOutput, isViewableHtml, outputDocument } from "./runOutput";

describe("outputDocument", () => {
  it("finds the file a workflow produced", () => {
    const output = JSON.stringify({
      fileName: "brief.pptx",
      url: "/projects/p/files/file_1/content",
      sizeBytes: 100,
      slideCount: 1,
      warnings: ["slide1.Picture_2 still shows the template's picture"],
    });
    expect(outputDocument(output)).toEqual({
      fileName: "brief.pptx",
      url: "/projects/p/files/file_1/content",
      mimeType: "",
      sizeBytes: 100,
      slideCount: 1,
      warnings: ["slide1.Picture_2 still shows the template's picture"],
    });
  });

  it("has no link for an inline deck", () => {
    expect(outputDocument(JSON.stringify({ fileName: "a.pptx", base64: "AAAA" })).url).toBeNull();
  });

  it("a web page is viewable, a deck is not", () => {
    const map = outputDocument(
      JSON.stringify({ fileName: "map.html", url: "/projects/p/files/file_2/content", mimeType: "text/html" })
    );
    expect(isViewableHtml(map)).toBe(true);
    const deck = outputDocument(JSON.stringify({ fileName: "brief.pptx", url: "/x" }));
    expect(isViewableHtml(deck)).toBe(false);
    const htmlByName = outputDocument(JSON.stringify({ fileName: "report.HTML", url: "/x" }));
    expect(isViewableHtml(htmlByName)).toBe(true);
  });

  it("ignores other output", () => {
    expect(outputDocument("plain answer")).toBeNull();
    expect(outputDocument('{"status": "ok"}')).toBeNull();
    expect(outputDocument('{"fileName": "no link or bytes"}')).toBeNull();
    expect(outputDocument("{not json")).toBeNull();
    expect(outputDocument(null)).toBeNull();
  });
});

describe("displayOutput", () => {
  it("shortens base64", () => {
    const shown = displayOutput(JSON.stringify({ fileName: "a.pptx", base64: "A".repeat(5000) }));
    expect(shown.length).toBeLessThan(300);
    expect(shown).toContain("5000 characters");
  });

  it("leaves everything else as it was", () => {
    expect(displayOutput("plain answer")).toBe("plain answer");
    expect(displayOutput('{"status":"ok"}')).toBe('{"status":"ok"}');
  });
});
