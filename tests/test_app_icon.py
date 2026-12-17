"""D-1557: pin the approved 16 December GNOME Pinecone artwork."""

import hashlib
import shutil
import subprocess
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
        "26ab9a94e2f0155ca6f4e9c3ec00939b7e5140ed4017695d8e4e99485438ada3"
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
    assert mark.get("stroke") == "#EEE8DD"
    assert mark.get("stroke-width") == "5.4"
    assert mark.get("stroke-linecap") == "round"
    assert len(mark.findall(f"{SVG}path")) == 7  # Six arcs and a stem.


@pytest.mark.parametrize(("icon", "arcs", "size"), [(ABOUT, 6, 64), (SYMBOLIC, 4, 16)])
def test_symbolic_outlines(icon, arcs, size):
    root = ET.parse(icon).getroot()
    assert root.get("width") == root.get("height") == str(size)
    if icon == SYMBOLIC:
        assert root.get("viewBox") == "0 0 16 16"
    paths = root.findall(f"{SVG}path")
    assert len(paths) == arcs + 1
    assert all(path.get("d").endswith("Z") for path in paths)


@pytest.mark.parametrize(("icon", "arcs"), [(ABOUT, 6), (SYMBOLIC, 4)])
def test_gtk_symbolic_mask_has_separate_arcs_and_stem(icon, arcs, tmp_path):
    encoder = shutil.which("gtk4-encode-symbolic-svg")
    if not encoder:
        pytest.skip("GTK symbolic encoder unavailable")
    image = pytest.importorskip("PIL.Image")
    subprocess.run([encoder, icon, "128x128"], cwd=tmp_path, check=True)
    with image.open(tmp_path / f"{icon.stem}.symbolic.png") as rendered:
        alpha = rendered.getchannel("A")
        # The centre line crosses each arc once. The stem joins the top arc
        # and extends above its shoulders.
        column = [alpha.getpixel((64, y)) >= 128 for y in range(128)]
        assert sum(not a and b for a, b in zip(column, column[1:], strict=False)) == arcs
        assert alpha.getpixel((64, 12)) >= 128
        assert alpha.getpixel((48, 12)) == 0
