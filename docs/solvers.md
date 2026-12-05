# Solvers: run a case set against a command line

`evalharness run` runs each case of a case set against each arm and writes one unjudged record for each run. An arm is a command template. To change the system under test, change the template: `claude -p …` or `codex exec …`.

```
uv run evalharness run --cases CASES --arms arms.json --out OUT --timeout 900 [--repeats 3] [--jobs 2]
```

## The case set

One folder for each case. The folder name is the case id.

```
CASES/
  review-001/
    prompt.md      the prompt, as UTF-8 text
    case.json      the criteria and an optional fixture
    input/         optional; each run gets a read-only copy
```

`case.json`:

```json
{
  "criteria": [
    {"name": "found", "text": "A finding describes the off-by-one in parse_range.", "gating": true}
  ],
  "fixture": {"repo": "../../repos/service", "commit": "<full commit id>"}
}
```

- `criteria`: at least one, with unique names, and at least one with `gating` true. The run copies the name and `gating` into the record. The judge reads `text` later. A record without a judge must have `overall` `unscored`, and the overall rule gives `pass` when no criterion gates.
- `fixture` (optional): a git repository (a path relative to the case folder, or absolute) and a full commit id. Each run gets a fresh repository with the history up to that commit only, and no remote. A later commit cannot leak into the run.

## The arm file

A JSON list of arms:

```json
[
  {
    "label": "claude-haiku",
    "command": ["claude", "-p", "--model", "haiku", "{prompt}"]
  },
  {
    "label": "codex-low",
    "command": ["codex", "exec", "--skip-git-repo-check", "--sandbox", "read-only",
                "-c", "model_reasoning_effort=low", "-C", "{work}", "{prompt}"],
    "answer_file": "answer.md",
    "env": {"PATH": "/opt/stubs/bin:$PATH"}
  }
]
```

- `command`: the argument list. The run starts it with no shell. A prompt then reaches the command as one argument, and no quote in it can run as shell text. To use a shell, write `["sh", "-c", "…", "sh", "{prompt_file}"]` and read the arguments in the script.
- Placeholders: `{prompt}` (the prompt text), `{prompt_file}` (a file with the prompt), `{work}` (the clone, or an empty folder when the case has no fixture), `{input}` (the read-only input copy), `{output}` (an empty folder). Another name in braces is an error. Each path is absolute, also with a relative `--out`. The command runs in `{work}`, with stdin closed.
- `answer_file` (optional): a path in `{output}`. When the command writes that file, it is the answer. Else stdout is the answer.
- `env` (optional): extra environment. A value can use the placeholders and `$NAME` of the environment of the run. The run expands `$NAME` in the arm file text first, then fills the placeholders, so a `$` in the prompt reaches the command as written.
- Each record has `provenance` with `served_model`, `provider`, `sampling` and `weights_digest` null: a command does not report what served it, and the run does not guess.

## What each run writes

`OUT/runs/<arm>/<case>/<repeat>/` holds the clone (`work/`), `input/`, `output/`, `prompt.md`, the raw `stdout` and `stderr`, `exit.json` (the exit status, or null at a timeout) and `record.json`. At the end, the run writes `OUT/<arm>.jsonl` (the records, valid against `docs/contract/record.schema.json`) and `OUT/<arm>.coverage.json` (`docs/contract/coverage.schema.json`).

| What happened | `response_text` | `failure_class` |
|---|---|---|
| Exit 0 | the answer file, else stdout (an empty stdout is `""`) | `none` |
| Exit 0, but the clone has a changed tracked file or HEAD moved | the answer | `tool_error` |
| Exit 0, but the answer is not UTF-8 | null | `parse_error` |
| Exit status not 0 | null | `no_answer` |
| The timeout | null | `timeout` |
| The clone, the input copy or the start of the command failed | null | `framework_error` |

- A changed fixture is `tool_error`: the system under test changed the fixture through its tools, and the harness did not fail. The answer stays in the record. An untracked file in the clone is not a change.
- The timeout kills the whole process group of the command, grandchildren included. stdout and stderr go to files, so a grandchild cannot hold the run open.
- `wall_ms` runs from the start of the run to its record. `harness_ms` is `wall_ms` minus the time of the command: the clone, the copies and the checks.
- Records are unjudged: each criterion is `unscored`, `judge` is null, `overall` is `unscored`, and the cost basis is `unpriced`. `evalharness judge` judges them (`docs/judge.md`).

## Order, resume and refusals

- The runs start in this order: each repeat, each case, and the arms in alternation (protocol step 8). `--jobs` runs that many at the same time, in the same order.
- A second start with the same `--out` skips each run that has a `record.json`. It removes the folder of an unfinished run and runs it again. So no record is written twice.
- `OUT/run.json` holds the digests of the case set and the arm file, the timeout and the repeat count. A start with another case set, arm file or timeout in the same `--out` is refused. More repeats are allowed; fewer repeats than the folder holds are refused.
- A fixture commit that is not in its repository refuses the run before any command starts (exit 2).
- A run that crashed the harness writes no record. Then its arm did not run every case: the command names the arm on stderr and exits 1 (protocol step 5). Start it again to finish the arm.
- A `framework_error` run keeps its record in the JSONL as evidence, but does not count in `cases_run`: the system did not run. Its arm is incomplete and the command exits 1. A second start skips it; remove its run folder to run it again.
- SIGINT or SIGTERM stops the campaign: no new run starts, and the process group of each active command is killed. A run whose command the stop killed writes no record. A command that exited before the stop keeps its record. A fixture clone in progress runs to its end, then its run writes no record. The command exits 128 plus the signal number, and ignores a second signal while it stops. A signal that the parent set to "ignore" stays ignored. A second start runs the stopped runs again.
- The fixture git commands run in their own session, so a Ctrl-C at the terminal does not reach them.
