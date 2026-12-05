"""The verdict line: two arms' record files reduced to one comparable line.

The headline divides by the count of records for the arm. The judged count divides by the
records whose `overall` is `pass` or `fail`. Each criterion divides by the records where that
criterion is `pass` or `fail`. A quantity with no input renders `n/a`, never `0` or `0%`.
`overall` is trusted as stored; the runner computes it.
"""

import json
import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path

from evalharness.schema import Json, Schema, validate
from evalharness.stats import (
    PairedFlips,
    Verdict,
    case_flips,
    exact_mcnemar,
    paired_counts,
    paired_flips,
    paired_t_bound,
    sign_test,
)

NA = "n/a"
JUDGED: frozenset[str] = frozenset({"pass", "fail"})


class RecordFileError(Exception):
    """A record file that cannot be read: a bad line, a duplicate record, or an OS error."""


class UnknownCriterionError(Exception):
    """A criterion name that no record of either arm carries."""


@dataclass(frozen=True)
class Record:
    """The fields of one result record that the verdict line uses."""

    case_id: str
    repeat: int
    overall: Verdict
    criteria: Mapping[str, Verdict]
    counts: Mapping[str, int] = field(default_factory=dict[str, int])
    """The `count` of each criterion that carries one; a criterion without a count is absent."""


def _as_verdict(value: Json) -> Verdict:
    """Return value as a verdict; raise on anything but the three literals."""
    if value == "pass":
        return "pass"
    if value == "fail":
        return "fail"
    if value == "unscored":
        return "unscored"
    msg = f"not a verdict: {value!r}; validate the record first"
    raise TypeError(msg)


def _record(value: Json) -> Record:
    """Return the verdict fields of a decoded record that has passed the schema."""
    if not isinstance(value, Mapping):
        msg = "record is not an object; validate the record first"
        raise TypeError(msg)
    case_id, repeat, criteria = value.get("case_id"), value.get("repeat"), value.get("criteria")
    if not (isinstance(case_id, str) and isinstance(repeat, int) and isinstance(criteria, Mapping)):
        msg = "record fields do not have their schema types; validate the record first"
        raise TypeError(msg)
    verdicts: dict[str, Verdict] = {}
    counts: dict[str, int] = {}
    for name, item in criteria.items():
        if not isinstance(item, Mapping):
            msg = f"criterion {name!r} is not an object; validate the record first"
            raise TypeError(msg)
        verdicts[name] = _as_verdict(item["verdict"])
        count = item.get("count")
        if count is None:
            continue
        if not isinstance(count, int):
            msg = f"count of criterion {name!r} is not an integer; validate the record first"
            raise TypeError(msg)
        counts[name] = count
    return Record(case_id, repeat, _as_verdict(value.get("overall")), verdicts, counts)


def load_records(path: Path, schema: Schema) -> list[Record]:
    """Return the records in a JSONL file, one per non-blank line.

    Raises:
        RecordFileError: when a read, UTF-8 decoding, JSON parsing, or schema check fails.
            Duplicate case and repeat pairs also cause this error. The message names the file
            and the line number for line errors.
    """
    records: list[Record] = []
    seen: dict[tuple[str, int], int] = {}
    try:
        with path.open("rb") as file:
            for n, raw in enumerate(file, 1):
                try:
                    line = raw.decode("utf-8")
                except UnicodeDecodeError as e:
                    msg = f"{path}:{n}: invalid UTF-8: {e.reason}"
                    raise RecordFileError(msg) from e
                if not line.strip():
                    continue
                try:
                    value: Json = json.loads(line)
                except json.JSONDecodeError as e:
                    msg = f"{path}:{n}: not JSON: {e.msg}"
                    raise RecordFileError(msg) from e
                errors = validate(value, schema)
                if errors:
                    msg = f"{path}:{n}: " + "; ".join(errors)
                    raise RecordFileError(msg)
                record = _record(value)
                key = (record.case_id, record.repeat)
                if key in seen:
                    msg = (
                        f"{path}:{n}: duplicate of line {seen[key]} "
                        f"(case {record.case_id!r}, repeat {record.repeat})"
                    )
                    raise RecordFileError(msg)
                seen[key] = n
                records.append(record)
    except OSError as e:
        msg = f"{path}: {e.strerror}"
        raise RecordFileError(msg) from e
    return records


