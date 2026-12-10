# Cross-app transcription parity vectors (`D-1353`)

Shared offline policy vectors for [`contract/TRANSCRIPTION-PARITY.md`](../../contract/TRANSCRIPTION-PARITY.md). Every Cassini app (**GNOME**, **macOS**, **iOS**, **Android**, and **Nextcloud / `gocassini`**) vendors this directory at a pinned commit of `codemyriad/cassini-ux` and verifies both `SHA256SUMS` and every case in CI.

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
