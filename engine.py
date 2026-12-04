import re
import torch
from transformers import AutoTokenizer, AutoModelForTokenClassification

# -----------------------------
# MODEL
# -----------------------------
model_id = "openai/privacy-filter"

tokenizer = AutoTokenizer.from_pretrained(model_id)

device = "cuda" if torch.cuda.is_available() else "cpu"
model = AutoModelForTokenClassification.from_pretrained(model_id).to(device)

id2label = model.config.id2label

# Long text is run through the model in overlapping windows of tokens.
# Each token keeps the prediction from the window where it has the most
# context on both sides, so nothing past the model's limit is dropped.
CHUNK_TOKENS = 4096
CHUNK_OVERLAP = 256


# -----------------------------
# FALLBACK PATTERNS
# -----------------------------
FALLBACK_PATTERNS = {
    # The domain ends on a letter or digit, so a sentence's final period
    # is not swallowed into the address.
    "EMAIL": r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+",
    # (?<!\w) instead of \b, so a leading "(" or "+" is part of the match.
    "PHONE": r"(?<!\w)(?:\+?1[-.\s]?)?(?:\(\d{3}\)|\d{3})[-.\s]?\d{3}[-.\s]?\d{4}\b",
    "SSN": r"\b\d{3}-\d{2}-\d{4}\b",
}


# -----------------------------
# MODEL INFERENCE (CHUNKED)
# -----------------------------
def _special_token_layout():
    """How many special tokens the tokenizer puts before and after a text."""
    sentinel = 0
    ids = tokenizer.build_inputs_with_special_tokens([sentinel])
    prefix = ids.index(sentinel) if sentinel in ids else 0
    return ids[:prefix], ids[prefix + 1:]


def _windows(n_tokens, size, overlap):
    """Yield (start, end, keep_start, keep_end) token windows.

    Windows overlap by `overlap` tokens; each window keeps predictions only
    for [keep_start, keep_end), split at the middle of each overlap.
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


def _predict_tokens(text):
    """Return (offsets, labels, scores) for every token in `text`."""
    enc = tokenizer(
        text,
        add_special_tokens=False,
        return_offsets_mapping=True,
        truncation=False,
    )
    input_ids = enc["input_ids"]
    offsets = enc["offset_mapping"]
    n = len(input_ids)

    labels = ["O"] * n
    scores = [0.0] * n

    prefix, suffix = _special_token_layout()

    for start, end, keep_start, keep_end in _windows(n, CHUNK_TOKENS, CHUNK_OVERLAP):
        ids = prefix + input_ids[start:end] + suffix
        batch = {
            "input_ids": torch.tensor([ids], device=device),
            "attention_mask": torch.ones((1, len(ids)), dtype=torch.long, device=device),
        }

        with torch.no_grad():
            logits = model(**batch).logits[0]

        # drop the special tokens' positions
        logits = logits[len(prefix):len(prefix) + (end - start)]
        probs = torch.softmax(logits, dim=-1)
        best_prob, best_id = probs.max(dim=-1)

        for i in range(keep_start, keep_end):
            j = i - start
            labels[i] = id2label[best_id[j].item()]
            scores[i] = best_prob[j].item()

    return offsets, labels, scores


# -----------------------------
# BIOES -> CHARACTER SPANS
# -----------------------------
def _split_label(label):
    if label == "O" or "-" not in label:
        return "O", None
    tag, entity = label.split("-", 1)
    return tag, entity


def _labels_to_spans(text, offsets, labels, scores):
    """Turn per-token BIOES labels into (start, end, type, confidence) spans.

    Positions come from the tokenizer's offsets, so each span points at the
    exact characters of the original text, spaces and punctuation included.
    """
    spans = []
    current = None  # [entity, start, end, [scores]]

    def flush():
        nonlocal current
        if current:
            entity, s, e, sc = current
            # byte-level tokens often carry a leading space; trim it
            while s < e and text[s].isspace():
                s += 1
            while e > s and text[e - 1].isspace():
                e -= 1
            if s < e:
                spans.append((s, e, entity, sum(sc) / len(sc)))
        current = None

    for (s, e), label, score in zip(offsets, labels, scores):
        tag, entity = _split_label(label)

        if tag == "O" or s == e:
            flush()
            continue

        starts_new = (
            tag in ("B", "S")
            or current is None
            or current[0] != entity
        )
        if starts_new:
            flush()
            current = [entity, s, e, [score]]
        else:
            current[2] = e
            current[3].append(score)

        if tag in ("E", "S"):
            flush()

    flush()
    return spans


def _regex_spans(text):
    spans = []
    for label, pattern in FALLBACK_PATTERNS.items():
        for match in re.finditer(pattern, text):
            spans.append((match.start(), match.end(), label, 1.0))
    return spans


def _merge_spans(spans):
    """Merge overlapping spans; the longer one's type wins."""
    merged = []
    for span in sorted(spans, key=lambda x: (x[0], -(x[1] - x[0]))):
        if merged and span[0] < merged[-1][1]:
            s, e, label, conf = merged[-1]
            if span[1] - span[0] > e - s:
                label, conf = span[2], span[3]
            merged[-1] = (s, max(e, span[1]), label, conf)
        else:
            merged.append(span)
    return merged


def _apply_spans(text, spans):
    """Replace each span with its tag, working by position."""
    parts = []
    last = 0
    for s, e, label, _ in spans:
        parts.append(text[last:s])
        parts.append(f"[{label}]")
        last = e
    parts.append(text[last:])
    return "".join(parts)


# -----------------------------
# MAIN REDACTION FUNCTION
# -----------------------------
def redact(text: str):

    if not text:
        return {"text": text, "entities": []}

    offsets, labels, scores = _predict_tokens(text)

    spans = _labels_to_spans(text, offsets, labels, scores)
    spans.extend(_regex_spans(text))
    spans = _merge_spans(spans)

    entities = [
        {
            "type": label,
            "value": text[s:e],
            "start": s,
            "end": e,
            "confidence": round(conf, 2),
        }
        for s, e, label, conf in spans
    ]

    return {
        "text": _apply_spans(text, spans),
        "entities": entities,
    }
