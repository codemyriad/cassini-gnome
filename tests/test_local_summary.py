# SPDX-License-Identifier: GPL-3.0-or-later
import hashlib
import io
import json
import os
import select
import signal
import subprocess
import sys
from contextlib import nullcontext, suppress
from unittest.mock import Mock

import pytest

from cassini_talk import local_llm as llm
from cassini_talk import local_summary as summary

# codemyriad/cassini-ux contract/local-llm-tiers.json
UX_COMMIT = "60778129f138a148c622dc8569ca57b2a0ff8f00"
DIGEST = "204a1487e85135e0952884ca73f5dd5aef1299f958868ba00288365ea54fb2b5"


def test_catalog_pin():
    assert hashlib.sha256(llm.CATALOG.read_bytes()).hexdigest() == DIGEST, UX_COMMIT


@pytest.mark.parametrize(
    "ram,disk,vram,tier,kv",
    [
        (3.49, 50, 0, None, None),
        (3.5, 3.5, 0, "low-ram", "q8_0"),
        (7.5, 6, 0, "balanced", "q8_0"),
        (10.5, 6, 0, "balanced", "f16"),
        (13, 30, 7, "balanced", "q8_0"),
        (1, 30, 10.5, "balanced", "f16"),
        (1, 12, 12, "near-luna", "q8_0"),
        (14.5, 12, 0, "near-luna", "q8_0"),
        (32, 5, 20, "low-ram", "q8_0"),
        (32, 3, 20, None, None),
    ],
)
def test_select(ram, disk, vram, tier, kv):
    model = llm.select(llm.Hardware(ram, disk, vram)) or {}
    assert (model.get("tier"), model.get("kv_cache")) == (tier, kv)


def test_probe(monkeypatch, tmp_path):
    monkeypatch.setattr(llm.Path, "read_text", lambda self: "MemTotal: 99999999 kB\nMemAvailable: 4194304 kB")
    devices = Mock(
        return_value="Available devices:\n  CUDA0: A (12288 MiB, 8192 MiB free)\n  Vulkan1: B (8192 MiB, 6144 MiB free)\n"
    )
    monkeypatch.setattr(llm.subprocess, "check_output", devices)
    monkeypatch.setattr(llm.os, "statvfs", lambda path: Mock(f_bavail=2**21, f_frsize=4096))
    assert llm.probe(tmp_path) == llm.Hardware(4, 8, 8)

    assert devices.call_count == 1
    assert devices.call_args.args[0] == ["llama-server", "--list-devices"]


@pytest.mark.parametrize("listing", ["Available devices:\n", "CPU: host (16384 MiB, 12288 MiB free)", "invalid"])
def test_cpu_only_server_uses_ram_gate(monkeypatch, tmp_path, listing):
    monkeypatch.setattr(llm.Path, "read_text", lambda self: "MemAvailable: 9437184 kB")
    monkeypatch.setattr(llm.os, "statvfs", lambda path: Mock(f_bavail=2**22, f_frsize=4096))

    def output(args, **kwargs):
        return "12288\n" if args[0] == "nvidia-smi" else listing

    monkeypatch.setattr(llm.subprocess, "check_output", output)
    model = llm.select(llm.probe(tmp_path))
    assert model["tier"] == "balanced" and not model["gpu"]


