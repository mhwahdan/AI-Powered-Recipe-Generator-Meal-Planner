import json
from collections.abc import Callable, Collection
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.main import create_app as create_api_app
from app.bff.main import create_app as create_bff_app

REPO_ROOT = Path(__file__).resolve().parents[2]
API_CONTRACT_PATH = REPO_ROOT / "docs" / "api" / "openapi.yaml"
BFF_CONTRACT_PATH = REPO_ROOT / "docs" / "api" / "bff.openapi.yaml"

HTTP_METHODS = frozenset({"get", "put", "post", "delete", "options", "head", "patch", "trace"})
DEFAULT_EXCLUDED_DOC_PATHS = frozenset(
    {
        "/docs",
        "/redoc",
        "/openapi.json",
        "/api/docs",
        "/api/openapi.json",
        "/bff/docs",
        "/bff/openapi.json",
    }
)

NOT_BUILT_YET: list[str] = [
    # Core API (docs/api/openapi.yaml)
    "getHealth",
    "getConfig",
    "getCurrentUser",
    # BFF (docs/api/bff.openapi.yaml)
    "getBffHealth",
    "getBootstrap",
    "bffRegister",
    "bffLogin",
    "bffLoginDemo",
    "bffLogout",
]


def _load_contract(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as handle:
        data = yaml.safe_load(handle)
    assert isinstance(data, dict), f"Contract {path} must be a YAML mapping"
    return data


def _ready_operation_ids(contract: dict[str, Any]) -> set[str]:
    ids: set[str] = set()
    paths = contract.get("paths", {})
    if not isinstance(paths, dict):
        return ids
    for path_item in paths.values():
        if not isinstance(path_item, dict):
            continue
        for method, operation in path_item.items():
            if method.lower() not in HTTP_METHODS or not isinstance(operation, dict):
                continue
            if operation.get("x-spec-status") == "ready":
                op_id = operation.get("operationId")
                if isinstance(op_id, str):
                    ids.add(op_id)
    return ids


def _resolve_json_pointer(root: dict[str, Any], pointer: str) -> Any:
    if not pointer.startswith("#/"):
        raise ValueError(f"Only local JSON pointer refs are supported, got: {pointer}")
    target: Any = root
    for raw_part in pointer[2:].split("/"):
        part = raw_part.replace("~1", "/").replace("~0", "~")
        if isinstance(target, dict) and part in target:
            target = target[part]
        elif isinstance(target, list):
            index = int(part)
            target = target[index]
        else:
            raise KeyError(f"Unresolvable JSON pointer: {pointer}")
    return target


def _resolve_refs(
    node: Any,
    root_doc: dict[str, Any],
    seen_refs: frozenset[str] = frozenset(),
) -> Any:
    if isinstance(node, list):
        return [_resolve_refs(item, root_doc, seen_refs) for item in node]
    if not isinstance(node, dict):
        return node
    if "$ref" in node and isinstance(node["$ref"], str):
        ref = node["$ref"]
        if ref in seen_refs:
            return {"$circular_ref": ref}
        resolved_target = _resolve_refs(
            _resolve_json_pointer(root_doc, ref),
            root_doc,
            seen_refs | {ref},
        )
        siblings = {
            key: _resolve_refs(value, root_doc, seen_refs)
            for key, value in node.items()
            if key != "$ref"
        }
        if isinstance(resolved_target, dict):
            return {**resolved_target, **siblings}
        return resolved_target
    return {key: _resolve_refs(value, root_doc, seen_refs) for key, value in node.items()}


def _sort_enum_values(values: list[Any]) -> list[Any]:
    unique: dict[tuple[str, str], Any] = {}
    for value in values:
        key = (type(value).__name__, json.dumps(value, sort_keys=True))
        unique[key] = value
    return [unique[key] for key in sorted(unique)]


def _canonical_key(value: Any) -> str:
    return json.dumps(value, sort_keys=True)


def _merge_all_of(schema: dict[str, Any]) -> dict[str, Any]:
    raw_all_of = schema.get("allOf")
    if not isinstance(raw_all_of, list):
        return schema
    merged: dict[str, Any] = {k: v for k, v in schema.items() if k != "allOf"}
    merged_props: dict[str, Any] = {}
    if isinstance(merged.get("properties"), dict):
        merged_props.update(merged["properties"])
    merged_required: set[str] = set()
    if isinstance(merged.get("required"), list):
        merged_required.update(str(item) for item in merged["required"])

    for part in raw_all_of:
        if not isinstance(part, dict):
            continue
        flattened = _merge_all_of(part)
        for key, value in flattened.items():
            if key == "properties" and isinstance(value, dict):
                merged_props.update(value)
            elif key == "required" and isinstance(value, list):
                merged_required.update(str(item) for item in value)
            else:
                merged[key] = value

    if merged_props:
        merged["properties"] = merged_props
    if merged_required:
        merged["required"] = sorted(merged_required)
    return merged


def _normalize_branches(schema: dict[str, Any]) -> list[dict[str, Any]]:
    schema = _merge_all_of(schema)

    if "anyOf" in schema and isinstance(schema["anyOf"], list):
        branches: list[dict[str, Any]] = []
        for option in schema["anyOf"]:
            if isinstance(option, dict):
                branches.extend(_normalize_branches(option))
        return branches

    if "oneOf" in schema and isinstance(schema["oneOf"], list):
        branches = []
        for option in schema["oneOf"]:
            if isinstance(option, dict):
                branches.extend(_normalize_branches(option))
        return branches

    nullable = bool(schema.get("nullable", False))
    raw_type = schema.get("type")

    if isinstance(raw_type, list):
        branches = []
        for item_type in raw_type:
            if not isinstance(item_type, str):
                continue
            branch_input = {k: v for k, v in schema.items() if k not in {"type", "nullable"}}
            branch_input["type"] = item_type
            if item_type == "null":
                branch_input.pop("enum", None)
                branch_input.pop("const", None)
            elif "enum" in branch_input and isinstance(branch_input["enum"], list):
                branch_input["enum"] = [v for v in branch_input["enum"] if v is not None]
            branches.extend(_normalize_branches(branch_input))
        return branches

    branch: dict[str, Any] = {}
    if isinstance(raw_type, str):
        branch["type"] = raw_type
    elif "properties" in schema:
        branch["type"] = "object"
    elif "items" in schema:
        branch["type"] = "array"

    if branch.get("type") == "object":
        raw_props = schema.get("properties", {})
        norm_props: dict[str, Any] = {}
        if isinstance(raw_props, dict):
            for prop_name, prop_schema in sorted(raw_props.items()):
                if isinstance(prop_schema, dict):
                    norm_props[str(prop_name)] = _normalize_schema(prop_schema)
        branch["properties"] = norm_props
        raw_required = schema.get("required", [])
        branch["required"] = (
            sorted({str(name) for name in raw_required}) if isinstance(raw_required, list) else []
        )
        additional = schema.get("additionalProperties")
        if isinstance(additional, dict):
            branch["additionalProperties"] = _normalize_schema(additional)

    if branch.get("type") == "array" and isinstance(schema.get("items"), dict):
        branch["items"] = _normalize_schema(schema["items"])

    if "const" in schema:
        branch["enum"] = _sort_enum_values([schema["const"]])
    elif "enum" in schema and isinstance(schema["enum"], list):
        branch["enum"] = _sort_enum_values(schema["enum"])

    if nullable and branch.get("type") != "null":
        return [branch, {"type": "null"}]
    return [branch]


def _normalize_schema(schema: dict[str, Any]) -> dict[str, Any]:
    if "$circular_ref" in schema:
        return {"$circular_ref": schema["$circular_ref"]}
    raw_branches = _normalize_branches(schema)
    unique: dict[str, dict[str, Any]] = {}
    for branch in raw_branches:
        unique[_canonical_key(branch)] = branch
    sorted_branches = [unique[key] for key in sorted(unique)]
    if len(sorted_branches) == 1:
        return sorted_branches[0]
    return {"anyOf": sorted_branches}


def _compare_schemas(
    expected: dict[str, Any],
    actual: dict[str, Any],
    location: str,
    differences: list[str],
) -> None:
    if expected == actual:
        return

    if "anyOf" in expected or "anyOf" in actual:
        differences.append(
            f"{location}: schema mismatch: expected {json.dumps(expected, sort_keys=True)}, "
            f"got {json.dumps(actual, sort_keys=True)}"
        )
        return

    exp_type = expected.get("type")
    act_type = actual.get("type")
    if exp_type != act_type:
        differences.append(f"{location}: type mismatch: expected {exp_type!r}, got {act_type!r}")
        return

    if "enum" in expected or "enum" in actual:
        if expected.get("enum") != actual.get("enum"):
            differences.append(
                f"{location}: enum mismatch: expected {expected.get('enum')!r}, "
                f"got {actual.get('enum')!r}"
            )
        return

    if exp_type == "object":
        exp_props: dict[str, Any] = expected.get("properties", {})
        act_props: dict[str, Any] = actual.get("properties", {})
        missing_props = sorted(set(exp_props) - set(act_props))
        extra_props = sorted(set(act_props) - set(exp_props))
        if missing_props:
            differences.append(f"{location}: missing properties: {missing_props}")
        if extra_props:
            differences.append(f"{location}: unexpected properties: {extra_props}")
        for prop_name in sorted(set(exp_props) & set(act_props)):
            _compare_schemas(
                exp_props[prop_name],
                act_props[prop_name],
                f"{location}.{prop_name}",
                differences,
            )

        exp_req = expected.get("required", [])
        act_req = actual.get("required", [])
        if exp_req != act_req:
            differences.append(
                f"{location}: required mismatch: expected {exp_req!r}, got {act_req!r}"
            )

        exp_add = expected.get("additionalProperties")
        act_add = actual.get("additionalProperties")
        if exp_add != act_add:
            if isinstance(exp_add, dict) and isinstance(act_add, dict):
                _compare_schemas(exp_add, act_add, f"{location}.additionalProperties", differences)
            else:
                differences.append(
                    f"{location}: additionalProperties mismatch: expected {exp_add!r}, "
                    f"got {act_add!r}"
                )
        return

    if exp_type == "array":
        exp_items = expected.get("items")
        act_items = actual.get("items")
        if isinstance(exp_items, dict) and isinstance(act_items, dict):
            _compare_schemas(exp_items, act_items, f"{location}[]", differences)
        elif exp_items != act_items:
            differences.append(
                f"{location}: array items mismatch: expected {exp_items!r}, got {act_items!r}"
            )
        return

    differences.append(
        f"{location}: schema mismatch: expected {json.dumps(expected, sort_keys=True)}, "
        f"got {json.dumps(actual, sort_keys=True)}"
    )


def _extract_operations(
    doc: dict[str, Any],
    *,
    excluded_paths: Collection[str] = (),
) -> dict[tuple[str, str], tuple[dict[str, Any], list[dict[str, Any]]]]:
    excluded = set(excluded_paths)
    operations: dict[tuple[str, str], tuple[dict[str, Any], list[dict[str, Any]]]] = {}
    paths = doc.get("paths", {})
    if not isinstance(paths, dict):
        return operations
    for path, path_item in paths.items():
        if path in excluded or not isinstance(path_item, dict):
            continue
        raw_path_params = path_item.get("parameters", [])
        path_params = [p for p in raw_path_params if isinstance(p, dict)]
        for method, operation in path_item.items():
            method_lower = method.lower()
            if method_lower not in HTTP_METHODS or not isinstance(operation, dict):
                continue
            operations[(method_lower, path)] = (operation, path_params)
    return operations


def _needs_sign_in(doc: dict[str, Any], operation: dict[str, Any]) -> bool:
    security = operation["security"] if "security" in operation else doc.get("security")
    if not security or not isinstance(security, list):
        return False
    return all(isinstance(entry, dict) and len(entry) > 0 for entry in security)


def _collect_parameters(
    path_params: list[dict[str, Any]],
    operation: dict[str, Any],
    root_doc: dict[str, Any],
) -> set[tuple[str, str, bool]]:
    merged: dict[tuple[str, str], bool] = {}
    raw_op_params = operation.get("parameters", [])
    op_params = [p for p in raw_op_params if isinstance(p, dict)]
    for raw_param in [*path_params, *op_params]:
        param = _resolve_refs(raw_param, root_doc)
        if not isinstance(param, dict):
            continue
        name = str(param["name"])
        location = str(param["in"])
        required = bool(param.get("required", False))
        merged[(name, location)] = required
    return {(name, location, required) for (name, location), required in merged.items()}


def _compare_request_body(
    label: str,
    contract_op: dict[str, Any],
    actual_op: dict[str, Any],
    contract_doc: dict[str, Any],
    actual_doc: dict[str, Any],
    differences: list[str],
) -> None:
    raw_exp = contract_op.get("requestBody")
    raw_act = actual_op.get("requestBody")
    if raw_exp is None and raw_act is None:
        return
    if raw_exp is None or raw_act is None:
        differences.append(
            f"{label}: requestBody presence mismatch: "
            f"expected {'present' if raw_exp is not None else 'absent'}, "
            f"got {'present' if raw_act is not None else 'absent'}"
        )
        return

    exp_body = _resolve_refs(raw_exp, contract_doc)
    act_body = _resolve_refs(raw_act, actual_doc)
    exp_req = bool(exp_body.get("required", False))
    act_req = bool(act_body.get("required", False))
    if exp_req != act_req:
        differences.append(
            f"{label}: requestBody required mismatch: expected {exp_req}, got {act_req}"
        )

    exp_content: dict[str, Any] = exp_body.get("content") or {}
    act_content: dict[str, Any] = act_body.get("content") or {}
    if set(exp_content) != set(act_content):
        differences.append(
            f"{label}: requestBody media type mismatch: "
            f"expected {sorted(exp_content)}, got {sorted(act_content)}"
        )
        return

    for media_type in sorted(exp_content):
        exp_schema = exp_content[media_type].get("schema")
        act_schema = act_content[media_type].get("schema")
        if isinstance(exp_schema, dict) and isinstance(act_schema, dict):
            _compare_schemas(
                _normalize_schema(exp_schema),
                _normalize_schema(act_schema),
                f"{label} requestBody[{media_type}]",
                differences,
            )
        elif exp_schema != act_schema:
            differences.append(f"{label}: requestBody[{media_type}] schema presence mismatch")


def _compare_responses(
    label: str,
    contract_op: dict[str, Any],
    actual_op: dict[str, Any],
    contract_doc: dict[str, Any],
    actual_doc: dict[str, Any],
    differences: list[str],
) -> None:
    exp_responses = contract_op.get("responses") or {}
    act_responses = actual_op.get("responses") or {}
    exp_codes = {str(code) for code in exp_responses}
    act_codes = {str(code) for code in act_responses}
    missing_codes = sorted(exp_codes - act_codes)
    extra_codes = sorted(act_codes - exp_codes)
    if missing_codes:
        differences.append(f"{label}: missing response status codes: {missing_codes}")
    if extra_codes:
        differences.append(f"{label}: unexpected response status codes: {extra_codes}")

    exp_by_code = {str(code): value for code, value in exp_responses.items()}
    act_by_code = {str(code): value for code, value in act_responses.items()}
    for code in sorted(exp_codes & act_codes):
        exp_resp = _resolve_refs(exp_by_code[code], contract_doc)
        act_resp = _resolve_refs(act_by_code[code], actual_doc)
        exp_content: dict[str, Any] = exp_resp.get("content") or {}
        act_content: dict[str, Any] = act_resp.get("content") or {}
        if set(exp_content) != set(act_content):
            differences.append(
                f"{label}: response {code} media type mismatch: "
                f"expected {sorted(exp_content)}, got {sorted(act_content)}"
            )
            continue
        for media_type in sorted(exp_content):
            exp_schema = exp_content[media_type].get("schema")
            act_schema = act_content[media_type].get("schema")
            if isinstance(exp_schema, dict) and isinstance(act_schema, dict):
                _compare_schemas(
                    _normalize_schema(exp_schema),
                    _normalize_schema(act_schema),
                    f"{label} response {code}[{media_type}]",
                    differences,
                )
            elif exp_schema != act_schema:
                differences.append(
                    f"{label}: response {code}[{media_type}] schema presence mismatch"
                )


def compare_openapi_documents(
    contract: dict[str, Any],
    actual: dict[str, Any],
    *,
    not_built_yet: Collection[str] = (),
    excluded_paths: Collection[str] = DEFAULT_EXCLUDED_DOC_PATHS,
) -> list[str]:
    """Compare an app's generated OpenAPI document against its contract."""
    differences: list[str] = []
    contract_ops = _extract_operations(contract)
    actual_ops = _extract_operations(actual, excluded_paths=excluded_paths)

    ready_ops: dict[tuple[str, str], tuple[dict[str, Any], list[dict[str, Any]]]] = {}
    ready_ids: set[str] = set()
    for key, value in contract_ops.items():
        operation = value[0]
        if operation.get("x-spec-status") == "ready":
            ready_ops[key] = value
            op_id = operation.get("operationId")
            if isinstance(op_id, str):
                ready_ids.add(op_id)

    not_built_set = set(not_built_yet)
    unknown_deferred = sorted(not_built_set - ready_ids)
    for op_id in unknown_deferred:
        differences.append(f"not_built_yet entry '{op_id}' is not a ready contract operation")

    for key, (contract_op, contract_path_params) in sorted(ready_ops.items()):
        method, path = key
        label = f"{method.upper()} {path}"
        op_id = contract_op.get("operationId")

        if isinstance(op_id, str) and op_id in not_built_set:
            if key in actual_ops:
                differences.append(
                    f"{label} ({op_id}): listed in not_built_yet but exists in actual app"
                )
            continue

        if key not in actual_ops:
            differences.append(f"{label} ({op_id}): missing from actual app")
            continue

        actual_op, actual_path_params = actual_ops[key]
        act_op_id = actual_op.get("operationId")
        if op_id != act_op_id:
            differences.append(
                f"{label}: operationId mismatch: expected {op_id!r}, got {act_op_id!r}"
            )

        exp_params = _collect_parameters(contract_path_params, contract_op, contract)
        act_params = _collect_parameters(actual_path_params, actual_op, actual)
        if exp_params != act_params:
            differences.append(
                f"{label}: parameter mismatch: expected {sorted(exp_params)}, "
                f"got {sorted(act_params)}"
            )

        exp_auth = _needs_sign_in(contract, contract_op)
        act_auth = _needs_sign_in(actual, actual_op)
        if exp_auth != act_auth:
            differences.append(
                f"{label}: security mismatch: expected needs_sign_in={exp_auth}, got {act_auth}"
            )

        _compare_request_body(label, contract_op, actual_op, contract, actual, differences)
        _compare_responses(label, contract_op, actual_op, contract, actual, differences)

    for key in sorted(set(actual_ops) - set(ready_ops)):
        method, path = key
        act_op_id = actual_ops[key][0].get("operationId")
        if key in contract_ops:
            status = contract_ops[key][0].get("x-spec-status")
            differences.append(
                f"{method.upper()} {path} ({act_op_id}): "
                f"operation has x-spec-status={status!r}, not 'ready'"
            )
        else:
            differences.append(
                f"{method.upper()} {path} ({act_op_id}): undeclared operation exists in actual app"
            )

    return differences


# ---------------------------------------------------------------------------
# Real app contract tests
# ---------------------------------------------------------------------------


def test_not_built_yet_lists_only_known_ready_operations() -> None:
    """Ensure NOT_BUILT_YET has no duplicates and only names ready contract operations."""
    assert len(NOT_BUILT_YET) == len(set(NOT_BUILT_YET)), "Duplicate entries in NOT_BUILT_YET"
    api_ready = _ready_operation_ids(_load_contract(API_CONTRACT_PATH))
    bff_ready = _ready_operation_ids(_load_contract(BFF_CONTRACT_PATH))
    all_ready = api_ready | bff_ready
    unknown = set(NOT_BUILT_YET) - all_ready
    assert not unknown, f"NOT_BUILT_YET contains non-ready or unknown operations: {sorted(unknown)}"


@pytest.mark.parametrize(
    ("name", "openapi_path", "contract_path", "factory"),
    [
        ("api", "/api/openapi.json", API_CONTRACT_PATH, create_api_app),
        ("bff", "/bff/openapi.json", BFF_CONTRACT_PATH, create_bff_app),
    ],
)
def test_app_openapi_matches_contract(
    name: str,
    openapi_path: str,
    contract_path: Path,
    factory: Callable[[], FastAPI],
) -> None:
    """AC-SET-05: compare each running app's OpenAPI document against its contract."""
    contract = _load_contract(contract_path)
    ready_ids = _ready_operation_ids(contract)
    contract_not_built_yet = [op_id for op_id in NOT_BUILT_YET if op_id in ready_ids]

    client = TestClient(factory())
    response = client.get(openapi_path)
    assert response.status_code == 200, name
    actual = response.json()
    assert isinstance(actual, dict), name

    differences = compare_openapi_documents(
        contract,
        actual,
        not_built_yet=contract_not_built_yet,
    )
    assert differences == [], f"{name} contract differences:\n" + "\n".join(differences)


# ---------------------------------------------------------------------------
# Made-up document helpers for testing the comparator itself
# ---------------------------------------------------------------------------


def _sample_contract() -> dict[str, Any]:
    return {
        "openapi": "3.1.0",
        "info": {"title": "Sample Contract", "version": "0.1.0"},
        "security": [{"bearerAuth": []}],
        "paths": {
            "/items/{item_id}": {
                "parameters": [
                    {"$ref": "#/components/parameters/ItemId"},
                ],
                "post": {
                    "operationId": "updateItem",
                    "x-spec-status": "ready",
                    "summary": "Update an item",
                    "parameters": [
                        {
                            "name": "dry_run",
                            "in": "query",
                            "required": False,
                            "description": "Ignored wording",
                            "schema": {"type": "boolean", "default": False},
                        },
                    ],
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {"$ref": "#/components/schemas/ItemInput"},
                                "example": {"name": "Bread", "status": "ok"},
                            }
                        },
                    },
                    "responses": {
                        "200": {
                            "description": "Updated",
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/Item"},
                                }
                            },
                        },
                        "401": {
                            "description": "Not authenticated",
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/Error"},
                                }
                            },
                        },
                        "503": {
                            "description": "Service unavailable",
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/Error"},
                                }
                            },
                        },
                    },
                },
            },
            "/health": {
                "get": {
                    "operationId": "getHealth",
                    "x-spec-status": "ready",
                    "security": [],
                    "responses": {
                        "200": {
                            "description": "Healthy",
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "type": "object",
                                        "required": ["status"],
                                        "properties": {
                                            "status": {"type": "string", "enum": ["ok"]},
                                        },
                                    }
                                }
                            },
                        }
                    },
                }
            },
            "/deferred": {
                "get": {
                    "operationId": "getDeferred",
                    "x-spec-status": "ready",
                    "security": [],
                    "responses": {"204": {"description": "No content"}},
                }
            },
            "/future": {
                "get": {
                    "operationId": "getFuture",
                    "x-spec-status": "draft",
                    "responses": {"200": {"description": "Draft only"}},
                }
            },
        },
        "components": {
            "securitySchemes": {
                "bearerAuth": {"type": "http", "scheme": "bearer"},
            },
            "parameters": {
                "ItemId": {
                    "name": "item_id",
                    "in": "path",
                    "required": True,
                    "schema": {"type": "string", "format": "uuid"},
                }
            },
            "schemas": {
                "Tag": {
                    "type": "string",
                    "enum": ["b", "a"],
                },
                "Meta": {
                    "type": "object",
                    "required": ["note", "owner"],
                    "properties": {
                        "owner": {"type": "string"},
                        "note": {"type": ["string", "null"], "maxLength": 100},
                    },
                },
                "ItemInput": {
                    "type": "object",
                    "title": "Contract Input",
                    "required": ["status", "name"],
                    "properties": {
                        "name": {"type": "string", "minLength": 1},
                        "status": {"type": "string", "enum": ["draft", "ok"]},
                        "tags": {
                            "type": "array",
                            "items": {"$ref": "#/components/schemas/Tag"},
                        },
                        "note": {"type": ["string", "null"]},
                        "meta": {"$ref": "#/components/schemas/Meta"},
                    },
                },
                "Item": {
                    "type": "object",
                    "required": ["id", "name", "meta"],
                    "properties": {
                        "id": {"type": "string", "format": "uuid"},
                        "name": {"type": "string"},
                        "meta": {"$ref": "#/components/schemas/Meta"},
                    },
                },
                "Error": {
                    "type": "object",
                    "required": ["code", "message"],
                    "properties": {
                        "code": {"type": "string"},
                        "message": {"type": "string"},
                    },
                },
            },
        },
    }


