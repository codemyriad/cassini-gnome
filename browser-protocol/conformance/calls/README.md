# Simple call signals (`calls-v2`, D-1441)

Literal vectors for SPEC-CONTROL "Simple call signals". Each file has an independent
Python oracle here; `tests/test_calls_v2.py` checks that every oracle reproduces its
vectors, that the built-in list matches its schema and grammar, and that the wire
examples validate against `schemas/`.

| File | Oracle | Who runs it |
| --- | --- | --- |
| `meeting-origins.json` | `origins.py` (grammar) | the extension ships a byte-identical copy as `extension/meeting-origins.json` |
| `origin-vectors.json` | `origins.py` | the extension's hook registration and matcher |
| `producer-vectors.json` | `producer.py` | the extension's hook and worker (callStarted / callEnded) |
| `policy-vectors.json` | `policy.py` | GNOME and Mac production auto-record policy (pipewire cases: GNOME only) |

The oracles are references for the vectors, not production code. They are not a
site detector, a live-product claim, or evidence that an app already implements the
policy: each adopting implementation runs these inputs against its own code, and the
real Nextcloud Talk gate keeps checking actual recordings.

Mute, silence, packet counts and energy are deliberately not inputs that change
anything: the vectors that feed them in expect no effect.
