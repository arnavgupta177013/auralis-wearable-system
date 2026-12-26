# Frontend session history and annotation integration guide

| item | value |
|---|---|
| audience | the frontend developer of the companion application (browser client) |
| status | served since 23 Dec 2026; verified with synthetic recordings only |
| contract | `software/backend/contracts/openapi/implemented-v1.json` (served operations); schemas in `contracts/schemas/`; [application-api-contract.md](application-api-contract.md) section 1.3 |
| prerequisites | [frontend-authentication-integration.md](frontend-authentication-integration.md) (enrolment, access credential, refresh); [frontend-device-integration.md](frontend-device-integration.md) (devices, live view, topology of a local set-up) |
| what the frontend owns | screens, local time display, paging, sending an `Idempotency-Key` with annotations, showing missing data as missing |
| what the backend owns | session identity, record storage, gap detection, coverage totals, authorisation, idempotency. The frontend never infers, fills in or reclassifies a measurement |

The JSON examples are responses of the real application to a synthetic recording (`origin: "simulated"`). Those marked
in the source of this page with an example name are validated against the generated schemas by an automated test. `…`
in the other fragments stands for omitted fields.

## 1. Operations

Every operation needs `Authorization: Bearer <access credential>`.

| operation | request | scope | answers |
|---|---|---|---|
| `list_sessions` | `GET /api/v1/sessions` | `read` | page of `RecordingSession` |
| `get_session` | `GET /api/v1/sessions/{session_id}` | `read` | `RecordingSession` |
| `list_session_inferences` | `GET /api/v1/sessions/{session_id}/inferences` | `read` | page of `InferenceWindowRecord` |
| `list_session_status` | `GET /api/v1/sessions/{session_id}/device-status` | `read` | page of `DeviceStatusRecord` |
| `list_session_events` | `GET /api/v1/sessions/{session_id}/events` | `read` | page of `DeviceEventRecord` |
| `list_session_gaps` | `GET /api/v1/sessions/{session_id}/gaps` | `read` | page of `DataGap` |
| `list_session_annotations` | `GET /api/v1/sessions/{session_id}/annotations` | `read` | page of `UserAnnotation` |
| `create_session_annotation` | `POST /api/v1/sessions/{session_id}/annotations` | `write` | `201` `UserAnnotation` |

Rate limits per client: reads 20 per second with a burst of 40, writes 2 per second with a burst of 4. `429` carries
`Retry-After` in seconds.

Session analytics and trends have their own guide: [frontend-analytics-integration.md](frontend-analytics-integration.md).
Not served in this release: export, deletion, live push (WebSocket) and synchronisation.
`GET /api/v1/features` reports `sessions.history`, `sessions.gaps` and `sessions.annotations` as `available` when the
encrypted store is open; read it at start-up instead of hard-coding what exists.

### Parameters

| parameter | operations | values | default |
|---|---|---|---|
| `limit` | every list | 1 to 500 | 50 for sessions, 200 below a session |
| `cursor` | every list | `page.next_cursor` of the previous page, unchanged | first page |
| `origin` | `list_sessions` | `device_live`, `device_synthetic`, `simulated` | `device_live` only |
| `device_id` | `list_sessions` | a device identifier | every accessible device |
| `started_after` | `list_sessions` | UTC time; sessions that started **at or after** it | no bound |
| `started_before` | `list_sessions` | UTC time; sessions that started **before** it | no bound |
| `state` | inferences | `valid`, `withheld`, `not_ready` | all |
| `kind` | events | an event payload kind, for example `button` or `alert_state` | all |

A misspelt parameter, or one given twice, answers `422`: a filter is never silently ignored. This is the rule of every
operation, not only of these (authentication guide, section 3, with a helper that leaves out what is not set). An event `kind` that no
event has yields an empty page.

## 2. What a session is

**One session is one boot of one device**, as the gateway observed it. That has consequences for the interface:

* Losing and regaining the Bluetooth link does **not** start a new session; `connections` counts the links. A restart of
  the device does.
* A session may span days with long interruptions. Do not present the time from `first_received_at` to
  `last_received_at` as time worn or measured; use `coverage` (section 6).
* A session has no recorded end. `open: true` means that records of this boot can still arrive, **not** that the device
  is connected now (the live view answers that). `open: false` means that a later boot was seen or the device was
  revoked. `last_received_at` is the last record received, not the end of wear.
* `session_id` is permanent: it survives reconnection, a backend restart and the restore of a backup that holds the
  session. Use it in URLs. `boot_id` is a device value for diagnostics and not an identifier of the session.
* Sessions of different devices are never merged.

<!-- session-example: get_session RecordingSession -->
```json
{
  "session_id": "ses_1df33b8a2830d0eab89eadcf",
  "device_id": "dev_8dd2a6e00310729d3c537152",
  "boot_id": "b0071d01",
  "boot_generation": 0,
  "origin": "simulated",
  "firmware_version": "0.7.0",
  "protocol_version": "1.3",
  "hardware_line": "perfboard_p4_as_built",
  "model_identity": "D/stepc-1/f52d357a",
  "first_received_at": "2026-12-01T12:00:00.002000Z",
  "last_received_at": "2026-12-01T12:10:00.028000Z",
  "local_utc_offset_minutes": 60,
  "connections": 2,
  "open": false,
  "coverage": {
    "windows": { "observed": 8, "valid": 6, "withheld": 1, "not_ready": 1 },
    "expected_windows": 132,
    "missing_windows_reported": 124,
    "unobserved_ms": 600000,
    "valid_fraction_of_observed": 0.75
  }
}
```

