# SPDX-License-Identifier: GPL-3.0-or-later
"""App-owned search weights, using the same verified background installer as speech."""

import errno
import socket
from urllib.error import URLError

from . import embedding_model
from .model_download import InsufficientSpace
from .speech_models import SpeechModels


class EmbeddingModels(SpeechModels):
    pin = embedding_model
    invalid_notice = removed_notice = None

    def __init__(self, changed, *, store):
        super().__init__(
            "whistle", lambda _: None, changed, store=store, cohere_available=lambda: False, defer_inspect=True
        )

    def _download(self):
        try:
            super()._download()
        except OSError as error:
            if self.download_cancelled.is_set():
                from concurrent.futures import CancelledError

                raise CancelledError() from error
            reason = error.reason if isinstance(error, URLError) else error
            code = getattr(reason, "errno", None)
            if isinstance(reason, TimeoutError) or code == errno.ETIMEDOUT:
                detail = "models.semanticSearch.downloadTimedOut"
            elif isinstance(reason, socket.gaierror) or code in (errno.ENETUNREACH, errno.EHOSTUNREACH, errno.ENETDOWN):
                detail = "models.semanticSearch.downloadOffline"
            elif isinstance(reason, InsufficientSpace) or code == errno.ENOSPC:
                detail = "models.semanticSearch.downloadNoSpace"
            else:
                detail = "models.semanticSearch.downloadFailed"
            self._change(detail=detail)
            raise

    def remove(self):
        with self.lock:
            if self.cancelled.is_set() or self._state["busy"] or not self._state["downloaded"]:
                return False
            self._change(busy=True, error=False, detail="models.semanticSearch.removeFailed")
            self._launch(self._remove)
            return True

    def _remove(self):
        self.store.remove(self.pin.MODEL_ID, self.pin.REVISION, cancelled=self.cancelled)
        self._change(downloaded=False)

    def download(self):
        with self.lock:
            self._change(detail="models.semanticSearch.downloadFailed")
            return super().download()
