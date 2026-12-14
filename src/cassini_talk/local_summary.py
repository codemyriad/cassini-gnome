# SPDX-License-Identifier: GPL-3.0-or-later
"""Grounded local summary and progressive titles (cassini-summary-llm 9243820)."""

import argparse
import json
import re
import sys
from http.client import HTTPException
from pathlib import Path

from . import cohere_language, inference_gate, local_llm

_CASSINI_TEMPLATE = """Template:

# Meeting Summary

## Overview

One short paragraph covering the purpose of the meeting, the main outcome, and the current status.

## Key Points

- Point 1
- Point 2
- Point 3

## Decisions

- Decision 1
- Decision 2

## Action Items

- [ ] Owner - action item, due date if known
- [ ] Owner - action item, due date if known

## Open Questions

- Question 1
- Question 2

## Next Step

One short paragraph describing the most likely immediate follow-up."""


def _build_summary_system_prompt(speakers: tuple[str, ...], language_name: str) -> str:
    roster_line = (
        f"Known speakers (use these exact labels when attributing commitments): {', '.join(speakers)}."
        if speakers
        else "Use only speaker labels present in the transcript, or 'Unassigned' if unclear."
    )
    return (
        "You are a precise meeting-summary editor. Given a meeting transcript, write a faithful, "
        "concise Markdown summary that follows the template below verbatim.\n\n"
        "Rules:\n"
        "- Preserve EVERY heading verbatim and in the exact order shown.\n"
        "- Write all body text in the primary language of the transcript "
        f"({language_name}), while keeping the 7 English headings verbatim.\n"
        "- Grounding (CRITICAL): state ONLY facts, numbers, dates, decisions, and names explicitly "
        "present in the transcript. Never invent, extrapolate, or assume unstated details.\n"
        f"- Speakers: {roster_line}\n"
        "- Decisions & Reversals: list concrete agreements and choices. If an earlier proposal is "
        "later cancelled, postponed, or reversed, record ONLY the final outcome (briefly noting "
        "the change) — never list cancelled plans as active decisions or tasks.\n"
        "- Action Items: list ONLY concrete tasks that a speaker explicitly agreed to do or was "
        "explicitly asked and accepted to do (`- [ ] Owner - action item, due date if stated`). "
        "If no concrete tasks were explicitly committed, write `None.` — NEVER infer or invent "
        "tasks from general discussion.\n"
        "- Coverage: read through the entire transcript including the wrap-up so late decisions "
        "and commitments are not missed.\n"
        "- If a section has no grounded content, write `None.` on a single line under its heading. "
        "Never omit a heading.\n"
        "- Output ONLY the filled Markdown starting with `# Meeting Summary`. No preamble, no "
        "commentary, no code fences.\n\n" + _CASSINI_TEMPLATE
    )


HEADINGS = [line for line in _CASSINI_TEMPLATE.splitlines() if line.startswith("#")]
PLACEHOLDERS = {line.casefold() for line in _CASSINI_TEMPLATE.splitlines() if line.startswith(("-", "One "))}
SPEAKER = re.compile(r"^\s*(?:\[\d{1,2}:\d{2}(?::\d{2})?\]\s*)?([^\W\d_][\w .'’/-]{0,48}?)\s*:\s+\S")
THOUGHT = re.compile(
    r"<(think|thought)>.*?(?:</\1>|\Z)"
    r"|\[Start thinking\].*?(?:\[End thinking\]|\Z)"
    r"|<\|thought\|>.*?(?:<\|/thought\|>|\Z)"
    r"|<\|content_thinking\|>.*?(?:<\|(?:end_message|content_text)\|>|\Z)",
    re.I | re.S,
)
CONTROL = re.compile(r"<\|(?:message_model|content_text|end_message|content_model_end_sampling)\|>")
OUTPUT = 2048


def speakers(text):
    seen = {}
    for line in text.splitlines():
        if match := SPEAKER.match(line):
            name = match[1].strip()
            if name.casefold() not in {"http", "https", "title", "date", "note", "time", "subject"}:
                seen.setdefault(name.casefold(), name)
    return tuple(seen.values())


def language(text):
    evidence = cohere_language.Evidence()
    try:
        evidence.add(0, ({"text": word} for word in text[:8192].split()))
        code = evidence.finish()
    except ImportError:
        code = "und"
    return code if code != "und" else "the primary language of the transcript"


