# SPDX-License-Identifier: GPL-3.0-or-later
"""One Cohere Transcribe 2 Nano child per queue job, using the bounded shared worker transport."""

from .whistle_client import SpeechModelClient


class CohereClient(SpeechModelClient):
    worker_name = "CohereTranscribe"
    worker_script = "cohere_worker.py"

    def worker_environment(self):
        env = super().worker_environment()
        # Do not let an inherited ggml override load an extra backend.
        env.pop("GGML_BACKEND_PATH", None)
        # Ensure libtranscribe.so finds companion libggml*.so in the private bundle directory.
        runtime_dir = str(self.runtime if self.runtime.is_dir() else self.runtime.parent)
        existing = env.get("LD_LIBRARY_PATH")
        env["LD_LIBRARY_PATH"] = f"{runtime_dir}:{existing}" if existing else runtime_dir
        return env
