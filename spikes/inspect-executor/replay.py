"""Outcome A: a Task over the two fixture arms, a replay solver, a scorer that writes records.

Run from the worktree root:
    uv run --with inspect-ai==0.3.295 python spikes/inspect-executor/replay.py OUT_DIR
Writes OUT_DIR/report-a.jsonl, OUT_DIR/report-b.jsonl and the .eval logs in OUT_DIR/logs.
"""

import hashlib
import json
import sys
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from inspect_ai import Task, eval
from inspect_ai.dataset import MemoryDataset, Sample
from inspect_ai.model import ModelOutput
from inspect_ai.scorer import Score, Target, scorer
from inspect_ai.solver import Generate, TaskState, solver

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests" / "fixtures"


def overall(criteria: dict[str, dict[str, object]]) -> str:
    """The schema rule: fail if any gating fail; else unscored if any gating unscored; else pass."""
    gating = [c["verdict"] for c in criteria.values() if c["gating"]]
    if "fail" in gating:
        return "fail"
    if "unscored" in gating:
        return "unscored"
    return "pass"


@solver
def replay():  # noqa: ANN201
    """Replay the stored response_text; set an explicit null marker for no answer."""

    async def solve(state: TaskState, generate: Generate) -> TaskState:  # noqa: ARG001
        t0 = time.perf_counter()
        stored = state.metadata["record"]["response_text"]
        state.output = ModelOutput.from_content(model="replay", content=stored if stored is not None else "")
        state.metadata["answer_is_null"] = stored is None
        state.metadata["started_at"] = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        state.metadata["wall_ms"] = round((time.perf_counter() - t0) * 1000)
        state.metadata["harness_ms"] = state.metadata["wall_ms"]  # replay: all of it is harness work
        return state

    return solve


@scorer(metrics=[])
def record_writer(out: Path):  # noqa: ANN201
    """Write one evalharness record for each sample and epoch; return string verdicts."""

    async def score(state: TaskState, target: Target) -> Score:  # noqa: ARG001
        src = state.metadata["record"]
        text = None if state.metadata["answer_is_null"] else state.output.completion
        criteria = src["criteria"]  # the replayed judge; a real run asks a grader here
        rec = dict(
            src,
            repeat=state.epoch - 1,
            response_text=text,
            response_sha256=None if text is None else hashlib.sha256(text.encode()).hexdigest(),
            overall=overall(criteria),
            latency={"wall_ms": state.metadata["wall_ms"], "harness_ms": state.metadata["harness_ms"]},
            started_at=state.metadata["started_at"],
        )
        with out.open("a") as f:
            f.write(json.dumps(rec) + "\n")
        value = {name: c["verdict"] for name, c in criteria.items()} | {"overall": rec["overall"]}
        return Score(value=value, answer=text, metadata={"record": rec})

    return score


def arm_task(arm: str, out_dir: Path) -> Task:
    """One task for one arm: the dataset is the fixture records of that arm."""
    lines = (FIXTURES / f"arm-{arm}.jsonl").read_text().splitlines()
    samples = [
        Sample(id=r["case_id"], input=f"replay {r['case_id']}", metadata={"record": r})
        for r in map(json.loads, filter(str.strip, lines))
    ]
    out = out_dir / f"report-{arm}.jsonl"
    out.unlink(missing_ok=True)
    return Task(name=f"replay_{arm}", dataset=MemoryDataset(samples), solver=replay(), scorer=record_writer(out))


if __name__ == "__main__":
    out_dir = Path(sys.argv[1]).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    logs = eval(
        [arm_task("a", out_dir), arm_task("b", out_dir)],
        model="mockllm/model",
        epochs=3,
        fail_on_error=False,
        log_dir=str(out_dir / "logs"),
        display="none",
    )
    for log in logs:
        print(log.eval.task, log.status, log.location, "samples:", len(log.samples or []))
    for log in logs:  # the headline from the log alone: every per-epoch row; passes from Score.value
        rows = log.samples or []
        sc = [(s.scores or {}).get("record_writer") for s in rows]
        print("DENOM", log.eval.task, "passes/rows", f"{sum(1 for v in sc if v and v.value['overall'] == 'pass')}/{len(rows)}",
              "rows without score", sc.count(None), "overall", Counter(v.value["overall"] for v in sc if v))
        print("ORDER", log.eval.task, "first start", min(s.started_at for s in rows), "last end", max(s.completed_at for s in rows))
    print("NATIVE", (s := logs[0].samples[0]).id, s.epoch, "Score.value", s.scores["record_writer"].value, "events", Counter(e.event for e in s.events))
    print("NATIVE EvalSample fields", sorted(type(s).model_fields), "Score fields", sorted(type(s.scores["record_writer"]).model_fields))
