"""The case set, the arm file and the judge file: loading, checks and digests.

A case set is a folder with one folder for each case. A case folder holds `prompt.md`,
`case.json` (the criteria and an optional fixture) and an optional `input/` folder. The arm
file is a JSON list of arms. `docs/solvers.md` describes both formats. The judge file is a JSON
object; `docs/judge.md` describes it.
"""

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from evalharness.schema import Json

# A case id or an arm label is also a folder name, so it holds no path separator.
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
PLACEHOLDERS = frozenset({"prompt", "prompt_file", "work", "input", "output"})
BRACED = re.compile(r"\{([A-Za-z_]+)\}")
# The judge prompt template that the package ships; a judge file can name another one.
DEFAULT_JUDGE_PROMPT = Path(__file__).parent / "judge-prompt.md"
JUDGE_PLACEHOLDERS = frozenset({"criterion", "response"})
COMMIT = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")


class CaseSetError(Exception):
    """A case set or an arm file that the run cannot use; the message names the file and field."""


@dataclass(frozen=True)
class Criterion:
    """One criterion of a case. The judge reads `text`; the run copies `gating`."""

    name: str
    text: str
    gating: bool


@dataclass(frozen=True)
class Fixture:
    """A git repository and a commit; each run gets a fresh clone at that commit."""

    repo: Path
    commit: str


@dataclass(frozen=True)
class Case:
    """One case: its prompt, its criteria, an optional fixture and an optional input folder."""

    case_id: str
    prompt: str
    criteria: tuple[Criterion, ...]
    fixture: Fixture | None
    input_dir: Path | None


@dataclass(frozen=True)
class Arm:
    """One arm: a label, a command template, an optional answer file and extra environment."""

    label: str
    command: tuple[str, ...]
    answer_file: str | None
    env: Mapping[str, str]


@dataclass(frozen=True)
class Judge:
    """A judge: a command that reads one prompt on stdin, its model and provider, its template."""

    command: tuple[str, ...]
    model: str
    provider: str | None
    template: str
    prompt_sha256: str
    """The SHA-256 of the UTF-8 bytes of the template file, before the fill."""


def _fail(where: object, message: str, field: str = "") -> CaseSetError:
    """Return the error for one field of one file."""
    return CaseSetError(f"{where}{field}: {message}")