def _fraction(passes: int, total: int) -> str:
    """Return `passes/total`, or `n/a` when total is 0."""
    return f"{passes}/{total}" if total else NA


def _percent(passes: int, total: int) -> str:
    """Return `passes/total (p%)`, rounded half up, or `n/a` when total is 0."""
    if not total:
        return NA
    return f"{passes}/{total} ({math.floor(Fraction(100 * passes, total) + Fraction(1, 2))}%)"


def _passes(verdicts: Iterable[Verdict]) -> int:
    """Return the count of pass verdicts."""
    return sum(1 for v in verdicts if v == "pass")


def _judged(verdicts: Sequence[Verdict]) -> list[Verdict]:
    """Return the verdicts that are pass or fail."""
    return [v for v in verdicts if v in JUDGED]


def _criterion_names(a: Sequence[Record], b: Sequence[Record]) -> list[str]:
    """Return every criterion name over both arms, in first-seen order, a before b."""
    return list(dict.fromkeys(name for r in (*a, *b) for name in r.criteria))


def _criterion(records: Sequence[Record], name: str) -> str:
    """Return one arm's passes over judged count for one criterion."""
    judged = _judged([r.criteria[name] for r in records if name in r.criteria])
    return _fraction(_passes(judged), len(judged))


def _key(record: Record) -> str:
    """Return the pairing key of a record: its case id within its repeat."""
    return f"{record.repeat}:{record.case_id}"


def _flips(a: Sequence[Record], b: Sequence[Record]) -> PairedFlips:
    """Return the paired table over `overall`, paired by case id and repeat."""
    return paired_flips({_key(r): r.overall for r in a}, {_key(r): r.overall for r in b})


def _paired(flips: PairedFlips, label_a: str, label_b: str) -> str:
    """Return the paired-flips segment."""
    if flips.n_paired:
        net, b_only, a_only = f"{flips.net:+d}", str(flips.b_only), str(flips.a_only)
    else:
        net = b_only = a_only = NA
    return (
        f"paired net {net} ({label_b}>{label_a} {b_only}, {label_a}>{label_b} {a_only}, "
        f"n {flips.n_paired}, excluded {flips.excluded})"
    )


def _by_case(records: Sequence[Record]) -> dict[str, dict[int, Verdict]]:
    """Return each case's verdicts by repeat."""
    by_case: dict[str, dict[int, Verdict]] = {}
    for r in records:
        by_case.setdefault(r.case_id, {})[r.repeat] = r.overall
    return by_case


def _per_case(a: Sequence[Record], b: Sequence[Record], label_a: str, label_b: str) -> str:
    """Return the per-case segment: net, directional counts and exact McNemar p, over cases.

    Each case is decided once across its shared repeats, so the per-repeat pairs of the
    paired-flips segment and this table can point in different directions; the acceptance
    rule reads the direction and the p from this segment alone. The p is `n/a` when no case is
    discordant; the net and the directional counts are `n/a` when no case is paired.
    """
    flips = case_flips(_by_case(a), _by_case(b))
    test = exact_mcnemar(flips)
    p_value = NA if test is None else f"{test.p_value:.3g}"
    if flips.n_paired:
        net, b_only, a_only = f"{flips.net:+d}", str(flips.b_only), str(flips.a_only)
    else:
        net = b_only = a_only = NA
    return (
        f"per-case net {net} ({label_b}>{label_a} {b_only}, {label_a}>{label_b} {a_only}, "
        f"cases {flips.n_paired}, p {p_value})"
    )


def _records_by_repeat(records: Sequence[Record]) -> dict[int, list[Record]]:
    """Group records by repeat number."""
    by_repeat: dict[int, list[Record]] = {}
    for r in records:
        by_repeat.setdefault(r.repeat, []).append(r)
    return by_repeat


