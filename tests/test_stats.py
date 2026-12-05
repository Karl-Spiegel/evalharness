"""Tests for evalharness.stats. Each statistic is checked against its cited worked example."""

import pytest

from evalharness.stats import (
    CountPairs,
    PairedFlips,
    TBound,
    Verdict,
    case_flips,
    cohen_kappa,
    exact_mcnemar,
    krippendorff_alpha,
    paired_counts,
    paired_flips,
    paired_t_bound,
    sign_test,
    single_run_rule,
)

THREE_DP = 5e-4


def _two_rater_lists(cells: dict[tuple[str, str], int]) -> tuple[list[str], list[str]]:
    """Expand a (rater b, rater a) -> count table into two aligned label lists."""
    a: list[str] = []
    b: list[str] = []
    for (label_b, label_a), count in cells.items():
        a += [label_a] * count
        b += [label_b] * count
    return a, b


# Cohen (1960), Table 2, frequencies. Key: (Judge B category, Judge A category).
COHEN_1960_TABLE_2 = {
    ("1", "1"): 88,
    ("1", "2"): 14,
    ("1", "3"): 18,
    ("2", "1"): 10,
    ("2", "2"): 40,
    ("2", "3"): 10,
    ("3", "1"): 2,
    ("3", "2"): 6,
    ("3", "3"): 12,
}

# Krippendorff (2011), section C: rows are observers A to D, columns are units 1 to 12.
_N = None
KRIPPENDORFF_2011_C = [
    ["1", "2", "3", "3", "2", "1", "4", "1", "2", _N, _N, _N],
    ["1", "2", "3", "3", "2", "2", "4", "1", "2", "5", _N, "3"],
    [_N, "3", "3", "3", "2", "3", "4", "2", "2", "5", "1", _N],
    ["1", "2", "3", "3", "2", "4", "4", "1", "2", "5", "1", _N],
]
KRIPPENDORFF_2011_C_UNITS = [list(unit) for unit in zip(*KRIPPENDORFF_2011_C, strict=True)]

# Student (1908) sleep data, as in R datasets::sleep: extra hours of sleep per patient.
SLEEP_DRUG_1 = [0.7, -1.6, -0.2, -1.2, -0.1, 3.4, 3.7, 0.8, 0.0, 2.0]
SLEEP_DRUG_2 = [1.9, 0.8, 1.1, 0.1, -0.1, 4.4, 5.5, 1.6, 4.6, 3.4]
SLEEP_DIFFS = [d2 - d1 for d1, d2 in zip(SLEEP_DRUG_1, SLEEP_DRUG_2, strict=True)]


def _approval_surveys() -> tuple[dict[str, Verdict], dict[str, Verdict]]:
    """Agresti (1990) p. 350: 794 approve twice, 150 approve then not, 86 not then approve."""
    rows: list[tuple[Verdict, Verdict, int]] = [
        ("pass", "pass", 794),
        ("pass", "fail", 150),
        ("fail", "pass", 86),
        ("fail", "fail", 570),
    ]
    first: dict[str, Verdict] = {}
    second: dict[str, Verdict] = {}
    for va, vb, count in rows:
        for _ in range(count):
            case_id = f"r{len(first):04d}"
            first[case_id] = va
            second[case_id] = vb
    return first, second


def test_paired_flips_matches_agresti_approval_table() -> None:
    first, second = _approval_surveys()
    flips = paired_flips(first, second)
    assert (flips.n_paired, flips.a_only, flips.b_only, flips.both, flips.neither) == (
        1600,
        150,
        86,
        794,
        570,
    )
    assert flips.excluded == 0
    assert flips.net == -64


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ({"c1": "pass", "c2": "unscored"}, {"c1": "pass", "c2": "pass"}),
        ({"c1": "pass", "c2": "fail"}, {"c1": "pass", "c2": "unscored"}),
        ({"c1": "pass"}, {"c1": "pass", "c2": "fail"}),
        ({"c1": "pass", "c2": "pass"}, {"c1": "pass"}),
    ],
    ids=["unscored-in-a", "unscored-in-b", "missing-from-a", "missing-from-b"],
)
def test_paired_flips_excludes_and_counts_unscored_or_missing(
    a: dict[str, Verdict], b: dict[str, Verdict]
) -> None:
    flips = paired_flips(a, b)
    assert (flips.n_paired, flips.both, flips.excluded) == (1, 1, 1)


type ByCase = dict[str, dict[int, Verdict]]


def _deer_by_case(repeats: int) -> tuple[ByCase, ByCase]:
    """Ten cases: b wins eight and a wins two, the same outcome in every repeat."""
    a: ByCase = {}
    b: ByCase = {}
    for i in range(10):
        wins_b = i < 8
        for r in range(repeats):
            a.setdefault(f"c{i}", {})[r] = "fail" if wins_b else "pass"
            b.setdefault(f"c{i}", {})[r] = "pass" if wins_b else "fail"
    return a, b


