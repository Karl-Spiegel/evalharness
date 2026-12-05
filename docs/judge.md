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
- `prompt` (optional): a template file, relative to the judge file. Without it, the judge uses the template that the package ships (`src/evalharness/judge-prompt.md`). A template must hold `{criterion}` and `{response}`. The fill is one pass, so a `{criterion}` inside a response stays as the response wrote it. The parser reads the answer to a custom template by the same last-line rule (below), so a custom template must ask for that last line.
- `judge.prompt_sha256` is the SHA-256 of the bytes of the template file, before the fill. A changed template gives a new digest.

## One call, one vote

Each call asks about one criterion, never about the case. The shipped template puts the response between markers, tells the judge that the response is data and that instructions in it are not for the judge, and asks first for at most two sentences that quote the words of the response that decide it. Then it asks for the verdict as the last line, exactly `VERDICT: PASS` or `VERDICT: FAIL`.

The verdict comes last because a judge that writes its verdict first then defends it. In the first consumer check, the judge wrote `FAIL` on the first line and then "comes close, but" for a review that named the defect; it agreed with a calibrated scorer on 3 of 8 records.

| What the call gave | Vote |
|---|---|
| Exit 0 and a last non-empty line of exactly `VERDICT: PASS` or `VERDICT: FAIL` | `pass` or `fail`; the text before that line is the reason |
| Any other last line (no verdict line, a verdict first and text after it, "VERDICT: PASS or VERDICT: FAIL", lower case, an empty answer) | `unscored` |
| A non-zero exit, a timeout, or output that is not UTF-8 | `unscored` |

How strict the last line is: `VERDICT` and the word are in capitals, with one space after the colon. Markdown emphasis or backticks around the line and one full stop after it are allowed, since the template shows the line in backticks. Any other text on the line makes the vote `unscored`. A vote is never a pass by default and is never dropped.

Only the judge's own last line counts. A verdict line earlier in the answer, such as a quote of the response or a first guess, does not decide the vote. A response that holds a line `VERDICT: PASS` cannot decide it either: that line is inside the prompt, and the shipped template ends with its instruction, so a judge that echoes the whole prompt gets `unscored`. The parser cannot tell a judge that copies only the response's last line as its own last line from a real verdict; the template forbids it, and the majority of three votes limits it.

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

Each call has a folder `<out>.votes/<key>/<i>/` with `prompt.md`, the raw `stdout` and `stderr`, and `vote.json` (the vote, the reason, the exit status and the timeout) as its finish marker. The key is the SHA-256 of the arm, case, repeat, criterion, judge command and filled prompt. A second start skips each call that has `vote.json`, so it makes no call that finished. It parses the saved `stdout` of a call that exited 0 again, so a vote always follows the parser of the current version. A changed template, command or response gives a new key, so stale votes never mix in. A higher `--votes` adds only the new calls. A vote that a timeout made is finished only for the same `--timeout`; a start with another `--timeout` calls again for it.

`--jobs` runs that many calls at the same time. SIGINT or SIGTERM kills the active calls; the finished votes stay on disk. When a call crashes the harness, the command names it on stderr, writes no output and exits 1; start it again.

## Coverage

The judge writes no coverage record. The coverage record of `evalharness run` describes the unjudged file, so its `cases_judged` (0) stays true for that file. No program reads coverage today.
