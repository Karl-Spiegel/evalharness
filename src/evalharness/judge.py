"""`evalharness judge`: the votes of a judge command on each criterion of stored responses.

For each record with a response and each criterion of its case, the judge command runs N times.
Each call gets one prompt on stdin: the template filled with the criterion text and the response.
The last non-empty line of its stdout is the vote, so the judge reasons first and decides last.
The criterion verdict is the strict majority of the votes. The harness, never the judge, sets
`overall`. The judge never runs an arm.
"""

import functools
import hashlib
import json
import os
import re
import shutil
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from evalharness.cases import Case, CaseSetError, Judge
from evalharness.records import overall
from evalharness.runner import Cancel, fill, pool, run_command, write_atomic
from evalharness.schema import Json, Schema, validate
from evalharness.stats import Verdict
from evalharness.verdict import load_records

# The last line is exactly `VERDICT: PASS` or `VERDICT: FAIL`, in capitals. Markdown emphasis or
# backticks around it and a full stop after it are allowed: a judge that copies the backticks of
# the template, or ends with a stop, still gave a clear verdict. Any other text on the line fails.
LAST_LINE = re.compile(r"[*_`]*VERDICT: (PASS|FAIL)[*_`]*\.?")


class JudgeError(Exception):
    """Input that the judge refuses before any call; the message names the record or file."""


@dataclass(frozen=True)
class Vote:
    """One vote, or the verdict of several, with the reason of the judge or None."""

    vote: Verdict
    reason: str | None


UNSCORED = Vote("unscored", None)


def parse(text: str) -> Vote:
    """Return the vote of one judge answer: the verdict line as the last line, else unscored.

    Only the last non-empty line decides. A verdict line earlier in the answer, such as a quote
    of the response, does not count. The text before the last line is the reason.
    """
    rest, _, last = text.rstrip().rpartition("\n")
    match = LAST_LINE.fullmatch(last.strip())
    if match is None:
        return UNSCORED
    return Vote("pass" if match[1] == "PASS" else "fail", rest.strip() or None)


def majority(votes: Sequence[Vote]) -> Vote:
    """Return the strict majority of the votes with the first reason that agrees, else unscored."""
    for verdict in ("pass", "fail"):
        agree = [v for v in votes if v.vote == verdict]
        if 2 * len(agree) > len(votes):
            return Vote(verdict, next((v.reason for v in agree if v.reason), None))
    return UNSCORED


def _answer(folder: Path) -> Vote:
    """Return the vote of the saved `stdout` of a call that exited 0; non-UTF-8 is unscored."""
    try:
        return parse((folder / "stdout").read_bytes().decode("utf-8"))
    except UnicodeDecodeError:
        return UNSCORED


def call(argv: Sequence[str], prompt: str, folder: Path, timeout_s: float, cancel: Cancel) -> Vote:
    """Return one vote; a folder with `vote.json` holds a finished call, so it is not repeated.

    A timeout, a non-zero exit, non-UTF-8 output or an answer that does not parse is unscored.
    A vote that a timeout made under another `timeout_s` is not finished, so the call runs again.
    A finished call with exit 0 is parsed again from its saved `stdout`, so the vote follows the
    parser of this run, not the parser of the run that made the call.
    """
    marker = folder / "vote.json"
    if marker.exists():
        match json.loads(marker.read_text(encoding="utf-8")):
            case {"exit": None, "timeout_s": old} if old != timeout_s:
                pass  # the old timeout made this vote: the call runs again
            case {"exit": 0} if (folder / "stdout").is_file():
                return _answer(folder)
            case {"vote": "pass" | "fail" | "unscored" as vote, "reason": str() | None as reason}:
                return Vote(vote, reason)
            case _:
                pass  # a broken marker: the call runs again
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True)
    (folder / "prompt.md").write_text(prompt, encoding="utf-8")
    status = run_command(
        argv, os.environ, folder, timeout_s, cancel, cwd=folder, stdin=folder / "prompt.md"
    )
    vote = _answer(folder) if status == 0 else UNSCORED
    payload = {"vote": vote.vote, "reason": vote.reason, "exit": status, "timeout_s": timeout_s}
    write_atomic(marker, json.dumps(payload, ensure_ascii=False) + "\n")
    return vote


def _lines(path: Path) -> list[dict[str, Json]]:
    """Return the records of a JSONL file that `load_records` accepted, one per physical line."""
    text = path.read_text(encoding="utf-8")
    return [json.loads(line) for line in text.split("\n") if line.strip()]