def _read_json(path: Path) -> Json:
    """Return the decoded JSON in path."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except OSError as e:
        raise _fail(path, str(e.strerror)) from e
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise _fail(path, f"not JSON: {e}") from e


def _object(value: Json, where: str, allowed: frozenset[str]) -> Mapping[str, Json]:
    """Return value as an object whose keys are all in allowed."""
    if not isinstance(value, Mapping):
        raise _fail(where, "not an object")
    unknown = sorted(set(value) - allowed)
    if unknown:
        raise _fail(where, f"unknown keys {unknown}")
    return value


def _string(value: Json, where: str) -> str:
    """Return value as a string that is not empty."""
    if not isinstance(value, str) or not value:
        raise _fail(where, "not a string that is not empty")
    return value


def _criteria(value: Json, where: str) -> tuple[Criterion, ...]:
    """Return the criteria list of a case: unique names and at least one gating criterion."""
    if isinstance(value, str) or not isinstance(value, Sequence) or not value:
        raise _fail(where, "not a list with at least one criterion")
    criteria: list[Criterion] = []
    for i, item in enumerate(value):
        at = f"{where}[{i}]"
        fields = _object(item, at, frozenset({"name", "text", "gating"}))
        gating = fields.get("gating")
        if not isinstance(gating, bool):
            raise _fail(at, "not true or false", ".gating")
        name = _string(fields.get("name"), f"{at}.name")
        criteria.append(Criterion(name, _string(fields.get("text"), f"{at}.text"), gating))
    if len({c.name for c in criteria}) < len(criteria):
        raise _fail(where, "two criteria have the same name")
    # An unjudged record must have overall unscored, and the overall rule gives pass when no
    # criterion gates.
    if not any(c.gating for c in criteria):
        raise _fail(where, "no criterion gates")
    return tuple(criteria)


def _fixture(value: Json, where: str, folder: Path) -> Fixture | None:
    """Return the fixture of a case, or None when the case has none."""
    if value is None:
        return None
    fields = _object(value, where, frozenset({"repo", "commit"}))
    commit = _string(fields.get("commit"), f"{where}.commit")
    if not COMMIT.match(commit):
        raise _fail(where, "not a full lowercase hex commit id", ".commit")
    return Fixture((folder / _string(fields.get("repo"), f"{where}.repo")).resolve(), commit)


def load_case(folder: Path) -> Case:
    """Return the case in one case folder."""
    if not NAME.match(folder.name):
        raise _fail(folder, "the folder name is not a case id")
    where = str(folder / "case.json")
    fields = _object(_read_json(folder / "case.json"), where, frozenset({"criteria", "fixture"}))
    try:
        prompt = (folder / "prompt.md").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise _fail(folder / "prompt.md", str(e)) from e
    input_dir = folder / "input"
    return Case(
        folder.name,
        prompt,
        _criteria(fields.get("criteria"), f"{where}: criteria"),
        _fixture(fields.get("fixture"), f"{where}: fixture", folder),
        input_dir if input_dir.is_dir() else None,
    )


def load_cases(folder: Path) -> list[Case]:
    """Return the cases of a case set, sorted by case id."""
    if not folder.is_dir():
        raise _fail(folder, "not a folder")
    cases = [load_case(p) for p in sorted(folder.iterdir()) if p.is_dir()]
    if not cases:
        raise _fail(folder, "no case folder")
    return cases


def _template(value: Json, where: str) -> tuple[str, ...]:
    """Return a command template: a list of strings that names only known placeholders."""
    if isinstance(value, str) or not isinstance(value, Sequence) or not value:
        raise _fail(where, "not a list of at least one string")
    command = tuple(_string(item, f"{where}[{i}]") for i, item in enumerate(value))
    for part in command:
        unknown = set(BRACED.findall(part)) - PLACEHOLDERS
        if unknown:
            raise _fail(where, f"unknown placeholders {sorted(unknown)}")
    return command


def _env(value: Json, where: str) -> dict[str, str]:
    """Return the extra environment of an arm: names to string values."""
    if not isinstance(value, Mapping):
        raise _fail(where, "not an object")
    return {name: _string(item, f"{where}.{name}") for name, item in value.items()}


def _arm(value: Json, where: str) -> Arm:
    """Return one arm of the arm file."""
    keys = frozenset({"label", "command", "answer_file", "env"})
    fields = _object(value, where, keys)
    label = _string(fields.get("label"), f"{where}.label")
    if not NAME.match(label):
        raise _fail(where, "not a name of letters, digits, '.', '_' or '-'", ".label")
    answer_file = fields.get("answer_file")
    if answer_file is not None:
        answer_file = _string(answer_file, f"{where}.answer_file")
        if Path(answer_file).is_absolute() or ".." in Path(answer_file).parts:
            raise _fail(where, "not a path inside the output folder", ".answer_file")
    return Arm(
        label,
        _template(fields.get("command"), f"{where}.command"),
        answer_file,
        _env(fields.get("env", {}), f"{where}.env"),
    )


def load_arms(path: Path) -> list[Arm]:
    """Return the arms of an arm file, in file order; labels are unique."""
    value = _read_json(path)
    if isinstance(value, str) or not isinstance(value, Sequence) or not value:
        raise _fail(path, "not a list of at least one arm")
    arms = [_arm(item, f"{path}: [{i}]") for i, item in enumerate(value)]
    if len({a.label for a in arms}) < len(arms):
        raise _fail(path, "two arms have the same label")
    return arms


def case_set_sha256(folder: Path, cases: Sequence[Case]) -> str:
    """Return the SHA-256 over the sorted case ids and every file in their case folders."""
    digest = hashlib.sha256()
    for case in cases:
        root = folder / case.case_id
        for path in sorted(p for p in root.rglob("*") if p.is_file()):
            digest.update(f"{case.case_id}/{path.relative_to(root).as_posix()}\0".encode())
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def fixture_manifest_sha256(cases: Sequence[Case]) -> str | None:
    """Return the SHA-256 over each case id and its fixture commit; None when no case has one."""
    lines = [f"{c.case_id} {c.fixture.commit}\n" for c in cases if c.fixture is not None]
    return hashlib.sha256("".join(lines).encode()).hexdigest() if lines else None


def load_judge(path: Path) -> Judge:
    """Return the judge of a judge file; a relative `prompt` path is from the judge file."""
    where = f"{path}: "
    keys = frozenset({"command", "model", "provider", "prompt"})
    fields = _object(_read_json(path), where, keys)
    command = _template(fields.get("command"), f"{where}command")
    if any(BRACED.search(part) for part in command):
        raise _fail(where, "the judge reads its prompt on stdin; no placeholders", "command")
    provider = fields.get("provider")
    if provider is not None:
        provider = _string(provider, f"{where}provider")
    prompt = fields.get("prompt")
    template_path = (
        DEFAULT_JUDGE_PROMPT if prompt is None else path.parent / _string(prompt, f"{where}prompt")
    )
    try:
        raw = template_path.read_bytes()
        template = raw.decode("utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise _fail(template_path, str(e)) from e
    missing = JUDGE_PLACEHOLDERS - set(BRACED.findall(template))
    if missing:
        raise _fail(template_path, f"the template lacks the placeholders {sorted(missing)}")
    return Judge(
        command,
        _string(fields.get("model"), f"{where}model"),
        provider,
        template,
        hashlib.sha256(raw).hexdigest(),
    )
