# SPDX-License-Identifier: GPL-3.0-or-later
"""Local titles and opt-in summary preview. All scanning, inference and publication run on a worker."""

import errno
import hashlib
import logging
import re
from concurrent.futures import CancelledError, ThreadPoolExecutor
from datetime import UTC, datetime
from itertools import groupby
from pathlib import Path
from threading import Event
from weakref import WeakValueDictionary

from . import inference_gate, local_llm, summary_models

LOG = logging.getLogger(__name__)
PREVIEW = "ZIRMETO_LOCAL_SUMMARY_DIR"
_pending_titles = WeakValueDictionary()
_pending_jobs = WeakValueDictionary()


def cancel_job(directory):
    if token := _pending_jobs.get(Path(directory).resolve()):
        token.set()


def cancel_titles(directory):
    if token := _pending_titles.get(Path(directory).resolve()):
        token.set()


def pending_title(directory, token):
    """Register the token a rename or clear of this meeting sets. The caller keeps it alive."""
    _pending_titles[Path(directory).resolve()] = token
    return token


def title_allowed(meeting, metadata=None):
    if metadata is None:
        metadata = meeting.metadata
    return (
        not meeting.automatic_title
        and metadata.get("titleSource") == "meeting-window"
        and not (metadata.get("received") or {}).get("originalName")
        and (metadata.get("title") is None or metadata.get("titleGeneration") in ("instant", "refined"))
    )


def projection(metadata, words, speakers, status, embedded):
    record = metadata.get("summary")
    if record and status == "done" and words:
        source = model_input(words, speakers)
        if source and record["transcriptDigest"] == hashlib.sha256(source.encode()).hexdigest():
            return record["markdown"]
    return (embedded.summary_markdown if embedded else None) or ""


def transcript_text(meeting):
    return model_input(meeting.words, meeting.speakers)


def spoken_turns(words, speakers):
    """(speaker name, text) for each turn, without background voices."""
    from .transcript import display_items, join_display

    names = {s.id: s.name for s in speakers if not s.background}
    for speaker, turn in groupby(words, key=lambda w: w.speaker):
        if speaker in names:
            body = join_display(display_items(turn)).strip()
            if body:
                yield names[speaker], body


def model_input(words, speakers):
    return "\n".join(f"{name}: {body}".replace("\n", " ") for name, body in spoken_turns(words, speakers))


def load(directory):
    from .library import LibraryScanner

    meetings = LibraryScanner.for_meeting(directory).scan(changed_directories={directory}).meetings
    return next((m for m in meetings if m.directory == directory), None)


def eligible(meeting):
    return bool(
        meeting
        and meeting.metadata_editable
        and meeting.lifecycle == "saved"
        and meeting.transcript == "done"
        and meeting.words
        and meeting.payload_sha256
        and not meeting.published_missing
    )


def generate(directory, weights, tier, automatic, cancelled, busy, changed, version, title_cancel=None):
    from . import local_summary
    from .library_edits import mutation
    from .meeting_store import read_metadata, update_metadata

    def check():
        if cancelled.is_set():
            raise CancelledError
        if busy() or inference_gate.suspended():
            raise BlockingIOError

    standalone = tier == summary_models.TITLE_ID
    if (
        standalone
        and not summary_models.model_directory(tier, summary_models.PINS[tier]["source_sha256"], weights).is_dir()
    ):
        return ""
    check()
    if title_cancel is None:
        title_cancel = pending_title(directory, Event())
    meeting = load(directory)
    if not eligible(meeting):
        return "empty"
    if automatic and meeting.metadata.get("titleSource") == "user":
        return ""
    if standalone:
        if not title_allowed(meeting) or title_cancel.is_set() or meeting.metadata.get("titleGeneration") != "instant":
            return ""
        # Stage 1 also marks the room/date fallback as instant.
        draft = (meeting.metadata.get("title") or "").strip()
        if not draft or re.fullmatch(r"(?:.* · )?\d{4}-\d{2}-\d{2}", draft):
            return ""
    source = transcript_text(meeting)
    if not source:
        return "empty"
    if standalone:
        status = summary_models.title_status(weights, version, cancelled)
        if not status.model:
            return ""
        model, reason = status.model, ""
    else:
        model, reason, _ = summary_models.inspect_models(weights, tier, version, cancelled)
    if reason:
        return reason
    digest = hashlib.sha256(source.encode()).hexdigest()
    pin = summary_models.PINS.get(model["id"])
    if pin:
        revision = pin["source_sha256"]
    else:
        # Loose developer weights have no dist manifest. Identify the actual GGUF.
        sha = hashlib.sha256()
        with model["path"].open("rb") as stream:
            while chunk := stream.read(1024 * 1024):
                check()
                sha.update(chunk)
        revision = sha.hexdigest()

    def refine():
        return title_allowed(meeting) and not title_cancel.is_set()

    def publish(event):
        check()
        with mutation(directory):
            latest = load(directory)
            if (
                not eligible(latest)
                or latest.id != meeting.id
                or latest.payload_sha256 != meeting.payload_sha256
                or transcript_text(latest) != source
            ):
                raise CancelledError
            current = read_metadata(directory)
            if current["revision"] != latest.metadata.get("revision") or current["transcript"]["status"] != "done":
                raise CancelledError
            changes = {}
            title = event.get("draft") or event.get("title")
            if (
                title
                and refine()
                and title_allowed(latest)
                and title_allowed(latest, current)
                and ("draft" not in event or current["title"] is None)
            ):
                changes.update(
                    title=title,
                    titleSource="meeting-window",
                    titleGeneration="instant" if "draft" in event else "refined",
                )
            if "summary" in event:
                changes["summary"] = dict(
                    current.get("summary", {}),
                    markdown=event["summary"],
                    modelId=f"{model['id']}@{revision}",
                    promptVersion="strict-v3-act",
                    generatedAtUtc=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    transcriptDigest=digest,
                )
            if not changes:
                return
            update_metadata(directory, before_commit=check, **changes)
        changed()

    check()
    if standalone:
        with inference_gate.embedding_slot():
            if not refine() or summary_models.title_resources(summary_models.store(weights, version), True):
                return ""
            check()
            with local_llm.server(model, lambda: cancelled.is_set() or title_cancel.is_set() or busy()) as backend:
                title = local_summary.standalone_title(backend, source, draft)
        if title:
            publish({"title": title})
        return ""
    with inference_gate.embedding_slot(), local_llm.server(model, lambda: cancelled.is_set() or busy()) as backend:
        draft = automatic and refine() and meeting.metadata.get("title") is None
        result = local_summary.generate(backend, source, publish, draft=draft, refine=refine, cli_fallback=False)
    publish(result)
    return ""


