"""D-1531 offline oracle. Extraction from cassini-summary-llm 1513e09, experiments/d1528."""
from collections import Counter
from datetime import date
import json
from pathlib import Path
import re
import unicodedata

ROOT = Path(__file__).resolve().parent
FILTERS = json.loads((ROOT / "stop.json").read_text(encoding="utf-8"))
STOP = set(FILTERS["EN"]) | set(FILTERS["IT"])
PREFIX = re.compile(r"^(?:\[[^\]\n]*\]\s*)*(?:\d{1,2}:\d\d(?::\d\d)?\s+)?(?:[^:\n]{1,80}:\s+)?")
ELISION = re.compile(r"^(?:l|d|all|dall|dell|nell|sull|c|un|quest|quell|anch|cos|com)['’]", re.I)


def spoken(text):
    for line in text.splitlines():
        yield PREFIX.sub("", line.strip())


def tokens(line):
    """Yield words or None for adjacency breaks. Each letter can carry marks."""
    i = 0
    while i < len(line):
        if not unicodedata.category(line[i]).startswith("L"):
            if not line[i].isspace():
                yield None
            i += 1
            continue
        start = i
        i += 1
        while i < len(line):
            if unicodedata.category(line[i])[0] in "LM":
                i += 1
            elif (line[i] in "-'’" and i + 1 < len(line)
                  and unicodedata.category(line[i + 1]).startswith("L")):
                i += 2
            else:
                break
        yield line[start:i]


def topics(text, language=None):
    """Count adjacent pairs in insertion order, preserving first spelling."""
    primary = re.split(r"[-_]", (language or "").strip().lower(), maxsplit=1)[0]
    unknown = primary in ("", "und")
    if not unknown and primary not in ("en", "it"):
        return []
    total = hits = 0
    counts, surface = Counter(), {}
    for line in spoken(unicodedata.normalize("NFC", text)):
        previous = None
        for word in tokens(line):
            if word is None:
                previous = None
                continue
            if unknown:
                total += 1
                hits += word.lower() in STOP and word != "AI"
            article = ELISION.match(word)
            if article:
                previous = None
                word = word[article.end():]
            key = word.lower()
            if ("'" in word or "’" in word or (key in STOP and word != "AI")
                    or len(word) > 40 or (len(word) < 3 and not word.isupper())):
                previous = None
                continue
            if previous and previous.lower() != key:
                phrase = previous + " " + word
                pair = phrase.lower()
                counts[pair] += 1
                surface.setdefault(pair, phrase)
            previous = word

    if unknown and (not total or 100 * hits < 40 * total):
        return []

    # Two linear maxima. Counter iteration breaks ties by first occurrence.
    first = max(counts, key=counts.get, default=None)
    if first is None or counts[first] < 2:
        return []
    used = set(first.split())
    second = max((k for k in counts if counts[k] >= 2 and used.isdisjoint(k.split())),
                 key=counts.get, default=None)
    return [surface[first]] + ([surface[second]] if second else [])


def fallback(room: str, day: date):
    return " · ".join(filter(None, (" ".join(room.split()), day.isoformat())))


def draft(text, room, day, language=None):
    return " · ".join(topics(text, language)) or fallback(room, date.fromisoformat(day))


def budget(additionalBytes, totalBytes=None):
    if type(additionalBytes) is not int or additionalBytes < 0:
        return "blocked"
    # A full download reports its entire footprint as additional bytes.
    footprint = additionalBytes if totalBytes is None else totalBytes
    if type(footprint) is not int or not 0 < footprint <= 600_000_000 or additionalBytes > footprint:
        return "blocked"
    return "target" if additionalBytes < 300_000_000 else "stretch"


def eligible(path, consent, installed, pinned, fits, additionalBytes, totalBytes=None):
    if not (consent and installed and pinned and fits):
        return False
    if path == "existing-tier":
        return additionalBytes == 0
    return path == "title-only" and budget(additionalBytes, totalBytes) != "blocked"


def write(stage, current, candidate, fresh, model=None):
    """Return a title patch or None (no write). current is the locked snapshot."""
    if not fresh or current["titleSource"] != "meeting-window" or current.get("automaticTitle"):
        return None
    if current["title"] is not None:
        if stage == "instant" or current.get("titleGeneration") not in ("instant", "refined"):
            return None
    if stage == "refined" and not (model and eligible(**model)):
        return None
    if stage not in ("instant", "refined") or not candidate.strip() or len(candidate) > 500:
        return None
    return dict(title=candidate, titleSource="meeting-window", titleGeneration=stage)


def verify():
    cases = json.loads((ROOT / "cases.json").read_text(encoding="utf-8"))
    seen = set()
    for group, function in (("drafts", draft), ("budgets", budget), ("writes", write)):
        if not cases[group]:
            raise ValueError(f"empty {group}")
        for case in cases[group]:
            name = case["id"]
            if name in seen:
                raise ValueError(f"duplicate {name}")
            seen.add(name)
            actual = function(**case["input"])
            if actual != case["expected"]:
                raise ValueError(f"{name}: got {actual!r}, expected {case['expected']!r}")
    return len(seen)


if __name__ == "__main__":
    print(f"{verify()} title cases passed")
