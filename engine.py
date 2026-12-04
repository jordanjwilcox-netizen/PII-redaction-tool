"""Detection and redaction engine.

This module has no UI code. It finds PII in plain text with the
openai/privacy-filter token-classification model plus regex fallbacks,
and replaces each finding with a ``[TYPE]`` placeholder.

The model is loaded lazily, on first use, so importing this module is cheap
(the CLI's ``--help`` and the regex-only mode never touch torch).

Typical use::

    from engine import Engine

    engine = Engine()                 # model + regex
    engine = Engine(use_model=False)  # regex only, no torch needed
    result = engine.redact("Email jane@example.com")
    result["text"]      # "Email [EMAIL]"
    result["entities"]  # [{"type": "EMAIL", "value": ..., "start": ..., "end": ..., "confidence": ...}]
"""

from __future__ import annotations

import logging
import re
import threading
from dataclasses import asdict, dataclass

log = logging.getLogger(__name__)

DEFAULT_MODEL_ID = "openai/privacy-filter"

# Regex fallbacks, applied in addition to the model.
FALLBACK_PATTERNS = {
    "EMAIL": re.compile(r"[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)+"),
    "PHONE": re.compile(r"(?<!\w)(?:\+?1[-.\s]?)?(?:\(\d{3}\)|\d{3})[-.\s]?\d{3}[-.\s]?\d{4}\b"),
    "SSN": re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
}


@dataclass
class Entity:
    type: str
    value: str
    start: int
    end: int
    confidence: float
    source: str = "model"  # "model" or "regex"

    def to_dict(self) -> dict:
        return asdict(self)


# ---------------------------------------------------------------------------
# Pure helpers (no torch): easy to unit test
# ---------------------------------------------------------------------------
def spans_from_labels(labels, offsets, scores):
    """Turn per-token BIOES labels into character spans.

    ``labels``  per-token label strings, e.g. "O", "B-private_person", "S-private_email"
    ``offsets`` per-token (start, end) character offsets; (0, 0) marks special tokens
    ``scores``  per-token confidence of the predicted label

    Returns a list of (label, start, end, confidence). Handles B/I/E/S tags and
    plain BIO; an I- or E- with no open span starts a new one, and a change of
    type closes the open span.
    """
    spans = []
    cur_label = None
    cur_start = cur_end = 0
    cur_scores = []

    def flush():
        nonlocal cur_label, cur_scores
        if cur_label is not None and cur_end > cur_start:
            spans.append((cur_label, cur_start, cur_end, sum(cur_scores) / len(cur_scores)))
        cur_label, cur_scores = None, []

    for label, (start, end), score in zip(labels, offsets, scores):
        if start == end:  # special token ([CLS], <s>, padding...)
            continue
        if label == "O" or "-" not in label:
            flush()
            continue

        tag, ent = label.split("-", 1)
        if tag == "S":
            flush()
            spans.append((ent, start, end, score))
            continue
        if tag == "B" or cur_label != ent:
            flush()
            cur_label, cur_start, cur_scores = ent, start, []
        cur_end = end
        cur_scores.append(score)
        if tag == "E":
            flush()

    flush()
    return spans


def trim_span(text, start, end):
    """Shrink a span so it doesn't start or end on whitespace."""
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    return start, end


def merge_entities(entities):
    """Drop entities that overlap an earlier-starting or longer one."""
    ordered = sorted(entities, key=lambda e: (e.start, -(e.end - e.start)))
    kept = []
    for e in ordered:
        if kept and e.start < kept[-1].end:
            continue
        kept.append(e)
    return kept


def apply_redactions(text, entities):
    """Replace each entity's span with ``[TYPE]``. Entities must not overlap."""
    out = []
    pos = 0
    for e in sorted(entities, key=lambda e: e.start):
        out.append(text[pos:e.start])
        out.append(f"[{e.type}]")
        pos = e.end
    out.append(text[pos:])
    return "".join(out)


