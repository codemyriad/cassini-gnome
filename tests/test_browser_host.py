# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise production stdio and cleanup, without launching any desktop app."""

import base64
import io
import json
import os
import struct
import subprocess
import sys
from pathlib import Path

import pytest
from conformance_host import main as serve

from cassini_talk import browser_control_host, browser_host
from cassini_talk.recording_session import ProtocolError, RecordingSession, WAVWriter, read_message, write_message

ROOT = Path(__file__).resolve().parents[1]
START = {"type": "start"}
TRACK = dict(type="track", id="one", label=None, kind="remote", sampleRate=48000, channels=1)
AUDIO = dict(type="audio", id="one", sequence=0, offsetMs=0, pcm=base64.b64encode(b"\x01\x00" * 480).decode())


def invoke(tmp_path, messages, **options):
    incoming, outgoing = io.BytesIO(), io.BytesIO()
    for message in messages:
        write_message(incoming, message)
    incoming.seek(0)
    code = serve(tmp_path, incoming, outgoing)
    outgoing.seek(0)
    replies = []
    while (reply := read_message(outgoing)) is not None:
        replies.append(reply)
    return code, replies


CONFORMANCE = [
    sys.executable,
    str(ROOT / "browser-protocol/conformance/run.py"),
    str(ROOT / "tests/conformance_host.py"),
]


def meson_runs_conformance():
    """True in Meson's pytest-N shards when this build registers its own
    browser-protocol-conformance test with this exact command (src/meson.build).

    The skip depends on the build registering that test, not on this `meson
    test` running it: a shard-only run (`meson test pytest-4`, `--suite pytest`)
    runs conformance nowhere, so run browser-protocol-conformance too. CI runs
    every shard in a full `meson test`, and build-aux/ci/check_pytest_ran.py
    accepts the skip below only where that test passed. Every pytest run outside
    the shards (Recording's host run, a developer's) runs it here.
    """
    build = os.environ.get("CASSINI_TEST_BUILD")
    if not os.environ.get("CASSINI_TEST_SHARD") or not build:
        return False
    tests = json.loads((Path(build) / "meson-info/intro-tests.json").read_text())
    same = [os.path.realpath(part) for part in CONFORMANCE]
    return any(
        test["name"] == "browser-protocol-conformance" and [os.path.realpath(part) for part in test["cmd"]] == same
        for test in tests
    )


