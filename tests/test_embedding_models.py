# SPDX-License-Identifier: GPL-3.0-or-later
"""The desktop download pin and Preferences controls for local semantic search."""

import errno
import socket
from dataclasses import replace
from types import SimpleNamespace

import pytest

from cassini_talk import embedding_model as pin
from cassini_talk.model_manifest import Artifact, Model, ModelFile


def desktop_model():
    files = []
    for name, p in pin.PIN["files"].items():
        artifact = Artifact(name, p["url"], p["downloadBytes"], p["artifactSHA256"], p["size"], p["sha256"])
        files.append(ModelFile(name, artifact, True))
    return Model(pin.MODEL_ID, pin.REVISION, "", "Apache-2.0", tuple(files), "", "")


def test_manifest_verifies_both_forms_and_urls_before_downloading():
    model = desktop_model()
    assert pin.check_manifest(model) is model
    assert (model.download_bytes, model.installed_bytes) == (288733465, 318909106)
    file, *rest = model.files
    for changes in (dict(size=1), dict(sha256="0" * 64), dict(uncompressed_sha256="1" * 64), dict(url="unexpected")):
        bad_file = replace(file, artifact=replace(file.artifact, **changes))
        with pytest.raises(ValueError):
            pin.check_manifest(replace(model, files=(bad_file, *rest)))


def test_model_controller_tracks_verified_publication_and_removal(tmp_path):
    from cassini_talk.embedding_models import EmbeddingModels

    model = desktop_model()
    operations = []

    def download(model_id, revision, *, manifest, cancelled, progress):
        assert (model_id, revision) == (pin.MODEL_ID, pin.REVISION)
        for file in model.files:
            n = file.artifact.size
            progress("downloading", file.artifact.key, n, n)
            progress("verifying", file.path, n, n)
        operations.append("install")

    store = SimpleNamespace(
        _directory=lambda *_: tmp_path / "absent",
        fetch_manifest=lambda **_: SimpleNamespace(model=lambda *_: model),
        download=download,
        remove=lambda *_args, **_kwargs: operations.append("remove"),
    )
    manager = EmbeddingModels(lambda: None, store=store)
    try:
        manager.wait_inspected()
        assert manager.download()
        manager._thread.join(5)
        assert manager.snapshot()["downloaded"] and manager.snapshot()["percent"] == 100
        assert manager.remove()
        manager._thread.join(5)
        assert not manager.snapshot()["downloaded"]
        assert operations == ["install", "remove"]
    finally:
        manager.close()


@pytest.mark.parametrize(
    ("exception", "message"),
    [
        (TimeoutError(), "models.semanticSearch.downloadTimedOut"),
        (socket.gaierror(), "models.semanticSearch.downloadOffline"),
        (OSError(errno.ENOSPC, "full"), "models.semanticSearch.downloadNoSpace"),
        (ValueError("pin mismatch"), "models.semanticSearch.downloadFailed"),
    ],
)
def test_download_failures_keep_lexical_available(tmp_path, exception, message):
    from cassini_talk.embedding_models import EmbeddingModels

    def fail(**_):
        raise exception

    store = SimpleNamespace(_directory=lambda *_: tmp_path / "absent", fetch_manifest=fail)
    manager = EmbeddingModels(lambda: None, store=store)
    try:
        manager.wait_inspected()
        manager.download()
        manager._thread.join(5)
        state = manager.snapshot()
        assert state["error"] and state["detail"] == message
        assert not state["downloaded"] and not state["busy"]
    finally:
        manager.close()
