"""The examples of the frontend guide (documentation/system-architecture/frontend-analytics-integration.md) are
validated against the generated schemas and compared with the answers of the application to the same synthetic history,
so neither can drift from the guide unnoticed."""

from __future__ import annotations

import json
import re
from typing import Any

import jsonschema
import pytest

import _wire as W
from _analytics import Consent, analytics_client, guide_history, summary, trends
from _devices import enrol
from _sessions import recording
from auralis_backend.analytics import service as analytics_module
from auralis_backend.auth.policy import OPERATION_POLICIES

GUIDE = W.REPO / "documentation" / "system-architecture" / "frontend-analytics-integration.md"
SCHEMAS = W.REPO / "software" / "backend" / "contracts" / "schemas"
TEXT = GUIDE.read_text(encoding="utf-8")
EXAMPLES = {
    name: (schema, json.loads(body))
    for name, schema, body in re.findall(
        r"<!-- analytics-example: (\w+) ([\w<>]+) -->\s*```json\n(.*?)\n```", TEXT, re.DOTALL
    )
}
HOURS = ("2026-12-01T09:30:00Z", "2026-12-01T12:00:00Z")
DAYS = ("2026-12-01T00:00:00Z", "2026-12-05T00:00:00Z")


def validate(name: str, document: Any) -> None:
    schema = json.loads((SCHEMAS / f"{name}.schema.json").read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator(schema).validate(document)


def test_every_answer_has_an_example():
    assert set(EXAMPLES) == {
        "get_session_analytics",
        "get_trends_hour",
        "get_trends_day",
        "get_trends_simulated",
        "consent_required",
        "too_many_buckets",
        "too_many_episodes",
    }
    assert TEXT.count("<!-- analytics-example:") == len(EXAMPLES)


@pytest.mark.parametrize("name", sorted(EXAMPLES))
def test_the_example_conforms_to_its_schema(name):
    kind, document = EXAMPLES[name]
    many = re.fullmatch(r"list<(\w+)>", kind)
    for item in document if many else [document]:
        validate(many[1] if many else kind, item)


def anonymous(body: Any) -> Any:
    """Without the identifiers that are random in every run."""
    text = re.sub(r'"(session_id|correlation_id)": "[^"]+"', r'"\1": "-"', json.dumps(body))
    return json.loads(text)


def test_the_examples_are_the_answers_of_the_application(tmp_path, monkeypatch):
    consent = Consent()
    with recording(tmp_path) as store:
        ids = guide_history(store)
    with analytics_client(tmp_path, consent) as c:
        s = enrol(c)
        answers = {
            "get_session_analytics": summary(c, s, ids["session"]),
            "get_trends_hour": trends(c, s, ids["device"], *HOURS, bucket="hour"),
            "get_trends_day": trends(c, s, ids["device"], *DAYS),
            "get_trends_simulated": trends(c, s, ids["simulated"], DAYS[0], "2026-12-02T00:00:00Z", origin="simulated"),
            "too_many_buckets": trends(c, s, ids["device"], "2026-01-01T00:00:00Z", "2027-01-03T00:00:00Z"),
        }
        with monkeypatch.context() as m:  # the same refusal, reached with three episodes instead of 20,001
            m.setattr(analytics_module, "MAX_EPISODES", 2)
            answers["too_many_episodes"] = summary(c, s, ids["session"])
        consent.value = "withdrawn"
        answers["consent_required"] = summary(c, s, ids["session"])
    for name, r in answers.items():
        assert anonymous(r.json()) == anonymous(EXAMPLES[name][1]), name


def test_the_operation_table_matches_the_served_operations():
    rows = re.findall(r"^\| `(\w+)` \| `(GET) (/api/v1\S+)` \| `(\w+)` \|", TEXT, re.MULTILINE)
    assert {r[0] for r in rows} == {"get_session_analytics", "get_trends"}
    for operation, method, path, scope in rows:
        policy = OPERATION_POLICIES[operation]
        assert (policy.status, policy.method, "/api/v1" + policy.path, policy.scope.value) == (
            "implemented",
            method,
            path,
            scope,
        )
