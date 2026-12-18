# Model download core (D4/D15)

Whistle remains bundled. This core does not enable another recognizer, speaker model or Settings row. `ModelStore.download(id, source_sha256)` is an explicit operation: importing the module, opening About, checking installed files and removing a revision make no network requests. A valid installed receipt is reused without even fetching the manifest.

The source is `https://dist.gocassini.com/manifest.json`, schema version 2. Both model ID and source digest are required; there is no implicit latest revision. Each declared artifact uses the immutable `models/files/<compressed-sha256>/<filename>.zst` URL on the same origin. Redirects to another origin, HTTP content encoding, malformed paths and duplicate pins are refused. Production origins cannot be overridden; tests opt into an HTTP loopback fixture.

Partial compressed files and strong ETags live under `$XDG_DATA_HOME/zirmeto/models/.downloads/<id>/<source_sha256>/`. Resume uses actual file length, Range and If-Range. A 200 replaces the prefix, 416 restarts, and a 206 must have exactly the expected offset, length, total and validator. Missing/weak validators cannot authorize append. A truncated transfer preserves its bytes for a later explicit retry. Completed staged output also survives a failed later file or NOTICE transfer.

Compressed size and digest are checked before decoding. libzstd decodes in 128 KiB blocks, with a maximum 128 MiB frame window, supporting concatenated and skippable seek-table frames. Decoded size and digest must match before publication. The whole checked revision, receipt and distribution notice appear together through a Linux rename with NOREPLACE. Existing revisions are never overwritten. File and directory syncs preserve publication metadata; a per-pin filesystem lock serializes install/remove. No decoded model is written into `/tmp` or a meeting folder.

`plan()` reports download, installed and conservative staging bytes, including bounded notice metadata. Existing checked output and resumable compressed bytes reduce the remaining staging need; a metadata-only retry does not reserve the whole model twice. Before requesting model artifacts, download refuses a plan that would leave less than the recording reserve: the larger of 1 GiB and 2 percent of the destination filesystem. Runtime inference readiness remains a separate concern for the future model feature.

The distribution's NOTICE.txt is fetched as part of the explicit download, included as `.zirmeto-NOTICE.txt` in the revision (preserving any original model `NOTICE.txt`), and copied to the model store root. About offers “Licences of downloaded models” through the native file launcher only while at least one downloaded model remains (D15.1). Removing weights keeps the small legal notice and hides that link when the last model is gone. No meeting audio, transcript or voiceprint is uploaded.

Tests use a generated, two-frame seekable Zstandard object and a local HTTP server. They cover interrupted transfers, exact resume headers, 416, changed ETags, invalid ranges/weak validators, both bad hashes, disk refusal/write failure, notices, cancellation, concurrent installers, corruption, path/symlink guards, unchanged installed reuse, removal and bounded decoding. CI never uses dist.

Development reference for manifest shape and HTTP rules: the Go recorder's embedded schema-v2 catalog (`internal/modelstore/catalogue.json`, source commit `2cc2020118771a0e2ec8dbefcfee1d845853fe78`) and its optional-model-storage documentation. This is a schema reference, not a new speech-model pin; D16 still owns future row/revision selection. A metadata-only live check using the original app User-Agent returned HTTP 200: the schema-v2 manifest parsed 12 revisions and 35 artifacts (manifest SHA256 `4b5a255b15ad7bc12d2597542426c0f18b839a7d9e8581bbceb94a03104a0bd3`, NOTICE SHA256 `8a153125fcc23e60ee52ec06a1af64436d568eaef0c8eeffc83c0f365f4621b8`). No live artifact transfer or resume behavior is claimed; those tests use the local fixture server.

Packaging handoff: the core uses the system `libzstd.so.1` stable streaming API (no Python zstandard package or executable). Ensure the platform provides libzstd at runtime. No packaging manifest was edited.

Storage checks include the canonical root and its ancestors, as well as staged
subdirectories, before reading reused weights, calculating resume, or changing
notices. Completed revisions reject unchecked regular files, symlinks and special
files. Supplying a manifest also checks receipt records against that manifest's
pinned raw sizes and hashes, including the installed-reuse path. On an HTTP 200
restart after If-Range, the old validator is removed before truncating and syncing
the old partial; only then is the new validator published. A failed truncation
therefore cannot pair an old prefix with a new ETag.

Zirmeto honours the user's system proxy. Request URLs and redirects remain
restricted to dist.gocassini.com; the explicit loopback origin is test-only.

## Reusing installed speech models

Zirmeto checks the SHA-256 of both the download and the decoded files before
installing Cohere Nano or Parakeet. On startup and at job start, the app checks
the installed receipt against the pinned revision, file names, sizes and
digests. The worker repeats these checks before loading. Both require regular
files of the expected sizes, reject symbolic links and verify the notice.

These checks avoid reading the entire model again. They catch missing or
truncated weights but assume that same-size contents are intact. Remove and
download the model again if you suspect damage. External model directories and
explicit GGUF overrides still require a matching SHA-256 before use.

## Optional meeting titles (D-1536)

In Preferences → Transcription, **Refine meeting titles** offers Qwen3.5 0.8B
only for explicit download. A compatible local `llama-server` on PATH must
support Unix sockets, reasoning budgets and `--no-mmproj`. Zirmeto checks
for 2 GiB available RAM for CPU inference with a 4096-token context, and
for the staging space plus recording reserve described above. After installation
it checks available RAM and the recording reserve again before loading. Remove…
opens the usual confirmation even when the runtime or resources are unavailable.

The Apache-2.0 pin in `models.json` is `qwen3.5-0.8b-q4_k_m`. Its single
[compressed GGUF](https://dist.gocassini.com/models/files/9f4064917fca2efcf8741db875a9c0ff0920264200dbd8dbd27e3ff63df79a28/qwen3.5-0.8b-q4_k_m.gguf.zst)
is 519806807 bytes, SHA-256 `9f4064917fca2efcf8741db875a9c0ff0920264200dbd8dbd27e3ff63df79a28`.
The installed `qwen3.5-0.8b-q4_k_m.gguf` is 532517120 bytes, revision and
SHA-256 `bd258782e35f7f458f8aced1adc053e6e92e89bc735ba3be89d38a06121dc517`.

When transcription finishes, normal builds can refine an eligible title
using the verified local installation. The worker sends up to 1200 transcript
characters through a private Unix socket with thinking and multimodal input
disabled. No summary, cloud request or preview setting is involved. A missing
or unusable model, interruption or unsupported title leaves the prior title
intact. User edits and original names take precedence.
