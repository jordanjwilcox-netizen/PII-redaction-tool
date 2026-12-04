# Privacy Redaction Tool

A local AI-powered privacy redaction desktop app built on OpenAI Privacy Filter

## Features
- Redacts emails, phone numbers, SSNs
- Supports .txt and .docx files
- Preserves Word formatting
- Also scrubs hidden Word PII: link addresses (mailto:), field codes, comments, footnotes, tracked-change and comment authors, and document properties (Author, Company...)
- Long documents are scanned in overlapping chunks, so nothing past the model's input limit is skipped
- Detects PII using AI + regex fallback
- Allows for single file and fodler level redaction
- UI lists data identified with confidence score 

## Planned Features
- DOB redaction
- Excel support
- PDF OCR redaction
- UI toggle controls

## Run

```bash
pip install -r requirements.txt
python app.py
```

The app processes files on a background thread, so the window stays responsive
on large folders. A Cancel button stops a folder run after the current file.

## Command line

```bash
python cli.py notes.txt                  # writes notes_redacted.txt next to it
python cli.py contracts/ -o redacted/    # whole folder, structure mirrored into redacted/
python cli.py contracts/ --dry-run       # report what would be redacted, write nothing
python cli.py report.docx --json         # JSON report on stdout (add --show-values for the values)
python cli.py notes.txt --regex-only     # skip the AI model: fast, no torch needed
```

Exit status is 0 on success, 1 if any file failed, 2 on bad arguments.
Earlier `*_redacted.*` outputs are skipped when scanning folders.

## Layout

- `engine.py`: detection and redaction (`Engine`), no UI code. The model loads on first use.
- `file_ops.py`: .txt/.docx and folder processing, with progress callbacks.
- `cli.py`: command line.
- `app.py`: customtkinter desktop UI.
- `tests/`: `pip install -r requirements-dev.txt`, then `python -m pytest` (no model download needed).
