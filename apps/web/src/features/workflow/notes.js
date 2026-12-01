/**
 * Sticky notes: free text pinned to the canvas.
 *
 * Notes live in the graph's own `notes` list, beside `nodes` and `edges`,
 * never in `nodes`. That keeps them out of everything that reads nodes —
 * validation, step order, the run payload, required configs — without each of
 * those having to learn to skip them.
 */

export const NOTE_COLORS = ["yellow", "blue", "green", "pink", "purple"];

export const NOTE_DEFAULT = { w: 220, h: 140 };
export const NOTE_MIN = { w: 140, h: 72 };

export function noteId() {
  return `note_${Math.random().toString(36).slice(2, 9)}`;
}

export function createNote(pos, overrides = {}) {
  return {
    id: noteId(),
    x: Math.round(pos?.x ?? 200),
    y: Math.round(pos?.y ?? 200),
    w: NOTE_DEFAULT.w,
    h: NOTE_DEFAULT.h,
    text: "",
    color: NOTE_COLORS[0],
    ...overrides,
  };
}

/** A size no smaller than a note can be dragged down to. */
export function clampNoteSize(w, h) {
  return {
    w: Math.round(Math.max(NOTE_MIN.w, w)),
    h: Math.round(Math.max(NOTE_MIN.h, h)),
  };
}

/** Notes as stored, with anything missing or unknown filled in. */
export function normalizeNotes(notes) {
  if (!Array.isArray(notes)) return [];
  return notes
    .filter((note) => note && typeof note === "object" && note.id)
    .map((note) => ({
      ...note,
      x: Number.isFinite(note.x) ? note.x : 0,
      y: Number.isFinite(note.y) ? note.y : 0,
      ...clampNoteSize(
        Number.isFinite(note.w) ? note.w : NOTE_DEFAULT.w,
        Number.isFinite(note.h) ? note.h : NOTE_DEFAULT.h
      ),
      text: typeof note.text === "string" ? note.text : "",
      color: NOTE_COLORS.includes(note.color) ? note.color : NOTE_COLORS[0],
    }));
}

/** A graph as the editor holds it: always with a `notes` list. */
export function withNotes(graph) {
  return { ...graph, notes: normalizeNotes(graph?.notes) };
}
