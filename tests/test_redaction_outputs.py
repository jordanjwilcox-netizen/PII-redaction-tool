"""End-to-end checks on the files the tool writes.

All PII below is synthetic: example.com addresses, 555-01xx phone numbers
(reserved for fiction) and SSNs in the never-issued 9xx range.
"""
import os
import zipfile

import docx
import pytest
from docx.opc.constants import RELATIONSHIP_TYPE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

from file_ops import find_files, process_file, process_folder

EMAIL = "jane.doe@example.com"
PHONE = "212-555-0147"
SSN = "900-12-3456"
PERSON = "Rosalind"

PII_VALUES = [EMAIL, PHONE, SSN]


def read_docx_xml(path):
    """Every XML part of a .docx (body, headers, footers, rels) as one string."""
    with zipfile.ZipFile(path) as z:
        return "\n".join(
            z.read(name).decode("utf-8")
            for name in z.namelist()
            if name.endswith(".xml") or name.endswith(".rels")
        )


def assert_no_pii(content, values):
    leaked = [v for v in values if v in content]
    assert not leaked, f"PII left in output: {leaked}"


def add_hyperlink(paragraph, url, text):
    part = paragraph.part
    r_id = part.relate_to(url, RELATIONSHIP_TYPE.HYPERLINK, is_external=True)
    link = OxmlElement("w:hyperlink")
    link.set(qn("r:id"), r_id)
    run = OxmlElement("w:r")
    t = OxmlElement("w:t")
    t.text = text
    run.append(t)
    link.append(run)
    paragraph._p.append(link)


# -----------------------------
# TXT
# -----------------------------
def test_txt_output_has_no_pii(tmp_path, fake_model):
    src = tmp_path / "intake.txt"
    original = (
        "Caller asked about a claim.\n"
        f"Email: {EMAIL}\n"
        f"Phone: {PHONE}\n"
        f"SSN: {SSN}\n"
        "Follow up next Tuesday.\n"
    )
    src.write_text(original, encoding="utf-8")

    process_file(str(src))

    out = tmp_path / "intake_redacted.txt"
    assert out.exists()
    redacted = out.read_text(encoding="utf-8")

    assert_no_pii(redacted, PII_VALUES)
    for tag in ("[EMAIL]", "[PHONE]", "[SSN]"):
        assert tag in redacted
    # Non-PII text is kept, and the source file is untouched.
    assert "Caller asked about a claim." in redacted
    assert "Follow up next Tuesday." in redacted
    assert src.read_text(encoding="utf-8") == original


def test_txt_without_pii_is_unchanged(tmp_path, fake_model):
    src = tmp_path / "notes.txt"
    src.write_text("Nothing sensitive here.\nJust a grocery list.\n", encoding="utf-8")

    process_file(str(src))

    assert (tmp_path / "notes_redacted.txt").read_text(encoding="utf-8") == src.read_text(encoding="utf-8")


# Names come only from the model. Both tests below fail on the current
# engine and should pass once the fix on the "names and dates" branch lands
# (redacting by character offsets, with BIOES S-/E- labels handled).
# Not strict, so that merge doesn't break the suite: remove the markers then.
@pytest.mark.xfail(strict=False, reason="Known bug: single-token S- entities are ignored.")
def test_txt_single_word_name_from_model(tmp_path, fake_model):
    fake_model(PERSON)
    src = tmp_path / "note.txt"
    src.write_text(f"Patient {PERSON} called about her claim.\n", encoding="utf-8")

    process_file(str(src))

    assert_no_pii((tmp_path / "note_redacted.txt").read_text(encoding="utf-8"), [PERSON])


@pytest.mark.xfail(
    strict=False,
    reason="Known bug: engine.py joins model tokens without spaces, so a "
    "multi-word name becomes 'MariaGonzalez' and never matches the text.",
)
def test_txt_multi_word_name_from_model(tmp_path, fake_model):
    fake_model("Maria", "Gonzalez")
    src = tmp_path / "letter.txt"
    src.write_text("Dear Maria Gonzalez, thanks for writing.\n", encoding="utf-8")

    process_file(str(src))

    redacted = (tmp_path / "letter_redacted.txt").read_text(encoding="utf-8")
    assert_no_pii(redacted, ["Maria", "Gonzalez"])
    assert redacted.startswith("Dear [") and redacted.endswith("], thanks for writing.\n")


