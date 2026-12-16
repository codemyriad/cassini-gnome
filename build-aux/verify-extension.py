#!/usr/bin/env python3
"""Verify the immutable browser pin and D124 desktop overlay until D-1321 lands."""
import hashlib
import json
import subprocess
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[1]
protocol = root / "browser-protocol"
subprocess.run([sys.executable, protocol / "verify.py", "--pinned"], check=True)
extension = Path(sys.argv[-1])
overlay = json.loads((root / "build-aux/extension-overlay.json").read_text())
for upstream in (protocol / "extension").rglob("*"):
    if upstream.is_file() and "__pycache__" not in upstream.parts:
        name = upstream.relative_to(protocol / "extension").as_posix()
        expected = overlay.pop(name, hashlib.sha256(upstream.read_bytes()).hexdigest())
        if hashlib.sha256((extension / name).read_bytes()).hexdigest() != expected:
            raise SystemExit(f"Unexpected extension change in {name}")
if overlay or json.loads((extension / "manifest.json").read_text())["key"] != json.loads(
    (protocol / "extension/manifest.json").read_text()
)["key"]:
    raise SystemExit("Extension pin or pairing key changed")
