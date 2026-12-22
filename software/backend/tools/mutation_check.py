"""Controlled mutation check of the backend's fail-closed and integrity logic.

Each mutant disables one safety rule (compatibility policy, session gate, domain contract, redaction, network
exposure, encryption at rest, key binding, origin isolation, idempotency, cursor integrity, credential lifetime,
rotation and revocation, authorisation, browser and WebSocket protections, device access, revocation and live
freshness, ...). For every mutant
the tool copies ``src/`` into a temporary directory, applies the single textual change there, and runs the tests that
must catch it with ``PYTHONPATH`` pointing at the copy (verified per run).

Only a behavioural failure counts as a kill: the mutated file must still compile, and pytest must run the tests and
report failures (exit status 1). A mutant that does not compile, or that stops pytest before tests run (collection
or import error, interruption), is reported as ``invalid`` and fails the check like a survivor - a broken copy
proves nothing about the tests. A test run that has not finished after ``MUTANT_TIMEOUT_S`` is stopped with its
whole process tree and reported as ``timeout``, which also fails the check: a test that waits forever instead of
failing does not catch the mutant. A mutant that survives - the tests still pass - is a gap in the tests.

The working tree is never edited: every path under the backend (with the SHA-256 of each file) and the repository's
``git status`` of the backend directory are recorded before and compared after; any difference fails the check.

    .venv\\Scripts\\python.exe tools\\mutation_check.py            # all mutants
    .venv\\Scripts\\python.exe tools\\mutation_check.py --list     # names only
    .venv\\Scripts\\python.exe tools\\mutation_check.py M03 M11    # selected mutants
"""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import subprocess  # nosec B404
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
SRC = BACKEND / "src"
PKG = "auralis_backend"
#: Upper bound of one mutant's test run; the slowest legitimate run takes well under a minute.
MUTANT_TIMEOUT_S = 300


@dataclass(frozen=True)
class Mutant:
    name: str
    file: str  # relative to src/auralis_backend
    old: str
    new: str
    tests: tuple[str, ...]
    what: str


