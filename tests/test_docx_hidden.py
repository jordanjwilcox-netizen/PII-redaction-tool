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
