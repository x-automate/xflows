import { describe, expect, it } from "vitest";
import {
  NOTE_COLORS,
  NOTE_DEFAULT,
  NOTE_MIN,
  clampNoteSize,
  createNote,
  normalizeNotes,
  withNotes,
} from "./notes";

describe("sticky notes", () => {
  it("creates an empty yellow note at the given spot", () => {
    const note = createNote({ x: 10.4, y: 20.6 });
    expect(note).toMatchObject({
      x: 10,
      y: 21,
      w: NOTE_DEFAULT.w,
      h: NOTE_DEFAULT.h,
      text: "",
      color: "yellow",
    });
    expect(note.id).toMatch(/^note_/);
  });

  it("never shrinks a note below its minimum size", () => {
    expect(clampNoteSize(10, 10)).toEqual(NOTE_MIN);
    expect(clampNoteSize(300.2, 200.7)).toEqual({ w: 300, h: 201 });
  });

  it("fills in what an older or hand-edited graph left out", () => {
    const [note] = normalizeNotes([{ id: "a", text: 5, color: "teal" }]);
    expect(note).toMatchObject({
      id: "a",
      x: 0,
      y: 0,
      w: NOTE_DEFAULT.w,
      h: NOTE_DEFAULT.h,
      text: "",
      color: NOTE_COLORS[0],
    });
  });

  it("drops entries that are not notes", () => {
    expect(normalizeNotes([null, "x", {}, { id: "ok" }]).map((n) => n.id)).toEqual(["ok"]);
    expect(normalizeNotes(undefined)).toEqual([]);
  });

  it("gives a graph saved before notes existed an empty list", () => {
    const graph = withNotes({ nodes: [{ id: "n1" }], edges: [] });
    expect(graph.notes).toEqual([]);
    expect(graph.nodes).toEqual([{ id: "n1" }]);
  });
});
