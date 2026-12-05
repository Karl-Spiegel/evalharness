"""`evalharness run`: every case of a case set against every arm, in alternation, as records.

Each run of a case gets its own folder: a fresh clone of the fixture (or an empty work folder),
a read-only copy of the input folder, an empty output folder, and the raw stdout, stderr and
exit status of the command. `record.json` in that folder marks the run as finished, so a second
start skips it. The records are unjudged: each criterion is `unscored` and `judge` is null.
"""

import contextlib
import functools
import hashlib
import json
import os
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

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


class Interrupted(BaseException):  # as KeyboardInterrupt, so no `except Exception` holds it
    """SIGINT or SIGTERM (args[0]) stopped the campaign; the killed runs wrote no record."""


class Cancelled(Exception):  # noqa: N818 - the name states what happened
    """The campaign stopped before this run started its command, or killed the command."""


@dataclass
class Cancel:
    """The stop of one `execute` call: the event, the active commands and the commands it killed."""

    event: threading.Event = field(default_factory=threading.Event)
    lock: threading.Lock = field(default_factory=threading.Lock)
    active: set[subprocess.Popen[bytes]] = field(default_factory=set)
    killed: set[subprocess.Popen[bytes]] = field(default_factory=set)

    def stop(self) -> None:
        """Stop new starts and kill the process group of each active command."""
        with self.lock:
            self.event.set()
            for process in self.active:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                self.killed.add(process)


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
        start_new_session=True,  # a Ctrl-C at the terminal does not reach it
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


def fill(text: str, values: Mapping[str, str]) -> str:
    """Replace each known placeholder in one pass, so a value is never filled again."""
    return BRACED.sub(lambda m: values.get(m[1], m[0]), text)


def run_command(
    argv: Sequence[str],
    env: Mapping[str, str],
    folder: Path,
    timeout_s: float,
    cancel: Cancel,
    *,
    cwd: Path,
    stdin: Path | None = None,
) -> int | None:
    """Run the command in its own process group; return its exit status, or None at the timeout.

    stdout and stderr go to files in folder, not pipes, so a grandchild that keeps them open
    cannot hold the run. stdin reads the file stdin, else nothing. At the timeout the whole
    process group is killed.

    Raises:
        Cancelled: when the stop came before the start, or killed the command.
    """
    with (
        (folder / "stdout").open("wb") as out,
        (folder / "stderr").open("wb") as err,
        (stdin or Path(os.devnull)).open("rb") as source,
    ):
        with cancel.lock:  # the check and the start are one step for `Cancel.stop`
            if cancel.event.is_set():
                raise Cancelled
            process = subprocess.Popen(  # noqa: S603 - the arm file is the operator's command
                argv,
                cwd=cwd,
                env=env,
                stdin=source,
                stdout=out,
                stderr=err,
                start_new_session=True,
            )
            cancel.active.add(process)
        try:
            status = process.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            # The child is not reaped yet, so its process group id still names this group.
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
            return None
        finally:
            with cancel.lock:
                cancel.active.discard(process)
    # A command that exited by itself keeps its result, also when the stop came after the exit.
    if status == -signal.SIGKILL and process in cancel.killed:
        raise Cancelled
    return status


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
    arm: Arm, case: Case, folder: Path, plan: Plan, cancel: Cancel
) -> tuple[FailureClass, str | None, int]:
    """Run the command of one run; return the failure class, the answer and the command time."""
    work, input_dir, output = folder / "work", folder / "input", folder / "output"
    try:
        _prepare(case, work, input_dir)
    except (OSError, subprocess.CalledProcessError) as e:
        if cancel.event.is_set():  # the preparation may have failed from the stop
            raise Cancelled from e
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
    env.update({k: fill(os.path.expandvars(v), values) for k, v in arm.env.items()})
    start = time.monotonic()
    try:
        argv = [fill(p, values) for p in arm.command]
        status = run_command(argv, env, folder, plan.timeout_s, cancel, cwd=work)
    except OSError as e:
        (folder / "harness-error.txt").write_text(f"{e}\n", encoding="utf-8")
        return "framework_error", None, 0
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


def write_atomic(path: Path, text: str) -> None:
    """Replace path with text in one step."""
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as f:
        f.write(text)
    Path(f.name).replace(path)


def run_one(plan: Plan, arm: Arm, case: Case, repeat: int, cancel: Cancel | None = None) -> bool:
    """Run one case once in one arm and write its record; return False when it ran before.

    Raises Cancelled, and writes no record, when cancel stopped the run.
    """
    cancel = cancel or Cancel()
    folder = run_dir(plan, arm, case, repeat)
    if (folder / "record.json").exists():
        return False
    if cancel.event.is_set():
        raise Cancelled
    if folder.exists():
        _remove(folder)
    folder.mkdir(parents=True)
    started_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    start = time.monotonic()
    (folder / "prompt.md").write_text(case.prompt, encoding="utf-8")
    (folder / "output").mkdir()
    failure, text, command_ms = _outcome(arm, case, folder, plan, cancel)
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
    write_atomic(folder / "record.json", json.dumps(record, ensure_ascii=False) + "\n")
    return True


def pool[T](calls: Sequence[Callable[[Cancel], T]], jobs: int) -> list[Future[T]]:
    """Run each call with at most jobs at a time and one shared Cancel; return the futures.

    An exception in the waiting thread (KeyboardInterrupt, or `Interrupted` from the handler of
    the CLI) stops the campaign: no call starts after it, the process group of each active command
    is killed, and the exception goes on after the workers end.
    """
    cancel = Cancel()
    with ThreadPoolExecutor(max_workers=jobs) as executor:
        try:
            futures = [executor.submit(call, cancel) for call in calls]
            wait(futures)
        except BaseException:
            cancel.stop()
            executor.shutdown(wait=False, cancel_futures=True)
            raise  # leaving the `with` waits for the workers first
    return futures


def execute(plan: Plan, jobs: int) -> list[str]:
    """Run every unfinished run with at most jobs at a time; return one line for each crash.

    A stop (see `pool`) kills the active commands, and the killed runs write no record.
    """
    runs = order(plan)
    futures = pool([functools.partial(run_one, plan, *run) for run in runs], jobs)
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
        write_atomic(records, "".join(f"{line}\n" for line in lines))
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
        write_atomic(coverage_path, json.dumps(coverage, indent=1) + "\n")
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
    write_atomic(stamp_path, json.dumps({**stamp, "repeats": repeats}, indent=1) + "\n")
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
