"""Item 2 of round 3: sandbox_agent_bridge with the real CLI arms under their logins.

    uv run --no-project --python 3.14 --with inspect-ai==0.3.295 --with 'anthropic>=2' --with openai \
        python spikes/inspect-executor/bridge_probe.py OUT_DIR ARM MODEL [EXTRA...]
The project overlay (uv run --with) keeps the project's anthropic 1.9.0, which the Anthropic bridge refuses.
MODEL mockllm/tool makes the mock ask for one Bash tool call. For codex, pass the provider override as EXTRA:
    -c 'model_provider="inspect"' -c 'model_providers.inspect={name="inspect",base_url="http://localhost:13131/v1",wire_api="responses"}'
ARM is claude or codex; MODEL is the eval model that the bridge routes to (mockllm/model, or a real one).
EXTRA arguments go to the CLI before the prompt. Each run starts the CLI once: one call of the budget.
"""

import sys
import time

from inspect_ai import Task, eval
from inspect_ai.agent import sandbox_agent_bridge
from inspect_ai.dataset import MemoryDataset, Sample
from inspect_ai.log import read_eval_log
from inspect_ai.solver import Generate, TaskState, solver
from inspect_ai.util import ExecRemoteAwaitableOptions, sandbox

OUT, ARM, MODEL, EXTRA = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4:]
CMD = {
    "claude": ["claude", "-p", "--model", "haiku", "--output-format", "json", *EXTRA, "Reply with the single word ok."],
    "codex": ["codex", "exec", "--skip-git-repo-check", "--sandbox", "read-only", "-c", "model_reasoning_effort=low", *EXTRA,
              "Reply with the single word ok."],
}[ARM]
ENV = {"claude": {"ANTHROPIC_BASE_URL": "http://localhost:13131"}, "codex": {"OPENAI_BASE_URL": "http://localhost:13131/v1"}}[ARM]


@solver
def cli_in_bridge():  # noqa: ANN201
    async def solve(state: TaskState, generate: Generate) -> TaskState:  # noqa: ARG001
        t = time.perf_counter()
        async with sandbox_agent_bridge(state) as bridge:
            r = await sandbox().exec_remote(CMD, ExecRemoteAwaitableOptions(env=ENV, timeout=180), stream=False)
        print("CLI", ARM, "rc", r.returncode, "seconds", round(time.perf_counter() - t, 1))
        print("CLI stdout", r.stdout[-600:].replace("\n", " | "))
        print("CLI stderr", r.stderr[-600:].replace("\n", " | "))
        return bridge.state and state

    return solve


if __name__ == "__main__":
    model = MODEL
    if MODEL == "mockllm/tool":  # the mock asks for one Bash tool call, then answers
        from inspect_ai.model import ModelOutput, get_model

        model = get_model("mockllm/model", custom_outputs=[
            ModelOutput.for_tool_call(model="mockllm", tool_name="Bash", tool_arguments={"command": "echo tool-ran", "description": "probe"}),
            ModelOutput.from_content(model="mockllm", content="done"),
        ])
    task = Task(dataset=MemoryDataset([Sample(id=ARM, input="ok")]), solver=cli_in_bridge(), sandbox="local")
    try:
        [log] = eval(task, model=model, fail_on_error=False, log_dir=f"{OUT}/logs", display="none")
    except Exception as e:  # noqa: BLE001
        print("EVAL raised", type(e).__name__, str(e)[:400].replace("\n", " | "))
        sys.exit(0)
    print("RUN", ARM, MODEL, "status", log.status, "error", log.error and log.error.message[:400])
    for s in read_eval_log(log.location).samples or []:
        print("SAMPLE error", s.error and s.error.message[:300].replace("\n", " | "))
        kinds = [e.event for e in s.events]
        print("EVENTS", {k: kinds.count(k) for k in sorted(set(kinds))})
        for e in s.events:
            if e.event == "model":
                u = e.output.usage
                print("MODEL event model", e.model, "served", e.output.model, "usage", u and (u.input_tokens, u.output_tokens),
                      "error", e.error and e.error[:200], "text", repr(e.output.completion[:60]))
            if e.event == "tool":
                print("TOOL event", e.function)
            if e.event == "model" and e.output.message.tool_calls:
                print("MODEL asked for tools", [(c.function, c.arguments) for c in e.output.message.tool_calls])
