"""`evalharness run`: every case of a case set against every arm, in alternation, as records.

Each run of a case gets its own folder: a fresh clone of the fixture (or an empty work folder),
a read-only copy of the input folder, an empty output folder, and the raw stdout, stderr and
exit status of the command. `record.json` in that folder marks the run as finished, so a second
start skips it. The records are unjudged: each criterion is `unscored` and `judge` is null.
"""

import contextlib
import hashlib
import json
import os
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import FrameType

from evalharness.cases import (
    BRACED,
    Arm,
    Case,
    CaseSetError,
    Fixture,
    case_set_sha256,
    fixture_manifest_sha256,
    load_arms,
    load_cases,
)
from evalharness.records import overall
from evalharness.schema import COVERAGE_SCHEMA, RECORD_SCHEMA, Json, load_schema, validate
from evalharness.stats import Verdict
from evalharness.verdict import load_records

type FailureClass = str

# The process of each active command. A signal handler kills each group and stops new starts.
_active: set[subprocess.Popen[bytes]] = set()
_lock = threading.Lock()
_signals: list[int] = []  # the signals received; not empty means stop


class Interrupted(Exception):  # noqa: N818 - the name states what happened, as KeyboardInterrupt
    """A signal (args[0]) stopped the run; the active runs were killed and wrote no record."""


def _interrupt(signum: int, _frame: FrameType | None) -> None:
    """Stop new starts and kill the process group of each active command."""
    _signals.append(signum)
    with _lock:
        for process in _active:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)


@dataclass(frozen=True)
class Plan:
    """What one start of `evalharness run` runs, and where it writes."""

    cases: Sequence[Case]
    arms: Sequence[Arm]
    repeats: int
    timeout_s: float
    out: Path


def order(plan: Plan) -> list[tuple[Arm, Case, int]]:
    """Return the runs in start order: each repeat, each case, and the arms in alternation."""
    return [(a, c, r) for r in range(plan.repeats) for c in plan.cases for a in plan.arms]


def run_dir(plan: Plan, arm: Arm, case: Case, repeat: int) -> Path:
    """Return the folder of one run."""
    return plan.out / "runs" / arm.label / case.case_id / str(repeat)


def _git(*args: str | Path) -> str:
    """Run git and return its stdout without the end of line; raise on a non-zero exit."""
    result = subprocess.run(  # noqa: S603 - fixed git subcommands; paths come from the case set
        ["git", *map(str, args)],  # noqa: S607 - git from PATH, as the operator runs it
        check=True,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
    )
    return result.stdout.strip()


def commit_exists(fixture: Fixture) -> bool:
    """Return whether the fixture repository holds the fixture commit."""
    try:
        _git("-C", fixture.repo, "cat-file", "-e", f"{fixture.commit}^{{commit}}")
    except OSError, subprocess.CalledProcessError:
        return False
    return True


def _clone(fixture: Fixture, work: Path) -> None:
    """Make work a repository with the history up to the fixture commit only, and no remote."""
    _git("init", "-q", work)
    _git("-C", work, "fetch", "-q", "--no-tags", fixture.repo, fixture.commit)
    _git("-C", work, "checkout", "-q", "--detach", "FETCH_HEAD")
    if _git("-C", work, "rev-parse", "HEAD") != fixture.commit:
        msg = f"the clone HEAD is not {fixture.commit}"
        raise OSError(msg)


def _fixture_moved(fixture: Fixture, work: Path) -> bool:
    """Return whether the command moved HEAD or changed a tracked file of the clone."""
    try:
        head = _git("-C", work, "rev-parse", "HEAD")
        changed = _git("-C", work, "status", "--porcelain", "--untracked-files=no")
    except OSError, subprocess.CalledProcessError:
        return True
    return head != fixture.commit or bool(changed)


def _set_mode(root: Path, file_mode: int, dir_mode: int) -> None:
    """Set the mode of every file and folder under root, root included; links stay as they are."""
    for path in [*root.rglob("*"), root]:
        if not path.is_symlink():
            path.chmod(dir_mode if path.is_dir() else file_mode)


def _remove(path: Path) -> None:
    """Remove the folder of an unfinished run, read-only parts included."""
    _set_mode(path, 0o644, 0o755)
    shutil.rmtree(path)


def _prepare(case: Case, work: Path, input_dir: Path) -> None:
    """Make the work folder (a fresh clone or an empty folder) and the read-only input folder."""
    if case.fixture is None:
        work.mkdir()
    else:
        _clone(case.fixture, work)
    if case.input_dir is None:
        input_dir.mkdir()
    else:
        shutil.copytree(case.input_dir, input_dir, symlinks=True)
    _set_mode(input_dir, 0o444, 0o555)


def _fill(text: str, values: Mapping[str, str]) -> str:
    """Replace each known placeholder in one pass, so a value is never filled again."""
    return BRACED.sub(lambda m: values.get(m[1], m[0]), text)


