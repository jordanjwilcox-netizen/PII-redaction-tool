"""Runs the real openai/privacy-filter model. Opt in with RUN_MODEL_TESTS=1.

The first run downloads the model from Hugging Face.
"""
import os

import pytest

from file_ops import process_file

pytestmark = [
    pytest.mark.model,
    pytest.mark.skipif(os.environ.get("RUN_MODEL_TESTS") != "1", reason="set RUN_MODEL_TESTS=1 to run"),
]


def test_real_model_txt(tmp_path):
    src = tmp_path / "intake.txt"
    src.write_text(
        "Patient Rosalind Okafor called about her claim.\n"
        "Email: jane.doe@example.com\nPhone: 212-555-0147\nSSN: 900-12-3456\n",
        encoding="utf-8",
    )

    process_file(str(src))

    redacted = (tmp_path / "intake_redacted.txt").read_text(encoding="utf-8")
    for value in ["jane.doe@example.com", "212-555-0147", "900-12-3456", "Rosalind", "Okafor"]:
        assert value not in redacted, f"{value!r} left in output"
