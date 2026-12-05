"""The `overall` rule and `records finalize`: the one place that turns criteria into a case verdict.

A runner in another language writes records with criteria and without `overall`. `finalize`
adds `overall` by the rule of the record schema and checks each record against the schema.
"""

import json
import tempfile
from collections.abc import Iterable, Mapping
from pathlib import Path

from evalharness.schema import Json, Schema, as_schema, validate
from evalharness.stats import Verdict
from evalharness.verdict import RecordFileError


class LineError(Exception):
    """One record line that finalize cannot accept; the message names the field."""


def overall(criteria: Iterable[tuple[Verdict, bool]]) -> Verdict:
    """Return the case verdict from (verdict, gating) pairs, by the rule of the record schema.

    `fail` if any gating criterion is `fail`; else `unscored` if any gating criterion is
    `unscored`; else `pass`. A criterion that does not gate never changes the result.
    """
    gating = {verdict for verdict, gates in criteria if gates}
    if "fail" in gating:
        return "fail"
    if "unscored" in gating:
        return "unscored"
    return "pass"


def _criteria(value: Mapping[str, Json]) -> list[tuple[Verdict, bool]]:
    """Return the (verdict, gating) pairs of a record whose criteria passed the schema."""
    criteria = value["criteria"]
    if not isinstance(criteria, Mapping):
        msg = "criteria is not an object; validate the criteria first"
        raise TypeError(msg)
    pairs: list[tuple[Verdict, bool]] = []
    for item in criteria.values():
        if not isinstance(item, Mapping):
            msg = "criterion is not an object; validate the criteria first"
            raise TypeError(msg)
        verdict, gates = item["verdict"], item["gating"]
        match verdict:
            case "pass" | "fail" | "unscored" if isinstance(gates, bool):
                pairs.append((verdict, gates))
            case _:
                msg = "criterion fields do not have their schema types; validate them first"
                raise TypeError(msg)
    return pairs


def _finalize_line(line: str, schema: Schema) -> str:
    """Return one record line with `overall` set; raise LineError naming the field."""
    try:
        value: Json = json.loads(line)
    except json.JSONDecodeError as e:
        msg = f"not JSON: {e.msg}"
        raise LineError(msg) from e
    if not isinstance(value, Mapping):
        msg = "$: the record is not an object"
        raise LineError(msg)
    if "criteria" not in value:
        msg = "$: missing 'criteria'"
        raise LineError(msg)
    properties = as_schema(schema["properties"])
    errors = validate(value["criteria"], as_schema(properties["criteria"]), "$.criteria")
    if errors:
        raise LineError("; ".join(errors))
    computed = overall(_criteria(value))
    given = value.get("overall", computed)
    if given != computed:
        msg = f"$.overall: input {given!r} differs from the computed {computed!r}"
        raise LineError(msg)
    record = {**value, "overall": computed}
    errors = validate(record, schema)
    if errors:
        raise LineError("; ".join(errors))
    text = json.dumps(record, ensure_ascii=False)
    try:
        text.encode("utf-8")
    except UnicodeEncodeError as e:
        msg = "$: a string holds a lone surrogate, which UTF-8 cannot encode"
        raise LineError(msg) from e
    return text


def finalize(source: Path, target: Path, schema: Schema) -> int:
    """Write each record of source to target with `overall` set; return the count of records.

    Blank lines are dropped. target is written only when every record passes, and it replaces
    any file at that path in one step.

    Raises:
        RecordFileError: when a read, UTF-8 decoding, JSON parsing, the `overall` check, the
            schema check, or the write fails. The message names the file, and the line number
            and the field for a line error.
    """
    lines: list[str] = []
    try:
        with source.open("rb") as file:
            for n, raw in enumerate(file, 1):
                try:
                    line = raw.decode("utf-8")
                except UnicodeDecodeError as e:
                    msg = f"{source}:{n}: invalid UTF-8: {e.reason}"
                    raise RecordFileError(msg) from e
                if not line.strip():
                    continue
                try:
                    lines.append(_finalize_line(line, schema))
                except LineError as e:
                    msg = f"{source}:{n}: {e}"
                    raise RecordFileError(msg) from e
    except OSError as e:
        msg = f"{source}: {e.strerror}"
        raise RecordFileError(msg) from e
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=target.parent, delete=False, suffix=".tmp"
        ) as out:
            temporary = Path(out.name)
            out.writelines(line + "\n" for line in lines)
        temporary.replace(target)
    except OSError as e:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
        msg = f"{target}: {e.strerror}"
        raise RecordFileError(msg) from e
    return len(lines)
