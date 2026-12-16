# D-1541 · Zirmeto browser identity audit

Run `git ls-files | grep -i cassini` (no paths) and `git grep -inI cassini`.
The inventory below covers every matching line outside this file. All matches
in this file are migration notes, compatibility names or search terms. Archive them
with the migration record when the last dependency retires.

## Pairing and session compatibility

Silvio owns desktop compatibility. Keep the public key and ID
`pcafdaahfhjiolfpfnlhmljfgoabbaij` permanently. No signing or store changes.

| Paths and lines | Reason and removal trigger |
| --- | --- |
| `extension/app-control.js` 4, `extension/background.js` 351, `conformance/control/host-names.json` 3, `SPEC-CONTROL.md` 21 | Legacy capture and control names for older desktops. Remove fallback after those desktops retire. Keep desktop dual registration until the old extension retires. |
| `SPEC.md` 42 | Two pre-release com-domain names identify installer-owned manifests eligible for cleanup. Remove when those builds no longer require cleanup. |
| `extension/background.js` 6–8, `extension/tests/support/session-keys.cjs` 2, `SPEC-CONTROL.md` 445 and 1041 | Recovery, first-session alias and retry budget storage keys. Change together only with a versioned recovery migration and updated restart tests. |
| `extension/page-hook.js` 6, 593, 862 | `__cassiniPageHook` guards against wrapping WebRTC twice. Retain until a versioned migration preserves live peers across updates from every supported hook. |
| `extension/relay.js` 4, 58 | `__cassiniRelay` identifies the existing isolated relay for reuse or retirement. Change only when the migration handles existing relays. |
| `extension/page-hook.js` 580, 587, `extension/relay.js` 68 | `cassini-port` connects the replacement relay to the live page hook. Retire only when no supported live hook needs this event. |
| `extension/page-hook.js` 863, `extension/relay.js` 144 | `cassini-hook-installed` signals hook installation to the relay. Retire only when no supported hook or relay needs this event. |
| `tests/extension-reload.mjs` 215–218, 236, 243 | Pin the four 0.2.50 names and check revision-5 hook identity through an update. Retire this fixture only when upgrades from that generation are unsupported. |
| `scenarios/nextcloud-talk.mjs` 82, `tests/challenge-frames.mjs` 75, 103, `tests/meeting-site-scope.mjs` 38, 49, 63, 74, 77, `tests/nextcloud-popup-open.mjs` 42, `tests/platform-topology-replay.mjs` 1068, 1233, `tests/webaudio-capture.mjs` 111, 133 | Hook presence and revision checks. Update with the hook guard migration. |
| `extension/tests/relay-readiness.test.cjs` 37, 69, 74, `tests/rtc-evidence-observations.mjs` 226, 235 | Installation event and relay lifecycle probes. Update with the corresponding event or relay migration. |
| `tests/call-generation.mjs` 53, `tests/product-topologies.mjs` 44, `tests/rtc-evidence-pipelines.mjs` 110 | Test channels use the port event. Switch with the live hook transport. |
| `scenarios/live-folder.mjs` 232, `conformance/live-folder/README.md` 111, `conformance/live-folder/scenario.json` 61, `TESTING.md` 240 | The driver reads the session key to prove capture identity. Switch with that migration. |
| `conformance/session-events/ORIGIN.md` 3 | Original coordination tree and commit receipt. Preserve with the historical fixture. |

## External switch list

Silvio manually renames repositories last. Update the following references only
after their destinations work. No shared action or package URL here needs a move.

| Paths and lines | Current reference and destination |
| --- | --- |
| `SPEC.md` 34, `TESTING.md` 38 and Git origin | `https://github.com/codemyriad/cassini-browser-protocol.git` → `https://github.com/codemyriad/zirmeto-browser-protocol.git` including the canonical link without .git. |
| `AGENTS.md` 6, `ux/UPSTREAM.json` 2, `tests/test_brand_alignment.py` 88 | `https://github.com/codemyriad/cassini-ux` → `https://github.com/codemyriad/zirmeto-ux` including the owner/repository fields. Verify commit `aa6a1aa4d63e3b8b57ec3a4fe08fdee4a312c5e7` and file digests. |
| `README.md` 10–11 | `https://github.com/codemyriad/cassini-gnome` → `https://github.com/codemyriad/zirmeto-gnome` and `https://github.com/codemyriad/cassini-mac` → `https://github.com/codemyriad/zirmeto-mac`. |
| `proofs/native-relay-events/README.md` 4 | Same Mac base change. Preserve `/actions/runs/43074974020/job/130719040723` for the source receipt. |
| `.github/workflows/ci.yml` 126, 134, 142–143, 189, 195, 197, 199, 227 and `tests/nextcloud-app-cache.patch` 30 | Marco’s separate `codemyriad/gocassini@1111155cb0017b47c072a8662c54f28ad7c44223` checkout requires `CASSINI_COMPAT_FIXTURE`, `talk-harness/cassini-go-recorder/go.mod` and `go.sum`, `talk-harness/bin/cassini`, `--cassini none` and exact patch context `cassini-compat-app-`. Switch only together on a verified successor pin with the locked Nextcloud job passing. No automatic substitution on native repo rename. |

## Immutable shared inputs

UX maintainers must update these upstream and repin. None are extension display strings.

| Path and lines | Reason and removal trigger |
| --- | --- |
| `ux/brand/tokens.json` 2, 4 | Versioned schema and source canvas receipt. Retain until upstream replaces the schema or provenance. |
| `ux/strings/strings.json` 2514, 2528, 2549, 4482, 4707, 22628, 22671, 35013, 35759, 35773 | Catalog v5 export, menu, import and backup IDs and cross-references. Retain until all consumers migrate lookup keys. |
| Same catalog 4197, 19883, 29001, 29035 | Model origin, historical recorder comparison and hidden trash locations. Replace upstream after the distribution cutover, recorder documentation revision or Library migration respectively. |
| Same catalog 35571 | Upstream repository example `github.com/codemyriad/cassini-ios` → `github.com/codemyriad/zirmeto-ios` after the manual move. |

## Verification and handoff

The D-1541 PR targets main from `zirmeto/d-1541`. See GNOME
[PR 541](https://github.com/codemyriad/cassini-gnome/pull/541) for the temporary overlay
(switch the GNOME base above after rename). D-1320 and D-1319 should replace
`browser-protocol/PINNED_COMMIT` at `4ac1eece240959c998715943eaba662265f74b15`
with the merged protocol revision via `vendor.py`, retire overlay checks and
verify both installed extension generations against each dual-registered desktop.
The upstream tests exercise host registrations with fixtures. Signed desktop
and private-account runs remain separate release checks.

- `tests/test_pinning.py` checks the key digest, ID, version and vendored Node suite.
- `tests/test_brand_alignment.py` checks UX hashes, generated CSS, popup and catalog.
- `extension/tests/app-control.test.cjs` checks preferred order, single Start/Stop and no crash replay. Lifecycle, independent session and reconnect budget tests cover recovery.
- `npm test` runs `tests/independent-sessions.mjs` with each host pair on private PulseAudio. Control reconnect must preserve both recordings and each Stop must finalize its own folder.
- Run snapshot verification, Python discovery, native/session fixtures, control lifecycle, Node syntax and test suites. Check the locked Talk job and all other required Actions on the PR head.
