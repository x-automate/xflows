"""The delegations map: report rows pinned on a world map, as one HTML page (VP-7).

Modelled on the JRC's INFORM Warning Tool: countries shaded by a risk score in
its classes, one pin per country carrying the report's own row labels, the
detail of every row a click away, pan and zoom — and **nothing fetched when
the page opens**: chat artifacts render in a sandboxed frame and a deployment
may not reach a tile server. The country outlines come from the bundled
Natural Earth 1:110m borders (``assets/maps/countries-110m.json``, world-atlas
2.0.2, public domain), projected here to Web Mercator and written as SVG.

The node is data-driven: the workflow resolves each delegation to a country
(with the ``country`` filter) and hands over rows of
``{iso3, label, colour, detail[]}``. Everything the rows carry is untrusted
text: it travels to the page as JSON in a ``<script type="application/json">``
block with ``</`` escaped, and is written with ``textContent`` only, never as
markup. A row whose country the map cannot place is listed rather than
guessed onto the map.
"""

from __future__ import annotations

import html
import json
import math
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from .countries import iso2_of, iso3_by_numeric, pin_points_table, resolve_country_data, uncoded_feature_name

#: The bundled borders. Read once per process.
WORLD_PATH = Path(__file__).resolve().parent / "assets" / "maps" / "countries-110m.json"

#: SVG width, in user units, for the full 360 degrees of longitude.
MAP_WIDTH = 1000.0
#: The latitudes the map shows. Web Mercator runs to infinity at the poles, so
#: the frame stops short of them, as the INFORM tool's does.
LAT_TOP = 80.0
LAT_BOTTOM = -57.0
#: Antarctica sends no delegations and would fill the bottom of the frame.
_SKIPPED_FEATURES = frozenset({"010"})

#: A country with no score, and every country when shading is off entirely.
NO_DATA_FILL = "#E6E6E6"
UNSHADED_FILL = "#EFE6DC"

#: The INFORM tool's five classes: (upper bound, Arabic label, range, fill).
DEFAULT_CLASSES: tuple[tuple[float, str, str, str], ...] = (
    (2.0, "منخفض جداً", "0 - 2.0", "#FDE2C8"),
    (4.0, "منخفض", "2.1 - 4.0", "#FCC79A"),
    (6.0, "متوسط", "4.1 - 6.0", "#F9A85C"),
    (8.0, "مرتفع", "6.1 - 8.0", "#F7921E"),
    (10.0, "مرتفع جداً", "8.1 - 10.0", "#D97B1C"),
)

#: A pin whose rows carry more than one colour, and what it is called.
DEFAULT_MIXED_COLOUR = "#334155"
MIXED_LABEL = "حالات مختلفة"

DEFAULT_TITLE = "خريطة الوفود المشاركة"
DEFAULT_CAPTION = (
    "تلوين الدول: مؤشر INFORM للمخاطر من مركز البحوث المشترك للمفوضية الأوروبية. "
    "يقيس مخاطر الأزمات الإنسانية والكوارث، وليس تقييماً أمنياً."
)
UNSHADED_CAPTION = "تعذّر الحصول على درجات المخاطر، فلم تُلوَّن الدول."

#: A pin lists at most this many labels or ranges, then an ellipsis; the side
#: panel always has every one of them.
MAX_LABEL_SEGMENTS = 3
#: What a pin shows when none of its rows carries a label.
NO_SEQUENCE_LABEL = "•"


class DelegationsMapError(ValueError):
    """A map that cannot be built, phrased for the person who asked for it."""


@dataclass(frozen=True, slots=True)
class _Shape:
    iso3: str
    name: str
    path: str
    #: Centroid of the largest outline, in SVG units: the default pin point.
    anchor: tuple[float, float]


@dataclass(slots=True)
class RenderedMap:
    html: str
    #: The ISO3 codes that got a pin.
    placed: list[str] = field(default_factory=list)
    #: Country labels that could not be placed.
    unplaced: list[str] = field(default_factory=list)
    pins: int = 0


# ------------------------------------------------------------- geometry