def _sample_actual() -> dict[str, Any]:
    return {
        "openapi": "3.1.0",
        "info": {"title": "Actual App", "version": "0.1.0"},
        "paths": {
            "/api/docs": {
                "get": {
                    "operationId": "swagger_ui",
                    "responses": {"200": {"description": "Docs"}},
                }
            },
            "/api/openapi.json": {
                "get": {
                    "operationId": "openapi_schema",
                    "responses": {"200": {"description": "Schema"}},
                }
            },
            "/health": {
                "get": {
                    "operationId": "getHealth",
                    "responses": {
                        "200": {
                            "description": "OK response",
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "title": "HealthResponse",
                                        "type": "object",
                                        "properties": {
                                            "status": {
                                                "title": "Status",
                                                "type": "string",
                                                "const": "ok",
                                            },
                                        },
                                        "required": ["status"],
                                    }
                                }
                            },
                        }
                    },
                }
            },
            "/items/{item_id}": {
                "post": {
                    "operationId": "updateItem",
                    "security": [{"HTTPBearer": []}],
                    "parameters": [
                        {
                            "name": "dry_run",
                            "in": "query",
                            "schema": {"type": "boolean", "title": "Dry Run"},
                        },
                        {
                            "name": "item_id",
                            "in": "path",
                            "required": True,
                            "schema": {"type": "string", "title": "Item Id"},
                        },
                    ],
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {
                                    "title": "FastAPI Input",
                                    "type": "object",
                                    "required": ["name", "status"],
                                    "properties": {
                                        "meta": {
                                            "type": "object",
                                            "required": ["owner", "note"],
                                            "properties": {
                                                "note": {
                                                    "anyOf": [
                                                        {"type": "null"},
                                                        {"type": "string"},
                                                    ]
                                                },
                                                "owner": {"type": "string", "title": "Owner"},
                                            },
                                        },
                                        "note": {
                                            "anyOf": [
                                                {"type": "null"},
                                                {"type": "string"},
                                            ],
                                            "title": "Note",
                                        },
                                        "tags": {
                                            "type": "array",
                                            "items": {
                                                "type": "string",
                                                "enum": ["a", "b"],
                                                "title": "TagEnum",
                                            },
                                        },
                                        "status": {
                                            "type": "string",
                                            "enum": ["ok", "draft"],
                                            "description": "Different description",
                                        },
                                        "name": {"type": "string", "title": "Name"},
                                    },
                                }
                            }
                        },
                    },
                    "responses": {
                        "503": {
                            "description": "Unavailable",
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/ErrBody"},
                                }
                            },
                        },
                        "401": {
                            "description": "Unauthorized",
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/ErrBody"},
                                }
                            },
                        },
                        "200": {
                            "description": "Success",
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "type": "object",
                                        "properties": {
                                            "meta": {
                                                "type": "object",
                                                "properties": {
                                                    "owner": {"type": "string"},
                                                    "note": {
                                                        "anyOf": [
                                                            {"type": "string"},
                                                            {"type": "null"},
                                                        ]
                                                    },
                                                },
                                                "required": ["note", "owner"],
                                            },
                                            "name": {"type": "string"},
                                            "id": {"type": "string"},
                                        },
                                        "required": ["meta", "id", "name"],
                                    }
                                }
                            },
                        },
                    },
                }
            },
        },
        "components": {
            "securitySchemes": {
                "HTTPBearer": {"type": "http", "scheme": "bearer"},
            },
            "schemas": {
                "ErrBody": {
                    "type": "object",
                    "required": ["message", "code"],
                    "properties": {
                        "message": {"type": "string"},
                        "code": {"type": "string"},
                    },
                }
            },
        },
    }


