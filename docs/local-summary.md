# Local summaries

Run the installed command in a separate process with a UTF-8 transcript on
standard input. Use one turn per line, for example `Zoë: We approved Atlas.`

    cassini-talk --summarize-local /path/to/weights < transcript.txt

This requires a local llama-server supporting Unix sockets and native reasoning
budgets. Supply trusted GGUF files named after the default model IDs in
`src/cassini_talk/local-llm-tiers.json`, with the extension `.gguf`. The CLI
never downloads weights.
The catalog comes from codemyriad/cassini-ux at
`6f78497bbdf3538f98243020ffaf5c3e3ec2316d`.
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

Use a test Library. The preview writes D123 private summaries to meeting.json
and the published file’s codemyriad.io meeting metadata. The summary records
the model ID and source hash, prompt version, completion time and SHA-256 of
the exact model input. A speaker edit can invalidate that digest. The reader
falls back to the public summary attachment, which generation never changes.

Only meetings without a user, original or unmarked title accept generated
titles. Draft and refined titles update the canonical title and published file
name through the Library journal. Clearing or renaming cancels pending title
writes. An interrupted run may leave an opening title. Unsetting the preview
variable hides the controls. Saved titles remain visible.

HARMONY §§11–12 defer production layout and activation. Download stays
unavailable until a catalog ID has a matching desktop models.json pin with
both artifact and decoded hashes. No request is made just by selecting a tier.
For trusted loose GGUFs the preview hashes the file locally for provenance.

## Tiers and output

Auto picks the highest eligible installed tier. Only free GPU memory
reported by `llama-server --list-devices` counts. A CPU-only build or an
unavailable device list falls back to the free RAM thresholds. Use `--tier low-ram`,
`--tier balanced`, or `--tier quality` to request one eligible tier only.
Use `--no-draft` to skip the opening title. Each stdout line is a JSON object.
An optional `draft` precedes the final `summary`, `title` and `tier` object.
An empty title means neither stage produced a usable title. No library files
are modified.

Exit 69 means no eligible installed model, 75 means busy or suspended
(retry once speech and resource pressure clear), 2 means invalid input,
130 means interrupted, and 1 means a backend or verification error. Only
use the final result on exit 0.
