#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Check actual rendered pixels, so hardcoded backgrounds cannot fool theme checks."""

import json
import sys
from pathlib import Path

from PIL import Image

root = Path(sys.argv[1])
# The library box covers the meeting title above the date and duration.
# The first-run box sits on the hero title ("Every word written down."): the hero is centred
# vertically, so it must not depend on how many lines the privacy line below wraps to.
for name, region in [("library", (440, 60, 900, 95)), ("first-run", (330, 270, 790, 320))]:
    image = Image.open(root / (name + ".png")).convert("RGB")
    assert image.size == (1120, 720)
    assert max(image.getpixel((1100, 650))) < 90, f"{name}: background is not dark"
    bright = sum(min(pixel) > 160 for pixel in image.crop(region).getdata())
    assert bright > 100, f"{name}: primary text has insufficient contrast"
print("Dark Library and first-run have a dark background and legible primary text")

# Check the rendered dialog and its controls independently of the dimmed window.
palette = json.loads((Path(__file__).resolve().parents[2] / "ux/brand/tokens.json").read_text())["tokens"]
for name in ("speakers", "export", "settings-recording"):
    image = Image.open(root / (name + ".png")).convert("RGB")
    pixels = {rgb: count for count, rgb in image.getcolors(image.width * image.height)}
    for role in ("raised", "field"):
        colour = tuple(bytes.fromhex(palette[role]["dark"].lstrip("#")))
        assert pixels.get(colour, 0) > 10000, f"{name}: missing {role} background"
