"""`evalharness run` through `run`, with fake commands: small shell lines, no model, no network."""

import io
import json
import os
import select
import signal
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from evalharness import runner
from evalharness.cases import Arm, Case
from evalharness.cli import run
from evalharness.schema import COVERAGE_SCHEMA, RECORD_SCHEMA, Json, load_schema, validate

CRITERIA = [
    {"name": "found", "text": "The answer names the defect.", "gating": True},
    {"name": "tone", "text": "The answer is polite.", "gating": False},
]
ECHO = ["sh", "-c", 'printf "%s" "$1"', "sh", "{prompt}"]


def _case(root: Path, case_id: str, prompt: str = "hello", **fields: object) -> Path:
    folder = root / "cases" / case_id
    folder.mkdir(parents=True)
    (folder / "prompt.md").write_text(prompt, encoding="utf-8")
    (folder / "case.json").write_text(json.dumps({"criteria": CRITERIA, **fields}))
    return folder


def _arms(root: Path, *arms: dict[str, object]) -> Path:
    path = root / "arms.json"
    path.write_text(json.dumps(list(arms)))
    return path


def _start(root: Path, *extra: str, timeout: str = "20") -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    argv = ["run", "--cases", str(root / "cases"), "--arms", str(root / "arms.json")]
    argv += ["--out", str(root / "out"), "--timeout", timeout, *extra]
    code = run(argv, out, err)
    return code, out.getvalue(), err.getvalue()


def _records(root: Path, label: str) -> list[dict[str, Json]]:
    text = (root / "out" / f"{label}.jsonl").read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines()]


def _one(root: Path, command: list[str], **arm: object) -> dict[str, Json]:
    """Run one case once in one arm and return its record."""
    _arms(root, {"label": "a", "command": command, **arm})
    _start(root)
    [record] = _records(root, "a")
    return record


def _git(*args: str | Path) -> str:
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    command = ["git", *identity, *map(str, args)]
    result = subprocess.run(command, check=True, capture_output=True)  # noqa: S603 - test git
    return result.stdout.decode().strip()


def _repo(root: Path) -> tuple[Path, str, str]:
    """Return a repository with two commits, the first commit, and the later one."""
    repo = root / "repo"
    _git("init", "-q", repo)
    (repo / "file.txt").write_text("first\n")
    _git("-C", repo, "add", ".")
    _git("-C", repo, "commit", "-qm", "one")
    first = _git("-C", repo, "rev-parse", "HEAD")
    (repo / "file.txt").write_text("later\n")
    _git("-C", repo, "commit", "-qam", "two")
    return repo, first, _git("-C", repo, "rev-parse", "HEAD")


def test_a_passing_run_writes_an_unjudged_record_that_validates(tmp_path: Path) -> None:
    _case(tmp_path, "c1", "the answer")
    record = _one(tmp_path, ECHO)
    assert record["response_text"] == "the answer"
    assert record["failure_class"] == "none"
    assert record["criteria"] == {
        "found": {"verdict": "unscored", "gating": True, "reason": None, "graded": None},
        "tone": {"verdict": "unscored", "gating": False, "reason": None, "graded": None},
    }
    assert (record["overall"], record["judge"]) == ("unscored", None)
    assert record["cost"] == {
        "basis": "unpriced",
        "amount": None,
        "currency": None,
        "price_snapshot_date": None,
    }
    # No provider reports what served the run, so each provenance field is null.
    assert record["provenance"] == dict.fromkeys(
        ["served_model", "provider", "sampling", "weights_digest"]
    )
    assert validate(record, load_schema(RECORD_SCHEMA)) == []


def test_the_raw_output_of_each_run_stays_on_disk(tmp_path: Path) -> None:
    _case(tmp_path, "c1")
    _one(tmp_path, ["sh", "-c", "echo out; echo err >&2; exit 3"])
    folder = tmp_path / "out" / "runs" / "a" / "c1" / "0"
    assert (folder / "stdout").read_text() == "out\n"
    assert (folder / "stderr").read_text() == "err\n"
    assert json.loads((folder / "exit.json").read_text()) == {"exit": 3, "timed_out": False}


