#!/usr/bin/env python3
"""Export the shared CPU and Metal sources to the Apple apps' pinned offline patch format."""

import argparse
import difflib
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UPSTREAM = "fcdf11ce393741db1bf7a84c9d3b6d74c6684866"
KERNEL_SOURCES = (
    "cmake/Arm64.cmake",
    "cpu/conv0.h",
    "cpu/arm64/conv0.c",
    "cpu/arm64/qk-matmul.c",
    "cpu/arm64/zirmeto-dotprod.h",
    "tests/arm64.c",
)


def add_file(name):
    target = f"zirmeto-inference/{name}"
    lines = (ROOT / name).read_text().splitlines(keepends=True)
    diff = difflib.unified_diff([], lines, "/dev/null", "b/" + target)
    return f"diff --git a/{target} b/{target}\nnew file mode 100644\n" + "".join(diff)


def patches():
    directory = ROOT / "patches"
    arm = "".join(
        (directory / name).read_text()
        for name in ("apple-arm64.patch", "cpu.patch", "arm64.patch")
    )
    return {
        "transcribe-metal.patch": (
            (directory / "transcribe-metal.patch").read_text()
            + add_file("tests/apple_metal.m")
        ).encode(),
        "transcribe-cpu-pool.patch": (
            directory / "transcribe-cpu-pool.patch"
        ).read_bytes(),
        "transcribe-arm64.patch": (
            arm + "".join(map(add_file, KERNEL_SOURCES))
        ).encode(),
    }


def export(repo, check):
    directory = repo / "Cohere"
    manifest = directory / "pins.json"
    pins = json.loads(manifest.read_bytes())
    revision = pins.get("engineRevision") or pins["source"]["commit"]
    if revision != UPSTREAM:
        raise ValueError(f"{repo}: expected transcribe.cpp {UPSTREAM}")
    files = patches()
    # Leave app-owned patches (including alignment) intact.
    pins["patches"] = [entry for entry in pins["patches"] if entry["name"] not in files]
    for name, data in files.items():
        pin = {"name": name}
        if "engineRevision" in pins:
            pin["bytes"] = len(data)
        pin["sha256"] = hashlib.sha256(data).hexdigest()
        pins["patches"].append(pin)
    files[manifest.name] = (json.dumps(pins, indent=2) + "\n").encode()
    for name, data in files.items():
        path = directory / name
        if check:
            if not path.is_file() or path.read_bytes() != data:
                raise SystemExit(f"Out of date: {path}")
        else:
            path.write_bytes(data)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="compare without writing")
    parser.add_argument(
        "repos", nargs="+", type=Path, help="local Mac and/or iOS checkouts"
    )
    args = parser.parse_args()
    for repo in args.repos:
        export(repo, args.check)


if __name__ == "__main__":
    main()