`firmware_version` and `model_identity` read `"unknown"` if a session was stored without the device's identity.

### Origin

| `origin` | meaning | show |
|---|---|---|
| `device_live` | records of a physical wearable | normally |
| `device_synthetic` | a physical wearable sending generated values | with a permanent "synthetic data" label |
| `simulated` | the simulated transport (development, demonstration) | with a permanent "simulated data" label |

One request lists one origin. Without `origin` only `device_live` sessions are listed, so generated data never appears in
a normal history. On a development backend without a wearable that list is empty: ask for `origin=simulated`. Never
combine origins in one chart, count or list.

## 3. Time

All times are UTC (`Z`). Send them in the same form (`2026-12-01T09:12:00Z`); an offset, a local time or a number answers
`422`. In a browser, `new Date(local).toISOString()` produces the accepted form.

| field | clock | use |
|---|---|---|
| `first_received_at`, `last_received_at`, `provenance.received_at` | gateway, when the record arrived | lists, session headings |
| `window_end`, `built`, `occurred` (`earliest`, `latest`) | estimate from the gateway clock and the device's own clock | placing a record on a time axis |
| `…_device_ms`, `provenance.device_built_ms` | device milliseconds since its boot; wraps after 49.7 days | spacing records of one session |
| annotation `created_at` | gateway, when the annotation was stored | audit |
| annotation `occurred_at` | what the user stated, or null | placing the note |

* An estimate is an interval. `earliest: null` means only an upper bound is known: do not draw such a record at a precise
  moment. `method` names how the estimate was made.
* `local_utc_offset_minutes` is the gateway's local offset at the start of the session, for showing the wearer's local
  time in another time zone. It does not follow a later clock change.
* The sessions are ordered by the gateway clock as it was. If that clock was set back, a later boot can carry an earlier
  start; nothing is corrected afterwards. Records inside a session are ordered by the device and are not affected.
* "Sessions of 1 December" in local time is `started_after` = local midnight and `started_before` = the next local
  midnight, both converted to UTC. Consecutive intervals neither repeat nor lose a session. The filter is about when a
  session **started**: a session that began on 30 November and ran into 1 December is not in it.
* `started_before` must be later than `started_after`:

<!-- session-example: invalid_range ErrorResponse -->
```json
{
  "error": {
    "code": "request_validation_failed",
    "message": "The request did not pass validation.",
    "correlation_id": "244c53b9e19d4fd88d6534716eb5be07",
    "retryable": false,
    "details": [
      {
        "location": ["query", "started_before"],
        "issue": "invalid_range",
        "message": "must be later than started_after"
      }
    ]
  }
}
```

## 4. Listing and pagination

`GET /api/v1/sessions?origin=simulated&limit=1`, most recently started first:

<!-- session-example: list_sessions Page<RecordingSession> -->
```json
{
  "items": [
    {
      "session_id": "ses_f9c6da10a46203ab5ca77417",
      "device_id": "dev_8dd2a6e00310729d3c537152",
      "boot_id": "b0071d02",
      "boot_generation": 0,
      "origin": "simulated",
      "firmware_version": "0.7.0",
      "protocol_version": "1.3",
      "hardware_line": "perfboard_p4_as_built",
      "model_identity": "D/stepc-1/f52d357a",
      "first_received_at": "2026-12-01T15:10:00.031000Z",
      "last_received_at": "2026-12-01T15:10:00.031000Z",
      "local_utc_offset_minutes": 60,
      "connections": 1,
      "open": true,
      "coverage": {
        "windows": { "observed": 0, "valid": 0, "withheld": 0, "not_ready": 0 },
        "expected_windows": null,
        "missing_windows_reported": 0,
        "unobserved_ms": null,
        "valid_fraction_of_observed": null
      }
    }
  ],
  "page": {
    "next_cursor": "AfOM56WARC1rAAAAABjbieuTYQYAAgAAAAAAAADtNpc_q5sIa7Fi9t_C-nLQZq_Cllf3pbfo3n5CWzaVdQ",
    "has_more": true,
    "limit": 1
  }
}
```

Every list has this shape. Pass `next_cursor` back unchanged with the **same** path and filters until it is null; the page
size may change.

```ts
type Page<T> = { items: T[]; page: { next_cursor: string | null; has_more: boolean; limit: number } };

async function* pages<T>(path: string, filters: Record<string, string>): AsyncGenerator<T[]> {
  let cursor: string | null = null;
  do {
    const query = new URLSearchParams({ ...filters, ...(cursor ? { cursor } : {}) });
    const r = await api(`${path}?${query}`); // adds the bearer credential
    if (!r.ok) throw await problem(r);
    const body: Page<T> = await r.json();
    yield body.items;
    cursor = body.page.next_cursor;
  } while (cursor !== null);
}
```

| list | order |
|---|---|
| sessions | start, newest first |
| inferences | device sequence number |
| device-status | device time at which the status was built |
| events | device event sequence number |
| gaps, annotations | the order in which the gateway stored them, oldest first |