def test_server_dies_with_parent(tmp_path):
    # Run the real server context in a disposable parent. Publish the PID
    # only after exec succeeds, and isolate any abandoned socket directory.
    script = """
import signal, sys
from cassini_talk import local_llm as llm
from tempfile import TemporaryDirectory
llm.TemporaryDirectory = lambda dir: TemporaryDirectory(dir=sys.argv[1])
llm.command = lambda model, address: [sys.executable, "-c", "import signal; signal.pause()"]
llm.inference_gate.suspended = lambda: False
llm.Backend.request = lambda *args: {}
spawn = llm.subprocess.Popen
def start(*args, **kwargs):
    process = spawn(*args, **kwargs)
    print(process.pid, flush=True)
    return process
llm.subprocess.Popen = start
with llm.server({}):
    signal.pause()
"""
    env = dict(os.environ, PYTHONPATH=str(llm.CATALOG.parent.parent))
    with subprocess.Popen([sys.executable, "-c", script, str(tmp_path)], env=env, stdout=subprocess.PIPE) as parent:
        try:
            assert select.select([parent.stdout], [], [], 10)[0]
            pid = int(parent.stdout.readline())
            fd = os.pidfd_open(pid)
        finally:
            parent.kill()
            parent.wait()
        try:
            assert select.select([fd], [], [], 10)[0], "server survived SIGKILL of its parent"
        finally:
            with suppress(ProcessLookupError):
                signal.pidfd_send_signal(fd, signal.SIGKILL)
            os.close(fd)


