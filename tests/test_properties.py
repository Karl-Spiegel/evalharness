import io
import json
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from typing import Literal

import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st

from evalharness.cli import run
from evalharness.schema import RECORD_SCHEMA, Json, Schema, load_schema, validate
from evalharness.stats import PairedFlips, Verdict, case_flips, exact_mcnemar, paired_flips
from evalharness.verdict import Record, load_records

_VERDICT_VALUES: tuple[Verdict, ...] = ("pass", "fail", "unscored")
_VERDICTS = st.sampled_from(_VERDICT_VALUES)
# Use four shared IDs so the arms can have common and missing cases.
_CASE_IDS = st.sampled_from(("c0", "c1", "c2", "c3"))
_ARMS = st.dictionaries(_CASE_IDS, _VERDICTS)
_REPEATED_ARMS = st.dictionaries(
    _CASE_IDS, st.dictionaries(st.integers(0, 2), _VERDICTS, min_size=1)
)


@pytest.fixture(scope="module")
def record_schema() -> Schema:
    return load_schema(RECORD_SCHEMA)


def _json_record(
    record: Record, arm: str, response: str | None, *, gating: set[str]
) -> dict[str, Json]:
    return {
        "schema_version": "1",
        "case_id": record.case_id,
        "arm": arm,
        "repeat": record.repeat,
        "response_text": response,
        "response_sha256": None if response is None else sha256(response.encode()).hexdigest(),
        "criteria": {
            name: {
                "verdict": verdict,
                "gating": name in gating,
                "reason": None,
                "graded": None,
            }
            for name, verdict in record.criteria.items()
        },
        "overall": record.overall,
        "judge": None
        if response is None
        else {
            "model": "fixture-judge",
            "prompt_sha256": sha256(b"fixture prompt").hexdigest(),
            "provider": None,
        },
        "cost": {
            "basis": "unpriced",
            "amount": None,
            "currency": None,
            "price_snapshot_date": None,
        },
        "latency": {"wall_ms": 10, "harness_ms": 1},
        "failure_class": "no_answer" if response is None else "none",
        "provenance": {
            "served_model": None,
            "provider": None,
            "sampling": None,
            "weights_digest": None,
        },
        "started_at": "2026-09-29T01:00:00Z",
    }


def _write_jsonl(path: Path, rows: list[dict[str, Json]], schema: Schema) -> None:
    for row in rows:
        assert validate(row, schema) == []
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def _headline_fraction(a: Path, b: Path, arm: Literal["A", "B"]) -> str:
    out, err = io.StringIO(), io.StringIO()
    code = run(["verdict", "--a", str(a), "--b", str(b)], out, err)
    assert (code, err.getvalue()) == (0, "")
    a_headline, b_headline = out.getvalue().split("  ", maxsplit=2)[:2]
    return (a_headline if arm == "A" else b_headline).split()[1]


def _headline_records(arm: str, verdicts: list[Verdict]) -> list[dict[str, Json]]:
    return [
        _json_record(
            Record(str(i), 0, verdict, {"correctness": verdict}),
            arm,
            None if verdict == "unscored" else "answer",
            gating={"correctness"},
        )
        for i, verdict in enumerate(verdicts)
    ]


