"""One-off: generate the engine's countries.json from sharedchat's tested table.

Reads the data blocks out of E:\\sharedchat\\backend\\aichat\\services\\countries.py
(the `ISO3|numeric|name|aliases|arabic|arabic-aliases` table, the ISO2 pair
table, PIN_POINTS and UNCODED_FEATURES) and writes
packages/xflows-engine/xflows_engine/assets/countries.json.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

SOURCE = Path(r"E:\sharedchat\backend\aichat\services\countries.py")
TARGET = Path(__file__).resolve().parent.parent / "packages" / "xflows-engine" / "xflows_engine" / "assets" / "countries.json"

text = SOURCE.read_text(encoding="utf-8")

# The country table: the first triple-quoted block that starts with a pipe-line.
table_match = re.search(r'_TABLE = """\n(.*?)"""', text, re.DOTALL)
assert table_match, "country table not found"
rows = []
for line in table_match.group(1).strip().splitlines():
    line = line.strip()
    if not line or "|" not in line:
        continue
    iso3, numeric, name, aliases, name_ar, aliases_ar = line.split("|")
    rows.append(
        {
            "iso3": iso3.strip(),
            "numeric": numeric.strip(),
            "name": name.strip(),
            "aliases": [part.strip() for part in aliases.split(";") if part.strip()],
            "nameAr": name_ar.strip(),
            "aliasesAr": [part.strip() for part in aliases_ar.split(";") if part.strip()],
        }
    )

iso2_match = re.search(r"_ISO2_TABLE = \"\"\"\n(.*?)\"\"\"", text, re.DOTALL)
assert iso2_match, "iso2 table not found"
tokens = iso2_match.group(1).split()
iso2 = dict(zip(tokens[0::2], tokens[1::2], strict=True))

pin_match = re.search(r"PIN_POINTS: dict\[str, tuple\[float, float\]\] = \{(.*?)\n\}", text, re.DOTALL)
assert pin_match, "pin points not found"
pin_points = {}
for match in re.finditer(r'"([A-Z]{3})": \((-?\d+\.?\d*), (-?\d+\.?\d*)\)', pin_match.group(1)):
    pin_points[match.group(1)] = [float(match.group(2)), float(match.group(3))]

uncoded_match = re.search(r"UNCODED_FEATURES = (\{[^}]*\})", text, re.DOTALL)
uncoded = eval(uncoded_match.group(1))  # noqa: S307 - a literal dict from the source we vendor

data = {
    "source": "Vendored from sharedchat backend/aichat/services/countries.py (2026-11); names from Natural Earth, flags from flagcdn.com (public domain)",
    "countries": rows,
    "iso2": iso2,
    "pinPoints": pin_points,
    "uncodedFeatures": uncoded,
}
TARGET.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
print(f"{len(rows)} countries, {len(iso2)} iso2 pairs, {len(pin_points)} pin points -> {TARGET}")
