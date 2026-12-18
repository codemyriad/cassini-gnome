# Harmony contract: Zirmeto for GNOME and Zirmeto for macOS

[Native identity](IDENTITY.md) (D124) governs names, identifiers and recording compatibility.

Owner: the coordinator (Claude, acting for Silvio). Agents propose changes in their INBOX reply or in a PR, never by
diverging in code. The design canvas "Zirmeto recording" is the source of truth. Its frozen export is in `design/`:
- `design/png/NN-<page>-<Board>[-mac].png` is the visual.
- `design/source/<Board>.dc.html` has the exact copy and tokens. A `*-mac.dc.html` file only wraps the base board with
  `platform="mac"`. Each base board holds both platforms behind `mac` / `gnome` switches.

Silvio's resolved comments on the canvas:
- Transcription happens on this computer only. There is no remote/server option anywhere.
- Export offers exactly two formats: "Zirmeto file" and "Markdown". (Phase 1. Phase 2 keeps both as the two
  primary choices and adds Plain text, SRT and WebVTT under "More formats": `PARITY.md` export contract, `D99`.)

If the canvas and an older document (SPEC-CONTROL "Product behavior", ADVISOR-APP-CONTROL item 3, DIRECTION 1/2,
APP-CONTROL UX notes) disagree, **the canvas wins**.

## 1. One product, two native skins

A person who uses both apps should find the same:
- words
- states
- errors and their actions
- confirmations
- formats
- keyboard concepts
- Library folder
- export results

Only the chrome differs: window decorations, settings window type, dialog alignment, menu bar extra vs notification,
shortcut glyphs and system fonts. Everything in sections 2–9 is shared verbatim unless a row says otherwise.
Section 10 lists the only allowed platform differences, and the colour rows (10.1–10.15) that both apps share.

## 2. Vocabulary (user-facing text only; code identifiers are free)

| Concept | Say | Never say in UI |
|---|---|---|
| main view | Library (desktop); All meetings (phones, L-50) | Meetings window, Documents, Browser Meetings |
| one recording | meeting | session, recording folder, track, file (except "Zirmeto file") |
| start / stop | Record / Stop on all four apps (L-48; "Stop Recording" only as the Mac menu-bar item, replacing "Finish" on phones) | New Recording…, Stop and Save, Finish, Record this computer, Record Meeting |
| your mic | Your microphone / Me | Microphone input, mic track |
| remote side | The others; this computer's sound | Desktop audio, System output, Output audio, selected processes |
| browser path | Listening inside your browser; browser companion | extension, native host, control host, WebRTC |
| transcribe (verb) | transcribe / transcribed / transcribing (`L-69`, `D105` §1) | "write down" / "written down" / "writing down" for the process. Allowed only as brand voice in the first-run hero: "Every word written down." and "Zirmeto writes it all down." |
| diarization | Tell speakers apart | diarization, speaker embedding |
| voiceprint | saved voice / voiceprint; "voice profile" only in confirmation 2 | embedding |
| storage | selected Library (D124) | any path picker for recordings |

Never shown to a person: Hz, channels, PID, SHA-256, schema, fingerprint, raw GStreamer/AVFoundation/OS error text,
".opus" as a word, "Unknown Speaker", "Audio Does Not Match", "Open a Meeting".

Typography:
- Typographic apostrophes and quotes everywhere: ’ “ ”. The canvas mixes "Let's" and "Let’s"; normalise to ’.
- en-GB spelling: Recognise, recognised.

## 3. Meeting state (shared model, one badge)

The state is stored as independent fields. The badge is derived from them.

```
lifecycle   : recording | saving | saved
origin      : own | received
interruptedAtMs : null | integer      (capture ended without Stop; gap/crash/kill recovery)
transcript  : none | queued | running | done | failed | damaged
etaMinutes  : integer, only while queued/running
error       : null | { id, action }   (an entry of section 5)
```

The badge is the first matching row, top to bottom:

| Condition | Badge text (exact) | Tint |
|---|---|---|
| lifecycle = recording | `Recording 12:48` (live timer, section 6; dot glyph) | red |
| lifecycle = saving | `Saving…` (spinner) | neutral |
| transcript ∈ {queued, running} | `Transcribing · 4 min` for positive ETA (spinner; provisional variants below) | neutral |
| error ≠ null **and** error.action ≠ null | `Needs attention` | amber |
| interruptedAtMs ≠ null | `Interrupted` (alert glyph; position in the meeting) | amber |
| origin = received | `Received` (incoming glyph, transparent fill and line outline) | outline |
| otherwise | *(no badge)* | — |

L-25/L-26 additionally define `Importing…` (neutral, spinner) on an active transient import entry. It is not a new persisted lifecycle. Cross-domain priority against an existing meeting is not drawn: **PROVISIONAL, pending Alex; current value is no shared importing lifecycle or cross-domain rule**. The existing meeting precedence above is unchanged. The independent `entryVectors` array covers the Importing badge without inventing that priority.

Positive ETA uses catalog `states.badge.transcribing`, including one minute (`Transcribing · 1 min`). **PROVISIONAL, pending Alex:** zero minutes retains `Transcribing, less than a minute left`; absent/invalid ETA retains `Transcribing…`. Do not turn those into a new compact label without a decision. When a transcription job starts with retained partial words or a warm recognition cache, apps show the matching `Resuming` runtime labels (`states.badge.resuming`, `states.badge.resuming.underMinute`, `states.badge.resuming.noEta` on badges/status fallbacks, and `transcribing.resuming` as the status-line prefix and details heading, `D121`), keeping `Audio done` monotonic rather than resetting to `0:00`. When `transcript = none` and partial words or a valid recognition cache exist, show `Resume` (`common.resume`) with `transcribing.stopped.line` instead of `Transcribe` (`common.writeDown`) or `"Not transcribed"` (`D121`, `COMPONENTS.md` §13).

Every badge is a pill (`22 px` tall, `12 px` weight-600 text, `8 px` horizontal padding, `4 px` glyph-to-label gap across all four platforms; L-54), tabular digits, with its glyph (`transcribing` spinner coloured in `accent`; L-45). Needs attention also has an alert glyph. Tone ids `accent` and `grey`, and the legacy `dot` boolean, are removed from v3 badge output; no compatibility aliases. Current model identifier `needsAttention` is retained (canvas visual name `attention`); code identifiers remain free under section2.

What the person can do (canvas "States" board):
- recording: rename, add a note, Stop.
  When the device has headroom under `transcribeWhileRecording` (`D111`, `D118`, §3.1), lines and speaker headers recognised so far appear under `"Transcript so far"` (`transcribing.transcriptSoFar`); a busy device sheds live work per §3.1 without touching capture, and Stop's finalization writes the meeting down as usual.
- saving: nothing; the audio is already safe.
- transcribing: play, rename; read live draft turns under `"Transcript so far"` as they arrive (before its first published words, desktop keeps the lines recognised while recording, `D-1283`, `D118`).
- ready: everything.
- interrupted: everything, on what was captured. This is history, not an error.
- received: everything except transcribing it again.
- needs attention: the one action named in its line.

Rules:
- Interrupted meetings are transcribed like any other. They show the Transcribing badge while that runs, then "Interrupted". The position-bearing current copy is `meeting.interruptedAt`, outside the badge.
- A received meeting whose file has no transcript may be transcribed once. "Except transcribing it again" only
  blocks a second time.
- Clearing an error removes the badge; the meeting then shows whatever the other fields give.
- The vectors in `vectors/states/states-vectors.json` version 3 are binding. Apps run both meeting and transient-entry cases. See [Status badges](STATUS-BADGES.md) for L-25/L-26, glyphs, catalog ids and explicitly provisional current values.

### 3.1 Live speaker display & streaming diarization (`D118`, `D-1367`)

