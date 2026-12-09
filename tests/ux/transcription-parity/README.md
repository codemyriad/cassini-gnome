# Cross-app transcription parity vectors (`D-1353`)

Shared offline policy vectors and golden fixtures for [`contract/TRANSCRIPTION-PARITY.md`](../../contract/TRANSCRIPTION-PARITY.md). Every Cassini app (**GNOME**, **macOS**, **iOS**, **Android**, and **Nextcloud / `gocassini`**) vendors this directory at a pinned commit of `codemyriad/cassini-ux` and verifies both `SHA256SUMS` and every case in CI.

## Contents

| File | What it pins |
|---|---|
| `cohere-final-v1/policy.json` | Promoted from `cassini-gnome@c5557713` (`tests/fixtures/cohere-final-v1/policy.json`): `cohere-final-v1` span grouping, candidate gap/empty rejection, and `lid.176.ftz` language labeling cases |
| `cohere-final-v1/italian.wav` | Two original Italian sentences synthesized with **eSpeak NG** (no real meeting, voice, or personal data); SHA-256 `6575c10f6d9525512c1baee698ccd34e025deb22467b62067dfe754e69870b2e` |
| `cohere-final-v1/italian-final.json` | Pinned `cohere-final-v1` reference spans and `cassini.words.v1` transcript for `italian.wav` with Silero VAD v6.3 (`f6f4407b...`) and `cohere-transcribe-2-nano-q4km-v1@96685bb5...` |
| `vad-and-silence-vectors.json` | Stage 1.4 `D56` source-frame silent-track detection (31 vs 32 frames, stereo cancellation before downmix, trailing partial frames, rotated span sums) and Stage 2.3 `SpeechGate` deterministic state machine (2-of-3 onset, 0.50/0.35 hysteresis, 19-frame silence, `durationPause`, `durationLimit`, `flush`) |
| `whistle-policy-vectors.json` | Whistle placement, cold-vs-warm `cassini.recognition-cache.v2` equivalence, malformed/stale cache fallback, segment-end clamping, silence, and ownership/clamping boundaries |
| `parakeet-policy-vectors.json` | Parakeet Ultra `D16` SentencePiece token-to-word assembly (trailing punctuation does not extend `endMs`, binary64 half-away-from-zero) and 28 s incremental window overlap deduplication |
| `cohere-policy-vectors.json` | Extended Cohere policy cases: `cohere-vad-final-v1` default vs `cohere-final-v1` opt-in, periodic repetition runs (`p = 1..4`), `> 8` words/s rate rejection, and per-physical-span ownership masks |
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

## Regenerating

```bash
python3 -I vectors/transcription-parity/generate.py
python3 -I vectors/transcription-parity/verify.py
```
