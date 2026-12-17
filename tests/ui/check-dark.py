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

palette = json.loads((Path(__file__).resolve().parents[2] / "ux/brand/tokens.json").read_text())["tokens"]
# HARMONY 10.9 and 10.14. Sample broad areas so text and badge positions can vary.
first_run = Image.open(root / "first-run.png").convert("RGB")
library = Image.open(root / "library.png").convert("RGB")
sidebar = library.crop((10, 50, 390, 650))
page = library.crop((410, 10, 1110, 650))
recording = Image.open(root / "recording.png").convert("RGB")
# Sample below the sources card, away from the shared Meeting header.
body = recording.crop((410, 400, 1110, 700))
for name, region, role, minimum in (
    ("first-run header", first_run.crop((100, 5, 1000, 40)), "ground", 30000),
    ("first-run page", first_run.crop((10, 50, 1110, 700)), "ground", 600000),
    ("recording", body, "ground", 150000),
    ("library", page, "ground", 250000),
    ("library", sidebar, "sidebar-gnome", 40000),
    ("library", sidebar, "raised", 70000),
    ("library", sidebar, "line", 10000),  # Selected card fill, beyond just the borders.
):
    colour = tuple(bytes.fromhex(palette[role]["dark"].lstrip("#")))
    pixels = {rgb: count for count, rgb in region.getcolors(region.width * region.height)}
    assert pixels.get(colour, 0) > minimum, f"{name}: missing {role} background"

# Check the rendered dialog and its controls independently of the dimmed window.
for name in (
    "speakers",
    "export",
    "settings-recording",
    "settings-transcription",
    "settings-library",
    "settings-companion",
):
    image = Image.open(root / (name + ".png")).convert("RGB")
    pixels = {rgb: count for count, rgb in image.getcolors(image.width * image.height)}
    for role in ("sidebar-gnome", "raised"):
        colour = tuple(bytes.fromhex(palette[role]["dark"].lstrip("#")))
        assert pixels.get(colour, 0) > 10000, f"{name}: missing {role} background"