Builds on [`contract/HEAD-START-TRANSCRIPTION.md`](HEAD-START-TRANSCRIPTION.md) (capture isolation, read-only disk following, `transcribeWhileRecording`). Desktop and Mobile keep platform-appropriate internals (Option B) behind one shared UI, shedding, and finalization contract:

- **Speaker headers in `"Transcript so far"` (`transcribing.transcriptSoFar`):**
  - **Desktop (GNOME, macOS):**
    - *Tier 1 (zero ML):* Immediately label known tracks from `session.json` — `"You"` (`live.speaker.you`) for the local microphone, Browser Companion remote participant names when present, and `"Others"` (`live.speaker.others`) for unseparated remote/system audio.
    - *Tier 2 (mixed audio, `D121` / `D-1408`):* Run resource-guarded streaming Sortformer (and any diarizer warming or 16 kHz scratch staging) **only** on groups eligible under the shared `D121` `groupTracks` rule ([`contract/TRANSCRIPTION-PARITY.md`](TRANSCRIPTION-PARITY.md) §4.1, `vectors/diarization/`): `system` (`others`), whole-tab (`tab`, `media`, `application`), sole room `microphone` (`me` alone), or a lone unnamed browser `remote` group (`remote_group_count == 1` across the session layout including D56 silent `remote` groups, with no capture-supplied `participantName` or `labelSource: "dom"`). Multi-remote SFU sessions (`>= 2` distinct `remote` groups) and DOM-named `remote` groups skip live streaming diarization and diarizer staging, while opportunistic live CAM++ saved-voice matching on non-`me` groups stays unchanged when headroom permits.
  - **Mobile (iOS, Android):**
    - Run streaming Sortformer (`28 s` rolling windows + `VoiceClipCache`) and opportunistic live CAM++ voiceprint naming once a speaker has `>= 4 s` of clean speech and available memory headroom is `>= 200 MiB` (iOS) / `>= 384 MiB` (Android).
    - Skip live diarization and live CAM++ on iOS `< 3.25 GiB` RAM (`D75.1` floor, Whistle-only), Android API 26–28 (`AacCapture`), and backgrounded mobile capture; run full diarization + CAM++ at Stop.
  - Colours follow §10.10–10.12 (`speaker-0` stone while provisional/unnamed; assigned `speaker-1`..`speaker-6` once named; `common.autoTag` `"auto"` for saved-voice matches).
- **Seamless provisional → named relabeling:**
  - When a provisional speaker (`Speaker 1`, `common.speaker.unnamed`) is matched to a saved voice (`Alex`) or resolved to a known participant, update existing turns in `"Transcript so far"` in place retroactively without jumping scroll position, resetting text selection, or flickering.
- **Canonical shedding ladder (recording durability always wins):**
  - Under CPU, memory, or thermal pressure, backgrounding, or preemption, apps MUST shed live work strictly in this order:
    1. Shed live **CAM++** voiceprint matching (keep provisional `Speaker n` labels).
    2. Shed live **Sortformer** diarization (keep live ASR text; Tier 1 zero-ML track labels remain free on desktop).
    3. Shed live **ASR** (keep `"Transcript so far"` frozen with what was already decoded).
    4. **Never** degrade, block, or interrupt audio capture.
- **Fast Stop-time finalization invariant:**
  - When recording completes without ASR shedding or cache/checkpoint validation misses, Stop reuses validated live ASR state (`cassini.recognition-cache.v2` on desktop; committed-prefix checkpoints on mobile) to finish only the tail.
  - **Batch-equivalence gate for live diarization/embedding reuse:** Stop MAY reuse live diarization/embedding state **only when proven batch-equivalent to `afterStop`**. Because desktop D24 runs offline diarization over complete, timeline-aligned audio groups, desktop live-diarization reuse MUST require explicit validation of model/configuration, grouped-PCM alignment, and serialized state checksum/version, backed by cold-versus-live conformance fixtures.
  - If live diarization/embedding state is unvalidated, fails the batch-equivalence gate, or was shed/interrupted, Stop MUST rerun standard D24 offline diarization while **retaining valid live ASR cache entries** (`cassini.recognition-cache.v2`). Any ASR cache/checkpoint validation miss falls back deterministically to standard full batch processing. In all cases, final published output MUST preserve exact parity with [`contract/TRANSCRIPTION-PARITY.md`](TRANSCRIPTION-PARITY.md) §5 and [`contract/LIBRARY.md`](LIBRARY.md).

## 4. Library folder