def _execute(
    argv: Sequence[str], cwd: Path, env: Mapping[str, str], folder: Path, timeout_s: float
) -> int | None:
    """Run the command in its own process group; return its exit status, or None at the timeout.

    stdout and stderr go to files, not pipes, so a grandchild that keeps them open cannot hold
    the run. At the timeout the whole process group is killed.
    """
    with (folder / "stdout").open("wb") as out, (folder / "stderr").open("wb") as err:
        process = subprocess.Popen(  # noqa: S603 - the arm file is the operator's command
            argv,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=err,
            start_new_session=True,
        )
        with _lock:
            _active.add(process)
        try:
            if _signals:  # the signal came before the add, so its handler did not see this group
                os.killpg(process.pid, signal.SIGKILL)
            return process.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            # The child is not reaped yet, so its process group id still names this group.
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
            return None
        finally:
            with _lock:
                _active.discard(process)


def _answer(arm: Arm, folder: Path) -> tuple[FailureClass, str | None]:
    """Return the answer: the named output file when it exists, else stdout."""
    named = None if arm.answer_file is None else folder / "output" / arm.answer_file
    source = (
        named
        if named is not None and named.is_file() and not named.is_symlink()
        else folder / "stdout"
    )
    try:
        return "none", source.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        return "parse_error", None


def _outcome(
    arm: Arm, case: Case, folder: Path, plan: Plan
) -> tuple[FailureClass, str | None, int]:
    """Run the command of one run; return the failure class, the answer and the command time."""
    work, input_dir, output = folder / "work", folder / "input", folder / "output"
    try:
        _prepare(case, work, input_dir)
    except (OSError, subprocess.CalledProcessError) as e:
        (folder / "harness-error.txt").write_text(f"{e}\n", encoding="utf-8")
        return "framework_error", None, 0
    values = {
        "prompt": case.prompt,
        "prompt_file": str(folder / "prompt.md"),
        "work": str(work),
        "input": str(input_dir),
        "output": str(output),
    }
    env = dict(os.environ)
    env.update({k: _fill(os.path.expandvars(v), values) for k, v in arm.env.items()})
    start = time.monotonic()
    try:
        status = _execute(
            [_fill(p, values) for p in arm.command], work, env, folder, plan.timeout_s
        )
    except OSError as e:
        (folder / "harness-error.txt").write_text(f"{e}\n", encoding="utf-8")
        return "framework_error", None, 0
    if _signals:
        raise Interrupted(_signals[0])
    command_ms = round((time.monotonic() - start) * 1000)
    (folder / "exit.json").write_text(
        json.dumps({"exit": status, "timed_out": status is None}) + "\n"
    )
    if status is None:
        return "timeout", None, command_ms
    if status != 0:
        return "no_answer", None, command_ms
    failure, text = _answer(arm, folder)
    if failure == "none" and case.fixture is not None and _fixture_moved(case.fixture, work):
        failure = "tool_error"
    return failure, text, command_ms


def _write_atomic(path: Path, text: str) -> None:
    """Replace path with text in one step."""
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as f:
        f.write(text)
    Path(f.name).replace(path)


def run_one(plan: Plan, arm: Arm, case: Case, repeat: int) -> bool:
    """Run one case once in one arm and write its record; return False when it ran before."""
    folder = run_dir(plan, arm, case, repeat)
    if (folder / "record.json").exists():
        return False
    if _signals:
        raise Interrupted(_signals[0])
    if folder.exists():
        _remove(folder)
    folder.mkdir(parents=True)
    started_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    start = time.monotonic()
    (folder / "prompt.md").write_text(case.prompt, encoding="utf-8")
    (folder / "output").mkdir()
    failure, text, command_ms = _outcome(arm, case, folder, plan)
    unscored: Verdict = "unscored"
    record: dict[str, Json] = {
        "schema_version": "1",
        "case_id": case.case_id,
        "arm": arm.label,
        "repeat": repeat,
        "response_text": text,
        "response_sha256": None if text is None else hashlib.sha256(text.encode()).hexdigest(),
        "criteria": {
            c.name: {"verdict": unscored, "gating": c.gating, "reason": None, "graded": None}
            for c in case.criteria
        },
        "overall": overall((unscored, c.gating) for c in case.criteria),
        "judge": None,
        "cost": {
            "basis": "unpriced",
            "amount": None,
            "currency": None,
            "price_snapshot_date": None,
        },
        "latency": {},
        "failure_class": failure,
        # A command reports no served model, provider or sampling to the run: null, not a guess.
        "provenance": dict.fromkeys(["served_model", "provider", "sampling", "weights_digest"]),
        "started_at": started_at,
    }
    wall_ms = round((time.monotonic() - start) * 1000)
    record["latency"] = {"wall_ms": wall_ms, "harness_ms": max(0, wall_ms - command_ms)}
    _write_atomic(folder / "record.json", json.dumps(record, ensure_ascii=False) + "\n")
    return True


