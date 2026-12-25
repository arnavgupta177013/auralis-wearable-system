"""Controlled mutation check of the backend's fail-closed and integrity logic.

Each mutant disables one safety rule (compatibility policy, session gate, domain contract, redaction, network
exposure, encryption at rest, key binding, origin isolation, idempotency, cursor integrity, credential lifetime,
rotation and revocation, authorisation, browser and WebSocket protections, device access, revocation and live
freshness, ...). For every mutant
the tool copies ``src/`` (with the contract files beside it) into a temporary directory, applies the single textual
change there, and runs the tests that must catch it with ``PYTHONPATH`` pointing at the copy (verified per run).

Only a behavioural failure counts as a kill: the mutated file must still compile, and pytest must run the tests, report
a failed test in its result file, end with exit status 1 and print its summary. A mutant that does not compile, or that
stops pytest before or after the tests (collection or import error, interruption, a failure of pytest itself), or whose
only result is an error in a fixture, is reported as ``invalid`` and fails the check like a survivor - a broken run
proves nothing about the tests. The output of an invalid run is kept in the inventory (``--json``).
A test run that has not finished after ``MUTANT_TIMEOUT_S`` is stopped with its whole process tree and reported as
``timeout``, which also fails the check: a test that waits forever instead of failing does not catch the mutant. A
mutant that survives - the tests still pass - is a gap in the tests.

Every run has a temporary directory of its own (``TEMP`` and pytest's root): pytest removes stale directories of its
shared root when it ends, and two processes that remove the same one make it fail between the test's outcome and the
summary, because this project turns warnings into errors. Runs can therefore be made in parallel (``--jobs``).

``--control`` runs every distinct test selection against an unmutated copy instead: each must pass, or its failures say
nothing about a mutant.

The working tree is never edited: every path under the backend (with the SHA-256 of each file) and the repository's
``git status`` of the backend directory are recorded before and compared after; any difference fails the check.

    .venv\\Scripts\\python.exe tools\\mutation_check.py            # all mutants
    .venv\\Scripts\\python.exe tools\\mutation_check.py --list     # names only
    .venv\\Scripts\\python.exe tools\\mutation_check.py M03 M11    # selected mutants
    .venv\\Scripts\\python.exe tools\\mutation_check.py --jobs 6 --json results.json
    .venv\\Scripts\\python.exe tools\\mutation_check.py --control --jobs 6
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess  # nosec B404
import sys
import tempfile
import time
import xml.etree.ElementTree as ET  # nosec B405 - reads the result file of our own test run
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
SRC = BACKEND / "src"
PKG = "auralis_backend"
#: Upper bound of one mutant's test run; the slowest legitimate run takes well under a minute.
MUTANT_TIMEOUT_S = 300
FIXTURES = Path("documentation") / "system-architecture" / "telemetry"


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
SES, PSE, ASE = "sessions/service.py", "persistence/sessions.py", "api/sessions.py"
SMO, IDM = "contracts/session_models.py", "services/idempotency.py"
MIG = "persistence/migrations/versions/0004_session_history.py"
SNP, STL, RDS = "persistence/snapshots.py", "services/telemetry.py", "services/reads.py"
COL, LIFE = "collector.py", "tests/test_app_lifecycle.py::test_in_an_interpreter_of_its_own[{}]"
TSR, TAL, TST = (
    "tests/test_session_reads.py",
    "tests/test_annotation_limits.py",
    "tests/test_session_totals.py",
)
TQV, TDR = "tests/test_query_validation.py", "tests/test_device_reads.py"
TSH, TSA, TSP = (
    "tests/test_session_history.py",
    "tests/test_session_annotations.py",
    "tests/test_session_persistence.py",
)
ARU, ASV, CON = "analytics/rules.py", "analytics/service.py", "analytics/consent.py"
AAN, PAN = "api/analytics.py", "persistence/analytics.py"
MI5 = "persistence/migrations/versions/0005_session_analytics.py"
TAR, TSU, TTR = "tests/test_analytics_rules.py", "tests/test_session_analytics.py", "tests/test_trends.py"
TAC, TPA, TAW = (
    "tests/test_analytics_consent.py",
    "tests/test_analytics_persistence.py",
    "tests/test_analytics_lifecycle.py",
)
TAB = "tests/test_analytics_bounds.py"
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
        IDM,  # moved here from devices/service.py, unchanged
        "            cancelled = True\n",
        "            raise\n",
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
    Mutant(
        "M265",
        SES,
        "        if not (access.allows_device(session.device_id) and access.allows_origin(session.origin)):\n",
        "        if not access.allows_origin(session.origin):\n",
        (TSH + "::test_an_inaccessible_session_is_answered_exactly_like_an_unknown_one",),
        "a session of an inaccessible device is served",
    ),
    Mutant(
        "M266",
        SES,
        "        if not (access.allows_device(session.device_id) and access.allows_origin(session.origin)):\n",
        "        if not access.allows_device(session.device_id):\n",
        (TSH + "::test_an_inaccessible_session_is_answered_exactly_like_an_unknown_one",),
        "a session of an inaccessible origin is served",
    ),
    Mutant(
        "M267",
        PSE,
        "        if which.devices is not None:\n",
        "        if False:\n",
        (TSH + "::test_a_restricted_list_never_reveals_hidden_sessions_through_pages_or_filters",),
        "the session list ignores the device restriction",
    ),
    Mutant(
        "M268",
        SES,
        "devices = named if devices is None else named & devices",
        "devices = named",
        (TSH + "::test_a_restricted_list_never_reveals_hidden_sessions_through_pages_or_filters",),
        "naming a device in the filter bypasses the device restriction",
    ),
    Mutant(
        "M269",
        SES,
        "                    if not principal.access.allows_origin(origin):\n",
        "                    if False:\n",
        (TSH + "::test_a_principal_without_live_access_gets_an_empty_default_list",),
        "the session list ignores the origin restriction",
    ),
    Mutant(
        "M270",
        PSE,
        "q = select(recording_sessions).where(c.origin == which.origin.value)",
        "q = select(recording_sessions)",
        (TSH + "::test_origins_are_never_mixed_and_default_to_live",),
        "sessions of every origin are listed together",
    ),
    Mutant(
        "M271",
        SES,
        "query.origin or DataOrigin.DEVICE_LIVE",
        "query.origin or DataOrigin.SIMULATED",
        (TSH + "::test_origins_are_never_mixed_and_default_to_live",),
        "simulated sessions are listed by default",
    ),
    Mutant(
        "M272",
        PSE,
        "            c.recording_session_pk == session.pk,\n            # written",
        "            # written",
        (TSH + "::test_the_payloads_are_the_committed_ones",),
        "records of other sessions are listed",
    ),
    Mutant(
        "M273",
        PSE,
        ".where(gaps.c.recording_session_pk == session.pk)",
        ".where(gaps.c.id > 0)",
        (TSH + "::test_the_payloads_are_the_committed_ones",),
        "gaps of other sessions are listed",
    ),
    Mutant(
        "M274",
        PSE,
        "q = select(user_annotations).where(user_annotations.c.recording_session_pk == session.pk)",
        "q = select(user_annotations)",
        (TSA + "::test_an_annotation_belongs_to_its_session_only",),
        "annotations of other sessions are listed",
    ),
    Mutant(
        "M275",
        PSE,
        "                user_annotations.c.recording_session_pk == session.pk,\n",
        "",
        (TSP + "::test_an_annotation_is_found_only_under_its_own_session",),
        "an annotation is found under another session",
    ),
    Mutant(
        "M276",
        PSE,
        "or_(key > major, pk > last)",
        "key > major",
        (TSH + "::test_status_records_with_one_build_time_are_paged_by_their_row",),
        "records with equal order keys are lost at a page boundary",
    ),
    Mutant(
        "M277",
        PSE,
        "or_(c.first_received_at < started, c.id < last)",
        "c.first_received_at < started",
        (TSH + "::test_sessions_are_listed_newest_first_exactly_once_for_every_page_size",),
        "sessions with equal start times are lost at a page boundary",
    ),
    Mutant(
        "M278",
        PSE,
        "c.first_received_at.desc(), c.id.desc()",
        "c.first_received_at.desc(), c.id.asc()",
        (TSH + "::test_sessions_are_listed_newest_first_exactly_once_for_every_page_size",),
        "the session order contradicts its cursor on equal start times",
    ),
    Mutant(
        "M279",
        PSE,
        "q.order_by(order, c.id)",
        "q.order_by(c.id)",
        (TSH + "::test_status_records_with_one_build_time_are_paged_by_their_row",),
        "records are paged in arrival order against a device-time cursor",
    ),
    Mutant(
        "M280",
        PSE,
        "gaps.c.id > after[1]",
        "gaps.c.id >= after[1]",
        (TSH + "::test_pages_of_every_list_partition_it",),
        "the last gap of a page is repeated on the next",
    ),
    Mutant(
        "M281",
        PSE,
        "user_annotations.c.id > after[1]",
        "user_annotations.c.id >= after[1]",
        (TSA + "::test_annotations_are_paged_in_creation_order",),
        "the last annotation of a page is repeated on the next",
    ),
    Mutant(
        "M282",
        SES,
        "                if len(rows) > limit:\n                    rows = rows[:limit]\n                    last",
        "                if len(rows) >= limit:\n                    rows = rows[:limit]\n                    last",
        (TSH + "::test_sessions_are_listed_newest_first_exactly_once_for_every_page_size",),
        "the last full page of sessions announces a further page",
    ),
    Mutant(
        "M283",
        SES,
        "                if len(rows) > limit:\n                    rows = rows[:limit]\n              "
        "      next_cursor",
        "                if len(rows) >= limit:\n                    rows = rows[:limit]\n             "
        "       next_cursor",
        (TSH + "::test_pages_of_every_list_partition_it",),
        "the last full page of records announces a further page",
    ),
    Mutant(
        "M284",
        SES,
        '"client": principal.client_id,\n        "devices"',
        '"devices"',
        (TSH + "::test_a_cursor_belongs_to_one_client_and_its_access",),
        "a cursor of another client is accepted",
    ),
    Mutant(
        "M285",
        SES,
        '"devices": None if access.devices is None else sorted(access.devices),',
        '"devices": None,',
        (TSH + "::test_a_cursor_belongs_to_one_client_and_its_access",),
        "a cursor outlives a change of the device access",
    ),
    Mutant(
        "M286",
        SES,
        '"origins": sorted(o.value for o in access.origins),',
        '"origins": [],',
        (TSH + "::test_a_cursor_belongs_to_one_client_and_its_access",),
        "a cursor outlives a change of the origin access",
    ),
    Mutant(
        "M287",
        SES,
        '        "session": session_id,\n        "filters"',
        '        "filters"',
        (TSH + "::test_a_cursor_is_valid_only_for_the_list_it_came_from",),
        "a cursor of another session is accepted",
    ),
    Mutant(
        "M288",
        SES,
        '        "filters": filters,\n',
        "",
        (TSH + "::test_a_cursor_is_valid_only_for_the_list_it_came_from",),
        "a cursor of another filter is accepted",
    ),
    Mutant(
        "M289",
        SES,
        '        "operation": operation_id,\n        "client"',
        '        "client"',
        (TSH + "::test_a_cursor_is_valid_only_for_the_list_it_came_from",),
        "a cursor of another list is accepted",
    ),
    Mutant(
        "M290",
        SES,
        'filters={"state": state, "kind": event_kind}',
        'filters={"kind": event_kind}',
        (TSH + "::test_a_cursor_is_valid_only_for_the_list_it_came_from",),
        "a cursor of an unfiltered window list is accepted with a state filter",
    ),
    Mutant(
        "M291",
        SES,
        'filters={"state": state, "kind": event_kind}',
        'filters={"state": state}',
        (TSH + "::test_a_cursor_is_valid_only_for_the_list_it_came_from",),
        "a cursor of an unfiltered event list is accepted with a kind filter",
    ),
    Mutant(
        "M292",
        SES,
        '                "device_id": query.device_id,\n',
        "",
        (TSH + "::test_a_cursor_is_valid_only_for_the_list_it_came_from",),
        "a cursor of the whole session list is accepted with a device filter",
    ),
    Mutant(
        "M293",
        SES,
        "                    epoch = repo.cursor_epoch(conn)\n                    after = None\n       "
        "             if cursor is not None:\n                        try:\n                           "
        " after",
        "                    epoch = 1\n                    after = None\n                    if cursor"
        " is not None:\n                        try:\n                            after",
        (TSH + "::test_a_cursor_expires_after_a_day_and_with_the_cursor_epoch",),
        "a record cursor survives a restore",
    ),
    Mutant(
        "M294",
        SES,
        "                    epoch = repo.cursor_epoch(conn)\n                    after = None\n       "
        "             if cursor is not None:\n                        try:\n                           "
        " position",
        "                    epoch = 1\n                    after = None\n                    if cursor"
        " is not None:\n                        try:\n                            position",
        (TSH + "::test_a_cursor_expires_after_a_day_and_with_the_cursor_epoch",),
        "a session cursor survives a restore",
    ),
    Mutant(
        "M295",
        PSE,
        ">= iso(which.started_after)",
        "> iso(which.started_after)",
        (TSH + "::test_sessions_are_filtered_by_device_and_half_open_interval",),
        "a session starting at the lower bound is lost",
    ),
    Mutant(
        "M296",
        PSE,
        "< iso(which.started_before)",
        "<= iso(which.started_before)",
        (TSH + "::test_sessions_are_filtered_by_device_and_half_open_interval",),
        "a session starting at the upper bound is repeated",
    ),
    Mutant(
        "M297",
        ASE,
        "if started_after is not None and started_before is not None and started_after >= started_before:",
        "if False:",
        (TSH + "::test_invalid_filters_are_refused_without_echoing_them",),
        "an inverted date range is answered with an empty page",
    ),
    Mutant(
        "M298",
        ASE,
        "if started_after is not None and started_before is not None and started_after >= started_before:",
        "if started_after is not None and started_before is not None and started_after > started_before:",
        (TSH + "::test_invalid_filters_are_refused_without_echoing_them",),
        "an empty date range is accepted",
    ),
    Mutant(
        "M299",
        SEC,
        "    if not several.keys() >= set(names):\n",
        "    if False:\n",
        (TSH + "::test_invalid_filters_are_refused_without_echoing_them",),
        "a misspelt filter is ignored",
    ),
    Mutant(
        "M300",
        SEC,
        "    if len(single) != len(set(single)):\n",
        "    if False:\n",
        (TSH + "::test_invalid_filters_are_refused_without_echoing_them",),
        "a repeated filter is resolved silently",
    ),
    Mutant(
        "M301",
        SEC,
        '"msg": "Unknown query parameter"',
        '"msg": f"Unknown query parameter {names}"',
        (TSH + "::test_invalid_filters_are_refused_without_echoing_them",),
        "an unknown parameter is echoed",
    ),
    Mutant(
        "M302",
        PSE,
        "        if state is not None:\n",
        "        if False:\n",
        (TSH + "::test_a_withheld_value_is_null_never_zero",),
        "the state filter is ignored",
    ),
    Mutant(
        "M303",
        ASE,
        'state: Annotated[Literal["valid", "withheld", "not_ready"] | None, Query()]',
        "state: Annotated[str | None, Query()]",
        (TSH + "::test_a_withheld_value_is_null_never_zero",),
        "an invalid inference state is answered with an empty page",
    ),
    Mutant(
        "M304",
        PSE,
        "        if event_kind is not None:\n",
        "        if False:\n",
        (TSH + "::test_events_are_filtered_by_kind",),
        "the event kind filter is ignored",
    ),
    Mutant(
        "M305",
        PSE,
        "            *_after(order, c.id, after),\n",
        "            *_after(order, c.id, after),\n            c.is_conflict.is_(False),\n",
        (TSH + "::test_a_conflicting_redelivery_is_listed_beside_the_record_and_not_counted_twice",),
        "a conflicting re-delivery is hidden",
    ),
    Mutant(
        "M306",
        PSE,
        "c.device_time_unwrapped_ms if kind",
        "c.device_built_ms if kind",
        (TSH + "::test_status_order_follows_the_device_clock_across_its_wraparound",),
        "status records are out of order after the device clock wraps",
    ),
    Mutant(
        "M307",
        S,
        " and gap.record_type is RecordType.INFERENCE and gap.records_missing",
        " and gap.records_missing",
        (TSP + "::test_ingestion_keeps_the_totals",),
        "missing events are counted as missing windows",
    ),
    Mutant(
        "M308",
        S,
        "frozenset({GapKind.DEVICE_REPORTED_MISSED, GapKind.INFERENCE_SEQUENCE_GAP})",
        "frozenset({GapKind.DEVICE_REPORTED_MISSED})",
        (TSH + "::test_coverage_counts_what_was_received_and_what_was_reported_missing",),
        "windows lost on the link are not reported missing",
    ),
    Mutant(
        "M309",
        S,
        "func.coalesce(c.unobserved_ms, 0) + gap.device_duration_ms",
        "gap.device_duration_ms",
        (TSP + "::test_ingestion_keeps_the_totals",),
        "only the last unobserved duration is kept",
    ),
    Mutant(
        "M310",
        S,
        "isinstance(rec, InferenceWindowRecord) and conflict_of is None:",
        "isinstance(rec, InferenceWindowRecord):",
        (TSH + "::test_a_conflicting_redelivery_is_listed_beside_the_record_and_not_counted_twice",),
        "a conflicting re-delivery is counted as a further window",
    ),
    Mutant(
        "M311",
        S,
        "        if age < HALF_U32:\n            end",
        "        if True:\n            end",
        (TSP + "::test_ingestion_keeps_the_totals",),
        "a window from the future extends the covered span",
    ),
    Mutant(
        "M312",
        SES,
        " / WINDOW_STEP_MS) + 1",
        " / WINDOW_STEP_MS)",
        (TSH + "::test_coverage_counts_what_was_received_and_what_was_reported_missing",),
        "the expected windows exclude the first",
    ),
    Mutant(
        "M313",
        SES,
        "row.windows_valid / observed if observed else None",
        "row.windows_valid / observed if observed else 0.0",
        (TSH + "::test_sessions_without_windows_and_an_empty_history",),
        "a session without windows reports a valid fraction of zero",
    ),
    Mutant(
        "M314",
        SES,
        "unobserved_ms=row.unobserved_ms",
        "unobserved_ms=row.unobserved_ms or 0",
        (TSH + "::test_sessions_without_windows_and_an_empty_history",),
        "an unknown unobserved duration is reported as zero",
    ),
    Mutant(
        "M315",
        SES,
        'r.state != "closed" and not s.device_revoked',
        'r.state != "closed"',
        (TSH + "::test_a_revoked_device_keeps_its_history_but_its_session_is_not_open",),
        "the session of a revoked device is reported open",
    ),
    Mutant(
        "M316",
        PSE,
        "links.c.connection.distinct()",
        "links.c.connection",
        (TSP + "::test_connections_are_counted_once_each_including_one_shared_by_two_boots",),
        "a connection is counted once per link",
    ),
    Mutant(
        "M317",
        PSE,
        "max(1, n.get(r.id, 0))",
        "n.get(r.id, 0)",
        (TSP + "::test_connections_are_counted_once_each_including_one_shared_by_two_boots",),
        "a session without a stored connection reports none",
    ),
    Mutant(
        "M318",
        MIG,
        " AND is_conflict = 0",
        "",
        (TSP + "::test_upgrading_a_populated_store_fills_in_exactly_what_ingestion_would_have_kept",),
        "the migration counts conflicting re-deliveries as windows",
    ),
    Mutant(
        "M319",
        MIG,
        " & 4294967295 AS age",
        " AS age",
        (TSP + "::test_upgrading_a_populated_store_fills_in_exactly_what_ingestion_would_have_kept",),
        "the migration places a window from the future",
    ),
    Mutant(
        "M320",
        MIG,
        "kind IN ('device_reported_missed', 'inference_sequence_gap')",
        "kind IN ('device_reported_missed')",
        (TSP + "::test_upgrading_a_populated_store_fills_in_exactly_what_ingestion_would_have_kept",),
        "the migration omits windows lost on the link",
    ),
    Mutant(
        "M321",
        MIG,
        "        AND record_type = 'inference' AND kind",
        "        AND kind",
        (TSP + "::test_upgrading_a_populated_store_fills_in_exactly_what_ingestion_would_have_kept",),
        "the migration counts missing events as missing windows",
    ),
    Mutant(
        "M322",
        SMO,
        "    if not value.strip():\n",
        "    if False:\n",
        (TSA + "::test_invalid_annotations_are_refused_and_not_echoed",),
        "a blank annotation is stored",
    ),
    Mutant(
        "M323",
        SMO,
        "    if any(unicodedata",
        "    if False and any(unicodedata",
        (TSA + "::test_invalid_annotations_are_refused_and_not_echoed",),
        "control characters are stored in an annotation",
    ),
    Mutant(
        "M324",
        SMO,
        "ANNOTATION_TEXT_MAX: Final = 500",
        "ANNOTATION_TEXT_MAX: Final = 5000",
        (TSA + "::test_invalid_annotations_are_refused_and_not_echoed",),
        "an over-long annotation is not refused as invalid",
    ),
    Mutant(
        "M325",
        SMO,
        "    if not isinstance(text, str) or _UTC_TIMESTAMP.fullmatch(text) is None:\n",
        "    if False:\n",
        (TSA + "::test_invalid_annotations_are_refused_and_not_echoed",),
        "a number or an offset is accepted as a timestamp",
    ),
    Mutant(
        "M326",
        SES,
        "occurred_at=body.occurred_at,",
        "occurred_at=body.occurred_at or self._utc(),",
        (TSA + "::test_an_annotation_is_created_with_server_assigned_identity_and_listed",),
        "an unstated time is filled in with the creation time",
    ),
    Mutant(
        "M327",
        SES,
        "            created_at=self._utc(),\n",
        "            created_at=body.occurred_at or self._utc(),\n",
        (TSA + "::test_an_annotation_is_created_with_server_assigned_identity_and_listed",),
        "the stated time replaces the creation time",
    ),
    Mutant(
        "M328",
        SES,
        "if rec.request_digest != digest:",
        "if False:",
        (TSA + "::test_a_key_is_bound_to_its_content_and_session",),
        "a key reused with other content answers the first annotation",
    ),
    Mutant(
        "M329",
        SES,
        'request_digest(op, {"session_id": session_id}, ',
        "request_digest(op, {}, ",
        (TSA + "::test_a_key_is_bound_to_its_content_and_session",),
        "a key is not bound to the session",
    ),
    Mutant(
        "M330",
        PSE,
        "            DeviceRepository.record_idempotency(conn, idem, annotation.annotation_id,"
        " annotation.created_at)\n",
        "",
        (TSA + "::test_a_retry_answers_the_same_annotation_once",),
        "a retry creates a second annotation",
    ),
    Mutant(
        "M331",
        PSE,
        "            DeviceRepository.record_idempotency(conn, idem, annotation.annotation_id,"
        " annotation.created_at)\n",
        "            conn.commit()\n            DeviceRepository.record_idempotency(conn, idem,"
        " annotation.annotation_id, annotation.created_at)\n",
        (TSA + "::test_the_annotation_and_its_idempotency_record_commit_together",),
        "the annotation commits without its idempotency record",
    ),
    Mutant(
        "M332",
        SES,
        "now + IDEMPOTENCY_WINDOW)",
        "now + 2 * IDEMPOTENCY_WINDOW)",
        (TSA + "::test_the_replay_window_is_24_hours",),
        "an annotation key replays after its window",
    ),
    Mutant(
        "M333",
        SES,
        "self._idem_locks.hold((principal.client_id, op, kd))",
        "self._idem_locks.hold(object())",
        (TSA + "::test_concurrent_identical_requests_create_one_annotation",),
        "concurrent retries are not serialised",
    ),
    Mutant(
        "M334",
        SES,
        "                    return self._find(repo, conn, principal, session_id, op)\n",
        "                    return repo.find(conn, session_id)\n",
        (TSA + "::test_a_replay_is_answered_after_the_access_checks",),
        "a replay is answered without the access checks",
    ),
    Mutant(
        "M335",
        SES,
        "                if annotation is None:",
        "                if False:",
        (TSA + "::test_a_session_deleted_between_the_checks_and_the_write_or_replay_is_not_found",),
        "a replay after its session was deleted fails or answers nothing",
    ),
    Mutant(
        "M336",
        PSE,
        "        self.store.check_optional_capacity()\n",
        "",
        (TSA + "::test_a_full_store_refuses_annotations_but_still_answers_replays_and_reads",),
        "annotations grow a full store",
    ),
    Mutant(
        "M337",
        SES,
        "await owned_write(\n                    ingestion, on_cancelled, repo.create_annotation,",
        "await ingestion.call_writer(\n                    repo.create_annotation,",
        (TSA + "::test_a_cancelled_request_still_owns_its_write_and_a_retry_replays",),
        "a cancelled annotation request abandons its submitted write",
    ),
    Mutant(
        "M338",
        SES,
        "            if failure is not None and not isinstance(failure, AnnotationLimitError",
        "            if False and not isinstance(failure, AnnotationLimitError",
        (TSA + "::test_a_cancelled_write_that_fails_is_counted_and_leaves_nothing",),
        "a failed write of a cancelled request leaves no trace",
    ),
    Mutant(
        "M339",
        SES,
        "        self._idle.clear()\n",
        "",
        (TSA + "::test_stopping_drains_running_requests_and_refuses_new_ones",),
        "a shutdown does not wait for running annotations",
    ),
    Mutant(
        "M340",
        SES,
        "        if self._closed:\n            self.counters",
        "        if False:\n            self.counters",
        (TSA + "::test_stopping_drains_running_requests_and_refuses_new_ones",),
        "a stopping service accepts requests",
    ),
    Mutant(
        "M341",
        S,
        'annotations_deleted=counts["annotations"],',
        "annotations_deleted=0,",
        (TSP + "::test_retention_deletes_annotations_with_their_session_only_and_audits_them",),
        "the deletion audit omits the annotations",
    ),
    Mutant(
        "M342",
        S,
        "user_annotations.delete().where(user_annotations.c.recording_session_pk == s.id)",
        "user_annotations.delete()",
        (TSP + "::test_retention_deletes_annotations_with_their_session_only_and_audits_them",),
        "retention deletes the annotations of other sessions",
    ),
    Mutant(
        "M343",
        SES,
        "OperationalEvent.ANNOTATION_CREATED, category=body.category",
        "OperationalEvent.ANNOTATION_CREATED, category=body.text",
        (TSA + "::test_annotation_text_and_keys_reach_neither_the_log_nor_errors_nor_metadata_nor_the_disk",),
        "annotation text is logged",
    ),
    Mutant(
        "M344",
        IDM,
        'return hashlib.sha256(_KEY_DOMAIN + key.encode("ascii")).hexdigest()',
        "return key",
        (TSA + "::test_annotation_text_and_keys_reach_neither_the_log_nor_errors_nor_metadata_nor_the_disk",),
        "the idempotency key itself is stored",
    ),
    Mutant(
        "M345",
        SES,
        "if self._in_flight == 0 and not self._reads:",
        "if self._in_flight == 0:",
        (TSR + "::test_shutdown_waits_for_the_worker_of_a_cancelled_read",),
        "a shutdown does not wait for the worker of a cancelled read",
    ),
    Mutant(
        "M346",
        RDS,
        "        if work in self._held:\n            self._held[work] = True\n",
        "        if work in self._held:\n            pass\n",
        (TSR,),
        "an unfinished read is not reported by a shutdown",
    ),
    Mutant(
        "M347",
        RDS,
        "                return  # cancelled while it waited for a worker\n",
        "                pass\n",
        (TSR,),
        "a read cancelled before it started runs all the same",
    ),
    Mutant(
        "M348",
        SES,
        '        self.counters.add("reads_completed_after_cancellation")\n',
        "",
        (TSR,),
        "the end of an abandoned read is not counted",
    ),
    Mutant(
        "M349",
        SES,
        "        if failure is not None and not isinstance(failure, SessionHistoryError):",
        "        if False:",
        (TSR,),
        "the failure of an abandoned read leaves no trace",
    ),
    Mutant(
        "M350",
        S,
        "        if self.stop_reading():\n            raise StorageError",
        "        if self.stop_reading() < 0:\n            raise StorageError",
        (TSR + "::test_closing_a_store_with_an_open_snapshot_is_refused",),
        "the store closes under an open read snapshot",
    ),
    Mutant(
        "M351",
        SNP,
        "            if self._refusing:\n",
        "            if False:\n",
        (TSR + "::test_the_store_is_not_closed_under_a_read_that_outlived_the_shutdown",),
        "a read may begin while the store closes",
    ),
    Mutant(
        "M352",
        SNP,
        "            self._active += 1\n",
        "            self._active += 0\n",
        (TSR + "::test_closing_a_store_with_an_open_snapshot_is_refused",),
        "open read snapshots are not counted",
    ),
    Mutant(
        "M353",
        SNP,
        "                driver.interrupt()\n",
        "                pass\n",
        (TSR + "::test_a_statement_that_outlives_the_shutdown_is_interrupted",),
        "a running statement is not interrupted at shutdown",
    ),
    Mutant(
        "M354",
        STL,
        'reason="readers_active")\n                unfinished.append("persistence")\n',
        'reason="readers_active")\n',
        (TSR,),
        "a store left open under a read is not reported",
    ),
    Mutant(
        "M355",
        PSE,
        ">= limits.max_annotations_per_session",
        "> limits.max_annotations_per_session",
        (TAL + "::test_a_session_holds_exactly_its_limit_and_other_sessions_are_unaffected",),
        "a session holds one annotation more than its limit",
    ),
    Mutant(
        "M356",
        PSE,
        "select(func.count()).where(user_annotations.c.recording_session_pk == session.pk)",
        "select(func.count()).select_from(user_annotations)",
        (TAL + "::test_a_session_holds_exactly_its_limit_and_other_sessions_are_unaffected",),
        "the session limit counts the annotations of every session",
    ),
    Mutant(
        "M357",
        PSE,
        "if self.annotation_bytes(conn) > limits.max_annotation_bytes:",
        "if self.annotation_bytes(conn) >= limits.max_annotation_bytes:",
        (TAL + "::test_the_storage_allocation_is_exact_to_the_charged_byte",),
        "the last annotation that fits the allocation is refused",
    ),
    Mutant(
        "M358",
        PSE,
        "if self.annotation_bytes(conn) > limits.max_annotation_bytes:",
        "if self.annotation_bytes(conn) > limits.max_annotation_bytes + 1:",
        (TAL + "::test_the_storage_allocation_is_exact_to_the_charged_byte",),
        "the allocation is exceeded by a byte",
    ),
    Mutant(
        "M359",
        MIG,
        "+ 400 + length(CAST(NEW.text AS BLOB)) * 21 / 10",
        "+ 400 + length(NEW.text) * 21 / 10",
        (TAL + "::test_the_storage_allocation_is_exact_to_the_charged_byte",),
        "wide characters are charged as one byte",
    ),
    Mutant(
        "M360",
        MIG,
        "- 400 - length(CAST(OLD.text AS BLOB)) * 21 / 10",
        "- 400",
        (TAL + "::test_retention_returns_the_annotations_but_orphaned_replay_evidence_stays_charged_until_purged",),
        "retention does not return the charge of the text",
    ),
    Mutant(
        "M361",
        MIG,
        "charged_bytes = charged_bytes + 1024;",
        "charged_bytes = charged_bytes;",
        (TAL + "::test_the_storage_allocation_is_exact_to_the_charged_byte",),
        "replay evidence is not charged",
    ),
    Mutant(
        "M362",
        MIG,
        "SET charged_bytes = charged_bytes - 1024;",
        "SET charged_bytes = charged_bytes;",
        (TAL + "::test_retention_returns_the_annotations_but_orphaned_replay_evidence_stays_charged_until_purged",),
        "purged replay evidence stays charged",
    ),
    Mutant(
        "M363",
        MIG,
        "WHEN NEW.operation_id = 'create_session_annotation' BEGIN",
        "WHEN 1 BEGIN",
        (TAL + "::test_the_records_of_other_operations_are_not_charged",),
        "device operations use up the annotation allocation",
    ),
    Mutant(
        "M364",
        S,
        "self.config.max_database_bytes - reserve:",
        "self.config.max_database_bytes:",
        (TAL + "::test_annotations_are_refused_while_there_is_still_room_for_telemetry",),
        "annotations take the last of the database size from telemetry",
    ),
    Mutant(
        "M365",
        S,
        "self.config.min_free_bytes + reserve:",
        "self.config.min_free_bytes:",
        (TAL + "::test_annotations_are_refused_while_there_is_still_room_for_telemetry",),
        "annotations take the last of the disk from telemetry",
    ),
    Mutant(
        "M366",
        SES,
        "            async with self._annotation_turn:\n",
        "            if True:\n",
        (TAL + "::test_a_burst_of_annotations_puts_one_write_at_a_time_in_front_of_telemetry",),
        "a burst of annotations queues in front of telemetry",
    ),
    Mutant(
        "M367",
        SES,
        " and not isinstance(failure, AnnotationLimitError | CapacityExceededError)",
        "",
        (TAL + "::test_a_cancelled_write_that_is_refused_is_not_a_storage_failure",),
        "a refused annotation is counted as a storage failure",
    ),
    Mutant(
        "M368",
        ASE,
        "return ApiError(409, ErrorCode(e.reason)",
        "return ApiError(429, ErrorCode(e.reason)",
        (TAL + "::test_at_a_limit_replays_conflicts_and_reads_are_answered_and_telemetry_continues",),
        "a used-up limit is answered like a rate limit",
    ),
    Mutant(
        "M369",
        S,
        "min(sess.first_window_ms, end)",
        "sess.first_window_ms",
        (TST + "::test_the_totals_equal_the_stored_records_after_every_step",),
        "a late window before the first does not extend the span",
    ),
    Mutant(
        "M370",
        S,
        "max(sess.last_window_ms, end)",
        "end",
        (TST + "::test_the_totals_equal_the_stored_records_after_every_step",),
        "a late window shortens the span",
    ),
    Mutant(
        "M371",
        S,
        "        if age < HALF_U32:\n            end",
        "        if True:\n            end",
        (TST + "::test_the_totals_equal_the_stored_records_after_every_step",),
        "a window that ends after its message was built extends the span",
    ),
    Mutant(
        "M372",
        S,
        "c.windows_missing + gap.records_missing",
        "gap.records_missing",
        (TST + "::test_the_totals_equal_the_stored_records_after_every_step",),
        "only the last loss is counted",
    ),
    Mutant(
        "M373",
        S,
        "gap.kind in MISSING_WINDOW_KINDS and gap.record_type is RecordType.INFERENCE",
        "gap.record_type is RecordType.INFERENCE",
        (TST + "::test_the_totals_equal_the_stored_records_after_every_step",),
        "a loss inside the gateway is reported as missed by the device",
    ),
    Mutant(
        "M374",
        S,
        "gap.kind in MISSING_WINDOW_KINDS and gap.record_type is RecordType.INFERENCE",
        "gap.kind in MISSING_WINDOW_KINDS",
        (TST + "::test_the_totals_equal_the_stored_records_after_every_step",),
        "missing events are counted as windows",
    ),
    Mutant(
        "M375",
        S,
        "gap.kind is GapKind.DISCONNECTED_INTERVAL and gap.device_duration_ms is not None",
        "gap.kind is GapKind.DISCONNECTED_INTERVAL and gap.device_duration_ms",
        (TST + "::test_the_totals_equal_the_stored_records_after_every_step",),
        "a reported duration of zero is left unknown",
    ),
    Mutant(
        "M376",
        S,
        "            return (wraps - 1) * U32 + t, wraps, last\n",
        "            return wraps * U32 + t, wraps, last\n",
        (TST + "::test_the_totals_equal_the_stored_records_after_every_step",),
        "a record from before a clock wraparound is placed a lap later",
    ),
    Mutant(
        "M377",
        MIG,
        "min(CASE WHEN age < 2147483648 THEN device_time_unwrapped_ms - age END)",
        "min(device_time_unwrapped_ms)",
        (TST + "::test_the_totals_equal_the_stored_records_after_every_step",),
        "the migration starts the span at the build time",
    ),
    Mutant(
        "M378",
        COL,
        "        gc.freeze()\n",
        "",
        (LIFE.format("a_dedicated_application_holds_and_releases_its_startup_objects"),),
        "every full collection visits what the start-up created",
    ),
    Mutant(
        "M379",
        COL,
        "                gc.unfreeze()\n",
        "                pass\n",
        (LIFE.format("a_dedicated_application_holds_and_releases_its_startup_objects"),),
        "an application that has stopped keeps its memory from the collector",
    ),
    Mutant(
        "M380",
        COL,
        "        gc.collect()  # what is garbage already must not become permanent\n",
        "",
        (LIFE.format("a_dedicated_application_holds_and_releases_its_startup_objects"),),
        "garbage from before the start is never freed",
    ),
    Mutant(
        "M381",
        "app.py",
        "startup_objects_permanent(lifespan) if dedicated_process else lifespan",
        "startup_objects_permanent(lifespan)",
        (LIFE.format("an_ordinary_application_uses_the_collector_like_any_code"),),
        "every application changes the collector of its interpreter",
    ),
    Mutant(
        "M382",
        "__main__.py",
        ", dedicated_process=True)",
        ")",
        ("tests/test_app_lifecycle.py::test_serve_keeps_its_startup_objects_permanent_and_says_so",),
        "the deployed server runs without the optimisation that is measured",
    ),
    Mutant(
        "M383",
        COL,
        "        if gc.get_freeze_count():\n",
        "        if False:\n",
        (LIFE.format("objects_frozen_before_a_dedicated_application"),),
        "a generation frozen by the caller is extended and then released",
    ),
    Mutant(
        "M384",
        COL,
        "        if not gc.isenabled():\n",
        "        if False:\n",
        (LIFE.format("collection_disabled_before_a_dedicated_application"),),
        "a collection is forced on a caller that has switched them off",
    ),
    Mutant(
        "M385",
        COL,
        "        if not _HOLDER.acquire(blocking=False):\n",
        "        if not _HOLDER.acquire(blocking=False) and False:\n",
        (LIFE.format("only_one_of_many_simultaneous_claims_succeeds"),),
        "two applications hold the generation at the same time",
    ),
    Mutant(
        "M386",
        COL,
        "            self.release()\n            return Claim.REFUSED_FROZEN\n",
        "            return Claim.REFUSED_FROZEN\n",
        (LIFE.format("a_refused_application_does_not_block_the_next"),),
        "an application that was refused blocks the others while it runs",
    ),
    Mutant(
        "M387",
        COL,
        "            _HOLDER.release()\n",
        "            pass\n",
        (LIFE.format("an_exception_in_the_running_application"),),
        "after the first application no other can use the collector",
    ),
    Mutant(
        "M388",
        COL,
        "        with StartupObjects() as startup:\n            async with lifespan(app):\n",
        "        async with lifespan(app):\n            with StartupObjects() as startup:\n",
        (LIFE.format("a_shutdown_that_fails"),),
        "the objects are released while the application is still stopping",
    ),
    Mutant(
        "M389",
        COL,
        "        self.release()\n\n    def claim",
        "        if kind is None:\n            self.release()\n\n    def claim",
        (LIFE.format("cancelled_while_running"),),
        "a cancelled application leaves its objects frozen",
    ),
    Mutant(
        "M390",
        COL,
        "            if frozen and gc.get_freeze_count() > frozen:",
        "            if False:",
        (LIFE.format("what_another_caller_froze_meanwhile_is_not_released"),),
        "what another caller froze meanwhile is released",
    ),
    Mutant(
        "M391",
        COL,
        "        if not self._holding:\n            return\n",
        "",
        (LIFE.format("a_dedicated_application_inside_another"),),
        "a refused application gives away the right of the holder",
    ),
    Mutant(
        "M392",
        SEC,
        "    if errors:\n        raise RequestValidationError(errors)\n",
        "    if False:\n        raise RequestValidationError(errors)\n",
        (TQV + "::test_an_invalid_query_has_no_effect_and_the_valid_request_still_succeeds[get_device]",),
        "an invalid query of a device operation is ignored",
    ),
    Mutant(
        "M393",
        SEC,
        "        p.alias: field_annotation",
        "        p.name: field_annotation",
        (TQV + "::test_aliases_and_declared_lists_are_honoured",),
        "a parameter is known by its name in the code, not the published one",
    ),
    Mutant(
        "M394",
        SEC,
        "if not several.get(name)]",
        "if True]",
        (TQV + "::test_aliases_and_declared_lists_are_honoured",),
        "a parameter declared as a list may be given once only",
    ),
    Mutant(
        "M395",
        SEC,
        "    if len(single) != len(set(single)):\n",
        "    if len(set(single)) < len({i for i in request.query_params.multi_items() if i[0] in single}):\n",
        (TQV + "::test_an_invalid_query_has_no_effect_and_the_valid_request_still_succeeds[list_devices]",),
        "a parameter given twice with the same value is accepted",
    ),
    Mutant(
        "M396",
        SEC,
        "    if not several.keys() >= set(names):\n",
        "    if not several.keys() >= {name.lower() for name in names}:\n",
        (TQV + "::test_an_invalid_query_has_no_effect_and_the_valid_request_still_succeeds[list_devices]",),
        "the case of a parameter name is ignored, and so is the parameter",
    ),
    Mutant(
        "M397",
        SEC,
        '"msg": "Query parameter given twice"',
        '"msg": f"Query parameter given twice {names}"',
        (TQV + "::test_an_invalid_query_has_no_effect_and_the_valid_request_still_succeeds[end_session]",),
        "a repeated parameter is echoed",
    ),
    Mutant(
        "M398",
        SEC,
        "    if not dependant.dependencies or dependant.dependencies[-1].call is not known_parameters:\n",
        "    if known_parameters not in [d.call for d in dependant.dependencies]:\n",
        (TQV + "::test_a_route_without_the_check_or_with_it_too_early_stops_the_start",),
        "the query may be validated before the caller is authorised",
    ),
    Mutant(
        "M399",
        SEC,
        "    if not dependant.dependencies or dependant.dependencies[-1].call is not known_parameters:\n",
        "    if False:\n",
        (TQV + "::test_a_public_route_without_the_check_stops_the_start",),
        "a route may be added without query validation",
    ),
    Mutant(
        "M400",
        SEC,
        "    if {id(p) for p in read} != {id(p) for p in dependant.query_params}:\n",
        "    if False:\n",
        (TQV + "::test_parameters_the_check_would_not_see_stop_the_start",),
        "published parameters may be declared where the validation refuses them",
    ),
    Mutant(
        "M401",
        ADE,
        '    principal: Annotated[Principal, Depends(authorized("update_device"))],\n    _known: KnownParameters,\n',
        '    principal: Annotated[Principal, Depends(authorized("update_device"))],\n',
        (TQV + "::test_an_invalid_query_has_no_effect_and_the_valid_request_still_succeeds[update_device]",),
        "one device operation is not validated",
    ),
    Mutant(
        "M402",
        AA,
        "request: Request, origin: BrowserJson, _known: KnownParameters, body: EnrolmentCodeRequest",
        "request: Request, _known: KnownParameters, origin: BrowserJson, body: EnrolmentCodeRequest",
        (TQV + "::test_the_browser_protections_are_decided_before_the_query[request_enrolment_code]",),
        "the query of a bootstrap operation is validated before its origin",
    ),
    Mutant(
        "M403",
        SEC,
        "        return principal\n\n    setattr(",
        "        service.issue_ticket(principal)\n        return principal\n\n    setattr(",
        (TQV + "::test_an_invalid_query_has_no_effect_and_the_valid_request_still_succeeds[create_realtime_ticket]",),
        "a ticket is issued before the query is validated",
    ),
    Mutant(
        "M404",
        AA,
        "    return browser_origin(request, json_body=False)\n",
        "    origin = browser_origin(request, json_body=False)\n"
        "    _throttle(request, RateClass.REFRESH)\n"
        "    return origin\n",
        (TQV + "::test_an_invalid_query_of_a_bootstrap_operation_is_refused_like_an_invalid_body[refresh_session]",),
        "an invalid query spends the shared allowance of a bootstrap operation",
    ),
    Mutant(
        "M405",
        DSV,
        "        if self._viewers == 0 and not self._reads:\n",
        "        if self._viewers == 0:\n",
        (TDR + "::test_a_shutdown_waits_for_an_abandoned_worker_and_refuses_every_new_operation",),
        "a shutdown does not wait for the worker of a cancelled device read",
    ),
    Mutant(
        "M406",
        RDS,
        "            self._held[work] = True\n",
        "            del self._held[work]\n",
        (TDR + "::test_a_read_cancelled_inside_its_snapshot_is_held_until_its_worker_ends",),
        "a read is released when its caller is cancelled",
    ),
    Mutant(
        "M407",
        RDS,
        "            self._on_abandoned(work.result()[1])\n",
        "            self._on_abandoned(None)\n",
        (TDR + "::test_a_failure_nobody_waits_for_is_counted_and_logged_without_its_message",),
        "the failure of an abandoned device read is lost",
    ),
    Mutant(
        "M408",
        RDS,
        "        else:  # it ended in the same turn of the loop\n            self._observe(work)\n",
        "",
        (TDR + "::test_a_cancellation_that_races_the_end_of_the_worker_observes_it_once",),
        "a read that ends as its caller is cancelled is not observed",
    ),
    Mutant(
        "M409",
        RDS,
        "            if not work.cancel():\n",
        "            if work.cancel() and False:\n",
        (TDR + "::test_a_worker_that_runs_although_its_submission_failed_is_still_owned",),
        "a worker whose submission failed runs unowned",
    ),
    Mutant(
        "M410",
        DSV,
        "            if self._reads.abandoned:\n",
        "            if False:\n",
        (TDR + "::test_a_read_cancelled_after_its_database_work_is_held_until_its_worker_ends",),
        "a shutdown does not name an unfinished device read",
    ),
    Mutant(
        "M411",
        DSV,
        '            if self._viewers and "device_operations" not in unfinished:\n',
        "            if False:\n",
        (TDR + "::test_a_reading_request_that_is_still_running_is_an_unfinished_operation",),
        "a shutdown does not name a request that is still reading",
    ),
    Mutant(
        "M412",
        DSV,
        "asyncio.wait_for(event.wait(), max(0.0, deadline - asyncio.get_running_loop().time()))",
        "asyncio.wait_for(event.wait(), None)",
        (TDR + "::test_repeated_cancellation_neither_releases_nor_counts_the_worker_twice",),
        "a shutdown waits for a hanging read beyond its deadline",
    ),
    Mutant(
        "M413",
        DSV,
        "        if not await _set_by(self._idle, deadline):\n",
        "        if not (await _set_by(self._idle, deadline) and await _set_by(self._unread, deadline)):\n",
        (TDR + "::test_a_hanging_read_takes_no_time_from_discovery_and_the_gateway",),
        "a hanging read uses up the time of the gateway",
    ),
    Mutant(
        "M414",
        DSV,
        "        self._admit()\n        self._viewers += 1\n",
        "        self._viewers += 1\n",
        (TDR + "::test_a_shutdown_waits_for_an_abandoned_worker_and_refuses_every_new_operation",),
        "a stopping service accepts new reads",
    ),
    Mutant(
        "M415",
        DSV,
        "        self._unread.clear()\n        try:\n            return await self._reads.run",
        "        try:\n            return await self._reads.run",
        (TDR + "::test_the_read_of_a_cancelled_write_request_is_owned_and_nothing_is_written",),
        "the read of a cancelled write request is not waited for",
    ),
    Mutant(
        "M416",
        STL,
        "            if not await self._reads_ended(self.store):\n",
        "            if await self._reads_ended(self.store) and False:\n",
        (TDR + "::test_the_store_stays_open_under_an_abandoned_snapshot",),
        "the store is closed under the snapshot of a device read",
    ),
    # ------------------------------------------------------------------------------- session analytics and trends
    Mutant(
        "M417",
        ARU,
        "    return positive / valid if valid else None\n",
        "    return positive / valid if valid else 0.0\n",
        (TAR + "::test_a_share_of_nothing_is_null_and_not_zero",),
        "a share without a denominator is zero",
    ),
    Mutant(
        "M418",
        ASV,
        "rules.fraction(positive, windows.valid)",
        "rules.fraction(positive, windows.observed)",
        (TSU + "::test_the_summary_states_every_number_with_its_denominator",),
        "the share of a session is of observed windows",
    ),
    Mutant(
        "M419",
        ASV,
        "rules.fraction(n.positive, n.valid)",
        "rules.fraction(n.positive, n.valid + n.withheld + n.not_ready)",
        (TTR + "::test_a_day_counts_its_windows_by_state_and_only_valid_ones_are_the_denominator",),
        "the share of a bucket is of observed windows",
    ),
    Mutant(
        "M420",
        ASV,
        "        positive = sum(run.windows for run in runs)\n",
        "        positive = len(runs)\n",
        (TSU + "::test_the_summary_states_every_number_with_its_denominator",),
        "episodes are counted as positive windows",
    ),
    Mutant(
        "M421",
        ARU,
        "        elif seq != last + 1:\n",
        "        elif seq > last + 2:\n",
        (TAR + "::test_runs_are_maximal_and_never_bridge_a_missing_sequence_number",),
        "an episode bridges a missing window",
    ),
    Mutant(
        "M422",
        ARU,
        "        elif seq != last + 1:\n",
        "        elif False:\n",
        (TSU + "::test_an_episode_is_an_unbroken_run_of_positive_windows",),
        "episodes have no boundary",
    ),
    Mutant(
        "M423",
        ARU,
        '    "withheld": "withheld_window",\n',
        '    "withheld": "none",\n',
        (TAR + "::test_what_follows_the_last_positive_window_ends_the_episode",),
        "a withheld window ends an episode as a negative one",
    ),
    Mutant(
        "M424",
        ARU,
        '    return "data_gap" if after.later_window else "session_end"\n',
        '    return "session_end"\n',
        (TSU + "::test_an_episode_never_continues_over_windows_nobody_received",),
        "a gap is presented as the end of the session",
    ),
    Mutant(
        "M425",
        ARU,
        "    if first.earliest is not None and first.earliest <= last.latest:\n",
        "    if first.earliest is not None:\n",
        (TAR + "::test_bounds_that_a_clock_step_put_in_the_wrong_order_claim_no_lower_bound",),
        "bounds of an episode in the wrong order",
    ),
    Mutant(
        "M426",
        ARU,
        "    return TimeEstimate(earliest=None, latest=max(first.latest, last.latest), "
        "method=METHOD_UPPER_BOUND_ONLY)\n",
        "    return TimeEstimate(earliest=first.latest, latest=max(first.latest, last.latest), method=first.method)\n",
        (TAR + "::test_an_episode_without_a_lower_bound_claims_none",),
        "a lower bound nobody derived",
    ),
    Mutant(
        "M427",
        ARU,
        "                counts[i] += windows\n",
        "                counts[i] += 1\n",
        (TAR + "::test_reasons_are_counted_per_window_most_frequent_first_and_ties_in_device_order",),
        "reasons counted per combination, not per window",
    ),
    Mutant(
        "M428",
        ARU,
        "    return (end - _TICK - _ORIGIN) // step - (start - _ORIGIN) // step + 1\n",
        "    return (end - _ORIGIN) // step - (start - _ORIGIN) // step + 1\n",
        (TAR + "::test_an_end_on_a_boundary_opens_no_further_bucket",),
        "an end on a boundary counts a bucket too many",
    ),
    Mutant(
        "M429",
        ARU,
        "        rest = step - (start - _ORIGIN) % step\n",
        "        rest = step\n",
        (TAR + "::test_buckets_are_aligned_to_utc_and_cut_at_the_requested_bounds",),
        "buckets start at the requested time, not at UTC hours or days",
    ),
    Mutant(
        "M430",
        ARU,
        "        stop = start + rest if rest < end - start else end\n",
        "        stop = start + rest\n",
        (TAR + "::test_buckets_partition_the_range",),
        "the last bucket exceeds the requested range",
    ),
    Mutant(
        "M431",
        ARU,
        "_ORIGIN: Final = datetime.min.replace(tzinfo=UTC)\n",
        "_ORIGIN: Final = datetime.min.replace(tzinfo=UTC) + timedelta(hours=5, minutes=30)\n",
        (TAR + "::test_a_leap_day_is_a_day_of_its_own",),
        "days of a local time zone instead of UTC",
    ),
    Mutant(
        "M432",
        AAN,
        "bucket_count(start, end, bucket) > MAX_BUCKETS",
        "bucket_count(start, end, bucket) > MAX_BUCKETS + 1",
        (TTR + "::test_at_most_366_buckets_are_answered_and_one_more_is_refused_before_any_work",),
        "one bucket more than the contract allows",
    ),
    Mutant(
        "M433",
        AAN,
        "    if start >= end:\n",
        "    if False:\n",
        (TTR + "::test_a_request_that_is_not_valid_is_refused_and_not_repeated",),
        "an empty or inverted range is accepted",
    ),
    Mutant(
        "M434",
        PAN,
        "                records.c.received_at < part.c.stop,\n",
        "                records.c.received_at <= part.c.stop,\n",
        (TTR + "::test_a_range_cut_inside_an_hour_is_half_open_there_too",),
        "the end of a bucket is included",
    ),
    Mutant(
        "M435",
        PAN,
        "                records.c.received_at >= part.c.start,\n",
        "",
        (TTR + "::test_partial_first_and_last_buckets_state_and_count_only_what_was_asked_for",),
        "a bucket has no lower bound",
    ),
    Mutant(
        "M436",
        PAN,
        "                records.c.received_at >= part.c.start,\n",
        "                records.c.received_at > part.c.start,\n",
        (TTR + "::test_a_range_cut_inside_an_hour_is_half_open_there_too",),
        "the start of a bucket is excluded",
    ),
    Mutant(
        "M437",
        PAN,
        ".where(devices.c.device_id == device_id, s.c.origin == origin.value)",
        ".where(s.c.origin == origin.value)",
        (TTR + "::test_sessions_boots_and_overlaps_add_up_and_other_devices_do_not",),
        "a trend counts every device",
    ),
    Mutant(
        "M438",
        PAN,
        ".where(devices.c.device_id == device_id, s.c.origin == origin.value)",
        ".where(devices.c.device_id == device_id)",
        (TTR + "::test_a_trend_holds_the_records_of_the_origin_it_names_and_of_no_other",),
        "synthetic records in the trend of a device",
    ),
    Mutant(
        "M439",
        PAN,
        "counts = (h.c.windows_valid, h.c.windows_withheld, h.c.windows_not_ready, h.c.windows_positive)",
        "counts = (h.c.windows_valid + h.c.windows_not_ready, h.c.windows_withheld, "
        "literal_column('0'), h.c.windows_positive)",
        (TTR + "::test_a_day_counts_its_windows_by_state_and_only_valid_ones_are_the_denominator",),
        "windows that are not ready counted as valid",
    ),
    Mutant(
        "M440",
        PAN,
        "counts = (h.c.windows_valid, h.c.windows_withheld, h.c.windows_not_ready, h.c.windows_positive)",
        "counts = (h.c.windows_valid + h.c.windows_withheld, literal_column('0'), "
        "h.c.windows_not_ready, h.c.windows_positive)",
        (TTR + "::test_a_day_counts_its_windows_by_state_and_only_valid_ones_are_the_denominator",),
        "withheld windows counted as negative",
    ),
    Mutant(
        "M441",
        PAN,
        '_COUNTS: Final = records.c.is_conflict == literal_column("0")\n',
        '_COUNTS: Final = records.c.is_conflict >= literal_column("0")\n',
        (
            TTR + "::test_repeated_and_conflicting_deliveries_are_counted_once",
            TSU + "::test_a_conflicting_redelivery_is_disclosed_and_the_first_delivery_counts",
        ),
        "conflicting deliveries are counted",
    ),
    Mutant(
        "M442",
        PAN,
        "                records.c.recording_session_pk == session_pk,\n"
        "                _IS_WINDOW,\n"
        "                _COUNTS,\n"
        '                records.c.inference_state == "valid",\n',
        "                _IS_WINDOW,\n"
        "                _COUNTS,\n"
        '                records.c.inference_state == "valid",\n',
        (TSU + "::test_episodes_never_cross_a_boot_a_generation_or_a_device",),
        "episodes across sessions",
    ),
    Mutant(
        "M443",
        PAN,
        '                literal_column("1") == _SMOOTHED_ALERT,\n            )\n',
        '                literal_column("0") == _SMOOTHED_ALERT,\n            )\n',
        (TSU + "::test_an_episode_is_an_unbroken_run_of_positive_windows",),
        "negative windows form the episodes",
    ),
    Mutant(
        "M444",
        PAN,
        'literal_column("+device_seq")',
        'literal_column("received_at")',
        (TSU + "::test_a_late_window_closes_the_gap_it_belongs_to",),
        "windows taken in the order of their receipt",
    ),
    Mutant(
        "M445",
        PAN,
        "        return max(conn.execute(q).scalar_one() or 0 for q in evidence)\n",
        "        return conn.execute(evidence[0]).scalar_one() or 0\n",
        (TSU + "::test_a_loss_the_device_reported_ends_the_last_episode_before_a_later_window_arrives",),
        "a loss the device reported is not evidence of later windows",
    ),
    Mutant(
        "M446",
        PAN,
        'edge(func.min).label("first")',
        'func.substr(s.c.first_received_at, 1, 13).label("first")',
        (TTR + "::test_a_gateway_clock_set_back_hides_no_window",),
        "windows before the first receipt after a clock step are left out",
    ),
    Mutant(
        "M447",
        PAN,
        "session.c.first < part.c.stop)",
        "session.c.first >= part.c.start)",
        (TTR + "::test_partial_first_and_last_buckets_state_and_count_only_what_was_asked_for",),
        "a session that began before the range is left out",
    ),
    Mutant(
        "M448",
        ASV,
        '            return "granted" if self.consent.status() == GRANTED else "consent_required"\n',
        '            return "granted" if self.consent.status() else "consent_required"\n',
        (TAC + "::test_anything_but_granted_refuses",),
        "any answer of the authority is consent",
    ),
    Mutant(
        "M449",
        ASV,
        '            return "consent_unavailable"\n\n',
        '            return "granted"\n\n',
        (TAC + "::test_an_authority_that_fails_refuses_without_detail",),
        "a failing authority is consent",
    ),
    Mutant(
        "M450",
        CON,
        '        return "not_asked"\n',
        '        return "granted"\n',
        (TAC + "::test_an_application_as_it_is_served_refuses_analytics_and_nothing_else",),
        "the absence of a record is consent",
    ),
    Mutant(
        "M451",
        ASV,
        '        op = "get_session_analytics"\n        self._require_consent(principal, op)\n',
        '        op = "get_session_analytics"\n',
        (TAC + "::test_a_refusal_for_consent_says_nothing_about_what_is_stored",),
        "a session is looked up before consent",
    ),
    Mutant(
        "M452",
        ASV,
        '        op = "get_trends"\n        self._require_consent(principal, op)\n',
        '        op = "get_trends"\n',
        (TAW + "::test_consent_is_asked_before_the_store_and_again_with_the_result",),
        "a trend is computed before consent",
    ),
    Mutant(
        "M453",
        ASV,
        '        self._require_consent(principal, op)\n        self.counters.add("session_summaries")\n',
        '        self.counters.add("session_summaries")\n',
        (TAC + "::test_a_withdrawal_while_the_summary_is_computed_withholds_it",),
        "a summary is returned after a withdrawal",
    ),
    Mutant(
        "M454",
        ASV,
        '        self._require_consent(principal, op)\n        self.counters.add("trend_queries")\n',
        '        self.counters.add("trend_queries")\n',
        (TAC + "::test_a_withdrawal_while_the_summary_is_computed_withholds_it",),
        "a trend is returned after a withdrawal",
    ),
    Mutant(
        "M455",
        ASV,
        "            if not (principal.access.allows_device(query.device_id) and "
        "principal.access.allows_origin(query.origin)):\n",
        "            if not principal.access.allows_origin(query.origin):\n",
        (TTR + "::test_a_device_the_principal_may_not_see_is_answered_like_an_unknown_one",),
        "a trend of an inaccessible device",
    ),
    Mutant(
        "M456",
        ASV,
        "            if not (principal.access.allows_device(query.device_id) and "
        "principal.access.allows_origin(query.origin)):\n",
        "            if not principal.access.allows_device(query.device_id):\n",
        (TTR + "::test_a_device_the_principal_may_not_see_is_answered_like_an_unknown_one",),
        "a trend of an inaccessible origin",
    ),
    Mutant(
        "M457",
        ASV,
        "            session = self.sessions.visible_session(conn, principal, session_id, op)\n"
        "            return self._summarise(conn, session.pk, gone)\n",
        "            session = self.sessions._repository().find(conn, session_id) or (\n"
        "                self.sessions.visible_session(conn, principal, session_id, op)\n"
        "            )\n"
        "            return self._summarise(conn, session.pk, gone)\n",
        (TAC + "::test_consent_does_not_widen_what_a_principal_may_see",),
        "the summary of a session of an inaccessible device or origin",
    ),
    Mutant(
        "M458",
        SES,
        "                return await self._read(read, ended)\n",
        "                return await asyncio.to_thread(read)\n",
        (TAW + "::test_a_cancelled_request_ends_at_once_and_its_worker_is_waited_for",),
        "nobody owns the worker of a cancelled analytics request",
    ),
    Mutant(
        "M459",
        SES,
        "                    with repo.snapshot() as conn:\n"
        "                        result = query(conn)\n"
        "                    return render(result)\n",
        "                    with repo.snapshot() as conn:\n                        return render(query(conn))\n",
        (TAW + "::test_a_cancelled_request_ends_at_once_and_its_worker_is_waited_for",),
        "the snapshot stays open while the answer is built",
    ),
    Mutant(
        "M460",
        ASV,
        "        intervals = rules.trend_buckets(query.start, query.end, query.bucket)\n",
        '        intervals = rules.trend_buckets(query.start, query.end, "day")\n',
        (TTR + "::test_the_bucket_is_a_day_unless_an_hour_is_asked_for",),
        "the bucket asked for is ignored",
    ),
    Mutant(
        "M461",
        AAN,
        "    _known: KnownParameters,\n    device_id:",
        "    device_id:",
        (TQV,),
        "unknown query parameters of a trend are ignored",
    ),
    Mutant(
        "M462",
        AAN,
        "device_id: Annotated[str, Query(pattern=DEVICE_ID_PATTERN)]",
        "device_id: Annotated[str, Query()]",
        (TTR + "::test_a_request_that_is_not_valid_is_refused_and_not_repeated",),
        "a malformed device identifier is accepted",
    ),
    Mutant(
        "M463",
        DFE,
        "or facts.analytics_consent else",
        "or True else",
        (TAC + "::test_an_application_as_it_is_served_refuses_analytics_and_nothing_else",),
        "analytics advertised as available without consent",
    ),
    Mutant(
        "M464",
        ASV,
        "                conflicts=self.repo.conflicts(conn, pk),\n",
        "                conflicts=0,\n",
        (TSU + "::test_a_conflicting_redelivery_is_disclosed_and_the_first_delivery_counts",),
        "conflicting deliveries are not disclosed",
    ),
    Mutant(
        "M465",
        MI5,
        "WHERE inference_state = 'withheld' AND is_conflict = 0",
        "WHERE inference_state = 'withheld'",
        ("tests/test_persistence_migrations.py",),
        "the migrated index differs from the documented one",
    ),
    Mutant(
        "M466",
        PAN,
        '                func.instr(records.c.payload_json, "calibration") > 0,\n'
        '                kind == "calibration",\n',
        "",
        (TSU + "::test_every_calibration_outcome_is_counted_under_its_own_name",),
        "every event is a calibration",
    ),
    Mutant(
        "M467",
        PAN,
        "h.c.hour < part.c.stop)",
        "h.c.hour <= part.c.stop)",
        (TTR + "::test_a_window_on_a_boundary_belongs_to_the_bucket_that_starts_there",),
        "the hour after a bucket is counted in it",
    ),
    Mutant(
        "M468",
        PAN,
        "h.c.hour >= part.c.start,",
        "h.c.hour > part.c.start,",
        (TTR + "::test_a_window_on_a_boundary_belongs_to_the_bucket_that_starts_there",),
        "the first hour of a bucket is not counted",
    ),
    Mutant(
        "M469",
        MI5,
        "WHEN NEW.record_type = 'inference' AND NEW.is_conflict = 0 BEGIN",
        "WHEN NEW.record_type = 'inference' BEGIN",
        (TTR + "::test_repeated_and_conflicting_deliveries_are_counted_once",),
        "conflicting deliveries are counted by the hour",
    ),
    Mutant(
        "M470",
        MI5,
        "windows_valid = windows_valid + excluded.windows_valid",
        "windows_valid = max(windows_valid, excluded.windows_valid)",
        (TTR + "::test_a_day_counts_its_windows_by_state_and_only_valid_ones_are_the_denominator",),
        "the count of an hour stays what its first window made it",
    ),
    Mutant(
        "M471",
        MI5,
        "FROM records WHERE record_type = 'inference' AND is_conflict = 0 GROUP BY 1, 2",
        "FROM records WHERE record_type = 'none' GROUP BY 1, 2",
        (TPA + "::test_upgrading_a_populated_store_adds_the_indexes_and_changes_no_row",),
        "windows stored before the upgrade are not counted",
    ),
    Mutant(
        "M472",
        MI5,
        "FROM records WHERE record_type = 'inference' AND is_conflict = 0 GROUP BY 1, 2",
        "FROM records WHERE record_type = 'inference' GROUP BY 1, 2",
        (TPA + "::test_upgrading_a_populated_store_adds_the_indexes_and_changes_no_row",),
        "the upgrade counts conflicting deliveries",
    ),
    Mutant(
        "M473",
        MI5,
        ",\n    CONSTRAINT fk_window_hours_recording_session_pk_recording_sessions FOREIGN KEY(recording_session_pk)\n"
        "        REFERENCES recording_sessions (id) ON DELETE CASCADE\n",
        "\n",
        (TPA + "::test_the_hour_counts_follow_the_records_through_everything_that_changes_them",),
        "the hours of a deleted session stay",
    ),
    Mutant(
        "M474",
        PAN,
        "        if ends:\n",
        "        if ends and not hours:\n",
        (TTR + "::test_a_range_cut_inside_an_hour_is_half_open_there_too",),
        "the cut ends of a range are not counted",
    ),
    Mutant(
        "M475",
        PAN,
        "devices.c.id == s.c.device_pk, devices.c.device_id == device_id))",
        "devices.c.id == s.c.device_pk))",
        ("tests/test_analytics_oracle.py::test_generated_histories_are_summarised_as_the_ledger_says",),
        "the cut ends of a range count every device",
    ),
    Mutant(
        "M476",
        PAN,
        "part.join(s, s.c.origin == origin.value)",
        'part.join(s, s.c.origin != "")',
        (TTR + "::test_a_range_cut_inside_an_hour_is_half_open_there_too",),
        "synthetic records in the cut ends of a range",
    ),
    Mutant(
        "M477",
        ARU,
        "    first, last = start + to_next, end - (end - _ORIGIN) % hour\n",
        "    first, last = start - (start - _ORIGIN) % hour, end - (end - _ORIGIN) % hour\n",
        (TAR + "::test_a_range_is_its_whole_hours_and_what_is_left_at_its_ends",),
        "the whole of a cut hour is counted",
    ),
    Mutant(
        "M478",
        MI5,
        "json_extract(NEW.payload_json, '$.window.decision.smoothed_alert') IS 1",
        "json_extract(NEW.payload_json, '$.window.decision.window_alert') IS 1",
        (TPA + "::test_the_hour_counts_follow_the_records_through_everything_that_changes_them",),
        "positive hours by the alert before smoothing",
    ),
    Mutant(
        "M479",
        PAN,
        "t.valid + negative + positive, t.withheld",
        "t.valid + negative, t.withheld",
        ("tests/test_analytics_oracle.py::test_generated_histories_are_summarised_as_the_ledger_says",),
        "positive windows at a cut end are not valid ones",
    ),
    Mutant(
        "M480",
        "persistence/schema.py",
        "$.window.decision.smoothed_alert",
        "$.window.decision.window_alert",
        (TSU + "::test_the_smoothed_decision_counts_and_not_that_of_the_window_alone",),
        "episodes of the decision of single windows",
    ),
    Mutant(
        "M481",
        "persistence/store.py",
        "        if e.code != KEY_REJECTED:\n            raise\n        raise StorageError(",
        "        if e.code:\n            raise\n        raise StorageError(",
        ("tests/test_persistence_store.py::test_a_damaged_copy_fails_verification",),
        "damage that is found on opening a copy is not reported as a failed verification",
    ),
    Mutant(
        "M482",
        ASV,
        "self.repo.windows_in(conn, query.device_id, query.origin, intervals)",
        "self.repo.windows_in(conn, query.device_id, DataOrigin.DEVICE_LIVE, intervals)",
        (TTR + "::test_a_trend_holds_the_records_of_the_origin_it_names_and_of_no_other",),
        "a trend of the wrong origin",
    ),
    Mutant(
        "M483",
        ASV,
        "principal.access.allows_origin(query.origin)",
        "principal.access.allows_origin(DataOrigin.DEVICE_LIVE)",
        (TTR + "::test_an_origin_the_credential_may_not_see_is_answered_like_an_unknown_device",),
        "the origin that was asked for is disclosed without access to it",
    ),
    Mutant(
        "M484",
        AAN,
        '    ] = "device_live",\n',
        '    ] = "simulated",\n',
        (TTR + "::test_the_origin_that_is_asked_for_is_the_one_that_is_queried",),
        "another origin when none is named",
    ),
    Mutant(
        "M485",
        AAN,
        "TrendQuery(device_id, start, end, bucket, DataOrigin(origin))",
        "TrendQuery(device_id, start, end, bucket)",
        (TTR + "::test_the_origin_that_is_asked_for_is_the_one_that_is_queried",),
        "the origin asked for is ignored",
    ),
    Mutant(
        "M486",
        ASV,
        '        op = "get_trends"\n        self._require_consent(principal, op)\n',
        '        op = "get_trends"\n'
        "        if query.origin is DataOrigin.DEVICE_LIVE:\n"
        "            self._require_consent(principal, op)\n",
        (TAC + "::test_records_that_are_not_live_need_consent_too",),
        "simulated trends are computed without consent",
    ),
    Mutant(
        "M487",
        ARU,
        '    "not_ready": "not_ready",\n',
        '    "not_ready": "withheld_window",\n',
        (TSU + "::test_an_episode_is_an_unbroken_run_of_positive_windows",),
        "a window that is not ready is reported as a withheld one",
    ),
    Mutant(
        "M488",
        ARU,
        '    "withheld": "withheld_window",\n',
        '    "withheld": "not_ready",\n',
        (TSU + "::test_an_episode_is_an_unbroken_run_of_positive_windows",),
        "a withheld window is reported as one that is not ready",
    ),
    Mutant(
        "M489",
        ASV,
        "later_window=run is not last or more)",
        "later_window=more)",
        (TSU + "::test_an_episode_is_an_unbroken_run_of_positive_windows",),
        "a gap before another episode is presented as the end of the session",
    ),
    Mutant(
        "M490",
        ARU,
        "            if len(runs) == limit:\n",
        "            if len(runs) > limit:\n",
        (TAB + "::test_the_run_finder_stops_reading_at_the_first_run_too_many",),
        "one episode more than the limit",
    ),
    Mutant(
        "M491",
        ARU,
        "            if len(runs) == limit:\n",
        "            if len(runs) == limit - 1:\n",
        (TAB + "::test_the_run_finder_stops_reading_at_the_first_run_too_many",),
        "a summary at the limit is refused",
    ),
    Mutant(
        "M492",
        ARU,
        "                raise TooManyEpisodesError\n",
        "                return runs\n",
        (TAB + "::test_a_summary_with_more_episodes_than_the_limit_is_refused_whole_and_one_at_the_limit_is_complete",),
        "a list of episodes that is cut without a word",
    ),
    Mutant(
        "M493",
        ASV,
        '            raise EpisodeLimitError("analytics_episode_limit_reached") from None\n',
        "            return []\n",
        (TAB + "::test_a_summary_with_more_episodes_than_the_limit_is_refused_whole_and_one_at_the_limit_is_complete",),
        "a summary over the limit without its episodes",
    ),
    Mutant(
        "M494",
        AAN,
        "            409,\n            ErrorCode.ANALYTICS_EPISODE_LIMIT_REACHED,\n",
        "            200,\n            ErrorCode.ANALYTICS_EPISODE_LIMIT_REACHED,\n",
        (TAB + "::test_a_summary_with_more_episodes_than_the_limit_is_refused_whole_and_one_at_the_limit_is_complete",),
        "a refusal that looks like an answer",
    ),
    Mutant(
        "M495",
        ASV,
        "            for run in _while_wanted(runs, gone)\n",
        "            for run in _while_wanted(runs[-500:], gone)\n",
        (TSU + "::test_many_episodes_are_all_returned_in_device_order",),
        "the first episodes of a long list are missing",
    ),
    Mutant(
        "M496",
        ASV,
        "        except asyncio.CancelledError:\n            gone.set()\n            raise\n",
        "        except asyncio.CancelledError:\n"
        "            gone.set()\n"
        "            self._turns.release()\n"
        "            raise\n",
        (TAB + "::test_a_cancelled_summary_keeps_its_turn_until_its_worker_has_ended",),
        "a turn ends with the request and not with its worker",
    ),
    Mutant(
        "M497",
        ASV,
        "        except asyncio.CancelledError:\n            gone.set()\n            raise\n",
        "        except asyncio.CancelledError:\n            raise\n",
        (TAB + "::test_an_abandoned_summary_stops_at_its_next_step",),
        "a summary nobody waits for is computed to its end",
    ),
    Mutant(
        "M498",
        SES,
        "            if ended is not None and not submitted:\n                ended()\n",
        "            pass\n",
        (TAB + "::test_the_end_of_a_read_is_told_exactly_once_and_also_if_the_read_was_refused",),
        "a refused summary keeps its turn",
    ),
    Mutant(
        "M499",
        RDS,
        "        if (then := self._then.pop(work, None)) is not None:\n            then()\n",
        "        if (then := self._then.pop(work, None)) is not None and not (work.cancelled() or work.result()[1]):\n"
        "            then()\n",
        (TAB + "::test_a_turn_is_given_back_whatever_ends_a_summary",),
        "a summary that fails keeps its turn",
    ),
    Mutant(
        "M500",
        ASV,
        "            self._require_consent(principal, op)  # it may have been withdrawn meanwhile\n",
        "            pass\n",
        (TAB + "::test_a_consent_withdrawn_while_a_summary_waits_for_its_turn_withholds_it_unread",),
        "a summary is computed after a withdrawal while it waited",
    ),
    Mutant(
        "M501",
        ASV,
        "        if self._waiting >= MAX_WAITING:\n",
        "        if self._waiting > MAX_WAITING:\n",
        (TAB + "::test_a_waiting_summary_can_be_cancelled_and_the_queue_is_bounded",),
        "more summaries wait than the limit allows",
    ),
    Mutant(
        "M502",
        ASV,
        "        finally:\n            self._waiting -= 1\n",
        "        except HistoryUnavailableError:\n            self._waiting -= 1\n",
        (TAB + "::test_a_waiting_summary_can_be_cancelled_and_the_queue_is_bounded",),
        "places in the queue are never free again",
    ),
    Mutant(
        "M503",
        ASV,
        "        self.sessions.require_available()\n        if not",
        "        if not",
        (TAB + "::test_a_summary_asked_for_during_a_shutdown_is_refused_and_does_not_wait",),
        "a new summary waits for its turn while the application stops",
    ),
    Mutant(
        "M504",
        ASV,
        "MAX_SUMMARIES: Final = 1\n",
        "MAX_SUMMARIES: Final = 4\n",
        (TAB + "::test_summaries_leave_connections_and_workers_to_the_other_operations",),
        "summaries can take every connection of the readers",
    ),
    Mutant(
        "M505",
        PAN,
        "_IS_WINDOW_AT: Final = records.c.record_type == literal_column(\"+'inference'\")\n",
        "_IS_WINDOW_AT: Final = records.c.record_type == literal_column(\"'inference'\")\n",
        (TPA + "::test_a_look_up_searches_by_sequence_number_and_never_reads_the_whole_session",),
        "every look-up of windows reads the whole session",
    ),
    Mutant(
        "M506",
        PAN,
        'func.instr(records.c.payload_json, "calibration") > 0',
        'func.instr(records.c.payload_json, "accepted") > 0',
        (TSU + "::test_every_calibration_outcome_is_counted_under_its_own_name",),
        "calibrations with another outcome are left out",
    ),
    Mutant(
        "M507",
        ASV,
        '        yield value\n    if gone.is_set():\n        raise SummaryAbandonedError("abandoned")\n',
        "        yield value\n",
        (TAB + "::test_an_abandoned_summary_stops_at_its_next_step",),
        "an abandoned summary of a session without positive windows is computed to its end",
    ),
    Mutant(
        "M508",
        ASV,
        "        parts.append(_EPISODES.dump_json(batch)[1:-1])\n",
        "        parts.append(_EPISODES.dump_json(batch)[1:-1])\n        break\n",
        (TAB + "::test_a_summary_is_written_a_few_episodes_at_a_time_and_reads_as_if_it_were_not",),
        "the episodes after the first few are missing in the answer",
    ),
    Mutant(
        "M509",
        ASV,
        "islice(summary.episodes, RENDER_BATCH)",
        "islice(summary.episodes, None)",
        (TAB + "::test_a_summary_is_written_a_few_episodes_at_a_time_and_reads_as_if_it_were_not",),
        "all episodes are built and written in one piece",
    ),
    Mutant(
        "M510",
        ASV,
        "        sleep(RENDER_PAUSE_S)\n",
        "",
        (TAB + "::test_a_summary_is_written_a_few_episodes_at_a_time_and_reads_as_if_it_were_not",),
        "a long answer is written without ever giving the interpreter to the other threads",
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


@dataclass(frozen=True)
class Result:
    outcome: str
    seconds: float
    detail: str
    failed_test: str = ""
    failure: str = ""
    output: str = ""  # of a run that did not judge the mutant


def run_mutant(m: Mutant, workdir: Path) -> Result:
    # The layout of the repository: the contract commands look for these files relative to the package.
    root = workdir / m.name
    copy = root / "software" / "backend"
    shutil.copytree(SRC, copy / "src", ignore=shutil.ignore_patterns("__pycache__", "*.egg-info"))
    shutil.copytree(BACKEND / "contracts", copy / "contracts")
    shutil.copytree(BACKEND.parents[1] / FIXTURES, root / FIXTURES)
    if m.old != m.new:  # equal in a control run
        target = copy / "src" / PKG / m.file
        text = target.read_text(encoding="utf-8")
        if text.count(m.old) != 1:
            return Result("anchor_not_found", 0.0, f"expected the anchor once in {m.file}, found {text.count(m.old)}")
        mutated = text.replace(m.old, m.new)
        try:
            compile(mutated, str(target), "exec")
        except SyntaxError as e:
            return Result("invalid", 0.0, f"the mutated file does not compile: {e.msg}")
        target.write_text(mutated, encoding="utf-8", newline="\n")
    tmp = copy / "tmp"
    tmp.mkdir()
    env = {
        **os.environ,
        "PYTHONPATH": str(copy / "src"),
        "PYTHONDONTWRITEBYTECODE": "1",
        **dict.fromkeys(("PYTEST_DEBUG_TEMPROOT", "TEMP", "TMP", "TMPDIR"), str(tmp)),
    }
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
        return Result("copy_not_imported", 0.0, probe.stdout.strip() or probe.stderr.strip())
    result = _judge(m, env, copy / "result.xml")
    shutil.rmtree(root, ignore_errors=True)
    return result


def _judge(m: Mutant, env: dict[str, str], report: Path) -> Result:
    """Run the mutant's tests against the copy and classify the result."""
    started = time.monotonic()
    argv = [sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", f"--junitxml={report}", *m.tests]
    # Fixed argv, our own interpreter.
    with subprocess.Popen(  # nosec B603
        argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace", env=env, cwd=BACKEND
    ) as proc:
        try:
            stdout, stderr = proc.communicate(timeout=MUTANT_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            proc.communicate()
            return Result("timeout", time.monotonic() - started, f"no result within {MUTANT_TIMEOUT_S} s")
    elapsed = time.monotonic() - started
    last = (stdout.strip().splitlines() or [""])[-1]
    failed, failure = _first_failure(report)
    # pytest exit status: 0 all passed, 1 tests ran and some failed; anything else (2 interrupted or collection
    # error, 3 internal error, 4 usage error, 5 nothing collected) means the tests did not judge the mutant. An
    # exception in pytest's own teardown also ends with 1, but without the summary line.
    summary = re.search(r"\b(\d+) (failed|passed)\b.* in [\d.]+s", last)
    if proc.returncode == 1 and failed and summary and summary[2] == "failed":
        return Result("killed", elapsed, last, failed, failure)
    if proc.returncode == 0 and summary and summary[2] == "passed":
        return Result("survived", elapsed, last)
    return Result(
        "invalid", elapsed, f"pytest exit status {proc.returncode}: {last}", failed, failure, stdout + "\n" + stderr
    )


def _first_failure(report: Path) -> tuple[str, str]:
    """The first failed test (not a fixture error) in pytest's result file, and what it raised."""
    try:
        cases = ET.parse(report).iter("testcase")  # noqa: S314  # nosec B314 - written by our own test run
        for case in cases:
            failure = case.find("failure")
            if failure is not None:
                return f"{case.get('classname')}::{case.get('name')}", (failure.get("message") or "")[:300]
    except (OSError, ET.ParseError):
        pass
    return "", ""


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
    ap.add_argument("--jobs", type=int, default=1, help="test runs at the same time (default: 1)")
    ap.add_argument("--json", type=Path, help="write the inventory of all results to this file")
    ap.add_argument("--control", action="store_true", help="run the test selections on the unmutated source")
    a = ap.parse_args(argv)
    if unknown := set(a.names) - {m.name for m in MUTANTS}:
        ap.error(f"no such mutant: {', '.join(sorted(unknown))}")
    selected = [m for m in MUTANTS if not a.names or m.name in a.names]
    if a.list:
        for m in selected:
            print(f"{m.name}  {m.file:<22} {m.what}")
        return 0
    if a.control:
        selections = sorted({m.tests for m in selected})
        selected = [Mutant(f"C{i:03}", "", "", "", s, " ".join(s)) for i, s in enumerate(selections, 1)]
    wanted = "survived" if a.control else "killed"
    before = tree_digest()

    def run(m: Mutant) -> Result:
        result = run_mutant(m, Path(tmp))
        print(f"{m.name}  {result.outcome:<18} {result.seconds:6.1f} s  {m.what}  [{result.detail}]", flush=True)
        return result

    with (
        tempfile.TemporaryDirectory(prefix="auralis-backend-mutants-", ignore_cleanup_errors=True) as tmp,
        ThreadPoolExecutor(max(1, a.jobs)) as pool,
    ):
        results = list(pool.map(run, selected))
    after = tree_digest()
    unchanged = before == after
    for path in sorted(set(before) ^ set(after) | {k for k in before.keys() & after.keys() if before[k] != after[k]}):
        print(f"working tree changed: {path}")
    if a.json is not None:
        inventory = [{**asdict(m), **asdict(r)} for m, r in zip(selected, results, strict=True)]
        document = {"control": a.control, "tree_unchanged": unchanged, "results": inventory}
        a.json.write_text(json.dumps(document, indent=1) + "\n", encoding="utf-8")
    good = sum(r.outcome == wanted for r in results)
    label = "selections pass on the unmutated source" if a.control else "mutants killed"
    print(f"\n{good}/{len(results)} {label}; working tree unchanged: {unchanged} ({len(before)} files hashed)")
    return 0 if unchanged and good == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