def project(lon: float, lat: float) -> tuple[float, float]:
    """Web Mercator, scaled so 360 degrees of longitude span ``MAP_WIDTH``."""
    lat = max(min(lat, 85.0), -85.0)
    x = (lon + 180.0) / 360.0 * MAP_WIDTH
    y = MAP_WIDTH / 2 - MAP_WIDTH / (2 * math.pi) * math.log(math.tan(math.pi / 4 + math.radians(lat) / 2))
    return x, y


def view_box() -> tuple[float, float, float, float]:
    _x, top = project(0.0, LAT_TOP)
    _x, bottom = project(0.0, LAT_BOTTOM)
    return 0.0, top, MAP_WIDTH, bottom - top


@lru_cache(maxsize=1)
def world() -> tuple[_Shape, ...]:
    """Every bundled country outline, decoded from TopoJSON and projected."""
    topology = json.loads(WORLD_PATH.read_text(encoding="utf-8"))
    (sx, sy), (tx, ty) = topology["transform"]["scale"], topology["transform"]["translate"]
    arcs: list[list[tuple[float, float]]] = []
    for arc in topology["arcs"]:
        x = y = 0
        points = []
        for dx, dy in arc:
            x += dx
            y += dy
            points.append(project(x * sx + tx, y * sy + ty))
        arcs.append(points)

    shapes: list[_Shape] = []
    for geometry in topology["objects"]["countries"]["geometries"]:
        numeric = geometry.get("id")
        name = str(geometry.get("properties", {}).get("name") or "")
        if numeric in _SKIPPED_FEATURES:
            continue
        iso3 = iso3_by_numeric(str(numeric)) if numeric else uncoded_feature_name(name)
        if not iso3:
            continue
        polygons = [geometry["arcs"]] if geometry["type"] == "Polygon" else geometry["arcs"]
        rings = [_ring(indices, arcs) for polygon in polygons for indices in polygon]
        outer = [_ring(polygon[0], arcs) for polygon in polygons]
        largest = max(outer, key=lambda ring: abs(_area(ring)))
        shapes.append(_Shape(iso3=iso3, name=name, path=_path(rings), anchor=_centroid(largest)))
    return tuple(shapes)


def _ring(indices: list[int], arcs: list[list[tuple[float, float]]]) -> list[tuple[float, float]]:
    points: list[tuple[float, float]] = []
    for index in indices:
        arc = arcs[index] if index >= 0 else arcs[~index][::-1]
        points.extend(arc[1:] if points else arc)
    return points


def _path(rings: list[list[tuple[float, float]]]) -> str:
    """SVG path data, one decimal place, broken wherever a ring jumps the frame."""
    parts: list[str] = []
    for ring in rings:
        previous: tuple[float, float] | None = None
        command = "M"
        for x, y in ring:
            point = (round(x, 1), round(y, 1))
            if point == previous:
                continue
            if previous is not None and abs(point[0] - previous[0]) > MAP_WIDTH / 2:
                command = "M"
            parts.append(f"{command}{point[0]:g},{point[1]:g}")
            command = "L"
            previous = point
        parts.append("Z")
    return "".join(parts)


def _area(ring: list[tuple[float, float]]) -> float:
    return sum(
        x0 * y1 - x1 * y0 for (x0, y0), (x1, y1) in zip(ring, ring[1:] + ring[:1], strict=True)
    ) / 2


def _centroid(ring: list[tuple[float, float]]) -> tuple[float, float]:
    area = _area(ring)
    if abs(area) < 1e-9:
        xs, ys = zip(*ring, strict=True)
        return sum(xs) / len(xs), sum(ys) / len(ys)
    cx = cy = 0.0
    for (x0, y0), (x1, y1) in zip(ring, ring[1:] + ring[:1], strict=True):
        cross = x0 * y1 - x1 * y0
        cx += (x0 + x1) * cross
        cy += (y0 + y1) * cross
    return cx / (6 * area), cy / (6 * area)


