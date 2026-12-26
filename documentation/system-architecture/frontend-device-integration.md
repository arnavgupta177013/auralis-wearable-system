# Frontend device management and live telemetry integration guide

| item | value |
|---|---|
| audience | the frontend developer of the companion application (browser client) |
| status | served since 21 Dec 2026 over a simulated transport; physical BLE is not authorised in this release |
| contract | `software/backend/contracts/openapi/implemented-v1.json` (served operations); schemas in `contracts/schemas/`; [application-api-contract.md](application-api-contract.md) section 1.2 |
| prerequisite | [frontend-authentication-integration.md](frontend-authentication-integration.md): enrolment, the access credential, refresh |
| what the frontend owns | screens, polling cadence, showing the backend's states and refusals, sending an `Idempotency-Key` with registrations and revocations |
| what the backend owns | BLE decoding, compatibility, connection arbitration, freshness, authorisation, idempotency, persistence. The frontend never decodes BLE packets, decides compatibility, computes freshness or inference, or makes a security decision |

Every example below is synthetic: identifiers, times and values come from the simulated transport and use
placeholders where a value is sensitive (`<access credential>`). Field names and types match the generated contract.

## 1. Local development topology

The topology is the authentication guide's (page on `http://127.0.0.1:5173`, backend on `http://127.0.0.1:8765`,
same host name for both). Two facts specific to devices:

* **`python -m auralis_backend serve` configures no BLE transport.** Physical BLE is not authorised in this release,
  so on a served backend discovery reports `adapter: "unavailable"`, a scan answers 409 and no device can be
  registered. Every device operation is still served and authorised; the device list is simply empty.
* **Device data needs the encrypted store** (`AURALIS_BACKEND_STORAGE_ENABLED=true`). Without it the registry
  operations answer `503 service_unavailable` with `retryable: false` (section 16).
* To develop against devices, use the synthetic demonstration (`tools/device_api_demo.py`, backend README): it runs
  the real application on loopback with a simulated transport injected in code. No setting, route or header enables
  a simulated transport on a served backend.

## 2. Authentication prerequisites

Every device operation is a bearer operation: `Authorization: Bearer <access credential>`. Scopes:

| operations | scope | rate class |
|---|---|---|
| `list_feature_availability`, `get_discovery`, `list_devices`, `get_device`, `get_device_health`, `get_device_capabilities`, `get_device_compatibility`, `get_live_snapshot` | `read` | read: 20/s, burst 40 per client |
| `start_scan`, `register_device`, `update_device`, `request_connection` | `write` | write: 2/s, burst 4 per client |
| `revoke_device` | `admin` | write |

A default enrolment grants `read`, `write` and `export`. `admin` must be requested at enrolment. Use
`get_local_identity().scopes` to decide which controls to show (section 17); the backend refuses what the scopes
do not allow (`403 forbidden`) whatever the interface shows.

```ts
type Scope = "read" | "write" | "export" | "admin";
const can = (scopes: Scope[], s: Scope) => scopes.includes(s);
```

## 3. Feature availability

`GET /api/v1/features` (`list_feature_availability`) describes what *this running backend* can serve now. Read it
at start-up and after a reconnect to the backend; do not hard-code feature flags.

```json
[
  { "feature": "devices.registration", "status": "available", "detail": "Served; registered devices are kept in the encrypted gateway store." },
  { "feature": "devices.discovery", "status": "requires_physical_verification", "detail": "Physical BLE discovery, pairing and connection are not authorised in this release; no transport is configured." },
  { "feature": "sessions.history", "status": "available", "detail": "Served: recording sessions and the inference, status and event records stored for them." },
  { "feature": "device.battery_voltage", "status": "roadmap", "detail": "Not available on the as-built P4 perfboard: it has no battery divider (battery_state not_fitted). Never shown as a percentage, zero or full." }
]
```

| status | show |
|---|---|
| `available` | the feature |
| `requires_backend` | "not available yet" (an operation still planned, or storage disabled or unavailable) |
| `requires_firmware` | "not provided by this device" |
| `requires_physical_verification` | "not verified on hardware" (and, for discovery on a served backend, "no Bluetooth transport") |
| `roadmap` | "not available on this hardware" |

## 4. Discovery workflow