def _assert_mismatch(differences: list[str], *expected_terms: str) -> None:
    assert differences, f"Expected differences mentioning {expected_terms}, got none"
    joined = "\n".join(differences).lower()
    for term in expected_terms:
        assert term.lower() in joined, f"Expected '{term}' in differences:\n{joined}"


# ---------------------------------------------------------------------------
# Unit tests for compare_openapi_documents
# ---------------------------------------------------------------------------


def test_compare_matching_documents_ignores_wording_order_and_equivalent_nullables() -> None:
    """Matching pair exercises refs, path params, security, const/enum, nullables, and drafts."""
    contract = _sample_contract()
    actual = _sample_actual()

    differences = compare_openapi_documents(contract, actual, not_built_yet=["getDeferred"])

    assert differences == []


def test_compare_fails_when_ready_operation_is_missing() -> None:
    contract = _sample_contract()
    actual = _sample_actual()
    del actual["paths"]["/health"]

    differences = compare_openapi_documents(contract, actual, not_built_yet=["getDeferred"])

    _assert_mismatch(differences, "missing", "/health")


def test_compare_fails_when_not_built_yet_operation_exists() -> None:
    contract = _sample_contract()
    actual = _sample_actual()
    actual["paths"]["/deferred"] = {
        "get": {
            "operationId": "getDeferred",
            "responses": {"204": {"description": "No content"}},
        }
    }

    differences = compare_openapi_documents(contract, actual, not_built_yet=["getDeferred"])

    _assert_mismatch(differences, "not_built_yet", "getDeferred")