@lru_cache(maxsize=None)
def pin_point(iso3: str) -> tuple[float, float] | None:
    """Where a country's pin goes, in SVG units, or None when the map cannot place it."""
    manual = pin_points_table().get(iso3)
    if manual is not None:
        return project(manual[0], manual[1])
    for shape in world():
        if shape.iso3 == iso3 and not uncoded_feature_name(shape.name):
            return shape.anchor
    for shape in world():
        if shape.iso3 == iso3:
            return shape.anchor
    return None


def _score_class(score: float | None, classes: tuple[tuple[float, str, str, str], ...]) -> int | None:
    if score is None:
        return None
    for index, (upper, _label, _span, _fill) in enumerate(classes):
        if score <= upper:
            return index
    return len(classes) - 1


# ------------------------------------------------------------- building


def _sequence_key(label: str) -> tuple[int, int, str]:
    if not label:
        return (2, 0, "")
    if label.isdigit():
        return (0, int(label), label)
    return (1, 0, label)


def pin_label(labels: list[str]) -> str:
    """The labels a pin shows: "3", "3,7", "4-6,9" — three or more consecutive
    numbers collapse into a range, and the label stops after
    ``MAX_LABEL_SEGMENTS`` pieces so a pin stays readable."""
    ordered = sorted({label for label in labels if label}, key=_sequence_key)
    if not ordered:
        return NO_SEQUENCE_LABEL
    segments: list[str] = []
    run: list[int] = []

    def flush() -> None:
        if len(run) >= 3:
            segments.append(f"{run[0]}-{run[-1]}")
        else:
            segments.extend(str(number) for number in run)
        run.clear()

    for label in ordered:
        if label.isdigit():
            number = int(label)
            if run and number != run[-1] + 1:
                flush()
            run.append(number)
        else:
            flush()
            segments.append(label)
    flush()
    if len(segments) > MAX_LABEL_SEGMENTS:
        return ",".join(segments[:MAX_LABEL_SEGMENTS]) + "…"
    return ",".join(segments)


def _validated_rows(raw: Any) -> list[dict[str, Any]]:
    if raw in (None, ""):
        raise DelegationsMapError("data is required: the rows to pin, [{iso3, label, colour, detail[]}]")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError as error:
            raise DelegationsMapError(f"data is not valid JSON ({error})") from error
    if not isinstance(raw, list) or not raw:
        raise DelegationsMapError("data must be a list of rows, [{iso3, label, colour, detail[]}]")
    rows: list[dict[str, Any]] = []
    for index, row in enumerate(raw):
        if not isinstance(row, dict):
            raise DelegationsMapError(f"data.{index} must be an object")
        iso3 = str(row.get("iso3") or "").strip().upper()
        if len(iso3) != 3 or not iso3.isalpha():
            raise DelegationsMapError(f'data.{index}.iso3 must be a three-letter code, e.g. "ARE"')
        detail = row.get("detail") or []
        if not isinstance(detail, list):
            raise DelegationsMapError(f"data.{index}.detail must be a list of lines")
        rows.append(
            {
                "iso3": iso3,
                "label": str(row.get("label") or ""),
                "colour": str(row.get("colour") or "").strip(),
                "detail": [" ".join(str(line).split()) for line in detail],
            }
        )
    return rows


def _validated_shade(raw: Any) -> dict[str, float] | None:
    if raw in (None, ""):
        return None
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError as error:
            raise DelegationsMapError(f"shade is not valid JSON ({error})") from error
    if not isinstance(raw, dict):
        raise DelegationsMapError("shade must be an object of iso3 to score, or null")
    shade: dict[str, float] = {}
    for iso3, score in raw.items():
        try:
            shade[str(iso3).strip().upper()] = float(score)
        except (TypeError, ValueError) as error:
            raise DelegationsMapError(f'shade["{iso3}"] must be a number, got {score!r}') from error
    return shade


def _validated_classes(raw: Any) -> tuple[tuple[float, str, str, str], ...]:
    if raw in (None, ""):
        return DEFAULT_CLASSES
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError as error:
            raise DelegationsMapError(f"classes is not valid JSON ({error})") from error
    if not isinstance(raw, list) or len(raw) < 2:
        raise DelegationsMapError("classes must be a list of at least two [upper, label, range, fill]")
    classes = []
    for index, entry in enumerate(raw):
        if not isinstance(entry, (list, tuple)) or len(entry) != 4:
            raise DelegationsMapError(f"classes.{index} must be [upper, label, range, fill]")
        upper, label, span, fill = entry
        try:
            classes.append((float(upper), str(label), str(span), str(fill)))
        except (TypeError, ValueError) as error:
            raise DelegationsMapError(f"classes.{index}: upper must be a number") from error
    return tuple(classes)


