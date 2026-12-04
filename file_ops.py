"""File and folder processing on top of the engine. No UI code here.

Every function takes an optional ``engine``; when omitted the shared default
engine (model + regex) is used.
"""

from __future__ import annotations

import os

import docx

from engine import Engine, get_default_engine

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

    new_path = output_path or output_path_for(path)
    doc.save(new_path)

    return {"path": path, "output": new_path, "text": f"Saved DOCX: {new_path}", "entities": entities}


def _all_paragraphs(doc):
    yield from doc.paragraphs
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                yield from cell.paragraphs
    for section in doc.sections:
        yield from section.header.paragraphs
        yield from section.footer.paragraphs


def extract_full_docx_text(doc) -> str:
    return "\n".join(p.text for p in _all_paragraphs(doc))


def apply_entities_to_docx(doc, entities):
    # Longest values first, so "Jane Doe" is replaced before "Jane".
    entities = sorted(entities, key=lambda e: len(e.get("value", "")), reverse=True)
    for p in _all_paragraphs(doc):
        apply_entities_to_paragraph(p, entities)


def apply_entities_to_paragraph(paragraph, entities):
    if not paragraph.text.strip():
        return

    original = paragraph.text
    redacted = original

    for entity in entities:
        entity_type = entity.get("type", "REDACTED")
        value = entity.get("value", "")

        if value:
            redacted = redacted.replace(value, f"[{entity_type}]")

    if redacted == original:
        return

    # Clear normal runs
    for run in paragraph.runs:
        run.text = ""

    # Clear visible text inside Word hyperlink XML
    for hyperlink in paragraph._p.findall(".//w:hyperlink", paragraph._p.nsmap):
        for r in hyperlink.findall(".//w:r", paragraph._p.nsmap):
            for t in r.findall(".//w:t", paragraph._p.nsmap):
                t.text = ""

    # Put final redacted paragraph text back once
    if paragraph.runs:
        paragraph.runs[0].text = redacted
    else:
        paragraph.add_run(redacted)
