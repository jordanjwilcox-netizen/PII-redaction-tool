"""Shared fixtures.

Most tests swap the Hugging Face model for a small stub, so the suite runs
offline in a few seconds. The stub tags chosen words as PII the same way the
real token classifier does (BIOES labels on tokens), which exercises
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

# BIOES labels, named like the real model's (for example "private_person").
LABELS = ["O", "B-private_person", "I-private_person", "E-private_person", "S-private_person"]
O, B, I, E, S = range(5)

CLS_ID, SEP_ID = 0, 1


class FakeTokenizer:
    """Word and punctuation tokens, with 'Ġ' marking a leading space like BPE.

    Supports both call styles the engine uses: tensors with [CLS]/[SEP]
    (return_tensors="pt"), and plain lists with character offsets
    (add_special_tokens=False, return_offsets_mapping=True).
    """

    def __init__(self):
        self.vocab = {"[CLS]": CLS_ID, "[SEP]": SEP_ID}
        self.tokens = {CLS_ID: "[CLS]", SEP_ID: "[SEP]"}

    def _id(self, token):
        if token not in self.vocab:
            new_id = len(self.vocab)
            self.vocab[token] = new_id
            self.tokens[new_id] = token
        return self.vocab[token]

    def _split(self, text):
        pieces = []
        for m in re.finditer(r"\w+|[^\w\s]", text):
            spaced = m.start() > 0 and text[m.start() - 1].isspace()
            pieces.append(("Ġ" if spaced else "") + m.group())
            pieces[-1] = (pieces[-1], m.span())
        return pieces

    def __call__(self, text, return_tensors=None, add_special_tokens=True,
                 return_offsets_mapping=False, truncation=True, **kwargs):
        pieces = self._split(text)
        ids = [self._id(tok) for tok, _ in pieces]
        spans = [span for _, span in pieces]
        if add_special_tokens:
            ids = [CLS_ID] + ids + [SEP_ID]
            spans = [(0, 0)] + spans + [(0, 0)]

        out = {"input_ids": ids, "attention_mask": [1] * len(ids)}
        if return_offsets_mapping:
            out["offset_mapping"] = spans
        if return_tensors == "pt":
            out = {k: torch.tensor([v]) for k, v in out.items()}
        return out

    def build_inputs_with_special_tokens(self, ids):
        return [CLS_ID] + list(ids) + [SEP_ID]

    def convert_ids_to_tokens(self, ids):
        return [self.tokens[int(i)] for i in ids]


class FakeModel:
    """Tags tokens whose word is in `person_words` as private_person (BIOES)."""

    def __init__(self, tokenizer, person_words=()):
        self.tokenizer = tokenizer
        self.person_words = set(person_words)
        self.config = type("Config", (), {"id2label": dict(enumerate(LABELS))})()

    def to(self, device):
        return self

    def eval(self):
        return self

    def __call__(self, input_ids=None, attention_mask=None, **kwargs):
        tokens = self.tokenizer.convert_ids_to_tokens(input_ids[0])
        is_person = [t.replace("Ġ", "") in self.person_words for t in tokens]

        logits = torch.full((1, len(tokens), len(LABELS)), -5.0)
        for i, person in enumerate(is_person):
            if not person:
                label = O
            else:
                prev = i > 0 and is_person[i - 1]
                nxt = i + 1 < len(is_person) and is_person[i + 1]
                label = {(False, False): S, (False, True): B, (True, True): I, (True, False): E}[(prev, nxt)]
            logits[0, i, label] = 5.0

        return type("Output", (), {"logits": logits})()


@pytest.fixture
def fake_model(monkeypatch):
    """Use the stub model. Call the returned function to choose which words are names."""
    tokenizer = FakeTokenizer()
    model = FakeModel(tokenizer)
    monkeypatch.setattr(engine, "_load_model", lambda *args, **kwargs: (tokenizer, model, model.config.id2label))

    def set_person_words(*words):
        model.person_words = set(words)

    return set_person_words