1. `POST /api/v1/discovery/scans` with `{ "duration_s": 10 }` (1-30, default 10) → **202** with the
   `DiscoveryState`. The scan runs in the background; 202 means *accepted*, not *finished*.
2. Poll `GET /api/v1/discovery` about once per second while `scanning` is true.
3. Show `candidates` when `scanning` becomes false.

```json
{
  "scanning": false,
  "scan_ends_at": null,
  "adapter": "available",
  "candidates": [
    {
      "candidate_id": "cnd_3f9c0d2a7b1e45c86d0a9e1f",
      "advertised_name": "Auralis",
      "service_uuid_present": true,
      "rssi_dbm": -50,
      "already_registered_device_id": null,
      "reauthorisation_required": false,
      "first_seen_at": "2026-12-21T12:00:01.204118Z"
    }
  ],
  "guidance": ["…three pairing steps from the backend…"]
}
```

| situation | answer | show |
|---|---|---|
| a scan is already running | `409 conflict` | keep polling the running scan |
| no transport (served backend) | `409 conflict`; `adapter: "unavailable"` | the `guidance` and "Bluetooth is not available to this backend" |
| the OS refused the adapter | scan completes; `adapter: "permission_denied"`, no candidates | OS permission guidance |
| no AURALIS device nearby | `candidates: []` | "no AURALIS device found" and the guidance |

Only AURALIS advertisers are listed; other Bluetooth devices are never shown (the backend counts them). Candidates
are ordered strongest signal first. `rssi_dbm` may be null (unknown); never show it as a quality judgement.

A candidate is a nearby advertiser using the AURALIS name, nothing more: anyone can advertise that name. Do not
label a candidate as "verified", "compatible" or "paired". Compatibility appears on the device only after it was
registered and connected (section 11). Never display or store the operating system's peer handle (the backend does
not return it): the stable identifier is `device_id`, and `candidate_id` lives only for its scan.

## 5. Candidate selection and expiry

* A `candidate_id` is valid for **the scan that found it** and for **120 s after that scan ends**. A new scan
  replaces every earlier candidate. Do not store candidate identifiers.
* `already_registered_device_id` names the registered device this advertiser belongs to: open that device instead
  of offering registration, unless the candidate's `reauthorisation_required` is true: then offer "Register
  again" (section 6.1). A device the credential may not see is not listed at all.
* Registering an expired or replaced candidate answers `409 conflict`: scan again.

## 6. Device registration

```ts
const key = crypto.randomUUID(); // 36 characters of [0-9a-f-]: a valid Idempotency-Key
const r = await api("/api/v1/devices", {
  method: "POST",
  headers: { "Content-Type": "application/json", "Idempotency-Key": key },
  body: JSON.stringify({ candidate_id, display_name: "Left wrist" }),
});
if (r.status === 201) {
  const device: RegisteredDevice = await r.json();
  const location = r.headers.get("Location"); // "/api/v1/devices/dev_…"
}
```

`201` returns the new device and `Location`. Registration starts the first connection *after* the device is stored;
its outcome is the device's `connection_state`, never a registration error. Poll `get_device` (section 7).

If the request never answered (timeout, network error, page reload), retry it with the **same** key: when the first
attempt had committed, the replay answers 201 with the device as it is now. Such a device can be `disconnected`
(its first connection was never requested): offer the connect button.

Registering the candidate of a device a restore brought back (its `already_registered_device_id` names it, and its
connection requests answer the reauthorisation 409 of section 7) is the explicit reauthorisation: the answer is 201
with the **same** `device_id`, its history and name kept, and the device connects as after any registration.

| answer | meaning |
|---|---|
| `409 conflict` | candidate expired or replaced, device already registered, or registry full (64 devices, revoked ones included; no registration can be deleted in this release) |
| `409 device_revoked` | this device was revoked; it cannot be registered again in this release |
| `403 forbidden` | the credential lacks `write`, or is restricted to particular devices (it cannot add one) |
| `422 request_validation_failed` | malformed `candidate_id`, display name refused (section 9), malformed key |
| `422 idempotency_key_reused` | the key was used with a different body (section 15) |
| `503 service_unavailable` | storage disabled (`retryable: false`) or temporarily unavailable (`Retry-After`) |

### 6.1 Device trust after a restore: `reauthorisation_required`

