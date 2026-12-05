# evalharness

A record-first harness for LLM evals. Each case run makes one result record. Statistics and verdicts read those records and nothing else. A value that is absent stays absent; it never becomes zero.

```
uv sync            # install (Python 3.14 via .python-version, tools from mise.toml)
uv run poe check   # the gate: lint, types, tests, dependency hygiene
uv run poe hooks   # arm the git hooks once per clone
```

## What a record carries

One record per case, per arm, per repeat. The full contract is `docs/contract/record.schema.json`.

- `case_id`, `arm`, `repeat`: which case, which configuration, which run.
- `response_text` and `response_sha256`: the answer and its digest, or null for no answer.
- `criteria`: one verdict per criterion, `pass`, `fail` or `unscored`, and whether it gates. A criterion may also carry `votes`, the single votes of the judge in call order. The `verdict` stays the judge's decision. A criterion may also carry `count`, an integer of at least 0 for the case, such as the findings of one kind. Absent or null means no count, never 0.
- `overall`: the case verdict, computed by the harness.
- `judge`: the judge model and the digest of its prompt, or null when unjudged.
- `cost`: a basis of `priced`, `self_hosted` or `unpriced`, and an amount only when priced.
- `latency`: raw wall clock and harness time, in milliseconds.
- `failure_class`: `none`, or how the run failed.
- `provenance`: the model and provider that served the case, the sampling settings, the weights digest.
- `started_at`: the UTC start time.

Each run of an arm also writes one coverage record (`docs/contract/coverage.schema.json`). It holds the case-set digest, the counts of cases defined, run and judged, the pinned clock, and every pre-flight check with its result.

## Why absent is never zero

A zero that means "no data" looks the same as a real zero. An unpriced run with cost 0 reads as free. An arm with no judged cases at 0% reads as a bad arm, not a missing measurement. So a missing value is null in a record and `n/a` in output, and a cost states its basis.

## Why the judge does not compute `overall`

The judge returns one verdict per criterion. The harness computes `overall` from them: `fail` if any gating criterion fails, else `unscored` if any gating criterion is unscored, else `pass`. A judge's own aggregation cannot be checked, and it changes when its prompt changes. A rule in code can be read and tested.

## Why the headline divides by every case run

The headline pass rate is passes over every case the arm ran. A case that failed, stayed unscored, or gave no answer counts against the arm. If the denominator were only the cases the judge could grade, an arm would score better by crashing. Per-criterion detail divides, for each criterion, by the cases where the judge scored that criterion, because it describes the answers the judge saw.

## What exists today

- The contract: the record and coverage schemas in `docs/contract/`, the campaign protocol in `docs/protocol.md`, and four proposed rulings in `docs/DECISIONS.md`.
- The statistics: `src/evalharness/stats.py`, with paired flips and their exact McNemar test, Cohen's kappa, Krippendorff's alpha, the single-run rule and the paired Student-t bound, each tested against a published example. The exact McNemar test over the discordant cases, one pair per case across its repeats, is the gate of a climb step: the candidate must win more cases than it loses and the two-sided p must clear the threshold, so a significant loss rejects it. The repeat bound measures repeat noise and needs several repeats before it says anything.
- The verdict command: `uv run evalharness verdict --a A.jsonl --b B.jsonl` prints one line that compares two arms. With `--count CRITERION`, it adds one segment: the exact sign test over cases on that criterion's `count`, one pair for each case. A case's value is its mean count over the repeats that both arms counted. The segment names the arm with fewer, the pairs, the ties, the missing cases and the two-sided p. A case without a count in either arm is missing, never 0. The headline and the other segments do not change.
- The run command: `uv run evalharness run --cases DIR --arms arms.json --out DIR --timeout S` runs each case against each arm, in alternation, and writes one unjudged record for each run and one coverage record for each arm. An arm is a command template, such as `claude -p …` or `codex exec …`. A case can have a git fixture: each run gets a fresh clone at one commit. A timeout, a non-zero exit and a changed fixture each give a failure class, never a missing record. A second start skips the finished runs. The case format and the arm file: `docs/solvers.md`.
- The judge command: `uv run evalharness judge --in X.jsonl --cases DIR --judge judge.json --out Y.jsonl --timeout S` asks a judge command (such as `claude -p --model sonnet`) about each criterion of each stored response, three times by default. The criterion verdict is the strict majority of the votes; a tie, a refusal, a timeout or an answer that does not parse is `unscored`. The votes go into the record, the record holds the SHA-256 of the prompt template, and the harness sets `overall`. The judge refuses a record that its own model served. A second start makes no call that finished. Details: `docs/judge.md`.
- The finalize command: `uv run evalharness records finalize --in X.jsonl --out Y.jsonl` sets `overall` in each record from its criteria by the rule above, and validates each record. A runner in another language writes the criteria only, so the rule lives in one place (`evalharness.records.overall`). An input `overall` that differs from the rule is an error. A failure names the file, the line and the field, exits 2, and writes no output file.

## Three ways to use the kit

- As a Python library: a Python project adds `evalharness` as a dependency and calls the package.
- As an installed tool: a project in another language emits records with its own runner, then runs the CLI without a checkout, for example `uvx --from git+https://github.com/Karl-Spiegel/evalharness evalharness verdict --a a.jsonl --b b.jsonl`. `evalharness schema record` and `evalharness schema coverage` print the contract that the records must follow.
- As a bootstrap: a new eval project copies the protocol (`docs/protocol.md`) and the rows of `docs/DECISIONS.md`.

The wheel ships the schemas from `src/evalharness/contract/`. `docs/contract/` holds copies, and a test asserts that the two are byte-identical. A schema change edits both files.

## What is deliberately absent

Each of these has its own issue. Nothing here stands in for them.

- A solver for a system behind HTTP: #3. The run command covers command-line systems only.
- `records ingest --map`, for a runner that cannot write criteria: #2. `records finalize` covers a runner that can.
- The judge on Inspect's grader role: #4, the judge scorer. The judge command is its small form, a plain command template with votes.
- A judge prompt from Langfuse prompt management: #23, the Langfuse prompt loader. The judge reads its template from a file until a prompt has more than one project.
- Calibration and labelling: #5, calibration through Langfuse annotation queues. No judge in this repo is calibrated against human labels yet.
- Fixture gates: #6.
- The exporter: #7.
- A consumer of the records: #8.

Agent contract: `AGENTS.md`. Rulings: `docs/DECISIONS.md`.
