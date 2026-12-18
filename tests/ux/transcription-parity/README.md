# Cross-app transcription parity vectors (`D-1353`)

Shared offline policy vectors for [`contract/TRANSCRIPTION-PARITY.md`](../../contract/TRANSCRIPTION-PARITY.md). Every Zirmeto app (**GNOME**, **macOS**, **iOS**, **Android**, and **Nextcloud / `gocassini`**) vendors this directory at a pinned commit of `codemyriad/cassini-ux` and verifies both `SHA256SUMS` and every case in CI.

## Contents

| File | What it pins |
|---|---|
| `vad-and-silence-vectors.json` | Stage 1.4 `D56` source-frame silent-track detection (31 vs 32 frames, stereo cancellation before downmix, trailing partial frames, rotated span sums) and Stage 2.3 `SpeechGate` deterministic state machine (2-of-3 onset, 0.50/0.35 hysteresis, 19-frame silence, `durationPause`, `durationLimit`, `flush`) |
| `whistle-policy-vectors.json` | Whistle placement, cold-vs-warm `cassini.recognition-cache.v2` equivalence, malformed/stale cache fallback, segment-end clamping, silence, and ownership/clamping boundaries |
| `parakeet-policy-vectors.json` | Parakeet Ultra `D16` SentencePiece token-to-word assembly (trailing punctuation does not extend `endMs`, binary64 half-away-from-zero) and 28 s incremental window overlap deduplication |
| `cohere-policy-vectors.json` | Canonical `cohere-vad-final-v1` profile selection (including retired preferences) and unchanged VAD spans, including short neighbors formerly eligible for joining (`D120`, `D-1390`) |
| `formatting-and-language-vectors.json` | Write-time `D47` / `D38.5` quote normalization & turn grouping, offline `lid.176.ftz` tokenization/blocking/abstention/corrupt-asset degradation, and 6-stage divergence tracing (`PCM → VAD → rawDecode → placement → label → formatting`) |
| `reference.py` | Pure Python stdlib reference implementation of every policy rule |
| `generate.py` | Deterministic vector and `SHA256SUMS` generator |
| `verify.py` | Offline stdlib verifier wired into `.github/workflows/contracts.yml` |
| `test_transcription_parity.py` | Unit tests including edge cases and linear-scaling long-input check (`D87` #1, `D88`) |

## Verification (offline, stdlib only)

```bash
python3 -I vectors/transcription-parity/verify.py
python3 -m unittest discover -s vectors/transcription-parity -p "test_*.py" -v
```

App tests run each `lidEndToEndCases` entry in `formatting-and-language-vectors.json` with the unmodified `lid.176.ftz` identified by `lidAssetSha256`. Process each string in `tracks` as a separate track and compare the recording label with `expectedLabel`. The stdlib verifier checks the model pin, case structure, and tokenization.

## Regenerating

```bash
python3 -I vectors/transcription-parity/generate.py
python3 -I vectors/transcription-parity/verify.py
```

## Cohere style conformance

D127 adds five suites to `cohere-policy-vectors.json`. Pin the referenced [PCM fixture](../whistle/pipeline-resampled-16k.f32) at the same commit.

1. For each `styleCases` row, persist the preference (null means unset), replay events in order and feed the same ten-second float32 slice directly to Stage 3. Check the notice, decoder parameters on every call, bounded word timings, cache key and saved metadata after reopen. Force a cache miss on fallback. Change the preference during live work and restart the worker on resume. The next new job must pick up the change. Verify a warm hit only within the same style. Filler counts and differences in text between styles are unreliable oracles.
2. In `retryCases`, use distinguishable prior and new word arrays. Inject cancellation or a write failure before commit and reopen. Check both words and style against the expected pair.
3. For `portableCases`, use the ids in `expected` as the available versions. Round-trip through save, sync, portable export and import under the opposite preference. Switch defaults and repeat. Null in expectations means the field must be absent on disk. Check that the Whistle case never offers or writes a style.
4. For `portableFileCases`, `payloads` projects id to `payloadRef.sha256`. The two `x` entries are projections of the fields under test. Merge native fragments into a complete valid Library fixture. A fresh Nextcloud export must omit the Library domain. Verify the [shared mapping](../../contract/library-v2/MAPPING.md#portable-transcript-styles-before-a-library-write-down-d127), including first rename, changed words, a native write-down and removal of private data. Null means unspecified on read, including when a stale field remains.
5. In `portableWriteCases`, start with `before`, perform `action` on a copy, then compare the serialized projection with `after`. Preserve the input on failure. `put` supplies new words, with style absent for an unsupported engine. `nativeWrite` supplies the actual run facts. Only `reencode` explicitly declares unchanged words. Test both a shared default switch and the transition to a native write-down. For real bodies substitute the corresponding actual hashes throughout.
6. For [`emptyResultCases`](../../contract/library-v2/MAPPING.md#empty-results-and-recordings-awaiting-transcription), open a verified audio file where every timed body decodes to zero words. The two versions use identical UTF-8 bytes `{"format":"cassini.words.v1","language":"und","wordCount":0,"items":[]}` with no trailing newline. Check `selectedId` against `expected` after opening or importing. `completedNoSpeech` retains the given style. `none` is an untranscribed placeholder. Neither starts a job. Keep invalid audio and broken payloads on their existing error paths. A missing status in a negative fixture must remain missing. On export of an unfinished placeholder, verify that a default's previous style and binding disappear while the alternate's survive.