`RegisteredDevice` and `DiscoveredCandidate` carry a Boolean `reauthorisation_required`, always present. The backend
derives it from the registry; it is **response-only** (a request body that contains it answers
`422 request_validation_failed`).

| device | `revoked` | `reauthorisation_required` | show |
|---|---|---|---|
| registered, connected or disconnected | `false` | `false` | the ordinary device screen |
| brought back by a store restore, not registered again yet | `false` | `true` | "Registration needs renewing" with a "Scan and register again" action |
| registered again after the restore (same `device_id`) | `false` | `false` | the ordinary device screen |
| revoked (before or after a restore) | `true` | `false` | "Revoked"; never offer registration |
| candidate of no registration, or of an ordinary registration | — | `false` | as section 5 |
| candidate of an accessible registration needing renewal | — | `true` | "Register again" on that candidate (section 6) |

* The field is a presentation hint. The backend enforces eligibility on its own: a connection request for such a
  device still answers the reauthorisation `409 conflict` of section 7 whatever the client shows. Never decide
  eligibility from the field, and never retry a refused connection because the field reads `false`.
* `revoked` stays authoritative: a revoked device always reads `false` and can never be registered again, even when
  a restore brought it back.
* `true` never means the device was physically paired, verified or found compatible; compatibility appears only
  after registration and connection (section 11).
* A device the credential may not see is neither listed nor reported as a candidate's registration, and its value
  is not disclosed.
* Every representation shows the current value: listing, detail, registration, rename, revocation, discovery and an
  `Idempotency-Key` replay (a replay of a registration made before a later revocation shows `revoked: true` and
  `false`). The value survives backend restarts and changes only by registering the device again.

The examples below come from a synthetic run (scripted transport, simulated data). In all but the first,
`last_device_info` and `last_compatibility` are shown as `null` for brevity: a device that has connected carries the
objects of the first example.

Normal device:

<!-- reauthorisation-example: normal-device -->
```json
{
  "device_id": "dev_b7122600c588129bd1fdd3de",
  "display_name": "Left wrist",
  "hardware_line": "perfboard_p4_as_built",
  "connection_state": "streaming",
  "data_origin": "simulated",
  "last_device_info": {
    "protocol_major": 1,
    "protocol_minor": 3,
    "build": "normal",
    "security_level": "lesc_just_works_bonded",
    "capabilities": [
      "inference",
      "device_status",
      "hardware_status",
      "events",
      "comm_diag",
      "cmd_query",
      "skin_temperature_uncalibrated",
      "motion_diagnostic",
      "event_button",
      "le_secure_connections",
      "bonding_window"
    ],
    "capabilities_raw": 52031,
    "max_message": 320,
    "max_fragments": 20,
    "source_digest32": "2dc81df1",
    "model_digest": "f52d357a",
    "boot_id": "b0071d01",
    "reset_reason": "power_on",
    "board": "xiao_esp32c3_p4_as_built",
    "hw_revision": "perfboard_p4_as_built",
    "window_s": 30,
    "step_s": 5,
    "status_period_s": 10,
    "diag_period_s": 30,
    "calibration_duration_s": 300,
    "fw_name": "auralis_model_d",
    "fw_version": "0.7.0",
    "model_config": "D",
    "feature_spec": "stepc-1",
    "pin_profile": "perfboard_p4_as_built_wiring_confirmed",
    "synthetic_flag": true,
    "diagnostic_flag": false
  },
  "last_compatibility": {
    "verdict": "compatible",
    "negotiated": false,
    "findings": [],
    "hardware_line": "perfboard_p4_as_built",
    "data_origin": "simulated",
    "physical_verification": "not_verified",
    "boot_transition": "first_connection",
    "assessed_at": "2026-12-22T14:07:25.815781Z"
  },
  "registered_at": "2026-12-22T14:07:25.804360Z",
  "last_seen_at": "2026-12-22T14:07:25.825286Z",
  "revoked": false,
  "reauthorisation_required": false
}
```

Disconnected device:

<!-- reauthorisation-example: disconnected-device -->
```json
{
  "device_id": "dev_557c14ecb07a2f0f51aca823",
  "display_name": "Spare",
  "hardware_line": "perfboard_p4_as_built",
  "connection_state": "disconnected",
  "data_origin": "simulated",
  "last_device_info": null,
  "last_compatibility": null,
  "registered_at": "2026-12-22T14:07:26.127020Z",
  "last_seen_at": "2026-12-22T14:07:26.141420Z",
  "revoked": false,
  "reauthorisation_required": false
}
```

