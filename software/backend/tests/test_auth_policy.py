"""The operation-permission matrix and the principal's resource boundaries (auth/policy.py; ADR-B11 conditions 4-6,
20). The matrix must cover every operation of the contract with the contract's scope; presentation modes are not
roles; object-level guards exist for every device, session, export and deletion operation."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from auralis_backend.auth import policy as P
from auralis_backend.auth.credentials import DEFAULT_SCOPES, Scope
from auralis_backend.contracts import realtime as RT
from auralis_backend.contracts.planned_api import PREFIX, planned_openapi
from auralis_backend.domain.common import DataOrigin

IMPLEMENTED = {
    "request_enrolment_code",
    "enrol_client",
    "refresh_session",
    "end_session",
    "list_auth_clients",
    "revoke_auth_client",
    "get_local_identity",
    "create_realtime_ticket",
    # device management and live telemetry
    "list_feature_availability",
    "get_discovery",
    "start_scan",
    "register_device",
    "list_devices",
    "get_device",
    "update_device",
    "revoke_device",
    "request_connection",
    "disconnect_device",
    "list_usb_ports",
    "select_usb_port",
    "list_usb_raw_samples",
    "get_device_health",
    "get_device_capabilities",
    "get_device_compatibility",
    "get_live_snapshot",
    # session history and annotations
    "list_sessions",
    "get_session",
    "list_session_inferences",
    "list_session_status",
    "list_session_events",
    "list_session_gaps",
    "list_session_annotations",
    "create_session_annotation",
    # analytics
    "get_session_analytics",
    "get_trends",
    # consent and privacy
    "get_privacy_summary",
    "replace_retention",
    "list_consents",
    "grant_consent",
    "withdraw_consent",
}


def planned_operations() -> dict[str, tuple[str, str, str]]:
    doc = planned_openapi()
    out: dict[str, tuple[str, str, str]] = {}
    for path, methods in doc["paths"].items():
        for method, op in methods.items():
            out[op["operationId"]] = (method.upper(), path.removeprefix(PREFIX), op["x-required-scope"])
    return out


def principal(*scopes: Scope, access: P.ResourceAccess = P.LOCAL_OPERATOR_ACCESS) -> P.Principal:
    return P.Principal("cli_" + "0" * 24, frozenset(scopes), "http://127.0.0.1:5173", access, datetime.now(UTC))


def test_the_matrix_covers_the_planned_contract_exactly_with_its_scopes():
    planned = planned_operations()
    # 42 before the thirteen device operations, 29 before the eight session operations, 21 before the two of analytics,
    # 19 before the five of consent and privacy
    assert len(planned) == 14
    matrix_planned = {k: v for k, v in P.OPERATION_POLICIES.items() if v.status == "planned"}
    assert set(matrix_planned) == set(planned)
    for op_id, (method, path, scope) in planned.items():
        policy = P.OPERATION_POLICIES[op_id]
        assert (policy.method, policy.path, policy.scope) == (method, path, Scope(scope)), op_id


def test_every_operation_has_exactly_one_policy_and_the_served_ones_are_marked():
    # 44 operations of the contract, 6 authentication operations and 4 of the USB bench link (disconnect_device,
    # list_usb_ports, select_usb_port, list_usb_raw_samples; 50 before them)
    assert len(P.OPERATION_POLICIES) == 54
    assert {k for k, v in P.OPERATION_POLICIES.items() if v.status == "implemented"} == IMPLEMENTED
    keys = [(p.method, p.path) for p in P.OPERATION_POLICIES.values()]
    assert len(keys) == len(set(keys))


def test_only_the_bootstrap_and_cookie_operations_are_public():
    public = {k for k, v in P.OPERATION_POLICIES.items() if v.authentication is not P.Authentication.BEARER}
    assert public == {"request_enrolment_code", "enrol_client", "refresh_session", "end_session"}
    assert frozenset({"/auth/enrolment-codes", "/auth/enrolment", "/auth/session/refresh", "/auth/session/logout"}) == (
        P.PUBLIC_PATHS
    )
    for op_id in public:
        assert P.OPERATION_POLICIES[op_id].scope is None


def test_a_bearer_operation_needs_a_scope_and_a_bootstrap_one_has_none():
    with pytest.raises(ValueError, match="need a scope"):
        P.OperationPolicy("x", "GET", "/x", P.Authentication.BEARER, None, P.RateClass.READ)
    with pytest.raises(ValueError, match="need a scope"):
        P.OperationPolicy("x", "POST", "/x", P.Authentication.PUBLIC_BOOTSTRAP, Scope.READ, P.RateClass.WRITE)


def test_reads_and_writes_are_separated_and_the_dangerous_operations_need_more():
    for p in P.OPERATION_POLICIES.values():
        if p.scope is None:
            continue
        if p.method == "GET":
            assert p.scope in (Scope.READ, Scope.EXPORT, Scope.ADMIN), p.operation_id
            assert p.rate_class in (P.RateClass.READ, P.RateClass.TICKET), p.operation_id
        else:
            assert p.scope is not Scope.READ or p.operation_id == "create_realtime_ticket", p.operation_id
    assert {p.operation_id for p in P.OPERATION_POLICIES.values() if p.scope is Scope.EXPORT} == {
        "create_export",
        "get_export",
        "download_export",
    }
    admin = {p.operation_id for p in P.OPERATION_POLICIES.values() if p.scope is Scope.ADMIN}
    assert admin == {
        "list_auth_clients",
        "revoke_auth_client",
        "revoke_device",
        "replace_retention",
        "create_deletion_request",
        "get_deletion_request",
    }
    assert not admin & {p.operation_id for p in P.OPERATION_POLICIES.values() if p.scope in DEFAULT_SCOPES}
    for op_id in ("create_export", "download_export", "create_deletion_request", "replace_retention"):
        assert P.OPERATION_POLICIES[op_id].sensitive


def test_object_level_guards_cover_every_device_session_export_and_deletion_operation():
    for p in P.OPERATION_POLICIES.values():
        if "{device_id}" in p.path:
            assert P.ResourceGuard.DEVICE in p.guards, p.operation_id
        if "{session_id}" in p.path:
            assert {P.ResourceGuard.SESSION, P.ResourceGuard.DEVICE, P.ResourceGuard.ORIGIN} <= set(p.guards)
        if p.path.startswith("/exports"):
            assert P.ResourceGuard.EXPORT in p.guards, p.operation_id
        if p.path.startswith("/deletion-requests"):
            assert P.ResourceGuard.DELETION in p.guards, p.operation_id
        if p.path in ("/sessions", "/analytics/trends", "/sync/changes") or p.path.endswith("/live"):
            assert P.ResourceGuard.ORIGIN in p.guards, p.operation_id


def test_presentation_modes_are_not_roles():
    names = {s.value for s in Scope}
    assert names == {"read", "write", "export", "admin"}
    for mode in ("research", "simplified", "clinician", "demo", "developer", "guest"):
        assert mode not in names


def test_authorisation_refuses_a_missing_scope_and_never_a_bootstrap_operation():
    get = P.OPERATION_POLICIES["get_local_identity"]
    P.authorize(principal(Scope.READ), get)
    with pytest.raises(P.AuthorizationRefusedError) as e:
        P.authorize(principal(Scope.WRITE, Scope.EXPORT), get)
    assert e.value.reason == "insufficient_scope"
    with pytest.raises(P.AuthorizationRefusedError, match="not_a_bearer_operation"):
        P.authorize(principal(*Scope), P.OPERATION_POLICIES["enrol_client"])
    with pytest.raises(P.AuthorizationRefusedError):
        P.authorize(principal(Scope.READ, Scope.WRITE, Scope.EXPORT), P.OPERATION_POLICIES["list_auth_clients"])


def test_resource_access_limits_devices_and_origins():
    full = P.LOCAL_OPERATOR_ACCESS
    assert full.allows_device("dev_" + "a" * 20)
    assert all(full.allows_origin(o) for o in DataOrigin)
    narrow = P.ResourceAccess(devices=frozenset({"dev_one"}), origins=frozenset({DataOrigin.SIMULATED}))
    assert narrow.allows_device("dev_one")
    assert not narrow.allows_device("dev_two")
    assert narrow.filter_devices(["dev_two", "dev_one", "dev_three"]) == ["dev_one"]
    assert narrow.allows_origin(DataOrigin.SIMULATED)
    assert not narrow.allows_origin(DataOrigin.DEVICE_LIVE)
    p = principal(Scope.READ, access=narrow)
    P.authorize_device(p, "dev_one")
    P.authorize_origin(p, DataOrigin.SIMULATED)
    with pytest.raises(P.AuthorizationRefusedError, match="device_not_accessible"):
        P.authorize_device(p, "dev_two")
    with pytest.raises(P.AuthorizationRefusedError, match="origin_not_accessible"):
        P.authorize_origin(p, DataOrigin.DEVICE_SYNTHETIC)


def test_every_realtime_message_is_covered_by_a_topic_or_is_a_connection_message():
    server_types = {m.model_fields["type"].default for m in RT.SERVER_MESSAGES}
    topic_types = {t for policy in P.REALTIME_TOPICS.values() for t in policy.messages}
    assert server_types == topic_types | P.REALTIME_CONNECTION_MESSAGES
    assert not topic_types & P.REALTIME_CONNECTION_MESSAGES
    assert set(P.REALTIME_TOPICS) == set(RT.Topic.__args__)  # type: ignore[attr-defined]
    for policy in P.REALTIME_TOPICS.values():
        assert policy.scope is Scope.READ
        assert P.ResourceGuard.DEVICE in policy.guards
