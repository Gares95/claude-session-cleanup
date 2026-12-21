"""A small JSON Schema subset validator so contract tests need no dependency.

Supports: type (single or list), const, enum, required, properties,
additionalProperties (bool or schema), items, minItems, minimum, pattern,
oneOf, anyOf, and local ``$ref`` to ``#/$defs/...`` (sibling keywords are
applied too). ``const`` and ``enum`` compare JSON values, so ``true`` never
equals ``1``.
"""

from __future__ import annotations

import re

_TYPES = {
    "object": dict,
    "array": list,
    "string": str,
    "boolean": bool,
    "null": type(None),
}


def _is_type(value, name: str) -> bool:
    if name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if name == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    return isinstance(value, _TYPES[name])


def _same(left, right) -> bool:
    """JSON equality: booleans never equal numbers (in Python, True == 1)."""
    if isinstance(left, bool) or isinstance(right, bool):
        return isinstance(left, bool) and isinstance(right, bool) and left is right
    return left == right


def validate(value, schema: dict, root: dict | None = None, path: str = "$") -> list[str]:
    root = root or schema
    errors: list[str] = []
    if "$ref" in schema:
        target = root
        for part in schema["$ref"].lstrip("#/").split("/"):
            target = target[part]
        errors += validate(value, target, root, path)
        schema = {key: item for key, item in schema.items() if key != "$ref"}
    if "type" in schema:
        names = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(_is_type(value, name) for name in names):
            return errors + [f"{path}: expected {names}, got {type(value).__name__}"]
    if "const" in schema and not _same(value, schema["const"]):
        errors.append(f"{path}: expected const {schema['const']!r}")
    if "enum" in schema and not any(_same(value, item) for item in schema["enum"]):
        errors.append(f"{path}: {value!r} not in enum")
    if "oneOf" in schema:
        matches = sum(1 for branch in schema["oneOf"] if not validate(value, branch, root, path))
        if matches != 1:
            errors.append(f"{path}: matches {matches} of the oneOf alternatives, not exactly one")
    if "anyOf" in schema and all(validate(value, branch, root, path) for branch in schema["anyOf"]):
        errors.append(f"{path}: matches none of the anyOf alternatives")
    if isinstance(value, str) and "pattern" in schema and not re.search(schema["pattern"], value):
        errors.append(f"{path}: {value!r} does not match pattern")
    if isinstance(value, (int, float)) and not isinstance(value, bool) and "minimum" in schema:
        if value < schema["minimum"]:
            errors.append(f"{path}: {value} below minimum")
    if isinstance(value, dict):
        for key in schema.get("required", []):
            if key not in value:
                errors.append(f"{path}: missing required {key!r}")
        properties = schema.get("properties", {})
        extra = schema.get("additionalProperties", True)
        for key, item in value.items():
            if key in properties:
                errors += validate(item, properties[key], root, f"{path}.{key}")
            elif extra is False:
                errors.append(f"{path}: unexpected property {key!r}")
            elif isinstance(extra, dict):
                errors += validate(item, extra, root, f"{path}.{key}")
    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0):
            errors.append(f"{path}: fewer than {schema['minItems']} items")
        if "items" in schema:
            for index, item in enumerate(value):
                errors += validate(item, schema["items"], root, f"{path}[{index}]")
    return errors