def clean(raw):
    text = CONTROL.sub("", THOUGHT.sub("", raw)).strip().replace("\r\n", "\n")
    text = re.sub(r"^```(?:markdown|md|json)?\s*", "", text, flags=re.I)
    return text.removesuffix("```").strip()


def loop(lines):
    counts = {}
    for line in lines:
        if len(line) >= 24 and not line.startswith("#") and line != "None.":
            counts[line] = counts.get(line, 0) + 1
            if counts[line] >= 4:
                return True
    words = " ".join(lines).split()
    for size in range(4, min(24, len(words) // 3) + 1):
        for i in range(len(words) - 3 * size + 1):
            if (
                words[i] == words[i + size]
                and words[i : i + size] == words[i + size : i + 2 * size] == words[i + 2 * size : i + 3 * size]
            ):
                return True
    return False


def verify(raw, finish):
    text = clean(raw)
    if (start := re.search(r"^# Meeting Summary[ \t]*$", text, re.M)) and not re.search(
        r"^\s*#", text[: start.start()], re.M
    ):
        text = text[start.start() :]
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    reasons = []
    if finish == "length":
        reasons.append("truncated output")
    found = [line for line in lines if line.startswith("#")]
    if found != HEADINGS:
        reasons.append(f"expected each template heading once in order, got {found[:10]}")
    else:
        body = []
        for heading, following in zip(HEADINGS[1:], [*HEADINGS[2:], None], strict=True):
            section = lines[lines.index(heading) + 1 : lines.index(following) if following else None]
            if not section:
                reasons.append(f"empty section {heading}")
            body.extend(section)
        if not any(line.casefold().rstrip(".") != "none" for line in body):
            reasons.append("no summary content")
    if any(
        line.casefold() in PLACEHOLDERS or re.fullmatch(r"- (Point|Decision|Question) \d+", line, re.I)
        for line in lines
    ):
        reasons.append("template placeholders echoed")
    if loop(lines):
        reasons.append("repetition loop")
    return text, reasons


def fit(backend, text, budget):
    """Keep opening, middle and wrap-up in chronological order on overflow."""
    if budget <= 0:
        raise ValueError("No context left for transcript")
    tokens = backend.count(text)
    if tokens <= budget:
        return text
    size = int(len(text) * budget / tokens)
    while size >= 8:
        part = size // 4
        middle = len(text) // 2
        excerpt = "\n[…]\n".join((text[:part], text[middle - part : middle + part], text[-part:]))
        if backend.count(excerpt) <= budget:
            return excerpt
        size = size * 3 // 4
    raise ValueError("Transcript cannot fit")


def summarize(backend, text, roster, lang):
    system = _build_summary_system_prompt(roster, lang)
    context = backend.model["ctx_size"] - backend.model["thinking_budget"] - OUTPUT - 128
    prefix = "Transcript:\n\n"
    options = {}
    context -= backend.count(system)
    summary = ""
    for attempt in range(2):
        available = context - backend.count(prefix)
        source = fit(backend, text, available)
        user = prefix + source
        if attempt:
            # Give the transcript priority over the failed draft.
            remaining = min(1500, available - backend.count(source) - 32)
            if remaining >= 64 and summary:
                user += "\n\nDraft to correct:\n" + fit(backend, summary, remaining)
        summary, reasons = verify(*backend.complete(system, user, OUTPUT, **options))
        if not reasons:
            return summary
        if not attempt:
            prefix = "Regenerate the summary correcting these failures: " + ", ".join(reasons) + ".\n\nTranscript:\n\n"
            if "repetition loop" in reasons:
                options["repeat_penalty"] = 1.12
    raise ValueError("Summary failed verification: " + ", ".join(reasons))


TITLE_SCHEMA = {
    "type": "json_schema",
    "json_schema": {
        "name": "meeting_titles",
        "strict": True,
        "schema": {
            "type": "object",
            "required": ["candidates"],
            "additionalProperties": False,
            "properties": {"candidates": {"type": "array", "items": {"type": "string"}, "minItems": 3, "maxItems": 3}},
        },
    },
}
GENERIC = set(
    [
        "meeting",
        "summary",
        "weekly",
        "sync",
        "team",
        "discussion",
        "update",
        "call",
        "notes",
        "project",
        "status",
        "daily",
        "review",
        "planning",
        "the",
        "and",
        "for",
        "of",
        "on",
        "with",
        "a",
        "an",
        "in",
        "to",
        "our",
        "riunione",
        "aggiornamento",
        "settimanale",
        "riepilogo",
        "discussione",
        "del",
        "della",
        "di",
        "il",
        "réunion",
        "résumé",
        "compte",
        "rendu",
        "de",
        "la",
        "le",
        "et",
        "du",
        "reunión",
        "resumen",
        "equipo",
        "semanal",
        "besprechung",
        "zusammenfassung",
    ]
)
CJK = re.compile(r"[ぁ-ヿ㐀-鿿가-힣]")


def candidates(raw):
    text = clean(raw)
    try:
        items = json.loads(text)
    except ValueError:
        if text.startswith(("{", "[")):
            return []
        listed = re.findall(r"^\s*(?:[-*•]|\d+[.)])\s+(.+)$", text, re.M)
        return (listed or text.splitlines())[:3]
    if isinstance(items, dict):
        items = items.get("candidates")
    elif isinstance(items, str):
        # A plain-text title in quotes is also valid JSON.
        items = [items]
    return [s for s in items[:3] if isinstance(s, str)] if isinstance(items, list) else []


def pick(raw, roster, lang):
    ignored = GENERIC.union(re.findall(r"\w+", " ".join(roster).casefold()))
    best, score = "", 0
    for candidate in candidates(raw):
        title = candidate.strip(" \t\"'“”#*")
        if not title or len(title) > 100 or not title.isprintable():
            continue
        compact = title.replace(" ", "")
        if CJK.search(title):
            if lang in {"it", "en", "es", "de", "fr", "pt"}:
                continue
            if not 4 <= len(compact) <= 28 or compact in {
                "ミーティング",
                "会議要約",
                "定例会議",
                "打ち合わせ",
                "会议纪要",
                "会议总结",
            }:
                continue
            value = len(compact)
        else:
            if lang in {"ja", "ko", "zh"} or not 3 <= len(title.split()) <= 9:
                continue
            value = len(set(re.findall(r"\w+", title.casefold())) - ignored)
        if value > score:
            best, score = title, value
    return best


def title(backend, source, roster, lang, refined):
    prompt = (
        f"Write concise, specific meeting titles in {lang}. Name the concrete topic or decision. "
        "Use 3-9 words or up to 24 CJK characters. Avoid generic fillers like Weekly Sync or Meeting Summary. "
    )
    options = {}
    if refined:
        prompt += 'Return three distinct titles as JSON {"candidates":["...", "...", "..."]}.'
        options["response_format"] = TITLE_SCHEMA
    else:
        prompt += "Return just one title in plain text."
    limit = 160 if refined else 96
    try:
        try:
            raw, finish = backend.complete(prompt, source, limit, **options)
        except local_llm.UnsupportedFormat:
            raw, finish = backend.complete(prompt, source, limit)
        return "" if finish == "length" else pick(raw, roster, lang)
    except (OSError, RuntimeError, HTTPException, ValueError):
        # Titles are optional. A failed refinement must not discard a verified summary.
        return ""


def generate(backend, text, emit, draft=True):
    roster = speakers(text)
    lang = language(text)
    initial = title(backend, text[:1600], roster, lang, False) if draft else ""
    if initial:
        emit({"draft": initial})
    summary = summarize(backend, text, roster, lang)
    final = title(backend, summary, roster, lang, True)
    return {"summary": summary, "title": final or initial, "tier": backend.model["tier"]}


def main(argv):
    parser = argparse.ArgumentParser(prog="cassini-talk --summarize-local")
    parser.add_argument("directory", type=Path)
    parser.add_argument("--tier", default="auto")
    parser.add_argument("--no-draft", action="store_true")
    args = parser.parse_args(argv)

    def emit(event):
        print(json.dumps(event), flush=True)

    try:
        text = sys.stdin.read()
        if not text.strip():
            return 2
        with inference_gate.embedding_slot():
            model = local_llm.select(local_llm.probe(args.directory), args.directory, args.tier)
            if not model:
                return 69
            with local_llm.server(model) as backend:
                result = generate(backend, text, emit, not args.no_draft)
        emit(result)
        return 0
    except KeyboardInterrupt:
        return 130
    except BlockingIOError:
        return 75
    except (OSError, HTTPException, RuntimeError, ValueError, KeyError, IndexError):
        return 1