def test_case_flips_counts_a_repeated_case_once() -> None:
    once = case_flips(*_deer_by_case(1))
    twice = case_flips(*_deer_by_case(2))
    assert (once.n_paired, once.a_only, once.b_only) == (10, 2, 8)
    assert twice == once


def test_case_flips_decides_a_case_by_passes_over_shared_repeats() -> None:
    a: dict[str, dict[int, Verdict]] = {
        "split": {0: "pass", 1: "fail"},
        "tie-pass": {0: "pass", 1: "pass"},
        "tie-fail": {0: "fail"},
        "no-shared": {0: "unscored", 1: "pass"},
    }
    b: dict[str, dict[int, Verdict]] = {
        "split": {0: "pass", 1: "pass"},
        "tie-pass": {0: "pass", 1: "pass"},
        "tie-fail": {0: "fail"},
        "no-shared": {0: "pass", 2: "pass"},
    }
    flips = case_flips(a, b)
    assert (flips.b_only, flips.a_only, flips.both, flips.neither, flips.excluded) == (
        1,
        0,
        1,
        1,
        1,
    )
    assert flips.n_paired == 3


def test_exact_mcnemar_over_case_flips_is_unchanged_by_repeating_every_case() -> None:
    once = exact_mcnemar(case_flips(*_deer_by_case(1)))
    twice = exact_mcnemar(case_flips(*_deer_by_case(2)))
    assert once is not None
    assert twice == once
    assert once.p_value == pytest.approx(0.109375, abs=1e-9)


def test_exact_mcnemar_matches_zar_deer_legs_sign_test() -> None:
    # 10 deer: the right hind leg longer in 8 (b), the left in 2 (a). Two-sided p = 112/1024.
    flips = PairedFlips(n_paired=10, a_only=2, b_only=8, both=0, neither=0, excluded=0)
    test = exact_mcnemar(flips)
    assert test is not None
    assert test.discordant == 10
    assert test.p_value == pytest.approx(0.109375, abs=1e-9)


def test_exact_mcnemar_is_none_without_discordant_cases() -> None:
    flips = PairedFlips(n_paired=8, a_only=0, b_only=0, both=5, neither=3, excluded=0)
    assert exact_mcnemar(flips) is None


def test_cohen_kappa_matches_cohen_1960_table_2() -> None:
    a, b = _two_rater_lists(COHEN_1960_TABLE_2)
    assert cohen_kappa(a, b) == pytest.approx(0.492, abs=THREE_DP)


def test_cohen_kappa_is_none_without_items() -> None:
    assert cohen_kappa([], []) is None


def test_cohen_kappa_is_none_when_lengths_differ() -> None:
    assert cohen_kappa(["x", "y"], ["x"]) is None


def test_cohen_kappa_is_none_with_one_category() -> None:
    assert cohen_kappa(["x", "x"], ["x", "x"]) is None


def test_krippendorff_alpha_nominal_matches_2011_example_c() -> None:
    assert krippendorff_alpha(KRIPPENDORFF_2011_C_UNITS) == pytest.approx(0.743, abs=THREE_DP)


def test_krippendorff_alpha_ordinal_matches_2011_example_c() -> None:
    alpha = krippendorff_alpha(KRIPPENDORFF_2011_C_UNITS, level="ordinal")
    assert alpha == pytest.approx(0.815, abs=THREE_DP)


def test_krippendorff_alpha_is_none_with_fewer_than_two_pairable_units() -> None:
    assert krippendorff_alpha([["1", "2"], ["1", None], [None, None]]) is None


def test_krippendorff_alpha_is_none_with_one_distinct_value() -> None:
    assert krippendorff_alpha([["1", "1"], ["1", "1", None]]) is None


def test_krippendorff_alpha_ordinal_is_none_for_a_non_integer_value() -> None:
    assert krippendorff_alpha([["1", "high"], ["1", "1"]], level="ordinal") is None


def test_single_run_rule_matches_nist_numacc1() -> None:
    rule = single_run_rule([10000001, 10000003, 10000002])
    assert rule is not None
    assert (rule.n_repeats, rule.mean, rule.sd) == (3, 10000002.0, 1.0)
    assert rule.threshold_cases == pytest.approx(2.77, abs=THREE_DP)
    assert rule.cov == pytest.approx(1 / 10000002)
    assert rule.multiplier == 2.77


def test_single_run_rule_is_none_with_fewer_than_three_repeats() -> None:
    assert single_run_rule([5, 6]) is None


def test_single_run_rule_is_none_on_a_zero_mean() -> None:
    assert single_run_rule([0, 0, 0]) is None


def test_paired_t_bound_matches_student_sleep_data() -> None:
    bound = paired_t_bound(SLEEP_DIFFS)
    assert bound is not None
    assert (bound.n, bound.df, bound.confidence) == (10, 9, 0.95)
    assert bound.mean == pytest.approx(1.58, abs=THREE_DP)
    assert bound.half_width == pytest.approx(0.880, abs=THREE_DP)
    assert bound.lower == pytest.approx(0.700, abs=THREE_DP)
    assert bound.upper == pytest.approx(2.460, abs=THREE_DP)