# Each example writes its input files before it reads them.
@settings(suppress_health_check=[HealthCheck.function_scoped_fixture])
@pytest.mark.parametrize("replacement", ["fail", "unscored"])
@given(
    prefix=st.lists(_VERDICTS, max_size=2),
    suffix=st.lists(_VERDICTS, max_size=2),
    other_verdicts=st.lists(_VERDICTS, max_size=5),
    arm=st.sampled_from(("A", "B")),
)
def test_headline_keeps_its_denominator_when_a_pass_changes(
    *,
    tmp_path: Path,
    record_schema: Schema,
    replacement: Literal["fail", "unscored"],
    prefix: list[Verdict],
    suffix: list[Verdict],
    other_verdicts: list[Verdict],
    arm: Literal["A", "B"],
) -> None:
    a, b = tmp_path / "a.jsonl", tmp_path / "b.jsonl"
    target_path, other_path = (a, b) if arm == "A" else (b, a)
    other_arm = "B" if arm == "A" else "A"
    _write_jsonl(other_path, _headline_records(other_arm, other_verdicts), record_schema)
    _write_jsonl(target_path, _headline_records(arm, [*prefix, "pass", *suffix]), record_schema)
    before = _headline_fraction(a, b, arm)
    _write_jsonl(
        target_path, _headline_records(arm, [*prefix, replacement, *suffix]), record_schema
    )
    after = _headline_fraction(a, b, arm)

    passes, total = prefix.count("pass") + suffix.count("pass"), len(prefix) + len(suffix) + 1
    assert before == f"{passes + 1}/{total}"
    assert after == f"{passes}/{total}"


def _assert_arm_symmetry(forward: PairedFlips, swapped: PairedFlips) -> None:
    assert swapped == replace(forward, a_only=forward.b_only, b_only=forward.a_only)
    assert swapped.net == -forward.net
    assert exact_mcnemar(swapped) == exact_mcnemar(forward)


@given(a=_ARMS, b=_ARMS)
def test_paired_flips_are_symmetric_when_arms_swap(
    a: dict[str, Verdict], b: dict[str, Verdict]
) -> None:
    _assert_arm_symmetry(paired_flips(a, b), paired_flips(b, a))


@given(a=_REPEATED_ARMS, b=_REPEATED_ARMS)
def test_case_flips_are_symmetric_when_arms_swap(
    a: dict[str, dict[int, Verdict]], b: dict[str, dict[int, Verdict]]
) -> None:
    _assert_arm_symmetry(case_flips(a, b), case_flips(b, a))


def _repeat_arm(arm: dict[str, Verdict], count: int) -> dict[str, dict[int, Verdict]]:
    return {case_id: dict.fromkeys(range(count), verdict) for case_id, verdict in arm.items()}


# Four cases and 64 repeats give at most 256 verdicts per arm.
@given(a=_ARMS, b=_ARMS, count=st.integers(1, 64))
def test_case_flips_are_unchanged_when_each_verdict_repeats(
    a: dict[str, Verdict], b: dict[str, Verdict], count: int
) -> None:
    once = case_flips(_repeat_arm(a, 1), _repeat_arm(b, 1))
    repeated = case_flips(_repeat_arm(a, count), _repeat_arm(b, count))

    assert repeated == once
    assert exact_mcnemar(repeated) == exact_mcnemar(once)


@st.composite
def _read_sample(draw: st.DrawFn) -> tuple[Record, str | None, set[str]]:
    case_id = draw(st.text(min_size=1))
    repeat = draw(st.integers(min_value=0))
    response = draw(st.none() | st.text())
    overall: Verdict = "unscored" if response is None else draw(_VERDICTS)
    gating_name = draw(st.text(min_size=1))
    criteria = draw(st.dictionaries(st.text(), _VERDICTS))
    if response is None:
        criteria = dict.fromkeys(criteria, overall)
    criteria[gating_name] = overall
    return Record(case_id, repeat, overall, criteria), response, {gating_name}


# Each example overwrites the file in the test's temporary directory.
@settings(suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(sample=_read_sample())
@example(
    sample=(
        Record("mixed-verdicts", 0, "fail", {"correctness": "pass", "completeness": "fail"}),
        "answer",
        {"correctness", "completeness"},
    )
)
def test_load_records_preserves_verdict_fields(
    tmp_path: Path, record_schema: Schema, sample: tuple[Record, str | None, set[str]]
) -> None:
    expected, response, gating = sample
    row = _json_record(expected, "A", response, gating=gating)
    path = tmp_path / "record.jsonl"
    _write_jsonl(path, [row], record_schema)

    assert load_records(path, record_schema) == [expected]
