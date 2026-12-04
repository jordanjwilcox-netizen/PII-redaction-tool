# Privacy Redaction Tool

A desktop app that removes personal information (PII) from documents on your
own computer. It is built on [OpenAI Privacy Filter](https://huggingface.co/openai/privacy-filter),
an AI model that runs locally, so your files are never uploaded anywhere.

![Screenshot of the app](<UI Screenshot.PNG>)

## Features

- Finds and redacts these kinds of information:
  - names (`private_person`)
  - email addresses (`private_email`)
  - phone numbers (`private_phone`)
  - street addresses (`private_address`)
  - dates, including birthdays (`private_date`)
  - web links (`private_url`)
  - account numbers (`account_number`) and Social Security numbers (`SSN`)
  - secrets such as passwords and API keys (`secret`)
- Uses the AI model plus simple pattern matching (regex) as a backup for emails,
  phone numbers and SSNs
- Supports .txt and .docx files, one at a time or a whole folder
- Keeps Word formatting, and covers tables, headers and footers
- Also scrubs hidden Word PII: link addresses (mailto:), field codes, comments,
  footnotes, tracked changes, comment and tracked-change authors, and document
  properties (Author, Company...)
- Long documents are scanned in overlapping chunks, so nothing past the model's
  input limit is skipped
- The app lists everything it found, with a confidence score

## Install (Windows)

You need [Python](https://www.python.org/downloads/) 3.10 or newer (3.12 is a
safe choice). Open a terminal (for example in VS Code) in the project folder and run:

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

On macOS or Linux, activate with `source .venv/bin/activate` instead.
Activate the `.venv` each time you open a new terminal.

### First run downloads the model

The first time you redact with the AI model, it is downloaded from Hugging Face.
This needs an internet connection and can take several minutes. After that it
is cached on your computer and works offline.

### Using an NVIDIA graphics card (optional)

`pip install -r requirements.txt` installs the CPU-only version of PyTorch,
which works on any computer but is slower. To use an NVIDIA GPU, install the
CUDA version of PyTorch using the command that [pytorch.org](https://pytorch.org/get-started/locally/)
gives you for your system. The app uses the GPU automatically when it finds one.

## Run the app

```powershell
python app.py
```

Click **Open File** or **Open Folder**. The app processes files in the
background, so the window stays responsive on large folders. **Cancel** stops a
folder run after the current file.

### What you get

A redacted copy is saved **next to each original**, with `_redacted` added to
the name (`notes.txt` becomes `notes_redacted.txt`). Originals are never
changed. Each item that was removed is replaced with a tag naming its type,
for example:

```
Call [private_person] at [private_phone]. SSN: [SSN].
```

Earlier `_redacted` files are skipped when you scan a folder again.

## Command line

```bash
python cli.py notes.txt                  # writes notes_redacted.txt next to it
python cli.py contracts/ -o redacted/    # whole folder, structure mirrored into redacted/
python cli.py contracts/ --dry-run       # report what would be redacted, write nothing
python cli.py report.docx --json         # JSON report on stdout (add --show-values for the values)
python cli.py notes.txt --regex-only     # skip the AI model: fast, no torch needed, emails/phones/SSNs only
```

Other options:

- `--model ID_OR_PATH`: use a different model, or a local copy of one
- `--device cpu` or `--device cuda`: choose where the model runs (default: automatic)
- `-q` / `--quiet`: only print errors and the summary
- `-v` / `--verbose`: detailed logging

Exit status is 0 on success, 1 if any file failed, 2 on bad arguments.

## Known limitations

- Only .txt and .docx files are supported for now (no PDF or Excel).
- The AI model is very good but not perfect. It can occasionally miss a name,
  especially in long, repetitive text. **Always spot-check the redacted copy
  before sharing it.**
- All dates are redacted, not only birthdays.
- In Word files, a value split between normal text and a tracked change, or
  text inside a table nested within another table, may be missed.

## Planned features

- Excel support
- PDF redaction, including OCR for scanned PDFs
- Turn individual PII types on or off in the app
- Redact only birthdays instead of all dates

## Project layout

- `engine.py`: detection and redaction (`Engine`), no UI code. The model loads on first use.
- `file_ops.py`: .txt/.docx and folder processing, with progress callbacks.
- `cli.py`: command line.
- `app.py`: customtkinter desktop UI.
- `tests/`: `pip install -r requirements-dev.txt`, then `python -m pytest` (no model download needed).

## License

This project is under the MIT License (see [LICENSE](LICENSE)). The OpenAI Privacy
Filter model is released under the Apache 2.0 license.