@pytest.mark.parametrize("bad_entry", ["doesNotExist", "getFuture"])
def test_compare_fails_when_not_built_yet_has_unknown_or_draft_operation(bad_entry: str) -> None:
    contract = _sample_contract()
    actual = _sample_actual()

    differences = compare_openapi_documents(
        contract,
        actual,
        not_built_yet=["getDeferred", bad_entry],
    )

    _assert_mismatch(differences, bad_entry)


def test_compare_fails_when_draft_operation_is_implemented() -> None:
    contract = _sample_contract()
    actual = _sample_actual()
    actual["paths"]["/future"] = {
        "get": {
            "operationId": "getFuture",
            "responses": {"200": {"description": "Should not exist yet"}},
        }
    }

    differences = compare_openapi_documents(contract, actual, not_built_yet=["getDeferred"])

    _assert_mismatch(differences, "/future")


def test_compare_fails_when_undeclared_operation_exists() -> None:
    contract = _sample_contract()
    actual = _sample_actual()
    actual["paths"]["/secret"] = {
        "post": {
            "operationId": "secretOp",
            "responses": {"200": {"description": "Surprise"}},
        }
    }

    differences = compare_openapi_documents(contract, actual, not_built_yet=["getDeferred"])

    _assert_mismatch(differences, "/secret")


