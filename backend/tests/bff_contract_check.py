import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
BFF_CONTRACT_PATH = REPO_ROOT / "docs" / "api" / "bff.openapi.yaml"


def load_bff_contract() -> dict[str, Any]:
    with BFF_CONTRACT_PATH.open(encoding="utf-8") as handle:
        doc = yaml.safe_load(handle)
    assert isinstance(doc, dict)
    return doc


def _resolve_ref(doc: dict[str, Any], ref: str) -> Any:
    assert ref.startswith("#/"), f"Unsupported ref: {ref}"
    node: Any = doc
    for part in ref[2:].split("/"):
        key = part.replace("~1", "/").replace("~0", "~")
        node = node[key]
    return node


def _resolve_schema(doc: dict[str, Any], schema: dict[str, Any]) -> dict[str, Any]:
    if "$ref" in schema:
        target = _resolve_ref(doc, str(schema["$ref"]))
        assert isinstance(target, dict)
        return _resolve_schema(doc, target)
    return schema


def get_response_schema(
    doc: dict[str, Any],
    path: str,
    method: str,
    status_code: int,
) -> dict[str, Any]:
    response = doc["paths"][path][method.lower()]["responses"][str(status_code)]
    if "$ref" in response:
        response = _resolve_ref(doc, str(response["$ref"]))
    raw_schema = response["content"]["application/json"]["schema"]
    assert isinstance(raw_schema, dict)
    return _resolve_schema(doc, raw_schema)


def assert_matches_schema(
    doc: dict[str, Any],
    raw_schema: dict[str, Any],
    value: Any,
    location: str = "$",
) -> None:
    schema = _resolve_schema(doc, raw_schema)

    if "anyOf" in schema:
        errors: list[str] = []
        for option in schema["anyOf"]:
            try:
                assert_matches_schema(doc, option, value, location)
                return
            except AssertionError as exc:
                errors.append(str(exc))
        raise AssertionError(f"{location}: {value!r} matched no anyOf branch: {errors}")

    expected_type = schema.get("type")
    if isinstance(expected_type, list):
        if value is None and "null" in expected_type:
            return
        non_null = [t for t in expected_type if t != "null"]
        if len(non_null) == 1:
            expected_type = non_null[0]
        else:
            for item_type in non_null:
                try:
                    assert_matches_schema(doc, {**schema, "type": item_type}, value, location)
                    return
                except AssertionError:
                    continue
            raise AssertionError(f"{location}: {value!r} did not match types {expected_type}")

    if expected_type == "null":
        assert value is None, f"{location}: expected null, got {value!r}"
        return

    if expected_type == "string":
        assert isinstance(value, str), f"{location}: expected string, got {type(value).__name__}"
        if "enum" in schema:
            assert value in schema["enum"], f"{location}: {value!r} not in enum {schema['enum']}"
        if schema.get("format") == "uuid":
            uuid.UUID(value)
        elif schema.get("format") == "date-time":
            parsed = datetime.fromisoformat(value)
            assert parsed.tzinfo is not None, f"{location}: date-time missing timezone: {value!r}"
        if "minLength" in schema:
            assert len(value) >= schema["minLength"], f"{location}: shorter than minLength"
        if "maxLength" in schema:
            assert len(value) <= schema["maxLength"], f"{location}: longer than maxLength"
        return

    if expected_type == "integer":
        assert isinstance(value, int) and not isinstance(value, bool), (
            f"{location}: expected integer, got {value!r}"
        )
        if "minimum" in schema:
            assert value >= schema["minimum"], f"{location}: {value} < {schema['minimum']}"
        if "maximum" in schema:
            assert value <= schema["maximum"], f"{location}: {value} > {schema['maximum']}"
        return

    if expected_type == "number":
        assert isinstance(value, (int, float)) and not isinstance(value, bool), (
            f"{location}: expected number, got {value!r}"
        )
        if "minimum" in schema:
            assert value >= schema["minimum"], f"{location}: {value} < {schema['minimum']}"
        if "maximum" in schema:
            assert value <= schema["maximum"], f"{location}: {value} > {schema['maximum']}"
        return

    if expected_type == "boolean":
        assert isinstance(value, bool), f"{location}: expected boolean, got {value!r}"
        return

    if expected_type == "array":
        assert isinstance(value, list), f"{location}: expected array, got {type(value).__name__}"
        if "minItems" in schema:
            assert len(value) >= schema["minItems"], f"{location}: fewer than minItems"
        if "maxItems" in schema:
            assert len(value) <= schema["maxItems"], f"{location}: more than maxItems"
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for idx, item in enumerate(value):
                assert_matches_schema(doc, item_schema, item, f"{location}[{idx}]")
        return

    if expected_type == "object":
        assert isinstance(value, dict), f"{location}: expected object, got {type(value).__name__}"
        props = schema.get("properties", {})
        required = schema.get("required", [])
        for key in required:
            assert key in value, f"{location}: missing required key {key!r}"
        extra = set(value.keys()) - set(props.keys())
        assert not extra, f"{location}: unexpected keys {sorted(extra)}"
        for key, prop_schema in props.items():
            if key in value:
                assert_matches_schema(doc, prop_schema, value[key], f"{location}.{key}")
        return

    raise AssertionError(f"{location}: unsupported schema {schema!r}")
