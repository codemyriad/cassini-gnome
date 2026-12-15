# Local summaries

Run the installed command in a separate process with a UTF-8 transcript on
standard input. Use one turn per line, for example `Zoë: We approved Atlas.`

    cassini-talk --summarize-local /path/to/weights < transcript.txt

This requires a local llama-server supporting Unix sockets and native reasoning
budgets. Supply trusted GGUF files named after the default model IDs in
`src/cassini_talk/local-llm-tiers.json`, with the extension `.gguf`. The CLI
never downloads weights.
The catalog comes from codemyriad/cassini-ux at
`9a53764d2b8bd8ceeece003cc862ecb35eb3c1b1`.
`tests/test_local_summary.py` checks its SHA-256 against that pin.

## GTK developer preview (D-1492)

To exercise the preview, start a fresh app process with a private directory
containing trusted local GGUFs and a compatible llama-server on PATH.

    CASSINI_LOCAL_SUMMARY_DIR=/path/to/weights cassini-talk

Settings → Transcription → Summary selects Auto or one hardware-eligible
tier. The meeting’s Summary section allows generation, regeneration and
cancellation. Completing transcription with no user title starts the same
worker with the opening draft enabled. Recording, speech work and system
pressure interrupt generation. Retry from Summary when resources are free.

Use a test Library. This preview writes to meeting.json and to published
Cassini files via Library v2 passthrough. The provisional extra member
`gnomeLocalSummaryV1` contains the displayed title, verified Markdown,
model ID, tier, prompt version, transcript SHA-256 and speaker digest.
An interrupted run may leave a draft. The preview only displays matching
results and always gives a user title precedence. Neither stage rewrites
the canonical title fields, automaticTitle, audio or filename. Unset the
variable to hide the preview. Stored results remain in the meeting.

HARMONY §§11–12 (D122) defer production rollout pending the desktop schema,
layout, copy and approved dist pins. Download stays unavailable until a
catalog ID has a matching desktop models.json pin with both artifact and
decoded hashes. No request is made just by selecting a tier.

## Tiers and output

Auto picks the highest eligible installed tier. Only free GPU memory
reported by `llama-server --list-devices` counts. A CPU-only build or an
unavailable device list falls back to the free RAM thresholds. Use `--tier low-ram`,
`--tier balanced`, or `--tier near-luna` to request one eligible tier only.
Use `--no-draft` to skip the opening title. Each stdout line is a JSON object.
An optional `draft` precedes the final `summary`, `title` and `tier` object.
An empty title means neither stage produced a usable title. No library files
are modified.

Exit 69 means no eligible installed model, 75 means busy or suspended
(retry once speech and resource pressure clear), 2 means invalid input,
130 means interrupted, and 1 means a backend or verification error. Only
use the final result on exit 0.
