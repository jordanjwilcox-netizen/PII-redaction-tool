"""File and folder processing on top of the engine. No UI code here.

Every function takes an optional ``engine``; when omitted the shared default
engine (model + regex) is used.
"""

from __future__ import annotations

import os
import re
from urllib.parse import unquote

import docx
from docx.oxml import parse_xml
from docx.oxml.ns import qn
from docx.text.paragraph import Paragraph

from engine import Engine, get_default_engine, regex_entities

SUPPORTED_EXTENSIONS = (".txt", ".docx")
REDACTED_SUFFIX = "_redacted"


# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
def is_supported(path: str) -> bool:
    return path.lower().endswith(SUPPORTED_EXTENSIONS)


def is_redacted_output(path: str) -> bool:
    stem = os.path.splitext(os.path.basename(path))[0]
    return stem.endswith(REDACTED_SUFFIX)


def find_files(folder: str) -> list[str]:
    """Supported files under ``folder``, sorted, skipping earlier
    ``*_redacted.*`` outputs and Word ``~$`` lock files."""
    found = []
    for root_dir, dirs, filenames in os.walk(folder):
        dirs.sort()
        for name in sorted(filenames):
            path = os.path.join(root_dir, name)
            if is_supported(path) and not is_redacted_output(path) and not name.startswith("~$"):
                found.append(path)
    return found


def output_path_for(path: str, output_dir: str | None = None, base_dir: str | None = None) -> str:
    """Where the redacted copy of ``path`` goes.

    Default: next to the original, as ``name_redacted.ext``. With
    ``output_dir``, inside it; with ``base_dir`` too, the folder structure
    below ``base_dir`` is mirrored.
    """
    stem, ext = os.path.splitext(path)
    name = os.path.basename(stem) + REDACTED_SUFFIX + ext
    if output_dir is None:
        return os.path.join(os.path.dirname(path), name)
    rel_dir = os.path.relpath(os.path.dirname(path), base_dir) if base_dir else ""
    return os.path.normpath(os.path.join(output_dir, rel_dir, name))


# ---------------------------------------------------------------------------
# Single files
# ---------------------------------------------------------------------------
def read_text(path: str) -> str:
    """Plain text of a supported file (for scanning without writing)."""
    ext = os.path.splitext(path)[1].lower()
    if ext == ".txt":
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            return f.read()
    if ext == ".docx":
        return extract_full_docx_text(docx.Document(path))
    raise ValueError(f"Unsupported file type: {path}")


def scan_file(path: str, engine: Engine | None = None) -> dict:
    """Detect PII in a file without writing anything."""
    engine = engine or get_default_engine()
    entities = engine.detect(read_text(path))
    return {"path": path, "output": None, "text": "", "entities": [e.to_dict() for e in entities]}


def process_file(path: str, engine: Engine | None = None, output_path: str | None = None) -> dict:
    """Redact one file and write the redacted copy.

    Returns ``{"path", "output", "text", "entities"}``. For .txt, ``text`` is
    the redacted text; for .docx it is a short note about where it was saved.
    """
    engine = engine or get_default_engine()
    ext = os.path.splitext(path)[1].lower()
    output_path = output_path or output_path_for(path)
    if os.path.dirname(output_path):
        os.makedirs(os.path.dirname(output_path), exist_ok=True)

    if ext == ".txt":
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            content = f.read()
        result = engine.redact(content)
        with open(output_path, "w", encoding="utf-8") as f:
            f.write(result["text"])
        return {"path": path, "output": output_path, **result}

    if ext == ".docx":
        return redact_docx(path, engine, output_path)

    raise ValueError(f"Unsupported file type: {path}")


# ---------------------------------------------------------------------------
# Folders
# ---------------------------------------------------------------------------
def process_folder(folder: str, engine: Engine | None = None, output_dir: str | None = None,
                   on_progress=None, dry_run: bool = False, should_stop=None) -> list[dict]:
    """Redact every supported file under ``folder``.

    ``on_progress(done, total, result)`` is called after each file. A file that
    fails doesn't stop the run: its result has an ``error`` key instead.
    ``should_stop()``, if given, is checked before each file to allow cancelling.
    """
    engine = engine or get_default_engine()
    files = find_files(folder)
    results = []
    for i, path in enumerate(files):
        if should_stop and should_stop():
            break
        try:
            if dry_run:
                result = scan_file(path, engine)
            else:
                out = output_path_for(path, output_dir, folder) if output_dir else None
                result = process_file(path, engine, out)
        except Exception as exc:  # keep going on bad files
            result = {"path": path, "output": None, "text": "", "entities": [], "error": str(exc)}
        results.append(result)
        if on_progress:
            on_progress(i + 1, len(files), result)
    return results


# ---------------------------------------------------------------------------
# DOCX
# ---------------------------------------------------------------------------
def redact_docx(path: str, engine: Engine | None = None, output_path: str | None = None) -> dict:
    engine = engine or get_default_engine()
    doc = docx.Document(path)

    entities = [e.to_dict() for e in engine.detect(extract_full_docx_text(doc))]
    apply_entities_to_docx(doc, entities)
    scrub_docx_hidden_pii(doc, entities, engine)

    new_path = output_path or output_path_for(path)
    doc.save(new_path)

    return {"path": path, "output": new_path, "text": f"Saved DOCX: {new_path}", "entities": entities}