def test_an_empty_stdout_with_exit_0_is_an_empty_answer(tmp_path: Path) -> None:
    _case(tmp_path, "c1")
    record = _one(tmp_path, ["true"])
    assert (record["response_text"], record["failure_class"]) == ("", "none")
    assert record["response_sha256"] == (
        "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    )


def test_a_non_zero_exit_is_a_null_answer_with_no_answer(tmp_path: Path) -> None:
    _case(tmp_path, "c1")
    record = _one(tmp_path, ["sh", "-c", "echo partial; exit 1"])
    assert (record["response_text"], record["response_sha256"]) == (None, None)
    assert record["failure_class"] == "no_answer"


def test_a_timeout_kills_the_group_and_gives_a_timeout_record(tmp_path: Path) -> None:
    _case(tmp_path, "c1")
    _arms(tmp_path, {"label": "a", "command": ["sh", "-c", "sleep 30 & echo held; sleep 30"]})
    assert _start(tmp_path, timeout="0.3")[0] == 0
    [record] = _records(tmp_path, "a")
    assert (record["response_text"], record["failure_class"]) == (None, "timeout")


def test_a_command_that_does_not_exist_is_a_framework_error(tmp_path: Path) -> None:
    _case(tmp_path, "c1")
    record = _one(tmp_path, [str(tmp_path / "no-such-command")])
    assert (record["response_text"], record["failure_class"]) == (None, "framework_error")


def test_a_framework_error_does_not_count_as_a_run_case(tmp_path: Path) -> None:
    _case(tmp_path, "c1")
    _arms(tmp_path, {"label": "a", "command": [str(tmp_path / "no-such-command")]})
    code, _, err = _start(tmp_path)
    coverage = json.loads((tmp_path / "out" / "a.coverage.json").read_text())
    assert (code, coverage["cases_run"], len(_records(tmp_path, "a"))) == (1, 0, 1)
    assert "arm a ran 0 of 1 cases in full" in err


# The CLI in a child with a known disposition: SIGINT raises, also when pytest ignores it.
CHILD = """import signal, sys
signal.signal(signal.SIGINT, signal.default_int_handler)
signal.signal(signal.SIGTERM, signal.SIG_DFL)
from evalharness.cli import main
sys.exit(main())
"""


@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM])
def test_a_signal_kills_the_active_group_and_starts_no_other_run(
    tmp_path: Path, sig: signal.Signals
) -> None:
    _case(tmp_path, "c1")
    _case(tmp_path, "c2")
    held, ready = tmp_path / "held", tmp_path / "ready"
    os.mkfifo(held)
    os.mkfifo(ready)
    # The shell and its background child hold the write end of held; EOF means both are dead.
    script = 'exec 3>"$1"; sleep 1000 & echo > "$2"; wait'
    _arms(tmp_path, {"label": "a", "command": ["sh", "-c", script, "sh", str(held), str(ready)]})
    reader = os.open(held, os.O_RDONLY | os.O_NONBLOCK)
    argv = ["run", "--cases", str(tmp_path / "cases"), "--arms", str(tmp_path / "arms.json")]
    argv += ["--out", str(tmp_path / "out"), "--timeout", "1000"]
    child = subprocess.Popen([sys.executable, "-c", CHILD, *argv])  # noqa: S603 - the test CLI
    ready.read_text()  # the command runs
    child.send_signal(sig)
    assert child.wait(timeout=60) == 128 + sig
    # EOF: the group is dead. The timeout is far away, so only the stop can have killed it.
    assert select.select([reader], [], [], 60)[0] == [reader]
    assert os.read(reader, 1) == b""
    os.close(reader)
    assert not (tmp_path / "out" / "runs" / "a" / "c1" / "0" / "record.json").exists()
    assert not (tmp_path / "out" / "runs" / "a" / "c2").exists()


def test_the_run_command_works_off_the_main_thread(tmp_path: Path) -> None:
    _case(tmp_path, "c1", "the answer")
    _arms(tmp_path, {"label": "a", "command": ECHO})
    with ThreadPoolExecutor(max_workers=1) as pool:
        code = pool.submit(_start, tmp_path).result()[0]
    assert (code, _records(tmp_path, "a")[0]["response_text"]) == (0, "the answer")


def test_a_relative_out_gives_the_command_absolute_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _case(tmp_path, "c1", "the prompt")
    _arms(tmp_path, {"label": "a", "command": ["cat", "{prompt_file}"]})
    monkeypatch.chdir(tmp_path)
    argv = ["run", "--cases", "cases", "--arms", "arms.json", "--out", "out", "--timeout", "20"]
    assert run(argv, io.StringIO(), io.StringIO()) == 0
    assert _records(tmp_path, "a")[0]["response_text"] == "the prompt"