class SummaryService:
    """Main-loop owned job registry with one disposable inference slot."""

    def __init__(self, weights, settings, dispatch, changed, busy, version, application):
        self.application = application
        self.version = version
        self.models = ThreadPoolExecutor(max_workers=2, thread_name_prefix="ct-model")
        self.downloading = None
        self.download_error = None
        self.listeners = set()
        self.download_cancel = Event()
        self.weights = Path(weights)
        self.settings = settings
        self.titles_only = settings is None
        self.removing = False
        self.dispatch = dispatch
        self.changed = changed
        self.busy = busy
        self.jobs = {}
        self.errors = {}
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ct-summary")
        self.closed = False

    @property
    def tier(self):
        if self.titles_only:
            return summary_models.TITLE_ID
        return self.settings.get_string("summary-tier")

    def snapshot(self):
        return self.downloading, self.download_error

    def download(self, identifier):
        if self.closed or self.downloading or not identifier:
            return
        if self.titles_only and identifier != summary_models.TITLE_ID:
            return
        self.downloading = identifier
        self.download_error = None
        self.download_cancel = Event()
        future = self.models.submit(
            summary_models.download, self.weights, self.version, identifier, self.download_cancel
        )
        future.add_done_callback(lambda f: self.dispatch(self._download_done, f))
        self._notify_models()

    def remove_title(self):
        if self.closed or self.downloading or not self.titles_only:
            return
        for token in self.jobs.values():
            token.set()
        self.downloading = summary_models.TITLE_ID
        self.removing = True
        self.download_error = None
        self.download_cancel = Event()
        # Drain cancelled inference (including server shutdown) before unlinking weights.
        future = self.worker.submit(summary_models.remove_title, self.weights, self.version, self.download_cancel)
        future.add_done_callback(lambda f: self.dispatch(self._download_done, f))
        self._notify_models()

    def _notify_models(self):
        for callback in tuple(self.listeners):
            callback()

    def cancel_download(self):
        self.download_cancel.set()

    def _download_done(self, future):
        if self.closed:
            return
        self.downloading = None
        cancelled = self.download_cancel.is_set()
        self.download_cancel = Event()
        if not cancelled and (error := future.exception()):
            self.download_error = "titles.removeFailed" if self.removing else summary_models.download_error(error)
        self.removing = False
        self.errors.clear()
        self.changed()
        self._notify_models()

    def start(self, directory, automatic=False):
        if self.closed or self.removing or directory in self.jobs:
            return
        key = Path(directory).resolve()
        token = self.jobs[directory] = Event()
        _pending_jobs[key] = token
        self.errors.pop(directory, None)
        title_cancel = pending_title(directory, Event())
        self.application.hold()
        future = self.worker.submit(
            generate,
            directory,
            self.weights,
            self.tier,
            automatic,
            token,
            self.busy,
            lambda: self.dispatch(self.changed),
            self.version,
            title_cancel,
        )
        future.add_done_callback(lambda f: self.dispatch(self._done, directory, f))
        self.changed()

    def _done(self, directory, future):
        if self.closed:
            return
        token = self.jobs.pop(directory)
        self.application.release()
        try:
            reason = future.result()
        except CancelledError:
            reason = ""
        except BlockingIOError:
            reason = "busy"
        except Exception as error:
            LOG.warning("Local summary failed (%s)", type(error).__name__)
            reason = "insufficientDisk" if getattr(error, "errno", None) == errno.ENOSPC else "failed"
        if reason and not token.is_set():
            self.errors[directory] = reason
        self.changed()

    def cancel(self, directory):
        if token := self.jobs.get(directory):
            token.set()

    def close(self):
        self.closed = True
        self.download_cancel.set()
        for token in self.jobs.values():
            token.set()
            self.application.release()
        self.jobs.clear()
        self.listeners.clear()
        self.models.shutdown(wait=False, cancel_futures=True)
        self.worker.shutdown(wait=False, cancel_futures=True)


def controls(meeting, running, error):
    if running:
        return "common.cancel", "generating", True
    action = "summary.regenerate" if meeting.local_summary else "summary.summarize"
    return action, error if eligible(meeting) else "empty", eligible(meeting)