# Parts besides the body whose text can hold PII.
_EXTRA_TEXT_PARTS = ("/word/comments.xml", "/word/footnotes.xml", "/word/endnotes.xml")


class _XmlPartEditor:
    """Edit any part's XML, whether python-docx parsed it or kept it as bytes."""

    def __init__(self, part):
        self.part = part
        self.parsed = hasattr(part, "_element")
        self.root = part._element if self.parsed else parse_xml(part.blob)

    def save(self):
        if not self.parsed:
            from lxml import etree
            self.part._blob = etree.tostring(self.root, xml_declaration=True,
                                             encoding="UTF-8", standalone=True)


def _parts(doc, names=None):
    for part in doc.part.package.iter_parts():
        if names is None or str(part.partname) in names:
            yield part


def _extra_editors(doc):
    if not hasattr(doc, "_pii_extra_editors"):
        doc._pii_extra_editors = [_XmlPartEditor(p) for p in _parts(doc, _EXTRA_TEXT_PARTS)]
    return doc._pii_extra_editors


def _all_paragraphs(doc):
    yield from doc.paragraphs
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                yield from cell.paragraphs
    for section in doc.sections:
        yield from section.header.paragraphs
        yield from section.footer.paragraphs
    # comments, footnotes, endnotes
    for editor in _extra_editors(doc):
        for p in editor.root.iter(qn("w:p")):
            yield Paragraph(p, None)


_TEXT_TAGS = (qn("w:t"), qn("w:delText"))


def _tracked_change_text(paragraph) -> str:
    """Text inside tracked insertions and deletions, which paragraph.text skips."""
    parts = []
    for change in paragraph._p.iter(qn("w:ins"), qn("w:del")):
        text = "".join(el.text or "" for el in change.iter(*_TEXT_TAGS))
        if text:
            parts.append(text)
    return " ".join(parts)


def extract_full_docx_text(doc) -> str:
    lines = []
    for p in _all_paragraphs(doc):
        lines.append(p.text)
        tracked = _tracked_change_text(p)
        if tracked:
            lines.append(tracked)
    return "\n".join(lines)


def apply_entities_to_docx(doc, entities):
    # Longest values first, so "Jane Doe" is replaced before "Jane".
    entities = sorted(entities, key=lambda e: len(e.get("value", "")), reverse=True)
    for p in _all_paragraphs(doc):
        apply_entities_to_paragraph(p, entities)
        apply_entities_to_tracked_changes(p, entities)


def apply_entities_to_tracked_changes(paragraph, entities):
    """Redact the text of each tracked insertion (w:ins) and deletion (w:del).

    The change's text is redacted as a whole, so a value split across its runs
    is still found; the result goes in its first text element and the rest are
    emptied, keeping the change itself (and its formatting) in place.
    """
    for change in paragraph._p.iter(qn("w:ins"), qn("w:del")):
        elements = list(change.iter(*_TEXT_TAGS))
        original = "".join(el.text or "" for el in elements)
        if not original.strip():
            continue
        redacted = redact_string(original, entities)
        if redacted == original:
            continue
        elements[0].text = redacted
        for el in elements[1:]:
            el.text = ""
        if redacted != redacted.strip():
            elements[0].set("{http://www.w3.org/XML/1998/namespace}space", "preserve")


def redact_string(value: str, entities) -> str:
    """Replace known entity values in a string, then any regex matches."""
    for entity in entities:
        v = entity.get("value", "")
        if v:
            value = value.replace(v, f"[{entity.get('type', 'REDACTED')}]")
    for e in sorted(regex_entities(value), key=lambda e: e.start, reverse=True):
        value = value[:e.start] + f"[{e.type}]" + value[e.end:]
    return value


def redact_link_target(target: str, entities) -> str:
    """Redact a hyperlink address. mailto: and tel: links lose the whole address."""
    lower = target.lower()
    if lower.startswith("mailto:"):
        return "mailto:[EMAIL]"
    if lower.startswith(("tel:", "callto:", "sms:")):
        return target.split(":", 1)[0] + ":[PHONE]"
    decoded = unquote(target)
    redacted = redact_string(decoded, entities)
    return target if redacted == decoded else redacted


# Attributes that name a person: replaced with these values.
_PERSON_ATTRS = {"author": "Redacted", "initials": "", "userId": "", "providerId": ""}

_FIELD_LINK = re.compile(r'(HYPERLINK\s+")([^"]*)(")', re.IGNORECASE)


def _redact_field_code(code: str, entities) -> str:
    code = _FIELD_LINK.sub(lambda m: m.group(1) + redact_link_target(m.group(2), entities) + m.group(3), code)
    return redact_string(code, entities)