- Both desktops and their browser hosts MUST follow [D124 Library selection](IDENTITY.md#desktop-library) for all reads, writes and folder copy. Use literal defaults, independent of `$XDG_MUSIC_DIR`.
- "Choose folder", Move Library (confirmation 3) and the "drive not connected" banner come in a later milestone, once
  the hosts read a shared Library-location config.
- There is **no save dialog for recordings**. Record writes into the Library.
- **Amended by `D105` §§1, 3–4 (2026-11-18):** the verb is "Transcribed" (`L-69`). First run now shows lines that are true in every backup state: desktop `"Transcribed on this computer, kept in {folder}"` (`firstRun.privacy.computer`, no full stop; the folder is a link that opens it, then a pencil that opens the Move… flow), phones `firstRun.privacy.{phone,iphone,ipad}` over `firstRun.privacy.backups.{phone,ios}`, each after an accent shield. The `D98`-gated `privacy.onDevice.*` lines below are kept as the Settings privacy line on phones; desktop Settings uses `settings.transcription.privacyLine`.
- Privacy line on first run (`L-09`, `D-938`, `D98`; shown on first run only per `L-27`, `L-30`; `PROVISIONAL` async copy review tracked in `D-1019`): Phase 2 adopts the device-specific `L-09` wording `"Transcribed on this {device}. The audio never leaves it."` (`privacy.onDevice.computer` on GNOME / `privacy.onDevice.mac` or `privacy.onDevice.computer` on macOS; `privacy.onDevice.phone` on Android **only in the Android phone-only state**; while phone cloud backup is on — the default — phones show the backup-qualified `privacy.onDevice.{iphone,ipad,phone}.withBackup` `"Transcribed on this {device}. Never uploaded, except to your encrypted cloud backup."`; iOS with backup off shows `privacy.onDevice.{iphone,ipad}.backupExcluded` `"Transcribed on this {device}. Zirmeto never uploads the audio and marks it to be left out of iCloud Backup."` and never "The audio never leaves it.", because `NSURLIsExcludedFromBackupKey` is backup guidance and does not guarantee exclusion from backups or Quick Start migration; see `PARITY.md` Wave 6 contract §§2–3), while keeping legacy `"Recordings and transcripts stay on this computer, in Music/Zirmeto."` (`firstRun.footer`) intact in `strings/strings.json` so existing app pins stay non-breaking.
- Ownership of the files:
  - `session.json` and the WAV files are **capture-owned**: written by the browser host or native recorder only.
  - The apps write their own data to an app-owned `meeting.json` next to them: title, notes, speakers and names
    with provenance, transcript status, error.
  - A per-app index or cache is rebuildable and never authoritative.
- Received files are copied into the Library: `Received-<uuid>/` holding the original `.opus` plus `meeting.json`
  (with `received: {originalName, originalFolderName?, sha256}`). Duplicates are detected by sha256.
- Voiceprints never go in the Library. They live in local app data (Wave 6 `D-977` GNOME, `D-978` macOS; `D25`, `D98`):
  - GNOME: `$XDG_DATA_HOME/zirmeto/voices`
  - Mac: `~/Library/Application Support/Zirmeto/voices` (local Saved voices only; never synced to iCloud or uploaded — section 12 and [`PARITY.md`](../PARITY.md) Wave 6 contract).
- The Mac agent drafts the exact layout in `ux-draft/LIBRARY.md` and `ux-draft/meeting.schema.json` (wave 1).

## 5. Errors: one line, one action, never a dialog

Errors are amber lines and info lines are accent-tinted. A line has: an icon, the line, an optional "when" subline
(debug/test only, not shown), and one action button.

Where a line appears:
- Under the Meeting headline and under the Library preview H1.
- The Library offline banner is the one exception (a banner).
- During a recording, the line also appears on the Recording page.

Lines are never shown as an AdwToast, NSAlert, AdwAlertDialog, toast or raw text.

| id | Line (exact) | Action | Platforms |
|---|---|---|---|
| mic-silent | No sound from your microphone. | Check sound settings | both |
| mic-silent (Recording page row) | No sound. Check your sound settings. | Check | both |
| others-permission | The others are not being recorded. Allow Zirmeto to record this computer’s sound. | Open System Settings | mac |
| disk-low | Only {n} minutes of space left. | — (D7: warn below 30 min; stop and keep at the reserve) | both |
| disk-stopped | Zirmeto stopped recording to keep some space free on this computer. Everything up to now is saved. | — (draft) | both |
| transcribe-failed | Could not transcribe this meeting. The audio is fine. | Try again | both |
| model-download-failed | Could not download {model}. Whistle keeps transcribing your meetings. | Retry | both |
| others-fallback (info) | Recording the others from this computer’s sound. | Why? | both |
| transcript-damaged | This file’s transcript is damaged. The audio plays. | — | both |
| library-offline (banner) | Your Library is on a drive that is not connected. | Choose folder | both, later milestone |

Errors that exist in code today and have no drawn line yet: export failed, a file that cannot be opened or imported,
playback failed, microphone permission declined, Connect failed, device changed mid-recording.
- The coordinator adds their copy to `ux-draft/strings.json` **before** the milestone that replaces the old toasts or
  alerts.
- Until then, keep the existing behaviour. Do not invent copy.

## 6. Formats (binding vectors: `ux-draft/format-vectors.json`)

- Formatting is fixed English (en-GB patterns) with a 24 h clock. Both apps are English-only today.
- The time zone is the system time zone. The vectors pass `tz` explicitly.
- Position in a meeting: `00:14:32`. Always HH:MM:SS, zero-padded, floored to whole seconds. This replaces GNOME's
  m:ss and the Mac's formatClock.
  - Exception, Mac player (`D108` §10): elapsed and length read `0:01` and `35:54`, minutes unpadded, and
    `h:mm:ss` for a meeting of an hour or longer.
  - Exception, GNOME player (`D112`, `D-1162` Meeting row): elapsed and length omit hours for meetings under an hour
    (`00:04`, not `00:00:04`), and use `HH:MM:SS` from one hour on.
  - Turn times, search contexts and copied positions keep `HH:MM:SS` on both desktop apps.
- Live timer:
  - big timer and notification: `00:12:48`
  - badge and header pill: `12:48`, minutes unpadded, `1:02:48` from one hour on.
- Duration of a meeting: `52 min`, `1 h 03 min`. Under a minute: `under 1 min`.
- Talk time: `9 min 40 s`.
- Confirmed speech: `4 h 12 min confirmed speech`.
- Day group header: `Today` / `Yesterday` / `Friday 23 October`, with the year appended when it is not this year.
- Preview subtitle: `Today, 09:00 · 52 min`; for a received meeting, `Friday 23 October, 15:00 · 34 min · Received`.
- Search result date: `Today` / `Yesterday` / `20 October`.
- Search context subtitle: `Today, 09:00 · 52 min · at 00:14:32`.
- Row meta (L-51, L-53):
  - Desktop card line two (6px below the title): `{time}` / `{duration} · {names}` (middle dot as its own element with equal space each side; no dot after a badge). Names are in order of first speaking, unnamed speakers are `Speaker n`, and the list stops after 3 names with `+{k}`.
  - The canvas shows "2 speakers"/"3 speakers" on phones (L-52, from `1 speaker` up); desktop keeps speaker names.
  - While recording: meta `Listening inside your browser` / `Your microphone and the meeting in your browser`.
- Row quote line (**cut in UI, L-53**): Library lists on all four apps drop the transcript preview / pull-quote line under each row. Search results keep their snippet (`common.quote`).
- Skips: 10 seconds. The buttons are labelled "Back 10 seconds" and "Forward 10 seconds".
- Player: elapsed `00:03:12` and total `00:47:05`, never the remaining time. Rate shows `1×`.
- Following the transcript is implicit; there is no Follow-along switch.
- Sizes: `17 MB`, `640 MB download`, `about 24 MB`.
- Plurals: `less than a minute left` (0) / `about 1 minute left` / `about {n} minutes left`; `1 place in 1 meeting` / `{n} places in {m} meetings`;
  `1 person.` / `{n} people.`

## 7. Confirmations: only these six (Esc = secondary, Return = primary, except 4, 5 and 6)

| # | Title | Body | Secondary | Primary |
|---|---|---|---|---|
| 1 | A recording is running | Stop and keep it, or keep recording in the background? | Keep recording | Stop and keep it |
| 2 | Delete {name}’s voice profile? | Zirmeto will no longer recognise {name} in new meetings. Names already in transcripts stay. | Cancel | Delete (destructive) |
| 3 | Move the Library while recording? | The meeting being recorded moves to the new folder when you press Stop. | Cancel | Move Library |
| 4 | Delete “{title}” permanently? | Its audio and transcript are removed from this computer. This can’t be undone. | Cancel | Delete (destructive) |
| 5 | Empty the Trash? · Mac: Delete all recently deleted meetings? | Every meeting in the Trash is removed from this computer, with its audio and transcript. This can’t be undone. · Mac: Every recently deleted meeting is removed from this computer, with its audio and transcript. This can’t be undone. | Cancel | Empty Trash · Mac: Delete All (destructive) |
| 6 | Remove {model}? | Its files ({size}) are deleted. You can download it again later. | Cancel | Remove (destructive) |

- Confirmations 4 and 5 are Phase 2 (`D100`, `D-1000`; catalog `confirm.deletePermanently.*`, `confirm.emptyTrash.*`,
  status `draft`). They appear only inside the deleted-meetings view (section 7.1), never on a Library meeting.
  Because they remove data for good, **Return is Cancel** for 4 and 5 (no default destructive button); Esc is Cancel.

- Confirmation 6 (`D117`, `D-1343`; catalog `confirm.removeModel.*`, status `draft`) guards removal of a downloaded,
  non-bundled model (speech models and the speakers model) on **all four apps**. Removal is always two steps: the
  low-prominence trigger `models.remove` ("Remove…") opens confirmation 6, and only its primary deletes the files.
  **Return is Cancel** and Esc is Cancel, as for 4 and 5. The trigger is never prominent: on desktop a flat, borderless
  button in dim text colour at the row's trailing end (no fill, not `suggested-action`/`destructive-action`, not the
  error colour); on phones a secondary row action (swipe action, context or overflow menu item), never a filled or red
  button. Cancel leaves every file in place. After Remove of the speech model in use, the app falls back to Whistle and
  shows its `models.*.removedFallback` line, as before, **only where Whistle is supported on the device**. Where it is
  not (Android x86_64, D75.2; the A10 iPad, D85), the app never selects Whistle and never shows a line that says new
  meetings use Whistle: capability-aware selection picks another downloaded speech model the device supports, or else
  the app enters the model-download-required state (speech model not downloaded, download offered). The bundled model
  (Whistle) has no Remove (`models.included`).

- Confirmation 1 appears when the person closes the window or quits while a recording runs. That replaces today's
  auto-stop on close and silent keep.
- "Forget everyone…" uses confirmation 2's shape. Its copy will be in strings.json.
- Deleting a meeting moves it to the Trash with no confirmation (D29). GNOME shows one undo toast for 5 s and trashes
  when it closes; macOS offers Edit › Undo Move to Trash (⌘Z) and shows no toast.
