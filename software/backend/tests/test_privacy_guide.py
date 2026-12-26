"""The examples of the frontend guide (documentation/system-architecture/frontend-privacy-consent-integration.md) are
validated against the generated schemas and compared with the answers of the application to the same synthetic history,
so neither can drift from the guide unnoticed. So are the notice versions and the tables a frontend is built from."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

import jsonschema
import pytest

import _wire as W
from _analytics import guide_history
from _analytics import summary as session_analytics
from _auth import auth_settings
from _devices import PROTECTOR, enrol, headers
from _privacy import CONSENTS, PRIVACY, grant, privacy_client, set_retention, withdraw
from _sessions import annotate, recording
from auralis_backend import cli_storage
from auralis_backend.auth.policy import OPERATION_POLICIES
from auralis_backend.domain.application import ConsentPurpose
from auralis_backend.domain.notices import NOTICES
from auralis_backend.privacy import retention as job
from auralis_backend.privacy import service as privacy

GUIDE = W.REPO / "documentation" / "system-architecture" / "frontend-privacy-consent-integration.md"
CONTRACTS = W.REPO / "software" / "backend" / "contracts"
TEXT = GUIDE.read_text(encoding="utf-8")
EXAMPLES = {
    name: (schema, json.loads(body))
    for name, schema, body in re.findall(
        r"<!-- privacy-example: (\w+) ([\w<>]+) -->\s*```json\n(.*?)\n```", TEXT, re.DOTALL
    )
}
#: What differs in every run: identifiers, the time of a decision, and the size of a database file.
VARIABLE = re.compile(r'"(correlation_id|changed_at|storage_bytes)": (?:"[^"]+"|\d+)')


def storage(tmp_path: Path, capsys: Any, command: str, **args: Any) -> Any:
    """An operator's command, with the gateway stopped; returns the name of the backup it made or read."""
    args_ = argparse.Namespace(**args)
    assert cli_storage.run_storage_command(command, auth_settings(tmp_path), args_, protector=PROTECTOR) == 0
    return json.loads(capsys.readouterr()[0]).get("backup")


def answers(tmp_path: Path, capsys: Any) -> dict[str, Any]:
    """The walk of the guide: a new installation, the decisions, what they refuse, and a restored backup."""
    out: dict[str, Any] = {}
    with recording(tmp_path / "used") as store:
        ids = guide_history(store)
    with privacy_client(tmp_path / "new") as c:
        s = enrol(c)
        out["list_consents_new"] = c.get(CONSENTS, headers=headers(s))
        out["get_privacy_summary_empty"] = c.get(PRIVACY, headers=headers(s))
        out["grant_consent"] = grant(c, s, "local_storage")
        out["other_version"] = grant(c, s, "analytics", "analytics-0")
        reader = enrol(c, scopes=["read"])
        out["read_only"] = grant(c, reader, "analytics")
    with privacy_client(tmp_path / "used") as c:
        s = enrol(c, scopes=["read", "write", "admin"])
        withdraw(c, s, "local_storage")
        out["storage_consent_required"] = annotate(c, s, ids["session"])
        grant(c, s, "local_storage")
        grant(c, s, "analytics")
        out["replace_retention"] = set_retention(c, s, 3650)
        out["days_out_of_range"] = set_retention(c, s, 0)
        out["get_privacy_summary"] = c.get(PRIVACY, headers=headers(s))
        out["withdraw_consent"] = withdraw(c, s, "analytics")
        out["analytics_consent_required"] = session_analytics(c, s, ids["session"])
    storage(tmp_path / "used", capsys, "storage-restore", backup=storage(tmp_path / "used", capsys, "storage-backup"))
    with privacy_client(tmp_path / "used") as c:
        out["list_consents_restored"] = c.get(CONSENTS, headers=headers(enrol(c)))
    with privacy_client(None) as c:
        out["storage_disabled"] = c.get(CONSENTS, headers=headers(enrol(c)))
    return out


def stable(body: Any) -> Any:
    return json.loads(VARIABLE.sub(r'"\1": "-"', json.dumps(body)))


def test_the_examples_are_the_answers_of_the_application(tmp_path, capsys):
    given = answers(tmp_path, capsys)
    assert set(given) == set(EXAMPLES)
    assert TEXT.count("<!-- privacy-example:") == len(EXAMPLES)
    for name, r in given.items():
        assert stable(r.json()) == stable(EXAMPLES[name][1]), name


@pytest.mark.parametrize("name", sorted(EXAMPLES))
def test_the_example_conforms_to_its_schema(name):
    kind, document = EXAMPLES[name]
    many = re.fullmatch(r"list<(\w+)>", kind)
    schema = json.loads((CONTRACTS / "schemas" / f"{many[1] if many else kind}.schema.json").read_text("utf-8"))
    for item in document if many else [document]:
        jsonschema.Draft202012Validator(schema).validate(item)


def test_the_request_bodies_conform_to_their_schemas():
    bodies = re.findall(r"<!-- privacy-request: (\w+) -->\s*```json\n(.*?)\n```", TEXT, re.DOTALL)
    assert {name for name, _ in bodies} == {"ConsentChange", "RetentionSettings"}
    for name, body in bodies:
        schema = json.loads((CONTRACTS / "schemas" / f"{name}.schema.json").read_text("utf-8"))
        jsonschema.Draft202012Validator(schema).validate(json.loads(body))


def test_the_operation_table_matches_the_served_operations():
    rows = re.findall(
        r"^\| `(\w+)` \| `(GET|PUT|POST) (/api/v1\S+)` \| `(\w+)` \| `?([\w-]+)`? \| (\d+) `", TEXT, re.MULTILINE
    )
    served = json.loads((CONTRACTS / "openapi" / "implemented-v1.json").read_text("utf-8"))["paths"]
    assert {r[0] for r in rows} == {
        "get_privacy_summary",
        "replace_retention",
        "list_consents",
        "grant_consent",
        "withdraw_consent",
    }
    for operation, method, path, scope, body, code in rows:
        policy = OPERATION_POLICIES[operation]
        assert (policy.status, policy.method, "/api/v1" + policy.path) == ("implemented", method, path)
        assert policy.scope is not None
        assert policy.scope.value == scope
        documented = served[path][method.lower()]
        assert ("requestBody" in documented) == (body != "-")
        assert code in documented["responses"]


def test_the_guide_names_the_notices_in_force():
    rows = dict(re.findall(r"^\| `(\w+)` \| `([\w-]+)` \|", TEXT, re.MULTILINE))
    assert {p.value: NOTICES[p].version for p in ConsentPurpose}.items() <= rows.items()


def test_the_guide_states_the_times_the_application_keeps():
    assert f"within {privacy.RECORDING_END_S:.0f} seconds" in TEXT
    assert f"{job.FIRST_RUN_S:.0f} seconds after the start and then every {job.INTERVAL_S / 60:.0f} minutes" in TEXT
