# GNOME Cohere finalizer: review evidence

Paired local replays, Cohere Transcribe 2 Nano Q4_K_M, CPU, 3 inference threads. The scoring unit is a published word, not raw decoder text. The same 45-second 16 kHz audio, VAD and reference are used on both paths; NFKC, casefold, normalize curly apostrophes, remove other punctuation and micro-average word edit distance. All inputs were public; existing MAI 2.5 references were reused, with no new provider calls. No private meeting text or audio is in the fixtures.

| Corpus / reference | Clips | Reference words | Original WER | Broad 24 s join | Selective join (review profile) |
|---|---:|---:|---:|---:|---:|
| Previously studied AMI/ICSI, human | 48 | 5,909 | 18.77% | 18.31% | **18.19%** |
| Previously studied multilingual public meetings, MAI 2.5 | 34 | 3,562 | 12.80% | 12.24% | **12.24%** |
| New AMI/ICSI families, human | 24 | 3,081 | 16.46% | 16.75% | **16.33%** |
| Additional unused AMI/ICSI families, human | 13 | 2,013 | 18.18% | 17.69% | 18.33% |

**Decision:** D120 retired selective context. GNOME uses the original VAD spans and final-text labeling. On the 37 new meetings the selective rule saved only **one edit** (873 → 872). The paired 95% clip-bootstrap interval for WER change is **−0.33 to +0.33 percentage points** (10,000 resamples, seed 857). This is not a demonstrated general-purpose WER gain. Earliest 48 human clips were used during development; the 37 new clips are English, not a held-out Italian meeting claim. The 34 multilingual public excerpts include Italian, English and Spanish, but their references are machine-produced.

**Why selective rather than broad?** It retains the public-set gain with 33 joined decodes rather than 53. Across all 119 clips it asks for **170 rather than 221** new context windows; only one selective candidate was rejected. With a complete live cache, original spans are normally free at Stop, so even these 170 are incremental work. Without a live cache the finalizer decodes accepted joined spans **instead of** the component spans, not in addition. Compute counts are not elapsed-time guarantees on mobile hardware.

**Cold elapsed time:** a separate paired run of the two profiles under review on the 37 new meetings (27.75 audio minutes), no live cache, took **81.7 s standard vs 80.9 s selective** on this Linux workstation. Both timings include per-clip VAD, recognition and text labeling but exclude model loading. Reproduced 873 vs 872 edits. This is a local observation, not a mobile or warm-cache speed claim.

**Language:** replaying the shipped block/abstention policy on 282 held-out FLEURS and multilingual meeting auto transcripts gave 278 correct labels, three abstentions and zero incorrect among the 281 with at least four tokens; the other clip was too short. This is text language, not verification that the speaker used only one language. The new reader is intentionally narrower than a general fastText runtime and the block policy is not the earlier whole-clip experiment.

**Reproduction of the historical comparison:** The paired replay script and both implementations are available at [cassini-gnome@bbdac703](https://github.com/codemyriad/cassini-gnome/tree/bbdac7031e07e80a40e884b4dbde1ebe6432e764/tools/cohere-final). See the [GNOME finalizer notes](cohere-final.md) to preview the current profile.
