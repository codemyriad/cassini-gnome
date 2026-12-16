# Library round-trip vectors — D112 (L-86, L-87), D116 (D-1289) & D123 (D-1491)

Seven deterministic, CC0-1.0 vectors (`meeting.json` → `.opus` → `meeting.json` plus writer/reader rules) testing the shared meeting-file fields and legacy-date rules introduced in `D112`, `D116` and `D123`:

1. **`background-voice`** (`L-86`): `speakers[].background: true`
   - `background-voice.meeting.json`: four speakers, two marked `background: true` (one named `"Marta"`, one unnamed), proving `name` is preserved when `background: true` is set.
   - `background-voice.opus`: Library v2 Zirmeto `.opus` file with `x["codemyriad.io"].meeting.speakers` carrying `background: true` verbatim, manifest `speakers[]` keeping all four original speaker ids unchanged (`CASSINI_SPEAKER_COUNT=4`), and the transcript body unchanged.
   - `background-voice.expected.json`: exact rebuilt `meeting.json` plus expected visible speakers, row meta names, and folded consecutive background turn run (`count: 2`).

2. **`user-started-at`** (`L-87`): `startedAt` + `startedAtSource: "user"`
   - `user-started-at.meeting.json`: a received recording originally imported with `namePrefixSource: "import-time"` whose recording start was set by the person (`startedAt: "2026-11-23T14:36:00+01:00"`, `startedAtSource: "user"`).
   - `user-started-at.opus`: Library v2 Zirmeto `.opus` file carrying `startedAt` and `startedAtSource` in `x["codemyriad.io"].meeting` (never in `passthrough`), projecting `DATE` and manifest `meeting.startedAt` to `"2026-11-23T14:36:00+01:00"` and `meeting.recordedAtLocal` to `"2026-11-23T14:36:00"` (no offset, no zone, no fraction), while keeping `namePrefix`, `namePrefixSource` and `meeting.createdAtUtc` unchanged (setting a date never renames the file).
   - `user-started-at.expected.json`: exact rebuilt `meeting.json` and expected projected tags/manifest fields.

3. **`legacy-import-time-date`** (`L-87`, supersedes S-12 §11 step-3a #8): legacy synthesized `DATE` exclusion
   - `legacy-import-time-date.meeting.json`: an unknown-start received file tagged `namePrefixSource: "import-time"` with no `startedAt` / `startedAtSource`.
   - `legacy-import-time-date.opus`: simulates a pre-D112 file where publish time (`2026-11-24T09:15:00+01:00`) was written into the Vorbis `DATE` tag while `namePrefixSource` is `"import-time"`.
   - `legacy-import-time-date.expected.json`: asserts readers exclude the legacy synthesized `DATE`, resolving `startMs: null` (`inDateUnknownGroup: true`).

4. **`marked-moments`** (`D116`, `D-1289`; supersedes `D53.1` for marked moments): portable `moments` array + Markdown export exclusion
   - `marked-moments.meeting.json`: three marked moments sorted ascending by `atMs` (`0`, `4500`, `14000`), all with UUID `id`s, one with omitted `label`, unknown-field preservation (`futureMeta`), and a legacy `notes` entry alongside `moments`.
   - `marked-moments.opus`: Library v2 Zirmeto `.opus` file carrying `moments` verbatim in `x["codemyriad.io"].meeting.moments` (never in `passthrough`), while leaving `x["gocassini.com"].notes` (`D32`) completely untouched.
   - `marked-moments.md`: golden Markdown export (`vectors/export/MARKDOWN.md`) proving `## Notes` is exported while marked moments are completely excluded.
   - `marked-moments.expected.json`: exact rebuilt `meeting.json`, sorted `atMs` list, 1 s dedupe window, untouched legacy notes, and reference to `marked-moments.md`.

5. **`marked-moments-passthrough`** (`D116`, `D-1289`): mixed-version pre-D116 `passthrough.moments` compatibility
   - `marked-moments-passthrough.opus`: simulates an `.opus` file edited by a pre-D116 Mac or GNOME build that placed `moments` under `x["codemyriad.io"].passthrough.moments` (alongside an unrelated `legacyAppKey: 42`), including a legacy moment missing `id` (with an unknown `futureMeta` field) and one carrying iOS's legacy `"Marked moment"` placeholder label.
   - `marked-moments-passthrough.expected.json`: verifies `rebuild_meeting_json` lifts `passthrough.moments` into `meeting.json["moments"]` and the next D116 write migrates and normalizes `moments` into `x["codemyriad.io"].meeting.moments` (assigning the injected deterministic UUID, omitting the `"Marked moment"` placeholder label, preserving existing IDs and unknown fields, and removing `moments` from `passthrough`), surviving another `.opus` round trip unchanged.

6. **`mark-moment.json`** (`D116`, `D-1289`): writer/reader behaviour vector
   - `markCases`: input → output cases exercising empty-list insert, out-of-order insert, equal `atMs`, ±999 ms deduped, ±1000 ms accepted, and between-two-moments boundary cases.
   - `entryPointCases`: proves transcript turn context menu uses the turn's first word `startMs` (independent of playhead), while player bar and playback shortcut use the playhead, and recording uses the recording timestamp.
   - `readerNormalizationCases`: proves legacy iOS placeholder labels (`"Marked moment"`, `"Moment at 0:04"`, `"Moment at 1:02:03"`, whitespace) are treated as no label, user labels are preserved, and missing `id` is accepted on read and assigned on next write.
   - `removeCases`: proves removal keys by `id`.

7. **`received-summary`** (D123) simulates an old writer moving a verified summary into passthrough.
   Rebuild the input meeting from the Opus file, then compare the current writer's split
   (before bumping revision) to `currentWriter`. Preserve the original Received title
   even with a null private title. Neither title stage may run. Reject `invalidDuplicate`
   and each `invalidTitleSources` value with a non-null title.

## Checks

```bash
python3 -I vectors/library-vectors/round-trip/verify.py
```

To regenerate (deterministic, stdlib only):

```bash
python3 -I vectors/library-vectors/round-trip/build.py
```

## D124 dual-reader gate

Open both `identity-legacy.opus` and `identity-zirmeto.opus` under the
[identity contract](../../../contract/IDENTITY.md). Both reuse the silent
audio, speakers, provenance, timestamps and meeting ID of `background-voice`.
Expect “Ciao, José!” (Sam, 1000–4000 ms) and “Bonjour, ça va ?” (Robin,
4500–8000 ms). Verify the audio hash and the same rebuilt meeting in both.
`verify_identity` also combines the tag sets with a different legacy transcript
to test priority, corrupt metadata fallback and rejection of mixed chunks.
The Zirmeto file is a reader test only. Writers still emit `CASSINI_*`.

For the writer gate, edit the Zirmeto file to revision 5, title “Revised
schedule” and first utterance “Buongiorno, José!”. Compare against
`identity-edited.opus`. Only the legacy family may remain. Reopen with
the dual reader and check both edits and unchanged audio.