def test_compare_fails_on_operation_id_mismatch() -> None:
    contract = _sample_contract()
    actual = _sample_actual()
    actual["paths"]["/health"]["get"]["operationId"] = "healthCheck"

    differences = compare_openapi_documents(contract, actual, not_built_yet=["getDeferred"])

    _assert_mismatch(differences, "operationId", "getHealth", "healthCheck")


def test_compare_fails_on_missing_path_item_parameter() -> None:
    contract = _sample_contract()
    actual = _sample_actual()
    params = actual["paths"]["/items/{item_id}"]["post"]["parameters"]
    actual["paths"]["/items/{item_id}"]["post"]["parameters"] = [
        p for p in params if p["name"] != "item_id"
    ]

    differences = compare_openapi_documents(contract, actual, not_built_yet=["getDeferred"])

    _assert_mismatch(differences, "parameter", "item_id")


def test_compare_fails_on_extra_parameter() -> None:
    contract = _sample_contract()
    actual = _sample_actual()
    actual["paths"]["/items/{item_id}"]["post"]["parameters"].append(
        {"name": "extra", "in": "query", "required": False, "schema": {"type": "string"}}
    )

    differences = compare_openapi_documents(contract, actual, not_built_yet=["getDeferred"])

    _assert_mismatch(differences, "parameter", "extra")