**What paging guarantees.** Each page is one consistent snapshot; a traversal of several pages is not. An item that was
present for the whole traversal is returned exactly once. An item stored while you page is returned if it sorts after
your position and missed if it sorts before it: new windows of a running session usually appear at the end, a session
that starts meanwhile sorts first and is missed. Start again from the first page to see it. No total is served. Section 5 describes how to keep a list up to date.

**Cursor errors.** Both mean: discard the cursor and start from the first page.

| answer | cause |
|---|---|
| `400 cursor_invalid` | altered, used with another path, session or filter, by another client, or after the client's access changed |
| `410 cursor_expired` | older than 24 hours, or the store was restored |

Do not store cursors across page loads, and never parse one.

A 24-hour session has 17,280 windows: 87 pages of 200 or 35 of 500. Load what the view shows, not the whole session, and
keep at most a few requests in flight.

## 5. Empty, active and incomplete sessions

An empty list is a normal answer:

<!-- session-example: empty Page<RecordingSession> -->
```json
{ "items": [], "page": {"next_cursor": null, "has_more": false, "limit": 50} }
```

| situation | what the API shows | show |
|---|---|---|
| no session matches | `items: []` | "no recordings in this period" |
| a device or origin the credential may not access | `items: []`, like an unknown one | the same |
| a session without windows (a device that only reported its status) | `windows.observed: 0`, `expected_windows: null`, `valid_fraction_of_observed: null` | "no measurements", never 0 % |
| a running session | `open: true`; totals grow between requests | "in progress" |
| a session with losses | `missing_windows_reported` above 0, entries in `gaps` | a visible gap |

### Keeping a session on screen up to date

Nothing is pushed, and **no field of the API says "nothing changed"**. Two different reads are needed:

* a **tail refresh** finds what sorts after the last page you hold. It is cheap and runs often;
* a **reconciliation** reads a list again from its first page and replaces what you hold. Only it finds what was stored
  *before* your position.

| what can change while you look | seen in `get_session` | found by a tail refresh |
|---|---|---|
| a new window, status or event at the end | `last_received_at`; windows also `coverage.windows` | yes |
| a window, status or event delivered late, with a position before your last item | the same | **no** |
| a conflicting re-delivery (the same `record_key`, other content) | `last_received_at` at most; **`coverage.windows` does not change** | only if its position is on the last page or after it |
| a gap | at most `missing_windows_reported` or `unobserved_ms`; most kinds change nothing | yes: gaps are listed in the order they were stored |
| an annotation, from this client or another | **nothing** | yes, for the same reason |

So never make reading a list depend on `coverage.windows.observed` or `last_received_at`: an unchanged value does not
mean that the lists are unchanged (two records can carry the same time of receipt). Overlapping by a fixed number of
windows does not help either: a late record can lie further back than any overlap.

**Hold pages, not a merged list.** Keep each page with the cursor that *requested* it (null for the first). The last
page has `next_cursor: null`, so there is no cursor "after the end"; request the last page again instead. That also
covers a list with a single page, whose request has no cursor.

```ts
type Held<T> = { cursor: string | null; items: T[] };

// Reads from `cursor` to the current end.
async function readFrom<T>(path: string, cursor: string | null): Promise<Held<T>[]> {
  const out: Held<T>[] = [];
  for (;;) {
    const query = new URLSearchParams({ limit: "500", ...(cursor ? { cursor } : {}) });
    const r = await api(`${path}?${query}`);
    if (!r.ok) throw await problem(r);
    const body: Page<T> = await r.json();
    out.push({ cursor, items: body.items });
    cursor = body.page.next_cursor;
    if (cursor === null) return out;
  }
}

const reconcile = <T>(path: string) => readFrom<T>(path, null); // replaces every page

async function refreshTail<T>(path: string, held: Held<T>[]): Promise<Held<T>[]> {
  try {
    return [...held.slice(0, -1), ...(await readFrom<T>(path, held[held.length - 1].cursor))];
  } catch (e) {
    if (isCursorError(e)) return reconcile<T>(path); // 400 cursor_invalid, 410 cursor_expired
    throw e; // keep showing the held pages
  }
}
```

A page holds the items after its cursor up to its last one, so replacing the last page and appending what follows neither
repeats nor drops an item: no merging is needed. If you do merge lists (for example with the live view), two items are
the same record only if `record_key` **and** content are equal. **Never deduplicate by `record_key` alone**: that would
hide a conflicting re-delivery (section 7).

| moment | do |
|---|---|
| the session is opened | `get_session`, then read each list the view shows from its first page |
| every 10 to 30 seconds while it is `open` and the page is visible | `get_session` and a tail refresh of **each** list shown, whatever the totals say |
| about every 5 minutes while it is `open`; when the page becomes visible again; when the view shows that `connections` grew | reconcile the lists shown |
| after a reconciliation, the number of distinct `record_key` among the windows differs from `coverage.windows.observed` | something was stored between the requests: `get_session` and reconcile once more, then leave it to the next interval |
| the user saved an annotation | add the `201` body to the view; the next tail refresh of the annotations returns it too |
| `open` became false | reconcile every list once more, then stop polling |
| a finished session is opened again | load it as if for the first time; do not reuse cursors or assume the lists are as they were |
| a cursor is refused (`400`, `410`) | reconcile; cursors are valid for 24 hours |
| the credential was lost because a backup was restored | after enrolment, drop everything held, sessions included, and load again: a session can hold fewer records than before, or be gone |
| `404 session_not_found` | section 12; stop polling |

