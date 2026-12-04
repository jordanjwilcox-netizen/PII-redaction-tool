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

# Regex types that win over the model's label when the two overlap. The model
# tends to call an SSN an account_number; the SSN pattern is more specific.
REGEX_TYPE_WINS = {"SSN"}

# Long text goes through the model in overlapping windows of tokens. Each
# token keeps the prediction from the window where it has the most context on
# both sides, so nothing past the model's input limit is skipped.
CHUNK_TOKENS = 4096
CHUNK_OVERLAP = 256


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


def merge_entities(entities, text=None):
    """Merge overlapping entities into one covering both, so no part of
    either is left unredacted.

    The merged entity takes the type of a regex match in ``REGEX_TYPE_WINS``
    if one is involved, otherwise the type of the longest piece.
    """
    ordered = sorted(entities, key=lambda e: (e.start, -(e.end - e.start)))
    merged = []
    for e in ordered:
        if not merged or e.start >= merged[-1].end:
            merged.append(Entity(**e.to_dict()))
            continue
        cur = merged[-1]
        cur_wins = cur.source == "regex" and cur.type in REGEX_TYPE_WINS
        new_wins = e.source == "regex" and e.type in REGEX_TYPE_WINS
        if new_wins and not cur_wins or (not cur_wins and e.end - e.start > cur.end - cur.start):
            cur.type, cur.confidence, cur.source = e.type, e.confidence, e.source
        if e.end > cur.end:
            cur.end = e.end
    if text is not None:
        for m in merged:
            m.value = text[m.start:m.end]
    return merged


def windows(n_tokens, size=CHUNK_TOKENS, overlap=CHUNK_OVERLAP):
    """Yield (start, end, keep_start, keep_end) token windows.

    Windows overlap by ``overlap`` tokens; each keeps predictions only for
    [keep_start, keep_end), split at the middle of each overlap.
    """
    if n_tokens <= size:
        yield 0, n_tokens, 0, n_tokens
        return
    step = size - overlap
    start = 0
    while True:
        end = min(start + size, n_tokens)
        keep_start = 0 if start == 0 else start + overlap // 2
        keep_end = n_tokens if end == n_tokens else end - overlap // 2
        yield start, end, keep_start, keep_end
        if end == n_tokens:
            break
        start += step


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
        self.chunk_tokens = CHUNK_TOKENS
        self.chunk_overlap = CHUNK_OVERLAP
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

    def _special_tokens(self):
        """Token ids the tokenizer puts before and after a text.

        Worked out by tokenizing a sample with and without special tokens,
        which works on every tokenizer (unlike build_inputs_with_special_tokens,
        which transformers v5 tokenizers don't all have).
        """
        tok = self._tokenizer
        with_special = tok("a")["input_ids"]
        plain = tok("a", add_special_tokens=False)["input_ids"]
        n = len(plain)
        for i in range(len(with_special) - n + 1):
            if with_special[i:i + n] == plain:
                return with_special[:i], with_special[i + n:]
        return [], []

    def _predict_tokens(self, text):
        """Per-token (offsets, labels, scores) for all of ``text``, in windows."""
        import torch

        tok, model = self._tokenizer, self._model
        enc = tok(text, add_special_tokens=False, return_offsets_mapping=True)
        input_ids = enc["input_ids"]
        offsets = [tuple(int(x) for x in pair) for pair in enc["offset_mapping"]]
        n = len(input_ids)
        labels = ["O"] * n
        scores = [0.0] * n
        prefix, suffix = self._special_tokens()
        id2label = model.config.id2label

        for start, end, keep_start, keep_end in windows(n, self.chunk_tokens, self.chunk_overlap):
            ids = prefix + input_ids[start:end] + suffix
            batch = {
                "input_ids": torch.tensor([ids], device=self.device),
                "attention_mask": torch.ones((1, len(ids)), dtype=torch.long, device=self.device),
            }
            # The lock keeps one forward pass at a time, so a shared engine is
            # safe to call from a worker thread.
            with self._lock, torch.no_grad():
                logits = model(**batch).logits[0]
            logits = logits[len(prefix):len(prefix) + (end - start)]
            best_prob, best_id = torch.softmax(logits, dim=-1).max(dim=-1)
            for i in range(keep_start, keep_end):
                labels[i] = id2label[int(best_id[i - start])]
                scores[i] = float(best_prob[i - start])
        return offsets, labels, scores

    def _predict_truncated(self, text):
        """Slow-tokenizer fallback: one pass, truncated to the model's limit."""
        import torch

        tok, model = self._tokenizer, self._model
        log.warning("Tokenizer has no offset mapping; long text is truncated")
        inputs = tok(text, return_tensors="pt", truncation=True)
        inputs = {k: v.to(self.device) for k, v in inputs.items()}
        with self._lock, torch.no_grad():
            logits = model(**inputs).logits[0]
        best_prob, best_id = torch.softmax(logits, dim=-1).max(dim=-1)
        labels = [model.config.id2label[int(p)] for p in best_id]
        scores = [float(p) for p in best_prob]
        return self._approx_offsets(text, inputs["input_ids"][0]), labels, scores

    def _model_entities(self, text):
        self.load()
        if getattr(self._tokenizer, "is_fast", False):
            offs, labels, scores = self._predict_tokens(text)
        else:
            offs, labels, scores = self._predict_truncated(text)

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
        return merge_entities(entities, text)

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
