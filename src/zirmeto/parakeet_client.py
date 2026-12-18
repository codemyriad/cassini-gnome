# SPDX-License-Identifier: GPL-3.0-or-later
"""One Parakeet child per queue job, using the bounded shared worker transport."""

from .whistle_client import SpeechModelClient


class ParakeetClient(SpeechModelClient):
    worker_name = "Parakeet"
    worker_script = "parakeet_worker.py"
