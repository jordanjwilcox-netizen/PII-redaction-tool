from engine import Engine, Entity, apply_redactions, merge_entities, spans_from_labels, trim_span


def test_bioes_spans_including_single_token():
    text = "Hi Jane Doe, mail a@b.co"
    labels = ["O", "O", "B-private_person", "E-private_person", "O", "O", "S-private_email"]
    offsets = [(0, 0), (0, 2), (3, 7), (7, 11), (11, 12), (13, 17), (18, 24)]
    scores = [1, 1, 0.9, 0.7, 1, 1, 0.8]
    spans = spans_from_labels(labels, offsets, scores)
    assert [(l, text[s:e]) for l, s, e, _ in spans] == [
        ("private_person", "Jane Doe"),
        ("private_email", "a@b.co"),
    ]
    assert abs(spans[0][3] - 0.8) < 1e-9


def test_bio_and_dangling_inside_tags():
    labels = ["I-x", "I-x", "B-y", "I-z"]
    offsets = [(0, 1), (1, 2), (3, 4), (4, 5)]
    spans = spans_from_labels(labels, offsets, [1, 1, 1, 1])
    assert [(l, s, e) for l, s, e, _ in spans] == [("x", 0, 2), ("y", 3, 4), ("z", 4, 5)]


def test_trim_and_merge_and_apply():
    text = "call  555-123-4567 now"
    assert trim_span(text, 4, 18) == (6, 18)
    a = Entity("PHONE", "555-123-4567", 6, 18, 1.0, "regex")
    b = Entity("private_phone", "123-4567", 10, 18, 0.9)
    kept = merge_entities([b, a])
    assert kept == [a]
    assert apply_redactions(text, kept) == "call  [PHONE] now"


def test_regex_only_engine_redacts_by_position():
    engine = Engine(use_model=False)
    text = "SSN 123-45-6789, email jo@example.com, phone (555) 123-4567."
    result = engine.redact(text)
    assert result["text"] == "SSN [SSN], email [EMAIL], phone [PHONE]."
    assert [e["type"] for e in result["entities"]] == ["SSN", "EMAIL", "PHONE"]
    assert not engine.loaded


def test_repeated_value_and_empty_text():
    engine = Engine(use_model=False)
    assert engine.redact("") == {"text": "", "entities": []}
    out = engine.redact("a@b.com and a@b.com")
    assert out["text"] == "[EMAIL] and [EMAIL]"


def test_email_at_sentence_end_keeps_period():
    assert Engine(use_model=False).redact("Write to a@b.example.com.")["text"] == "Write to [EMAIL]."
