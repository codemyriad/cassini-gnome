# Semantic search conformance (D119)

Vendor `cases.json` at a pinned commit. Compare against the expected values using the [shared contract](../../contract/SEMANTIC-SEARCH.md). Run the offline reference from the repository root with `python3 -I vectors/semantic-search/verify.py` and `python3 -m unittest discover -s vectors/semantic-search`.

* **chunking** supplies the raw cassini.words.v1 items array in file order. For these synthetic cases substitute the supplied token-count oracle: BOS and EOS cost two, the prefix costs prefixCost, and each space-separated word costs wordCosts[word] (default one). Production tokenizes the complete prompted string. Expected positions are zero-based flat item indices. A turn ID is the flat index of the first item in its same-speaker run.
* **vectors** represents 768d model output and 256d signed codes sparsely, by zero-based index. Omitted coordinates are zero. Null codes mean dense search is unavailable.
* **cosines** uses [signed code, repetition count] runs. Compare cosine to absolute tolerance 1e-12.
* **rows / queries** supply passage-level relevance scores (larger ranks higher; null means absent). Rows retain original speaker IDs. Each query selects a current meeting metadata snapshot (default `current`), so merge undo and background toggles exercise the same cached rows. Each expected result gives recording ID, ordinal and the exact rational RRF score.
* **keys** pins the UTF-8 digests for a baseline and four independent one-field changes. Equal fields reuse the baseline digest.