def test_the_prompt_reaches_the_env_as_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CURRENCY", "dollars")
    _case(tmp_path, "c1", "$CURRENCY")
    command = ["sh", "-c", 'printf "%s" "$CONTENT"']
    record = _one(tmp_path, command, env={"CONTENT": "{prompt}"})
    assert record["response_text"] == "$CURRENCY"


def test_stdout_that_is_not_utf8_is_a_parse_error(tmp_path: Path) -> None:
    _case(tmp_path, "c1")
    record = _one(tmp_path, ["sh", "-c", "printf '\\377'"])
    assert (record["response_text"], record["failure_class"]) == (None, "parse_error")


@pytest.mark.parametrize(
    ("script", "expected"),
    [
        ('printf from-file > "$1/answer.md"; echo from-stdout', "from-file"),
        ("echo from-stdout", "from-stdout\n"),
    ],
)
def test_the_named_output_file_wins_over_stdout(tmp_path: Path, script: str, expected: str) -> None:
    _case(tmp_path, "c1")
    record = _one(tmp_path, ["sh", "-c", script, "sh", "{output}"], answer_file="answer.md")
    assert record["response_text"] == expected


def test_the_input_folder_is_a_read_only_copy(tmp_path: Path) -> None:
    folder = _case(tmp_path, "c1")
    (folder / "input").mkdir()
    (folder / "input" / "note.txt").write_text("packet")
    script = 'cat "$1/note.txt"; if (echo x > "$1/new.txt") 2>/dev/null; then echo writable; fi'
    record = _one(tmp_path, ["sh", "-c", script, "sh", "{input}"])
    assert record["response_text"] == "packet"


def test_the_arm_env_reaches_the_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BASE", "base")
    _case(tmp_path, "c1")
    command = ["sh", "-c", 'printf "%s" "$GREETING"']
    record = _one(tmp_path, command, env={"GREETING": "$BASE:{output}"})
    assert (
        record["response_text"] == f"base:{tmp_path / 'out' / 'runs' / 'a' / 'c1' / '0' / 'output'}"
    )


def test_the_clone_holds_the_fixture_commit_only_and_no_remote(tmp_path: Path) -> None:
    repo, first, later = _repo(tmp_path)
    _case(tmp_path, "c1", fixture={"repo": str(repo), "commit": first})
    record = _one(tmp_path, ["cat", "file.txt"])
    work = tmp_path / "out" / "runs" / "a" / "c1" / "0" / "work"
    assert (record["response_text"], record["failure_class"]) == ("first\n", "none")
    assert _git("-C", work, "rev-list", "--all").split() == [first]
    assert _git("-C", work, "remote") == ""
    assert later != first


def test_a_command_that_changes_the_fixture_is_a_tool_error(tmp_path: Path) -> None:
    repo, first, _ = _repo(tmp_path)
    _case(tmp_path, "c1", fixture={"repo": str(repo), "commit": first})
    record = _one(tmp_path, ["sh", "-c", "echo edit >> file.txt; echo done"])
    assert (record["response_text"], record["failure_class"]) == ("done\n", "tool_error")


def test_a_missing_fixture_commit_refuses_the_run(tmp_path: Path) -> None:
    repo, _, _ = _repo(tmp_path)
    _case(tmp_path, "c1", fixture={"repo": str(repo), "commit": "0" * 40})
    _arms(tmp_path, {"label": "a", "command": ECHO})
    code, _, err = _start(tmp_path)
    assert (code, "fixture commit is not in its repository" in err) == (2, True)
    assert not (tmp_path / "out").exists()


def test_arms_run_in_alternation(tmp_path: Path) -> None:
    _case(tmp_path, "c1", "p1")
    _case(tmp_path, "c2", "p2")
    ledger = tmp_path / "ledger"
    log = 'echo "$1 $2" >> "$3"'
    _arms(
        tmp_path,
        {"label": "a", "command": ["sh", "-c", log, "sh", "a", "{prompt}", str(ledger)]},
        {"label": "b", "command": ["sh", "-c", log, "sh", "b", "{prompt}", str(ledger)]},
    )
    assert _start(tmp_path, "--repeats", "2")[0] == 0
    assert ledger.read_text().splitlines() == ["a p1", "b p1", "a p2", "b p2"] * 2