Restored device requiring reauthorisation (`get_device` after the restore; its connection requests answer 409):

<!-- reauthorisation-example: restored-device -->
```json
{
  "device_id": "dev_b7122600c588129bd1fdd3de",
  "display_name": "Left wrist",
  "hardware_line": "perfboard_p4_as_built",
  "connection_state": "disconnected",
  "data_origin": "simulated",
  "last_device_info": null,
  "last_compatibility": null,
  "registered_at": "2026-12-22T14:07:25.804360Z",
  "last_seen_at": "2026-12-22T14:07:25.825286Z",
  "revoked": false,
  "reauthorisation_required": true
}
```

Discovery candidate requiring reauthorisation (`GET /api/v1/discovery`; the second candidate is an unregistered
device):

<!-- reauthorisation-example: discovery-candidate -->
```json
{
  "scanning": false,
  "scan_ends_at": null,
  "candidates": [
    {
      "candidate_id": "cnd_d82722f89c9ef65462199a72",
      "advertised_name": "Auralis",
      "service_uuid_present": true,
      "rssi_dbm": -50,
      "already_registered_device_id": "dev_b7122600c588129bd1fdd3de",
      "reauthorisation_required": true,
      "first_seen_at": "2026-12-22T14:07:27.126931Z"
    },
    {
      "candidate_id": "cnd_5be0a1c94d27f3e86b10c4d9",
      "advertised_name": "Auralis",
      "service_uuid_present": true,
      "rssi_dbm": -63,
      "already_registered_device_id": null,
      "reauthorisation_required": false,
      "first_seen_at": "2026-12-22T14:07:27.126931Z"
    }
  ],
  "adapter": "available",
  "guidance": [
    "Open the pairing window on the wearable and keep it within about one metre of this computer.",
    "The operating system shows the pairing request; AURALIS pairing needs no PIN (Just Works).",
    "A device that is listed has only been seen advertising: it is not registered, paired or checked yet."
  ]
}
```

Reauthorised device (the same `device_id` after `register_device` with the candidate above):

<!-- reauthorisation-example: reauthorised-device -->
```json
{
  "device_id": "dev_b7122600c588129bd1fdd3de",
  "display_name": "Left wrist",
  "hardware_line": "perfboard_p4_as_built",
  "connection_state": "streaming",
  "data_origin": "simulated",
  "last_device_info": null,
  "last_compatibility": null,
  "registered_at": "2026-12-22T14:07:25.804360Z",
  "last_seen_at": "2026-12-22T14:07:27.165464Z",
  "revoked": false,
  "reauthorisation_required": false
}
```

Revoked device (revoked after the restore: revocation wins and the value is `false`):

<!-- reauthorisation-example: revoked-device -->
```json
{
  "device_id": "dev_557c14ecb07a2f0f51aca823",
  "display_name": "Spare",
  "hardware_line": "perfboard_p4_as_built",
  "connection_state": "disconnected",
  "data_origin": "simulated",
  "last_device_info": null,
  "last_compatibility": null,
  "registered_at": "2026-12-22T14:07:26.127020Z",
  "last_seen_at": "2026-12-22T14:07:26.141420Z",
  "revoked": true,
  "reauthorisation_required": false
}
```

## 7. Connection attempts

`POST /api/v1/devices/{device_id}/connection-attempts` asks the gateway to connect now. It is **not** idempotent
and takes no body. A **202** always describes what the gateway did:

```json
{ "device_id": "dev_583d4c2471afac46bef28eb2", "accepted": false, "state": "streaming", "reason": "busy" }
```

| `accepted` / `reason` | show |
|---|---|
| `true`, `null` | "connecting"; poll `get_device` |
| `false`, `busy` | the link is already connecting or connected: nothing to do |
| `false`, `reconnect_scheduled` | the gateway's reconnect policy is running: "reconnecting" (do not retry) |
| `false`, `cooldown` | a request was made in the last 5 s: disable the button for 5 s |