- Phase 2 (`D100`): moving a meeting to the Trash / Recently Deleted stays reversible and unconfirmed (Undo, then
  Restore for 30 days). Only Delete permanently and Empty Trash / Delete All are irreversible, and only they confirm
  (4 and 5). Section 7.1 has the rules.

### 7.1 Trash and Recently Deleted (Phase 2, `D100`, `D-1000`; GNOME `D-1032`, Mac `D-1033`)

> **Withdrawn by `D101` (`decisions/DECISIONS-UX.md`) (2026-11-14, Silvio):** desktop keeps the system Trash with Undo. The in-app Trash / Recently Deleted view, the soft-delete store under `.cassini/trash/` and the 30-day retention were approved by mistake and are not required. Help and Mac Saved Voices stand. If an app already built the view, it may stay; do not spend more effort on it.

The rules below, and confirmations 4 and 5, apply only to an app that already shipped the view.

Until an app's slice merges, that app keeps D29 (system Trash) unchanged. After it merges:

- **Nouns.** GNOME says **Trash** (`menu.trash`, `trash.title`, `common.moveToTrash`, `meeting.trashedToast`); macOS
  says **Recently Deleted** (the `mac` text of the same `menu.trash` / `trash.*` ids, and
  `meeting.moveToRecentlyDeleted` on every Mac move entry point: File menu, row context menu, Meeting menu, the
  top-bar button and the Edit › Undo action name). Never mix them on one platform.
- **Where a deleted meeting goes (storage: [`library-v2/SPEC.md`](library-v2/SPEC.md) §7.1, binding).** A meeting
  is moved whole, by identity, into one hidden entry `<Library>/.cassini/trash/<entry-id>/`, with an `entry.json`
  holding `deletedAtUtc`, the original published name, the working-folder path and the identity. "Whole" means
  every representation it has: (a) a published root `.opus` only (an imported standalone Zirmeto file, or a meeting
  whose working folder is gone); (b) the published `.opus` plus its `.cassini/sessions/<id>/` working folder; or
  (c) a working folder only (an unpublished v2 meeting, or a v1 root `Recording-` / `Received-` folder before
  conversion). Every move is an atomic no-replace rename on the Library's volume, under the Library lock and recorded
  in the Library journal, so a crash between moving the published file and the working folder is finished at the
  next launch; a meeting is never left half in the Library. It works inside the Flatpak and the Mac sandbox without
  the Trash portal or `FileManager.trashItem`. No byte of the meeting is rewritten, and the Zirmeto file format does
  not change (`D51`).
- **Undo.** GNOME: the toast's Undo restores it at once (nothing waits for the toast to close any more). Mac:
  Edit › Undo Move to Recently Deleted (⌘Z) does the same. After that, Restore in the view.
- **Not in the Library.** A meeting in `.cassini/trash/` is not in the Library list, Search, filters, Saved-voice
  meeting counts or `Export All as ZIP…`. Its star (per-device state) is kept until it is deleted permanently.
  Importing the same file again creates a new meeting; both are kept.
- **The view.** Opened from `menu.trash` (section 10). GNOME: an AdwDialog titled `trash.title`; macOS: a single
  window titled `trash.title`. Header end: `trash.emptyTrash` (`Empty Trash…` / Mac `Delete All…`), insensitive when
  empty. While not empty, the info line `trash.retentionNote` sits above the list (`trash.list.a11y`). Each row:
  the title (LIBRARY-RULES R6), then `format.previewSubtitle` (original day, time and duration, HARMONY 6) · 
  `trash.row.daysLeft` (or `trash.row.lessThanDay` under 24 h), newest deletion first. Each row has `trash.restore`
  and `trash.deletePermanently` as buttons and in its context menu; Delete (GNOME) / ⌘⌫ (Mac) on a focused row is
  Delete permanently. Rows do not open or play. Empty: `trash.empty` with the trash glyph. Look PROVISIONAL, pending
  Alex (`D-1019`).
- **Restore** (no confirmation): moves the working folder back first and the published file last, so the meeting
  reappears complete. It returns unchanged to its original day group (start time `recordedAtUtc`, `D95`); it is not
  opened. If another meeting now has the original file name, the restored file takes the next free ` (2)`, ` (3)`…
  name (S-12 §2 suffix rule); its title does not change. GNOME shows `trash.restoredToast`; the Mac shows nothing. If
  the same meeting is already back in the Library (same identity), or a move fails before anything changed, nothing
  changes and the view shows the amber line `trash.restoreFailed`.
- **Delete permanently** (confirmation 4) and **Empty Trash / Delete All** (confirmation 5, one journaled removal
  per entry): each entry is first renamed to `.cassini/trash/.purge-<entry-id>` (it leaves the list at once), then
  removed recursively: the published `.opus` and the working folder (audio, transcript, `meeting.json`), then
  `entry.json`. It never goes to the system Trash. If the first rename fails, nothing was removed and the view shows
  `trash.deleteFailed`; an interrupted removal is finished at the next launch, silently. Saved voices are not touched
  (they live outside the Library, section 4).
- **Retention: 30 days (PROVISIONAL, pending Silvio, `D-1019`).** At launch and at least hourly while running, an
  entry whose `deletedAtUtc` is 30 × 24 h or more in the past is removed exactly as Delete permanently, without a
  dialog; `trash.retentionNote` and `help.trash.body` tell the person up front. Days left =
  floor((deletedAtUtc + 30 d − now) / 24 h).
- **Phase 1 leftovers.** Meetings already in the system Trash from D29 stay there and are restored with Files ›
  Restore / Finder › Put Back as before; nothing is migrated. `meeting.trashUnsupported` no longer applies (the
  trash, `.cassini/trash/`, is inside the Library); `meeting.trashFailed` (GNOME) and `meeting.recentlyDeletedFailed` (Mac)
  cover a failed move. All old ids stay in the catalog.
- **Library move** (later milestone): `.cassini/trash/` moves with the Library.
- Every app PR on these paths carries `two-reviewers` (deletion, `AGENTS.md`, `D98`).

## 8. Keyboard