def test_compare_fails_on_parameter_location_mismatch() -> None:
    contract = _sample_contract()
    actual = _sample_actual()
    for param in actual["paths"]["/items/{item_id}"]["post"]["parameters"]:
        if param["name"] == "dry_run":
            param["in"] = "header"

    differences = compare_openapi_documents(contract, actual, not_built_yet=["getDeferred"])

    _assert_mismatch(differences, "parameter", "dry_run")


def test_compare_fails_on_parameter_required_mismatch() -> None:
    contract = _sample_contract()
    actual = _sample_actual()
    for param in actual["paths"]["/items/{item_id}"]["post"]["parameters"]:
        if param["name"] == "dry_run":
            param["required"] = True

    differences = compare_openapi_documents(contract, actual, not_built_yet=["getDeferred"])

    _assert_mismatch(differences, "parameter", "dry_run")


def test_compare_fails_when_protected_operation_is_public() -> None:
    contract = _sample_contract()
    actual = _sample_actual()
    del actual["paths"]["/items/{item_id}"]["post"]["security"]

    differences = compare_openapi_documents(contract, actual, not_built_yet=["getDeferred"])

    _assert_mismatch(differences, "security", "/items/{item_id}")


def test_compare_fails_when_public_operation_requires_sign_in() -> None:
    contract = _sample_contract()
    actual = _sample_actual()
    actual["paths"]["/health"]["get"]["security"] = [{"HTTPBearer": []}]

    differences = compare_openapi_documents(contract, actual, not_built_yet=["getDeferred"])

    _assert_mismatch(differences, "security", "/health")