What this does and does not guarantee:

* A reconciliation returns every item that was stored before its first request and still exists. What is stored while it
  runs may or may not be in it (section 4). The equality of the window count above is a plausibility check: it says
  nothing about conflicts, events, status records, gaps or annotations.
* Between two reconciliations the view can lack late records. Do not promise "complete" for an open session.
* `open: false` is not a seal. Records of the earlier boot that were still queued in the gateway can be stored shortly
  after the next boot began, gaps can be added, and annotations can be added at any time. That is why a reopened session
  is loaded again.

Cost: a 24-hour session is 35 pages of 500 windows. A reconciliation every 5 minutes is far below the limit of 20 reads per
second, but send its pages one after another. For a long session reconcile only the lists on screen. Use the live view for
current values.

## 6. Coverage: what is and is not known

| field | meaning | never |
|---|---|---|
| `windows.observed` | windows the gateway received; the sum of the three states | |
| `windows.valid` | windows with a score | |
| `windows.withheld`, `windows.not_ready` | windows the device produced without a score | count as calm, normal or zero |
| `expected_windows` | windows a loss-free recording has from the first to the last one received; null without windows | treat null as 0 |
| `missing_windows_reported` | missing windows the device reported or the sequence numbers show | assume it equals `expected - observed` |
| `unobserved_ms` | time without a link as the device reported it; **null means it reported none**, which is not the same as 0 | show null as "none" |
| `valid_fraction_of_observed` | `valid / observed`; null without windows | present as the share of the day |

Show the coverage beside every summary built from windows: "42 of 60 minutes measured" is honest, a bare average is not.

## 7. Inference windows

`GET /api/v1/sessions/{session_id}/inferences?limit=1`:

<!-- session-example: list_session_inferences Page<InferenceWindowRecord> -->
```json
{
  "items": [
    {
      "record": "inference_window",
      "provenance": {
        "origin": "simulated",
        "record_type": "inference",
        "record_key": "inf:b0071d01:0",
        "boot_id": "b0071d01",
        "boot_generation": 0,
        "connection_id": "con_566651794ae5964931b95134",
        "ble_session_id": 1,
        "transport_seq": 1,
        "protocol_minor": 3,
        "device_built_ms": 6000,
        "received_at": "2026-12-01T12:00:00.003000Z",
        "snapshot": false,
        "diagnostic_build": false
      },
      "window": {
        "device_seq": 0,
        "window_index": 0,
        "window_end_device_ms": 6000,
        "phase": "running",
        "calibration": { "state": "valid", "flags": [], "flags_raw": 0 },
        "inference": { "state": "valid", "reasons": [], "reasons_raw": 0 },
        "score": {
          "logit": -0.75,
          "threshold": 0.06438760459423065,
          "kind": "uncalibrated_logit"
        },
        "features": {
          "hr_mean_bpm": 71.5,
          "eda_slope_rel": 0.009999999776482582,
          "scr_count_rel": 1.0
        },
        "decision": { "window_alert": true, "smoothed_alert": false },
        "alert": { "state": "none", "actuator_requested": false },
        "signal": {
          "ppg_quality": 0.8999999761581421,
          "ppg_beats": 35,
          "ppg_rate_hz": 99.80000305175781,
          "eda_mean_us": 2.0,
          "eda_range_us": 0.10000000149011612,
          "motion_sd_g": 0.009999999776482582
        },
        "health": {
          "windows_total": 50,
          "windows_valid": 42,
          "windows_withheld": 3,
          "windows_not_ready": 5,
          "alerts_raised": 0,
          "ppg_invalid_samples": 0,
          "eda_invalid_samples": 0,
          "bvp_filter_resets": 0,
          "eda_filter_resets": 0,
          "cal_attempts": 0,
          "cal_rejections": 0,
          "cal_interruptions": 0
        }
      },
      "window_end": {
        "earliest": "2026-12-01T11:59:45.004000Z",
        "latest": "2026-12-01T12:00:00.004000Z",
        "method": "receipt_bounded_provisional_delivery_limit"
      }
    }
  ],
  "page": {
    "next_cursor": "AfOM56WARC1rAAAAAAAAAAAAAAAAAgAAAAAAAACfkBYrRrZ1h4WuMib6ac_oIyYTNc2pJLMTSYwqzSwdhw",
    "has_more": true,
    "limit": 1
  }
}
```

* `inference.state` decides how to read the window:

  | `state` | meaning | show |
  |---|---|---|
  | `valid` | the device computed a score | the value |
  | `withheld` | the device had a reason not to (`reasons`, for example `ppg_contact`) | "not measured" with the reason |
  | `not_ready` | the device was still warming up or calibrating | "getting ready" |

* A withheld value is **null, never zero**. Leave a break in the line; do not connect the points on both sides.
* `score.logit` is an uncalibrated model output compared with `threshold`. It is not a probability, a percentage or a
  stress level, and must not be displayed as one. It is not a medical measurement.
