"""Loading a case set and an arm file: each refusal names the file and the field."""

import json
import re
from pathlib import Path

import pytest

from evalharness.cases import CaseSetError, case_set_sha256, load_arms, load_cases

GOOD_CRITERIA = [{"name": "found", "text": "It names the defect.", "gating": True}]
COMMIT = "a" * 40


def _case_set(root: Path, case: object, name: str = "c1", prompt: bool = True) -> Path:
    folder = root / "cases" / name
    folder.mkdir(parents=True)
    (folder / "case.json").write_text(json.dumps(case))
    if prompt:
        (folder / "prompt.md").write_text("p")
    return root / "cases"


@pytest.mark.parametrize(
    ("case", "message"),
    [
        ([], "case.json: not an object"),
        ({"criteria": GOOD_CRITERIA, "extra": 1}, "unknown keys ['extra']"),
        ({"criteria": []}, "criteria: not a list with at least one criterion"),
        ({"criteria": [{"name": "x", "text": "t", "gating": "yes"}]}, "criteria[0].gating"),
        ({"criteria": [{"name": "", "text": "t", "gating": True}]}, "criteria[0].name"),
        ({"criteria": GOOD_CRITERIA * 2}, "two criteria have the same name"),
        ({"criteria": [{"name": "x", "text": "t", "gating": False}]}, "no criterion gates"),
        ({"criteria": GOOD_CRITERIA, "fixture": {"repo": "r", "commit": "main"}}, ".commit"),
    ],
)
def test_a_bad_case_is_refused_naming_the_field(tmp_path: Path, case: object, message: str) -> None:
    with pytest.raises(CaseSetError, match=re.escape(message)):
        load_cases(_case_set(tmp_path, case))


def test_a_case_without_a_prompt_is_refused(tmp_path: Path) -> None:
    with pytest.raises(CaseSetError, match=r"prompt\.md"):
        load_cases(_case_set(tmp_path, {"criteria": GOOD_CRITERIA}, prompt=False))


def test_a_case_folder_name_that_is_not_an_id_is_refused(tmp_path: Path) -> None:
    with pytest.raises(CaseSetError, match="not a case id"):
        load_cases(_case_set(tmp_path, {"criteria": GOOD_CRITERIA}, name=".hidden"))


def test_a_case_json_that_is_not_json_is_refused(tmp_path: Path) -> None:
    folder = _case_set(tmp_path, {"criteria": GOOD_CRITERIA})
    (folder / "c1" / "case.json").write_text("{")
    with pytest.raises(CaseSetError, match="not JSON"):
        load_cases(folder)


@pytest.mark.parametrize("make", [False, True])
def test_a_case_set_without_cases_is_refused(tmp_path: Path, make: bool) -> None:
    folder = tmp_path / "cases"
    if make:
        folder.mkdir()
    with pytest.raises(CaseSetError, match="no case folder" if make else "not a folder"):
        load_cases(folder)


def test_a_fixture_repo_is_relative_to_its_case_folder(tmp_path: Path) -> None:
    fixture = {"repo": "../../repo", "commit": COMMIT}
    [case] = load_cases(_case_set(tmp_path, {"criteria": GOOD_CRITERIA, "fixture": fixture}))
    assert case.fixture is not None
    assert (case.fixture.repo, case.fixture.commit) == (tmp_path / "repo", COMMIT)


def test_the_case_set_digest_changes_with_a_prompt(tmp_path: Path) -> None:
    folder = _case_set(tmp_path, {"criteria": GOOD_CRITERIA})
    before = case_set_sha256(folder, load_cases(folder))
    (folder / "c1" / "prompt.md").write_text("q")
    assert case_set_sha256(folder, load_cases(folder)) != before


def _arm_file(root: Path, arms: object) -> Path:
    path = root / "arms.json"
    path.write_text(json.dumps(arms))
    return path


ARM = {"label": "a", "command": ["echo", "{prompt}"]}


@pytest.mark.parametrize(
    ("arms", "message"),
    [
        ({}, "not a list of at least one arm"),
        ([ARM, ARM], "two arms have the same label"),
        ([{**ARM, "label": "a/b"}], ".label"),
        ([{**ARM, "command": []}], "command: not a list"),
        ([{**ARM, "command": ["echo", "{prompt_text}"]}], "unknown placeholders"),
        ([{**ARM, "answer_file": "../x"}], ".answer_file"),
        ([{**ARM, "env": []}], ".env: not an object"),
        ([{**ARM, "env": {"A": 1}}], ".env.A"),
        ([{**ARM, "provenance": {"model": "m"}}], "unknown keys"),
        ([{**ARM, "provenance": {"provider": 3}}], ".provenance.provider"),
        ([{**ARM, "provenance": {"sampling": "low"}}], ".sampling"),
    ],
)
def test_a_bad_arm_file_is_refused_naming_the_field(
    tmp_path: Path, arms: object, message: str
) -> None:
    with pytest.raises(CaseSetError, match=re.escape(message)):
        load_arms(_arm_file(tmp_path, arms))


def test_a_missing_arm_file_is_refused(tmp_path: Path) -> None:
    with pytest.raises(CaseSetError, match=re.escape("arms.json")):
        load_arms(tmp_path / "arms.json")


def test_an_arm_states_its_provenance_and_the_rest_is_null(tmp_path: Path) -> None:
    [arm] = load_arms(_arm_file(tmp_path, [{**ARM, "provenance": {"provider": "anthropic"}}]))
    assert arm.provenance == {"provider": "anthropic", "sampling": None, "served_model": None}
