"""Follow-up probes: score_on_error, a run-start gate, epoch reducers, null and empty output, sample IDs, packages.

uv run --with inspect-ai==0.3.295 python spikes/inspect-executor/probes2.py OUT_DIR
"""

import importlib.metadata as md
import json
import subprocess
import sys
from pathlib import Path

from inspect_ai import Task, eval
from inspect_ai.dataset import MemoryDataset, Sample
from inspect_ai.hooks import Hooks, RunStart, hooks
from inspect_ai.log import read_eval_log
from inspect_ai.model import ModelOutput
from inspect_ai.scorer import Score, Target, mean, scorer
from inspect_ai.solver import Generate, TaskState, solver
from inspect_ai.util import LimitExceededError

OUT = Path(sys.argv[1]).resolve()
SEEN: list[str] = []
SOLVED: list[str] = []


@solver
def crash_one():  # noqa: ANN201
    async def solve(state: TaskState, generate: Generate) -> TaskState:  # noqa: ARG001
        SOLVED.append(str(state.sample_id))
        if state.sample_id == "crash":
            raise RuntimeError("system under test crashed")
        if state.sample_id == "gen":
            state = await generate(state)
        if state.sample_id == "empty":
            state.output = ModelOutput.from_content(model="m", content="")
        return state

    return solve


@scorer(metrics=[mean()])
def note():  # noqa: ANN201
    async def score(state: TaskState, target: Target) -> Score:  # noqa: ARG001
        SEEN.append(f"{state.sample_id}/{state.epoch}")
        if state.sample_id == "alt":
            return Score(value=state.epoch % 2 == 0 and 1 or 0)
        return Score(value=1 if state.sample_id == "pass" else 0, answer=None if state.sample_id == "untouched" else state.output.completion)

    return score


def task(ids: list[str]) -> Task:
    return Task(dataset=MemoryDataset([Sample(id=i, input=i) for i in ids]), solver=crash_one(), scorer=note())


# P1. score_on_error off and on: the rows in the log, their scores, the scorer calls, and the mean metric.
for flag in (False, True):
    SEEN.clear()
    [log] = eval(task(["pass", "crash"]), model="mockllm/model", fail_on_error=False, score_on_error=flag,
                 log_dir=str(OUT / f"soe-{flag}"), display="none")
    print("P1 score_on_error", flag, "rows", {s.id: (bool(s.error), {k: v.value for k, v in (s.scores or {}).items()}) for s in log.samples or []},
          "scorer saw", sorted(SEEN), "mean", log.results.scores[0].metrics["mean"].value)

# P3. Epoch reducers: one sample scored 0, 1, 0 over three epochs.
SEEN.clear()
[log] = eval(task(["alt"]), model="mockllm/model", epochs=3, log_dir=str(OUT / "epochs"), display="none")
print("P3 epochs: sample rows", len(log.samples or []), [s.scores["note"].value for s in log.samples or []],
      "reductions", [[r.value for r in red.samples] for red in log.reductions or []],
      "metric", log.results.scores[0].metrics["mean"].value)

# P4. An untouched output against an explicit empty answer, read back from the log file.
[log] = eval(task(["untouched", "empty", "gen"]), model="mockllm/model", log_dir=str(OUT / "null"), display="none")
for s in read_eval_log(log.location).samples or []:
    print("P4", s.id, "choices", len(s.output.choices), "completion", repr(s.output.completion), "Score.answer", repr(s.scores["note"].answer), "model events", sum(e.event == "model" for e in s.events))

# P6. Two arms in one task: a repeated sample ID, then arm-qualified IDs in alternation, one worker.
for ids in (["x", "x"], ["a/1", "b/1", "a/2", "b/2"]):
    try:
        [log] = eval(Task(dataset=MemoryDataset([Sample(id=i, input=i) for i in ids])), model="mockllm/model", max_samples=1, log_dir=str(OUT / "ids"), display="none")
        print("P6", ids, log.status, "start order", [s.id for s in sorted(log.samples or [], key=lambda s: s.started_at)])
    except Exception as e:  # noqa: BLE001
        print("P6", ids, "raised", type(e).__name__, str(e)[:100])

# P7. Packages that inspect-ai adds to the project environment (uv run --with overlays the project venv).
proj = subprocess.run(["uv", "pip", "list", "--format=json", "--python", ".venv/bin/python"], capture_output=True, text=True, check=True)
have = {p["name"].lower().replace("_", "-") for p in json.loads(proj.stdout)}
here = {d.metadata["Name"].lower().replace("_", "-") for d in md.distributions()}
print("P7 packages: project", len(have), "added by inspect-ai", len(here - have))


# P2. A run-start hook that raises LimitExceededError.
@hooks(name="gate", description="a gate that refuses the run")
class Gate(Hooks):
    async def on_run_start(self, data: RunStart) -> None:
        raise LimitExceededError("custom", value=1, limit=0, message="missing credentials")


SEEN.clear()
SOLVED.clear()
try:
    eval(task(["pass", "crash"]), model="mockllm/model", fail_on_error=False, log_dir=str(OUT / "gate"), display="none")
    print("P2 run went on; scorer saw", SEEN)
except LimitExceededError as e:
    print("P2 eval() raised", type(e).__name__, e.message, "; solver saw", SOLVED, "; scorer saw", SEEN)
