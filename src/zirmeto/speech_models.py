# SPDX-License-Identifier: GPL-3.0-or-later
"""App-owned optional speech weights. All disk/network work runs away from GTK."""

import logging
import threading
from concurrent.futures import CancelledError
from contextlib import contextmanager

from . import cohere_model, parakeet_model
from .cohere_client import CohereClient
from .file_checks import check_cancelled
from .model_download import SMALL_LIMIT, IntegrityError, _write, metadata_path
from .model_manifest import NOTICE
from .parakeet_client import ParakeetClient
from .received import regular_input
from .sherpa_runtime import runtime_path
from .transcribe_runtime import available as default_cohere_available
from .transcribe_runtime import runtime_path as transcribe_runtime_path

LOG = logging.getLogger(__name__)


class _NoticeUnavailable(RuntimeError):
    """The About copy could not be restored. Keep the verified revision."""


class _StartupCancellation:
    """Only stop this caller's wait. Inspection and downloads have their own lifetimes."""

    def __init__(self, shutdown, stopped):
        self.shutdown, self.stopped = shutdown, stopped

    def is_set(self):
        return self.shutdown.is_set() or self.stopped()


class SpeechModels:
    pin = parakeet_model
    invalid_notice = "models.parakeetUltra.invalidFallback"
    removed_notice = "models.parakeetUltra.removedFallback"

    def __init__(
        self,
        selected,
        persist,
        changed,
        *,
        store,
        client_factory=ParakeetClient,
        cohere_client_factory=CohereClient,
        parakeet_available=None,
        cohere_available=None,
        preference="auto",
        persist_preference=lambda _value: None,
        capable=None,
        legacy_whistle=False,
        defer_inspect=False,
    ):
        # D54: the app builds one ModelStore with its User-Agent and shares it.
        self.store = store
        self.preference = preference
        self.legacy_whistle = legacy_whistle
        self.persist_preference = persist_preference
        from .parakeet_suggestion import capable as default_capable

        self.capable = capable or default_capable
        self.parakeet_available = (lambda: True) if parakeet_available is None else parakeet_available
        self.cohere_available = cohere_available or default_cohere_available
        self._eligibility_thread = None
        self._eligibility_lock = threading.Lock()
        self.persist, self.changed = persist, changed
        self.client_factory = client_factory
        self.cohere_client_factory = cohere_client_factory
        self.lock = threading.RLock()
        # Serialize store operations, but let a verified model start while a
        # different one downloads. Removal still waits for its own native load.
        self._operations = threading.Lock()
        self.loading = threading.Lock()
        self._cohere_loading = threading.Lock()
        self.cancelled = threading.Event()
        self.download_cancelled = threading.Event()
        self.cohere_download_cancelled = threading.Event()
        parakeet_ready = bool(self.parakeet_available())
        cohere_ready = bool(self.cohere_available())
        valid_ids = (
            ("whistle",)
            + ((self.pin.MODEL_ID,) if parakeet_ready else ())
            + ((cohere_model.MODEL_ID,) if cohere_ready else ())
        )
        self._selected = selected if selected in valid_ids else "whistle"
        self._state = dict(
            available=parakeet_ready,
            downloaded=False,
            busy=parakeet_ready,
            downloading=False,
            percent=0,
            error=False,
            notice=None,
        )
        self._cohere = dict(
            available=cohere_ready,
            downloaded=False,
            busy=cohere_ready,
            downloading=False,
            percent=0,
            error=False,
            notice=None,
            local_override=False,
        )
        self._thread = None
        self._inspect_started = False
        self._inspected = threading.Event()
        if not defer_inspect:
            self.start_inspection()

    def start_inspection(self):
        with self.lock:
            if self._inspect_started or self.cancelled.is_set():
                return False
            self._inspect_started = True
            self._launch(self._inspect, target="inspect")
            return True

    def startup_cancellation(self, stopped):
        return _StartupCancellation(self.cancelled, stopped)

    def wait_inspected(self, *, cancelled=None):
        cancelled = cancelled or self.cancelled
        check_cancelled(cancelled)
        self.start_inspection()
        while not self._inspected.wait(0.1):
            check_cancelled(cancelled)
        check_cancelled(cancelled)

    def choice_for_job(self, *, cancelled=None):
        self.wait_inspected(cancelled=cancelled)
        return self.snapshot()["selected"]

    def snapshot(self):
        with self.lock:
            return dict(self._state, selected=self._selected, cohere=dict(self._cohere))

    def _change(self, **values):
        with self.lock:
            if all(self._state.get(key) == value for key, value in values.items()):
                return
            self._state.update(values)
        if not self.cancelled.is_set():
            self.changed()

    def _change_cohere(self, **values):
        with self.lock:
            if all(self._cohere.get(key) == value for key, value in values.items()):
                return
            self._cohere.update(values)
        if not self.cancelled.is_set():
            self.changed()

    def _choice(self, value):
        with self.lock:
            self._selected = value
            self.persist(value)

    def select(self, value):
        with self.lock:
            if value == "whistle":
                allowed = True
            elif value == self.pin.MODEL_ID:
                allowed = bool(self._state["available"] and self._state["downloaded"])
            elif value == cohere_model.MODEL_ID:
                allowed = bool(self._cohere["available"] and self._cohere["downloaded"])
            else:
                allowed = False
            if not allowed:
                return False
            previous = self._selected
            notice_changed = self._state.get("notice") is not None or self._cohere.get("notice") is not None
            self.preference = value
            self.persist_preference(value)
            self._choice(value)
            if self._state.get("notice") is not None:
                self._state["notice"] = None
            new_cohere_notice = (
                "models.cohereNano.nowDefault" if value == cohere_model.MODEL_ID and value != previous else None
            )
            if self._cohere.get("notice") != new_cohere_notice:
                self._cohere["notice"] = new_cohere_notice
                notice_changed = True
        if (value != previous or notice_changed) and not self.cancelled.is_set():
            self.changed()
        return True

    def _launch(self, operation, *, target="parakeet"):
        # A stalled HTTPS read must never join a non-daemon executor at exit.
        self._thread = threading.Thread(target=self._operate, args=(operation, target), daemon=True, name="ct-model-op")
        self._thread.start()

    def _operate(self, operation, target="parakeet"):
        try:
            loading = self._cohere_loading if target == "cohere" else self.loading
            with self._operations, loading:
                operation()
        except CancelledError:
            pass
        except Exception:
            LOG.exception("Optional speech model operation failed")
            if target == "cohere":
                self._change_cohere(error=True)
            else:
                self._change(error=True)
        finally:
            if target == "cohere":
                self._change_cohere(busy=False, downloading=False)
            else:
                self._refresh_eligibility()
                self._change(busy=False, downloading=False)
                if target == "inspect":
                    self._change_cohere(busy=False, downloading=False)
            self._inspected.set()

    def _unavailable(self, model_id, *, removing=False):
        """Publish availability, the resolved choice and its notice together."""
        with self.lock:
            state = self._cohere if model_id == cohere_model.MODEL_ID else self._state
            state.update(downloaded=False, notice=None)
            if state is self._cohere:
                state["local_override"] = False
            if removing:
                state.update(busy=True, error=False)
            elif not self._inspected.is_set():
                # Cohere is inspected first. Wait for Parakeet and any legacy
                # preference before persisting a fallback or announcing it.
                return
            self._resolve_choice_locked(removed=removing)
        if not self.cancelled.is_set():
            self.changed()

    def _invalid(self):
        self._unavailable(self.pin.MODEL_ID)
        self._discard_invalid(self.pin)

    def _invalid_cohere(self, *, remove_store=True):
        self._unavailable(cohere_model.MODEL_ID)
        if remove_store:
            self._discard_invalid(cohere_model)

    def _discard_invalid(self, pin, *, locked=False):
        try:
            if locked:
                # Another installer could repair this revision between locks.
                self.store._remove_published_locked(pin.MODEL_ID, pin.REVISION)
            else:
                self.store.remove(pin.MODEL_ID, pin.REVISION, cancelled=self.cancelled)
        except (OSError, ValueError):
            if self.pin is not parakeet_model:
                raise
            # A rejected path can also be unsafe to remove. Keep it disabled
            # and continue inspecting or starting the other recognizer.
            LOG.warning("Could not remove damaged weights for %s", pin.MODEL_ID, exc_info=True)

    def _verified_locked(self, pin):
        """Check and, if necessary, retire the same locked installation."""
        try:
            return self._verified_cohere() if pin is cohere_model else self._verified()
        except (OSError, ValueError):
            self._discard_invalid(pin, locked=True)
            return None

    def _verified(self):
        return self._installed_directory(self.pin)

    def _installed_directory(self, pin):
        directory = self.store.pinned_directory(pin, cancelled=self.cancelled)
        # About uses the local root notice. Restore it from the verified
        # revision before enabling the model, including after manual damage.
        self.store._check_directories(self.store.root)
        self.store.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        with regular_input(metadata_path(directory, NOTICE)) as source:
            notice = source.read(SMALL_LIMIT + 1)
        if not notice or len(notice) > SMALL_LIMIT:
            raise IntegrityError("Model notice size differs")
        # A normal startup or job only reads the notice. Avoid a file and
        # directory fsync per recognizer unless the About copy needs repair.
        about = self.store.root / "NOTICE.txt"
        try:
            with regular_input(about) as existing:
                if existing.read(len(notice) + 1) == notice:
                    return directory
        except (OSError, ValueError):
            pass
        try:
            _write(about, notice)
        except OSError as error:
            raise _NoticeUnavailable("Could not restore the downloaded model notice") from error
        return directory

    def _verified_cohere(self, *, cancelled=None):
        override = cohere_model.local_override_path()
        if override is not None:
            cohere_model.verify_model(override, cancelled=cancelled or self.cancelled)
            return override
        return self._installed_directory(cohere_model)

    def _retire_legacy(self):
        """Retire known old-ID installs only after the replacement is verified."""
        if self.pin is not parakeet_model:
            return
        for revision in self.pin.LEGACY_REVISIONS:
            try:
                self.store.remove(self.pin.LEGACY_MODEL_ID, revision, cancelled=self.cancelled)
            except (OSError, ValueError):
                # Cleanup cannot turn a verified new model into a bad download.
                # Startup inspection retries retirement on the next launch.
                LOG.warning("Could not retire the legacy Parakeet install", exc_info=True)

    def _inspect_cohere(self):
        if not self._cohere["available"]:
            return
        override = cohere_model.local_override_path()
        if override is not None:
            try:
                cohere_model.verify_model(override, cancelled=self.cancelled)
            except (OSError, ValueError):
                LOG.warning("Local ZIRMETO_COHERE_MODEL failed verification", exc_info=True)
                if self.snapshot()["selected"] == cohere_model.MODEL_ID:
                    self._invalid_cohere(remove_store=False)
                return
            self._change_cohere(downloaded=True, local_override=True)
            return
        try:
            directory = self.store._directory(cohere_model.MODEL_ID, cohere_model.REVISION)
        except (OSError, ValueError):
            self._invalid_cohere()
            return
        if not directory.exists():
            # An incomplete or in-flight download may be the only copy.
            return
        with self.store._lock(cohere_model.MODEL_ID, cohere_model.REVISION, self.cancelled):
            if self._verified_locked(cohere_model) is not None:
                self._change_cohere(downloaded=True, local_override=False)
                return
        self._unavailable(cohere_model.MODEL_ID)

    def _inspect(self):
        # A busy revision lock or an unwritable About copy should not hide
        # the other model or trigger cleanup of verified weights.
        for inspect, change in (
            (self._inspect_cohere, self._change_cohere),
            (self._inspect_parakeet, self._change),
        ):
            try:
                inspect()
            except (OSError, ValueError, _NoticeUnavailable):
                LOG.warning("Optional speech model inspection failed", exc_info=True)
                change(error=True)
        # Resolve once both inspections (including legacy choices) have finished.
        self._promote()

    def _inspect_parakeet(self):
        if not self._state["available"]:
            return
        try:
            directory = self.store._directory(self.pin.MODEL_ID, self.pin.REVISION)
        except (OSError, ValueError):
            self._invalid()
            return
        if not directory.exists():
            return
        # Serialize inspection with a different process removing the revision.
        with self.store._lock(self.pin.MODEL_ID, self.pin.REVISION, self.cancelled):
            directory = self._verified_locked(self.pin)
            if directory is not None:
                # Earlier versions persisted only the resolved choice. A saved
                # Whistle choice alongside valid Parakeet weights was explicit;
                # retain it. An absent/damaged revision was a fallback instead.
                if self.pin is parakeet_model and self.legacy_whistle:
                    with self.lock:
                        if self.preference == "auto":
                            self.preference = "whistle"
                            self.persist_preference("whistle")
                self._change(downloaded=True)
        if directory is None:
            self._unavailable(self.pin.MODEL_ID)
        else:
            self._retire_legacy()

    def download(self, model_id=None):
        if model_id == cohere_model.MODEL_ID:
            with self.lock:
                if self.cancelled.is_set() or not self._cohere["available"] or self._cohere["busy"]:
                    return False
                self.cohere_download_cancelled = threading.Event()
                self._change_cohere(busy=True, downloading=True, error=False, notice=None, percent=0)
                self._launch(self._download_cohere, target="cohere")
            return True
        with self.lock:
            if self.cancelled.is_set() or not self._state["available"] or self._state["busy"]:
                return False
            self.download_cancelled = threading.Event()
            self._change(busy=True, downloading=True, error=False, notice=None, percent=0)
            self._launch(self._download)
        return True

    def _download(self):
        event = self.download_cancelled
        manifest = self.store.fetch_manifest(cancelled=event)
        model = self.pin.check_manifest(manifest.model(self.pin.MODEL_ID, self.pin.REVISION))
        paths = {file.artifact.key: file.path for file in model.files}
        completed, current = {}, {}

        def progress(phase, key, count, total):
            if phase == "downloading":
                current[paths[key]] = count
            elif phase == "verifying":
                completed[key] = total
                current.pop(key, None)
            value = min(99, int((sum(current.values()) + sum(completed.values())) * 100 / self.pin.DOWNLOAD_BYTES))
            self._change(percent=max(self.snapshot()["percent"], value))

        try:
            self.store.download(
                self.pin.MODEL_ID, self.pin.REVISION, manifest=manifest, cancelled=event, progress=progress
            )
        except IntegrityError:
            # Try again must be able to repair a damaged published revision,
            # rather than repeatedly asking for a terminal-only removal.
            if self.store._directory(self.pin.MODEL_ID, self.pin.REVISION).exists():
                self._invalid()
            raise
        # ModelStore verified the exact manifest and notice before the atomic
        # publish. There is no second cancellable pass after publication.
        self._change(downloaded=True, percent=100)
        self._promote()
        self._retire_legacy()

    def _download_cohere(self):
        event = self.cohere_download_cancelled
        manifest = self.store.fetch_manifest(cancelled=event)
        model = cohere_model.check_manifest(manifest.model(cohere_model.MODEL_ID, cohere_model.REVISION))
        paths = {file.artifact.key: file.path for file in model.files}
        completed, current = {}, {}
        total_download = sum(file.artifact.size for file in model.files) or cohere_model.DOWNLOAD_BYTES

        def progress(phase, key, count, total):
            if phase == "downloading":
                current[paths[key]] = count
            elif phase == "verifying":
                completed[key] = total
                current.pop(key, None)
            value = min(99, int((sum(current.values()) + sum(completed.values())) * 100 / total_download))
            self._change_cohere(percent=max(self.snapshot()["cohere"]["percent"], value))

        try:
            self.store.download(
                cohere_model.MODEL_ID, cohere_model.REVISION, manifest=manifest, cancelled=event, progress=progress
            )
        except IntegrityError:
            if self.store._directory(cohere_model.MODEL_ID, cohere_model.REVISION).exists():
                self._invalid_cohere()
            raise
        self._change_cohere(downloaded=True, local_override=False, percent=100)
        self._promote()

    def _promote(self):
        with self.lock:
            changed = self._resolve_choice_locked()
        if changed and not self.cancelled.is_set():
            self.changed()

    def _resolve_choice_locked(self, *, removed=False):
        if self.pin is not parakeet_model or self.cancelled.is_set():
            return False
        # Only automatic selection can move between optional recognizers.
        # Keep an explicit preference for a later verified re-download.
        if (
            self.preference in ("auto", cohere_model.MODEL_ID)
            and self._cohere["available"]
            and self._cohere["downloaded"]
        ):
            choice = cohere_model.MODEL_ID
        elif (
            self.preference in ("auto", self.pin.MODEL_ID, self.pin.LEGACY_MODEL_ID)
            and self._state["available"]
            and self._state["downloaded"]
        ):
            choice = self.pin.MODEL_ID
        else:
            choice = "whistle"
        if self._selected == choice:
            return False
        self._state["notice"] = self._cohere["notice"] = None
        if choice == cohere_model.MODEL_ID:
            self._cohere["notice"] = "models.cohereNano.nowDefault"
        elif choice == self.pin.MODEL_ID:
            self._state["notice"] = "models.parakeetUltra.nowDefault"
        elif self.preference != "whistle":
            missing = self._selected if self.preference == "auto" else self.preference
            if missing == cohere_model.MODEL_ID:
                self._cohere["notice"] = (
                    "models.cohereNano.removedFallback" if removed else "models.cohereNano.invalidFallback"
                )
            else:
                self._state["notice"] = self.removed_notice if removed else self.invalid_notice
        self._choice(choice)
        return True

    def _refresh_eligibility(self):
        if self.pin is not parakeet_model:
            return
        if not self._state["available"]:
            self._change(suggestible=False)
            return
        try:
            allowed = self.capable()
            if allowed:
                plan = self.store.plan_new(self.pin.DOWNLOAD_BYTES, self.pin.INSTALLED_BYTES)
                allowed = plan.free_bytes - plan.required_bytes >= plan.reserve_bytes
        except (OSError, ValueError):
            allowed = False
        self._change(suggestible=allowed)

    def refresh_suggestion(self):
        # Settings can recheck a changed disk budget without blocking GTK or
        # starting a second model operation. Coalesce repeated refreshes.
        if self.cancelled.is_set() or not self._eligibility_lock.acquire(blocking=False):
            return

        def check():
            try:
                self._refresh_eligibility()
            finally:
                self._eligibility_lock.release()

        self._eligibility_thread = threading.Thread(target=check, daemon=True, name="ct-model-cap")
        self._eligibility_thread.start()

    def cancel_download(self, model_id=None):
        if model_id == cohere_model.MODEL_ID:
            self.cohere_download_cancelled.set()
            return
        self.download_cancelled.set()

    def remove(self, model_id=None):
        if model_id == cohere_model.MODEL_ID:
            with self.lock:
                if self.cancelled.is_set() or self._cohere["busy"] or self._cohere["local_override"]:
                    return False
                self._unavailable(cohere_model.MODEL_ID, removing=True)
                self._launch(
                    lambda: self.store.remove(cohere_model.MODEL_ID, cohere_model.REVISION, cancelled=self.cancelled),
                    target="cohere",
                )
            return True
        with self.lock:
            if self.cancelled.is_set() or not self._state["available"] or self._state["busy"]:
                return False
            self._unavailable(self.pin.MODEL_ID, removing=True)
            self._launch(lambda: self.store.remove(self.pin.MODEL_ID, self.pin.REVISION, cancelled=self.cancelled))
        return True

    @contextmanager
    def _starting(self, loading, cancelled):
        """Stop can arrive before a child exists for the queue to cancel."""
        cancelled = cancelled or self.cancelled
        while not loading.acquire(timeout=0.05):
            check_cancelled(cancelled)
        try:
            check_cancelled(cancelled)
            yield cancelled
        finally:
            loading.release()

    def start_parakeet(self, bundle, *, register, cancelled=None):
        """Start the model the queue chose at job start.

        A new preference or automatic promotion affects the next job. Removal
        and failed verification still prevent loading missing or bad weights.
        register makes the child cancellable by the queue before start().
        """
        with self._starting(self.loading, cancelled) as cancelled:
            snap = self.snapshot()
            if not snap["available"] or not snap["downloaded"]:
                return None
            with self.store._lock(self.pin.MODEL_ID, self.pin.REVISION, cancelled):
                directory = self._verified_locked(self.pin)
                if directory is not None:
                    client = self.client_factory(bundle, directory, runtime_path(), timeout=120)
                    register(client)
                    client.start()
                    return client
            self._unavailable(self.pin.MODEL_ID)
            return None

    def start_cohere(self, bundle, *, register, cancelled=None):
        """Honor the same job-start choice and recheck the GGUF before loading."""
        with self._starting(self._cohere_loading, cancelled) as cancelled:
            snap = self.snapshot()["cohere"]
            if not snap["available"] or not snap["downloaded"]:
                return None
            override = cohere_model.local_override_path()
            if override is not None:
                try:
                    target = self._verified_cohere(cancelled=cancelled)
                except (OSError, ValueError):
                    self._invalid_cohere(remove_store=False)
                    return None
                client = self.cohere_client_factory(bundle, target, transcribe_runtime_path(), timeout=120)
                register(client)
                client.start()
                return client
            with self.store._lock(cohere_model.MODEL_ID, cohere_model.REVISION, cancelled):
                directory = self._verified_locked(cohere_model)
                if directory is not None:
                    client = self.cohere_client_factory(bundle, directory, transcribe_runtime_path(), timeout=120)
                    register(client)
                    client.start()
                    return client
            self._unavailable(cohere_model.MODEL_ID)
            return None

    def close(self):
        self.cancelled.set()
        self.download_cancelled.set()
        self.cohere_download_cancelled.set()