def _validated_unplaced(raw: Any) -> list[dict[str, str]]:
    if raw in (None, ""):
        return []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError as error:
            raise DelegationsMapError(f"unplaced is not valid JSON ({error})") from error
    if not isinstance(raw, list):
        raise DelegationsMapError("unplaced must be a list of {name, note}")
    entries = []
    for index, entry in enumerate(raw):
        if isinstance(entry, str):
            entries.append({"name": " ".join(entry.split()), "note": ""})
        elif isinstance(entry, dict):
            entries.append(
                {
                    "name": " ".join(str(entry.get("name") or "").split()),
                    "note": " ".join(str(entry.get("note") or "").split()),
                }
            )
        else:
            raise DelegationsMapError(f"unplaced.{index} must be a name or an object")
    return entries


def build_map(request: dict[str, Any]) -> dict[str, Any]:
    """Group the rows by country and render the page.

    Returns ``{"html", "placed", "unplaced", "pins"}``. A row whose ``iso3``
    has no position on the map moves to ``unplaced`` automatically — the map
    never guesses a position, and the workflow can correct one by passing an
    ISO code the map knows (``pin_points_table`` covers the states the borders
    do not draw).
    """
    rows = _validated_rows(request.get("data"))
    shade = _validated_shade(request.get("shade"))
    classes = _validated_classes(request.get("classes"))
    unplaced = _validated_unplaced(request.get("unplaced"))
    mixed = str(request.get("mixedColour") or DEFAULT_MIXED_COLOUR).strip()
    title = " ".join(str(request.get("title") or DEFAULT_TITLE).split()) or DEFAULT_TITLE
    caption = " ".join(str(request.get("caption") or "").split())
    if request.get("shade") in (None, "") and not caption:
        caption = UNSHADED_CAPTION

    by_iso3: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        if pin_point(row["iso3"]) is None:
            unplaced.append(
                {"name": row["label"] or row["iso3"], "note": f"the map has no position for {row['iso3']}"}
            )
            continue
        by_iso3.setdefault(row["iso3"], []).append(row)

    pins = []
    for iso3, group in sorted(by_iso3.items(), key=lambda item: -len(item[1])):
        colours = {row["colour"] for row in group if row["colour"]}
        colour = colours.pop() if len(colours) == 1 else (mixed if colours else DEFAULT_MIXED_COLOUR)
        ordered = sorted(group, key=lambda row: _sequence_key(row["label"]))
        x, y = pin_point(iso3) or (0.0, 0.0)
        pins.append(
            {
                "iso3": iso3,
                "label": pin_label([row["label"] for row in group]),
                "x": round(x, 1),
                "y": round(y, 1),
                "colour": colour,
                "mixed": len({row["colour"] for row in group if row["colour"]}) > 1,
                "entries": [{"label": row["label"], "detail": row["detail"]} for row in ordered],
            }
        )

    html_page, placed = _page(
        title=title,
        caption=caption,
        pins=pins,
        unplaced=unplaced,
        shade=shade,
        classes=classes,
        total=len(rows),
    )
    return {
        "html": html_page,
        "placed": placed,
        "unplaced": [entry["name"] for entry in unplaced],
        "pins": len(pins),
    }


