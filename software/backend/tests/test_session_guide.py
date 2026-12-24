"""The examples of the frontend guide (documentation/system-architecture/frontend-session-integration.md) are
validated against the generated schemas, so the guide cannot drift from the contract unnoticed."""

from __future__ import annotations

import json
import re
from typing import Any

import jsonschema
import pytest

import _wire as W
from auralis_backend.auth.policy import OPERATION_POLICIES

GUIDE = W.REPO / "documentation" / "system-architecture" / "frontend-session-integration.md"
CONTRACTS = W.REPO / "software" / "backend" / "contracts"
TEXT = GUIDE.read_text(encoding="utf-8")
EXAMPLES = {
    name: (schema, json.loads(body))
    for name, schema, body in re.findall(
        r"<!-- session-example: (\w+) ([\w<>]+) -->\s*```json\n(.*?)\n```", TEXT, re.DOTALL
    )
}
OPERATIONS = {
    "list_sessions",
    "get_session",
    "list_session_inferences",
    "list_session_status",
    "list_session_events",
    "list_session_gaps",
    "list_session_annotations",
    "create_session_annotation",
}


def schema(name: str) -> dict[str, Any]:
    document: dict[str, Any] = json.loads((CONTRACTS / "schemas" / f"{name}.schema.json").read_text(encoding="utf-8"))
    return document


def test_every_operation_has_an_example():
    assert set(EXAMPLES) >= OPERATIONS
    assert TEXT.count("<!-- session-example:") == len(EXAMPLES)


@pytest.mark.parametrize("name", sorted(EXAMPLES))
def test_the_example_conforms_to_its_schema(name):
    kind, document = EXAMPLES[name]
    page = re.fullmatch(r"Page<(\w+)>", kind)
    if page is None:
        jsonschema.Draft202012Validator(schema(kind)).validate(document)
        return
    assert set(document) == {"items", "page"}
    openapi = json.loads((CONTRACTS / "openapi" / "implemented-v1.json").read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator(openapi["components"]["schemas"]["PageInfo"]).validate(document["page"])
    for item in document["items"]:
        jsonschema.Draft202012Validator(schema(page[1])).validate(item)


def test_the_examples_show_what_the_guide_says_about_missing_values():
    windows = [EXAMPLES["withheld"][1], *EXAMPLES["list_session_inferences"][1]["items"]]
    for w in windows:
        valid = w["window"]["inference"]["state"] == "valid"
        assert (w["window"]["score"]["logit"] is not None) is valid
    assert {o for _, d in EXAMPLES.values() for o in re.findall(r'"origin": "(\w+)"', json.dumps(d))} == {"simulated"}
    gaps = {g["kind"]: g for g in EXAMPLES["list_session_gaps"][1]["items"]}
    assert gaps["disconnected_interval"]["records_missing"] is None
    listed = EXAMPLES["list_session_annotations"][1]["items"]
    assert listed == [EXAMPLES["create_session_annotation"][1]]


def test_the_operation_table_matches_the_served_operations():
    rows = re.findall(r"^\| `(\w+)` \| `(GET|POST) (/api/v1\S+)` \| `(\w+)` \|", TEXT, re.MULTILINE)
    assert {r[0] for r in rows} == OPERATIONS
    for operation, method, path, scope in rows:
        policy = OPERATION_POLICIES[operation]
        assert (policy.status, policy.method, "/api/v1" + policy.path, policy.scope.value) == (
            "implemented",
            method,
            path,
            scope,
        )
