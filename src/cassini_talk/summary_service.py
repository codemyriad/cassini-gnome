# SPDX-License-Identifier: GPL-3.0-or-later
"""D-1492 developer preview. All scanning, inference and publication run on a worker."""

import errno
import hashlib
import json
import logging
import os
from concurrent.futures import CancelledError, ThreadPoolExecutor
from itertools import groupby
from pathlib import Path
from threading import Event

from . import inference_gate, local_llm, summary_models

LOG = logging.getLogger(__name__)
FIELD = "gnomeLocalSummaryV1"
PREVIEW = "CASSINI_LOCAL_SUMMARY_DIR"


def speaker_digest(speakers, metadata):
    value = [[(s.id, s.name, s.background) for s in speakers], metadata.get("speakerMerges")]
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def projection(metadata, digest, speakers, status):
    """Project the preview separately from D122's title, automaticTitle and filename."""
    record = metadata.get(FIELD)
    if (
        not os.getenv(PREVIEW)
        or status != "done"
        or not digest
        or not isinstance(record, dict)
        or record.get("transcriptSha256") != digest
        or record.get("speakersSha256") != speaker_digest(speakers, metadata)
    ):
        return "", ""
    title = record.get("title")
    markdown = record.get("markdown")
    return (
        title if metadata.get("titleSource") != "user" and isinstance(title, str) and len(title) <= 500 else "",
        markdown if isinstance(markdown, str) and len(markdown) <= 65536 else "",
    )


def transcript_text(meeting):
    from .transcript import display_items, join_display

    names = {s.id: s.name for s in meeting.speakers if not s.background}
    lines = []
    for speaker, words in groupby(meeting.words, key=lambda w: w.speaker):
        if speaker in names:
            body = join_display(display_items(words)).strip()
            if body:
                lines.append(f"{names[speaker]}: {body}".replace("\n", " "))
    return "\n".join(lines)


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


def generate(directory, weights, tier, automatic, cancelled, busy, changed, version):
    from . import local_summary
    from .library_edits import mutation
    from .meeting_store import read_metadata, update_metadata

    def check():
        if cancelled.is_set():
            raise CancelledError
        if busy() or inference_gate.suspended():
            raise BlockingIOError

    check()
    meeting = load(directory)
    if not eligible(meeting):
        return "empty"
    user = meeting.metadata.get("titleSource") == "user"
    if automatic and user:
        return ""
    source = transcript_text(meeting)
    if not source:
        return "empty"
    model, reason, _ = summary_models.inspect_models(weights, tier, version, cancelled)
    if reason:
        return reason
    digest = meeting.payload_sha256
    speakers = speaker_digest(meeting.speakers, meeting.metadata)

    def publish(event):
        check()
        # Re-read after each model call. A rename can race either stage, as can
        # a replacement transcript. Never hold the scanner lock during a write.
        latest = load(directory)
        if (
            not eligible(latest)
            or latest.payload_sha256 != digest
            or speaker_digest(latest.speakers, latest.metadata) != speakers
        ):
            raise CancelledError
        with mutation(directory):
            current = read_metadata(directory)
            if current["revision"] != latest.metadata.get("revision") or current["transcript"]["status"] != "done":
                raise CancelledError
            protected = current["titleSource"] == "user"
            if "draft" in event and protected:
                return
            record = dict(transcriptSha256=digest, speakersSha256=speakers)
            if latest.local_summary:
                record.update(current[FIELD])
            title = event.get("draft") or event.get("title")
            if title and not protected:
                record["title"] = title
            if "summary" in event:
                record.update(markdown=event["summary"], model=model["id"], tier=model["tier"], prompt="strict-v3")
            update_metadata(directory, before_commit=check, **{FIELD: record})
        changed()

    check()
    with inference_gate.embedding_slot(), local_llm.server(model, lambda: cancelled.is_set() or busy()) as backend:
        result = local_summary.generate(backend, source, publish, draft=automatic)
    publish(result)
    return ""


class SummaryService:
    """Main-loop owned job registry with one disposable inference slot."""

    def __init__(self, weights, settings, dispatch, changed, busy, version):
        self.version = version
        self.download_cancel = Event()
        self.weights = Path(weights)
        self.settings = settings
        self.dispatch = dispatch
        self.changed = changed
        self.busy = busy
        self.jobs = {}
        self.errors = {}
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ct-summary")
        self.closed = False

    @property
    def tier(self):
        return self.settings.get_string("summary-tier")

    def start(self, directory, automatic=False):
        if self.closed or directory in self.jobs:
            return
        token = self.jobs[directory] = Event()
        self.errors.pop(directory, None)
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
        )
        future.add_done_callback(lambda f: self.dispatch(self._done, directory, f))
        self.changed()

    def _done(self, directory, future):
        token = self.jobs.pop(directory)
        if self.closed:
            return
        try:
            reason = future.result()
        except CancelledError:
            reason = ""
        except BlockingIOError:
            reason = "busy"
        except Exception as error:
            LOG.warning("Local summary failed (%s)", type(error).__name__)
            reason = "memory" if getattr(error, "errno", None) == errno.ENOSPC else "failed"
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
        self.worker.shutdown(wait=False, cancel_futures=True)


def controls(meeting, running, error):
    if running:
        return "common.cancel", "running", True
    action = "summary.regenerate" if meeting.local_summary else "summary.summarize"
    return action, error if eligible(meeting) else "empty", eligible(meeting)
