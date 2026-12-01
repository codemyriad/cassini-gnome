# SPDX-License-Identifier: GPL-3.0-or-later
"""D16: strict input/segment/count/text, then one-frame timing and trailing punctuation."""

import hashlib
import json
from pathlib import Path

GOLDENS = {
    "parakeet-golden.json": "07c7d1f01bfc156cac9a37b03af98de941c851008eb88c92359a5a01634382e9",
    "parakeet-pipeline-golden.json": "7d267ef19f66193c96491e3ea4693c19ab28f843cc37903af2f3cf479e5c4e6e",
}
RUNNER_VARIANTS_SHA256 = "7ddbd0a390a3779c1d099a3509671867addcbd04c5eb36a2a0348b1aac7db8d1"


def load_runner_variants(path=None):
    raw = (path or Path(__file__).with_name("parakeet-runner-variants.json")).read_bytes()
    if hashlib.sha256(raw).hexdigest() != RUNNER_VARIANTS_SHA256:
        raise ValueError("Parakeet runner variants SHA256 mismatch")
    return json.loads(raw)["variants"]


def punctuation_match(actual, expected):
    # Strip at most one permitted trailing mark. Internal punctuation, case,
    # letters, digits, Unicode punctuation and other changes remain strict.
    def base(value):
        return value[:-1] if value[-1:] in (",", ".", "?", "!") else value

    return actual == expected or base(actual) == base(expected)


def assess(progress, golden_bytes, name):
    sha = hashlib.sha256(golden_bytes).hexdigest()
    if name not in GOLDENS or sha != GOLDENS[name]:
        raise ValueError("Parakeet golden SHA256 mismatch")
    golden = json.loads(golden_bytes)
    result = dict(assess_words(progress, golden), runnerVariant=None)
    if result["accepted"]:
        return result
    # A runner variant is another pinned build's whole output for this exact
    # golden on a different CPU class: same texts, other reference timings.
    # The same D16 rules then apply to it; it never widens the tolerance.
    for variant in load_runner_variants():
        texts = [w["text"] for w in variant["words"]]
        if variant["golden"] != name or variant["goldenSha256"] != sha or texts != [w["text"] for w in golden["words"]]:
            continue
        alternative = assess_words(progress, dict(golden, words=variant["words"]))
        if alternative["accepted"]:
            # Report against the published golden, accepted through the variant.
            return dict(result, accepted=True, runnerVariant=variant["id"], runnerVariantAssessment=alternative)
    return result


def reference_words(golden_bytes, name, runner_variant):
    """The words an accepted assessment was checked against: the golden's or its runner variant's."""
    sha = hashlib.sha256(golden_bytes).hexdigest()
    if name not in GOLDENS or sha != GOLDENS[name]:
        raise ValueError("Parakeet golden SHA256 mismatch")
    if runner_variant is None:
        return json.loads(golden_bytes)["words"]
    (variant,) = [v for v in load_runner_variants() if v["id"] == runner_variant and v["goldenSha256"] == sha]
    return variant["words"]


def assess_words(progress, golden):
    structural = ("startSample", "endSample", "reason")
    actual_segments = [tuple(e["segment"][key] for key in structural) for e in progress]
    expected_segments = [tuple(e[key] for key in structural) for e in golden["segments"]]
    hashes = [e["inputSha256"] for e in progress]
    inputs_match = actual_segments == expected_segments and hashes == [e["inputSha256"] for e in golden["segments"]]
    words = [w for event in progress for w in event["words"]]
    expected = golden["words"]
    # Timing tolerance is unavailable until ALL segment hashes and boundaries
    # match. Never use timing/text normalisation to hide different audio input.
    if not inputs_match or len(words) != len(expected):
        return dict(accepted=False, segmentInputsMatch=inputs_match, wordCountMatches=len(words) == len(expected))
    differences = [
        dict(index=i, actual=a, expected=b) for i, (a, b) in enumerate(zip(words, expected, strict=True)) if a != b
    ]
    text_ok = all(punctuation_match(a["text"], b["text"]) for a, b in zip(words, expected, strict=True))
    maximum = max(
        (abs(a[k] - b[k]) for a, b in zip(words, expected, strict=True) for k in ("startMs", "endMs")), default=0
    )
    # Engine segment text and token text must also agree, apart from whitespace.
    coherent = all(" ".join(e["segment"]["text"].split()) == " ".join(w["text"] for w in e["words"]) for e in progress)
    return dict(
        accepted=text_ok and coherent and maximum <= 80,
        segmentInputsMatch=True,
        wordCountMatches=True,
        textMatches=text_ok,
        segmentTextCoherent=coherent,
        maxBoundaryDeltaMs=maximum,
        differences=differences,
    )