def regex_entities(text):
    found = []
    for label, pattern in FALLBACK_PATTERNS.items():
        for m in pattern.finditer(text):
            found.append(Entity(label, m.group(), m.start(), m.end(), 1.0, "regex"))
    return found


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------
def _load_model(model_id, device=None):
    """Load (tokenizer, model, device). Tests can monkeypatch this to inject a stub."""
    import torch
    from transformers import AutoModelForTokenClassification, AutoTokenizer

    device = device or ("cuda" if torch.cuda.is_available() else "cpu")
    log.info("Loading %s on %s", model_id, device)
    tokenizer = AutoTokenizer.from_pretrained(model_id)
    model = AutoModelForTokenClassification.from_pretrained(model_id).to(device)
    model.eval()
    return tokenizer, model, device


class Engine:
    """PII detector and redactor. Safe to share between threads."""

    def __init__(self, model_id: str = DEFAULT_MODEL_ID, use_model: bool = True, device: str | None = None):
        self.model_id = model_id
        self.use_model = use_model
        self.device = device
        self._tokenizer = None
        self._model = None
        self._lock = threading.Lock()

    # -- model ---------------------------------------------------------------
    @property
    def loaded(self) -> bool:
        return self._model is not None

    def load(self):
        """Load the tokenizer and model if not loaded yet. Called automatically."""
        if not self.use_model or self._model is not None:
            return
        with self._lock:
            if self._model is not None:
                return
            tokenizer, model, device = _load_model(self.model_id, self.device)
            self.device = device
            self._tokenizer = tokenizer
            self._model = model

    def _model_entities(self, text):
        import torch

        self.load()
        tok, model = self._tokenizer, self._model
        fast = getattr(tok, "is_fast", False)

        inputs = tok(text, return_tensors="pt", truncation=True, return_offsets_mapping=fast)
        offsets = inputs.pop("offset_mapping", None)
        inputs = {k: v.to(self.device) for k, v in inputs.items()}

        # Inference only; the lock keeps one forward pass at a time so a
        # shared engine is safe to call from a worker thread.
        with self._lock, torch.no_grad():
            logits = model(**inputs).logits[0]

        probs = torch.softmax(logits, dim=-1)
        scores, preds = probs.max(dim=-1)
        id2label = model.config.id2label
        labels = [id2label[int(p)] for p in preds]
        scores = [float(s) for s in scores]

        if offsets is not None:
            offs = [tuple(int(x) for x in pair) for pair in offsets[0].tolist()]
        else:
            offs = self._approx_offsets(text, inputs["input_ids"][0])

        entities = []
        for label, start, end, conf in spans_from_labels(labels, offs, scores):
            start, end = trim_span(text, start, end)
            if end > start:
                entities.append(Entity(label, text[start:end], start, end, round(conf, 2), "model"))
        return entities

    def _approx_offsets(self, text, input_ids):
        """Offsets for slow tokenizers: locate each decoded token in the text."""
        offs = []
        pos = 0
        haystack = text.lower()
        special = set(self._tokenizer.all_special_ids)
        for tid in input_ids.tolist():
            if tid in special:
                offs.append((0, 0))
                continue
            piece = self._tokenizer.decode([tid]).strip()
            piece = piece.removeprefix("##").lower()
            idx = haystack.find(piece, pos) if piece else -1
            if idx < 0:
                offs.append((0, 0))
                continue
            offs.append((idx, idx + len(piece)))
            pos = idx + len(piece)
        return offs

    # -- public API ------------------------------------------------------------
    def detect(self, text: str) -> list[Entity]:
        """Find PII spans in ``text``, model and regex merged, sorted by position."""
        if not text:
            return []
        entities = self._model_entities(text) if self.use_model else []
        entities.extend(regex_entities(text))
        return merge_entities(entities)

    def redact(self, text: str) -> dict:
        """Return ``{"text": redacted_text, "entities": [entity dicts]}``."""
        entities = self.detect(text)
        return {
            "text": apply_redactions(text, entities),
            "entities": [e.to_dict() for e in entities],
        }


# ---------------------------------------------------------------------------
# Backward-compatible module-level API
# ---------------------------------------------------------------------------
_default_engine: Engine | None = None
_default_lock = threading.Lock()


def get_default_engine() -> Engine:
    global _default_engine
    with _default_lock:
        if _default_engine is None:
            _default_engine = Engine()
        return _default_engine


def redact(text: str) -> dict:
    return get_default_engine().redact(text)
