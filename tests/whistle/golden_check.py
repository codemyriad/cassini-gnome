# SPDX-License-Identifier: GPL-3.0-or-later
"""D11.3: a single frame of timing variance needs identical engine-input hashes."""


def assess_words(actual, expected, actual_hashes, expected_hashes, tolerance_ms=80):
    count_matches = len(actual) == len(expected)
    texts_match = count_matches and all(a["text"] == b["text"] for a, b in zip(actual, expected, strict=True))
    max_delta = max(
        (abs(a[key] - b[key]) for a, b in zip(actual, expected, strict=False) for key in ("startMs", "endMs")),
        default=0,
    )
    hashes_match = bool(expected_hashes) and actual_hashes == expected_hashes
    timing_matches = count_matches and max_delta <= tolerance_ms
    return dict(
        wordCountMatches=count_matches,
        wordTextMatches=texts_match,
        exactWords=actual == expected,
        maxBoundaryDeltaMs=max_delta,
        segmentInputHashesMatch=hashes_match,
        timingWithin80ms=timing_matches,
        accepted=texts_match and timing_matches and hashes_match,
    )


TEXT_EXCEPTIONS_SHA256 = "1269c38a44fa1f8c6498f06f9cbd43e5f972ef010f0da19431352ef6c7f1b554"


def load_text_exceptions(path=None):
    import hashlib
    import json
    from pathlib import Path

    path = path or Path(__file__).with_name("whistle-text-exceptions.json")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != TEXT_EXCEPTIONS_SHA256:
        raise ValueError("D11.5 exception SHA256 mismatch")
    return json.loads(raw)


RUNNER_VARIANTS_SHA256 = "782e68c6b07a5f14587dbb95926b0d84a2eb6d710e51aaacaaa7cff47bb700e0"


def _engine_matches(engine, pins):
    return engine == dict(
        version=pins["engineVersion"],
        model=pins["modelSha256"],
        library=pins["linuxX86_64LibneedleSha256"],
    )


def _variant_cpus(variant):
    cpus = variant.get("cpus")
    if cpus is not None:
        if not isinstance(cpus, list) or not cpus or not all(isinstance(c, str) and c for c in cpus):
            return ()
        return tuple(cpus)
    cpu = variant.get("cpu")
    return (cpu,) if isinstance(cpu, str) and cpu else ()


def load_runner_variants(path=None):
    import hashlib
    import json
    from pathlib import Path

    raw = (path or Path(__file__).with_name("whistle-runner-variants.json")).read_bytes()
    if hashlib.sha256(raw).hexdigest() != RUNNER_VARIANTS_SHA256:
        raise ValueError("Whistle runner variants SHA256 mismatch")
    return json.loads(raw)["variants"]


def assess_pipeline(actual, segments, golden_bytes, name, actual_hashes, expected_hashes, engine, cpu=None):
    """D11.5 exceptions, then GNOME's recorded whole-output runner variants."""
    import hashlib
    import json

    result = _assess_pipeline(actual, segments, golden_bytes, name, actual_hashes, expected_hashes, engine)
    result["runnerVariant"] = None
    if result["accepted"]:
        return result
    golden = json.loads(golden_bytes)
    sha = hashlib.sha256(golden_bytes).hexdigest()
    # A runner variant is the pinned build's whole output for this exact golden
    # on one hosted CPU class (identical segment boundaries and input hashes).
    # Enforce the variant's engine/model/library pins and recorded CPU scope
    # before substituting the reference; exact segment boundaries, word count
    # and D11.3's 80 ms rule still apply to it.
    for variant in load_runner_variants():
        if (
            variant["golden"] != name
            or variant["goldenSha256"] != sha
            or not _engine_matches(engine, variant["enginePins"])
            or not isinstance(cpu, str)
            or not cpu
            or cpu not in _variant_cpus(variant)
            or not expected_hashes
            or actual_hashes != expected_hashes
            or len(variant["words"]) != len(golden["words"])
            or len(variant["segmentTexts"]) != len(golden["segments"])
        ):
            continue
        reference = dict(
            golden,
            words=variant["words"],
            segments=[dict(s, text=t) for s, t in zip(golden["segments"], variant["segmentTexts"], strict=True)],
        )
        alternative = _assess_pipeline(
            actual, segments, json.dumps(reference).encode(), name, actual_hashes, expected_hashes, engine
        )
        if alternative["accepted"]:
            # Report against the published golden, accepted through the variant.
            return dict(result, accepted=True, runnerVariant=variant["id"], runnerVariantAssessment=alternative)
    return result


def _assess_pipeline(actual, segments, golden_bytes, name, actual_hashes, expected_hashes, engine):
    """D11.5, D11.7: only the published words and whole segment text, under all pins."""
    import hashlib
    import json

    contract = load_text_exceptions()
    golden = json.loads(golden_bytes)
    words = [dict(word) for word in actual]
    normalized = [dict(segment) for segment in segments]
    pins = contract["enginePins"]
    applied = False
    if _engine_matches(engine, pins) and actual_hashes == expected_hashes:
        for rule in contract["exceptions"]:
            i, word = rule["segmentIndex"], rule["wordIndex"]
            if not (
                name == rule["golden"]
                and hashlib.sha256(golden_bytes).hexdigest() == rule["goldenSha256"]
                and len(segments) == len(golden["segments"])
                and len(actual) == len(golden["words"])
                and len(actual_hashes) > i
                and actual_hashes[i] == rule["segmentInputSha256"]
                and segments[i]["startSample"] == rule["startSample"]
                and segments[i]["endSample"] == rule["endSample"]
                and golden["segments"][i]["text"] == rule["expectedSegmentText"]
                and golden["words"][word]["text"] == rule["expectedWord"]
                and words[word]["text"] in rule["allowedWords"]
                and segments[i]["text"]
                == (
                    rule["expectedSegmentText"]
                    if words[word]["text"] == rule["expectedWord"]
                    else rule["actualSegmentText"]
                )
            ):
                continue
            # Rules apply independently (D11.7); report any that normalized a flip.
            applied = (
                applied
                or words[word]["text"] != rule["expectedWord"]
                or normalized[i]["text"] != rule["expectedSegmentText"]
            )
            words[word]["text"] = rule["expectedWord"]
            normalized[i]["text"] = rule["expectedSegmentText"]
    result = assess_words(words, golden["words"], actual_hashes, expected_hashes)
    result["textConforms"] = result["wordTextMatches"]
    result["wordTextMatches"] = [w["text"] for w in actual] == [w["text"] for w in golden["words"]]
    result["exactWords"] = actual == golden["words"]
    result["exactSegments"] = segments == golden["segments"]
    result["segmentsConform"] = normalized == golden["segments"]
    result["exceptionApplied"] = applied
    result["textExceptionPolicy"] = "D11.5, D11.7"
    result["textExceptionSha256"] = TEXT_EXCEPTIONS_SHA256
    result["accepted"] = result["accepted"] and result["segmentsConform"]
    return result