C, G, T, D = "ble/compatibility.py", "ble/gate.py", "tests/test_ble_compatibility.py", "tests/test_ble_gate.py"
S, F, ING, GW = "persistence/store.py", "sync/feed.py", "ingestion/service.py", "gateway/service.py"
TS, TI, TG = "tests/test_persistence_store.py", "tests/test_ingestion.py", "tests/test_gateway.py"
TC = "tests/test_persistence_crash.py"
SV, RP, CR, PO, WS = (
    "auth/service.py",
    "auth/repository.py",
    "auth/credentials.py",
    "auth/policy.py",
    "auth/websocket.py",
)
RL, OB, SEC, AA = "auth/ratelimit.py", "observability.py", "api/security.py", "api/auth.py"
TSV, TRP, TCR, TPO = (
    "tests/test_auth_service.py",
    "tests/test_auth_repository.py",
    "tests/test_auth_credentials.py",
    "tests/test_auth_policy.py",
)
TWS, TRL, TRD, TPER = (
    "tests/test_auth_websocket.py",
    "tests/test_auth_ratelimit.py",
    "tests/test_auth_redaction.py",
    "tests/test_auth_persistence.py",
)
THTTP = "tests/test_auth_http.py"
TREC = "tests/test_auth_recovery.py"
DSV, DDI, DCU, DLI, DFE = (
    "devices/service.py",
    "devices/discovery.py",
    "devices/cursor.py",
    "devices/live.py",
    "devices/features.py",
)
PDE, ADE, DMO = "persistence/devices.py", "api/devices.py", "contracts/device_models.py"
TDA, TDU = "tests/test_device_api.py", "tests/test_device_units.py"
TFR, TCO, TRE = "tests/test_device_freshness.py", "tests/test_device_consistency.py", "tests/test_device_restore.py"
TLC, TID, TCA = (
    "tests/test_gateway_lifecycle.py",
    "tests/test_device_idempotency.py",
    "tests/test_device_cancellation.py",
)
TRF = "tests/test_device_reauthorisation_field.py"
MUTANTS: tuple[Mutant, ...] = (
    Mutant("M01", C, "    if missing:\n", "    if False:\n", (T,), "missing mandatory capability accepted"),
    Mutant("M02", C, 'if policy.minor_version_policy == "known_only":', "if False:", (T,), "newer minor accepted"),
    Mutant("M03", C, "    if retired is not None:\n", "    if False:\n", (T,), "retired Rev C / P1 identity accepted"),
    Mutant("M04", C, "    elif line is None:\n", "    elif False:\n", (T,), "invalid board/revision accepted"),
    Mutant(
        "M05",
        C,
        "            reject(Finding.UNDEFINED_CAPABILITY_BITS",
        "            warn(Finding.UNDEFINED_CAPABILITY_BITS",
        (T,),
        "undefined capability bits of a known minor accepted",
    ),
    Mutant(
        "M06",
        C,
        'elif ident.security_level == "lesc_just_works_bonded" and state_cmds:',
        "elif False:",
        (T,),
        "state commands on Just Works accepted",
    ),
    Mutant(
        "M07",
        C,
        "    if model != (model_d.MODEL_CONFIG",
        "    if False and model != (model_d.MODEL_CONFIG",
        (T,),
        "model identity not checked",
    ),
    Mutant(
        "M08",
        C,
        "        if policy.allow_synthetic_device_data:\n",
        "        if True:\n",
        (T, D),
        "synthetic data on a physical transport accepted",
    ),
    Mutant(
        "M09",
        C,
        "        if len(msg.body) != expected:\n",
        "        if False:\n",
        (T,),
        "DEVICE_INFO length not checked",
    ),
    Mutant(
        "M10",
        C,
        "    if ident.security_level not in P.SECURITY_NAMES.values():\n",
        "    if False:\n",
        (T,),
        "unknown security level accepted",
    ),
    Mutant(
        "M11",
        C,
        "        if not ident.synthetic_flag:\n            reject(Finding.SIMULATOR_RECORD_NOT_SYNTHETIC",
        "        if False:\n            reject(Finding.SIMULATOR_RECORD_NOT_SYNTHETIC",
        (T,),
        "unflagged simulator records accepted",
    ),
    Mutant("M12", G, "        if not a.compatible:\n", "        if False:\n", (D,), "incompatible device admitted"),
    Mutant(
        "M13",
        G,
        "            if conflict is not None:\n",
        "            if False:\n",
        (D,),
        "same-boot identity conflict ignored on reconnect",
    ),
    Mutant(
        "M14",
        G,
        "        if msg.minor != ident.protocol_minor:\n",
        "        if False:\n",
        (D,),
        "protocol minor change mid-connection ignored",
    ),
    Mutant(
        "M15",
        G,
        "        if msg.synthetic != ident.synthetic_flag:\n",
        "        if False:\n",
        (D,),
        "data origin change mid-connection ignored",
    ),
    Mutant(
        "M16",
        G,
        "        elif self.state is not S.STREAMING:\n",
        "        elif False:\n",
        (D,),
        "records admitted before SESSION_START",
    ),
    Mutant(
        "M17",
        G,
        "        if needed is not None and needed not in ident.capabilities:\n",
        "        if False:\n",
        (D,),
        "undeclared record type admitted",
    ),
    Mutant(
        "M18",
        G,
        "        if rejections:\n            self._reject_connection(rejections, r)\n",
        "        if False:\n            self._reject_connection(rejections, r)\n",
        (D,),
        "missing GATT profile accepted",
    ),
    Mutant(
        "M19",
        G,
        "            if not diag.encrypted:\n",
        "            if False:\n",
        (D,),
        "unencrypted link report ignored",
    ),
    Mutant(
        "M20",
        G,
        '        self._check(S.COMPATIBILITY_CHECKING, "link established")  # before any state is replaced\n',
        "",
        (D,),
        "illegal connected() call replaces the live connection",
    ),
    Mutant(
        "M21",
        G,
        "            if restated is None or restated != ident:\n",
        "            if False:\n",
        (D,),
        "changed in-stream DEVICE_INFO ignored",
    ),
    Mutant(
        "M22",
        G,
        "(st.hardware.board, st.hardware.hw_revision) != (",
        "(st.hardware.board, st.hardware.hw_revision) == (",
        (D,),
        "status naming another board accepted",
    ),
    Mutant(
        "M23",
        G,
        "        if self.state is S.COMPATIBILITY_CHECKING and now_ms >= c.deadline_ms:\n",
        "        if False:\n",
        (D,),
        "DEVICE_INFO deadline not enforced",
    ),
    Mutant(
        "M24",
        "domain/telemetry.py",
        "    if model_d.f32(w.score.threshold) != model_d.LOGIT_THRESHOLD_OP1_F32:\n",
        "    if False:\n",
        ("tests/test_domain_contracts.py", D),
        "non-OP1 threshold accepted",
    ),
    Mutant(
        "M25",
        "domain/telemetry.py",
        "        if w.decision.window_alert is not None or w.decision.smoothed_alert is not None:\n",
        "        if False:\n",
        ("tests/test_domain_contracts.py",),
        "decision on a withheld window accepted",
    ),
    Mutant(
        "M26",
        "ble/stream.py",
        "            gap = (seq - self.last_seq - 1) & 0xFFFF\n",
        "            gap = 0\n",
        ("tests/test_ble_stream.py", D),
        "transport sequence gaps hidden",
    ),
    Mutant(
        "M27",
        "observability.py",
        "    if key in PHYSIOLOGICAL_FIELDS or SECRET_FIELD_PATTERN.search(key):\n",
        "    if SECRET_FIELD_PATTERN.search(key):\n",
        ("tests/test_runtime_support.py",),
        "physiological values logged",
    ),
    Mutant(
        "M28",
        "observability.py",
        '            doc["frames"] = exception_frames(record.exc_info[2])\n',
        '            doc["frames"] = self.formatException(record.exc_info)\n',
        ("tests/test_runtime_support.py",),
        "exception messages logged",
    ),
    Mutant(
        "M29",
        "settings.py",
        "        if not is_loopback_address(self.bind_host):\n",
        "        if False:\n",
        ("tests/test_settings.py",),
        "non-loopback bind address accepted by the configuration",
    ),
    Mutant(
        "M30",
        "api/middleware.py",
        "        return name in self.allowed\n",
        "        return True\n",
        ("tests/test_http_api.py",),
        "untrusted Host accepted (DNS rebinding)",
    ),
    Mutant(
        "M31",
        G,
        "ev.event_device_ms, bounded_delivery=False",
        "ev.event_device_ms, bounded_delivery=True",
        (D,),
        "event time given an invented lower bound",
    ),
    Mutant(
        "M32",
        "model_d.py",
        'MODEL_DIGEST: Final = "f52d357a"',
        'MODEL_DIGEST: Final = "f52d357b"',
        ("tests/test_model_identity.py",),
        "frozen model digest drifted",
    ),
    Mutant(
        "M33",
        "domain/device_status.py",
        '    if eda.excitation in ("wrist", "finger") and not perm.eda_excitation:\n',
        "    if False:\n",
        ("tests/test_status_hardware_rules.py",),
        "EDA excitation without permission accepted",
    ),
    Mutant(
        "M34",
        "domain/device_status.py",
        '        if eda.excitation not in ("idle", "not_present"):\n',
        "        if False:\n",
        ("tests/test_status_hardware_rules.py",),
        "EDA excited during the power interlock accepted",
    ),
    Mutant(
        "M35",
        "api/middleware.py",
        '            path = getattr(route, "path", None) or UNMATCHED_ROUTE\n',
        '            path = getattr(route, "path", None) or str(scope.get("path", ""))\n',
        ("tests/test_http_api.py",),
        "raw request path logged",
    ),
    Mutant(
        "M36",
        "settings.py",
        '        if unknown:\n            raise ValueError(f"unknown configuration variables: {unknown}")\n',
        '        if False:\n            raise ValueError(f"unknown configuration variables: {unknown}")\n',
        ("tests/test_settings.py",),
        "misspelt configuration variable ignored",
    ),
    Mutant(
        "M37",
        "ble/mapping.py",
        '        payload |= {"raised": d["raised"], "cleared": d["cleared"], "faults": d["faults"]}\n',
        '        payload |= {"raised": d["cleared"], "cleared": d["raised"], "faults": d["faults"]}\n',
        ("tests/test_event_mapping.py",),
        "raised and cleared faults swapped in the event mapping",
    ),
    Mutant(
        "M38",
        "api/middleware.py",
        "        if not host_header:\n            return False\n",
        "        if not host_header:\n            return True\n",
        ("tests/test_boundary_paths.py",),
        "request without a Host header accepted",
    ),
    Mutant(
        "M39",
        "__main__.py",
        "    if not is_loopback_address(settings.bind_host):\n",
        "    if False:\n",
        ("tests/test_serve_process.py",),
        "serve reaches the server for unvalidated non-loopback settings",
    ),
    Mutant(
        "M40",
        "__main__.py",
        "    if not shutdown_completed or unfinished_tasks:\n        return EXIT_SHUTDOWN_INCOMPLETE\n",
        "    if not shutdown_completed or unfinished_tasks:\n        return EXIT_OK\n",
        ("tests/test_serve_process.py",),
        "an incomplete shutdown reported as a clean stop",
    ),
    Mutant(
        "M41",
        G,
        "        if ss.first_session:\n",
        "        if False:\n",
        ("tests/test_record_identity.py",),
        "a reused boot_id (first session since boot) not separated",
    ),
    Mutant(
        "M42",
        G,
        "        if ss.next_inference_seq < track.inference_floor:\n",
        "        if False:\n",
        ("tests/test_record_identity.py",),
        "a restarted inference sequence under a known boot_id not separated",
    ),
    Mutant(
        "M43",
        G,
        "        if track.max_device_ms is not None and t_ms < track.max_device_ms:\n",
        "        if False:\n",
        ("tests/test_record_identity.py",),
        "device time going back under a known boot_id not separated",
    ),
    Mutant(
        "M44",
        G,
        'f"sts:{boot}:{msg.t_ms}:{M.body_digest(msg.body)}"',
        'f"sts:{boot}:{M.body_digest(msg.body)}"',
        ("tests/test_record_identity.py",),
        "identical status observations at different times merged",
    ),
    Mutant(
        "M45",
        G,
        'f"sts:{boot}:{msg.t_ms}:{M.body_digest(msg.body)}"',
        'f"sts:{boot}:{msg.t_ms}:{M.body_digest(m.raw)}"',
        ("tests/test_record_identity.py",),
        "a re-sent status kept apart from the original (header in the identity)",
    ),
    Mutant(
        "M46",
        G,
        'f"ses:{boot}:{ss.session_id}:{c.connection_id}"',
        'f"ses:{boot}:{ss.session_id}"',
        ("tests/test_record_identity.py",),
        "a repeated session counter merges two SESSION_STARTs",
    ),
    Mutant(
        "M47",
        "ble/mapping.py",
        "    latest = received_at - timedelta(milliseconds=math.floor(age * (1 - CLOCK_RATE_TOLERANCE)))\n",
        "    latest = received_at - timedelta(milliseconds=age)\n",
        ("tests/test_time_bounds.py",),
        "upper time bound not widened for the device clock rate",
    ),
    Mutant(
        "M48",
        "observability.py",
        "    if key in PHYSIOLOGICAL_FIELDS or SECRET_FIELD_PATTERN.search(key):\n",
        "    if key in PHYSIOLOGICAL_FIELDS:\n",
        ("tests/test_runtime_support.py",),
        "credential values logged",
    ),
    Mutant(
        "M49",
        "observability.py",
        "    handler.addFilter(RedactionFilter())\n",
        "",
        ("tests/test_runtime_support.py",),
        "handler logs whatever the caller passes (redaction filter not installed)",
    ),
    Mutant(
        "M50",
        "ble/compatibility.py",
        '    if line in NO_BATTERY_SENSE_LINES and "battery_voltage" in declared:\n',
        "    if False:\n",
        ("tests/test_ble_compatibility.py",),
        "battery_voltage accepted from a board without a battery divider",
    ),
    Mutant(
        "M51",
        "ble/compatibility.py",
        '    ("xiao_esp32c3_p4", "perfboard_p4"): (\n',
        '    ("xiao_esp32c3_p4_unused", "perfboard_p4"): (\n',
        ("tests/test_ble_compatibility.py",),
        "retired as-designed P4 identity admitted",
    ),
    Mutant(
        "M52",
        "domain/device_status.py",
        '    if state == "not_fitted" and not perm.bench_only and not pw.interlock_active:\n',
        "    if False:\n",
        ("tests/test_status_hardware_rules.py",),
        "interlock released without a battery measurement accepted",
    ),
    Mutant(
        "M53",
        "domain/device_status.py",
        '    if (state == "not_fitted") != (hw.board in BOARDS_WITHOUT_BATTERY_SENSE):\n',
        "    if False:\n",
        ("tests/test_status_hardware_rules.py",),
        "not_fitted accepted from a board with a battery divider",
    ),
    Mutant(
        "M54",
        "domain/device_status.py",
        '(state in ("unknown", "not_sensed", "not_fitted"))',
        '(state in ("unknown", "not_sensed"))',
        ("tests/test_status_hardware_rules.py",),
        "absent battery measurement required to carry a voltage",
    ),
    Mutant(
        "M55",
        "domain/device_status.py",
        '    if ("battery_not_fitted" in reasons) != (state == "not_fitted"):\n',
        "    if False:\n",
        ("tests/test_status_hardware_rules.py",),
        "battery_not_fitted interlock reason not checked",
    ),
    Mutant(
        "M56",
        "domain/device_status.py",
        '    if state == "not_fitted" and reasons & {"battery_unknown", "battery_low"}:\n',
        "    if False:\n",
        ("tests/test_status_hardware_rules.py",),
        "battery readings accepted from a board without a divider",
    ),
    Mutant(
        "M57",
        G,
        "        if last is None or seq > last:\n            setattr(c, attr, seq)\n",
        "        setattr(c, attr, seq)\n",
        (D,),
        "a late window rewinds the sequence counter (false gap reported for the next window)",
    ),
    Mutant(
        "M58",
        G,
        "            if not self.admitting:\n",
        "            if False:\n",
        (D,),
        "held records admitted after their release faulted the connection",
    ),
    Mutant(
        "M59",
        "persistence/engine.py",
        '    if not _scalar(conn, "PRAGMA cipher_version"):\n',
        "    if False:\n",
        ("tests/test_persistence_engine.py",),
        "a database driver without encryption accepted",
    ),
    Mutant(
        "M60",
        "persistence/engine.py",
        '        conn.execute(f"PRAGMA key = {key.sql_literal()}")\n',
        "",
        ("tests/test_persistence_engine.py",),
        "database opened without its key (written in clear)",
    ),
    Mutant(
        "M61",
        "security/keys.py",
        "        if not plain.startswith(expected) or len(plain) != len(expected) + KEY_BYTES:\n",
        "        if len(plain) != len(expected) + KEY_BYTES:\n",
        ("tests/test_security_keys.py",),
        "a protected key accepted for another purpose or key id (binding not checked)",
    ),
    Mutant(
        "M62",
        "security/paths.py",
        "    if is_link_or_reparse_point(path):\n",
        "    if False:\n",
        ("tests/test_security_paths.py",),
        "a storage directory that is a link or junction accepted",
    ),
    Mutant(
        "M63",
        "security/paths.py",
        "    if _inside_working_tree(path):\n",
        "    if False:\n",
        ("tests/test_security_paths.py",),
        "storage inside a version-controlled working tree accepted",
    ),
    Mutant(
        "M64",
        S,
        "        if db_exists and not ring_exists:\n",
        "        if False:\n",
        (TS,),
        "a database without its key ring opened with a new ring",
    ),
    Mutant(
        "M65",
        S,
        '        if not db_exists and any((self.config.directory / BACKUP_DIR).glob("*.json")):\n',
        "        if False:\n",
        (TS,),
        "a lost database silently recreated although backups exist",
    ),
    Mutant(
        "M66",
        S,
        '        if quick != ["ok"] or fk or pages:\n',
        "        if False:\n",
        (TS,),
        "a database failing its integrity check opened",
    ),
    Mutant(
        "M67",
        S,
        "            if done is not None:\n",
        "            if False:\n",
        (TS, "tests/test_persistence_properties.py"),
        "a committed batch applied again on retry",
    ),
    Mutant(
        "M68",
        S,
        "        if p.origin not in self.allowed:\n",
        "        if False:\n",
        (TS,),
        "a record of a foreign origin stored for the transport",
    ),
    Mutant(
        "M69",
        S,
        "        if sess.origin != p.origin.value:\n",
        "        if False:\n",
        (TS,),
        "origins mixed within one recording session",
    ),
    Mutant(
        "M70",
        S,
        "        if any(r.content_digest == digest for r in same_key):\n",
        "        if same_key:\n",
        (TS,),
        "a conflicting record under an existing identity discarded as a duplicate",
    ),
    Mutant(
        "M71",
        S,
        '                    self._set_meta(conn, "feed_floor", str(max(current, int(floor))))\n',
        "                    pass\n",
        ("tests/test_sync_feed.py",),
        "cursors behind deleted changes stay valid",
    ),
    Mutant(
        "M72",
        S,
        "    if not BACKUP_NAME.fullmatch(name):\n",
        "    if False:\n",
        (TS,),
        "a backup name used as a path outside the backup directory",
    ),
    Mutant(
        "M73",
        S,
        '    if hashlib.sha256(source.read_bytes()).hexdigest() != manifest.get("sha256"):\n',
        "    if False:\n",
        (TS,),
        "a backup restored although it does not match its manifest",
    ),
    Mutant(
        "M74",
        S,
        '            self._set_meta(conn, "clean_shutdown", "false")\n',
        "",
        (TS,),
        "an unclean stop not detected at the next open",
    ),
    Mutant(
        "M75",
        S,
        '                        recording_sessions.c.state != "active",\n',
        '                        recording_sessions.c.state != "never",\n',
        (TS,),
        "retention deletes a session with an open connection",
    ),
    Mutant(
        "M76",
        F,
        "        if not hmac.compare_digest(mac, self._mac(body)):\n",
        "        if False:\n",
        ("tests/test_sync_feed.py",),
        "an altered or forged cursor accepted",
    ),
    Mutant(
        "M77",
        F,
        "        if not hmac.compare_digest(c.scope, scope.digest()):\n",
        "        if False:\n",
        ("tests/test_sync_feed.py",),
        "a cursor used for another scope (origins, device)",
    ),
    Mutant(
        "M78",
        F,
        "        if c.epoch != epoch:\n",
        "        if False:\n",
        ("tests/test_sync_feed.py",),
        "a cursor of a restored store or rotated cursor key accepted",
    ),
    Mutant(
        "M79",
        F,
        "        if c.expires_at <= int(self._now().timestamp()):\n",
        "        if False:\n",
        ("tests/test_sync_feed.py",),
        "an expired cursor accepted",
    ),
    Mutant(
        "M80",
        F,
        "        if floor > c.position and floor > c.floor_at_issue:\n",
        "        if False:\n",
        ("tests/test_sync_feed.py",),
        "a cursor behind deleted changes accepted",
    ),
    Mutant(
        "M81",
        ING,
        '        self.counters.add("records_lost", len(env.records))\n',
        "",
        (TI,),
        "lost records not accounted",
    ),
    Mutant(
        "M82",
        ING,
        "                if not _retryable(outcome):\n",
        "                if False:\n",
        (TI,),
        "non-retryable failures (capacity, data errors) retried",
    ),
    Mutant(
        "M83",
        ING,
        "        self.bus.publish(outcome.committed)\n",
        "        self.bus.publish([])\n",
        (TI,),
        "committed records not published",
    ),
    Mutant(
        "M84",
        GW,
        "PHYSICAL_COLLECTION_AUTHORISED: Final = False",
        "PHYSICAL_COLLECTION_AUTHORISED: Final = True",
        (TG,),
        "physical BLE collection enabled",
    ),
    Mutant(
        "M85",
        GW,
        '        if token != self.epoch:\n            self.gw.counters.add("stale_callbacks")\n            return\n'
        '        self.gw.counters.add("notifications_received")\n',
        '        if False:\n            self.gw.counters.add("stale_callbacks")\n            return\n'
        '        self.gw.counters.add("notifications_received")\n',
        (TG,),
        "a notification of an earlier connection fed into the current one",
    ),
    Mutant(
        "M86",
        GW,
        "                if incompatible:\n",
        "                if False:\n",
        (TG,),
        "an incompatible device reconnected automatically",
    ),
    Mutant(
        "M87",
        GW,
        "            extra = (self._overflow_gap(connection_id),)\n",
        "            extra = ()\n",
        (TG,),
        "notifications dropped under backpressure without a loss gap",
    ),
    Mutant(
        "M88",
        "services/telemetry.py",
        '            "persistence",\n            ComponentStatus.READY if healthy else ComponentStatus.NOT_READY,\n'
        "            required=True,\n",
        '            "persistence",\n            ComponentStatus.READY if healthy else ComponentStatus.NOT_READY,\n'
        "            required=False,\n",
        ("tests/test_telemetry_services.py",),
        "the backend reports ready while its enabled store is unusable",
    ),
    Mutant(
        "M89",
        ING,
        '            self._account_loss(items, "storage_degraded", attempted=False)\n',
        '            self._account_loss(items, "storage_degraded", attempted=True)\n',
        (TI,),
        "batches accounted while degraded postpone the recovery attempt (no recovery under continuous traffic)",
    ),
    Mutant(
        "M90",
        S,
        "                self._interruption_gaps(conn, dangling, now, unclean=report.unclean_shutdown)\n",
        "",
        (TC,),
        "connections open at an unclean stop closed without interruption evidence",
    ),
    Mutant(
        "M91",
        S,
        "                    self._interruption_gaps(conn, dangling, now, unclean=False)\n",
        "",
        (TC,),
        "a connection still open at close marked as cleanly ended",
    ),
    Mutant(
        "M92",
        S,
        "            if doc is not None and (self.backup_dir / f\"{doc['name']}.db\").is_file():\n",
        "            if doc is not None:\n",
        (TS,),
        "a manifest without its database listed (and pruned, restored) as a backup",
    ),
    Mutant(
        "M93",
        S,
        "        if shutil.disk_usage(self.backup_dir).free < self.database_bytes() + self.config.min_free_bytes:\n",
        "        if False:\n",
        (TS,),
        "a backup started without enough free disk space",
    ),
    Mutant(
        "M94",
        "persistence/engine.py",
        '    conn.execute(f"PRAGMA journal_size_limit = {WAL_SIZE_LIMIT_BYTES}")\n',
        "",
        (TS, "tests/test_persistence_engine.py"),
        "the WAL file never shrinks after a blocked checkpoint (capacity consumed)",
    ),
    Mutant(
        "M95",
        S,
        "            self.out.duplicates += 1\n",
        "            self.out.duplicates += 0\n",
        ("tests/test_persistence_properties.py",),
        "a re-delivered record is no longer counted as a duplicate (generated delivery sequences)",
    ),
    Mutant(
        "M96",
        "gateway/bleak_adapter.py",
        '        except self._errors as e:\n            raise TransportError("connect_failed"',
        "        except (*self._errors, asyncio.CancelledError) as e:\n"
        '            raise TransportError("connect_failed"',
        ("tests/test_bleak_adapter.py",),
        "a cancelled connection attempt is reported as a failed one (and would be retried)",
    ),
    Mutant(
        "M97",
        S,
        "            group.mkdir(mode=0o700)  # exclusive: an existing directory is never reused\n",
        "            group.mkdir(mode=0o700, exist_ok=True)\n",
        ("tests/test_persistence_restore.py",),
        "a displaced database directory of the same instant is reused",
    ),
    Mutant(
        "M98",
        S,
        "        if (self.config.directory / RESTORE_INTENT).exists():\n",
        "        if False:\n",
        ("tests/test_persistence_restore.py",),
        "the store opens while a restore is incomplete",
    ),
    Mutant(
        "M99",
        S,
        '            raise StorageError("restore_conflict", f"{cur.name} exists in both places; nothing is '
        'overwritten")\n',
        "            pass\n",
        ("tests/test_persistence_restore.py",),
        "a displaced file is written over",
    ),
    Mutant(
        "M100",
        S,
        '    if intent is not None:\n        return _private_dir(parent / intent["set_aside"])\n',
        '    if False:\n        return _private_dir(parent / intent["set_aside"])\n',
        ("tests/test_persistence_restore.py",),
        "a repeated restore separates the displaced database from its journal files",
    ),
    Mutant(
        "M101",
        F,
        "max(c.floor_at_issue, view.feed_floor)",
        "max(c.floor_at_issue, self._state()[1])",
        ("tests/test_sync_feed_concurrency.py",),
        "the next cursor takes a floor from a later snapshot than its page (deleted history skipped)",
    ),
    Mutant(
        "M102",
        ING,
        "                self._queue.put_nowait(_STOP)  # wakes a consumer waiting on an empty queue\n",
        "                await self._queue.put(_STOP)\n",
        ("tests/test_ingestion_shutdown.py",),
        "stop waits for queue space beyond its deadline",
    ),
    Mutant(
        "M103",
        ING,
        "            if self._frozen is None:\n                self._freeze()\n",
        "            if True:\n                self._freeze()\n",
        ("tests/test_ingestion_shutdown.py",),
        "the recovery batch is rebuilt at every attempt",
    ),
    Mutant(
        "M104",
        ING,
        "        return sum(c.records for c in self._carry.values()) + self._frozen_loss\n",
        "        return sum(c.records for c in self._carry.values())\n",
        ("tests/test_ingestion_shutdown.py",),
        "carried loss in the recovery batch is not reported",
    ),
    Mutant(
        "M105",
        ING,
        "            if exact in carry.lost or len(carry.lost) < LOSS_KEY_LIMIT:\n",
        "            if True:\n",
        ("tests/test_ingestion_shutdown.py",),
        "exact loss keys grow without bound",
    ),
    Mutant(
        "M106",
        ING,
        "        key = (env.device.device_pk, env.gap_origin)\n",
        "        key = (env.device.device_pk, DataOrigin.SIMULATED)\n",
        ("tests/test_ingestion_shutdown.py",),
        "loss evidence of different origins is merged",
    ),
    Mutant(
        "M107",
        ING,
        "        if self._closed:  # the consumer ended while this producer waited for space\n",
        "        if False:\n",
        ("tests/test_ingestion_shutdown.py",),
        "a producer released after the stop is left with a pending future",
    ),
    Mutant(
        "M108",
        ING,
        "            except BaseException as e:\n                _unconfirmed(batch, e)\n                raise\n",
        "            except BaseException:\n                raise\n",
        ("tests/test_ingestion_shutdown.py",),
        "an interrupted batch leaves its futures pending",
    ),
    Mutant(
        "M109",
        "services/telemetry.py",
        "            if self.ingestion is not None and self.ingestion.writer_active:\n",
        "            if False:\n",
        ("tests/test_telemetry_services.py",),
        "the store is closed under a writer that is still running",
    ),
    Mutant(
        "M110",
        GW,
        "            if self._scheduled:\n                return\n",
        "            if False:\n                return\n",
        ("tests/test_gateway_callbacks.py",),
        "one loop callback is scheduled per foreign-thread notification",
    ),
    Mutant(
        "M111",
        GW,
        "            if len(self._items) < self._capacity:\n",
        "            if True:\n",
        ("tests/test_gateway_callbacks.py",),
        "the cross-thread hand-off buffer is unbounded",
    ),
    Mutant(
        "M112",
        GW,
        "        except RuntimeError:  # the loop is closed: nothing can receive it any more\n",
        "        except ValueError:\n",
        ("tests/test_gateway_callbacks.py",),
        "a callback after the loop closed raises into the transport's thread",
    ),
    Mutant(
        "M113",
        S,
        "            accounted = max(-1 if stored_max is None else int(stored_max), floors.get(rtype, 0) - 1)\n",
        "            accounted = -1 if stored_max is None else int(stored_max)\n",
        ("tests/test_persistence_reconnect.py",),
        "repeated reconnections count the same loss again",
    ),
    Mutant(
        "M114",
        S,
        "                exact = missed == 0\n",
        "                exact = True\n",
        ("tests/test_persistence_reconnect.py",),
        "gap positions are fabricated",
    ),
    Mutant(
        "M115",
        ING,
        "        if not item.future.done():\n"
        "            item.future.set_exception(uncertain if item.writing else unwritten)\n",
        "        if True:\n            item.future.set_exception(uncertain if item.writing else unwritten)\n",
        ("tests/test_ingestion_shutdown.py",),
        "an unconfirmed batch overwrites a future its producer cancelled",
    ),
    Mutant(
        "M116",
        ING,
        "        if self.stopped_cleanly:  # otherwise the writer is busy with a write that did not finish in time\n",
        "        if True:\n",
        ("tests/test_ingestion_shutdown.py",),
        "stop writes carried evidence from the state of a consumer that ended with a defect",
    ),
    Mutant(
        "M117",
        ING,
        "            try:\n"
        "                stopping = await self._collect(batch, loop)\n"
        "                await self._commit(batch)\n",
        "            stopping = await self._collect(batch, loop)\n"
        "            try:\n"
        "                await self._commit(batch)\n",
        ("tests/test_ingestion_shutdown.py",),
        "envelopes dequeued into a batch still being collected are left pending when it is interrupted",
    ),
    Mutant(
        "M118",
        ING,
        "        if task.cancelled():\n            self.stopped_cleanly = False\n",
        "        if task.cancelled():\n            pass\n",
        ("tests/test_ingestion_shutdown.py",),
        "a cancelled consumer reports a clean stop",
    ),
    Mutant(
        "M119",
        ING,
        "                if remaining <= 0 or self._stopping:\n",
        "                if remaining <= 0:\n",
        ("tests/test_ingestion_shutdown.py",),
        "with a full queue the stop waits out the flush interval of the batch being collected",
    ),
    Mutant(
        "M120",
        ING,
        "                item.writing = True\n",
        "                item.writing = False\n",
        ("tests/test_ingestion_shutdown.py",),
        "records whose write was with the writer are reported not stored",
    ),
    Mutant(
        "M121",
        ING,
        "                item.writing = False\n            if isinstance(outcome, Exception):\n",
        "                pass\n            if isinstance(outcome, Exception):\n",
        ("tests/test_ingestion_shutdown.py",),
        "records of a write that returned an error are reported as possibly stored",
    ),
    Mutant(
        "M122",
        ING,
        "uncertain if item.writing else unwritten)",
        "uncertain)",
        ("tests/test_ingestion_shutdown.py",),
        "records never handed to the writer are reported as possibly stored",
    ),
    Mutant(
        "M123",
        GW,
        "            dropped, self._dropped = self._dropped, {}\n        for token, data, arrived in items:\n",
        "            dropped, self._dropped = self._dropped, {}\n"
        "            self._scheduled = False\n"
        "        for token, data, arrived in items:\n",
        ("tests/test_gateway_callbacks.py",),
        "a synchronous drain lets every later foreign notification schedule another callback",
    ),
    Mutant(
        "M124",
        GW,
        "        with self._lock:\n            self._scheduled = False\n        self.drain()\n",
        "        self.drain()\n",
        ("tests/test_gateway_callbacks.py",),
        "after the scheduled drain runs no later foreign notification is delivered",
    ),
    Mutant(
        "M125",
        S,
        "            if stored_max is None and not earlier_session:\n",
        "            if stored_max is None:\n",
        ("tests/test_persistence_reconnect.py",),
        "loss after a session start with nothing of the type stored is not counted",
    ),
    Mutant(
        "M126",
        S,
        "            accounted = max(-1 if stored_max is None else int(stored_max), floors.get(rtype, 0) - 1)\n",
        "            accounted = max(0 if stored_max is None else int(stored_max), floors.get(rtype, 0) - 1)\n",
        ("tests/test_persistence_reconnect.py",),
        "the record at sequence zero is taken as accounted for",
    ),
    Mutant(
        "M127",
        S,
        "        if boot is not None and boot.generation == p.boot_generation:\n",
        "        if boot is not None:\n",
        ("tests/test_persistence_reconnect.py",),
        "an earlier boot generation's boundary is applied to a reused boot identity",
    ),
    Mutant(
        "M128",
        S,
        "            earlier_session = bool(boot.had_session)\n",
        "            earlier_session = True\n",
        ("tests/test_persistence_reconnect.py",),
        "a connection that ended before its session start is taken as a boundary",
    ),
    # ---------------------------------------------------------------- authentication and authorisation (ADR-B11)
    Mutant(
        "M129",
        SV,
        "        if self._mono() >= entry.expires_mono:\n            self._drop_access(digest, entry)\n",
        "        if False:\n            self._drop_access(digest, entry)\n",
        (TSV, THTTP),
        "an expired access credential is accepted",
    ),
    Mutant(
        "M130",
        SV,
        "entry = self._tickets.pop(credential_hash(ticket), None)",
        "entry = self._tickets.get(credential_hash(ticket))",
        (TSV, TWS),
        "a WebSocket ticket can be used more than once",
    ),
    Mutant(
        "M131",
        SV,
        '        if self._mono() >= entry.expires_mono:\n            self.counters.add("tickets_refused")\n',
        '        if False:\n            self.counters.add("tickets_refused")\n',
        (TSV, TWS),
        "an expired WebSocket ticket is accepted",
    ),
    Mutant(
        "M132",
        SV,
        '        if origin != entry.origin:\n            self.counters.add("tickets_refused")\n',
        '        if False:\n            self.counters.add("tickets_refused")\n',
        (TSV, TWS),
        "a ticket is accepted from another origin than the one it was issued to",
    ),
    Mutant(
        "M133",
        SV,
        "            if entry.origin != origin:\n                del self._codes[digest]",
        "            if False:\n                del self._codes[digest]",
        (TSV, THTTP),
        "an enrolment code is accepted from another origin than the one that requested it",
    ),
    Mutant(
        "M134",
        SV,
        "            del self._codes[digest]\n            client = repo.ClientRecord(",
        "            client = repo.ClientRecord(",
        (TSV, THTTP),
        "an enrolment code can be exchanged more than once",
    ),
    Mutant(
        "M135",
        SV,
        "        for d in [d for d, c in self._codes.items() if now >= c.expires_mono]:",
        "        for d in [d for d, c in self._codes.items() if False]:",
        (TSV,),
        "an expired enrolment code is accepted",
    ),
    Mutant(
        "M136",
        SV,
        '        if origin not in self.allowed_origins:\n            raise OriginRefusedError("origin_not_allowed")',
        '        if False:\n            raise OriginRefusedError("origin_not_allowed")',
        (TSV,),
        "an enrolment code is shown for an origin that is not allowed",
    ),
    Mutant(
        "M137",
        SV,
        "            self._forget_client(client_id)  # before the store",
        "            pass  # before the store",
        (TSV, THTTP),
        "a revoked client's access credentials keep working until they expire",
    ),
    Mutant(
        "M138",
        SV,
        "            if rot.client is not None:\n                self._forget_client(rot.client.client_id)",
        "            if False:\n                self._forget_client(rot.client.client_id)",
        (TSV,),
        "refresh reuse revokes the stored family but leaves its access credentials working",
    ),
    Mutant(
        "M139",
        SV,
        "        if self.persistence_failing:\n",
        "        if False:\n",
        (TSV, TPER),
        "authentication is reported ready while the credential store is failing",
    ),
    Mutant(
        "M140",
        SV,
        "        if self.state not in SERVING or principal.client_id not in self._clients:",
        "        if self.state not in SERVING:",
        (TSV, TWS),
        "a revoked client stays authorised on long operations and open connections",
    ),
    Mutant(
        "M141",
        SV,
        "            self._forget_client(result.client.client_id)\n        client_id = result.client.client_id\n",
        "        client_id = result.client.client_id\n",
        (TSV, THTTP),
        "logout leaves the access credential working",
    ),
    Mutant(
        "M142",
        SV,
        "        self.require_active(principal)\n        self._expire_memory()\n        if len(self._tickets)",
        "        self._expire_memory()\n        if len(self._tickets)",
        (TSV,),
        "a ticket is issued to a revoked client",
    ),
    Mutant(
        "M143",
        SV,
        "        if len(self._tickets) >= self.policy.max_tickets:",
        "        if False:",
        (TSV,),
        "outstanding tickets are unbounded",
    ),
    Mutant(
        "M144",
        RP,
        '    if tok.state != "current":\n        _revoke_row(conn, row, "refresh_reuse", now)\n',
        '    if False:\n        _revoke_row(conn, row, "refresh_reuse", now)\n',
        (TRP, TSV),
        "a rotated-out refresh credential presented again is not detected as reuse",
    ),
    Mutant(
        "M145",
        RP,
        '    if rec.origin != origin:\n        return Rotation("origin_mismatch", rec)',
        '    if False:\n        return Rotation("origin_mismatch", rec)',
        (TRP, THTTP),
        "a refresh from another origin than the enrolling one is accepted",
    ),
    Mutant(
        "M146",
        RP,
        '    if rec.state(now, policy) == "expired":\n',
        "    if False:\n",
        (TRP,),
        "an expired client's refresh credential is rotated",
    ),
    Mutant(
        "M147",
        RP,
        "    if now < rec.refreshed_at - timedelta(seconds=policy.clock_rollback_tolerance_s):",
        "    if False:",
        (TRP,),
        "a refresh is accepted while the wall clock reads well before the last issuance",
    ),
    Mutant(
        "M148",
        RP,
        '        return "expired" if now >= self.idle_expires_at(policy) else "active"',
        '        return "active"',
        (TRP,),
        "the idle and absolute refresh lifetimes are ignored",
    ),
    Mutant(
        "M149",
        RP,
        "    if anchor_revision is not None and anchor_revision > current:",
        "    if False:",
        (TRP, TPER),
        "a restored older credential state is accepted (rollback not detected)",
    ),
    Mutant(
        "M150",
        RP,
        "    if not anchor_valid or (anchor_revision is None and active):",
        "    if False:",
        (TRP, TPER),
        "credential state that cannot be verified against the anchor is accepted",
    ),
    Mutant(
        "M151",
        CR,
        "DEFAULT_SCOPES: Final = frozenset({Scope.READ, Scope.WRITE, Scope.EXPORT})",
        "DEFAULT_SCOPES: Final = frozenset({Scope.READ, Scope.WRITE, Scope.EXPORT, Scope.ADMIN})",
        (TCR, TSV, THTTP),
        "a newly enrolled client receives admin by default",
    ),
    Mutant(
        "M152",
        CR,
        "        if not 0 < self.access_ttl_s <= MAX_ACCESS_TTL_S:",
        "        if not 0 < self.access_ttl_s:",
        (TCR,),
        "an access credential lifetime above 15 minutes is accepted",
    ),
    Mutant(
        "M153",
        PO,
        '    if not principal.has_scope(policy.scope):\n        raise AuthorizationRefusedError("insufficient_scope")',
        '    if False:\n        raise AuthorizationRefusedError("insufficient_scope")',
        (TPO, THTTP),
        "an operation is allowed without its scope",
    ),
    Mutant(
        "M154",
        SEC,
        'if path.removeprefix(PREFIX) in PUBLIC_PATHS and path.startswith(PREFIX + "/"):',
        'if path.startswith(PREFIX + "/auth/"):',
        (THTTP,),
        "every path under /api/v1/auth/ is public, not only the exact bootstrap paths",
    ),
    Mutant(
        "M155",
        SEC,
        'wait = 0.0 if e.reason == "missing" else service.limiter.take(RateClass.AUTH_FAILURE, AUTH_FAILURE_KEY)',
        "wait = 0.0",
        (THTTP,),
        "failed authentications are not throttled (credential guessing)",
    ),
    Mutant(
        "M156",
        SEC,
        "            if path != REALTIME_PATH:\n",
        "            if False:\n",
        (THTTP,),
        "WebSocket upgrades are passed on under any /api path",
    ),
    Mutant(
        "M157",
        SEC,
        "    if policy.authentication is Authentication.BEARER and guarded != policy.operation_id:",
        "    if False:",
        (THTTP,),
        "a bearer route without its authorisation dependency is served",
    ),
    Mutant(
        "M158",
        SEC,
        "        if self.in_flight >= self.max_in_flight:\n",
        "        if False:\n",
        (THTTP,),
        "requests in flight under /api are unbounded",
    ),
    Mutant(
        "M159",
        AA,
        "    if origin is None or origin not in service.allowed_origins:\n        raise ApiError(403",
        "    if origin is None:\n        raise ApiError(403",
        (THTTP,),
        "a browser request from an origin that is not allowed is processed",
    ),
    Mutant(
        "M160",
        AA,
        '    if request.headers.get("sec-fetch-site") == "cross-site":',
        "    if False:",
        (THTTP,),
        "a cross-site browser request is processed",
    ),
    Mutant(
        "M161",
        AA,
        '    if request.headers.get(CSRF_HEADER) != "1":',
        "    if False:",
        (THTTP,),
        "a state-changing request without the X-Auralis-Request header is processed (CSRF)",
    ),
    Mutant(
        "M162",
        AA,
        '        if media != "application/json":',
        "        if False:",
        (THTTP,),
        "a non-JSON body (a simple cross-site form post) is processed",
    ),
    Mutant(
        "M163",
        AA,
        '        httponly=True,\n        samesite="strict",\n    )',
        '        httponly=False,\n        samesite="lax",\n    )',
        (THTTP,),
        "the refresh cookie is readable by scripts and sent on cross-site navigation",
    ),
    Mutant(
        "M164",
        WS,
        "                service.consume_ticket(ticket, None)",
        "                pass",
        (TWS,),
        "a ticket presented from a refused origin stays usable",
    ),
    Mutant(
        "M165",
        WS,
        "    if not principal.has_scope(Scope.READ):\n",
        "    if False:\n",
        (TWS,),
        "a socket is admitted without the read scope",
    ),
    Mutant(
        "M166",
        WS,
        "            if ResourceGuard.ORIGIN in policy.guards and (",
        "            if False and (",
        (TWS,),
        "a record of an origin the principal may not see is sent on a socket",
    ),
    Mutant(
        "M167",
        WS,
        "            if not self.principal.access.allows_device(device_id):",
        "            if False:",
        (TWS,),
        "a subscription to an inaccessible device is accepted",
    ),
    Mutant(
        "M168",
        RL,
        "        if bucket.tokens >= 1.0:\n",
        "        if True:\n",
        (TRL,),
        "the rate limiter never refuses",
    ),
    Mutant(
        "M169",
        RL,
        "            while len(buckets) > self._max_keys:",
        "            while False:",
        (TRL,),
        "rate-limiter memory is unbounded",
    ),
    Mutant(
        "M170",
        OB,
        "    if isinstance(value, str) and CREDENTIAL_VALUE_PATTERN.search(value):",
        "    if False:",
        (TRD,),
        "a credential value logged under an innocuous field name is written",
    ),
    Mutant(
        "M171",
        OB,
        '    r"|email|phone|person|address|ticket|enrolment[_-]?code|bearer|label)",',
        '    r"|email|phone|person|address)",',
        (TRD,),
        "ticket, enrolment-code, bearer and label fields are logged",
    ),
    Mutant(
        "M172",
        "app.py",
        "            allow_origins=list(settings.cors_allowed_origins),",
        '            allow_origins=["*"],',
        (THTTP, "tests/test_http_api.py"),
        "credentialed CORS is granted to every origin",
    ),
    Mutant(
        "M173",
        SV,
        "                    self._defer_revocation(backend, client_id, now)\n",
        "                    pass\n",
        (TREC, TSV),
        "a revocation the store did not record is forgotten (a later refresh reactivates the client)",
    ),
    Mutant(
        "M174",
        SV,
        "            _apply_pending(conn, pending)\n            return job(conn)\n",
        "            return job(conn)\n",
        (TREC, TSV),
        "pending revocations are not carried by later store transactions",
    ),
    Mutant(
        "M175",
        RP,
        "        try:\n            self.anchor.write(target)\n",
        "        try:\n            pass\n",
        (TREC, TRP),
        "a pending revocation does not put the anchor ahead (a restart reactivates the client)",
    ),
    Mutant(
        "M176",
        RP,
        "            if after < self.floor:",
        "            if False:",
        (TRP, TREC),
        "the database is not raised to an anchor put ahead (a later start revokes every client needlessly)",
    ),
    Mutant(
        "M177",
        SV,
        "        if self._pending:\n            held = (",
        "        if False:\n            held = (",
        (TREC,),
        "readiness hides a revocation the store has not recorded",
    ),
    Mutant(
        "M178",
        S,
        "        revoked = _revoke_restored_clients(conn, clock())",
        "        revoked = 0",
        (TPER,),
        "a restored backup keeps its clients active (terminated credentials can return)",
    ),
    Mutant(
        "M179",
        RP,
        "(after != before or self.anchor_behind)",
        "(after != before)",
        (TRP, TPER),
        "an anchor that fell behind is not written again",
    ),
    Mutant(
        "M180",
        SV,
        "        if self._backend is not None and self._backend.anchor_behind:",
        "        if False:",
        (TPER,),
        "readiness hides an anchor behind the store",
    ),
    Mutant(
        "M181",
        RP,
        '    if rec.origin != origin:\n        return Logout("origin_mismatch", rec)',
        '    if False:\n        return Logout("origin_mismatch", rec)',
        (TRP, THTTP, TSV),
        "logout from another configured origin ends the session",
    ),
    Mutant(
        "M182",
        SV,
        '            if result.outcome == "origin_mismatch":\n'
        '                raise OriginRefusedError("origin_mismatch")',
        '            if False:\n                raise OriginRefusedError("origin_mismatch")',
        (THTTP, TSV),
        "a logout refused for its origin answers 204 and clears the legitimate client's cookie",
    ),
    Mutant(
        "M183",
        SV,
        '        self.state = "stopping"',
        "        pass",
        (TREC,),
        "new operations are accepted after the stop has begun",
    ),
    Mutant(
        "M184",
        SV,
        "        running = set(self._inflight)",
        "        running: set[asyncio.Future[Any]] = set()",
        (TREC,),
        "the stop does not wait for the operations in flight",
    ),
    Mutant(
        "M185",
        SV,
        '        if epoch != self._epoch:\n            raise AuthUnavailableError("stopped")',
        '        if False:\n            raise AuthUnavailableError("stopped")',
        (TREC,),
        "an operation finishing after the stop repopulates the memory",
    ),
    Mutant(
        "M186",
        SV,
        "        self._forget_everything()  # nothing of an earlier run survives into this one",
        "        pass",
        (TREC,),
        "a start keeps the access credentials, tickets and codes of the previous run",
    ),
    Mutant(
        "M187",
        SV,
        '                unfinished.append(f"authentication: {len(still)} operation(s) still running")',
        "                pass",
        (TREC,),
        "a stop that left operations running is reported as complete",
    ),
    Mutant(
        "M188",
        SV,
        "        if backend is not None and self._pending and not unfinished:",
        "        if False:",
        (TREC,),
        "the stop does not record a pending revocation although the store is available",
    ),
    Mutant(
        "M189",
        RP,
        "    if rec.generation >= policy.max_refresh_generations:",
        "    if False:",
        (TRP, TREC),
        "a refresh family grows without bound (stored digests unbounded)",
    ),
    Mutant(
        "M190",
        RP,
        "        update(auth_refresh_tokens)"
        '.where(auth_refresh_tokens.c.token_hash == presented).values(state="retired")',
        "        delete(auth_refresh_tokens).where(auth_refresh_tokens.c.token_hash == presented)",
        (TRP, TREC, TSV),
        "a rotated-out refresh digest is forgotten (its reuse is no longer detected)",
    ),
    Mutant(
        "M191",
        RP,
        "                    if self._pending - covered:\n                        self._hold_above(after)\n",
        "                    pass\n",
        (TRP, TREC),
        "recording one pending revocation lets the anchor fall to the database (another one loses its protection)",
    ),
    Mutant(
        "M192",
        RP,
        "            current = self.last_revision if self._committing is None else "
        "max(self.last_revision, self._committing)",
        "            current = self.last_revision",
        (TRP,),
        "a revocation failing during another transaction's commit is held against the revision before that commit",
    ),
    Mutant(
        "M193",
        RP,
        "                    if self.floor <= after and (after != before",
        "                    if (after != before",
        (TRP, TREC),
        "the anchor write after a commit lowers an anchor put ahead for a pending revocation",
    ),
    Mutant(
        "M194",
        SV,
        "        return self._backend is not None and self._backend.held",
        "        return self._backend is not None",
        (TREC,),
        "readiness claims a restart guarantee that the anchor does not give",
    ),
    Mutant(
        "M195",
        SV,
        "        backend.recorded(done)",
        "        backend.recorded(list(self._pending))",
        (TREC,),
        "a transaction acknowledges pending revocations it did not record",
    ),
    Mutant(
        "M196",
        RP,
        "            auth_refresh_tokens.c.generation < int(row.refresh_generation),",
        "            auth_refresh_tokens.c.generation < 0,",
        (TRP,),
        "an ended family keeps every digest until the purge (stored state grows with every rotation ever made)",
    ),
    Mutant(
        "M197",
        S,
        '        "DELETE FROM auth_refresh_tokens WHERE generation < "',
        '        "DELETE FROM auth_refresh_tokens WHERE 0 AND generation < "',
        (TS,),
        "a restored copy keeps every digest of the families the restore ends",
    ),
    Mutant(
        "M198",
        DSV,
        "        if not principal.access.allows_device(device_id):\n            raise self._refuse_access(",
        "        if False:\n            raise self._refuse_access(",
        (TDA,),
        "a device outside the credential's grant is served (object-level access)",
    ),
    Mutant(
        "M199",
        DSV,
        "        accessible = principal.access.devices\n",
        "        accessible = None\n",
        (TDA,),
        "the device list ignores the credential's device grant",
    ),
    Mutant(
        "M200",
        DSV,
        "            if row is not None and not principal.access.allows_device(row.device_id):\n"
        "                continue",
        "            if False:\n                continue",
        (TDA,),
        "discovery discloses a registered device the credential may not see",
    ),
    Mutant(
        "M201",
        DSV,
        "            if principal.access.devices is not None:\n",
        "            if False:\n",
        (TDA,),
        "a credential restricted to some devices registers a new one (outside its grant)",
    ),
    Mutant(
        "M202",
        DSV,
        "                if rec.request_digest != digest:\n",
        "                if False:\n",
        (TDA,),
        "an Idempotency-Key reused with another request replays the first result",
    ),
    Mutant(
        "M203",
        DSV,
        "            rec = await self._read(repo.idempotency, principal.client_id, operation_id, kd, now)",
        "            rec = await self._read(repo.idempotency, principal.client_id, 'other', kd, now)",
        (TDA,),
        "an Idempotency-Key is never found again (duplicates are executed twice)",
    ),
    Mutant(
        "M204",
        DSV,
        "        async with self._idem_locks.hold((principal.client_id, operation_id, kd)):",
        "        async with contextlib.nullcontext():",
        (TDA,),
        "concurrent requests with one key are not serialised (duplicate effects)",
    ),
    Mutant(
        "M205",
        DSV,
        "            expires = now + IDEMPOTENCY_WINDOW\n",
        "            expires = now + IDEMPOTENCY_WINDOW * 365\n",
        (TDA,),
        "idempotency records outlive their 24-hour window",
    ),
    Mutant(
        "M206",
        PDE,
        "                    idempotency_records.c.expires_at > iso(now),",
        "                    idempotency_records.c.expires_at > '',",
        (TDU, TDA),
        "an expired idempotency record still replays",
    ),
    Mutant(
        "M207",
        DSV,
        '                    withdrawn = await self._withdraw(current, "device_revoked")\n',
        "                    withdrawn = True\n",
        (TDA,),
        "revocation leaves the device connected",
    ),
    Mutant(
        "M208",
        PDE,
        "            if r.revoked_at is None:\n",
        "            if True:\n",
        (TDU,),
        "a repeated revocation rewrites the first revocation time",
    ),
    Mutant(
        "M209",
        GW,
        "        if reg.revoked:\n",
        "        if False:\n",
        (TDA,),
        "the gateway connects a revoked device when asked directly",
    ),
    Mutant(
        "M210",
        S,
        "                revoked=row.revoked_at is not None,",
        "                revoked=False,",
        (TDU, TDA),
        "the store reports a revoked device as active to the gateway",
    ),
    Mutant(
        "M211",
        DSV,
        "                if last is not None and self._mono() - last < MANUAL_CONNECT_COOLDOWN_S:",
        "                if False:",
        (TDA,),
        "manual connection requests bypass the cooldown",
    ),
    Mutant(
        "M212",
        DSV,
        "                if worker is not None and worker.finished_reason is None:\n"
        "                    state: ConnectionState",
        "                if False:\n                    state: ConnectionState",
        (TDA,),
        "a connection request interferes with a link the gateway already manages",
    ),
    Mutant(
        "M213",
        DSV,
        "    if report is not None and report.hardware_line in {line.value for line in NO_BATTERY_SENSE_LINES}:",
        "    if False:",
        (TDU,),
        "a battery value is reported for a board without a battery divider",
    ),
    Mutant(
        "M214",
        DSV,
        "    if not power.sensed or power.battery_state not in _BATTERY_MEASURED:",
        "    if not power.sensed:",
        (TDU,),
        "a battery value is reported for a not-fitted or unknown battery",
    ),
    Mutant(
        "M215",
        DSV,
        '    if hardware_line in NO_BATTERY_SENSE_LINES and "battery_voltage" in supported:',
        "    if False:",
        (TDU,),
        "the capability view presents battery sensing on the as-built board",
    ),
    Mutant(
        "M216",
        DLI,
        "        or value_boot != live_boot\n",
        "",
        (TDU, TDA),
        "a value of another boot is reported current",
    ),
    Mutant(
        "M217",
        DLI,
        "        or now_mono - received_mono > limit_s\n",
        "",
        (TDU, TDA),
        "an old value is reported current",
    ),
    Mutant(
        "M218",
        DLI,
        "        or live_boot is None\n",
        "",
        (TDU, TDA),
        "a value is reported current while no admitting link exists",
    ),
    Mutant(
        "M219",
        DCU,
        "    if not hmac.compare_digest(mac, hmac.new(key, body, hashlib.sha256).digest()[:_MAC_BYTES]):",
        "    if False:",
        (TDU, TDA),
        "a forged or altered cursor is accepted",
    ),
    Mutant(
        "M220",
        DCU,
        "    if version != CURSOR_VERSION or not hmac.compare_digest(cur_scope, scope):",
        "    if version != CURSOR_VERSION:",
        (TDU, TDA),
        "a cursor of another client or grant is accepted",
    ),
    Mutant(
        "M221",
        DCU,
        "    if cur_epoch != epoch or (now - _EPOCH).total_seconds() >= expires:",
        "    if cur_epoch != epoch:",
        (TDU, TDA),
        "an expired cursor is accepted",
    ),
    Mutant(
        "M222",
        DCU,
        '    return hashlib.sha256(f"devices-v1|{client_id}|{access}".encode()).digest()[:16]',
        '    return hashlib.sha256(f"devices-v1|{access}".encode()).digest()[:16]',
        (TDU, TDA),
        "cursors are not bound to the client",
    ),
    Mutant(
        "M223",
        DDI,
        "            if peer.name != ADVERTISED_NAME:\n",
        "            if False:\n",
        (TDA, TDU),
        "foreign advertisers are listed as AURALIS candidates",
    ),
    Mutant(
        "M224",
        DDI,
        "            if len(self._candidates) >= CANDIDATE_LIMIT:\n",
        "            if False:\n",
        (TDU,),
        "discovery lists an unbounded number of candidates",
    ),
    Mutant(
        "M225",
        DDI,
        "        if not self.scanning and self._candidates and self._mono() >= self._valid_until:",
        "        if False:",
        (TDU,),
        "discovery candidates never expire",
    ),
    Mutant(
        "M226",
        DDI,
        "        self._drop_all(expired=False)\n        self.scanning = True",
        "        self.scanning = True",
        (TDA,),
        "a new scan keeps the previous scan's candidates valid",
    ),
    Mutant(
        "M227",
        DDI,
        "        self._settle()\n        return bool(done)",
        "        return bool(done)",
        (TDU,),
        "a scan cancelled before it ran stays reported as scanning",
    ),
    Mutant(
        "M228",
        DMO,
        "    if any(unicodedata.category(c) in _REFUSED_CATEGORIES for c in text):",
        "    if False:",
        (TDU, TDA),
        "display names may carry control or invisible characters",
    ),
    Mutant(
        "M229",
        DFE,
        "    elif not facts.store_open:",
        "    elif False:",
        (TDU, TDA),
        "a feature is reported available although its store is not",
    ),
    Mutant(
        "M230",
        PDE,
        ".scalar_one() >= MAX_REGISTERED_DEVICES:",
        ".scalar_one() >= MAX_REGISTERED_DEVICES + 1000:",
        (TDU, TDA),
        "the device registry is unbounded",
    ),
    Mutant(
        "M231",
        DSV,
        "        session = await self._read(repo.open_session, row.pk, origins) if origins else None",
        "        session = await self._read(repo.open_session, row.pk, frozenset(DataOrigin))",
        (TDA,),
        "live and health views show values of an origin the credential may not read",
    ),
    Mutant(
        "M232",
        ADE,
        '    response.headers["Location"] = f"{PREFIX}/devices/{outcome.device.device_id}"\n',
        "",
        (TDA,),
        "a registration answers without the Location of the new device",
    ),
    Mutant(
        "M233",
        ADE,
        '    DeviceNotFoundError: (404, ErrorCode.DEVICE_NOT_FOUND, "No such device."),',
        '    DeviceNotFoundError: (403, ErrorCode.FORBIDDEN, "No such device."),',
        (TDA,),
        "an inaccessible device is distinguishable from an unknown one",
    ),
    Mutant(
        "M234",
        DSV,
        "        state = self.connection_state(row)\n        identity = self._live_identity(row)",
        "        identity = self._live_identity(row)\n        state = ConnectionState.STREAMING",
        (TDA,),
        "a device is reported streaming regardless of the gateway",
    ),
    Mutant(
        "M235",
        DSV,
        "                        if e.revoked:\n",
        "                        if False:\n",
        (TDA,),
        "registering a revoked device again is reported as an ordinary duplicate",
    ),
    Mutant(
        "M236",
        DSV,
        "        if obs is None or obs.session_id != session.session_id or obs.origin is not session.origin:",
        "        if obs is None:",
        (TDA,),
        "the live view shows a value of another recording session or origin",
    ),
    Mutant(
        "M237",
        PDE,
        "        q = q.order_by(devices.c.registered_at.desc(), devices.c.id.desc()).limit(limit)",
        "        q = q.order_by(devices.c.last_seen_at.desc(), devices.c.registered_at.desc(), devices.c.id.desc())"
        ".limit(limit)",
        (TDA,),
        "the device list is ordered by a key that changes while a client pages",
    ),
    Mutant(
        "M238",
        GW,
        "        received = self._receipt(arrived)\n",
        "        received = self._receipt(self.gw.monotonic())\n",
        (TFR,),
        "the receipt instant is taken after the gateway queue, not in the transport callback",
    ),
    Mutant(
        "M239",
        GW,
        ("        return arrived if self._held_since is None else min(arrived, self._held_since)\n"),
        "        return arrived\n",
        (TFR,),
        "records held during the compatibility check carry the instant of their release",
    ),
    Mutant(
        "M240",
        DLI,
        ("        received_mono is None\n        or limit_s is None\n"),
        "        limit_s is None\n",
        (TFR,),
        "a value without a receipt instant is reported current",
    ),
    Mutant(
        "M241",
        GW,
        "            received_mono=received_mono,\n",
        "            received_mono=self.gw.monotonic(),\n",
        (TFR,),
        "the receipt instant is taken when the gate emits, not when the transport delivered",
    ),
    Mutant(
        "M242",
        DSV,
        ("            if not force and (missing or (report and live_report is None and not read_report)):\n"),
        "            if False:\n",
        (TCO,),
        "a value the tracker forgot during the reads is shown without its stored fallback",
    ),
    Mutant(
        "M243",
        DSV,
        (
            "            open_gap = await self._read(repo.open_gap, session) if gap and sessi"
            "on is not None else None\n"
            "            if report and (force or self._live_report(row) is None):\n"
            "                stored_report, read_report = await self._read(repo.latest_report"
            ", row.pk), True\n"
            "            # ---- the observation point: no await below this line ----\n"
            "            tracked_inf = self._tracked(inf_table, row, session) if session is n"
            "ot None else None\n"
            "            tracked_status = self._tracked(status_table, row, session) if sessio"
            "n is not None else None\n"
            "            live_report = self._live_report(row) if report else None\n"
            "            missing = session is not None and (\n"
            "                (tracked_inf is None and not read_inf) or (tracked_status is Non"
            "e and not read_status)\n"
            "            )\n"
            "            if not force and (missing or (report and live_report is None and not"
            " read_report)):\n"
            '                self.counters.add("live_reads_repeated")\n'
            "                continue\n"
            "            inf_limit, status_limit = self._limits(row)\n"
            "            return _Observation(\n"
            "                session=session,\n"
            "                inference=(tracked_inf or _Value.stored(stored_inf)) if session "
            "is not None else _Value.none(),\n"
            "                status=(tracked_status or _Value.stored(stored_status)) if sessi"
            "on is not None else _Value.none(),\n"
            "                open_gap=open_gap,\n"
            "                report=live_report or stored_report,\n"
            "                state=self.connection_state(row),\n"
            "                live_boot=self._live_boot(row),\n"
        ),
        (
            "            early = (self.connection_state(row), self._live_boot(row))\n"
            "            open_gap = await self._read(repo.open_gap, session) if gap and sessi"
            "on is not None else None\n"
            "            if report and (force or self._live_report(row) is None):\n"
            "                stored_report, read_report = await self._read(repo.latest_report"
            ", row.pk), True\n"
            "            # ---- the observation point: no await below this line ----\n"
            "            tracked_inf = self._tracked(inf_table, row, session) if session is n"
            "ot None else None\n"
            "            tracked_status = self._tracked(status_table, row, session) if sessio"
            "n is not None else None\n"
            "            live_report = self._live_report(row) if report else None\n"
            "            missing = session is not None and (\n"
            "                (tracked_inf is None and not read_inf) or (tracked_status is Non"
            "e and not read_status)\n"
            "            )\n"
            "            if not force and (missing or (report and live_report is None and not"
            " read_report)):\n"
            '                self.counters.add("live_reads_repeated")\n'
            "                continue\n"
            "            inf_limit, status_limit = self._limits(row)\n"
            "            return _Observation(\n"
            "                session=session,\n"
            "                inference=(tracked_inf or _Value.stored(stored_inf)) if session "
            "is not None else _Value.none(),\n"
            "                status=(tracked_status or _Value.stored(stored_status)) if sessi"
            "on is not None else _Value.none(),\n"
            "                open_gap=open_gap,\n"
            "                report=live_report or stored_report,\n"
            "                state=early[0],\n"
            "                live_boot=early[1],\n"
        ),
        (TCO,),
        "the connection state and boot are read before the store reads, not at the observation point",
    ),
    Mutant(
        "M244",
        S,
        "            .values(reauthorisation_required_at=marker)\n",
        "            .values(reauthorisation_required_at=None)\n",
        (TRE,),
        "a restore leaves restored registrations trusted",
    ),
    Mutant(
        "M245",
        S,
        "        dropped = conn.execute(delete(idempotency_records)).rowcount\n",
        "        dropped = 0\n",
        (TRE,),
        "a restore keeps the backup's idempotency records",
    ),
    Mutant(
        "M246",
        S,
        (
            '        conn.execute("INSERT INTO storage_metadata (name, value) VALUES (?, ?)",'
            " (DEVICE_TRUST_RESET, iso(clock())))\n"
        ),
        "",
        (TRE,),
        "a restored copy is not marked for the device trust reset",
    ),
    Mutant(
        "M247",
        S,
        ("            .where(devices.c.revoked_at.is_(None), devices.c.reauthorisation_required_at.is_(None))\n"),
        "            .where(devices.c.reauthorisation_required_at.is_(None))\n",
        (TRE,),
        "the trust reset also marks revoked registrations",
    ),
    Mutant(
        "M248",
        GW,
        "        if reg.reauthorisation_required:\n",
        "        if False:\n",
        (TRE,),
        "the gateway connects a registration that needs reauthorisation",
    ),
    Mutant(
        "M249",
        PDE,
        "                and existing.reauthorisation_required_at is not None\n",
        "",
        (TRE,),
        "registering a trusted device again reauthorises it instead of answering already registered",
    ),
    Mutant(
        "M250",
        GW,
        ("        worker = self.workers.get(peer_ref)\n        if worker is None:\n            return True\n"),
        ("        worker = self.workers.pop(peer_ref, None)\n        if worker is None:\n            return True\n"),
        (TLC,),
        "a worker being withdrawn is forgotten before it has ended",
    ),
    Mutant(
        "M251",
        GW,
        "        if not self._running():\n",
        "        if False:\n",
        (TLC,),
        "a device whose registration was read while the gateway stopped is started",
    ),
    Mutant(
        "M252",
        GW,
        "        return sorted(unfinished)\n",
        "        return []\n",
        (TLC,),
        "a stop that had to cancel workers is reported clean",
    ),
    Mutant(
        "M253",
        GW,
        "        return [running[t] for t in pending]\n",
        "        return []\n",
        (TLC,),
        "a withdrawal that had to cancel its worker is reported as finished",
    ),
    Mutant(
        "M254",
        DSV,
        ("        if await self.gateway.remove_device(row.peer_ref, cause=cause, timeout_s=timeout):\n"),
        ("        if await self.gateway.remove_device(row.peer_ref, cause=cause, timeout_s=timeout) or True:\n"),
        (TLC,),
        "an unfinished withdrawal during revocation is not reported",
    ),
    Mutant(
        "M255",
        DSV,
        "            if rec is not None:\n",
        "            if False:\n",
        (TID,),
        "a repeat within the window executes the request again instead of replaying it",
    ),
    Mutant(
        "M256",
        PDE,
        "                    idempotency_records.c.expires_at > iso(now),\n",
        "                    idempotency_records.c.expires_at >= iso(now),\n",
        (TID,),
        "a record still replays at the instant its window ends",
    ),
    Mutant(
        "M257",
        DSV,
        "                cancelled = True\n",
        "                raise\n",
        (TCA,),
        "a cancelled request abandons its submitted write and releases its locks",
    ),
    Mutant(
        "M258",
        DSV,
        "    return row.reauthorisation_required and not row.revoked\n",
        "    return row.reauthorisation_required\n",
        (TRF,),
        "a revoked registration carrying a restore mark is reported as requiring reauthorisation",
    ),
    Mutant(
        "M259",
        DSV,
        "    return row.reauthorisation_required and not row.revoked\n",
        "    return False\n",
        (TRF,),
        "a registration a restore brought back is never reported as requiring reauthorisation",
    ),
    Mutant(
        "M260",
        DSV,
        "            reauthorisation_required=needs_reauthorisation(row),\n",
        "            reauthorisation_required=False,\n",
        (TRF,),
        "the device representation never reports the restore mark",
    ),
    Mutant(
        "M261",
        DSV,
        "                    reauthorisation_required=row is not None and needs_reauthorisation(row),\n",
        "                    reauthorisation_required=False,\n",
        (TRF,),
        "a discovery candidate never reports the restore mark of its registration",
    ),
    Mutant(
        "M262",
        DSV,
        "                    reauthorisation_required=row is not None and needs_reauthorisation(row),\n",
        "                    reauthorisation_required=row is not None and row.reauthorisation_required,\n",
        (TRF,),
        "a candidate of a revoked registration is offered the reauthorisation path",
    ),
    Mutant(
        "M263",
        DSV,
        "            reauthorisation_required=needs_reauthorisation(row),\n",
        "            reauthorisation_required=row.reauthorisation_required,\n",
        (TRF,),
        "the device representation reports the raw mark, ignoring revocation",
    ),
    Mutant(
        "M264",
        DSV,
        "            if row is not None and not principal.access.allows_device(row.device_id):\n",
        "            if row is not None and not principal.access.allows_device(row.device_id)"
        " and not needs_reauthorisation(row):\n",
        (TRF,),
        "discovery discloses an inaccessible registration that requires reauthorisation",
    ),
)


