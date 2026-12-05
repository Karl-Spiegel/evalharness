Executor: a plain loop now; Inspect when an arm reaches its model with an API key. Under a CLI login the bridge cannot reach the real model (bridge_probe.py EVAL), so Inspect logs no real model event; its process-tree timeout works (sandbox_probe.py TIMEOUT remote 9.0 s), and the plain loop already has one.

# Inspect AI as the executor (issue 10)

Measured 2026-12-05 (inspect-ai 0.3.295, Python 3.14.7). Each fact names the script and the line prefix that prints it; P lines come from `probes2.py`. Model calls in this revision: 3 `claude -p` and 2 `codex exec` starts; one `codex exec` reached the real model.

## A. Outcome and research findings

`replay.py`: one task per arm, `epochs=3`, 36 records per arm for `evalharness verdict`.

1. **Confirmed** (`probes.py` F1). `accuracy()` dropped the unscored and errored samples and scored verdict strings as 0.
2. **Refuted** (`probes.py` F2, P2). A hook `RuntimeError` let all samples run; a run-start `LimitExceededError` stopped `eval()` before any solver call.
3. **Confirmed** (`replay.py` NATIVE). `EvalSample` has no `harness_ms`. The meaning of `working_time`: not measured.
4. **Partly refuted** (P4). An untouched output and an empty answer both give `completion ""`, but keep 0 against 1 choices, and `Score.answer` keeps `None` against `""`.
5. **Confirmed** (P3). Epochs scored 0, 1, 0 reduce to 0.33; the three rows stay.
6. **Partly confirmed** (`probes.py` F6). A hand-written JSON log loads, converts and bundles. The bundle of the `replay.py` logs, served over HTTP, shows one row per (id, epoch) and a column per criterion and `overall`. Opening the bundle from `file://`: not measured.
7. **Partly refuted.** (id, epoch) keys one row in one task; two arms in one task need arm-qualified IDs (P6). A CLI child logs model events only through `sandbox_agent_bridge`: `claude -p` gave 1 model event (`bridge_probe.py` EVENTS), its own Bash tool call gave 2 model events and 0 tool events (`MODEL asked for tools`). Without the bridge: 0 (`longrun.py` SAMPLE).

## B. The log as the record source

- **Native** (NATIVE, P4, SAMPLE): `id`, `epoch` (`repeat` + 1), `started_at`, the answer, `error`, `limit`, `overall` and each criterion verdict (`Score.value`); the rest in `Score.metadata`.
- **Denominator:** every per-epoch row in `log.samples`, scored or not; passes are rows with `Score.value["overall"] == "pass"`. This gives A 21/36, B 24/36 (`replay.py` DENOM). `score_on_error` changes the mean, not the rows (P1).
- **Authority:** the latest log of an attempt with status `success` and a row for each (id, epoch) of the arm. A log recovered after a kill can hold fewer rows than the agents that started: the round 3 review saw 4 started agents and 2 rows; no script here prints that. `eval_retry` logged a new result for an errored row; the append writer kept both records, and `evalharness verdict` refused them (`LONGRUN_ONCE=1 longrun.py` DUP).
- **Time-limited row** (`LONGRUN_MODE=limit longrun.py` SAMPLE, REC): `time_limit` cancels the solver, so the row has only the fields that the solver wrote before the command. The solver now writes `started_at`, `harness_ms`, a null answer and the class `timeout` first; the scorer adds `wall_ms`. The record is valid, but `wall_ms` is 30010: the limit waited for the pipe.
- **Arm order:** Inspect ran the two arm tasks one after the other (`replay.py` ORDER); step 8 of the protocol needs alternation.

## C. The real load (`longrun.py`, `sandbox_probe.py`)

- **Workers:** at most 2 agents ran at once. After `kill -KILL` and `eval_retry`, an old child ran on beside the new ones (LEDGER peak 4). The retry re-ran only the unfinished cases.
- **Timeout** of a command whose grandchild holds the pipe, limit 6 s: `util.subprocess(timeout=)` returned at 30.0 s, `Task(time_limit=)` at 30.0 s (REC), `sandbox().exec(timeout=)` at 29.4 s (`sandbox_probe.py` TIMEOUT exec), `sandbox().exec_remote(timeout=)` at 9.0 s with the shell and its child gone, `timeout -k 2 6 CMD` at 6.0 s. Each gave a valid record with class `timeout` (REC).
- **Sandbox:** the `local` sandbox needs no Docker, daemon or root. It gives each sample a new temporary directory, and a `git clone` in it worked (CLONE). It does not isolate the command from the host.

## D. The CLI arms under their logins (`bridge_probe.py`)

- With the eval model `mockllm/model`, both CLIs sent their requests to the bridge and printed the mock answer (CLI, MODEL). Codex needed a provider override; with `OPENAI_BASE_URL` alone it used its login, reached the real model, and Inspect logged 0 model events (EVENTS).
- With a real eval model, `eval()` stopped before the CLI ran: "No ANTHROPIC_API_KEY defined in the environment", and for OpenAI "No OPENAI_API_KEY, AZUREAI_OPENAI_API_KEY, or managed identity (Entra ID) defined in the environment" (EVAL). The bridge does not pass the CLI's `authorization` header on (`agent/_bridge/bridge.py`, `_BLOCKED_CLIENT_HEADERS`; read, not run).
- The served model and the tokens in a model event come from the eval model (`served mockllm`, usage 24558/33). Under a login they come from the CLI's own output in either design.
- The Anthropic bridge refused the project's `anthropic` 1.9.0: "agent bridge requires at least version 2.0.0" (CLI line, project overlay).
- Not measured: the Anthropic provider reads `ANTHROPIC_AUTH_TOKEN` (`model/_providers/anthropic.py`). The login's token could serve there, but to copy it out of the CLI is a credential choice for the operator.

## E. The count

Under a login, Inspect gives the worker limit, the retry, the process-tree timeout, epochs and the viewer. The kit owns, in either design: the clone and the command, the answer from a file or stdout, the record, the provenance from the CLI output, the gates before `eval()`, and the alternation of arms. `evalharness run` (pull request 29, the plain loop with the CLI solver) already does all of these and passed a live check. inspect-ai adds 62 packages to the 48 of the project (P7), and its Anthropic bridge needs a newer `anthropic` than the project has. Lens d1 of issue 10 ("own only what Inspect and Langfuse lack"): for login CLIs, Inspect lacks the one thing it would add, the real model events. When an arm uses an API key, the bridge logs each call with the served model and tokens; then an Inspect adapter is worth its cost.
