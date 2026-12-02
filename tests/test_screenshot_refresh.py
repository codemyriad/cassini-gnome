# Copyright 2026 Codemyriad OÜ
# SPDX-License-Identifier: GPL-3.0-or-later
"""D-1242: the vendored cassini-ux nightly screenshot refresh (D-1138) and GNOME's refresh script."""

import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
VENDORED = ROOT / ".github/screenshot-refresh"
WORKFLOW = ROOT / ".github/workflows/screenshot-refresh.yml"
SCRIPT = ROOT / "build-aux/screenshot-refresh.sh"
# codemyriad/cassini-ux tools/screenshot-refresh at this commit; re-vendor by copying the four files
# from there unchanged (its README.md), then bump both pins.
UPSTREAM_COMMIT = "64e7eefe064d095df43fa8b242ece83b989c3784"
SHA256SUMS_SHA256 = "2c5db952e6c99fb8b20f50cad5fe8f984a6a550b6cd7180bb5cc8dea445d41b6"
PNG = b"\x89PNG\r\n\x1a\n"


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_gate():
    spec = importlib.util.spec_from_file_location("refresh_gate", VENDORED / "refresh_gate.py")
    module = importlib.util.module_from_spec(spec)
    # No __pycache__ beside the vendored copies.
    dont_write, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = dont_write
    return module


def script_array(name: str) -> list[str]:
    body = re.search(rf"^{name}=\((.*?)\)$", SCRIPT.read_text(), re.M | re.S)[1]
    return [word for line in body.splitlines() for word in line.split("#")[0].split()]


def test_vendored_files_match_pinned_sha256sums():
    sums = VENDORED / "SHA256SUMS"
    assert sha256(sums) == SHA256SUMS_SHA256, f"SHA256SUMS changed: re-vendor from cassini-ux {UPSTREAM_COMMIT}"
    pinned = dict(reversed(line.split(maxsplit=1)) for line in sums.read_text().splitlines())
    assert set(pinned) == {"apps.json", "refresh_gate.py", "screenshot-refresh.yml"}
    for name, digest in pinned.items():
        path = WORKFLOW if name == "screenshot-refresh.yml" else VENDORED / name
        assert sha256(path) == digest, f"{path.relative_to(ROOT)} differs from cassini-ux: never edit it here"
    assert sorted(p.name for p in VENDORED.iterdir() if p.name != "__pycache__") == [
        "SHA256SUMS",
        "apps.json",
        "refresh_gate.py",
    ]


def test_gnome_entry_names_this_script_and_screenshot_folder():
    gate = load_gate()
    config = gate.load_config(str(VENDORED / "apps.json"))
    assert gate.validate_config(config) == []
    app_id, app = gate.app_for(config, "codemyriad/cassini-gnome")
    assert app_id == "gnome"
    assert app["command"] == SCRIPT.relative_to(ROOT).as_posix()
    assert app["shots"] == ["docs/screenshots"]
    assert app["runs_on"] == ["ubuntu-24.04"]
    assert os.access(SCRIPT, os.X_OK), "the workflow runs ./build-aux/screenshot-refresh.sh directly"
    # Every UI pathspec that names a file must exist, or the gate never sees changes to it.
    for spec in app["ui"]:
        assert (ROOT / spec).exists(), spec
    # The script needs no extra toolchain step: docker is on every GitHub-hosted Ubuntu runner.
    assert not (ROOT / ".github/actions/screenshot-refresh-setup").exists()


def test_every_committed_screenshot_is_refreshed_or_frozen():
    shots = dict(pair.split(":") for pair in script_array("SHOTS"))
    frozen = script_array("FROZEN")
    folder = ROOT / "docs/screenshots"
    pngs = {path.relative_to(folder).as_posix() for path in folder.rglob("*.png")}
    assert pngs - set(shots) == {p for p in pngs if p.split("/")[0] in frozen}
    assert set(shots) <= pngs
    # The README shows exactly the refreshed images, and docs/README.md documents the same board mapping.
    readme = set(re.findall(r"\]\(docs/screenshots/([^)]+)\)", (ROOT / "README.md").read_text()))
    assert readme == set(shots)
    table = (ROOT / "docs/README.md").read_text()
    for image, board in shots.items():
        row = next(line for line in table.splitlines() if line.startswith("|") and f"`{image}`" in line)
        assert ("same name" if image == board else f"`{board}`") in row, row