def test_canonical_conformance(tmp_path):
    # The runner validates against the JSON schemas; meson treats these as optional too.
    pytest.importorskip("jsonschema")
    pytest.importorskip("rfc3339_validator")
    if meson_runs_conformance():
        pytest.skip("Meson's browser-protocol-conformance runs this command in this build")
    result = subprocess.run(
        CONFORMANCE,
        # The runner makes each case's private Library under TMPDIR.
        env={**os.environ, "TMPDIR": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    count = len(json.loads((ROOT / "browser-protocol/conformance/vectors.json").read_text()))
    assert f"{count} passed, 0 failed" in result.stdout


@pytest.mark.parametrize(
    ("shard", "name", "command", "skipped"),
    [
        ("1/4", "browser-protocol-conformance", CONFORMANCE, True),
        (None, "browser-protocol-conformance", CONFORMANCE, False),  # Recording's host pytest
        ("1/4", "browser-protocol-conformance", CONFORMANCE[:2] + ["control_host.py"], False),
        ("1/4", "browser-control-conformance", CONFORMANCE, False),
    ],
    ids=["meson-runs-it", "no-shard", "another-command", "not-registered"],
)
def test_conformance_is_left_to_meson_only_where_meson_runs_the_same_command(
    tmp_path, monkeypatch, shard, name, command, skipped
):
    (tmp_path / "meson-info").mkdir()
    (tmp_path / "meson-info/intro-tests.json").write_text(json.dumps([dict(name=name, cmd=command)]))
    monkeypatch.setenv("CASSINI_TEST_BUILD", str(tmp_path))
    if shard is None:
        monkeypatch.delenv("CASSINI_TEST_SHARD", raising=False)
    else:
        monkeypatch.setenv("CASSINI_TEST_SHARD", shard)
    assert meson_runs_conformance() is skipped


def test_pinned_contract_integrity():
    subprocess.run(
        [sys.executable, str(ROOT / "browser-protocol/verify.py"), "--pinned", str(ROOT / "browser-extension")],
        check=True,
    )


def test_eof_finalizes_without_launching(tmp_path):
    code, replies = invoke(tmp_path, [START, TRACK, AUDIO])
    assert code == 0
    manifest = json.loads((Path(replies[0]["path"]) / "session.json").read_text())
    assert manifest["state"] == "interrupted"
    assert manifest["tracks"][0]["frames"] == 480


@pytest.mark.parametrize(
    "payload",
    [
        b'{"type":"start","type":"stop"}',
        b'{"a":NaN}',
        b'{"a":Infinity}',
        b'{"a":"\xff"}',
        b'{"a":"\\ud800"}',
        b'{"a":' + b"[" * 64 + b"0" + b"]" * 64 + b"}",
    ],
)
def test_strict_framing_error_response(tmp_path, payload):
    incoming = io.BytesIO(struct.pack("=I", len(payload)) + payload)
    outgoing = io.BytesIO()
    assert serve(tmp_path, incoming, outgoing) == 1
    outgoing.seek(0)
    assert read_message(outgoing)["code"] == "framing"
    assert read_message(outgoing) is None
    assert not list(tmp_path.iterdir())


def test_close_failure_is_io_and_partial_session_survives(tmp_path, monkeypatch):
    original = WAVWriter.close

    def fail_close(self):
        original(self)
        raise OSError("disk sync failed")

    monkeypatch.setattr(WAVWriter, "close", fail_close)
    code, replies = invoke(tmp_path, [START, TRACK, AUDIO, {"type": "stop"}])
    assert code == 1 and replies[-1]["code"] == "io"
    manifest = json.loads((Path(replies[0]["path"]) / "session.json").read_text())
    assert manifest["state"] == "interrupted" and manifest["problemKind"] == "io"
    assert manifest["tracks"][0]["frames"] == 480


def test_injected_wav_size_limit(tmp_path):
    writer = WAVWriter(tmp_path / "tiny.wav", 48000, 1, max_bytes=4)
    try:
        writer.append(b"\x01\x00" * 2)
        with pytest.raises(ProtocolError, match="size limit") as error:
            writer.append(b"\x01\x00")
        assert error.value.code == "limit" and writer.frames == 2
    finally:
        writer.close()


def test_checkpoint_uses_injected_clock_and_audio_before_metadata(tmp_path, monkeypatch):
    now = [0.0]
    session = RecordingSession(tmp_path, clock=lambda: now[0])
    session.add_track("one", None, "remote", 48000, 1)
    assert "startOffsetMs" not in session.manifest["tracks"][0]
    events = []
    sync = os.fsync
    monkeypatch.setattr(os, "fsync", lambda fd: (events.append(os.readlink(f"/proc/self/fd/{fd}")), sync(fd))[1])
    now[0] = 1.1
    session.append("one", b"\x01\x00" * 480, 50)
    assert events[0].endswith(".wav") and events[1].endswith("session.tmp")
    assert events[2] == str(session.directory)
    session.finish()


def test_append_failure_retains_io_reason(tmp_path, monkeypatch):
    def fail_append(self, data):
        raise OSError("disk full")

    monkeypatch.setattr(WAVWriter, "append", fail_append)
    code, replies = invoke(tmp_path, [START, TRACK, AUDIO])
    assert code == 1 and replies[-1]["code"] == "io"
    manifest = json.loads((Path(replies[0]["path"]) / "session.json").read_text())
    assert manifest["state"] == "interrupted" and manifest["problemKind"] == "io"


def test_huge_json_integer_offset_has_chunk_error(tmp_path):
    code, replies = invoke(tmp_path, [START, TRACK, {**AUDIO, "offsetMs": 10**400}])
    assert code == 1 and replies[-1]["code"] == "chunk"


def test_installed_host_supplies_player_environment(tmp_path):
    share = tmp_path / "local/share"
    data = share / "cassini-talk"
    package = data / "cassini_talk"
    package.mkdir(parents=True)
    (package / "__init__.py").touch()
    (package / "browser_host.py").write_text(
        "import json,os\ndef main(**kwargs):\n"
        " print(json.dumps(dict(kwargs,schemas=os.environ.get('GSETTINGS_SCHEMA_DIR'),data=os.environ.get('XDG_DATA_DIRS'))))\n"
        " return 0\n"
    )
    schemas = share / "glib-2.0/schemas"
    schemas.mkdir(parents=True)
    (schemas / "gschemas.compiled").touch()
    bindir = tmp_path / "local/bin"
    script = tmp_path / "host.py"
    script.write_text(
        (ROOT / "src/cassini-browser-host.in")
        .read_text()
        .replace("@pkgdatadir@", str(data))
        .replace("@bindir@", str(bindir))
    )
    env = {key: value for key, value in os.environ.items() if key not in ("GSETTINGS_SCHEMA_DIR", "XDG_DATA_DIRS")}
    result = subprocess.run([sys.executable, str(script)], env=env, capture_output=True, text=True, check=True)
    values = json.loads(result.stdout)
    assert values["schemas"] == str(schemas)
    assert values["data"].split(":")[0] == str(share)
    assert values["app_path"] == str(bindir / "cassini-talk")


# -- the thin hosts (D-1441): frame <-> line relays to the browser service --


def frame(packet):
    data = json.dumps(packet).encode()
    return struct.pack("=I", len(data)) + data


def read_frames(fd):
    replies, data = [], b""
    while chunk := os.read(fd, 65536):
        data += chunk
    while data:
        (size,) = struct.unpack("=I", data[:4])
        replies.append(json.loads(data[4 : 4 + size]))
        data = data[4 + size :]
    return replies


def relay_through(tmp_path, run, frames, answer):
    """Run a host against a fake service: `answer(lines)` -> lines to send back."""
    import socket
    import threading

    path = tmp_path / "service.sock"
    received = []
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(str(path))
        server.listen()

        def service():
            connection, _ = server.accept()
            with connection, connection.makefile("rwb") as stream:
                lines = [json.loads(stream.readline()) for _ in range(answer["expect"])]
                received.extend(lines)
                for reply in answer["reply"]:
                    stream.write(json.dumps(reply).encode() + b"\n")
                stream.flush()

        worker = threading.Thread(target=service, daemon=True)
        worker.start()
        stdin_r, stdin_w = os.pipe()
        stdout_r, stdout_w = os.pipe()
        os.write(stdin_w, b"".join(frame(p) for p in frames))
        # Chrome keeps its port open while it waits for answers: the relay ends
        # when the service closes, with every reply forwarded.
        assert run(path, stdin_r, stdout_w) == 0
        os.close(stdin_w)
        os.close(stdout_w)
        os.close(stdin_r)
        worker.join(10)
        replies = read_frames(stdout_r)
        os.close(stdout_r)
    return received, replies


def test_audio_host_relays_frames_as_lines_after_its_role_and_answers_in_flight(tmp_path, monkeypatch):
    monkeypatch.delenv("CASSINI_CONTROL_SOCKET", raising=False)
    sent = [START, TRACK, AUDIO, {**AUDIO, "sequence": 1}]
    acks = [dict(type="ack", id="one", sequence=n) for n in (0, 1)]
    received, replies = relay_through(
        tmp_path,
        lambda path, stdin, stdout: browser_host.relay(dict(role="audio"), path=path, stdin=stdin, stdout=stdout),
        sent,
        dict(expect=5, reply=[dict(type="started", path="/p"), dict(type="ok"), *acks]),
    )
    # Every frame reaches the service before any reply: acknowledgements are windowed.
    assert received == [dict(role="audio"), *sent]
    assert replies == [dict(type="started", path="/p"), dict(type="ok"), *acks]


def test_control_host_names_its_browser_then_relays(tmp_path, monkeypatch):
    monkeypatch.delenv("CASSINI_CONTROL_SOCKET", raising=False)
    monkeypatch.setattr(browser_control_host, "parent_browser_info", lambda: dict(browserName="Chromium"))
    hello = dict(type="hello", version=1, capabilities=["calls-v2"])
    received, replies = relay_through(
        tmp_path,
        lambda path, stdin, stdout: browser_control_host.main(path=path, stdin=stdin, stdout=stdout),
        [hello],
        dict(expect=2, reply=[dict(type="configure", capabilities=["calls-v2"])]),
    )
    assert received == [dict(role="extension", browserName="Chromium"), hello]
    assert replies == [dict(type="configure", capabilities=["calls-v2"])]


def test_conformance_endpoint_takes_frames_without_a_role_line(tmp_path, monkeypatch):
    monkeypatch.setenv("CASSINI_CONTROL_SOCKET", str(tmp_path / "service.sock"))
    hello = dict(type="hello", version=1)
    received, _ = relay_through(
        tmp_path,
        lambda path, stdin, stdout: browser_host.relay(dict(role="extension"), stdin=stdin, stdout=stdout),
        [hello],
        dict(expect=1, reply=[]),
    )
    assert received == [hello]


def test_a_host_without_the_service_refuses_its_first_request_at_once(tmp_path, monkeypatch):
    monkeypatch.delenv("CASSINI_CONTROL_SOCKET", raising=False)
    stdin_r, stdin_w = os.pipe()
    stdout_r, stdout_w = os.pipe()
    os.write(stdin_w, frame(START))
    os.close(stdin_w)
    code = browser_host.relay(
        dict(role="audio"),
        path=tmp_path / "absent.sock",
        stdin=stdin_r,
        stdout=stdout_w,
        refuse=browser_host.NOT_RUNNING,
    )
    os.close(stdout_w)
    os.close(stdin_r)
    assert code == 0 and read_frames(stdout_r) == [browser_host.NOT_RUNNING]
    os.close(stdout_r)
    assert not list(tmp_path.iterdir())


def test_the_hosts_import_nothing_from_the_app():
    for module in (browser_host, browser_control_host):
        source = Path(module.__file__).read_text()
        imports = [line for line in source.splitlines() if line.startswith(("from ", "import "))]
        assert not [
            line for line in imports if "cassini" in line or line.startswith("from .") and "browser_host " not in line
        ]
