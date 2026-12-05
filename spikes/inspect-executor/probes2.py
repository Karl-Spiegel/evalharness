"""Follow-up probes: score_on_error, a hook that raises LimitExceededError, epoch reducers.

uv run --with inspect-ai==0.3.295 python spikes/inspect-executor/probes2.py OUT_DIR
"""

import sys
from pathlib import Path

from inspect_ai import Task, eval
from inspect_ai.dataset import MemoryDataset, Sample
from inspect_ai.hooks import Hooks, RunStart, hooks
from inspect_ai.scorer import Score, Target, mean, scorer
from inspect_ai.solver import Generate, TaskState, solver
from inspect_ai.util import LimitExceededError

OUT = Path(sys.argv[1]).resolve()
SEEN: list[str] = []


@solver
def crash_one():  # noqa: ANN201
    async def solve(state: TaskState, generate: Generate) -> TaskState:  # noqa: ARG001
        if state.sample_id == "crash":
            raise RuntimeError("system under test crashed")
        return state

    return solve


@scorer(metrics=[mean()])
def note():  # noqa: ANN201
    async def score(state: TaskState, target: Target) -> Score:  # noqa: ARG001
        SEEN.append(f"{state.sample_id}/{state.epoch}")
        if state.sample_id == "alt":
            return Score(value=state.epoch % 2 == 0 and 1 or 0)
        return Score(value=1 if state.sample_id == "pass" else 0)

    return score


def task(ids: list[str]) -> Task:
    return Task(dataset=MemoryDataset([Sample(id=i, input=i) for i in ids]), solver=crash_one(), scorer=note())


# P1. score_on_error=True: does the scorer run for the errored sample?
[log] = eval(task(["pass", "crash"]), model="mockllm/model", fail_on_error=False, score_on_error=True,
             log_dir=str(OUT / "soe"), display="none")
print("P1 score_on_error: scorer saw", sorted(SEEN),
      {s.id: (bool(s.error), {k: v.value for k, v in (s.scores or {}).items()}) for s in log.samples or []})

# P3. Epoch reducers: one sample scored 0, 1, 0 over three epochs.
SEEN.clear()
[log] = eval(task(["alt"]), model="mockllm/model", epochs=3, log_dir=str(OUT / "epochs"), display="none")
print("P3 epochs: sample rows", len(log.samples or []), [s.scores["note"].value for s in log.samples or []],
      "reductions", [[r.value for r in red.samples] for red in log.reductions or []],
      "metric", log.results.scores[0].metrics["mean"].value)


# P2. A run-start hook that raises LimitExceededError.
@hooks(name="gate", description="a gate that refuses the run")
class Gate(Hooks):
    async def on_run_start(self, data: RunStart) -> None:
        raise LimitExceededError("custom", value=1, limit=0, message="missing credentials")


SEEN.clear()
try:
    eval(task(["pass", "crash"]), model="mockllm/model", fail_on_error=False, log_dir=str(OUT / "gate"), display="none")
    print("P2 run went on; scorer saw", SEEN)
except LimitExceededError as e:
    print("P2 eval() raised", type(e).__name__, e.message, "; scorer saw", SEEN)
