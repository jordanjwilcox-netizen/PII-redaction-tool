# Privacy Redaction Tool

A local AI-powered privacy redaction desktop app built on OpenAI Privacy Filter

## Features
- Redacts emails, phone numbers, SSNs
- Supports .txt and .docx files
- Preserves Word formatting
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

## Tests

```bash
pip install -r requirements-dev.txt
pytest
```

The default suite swaps the model for a small stub, so it runs offline in seconds. It feeds synthetic PII through the tool and checks the `_redacted.txt` and `_redacted.docx` files it writes, including headers, footers, tables and hyperlinks. To also run the real `openai/privacy-filter` model (downloaded on first run):

```bash
RUN_MODEL_TESTS=1 pytest
```

Folder mode skips files that already end in `_redacted`, so running it twice does not create `_redacted_redacted` copies.