def test_boards_come_from_the_rendered_scripts():
    boards = re.search(r"^for board in (.*); do$", (ROOT / "build-aux/ux-boards.sh").read_text(), re.M)[1].split()
    text = SCRIPT.read_text()
    flows = {
        "what-is-recorded-browser.png": 'tests/ui/what-is-recorded.py "$out/what-is-recorded.png"',
        "companion-setup-connected.png": 'tests/ui/companion.py "$out/companion-setup.png"',
    }
    for flow in flows.values():
        assert flow in text
    for pair in script_array("SHOTS"):
        board = pair.split(":")[1]
        assert board in flows or board.removesuffix(".png") in boards, board
    # what-is-recorded.py and companion.py name their states after the output file.
    assert 'shot(window, "-browser")' in (ROOT / "tests/ui/what-is-recorded.py").read_text()
    assert '"-connected"' in (ROOT / "tests/ui/companion.py").read_text()


def test_container_matches_ci_boards_toolchain():
    packages = script_array("PACKAGES")
    workflow = (ROOT / ".github/workflows/ux-shot.yml").read_text()
    ci = re.search(r"pkgs=\((.*?)\)", workflow, re.S)[1].split()
    assert set(ci) <= set(packages), "keep PACKAGES a superset of ux-shot.yml (same pinned fonts)"
    pins = json.loads((ROOT / "build-aux/ci/image-pins.json").read_text())["images"]
    assert f"IMAGE=ubuntu:26.04@{pins['ubuntu:26.04']['digest']}" in SCRIPT.read_text()
    assert "-Dwhistle=enabled" in SCRIPT.read_text() and "-Dsherpa=enabled" in SCRIPT.read_text()


def test_script_rejects_bad_usage():
    result = subprocess.run([SCRIPT, "--bogus"], capture_output=True, text=True)
    assert result.returncode == 2 and "usage" in result.stderr


@pytest.fixture
def tree(tmp_path):
    """A copy of the script beside a docs/screenshots holding every committed image plus an obsolete one."""
    (tmp_path / "build-aux").mkdir()
    shutil.copy2(SCRIPT, tmp_path / "build-aux/screenshot-refresh.sh")
    shots = tmp_path / "docs/screenshots"
    shutil.copytree(ROOT / "docs/screenshots", shots)
    (shots / "old.png").write_bytes(PNG + b"old")
    (shots / "nested").mkdir()
    (shots / "nested/old.png").write_bytes(PNG + b"old")
    boards = tmp_path / "boards"
    boards.mkdir()
    for pair in script_array("SHOTS"):
        (boards / pair.split(":")[1]).write_bytes(PNG + pair.encode())
    (boards / "unrelated.png").write_bytes(PNG)
    return tmp_path


def run_from(tree):
    return subprocess.run(
        [tree / "build-aux/screenshot-refresh.sh", "--from", tree / "boards"], capture_output=True, text=True
    )


def test_from_updates_in_place_and_removes_obsolete(tree):
    frozen = {p: p.read_bytes() for p in (tree / "docs/screenshots/interjections").iterdir()}
    result = run_from(tree)
    assert result.returncode == 0, result.stderr
    shots = tree / "docs/screenshots"
    for pair in script_array("SHOTS"):
        image, board = pair.split(":")
        assert (shots / image).read_bytes() == PNG + pair.encode()
    assert not (shots / "old.png").exists() and not (shots / "nested/old.png").exists()
    assert not (shots / "unrelated.png").exists()
    assert (shots / "GALLERY.md").is_file()
    assert {p: p.read_bytes() for p in (shots / "interjections").iterdir()} == frozen
    assert not list(shots.rglob("*.tmp"))
    # Running it again changes nothing.
    before = {p: p.read_bytes() for p in shots.rglob("*") if p.is_file()}
    assert run_from(tree).returncode == 0
    assert {p: p.read_bytes() for p in shots.rglob("*") if p.is_file()} == before


@pytest.mark.parametrize("damage", ["missing", "not-png"])
def test_from_fails_before_touching_anything(tree, damage):
    board = tree / "boards/companion-setup-connected.png"
    if damage == "missing":
        board.unlink()
    else:
        board.write_bytes(b"not a png")
    shots = tree / "docs/screenshots"
    before = {p: p.read_bytes() for p in shots.rglob("*") if p.is_file()}
    result = run_from(tree)
    assert result.returncode != 0 and "companion-setup-connected.png" in result.stderr
    assert {p: p.read_bytes() for p in shots.rglob("*") if p.is_file()} == before
