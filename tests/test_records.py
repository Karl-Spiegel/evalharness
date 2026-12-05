"""The `overall` rule and the `records finalize` subcommand through `run`."""

import io
import json
from pathlib import Path
from random import Random

import pytest
from hypothesis import given
from hypothesis import strategies as st

from evalharness.cli import run
from evalharness.records import overall
from evalharness.stats import Verdict

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.mark.parametrize(
    ("criteria", "expected"),
    [
        ([("pass", True), ("pass", True)], "pass"),
        ([("pass", True), ("fail", True)], "fail"),
        ([("unscored", True), ("pass", True)], "unscored"),
        ([("unscored", True), ("fail", True)], "fail"),
        ([("fail", False), ("unscored", False), ("pass", True)], "pass"),
        ([("fail", False)], "pass"),
        ([], "pass"),
    ],
)
def test_overall_follows_the_schema_rule(
    criteria: list[tuple[Verdict, bool]], expected: Verdict
) -> None:
    assert overall(criteria) == expected


_CRITERIA = st.lists(st.tuples(st.sampled_from(("pass", "fail", "unscored")), st.booleans()))
_SEVERITY: dict[Verdict, int] = {"pass": 0, "unscored": 1, "fail": 2}


@given(_CRITERIA)
def test_overall_is_the_most_severe_gating_verdict(criteria: list[tuple[Verdict, bool]]) -> None:
    gating = [verdict for verdict, gates in criteria if gates]
    assert overall(criteria) == max(gating, key=_SEVERITY.__getitem__, default="pass")


@given(_CRITERIA, _CRITERIA, st.randoms())
def test_order_and_non_gating_criteria_never_change_overall(
    criteria: list[tuple[Verdict, bool]],
    extra: list[tuple[Verdict, bool]],
    random: Random,
) -> None:
    non_gating = [(verdict, False) for verdict, _ in extra]
    shuffled = [*criteria, *non_gating]
    random.shuffle(shuffled)
    assert overall(shuffled) == overall(criteria)