def test_compare_fails_on_missing_or_extra_status_code() -> None:
    contract = _sample_contract()
    actual = _sample_actual()
    responses = actual["paths"]["/items/{item_id}"]["post"]["responses"]
    del responses["503"]
    responses["201"] = deepcopy(responses["200"])

    differences = compare_openapi_documents(contract, actual, not_built_yet=["getDeferred"])

    _assert_mismatch(differences, "status", "503", "201")


def test_compare_fails_on_missing_request_body() -> None:
    contract = _sample_contract()
    actual = _sample_actual()
    del actual["paths"]["/items/{item_id}"]["post"]["requestBody"]

    differences = compare_openapi_documents(contract, actual, not_built_yet=["getDeferred"])

    _assert_mismatch(differences, "requestBody")


def test_compare_fails_on_request_body_required_mismatch() -> None:
    contract = _sample_contract()
    actual = _sample_actual()
    actual["paths"]["/items/{item_id}"]["post"]["requestBody"]["required"] = False

    differences = compare_openapi_documents(contract, actual, not_built_yet=["getDeferred"])

    _assert_mismatch(differences, "requestBody", "required")


def test_compare_fails_on_request_body_media_type_mismatch() -> None:
    contract = _sample_contract()
    actual = _sample_actual()
    req_body = actual["paths"]["/items/{item_id}"]["post"]["requestBody"]
    req_body["content"] = {"multipart/form-data": req_body["content"]["application/json"]}

    differences = compare_openapi_documents(contract, actual, not_built_yet=["getDeferred"])

    _assert_mismatch(differences, "requestBody", "media type")


