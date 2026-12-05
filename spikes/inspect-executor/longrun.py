"""Question C: one long subprocess for each sample in a fresh clone; workers, timeout, resume.

    uv run --with inspect-ai==0.3.295 python spikes/inspect-executor/longrun.py run OUT_DIR
    uv run --with inspect-ai==0.3.295 python spikes/inspect-executor/longrun.py retry LOG_FILE OUT_DIR
Each sample sleeps; case "slow" sleeps past the timeout. The fake agent appends to OUT_DIR/ledger.
"""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

from inspect_ai import Task, eval, eval_retry, task
from inspect_ai.dataset import MemoryDataset, Sample
from inspect_ai.model import ModelOutput
from inspect_ai.scorer import Score, Target, scorer
from inspect_ai.solver import Generate, TaskState, solver
from inspect_ai.util import subprocess as inspect_subprocess

AGENT = Path(__file__).resolve().parent / "fake_agent.sh"
TIMEOUT_S = 6
# inspect: inspect_ai.util.subprocess(timeout=); limit: Task(time_limit=); coreutils: wrap in timeout(1).
MODE = os.environ.get("LONGRUN_MODE", "coreutils")


def repo(out: Path) -> Path:
    """A tiny source repository with one commit: the fixture each sample clones."""
    src = out / "src-repo"
    if not src.exists():
        src.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(src)], check=True)
        (src / "README").write_text("fixture\n")
        subprocess.run(["git", "-C", str(src), "add", "."], check=True)
        subprocess.run(["git", "-C", str(src), "-c", "user.name=s", "-c", "user.email=s@x", "commit", "-qm", "f"], check=True)
    return src


@solver
def clone_and_run(out: Path):  # noqa: ANN201
    """Clone the fixture, run the agent command with a timeout, read the output file or stdout."""

    async def solve(state: TaskState, generate: Generate) -> TaskState:  # noqa: ARG001
        started = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        t0 = time.perf_counter()
        work = Path(tempfile.mkdtemp(prefix=f"case-{state.sample_id}-", dir=out))
        clone = work / "repo"
        subprocess.run(["git", "clone", "-q", "--no-hardlinks", str(repo(out)), str(clone)], check=True)
        outfile = work / "answer.md" if state.metadata["use_file"] else None
        harness_ms = round((time.perf_counter() - t0) * 1000)
        args = [str(AGENT), str(state.metadata["sleep_s"]), str(state.sample_id), str(out / "ledger")]
        failure, text = "none", None
        cmd = [*args, *([str(outfile)] if outfile else [])]
        try:
            if MODE == "coreutils":
                r = await inspect_subprocess(["timeout", "-k", "2", str(TIMEOUT_S), *cmd], cwd=str(clone))
                if r.returncode in {124, 137}:
                    raise TimeoutError
            else:
                r = await inspect_subprocess(cmd, cwd=str(clone), timeout=TIMEOUT_S if MODE == "inspect" else None)
            if not r.success:
                failure = "framework_error"
            elif outfile and outfile.is_file():
                text = outfile.read_text()
            else:
                text = r.stdout
        except TimeoutError:
            failure = "timeout"
        state.output = ModelOutput.from_content(model="fake-agent", content=text or "")
        state.metadata.update(
            answer_is_null=text is None, failure_class=failure, started_at=started,
            wall_ms=round((time.perf_counter() - t0) * 1000), harness_ms=harness_ms,
        )
        return state

    return solve


@scorer(metrics=[])
def record_writer(out: Path):  # noqa: ANN201
    """One record per sample and epoch; no judge in this probe, so criteria are unscored."""

    async def score(state: TaskState, target: Target) -> Score:  # noqa: ARG001
        m = state.metadata
        text = None if m["answer_is_null"] else state.output.completion
        rec = {
            "schema_version": "1", "case_id": str(state.sample_id), "arm": "fake", "repeat": state.epoch - 1,
            "response_text": text, "response_sha256": None if text is None else hashlib.sha256(text.encode()).hexdigest(),
            "criteria": {"answered": {"verdict": "unscored", "gating": True, "reason": None, "graded": None}},
            "overall": "unscored", "judge": None,
            "cost": {"basis": "unpriced", "amount": None, "currency": None, "price_snapshot_date": None},
            "latency": {"wall_ms": m["wall_ms"], "harness_ms": m["harness_ms"]},
            "failure_class": m["failure_class"],
            "provenance": {"served_model": None, "provider": None, "sampling": None, "weights_digest": None},
            "started_at": m["started_at"],
        }
        with (out / "report.jsonl").open("a") as f:
            f.write(json.dumps(rec) + "\n")
        return Score(value={"overall": "unscored", "failure_class": m["failure_class"]}, metadata={"record": rec})

    return score


@task
def longrun(out: str) -> Task:
    """Eight cases of 4 s each, one of 30 s (past the 6 s timeout); half answer through a file."""
    o = Path(out)
    cases = [Sample(id=f"c{i}", input="review", metadata={"sleep_s": 4, "use_file": i % 2 == 0}) for i in range(8)]
    cases.append(Sample(id="slow", input="review", metadata={"sleep_s": 30, "use_file": False}))
    if os.environ.get("LONGRUN_ONLY_SLOW"):
        cases = cases[-2:]
    limit = TIMEOUT_S if MODE == "limit" else None
    return Task(dataset=MemoryDataset(cases), solver=clone_and_run(o), scorer=record_writer(o), time_limit=limit)


if __name__ == "__main__":
    if sys.argv[1] == "run":
        out = Path(sys.argv[2]).resolve()
        out.mkdir(parents=True, exist_ok=True)
        eval(longrun(str(out)), model="mockllm/model", max_samples=2, fail_on_error=False,
             log_dir=str(out / "logs"), log_buffer=1, display="plain")
    else:
        [log] = eval_retry(sys.argv[2], max_samples=2, log_dir=str(Path(sys.argv[3]).resolve() / "logs"), display="plain")
        print("retry:", log.status, len(log.samples or []))
