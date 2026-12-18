# SPDX-License-Identifier: GPL-3.0-or-later
"""File verification and import order in the Cohere and Parakeet children."""

import hashlib
import json
import sys
import threading
from unittest.mock import Mock

import pytest

from zirmeto import whistle_client, whistle_worker
from zirmeto.cohere_client import CohereClient
from zirmeto.parakeet_client import ParakeetClient


def test_only_whistle_verifies_a_preload_in_the_parent(tmp_path, monkeypatch):
    verify = Mock(side_effect=ValueError("Invalid shared object"))
    monkeypatch.setattr(whistle_client, "verify_bundle", verify)
    monkeypatch.setenv("LD_PRELOAD", "/untrusted.so")
    monkeypatch.setenv("NEEDLE3_LIB_PATH", "/untrusted")
    for cls in (CohereClient, ParakeetClient):
        worker = cls(tmp_path, tmp_path, tmp_path)
        assert worker.worker_command()[2] == str(tmp_path.resolve())
        assert not {"LD_PRELOAD", "NEEDLE3_LIB_PATH"}.intersection(worker.worker_environment())
    verify.assert_not_called()
    with pytest.raises(ValueError, match="Invalid shared object"):
        whistle_client.WhistleClient(tmp_path)
    verify.assert_called_once_with(tmp_path)


def test_detector_only_checks_the_vad_and_still_rejects_bad_bytes(tmp_path, monkeypatch):
    monkeypatch.setattr(whistle_worker.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(sys, "platform", "linux")
    model = tmp_path / "silero_vad.onnx"
    model.write_bytes(b"vad")
    pins = {"whistle.cact": "0" * 64, model.name: hashlib.sha256(b"vad").hexdigest()}
    (tmp_path / "pins.json").write_text(json.dumps(dict(platform="manylinux2014_x86_64", installed=pins)))
    (tmp_path / "manifest.json").write_text(json.dumps({**pins, "libzirmeto_whistle_cpu.so": "0" * 64}))
    monkeypatch.setattr(whistle_worker, "onnxruntime_dir", lambda: None)
    detector = Mock()
    monkeypatch.setitem(sys.modules, "zirmeto.speech_pipeline", detector)
    bundle, _ = whistle_worker.speech_detector(tmp_path)
    assert bundle == tmp_path.resolve()
    detector.SpeechDetector.assert_called_once_with(model)
    # Whistle itself still requires the weights, which are absent from this fixture.
    with pytest.raises(FileNotFoundError):
        whistle_worker.verify_bundle(tmp_path)
    model.write_bytes(b"bad")
    with pytest.raises(ValueError, match="SHA256 mismatch"):
        whistle_worker.speech_detector(tmp_path)
    detector.SpeechDetector.assert_called_once_with(model)


@pytest.mark.parametrize("failure", [None, "detector", "private", "import"])
def test_worker_checks_assets_before_using_private_runtime(tmp_path, monkeypatch, failure):
    private = tmp_path / "private"
    path = list(sys.path)
    monkeypatch.setattr(sys, "path", path.copy())
    monkeypatch.setattr(whistle_worker, "onnxruntime_dir", lambda: private)
    model, detector = Mock(), object()
    events = []

    def step(name):
        events.append(name)
        if failure == name:
            raise ValueError(failure)

    def verify(bundle, *, detector_only):
        assert bundle == tmp_path and detector_only
        step("detector")
        return bundle, None

    def verify_private(root):
        assert root == private and sys.path == path
        step("private")
        return private

    class Pipeline:
        @property
        def SpeechDetector(self):
            assert threading.current_thread() is threading.main_thread()
            assert sys.path[0] == str(private)
            step("import")
            return lambda _vad: detector

    monkeypatch.setattr(whistle_worker, "_verify_bundle_files", verify)
    monkeypatch.setattr(whistle_worker, "verify_onnxruntime", verify_private)
    monkeypatch.setitem(sys.modules, "zirmeto.speech_pipeline", Pipeline())

    def start():
        with whistle_worker.loading_recognizer(lambda *_: model, tmp_path, tmp_path):
            return whistle_worker.speech_detector(tmp_path)

    order = ["detector", "private", "import"]
    if failure:
        with pytest.raises(ValueError, match=failure):
            start()
        model.close.assert_called_once_with()
        assert events == order[: order.index(failure) + 1]
        if failure != "import":
            assert sys.path == path
    else:
        assert start() == (tmp_path, detector)
        assert events == order
        model.close.assert_not_called()