@pytest.mark.parametrize("ram,budget", [(4, 0), (16, 1024)])
def test_reasoning_and_cache(ram, budget):
    model = llm.select(llm.Hardware(ram, 20))
    args = " ".join(llm.command(dict(model, path="local"), "test.sock"))
    assert "-ctk q8_0 -ctv q8_0 -fa on" in args
    backend = llm.Backend("", model)
    backend.request = Mock(return_value={"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]})
    backend.complete("s", "u", 100)
    payload = backend.request.call_args.args[1]
    assert payload["temperature"] == 0 and payload["max_tokens"] == 100 + budget
    assert "repeat_penalty" not in payload
    if budget:
        assert "--reasoning on --reasoning-budget 1024 --reasoning-format deepseek" in args
    else:
        assert "--reasoning off --reasoning-budget 0" in args
        assert payload["chat_template_kwargs"] == {"enable_thinking": False}


VALID = "# Meeting Summary\n## Overview\nAtlas launches Friday.\n" + "".join(
    h + "\nNone.\n" for h in summary.HEADINGS[2:]
)
TRANSCRIPT = "[10:23] Zoë O’Neil: Atlas launches Friday.\n李: Yes.\nZoë O’Neil: Agreed."


def test_verify():
    assert summary.verify("<think>draft</think><thought>idea</thought>\n```md\n" + VALID + "```", "stop") == (
        VALID.strip(),
        [],
    )
    for bad in (
        summary._CASSINI_TEMPLATE,
        VALID + "- Point 123",
        VALID + "## Decisions",
        VALID.replace("Atlas launches Friday.", "None."),
        VALID.replace("## Overview", "## Decisions"),
        VALID.replace("None.", "", 1),
        VALID + "word two three four " * 3,
    ):
        assert summary.verify(bad, "stop")[1]
    assert summary.verify(VALID, "length")[1]


class Fake:
    model = llm.select(llm.Hardware(4, 8))
    count = staticmethod(len)

    def __init__(self, *responses):
        self.responses = iter(responses)
        self.calls = []

    def complete(self, system, user, limit, **options):
        self.calls.append((system, user, options))
        return next(self.responses), "stop"


def test_two_stages(monkeypatch, tmp_path, capsys):
    fake = Fake(
        "Atlas release timeline",
        VALID,
        '{"candidates":["Weekly Team Sync","Atlas launch review","Atlas Friday launch schedule"]}',
    )
    (tmp_path / (fake.model["id"] + ".gguf")).touch()
    monkeypatch.setattr(summary.sys, "stdin", io.StringIO(TRANSCRIPT))
    monkeypatch.setattr(summary.inference_gate, "embedding_slot", nullcontext)
    monkeypatch.setattr(llm, "probe", lambda path: llm.Hardware(32, 32))
    monkeypatch.setattr(llm, "server", lambda model: nullcontext(fake))
    monkeypatch.setattr(summary, "language", lambda text: "en")
    assert summary.main([str(tmp_path)]) == 0
    events = list(map(json.loads, capsys.readouterr().out.splitlines()))
    assert events == [
        {"draft": "Atlas release timeline"},
        {"title": "Atlas Friday launch schedule", "summary": VALID.strip(), "tier": "low-ram"},
    ]
    draft, (system, user, options), final = fake.calls
    assert draft[1] == TRANSCRIPT
    assert "Zoë O’Neil, 李." in system and system.count("Zoë") == 1
    assert "cancelled" in system and "explicitly agreed" in system and "Template:" in system
    assert user.endswith(TRANSCRIPT) and not options
    assert final[1] == VALID.strip() and final[2]["response_format"] == summary.TITLE_SCHEMA


def test_repair():
    fake = Fake(VALID + "A very long repeated statement\n" * 4, VALID)
    assert summary.summarize(fake, TRANSCRIPT, (), "en") == VALID.strip()
    assert "repetition loop" in fake.calls[1][1]
    assert fake.calls[1][2] == {"repeat_penalty": 1.12}
    fake = Fake(summary._CASSINI_TEMPLATE, "incomplete")
    with pytest.raises(ValueError):
        summary.summarize(fake, TRANSCRIPT, (), "en")
    assert len(fake.calls) == 2 and not fake.calls[1][2]
    assert "placeholders" in fake.calls[1][1]


def test_long_input():
    text = "Ada: start\n" + "Ada: another word\n" * 50000 + "Ada: wrap up"
    assert summary.speakers(text) == ("Ada",)
    result = summary.fit(Fake(), text, 10000)
    assert len(result) <= 10000 and result.startswith("Ada: start") and result.endswith("wrap up")


def test_multilingual_plain_fallback():
    assert (
        summary.pick("1. Riunione di aggiornamento\n2. Lancio di Atlas venerdì", (), "it") == "Lancio di Atlas venerdì"
    )
    assert summary.pick("会议纪要\n发布计划调整", (), "zh") == "发布计划调整"
    assert not summary.pick("Weekly Team Sync", (), "en")


def test_schema_fallback():
    fake = Fake()
    fake.complete = Mock(side_effect=[llm.UnsupportedFormat(), ("1. Weekly team sync\n2. Friday Atlas launch", "stop")])
    assert summary.title(fake, VALID, (), "en", True) == "Friday Atlas launch"
    assert fake.complete.call_args.kwargs == {}


def test_pressure_releases_server(monkeypatch):
    process = Mock()
    process.poll.return_value = None
    monkeypatch.setattr(llm.subprocess, "Popen", Mock(return_value=process))
    monkeypatch.setattr(llm.inference_gate, "suspended", lambda: True)
    monkeypatch.setattr(llm.Backend, "request", Mock(return_value={}))
    # Drive a watchdog tick deterministically during generation.
    monitor = Mock()

    def thread(target, daemon):
        monitor.tick = target
        return monitor

    monkeypatch.setattr(llm.threading, "Thread", thread)
    monkeypatch.setattr(llm.threading.Event, "wait", lambda self, timeout: self.is_set())
    with pytest.raises(BlockingIOError), llm.server(dict(Fake.model, path="local")):
        monitor.tick()
        raise ConnectionResetError
    process.kill.assert_called()
    process.wait.assert_called_once()


@pytest.mark.parametrize(
    "opening,closing",
    [
        ("<think>", "</think>"),
        ("<thought>", "</thought>"),
        ("[Start thinking]", "[End thinking]"),
        ("<|thought|>", "<|/thought|>"),
        ("<|message_model|><|content_thinking|>", "<|content_text|>"),
    ],
)
def test_internal_drafts(opening, closing):
    hidden = opening + VALID
    assert summary.clean(hidden) == ""
    assert summary.verify(hidden + closing + VALID, "stop") == (VALID.strip(), [])
    assert summary.verify("## Decisions\n" + VALID, "stop")[1]


# D-1472: boundary conditions of tier selection and title/language handling.


@pytest.mark.parametrize("disk", [0, 3.49])
def test_no_tier_without_free_disk(disk):
    # Plenty of RAM and VRAM cannot make up for a disk that cannot hold any model.
    assert llm.select(llm.Hardware(64, disk, 24)) is None


def test_zero_free_disk_never_starts_server(monkeypatch, tmp_path):
    monkeypatch.setattr(llm.Path, "read_text", lambda self: "MemAvailable: 67108864 kB")
    monkeypatch.setattr(llm.os, "statvfs", lambda path: Mock(f_bavail=0, f_frsize=4096))
    monkeypatch.setattr(llm, "free_vram", lambda: 24)
    monkeypatch.setattr(summary.sys, "stdin", io.StringIO(TRANSCRIPT))
    monkeypatch.setattr(summary.inference_gate, "embedding_slot", nullcontext)
    monkeypatch.setattr(llm, "server", Mock(side_effect=AssertionError("server started")))
    assert llm.probe(tmp_path).disk == 0
    assert summary.main([str(tmp_path)]) == 69


def test_explicit_tier_never_falls_back():
    assert llm.select(llm.Hardware(32, 30), tier="balanced")["tier"] == "balanced"
    assert llm.select(llm.Hardware(14, 30), tier="near-luna") is None
    assert llm.select(llm.Hardware(32, 30), tier="unknown") is None


def test_installed_weights(tmp_path):
    hw = llm.Hardware(16, 30)
    assert llm.select(hw, tmp_path) is None
    (tmp_path / "gemma-4-e2b-it-iq4_xs-q8_0.gguf").touch()
    assert llm.select(hw, tmp_path)["tier"] == "low-ram"
    # The f16 KV variant reuses the q8_0 build's quantized weights.
    (tmp_path / "gemma-4-e4b-it-q4_k_m-q8_0.gguf").touch()
    model = llm.select(hw, tmp_path)
    assert (model["tier"], model["id"], model["kv_cache"]) == ("balanced", "gemma-4-e4b-it-q4_k_m-f16", "f16")
    assert model["path"] == tmp_path / "gemma-4-e4b-it-q4_k_m-q8_0.gguf"
    (tmp_path / "gemma-4-e4b-it-q4_k_m-f16.gguf").mkdir()
    assert llm.select(hw, tmp_path)["path"].name == "gemma-4-e4b-it-q4_k_m-q8_0.gguf"


@pytest.mark.parametrize(
    "result,vram",
    [
        ("  CUDA0: A (8192 MiB, 9000 MiB free)\n", 0),
        ("  CUDA0: A (8192 MiB, 4096 MiB free)\n  ROCm1: B (16384 MiB, 6144 MiB free)\n", 6),
        ("  Metal0: Apple (16384 MiB, 16384 MiB free)\n  CPU: host (32768 MiB, 32768 MiB free)\n", 0),
        ("  Vulkan0: A (8192 MiB, 0 MiB free)\n", 0),
        (FileNotFoundError("llama-server"), 0),
        (subprocess.TimeoutExpired("llama-server", 5), 0),
        (subprocess.CalledProcessError(1, "llama-server"), 0),
        (UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid"), 0),
    ],
)
def test_free_vram(monkeypatch, result, vram):
    devices = Mock(side_effect=result) if isinstance(result, BaseException) else Mock(return_value=result)
    monkeypatch.setattr(llm.subprocess, "check_output", devices)
    assert llm.free_vram() == vram


@pytest.mark.parametrize("meminfo", [OSError("no /proc"), "MemTotal: 1 kB\n", "MemAvailable: lots kB\n"])
def test_probe_without_available_ram(monkeypatch, tmp_path, meminfo):
    def read_text(self):
        if isinstance(meminfo, BaseException):
            raise meminfo
        return meminfo

    monkeypatch.setattr(llm.Path, "read_text", read_text)
    monkeypatch.setattr(llm, "free_vram", lambda: 0)
    monkeypatch.setattr(llm.os, "statvfs", lambda path: Mock(f_bavail=2**22, f_frsize=4096))
    hw = llm.probe(tmp_path)
    assert hw == llm.Hardware(0, 16, 0) and llm.select(hw) is None


@pytest.mark.parametrize(
    "raw,expected",
    [
        ('"Atlas Friday launch plan"', ["Atlas Friday launch plan"]),
        ("42", []),
        ("null", []),
        ('{"candidates": "Atlas launch"}', []),
        ('{"titles": ["Atlas launch on Friday"]}', []),
        ('{"candidates": ["Atlas launch on Friday"', []),
        ('["Atlas launch on Friday", ', []),
        ('[1, "Atlas launch on Friday", null, {"t": "x"}]', ["Atlas launch on Friday"]),
        ('{"candidates": ["a", "b", "c", "d"]}', ["a", "b", "c"]),
        ('```json\n{"candidates": ["Atlas launch on Friday"]}\n```', ["Atlas launch on Friday"]),
        ('<think>{"candidates": ["x"]}</think>Atlas launch on Friday', ["Atlas launch on Friday"]),
        ("- One\n* Two\n• Three\n4) Four", ["One", "Two", "Three"]),
        ("", []),
    ],
)
def test_malformed_candidates(raw, expected):
    assert summary.candidates(raw) == expected


def test_quoted_draft_title():
    fake = Fake('"Atlas Friday launch plan"')
    assert summary.title(fake, TRANSCRIPT, (), "en", False) == "Atlas Friday launch plan"


@pytest.mark.parametrize(
    "raw,roster,lang,expected",
    [
        ('{"candidates": ["会议纪要", "阿特拉斯", "发布计划调整"]}', (), "zh", "发布计划调整"),
        ("아틀라스 출시 일정 확정", (), "ko", "아틀라스 출시 일정 확정"),
        ("金曜日の アトラス 発売", (), "ja", "金曜日の アトラス 発売"),
        ("定例会議\nミーティング", (), "ja", ""),
        ("会议", (), "zh", ""),
        ("発" * 29, (), "ja", ""),
        ("Atlas launch on Friday", (), "ja", ""),
        ("金曜日のアトラス発売", (), "en", ""),
        ("金曜日のアトラス発売", (), "it", ""),
        # Undetected languages accept either script.
        ("金曜日のアトラス発売", (), "the primary language of the transcript", "金曜日のアトラス発売"),
        ("Ada and Bob sync\nAtlas Friday launch", ("Ada", "Bob"), "en", "Atlas Friday launch"),
        ("Atlas\tFriday\x07launch", (), "en", ""),
        (("Atlas " * 20).strip(), (), "en", ""),
        ("**“Lancio di Atlas venerdì”**", (), "it", "Lancio di Atlas venerdì"),
    ],
)
def test_pick_titles(raw, roster, lang, expected):
    assert summary.pick(raw, roster, lang) == expected


@pytest.mark.parametrize(
    "failure",
    [OSError("socket"), RuntimeError("llama-server HTTP 500"), ValueError("json"), summary.HTTPException()],
)
def test_title_failures_are_optional(failure):
    fake = Fake()
    fake.complete = Mock(side_effect=failure)
    assert summary.title(fake, VALID, (), "en", True) == ""


def test_truncated_title_is_dropped():
    fake = Fake()
    fake.complete = Mock(return_value=('{"candidates": ["Atlas Friday launch schedule"', "length"))
    assert summary.title(fake, VALID, (), "en", True) == ""


class Labels:
    def __init__(self, *codes):
        self.codes = iter(codes)

    def label(self, block):
        return next(self.codes)


@pytest.mark.parametrize(
    "codes,text,expected",
    [
        (("it",), "Buongiorno a tutti, oggi decidiamo il lancio di Atlas", "it"),
        (("it", "it"), "parola " * 40, "it"),
        (("it", "en"), "parola " * 40, "the primary language of the transcript"),
        # CJK runs without spaces form too few tokens for the classifier.
        ((), "今日はアトラスの発売日について話し合います。", "the primary language of the transcript"),
        ((), "", "the primary language of the transcript"),
    ],
)
def test_language(monkeypatch, codes, text, expected):
    labels = Labels(*codes)
    monkeypatch.setattr(summary.cohere_language, "classifier", lambda: labels)
    assert summary.language(text) == expected


def test_language_without_classifier(monkeypatch):
    def missing():
        raise ImportError("fasttext")

    monkeypatch.setattr(summary.cohere_language, "classifier", missing)
    assert summary.language("Buongiorno a tutti, oggi decidiamo") == "the primary language of the transcript"


ITALIAN = "Ada: Buongiorno, oggi decidiamo il lancio di Atlas.\nBruno: Venerdì va bene.\nAda: Allora è deciso."
ITALIAN_SUMMARY = VALID.replace("Atlas launches Friday.", "Atlas parte venerdì.")


def test_transcript_language_reaches_every_prompt(monkeypatch):
    labels = Labels("it")
    monkeypatch.setattr(summary.cohere_language, "classifier", lambda: labels)
    fake = Fake(
        "Riunione settimanale",
        ITALIAN_SUMMARY,
        '{"candidates": ["Riunione di aggiornamento", "金曜日のアトラス発売", "Lancio di Atlas venerdì"]}',
    )
    events = []
    result = summary.generate(fake, ITALIAN, events.append)
    assert result == {"summary": ITALIAN_SUMMARY.strip(), "title": "Lancio di Atlas venerdì", "tier": "low-ram"}
    # A generic draft is dropped rather than shown.
    assert events == []
    draft, (system, _, _), final = fake.calls
    assert "in it." in draft[0] and "in it." in final[0]
    assert "primary language of the transcript (it)" in system and "Ada, Bruno." in system


def test_translated_headings_fail_verification():
    translated = ITALIAN_SUMMARY.replace("## Overview", "## Panoramica")
    assert summary.verify(translated, "stop")[1]
    assert summary.verify(ITALIAN_SUMMARY, "stop") == (ITALIAN_SUMMARY.strip(), [])


def test_fit_boundaries():
    with pytest.raises(ValueError, match="No context"):
        summary.fit(Fake(), "Ada: hi", 0)
    assert summary.fit(Fake(), "Ada: hi", 7) == "Ada: hi"
    with pytest.raises(ValueError, match="cannot fit"):
        summary.fit(Fake(), "Ada: " + "word " * 100, 12)


def test_summary_without_context_left():
    fake = Fake(VALID)
    fake.model = dict(Fake.model, ctx_size=Fake.model["thinking_budget"] + summary.OUTPUT + 128)
    with pytest.raises(ValueError, match="No context"):
        summary.summarize(fake, TRANSCRIPT, (), "en")
    assert fake.calls == []


@pytest.mark.parametrize(
    "stdin,server,code",
    [
        (" \n\t", None, 2),
        (TRANSCRIPT, Mock(side_effect=BlockingIOError), 75),
        (TRANSCRIPT, Mock(side_effect=RuntimeError("llama-server unavailable")), 1),
        (TRANSCRIPT, lambda model: nullcontext(Fake("Atlas launch", "not a summary", "not a summary")), 1),
    ],
)
def test_exit_codes(monkeypatch, tmp_path, capsys, stdin, server, code):
    (tmp_path / (Fake.model["id"] + ".gguf")).touch()
    monkeypatch.setattr(summary.sys, "stdin", io.StringIO(stdin))
    monkeypatch.setattr(summary.inference_gate, "embedding_slot", nullcontext)
    monkeypatch.setattr(llm, "probe", lambda path: llm.Hardware(4, 8))
    monkeypatch.setattr(llm, "server", server or Mock(side_effect=AssertionError("server started")))
    monkeypatch.setattr(summary, "language", lambda text: "en")
    assert summary.main([str(tmp_path)]) == code
    # Only the draft title may be printed before a failure.
    assert all("summary" not in json.loads(line) for line in capsys.readouterr().out.splitlines())
