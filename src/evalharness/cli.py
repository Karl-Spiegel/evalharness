"""Command-line entry point. Parses arguments, builds dependencies, calls the library."""

import argparse
import contextlib
import signal
import sys
import threading
from collections.abc import Iterator, Sequence
from pathlib import Path
from types import FrameType
from typing import IO

from evalharness.cases import CaseSetError, load_cases, load_judge
from evalharness.judge import JudgeError, judge_file
from evalharness.records import finalize
from evalharness.runner import Interrupted, start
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
    run_parser = commands.add_parser("run", help="run a case set against each arm; write records")
    run_parser.add_argument("--cases", type=Path, required=True, help="the case set folder")
    run_parser.add_argument("--arms", type=Path, required=True, help="the arm file (JSON)")
    run_parser.add_argument("--out", type=Path, required=True, help="the output folder")
    run_parser.add_argument("--timeout", type=float, required=True, help="seconds for each run")
    run_parser.add_argument("--repeats", type=int, default=1, help="runs of each case and arm")
    run_parser.add_argument("--jobs", type=int, default=1, help="runs at the same time")
    _add_judge(commands)
    schema_parser = commands.add_parser("schema", help="print a shipped contract schema")
    schema_parser.add_argument("name", choices=["record", "coverage"])
    args = parser.parse_args(argv)
    if args.command in {"run", "judge"}:
        return (_run if args.command == "run" else _judge)(args, stdout, stderr)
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


def _run(args: argparse.Namespace, stdout: IO[str], stderr: IO[str]) -> int:
    """Run the `run` command: 0 when each arm ran every case, 1 when one did not, 2 on refusal."""
    if args.repeats < 1 or args.jobs < 1 or args.timeout <= 0:
        stderr.write("error: --repeats and --jobs must be at least 1, --timeout above 0\n")
        return 2
    try:
        with _signals():
            plan, results, crashes = start(
                args.cases,
                args.arms,
                args.out,
                repeats=args.repeats,
                jobs=args.jobs,
                timeout_s=args.timeout,
            )
    except (CaseSetError, RecordFileError) as e:
        stderr.write(f"error: {e}\n")
        return 2
    except Interrupted as e:
        name = signal.Signals(e.args[0]).name
        stderr.write(f"error: interrupted by {name}; the killed runs wrote no record\n")
        return 128 + e.args[0]
    status = 0
    for crash in crashes:
        stderr.write(f"error: a run crashed and wrote no record: {crash}\n")
    for label, result in results.items():
        stdout.write(f"{label}: {result.records} {result.coverage}\n")
        if result.cases_run < len(plan.cases):
            stderr.write(
                f"error: arm {label} ran {result.cases_run} of {len(plan.cases)} cases in full; "
                "do not report it (protocol step 5)\n"
            )
            status = 1
    return status


def _add_judge(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Add the `judge` command and its arguments."""
    parser = commands.add_parser(
        "judge", help="judge each criterion of stored responses with votes; write records"
    )
    parser.add_argument("--in", dest="source", type=Path, required=True, help="records")
    parser.add_argument("--cases", type=Path, required=True, help="the case set folder")
    parser.add_argument("--judge", type=Path, required=True, help="the judge file (JSON)")
    parser.add_argument("--out", dest="target", type=Path, required=True, help="records")
    parser.add_argument("--timeout", type=float, required=True, help="seconds for a call")
    parser.add_argument("--votes", type=int, default=3, help="calls for each criterion")
    parser.add_argument("--jobs", type=int, default=1, help="calls at the same time")
    parser.add_argument(
        "--allow-same-model",
        action="store_true",
        help="judge a record that the judge model served",
    )


def _judge(args: argparse.Namespace, _stdout: IO[str], stderr: IO[str]) -> int:
    """Run the `judge` command: 0 when it wrote the output, 1 when a call crashed, 2 on refusal."""
    if args.votes < 1 or args.jobs < 1 or args.timeout <= 0:
        stderr.write("error: --votes and --jobs must be at least 1, --timeout above 0\n")
        return 2
    try:
        with _signals():
            crashes = judge_file(
                args.source,
                load_cases(args.cases),
                load_judge(args.judge),
                args.target,
                load_schema(RECORD_SCHEMA),
                votes=args.votes,
                jobs=args.jobs,
                timeout_s=args.timeout,
                allow_same_model=args.allow_same_model,
            )
    except (CaseSetError, RecordFileError, JudgeError) as e:
        stderr.write(f"error: {e}\n")
        return 2
    except Interrupted as e:
        name = signal.Signals(e.args[0]).name
        stderr.write(f"error: interrupted by {name}; the finished votes stay on disk\n")
        return 128 + e.args[0]
    for crash in crashes:
        stderr.write(f"error: a judge call crashed; start again: {crash}\n")
    return 1 if crashes else 0


@contextlib.contextmanager
def _signals() -> Iterator[None]:
    """Turn SIGINT and SIGTERM into `Interrupted` while the block runs."""
    # A signal that the parent made the CLI ignore stays ignored. Only the main thread can set one.
    main = threading.current_thread() is threading.main_thread()
    handled = [
        s for s in (signal.SIGINT, signal.SIGTERM) if main and signal.getsignal(s) != signal.SIG_IGN
    ]
    previous = {s: signal.signal(s, _stop) for s in handled}
    try:
        yield
    finally:
        for s, handler in previous.items():
            signal.signal(s, handler)


def _stop(signum: int, _frame: FrameType | None) -> None:
    """Stop the campaign; ignore a second signal, so that it cannot cut the cleanup short."""
    for s in (signal.SIGINT, signal.SIGTERM):
        signal.signal(s, signal.SIG_IGN)
    raise Interrupted(signum)


def main(argv: Sequence[str] | None = None) -> int:
    """Console-script entry: real streams, real argv."""
    return run(sys.argv[1:] if argv is None else argv, sys.stdout, sys.stderr)


if __name__ == "__main__":
    sys.exit(main())