# -----------------------------
# DOCX
# -----------------------------
@pytest.fixture
def sample_docx(tmp_path):
    d = docx.Document()

    title = d.add_paragraph()
    title.add_run("Quarterly Report").bold = True

    d.add_paragraph(f"Contact the office at {EMAIL} or {PHONE}.")

    table = d.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "SSN"
    table.cell(0, 1).text = SSN
    table.cell(1, 0).text = "Phone"
    table.cell(1, 1).text = PHONE

    linked = d.add_paragraph("Email link: ")
    add_hyperlink(linked, f"mailto:{EMAIL}", EMAIL)

    section = d.sections[0]
    section.header.paragraphs[0].text = f"Prepared by {EMAIL}"
    section.footer.paragraphs[0].text = f"Questions? Call {PHONE}"

    path = tmp_path / "report.docx"
    d.save(path)
    return path


def test_docx_output_has_no_pii(sample_docx, fake_model):
    process_file(str(sample_docx))

    out = sample_docx.with_name("report_redacted.docx")
    assert out.exists()

    # Check the raw XML of every part, so text hidden in headers, footers,
    # tables or hyperlinks cannot slip through.
    xml = read_docx_xml(out)
    assert_no_pii(xml.replace(f"mailto:{EMAIL}", ""), PII_VALUES)

    d = docx.Document(out)
    body = "\n".join(p.text for p in d.paragraphs)
    assert "Contact the office at [EMAIL] or [PHONE]." in body
    assert d.tables[0].cell(0, 1).text == "[SSN]"
    assert d.tables[0].cell(1, 1).text == "[PHONE]"
    assert d.sections[0].header.paragraphs[0].text == "Prepared by [EMAIL]"
    assert d.sections[0].footer.paragraphs[0].text == "Questions? Call [PHONE]"


def test_docx_keeps_formatting_of_untouched_paragraphs(sample_docx, fake_model):
    process_file(str(sample_docx))

    d = docx.Document(sample_docx.with_name("report_redacted.docx"))
    title = d.paragraphs[0]
    assert title.text == "Quarterly Report"
    assert title.runs[0].bold is True


@pytest.mark.xfail(
    strict=True,
    reason="Known gap: the hyperlink's visible text is redacted but its "
    "mailto: target in document.xml.rels still holds the address.",
)
def test_docx_hyperlink_target_is_redacted(sample_docx, fake_model):
    process_file(str(sample_docx))

    assert_no_pii(read_docx_xml(sample_docx.with_name("report_redacted.docx")), [EMAIL])


# -----------------------------
# FOLDERS
# -----------------------------
def make_folder(tmp_path, fake_model):
    (tmp_path / "a.txt").write_text(f"Email {EMAIL}\n", encoding="utf-8")
    (tmp_path / "a_redacted.txt").write_text("output from an earlier run\n", encoding="utf-8")
    (tmp_path / "~$report.docx").write_bytes(b"Word lock file")
    sub = tmp_path / "sub"
    sub.mkdir()
    d = docx.Document()
    d.add_paragraph(f"SSN {SSN}")
    d.save(sub / "b.docx")
    d.save(sub / "b_redacted.docx")
    (tmp_path / "skip.pdf").write_bytes(b"%PDF-1.4")


def test_find_files_skips_redacted_outputs(tmp_path, fake_model):
    make_folder(tmp_path, fake_model)

    found = sorted(os.path.relpath(f, tmp_path) for f in find_files(str(tmp_path)))

    assert found == ["a.txt", os.path.join("sub", "b.docx")]


def test_process_folder_twice_makes_no_double_redacted_files(tmp_path, fake_model):
    make_folder(tmp_path, fake_model)

    assert process_folder(str(tmp_path)) == 2
    assert process_folder(str(tmp_path)) == 2

    names = {p.name for p in tmp_path.rglob("*")}
    assert not any("_redacted_redacted" in n for n in names)
    assert_no_pii((tmp_path / "a_redacted.txt").read_text(encoding="utf-8"), [EMAIL])
    assert_no_pii(read_docx_xml(tmp_path / "sub" / "b_redacted.docx"), [SSN])
