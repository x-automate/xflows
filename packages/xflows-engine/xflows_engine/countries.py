"""Country names as an attendance sheet writes them, resolved to ISO codes (VP-6).

The data is vendored in ``assets/countries.json``: Natural Earth country names
with ISO3/ISO2 codes, English and Arabic names and aliases, pin points for the
states the 1:110m borders do not draw, and the flags in ``assets/flags`` (one
PNG per ISO alpha-2, flagcdn.com, public domain).

A name is resolved in steps, each one reported back: an exact name or alias,
then each part of a compound ("UK - Bedfordshire Police" → "UK"), then the
closest known name for a typo of at least six letters ("tajikstan"). A name
that resolves to nothing stays unresolved and is listed rather than guessed:
an organisation has no country of its own, and a pin in the wrong country is
worse than no pin. No network: resolution and flags are local lookups.
"""

from __future__ import annotations

import difflib
import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

_ASSETS = Path(__file__).resolve().parent / "assets"

_CLOSEST_CUTOFF = 0.85
_CLOSEST_MIN_LENGTH = 6
_PARTS = re.compile(r"\s+-\s+|[()\[\],/|]")

# Name folding: tatweel out, NBSP to space, casefold, alef forms unified,
# yaa alif maqsura unified, punctuation to spaces, a leading "the" dropped.
_ALEF = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ى": "ي", "ـ": "", "’": "'"})


def _key(text: str) -> str:
    folded = text.replace("\xa0", " ").casefold().translate(_ALEF)
    folded = re.sub(r"[^\w' ]+", " ", folded)
    folded = " ".join(folded.split())
    return folded.removeprefix("the ")


@lru_cache(maxsize=1)
def _load() -> dict[str, Any]:
    data = json.loads((_ASSETS / "countries.json").read_text(encoding="utf-8"))
    countries: dict[str, dict[str, Any]] = {}
    names: dict[str, str] = {}
    for country in data["countries"]:
        iso3 = country["iso3"]
        countries[iso3] = country
        for label in (country["name"], *country["aliases"], country["nameAr"], *country["aliasesAr"]):
            if label.strip():
                names[_key(label)] = iso3
    return {
        "countries": countries,
        "names": names,
        "iso2": data["iso2"],
        "pinPoints": data["pinPoints"],
        "uncodedFeatures": data["uncodedFeatures"],
    }


def resolve_country(text: Any) -> dict[str, Any] | None:
    """The country `text` names, as ``{"iso3", "iso2", "name", "method"}``; None if none.

    ``method`` is "exact", "part" or "closest", so the caller can say how sure
    the match is. Names that are not countries (UNODC) resolve to None: the
    workflow decides where they go.
    """
    value = str(text or "").strip()
    if not value:
        return None
    data = _load()
    names = data["names"]
    whole = _key(value)
    if not whole:
        return None
    if whole in names:
        iso3 = names[whole]
        return _resolution(data, iso3, "exact")
    parts = [_key(part) for part in _PARTS.split(value)]
    parts = [part for part in parts if part]
    for part in parts:
        if part in names:
            return _resolution(data, names[part], "part")
    candidates = [name for name in names if len(name) >= _CLOSEST_MIN_LENGTH]
    for attempt in (whole, *parts):
        if len(attempt) < _CLOSEST_MIN_LENGTH:
            continue
        match = difflib.get_close_matches(attempt, candidates, n=1, cutoff=_CLOSEST_CUTOFF)
        if match:
            return _resolution(data, names[match[0]], "closest")
    return None


def _resolution(data: dict[str, Any], iso3: str, method: str) -> dict[str, Any]:
    country = data["countries"][iso3]
    return {
        "iso3": iso3,
        "iso2": data["iso2"].get(iso3),
        "name": country["name"],
        "nameAr": country["nameAr"],
        "method": method,
    }


def iso2_of(iso3: str) -> str | None:
    """The ISO alpha-2 for an alpha-3 code, or None."""
    return _load()["iso2"].get(iso3)


def pin_point(iso3: str) -> tuple[float, float] | None:
    """(longitude, latitude) where a map pins this country, when the borders do not draw it."""
    point = _load()["pinPoints"].get(iso3)
    return (point[0], point[1]) if point else None


def pin_points_table() -> dict[str, tuple[float, float]]:
    """The whole pin table: ISO3 → (longitude, latitude)."""
    return {iso3: (point[0], point[1]) for iso3, point in _load()["pinPoints"].items()}


def resolve_country_data(iso3: str) -> dict[str, Any] | None:
    """A country's row (name, nameAr, numeric) by ISO alpha-3, or None."""
    return _load()["countries"].get(str(iso3 or "").strip().upper())


def iso3_by_numeric(numeric: str) -> str | None:
    """The ISO alpha-3 for an ISO 3166-1 numeric code (the borders are keyed by it)."""
    return _by_numeric().get(str(numeric or "").strip())


@lru_cache(maxsize=1)
def _by_numeric() -> dict[str, str]:
    """numeric ISO 3166-1 → ISO alpha-3, the way the bundled borders are keyed."""
    return {row["numeric"]: row["iso3"] for row in _load()["countries"].values() if row.get("numeric")}


def uncoded_feature_name(name: str) -> str | None:
    """The ISO3 a border without a code stands for ("Somaliland" → SOM), else None."""
    return _load()["uncodedFeatures"].get(name)


def flag_bytes(iso2: str) -> bytes:
    """The bundled flag PNG for an ISO alpha-2 code, or a FileNotFoundError naming it."""
    code = str(iso2 or "").strip().upper()
    path = _ASSETS / "flags" / f"{code.lower()}.png"
    if not path.is_file():
        known = ", ".join(sorted(iso2 for iso2 in _load()["iso2"].values() if _flag_exists(iso2))[:10])
        raise FileNotFoundError(f"no bundled flag for {code!r} (some bundled: {known} …)")
    return path.read_bytes()


def _flag_exists(iso2: str) -> bool:
    return (_ASSETS / "flags" / f"{iso2.lower()}.png").is_file()
