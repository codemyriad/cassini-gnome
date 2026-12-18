# SPDX-License-Identifier: GPL-3.0-or-later
"""One Cohere Transcribe 2 Nano child per queue job, using the bounded shared worker transport."""

import os
import sys
from pathlib import Path

from .whistle_client import WhistleClient
from .whistle_worker import PRIVACY


class CohereClient(WhistleClient):
    worker_name = "CohereTranscribe"

    def __init__(self, bundle, model, runtime, *, timeout=120):
        super().__init__(bundle, timeout=timeout)
        self.model, self.runtime = Path(model), Path(runtime)

    def worker_command(self):
        return [
            sys.executable,
            str(Path(__file__).with_name("cohere_worker.py")),
            str(self.bundle),
            str(self.model),
            str(self.runtime),
        ]

    def worker_environment(self):
        env = dict(os.environ)
        env.update(PRIVACY)
        env.update(OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1")
        # Whistle's CPU shim belongs only to its own child.
        env.pop("LD_PRELOAD", None)
        env.pop("NEEDLE3_LIB_PATH", None)
        # Do not let an inherited ggml override load an extra backend.
        env.pop("GGML_BACKEND_PATH", None)
        # Ensure libtranscribe.so finds companion libggml*.so in the private bundle directory.
        runtime_dir = str(self.runtime if self.runtime.is_dir() else self.runtime.parent)
        existing = env.get("LD_LIBRARY_PATH")
        env["LD_LIBRARY_PATH"] = f"{runtime_dir}:{existing}" if existing else runtime_dir
        return env
