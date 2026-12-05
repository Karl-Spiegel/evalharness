Executor: a plain loop in evalharness. Inspect logged no model event for the CLI child and `subprocess(timeout=6)` returned at 30 s, so the kit owns the record and the timeout anyway; Inspect adds a worker limit and a retry for 62 packages.

# Inspect AI as the executor (issue 10)

Measured 2026-12-05 (inspect-ai 0.3.295, Python 3.14.7, no model calls). Each fact names the script and line prefix that print it; P lines come from `probes2.py`.

## A. Outcome and research findings

`replay.py`: one task per arm, `epochs=3`, 36 records per arm for `evalharness verdict`.

1. **Confirmed** (`probes.py` F1). `accuracy()` dropped the unscored and errored samples and scored verdict strings as 0.
2. **Refuted** (`probes.py` F2, `probes2.py` P2). A hook `RuntimeError` let all samples run; a run-start `LimitExceededError` stopped `eval()` before any solver call.
3. **Confirmed** (`replay.py` NATIVE). `EvalSample` has no `harness_ms`.
4. **Partly refuted** (P4). An untouched output and an empty answer both give `completion ""`, but keep 0 against 1 choices, and `Score.answer` keeps `None` against `""`.
5. **Confirmed** (P3). Epochs scored 0, 1, 0 reduce to 0.33; the three rows stay.
6. **Confirmed** (`probes.py` F6). A hand-written JSON log loads, converts and bundles. The bundle of the `replay.py` logs, read in a browser, shows one row per (id, epoch) and a column per criterion and `overall` with the verdict strings.
7. **Partly refuted.** (id, epoch) keys one row in one task. One task with two arms fails on a duplicate ID; arm-qualified IDs pass (P6). A `generate` call logs a model event; the replay and CLI solvers log none (P4, `longrun.py` SAMPLE).

## B. The log as the record source

- **Native** (NATIVE, P4, SAMPLE): `id`, `epoch` (`repeat` + 1), `started_at`, the answer, `error`, `limit`, `overall` and each criterion verdict (`Score.value`); the rest in `Score.metadata`.
- **Denominator:** every per-epoch row in `log.samples`, scored or not; passes are rows with `Score.value["overall"] == "pass"`. This gives A 21/36, B 24/36 (`replay.py` DENOM), as `evalharness verdict` does. `score_on_error` changes the mean (1.0 off, 0.5 on), not the rows (P1).
- **Authority:** the latest log. `eval_retry` re-ran an errored (id, epoch) and logged the new result; the append writer kept both records and `evalharness verdict` refused them (`LONGRUN_ONCE=1 longrun.py` DUP). Build the report from the log.
- **Arm order:** Inspect ran the two arm tasks one after the other (`replay.py` ORDER); step 8 of the protocol needs alternation. One task with alternate arm IDs and `max_samples=1` ran in dataset order (P6); more workers: not measured.

## C. The real load (`longrun.py`)

- **Workers:** at most 2 agents ran at once. After `kill -KILL` and `eval_retry`, an old child ran on beside the new ones (LEDGER peak 4). The retry re-ran only the unfinished cases. A kill between the append and the checkpoint: not measured.
- **Timeout:** `subprocess(timeout=6)` returned at 30.0 s. `time_limit=6` left no score (SAMPLE). `timeout -k 2 6 CMD` gave a record at 6.0 s.

`probes2.py` P7: inspect-ai adds 62 packages to the 48 of the project. Not measured: line counts; the `judge_cli.py` grader. A model call inside Inspect would change the answer (P4).
