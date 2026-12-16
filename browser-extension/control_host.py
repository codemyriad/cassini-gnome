#!/usr/bin/python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Development management host; installed builds use zirmeto-browser-control-host."""

import sys
import os

# Environment used by the pinned protocol conformance harness.
if "CASSINI_CONTROL_SOCKET" in os.environ:
    os.environ.setdefault("ZIRMETO_CONTROL_SOCKET", os.environ["CASSINI_CONTROL_SOCKET"])
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from zirmeto.browser_control_host import main

sys.exit(main())