def _page(
    *,
    title: str,
    caption: str,
    pins: list[dict[str, Any]],
    unplaced: list[dict[str, str]],
    shade: dict[str, float] | None,
    classes: tuple[tuple[float, str, str, str], ...],
    total: int,
) -> tuple[str, list[str]]:
    shaded = shade is not None
    countries: dict[str, dict[str, Any]] = {}
    paths: list[str] = []
    pinned = {pin["iso3"] for pin in pins}
    for shape in world():
        score = shade.get(shape.iso3) if shade is not None else None
        index = _score_class(score, classes)
        if not shaded:
            fill = UNSHADED_FILL
        elif index is None:
            fill = NO_DATA_FILL
        else:
            fill = classes[index][3]
        data = resolve_country_data(shape.iso3)
        countries.setdefault(
            shape.iso3,
            {
                "name": (data or {}).get("name") or shape.name,
                "nameAr": (data or {}).get("nameAr") or "",
                "iso2": iso2_of(shape.iso3),
                "score": score,
                "pinned": shape.iso3 in pinned,
            },
        )
        css = "country has-delegation" if shape.iso3 in pinned else "country"
        paths.append(
            f'<path class="{css}" data-iso="{html.escape(shape.iso3)}" fill="{fill}" d="{shape.path}"/>'
        )

    payload = json.dumps(
        {
            "countries": countries,
            "pins": pins,
            "unplaced": unplaced,
            "classes": [
                {"label": label, "range": span, "fill": fill} for _upper, label, span, fill in classes
            ],
            "shaded": shaded,
            "total": total,
            "mixed": {"label": MIXED_LABEL},
        },
        ensure_ascii=False,
    ).replace("</", "<\\/")

    vx, vy, vw, vh = view_box()
    legend = "".join(
        f'<div class="band"><span></span><i style="background:{html.escape(fill)}"></i></div>'
        for _upper, _label, _span, fill in classes
    )
    legend_labels = json.dumps(
        [{"label": label, "range": span} for _upper, label, span, _fill in classes], ensure_ascii=False
    ).replace("</", "<\\/")
    page = _TEMPLATE
    for token, value in (
        ("__TITLE__", html.escape(title)),
        ("__LEGEND__", legend if shaded else ""),
        ("__LEGEND_LABELS__", legend_labels),
        ("__CAPTION__", html.escape(caption)),
        ("__VIEWBOX__", f"{vx:g} {vy:.1f} {vw:g} {vh:.1f}"),
        ("__PATHS__", "".join(paths)),
        ("__PAYLOAD__", payload),
    ):
        page = page.replace(token, value)
    return page, sorted(pinned)


# ---------------------------------------------------------------- the page
# Tokens (__X__) are replaced above; the braces stay literal, so no format
# escaping is needed. The payload is the only data on the page: every text the
# rows carried is written with textContent, never as markup.

