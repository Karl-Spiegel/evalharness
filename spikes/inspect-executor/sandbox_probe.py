"""Item 1 of round 3: the local sandbox's timeouts on a process tree, and a fresh clone in the sandbox.

    uv run --with inspect-ai==0.3.295 python spikes/inspect-executor/sandbox_probe.py OUT_DIR
Case "remote" runs fake_agent.sh 29.37 through sandbox().exec_remote(timeout=6); case "exec" through
sandbox().exec(timeout=6); case "clone" runs it for 1 s. Each case first clones a fixture repository
inside the sandbox. The sleep of 29.37 s is unique, so pgrep finds the grandchild that holds the pipe.
"""

import hashlib
import json
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from inspect_ai import Task, eval
from inspect_ai.dataset import MemoryDataset, Sample
from inspect_ai.model import ModelOutput
from inspect_ai.scorer import Score, Target, scorer
from inspect_ai.solver import Generate, TaskState, solver
from inspect_ai.util import ExecRemoteAwaitableOptions, sandbox

AGENT = Path(__file__).resolve().parent / "fake_agent.sh"
OUT = Path(sys.argv[1]).resolve()
SLEEP = "29.37"


def alive(pattern: str) -> list[str]:
    """The PIDs of live processes whose whole command line is the pattern."""
    return subprocess.run(["pgrep", "-fx", pattern], capture_output=True, text=True).stdout.split()


@solver
def clone_and_run():  # noqa: ANN201
    async def solve(state: TaskState, generate: Generate) -> TaskState:  # noqa: ARG001
        started = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        sid = str(state.sample_id)
        t0 = time.perf_counter()
        sb = sandbox()
        pwd = (await sb.exec(["pwd"])).stdout.strip()
        cl = await sb.exec(["git", "clone", "-q", "--no-hardlinks", str(OUT / "src-repo"), "repo"])
        head = (await sb.exec(["git", "rev-parse", "--short", "HEAD"], cwd="repo")).stdout.strip()
        print("CLONE", sid, "sandbox dir", pwd, "clone rc", cl.returncode, "HEAD", head)
        harness_ms = round((time.perf_counter() - t0) * 1000)
        secs = "1" if sid == "clone" else SLEEP
        cmd = [str(AGENT), secs, sid, str(OUT / "ledger")]
        failure, text = "none", None
        t1 = time.perf_counter()
        try:
            if sid == "remote":
                r = await sb.exec_remote(cmd, ExecRemoteAwaitableOptions(cwd="repo", timeout=6), stream=False)
            else:
                r = await sb.exec(cmd, cwd="repo", timeout=6)
            text = r.stdout if r.success else None
            failure = "none" if r.success else "framework_error"
        except TimeoutError as e:
            failure = "timeout"
            print("RAISED", sid, type(e).__name__)
        took = time.perf_counter() - t1
        print("TIMEOUT", sid, "returned after", round(took, 2), "s; live sleep", SLEEP, "now", alive(f"sleep {SLEEP}"))
        time.sleep(1)  # noqa: ASYNC251  one second for a kill signal to land
        print("TIMEOUT", sid, "one second later: live sleep", alive(f"sleep {SLEEP}"), "live agent shells", alive(f"bash {AGENT} {SLEEP} {sid} {OUT / 'ledger'}"))
        state.output = ModelOutput.from_content(model="fake-agent", content=text or "")
        state.metadata.update(answer_is_null=text is None, failure_class=failure, started_at=started,
                              wall_ms=round((time.perf_counter() - t0) * 1000), harness_ms=harness_ms)
        return state

    return solve


@scorer(metrics=[])
def record_writer():  # noqa: ANN201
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
        with (OUT / "report.jsonl").open("a") as f:
            f.write(json.dumps(rec) + "\n")
        return Score(value={"overall": "unscored", "failure_class": m["failure_class"]}, metadata={"record": rec})

    return score


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    src = OUT / "src-repo"
    if not src.exists():
        subprocess.run(["git", "init", "-q", str(src)], check=True)
        (src / "README").write_text("fixture\n")
        subprocess.run(["git", "-C", str(src), "add", "."], check=True)
        subprocess.run(["git", "-C", str(src), "-c", "user.name=s", "-c", "user.email=s@x", "commit", "-qm", "f"], check=True)
    cases = [Sample(id=i, input="review") for i in ("remote", "exec", "clone")]
    task = Task(dataset=MemoryDataset(cases), solver=clone_and_run(), scorer=record_writer(), sandbox="local")
    t = time.perf_counter()
    [log] = eval(task, model="mockllm/model", max_samples=1, fail_on_error=False, log_dir=str(OUT / "logs"), display="plain")
    print("RUN status", log.status, "seconds", round(time.perf_counter() - t, 1))
    for s in log.samples or []:
        print("SAMPLE", s.id, "scores", {k: v.value for k, v in (s.scores or {}).items()}, "error", s.error and s.error.message[:80])
    for line in (OUT / "report.jsonl").read_text().splitlines():
        r = json.loads(line)
        print("REC", r["case_id"], r["failure_class"], "wall_ms", r["latency"]["wall_ms"], "answer", r["response_text"])
