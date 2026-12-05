Executor: a plain loop in evalharness. For one long CLI command per case, Inspect saves about 15 lines (worker limit, resume) and costs 79 packages and two traps that the kit must code around.

# Spike finding: Inspect AI as the executor (issue 10)

Measured 2026-12-05 with inspect-ai 0.3.295 on CPython 3.14.7. Each answer below comes from a run of a script in this folder. Model calls: 3 (one `claude -p`, one `codex exec`, one grader call).

## A. The outcome of issue 10 (`replay.py`)

One task per arm over `tests/fixtures/arm-{a,b}.jsonl`, a replay solver, a scorer that appends one record per sample, `epochs=3`, `fail_on_error=False`. Result: 36 records per arm; all validate; `evalharness verdict` prints `A 21/36 (58%)  B 24/36 (67%) ... bound +8.3 ± 0.0 pp (95%, 3 repeats)`.

The seven research findings, tested:

1. **Confirmed, and worse.** `accuracy()` dropped the `Score.unscored()` sample and the errored sample (2 of 4 counted). It scored the strings `pass`/`fail`/`unscored` as 0 (accuracy 0.0 with a pass in it). **New:** Inspect does not call the scorer for an errored sample, so the scorer cannot write its record. The kit must catch every error in the solver, or write records from the log afterwards (`probes.py`).
2. **Confirmed.** Hooks that raise in `on_run_start` and `on_task_start` only log; the run ended `success` with 4 of 4 samples. The `setup` solver ran 4 times for 4 samples. Gates must run before `eval()`.
3. **Confirmed.** `EvalSample` has `total_time` and `working_time` only. The solver measured `harness_ms` itself.
4. **Partly refuted.** `Score.answer` accepts `None`. But the sample output stores `""` for no answer, so the null marker in metadata stays necessary.
5. **Confirmed for the log.** `log.samples` holds 36 rows per arm, one per (id, epoch). Reducers were not exercised (the scorer has no metric).
6. **Confirmed.** A hand-written JSON log loads with `read_eval_log`, converts to `.eval`, and `inspect view bundle` makes a static site that a plain file server shows.
7. **Confirmed for the key, refuted for a CLI load.** (id, epoch) joins one-to-one with (`case_id`, `repeat` + 1). The grader call made a `model` event. A CLI solver makes no model or tool events: the child's work is invisible to Inspect. Issue 7 gets no per-call events for `claude -p` or `codex exec` arms.

Viewer: one column per criterion plus `overall`, with the strings. The log list shows `-` as score. A null answer looks the same as an empty answer.

Record fields: Inspect carries `case_id` (id), `repeat` (epoch), `response_text` (as a string only), `started_at`. Every other field rides in metadata.

## B. Python 3.14

Yes. `uv pip install inspect-ai` and `uv run --with inspect-ai==0.3.295` work on CPython 3.14.7; every script ran. Weight: 79 packages (38 direct), a 254 MB venv on its own, about 1.0 s to import. The project today has 48 packages.

## C. The real load (`longrun.py`, `fake_agent.sh`)

- **Fresh clone per sample:** works; the solver clones, then runs the command in the clone.
- **Worker limit:** `max_samples=2` held: the ledger never shows more than 2 agents at a time.
- **Timeout: Inspect's own timeouts fail on a process tree.** `inspect_ai.util.subprocess(timeout=6)` returned at 30 s: the grandchild `sleep` kept the pipe open. `Task(time_limit=6)` also ended at 31 s, and the scorer then saw no solver state (`KeyError`), so no record. Only a wrapper worked: `timeout -k 2 6 CMD`, exit 124 mapped to `timeout`, ended at 6.2 s with a record. A plain loop needs the same wrapper or a process group.
- **Resume:** `eval_retry` after `kill -KILL` and after `kill -TERM` (with `log_buffer=1`) re-ran only the 2 cases in flight and the 3 not started; 4 finished cases ran once; no duplicate record.

## D. A grader behind `claude -p` (`judge_cli.py`)

Yes, with a custom provider: a `@modelapi("claudecli")` class of 35 lines that runs `claude -p --model haiku --output-format json` with the prompt on stdin. `model_graded_qa(model="claudecli/haiku")` used it unchanged: grade `C`, served model `claude-haiku-5-5`, a `model` event in the log, no API key in the environment. A scorer that calls the command directly is shorter, but it loses the event.

## E. The count

Inspect gives this load: the worker limit, resume after a kill, epochs, the log and the viewer, and the grader role. The runner of `review-rounds` does the worker limit and the skip of finished jobs in about 15 lines of 70.

The kit must still own, in Inspect: the clone and the command (40 lines), the timeout wrapper, the answer from a file or stdout, the record scorer (30), records for errored samples, the gates before `eval()`, the CLI grader (35), and the alternation of arms. Inspect ran the two arm tasks one after the other (arm A 10:39:15.60 to 15.77, arm B from 15.90); protocol step 8 needs both arms in one task. That is about 130 lines on top of Inspect, against about 150 lines for the whole plain loop. The viewer is not lost: finding 6 shows that the kit can export records to a `.eval` log.

What would change the answer: a system under test that is a model API with tool calls in Python. There Inspect gives the model events, the tool loop and the limits.
