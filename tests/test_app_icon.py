"""D-1557, D-1576 and D-1626: pin the approved GNOME Pinecone artwork."""

import hashlib
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
ICONS = ROOT / "data" / "icons" / "hicolor"
APP_ICON = ICONS / "scalable" / "apps" / "io.codemyriad.Zirmeto.svg"
SYMBOLIC = ICONS / "symbolic" / "apps" / "io.codemyriad.Zirmeto-symbolic.svg"
ABOUT = ROOT / "src/brand/mark/pinecone-symbolic.svg"
SVG = "{http://www.w3.org/2000/svg}"


def test_approved_app_icon_and_gtk_outlines():
    assert hashlib.sha256(APP_ICON.read_bytes()).hexdigest() == (
        "02487f016eeb17830815fc77ad08f9a4f116d1de08be59f90241bb3480d7717e"
    )
    # D-1576: equivalent filled outlines of the approved round strokes.
    assert hashlib.sha256(ABOUT.read_bytes()).hexdigest() == (
        "8bb827b7a9ec6bce333519d71f4d7bb715d092a2814c6f9bec0f2a37bb62fb3e"
    )
    assert hashlib.sha256(SYMBOLIC.read_bytes()).hexdigest() == (
        "4b32524a039cfbb857670a77f65b6068ae8ba909b818b7020999ef5749cb17a0"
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
    assert mark.get("transform") == "translate(7.681 -2.034) scale(1.12638)"
    assert mark.get("stroke") == "#EEE8DD"
    assert mark.get("stroke-width") == "5.4"
    assert mark.get("stroke-linecap") == "round"
    assert len(mark.findall(f"{SVG}path")) == 7  # Six arcs and a stem.


@pytest.mark.parametrize(
    ("icon", "view_box", "radii", "cap"),
    [
        (ABOUT, "18 26.13 64 64", (8, 16, 24, 32, 40, 48), 2.7),
        (SYMBOLIC, "0 0 16 16", (3, 6, 9, 12), 0.75),
    ],
)
def test_symbolic_outlines(icon, view_box, radii, cap):
    root = ET.parse(icon).getroot()
    assert root.get("viewBox") == view_box
    assert root.get("fill") != "none"
    *arcs, stem = [path.get("d") for path in root.findall(f"{SVG}path")]

    # GTK fills open paths and ignores strokes. Each band needs an outer
    # arc, a round cap, the reversed inner arc and a second round cap.
    def circular_arcs(path):
        assert path.endswith("Z")
        return [(float(r), int(sweep)) for r, sweep in re.findall(r"A([\d.]+) \1 0 0 ([01])", path)]

    for arc, radius in zip(arcs, radii, strict=True):
        assert circular_arcs(arc) == [(radius + cap, 1), (cap, 1), (radius - cap, 0), (cap, 1)]
    assert stem.count("V") == 2
    assert circular_arcs(stem) == [(cap, 1), (cap, 1)]
