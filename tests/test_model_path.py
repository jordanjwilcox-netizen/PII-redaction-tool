"""Model code path with a stand-in tokenizer and model (no download).

Skipped when torch or transformers aren't installed.
"""
from types import SimpleNamespace

import pytest

torch = pytest.importorskip("torch")
transformers = pytest.importorskip("transformers")

import engine
from engine import Engine

WORDS = ["[PAD]", "[UNK]", "[CLS]", "[SEP]", "[MASK]", "hi", "jane", "doe", "my", "ssn", "is",
         "account", "filler", "123", "45", "6789", "-", ",", "."]
LABELS = ["O", "B-private_person", "E-private_person", "S-account_number",
          "B-account_number", "I-account_number", "E-account_number"]


class FakeModel:
    """Labels 'jane doe' as a person and '123-45-6789' as an account number."""

    def __init__(self, tok):
        self.config = SimpleNamespace(id2label=dict(enumerate(LABELS)))
        ids = tok.convert_tokens_to_ids
        self.want = {ids("jane"): 1, ids("doe"): 2, ids("123"): 4, ids("-"): 5,
                     ids("45"): 5, ids("6789"): 6}
        self.calls = []

    def __call__(self, input_ids=None, attention_mask=None):
        self.calls.append(input_ids.shape[1])
        logits = torch.zeros(1, input_ids.shape[1], len(LABELS))
        logits[..., 0] = 5
        for i, t in enumerate(input_ids[0].tolist()):
            if t in self.want:
                logits[0, i, self.want[t]] = 10
        return SimpleNamespace(logits=logits)


@pytest.fixture
def fake_engine(monkeypatch):
    tok = transformers.BertTokenizer(vocab={w: i for i, w in enumerate(WORDS)})
    model = FakeModel(tok)
    monkeypatch.setattr(engine, "_load_model", lambda model_id, device=None: (tok, model, "cpu"))
    e = Engine()
    return e, model


def test_ssn_beats_account_number_label(fake_engine):
    e, _ = fake_engine
    out = e.redact("hi jane doe, my ssn is 123-45-6789.")
    assert out["text"] == "hi [private_person], my ssn is [SSN]."


def test_long_text_is_chunked_not_truncated(fake_engine):
    e, model = fake_engine
    e.chunk_tokens, e.chunk_overlap = 16, 4
    text = " ".join(["filler"] * 60) + " hi jane doe " + " ".join(["filler"] * 60) + " jane doe."
    out = e.redact(text)
    assert out["text"].count("[private_person]") == 2
    assert "jane" not in out["text"]
    assert len(model.calls) > 1 and max(model.calls) <= 16 + 2  # window + [CLS]/[SEP]


def test_windows_cover_every_token_once():
    for n in (1, 15, 16, 17, 100, 1000):
        kept = []
        for start, end, ks, ke in engine.windows(n, 16, 4):
            assert start <= ks <= ke <= end and end - start <= 16
            kept.extend(range(ks, ke))
        assert kept == list(range(n))
