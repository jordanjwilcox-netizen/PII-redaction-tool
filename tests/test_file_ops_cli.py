import json
import os

import docx
import pytest

import cli
from engine import Engine
from file_ops import find_files, output_path_for, process_file, process_folder

ENGINE = Engine(use_model=False)
PII = "Contact jo@example.com or 555-123-4567."


@pytest.fixture
def tree(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "a.txt").write_text(PII)
    (tmp_path / "sub" / "b.txt").write_text("SSN 123-45-6789")
    (tmp_path / "a_redacted.txt").write_text("old output")
    (tmp_path / "skip.pdf").write_text("x")
    d = docx.Document()
    d.add_paragraph(PII)
    d.save(tmp_path / "sub" / "c.docx")
    return tmp_path


def test_find_files_skips_outputs_and_unsupported(tree):
    names = [os.path.relpath(p, tree) for p in find_files(str(tree))]
    assert names == ["a.txt", os.path.join("sub", "b.txt"), os.path.join("sub", "c.docx")]


def test_output_path_mirrors_structure(tree):
    p = str(tree / "sub" / "b.txt")
    assert output_path_for(p) == str(tree / "sub" / "b_redacted.txt")
    assert output_path_for(p, "/out", str(tree)) == os.path.normpath("/out/sub/b_redacted.txt")


def test_process_txt_and_docx(tree):
    r = process_file(str(tree / "a.txt"), ENGINE)
    assert open(r["output"]).read() == "Contact [EMAIL] or [PHONE]."
    r = process_file(str(tree / "sub" / "c.docx"), ENGINE)
    assert docx.Document(r["output"]).paragraphs[0].text == "Contact [EMAIL] or [PHONE]."


def test_process_folder_progress_errors_and_cancel(tree, monkeypatch):
    seen = []
    results = process_folder(str(tree), ENGINE, output_dir=str(tree / "out"),
                             on_progress=lambda d, t, r: seen.append((d, t)))
    assert seen == [(1, 3), (2, 3), (3, 3)]
    assert (tree / "out" / "sub" / "b_redacted.txt").read_text() == "SSN [SSN]"
    assert all("error" not in r for r in results)

    (tree / "sub" / "bad.docx").write_text("not a docx")
    results = process_folder(str(tree), ENGINE, dry_run=True)
    assert sum("error" in r for r in results) == 1

    calls = iter([False, True])
    results = process_folder(str(tree), ENGINE, dry_run=True, should_stop=lambda: next(calls))
    assert len(results) == 1


def test_cli_dry_run_json_writes_nothing(tree, capsys):
    code = cli.main([str(tree), "--regex-only", "--dry-run", "--json"])
    assert code == 0
    report = json.loads(capsys.readouterr().out)
    assert report["summary"] == {"files": 3, "failed": 0, "entities": 5, "dry_run": True}
    assert "value" not in report["files"][0]["entities"][0]
    assert not (tree / "sub" / "b_redacted.txt").exists()


def test_cli_redacts_to_output_dir(tree, capsys):
    code = cli.main([str(tree / "a.txt"), str(tree / "sub"), "--regex-only", "-o", str(tree / "out")])
    assert code == 0
    assert (tree / "out" / "a_redacted.txt").read_text() == "Contact [EMAIL] or [PHONE]."
    assert (tree / "out" / "b_redacted.txt").exists()
    assert "3 file(s), 5 item(s) found, 0 failed." in capsys.readouterr().out


def test_cli_errors(tree, capsys):
    assert cli.main([str(tree / "nope.txt"), "--regex-only"]) == 2
    assert cli.main([str(tree / "skip.pdf"), "--regex-only"]) == 1
