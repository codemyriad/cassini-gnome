# Google Meet: runnable manual procedure

Required: 4 participants including the recorder, independent test profiles/accounts;
220 Hz local; three independent remotes at 440 / 660 / 880 Hz. Complete setup.md first. Status: no live version pass recorded yet.

Meet may send the microphone through a worker (a generated track, or an encoded sender with
no track) and decode received audio in WebAssembly. Since extension 0.2.41 the collector
follows the worker path (SPEC-CONTROL.md, worker pipeline lineage), so after joining the
popup should say a call is in progress; record whether it does. If received audio is decoded
in WebAssembly, separate receiver tracks may be silent: compare their tone powers with the
whole-tab recording and log silent tracks as a gap, not a pass.

1. Join the dedicated test call. Confirm the far-end tone is audible before recording. Note
   Chrome/product versions and each participant's input frequency. Approve test guests if needed.
2. Open Cassini popup and click **Start recording**. Note the shown source count. After saving, identify the
   Recording-UUID folder in the Cassini Library and retain its complete path. If still waiting after joining, record that as a gap; never
   infer success from a red badge alone. Three switching receiver slots are a model to investigate, not a required track count. Mute/unmute remote participants in turn and record whether the same source IDs change content. Labels may be static and unverified.
3. Record at least 10 seconds of steady signal. Mute the local participant in the product for
   10 seconds, then unmute for 10 seconds; log elapsed times. Expect local silence and continued
   far-end audio. Select a settled mute interval with summarize.py --start/--duration.
4. Select a second microphone in the product's device menu, then restore the first. Record
   timing, track changes and continuity. If only one fake/physical input exists, mark blocked;
   restarting a browser is not a device-switch pass.
5. Mute/unmute the far end (Meet: each remote in turn) for 10 seconds each. Observe source
   content/count/labels. Compare known tone powers; mixed remote content is not a bleed failure.
6. Click **Stop recording**, wait for saved status, retain session.json/WAVs and run
   `python3 conformance/summarize.py /absolute/Recording-UUID --tones 220,440,660,880`.
   Require desired tone power >0.001 and unwanted tone <1% for separated tone sources.
7. Run a new **Record the whole tab instead** recording for at least 10 seconds. Confirm playback remains
   audible and one stereo `tab` source contains the rendered far-end mix. Do not assume local
   microphone inclusion. Click **Stop recording** and collect that folder/summary separately.
8. In one final short recording, leave or navigate the meeting tab while audio is active.
   Require a visible interruption and playable partial WAVs. Complete TEMPLATE.md, attach
   session.json and summarize output for each mode, and record every blocked or failed step.

Only sanitized handwritten observations go into results/. CI fixture outputs are Actions
artifacts and cannot be substituted for the live product/version result.