def execute(plan: Plan, jobs: int) -> list[str]:
    """Run every unfinished run with at most jobs at a time; return one line for each crash.

    Raises:
        Interrupted: when SIGINT or SIGTERM arrived. No run starts after it.
    """
    runs = order(plan)
    _signals.clear()
    # A signal that the parent made the CLI ignore stays ignored, as with KeyboardInterrupt.
    handled = [s for s in (signal.SIGINT, signal.SIGTERM) if signal.getsignal(s) != signal.SIG_IGN]
    previous = {s: signal.signal(s, _interrupt) for s in handled}
    try:
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            futures = [pool.submit(run_one, plan, *run) for run in runs]
    finally:
        for s, handler in previous.items():
            signal.signal(s, handler)
    if _signals:
        raise Interrupted(_signals[0])
    crashes = []
    for (arm, case, repeat), future in zip(runs, futures, strict=True):
        error = future.exception()
        if error is not None:
            crashes.append(f"{arm.label}/{case.case_id}/{repeat}: {type(error).__name__}: {error}")
    return crashes


@dataclass(frozen=True)
class ArmResult:
    """The files one arm wrote and how many cases it ran in full."""

    records: Path
    coverage: Path
    cases_run: int


def finish(plan: Plan, coverage_base: Mapping[str, Json]) -> dict[str, ArmResult]:
    """Write the record file and the coverage record of each arm from the finished runs.

    Raises:
        RecordFileError: when a record does not validate (from `load_records`).
        ValueError: when a coverage record does not validate.
    """
    results: dict[str, ArmResult] = {}
    for arm in plan.arms:
        lines: list[str] = []
        full = 0
        judged: set[str] = set()
        for case in plan.cases:
            done = 0
            for repeat in range(plan.repeats):
                path = run_dir(plan, arm, case, repeat) / "record.json"
                if path.exists():
                    text = path.read_text(encoding="utf-8")
                    lines.append(text.strip())
                    record = json.loads(text)
                    # The harness failed, so the system did not run: the record stays as evidence.
                    done += record["failure_class"] != "framework_error"
                    if record["overall"] in {"pass", "fail"}:
                        judged.add(case.case_id)
            full += done == plan.repeats
        records = plan.out / f"{arm.label}.jsonl"
        _write_atomic(records, "".join(f"{line}\n" for line in lines))
        load_records(records, load_schema(RECORD_SCHEMA))
        coverage: dict[str, Json] = {
            **coverage_base,
            "arm": arm.label,
            "cases_defined": len(plan.cases),
            "cases_run": full,
            "cases_judged": len(judged),
        }
        errors = validate(coverage, load_schema(COVERAGE_SCHEMA))
        if errors:
            raise ValueError("; ".join(errors))
        coverage_path = plan.out / f"{arm.label}.coverage.json"
        _write_atomic(coverage_path, json.dumps(coverage, indent=1) + "\n")
        results[arm.label] = ArmResult(records, coverage_path, full)
    return results


def start(
    cases_dir: Path, arms_path: Path, out: Path, *, repeats: int, jobs: int, timeout_s: float
) -> tuple[Plan, dict[str, ArmResult], list[str]]:
    """Check the inputs, run every unfinished run, and write the files of each arm.

    Return the plan, the result of each arm, and one line for each run that crashed.

    Raises:
        CaseSetError: when a pre-flight check refuses the run. Nothing runs then.
    """
    # The command runs in its work folder, so each path it gets is absolute.
    out = out.resolve()
    plan = Plan(load_cases(cases_dir), load_arms(arms_path), repeats, timeout_s, out)
    missing = [
        c.case_id for c in plan.cases if c.fixture is not None and not commit_exists(c.fixture)
    ]
    if missing:
        msg = f"{cases_dir}: the fixture commit is not in its repository: {missing}"
        raise CaseSetError(msg)
    case_set = case_set_sha256(cases_dir, plan.cases)
    stamp = {
        "case_set_sha256": case_set,
        "arms_sha256": hashlib.sha256(arms_path.read_bytes()).hexdigest(),
        "timeout_s": timeout_s,
    }
    out.mkdir(parents=True, exist_ok=True)
    stamp_path = out / "run.json"
    if stamp_path.exists():
        old = json.loads(stamp_path.read_text(encoding="utf-8"))
        held = old.pop("repeats", None)
        if old != stamp:
            msg = f"{out}: the folder holds runs of another case set, arm file or timeout"
            raise CaseSetError(msg)
        if held is not None and held > repeats:
            msg = f"{out}: the folder holds {held} repeats; start with --repeats {held} or more"
            raise CaseSetError(msg)
    _write_atomic(stamp_path, json.dumps({**stamp, "repeats": repeats}, indent=1) + "\n")
    crashes = execute(plan, jobs)
    base: dict[str, Json] = {
        "schema_version": "1",
        "case_set_sha256": case_set,
        "clock": {"pinned_at": None, "source": None},
        "fixture_manifest_sha256": fixture_manifest_sha256(plan.cases),
        "checks": [
            {"name": "fixture_commits", "result": "ok", "reason": None},
            {"name": "same_case_set_and_arms", "result": "ok", "reason": None},
        ],
        "commit": None,
    }
    return plan, finish(plan, base), crashes