* `decision` and `alert` are what the device decided then. Do not recompute them.
* `actuator_requested` says what the policy asked for, not that the wearable vibrated.
* Two items with the same `provenance.record_key` are a conflicting re-delivery: the gateway received two versions of one
  window and kept both. The first is the one the coverage counts. Show that one, and mark the window as inconsistent.

A withheld window (`?state=withheld`):

<!-- session-example: withheld InferenceWindowRecord -->
```json
{
  "record": "inference_window",
  "provenance": {
    "origin": "simulated",
    "record_type": "inference",
    "record_key": "inf:b0071d01:3",
    "boot_id": "b0071d01",
    "boot_generation": 0,
    "connection_id": "con_566651794ae5964931b95134",
    "ble_session_id": 1,
    "transport_seq": 6,
    "protocol_minor": 3,
    "device_built_ms": 21002,
    "received_at": "2026-12-01T12:00:00.013000Z",
    "snapshot": false,
    "diagnostic_build": false
  },
  "window": {
    "device_seq": 3,
    "window_index": 42,
    "window_end_device_ms": 21002,
    "phase": "running",
    "calibration": { "state": "valid", "flags": [], "flags_raw": 0 },
    "inference": { "state": "withheld", "reasons": ["ppg_contact"], "reasons_raw": 8 },
    "score": { "logit": null, "threshold": 0.06438760459423065, "kind": "uncalibrated_logit" },
    "features": { "hr_mean_bpm": null, "eda_slope_rel": 0.009999999776482582, "scr_count_rel": 1.0 },
    "decision": { "window_alert": null, "smoothed_alert": null },
    "alert": { "state": "none", "actuator_requested": false },
    "signal": {
      "ppg_quality": 0.8999999761581421,
      "ppg_beats": null,
      "ppg_rate_hz": 99.80000305175781,
      "eda_mean_us": 2.0,
      "eda_range_us": 0.10000000149011612,
      "motion_sd_g": 0.009999999776482582
    },
    "health": {
      "windows_total": 0,
      "windows_valid": 0,
      "windows_withheld": 0,
      "windows_not_ready": 0,
      "alerts_raised": 0,
      "ppg_invalid_samples": 0,
      "eda_invalid_samples": 0,
      "bvp_filter_resets": 0,
      "eda_filter_resets": 0,
      "cal_attempts": 0,
      "cal_rejections": 0,
      "cal_interruptions": 0
    }
  },
  "window_end": {
    "earliest": "2026-12-01T11:59:45.014000Z",
    "latest": "2026-12-01T12:00:00.014000Z",
    "method": "receipt_bounded_provisional_delivery_limit"
  }
}
```

## 8. Device status

`GET /api/v1/sessions/{session_id}/device-status`. The fields are those of the device health view
([frontend-device-integration.md](frontend-device-integration.md) section 10), as they were at that time:

<!-- session-example: list_session_status Page<DeviceStatusRecord> -->
```json
{
  "items": [
    {
      "record": "device_status",
      "provenance": {
        "origin": "simulated",
        "record_type": "device_status",
        "record_key": "sts:b0071d01:16001:12b886d976bda28a",
        "boot_id": "b0071d01",
        "boot_generation": 0,
        "connection_id": "con_566651794ae5964931b95134",
        "ble_session_id": 1,
        "transport_seq": 4,
        "protocol_minor": 3,
        "device_built_ms": 16001,
        "received_at": "2026-12-01T12:00:00.009000Z",
        "snapshot": false,
        "diagnostic_build": false
      },
      "status": {
        "build": "normal",
        "window_index": 36,
        "reliability": {
          "state": "startup",
          "state_ms": 250,
          "inference_eligible": false,
          "faults": ["power_interlock"],
          "faults_raw": 128,
          "transitions": 3,
          "illegal_transitions": 0
        },
        "calibration": {
          "valid": false,
          "progress_permille": 502,
          "warmup_permille": 1000,
          "last_outcome": "none",
          "last_rejection_flags_raw": 0,
          "last_invalidation": "none",
          "accepted": 0,
          "rejected": 0,
          "interrupted": 0,
          "invalidations": 0,
          "recal_requests": 0
        },
        "sensors": {
          "ppg": {
            "status": "ok",
            "attempts": 0,
            "recoveries": 0,
            "faults": 0,
            "comm_errors": 0
          },
          "eda": {
            "status": "ok",
            "attempts": 0,
            "recoveries": 0,
            "faults": 0,
            "comm_errors": 0
          },
          "imu": { "status": "present_unvalidated", "read_errors": 0 }
        },
        "motion_quality": "unvalidated",
        "alert": {
          "state": "idle",
          "inhibit": [
            "not_ready",
            "invalid_window",
            "not_calibrated",
            "no_active_alert",
            "power_interlock"
          ],
          "inhibit_raw": 684,
          "actuator_permitted": false,
          "policy_output": false,
          "actuator_commanded": false,
          "cooldown_remaining_ms": null,
          "fresh_valid_windows": 0,
          "started": 0,
          "ended": 0,
          "dismissals": 0,
          "rate_limited": 0,
          "budget_exhausted": 0,
          "fault_inhibitions": 0,
          "activations": 0,
          "max_on_trips": 0
        },
        "watchdog": {
          "subscribed": true,
          "timeout_s": 5,
          "stale_limit_ms": 2500,
          "feeds": 0,
          "withheld": 0,
          "stall_events": 0,
          "max_gap_ppg_ms": 0,
          "max_gap_eda_ms": 0
        },
        "reset": {
          "reason": "power_on",
          "class": "power_on",
          "consecutive_abnormal": 0,
          "latched": false
        },
        "hardware": {
          "board": "xiao_esp32c3_p4_as_built",
          "hw_revision": "perfboard_p4_as_built",
          "pin_profile": "perfboard_p4_as_built_wiring_confirmed",
          "pins_confirmed": true,
          "physical_verification": "not_verified_by_firmware",
          "permissions": {
            "eda_excitation": true,
            "finger_eda": false,
            "power_sense": true,
            "status_led": true,
            "motor": true,
            "bench_only": false
          },
          "eda": {
            "topology": "switched",
            "excitation": "idle",
            "excitation_fault": "none",
            "selects": 3,
            "discarded_conversions": 17,
            "wrist_last_valid": false,
            "finger": "not_permitted"
          },
          "power": {
            "sensed": true,
            "usb": "absent",
            "battery_mv": null,
            "battery_state": "not_fitted",
            "interlock_active": true,
            "interlock": ["battery_not_fitted"],
            "interlock_raw": 64,
            "interlock_epoch": 2
          },
          "actuator": {
            "backend": "pwm",
            "configured": true,
            "fault": "none",
            "cap_trips": 1,
            "stale_callbacks": 0,
            "output_basis": "commanded_not_measured"
          },
          "status_led": "power_inhibit",
          "event_button": { "events": 4, "stuck": false }
        },
        "diagnostic_measurements": {
          "skin_temp_c": 31.25,
          "skin_temp_status": "uncalibrated_beta",
          "supply_v": 3.299999952316284
        }
      },
      "built": {
        "earliest": "2026-12-01T11:59:45.010000Z",
        "latest": "2026-12-01T12:00:00.010000Z",
        "method": "receipt_bounded_provisional_delivery_limit"
      }
    }
  ],
  "page": { "next_cursor": null, "has_more": false, "limit": 200 }
}
```

