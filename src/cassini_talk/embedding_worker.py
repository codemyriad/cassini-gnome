# SPDX-License-Identifier: GPL-3.0-or-later
"""One bounded batch, one local CPU session. Process exit releases the complete arena."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cassini_talk.inference_gate import embedding_slot, suspended
from cassini_talk.passages import quantize
from cassini_talk.whistle_worker import block_network, onnxruntime_dir


def run(directory, sequences):
    if runtime := onnxruntime_dir():
        sys.path.insert(0, str(runtime))
    import numpy as np
    import onnxruntime as ort

    if ort.__version__ != "1.31.0":
        raise ValueError("EmbeddingGemma requires ONNX Runtime 1.31.0")
    ort.disable_telemetry_events()
    options = ort.SessionOptions()
    options.intra_op_num_threads = 4
    options.inter_op_num_threads = 1
    session = ort.InferenceSession(str(directory / "model_quantized.onnx"), options, providers=["CPUExecutionProvider"])
    empty = np.empty((0, 512), dtype=np.float32)
    inputs = dict.fromkeys(("image_features", "video_features", "audio_features"), empty)
    result = []
    for ids in sequences:
        if suspended():
            raise BlockingIOError()
        if not 0 < len(ids) <= 512:
            raise ValueError("Input exceeds the embedding context")
        inputs["input_ids"] = np.asarray([ids], dtype=np.int64)
        inputs["attention_mask"] = np.ones_like(inputs["input_ids"])
        row = session.run(["sentence_embedding"], inputs)[0][0]
        code = quantize(row)
        result.append(code.hex() if code else None)
    return result


if __name__ == "__main__":
    try:
        with embedding_slot():
            sys.addaudithook(block_network)
            print(json.dumps(run(Path(sys.argv[1]), json.load(sys.stdin))))
    except BlockingIOError:
        sys.exit(75)
