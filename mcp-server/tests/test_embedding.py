"""The real model: a small file that runs inside this container and talks to nobody."""
import os

import numpy as np
import pytest

from app.embedding import MAX_TOKENS, Embedder

model = Embedder()


def test_the_same_meaning_in_other_words_is_near():
    asked = np.array(model.question("the mails are late"))
    near, far = (np.dot(asked, model.document(text)) for text in ("Emails do not arrive.", "The certificate is too old."))
    assert near > far + 0.1


def test_a_long_text_is_refused_and_not_cut():
    """The file of the model says "cut after 128 tokens". Then the end of a runbook could never be found."""
    start = "Redis is down. " * 40
    assert model.document(start + "Call Anna.") != model.document(start + "Delete everything.")
    with pytest.raises(ValueError, match="tokens"):
        model.document("word " * MAX_TOKENS)


def test_the_library_does_not_report_our_use():
    """onnxruntime sends usage data to Microsoft by default. It was tested with a DNS server of our own: six questions
    for their address without this setting, and none with it."""
    assert os.environ["ORT_DISABLE_TELEMETRY"] == "1"