_TEMPLATE = """<!doctype html>
<html lang="ar" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
  :root { --ink:#1f2933; --muted:#5f6b76; --line:#e3e3e3; --sea:#ffffff; }
  * { box-sizing:border-box; }
  body { margin:0; font-family:"29LT Bukra","Segoe UI",Tahoma,Arial,sans-serif; color:var(--ink); background:#fafafa; }
  header { padding:16px 18px 6px; }
  h1 { margin:0; font-size:18px; }
  .legend { display:flex; gap:14px; padding:8px 18px 0; flex-wrap:wrap; }
  .band { flex:1 1 140px; text-align:center; font-size:12px; }
  .band span { display:block; }
  .band i { display:block; height:10px; border-radius:6px; margin-top:6px; }
  .caveat { padding:6px 18px 10px; font-size:11px; color:var(--muted); }
  main { display:flex; gap:12px; padding:0 12px 12px; align-items:flex-start; }
  .stage { position:relative; flex:1 1 auto; min-width:0; background:var(--sea);
           border:1px solid var(--line); border-radius:10px; overflow:hidden; }
  svg { display:block; width:100%; height:auto; cursor:grab; touch-action:none; }
  svg.dragging { cursor:grabbing; }
  .country { stroke:#ffffff; stroke-width:.4; vector-effect:non-scaling-stroke; }
  .country:hover { stroke:#7a3b0c; stroke-width:1.2; }
  .has-delegation { stroke:#b4441c; stroke-width:.8; }
  .pin { cursor:pointer; }
  .pin circle { stroke:#7a1d12; stroke-width:1.2; vector-effect:non-scaling-stroke; }
  .pin.active circle { stroke:#000; stroke-width:2.4; }
  .pin text { font-size:10px; font-weight:700; text-anchor:middle; pointer-events:none;
              font-family:"Segoe UI",Tahoma,Arial,sans-serif; direction:ltr; unicode-bidi:plaintext; }
  .zoom { position:absolute; left:12px; top:12px; display:flex; flex-direction:column; gap:8px; }
  .zoom button, .pan button { width:36px; height:36px; font-size:18px; border:1px solid #cfcfcf;
                  border-radius:6px; background:#f1f1f1; cursor:pointer; padding:0; line-height:1; }
  .zoom button:hover, .pan button:hover { background:#e4e4e4; }
  .pan { position:absolute; left:12px; bottom:12px; display:grid; grid-template-columns:repeat(3,36px);
          grid-template-rows:repeat(3,36px); gap:4px; }
  .pan .n { grid-column:2; grid-row:1; } .pan .w { grid-column:1; grid-row:2; }
  .pan .e { grid-column:3; grid-row:2; } .pan .s { grid-column:2; grid-row:3; }
  .hint { position:absolute; right:12px; bottom:10px; font-size:11px; color:var(--muted);
           background:rgba(255,255,255,.85); padding:3px 8px; border-radius:6px; pointer-events:none; }
  .stage:focus { outline:2px solid #0f6b78; outline-offset:2px; }
  .nav { display:flex; align-items:center; gap:8px; margin:0 0 10px; flex-wrap:wrap; }
  .nav button { border:1px solid #cfcfcf; background:#f1f1f1; border-radius:6px; padding:4px 10px;
                 cursor:pointer; font:inherit; font-size:12px; }
  .nav button:disabled { opacity:.45; cursor:default; }
  .nav .where { color:var(--muted); font-size:12px; }
  aside { flex:0 0 330px; background:#ffffff; border:1px solid var(--line); border-radius:10px;
           padding:12px; overflow:auto; max-height:80vh; font-size:13px; }
  aside h2 { font-size:15px; margin:0 0 6px; }
  .card { border-top:1px solid var(--line); padding:10px 0; }
  .card .name { font-weight:700; }
  .seq { display:inline-block; min-width:22px; padding:1px 6px; margin:0 0 0 6px; border-radius:11px;
          background:#1f2933; color:#fff; font-size:11px; font-weight:700; text-align:center; direction:ltr; }
  .index { list-style:none; margin:6px 0 12px; padding:0; }
  .index li { display:flex; align-items:baseline; gap:2px; padding:4px 0; border-top:1px solid var(--line); }
  .index li.go { cursor:pointer; }
  .index li.go:hover { background:#f4f4f4; }
  .index .who { min-width:0; }
  dl { display:grid; grid-template-columns:auto 1fr; gap:3px 10px; margin:8px 0 0; font-size:12px; }
  dt { color:var(--muted); }
  dd { margin:0; }
  .offmap { margin-top:10px; font-size:12px; color:var(--muted); }
</style>
</head>
<body>
<header>
  <h1>__TITLE__</h1>
</header>
<div class="legend" id="legend">__LEGEND__</div>
<div class="caveat">__CAPTION__</div>
<main>
  <div class="stage" id="stage" tabindex="0">
    <svg id="map" viewBox="__VIEWBOX__" role="img" aria-label="__TITLE__">__PATHS__</svg>
    <div class="zoom">
      <button id="zin" title="تكبير">+</button>
      <button id="zout" title="تصغير">−</button>
      <button id="zreset" title="إعادة">0</button>
    </div>
    <div class="pan">
      <button class="n" id="pn" title="أعلى">↑</button>
      <button class="w" id="pw" title="يسار">←</button>
      <button class="e" id="pe" title="يمين">→</button>
      <button class="s" id="ps" title="أسفل">↓</button>
    </div>
    <div class="hint">اسحب للتحريك · عجلة الفأرة للتكبير · 0 للإعادة</div>
  </div>
  <aside id="panel">
    <h2 id="panel-title"></h2>
    <div id="panel-body"></div>
  </aside>
</main>
<script type="application/json" id="map-data">__PAYLOAD__</script>
<script>
"use strict";
var DATA = JSON.parse(document.getElementById("map-data").textContent);
var svg = document.getElementById("map");
var stage = document.getElementById("stage");
var HOME = svg.viewBox.baseVal;
var view = { x: HOME.x, y: HOME.y, w: HOME.width, h: HOME.height };

function apply() {
  svg.setAttribute("viewBox", view.x + " " + view.y + " " + view.w + " " + view.h);
}
function zoom(factor, cx, cy) {
  var w = Math.min(Math.max(view.w * factor, HOME.width / 40), HOME.width * 1.2);
  var scale = w / view.w;
  cx = cx === undefined ? view.x + view.w / 2 : cx;
  cy = cy === undefined ? view.y + view.h / 2 : cy;
  view.x = cx - (cx - view.x) * scale;
  view.y = cy - (cy - view.y) * scale;
  view.w = w;
  view.h = view.h * scale;
  apply();
}
function pan(dx, dy) {
  view.x = Math.min(Math.max(view.x + dx, -MAP_W), HOME.width + MAP_W);
  view.y = Math.min(Math.max(view.y + dy, -MAP_H), HOME.height + MAP_H);
  apply();
}
var MAP_W = HOME.width / 2, MAP_H = HOME.height / 2;
document.getElementById("zin").onclick = function () { zoom(0.8); };
document.getElementById("zout").onclick = function () { zoom(1.25); };
document.getElementById("zreset").onclick = function () { view = { x: HOME.x, y: HOME.y, w: HOME.width, h: HOME.height }; apply(); };
document.getElementById("pn").onclick = function () { pan(0, -view.h * 0.2); };
document.getElementById("ps").onclick = function () { pan(0, view.h * 0.2); };
document.getElementById("pw").onclick = function () { pan(-view.w * 0.2, 0); };
document.getElementById("pe").onclick = function () { pan(view.w * 0.2, 0); };
stage.addEventListener("keydown", function (event) {
  var key = event.key;
  if (key === "+" || key === "=") { zoom(0.8); event.preventDefault(); }
  else if (key === "-") { zoom(1.25); event.preventDefault(); }
  else if (key === "0") { document.getElementById("zreset").onclick(); event.preventDefault(); }
  else if (key === "ArrowUp") { pan(0, -view.h * 0.2); event.preventDefault(); }
  else if (key === "ArrowDown") { pan(0, view.h * 0.2); event.preventDefault(); }
  else if (key === "ArrowLeft") { pan(-view.w * 0.2, 0); event.preventDefault(); }
  else if (key === "ArrowRight") { pan(view.w * 0.2, 0); event.preventDefault(); }
});
stage.addEventListener("wheel", function (event) {
  event.preventDefault();
  var point = svgPoint(event);
  zoom(event.deltaY < 0 ? 0.85 : 1.18, point.x, point.y);
}, { passive: false });
var drag = null;
svg.addEventListener("pointerdown", function (event) { drag = { x: event.clientX, y: event.clientY }; svg.classList.add("dragging"); });
window.addEventListener("pointermove", function (event) {
  if (!drag) return;
  var scale = view.w / svg.getBoundingClientRect().width;
  pan(-(event.clientX - drag.x) * scale, -(event.clientY - drag.y) * scale);
  drag = { x: event.clientX, y: event.clientY };
});
window.addEventListener("pointerup", function () { drag = null; svg.classList.remove("dragging"); });
function svgPoint(event) {
  var box = svg.getBoundingClientRect();
  return { x: view.x + (event.clientX - box.left) / box.width * view.w,
           y: view.y + (event.clientY - box.top) / box.height * view.h };
}

/* Legend */
var legend = document.getElementById("legend");
DATA.classes.forEach(function (band, index) {
  var holder = legend.children[index];
  if (holder) {
    var label = holder.querySelector("span");
    label.textContent = band.label + " (" + band.range + ")";
  }
});

/* Pins, drawn over the countries */
var SVG_NS = "http://www.w3.org/2000/svg";
var active = null;
DATA.pins.forEach(function (pin) {
  var group = document.createElementNS(SVG_NS, "g");
  group.setAttribute("class", "pin");
  group.dataset.iso = pin.iso3;
  var dot = document.createElementNS(SVG_NS, "circle");
  dot.setAttribute("cx", pin.x); dot.setAttribute("cy", pin.y); dot.setAttribute("r", 5);
  dot.setAttribute("fill", pin.colour);
  var text = document.createElementNS(SVG_NS, "text");
  text.setAttribute("x", pin.x); text.setAttribute("y", pin.y - 9);
  text.textContent = pin.label;
  group.appendChild(dot); group.appendChild(text);
  group.addEventListener("click", function (event) { event.stopPropagation(); activatePin(pin, group); });
  svg.appendChild(group);
  pin._group = group;
});
svg.addEventListener("click", function () { showCountries(); });

/* Side panel */
var panelTitle = document.getElementById("panel-title");
var panelBody = document.getElementById("panel-body");
function clear(node) { while (node.firstChild) node.removeChild(node.firstChild); }
function card(label, colour, entries) {
  var holder = document.createElement("div");
  holder.className = "card";
  var name = document.createElement("div");
  name.className = "name";
  var dot = document.createElement("i");
  dot.className = "dot"; dot.style.background = colour || "#999";
  name.appendChild(dot);
  var seq = document.createElement("span"); seq.className = "seq"; seq.textContent = label || "•";
  name.appendChild(seq);
  holder.appendChild(name);
  entries.forEach(function (entry) {
    var list = document.createElement("dl");
    (entry.detail || []).forEach(function (line, index) {
      var term = document.createElement(index % 2 ? "dd" : "dt");
      term.textContent = line;
      list.appendChild(term);
    });
    holder.appendChild(list);
  });
  return holder;
}
function activatePin(pin, group) {
  if (active) active.classList.remove("active");
  active = group || pin._group || null;
  if (active) active.classList.add("active");
  panelTitle.textContent = countryName(pin.iso3);
  clear(panelBody);
  pin.entries.forEach(function (entry) { panelBody.appendChild(card(entry.label, pin.colour, [entry])); });
  var unplacedNote = document.createElement("div");
  panelBody.appendChild(unplacedNote);
}
function countryName(iso3) {
  var country = DATA.countries[iso3] || {};
  return country.nameAr || country.name || iso3;
}
function showCountries() {
  if (active) active.classList.remove("active");
  active = null;
  panelTitle.textContent = "الدول المشاركة (" + DATA.total + ")";
  clear(panelBody);
  var list = document.createElement("ul");
  list.className = "index";
  DATA.pins.forEach(function (pin) {
    var item = document.createElement("li");
    item.className = "go";
    var who = document.createElement("span");
    who.className = "who";
    who.textContent = countryName(pin.iso3) + " · " + pin.entries.length;
    var seq = document.createElement("span"); seq.className = "seq"; seq.textContent = pin.label;
    item.appendChild(seq); item.appendChild(who);
    item.addEventListener("click", function () { activatePin(pin); flyTo(pin); });
    list.appendChild(item);
  });
  panelBody.appendChild(list);
  if (DATA.unplaced.length) {
    var off = document.createElement("div");
    off.className = "offmap";
    var heading = document.createElement("div");
    heading.textContent = "خارج الخريطة";
    off.appendChild(heading);
    DATA.unplaced.forEach(function (entry) {
      var line = document.createElement("div");
      line.textContent = entry.name + (entry.note ? " — " + entry.note : "");
      off.appendChild(line);
    });
    panelBody.appendChild(off);
  }
}
function flyTo(pin) {
  var w = HOME.width / 6, h = HOME.height / 6;
  view = { x: pin.x - w / 2, y: pin.y - h / 2, w: w, h: h };
  apply();
}
var position = -1;
document.addEventListener("keydown", function (event) {
  if (event.key !== "PageDown" && event.key !== "PageUp") return;
  if (!DATA.pins.length) return;
  position = event.key === "PageDown"
    ? (position + 1) % DATA.pins.length
    : (position - 1 + DATA.pins.length) % DATA.pins.length;
  var pin = DATA.pins[position];
  activatePin(pin); flyTo(pin);
  event.preventDefault();
});
showCountries();
</script>
</body>
</html>
"""
