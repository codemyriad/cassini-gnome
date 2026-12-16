# Zirmeto

Zirmeto is a GNOME desktop app for Linux that records your meetings, writes them down, and lets you read and search them on this computer.

![The Library with sample meetings](docs/screenshots/library.png)

*The Library with sample meetings.*

## What you can do

- Record a meeting from your microphone and this computer's sound (the others) straight into your Library with one press of **Record**, and change whether you record **Me**, **The others**, or **Both** at any point during the meeting.
- Write meetings down automatically on this computer, offline, using the included **Whistle** speech model or the optional **Parakeet Ultra** model (25 European languages), and optionally **Tell speakers apart** as **Speaker 1**, **Speaker 2**, and so on.
- Read a meeting while you listen, with each word highlighted as it plays and any word clickable to play from that moment.
- Name speakers in a meeting, remember their voice on this computer so future meetings name them automatically, listen to a short voice sample before naming, merge speakers who are the same person, and undo a merge if needed.
- Search every meeting for a phrase and filter results by speaker, date, or meetings you recorded yourself.
- Open Zirmeto `.opus` files from elsewhere on your computer to keep a copy in your Library as an **Imported** meeting.
- Export any meeting to share or back up, as a portable Zirmeto `.opus` audio file, as Markdown, or (under More formats) as plain text or SRT/WebVTT subtitles.
- Record calls in Chrome, Chromium, Edge, or Brave so each person in the call is kept apart in the transcript.

## Get started

### Install

