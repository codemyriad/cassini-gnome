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
UX_COMMIT = "b41a146b84a3ea2b5ce7355ac63d7d71056791cf"
DIGEST = "9259ee07844e957da5d6e0223601401dd29fc2a573067d3d8d88d7ba89340fc2"


def test_catalog_pin():
    assert hashlib.sha256(llm.CATALOG.read_bytes()).hexdigest() == DIGEST, UX_COMMIT


@pytest.mark.parametrize(
    "ram,disk,vram,tier,kv",
    [
        (3.49, 50, 0, None, None),
        (3.5, 3.5, 0, "low-ram", "q8_0"),
        (7.5, 6, 0, "balanced", "q4_0"),
        (10.5, 6, 0, "balanced", "q4_0"),
        (13, 30, 7, "balanced", "q4_0"),
        (1, 30, 10.5, "balanced", "q4_0"),
        (1, 12, 12, "quality", "q8_0"),
        (14.5, 12, 0, "quality", "q8_0"),
        (32, 5, 20, "low-ram", "q8_0"),
        (32, 3, 20, None, None),
    ],
)
def test_select(ram, disk, vram, tier, kv):
    model = llm.select(llm.Hardware(ram, disk, vram)) or {}
    assert (model.get("tier"), model.get("kv_cache")) == (tier, kv)


@pytest.mark.parametrize(
    "ram,vram,requested,tier",
    [
        (32, 20, "balanced", "balanced"),
        (32, 20, "low-ram", "low-ram"),
        (4, 0, "quality", None),
        (4, 0, "balanced", None),
        (32, 20, "unknown", None),
    ],
)
def test_requested_tier_is_the_only_candidate(ram, vram, requested, tier):
    # --tier never falls back to another tier, up or down.
    model = llm.select(llm.Hardware(ram, 50, vram), tier=requested) or {}
    assert model.get("tier") == tier


def test_auto_picks_the_highest_installed_tier(tmp_path):
    hw = llm.Hardware(32, 50, 20)
    assert llm.select(hw, tmp_path) is None
    (tmp_path / "gemma-4-e2b-it-iq4_xs.gguf").touch()
    assert llm.select(hw, tmp_path)["tier"] == "low-ram"
    # Balanced now keeps q4_0 even when more memory is available.
    shared = tmp_path / "gemma-4-e4b-it-q4_k_m.gguf"
    shared.touch()
    model = llm.select(hw, tmp_path)
    assert (model["tier"], model["kv_cache"], model["path"]) == ("balanced", "q4_0", shared)
    high = tmp_path / "gemma-4-e4b-it-q4_k_m-f16.gguf"
    high.touch()
    assert llm.select(hw, tmp_path)["path"] == shared
    near = tmp_path / "gemma-4-26b-a4b-it-thinking-ud-iq2_m.gguf"
    near.touch()
    model = llm.select(hw, tmp_path)
    assert (model["tier"], model["path"], model["gpu"]) == ("quality", near, True)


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


