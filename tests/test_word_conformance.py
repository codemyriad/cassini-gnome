# SPDX-License-Identifier: GPL-3.0-or-later
import runpy
from pathlib import Path

import pytest

assess = runpy.run_path(str(Path(__file__).parent / "whistle/golden_check.py"))["assess_words"]


def test_d11_3_accepts_at_most_one_frame_only_with_identical_inputs():
    expected = [dict(text="word", startMs=100, endMs=200)]
    shifted = [dict(text="word", startMs=180, endMs=280)]
    hashes = ["a" * 64]
    assert assess(shifted, expected, hashes, hashes)["accepted"]
    assert not assess(shifted, expected, ["b" * 64], hashes)["accepted"]
    assert not assess(shifted, expected, [], [])["accepted"]
    assert not assess([dict(text="word", startMs=181, endMs=281)], expected, hashes, hashes)["accepted"]
    assert not assess([dict(text="different", startMs=100, endMs=200)], expected, hashes, hashes)["accepted"]
    assert not assess([], expected, hashes, hashes)["accepted"]
    assert assess(expected, expected, hashes, hashes)["exactWords"]


def _rule_case(checker, rule):
    """A run that reads the rule's actual word, with the rule's segment input hash."""
    import copy
    import hashlib
    import json

    contract = checker["load_text_exceptions"]()
    raw = (Path(__file__).parent / "whistle/pipeline" / rule["golden"]).read_bytes()
    golden = json.loads(raw)
    hashes = [hashlib.sha256(f"segment-{i}".encode()).hexdigest() for i in range(len(golden["segments"]))]
    for other in contract["exceptions"]:
        hashes[other["segmentIndex"]] = other["segmentInputSha256"]
    engine = dict(
        version=contract["enginePins"]["engineVersion"],
        model=contract["enginePins"]["modelSha256"],
        library=contract["enginePins"]["linuxX86_64LibneedleSha256"],
    )
    words, segments = copy.deepcopy(golden["words"]), copy.deepcopy(golden["segments"])
    words[rule["wordIndex"]]["text"] = rule["actualWord"]
    segments[rule["segmentIndex"]]["text"] = rule["actualSegmentText"]
    return raw, golden, hashes, engine, words, segments


def test_vendored_text_exceptions_bind_to_the_vendored_whistle_golden():
    import array
    import hashlib
    import json
    import sys
    import wave

    checker = runpy.run_path(str(Path(__file__).parent / "whistle/golden_check.py"))
    contract = checker["load_text_exceptions"]()
    pins = json.loads((Path(__file__).parent.parent / "whistle/pins.json").read_text())
    assert contract["enginePins"]["engineVersion"] == pins["engineVersion"]
    assert contract["enginePins"]["modelSha256"] == pins["installed"]["whistle.cact"]
    assert contract["enginePins"]["linuxX86_64LibneedleSha256"] == pins["installed"]["libneedle3.so"]
    # D11.7: both rules apply to the v6.3 golden GNOME vendors (none is stale).
    assert {(r["expectedWord"], r["actualWord"]) for r in contract["exceptions"]} == {("as", "ask"), ("you?", "you!")}
    for rule in contract["exceptions"]:
        raw = (Path(__file__).parent / "whistle/pipeline" / rule["golden"]).read_bytes()
        assert hashlib.sha256(raw).hexdigest() == rule["goldenSha256"]
        golden = json.loads(raw)
        segment = golden["segments"][rule["segmentIndex"]]
        assert (segment["startSample"], segment["endSample"]) == (rule["startSample"], rule["endSample"])
        assert segment["text"] == rule["expectedSegmentText"]
        assert golden["words"][rule["wordIndex"]]["text"] == rule["expectedWord"]
        # The rule's hash is the one pipeline_probe.py computes: float32 LE of PCM16 / 32768.
        with wave.open(str(Path(__file__).parent / "whistle/pipeline" / golden["input"])) as audio:
            pcm = array.array("h", audio.readframes(audio.getnframes()))
        samples = array.array("f", (x / 32768 for x in pcm[rule["startSample"] : rule["endSample"]]))
        if sys.byteorder != "little":
            samples.byteswap()
        assert hashlib.sha256(samples.tobytes()).hexdigest() == rule["segmentInputSha256"]