def _check(
    record: Mapping[str, Json], cases: Mapping[str, Case], judge: Judge, allow_same: bool
) -> Case:
    """Return the case of a record to judge; raise JudgeError when the judge must not judge it."""
    where = f"record {record['case_id']}/{record['arm']}/{record['repeat']}"
    case = cases.get(str(record["case_id"]))
    if case is None:
        msg = f"{where}: the case set has no case {record['case_id']!r}"
        raise JudgeError(msg)
    criteria = record["criteria"]
    if not isinstance(criteria, Mapping) or set(criteria) != {c.name for c in case.criteria}:
        msg = f"{where}: its criteria differ from the criteria of its case"
        raise JudgeError(msg)
    for c in case.criteria:
        flags = criteria[c.name]
        if not isinstance(flags, Mapping) or flags.get("gating") is not c.gating:
            msg = f"{where}: the gating of criterion {c.name!r} differs from its case"
            raise JudgeError(msg)
    provenance = record["provenance"]
    served = provenance.get("served_model") if isinstance(provenance, Mapping) else None
    if served == judge.model and not allow_same:
        msg = f"{where}: the judge model {judge.model!r} served the record; use another family"
        raise JudgeError(msg)
    return case


def judge_file(
    source: Path,
    cases: Sequence[Case],
    judge: Judge,
    target: Path,
    schema: Schema,
    *,
    votes: int,
    jobs: int,
    timeout_s: float,
    allow_same_model: bool = False,
) -> list[str]:
    """Judge each record of source with a response; write target. Return one line per crash.

    The raw answer of each call stays in `target.with_suffix(".votes")`. A crash writes no target.

    Raises:
        RecordFileError: when source does not validate (from `load_records`).
        JudgeError: when a record has no case, other criteria, or the judge model served it.
        CaseSetError: when the judge command is not on PATH.
    """
    load_records(source, schema)
    found = shutil.which(judge.command[0])
    if found is None:
        msg = f"the judge command {judge.command[0]!r} is not on PATH"
        raise CaseSetError(msg)
    # Each call starts in its vote folder, so a relative path must become absolute first.
    argv = [str(Path(found).absolute()), *judge.command[1:]]
    by_id = {c.case_id: c for c in cases}
    records = _lines(source)
    folder = target.with_suffix(".votes")
    calls: list[tuple[int, str, Path, str]] = []
    for n, record in enumerate(records):
        if record["response_text"] is None:
            continue  # no answer to judge: the criteria stay unscored and the judge null
        case = _check(record, by_id, judge, allow_same_model)
        for criterion in case.criteria:
            values = {"criterion": criterion.text, "response": str(record["response_text"])}
            prompt = fill(judge.template, values)
            identity = [record["arm"], record["case_id"], record["repeat"], criterion.name]
            key = json.dumps([*identity, judge.command, prompt], ensure_ascii=False)
            digest = hashlib.sha256(key.encode()).hexdigest()
            calls += [(n, criterion.name, folder / digest / str(i), prompt) for i in range(votes)]
    target.parent.mkdir(parents=True, exist_ok=True)
    futures = pool([functools.partial(call, argv, p, f, timeout_s) for _, _, f, p in calls], jobs)
    cast: dict[tuple[int, str], list[Vote]] = {}
    crashes: list[str] = []
    for (n, name, path, _), future in zip(calls, futures, strict=True):
        error = future.exception()
        if error is None:
            cast.setdefault((n, name), []).append(future.result())
        else:
            crashes.append(f"{path}: {type(error).__name__}: {error}")
    if crashes:
        return crashes
    lines: list[str] = []
    for n, record in enumerate(records):
        out = record if record["response_text"] is None else _judged(record, cast, n, judge)
        errors = validate(out, schema)
        if errors:
            raise JudgeError("; ".join(errors))
        lines.append(json.dumps(out, ensure_ascii=False))
    write_atomic(target, "".join(f"{line}\n" for line in lines))
    return []


def _judged(
    record: dict[str, Json], cast: Mapping[tuple[int, str], list[Vote]], n: int, judge: Judge
) -> dict[str, Json]:
    """Return the record with each criterion's verdict and votes, the judge, and `overall`."""
    criteria = record["criteria"]
    if not isinstance(criteria, Mapping):
        msg = "criteria is not an object; validate the record first"
        raise TypeError(msg)
    judged: dict[str, Json] = {}
    pairs: list[tuple[Verdict, bool]] = []
    for name, old in criteria.items():
        if not isinstance(old, Mapping):
            msg = "criterion is not an object; validate the record first"
            raise TypeError(msg)
        votes = cast[n, name]
        verdict = majority(votes)
        judged[name] = {
            **old,
            "verdict": verdict.vote,
            "reason": verdict.reason,
            "votes": [v.vote for v in votes],
        }
        pairs.append((verdict.vote, old["gating"] is True))
    judge_field = {
        "model": judge.model,
        "prompt_sha256": judge.prompt_sha256,
        "provider": judge.provider,
    }
    return {**record, "criteria": judged, "overall": overall(pairs), "judge": judge_field}