def test_a_second_start_skips_each_finished_run(tmp_path: Path) -> None:
    _case(tmp_path, "c1", "p1")
    _case(tmp_path, "c2", "p2")
    ledger = tmp_path / "ledger"
    _arms(
        tmp_path,
        {
            "label": "a",
            "command": ["sh", "-c", 'echo "$1" >> "$2"; echo ok', "sh", "{prompt}", str(ledger)],
        },
    )
    _start(tmp_path)
    (tmp_path / "out" / "runs" / "a" / "c2" / "0" / "record.json").unlink()
    assert _start(tmp_path)[0] == 0
    assert ledger.read_text().splitlines() == ["p1", "p2", "p2"]
    assert [r["case_id"] for r in _records(tmp_path, "a")] == ["c1", "c2"]


def test_a_second_start_with_another_arm_file_is_refused(tmp_path: Path) -> None:
    _case(tmp_path, "c1")
    _arms(tmp_path, {"label": "a", "command": ECHO})
    _start(tmp_path)
    _arms(tmp_path, {"label": "a", "command": ["true"]})
    code, _, err = _start(tmp_path)
    assert (code, "another case set, arm file or timeout" in err) == (2, True)


def test_a_resume_with_another_timeout_is_refused(tmp_path: Path) -> None:
    _case(tmp_path, "c1")
    _arms(tmp_path, {"label": "a", "command": ECHO})
    _start(tmp_path)
    code, _, err = _start(tmp_path, timeout="30")
    assert (code, "another case set, arm file or timeout" in err) == (2, True)


def test_a_resume_with_fewer_repeats_than_the_folder_holds_is_refused(tmp_path: Path) -> None:
    _case(tmp_path, "c1")
    _arms(tmp_path, {"label": "a", "command": ECHO})
    _start(tmp_path, "--repeats", "2")
    code, _, err = _start(tmp_path)
    assert (code, "the folder holds 2 repeats" in err) == (2, True)
    assert len(_records(tmp_path, "a")) == 2


def test_a_resume_with_more_repeats_adds_runs(tmp_path: Path) -> None:
    _case(tmp_path, "c1")
    _arms(tmp_path, {"label": "a", "command": ECHO})
    _start(tmp_path)
    assert _start(tmp_path, "--repeats", "2")[0] == 0
    assert [r["repeat"] for r in _records(tmp_path, "a")] == [0, 1]


def test_each_arm_gets_a_coverage_record_that_validates(tmp_path: Path) -> None:
    _case(tmp_path, "c1")
    _case(tmp_path, "c2")
    _arms(tmp_path, {"label": "a", "command": ECHO})
    _start(tmp_path, "--repeats", "2")
    coverage = json.loads((tmp_path / "out" / "a.coverage.json").read_text())
    assert validate(coverage, load_schema(COVERAGE_SCHEMA)) == []
    assert (coverage["cases_defined"], coverage["cases_run"], coverage["cases_judged"]) == (2, 2, 0)
    assert coverage["fixture_manifest_sha256"] is None


def test_an_arm_that_did_not_run_every_case_fails_loudly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _case(tmp_path, "c1")
    _case(tmp_path, "c2")
    _arms(tmp_path, {"label": "a", "command": ECHO})
    real = runner.run_one

    def crash_on_c2(
        plan: runner.Plan, arm: Arm, case: Case, repeat: int, cancel: runner.Cancel
    ) -> bool:
        if case.case_id == "c2":
            msg = "boom"
            raise RuntimeError(msg)
        return real(plan, arm, case, repeat, cancel)

    monkeypatch.setattr(runner, "run_one", crash_on_c2)
    code, _, err = _start(tmp_path)
    assert code == 1
    assert "a/c2/0: RuntimeError: boom" in err
    assert "arm a ran 1 of 2 cases in full" in err


def test_verdict_reads_two_record_files_that_run_wrote(tmp_path: Path) -> None:
    _case(tmp_path, "c1")
    _arms(tmp_path, {"label": "a", "command": ECHO}, {"label": "b", "command": ["true"]})
    _start(tmp_path)
    out, err = io.StringIO(), io.StringIO()
    files = ["--a", str(tmp_path / "out" / "a.jsonl"), "--b", str(tmp_path / "out" / "b.jsonl")]
    assert run(["verdict", *files], out, err) == 0
    assert out.getvalue().startswith("A 0/1 (0%)  B 0/1 (0%)")


@pytest.mark.parametrize("flag", [["--repeats", "0"], ["--jobs", "0"]])
def test_counts_below_one_are_refused(tmp_path: Path, flag: list[str]) -> None:
    _case(tmp_path, "c1")
    _arms(tmp_path, {"label": "a", "command": ECHO})
    assert _start(tmp_path, *flag)[0] == 2
