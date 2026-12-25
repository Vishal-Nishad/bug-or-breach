"""Turns a text into numbers that stand for its meaning. Texts with a similar meaning get similar numbers.

The model is a small file inside this image and runs on the processor. So it is free, and no text leaves the machine.
"""
import os
from pathlib import Path

import numpy as np
import onnxruntime
from tokenizers import Tokenizer

FOLDER = Path("/model")  # the Dockerfile puts it there
MAX_TOKENS = 512  # the model cannot read further. A token is a word or a part of one
QUESTION = "Represent this sentence for searching relevant passages: "  # it was trained with these words before a question


class Embedder:
    def __init__(self):
        self.name = os.environ["EMBEDDING_MODEL"]  # also from the Dockerfile. The index remembers it
        self._words = Tokenizer.from_file(str(FOLDER / "tokenizer.json"))
        # The file itself says "cut after 128 tokens", and nobody would notice
        self._words.no_truncation()
        self._words.no_padding()
        options = onnxruntime.SessionOptions()
        options.intra_op_num_threads = 2  # by default it takes every core of the machine
        self._model = onnxruntime.InferenceSession(str(FOLDER / "model.onnx"), options,
                                                   providers=["CPUExecutionProvider"])

    def document(self, text: str) -> list[float]:
        return self._numbers(text)

    def question(self, text: str) -> list[float]:
        return self._numbers(QUESTION + text)

    def _numbers(self, text: str) -> list[float]:
        words = self._words.encode(text)
        if len(words.ids) > MAX_TOKENS:
            raise ValueError(f"This text has {len(words.ids)} tokens, but the model can read only {MAX_TOKENS}: "
                             f"{text[:80]!r}")
        return self._model.run(["sentence_embedding"], {
            "input_ids": np.array([words.ids]), "attention_mask": np.array([words.attention_mask]),
            "token_type_ids": np.array([words.type_ids])})[0][0].tolist()
