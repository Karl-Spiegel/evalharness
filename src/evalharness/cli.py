"""Command-line entry point. Parses arguments, builds dependencies, calls the library."""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import IO

from evalharness.records import finalize
from evalharness.schema import CONTRACT, RECORD_SCHEMA, load_schema
from evalharness.verdict import RecordFileError, UnknownCriterionError, load_records, render


def run(argv: Sequence[str], stdout: IO[str], stderr: IO[str]) -> int:
    """Run the CLI against explicit streams; return the exit status. Tests call this."""
    parser = argparse.ArgumentParser(prog="evalharness")
    parser.description = "A record-first harness for LLM evals."
    commands = parser.add_subparsers(dest="command", required=True)
    verdict = commands.add_parser("verdict", help="compare two arms' record files in one line")
    verdict.add_argument("--a", type=Path, required=True, help="record JSONL file of arm A")
    verdict.add_argument("--b", type=Path, required=True, help="record JSONL file of arm B")
    verdict.add_argument("--label-a", default="A", help="label of arm A in the line")
    verdict.add_argument("--label-b", default="B", help="label of arm B in the line")
    verdict.add_argument(
        "--count",
        metavar="CRITERION",
        help="add a sign test over cases on the count of this criterion",
    )
    records = commands.add_parser("records", help="work on record files")
    actions = records.add_subparsers(dest="action", required=True)
    finalize_parser = actions.add_parser(
        "finalize", help="set overall from the criteria and validate each record"
    )
    finalize_parser.add_argument("--in", dest="source", type=Path, required=True)
    finalize_parser.add_argument("--out", dest="target", type=Path, required=True)
    schema_parser = commands.add_parser("schema", help="print a shipped contract schema")
    schema_parser.add_argument("name", choices=["record", "coverage"])
    args = parser.parse_args(argv)
    if args.command == "schema":
        stdout.write((CONTRACT / f"{args.name}.schema.json").read_text(encoding="utf-8"))
        return 0
    schema = load_schema(RECORD_SCHEMA)
    if args.command == "records":
        try:
            finalize(args.source, args.target, schema)
        except RecordFileError as e:
            stderr.write(f"error: {e}\n")
            return 2
        return 0
    try:
        a = load_records(args.a, schema)
        b = load_records(args.b, schema)
        line = render(a, b, args.label_a, args.label_b, args.count)
    except (RecordFileError, UnknownCriterionError) as e:
        stderr.write(f"error: {e}\n")
        return 2
    stdout.write(line + "\n")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """Console-script entry: real streams, real argv."""
    return run(sys.argv[1:] if argv is None else argv, sys.stdout, sys.stderr)


if __name__ == "__main__":
    sys.exit(main())