| Action | GNOME | macOS |
|---|---|---|
| Record / Stop (in the app) | Ctrl+R | ⌘R |
| Record / Stop (anywhere) | Ctrl+Alt+R (GlobalShortcuts portal) | ⌥⌘R |
| Mark a moment / Mark this moment (recording or playback, D116) | Ctrl+Shift+M | ⇧⌘M |
| Find in this meeting / Search | Ctrl+F (focuses Find in this meeting when a meeting is open in the pane, L-44; sidebar search otherwise) | ⌘F (same: Find in this meeting when open, L-44; sidebar search otherwise). `D108`: ⌘F opens the find bar under the toolbar, ⌘G / ⇧⌘G step, Esc closes; ⌥⌘F focuses the sidebar search |
| Import audio… | Ctrl+O (L-23, L-25) | ⌘O (File › Import Audio…, L-23, L-25) |
| Export… | Ctrl+Shift+E | ⇧⌘E |
| Preferences / Settings | Ctrl+, | ⌘, |
| Play/Pause; back/forward 10 s | Space; ← / → | Space; ← / → |
| Next / previous turn (while listening, D70) | Alt+↓ / Alt+↑ | ⌥⌘↓ / ⌥⌘↑ |
| Next / previous speaker (while listening, D70) | Alt+Shift+↓ / Alt+Shift+↑ | ⌥⇧⌘↓ / ⌥⇧⌘↑ |
| Play this turn (focused transcript turn, D70) | Shift+Enter | ⇧↩ |
| Stop listening (D70) | Esc | Esc |
| Back to Library | Alt+← | ⌘[ |
| Close window / Quit | Ctrl+W / Ctrl+Q | ⌘W / ⌘Q |
| Move to Trash (Library row or open meeting) | Delete | ⌘⌫ |
| Delete permanently… (focused row in Trash / Recently Deleted, Phase 2 `D100`) | Delete | ⌘⌫ |
| Help (Phase 2 `D100`) | F1 | ⌘? |

- D70 listening shortcuts and `Mark a moment` (`Ctrl+Shift+M` / `⇧⌘M`, `D116`) are disabled while editing text. Escape belongs first to a dialog or popover, then search, then an overlay speaker pane; it stops listening only after those have had it.
- **Desktop `Space` / focus safety (`L-45`, `D121`):** Opening the `Transcribing` details popover must not auto-focus `Stop and keep progress`, and hiding the transcribing status row must not drop fallback focus onto `Transcribe` or `Resume`, so `Space` remains Play/Pause unless a button is explicitly tabbed to (`COMPONENTS.md` §13).
- `Ctrl+Shift+M` / `⇧⌘M` (`D116`, `D-1289`) marks the current recording or playback position (1 s dedupe rule); it avoids macOS system `⌘M` (Minimize) and has no conflict with any other shortcut in this table.
- Close and quit show confirmation 1 while recording.
- On both platforms, Settings › Recording shows the global shortcut with one "Change…" action. GNOME opens the portal's
  ConfigureShortcuts; Mac opens an in-app recorder.
- In-meeting find (`Find in this meeting`, `Ctrl+F` / `⌘F`) is restored on both desktop apps inside the open meeting pane (L-44), matching the phones; clicking a Library search result opens the meeting on the matching line.
- Removed on both platforms: New Window, New Recording…, Browser Meetings shortcut, Follow along, Jump to current,
  Inspector, speed shortcuts, 5 s and 15 s skips, Ctrl+E.
- The GNOME shortcuts dialog and the Mac menus list exactly this table. The GNOME dialog groups the rows under two titles (`L-66`, D-1046, `D103` §7; membership approved by Alex, `D107` §2): **General** (`shortcuts.group.general`: Record, Record anywhere, Mark a moment, Find, Import audio…, Export…, Preferences, Back to Library, Close window, Quit, Move to Trash, Delete permanently…, Help) and **Listening** (`shortcuts.group.listening`: Play/Pause, Back and Forward 10 s, Next / previous turn, Next / previous speaker, Play this turn, Stop listening). Same rows and keys as the table.

## 9. Export (boards 21/22)

- Title: `Export “{title}”`. Subtitle: "Export is the only way a meeting leaves this computer."
- "What to export":
  - **Zirmeto file** (default): "Audio with the transcript inside. Plays in any audio player.", with the size
    `about {n} MB`.
  - **Markdown**: "The transcript as a text file, with speakers and times."
- "Speaker names": "The file carries the names in this meeting, including {name}, who was recognised automatically.
  Voiceprints are never exported." With no recognised names: "The file carries the names in this meeting. Voiceprints are
  never exported." With two or more: "…including {names}, who were recognised automatically. …", with the names semibold
  and joined as "Dario and Ana" or "Dario, Ana and Lea" (no Oxford comma; only the names are semibold).
- "Save to **Documents**", with "Choose…" next to it. Buttons: Cancel, Export.
- Entry points: the header "Export…" button, the menu item "Export…" and the shortcut.
- Removed on both platforms in Phase 1:
  - Mac ShareLink, Plain Text, WebVTT, SRT
  - GNOME TXT, WebVTT, Ctrl+E
- Phase 2 (`L-11`, `D-998`, `D99`): one export set on all four apps. Plain text, Subtitles (SRT) and Subtitles (WebVTT)
  return under a "More formats" disclosure below Markdown, for transcribed meetings only; an imported meeting without a
  Zirmeto file offers "Original audio" instead. Rules and catalog ids: `PARITY.md`, Phase 2 parity contract §2.
- The Markdown output is byte-identical between the apps. The golden file is `ux-draft/export/budget-review.md`
  (coordinator, wave 2).
- **Marked moments (`D116`, `D-1289`):** Zirmeto file (`.opus`) export carries `x["codemyriad.io"].meeting.moments`
  verbatim (stripped only when exporting without private data, which removes all of `x`). Markdown (`.md`) and other
  text/subtitle exports keep marked moments **out** of the exported text.

### Marked moments on desktop (`D116`, `D-1289`; supersedes `D53.1` for marked moments)

- **During recording:** the recording pane offers `"Mark a moment"` (`moments.markDuringRecording`, `Ctrl+Shift+M` /
  `⇧⌘M`), appending a moment at the current recording timestamp (sorted ascending by `atMs`, 1 s dedupe rule).
- **While reading / listening:** `"Mark this moment"` (`moments.markThisMoment`) sits on the **right side** of the
  floating player bar (symmetric with the left-side speed chip, `L-56`, marking the **current playback position /
  playhead**), in the transcript turn context menu (marking **the turn's first word `startMs`**, independent of the
  playhead), and via `Ctrl+Shift+M` / `⇧⌘M` (marking the current playback position).
- **Collapsible card above the transcript:** when a meeting has one or more marked moments, a collapsible
  `"{count} marked moments"` (`moments.card.heading`) card appears above the transcript. Each row shows the moment's
  timestamp and a 1-line speaker/words preview (unnamed speakers resolve to `"Speaker N"`), clicks to seek to `atMs`,
  and offers a remove action (`moments.remove`, keying by `id`).
- **Library rows (`L-76`):** show the marked-moments count as plain grey text (bookmark icon + number, not a pill,
  omitted when 0; accessible label `moments.rowCount.a11y`).
- **Storage:** persisted in `meeting.json` `moments` and `.opus` `x["codemyriad.io"].meeting.moments` (`MAPPING.md`;
  writers always emit a non-empty UUID `id`, omit `label` when none was given, and never write to `passthrough`;
  readers accept legacy `passthrough.moments`, missing `id`, and legacy iOS placeholder labels); legacy
  `x["gocassini.com"].notes` (`D32`) stays untouched.

## 10. Allowed platform differences (and only these)

| Area | GNOME | macOS |
|---|---|---|
| Main window | AdwNavigationSplitView. Sidebar header: `☰` menu at start (L-23: `Import audio…`, `Preferences`, `Keyboard shortcuts`, `About`; Phase 2 `D100` order: `Import audio…`, `Export All as ZIP…` · `Trash` (`menu.trash`) · `Preferences`, `Keyboard shortcuts` (`menu.keyboardShortcuts`), `Help` (`menu.help`, F1), `About Zirmeto`), `Import audio…` icon button + `Record` (or live pill) at end (L-25). Sidebar top: always-visible search field (L-21). Right pane: selecting a meeting opens it in one step (no intermediate preview or "Read the transcript" button); top bar has no "Library" title, only flat meeting actions (`Export…`, `Move to Trash`, `…`) beside window close (L-22, L-23, L-44). | NavigationSplitView. Traffic lights; `Import Audio…` icon button + `Record` (or live pill) in the sidebar header (L-25); always-visible search field at the top of the sidebar (L-21, no toolbar search field). Menu bar `File › Import Audio…` (`⌘O`, was `Open…`, L-23). Phase 2 `D100`: `Zirmeto › Saved Voices…` (`savedVoices.menuItem`) below `Settings…`, opening Settings at Saved voices; `File › Move to Recently Deleted` (`⌘⌫`) after `Export…`, then a separator and `File › Recently Deleted` (`menu.trash`); `Help › Zirmeto Help` (`menu.help`, `⌘?`; the system Help search field stays). Right pane: opens in one step; detail toolbar has no "Library" title, grouping `Export` and `Move to Recently Deleted` in one capsule (L-22, L-44). Phase 2 `D108` (native macOS 26): floating sidebar inset from the window edge; Import (round glass) and Record (red pill) apart with a `ToolbarSpacer`, hiding with the sidebar; `.searchable(placement: .sidebar)` capsule ("Search every meeting") over a `.segmented` All / Starred picker; toolbar `.navigationTitle` / `.navigationSubtitle`, renamed in place; one `ToolbarItemGroup` star · Export… · bin plus a separate round magnifier; nothing redrawn by hand. |
| Toolbar Record button | red fill, white dot, white "Record" (10.2) | the same as GNOME (L-20, 10.2) |
| First-run Record button | big red pill (`record` / `on-record`, 10.2) under the hero, with `firstRun.shortcutLine` beside it and `Ctrl + R` as two key chips (`D105` §4; it was at the start of the waveform); first press opens `RecordFirst` (L-20, L-27) | the same, with `⌘R` as one key chip (`D105` §4) |
| First run layout | Single-pane Phase 2 `L-27` hero (`D-956`, `D-972`): header keeps primary menu (`☰`) and window close, with no header `Record` button and only a hidden accessible `"Library"` heading (`library.title`). Left-aligned hero block (`COMPONENTS.md` §§8–9): `64 px` bold platform-font `"Every word written down."` (`firstRun.hero.title`) over dimmed `"None of it uploaded."` (`firstRun.hero.subtitle`) with **no** cloud-backup qualifier, always one sentence per line; square `4 px` teal bar waveform fading at both ends with the big red `Record` pill at its start; how-to line (`firstRun.howTo`, `D103` §3; `firstRun.body` kept for older pins), shortcut line (`firstRun.shortcutLine`); and provisional `L-09` privacy line (`privacy.onDevice.computer`, `D-938`, async review in `D-1019`; `firstRun.footer` kept in catalog) followed by `firstRun.libraryLocation` on first run only (`L-30`). *(Phones pair `"None of it uploaded."` with `firstRun.hero.phoneBackupQualifier` `"(except for encrypted cloud backup)"` while OS cloud backup is enabled per `D-937` and [`PARITY.md`](../PARITY.md).)* | Single-pane Phase 2 `L-27` hero (`D-956`, `D-973`): window header keeps traffic lights (menus in the macOS menu bar), with no toolbar `Record` button and only a hidden accessible `"Library"` heading (`library.title`). Same left-aligned hero block: `64 px` bold platform-font `"Every word written down."` (`firstRun.hero.title`) over dimmed `"None of it uploaded."` (`firstRun.hero.subtitle`) with **no** cloud-backup qualifier, always one sentence per line; square `4 px` teal bar waveform fading at both ends with the big red `Record` pill at its start; how-to line (`firstRun.howTo`, `D103` §3; `firstRun.body` kept for older pins), shortcut line (`firstRun.shortcutLine`); and provisional `L-09` privacy line (`privacy.onDevice.mac` or `privacy.onDevice.computer`, `D-938`, async review in `D-1019`; `firstRun.footer` kept in catalog) followed by `firstRun.libraryLocation` on first run only (`L-30`). *(Phones pair `"None of it uploaded."` with `firstRun.hero.phoneBackupQualifier` `"(except for encrypted cloud backup)"` while OS cloud backup is enabled per `D-937` and [`PARITY.md`](../PARITY.md).)* |
| First run layout, Phase 2 (`D105` §§2, 4, 5; supersedes the row above where they differ) | In light and dark, the neutral-grey waveform starts at the left edge of the heading with no logo or gap (D126.1). Keep its width and 40 px height, with 3 px bars, four phrases, three pauses and a fade at the end. Never use red. Below it, show `"Every word written down."` over grey `"Right here, on this computer."` (`firstRun.hero.subtitle.computer`, 64 px), then Record with its shortcut, then the accent shield and `"Transcribed on this computer, kept in {folder}"` (`firstRun.privacy.computer`; folder link tooltip `firstRun.openFolder.tooltip`, grey pencil `firstRun.changeFolder` / `firstRun.changeFolder.tooltip` opening the Settings › Library Move… flow). No how-to line, no `firstRun.libraryLocation`, no `"None of it uploaded."`. "Add Zirmeto to your browser" still shows when the companion is available. | The same layout and strings; the folder opens in Finder. |
| Search field | always visible at top of sidebar (`field` / `field-line`, 10.14), placeholder "Search every meeting" (L-21) | always visible at top of sidebar (`field` / `field-line`, 10.14), placeholder "Search" or "Search every meeting", accessibility label "Search every meeting" (L-21) |
| Selected row | neutral lifted card (`surface` in light, slightly raised in dark) with firm `ink` border and soft shadow, `ink` text, no accent fill (L-19, 10.9) | the same neutral lifted card as GNOME (L-19, 10.9) |
| Meeting & Recording pane | Meeting opens in right pane: heading with rename, date + length, inline speakers (colour dot + name, soft underline when unnamed, L-43), `Find in this meeting` (`Ctrl+F`), floating player; scrolled moves title + date into compact header (L-44). Transcribing shows accent spinner + status line + thin bar + `Stop` + chevron popover (L-45). Recording pane shows heading + `Today, HH:MM`, compact 30px timer + 32px red `Stop` pill, single sources card + `Change what is recorded` (L-47). | Same one-step pane, inline speakers, `Find in this meeting` (`⌘F`), floating player, scrolled compact header (L-44), Transcribing status line + popover with battery at finish (L-45), and Recording pane with 30px red `Stop` pill (L-47). Phase 2 `D108` replaces the heading and the scrolled compact header on the Mac: the name and `Today, 09:00 · 52 min` stay in the toolbar; speakers are one line of names at the top of the transcript that scrolls away; Find in this meeting is a find bar under the toolbar (magnifier or ⌘F; `2 of 3`, previous, next, Done; current match in the accent colour); the transcript scrolls under the toolbar and a floating glass player with the system scroll edge effect; player times `0:01` / `35:54` (§6). |
| Name a speaker dialog | Centred floating dialog (`14px` corners) over the meeting pane with full-window scrim; single column (`Speaker n` heading + talk time, quote with left bar, focused `Name` field, neutral saved-voice duplicate notice `{name} is already a saved voice.` with inline small buttons, `Saved voices, closest first` heading, neutral `ink`-at-10% `Likely` tag with no row highlight, `Remember this voice` card with switch, footer `Merge into…` left + `Cancel` / `Save name` right; L-46). | Single-column floating dialog (`12px` corners) over the meeting pane with full-window scrim, small macOS switch, `Saved voices` heading above the group and `Closest first` footer below it, neutral `ink`-at-10% `Likely` tag with no row highlight, and `{name} is already a saved voice.` duplicate notice (L-46). |
| Dialogs | AdwDialog / AdwAlertDialog; centred title and body; equal-width buttons | sheet under the toolbar; leading title and body; trailing buttons at natural width |
| Settings | "Preferences": AdwPreferencesDialog with 4 pages (Recording, Transcription, Library, Browser companion), one map in three layers (`L-58`, `D103` §1): Recording grouped as Starting a recording, Browser meetings, Test recording; Transcription opens with `settings.transcription.privacyLine`, then the model choice and a Speakers group; Library adds Keeping a copy (Export All as ZIP…) and Deleted meetings. Saved voices pushed as a subpage (Wave 6 `D-977`: rename, delete/forget, sample count/status, transcript clip + guided test-phrase enrollment; local store only). | "Settings": Settings scene TabView with the same 4 tabs in the same order and the same groups, then **Updates as a fifth tab at the end** (`D103` §1; it was inside Recording); the menu-bar switch sits under auto-record and is dimmed while auto-record is off; Test recording is new on Mac. Saved voices pushed in a NavigationStack (Wave 6 `D-978`, `D-1000`: local Saved voices in `~/Library/Application Support/Zirmeto/voices`, zero iCloud sync per section 12). |
| Recording with the app hidden | GNotification updated each second: "Recording, 00:12:48" / "{title}. Your microphone and the meeting in your browser." with Stop (destructive) and Open Zirmeto. A status icon where the desktop shows them. | MenuBarExtra showing a dot and "12:48". Menu: "Recording, 00:12:48", title, two level rows, "Stop Recording ⌥⌘R", "Add a Note…", "Open Zirmeto", "Your Mac will not sleep while Zirmeto records." |
| RecordFirst captions | "Your desktop may ask you to allow this." / "Nothing to allow on this computer." (`recordFirst.mic.caption.plain`, `recordFirst.sound.caption.plain`, `D103` §4; older ids kept) | "macOS asks you to allow this." / "macOS asks once more, for Screen & System Audio Recording." (same ids, `mac` text) |
| RecordFirst layout (`D104` §1) | title, the law line plain under it, "Zirmeto will record", three rows with icons top-aligned (microphone, this computer's sound, "Not sure it hears both?" with Test), "Don’t show again" on its own line above Not now / Start recording | the same rows; "Don’t show again" at the start of the button row |
| Test recording dialog (`D104` §2) | plain header bar with the title; Recording pill under it while testing, then `test.note`; two rows (prompt over source, icon, live level then a Working / No sound heard pill); three equal buttons Play back, Test again, Done (Cancel while testing) | macOS 11+ sheet, the same content; buttons fit their labels, Play back at the start, Test again and Done at the end |
| others-permission line | absent | present |
| Shortcut glyphs | Ctrl+R, Ctrl+Alt+R | ⌘R, ⌥⌘R |
| Body / small text size | 15 / 13 px | 13 / 11.5 px |
| Fonts | system UI font | system UI font |
| Neutral controls, amber on tint | `accent`, `warn-ink` on `warn-tint` (`brand/tokens.json`, D125, L-17) | the same Zirmeto `accent` and `warn-ink` on `warn-tint` from `brand/tokens.json`; ignores macOS system accent colour (D125, L-17) |
| Sidebar background | Adwaita sidebar colour mapped to `sidebar-gnome` (L-42, 10.14) | native macOS sidebar material (`sidebar-mac` reference in `brand/tokens.json`, L-42, 10.14) |
| Radius: row / card / dialog / window | 10 / 12 / 14 / 14 | 7 / 10 / 12 / 10 |
| Deleted meetings (Phase 2, `D100`, 7.1) | "Trash": AdwDialog from `☰ › Trash`; header `Empty Trash…`; GNOME-only `trash.restoredToast` after Restore | "Recently Deleted": a single window from `File › Recently Deleted`; toolbar `Delete All…`; no toast |
| Help (Phase 2, `D100`) | `☰ › Help` (F1) opens an AdwDialog titled `Help`: four topics (`help.record.*`, `help.library.*`, `help.trash.title` with `help.trash.systemBody`, or `help.trash.body` if the app kept the in-app Trash (`D101`, §12), `help.voices.*`) and a `Keyboard shortcuts` button (`menu.keyboardShortcuts`) opening the shortcuts dialog | `Help › Zirmeto Help` (`⌘?`) opens a window titled `Zirmeto Help` with the same four topics (Mac text of the same ids); no shortcuts button, the menus show them |

- Colours come from `brand/tokens.json` (10.1), not from the system accent, destructive or warning colours (D125,
  L-16).
- The no-sleep tooltip on the Recording page pill is "Your computer will not sleep while Zirmeto records." on both
  platforms (as drawn). The Mac menu-bar line says "Your Mac…" (as drawn).

### Colours: the same on both apps (rows 10.1–10.15)

D125 updates the native palette to warm neutrals. Only progress bar fills use `progress` on a `line` track. The original colours date from 12 November (L-07, L-14, L-17, L-24, L-36 to L-42, C18). They live in one file,
`brand/tokens.json`. These rows say which role each part of the window reads; they name roles, never values, so a
value change is a pin bump and never a contract change. Role names are the file's names: CSS `--cx-<name>`, Swift
camelCase with the digits kept (`ink3`, `errorFill`). "White text" means `on-record`, the white the file pairs with
the Record, error and success fills.

Status: **decided** means build it as written. **Provisional, pending Alex** means build it with the role and value
the file has today; Alex may still change it, and the app changes only through a pin bump or the one helper the row
names. Since Alex's reply of 12 November no row is provisional. Each row is checked by the app's token test (values, both modes) and its light and dark screenshots (use).

| # | Rule | Status |
|---|---|---|
| 10.1 | **One source.** Every colour the app draws MUST come from `brand/tokens.json`, vendored at one pinned cassini-ux commit with its SHA-256 (README, "How apps vendor"). The app turns it into its own token file(s), one per language it draws with (for example CSS and Python on GNOME, one Swift file on the Mac); no other app file holds a colour value. The app reads roles whose `status` is `decided` or `placeholder`, never `proposed`; a `pending` role has no value to read. CI MUST fail when: the vendored copy does not match the pinned SHA-256; any `decided` or `placeholder` role in the app's token file differs from the vendored copy in light or dark (drift); or a colour literal appears outside the generated token file(s) (hex, `rgb()`/`rgba()`/`hsl()`, or a fixed platform colour such as `NSColor.systemRed`, `Color.red` or a libadwaita palette colour like `@red_3`). Vendored brand images (the Saturn mark) and system chrome the app does not draw (window controls, traffic lights) are outside this row. In cassini-ux, `python3 -I brand/validate.py` MUST pass on every commit an app pins. | decided |
| 10.2 | **Record button.** The Record button (toolbar and first run) MUST be filled with `record`, with its dot and "Record" in white (`on-record`), in light and dark, on both apps (L-07, L-20). The Mac grey fill with a red dot goes. | decided |
| 10.3 | **Record red as text.** The live dot and red text that belong to a recording (the live pill, the `Recording 12:48` badge) MUST be `record-ink`, which is the Record red in light and a lighter red in dark. `record` is a fill only and MUST NOT be used as text in dark. A red wash behind them MUST be `record-tint` (L-17: accepted as drawn). | decided |
| 10.4 | **Error red as text.** Error text and error icons drawn in red MUST be `error` (light: the Record red; dark: the same lighter red as `record-ink`). A destructive button drawn as red text with no fill (for example an AdwAlertDialog destructive response) also uses `error`. White text MUST NOT sit on `error`. Section 5 lines stay amber (`warn-ink` on `warn-tint`); this row does not change them. GNOME maps `--error-color` and `--destructive-color` to `--cx-error`. | decided |
| 10.5 | **Error wash.** A red wash behind error content MUST be `error-tint`, which carries the Record wash's value, so each mode has one red family (L-40). Error text on it is `error`. | decided |
| 10.6 | **Destructive fill.** A destructive button drawn with a fill MUST be filled with `error-fill` with white text (`on-record`) in light and dark (L-37). It MUST NOT use `error`, `record` or the system red as its fill. GNOME maps `--destructive-bg-color` to `--cx-error-fill` and `--destructive-fg-color` to white; the Mac does not use `systemRed`. | decided |
| 10.7 | **Success fill.** A filled success button MUST be filled with `success-fill` with white text (`on-record`) in light and dark (L-38). White text MUST NOT sit on `success`, which is a text colour; success text uses `success`, and a success wash uses `success-tint`. GNOME maps `--success-bg-color` to `--cx-success-fill` and `--success-fg-color` to white. | decided |
| 10.8 | **Placeholder grey.** Placeholder text in a text field (for example "Search every meeting") MUST be `ink-3` at full opacity, with no extra alpha on top, on every ground including the sidebar (`sidebar`) and text fields (`field`) (L-36, L-42). GNOME styles `text > placeholder` with `--cx-ink-3` and `opacity: 1`. | decided |
| 10.9 | **Resting card.** Meeting cards at rest MUST use the derived `card-rest` (L-19, C18), halfway between `surface` and `ground` in light and equal to `surface` in dark. GNOME dark is the exception (D-1561). Its resting meeting cards MUST use `raised` and selected cards keep `line`. The transcript page, top bar, header, Find row and empty state MUST use `ground`. In dark, GNOME dialogs MUST use `sidebar-gnome`, with `raised` for the rows, groups and fields inside and no child darker than its dialog (D-1572). In dark, the first-run page MUST use `ground` on both apps (D-1565, D-1575). | decided |
| 10.10 | **Speaker colours.** A named speaker's name (turn label, chip, avatar initial) MUST be drawn in one of `speaker-1` to `speaker-6`, in order of first speaking: blue, magenta, cyan, orange, violet, slate. The seventh starts again at `speaker-1`. Red, green and yellow stay with the app (Record and errors, success, warning), so no speaker reads as status. A speaker not named yet MUST be `speaker-0` (stone), whatever its place in the order. The words a speaker said MUST be `ink`: names in colour, words in ink. No speaker reads `accent`, `record`, `error` or a platform colour. The old desktop speaker palettes go (L-14; no migration, D51). | decided |
| 10.11 | **Which slot.** The colour number is fixed when a speaker first speaks: the writer stores it as `colourIndex` (from 0, in order of first speaking) and it never shifts. A speaker shows stone until named; naming reveals the slot it first spoke in, never the next free one (L-41). The app MUST pick the slot in one helper: `speaker-((colourIndex mod 6) + 1)`, and `speaker-0` for `provenance: "unnamed"` whatever its index. Avatars and chips use the same n (10.12). | decided |
| 10.12 | **Avatars and chips.** A speaker's avatar and name chip MUST be the `avatar-n` wash with the initial or name in `speaker-n`, with the same n as 10.10 and 10.11; a speaker not named yet uses `avatar-0` with `speaker-0`. Saved-voice avatars use the same pairs, replacing the four old desktop tints. A saved voice takes its colour once, when it is saved: the k-th voice saved (from 0) gets n = (k mod 6) + 1, and keeps it however the list is sorted (L-41); the colour does not follow list position. The washes are final (L-14, L-17). | decided |
| 10.13 | **Derived roles.** The derived roles (`sunken`, `ink-2`, `ink-3`, the tints, the speaker and avatar colours) were accepted as drawn (L-17); the file carries no `check` marks, and they are read like any other role. A later value change is a pin bump only. | decided |
| 10.14 | **Sidebar.** GNOME MUST fill the sidebar with `sidebar-gnome` (mapped to `--sidebar-bg-color`); the Mac MUST keep the native sidebar material, which the base is tuned to (`sidebar-mac` is its reference value for mocks and tests, not a fill). Text fields on a sidebar MUST be `field` with a `field-line` border on both apps (L-42). | decided |
| 10.15 | **Neutral pills and secondary buttons.** Neutral badges (Transcribing, Saving, speaker counts) and secondary buttons MUST fill with `ink` at 10% over whatever is behind them, not `neutral-tint`, which vanishes on dark cards and dialogs (L-46, L-54). Marked-moments counts on Library rows are plain grey text, not pills (`L-76`, `D116`). | decided |

## 11. Not drawn yet: do not invent, ask

The coordinator drafts copy for the items below in `ux-draft/strings.json`, and Silvio approves it. Until a string
exists, leave the surface out of the UI, or keep the existing behaviour unchanged.

Not drawn (or deferred to Phase 2):
- Settings tabs Recording, Library and Browser companion (Phase 2).
- **Local summaries (`L-44`, `D123`).** Use the [shared storage and strings](../PARITY.md#local-summaries-and-titles). Keep the Phase 1 layout without tabs until layouts are defined for the summary, progress, no-fit states and Settings tier controls. See §12 for download and title requirements.
- ~~Phase 2 desktop menu additions~~ **defined in `D100`** (`L-23`, `D-1000`, built as capacity allows per `D98` §4):
  in-app Trash / Recently Deleted (section 7.1, confirmations 4 and 5), Help (section 10, offline, below), Mac
  `Saved Voices…` (`savedVoices.menuItem`). Catalog ids are `draft` (milestone `Phase 2 menu (D-1000)`); look and copy
  are reviewed asynchronously in `D-1019`. Still not drawn: an online user guide. Help stays an in-app, offline view
  that opens no URL until a published guide address is decided; the existing About dialog keeps `about.modelNotices`.
- Notes in the Meeting view.
- Capture-path variants of "Listening inside your browser".
- Two-speaker labels when "Tell speakers apart" is off.
- Companion-setup states other than the drawn one.
- Empty search results.
- Extension popup copy.
- Info.plist and portal permission reasons.

## 12. Models and the network (DECISIONS-UX D4, D98)

- Models are downloaded only from https://dist.gocassini.com, using its manifest, by `(id, source_sha256)`.
  Verification and install rules are in D4 and are identical on both apps.
- Downloads happen only when the person asks. Each file is checked against both sha256 values before it is used.
- The only other network use is checking for updates, which sends no meeting data.
- Help (`D100`, `menu.help`) is an in-app view built from catalog strings; it opens no URL and uses no network. **Amended by `D103` §6 (`L-65`):** the Help link in About (`about.help`) opens `https://zirmeto.talk/help` in the person's browser. It is user-initiated; the app itself makes no request. **Amended by `D110`:** "Report a problem" in About (`about.reportProblem`, Mac) opens `https://zirmeto.talk/report` the same way and attaches nothing; GNOME's built-in "Report an Issue" keeps its GitHub issues address for now.
  The Trash topic body follows the Trash the app has (`D101`): an app keeping the system Trash shows
  `help.trash.systemBody` (GNOME Files › Restore, Mac Finder › Put Back, Undo right away, no retention period); only an
  app that already shipped the in-app Trash / Recently Deleted view (7.1) shows `help.trash.body`.
- **No cloud backup or iCloud sync on desktop (`L-28`, `D-957`, `D-978`, `D-1012`, `D98`):** Neither GNOME nor macOS uploads meetings, transcripts, or saved voiceprints to iCloud or any cloud backup service. macOS builds **local** Saved voices (`D-978`) in `~/Library/Application Support/Zirmeto/voices` without iCloud network use, so the desktop first-run hero needed no qualifier (§10); since `D105` §2 all four apps say `"Right here, on this computer / phone / iPhone."` instead of `"None of it uploaded."`. Encrypted OS cloud backup (`L-28`, `"Include saved voices in backups"` ON by default, dismissible backup card: Android `"Keep them on this phone only"` turns off both cloud backup and automatic device-to-device transfer; iOS `"Leave them out of iCloud Backup"` only marks data as excluded from iCloud Backup, with no "phone only" claim) and the `"(except for encrypted cloud backup)"` hero qualifier (`D-937`; removed from first run by `D105` §2) apply to the phone apps (`iOS` and `Android`) only — see [`PARITY.md`](../PARITY.md).
- Whistle is bundled in both apps with identical pinned weights and engine (D5). Every process that loads the
  engine sets `NEEDLE_TELEMETRY=0` and `DO_NOT_TRACK=1` (and `ORT_DISABLE_TELEMETRY=1` for ONNX Runtime). The same
  audio must produce identical words in both apps.
- **Local models (`D122`).** Use the selection rules and harness in [`LOCAL-LLM-TIERS.md`](LOCAL-LLM-TIERS.md). Choose the highest [catalog tier](local-llm-tiers.json) that fits available memory and disk. If none fits, stay transcript-only with no cloud or BYOK fallback. When local summaries are built (§11), keep generation off until [`MODELS.md`](MODELS.md) pins the selected weights published on `dist.gocassini.com`. Catalog entries alone never authorize downloads.
- **Desktop titles (`D38.4`, `D123`).** Follow the [progressive title rules](LOCAL-LLM-TIERS.md#portable-summaries-and-titles-d123). Never replace a user title or original name. Clearing a user title restores `automaticTitle` (session capture name or received original title), then the received file name stem, then `library.untitled` in order of availability. Keep the [Library v2 projection](library-v2/MAPPING.md#manifest-members-and-tags-projection-not-stored-state), including the localized fallback at first publish.
- Size copy is computed from the manifest; it is never typed by hand.