**`403 consent_required`** (since 25 Dec 2026): the user has not consented to local storage. What a connected device sends
is recorded, so without that consent no device is connected; registering one works, and it stays `disconnected`. Ask for
the consent first ([frontend-privacy-consent-integration.md](frontend-privacy-consent-integration.md) section 4), then
request the connection. A withdrawal closes every connection, and a new consent does not open them again by itself.

`409 device_revoked` and `409 conflict` (no transport, the gateway already manages its maximum of 4 devices, or the
device needs reauthorisation after a restore) are refusals. For the last one the message reads "A restore brought this
registration back; scan and register the device again.": show it with a "Scan and register again" action (section 6;
the device's `reauthorisation_required` reads true, section 6.1, but the refusal does not depend on it);
never retry the connection. Act on the code, show the message. The button must never loop: one request per user
action.

`connection_state` values: `discovered`, `connecting`, `compatibility_checking`, `compatible`, `streaming`,
`incompatible`, `reconnecting`, `disconnected`, `faulted`.

## 8. Device listing and pagination

`GET /api/v1/devices?limit=50&cursor=…` returns the devices the credential may access, most recently registered first
(ties by an internal order). The order is fixed at registration: paging never skips or repeats a device, even while
devices stream, are renamed, revoked or reauthorised (revoked devices stay in the list with `revoked: true`). A device
registered while you page appears only when you start again from the first page.

Sorting one page sorts only that page. To show another order (for example the most recently seen device first by
`last_seen_at`), fetch **every** page (at most 64 devices) and sort the whole list.

```json
{
  "items": [ { "device_id": "dev_583d4c2471afac46bef28eb2", "display_name": "Left wrist", "connection_state": "streaming", "revoked": false, "reauthorisation_required": false, "…": "…" } ],
  "page": { "next_cursor": "AQAAAAAA…", "has_more": true, "limit": 50 }
}
```

* `limit` 1-500 (default 50). Pass `page.next_cursor` unchanged as `cursor`; it is opaque and bound to the client
  that received it. Stop when `has_more` is false (`next_cursor` null).