def test_compare_fails_on_response_content_presence_mismatch() -> None:
    contract = _sample_contract()
    actual = _sample_actual()
    del actual["paths"]["/health"]["get"]["responses"]["200"]["content"]

    differences = compare_openapi_documents(contract, actual, not_built_yet=["getDeferred"])

    _assert_mismatch(differences, "response", "200")


def test_compare_fails_on_response_media_type_mismatch() -> None:
    contract = _sample_contract()
    actual = _sample_actual()
    resp = actual["paths"]["/health"]["get"]["responses"]["200"]
    resp["content"] = {"text/plain": resp["content"]["application/json"]}

    differences = compare_openapi_documents(contract, actual, not_built_yet=["getDeferred"])

    _assert_mismatch(differences, "response", "200", "media type")


def test_compare_fails_on_missing_request_property_name() -> None:
    contract = _sample_contract()
    actual = _sample_actual()
    schema = actual["paths"]["/items/{item_id}"]["post"]["requestBody"]["content"][
        "application/json"
    ]["schema"]
    del schema["properties"]["note"]

    differences = compare_openapi_documents(contract, actual, not_built_yet=["getDeferred"])

    _assert_mismatch(differences, "requestBody", "note")


def test_compare_fails_on_extra_nested_response_property_name() -> None:
    contract = _sample_contract()
    actual = _sample_actual()
    meta_props = actual["paths"]["/items/{item_id}"]["post"]["responses"]["200"]["content"][
        "application/json"
    ]["schema"]["properties"]["meta"]["properties"]
    meta_props["extra_field"] = {"type": "string"}

    differences = compare_openapi_documents(contract, actual, not_built_yet=["getDeferred"])

    _assert_mismatch(differences, "200", "extra_field")


def test_compare_fails_on_property_type_mismatch() -> None:
    contract = _sample_contract()
    actual = _sample_actual()
    schema = actual["paths"]["/items/{item_id}"]["post"]["requestBody"]["content"][
        "application/json"
    ]["schema"]
    schema["properties"]["name"] = {"type": "integer"}

    differences = compare_openapi_documents(contract, actual, not_built_yet=["getDeferred"])

    _assert_mismatch(differences, "requestBody", "name")


def test_compare_fails_on_nullable_mismatch() -> None:
    contract = _sample_contract()
    actual = _sample_actual()
    schema = actual["paths"]["/items/{item_id}"]["post"]["requestBody"]["content"][
        "application/json"
    ]["schema"]
    schema["properties"]["note"] = {"type": "string"}

    differences = compare_openapi_documents(contract, actual, not_built_yet=["getDeferred"])

    _assert_mismatch(differences, "requestBody", "note")


def test_compare_fails_on_array_item_type_mismatch() -> None:
    contract = _sample_contract()
    actual = _sample_actual()
    schema = actual["paths"]["/items/{item_id}"]["post"]["requestBody"]["content"][
        "application/json"
    ]["schema"]
    schema["properties"]["tags"] = {"type": "array", "items": {"type": "integer"}}

    differences = compare_openapi_documents(contract, actual, not_built_yet=["getDeferred"])

    _assert_mismatch(differences, "requestBody", "tags")


def test_compare_fails_on_enum_mismatch() -> None:
    contract = _sample_contract()
    actual = _sample_actual()
    schema = actual["paths"]["/items/{item_id}"]["post"]["requestBody"]["content"][
        "application/json"
    ]["schema"]
    schema["properties"]["status"]["enum"] = ["ok", "archived"]

    differences = compare_openapi_documents(contract, actual, not_built_yet=["getDeferred"])

    _assert_mismatch(differences, "requestBody", "status")


def test_compare_fails_on_required_list_mismatch() -> None:
    contract = _sample_contract()
    actual = _sample_actual()
    schema = actual["paths"]["/items/{item_id}"]["post"]["requestBody"]["content"][
        "application/json"
    ]["schema"]
    schema["required"] = ["name"]

    differences = compare_openapi_documents(contract, actual, not_built_yet=["getDeferred"])

    _assert_mismatch(differences, "requestBody", "required")