Packages are on the [Releases page](https://github.com/codemyriad/cassini-gnome/releases). The [latest stable release](https://github.com/codemyriad/cassini-gnome/releases/latest) has `.deb` packages for Ubuntu 26.04 and Debian testing, Fedora and openSUSE Tumbleweed `.rpm` packages and an Arch package. There is no Flatpak release for now. You can also download test packages built from `main` on each successful [CI run](https://github.com/codemyriad/cassini-gnome/actions/workflows/ci.yml?query=branch%3Amain) (a GitHub account is needed to download them), or build from source ([CONTRIBUTING.md](CONTRIBUTING.md)).

Native packages need GTK 4.14 and libadwaita 1.5 or newer. CI builds and tests `.deb` packages for Ubuntu 26.04, Ubuntu 24.04 LTS and Debian testing, Fedora 44 and openSUSE Tumbleweed `.rpm` packages and an Arch package (see [Supported Linux distributions](#supported-linux-distributions)). The Fedora package is built for Fedora 44 (Python 3.14) until ONNX Runtime publishes Python 3.15 packages, so Fedora 45 has no package yet. The test packages built from `main` are for 64-bit Intel and AMD (`x86_64`) computers: `.deb` packages for Ubuntu 26.04, Ubuntu 24.04 LTS and Debian testing, Fedora and openSUSE RPMs, an Arch package, and the Flatpak.

- **Flatpak test bundle from `main`** (not a release; uses the GNOME 50 runtime from Flathub):

  ```sh
  flatpak install --user zirmeto.flatpak
  ```

- **Debian and Ubuntu**:

  ```sh
  sudo apt install ./zirmeto_*.deb
  ```

- **Fedora**:

  ```sh
  sudo dnf install ./zirmeto-*.rpm
  ```

- **openSUSE Tumbleweed**:

  ```sh
  sudo zypper install ./zirmeto-*.rpm
  ```

- **Arch Linux**:

  ```sh
  sudo pacman -U zirmeto-*.pkg.tar.zst
  ```

### Upgrading

Quit the old app and finish any recording before installing. The native packages replace `cassini-talk`. Start `zirmeto` and check **Preferences → Library** before recording. Reapprove microphone and shortcut permissions for the new app ID. The browser extension keeps its key. Open browser setup again if your browser needs to reconnect.

Native upgrades reuse automatic recording, voice preferences, speech model choices and verified downloads. If the Library is on a disconnected drive, reconnect it before recording.

Flatpak treats the new ID as a separate installation. Back up any private Library and saved voices first. Keep the old app data, verify the recordings in Zirmeto, then uninstall the old ID without `--delete-data`. For a private Library, copy the complete folder including hidden entries into an empty new default before first launch. Never merge two Libraries.

### Supported Linux distributions

| Distribution | Package | Tested in CI |
| --- | --- | --- |
| Ubuntu 26.04 | `.deb` (`~ubuntu26.04`) | build, full test suite, installed-app journeys |
| Ubuntu 24.04 LTS | `.deb` (`~ubuntu24.04`) | build, full test suite, lintian, offline smoke test |
| Debian testing | `.deb` (`~debian-testing`) | build, full test suite |
| Fedora 44 | `.rpm` | build, full test suite |
| openSUSE Tumbleweed | `.rpm` | build, full test suite |
| Arch Linux | `.pkg.tar.zst` | build, full test suite |
| Debian 13, Fedora 43, others with the versions below | none: build from source or use the Flatpak test bundle | not tested |
| openSUSE Leap, RHEL 9 and older | none (GTK or libadwaita too old): the Flatpak test bundle | no |

Version floors, checked at startup (`src/zirmeto/runtime.py`) and in the package dependencies:

- Python 3.11 (the `.deb` and `.rpm` depend on the exact Python version they were built for, because the bundled ONNX Runtime is a CPython extension)
- GTK 4.14 and libadwaita 1.5 (GTK before 4.16 cannot read the app's stylesheet, so Zirmeto translates it at startup; with libadwaita before 1.7 and 1.8 the speaker list and the Keyboard shortcuts dialog use older widgets)
- GStreamer 1.20 with the Ogg and Opus plugins; a PulseAudio-compatible sound server (such as PipeWire) to record
- glibc 2.28 (the ONNX Runtime wheels are `manylinux_2_28`), `x86_64` only
- Meson 1.3 to build from source

### Your first meeting

![The Library before your first meeting](docs/screenshots/first-run.png)

*The Library before your first meeting, with the folder where your meetings will be kept.*

Press **Record** in the Library (or press `Ctrl+R` anywhere in Zirmeto). Zirmeto starts recording your microphone and this computer's sound (the others) together, straight into the Library, without asking where to save a file. If you have set up the browser companion and a browser meeting is open, **Record** records that browser meeting instead.

![The Before you record dialog](docs/screenshots/record-first.png)

*The Before you record dialog shown the first time you press Record.*

The first time you record, a **Before you record** dialog reminds you to tell the people you record and explains what will be recorded. If you are not sure Zirmeto hears both your microphone and this computer's sound, press **Test** to record 8 seconds and play them back; the test is then deleted. Choose **Don’t show again** to hide the dialog next time (you can turn it back on any time in **Preferences** > **Recording**). Your desktop may also ask you to allow Zirmeto to use your microphone.

![The Recording page during a sample meeting](docs/screenshots/recording.png)

*The Recording page during a sample browser meeting, with a silent-microphone warning.*

While recording, the Recording page shows a large timer, live sound levels for your microphone and the others, an editable **Title**, and a **Notes** box. Each line you type in **Notes** is pinned to the moment you start typing it. If your microphone is silent for 20 seconds, Zirmeto shows a warning with a **Check** button that opens your sound settings. If a microphone or computer sound briefly stops delivering audio for a second or more, Zirmeto keeps the meeting's timing by recording that moment as silence, so the transcript stays in step.

![The What is recorded dialog during a recording](docs/screenshots/what-is-recorded.png)

*Choosing what is recorded during a meeting.*

Press **Change what is recorded** on the Recording page to choose **Me** (your microphone only), **The others** (the people you meet with), or **Both** at any point during the meeting. Changes apply from that moment on, and everything already recorded is kept. The dialog also shows how the others are heard: **Listening inside your browser** when recording a browser call, or **This computer's sound** when recording what your computer plays (which follows your speaker volume and mute). If a browser meeting can no longer be reached—for example, if the tab is reloaded or closed, or the browser quits—Zirmeto continues recording the others from this computer's sound until you stop, and shows a **Why?** button explaining what happened.

Recording keeps going if you return to the Library. If you close the window, Zirmeto asks whether to **Stop and keep it** or **Keep recording** in the background. While Zirmeto is hidden, a desktop notification shows the active recording with **Stop** and **Open Zirmeto** buttons. You can also press `Ctrl+Alt+R` to start or stop recording from anywhere on the desktop (GNOME asks you to allow this shortcut the first time, and you can change the shortcut in **Preferences** > **Recording**). Your computer will not go to sleep while Zirmeto is recording. If disk space runs low, Zirmeto warns you; if it gets too low, Zirmeto stops recording and keeps everything recorded so far.

When the meeting ends, press **Stop** on the Recording page, in the red pill in the Library header, or in the desktop notification (or hang up the call in your browser). The Library shows the meeting saving, and then begins writing it down.

### Read and search your meetings

![A sample meeting being written down while its audio plays](docs/screenshots/meeting.png)

*A sample meeting being written down, with its audio ready to play.*

Zirmeto writes each meeting down automatically on this computer, offline. It starts while you are still recording and finishes after you stop, and the Library shows progress and an estimate of the time left. If you close Zirmeto, it continues next time you open the app; if writing down fails, press **Try again**. Older recordings and imported meetings without a transcript have a **Transcribe** button. Writing down is available on `x86_64` (64-bit Intel and AMD) computers in both the native packages and the Flatpak; on other computers, the **Transcribe** button is hidden.

![Preferences open to the Transcription tab](docs/screenshots/settings.png)

*Preferences (`Ctrl+,`) on the Transcription tab, over sample meetings in the Library.*

Open **Preferences** from the main menu or with `Ctrl+,` to see the **Recording**, **Transcription**, **Library**, and **Browser companion** tabs. In **Transcription**:

- **Writing down what was said**: **Whistle** (16 MB) is the included starter, so you can transcribe right away without a download. It supports English, German, French, Spanish, Italian, Dutch, and Polish. **Parakeet Ultra** is recommended for more accurate transcripts (444 MB download, 25 European languages). Once downloaded and verified, it is used automatically for new meetings unless you choose Whistle. On supported computers with at least 8 GB RAM and enough disk space, Zirmeto suggests the download in Preferences and after your first successful Whistle transcription; **Not now** dismisses the suggestion. Meetings already written down keep their transcript. Whistle stays available as a fallback, and removing Parakeet Ultra leaves existing transcripts and speaker names unchanged.
- **Speakers**: Without extra speaker models, a meeting recorded from your microphone and computer sound attributes words to **Me** and **The others** (while browser recordings already keep each participant apart as **Speaker 1**, **Speaker 2**, and so on). Download **Tell speakers apart** (Nemotron, 62 MB download) to separate voices that share a microphone or computer sound source: once **On**, it labels each voice as **Speaker 1**, **Speaker 2**, and so on in meetings written down from then on, leaving existing transcripts as they are. Below it, **Recognise saved voices** (26 MB download) can be downloaded once **Tell speakers apart** is **On**: when **On**, Zirmeto names people you saved in meetings written down from then on. **Remember people I name** sets whether **Remember this voice** starts on when you name a speaker. Below it, a **Saved voices** row shows how many people are saved and opens the **Saved voices** page.

In the Library, meetings are grouped by day with their time, length, speakers, and status. Press **All** or **Starred** to choose which meetings are listed. Select a meeting to read its full transcript, and use **Find in this meeting** to jump to a word. As the meeting plays, words are highlighted and the transcript scrolls along. Click any word to play from that moment, use the player bar to skip 10 seconds back or forward, or press `Space` to play and pause.

![Naming and merging a speaker in a sample meeting](docs/screenshots/speakers.png)

*Naming a speaker in a sample meeting.*

To name someone in a meeting, click their name under the meeting title (or choose **Name the speakers** in the meeting menu). Press the play button in the dialog to listen to a short sample of their voice from the meeting, type their **Name**, and press **Save**. When you name a speaker, keep **Remember this voice** on (it needs a few seconds of that person speaking on their own) so future meetings name them automatically when Zirmeto is confident. When it is less sure, the dialog lists **Saved voices, closest first** with the closest marked **Likely**, so you can pick the name. If you type a name that is already saved, Zirmeto asks whether it is the same person (**Same person** or **Someone else**). You can also rename **Me** and **The others**, or clear a name to return to **Speaker 1**, **Speaker 2**, and so on. A name recognised automatically can be changed or cleared like any other, and a name you clear stays cleared: Zirmeto does not put it back. If one person was split into two speakers, choose **Merge into…** and pick the other speaker to combine their turns; to undo the last merge, open the meeting menu (the three-dots button in the meeting header) and choose **Undo merge**. Merging and undoing a merge keep saved voices up to date. Speaker names and merges apply everywhere in Zirmeto, including the Library, **Search every meeting**, and exported files. If someone was only heard in the background (a television, people talking nearby), turn on **Background voice** for them: their words fold away in the transcript and they are left out of the meeting's speaker names, while the recording itself is kept as it is.

![The Saved voices page with sample voices](docs/screenshots/saved-voices.png)

*The Saved voices page with sample voices.*

**Recognise people automatically.** On the **Saved voices** page (opened from **Preferences** > **Transcription**), Zirmeto lists each person you saved with how many meetings they were recognised or named in and how much confirmed speech Zirmeto has heard. Press the play button next to a person to play a short sample (up to 10 seconds) from their most recent meeting still in the Library. Press **Forget** to remove one person, or **Forget everyone…** to remove all of them after a confirmation. Forgetting never changes names already in your meetings.

![Searching across sample meetings](docs/screenshots/search.png)

*Search every meeting with sample meetings.*

To find something across all of your meetings, click the **Search every meeting** field at the top of the Library or press `Ctrl+F`. Type a phrase to find every matching moment. You can narrow results by **Speaker** (when a meeting has named speakers), by date (**Today**, **Past 7 days**, or **Past 30 days**), with **Starred**, and with **Recorded by me**. Each result shows the words around the match: press **Play from** (followed by the time) to listen right there, or **Open the meeting here** to jump to that point in the full transcript. Filters reset when you close Search. The search index is private, kept in Zirmeto's cache folder, and never written into your Library.

For local semantic passage search, run `zirmeto --install-search-model`
to download the pinned desktop EmbeddingGemma 2 model (289 MB). Native
installations need the Python SentencePiece binding. Search uses
the installed tokenizer and CPU runtime offline. Lexical search is available
while the model downloads and while the local passage cache is being built.

### Manage your meetings

Right-click a meeting in the Library, or open the meeting menu, to **Star** it, **Rename…** it (or press `F2`), choose **Set date and time…** when Zirmeto does not know or has the wrong date for a recording (you can also click the date under the meeting title), or **Move to Trash**. Moving a meeting to the Trash can be undone right away. **Trash** in the main menu lists deleted meetings so you can **Restore** them; meetings in the Trash are deleted permanently after 30 days.

### Open meetings you receive

![A sample imported meeting in the Library](docs/screenshots/received.png)

*A sample meeting in the Library marked as **Imported**.*

When someone sends you a Zirmeto `.opus` meeting file, you can open it by choosing **Import audio…** in the main menu (`Ctrl+O`), opening the file with Zirmeto from your file manager, or dragging and dropping it onto the Library window. You can also import MP3, M4A, WAV, and FLAC audio, several files at once, or a ZIP archive.

Zirmeto copies the file into your Library and marks it as **Imported**. Your original file is left untouched, and the copy in your Library stays even if you move or delete the original. Opening the same file a second time opens the existing copy instead of creating a duplicate.

### Export a meeting

![The Export dialog on a sample meeting](docs/screenshots/export.png)

*The Export dialog over a sample meeting.*

To share a meeting or back it up elsewhere, press **Export** in the meeting header or choose **Export…** in the meeting menu (or press `Ctrl+Shift+E`). To export every meeting at once, choose **Export All as ZIP…** in the main menu. You can choose:

- **Zirmeto file**: a `.opus` audio file with the transcript, speakers, and notes inside, which plays in any audio player.
- **Markdown**: the transcript as a plain text `.md` file with speakers, times, and your notes.
- **More formats**: **Plain text** (`.txt`), **Subtitles (SRT)** (`.srt`) and **Subtitles (WebVTT)** (`.vtt`), with speaker names and times.

The text formats need a finished transcript. Until a meeting is written down, only its audio can be exported: a Zirmeto file, or, for an imported audio file that is not a Zirmeto file yet, the **Original audio** exactly as it was imported.

Zirmeto saves exported files to your **Documents** folder unless you choose another folder, and never overwrites an existing file. **Export** is the only way a meeting leaves this computer. Voiceprints are never exported.

### Record meetings in your browser

![Setting up the browser companion inside Zirmeto](docs/screenshots/companion-setup.png)

*The two-step browser companion setup dialog, with both steps done.*

In **Chrome**, **Chromium**, **Edge**, and **Brave**, Zirmeto can record calls directly from your browser so each person in the call is heard on their own and kept apart as **Speaker 1**, **Speaker 2**, and so on. Browser recording works in both the native packages and the Flatpak.

You set up the browser companion from inside Zirmeto—open **Preferences** (`Ctrl+,`) > **Browser companion** and press **Set up**, press **Set up** on the suggestion card in a meeting, or press **Add Zirmeto to your browser** on the empty Library screen before your first recording. Setup is per user, for your own browser profiles, and never system-wide:

1. **Add Zirmeto to your browser**: press **Add to Chrome** (or your browser) to open the Zirmeto Recorder page in the Chrome Web Store. *(The Chrome Web Store listing is not public yet; the extension will be available there with the next release. For local builds and developer testing before then, see the [browser companion guide](browser-extension/README.md).)*
2. **Let the browser talk to Zirmeto**: press **Connect**. One click connects every supported browser installed on this computer (**Chrome**, **Chromium**, **Edge**, and **Brave**). When Zirmeto and the browser are connected, press **Done**.

Once connected, pressing **Record** in Zirmeto records every browser meeting that is currently open, saving each call as its own meeting in your Library. You can stop a call from its Recording page, or hang up the call in your browser to stop and save it automatically; pressing **Stop** in the Library header pill, in the desktop notification, or with `Ctrl+Alt+R` stops all active recordings.

In **Preferences** (`Ctrl+,`) > **Recording**, you can also turn on **Record every browser meeting automatically** (off by default). Zirmeto then starts recording whenever you join a browser call, even if the Zirmeto window is closed, and shows a desktop notification with a **Stop** button.

For local builds, whole-tab audio capture, and troubleshooting, see the [browser companion guide](browser-extension/README.md).

## Your meetings stay on this computer

New installations use `~/Music/Zirmeto`. A saved location takes priority, even when offline. Before using the new default, Zirmeto checks `~/Music/Cassini` and then the same legacy folder under your localized Music directory, such as `~/Musica/Cassini`. Preferences shows other existing folders without moving any recordings. In **Preferences** (`Ctrl+,`) > **Library**, press **Show in Files** to open the folder in your file manager, or **Move…** (in the native packages) to move your Library to another folder.

Everything happens on this computer: recording, writing meetings down offline, telling speakers apart, recognising saved voices, and searching across your Library. Zirmeto only uses the network when you ask it to download an optional speech or speaker model in **Preferences** > **Transcription**. There is no account, no cloud service, and nothing is uploaded. **Export** is the only way a meeting leaves this computer, and only when you choose. Voiceprints stay on this computer, in Zirmeto's own private data folder, not in the Library. They are never uploaded and never written into exported files; only the names you choose are.

Exported and imported [portable meetings](https://format.gocassini.com/) are ordinary `.opus` audio files that carry their transcript, speakers, and notes inside the file itself, and play in any audio player.

## Help and feedback

If you run into a problem or want to suggest an improvement, open an issue on [GitHub Issues](https://github.com/codemyriad/cassini-gnome/issues). Please include your Linux distribution and how you installed Zirmeto.

## For developers

To build Zirmeto from source, run the tests, or build packages, see [CONTRIBUTING.md](CONTRIBUTING.md). Technical documentation and specifications are in [`docs/`](docs/).

## License

Zirmeto for GNOME is free software, licensed under the [GNU General Public License, version 3 or later](COPYING). The conformance vectors in `tests/conformance` are CC0-1.0.
