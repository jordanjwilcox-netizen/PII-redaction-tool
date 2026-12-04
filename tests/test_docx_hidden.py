import zipfile

import docx
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

from engine import Engine
from file_ops import process_file, redact_link_target

ENGINE = Engine(use_model=False)


def _add_hyperlink(paragraph, url, text):
    r_id = paragraph.part.relate_to(url, RT.HYPERLINK, is_external=True)
    link = OxmlElement("w:hyperlink")
    link.set(qn("r:id"), r_id)
    run = OxmlElement("w:r")
    t = OxmlElement("w:t")
    t.text = text
    run.append(t)
    link.append(run)
    paragraph._p.append(link)


def _add_field(paragraph, code, shown):
    def r(child):
        run = OxmlElement("w:r")
        run.append(child)
        paragraph._p.append(run)
    begin = OxmlElement("w:fldChar"); begin.set(qn("w:fldCharType"), "begin"); r(begin)
    instr = OxmlElement("w:instrText"); instr.text = code; r(instr)
    sep = OxmlElement("w:fldChar"); sep.set(qn("w:fldCharType"), "separate"); r(sep)
    t = OxmlElement("w:t"); t.text = shown; r(t)
    end = OxmlElement("w:fldChar"); end.set(qn("w:fldCharType"), "end"); r(end)


def _all_xml(path):
    with zipfile.ZipFile(path) as z:
        return "\n".join(z.read(n).decode("utf-8", "ignore") for n in z.namelist()
                         if n.endswith((".xml", ".rels")))


def test_hidden_docx_pii_is_removed(tmp_path):
    d = docx.Document()
    p = d.add_paragraph("Reach me here: ")
    _add_hyperlink(p, "mailto:jane.doe@example.com", "Email me")
    p2 = d.add_paragraph("Or ")
    _add_field(p2, ' HYPERLINK "mailto:jane.doe@example.com" ', "this link")
    p3 = d.add_paragraph("Call 555-123-4567")
    d.add_comment(p3.runs, text="Ask about 123-45-6789", author="Jane Doe", initials="JD")
    d.core_properties.author = "Jane Doe"
    d.core_properties.last_modified_by = "Jane Doe"
    d.core_properties.title = "Letter for jane.doe@example.com"
    src = tmp_path / "in.docx"
    d.save(src)

    out = process_file(str(src), ENGINE)["output"]
    xml = _all_xml(out)
    assert "jane.doe@example.com" not in xml
    assert "Jane Doe" not in xml
    assert "123-45-6789" not in xml
    assert "555-123-4567" not in xml
    assert "mailto:[EMAIL]" in xml

    r = docx.Document(out)
    assert r.core_properties.author == ""
    assert r.core_properties.title == "Letter for [EMAIL]"
    assert r.paragraphs[2].text == "Call [PHONE]"


def test_redact_link_target():
    assert redact_link_target("mailto:a@b.com?subject=hi", []) == "mailto:[EMAIL]"
    assert redact_link_target("tel:+15551234567", []) == "tel:[PHONE]"
    assert redact_link_target("https://example.com/", []) == "https://example.com/"
    assert redact_link_target("https://x.com/u?e=a%40b.com", []) == "https://x.com/u?e=[EMAIL]"


W15 = "http://schemas.microsoft.com/office/word/2012/wordml"
PEOPLE_XML = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    f'<w15:people xmlns:w15="{W15}">'
    '<w15:person w15:author="Sam Rivera">'
    '<w15:presenceInfo w15:providerId="AD" w15:userId="S::sam.rivera@example.com::abc"/>'
    '</w15:person></w15:people>'
).encode()


def _tracked(paragraph, kind, text, split=False):
    """Append a tracked insertion or deletion by 'Sam Rivera'."""
    change = OxmlElement(f"w:{kind}")
    change.set(qn("w:id"), str(len(paragraph._p)))
    change.set(qn("w:author"), "Sam Rivera")
    change.set(qn("w:date"), "2026-12-01T10:00:00Z")
    pieces = [text[:5], text[5:]] if split else [text]
    for piece in pieces:
        run = OxmlElement("w:r")
        t = OxmlElement("w:t" if kind == "ins" else "w:delText")
        t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
        t.text = piece
        run.append(t)
        change.append(run)
    paragraph._p.append(change)


def test_tracked_changes_and_people_part_are_redacted(tmp_path):
    from docx.opc.packuri import PackURI
    from docx.opc.part import Part

    d = docx.Document()
    p = d.add_paragraph("Notes: ")
    # Split across two runs inside the insertion, to check it's redacted as a whole
    _tracked(p, "ins", "call 555-987-6543 or kim.lee@example.com", split=True)
    _tracked(p, "del", "old SSN 123-45-6789")
    people = Part(PackURI("/word/people.xml"),
                  "application/vnd.openxmlformats-officedocument.wordprocessingml.people+xml",
                  PEOPLE_XML, d.part.package)
    d.part.relate_to(people, "http://schemas.microsoft.com/office/2011/relationships/people")
    src = tmp_path / "tracked.docx"
    d.save(src)
    assert "555-987-6543" in _all_xml(src) and "Sam Rivera" in _all_xml(src)

    out = process_file(str(src), ENGINE)["output"]
    xml = _all_xml(out)
    for secret in ("555-987-6543", "987-6543", "kim.lee@example.com", "123-45-6789",
                   "Sam Rivera", "sam.rivera@example.com"):
        assert secret not in xml, secret
    assert "[PHONE]" in xml and "[EMAIL]" in xml and "[SSN]" in xml
    with zipfile.ZipFile(out) as z:
        assert 'w15:author="Redacted"' in z.read("word/people.xml").decode()
    # Still a valid document with the tracked changes in place
    r = docx.Document(out)
    assert r.element.body.find(".//" + qn("w:ins")) is not None
    assert r.element.body.find(".//" + qn("w:del")) is not None


def test_comment_and_footnote_anchors_survive_redaction(tmp_path):
    d = docx.Document()
    p = d.add_paragraph()
    p.add_run("Call Jo at 555-")
    bold = p.add_run("123-4567")  # value split across two runs
    bold.bold = True
    p.add_run(" today.")
    d.add_comment(p.runs, text="check this", author="Reviewer")
    # footnote reference run, as Word writes it
    ref_run = OxmlElement("w:r")
    ref = OxmlElement("w:footnoteReference")
    ref.set(qn("w:id"), "1")
    ref_run.append(ref)
    p._p.append(ref_run)
    tab_run = p.add_run("after tab jo@example.com")
    tab_run._r.insert(0, OxmlElement("w:tab"))
    src = tmp_path / "anchors.docx"
    d.save(src)

    out = process_file(str(src), ENGINE)["output"]
    r = docx.Document(out)
    body = r.paragraphs[0]._p
    assert r.paragraphs[0].text == "Call Jo at [PHONE] today.\tafter tab [EMAIL]"
    for tag in ("w:commentRangeStart", "w:commentRangeEnd", "w:commentReference",
                "w:footnoteReference", "w:tab"):
        assert body.find(".//" + qn(tag)) is not None, tag
    assert len(list(r.comments)) == 1
    # untouched runs keep their formatting; the placeholder sits in the run where the value started
    runs = r.paragraphs[0].runs
    assert runs[0].text == "Call Jo at [PHONE]"
    assert runs[1].bold and runs[1].text == ""
