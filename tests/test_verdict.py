"""The `verdict` subcommand through `run`, with explicit streams."""

import hashlib
import io
import json
import re
from pathlib import Path

from evalharness.cli import run

FIXTURES = Path(__file__).parent / "fixtures"
ARM_A = FIXTURES / "arm-a.jsonl"
ARM_B = FIXTURES / "arm-b.jsonl"

# The brief's example line shows correctness B 10/11 and completeness B 8/11. The ruling in the
# brief's clarifications and register row 1 divides each criterion by its own pass-or-fail
# count. Arm b's inv-11 is unscored only on faithfulness, so b's correctness and completeness
# divide by 12. This line follows the ruling.
FIXTURE_LINE = (
    "A 7/12 (58%)  B 8/12 (67%)  | judged A 7/11 B 8/11 | "
    "correctness A 9/11 B 11/12 · completeness A 8/11 B 9/12 · faithfulness A 10/11 B 9/11 | "
    "paired net +1 (B>A 2, A>B 1, n 11, excluded 1) | "
    "per-case net +1 (B>A 2, A>B 1, cases 11, p 1) | bound n/a (1 repeat)\n"
)


def _record(case_id: str, repeat: int, overall: str, criterion: str | None = None) -> str:
    """Return one valid record line; each criterion carries `criterion`, else `overall`."""
    verdict_of = criterion or overall
    return json.dumps(
        {
            "schema_version": "1",
            "case_id": case_id,
            "arm": "x",
            "repeat": repeat,
            "response_text": None,
            "response_sha256": None,
            "criteria": {
                "correctness": {
                    "verdict": verdict_of,
                    "gating": True,
                    "reason": None,
                    "graded": None,
                }
            },
            "overall": overall,
            "judge": {"model": "fixture-judge", "prompt_sha256": "0" * 64, "provider": None},
            "cost": {
                "basis": "unpriced",
                "amount": None,
                "currency": None,
                "price_snapshot_date": None,
            },
            "latency": {"wall_ms": 10, "harness_ms": 1},
            "failure_class": "none",
            "provenance": {
                "served_model": None,
                "provider": None,
                "sampling": None,
                "weights_digest": None,
            },
            "started_at": "2026-09-29T01:00:00Z",
        }
    )


def _write(path: Path, lines: list[str]) -> Path:
    path.write_text("".join(line + "\n" for line in lines), encoding="utf-8")
    return path


