# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""The feature-plugin contract (docs/api/pro-features.yaml), for tests.

``conforms(value, schema)`` checks a value against the small JSON Schema
subset the contract uses: type (or a list of types, "null" included),
properties, required, items, additionalProperties, enum and $ref. Extra
properties are allowed unless additionalProperties says otherwise: the
contract lets either side add optional fields."""

from __future__ import annotations

from functools import cache
from pathlib import Path
from typing import Any

import yaml

CONTRACT = Path(__file__).resolve().parents[2] / "docs" / "api" / "pro-features.yaml"

_TYPES = {
    "object": dict, "array": list, "string": str, "boolean": bool, "null": type(None),
}


@cache
def contract() -> dict[str, Any]:
    return yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))


def schema(name: str) -> dict[str, Any]:
    return contract()["components"]["schemas"][name]


def _resolve(s: dict[str, Any]) -> dict[str, Any]:
    ref = s.get("$ref")
    if ref:
        return schema(ref.rsplit("/", 1)[-1])
    return s


def _is(value: Any, t: str) -> bool:
    if t == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if t == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    return isinstance(value, _TYPES[t])


def conforms(value: Any, s: dict[str, Any] | str, where: str = "$") -> None:
    """Raise AssertionError, naming the path, when ``value`` does not fit."""
    s = _resolve(schema(s) if isinstance(s, str) else s)
    types = s.get("type")
    if types is not None:
        types = types if isinstance(types, list) else [types]
        assert any(_is(value, t) for t in types), f"{where}: {value!r} is not {types}"
    if "enum" in s:
        assert value in s["enum"], f"{where}: {value!r} not in {s['enum']}"
    if isinstance(value, dict):
        for key in s.get("required", []):
            assert key in value, f"{where}: missing {key!r}"
        props = s.get("properties", {})
        extra = s.get("additionalProperties")
        for key, v in value.items():
            if key in props:
                conforms(v, props[key], f"{where}.{key}")
            elif isinstance(extra, dict):
                conforms(v, extra, f"{where}.{key}")
            elif extra is False:
                raise AssertionError(f"{where}: unexpected {key!r}")
    if isinstance(value, list) and "items" in s:
        for i, v in enumerate(value):
            conforms(v, s["items"], f"{where}[{i}]")


def operations(tag: str) -> list[tuple[str, str, dict[str, Any]]]:
    """(METHOD, path, operation) for every operation with ``tag``."""
    out = []
    for path, item in contract()["paths"].items():
        for method, op in item.items():
            if tag in op.get("tags", []):
                out.append((method.upper(), path, op))
    return out


def request_schema(op: dict[str, Any]) -> dict[str, Any] | None:
    try:
        return _resolve(op["requestBody"]["content"]["application/json"]["schema"])
    except KeyError:
        return None


def response_schema(op: dict[str, Any], status: str) -> dict[str, Any] | None:
    try:
        return op["responses"][status]["content"]["application/json"]["schema"]
    except KeyError:
        return None
