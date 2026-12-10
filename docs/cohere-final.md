# GNOME Cohere final transcription

GNOME uses `cohere-vad-final-v1` for every new Cohere transcription, including manual transcription, transcription after Stop, and finalization after live recognition. The finalizer decodes each original SpeechGate span or reads its validated raw cache entry. It applies the usual word placement, presence filtering and low-speech fallback, then labels the emitted words with the offline language classifier. The saved meeting records the profile in `recordingDetails.writingDown.recognitionProfile`.

Existing transcripts retain their recorded profile. A new transcription uses the canonical profile regardless of any previous experimental setting. See the [shared transcription contract, §3.3](https://github.com/codemyriad/cassini-ux/blob/main/contract/TRANSCRIPTION-PARITY.md) and the [held-out comparison](cohere-final-results.md).

## Preview a local WAV

With GNOME's offline runtime, ORT, and weights available, run the production finalizer on a 16 or 48 kHz mono/stereo PCM16 WAV. The command writes the transcript to stdout.

```sh
ORT_DISABLE_TELEMETRY=1 PYTHONPATH=src python3 tools/cohere-final/preview.py \
  /path/to/audio.wav --vad /path/to/silero_vad.onnx
```
