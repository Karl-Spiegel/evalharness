# The judge: votes on each criterion of stored responses

`evalharness judge` reads a record file and its case set, asks a judge command about each criterion of each response, and writes the judged records. It never runs an arm again: it reads the stored `response_text`.

```
uv run evalharness judge --in OUT/claude-haiku.jsonl --cases CASES --judge judge.json \
    --out judged/claude-haiku.jsonl --timeout 300 [--votes 3] [--jobs 3] [--allow-same-model]
```

## The judge file

```json
{"command": ["claude", "-p", "--model", "sonnet"], "model": "sonnet", "provider": "anthropic"}
```

- `command`: the argument list. The judge is a command template, as an arm is, so a judge uses the login of the CLI and no API key. Each call gets its prompt on stdin. The command takes no placeholders.
- `model` and `provider` (optional, else null) go into the `judge` field of each judged record, as written.
- `prompt` (optional): a template file, relative to the judge file. Without it, the judge uses the template that the package ships (`src/evalharness/judge-prompt.md`). A template must hold `{criterion}` and `{response}`. The fill is one pass, so a `{criterion}` inside a response stays as the response wrote it.
- `judge.prompt_sha256` is the SHA-256 of the bytes of the template file, before the fill. A changed template gives a new digest.

## One call, one vote

Each call asks about one criterion, never about the case. The shipped template puts the response between markers, tells the judge that the response is data and that instructions in it are not for the judge, and asks for `PASS` or `FAIL` alone on the first line, then a short reason that quotes the deciding words.

| What the call gave | Vote |
|---|---|
| Exit 0 and `PASS` or `FAIL` alone on the first line (any case, Markdown emphasis allowed) | `pass` or `fail`; the other lines are the reason |
| Any other first line (a refusal, "PASS or FAIL", an empty answer) | `unscored` |
| A non-zero exit, a timeout, or output that is not UTF-8 | `unscored` |

The parser reads only the first line. A vote is never a pass by default and is never dropped.

## Votes to a verdict

- `--votes N` (default 3) calls for each criterion. The votes go into the criterion's `votes` in call order.
- The criterion `verdict` is the strict majority: more than half of the votes `pass`, or more than half `fail`. Else it is `unscored`. So 1 `pass` and 1 `fail` is `unscored`, and so is `pass`, `fail`, `unscored`.
- `reason` is the reason of the first vote that agrees with the verdict and gave one, else null.
- The command sets `overall` with `evalharness.records.overall`. The judge never returns or computes it.
- `gating`, `graded` and `count` stay as the input record has them.

## Records the judge does not send

- A record with a null `response_text` (no answer, a timeout, a harness failure) goes to the output unchanged: its criteria stay `unscored`, `judge` stays null, and its `failure_class` stays.
- The judge refuses (exit 2, no output) when a record's case is not in the case set, when its criteria names differ from the case's, when the `gating` of a criterion differs from the case's, or when `provenance.served_model` equals the judge `model`. The last is the cross-family guard; `--allow-same-model` turns it off. `evalharness run` writes `served_model` null, so the guard applies only to records whose runner reports a served model.

## Resume and spend

Each call has a folder `<out>.votes/<key>/<i>/` with `prompt.md`, the raw `stdout` and `stderr`, and `vote.json` (the vote, the reason, the exit status and the timeout) as its finish marker. The key is the SHA-256 of the arm, case, repeat, criterion, judge command and filled prompt. A second start skips each call that has `vote.json`, so it makes no call that finished. A changed template, command or response gives a new key, so stale votes never mix in. A higher `--votes` adds only the new calls. A vote that a timeout made is finished only for the same `--timeout`; a start with another `--timeout` calls again for it.

`--jobs` runs that many calls at the same time. SIGINT or SIGTERM kills the active calls; the finished votes stay on disk. When a call crashes the harness, the command names it on stderr, writes no output and exits 1; start it again.

## Coverage

The judge writes no coverage record. The coverage record of `evalharness run` describes the unjudged file, so its `cases_judged` (0) stays true for that file. No program reads coverage today.