def _lines(path: Path) -> list[dict[str, object]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _write(path: Path, records: list[dict[str, object]]) -> Path:
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    return path


def _finalize(source: Path, target: Path) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = run(["records", "finalize", "--in", str(source), "--out", str(target)], out, err)
    return code, out.getvalue(), err.getvalue()


def _without_overall(record: dict[str, object]) -> dict[str, object]:
    return {k: v for k, v in record.items() if k != "overall"}


@pytest.mark.parametrize("name", ["arm-a.jsonl", "arm-b.jsonl"])
def test_finalize_restores_the_overall_of_each_fixture_record(tmp_path: Path, name: str) -> None:
    expected = _lines(FIXTURES / name)
    source = _write(tmp_path / "in.jsonl", [_without_overall(r) for r in expected])
    target = tmp_path / "out.jsonl"
    assert _finalize(source, target) == (0, "", "")
    assert _lines(target) == expected


def test_finalize_keeps_an_input_overall_that_matches(tmp_path: Path) -> None:
    source = FIXTURES / "arm-a.jsonl"
    target = tmp_path / "out.jsonl"
    assert _finalize(source, target) == (0, "", "")
    assert _lines(target) == _lines(source)


def test_finalized_records_are_accepted_by_verdict(tmp_path: Path) -> None:
    targets = []
    for name in ("arm-a.jsonl", "arm-b.jsonl"):
        source = _write(tmp_path / name, [_without_overall(r) for r in _lines(FIXTURES / name)])
        target = tmp_path / f"final-{name}"
        _finalize(source, target)
        targets.append(target)
    out, err = io.StringIO(), io.StringIO()
    assert run(["verdict", "--a", str(targets[0]), "--b", str(targets[1])], out, err) == 0


def _first_record() -> dict[str, object]:
    return _lines(FIXTURES / "arm-a.jsonl")[0]


def _fails(tmp_path: Path, records: list[dict[str, object]], field: str, line: int = 1) -> None:
    """Assert that finalize exits 2 naming file, line and field, and writes no output."""
    work = tmp_path / "work"
    work.mkdir()
    source = _write(work / "in.jsonl", records)
    code, out, err = _finalize(source, work / "out.jsonl")
    assert (code, out) == (2, "")
    assert err.startswith(f"error: {source}:{line}: {field}")
    assert list(work.iterdir()) == [source]


def test_an_input_overall_that_differs_is_an_error(tmp_path: Path) -> None:
    record = _first_record()
    assert record["overall"] == "pass"
    _fails(tmp_path, [record, {**record, "overall": "fail"}], "$.overall", line=2)


def test_a_lone_surrogate_is_an_error_naming_its_line(tmp_path: Path) -> None:
    record = _first_record()
    criteria = record["criteria"]
    assert isinstance(criteria, dict)
    bad = {**criteria, "correctness": {**criteria["correctness"], "reason": "cut \ud800"}}
    _fails(tmp_path, [record, {**record, "criteria": bad}], "$: a string holds a lone surrogate", 2)


def test_a_record_that_fails_the_schema_is_an_error(tmp_path: Path) -> None:
    record = _without_overall({**_first_record(), "response_sha256": "x"})
    _fails(tmp_path, [record], "$.response_sha256")


def test_an_unjudged_record_whose_criteria_pass_is_an_error(tmp_path: Path) -> None:
    record = _without_overall({**_first_record(), "judge": None})
    _fails(tmp_path, [record], "$.overall")


def test_a_bad_criterion_is_an_error_naming_it(tmp_path: Path) -> None:
    record = _without_overall(_first_record())
    criterion = {"verdict": "maybe", "gating": True, "reason": None, "graded": None}
    record["criteria"] = {"correctness": criterion}
    _fails(tmp_path, [record], "$.criteria.correctness.verdict")


def test_a_record_without_criteria_is_an_error(tmp_path: Path) -> None:
    record = {k: v for k, v in _first_record().items() if k != "criteria"}
    _fails(tmp_path, [record], "$: missing 'criteria'")


def test_a_line_that_is_not_an_object_is_an_error(tmp_path: Path) -> None:
    source = tmp_path / "in.jsonl"
    source.write_text("\n[1]\n", encoding="utf-8")
    code, _, err = _finalize(source, tmp_path / "out.jsonl")
    assert code == 2
    assert err.startswith(f"error: {source}:2: $: the record is not an object")


def test_a_line_that_is_not_json_is_an_error(tmp_path: Path) -> None:
    source = tmp_path / "in.jsonl"
    source.write_text("{not json\n", encoding="utf-8")
    code, _, err = _finalize(source, tmp_path / "out.jsonl")
    assert code == 2
    assert err.startswith(f"error: {source}:1: not JSON")


def test_invalid_utf8_is_an_error(tmp_path: Path) -> None:
    source = tmp_path / "in.jsonl"
    source.write_bytes(b"\xff\n")
    code, _, err = _finalize(source, tmp_path / "out.jsonl")
    assert code == 2
    assert err.startswith(f"error: {source}:1: invalid UTF-8")


def test_a_failure_leaves_an_existing_output_file_as_it_was(tmp_path: Path) -> None:
    source = _write(tmp_path / "in.jsonl", [{**_first_record(), "overall": "fail"}])
    target = tmp_path / "out.jsonl"
    target.write_text("old\n", encoding="utf-8")
    assert _finalize(source, target)[0] == 2
    assert target.read_text(encoding="utf-8") == "old\n"


def test_a_missing_input_file_is_an_error(tmp_path: Path) -> None:
    source = tmp_path / "missing.jsonl"
    code, _, err = _finalize(source, tmp_path / "out.jsonl")
    assert code == 2
    assert err.startswith(f"error: {source}: ")


def test_an_output_folder_that_does_not_exist_is_an_error(tmp_path: Path) -> None:
    target = tmp_path / "no-such-folder" / "out.jsonl"
    code, _, err = _finalize(FIXTURES / "arm-a.jsonl", target)
    assert code == 2
    assert err.startswith(f"error: {target}: ")
