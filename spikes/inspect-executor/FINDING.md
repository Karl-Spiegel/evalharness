Executor: a plain loop in evalharness. For one long CLI command per case, Inspect sees none of the child's work; its main savings, the worker limit and the resume, cost 62 more packages.

# Inspect AI as the executor (issue 10)

Measured 2026-12-05: inspect-ai 0.3.295, CPython 3.14.7, a script in this folder for each answer, 3 model calls.

## A. Outcome (`replay.py`)

One task per arm, a replay solver, a record scorer, `epochs=3`: 36 valid records per arm; `evalharness verdict` prints its line with `bound +8.3 ± 0.0 pp`. Research findings:

1. **Confirmed.** `accuracy()` drops unscored and errored samples and scores verdict strings as 0. An errored sample gets a score only with `score_on_error=True`; the scorer then sees partial solver state.
2. **Refuted.** A hook that raises `RuntimeError` only logs, but a run-start hook that raises `LimitExceededError` stops `eval()` before any sample. A gate fits there or before `eval()`.
3. **Confirmed.** No `harness_ms`; the solver measures it.
4. **Partly refuted.** `Score.answer` keeps `None` apart from `""`; the sample output does not.
5. **Confirmed.** Epochs scored 0, 1, 0 reduce to 0.33; the three sample rows stay.
6. **Confirmed.** A hand-written JSON log loads, converts to `.eval`, and bundles as a static site.
7. **Partly refuted.** (id, epoch) joins (`case_id`, `repeat` + 1) within one arm; two arms in one task fail on duplicate IDs, so the ID must carry the arm. A provider call logs a `model` event; the CLI solver logged none.

Native fields: `case_id`, `repeat`, the answer, `started_at`; the rest ride in metadata. The viewer shows one column per criterion. A grader behind `claude -p` works as a 35-line `@modelapi` provider (`judge_cli.py`).

**B. Python 3.14:** works. 79 packages, 62 not in the project today (48); 1.0 s to import.

## C. The real load (`longrun.py`)

- **Worker limit:** `max_samples=2` held in one runner; after a kill, the old child can run on beside new workers.
- **Timeout:** `subprocess(timeout=6)` returned at 30 s (a grandchild held the pipe); `time_limit=6` lost the record. Only `timeout -k 2 6 CMD` stopped at 6.2 s with a record; a plain loop needs it too.
- **Resume:** `eval_retry` re-ran only unfinished cases. A kill between the record append and Inspect's checkpoint duplicates a record, which `evalharness verdict` refuses; any writer must skip a record it has.

## D. The count

Inspect gives the worker limit, resume, epochs, the log and the viewer. The kit still owns the clone, the timeout wrapper, the answer file, the record writer with its duplicate skip, partial-state records, the CLI grader and arm-qualified IDs: an estimated 130 lines on Inspect against 150 for a plain loop (not measured). The viewer stays: records export to `.eval` (finding 6).

What would change the answer: a system under test that is a Python model API with tool calls; there Inspect gives the events, the tool loop and the limits.