def _bound(a: Sequence[Record], b: Sequence[Record]) -> str:
    """Return the paired bound for shared repeats, or `n/a` with the reason.

    The bound requires at least two shared repeats. The arms must run the same cases in each.
    """
    repeats_a, repeats_b = _records_by_repeat(a), _records_by_repeat(b)
    common = sorted(repeats_a.keys() & repeats_b.keys())
    differences: list[float] = []
    for repeat in common:
        cases_a, cases_b = repeats_a[repeat], repeats_b[repeat]
        if {r.case_id for r in cases_a} != {r.case_id for r in cases_b}:
            return f"bound {NA} (case sets differ in repeat {repeat})"
        rate_a = Fraction(100 * _passes(r.overall for r in cases_a), len(cases_a))
        rate_b = Fraction(100 * _passes(r.overall for r in cases_b), len(cases_b))
        differences.append(float(rate_b - rate_a))
    bound = paired_t_bound(differences)
    if bound is None:
        n = len(common)
        return f"bound {NA} ({n} {'repeat' if n == 1 else 'shared repeats'})"
    return (
        f"bound {bound.mean:+.1f} ± {bound.half_width:.1f} pp "
        f"({bound.confidence:.0%}, {bound.n} repeats)"
    )


def _counts_by_case(records: Sequence[Record], name: str) -> dict[str, dict[int, int | None]]:
    """Return each case's count on criterion `name` by repeat, `None` where it has none."""
    by_case: dict[str, dict[int, int | None]] = {}
    for r in records:
        by_case.setdefault(r.case_id, {})[r.repeat] = r.counts.get(name)
    return by_case


def _count(a: Sequence[Record], b: Sequence[Record], name: str, label_a: str, label_b: str) -> str:
    """Return the count segment: the arm with fewer, the pair counts and the sign-test p.

    One pair per case; a case's value is its mean count over the repeats both arms counted.
    The direction and the three pair counts are `n/a` when no case is paired; the p is `n/a`
    when no pair is untied.
    """
    pairs = paired_counts(_counts_by_case(a, name), _counts_by_case(b, name))
    p_value = sign_test(pairs)
    if pairs.n_pairs:
        b_fewer, a_fewer, ties = str(pairs.b_fewer), str(pairs.a_fewer), str(pairs.ties)
        if pairs.b_fewer > pairs.a_fewer:
            fewer = label_b
        elif pairs.a_fewer > pairs.b_fewer:
            fewer = label_a
        else:
            fewer = "neither"
    else:
        fewer = b_fewer = a_fewer = ties = NA
    p = NA if p_value is None else f"{p_value:.3g}"
    return (
        f"count {name} fewer {fewer} ({label_b}<{label_a} {b_fewer}, "
        f"{label_a}<{label_b} {a_fewer}, ties {ties}, pairs {pairs.n_pairs}, "
        f"missing {pairs.missing}, p {p})"
    )


def render(
    a: Sequence[Record],
    b: Sequence[Record],
    label_a: str,
    label_b: str,
    count: str | None = None,
) -> str:
    """Return the one verdict line comparing arm a with arm b.

    With `count`, one segment at the end compares that criterion's count over cases.

    Raises:
        UnknownCriterionError: when `count` names a criterion that no record carries.
    """
    overall_a, overall_b = [r.overall for r in a], [r.overall for r in b]
    judged_a, judged_b = _judged(overall_a), _judged(overall_b)
    names = _criterion_names(a, b)
    criteria = " · ".join(
        f"{name} {label_a} {_criterion(a, name)} {label_b} {_criterion(b, name)}" for name in names
    )
    headline = (
        f"{label_a} {_percent(_passes(overall_a), len(a))}  "
        f"{label_b} {_percent(_passes(overall_b), len(b))} "
    )
    judged = (
        f"judged {label_a} {_fraction(_passes(judged_a), len(judged_a))} "
        f"{label_b} {_fraction(_passes(judged_b), len(judged_b))}"
    )
    segments = [headline, judged, criteria or f"criteria {NA}"]
    flips = _flips(a, b)
    per_case = _per_case(a, b, label_a, label_b)
    segments += [_paired(flips, label_a, label_b), per_case, _bound(a, b)]
    if count is not None:
        if count not in names:
            msg = f"criterion {count!r} is in no record of arm {label_a} or arm {label_b}"
            raise UnknownCriterionError(msg)
        segments.append(_count(a, b, count, label_a, label_b))
    return " | ".join(segments)
