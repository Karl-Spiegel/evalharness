"""Question D: the grader is the claude command line (login, no API key), as an Inspect model provider.

    uv run --with inspect-ai==0.3.295 python spikes/inspect-executor/judge_cli.py OUT_DIR
One real call: claude -p --model haiku. The grader goes through Inspect's model_graded_qa unchanged.
"""

import json
import sys
from collections import Counter
from pathlib import Path

from inspect_ai import Task, eval
from inspect_ai.dataset import Sample
from inspect_ai.model import (
    ChatMessage,
    GenerateConfig,
    ModelAPI,
    ModelOutput,
    ModelUsage,
    modelapi,
)
from inspect_ai.scorer import model_graded_qa
from inspect_ai.solver import Generate, TaskState, solver
from inspect_ai.tool import ToolChoice, ToolInfo
from inspect_ai.util import subprocess


@modelapi(name="claudecli")
class ClaudeCli(ModelAPI):
    """claudecli/<model>: one claude -p call per generate; the prompt goes on stdin."""

    def __init__(self, model_name: str, base_url: str | None = None, api_key: str | None = None,
                 config: GenerateConfig = GenerateConfig(), **model_args: object) -> None:  # noqa: B008
        super().__init__(model_name=model_name, base_url=base_url, api_key=api_key, config=config)

    async def generate(self, input: list[ChatMessage], tools: list[ToolInfo], tool_choice: ToolChoice,  # noqa: A002, ARG002
                       config: GenerateConfig) -> ModelOutput:  # noqa: ARG002
        prompt = "\n\n".join(m.text for m in input)
        r = await subprocess(["claude", "-p", "--model", self.model_name, "--output-format", "json"], input=prompt, timeout=300)
        if not r.success:
            raise RuntimeError(f"claude -p exit {r.returncode}: {r.stderr[-300:]}")
        out = json.loads(r.stdout)
        served = next(iter(out.get("modelUsage") or {}), self.model_name)
        result = ModelOutput.from_content(model=served, content=out["result"])
        u = out.get("usage") or {}
        result.usage = ModelUsage(input_tokens=u.get("input_tokens", 0), output_tokens=u.get("output_tokens", 0),
                                  total_tokens=u.get("input_tokens", 0) + u.get("output_tokens", 0),
                                  total_cost=out.get("total_cost_usd"))
        return result


@solver
def fixed_answer():  # noqa: ANN201
    async def solve(state: TaskState, generate: Generate) -> TaskState:  # noqa: ARG001
        state.output = ModelOutput.from_content(model="replay", content="Shelf B3 holds 42 units.")
        return state

    return solve


if __name__ == "__main__":
    out = Path(sys.argv[1]).resolve()
    task = Task(
        dataset=[Sample(id="inv-01", input="How many units of KD-114 are on shelf B3?", target="42 units")],
        solver=fixed_answer(),
        scorer=model_graded_qa(model="claudecli/haiku"),
    )
    [log] = eval(task, model="mockllm/model", log_dir=str(out / "logs"), display="none")
    s = (log.samples or [])[0]
    score = next(iter(s.scores.values()))
    print("status:", log.status, "score:", score.value, "explanation tail:", repr((score.explanation or "")[-160:]))
    print("events:", Counter(e.event for e in s.events))
    for e in s.events:
        if e.event == "model":
            print("model event:", e.model, "role:", getattr(e, "role", None), "served:", e.output.model, "usage:", e.output.usage)
