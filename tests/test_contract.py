"""The contract schemas parse, and every fixture record validates against the record schema."""

import io
import json
from pathlib import Path

import pytest

from evalharness.cli import run
from evalharness.schema import CONTRACT, Json, load_schema, validate

SCHEMAS = ("record.schema.json", "coverage.schema.json")
FIXTURES = Path(__file__).parent / "fixtures"
DOCS_CONTRACT = Path(__file__).parent.parent / "docs" / "contract"
DRAFT_2020_12 = "https://json-schema.org/draft/2020-12/schema"


@pytest.mark.parametrize("name", SCHEMAS)
def test_schema_parses_and_declares_draft_2020_12(name: str) -> None:
    assert load_schema(CONTRACT / name)["$schema"] == DRAFT_2020_12


def test_every_fixture_record_validates() -> None:
    fixtures = sorted(FIXTURES.glob("*.jsonl"))
    assert fixtures, "tests/fixtures/*.jsonl is missing; finding nothing must fail, not pass"
    schema = load_schema(CONTRACT / "record.schema.json")
    errors = [
        f"{path.name}:{n}: {error}"
        for path in fixtures
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if line.strip()
        for error in validate(json.loads(line), schema)
    ]
    assert not errors, "\n".join(errors)


def _first_fixture_record() -> dict[str, Json]:
    line = (FIXTURES / "arm-a.jsonl").read_text(encoding="utf-8").splitlines()[0]
    record: Json = json.loads(line)
    assert isinstance(record, dict)
    return record


def _set(record: dict[str, Json], path: str, value: Json) -> None:
    *parents, leaf = path.split(".")
    node: Json = record
    for key in parents:
        assert isinstance(node, dict)
        node = node[key]
    assert isinstance(node, dict)
    node[leaf] = value


@pytest.mark.parametrize(
    ("path", "value", "error"),
    [
        ("cost.amount", None, "$.cost.amount: null is not ['number']"),
        ("judge", None, "$.overall: 'pass' is not 'unscored'"),
        ("criteria", {}, "$.criteria: fewer than 1 properties"),
        ("response_text", None, "$.response_sha256: string is not ['null']"),
        (
            "started_at",
            "2026-09-29 10:00:00Z",
            "$.started_at: '2026-09-29 10:00:00Z' is not a date-time",
        ),
        ("case_id", "", "$.case_id: shorter than 1"),
        (
            "judge.prompt_sha256",
            "xyz",
            "$.judge.prompt_sha256: 'xyz' does not match '^[0-9a-f]{64}$'",
        ),
        ("overall", "maybe", "$.overall: 'maybe' is not one of ['pass', 'fail', 'unscored']"),
    ],
    ids=[
        "priced-without-amount",
        "judge-null-with-pass",
        "no-criteria",
        "null-text-with-digest",
        "date-time-without-T",
        "empty-case-id",
        "bad-digest",
        "bad-overall",
    ],
)
def test_record_schema_rejects(path: str, value: Json, error: str) -> None:
    record = _first_fixture_record()
    if path == "cost.amount":
        _set(record, "cost.basis", "priced")
    _set(record, path, value)
    errors = validate(record, load_schema(CONTRACT / "record.schema.json"))
    assert error in errors, errors


def _with_votes(record: dict[str, Json], votes: Json) -> dict[str, Json]:
    _set(record, "criteria.correctness.votes", votes)
    return record


def _record_errors(record: dict[str, Json]) -> list[str]:
    return validate(record, load_schema(CONTRACT / "record.schema.json"))


def test_record_without_votes_validates() -> None:
    record = _first_fixture_record()
    assert "votes" not in json.dumps(record), "the fixture line must keep the shape without votes"
    assert _record_errors(record) == []


def test_record_with_votes_validates() -> None:
    record = _with_votes(_first_fixture_record(), ["pass", "fail", "unscored"])
    assert _record_errors(record) == []


@pytest.mark.parametrize("votes", [[], ["maybe"], ["pass", "yes"], "pass", [None]])
def test_record_schema_rejects_bad_votes(votes: Json) -> None:
    assert _record_errors(_with_votes(_first_fixture_record(), votes))


def _verdict_output(a: Path, b: Path) -> str:
    out, err = io.StringIO(), io.StringIO()
    assert run(["verdict", "--a", str(a), "--b", str(b)], out, err) == 0, err.getvalue()
    return out.getvalue()


def test_verdict_line_is_the_same_with_votes_added(tmp_path: Path) -> None:
    def add_votes(name: str) -> Path:
        lines = []
        for line in (FIXTURES / name).read_text(encoding="utf-8").splitlines():
            record = json.loads(line)
            for criterion in record["criteria"].values():
                criterion["votes"] = [criterion["verdict"]]
            lines.append(json.dumps(record))
        path = tmp_path / name
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path

    plain = _verdict_output(FIXTURES / "arm-a.jsonl", FIXTURES / "arm-b.jsonl")
    voted = _verdict_output(add_votes("arm-a.jsonl"), add_votes("arm-b.jsonl"))
    assert voted == plain


@pytest.mark.parametrize("name", ["record", "coverage"])
def test_schema_command_prints_the_documented_schema(name: str) -> None:
    out, err = io.StringIO(), io.StringIO()
    assert run(["schema", name], out, err) == 0, err.getvalue()
    documented = (DOCS_CONTRACT / f"{name}.schema.json").read_text(encoding="utf-8")
    assert out.getvalue() == documented


@pytest.mark.parametrize("name", SCHEMAS)
def test_shipped_schema_is_a_byte_identical_copy_of_the_documented_schema(name: str) -> None:
    shipped = CONTRACT / name
    # A checkout with core.symlinks=false turns a symlink into a file that holds a path.
    assert not shipped.is_symlink()
    assert shipped.read_bytes() == (DOCS_CONTRACT / name).read_bytes()


def _with_count(record: dict[str, Json], count: Json) -> dict[str, Json]:
    _set(record, "criteria.correctness.count", count)
    return record


@pytest.mark.parametrize("count", [0, 6, None])
def test_record_with_count_validates(count: Json) -> None:
    assert _record_errors(_with_count(_first_fixture_record(), count)) == []


@pytest.mark.parametrize("count", [-1, 1.5, "2", True])
def test_record_schema_rejects_bad_count(count: Json) -> None:
    assert _record_errors(_with_count(_first_fixture_record(), count))


def test_verdict_line_is_the_same_with_counts_added(tmp_path: Path) -> None:
    def add_counts(name: str) -> Path:
        lines = []
        for line in (FIXTURES / name).read_text(encoding="utf-8").splitlines():
            record = json.loads(line)
            for criterion in record["criteria"].values():
                criterion["count"] = 1
            lines.append(json.dumps(record))
        path = tmp_path / name
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path

    plain = _verdict_output(FIXTURES / "arm-a.jsonl", FIXTURES / "arm-b.jsonl")
    counted = _verdict_output(add_counts("arm-a.jsonl"), add_counts("arm-b.jsonl"))
    assert counted == plain