def _verdict(a: Path, b: Path, *extra: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = run(["verdict", "--a", str(a), "--b", str(b), *extra], out, err)
    return code, out.getvalue(), err.getvalue()


def test_fixture_pair_renders_the_verdict_line() -> None:
    assert _verdict(ARM_A, ARM_B) == (0, FIXTURE_LINE, "")


def test_labels_replace_a_and_b() -> None:
    code, out, _ = _verdict(ARM_A, ARM_B, "--label-a", "base", "--label-b", "cand")
    assert code == 0
    assert out.startswith("base 7/12 (58%)  cand 8/12 (67%)  | judged base 7/11 cand 8/11 |")
    assert "(cand>base 2, base>cand 1," in out


def test_no_judged_records_render_every_judged_quantity_as_na(tmp_path: Path) -> None:
    a = _write(tmp_path / "a.jsonl", [_record("c1", 0, "unscored"), _record("c2", 0, "unscored")])
    b = _write(tmp_path / "b.jsonl", [_record("c1", 0, "unscored"), _record("c2", 0, "unscored")])
    line = (
        "A 0/2 (0%)  B 0/2 (0%)  | judged A n/a B n/a | correctness A n/a B n/a | "
        "paired net n/a (B>A n/a, A>B n/a, n 0, excluded 2) | "
        "per-case net n/a (B>A n/a, A>B n/a, cases 0, p n/a) | bound n/a (1 repeat)\n"
    )
    assert _verdict(a, b) == (0, line, "")


def test_empty_files_render_every_quantity_as_na(tmp_path: Path) -> None:
    a = _write(tmp_path / "a.jsonl", [])
    b = _write(tmp_path / "b.jsonl", [])
    line = (
        "A n/a  B n/a  | judged A n/a B n/a | criteria n/a | "
        "paired net n/a (B>A n/a, A>B n/a, n 0, excluded 0) | "
        "per-case net n/a (B>A n/a, A>B n/a, cases 0, p n/a) | bound n/a (0 shared repeats)\n"
    )
    assert _verdict(a, b) == (0, line, "")


def test_multi_repeat_pair_renders_a_numeric_bound(tmp_path: Path) -> None:
    # Pass rates per repeat: a 50, 50, 0 and b 100, 50, 100; differences 50, 0, 100.
    # Mean 50, sd 50, t(0.95, df 2) = 4.303: half-width 4.303 * 50 / sqrt(3) = 124.2.
    a = _write(
        tmp_path / "a.jsonl",
        [
            _record("c1", 0, "pass"),
            _record("c2", 0, "fail"),
            _record("c1", 1, "pass"),
            _record("c2", 1, "fail"),
            _record("c1", 2, "fail"),
            _record("c2", 2, "fail"),
        ],
    )
    b = _write(
        tmp_path / "b.jsonl",
        [
            _record("c1", 0, "pass"),
            _record("c2", 0, "pass"),
            _record("c1", 1, "pass"),
            _record("c2", 1, "fail"),
            _record("c1", 2, "pass"),
            _record("c2", 2, "pass"),
        ],
    )
    code, out, _ = _verdict(a, b)
    assert code == 0
    assert re.search(r"\| bound \+50\.0 ± 124\.2 pp \(95%, 3 repeats\)\n$", out)
    assert "paired net +3 (B>A 3, A>B 0, n 6, excluded 0)" in out
    # Two cases, not six case-runs: c1 falls to b (3 passes to 2), c2 falls to b (2 to 0).
    # Two discordant cases, both to b: two-sided exact p = 2 * (1/2)^2.
    assert "| per-case net +2 (B>A 2, A>B 0, cases 2, p 0.5) |" in out


def test_bound_is_unavailable_when_case_sets_differ_in_a_shared_repeat(tmp_path: Path) -> None:
    a = _write(
        tmp_path / "a.jsonl",
        [_record("c1", 0, "pass"), _record("c1", 1, "pass"), _record("c1", 2, "pass")],
    )
    b = _write(
        tmp_path / "b.jsonl",
        [_record("c1", 0, "fail"), _record("c1", 1, "fail"), _record("c2", 2, "fail")],
    )
    code, out, err = _verdict(a, b)
    assert (code, err) == (0, "")
    assert out.endswith("bound n/a (case sets differ in repeat 2)\n")


def test_response_with_unicode_line_separator_is_one_record(tmp_path: Path) -> None:
    response = "Order\u2028complete."
    record = json.loads(_record("c1", 0, "pass"))
    record["response_text"] = response
    record["response_sha256"] = hashlib.sha256(response.encode()).hexdigest()
    a = _write(tmp_path / "a.jsonl", [json.dumps(record, ensure_ascii=False)])
    code, out, err = _verdict(a, ARM_B)
    assert (code, err) == (0, "")
    assert out.startswith("A 1/1 (100%)")


def test_invalid_utf8_exits_2_naming_file_and_line(tmp_path: Path) -> None:
    bad = _write(tmp_path / "bad.jsonl", [_record("c1", 0, "pass")])
    with bad.open("ab") as file:
        file.write(b"\xff\n")
    code, out, err = _verdict(ARM_A, bad)
    assert (code, out) == (2, "")
    assert err.startswith(f"error: {bad}:2: invalid UTF-8")


def test_invalid_line_exits_2_naming_file_and_line(tmp_path: Path) -> None:
    bad = _write(tmp_path / "bad.jsonl", [_record("c1", 0, "pass"), _record("c2", 0, "maybe")])
    code, out, err = _verdict(ARM_A, bad)
    assert (code, out) == (2, "")
    assert err.startswith(f"error: {bad}:2: ")
    assert "'maybe' is not one of" in err


def test_line_that_is_not_json_exits_2_naming_file_and_line(tmp_path: Path) -> None:
    bad = _write(tmp_path / "bad.jsonl", ["{not json"])
    code, _, err = _verdict(bad, ARM_B)
    assert code == 2
    assert err.startswith(f"error: {bad}:1: not JSON")


def test_duplicate_case_and_repeat_exits_2_naming_both_lines(tmp_path: Path) -> None:
    bad = _write(tmp_path / "bad.jsonl", [_record("c1", 0, "pass"), _record("c1", 0, "fail")])
    code, _, err = _verdict(bad, ARM_B)
    assert code == 2
    assert err == f"error: {bad}:2: duplicate of line 1 (case 'c1', repeat 0)\n"


def test_missing_file_exits_2_naming_the_file(tmp_path: Path) -> None:
    missing = tmp_path / "missing.jsonl"
    code, _, err = _verdict(missing, ARM_B)
    assert code == 2
    assert err.startswith(f"error: {missing}: ")


def test_per_case_test_does_not_grow_when_every_case_is_repeated(tmp_path: Path) -> None:
    # Deterministic outcomes repeated under a second repeat id add no independent cases.
    def arm(path: Path, winner_b: bool, repeats: int) -> Path:
        rows = []
        for i in range(10):
            b_wins = i < 8
            for r in range(repeats):
                passes = (b_wins and winner_b) or (not b_wins and not winner_b)
                rows.append(_record(f"c{i}", r, "pass" if passes else "fail"))
        return _write(path, rows)

    one = _verdict(arm(tmp_path / "a1.jsonl", False, 1), arm(tmp_path / "b1.jsonl", True, 1))[1]
    two = _verdict(arm(tmp_path / "a2.jsonl", False, 2), arm(tmp_path / "b2.jsonl", True, 2))[1]
    assert "| per-case net +6 (B>A 8, A>B 2, cases 10, p 0.109) |" in one
    assert "| per-case net +6 (B>A 8, A>B 2, cases 10, p 0.109) |" in two
    assert "paired net +12 (B>A 16, A>B 4, n 20, excluded 0)" in two


def test_per_case_direction_can_oppose_the_case_run_net(tmp_path: Path) -> None:
    # Three cases, three repeats. A wins c1 and c2 by one pass each; B wins c3 by three.
    # Case-runs: B>A 3, A>B 2, net +1. Cases: A>B 2, B>A 1, net -1. The rule reads the cases.
    a = _write(
        tmp_path / "a.jsonl",
        [
            *(_record("c1", r, "pass" if r == 0 else "fail") for r in range(3)),
            *(_record("c2", r, "pass" if r == 0 else "fail") for r in range(3)),
            *(_record("c3", r, "fail") for r in range(3)),
        ],
    )
    b = _write(
        tmp_path / "b.jsonl",
        [
            *(_record("c1", r, "fail") for r in range(3)),
            *(_record("c2", r, "fail") for r in range(3)),
            *(_record("c3", r, "pass") for r in range(3)),
        ],
    )
    out = _verdict(a, b)[1]
    assert "paired net +1 (B>A 3, A>B 2, n 9, excluded 0)" in out
    assert "| per-case net -1 (B>A 1, A>B 2, cases 3, p 1) |" in out


def test_bound_counts_only_repeats_both_arms_ran(tmp_path: Path) -> None:
    a = tmp_path / "a.jsonl"
    b = tmp_path / "b.jsonl"
    a.write_text(_record("c1", 0, "pass") + "\n")
    b.write_text(_record("c1", 1, "pass") + "\n")
    code, out, _ = _verdict(a, b)
    assert code == 0
    assert "bound n/a (0 shared repeats)" in out


def _counted(case_id: str, repeat: int, count: int | None, name: str = "findings") -> str:
    """Return one valid record line whose one criterion carries `count`."""
    record = json.loads(_record(case_id, repeat, "pass"))
    record["criteria"] = {
        name: {"verdict": "pass", "gating": True, "reason": None, "graded": None, "count": count}
    }
    return json.dumps(record)


def test_count_adds_one_segment_after_the_unchanged_line() -> None:
    code, out, err = _verdict(ARM_A, ARM_B, "--count", "correctness")
    assert (code, err) == (0, "")
    # The fixture criteria carry no count: every case is missing, never a count of 0.
    assert out == FIXTURE_LINE.removesuffix("\n") + (
        " | count correctness fewer n/a (B<A n/a, A<B n/a, ties n/a, pairs 0, missing 12, p n/a)\n"
    )


def test_count_segment_reports_direction_ties_missing_and_p(tmp_path: Path) -> None:
    # Zar's deer legs as counts: B (foreleg) is lower in 8 cases, A (hind leg) in 2; c10 ties;
    # c11 has no count in B and c12 runs only in A, so both are missing.
    hind = [142, 140, 144, 144, 142, 146, 149, 150, 142, 148]
    fore = [138, 136, 147, 139, 143, 141, 143, 145, 136, 146]
    a = _write(
        tmp_path / "a.jsonl",
        [
            *(_counted(f"c{i}", 0, v) for i, v in enumerate(hind)),
            _counted("c10", 0, 0),
            _counted("c11", 0, 2),
            _counted("c12", 0, 1),
        ],
    )
    b = _write(
        tmp_path / "b.jsonl",
        [
            *(_counted(f"c{i}", 0, v) for i, v in enumerate(fore)),
            _counted("c10", 0, 0),
            _counted("c11", 0, None),
        ],
    )
    code, out, _ = _verdict(a, b, "--count", "findings")
    assert code == 0
    assert out.endswith(
        " | count findings fewer B (B<A 8, A<B 2, ties 1, pairs 11, missing 2, p 0.109)\n"
    )


def test_count_segment_pairs_case_means_over_repeats(tmp_path: Path) -> None:
    # c1: A counts 0 and 2 (mean 1), B counts 2 and 2 (mean 2): A has fewer.
    # c2: A counts 3 and 1, B counts 2 and 2: equal means, a tie.
    # c3: A has a count only on repeat 0, B only on repeat 1: no shared repeat, missing.
    a = _write(
        tmp_path / "a.jsonl",
        [
            _counted("c1", 0, 0),
            _counted("c1", 1, 2),
            _counted("c2", 0, 3),
            _counted("c2", 1, 1),
            _counted("c3", 0, 1),
            _counted("c3", 1, None),
        ],
    )
    b = _write(
        tmp_path / "b.jsonl",
        [
            _counted("c1", 0, 2),
            _counted("c1", 1, 2),
            _counted("c2", 0, 2),
            _counted("c2", 1, 2),
            _counted("c3", 0, None),
            _counted("c3", 1, 1),
        ],
    )
    out = _verdict(a, b, "--count", "findings")[1]
    assert out.endswith(
        " | count findings fewer A (B<A 0, A<B 1, ties 1, pairs 2, missing 1, p 1)\n"
    )


def test_count_segment_uses_the_arm_labels(tmp_path: Path) -> None:
    a = _write(tmp_path / "a.jsonl", [_counted("c1", 0, 1)])
    b = _write(tmp_path / "b.jsonl", [_counted("c1", 0, 1)])
    out = _verdict(a, b, "--label-a", "base", "--label-b", "cand", "--count", "findings")[1]
    assert out.endswith(
        " | count findings fewer neither "
        "(cand<base 0, base<cand 0, ties 1, pairs 1, missing 0, p n/a)\n"
    )


def test_count_of_an_unknown_criterion_exits_2(tmp_path: Path) -> None:
    code, out, err = _verdict(ARM_A, ARM_B, "--count", "findings")
    assert (code, out) == (2, "")
    assert err == "error: criterion 'findings' is in no record of arm A or arm B\n"
