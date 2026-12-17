# First-minute native audio replay (D-1581)

Run from the checkout with the Python test dependencies. Add `--trace` to print
each track poll and stage event after its JSON summary.

```sh
python3 tests/native_clock_replay.py
pytest -q tests/test_native_clock_replay.py
```

The replay writes a temporary mono 48 kHz native session. A tone from 350 to
2150 ms of each four-second interval drives the test energy detector. Each
100 ms packet advances the simulated host stamp by 100.01 ms (+100 ppm).
The writer checkpoints once per input second. Model calls use the same
deterministic Whistle stand-in and cost 40 simulated ms each. File reads,
FIR, gate and callback dispatch cost zero simulated ms. The callback is
`SessionFollower.on_segment`. Screen latency and real inference time are unmeasured.

## First phrase

| Stage (simulated ms) | No anchors | Normal anchors | Disposable |
| --- | ---: | ---: | ---: |
| First committed frames | 1000 | 1000 | 1000 |
| First readable input | 1000 | 61000 | 1000 |
| Gate closes, decode starts | 3000 | 61000 | 3000 |
| Decode ends | 3040 | 61040 | 3040 |
| Verified callback | 3040 | 61040 | none |

The empty poll at zero has no committed frames. At second 60 the normal
follower has 2,880,000 frames and a safe end of zero. At second 61 the
newest observation has moved past the minute knot and the safe end reaches
2,880,287 timeline frames. The first phrase spans [1024, 44544) at 16 kHz
in all three reads. The **58 s difference** precedes decoding. In the
unanchored busy control a 250 ms queue delay moves decode start to 3250 ms
and the callback to 3290 ms. Quiet input advances without a gate close.

## Cost and Stop checks

| Case | Verified entries before Stop | Extra decodes | PCM hash misses | Final segments |
| --- | ---: | ---: | ---: | ---: |
| 66 s drift | 15 | 16 | 16 | 17 |
| 5 s drift | 0 | 1 | 1 | 2 |
| Drift with deterministic jitter | 0 | 2 | 2 | 2 |
| Physical rotation every 1.5 s | 2 | 0 | 0 | 2 |
| Ownership cut back to 900 ms | 0 | 1 | 1 | 1 |
| Stop during speech | 0 | 0 | 0 | 1 |

The experimental read runs only on an idle poll with simulated demand,
capacity and explicit continuous ownership. It rebuilds at most four seconds
of the newest committed source on a nominal grid. Only the newest
silence-closed phrase qualifies. It drops the PCM and raw result, retaining
positions and hashes for comparison. Each miss compares against the verified
phrase in the same four-second interval. Even identical boundaries can
contain different PCM, so none of this work is offered for reuse.

After Stop the replay checks the full masked sample stream by SHA-256,
then compares ordered gate ranges and model input hashes with a sealed cold
`process_tracks` run. A second run with verified prefixes and verified raw
entries must match the cold segments, placed words and language with zero
new model calls. The experiment lives entirely under `tests/`.