def scrub_docx_hidden_pii(doc, entities, engine: Engine | None = None):
    """Redact PII that isn't visible text: hyperlink addresses, field codes,
    document properties, and the author names on comments and tracked changes."""
    engine = engine or get_default_engine()

    for part in _parts(doc):
        # Hyperlink addresses (e.g. mailto:jane@example.com behind "Email me")
        for rel in part.rels.values():
            if rel.is_external and rel.reltype.endswith("/hyperlink"):
                rel._target = redact_link_target(rel._target, entities)

    word_parts = [p for p in _parts(doc) if str(p.partname).startswith("/word/")
                  and str(p.partname).endswith(".xml")]
    editors = {id(e.part): e for e in _extra_editors(doc)}
    for part in word_parts:
        editor = editors.get(id(part))
        if editor is None:
            try:
                editor = _XmlPartEditor(part)
            except Exception:  # not XML we can parse; leave it
                continue
        changed = False
        # Field codes: { HYPERLINK "mailto:..." } and simple fields
        for el in editor.root.iter(qn("w:instrText")):
            if el.text:
                new = _redact_field_code(el.text, entities)
                changed |= new != el.text
                el.text = new
        for el in editor.root.iter(qn("w:fldSimple")):
            instr = el.get(qn("w:instr"))
            if instr:
                new = _redact_field_code(instr, entities)
                changed |= new != instr
                el.set(qn("w:instr"), new)
        # Who wrote comments and tracked changes. Matched by local name, so
        # w:author and w15:author (word/people.xml) are both covered.
        for el in editor.root.iter():
            for attr, value in list(el.attrib.items()):
                name = attr.rsplit("}", 1)[-1]
                if name in _PERSON_ATTRS and value:
                    el.set(attr, _PERSON_ATTRS[name])
                    changed = True
        if changed or id(part) in editors:
            editor.save()

    scrub_docx_properties(doc, engine)


def scrub_docx_properties(doc, engine: Engine | None = None):
    """Clear author fields and redact the other document properties."""
    engine = engine or get_default_engine()
    props = doc.core_properties
    props.author = ""
    props.last_modified_by = ""
    for name in ("title", "subject", "keywords", "comments", "category",
                 "content_status", "identifier", "version", "language"):
        value = getattr(props, name) or ""
        if value.strip():
            setattr(props, name, engine.redact(value)["text"])

    # docProps/app.xml: Company and Manager
    for part in _parts(doc, ("/docProps/app.xml",)):
        editor = _XmlPartEditor(part)
        for el in editor.root.iter():
            if isinstance(el.tag, str) and el.tag.split("}")[-1] in ("Company", "Manager") and el.text:
                el.text = ""
        editor.save()

    # docProps/custom.xml: user-defined properties
    for part in _parts(doc, ("/docProps/custom.xml",)):
        editor = _XmlPartEditor(part)
        for el in editor.root.iter():
            if isinstance(el.tag, str) and el.tag.split("}")[-1] in ("lpwstr", "lpstr", "bstr") and el.text:
                el.text = engine.redact(el.text)["text"]
        editor.save()


def _find_spans(text, entities):
    """Non-overlapping (start, end, type) for every occurrence of each entity
    value in ``text``. Longer values are placed first."""
    taken = []
    for entity in sorted(entities, key=lambda e: len(e.get("value", "")), reverse=True):
        value = entity.get("value", "")
        if not value:
            continue
        start = text.find(value)
        while start >= 0:
            end = start + len(value)
            if all(end <= s or start >= e for s, e, _ in taken):
                taken.append((start, end, entity.get("type", "REDACTED")))
            start = text.find(value, start + 1)
    return sorted(taken)


def _redact_text_elements(elements, entities) -> bool:
    """Redact text spread over several w:t elements, editing each in place.

    A placeholder goes in the element where its value starts; the value's
    characters are removed from every element they cover. Runs, their
    formatting, and everything else in them (comment and footnote
    references, tabs, breaks, pictures) are left alone.
    Returns True if anything changed.
    """
    texts = [el.text or "" for el in elements]
    full = "".join(texts)
    spans = _find_spans(full, entities)
    if not spans:
        return False

    owner = []  # index of the element each character belongs to
    for k, t in enumerate(texts):
        owner.extend([k] * len(t))
    starts = {s: (e, label) for s, e, label in spans}

    new = [[] for _ in elements]
    i = 0
    while i < len(full):
        if i in starts:
            end, label = starts[i]
            new[owner[i]].append(f"[{label}]")
            i = end
            continue
        new[owner[i]].append(full[i])
        i += 1

    for el, parts in zip(elements, new):
        text = "".join(parts)
        if text != (el.text or ""):
            el.text = text
            if text != text.strip():
                el.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    return True


def apply_entities_to_paragraph(paragraph, entities):
    """Redact a paragraph's visible text (runs and hyperlinks) in place.

    Text inside tracked insertions is left to apply_entities_to_tracked_changes.
    """
    ins = qn("w:ins")
    elements = [t for t in paragraph._p.iter(qn("w:t"))
                if not any(True for _ in t.iterancestors(ins))]
    if elements:
        _redact_text_elements(elements, entities)