* A status describes the moment it was built. Do not extend it to the next one across a gap.
* `battery_mv: null` with `battery_state: "not_fitted"` means that this hardware cannot measure its battery. Show "not
  available", not 0 % or empty.
* `actuator.output_basis: "commanded_not_measured"`: no field proves that the wearable vibrated.

## 9. Events

`GET /api/v1/sessions/{session_id}/events?kind=button`:

<!-- session-example: list_session_events Page<DeviceEventRecord> -->
```json
{
  "items": [
    {
      "record": "device_event",
      "provenance": {
        "origin": "simulated",
        "record_type": "event",
        "record_key": "evt:b0071d01:0",
        "boot_id": "b0071d01",
        "boot_generation": 0,
        "connection_id": "con_566651794ae5964931b95134",
        "ble_session_id": 1,
        "transport_seq": 5,
        "protocol_minor": 3,
        "device_built_ms": 16002,
        "received_at": "2026-12-01T12:00:00.011000Z",
        "snapshot": false,
        "diagnostic_build": false
      },
      "event": {
        "event_seq": 0,
        "event_device_ms": 16002,
        "payload": {
          "kind": "button",
          "press": true,
          "button_seq": 9,
          "semantics": "generic_marker_no_command"
        }
      },
      "occurred": {
        "earliest": null,
        "latest": "2026-12-01T12:00:00.012000Z",
        "method": "receipt_upper_bound_only"
      }
    }
  ],
  "page": { "next_cursor": null, "has_more": false, "limit": 200 }
}
```

`payload.kind` selects the shape of `payload`. Ignore a kind you do not know instead of failing. `button` is a generic
marker without a meaning of its own. An `alert_state` event records a state change of the device's alert manager, not that
the wearer noticed anything. `occurred` usually has only an upper bound: an event can be delivered long after it happened.

## 10. Gaps

`GET /api/v1/sessions/{session_id}/gaps` lists what the gateway knows it did not observe:

<!-- session-example: list_session_gaps Page<DataGap> -->
```json
{
  "items": [
    {
      "kind": "inference_sequence_gap",
      "boot_id": "b0071d01",
      "boot_generation": 0,
      "connection_id": "con_566651794ae5964931b95134",
      "records_missing": 4,
      "record_type": "inference",
      "first_missing_seq": 5,
      "last_missing_seq": 8,
      "device_duration_ms": null,
      "interval": null,
      "detected_at": "2026-12-01T12:00:00.017000Z",
      "detail": "inference sequence jumped within the boot"
    },
    {
      "kind": "device_reported_missed",
      "boot_id": "b0071d01",
      "boot_generation": 0,
      "connection_id": "con_bbfdcbb03087f9a80bf594c0",
      "records_missing": 120,
      "record_type": "inference",
      "first_missing_seq": null,
      "last_missing_seq": null,
      "device_duration_ms": null,
      "interval": null,
      "detected_at": "2026-12-01T12:10:00.023000Z",
      "detail": "inference windows produced but not delivered"
    },
    {
      "kind": "disconnected_interval",
      "boot_id": "b0071d01",
      "boot_generation": 0,
      "connection_id": "con_bbfdcbb03087f9a80bf594c0",
      "records_missing": null,
      "record_type": null,
      "first_missing_seq": null,
      "last_missing_seq": null,
      "device_duration_ms": 600000,
      "interval": null,
      "detected_at": "2026-12-01T12:10:00.024000Z",
      "detail": "the device had no session"
    }
  ],
  "page": { "next_cursor": null, "has_more": false, "limit": 200 }
}
```

