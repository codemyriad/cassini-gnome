# Local titles and summaries

## Titles without a model (D-1532)

When a transcription finishes, `src/cassini_talk/draft_titles.py` names a
meeting that has no title. It needs no setting, summary, model or download, and
reads only that meeting. It joins up to two word pairs said at least twice,
dividing phrases at English and Italian filler, punctuation and turns. With no
such pair, or when the words are clearly in another language, the title is the
meeting's recording date (`2026-12-15`). A meeting without words stays untitled.

The rules follow `codemyriad/cassini-summary-llm` `experiments/d1528`, with the
filler lists of `d1527` and `d1528` merged. That experiment falls back to room
and date. Here a captured room or window name is already the title and D123
protects it, so only the date is added.

A draft is saved as `titleSource: "meeting-window"` with
`titleGeneration: "instant"`. It never replaces a user title, a captured or
original name, an imported file's name, or any title already stored, so
transcribing again keeps the first draft. A failure is logged and leaves the
transcript as it is.

The rest of this page is optional and needs a local model. With one installed,
the preview below can replace a draft with a refined title.

## Command line

Run the installed command in a separate process with a UTF-8 transcript on
standard input. Use one turn per line, for example `Zoë: We approved Atlas.`

    cassini-talk --summarize-local /path/to/weights < transcript.txt

This requires a local llama-server supporting Unix sockets and native reasoning
budgets. Supply trusted GGUF files named after the default model IDs in
`src/cassini_talk/local-llm-tiers.json`, with the extension `.gguf`. The CLI
never downloads weights.
The catalog comes from codemyriad/cassini-ux at
`b41a146b84a3ea2b5ce7355ac63d7d71056791cf`.
`tests/test_local_summary.py` checks its SHA-256 against that pin.

## GTK developer preview (D-1492)

To exercise the preview, start a fresh app process with a private directory
containing trusted local GGUFs and a compatible llama-server on PATH.

    CASSINI_LOCAL_SUMMARY_DIR=/path/to/weights cassini-talk

Settings → Transcription → Summary selects Auto or one hardware-eligible
tier. The meeting’s Summary section allows generation, regeneration and
cancellation. Completing transcription with no user title starts the same
worker. Its model-written opening draft runs only if the meeting is still
untitled. Recording, speech work and system pressure interrupt generation.
Retry from Summary when resources are free.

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
