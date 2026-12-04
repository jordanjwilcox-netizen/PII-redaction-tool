"""Command line for the redaction engine.

Examples::

    python cli.py notes.txt                    # writes notes_redacted.txt next to it
    python cli.py contracts/ -o redacted/      # whole folder, mirrored into redacted/
    python cli.py contracts/ --dry-run         # list what would be redacted, write nothing
    python cli.py report.docx --json           # machine-readable report on stdout
    python cli.py notes.txt --regex-only       # skip the AI model (fast, no torch)

Exit status: 0 on success, 1 if any file failed, 2 on bad arguments.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys

from engine import DEFAULT_MODEL_ID, Engine
from file_ops import is_supported, output_path_for, process_file, process_folder, scan_file


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="pii-redact",
        description="Redact PII (names, emails, phones, SSNs...) from .txt and .docx files.",
    )
    p.add_argument("inputs", nargs="+", metavar="PATH", help="files or folders to redact")
    p.add_argument("-o", "--output-dir", help="write redacted copies here instead of next to the originals")
    p.add_argument("-n", "--dry-run", action="store_true", help="detect and report only; write no files")
    p.add_argument("--json", action="store_true", help="print a JSON report to stdout")
    p.add_argument("--show-values", action="store_true", help="include the detected values in the report")
    p.add_argument("--regex-only", action="store_true", help="use only the regex patterns, not the AI model")
    p.add_argument("--model", default=DEFAULT_MODEL_ID, help=f"model id or local path (default: {DEFAULT_MODEL_ID})")
    p.add_argument("--device", help="torch device, e.g. cpu or cuda (default: auto)")
    p.add_argument("-q", "--quiet", action="store_true", help="only print errors and the summary")
    p.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    return p


def _summarize(entities) -> str:
    counts = {}
    for e in entities:
        counts[e["type"]] = counts.get(e["type"], 0) + 1
    return ", ".join(f"{k} x{v}" for k, v in sorted(counts.items())) or "nothing found"


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.WARNING,
                        format="%(levelname)s %(name)s: %(message)s")

    missing = [p for p in args.inputs if not os.path.exists(p)]
    if missing:
        print(f"error: not found: {', '.join(missing)}", file=sys.stderr)
        return 2

    engine = Engine(model_id=args.model, use_model=not args.regex_only, device=args.device)
    human = not args.json
    results = []

    def report(result):
        results.append(result)
        if not human or args.quiet and "error" not in result:
            return
        if "error" in result:
            print(f"FAILED  {result['path']}: {result['error']}", file=sys.stderr)
            return
        target = "(dry run)" if args.dry_run else f"-> {result['output']}"
        print(f"{result['path']} {target}  [{_summarize(result['entities'])}]")
        if args.show_values:
            for e in result["entities"]:
                print(f"    {e['type']:<16} {e['value']!r} ({e['confidence']})")

    for path in args.inputs:
        if os.path.isdir(path):
            process_folder(path, engine, output_dir=args.output_dir, dry_run=args.dry_run,
                           on_progress=lambda done, total, r: report(r))
            continue
        if not is_supported(path):
            report({"path": path, "output": None, "text": "", "entities": [],
                    "error": "unsupported file type (expected .txt or .docx)"})
            continue
        try:
            if args.dry_run:
                result = scan_file(path, engine)
            else:
                out = output_path_for(path, args.output_dir) if args.output_dir else None
                result = process_file(path, engine, out)
        except Exception as exc:
            result = {"path": path, "output": None, "text": "", "entities": [], "error": str(exc)}
        report(result)

    failed = [r for r in results if "error" in r]
    total_entities = sum(len(r["entities"]) for r in results)

    if args.json:
        payload = {
            "files": [
                {
                    "path": r["path"],
                    "output": r.get("output"),
                    "error": r.get("error"),
                    "entities": [
                        e if args.show_values else {k: v for k, v in e.items() if k != "value"}
                        for e in r["entities"]
                    ],
                }
                for r in results
            ],
            "summary": {"files": len(results), "failed": len(failed), "entities": total_entities,
                        "dry_run": args.dry_run},
        }
        json.dump(payload, sys.stdout, indent=2)
        print()
    else:
        print(f"\n{len(results)} file(s), {total_entities} item(s) found, {len(failed)} failed.")

    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