* **null means unknown.** `records_missing: null` is not "none", and a gap without sequence numbers or an `interval` has
  no known position: list it with the session, do not draw it at an invented place.
* Several gaps can describe one interruption, as the last two above do (the count and the duration of the same
  absence). Do not add up counts of different kinds; `coverage.missing_windows_reported` is the total of missing windows.
* A gap with sequence numbers belongs between the windows with the neighbouring `device_seq`.
* `detail` is a technical note for diagnostics. Choose the wording for the user from `kind`; show an unknown kind as
  "data missing".
* An empty list means that no loss was detected, not that nothing was lost.

Five different things that must look different:

| situation | how it appears |
|---|---|
| measured zero | a number `0` |
| withheld by the device | a window with `state: "withheld"` and null values |
| not ready | a window with `state: "not_ready"` |
| produced and lost | no window, and a gap |
| not available on this hardware | null with a state such as `not_fitted` |

## 11. Annotations

An annotation is the user's own note on a session. It never changes a record, a score or the device, and it is not a label
for the model.

```ts
const key = crypto.randomUUID(); // one key per note the user saves, kept until it is answered
const r = await api(`/api/v1/sessions/${sessionId}/annotations`, {
  method: "POST",
  headers: { "Content-Type": "application/json", "Idempotency-Key": key },
  body: JSON.stringify({ occurred_at: "2026-12-01T12:05:00Z", category: "activity", text: "Walked to the station" }),
});
```

The request body (all three fields are required; `occurred_at` may be null):

<!-- session-example: annotation_request AnnotationCreate -->
```json
{ "occurred_at": "2026-12-01T12:05:00Z", "category": "activity", "text": "Walked to the station" }
```

`201`:

<!-- session-example: create_session_annotation UserAnnotation -->
```json
{
  "annotation_id": "ann_b5e3c5d1a6c2375205e2dde1",
  "session_id": "ses_1df33b8a2830d0eab89eadcf",
  "created_at": "2026-12-23T16:12:48.228238Z",
  "occurred_at": "2026-12-01T12:05:00Z",
  "category": "activity",
  "text": "Walked to the station"
}
```

| field | rule |
|---|---|
| `text` | 1 to 500 characters (Unicode code points, `[...text].length` in JavaScript, not `text.length`); at least one that is not white space; no control characters except tab and line breaks. Stored exactly as sent: nothing is trimmed or normalised |
| `category` | `note`, `activity` or `context` |
| `occurred_at` | when it happened, as the user says; null if not stated. It may lie outside the session. Do not fill in the current time unless the user confirmed it |
| `annotation_id`, `session_id`, `created_at` | set by the backend; sending them (or any other field) answers `422` |

An annotation cannot be changed or deleted on its own in this release: ask for confirmation before saving, and do not
offer an edit button. It is deleted with its session.

A refused text (the text itself is not repeated in the answer):

<!-- session-example: invalid_text ErrorResponse -->
```json
{
  "error": {
    "code": "request_validation_failed",
    "message": "The request did not pass validation.",
    "correlation_id": "ca44c199b7684f838319eecb2e5ab014",
    "retryable": false,
    "details": [
      {
        "location": ["body", "text"],
        "issue": "value_error",
        "message": "Value error, an annotation needs at least one character that is not white space"
      }
    ]
  }
}
```

### Retrying safely

Without an answer (timeout, network error, `503` with `retryable: true`), send the **same** request with the **same** key.
If the first attempt was stored, the answer is `201` with that annotation; otherwise it is stored now. Either way there is
one annotation.

| case | answer |
|---|---|
| same key, same session and content, within 24 hours | `201`, the annotation stored first |
| same key, other content or another session | `422 idempotency_key_reused`: use a new key |
| same key after 24 hours, after a restore, or from another client | a new annotation |
| no key | every request stores an annotation |

<!-- session-example: key_reused ErrorResponse -->
```json
{
  "error": {
    "code": "idempotency_key_reused",
    "message": "This Idempotency-Key was used with a different request.",
    "correlation_id": "6e7c88cbba094738a21cf9068e85fa54",
    "retryable": false,
    "details": []
  }
}
```

A key has 16 to 64 characters of `A-Z a-z 0-9 _ -`; `crypto.randomUUID()` fits. After any `4xx` this request stored
nothing, and its key is still unused unless the answer was `idempotency_key_reused`.

### Listing and display

`GET /api/v1/sessions/{session_id}/annotations`, oldest first by the time they were stored (sort by `occurred_at`
yourself if the view needs it):