* `400 cursor_invalid` (altered, from another client, or the credential's device access changed) and
  `410 cursor_expired` (older than 24 hours, or the store was restored): start again without a cursor.
* These two are the only query parameters of the device operations. Any other parameter, or one given twice, answers
  422 on every device operation (since 24 Dec 2026; before, it was ignored): leave out `cursor` on the first page
  instead of sending it empty. Details and a helper are in the authentication guide, section 3.
* Never parse a cursor: it is opaque (it carries only a position, an expiry and an integrity check).

## 9. Device detail and display-name update

`GET /api/v1/devices/{device_id}` returns `RegisteredDevice`:

| field | meaning |
|---|---|
| `display_name` | user label (personal data) or null |
| `hardware_line` | the hardware class the gateway assessed, e.g. `perfboard_p4_as_built`; null before an assessment |
| `connection_state` | the gateway's current view of the link |
| `data_origin` | `simulated` for the synthetic transport, `device_live` for a wearable (section 19) |
| `last_device_info` | the latest compatible DEVICE_INFO (firmware, protocol, board) or null |
| `last_compatibility` | the latest assessment or null |
| `registered_at`, `last_seen_at` | UTC; `last_seen_at` null if no record was ever admitted |
| `revoked` | true after revocation |

`PATCH /api/v1/devices/{device_id}` with `{ "display_name": "Right wrist" }` renames; `{ "display_name": null }`
clears. Names are trimmed and NFC-normalised by the backend (display what it returns); at most 64 characters; control,
format and invisible characters are refused (422). A revoked device can still be renamed.

## 10. Device health interpretation

`GET /api/v1/devices/{device_id}/status` (`get_device_health`):

```json
{
  "device_id": "dev_583d4c2471afac46bef28eb2",
  "connection_state": "streaming",
  "freshness": "current",
  "last_seen_at": "2026-12-21T12:00:10.179421Z",
  "status": { "reliability": { "state": "startup", "faults": ["power_interlock"], "…": "…" }, "hardware": { "power": { "sensed": true, "battery_mv": null, "battery_state": "not_fitted", "interlock": ["battery_not_fitted"], "…": "…" }, "…": "…" }, "…": "…" },
  "status_received_at": "2026-12-21T12:00:10.179421Z",
  "battery_mv_uncalibrated": null,
  "compatibility": { "verdict": "compatible", "hardware_line": "perfboard_p4_as_built", "physical_verification": "not_verified", "…": "…" }
}
```

* `battery_mv_uncalibrated` is **null on the as-built P4 perfboard** (no battery divider). Show "Battery voltage: not
  available on this device" — never 0 %, 0 V, full, a battery icon or a percentage. It is non-null only on a
  hardware line that senses its battery, and then uncalibrated.
* `status.hardware.power.interlock` containing `battery_not_fitted` means monitoring is held by the device's own
  safety interlock: show "monitoring unavailable on this device".
* `freshness` is the backend's verdict on `status` (section 13). Missing values are null, never zero.

## 11. Capabilities and compatibility

`GET …/capabilities` lists what the device declared and how the gateway classifies it (`negotiated` is always
false in protocol v1):

```json
{
  "device_id": "dev_583d4c2471afac46bef28eb2",
  "negotiated": false,
  "declared": ["inference", "device_status", "hardware_status", "events", "comm_diag", "cmd_query", "skin_temperature_uncalibrated", "motion_diagnostic", "event_button", "le_secure_connections", "bonding_window"],
  "supported_by_gateway": { "inference": "mandatory", "device_status": "mandatory", "event_button": "optional", "…": "…" },
  "refused": [],
  "record_types": ["inference", "device_status", "event", "comm_diag", "cmd_response"],
  "assessed_at": "2026-12-21T12:00:10.170290Z"
}
```

Before the device has been assessed, the lists are empty and `assessed_at` is null ("not assessed yet").
`GET …/compatibility` returns the latest `CompatibilityReport`, or **`404 not_found`** while there is none
(`404 device_not_found` means the device itself is unknown). Right after a connection ends (for example when a new
boot of the device is found incompatible), the report of that connection appears once the store has committed it;
until then the previous report, or 404, is returned. Re-read it when `connection_state` changes. Show each finding with the text table of
ble-session-compatibility.md; never decide compatibility in the frontend.

## 12. Live telemetry polling

`GET /api/v1/devices/{device_id}/live` (`get_live_snapshot`) is the REST view of the latest inference window and
device status of the device's current recording session. The WebSocket stream is not served yet; poll:

* every 5 s while the device is `streaming` (one inference window per 5 s), every 10-15 s otherwise;
* one request at a time per device (wait for the answer before scheduling the next);
* stop while the tab is hidden; respect `429` and `Retry-After`.

```json
{
  "device_id": "dev_583d4c2471afac46bef28eb2",
  "session_id": "ses_6d65027214ec013922ca58a1",
  "connection_state": "streaming",
  "inference": { "device_seq": 2, "phase": "running", "inference": { "state": "valid", "reasons": [] }, "decision": { "window_alert": true, "smoothed_alert": false }, "score": { "logit": -0.75, "kind": "uncalibrated_logit", "…": "…" }, "…": "…" },
  "inference_received_at": "2026-12-21T12:00:10.179421Z",
  "inference_freshness": "current",
  "status": { "…": "…" },
  "status_freshness": "current",
  "open_gap": null
}
```

The backend computes nothing new for this view: it returns the windows the device produced. Show the decision state
and validity, never the logit as a percentage or "stress level".

## 13. Freshness and missing-data handling

The backend decides freshness; display it as given. Inference and status have **independent** freshness.

| value | rule (backend) | show |
|---|---|---|
| `current` | received in this backend run, within 3 × `step_s` (inference, 15 s) or 2 × `status_period_s` (status, 20 s), while the gateway holds an admitting link on the same device boot | the value |
| `stale` | anything else with a value (link lost, device rebooted, too old, value read from storage after a backend restart) | the value greyed with its age from `inference_received_at` / `status_received_at`; never as current |
| `unavailable` | no value in the current session (or none the credential may read) | "no data yet"; the value is null |

`open_gap` is the latest data gap of the session when no record has arrived since it: draw it as a gap. Withheld
windows (`inference.state = withheld`) are missing data, never "calm". A wall-clock change on the user's machine
does not matter: the backend measures age on a monotonic clock.

Age is counted from the moment the backend's transport received the value, so any delay inside the backend
(queueing, storage, a busy machine) makes a value stale sooner, never later: a value that arrives late is shown
`stale`, not `current`. The `*_received_at` timestamps are wall-clock times for display and history. Each response is
one coherent observation: `connection_state`, freshness and values in one answer always agree (a `current` value is
never shown beside a disconnected or rebooted device); render the response as a whole rather than merging fields of
different responses.

## 14. Device revocation

`POST /api/v1/devices/{device_id}/revocation` (admin) disconnects the device, then records the revocation. It is
idempotent: repeating it answers 200 and keeps the first revocation.

* After revocation: `revoked: true`, `reauthorisation_required: false`, `connection_state: "disconnected"`;
  connection requests and re-registration answer `409 device_revoked`; reading and renaming still work; its records
  are kept.
* `503 service_unavailable` means the revocation could not be recorded: the device is disconnected but **not**
  revoked. Retry with the same `Idempotency-Key`.
* If the device's connection did not close in time, the answer is still `revoked: true`, with the device's actual
  `connection_state` (for example still closing); it can never connect again. Poll `get_device` until it is
  `disconnected`.
* A request that never answered may not have been recorded: `get_device` shows `revoked` as it is; repeat the
  request with the same key.
* There is no un-revoke in this release. Ask for confirmation before calling it.

## 15. Idempotency-Key usage and replay handling

Send an `Idempotency-Key` (16-64 characters of `A-Z a-z 0-9 _ -`; a UUID qualifies) with every
`register_device` and `revoke_device`, and **reuse the same key when retrying the same user action** after a
timeout, a network error, a 5xx or a page reload.

```ts
async function withRetry(path: string, body: unknown | undefined, key = crypto.randomUUID()) {
  for (let attempt = 0; attempt < 3; attempt++) {
    const r = await api(path, {
      method: "POST",
      headers: { "Idempotency-Key": key, ...(body ? { "Content-Type": "application/json" } : {}) },
      body: body ? JSON.stringify(body) : undefined,
    }).catch(() => null);
    if (r && r.status < 500 && r.status !== 429) return r;
    const wait = Number(r?.headers.get("Retry-After") ?? 2);
    await new Promise((ok) => setTimeout(ok, wait * 1000));
  }
  throw new Error("gave up");
}
```

* A replay within 24 hours by the same client and the same request answers with the **first status** (201 for a
  registration, 200 for a revocation) and the device's **current** representation: nothing of the first response
  is stored. A replay after a rename shows the new name, after a revocation `revoked: true`, and after the credential
  lost access to the device `404 device_not_found`. Never compare a replay's body with the first response.
* The window is exactly 24 hours from the first request; afterwards the same key starts a new request (a
  registration then answers `409 conflict`, already registered). A store restore forgets every key.
* The same key with a different body answers `422 idempotency_key_reused`: a programming error, never retry it.
* Keys are per client and per operation; only successful outcomes are recorded (a failed request may be repeated
  with its key). Never log keys.

## 16. Error handling and Retry-After

Errors use the standard envelope (`error.code`, `message`, `correlation_id`, `retryable`, `details`). Act on
`error.code`, never on `message`.

| status | code | action |
|---|---|---|
| 400 | `cursor_invalid`, `malformed_request` | restart the listing / fix the request |
| 401 | `unauthenticated` | refresh once, then enrol (authentication guide) |
| 403 | `forbidden` | hide or disable the control; do not retry |
| 404 | `device_not_found` | remove the device from the view (unknown or not accessible: the two are indistinguishable by design) |
| 404 | `not_found` | compatibility not assessed yet |
| 409 | `conflict`, `device_revoked` | show the refusal; no automatic retry |
| 410 | `cursor_expired` | restart the listing |
| 422 | `request_validation_failed`, `idempotency_key_reused` | fix the request (an unknown or repeated query parameter is one of the causes) |
| 429 | `rate_limited` | wait `Retry-After` seconds |
| 503 | `service_unavailable` | `retryable: true` → wait `Retry-After`; `false` → storage disabled: show "device management unavailable" |

## 17. Permission-dependent interface behaviour

* Without `write`: hide scan, register, rename and connect.
* Without `admin`: hide revoke.
* A credential may be restricted to some devices (ADR-B11 conditions 5-6): it sees only those devices in lists,
  every other device is `404 device_not_found`, it cannot register, and values of a data origin it may not read are
  absent (`unavailable`). Never infer that a device "exists but is hidden".
* Presentation modes (simplified, clinician-style) are display choices, not permissions.

## 18. Reconnect and recovery

* Link loss: the gateway reconnects on its own policy (`connection_state: "reconnecting"`); a connection request
  then answers `accepted: false, reason: "reconnect_scheduled"`. After the policy gives up the state is
  `disconnected` and a request starts a new attempt.
* Values are kept but become `stale` while the link is down; a device reboot starts a new recording session, and
  the live view shows only the new session's values (`unavailable` until its first window).
* Backend restart: devices and their stored values remain; nothing reconnects automatically; live values read from
  storage are `stale` until new records arrive.
* Store restore (an operator action with the backend stopped): every credential must enrol again, device list
  cursors expire (410), `Idempotency-Key` records are forgotten, and every device that is not revoked needs
  reauthorisation: it reads `reauthorisation_required: true` (section 6.1) and its connection requests answer the
  reauthorisation 409 (section 7) until it is registered again (section 6). Revoked devices stay revoked and read
  `false`. History is kept.
* Backend unreachable: show "gateway unreachable", distinct from "device disconnected".

## 19. Synthetic versus actual device data

`data_origin` (on `RegisteredDevice`) and `compatibility.data_origin` say where the data comes from: `simulated`
from the synthetic transport, `device_live` from a wearable. Any screen with `simulated` data must carry a
persistent "simulated data" badge. In this release every device is simulated: nothing is device data, a
measurement of radio, power or physiology, or clinically meaningful.

## 20. Migration from a typed mock adapter

If the frontend uses a typed mock adapter shaped like the planned contract, replace it operation by operation:

1. Generate types from `implemented-v1.json` (served) — the device operations moved there from `planned-v1.json`
   with the same `operationId`, paths and model names.
2. Keep the adapter interface; implement it with `fetch` (the `api()` helper of the authentication guide).
3. Remove mock-only behaviour the backend does not have: client-side freshness timers, client-decided
   compatibility, fabricated battery percentages, candidates that never expire, connection requests that always
   succeed.
4. Update the device types: `RegisteredDevice` and `DiscoveredCandidate` gained the required response field
   `reauthorisation_required: boolean` (regenerate from `implemented-v1.json`; the schemas refuse unknown fields,
   so a mock that omits it no longer matches). Never send it in a request.
5. Add what the mock may have skipped: `Idempotency-Key`, `202` semantics, `Retry-After`, `403`/`404` for scopes and
   access, `503` with `retryable`.
6. Keep the mock only behind a development switch for screens whose operations are still planned (alerts,
   exports, deletion, the WebSocket stream). Connecting a device and analytics need the user's consent
   ([frontend-privacy-consent-integration.md](frontend-privacy-consent-integration.md)): the mock must refuse without it.

```ts
interface DeviceAdapter {
  features(): Promise<FeatureAvailability[]>;
  live(deviceId: string): Promise<LiveSnapshot>;
}
const httpAdapter: DeviceAdapter = {
  features: async () => (await api("/api/v1/features")).json(),
  live: async (id) => (await api(`/api/v1/devices/${id}/live`)).json(),
};
```

## 21. Implemented API versus hardware capability unavailable on P4

An operation being served does not make every field meaningful on the current hardware. On the as-built P4
perfboard (XIAO ESP32-C3, hardware code 5, firmware 0.7.0, BLE protocol 1.3):

| served field or feature | on P4 | show |
|---|---|---|
| `battery_mv_uncalibrated` | always null (no divider; `battery_state: "not_fitted"`) | "not available on this device" |
| `device.battery_voltage` feature | `roadmap` | "not available on this hardware" |
| finger EDA, raw PPG, HRV, blood oxygen saturation | not provided (`roadmap` / `requires_firmware`) | "not provided by this device" |
| monitoring and the haptic alert | held by the `battery_not_fitted` interlock; not verified on hardware | "monitoring unavailable on this device" |
| history while disconnected | not recoverable (protocol v1 keeps none) | gaps stay gaps |
| discovery and connection | served; physical BLE not authorised (simulated transport only) | section 1 |

The backend never controls the device: there is no remote calibration, alert dismissal, actuator or firmware
operation, and the frontend must not imply one.
