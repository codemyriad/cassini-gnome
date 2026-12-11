#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Write `git describe` of the source checkout, or nothing outside one (D-1437).

Installed beside build-info.json but not part of it: the build identity stays
a function of the installed files only.
"""

import subprocess
import sys
from pathlib import Path


def describe(source):
    try:
        result = subprocess.run(
            ["git", "-C", str(source), "describe", "--tags", "--always", "--abbrev=12"],
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout.strip()


if __name__ == "__main__":
    source, output = sys.argv[1:3]
    value = describe(source)
    path = Path(output)
    text = value + "\n" if value else ""
    # Rewrite only on change, so an unchanged checkout does not relink anything.
    if not path.exists() or path.read_text() != text:
        path.write_text(text)