def test_d11_5_accepts_both_flips_together_and_the_former_8370c_runner_output():
    import copy
    import json

    checker = runpy.run_path(str(Path(__file__).parent / "whistle/golden_check.py"))
    rules = checker["load_text_exceptions"]()["exceptions"]
    raw, golden, hashes, engine, words, segments = _rule_case(checker, rules[0])
    for rule in rules[1:]:
        words[rule["wordIndex"]]["text"] = rule["actualWord"]
        segments[rule["segmentIndex"]]["text"] = rule["actualSegmentText"]
    result = checker["assess_pipeline"](words, segments, raw, rules[0]["golden"], hashes, hashes, engine)
    assert result["accepted"] and result["exceptionApplied"] and result["runnerVariant"] is None
    # The Xeon 8370C output that #490 recorded as a whole-output runner variant
    # (only word 13 'you!') is now accepted by the shared rule, on any CPU.
    rule = next(r for r in rules if r["actualWord"] == "you!")
    words, segments = copy.deepcopy(golden["words"]), copy.deepcopy(golden["segments"])
    words[rule["wordIndex"]]["text"] = "you!"
    segments[rule["segmentIndex"]]["text"] = rule["actualSegmentText"]
    for cpu in (None, "Intel(R) Xeon(R) Platinum 8370C CPU @ 2.80GHz"):
        result = checker["assess_pipeline"](words, segments, raw, rule["golden"], hashes, hashes, engine, cpu=cpu)
        assert result["accepted"] and result["exceptionApplied"] and result["runnerVariant"] is None
    assert not checker["assess_pipeline"](
        words, segments, json.dumps(golden).encode(), rule["golden"], hashes, hashes, engine
    )["accepted"]


@pytest.mark.parametrize("index", [0, 1])
def test_d11_5_only_accepts_the_hash_bound_word_and_segment_text(tmp_path, index):
    import copy
    import hashlib
    import json

    checker = runpy.run_path(str(Path(__file__).parent / "whistle/golden_check.py"))
    rule = checker["load_text_exceptions"]()["exceptions"][index]
    raw, golden, hashes, engine, words, segments = _rule_case(checker, rule)
    word, segment = rule["wordIndex"], rule["segmentIndex"]

    def check(w=words, s=segments, data=raw, name=rule["golden"], actual_hashes=hashes, identity=engine):
        return checker["assess_pipeline"](w, s, data, name, actual_hashes, hashes, identity)

    result = check()
    assert result["accepted"] and result["exceptionApplied"] and result["textConforms"]
    assert not result["wordTextMatches"] and not result["exactWords"] and not result["exactSegments"]
    assert result["segmentsConform"]
    assert check(golden["words"], golden["segments"])["accepted"]
    assert not check(name="pipeline-golden.json")["accepted"]
    assert not check(data=json.dumps(golden).encode())["accepted"]
    assert not check(identity=dict(engine, library="wrong"))["accepted"]
    altered_hashes = list(hashes)
    altered_hashes[segment] = "b" * 64
    assert not check(actual_hashes=altered_hashes)["accepted"]
    altered = copy.deepcopy(words)
    altered[word - 1]["text"] = "another"
    assert not check(w=altered)["accepted"]
    altered = copy.deepcopy(words)
    altered[word]["text"] = "asks"
    assert not check(w=altered)["accepted"]
    altered = copy.deepcopy(words)
    altered[word]["startMs"] += 81
    assert not check(w=altered)["accepted"]
    altered = copy.deepcopy(segments)
    altered[segment]["startSample"] += 1
    assert not check(s=altered)["accepted"]
    altered = copy.deepcopy(segments)
    altered[segment]["text"] += " extra"
    assert not check(s=altered)["accepted"]
    assert not check(w=words[:-1])["accepted"]
    assert not check(w=golden["words"])["accepted"]
    exception_file = Path(__file__).parent / "whistle/whistle-text-exceptions.json"
    assert hashlib.sha256(exception_file.read_bytes()).hexdigest() == checker["TEXT_EXCEPTIONS_SHA256"]
    bad = tmp_path / "bad.json"
    bad.write_bytes(exception_file.read_bytes() + b" ")
    with pytest.raises(ValueError, match="SHA256"):
        checker["load_text_exceptions"](bad)


