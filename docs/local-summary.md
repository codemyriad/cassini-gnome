# Local summaries

Run the installed command in a separate process with a UTF-8 transcript on
standard input. Use one turn per line, for example `Zoë: We approved Atlas.`

    cassini-talk --summarize-local /path/to/weights < transcript.txt

This requires a local llama-server supporting Unix sockets and native reasoning
budgets. Supply trusted GGUF files named after the default model IDs in
`src/cassini_talk/local-llm-tiers.json`, with the extension `.gguf`. Balanced
can use the same file for both cache precisions. No weights are downloaded.
The catalog comes from codemyriad/cassini-ux at
`60778129f138a148c622dc8569ca57b2a0ff8f00` and is unchanged at `692d5b6`;
`tests/test_local_summary.py` checks its SHA-256 against that pin.

## Desktop scope (D122)

Under cassini-ux `D122` (HARMONY §§11–12), only tier selection and this
model-agnostic harness are binding for GNOME in Wave 0. The app never runs the
command. There is no summary view, progress state, Settings tier override or
download. Summary generation and storage wait for a `meeting.schema.json`
summary field, layouts, shared strings, and weights pinned in `MODELS.md`.
Progressive titles are deferred on desktop. The `draft` and `title` output
never change a meeting's `title`, `titleSource`, `automaticTitle` or file name.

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
