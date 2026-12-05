"""Research findings 1, 2, 4 and 6 of issue 10, each tested by a run.

uv run --with inspect-ai==0.3.295 python spikes/inspect-executor/probes.py OUT_DIR
"""

import json
import subprocess
import sys
from pathlib import Path

from inspect_ai import Task, eval
from inspect_ai.dataset import MemoryDataset, Sample
from inspect_ai.hooks import Hooks, RunStart, TaskStart, hooks
from inspect_ai.log import read_eval_log, write_eval_log
from inspect_ai.scorer import Score, Target, accuracy, scorer
from inspect_ai.solver import Generate, TaskState, solver

OUT = Path(sys.argv[1]).resolve()
CALLS = {"setup": 0}


@hooks(name="refuse", description="a pre-flight gate that tries to refuse the run")
class Refuse(Hooks):
    async def on_run_start(self, data: RunStart) -> None:
        raise RuntimeError("GATE: credentials missing, refuse the run")

    async def on_task_start(self, data: TaskStart) -> None:
        raise RuntimeError("GATE: fixture manifest stale, refuse the task")


@solver
def setup_counter():  # noqa: ANN201
    async def solve(state: TaskState, generate: Generate) -> TaskState:  # noqa: ARG001
        CALLS["setup"] += 1
        return state

    return solve


@solver
def maybe_crash():  # noqa: ANN201
    async def solve(state: TaskState, generate: Generate) -> TaskState:  # noqa: ARG001
        if state.sample_id == "crash":
            raise RuntimeError("system under test crashed")
        return state

    return solve


@scorer(metrics=[accuracy()])
def numeric():  # noqa: ANN201
    async def score(state: TaskState, target: Target) -> Score:  # noqa: ARG001
        kind = state.sample_id
        if kind == "unscored":
            return Score.unscored()
        return Score(value=1 if kind == "pass" else 0)

    return score


@scorer(metrics=[accuracy()])
def strings():  # noqa: ANN201
    async def score(state: TaskState, target: Target) -> Score:  # noqa: ARG001
        return Score(value=str(state.sample_id), answer=None)

    return score


ids = ["pass", "fail", "unscored", "crash"]
task = Task(
    name="probe",
    dataset=MemoryDataset([Sample(id=i, input=i) for i in ids]),
    setup=setup_counter(),
    solver=maybe_crash(),
    scorer=[numeric(), strings()],
)
[log] = eval(task, model="mockllm/model", fail_on_error=False, log_dir=str(OUT / "probe-logs"), display="none")
print("F2 hooks raised; run status:", log.status, "samples run:", len(log.samples or []))
print("F2 setup solver calls for", len(ids), "samples:", CALLS["setup"])
for s in log.results.scores:
    print("F1", s.name, "scored_samples:", s.scored_samples, "unscored_samples:", s.unscored_samples,
          {k: v.value for k, v in s.metrics.items()})
for smp in log.samples or []:
    print("F1 sample", smp.id, "error:", bool(smp.error), "scores:", {k: v.value for k, v in (smp.scores or {}).items()})

# F6: a log written by hand as plain JSON, read back, converted to .eval, bundled for static view.
hand = {
    "version": 2,
    "status": "success",
    "eval": {
        "task": "hand_written",
        "task_id": "t1",
        "run_id": "r1",
        "created": "2026-12-05T00:00:00+00:00",
        "model": "none/none",
        "dataset": {"name": "hand", "samples": 1},
        "config": {},
        "packages": {},
    },
    "samples": [
        {
            "id": "inv-01",
            "epoch": 1,
            "input": "replay inv-01",
            "target": "",
            "messages": [],
            "output": {"model": "none", "choices": []},
            "scores": {"record_writer": {"value": {"overall": "pass"}, "metadata": {"record": {"case_id": "inv-01"}}}},
            "metadata": {},
        }
    ],
}
(OUT / "hand.json").write_text(json.dumps(hand))
back = read_eval_log(str(OUT / "hand.json"))
print("F6 read hand JSON:", back.eval.task, len(back.samples or []), back.samples[0].scores["record_writer"].value)
write_eval_log(back, str(OUT / "hand-logs" / "hand.eval"))
print("F6 converted:", read_eval_log(str(OUT / "hand-logs" / "hand.eval")).status)
b = subprocess.run(["inspect", "view", "bundle", "--log-dir", str(OUT / "hand-logs"), "--output-dir", str(OUT / "bundle"), "--overwrite"],
                   capture_output=True, text=True, check=False)
print("F6 bundle exit:", b.returncode, b.stderr[-300:], sorted(p.name for p in (OUT / "bundle").glob("*"))[:10])