<!-- session-example: list_session_annotations Page<UserAnnotation> -->
```json
{
  "items": [
    {
      "annotation_id": "ann_b5e3c5d1a6c2375205e2dde1",
      "session_id": "ses_1df33b8a2830d0eab89eadcf",
      "created_at": "2026-12-23T16:12:48.228238Z",
      "occurred_at": "2026-12-01T12:05:00Z",
      "category": "activity",
      "text": "Walked to the station"
    }
  ],
  "page": { "next_cursor": null, "has_more": false, "limit": 200 }
}
```

**The text is untrusted.** It can contain mark-up, quotes, right-to-left marks and emoji. Render it as text
(`element.textContent = a.text`, or the default escaping of the framework), never with `innerHTML` or an equivalent, never
in a URL, a style or an attribute built from strings. Set `dir="auto"` and `white-space: pre-wrap` on its element. Do not
put it in analytics, error reports, logs or `localStorage`: it is personal data.

### Limits

| limit | refusal | what to do |
|---|---|---|
| 1,000 annotations in one session | `409 annotation_session_limit_reached` | keep the text in the form and say that this recording has the maximum number of notes. Other sessions are unaffected |
| 64 MiB of storage for all annotations of the gateway | `409 annotation_storage_limit_reached` | the same, for every session. Room appears only when recordings are deleted by retention or, for the replay information, after 24 hours |

<!-- session-example: session_limit ErrorResponse -->
```json
{
  "error": {
    "code": "annotation_session_limit_reached",
    "message": "This session holds the maximum number of annotations. Nothing was stored.",
    "correlation_id": "6e7c88cbba094738a21cf9068e85fa54",
    "retryable": false,
    "details": []
  }
}
```

Both have `retryable: false`: do not repeat the request automatically. Nothing was stored, and nothing already stored is
affected: existing annotations stay readable, no annotation is ever deleted to make room, and recording continues. A
retry of a note that **was** stored still answers `201` at a limit, and a changed request with a used key still answers
`422`. The storage limit is counted by a conservative charge per annotation (about 0.4 to 5.6 KB, depending on the length
of the text and whether a key was sent), so there is no exact number to show. An annotation is not announced by any
change notice in this release: another tab or client sees it when it reads the list again.

## 12. Errors, expiry and loss of access

| status and code | meaning | do |
|---|---|---|
| `401 unauthenticated` | the access credential expired or was revoked | refresh once and repeat; if that fails, sign in again and clear the history from memory |
| `403 forbidden` | the scope is missing | hide the control; `read` for lists, `write` for annotations |
| `403 consent_required` | only for a new annotation, since 25 Dec 2026: the user has not consented to local storage. Reading needs no consent | keep the text in the form, explain, and offer the question ([frontend-privacy-consent-integration.md](frontend-privacy-consent-integration.md)) |
| `404 session_not_found` | no such session, deleted by retention, **or not accessible**; the three are not distinguished | "This recording is not available"; remove it from the view |
| `400 cursor_invalid`, `410 cursor_expired` | section 4 | first page |
| `422 request_validation_failed` | `details` names the field | correct the request; do not retry unchanged |
| `422 idempotency_key_reused` | section 11 | new key |
| `409 annotation_session_limit_reached`, `409 annotation_storage_limit_reached` | section 11, limits | keep the text, tell the user; do not retry automatically |
| `429 rate_limited` | too many requests | wait `Retry-After` seconds |
| `503`, `retryable: true` | stopping, or a read or write failed | wait `Retry-After`, then repeat (annotations with the same key) |
| `503`, `retryable: false` | the encrypted store is disabled, or nearly full (the rest is kept for recording) | show the message; reads still work when the store is full |

<!-- session-example: session_not_found ErrorResponse -->
```json
{
  "error": {
    "code": "session_not_found",
    "message": "No such recording session.",
    "correlation_id": "b625ab2a71b14c76b1ee4879da8ae45f",
    "retryable": false,
    "details": []
  }
}
```

Branch on `error.code`, never on `message`. `correlation_id` helps to find the request in the backend log.

| change | effect on the history |
|---|---|
| the device is revoked | stays readable, annotations still possible; `open` becomes false |
| the device needs reauthorisation after a restore | the same; identifiers unchanged |
| a backup is restored | every client must enrol again; cursors and idempotency keys are void; what was stored after the backup is gone. Drop everything cached |
| the client loses access to a device or origin | its sessions disappear from lists and answer `404`; cursors answer `400` |
| consent to local storage is withdrawn | everything stored stays readable; nothing is added: no new records, and no new annotations |
| retention deletes a session | `404`, with its annotations |

### Screen states

| state | when | show |
|---|---|---|
| loading | the first page is on its way | a placeholder, not an empty list |
| loading more | a further page is on its way | the items so far, and progress at the end |
| empty | `items: []` on the first page | section 5 |
| partial | a further page failed | the items so far and "could not load more", with a retry from the same cursor |
| error | the first page failed | the table above |

## 13. Checklist

1. Simulated and synthetic sessions are labelled and never mixed with live ones.
2. No null is drawn as 0, and lines break at withheld windows and gaps.
3. Coverage is visible beside every summary.
4. `open` is not presented as "connected".
5. Annotations are sent with a key, retried with the same key, and rendered as text.
6. `404`, `410` and a lost credential clear what they invalidate.
7. An open session is refreshed at its tail and reconciled from the first page (section 5); versions of one window are
   both kept.
8. No score is shown as a probability, a diagnosis or a medical value.