_SKIP = frozenset({".venv", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".hypothesis"})


def tree_digest() -> dict[str, str]:
    """Every path under the backend (directories included: an empty directory created by a test is a change too),
    with the SHA-256 of each file, plus ``git status`` of the backend directory."""
    out: dict[str, str] = {}
    for p in sorted(BACKEND.rglob("*")):
        rel = p.relative_to(BACKEND)
        if any(part in _SKIP or part.endswith(".egg-info") for part in rel.parts):
            continue
        out[rel.as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else "<dir>"
    # Fixed argv, git from PATH.
    status = subprocess.run(  # nosec B603, B607
        ["git", "status", "--porcelain=v1", "--untracked-files=all", "--", "."],  # noqa: S607 - git from PATH
        capture_output=True,
        text=True,
        cwd=BACKEND,
        check=False,
    )
    out["<git status>"] = hashlib.sha256(status.stdout.encode()).hexdigest()
    return out


def run_mutant(m: Mutant, workdir: Path) -> tuple[str, float, str]:
    copy = workdir / m.name
    shutil.copytree(SRC, copy / "src", ignore=shutil.ignore_patterns("__pycache__", "*.egg-info"))
    target = copy / "src" / PKG / m.file
    text = target.read_text(encoding="utf-8")
    if text.count(m.old) != 1:
        return "anchor_not_found", 0.0, f"expected the anchor once in {m.file}, found {text.count(m.old)}"
    mutated = text.replace(m.old, m.new)
    try:
        compile(mutated, str(target), "exec")
    except SyntaxError as e:
        return "invalid", 0.0, f"the mutated file does not compile: {e.msg}"
    target.write_text(mutated, encoding="utf-8", newline="\n")
    env = {**os.environ, "PYTHONPATH": str(copy / "src"), "PYTHONDONTWRITEBYTECODE": "1"}
    # Fixed argv, our own interpreter.
    probe = subprocess.run(  # nosec B603
        [sys.executable, "-c", f"import {PKG}, pathlib; print(pathlib.Path({PKG}.__file__).resolve())"],
        capture_output=True,
        text=True,
        env=env,
        cwd=BACKEND,
        check=False,
    )
    if Path(probe.stdout.strip()).resolve().parents[1] != (copy / "src").resolve():
        return "copy_not_imported", 0.0, probe.stdout.strip() or probe.stderr.strip()
    return _judge(m, env)


def _judge(m: Mutant, env: dict[str, str]) -> tuple[str, float, str]:
    """Run the mutant's tests against the copy and classify the result."""
    started = time.monotonic()
    # Fixed argv, our own interpreter.
    with subprocess.Popen(  # nosec B603
        [sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", *m.tests],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
        cwd=BACKEND,
    ) as proc:
        try:
            stdout, _ = proc.communicate(timeout=MUTANT_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            proc.communicate()
            return "timeout", time.monotonic() - started, f"no result within {MUTANT_TIMEOUT_S} s"
    elapsed = time.monotonic() - started
    last = (stdout.strip().splitlines() or [""])[-1]
    # pytest exit status: 0 all passed, 1 tests ran and some failed; anything else (2 interrupted or collection
    # error, 3 internal error, 4 usage error, 5 nothing collected) means the tests did not judge the mutant.
    if proc.returncode == 1 and (" failed" in last or " error" in last):
        return "killed", elapsed, last
    if proc.returncode == 0:
        return "survived", elapsed, last
    return "invalid", elapsed, f"pytest exit status {proc.returncode}: {last}"


def _kill_tree(proc: subprocess.Popen[str]) -> None:
    """Stop the test run and its children (on Windows a virtual environment's launcher starts a second
    interpreter, which ``kill`` alone would leave running)."""
    if os.name == "nt":
        # Fixed argv, system tool from PATH.
        subprocess.run(  # nosec B603, B607
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],  # noqa: S607 - system tool from PATH
            capture_output=True,
            check=False,
        )
    else:
        proc.kill()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("names", nargs="*", help="mutant names (default: all)")
    ap.add_argument("--list", action="store_true")
    a = ap.parse_args(argv)
    selected = [m for m in MUTANTS if not a.names or m.name in a.names]
    if a.list:
        for m in selected:
            print(f"{m.name}  {m.file:<22} {m.what}")
        return 0
    before = tree_digest()
    results = []
    with tempfile.TemporaryDirectory(prefix="auralis-backend-mutants-") as tmp:
        for m in selected:
            outcome, secs, detail = run_mutant(m, Path(tmp))
            results.append((m, outcome))
            print(f"{m.name}  {outcome:<18} {secs:6.1f} s  {m.what}  [{detail}]", flush=True)
    after = tree_digest()
    unchanged = before == after
    for path in sorted(set(before) ^ set(after) | {k for k in before.keys() & after.keys() if before[k] != after[k]}):
        print(f"working tree changed: {path}")
    killed = sum(o == "killed" for _, o in results)
    print(f"\n{killed}/{len(results)} mutants killed; working tree unchanged: {unchanged} ({len(before)} files hashed)")
    return 0 if unchanged and killed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
