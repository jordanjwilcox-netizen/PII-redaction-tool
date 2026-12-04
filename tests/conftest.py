"""Shared fixtures.

Most tests swap the Hugging Face model for a small stub, so the suite runs
offline in a few seconds. The stub tags chosen words as PII the same way the
real token classifier does (B-/I- labels on subword tokens), which exercises
engine.py's entity parsing, the regex fallback and the file writers for real.
"""
import os
import re
import sys

import pytest
import torch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import engine  # noqa: E402

LABELS = ["O", "B-PERSON", "I-PERSON"]


class FakeTokenizer:
    """Splits on whitespace and marks word starts with 'Ġ' like a BPE tokenizer."""

    def __init__(self):
        self.vocab = {"[CLS]": 0, "[SEP]": 1}
        self.tokens = {0: "[CLS]", 1: "[SEP]"}

    def _id(self, token):
        if token not in self.vocab:
            new_id = len(self.vocab)
            self.vocab[token] = new_id
            self.tokens[new_id] = token
        return self.vocab[token]

    def __call__(self, text, return_tensors="pt", truncation=True, return_offsets_mapping=False, **kwargs):
        matches = list(re.finditer(r"\S+", text))
        pieces = ["[CLS]"] + [m.group() if i == 0 else "Ġ" + m.group() for i, m in enumerate(matches)] + ["[SEP]"]
        ids = torch.tensor([[self._id(p) for p in pieces]])
        out = {"input_ids": ids, "attention_mask": torch.ones_like(ids)}
        if return_offsets_mapping:
            # Character spans like a fast tokenizer; (0, 0) for special tokens.
            spans = [(0, 0)] + [m.span() for m in matches] + [(0, 0)]
            out["offset_mapping"] = torch.tensor([spans])
        return out

    def convert_ids_to_tokens(self, ids):
        return [self.tokens[int(i)] for i in ids]


class FakeModel:
    """Labels any token whose word is in `person_words` as a PERSON."""

    def __init__(self, tokenizer, person_words=()):
        self.tokenizer = tokenizer
        self.person_words = set(person_words)

    def __call__(self, input_ids, attention_mask=None, **kwargs):
        tokens = self.tokenizer.convert_ids_to_tokens(input_ids[0])
        logits = torch.full((1, len(tokens), len(LABELS)), -5.0)
        prev_person = False
        for i, tok in enumerate(tokens):
            word = tok.replace("Ġ", "").strip(".,;:")
            if word in self.person_words:
                label = 2 if prev_person else 1
                prev_person = True
            else:
                label = 0
                prev_person = False
            logits[0, i, label] = 5.0

        class Output:
            pass

        out = Output()
        out.logits = logits
        return out


@pytest.fixture
def fake_model(monkeypatch):
    """Use the stub model. Call the returned function to choose PERSON words."""
    tokenizer = FakeTokenizer()
    model = FakeModel(tokenizer)
    id2label = dict(enumerate(LABELS))
    monkeypatch.setattr(engine, "_load_model", lambda: (tokenizer, model, id2label))

    def set_person_words(*words):
        model.person_words = set(words)

    return set_person_words