def test_runner_variants_accept_only_the_recorded_whole_output_of_their_pinned_golden(tmp_path):
    import copy
    import hashlib
    import json

    checker = runpy.run_path(str(Path(__file__).parent / "whistle/golden_check.py"))
    root = Path(__file__).parent / "whistle/pipeline"
    variants_file = Path(__file__).parent / "whistle/whistle-runner-variants.json"
    assert hashlib.sha256(variants_file.read_bytes()).hexdigest() == checker["RUNNER_VARIANTS_SHA256"]
    variants = checker["load_runner_variants"]()
    # The Xeon 8370C whistle-golden 'you!' variant moved to the shared D11.7 rule.
    assert {v["golden"] for v in variants} == {"pipeline-golden.json"}
    pins = json.loads((Path(__file__).parent.parent / "whistle/pins.json").read_text())
    expected_pins = dict(
        engineVersion=pins["engineVersion"],
        modelSha256=pins["installed"]["whistle.cact"],
        linuxX86_64LibneedleSha256=pins["installed"]["libneedle3.so"],
    )
    engine = dict(
        version=expected_pins["engineVersion"],
        model=expected_pins["modelSha256"],
        library=expected_pins["linuxX86_64LibneedleSha256"],
    )
    for variant in variants:
        raw = (root / variant["golden"]).read_bytes()
        # Bound to the vendored golden bytes, pinned engine/model/library, CPUs, recorded on CI, same counts.
        assert hashlib.sha256(raw).hexdigest() == variant["goldenSha256"]
        assert variant["enginePins"] == expected_pins
        cpus = variant.get("cpus") if "cpus" in variant else [variant["cpu"]]
        assert isinstance(cpus, list) and cpus and all(isinstance(c, str) and c for c in cpus)
        if variant["id"] == "pipeline-golden-xeon-6975p":
            assert {"Intel(R) Xeon(R) 6975P-C", "Intel(R) Xeon(R) 6973P-C"} <= set(cpus)
        assert variant["evidence"] and all("/actions/runs/" in url for url in variant["evidence"])
        golden = json.loads(raw)
        hashes = [hashlib.sha256(f"segment-{i}".encode()).hexdigest() for i in range(len(golden["segments"]))]
        words = copy.deepcopy(variant["words"])
        segments = [dict(s, text=t) for s, t in zip(golden["segments"], variant["segmentTexts"], strict=True)]
        # Segment texts are the variant's words, segment by segment, as in the golden.
        cursor = 0
        for segment, text in zip(golden["segments"], variant["segmentTexts"], strict=True):
            count = len(segment["text"].split())
            assert text == " ".join(w["text"] for w in words[cursor : cursor + count])
            cursor += count
        assert cursor == len(words)

        def check(
            w=words,
            s=segments,
            data=raw,
            name=variant["golden"],
            actual_hashes=hashes,
            expected=hashes,
            identity=engine,
            cpu=cpus[0],
        ):
            return checker["assess_pipeline"](w, s, data, name, actual_hashes, expected, identity, cpu=cpu)

        for recorded_cpu in cpus:
            result = check(cpu=recorded_cpu)
            assert result["accepted"] and result["runnerVariant"] == variant["id"]
            assert not result["exactSegments"] and not result["wordTextMatches"]
        exact = check(golden["words"], golden["segments"], cpu=None)
        assert exact["accepted"] and exact["runnerVariant"] is None
        # Variant acceptance requires matching engine/model/library pins and recorded CPU.
        assert not check(identity=dict(version="WRONG", model="WRONG", library="WRONG"))["accepted"]
        assert not check(identity=dict(engine, version="WRONG"))["accepted"]
        assert not check(identity=dict(engine, model="WRONG"))["accepted"]
        assert not check(identity=dict(engine, library="WRONG"))["accepted"]
        assert not check(identity={})["accepted"]
        assert not check(identity=None)["accepted"]
        assert not check(cpu=None)["accepted"]
        assert not check(cpu="")["accepted"]
        assert not check(cpu="AMD EPYC 7763 64-Core Processor")["accepted"]
        assert not check(cpu="Intel(R) Xeon(R) Platinum 8370C CPU @ 2.80GHz")["accepted"]
        assert not check(cpu="Intel(R) Xeon(R) 6974P-C")["accepted"]
        other = "whistle-golden.json" if variant["golden"] == "pipeline-golden.json" else "pipeline-golden.json"
        assert not check(name=other)["accepted"]
        assert not check(data=json.dumps(golden).encode())["accepted"]
        assert not check(actual_hashes=["b" * 64] * len(hashes))["accepted"]
        assert not check(actual_hashes=[], expected=[])["accepted"]
        index = next(i for i, (a, b) in enumerate(zip(words, golden["words"], strict=True)) if a["text"] != b["text"])
        # Golden words in a variant segment text, or variant words in golden
        # segment texts, are neither output.
        assert not check(s=golden["segments"])["accepted"]
        altered = copy.deepcopy(words)
        altered[index]["text"] = "something"
        assert not check(w=altered)["accepted"]
        altered = copy.deepcopy(words)
        altered[-1]["endMs"] += 81 + abs(altered[-1]["endMs"] - golden["words"][-1]["endMs"])
        assert not check(w=altered)["accepted"]
        altered = copy.deepcopy(segments)
        altered[0]["startSample"] += 1
        assert not check(s=altered)["accepted"]
        assert not check(w=words[:-1])["accepted"]
    bad = tmp_path / "variants.json"
    bad.write_bytes(variants_file.read_bytes() + b" ")
    with pytest.raises(ValueError, match="SHA256"):
        checker["load_runner_variants"](bad)