@pytest.mark.parametrize("ram,budget", [(4, 512), (9, 1024), (16, 1536)])
def test_reasoning_and_cache(ram, budget):
    model = llm.select(llm.Hardware(ram, 20))
    args = " ".join(llm.command(dict(model, path="local"), "test.sock"))
    kv = "q4_0" if ram == 9 else "q8_0"
    assert f"-ctk {kv} -ctv {kv} -fa on" in args
    backend = llm.Backend("", model)
    backend.request = Mock(return_value={"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]})
    backend.complete("s", "u", 100)
    payload = backend.request.call_args.args[1]
    assert payload["temperature"] == 0 and payload["max_tokens"] == 100 + budget
    assert "repeat_penalty" not in payload
    if budget:
        assert f"--reasoning on --reasoning-budget {budget} --reasoning-format deepseek" in args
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
    assert final[1] == VALID.strip() + "\n\nTranscript excerpt:\n" + TRANSCRIPT
    schema = final[2]["response_format"]["json_schema"]["schema"]
    assert set(schema["required"]) == {"candidates", "best_title"}
    assert schema["properties"]["best_title"] == {"type": "string"}


def test_prefer_sanitized_best_title():
    raw = json.dumps(
        {
            "candidates": ["Atlas Friday launch schedule", "Atlas launch review", "Weekly Team Sync"],
            "best_title": " **Atlas launch review** ",
        }
    )
    assert summary.pick(raw, (), "en") == "Atlas launch review"


@pytest.mark.parametrize(
    "invalid",
    [
        None,
        [],
        "",
        "Weekly Team Sync",
        "Zoë O’Neil review",
        "Atlas",
        "Atlas\nFriday launch",
        "Atlas release plan for the upcoming Friday launch",
        "会议纪要",
    ],
)
def test_invalid_best_title_uses_specificity(invalid):
    choices = {"candidates": ["Weekly Team Sync", "Atlas launch review", "Atlas Friday launch schedule"]}
    for response in (choices, dict(choices, best_title=invalid)):
        assert summary.pick(json.dumps(response), ("Zoë O’Neil",), "en") == "Atlas Friday launch schedule"


def test_cjk_best_title_limit():
    choices = {"candidates": ["发布计划调整"], "best_title": "甲" * 24}
    assert summary.pick(json.dumps(choices), (), "zh") == "甲" * 24
    choices["best_title"] += "乙"
    assert summary.pick(json.dumps(choices), (), "zh") == "发布计划调整"


def test_refined_anchor():
    transcript = "Atlas " + "甲" * 100000 + " middle " + "乙" * 100000 + " Gemini"
    source = summary.refined_source(Fake(), VALID, transcript, 10000)
    excerpt = source.removeprefix(VALID + "\n\nTranscript excerpt:\n")
    assert excerpt.startswith("Atlas ") and excerpt.endswith(" Gemini")
    assert "middle" not in excerpt and len(excerpt) <= 1200


def test_refined_context_budget():
    fake = Fake("Atlas Friday launch")
    fake.model = dict(fake.model, ctx_size=2400, thinking_budget=1024)
    transcript = "Atlas " + "x" * 5000 + " Gemini"
    assert summary.title(fake, VALID, (), "en", True, transcript) == "Atlas Friday launch"
    prompt, source, _ = fake.calls[0]
    assert source.startswith(VALID) and "Atlas " in source[len(VALID) :] and source.endswith(" Gemini")
    assert len(prompt) + len(source) + 1024 + 160 + 128 <= 2400
    assert summary.refined_source(fake, VALID, transcript, len(VALID)) == VALID


@pytest.mark.parametrize(
    "transcript,installed,failure,code",
    [
        ("  \n", True, None, 2),
        (TRANSCRIPT, False, None, 69),
        (TRANSCRIPT, True, BlockingIOError, 75),
        (TRANSCRIPT, True, RuntimeError("llama-server unavailable"), 1),
    ],
)
def test_exit_codes(monkeypatch, tmp_path, capsys, transcript, installed, failure, code):
    if installed:
        (tmp_path / (Fake.model["id"] + ".gguf")).touch()

    def server(model):
        raise failure

    monkeypatch.setattr(summary.sys, "stdin", io.StringIO(transcript))
    monkeypatch.setattr(summary.inference_gate, "embedding_slot", nullcontext)
    monkeypatch.setattr(llm, "probe", lambda path: llm.Hardware(4, 8))
    monkeypatch.setattr(llm, "server", server)
    assert summary.main([str(tmp_path)]) == code
    assert capsys.readouterr().out == ""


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


@pytest.mark.parametrize(
    "excerpt,accepted",
    [
        pytest.param("-fa, --flash-attn     enable Flash Attention", False, id="fedora44-b6153"),
        pytest.param("-fa, --flash-attn [on|off|auto]\n--reasoning [on|off|auto]", True, id="ubuntu26.04-8681"),
        pytest.param("--flash-attn [on|off|auto]", False, id="budget-only"),
        pytest.param("--reasoning [on|off|auto]\n-fa, --flash-attn", False, id="boolean-flash"),
    ],
)
def test_supports_titles(monkeypatch, excerpt, accepted):
    help_text = "UNIX socket\n--reasoning-budget N\n--no-mmproj\n" + excerpt
    monkeypatch.setattr(subprocess, "check_output", Mock(return_value=help_text))
    assert llm.supports_titles() is accepted


def test_standalone_evidence(monkeypatch):
    monkeypatch.setattr(summary, "language", lambda _: "en")
    fake = Fake("Atlas rollout", "Atlas rollout")
    spoken = "x" * 600 + "omitted" + "rollout " + "y" * 592
    # A draft topic the transcript no longer contains leaves the opening and the wrap-up.
    for draft in ("Atlas release", "Atlas release · omittedrollout yyy"):
        assert summary.standalone_title(fake, "A: " + spoken, draft) == "Atlas rollout"
        assert json.loads(fake.calls[-1][1])["evidence"] == spoken[:600] + "\n[…]\n" + spoken[-600:]


def test_standalone_evidence_is_centred_on_a_topic_in_the_middle(monkeypatch):
    monkeypatch.setattr(summary, "language", lambda _: "en")
    opening = "Ada: good morning everyone\n" * 100
    closing = "\nBob: thanks and goodbye" * 100
    transcript = opening + "Cleo: the battery supplier contract has penalties" + closing
    fake = Fake("Battery supplier contract penalties")
    assert summary.standalone_title(fake, transcript, "Battery supplier") == "Battery supplier contract penalties"
    evidence = json.loads(fake.calls[0][1])["evidence"]
    assert len(evidence) == 1200
    assert evidence.index("battery supplier") == 600
    assert not any(name in evidence for name in ("Ada", "Bob", "Cleo"))
    # Words outside the window do not ground a title.
    far = transcript + "\nBob: unrelated invoices"
    assert summary.standalone_title(Fake("Battery supplier invoices"), far, "Battery supplier") == ""


def test_standalone_evidence_has_a_window_per_topic_in_draft_order(monkeypatch):
    monkeypatch.setattr(summary, "language", lambda _: "en")
    filler = "\nAda: good morning everyone" * 60
    transcript = "Ada: hello" + filler + "\nBob: launch date" + filler + "\nBob: battery supplier" + filler
    fake = Fake("Battery supplier launch date")
    assert summary.standalone_title(fake, transcript, "Battery supplier · launch date")
    evidence = json.loads(fake.calls[0][1])["evidence"]
    assert len(evidence) == 1199
    assert evidence[599] == "\n"
    assert evidence.index("battery supplier") == 299
    assert evidence.index("launch date") == 600 + 299


@pytest.mark.parametrize("before,after,position", [(0, 3000, 0), (3000, 0, 1200 - len("art launch")), (800, 800, 600)])
def test_title_evidence_clamps_to_the_text(before, after, position):
    evidence = summary.title_evidence("." * before + "art launch" + "." * after, "Art launch")
    assert len(evidence) == 1200
    assert evidence.index("art launch") == position


def test_title_evidence_finds_whole_words():
    text = "smart launch, art launches, art\nlaunch" + "." * 2000 + "art  launch" + "." * 2000
    assert summary.title_evidence(text, "Art launch")[600:611] == "art  launch"
    assert summary.title_evidence("a" * 1200, "Art launch") == "a" * 1200


def test_standalone_grounding():
    evidence = "Atlas launch plan for Friday afternoon review"
    draft = "Atlas release"
    assert summary.grounded_pick(evidence, (), "en", evidence, draft) == ""
    assert summary.grounded_pick("Atlas launch plan for Friday afternoon", (), "en", evidence, draft)
    for raw in ('"Atlas launch plan"', "**Atlas launch plan**"):
        assert summary.grounded_pick(raw, (), "en", evidence, draft) == "Atlas launch plan"
    assert not summary.grounded_pick("田中太郎", ("田中太郎",), "ja", "田中太郎", "田中太郎")
    assert not summary.grounded_pick("新製品発売", (), "ja", "新製品発売")
    assert summary.grounded_pick("新製品発売", ("田中太郎",), "ja", "新製品発売", "新製品") == "新製品発売"


@pytest.mark.parametrize("title", ["Good morning everyone", "Thanks everyone", "Plans for Friday"])
def test_standalone_requires_shared_topic(title):
    assert not summary.grounded_pick(title, (), "en", title)
    assert not summary.grounded_pick(title, (), "en", title, "Morning release for everyone")
