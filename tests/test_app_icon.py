"""D-1557: pin the approved 16 December GNOME Pinecone artwork."""

import hashlib
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ICONS = ROOT / "data" / "icons" / "hicolor"
APP_ICON = ICONS / "scalable" / "apps" / "io.codemyriad.Zirmeto.svg"
SYMBOLIC = ICONS / "symbolic" / "apps" / "io.codemyriad.Zirmeto-symbolic.svg"
SVG = "{http://www.w3.org/2000/svg}"


def test_gnome_icons_match_approved_zip():
    assert hashlib.sha256(APP_ICON.read_bytes()).hexdigest() == (
        "26ab9a94e2f0155ca6f4e9c3ec00939b7e5140ed4017695d8e4e99485438ada3"
    )
    assert hashlib.sha256(SYMBOLIC.read_bytes()).hexdigest() == (
        "90e7f3d08e2f9a8a68f987965cd648219ace05b4980456d675570827ce797a85"
    )


def test_app_icon_tile_on_the_gnome_grid():
    root = ET.parse(APP_ICON).getroot()
    assert root.get("viewBox") == "0 0 128 128"
    rects = [r.attrib for r in root.findall(f"{SVG}rect")]
    face = {"x": "12", "y": "12", "width": "104", "height": "96", "rx": "20"}
    assert any(all(r.get(k) == v for k, v in face.items()) and r.get("fill") == "#110C08" for r in rects)
    assert any(r.get("y") == "20" and r.get("fill") == "#050302" for r in rects)
    mark = root.find(f"{SVG}g")
    assert mark is not None
    assert mark.get("stroke") == "#EEE8DD"
    assert mark.get("stroke-width") == "5.4"
    assert mark.get("stroke-linecap") == "round"
    assert len(mark.findall(f"{SVG}path")) == 7  # Six arcs and a stem.


def test_symbolic_icon_is_four_arcs_and_stem_with_recolourable_stroke():
    root = ET.parse(SYMBOLIC).getroot()
    assert root.get("viewBox") == "0 0 16 16"
    assert root.get("fill") == "none"
    assert root.get("stroke") == "#2e3436"
    assert root.get("stroke-width") == "1.5"
    assert root.get("stroke-linecap") == "round"
    assert len(root.findall(f"{SVG}path")) == 5
