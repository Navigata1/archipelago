#!/usr/bin/env python3
"""ARCHIPELAGO P1 gate-contract validator.
Usage:
  python3 scripts/validate_contracts.py                 # validate schemas + bundled examples
  python3 scripts/validate_contracts.py <artifact.json> ... # validate each artifact by filename
Exit nonzero on any failure — suitable as a mission-control gate command (shell-agnostic, no &&).
"""
import json, re, sys
from datetime import datetime
from pathlib import Path
try:
    from jsonschema import Draft202012Validator, FormatChecker
except ModuleNotFoundError:
    sys.exit("Contract validation and kickoff require Python with jsonschema installed.")

ROOT = Path(__file__).resolve().parent.parent
MAP = {
    "idea.lock": "idea.lock.schema.json",
    "plan.lock": "plan.lock.schema.json",
    "build-instantiation-brief": "build-instantiation-brief.schema.json",
    "evidence-bundle": "evidence-bundle.schema.json",
    "bundle": "evidence-bundle.schema.json",
    "state.extension": "state.extension.schema.json",
    "state": "state.extension.schema.json",
}

def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result

def invalid_constant(value):
    raise ValueError(f"invalid JSON number: {value}")

def parse_json(data):
    return json.loads(data.decode("utf-8"), object_pairs_hook=unique_object,
                      parse_constant=invalid_constant)

def schema_for(path: Path):
    for key, s in MAP.items():
        if key in path.name:
            return json.loads((ROOT / "schemas" / s).read_text())
    raise ValueError(f"no schema mapping for {path.name}")

# The optional jsonschema format dependencies vary between installations.
formats = FormatChecker(formats=[])


@formats.checks("date-time", raises=ValueError)
def valid_timestamp(value):
    if not isinstance(value, str):
        return True  # The schema handles the type.
    match = re.fullmatch(
        r"([0-9]{4}-[0-9]{2}-[0-9]{2})[Tt]([0-9]{2}:[0-9]{2}:[0-9]{2})"
        r"(?:[.][0-9]+)?(?:[Zz]|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])", value)
    if not match:
        return False
    # Parse clock and date only. Python 3.10 has narrower fractional-second support.
    datetime.fromisoformat("T".join(match.groups()))
    return True


def check(schema, inst, label):
    Draft202012Validator.check_schema(schema)
    errs = list(Draft202012Validator(schema, format_checker=formats).iter_errors(inst))
    if errs:
        print(f"[FAIL] {label}")
        for e in errs:
            print(f"   - {'/'.join(map(str, e.path)) or '<root>'}: {e.message}")
        return False
    print(f"[PASS] {label}")
    return True

if __name__ == "__main__":
    paths = list(map(Path, sys.argv[1:])) or sorted((ROOT / "examples").glob("*.json"))
    ok = bool(paths)
    for p in paths:
        try:
            ok &= check(schema_for(p), parse_json(p.read_bytes()), p.name)
        except (OSError, ValueError) as exc:
            print(f"[FAIL] {p.name}: {exc}", file=sys.stderr)
            ok = False
    sys.exit(0 if ok else 1)