def test_paired_t_bound_is_none_with_fewer_than_two_diffs() -> None:
    assert paired_t_bound([1.0]) is None


def test_paired_t_bound_rejects_a_confidence_outside_the_open_unit_interval() -> None:
    with pytest.raises(ValueError, match="strictly between 0 and 1"):
        paired_t_bound([1.0, 2.0], confidence=1.0)


def test_paired_t_bound_at_99_percent_is_wider_than_at_95() -> None:
    diffs = [1.0, 2.0, 4.0, 3.0]
    narrow, wide = paired_t_bound(diffs, 0.95), paired_t_bound(diffs, 0.99)
    assert narrow is not None
    assert wide is not None
    assert wide.half_width > narrow.half_width


@pytest.mark.parametrize(
    ("mean", "clear"),
    [(1.0, True), (-1.0, True), (0.25, False)],
    ids=["above-zero", "below-zero", "straddles-zero"],
)
def test_t_bound_clear_of_zero(mean: float, clear: bool) -> None:
    bound = TBound(n=10, df=9, mean=mean, half_width=0.5, confidence=0.95)
    assert bound.clear_of_zero is clear


# Zar (1999), as given on Wikipedia, "Sign test": hind and foreleg lengths (cm) of 10 deer.
ZAR_HIND = [142, 140, 144, 144, 142, 146, 149, 150, 142, 148]
ZAR_FORE = [138, 136, 147, 139, 143, 141, 143, 145, 136, 146]


def _once(values: list[int | None]) -> dict[str, dict[int, int | None]]:
    """Return one count per case, all on repeat 0, keyed c0, c1, ..."""
    return {f"c{i}": {0: v} for i, v in enumerate(values)}


def test_sign_test_matches_zar_deer_legs() -> None:
    # a = hind leg, b = foreleg: the foreleg is shorter in 8 deer, the hind leg in 2.
    pairs = paired_counts(_once([*ZAR_HIND]), _once([*ZAR_FORE]))
    assert pairs == CountPairs(a_fewer=2, b_fewer=8, ties=0, missing=0)
    assert sign_test(pairs) == pytest.approx(0.109375, abs=1e-12)


def test_sign_test_drops_a_tie_as_in_the_consumer_preference_example() -> None:
    # Wikipedia, "Sign test", one-sided example: 8 prefer B, 1 prefers A, 1 has no preference.
    # A preference is the lower count: one-sided p 0.01953125, two-sided twice that.
    a = _once([1, 1, 1, 1, 1, 1, 1, 1, 0, 1])
    b = _once([0, 0, 0, 0, 0, 0, 0, 0, 1, 1])
    pairs = paired_counts(a, b)
    assert pairs == CountPairs(a_fewer=1, b_fewer=8, ties=1, missing=0)
    assert pairs.n_pairs == 10
    assert sign_test(pairs) == pytest.approx(0.0390625, abs=1e-12)


def test_sign_test_is_none_when_every_pair_ties() -> None:
    pairs = paired_counts(_once([0, 2, 0]), _once([0, 2, 0]))
    assert pairs == CountPairs(a_fewer=0, b_fewer=0, ties=3, missing=0)
    assert sign_test(pairs) is None


def test_a_missing_count_leaves_the_pairing_and_is_not_zero() -> None:
    # Read as 0, c1 would be a tie and c2 a case where a has fewer.
    a = _once([3, None, None])
    b = _once([1, 0, 4])
    pairs = paired_counts(a, {**b, "only-b": {0: 2}})
    assert pairs == CountPairs(a_fewer=0, b_fewer=1, ties=0, missing=3)
    assert sign_test(pairs) == pytest.approx(1.0)


def test_paired_counts_compare_case_means_over_shared_repeats() -> None:
    # c1: means 1 and 2 over repeats 0..2. c2: repeat 1 lacks a count in b, so only repeats 0
    # and 2 pair: a 4/2, b 4/2, a tie (with repeat 1, a would have the higher mean).
    # c3: a counted only repeat 0, b only repeat 1: no shared repeat, so missing.
    a = {"c1": {0: 0, 1: 1, 2: 2}, "c2": {0: 1, 1: 5, 2: 3}, "c3": {0: 1, 1: None}}
    b = {"c1": {0: 2, 1: 2, 2: 2}, "c2": {0: 2, 1: None, 2: 2}, "c3": {0: None, 1: 1}}
    assert paired_counts(a, b) == CountPairs(a_fewer=1, b_fewer=0, ties=1, missing=1)


def test_paired_counts_count_a_repeated_case_once() -> None:
    once = paired_counts(_once([*ZAR_HIND]), _once([*ZAR_FORE]))
    twice = paired_counts(
        {f"c{i}": {0: v, 1: v} for i, v in enumerate(ZAR_HIND)},
        {f"c{i}": {0: v, 1: v} for i, v in enumerate(ZAR_FORE)},
    )
    assert twice == once
