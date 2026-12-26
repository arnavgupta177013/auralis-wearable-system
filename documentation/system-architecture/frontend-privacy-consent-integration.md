# Frontend consent, privacy and retention integration guide

| item | value |
|---|---|
| audience | the frontend developer of the companion application (browser client) |
| status | served since 25 Dec 2026; verified with synthetic recordings only. The wording of the notices is a draft that the project owner has not approved yet (section 3) |
| contract | `software/backend/contracts/openapi/implemented-v1.json` (served operations); schemas `ConsentRecord`, `ConsentChange`, `PrivacySummary` and `RetentionSettings` in `contracts/schemas/`; notices in `contracts/catalogue/consent-notices.json`; [application-api-contract.md](application-api-contract.md) section 1.5 |
| prerequisites | [frontend-authentication-integration.md](frontend-authentication-integration.md) (enrolment, scopes, refresh) |
| what the frontend owns | the screens, showing the whole notice before asking, confirmation before a consequence that cannot be undone |
| what the backend owns | the decisions, their storage and their enforcement. The frontend never keeps a consent of its own and never infers one |

The JSON examples are answers of the real application to a synthetic history. An automated test validates them against
the generated schemas and compares them with the application's answers to the same requests.

## 1. Operations

All need `Authorization: Bearer <access credential>`.

| operation | request | scope | body | success |
|---|---|---|---|---|
| `list_consents` | `GET /api/v1/consents` | `read` | - | 200 `ConsentRecord[]` |
| `grant_consent` | `POST /api/v1/consents` | `write` | `ConsentChange` | 201 `ConsentRecord`; `Location` is the list |
| `withdraw_consent` | `POST /api/v1/consents/{purpose}/withdrawal` | `write` | - | 200 `ConsentRecord` |
| `get_privacy_summary` | `GET /api/v1/privacy` | `read` | - | 200 `PrivacySummary` |
| `replace_retention` | `PUT /api/v1/privacy/retention` | `admin` | `RetentionSettings` | 200 `RetentionSettings` |

None has a query parameter; one that is sent answers `422`. None takes an `Idempotency-Key`: repeating a decision that is
already in force changes nothing and answers the stored record. Rate limits are the usual ones: 20 reads per second
(burst 40), 2 changes per second (burst 4).

`admin` is not part of a normal enrolment (`read`, `write`, `export`). An application that offers the retention setting
asks for it in `request_enrolment_code`; a client that is already enrolled has to enrol again to get it. Without it, show
the setting and leave out its control.

## 2. Three purposes, three states

Signing in is not consent, and neither is a registered device. A decision belongs to the **local user of this gateway**:
every enrolled application sees the same one, and signing out, renewing or revoking a client changes nothing.

| purpose | without it | when it is withdrawn |
|---|---|---|
| `local_storage` | no device is connected (`request_connection`), nothing is recorded, no annotation is stored (`create_session_annotation`): `403 consent_required` | recording stops, open connections close, nothing more is stored |
| `analytics` | `get_session_analytics` and `get_trends` answer `403 consent_required` | the same, also for a request that is being computed |
| `export` | nothing yet: exports are not served in this release. The choice is stored and will apply to them | the same |

No purpose implies another. Analytics can be consented to without storage: the summaries then cover what was stored before.

A new installation answers:

<!-- privacy-example: list_consents_new list<ConsentRecord> -->
```json
[
  { "purpose": "local_storage", "status": "not_asked", "policy_version": "local-storage-1", "changed_at": null },
  { "purpose": "analytics", "status": "not_asked", "policy_version": "analytics-1", "changed_at": null },
  { "purpose": "export", "status": "not_asked", "policy_version": "export-1", "changed_at": null }
]
```

The list always has all three, in this order. Only `granted` permits anything. Show the states like this:

| `status` | `changed_at` | meaning | show |
|---|---|---|---|
| `not_asked` | `null` | the user was never asked | the notice and the question |
| `not_asked` | a time | an earlier consent ended without the user: the notice changed, or a backup was restored | "Please decide again", the notice and the question |
| `granted` | a time | consent in force since then | "Allowed since ...", with a way to withdraw |
| `withdrawn` | a time | the user refused, before or after having agreed | "Not allowed since ...", with a way to agree |

Treat an unknown state, a missing entry and every failed request as **not granted**.

## 3. The notice and its version

`policy_version` is the version of the notice **in force**, in every state. It is not the version of an old consent.

| purpose | version now |
|---|---|
| `local_storage` | `local-storage-1` |
| `analytics` | `analytics-1` |
| `export` | `export-1` |

The texts are in `contracts/catalogue/consent-notices.json`, one for each version. Ship that file with the application and
look the text up by `policy_version`:

1. Read `list_consents`.
2. If the application has the text of that version, show it **in full**, then ask. The button that agrees must not be
   preselected, and refusing must be as easy as agreeing.
3. If it does not have it, the backend is newer than the application. Do not ask; say that the application needs an update.
4. Send the version whose text was on the screen, not the one that a later answer names.

Never send a version whose text the user has not seen. The backend cannot check that; it only knows what was sent.

When a text changes, its version changes. A consent to the old one then ends (`not_asked` with a time) and has to be asked
for again. It is never carried over.

**The texts are technical drafts.** They state what the software does. Their wording needs the approval of the project
owner before anybody is asked for a real consent. Do not shorten or rephrase them in the application: a changed text is
another notice. Do not write that this consent makes the application compliant with a law, and do not present it as the
consent to take part in a study. That is a separate process outside this application.

## 4. Asking and withdrawing

<!-- privacy-request: ConsentChange -->
```json
{ "purpose": "local_storage", "policy_version": "local-storage-1" }
```

`201`:

<!-- privacy-example: grant_consent ConsentRecord -->
```json
{
  "purpose": "local_storage",
  "status": "granted",
  "policy_version": "local-storage-1",
  "changed_at": "2026-12-25T15:20:04.700938Z"
}
```

Ask for one purpose at a time and only when it is needed: `local_storage` before the first connection, `analytics` when
the user opens the analytics screen. One "agree to all" button would not be three decisions.

If the version is not the one in force, for example because the backend was updated while the page was open:

<!-- privacy-example: other_version ErrorResponse -->
```json
{
  "error": {
    "code": "request_validation_failed",
    "message": "The request did not pass validation.",
    "correlation_id": "6ae9dd0bef2d42c38441a18475452043",
    "retryable": false,
    "details": [
      {
        "location": ["body", "policy_version"],
        "issue": "unsupported_policy_version",
        "message": "is not the version of the notice in force; list_consents names it"
      }
    ]
  }
}
```

Read `list_consents` again and start over with the new notice. Never repeat the request with the new version by itself.

Withdrawing is `POST /api/v1/consents/analytics/withdrawal` without a body. `200`:

<!-- privacy-example: withdraw_consent ConsentRecord -->
```json
{
  "purpose": "analytics",
  "status": "withdrawn",
  "policy_version": "analytics-1",
  "changed_at": "2026-12-25T15:20:05.391845Z"
}
```

It may also be sent while the state is `not_asked`: that records a refusal, and the user need not be asked at every start.

**What the user should know before confirming a withdrawal of `local_storage`:** recording stops on all devices; what
arrives from then on is lost for good, because the wearable keeps no history; **what is already stored stays**. The
answer comes within 2 seconds, normally at once. From the answer on nothing more is stored, even if the radio link of a
device needs a little longer to close.

**A withdrawal deletes nothing.** Do not word it as "delete my data". Stored recordings remain readable in the session
history until a retention limit removes them (section 6); a deletion request is planned and not served yet.

**After a new grant** nothing resumes by itself: the devices stay disconnected until `request_connection` is sent, and a
request for analytics that was refused has to be sent again. The interval in between remains a gap.

## 5. What the gateway holds

<!-- privacy-example: get_privacy_summary PrivacySummary -->
```json
{
  "devices": 2,
  "sessions": 4,
  "records": 41,
  "oldest_record_at": "2026-12-01T09:59:40.002000Z",
  "storage_bytes": 516728,
  "retention": { "records_days": 3650, "logs_days": 14 },
  "encryption_at_rest": "application_encrypted",
  "consents": [
    { "purpose": "local_storage", "status": "granted", "policy_version": "local-storage-1", "changed_at": "2026-12-25T15:20:05.332491Z" },
    { "purpose": "analytics", "status": "granted", "policy_version": "analytics-1", "changed_at": "2026-12-25T15:20:05.348903Z" },
    { "purpose": "export", "status": "not_asked", "policy_version": "export-1", "changed_at": null }
  ]
}
```

| field | counts | does not count |
|---|---|---|
| `devices` | registrations, also revoked ones and those that a restore brought back | candidates of a scan |
| `sessions` | recording sessions of every origin (`device_live`, `device_synthetic`, `simulated`) | sessions that retention has deleted |
| `records` | the device records in those sessions: windows, status, events, diagnostics, conflicting re-deliveries | gaps, annotations, consents, credentials |
| `oldest_record_at` | when the gateway received the first record of the oldest session; `null` without a session | |
| `storage_bytes` | the size of the database files of the gateway now | backups, logs, databases set aside by a restore |
| `encryption_at_rest` | `application_encrypted`: checked on the file itself for this answer. `none`: say so plainly | the backups, which are encrypted as well |

* The file does not shrink when recordings are deleted: the space is used again. Do not present a constant
  `storage_bytes` as a failed deletion, and do not divide it by the number of records.
* A credential that is limited to some devices or origins gets the numbers of those only, and an estimate for
  `storage_bytes`. In this release every enrolled application sees everything.
* **Say that backups exist.** Encrypted copies on the same computer (at most 3 by default) keep what they held when they
  were made, also recordings that have been deleted since, until newer ones replace them. The summary cannot count them.

An empty gateway is a valid answer, not an error:

<!-- privacy-example: get_privacy_summary_empty PrivacySummary -->
```json
{
  "devices": 0,
  "sessions": 0,
  "records": 0,
  "oldest_record_at": null,
  "storage_bytes": 374736,
  "retention": { "records_days": null, "logs_days": 14 },
  "encryption_at_rest": "application_encrypted",
  "consents": [
    { "purpose": "local_storage", "status": "not_asked", "policy_version": "local-storage-1", "changed_at": null },
    { "purpose": "analytics", "status": "not_asked", "policy_version": "analytics-1", "changed_at": null },
    { "purpose": "export", "status": "not_asked", "policy_version": "export-1", "changed_at": null }
  ]
}
```

## 6. Retention

<!-- privacy-request: RetentionSettings -->
```json
{ "records_days": 365, "logs_days": 14 }
```

`200` answers what is stored:

<!-- privacy-example: replace_retention RetentionSettings -->
```json
{
  "records_days": 3650,
  "logs_days": 14
}
```

`PUT` replaces both values, so always send both; take the one the user did not change from the last answer.

| field | values | effect |
|---|---|---|
| `records_days` | whole days from 1 to 3650 | recordings are **deleted for good** once their last record is older |
| `records_days` | `null` (the default) | "Keep until I delete them" |
| `logs_days` | whole days from 1 to 90 (default 14) | **none in this release**: the setting is stored for a deployment that keeps log files, and this backend writes none. Leave it out of the screen or say so |

There is no "0 days": zero, an empty string, a number as text and a fraction are refused, never read as "keep":

<!-- privacy-example: days_out_of_range ErrorResponse -->
```json
{
  "error": {
    "code": "request_validation_failed",
    "message": "The request did not pass validation.",
    "correlation_id": "e24201208e3c4fd5a69e218f6ddc870f",
    "retryable": false,
    "details": [
      {
        "location": ["body", "records_days"],
        "issue": "greater_than_equal",
        "message": "Input should be greater than or equal to 1"
      }
    ]
  }
}
```

What the user should know:

* A recording session is deleted as a whole, with its windows, events, gaps, annotations and its part of the trends. Its
  age counts from its **last** record. A session of a connected device is never deleted.
* The deletion runs in the background, 60 seconds after the start and then every 60 minutes, only while the gateway
  runs. The `200` means that the setting is stored, not that anything is deleted yet. Do not show progress.
* A full disk or database deletes nothing by itself, with or without a limit.
* A longer or removed limit is respected at once: whatever is not deleted by then stays. What is deleted cannot be
  brought back.

**Ask for confirmation** whenever `records_days` goes from `null` to a number or to a smaller one, and name the
consequence: "Recordings whose last data are older than 90 days will be permanently deleted within about an hour, with
your notes." There is no operation that says how many that would be. `list_sessions` with `started_before` set to the
limit gives an upper bound for one origin, because a session that began earlier may still have newer data. Keeping longer
needs no confirmation.

If the answer to `replace_retention` is missing or a `503`, the limit may be stored: read `get_privacy_summary` and show the
limit it names. A request that shortens it is sent again only after a new confirmation.

After a deletion, `get_session` and everything below it answer `404 session_not_found`, lists and trends no longer contain
it, and an open cursor may answer `410 cursor_expired`. Load again.

## 7. Errors

| answer | meaning | the interface |
|---|---|---|
| `401 unauthenticated` | the access credential expired or ended; nothing was changed | refresh, then repeat. A decision about a consent only at once and once, for the press of the button that was just refused |
| `403 forbidden` | the credential lacks the scope, or is limited to some devices and may not decide for the whole gateway | hide the control; offer to enrol with the scope |
| `403 consent_required` | another operation needs a consent that is not in force | section 2: explain and offer the question. No retry |
| `422 request_validation_failed`, `issue` `unsupported_policy_version` | not the notice in force | section 4 |
| `422`, other | a field is missing, unknown, of the wrong type or out of range | a defect of the form; show `details` in development only |
| `429 rate_limited` | too many requests; nothing was changed | wait `Retry-After`. Do not send a decision about a consent later by yourself: enable the button again |
| `503`, `retryable: true` | the request was refused before it began (the gateway is busy, or its store or authentication is not available), or the decision could not be stored | see below: it does not say which |
| `503`, `retryable: false` | the gateway runs without its encrypted store | consent, history and retention do not exist in this deployment |

Read only:

<!-- privacy-example: read_only ErrorResponse -->
```json
{
  "error": {
    "code": "forbidden",
    "message": "The credential does not grant this operation.",
    "correlation_id": "5777509d6b1b48c4853afe9f5b56c994",
    "retryable": false,
    "details": []
  }
}
```

Consent refusals name the purpose in the message, for people. The code is the same, so decide by the operation that was
refused: devices and annotations need `local_storage`, analytics need `analytics`.

<!-- privacy-example: storage_consent_required ErrorResponse -->
```json
{
  "error": {
    "code": "consent_required",
    "message": "The local user has not consented to local storage. Nothing was stored.",
    "correlation_id": "faac32bd95784296ac44bbf5be6dc939",
    "retryable": false,
    "details": []
  }
}
```

<!-- privacy-example: analytics_consent_required ErrorResponse -->
```json
{
  "error": {
    "code": "consent_required",
    "message": "The local user has not consented to analytics.",
    "correlation_id": "95212e15eb6840d4ae2def3c0ce597cd",
    "retryable": false,
    "details": []
  }
}
```

<!-- privacy-example: storage_disabled ErrorResponse -->
```json
{
  "error": {
    "code": "service_unavailable",
    "message": "Consent and retention are kept in the encrypted store, which is disabled.",
    "correlation_id": "858838ed32a74240852cea30019695f5",
    "retryable": false,
    "details": []
  }
}
```

**What is certain after a change.** Never show the new state before it is confirmed.

| answer to `grant_consent` or `withdraw_consent` | certain |
|---|---|
| `201`, `200` | the decision is stored |
| `400`, `401`, `403`, `413`, `415`, `422`, `429` | it was refused before it began. This request changed nothing |
| `503`, `500`, a timeout, a lost connection, a reload of the page | **nothing** |

**A grant that is not confirmed.** A `503` or a missing answer to a grant does not say whether the consent is in force. It
may have been refused at the door; its transaction may have failed; or it is stored and only the confirmation was lost, and
then recording or analytics are permitted although the user saw an error.

**A withdrawal that is not confirmed.** Only `200` says that the withdrawal is stored. A `503` or a missing answer does not
say whether the withdrawal began. It may have been refused at the door, and then the gateway **goes on recording or
computing**; it may be in force and not stored; or it may be stored and only the answer was lost. So never say "withdrawn",
"stopped" or "recording is off" because of a `503`, a timeout or a lost connection. Say "Not confirmed yet: the gateway may
still be recording", and keep the previous state off the screen.

**What to do.** The list of consents is the only authority. Abort the open request, wait `Retry-After` (without it, one
second), read `list_consents`, and follow the row of what was sent and what the list says about that purpose:

| sent | the list says | show | then |
|---|---|---|---|
| withdrawal | `withdrawn` | `withdrawn` | **finished** |
| withdrawal | `not_asked` | `not_asked`, not "withdrawn" | **finished**: nothing is permitted, and the next use asks again |
| withdrawal | `granted` | `granted`, with "Your withdrawal is not confirmed. The gateway may be processing." | **the user decides**: "Withdraw now" or "Keep" |
| withdrawal | no answer | unknown, "Not confirmed yet" | **read again** |
| grant | `granted` | `granted` | **finished** |
| grant | `not_asked` | `not_asked`, with "Your consent was not stored." | **the user decides**, with the notice in force on the screen |
| grant | `withdrawn` | `withdrawn`, with "Your consent was not stored." | **the user decides**, with the notice in force on the screen |
| grant | no answer | unknown, "Not confirmed yet" | **read again** |

* **Never send a decision by yourself**, however sure it seems that the first one failed. `changed_at` does not identify a
  decision: two different grants can carry the same time, for example after the clock of the computer was corrected, and the
  record contains nothing else that would tell them apart. Even if it is the same grant when you read it, another window
  can withdraw and agree again before your repetition arrives, which would then end a newer decision without the user.
* "The user decides" means a new press of a button after the current state was shown. Preselect nothing, and do not close
  the question by a timeout.
* Exclude both operations from every automatic repetition: retry layers of an HTTP library, mutation queues, service
  workers, background synchronisation. `retryable: true` in the error says that a request can succeed later, not that a
  decision of the user may be sent again without them.
* **Read again** means `list_consents`, which changes no decision of the user. Wait `Retry-After`, or two, four, eight and
  so on up to 30 seconds. After ten attempts stop, keep "Not confirmed yet" and offer "Check again". While a withdrawal is
  in force and not stored, the list answers `503`, and each attempt makes the gateway try to store it.
* The `message` of the error says for people what the gateway knows (for example whether a grant is known to have failed).
  It is not for programs. Two `503` that look alike to a program can mean opposite things.
* A list that is asked for after a decision reached its turn waits for it. A request that was still on its way can arrive
  later, though. Send one decision at a time for each purpose, and after a decision that follows an unconfirmed one, read
  the list once more.

The same table holds after a restart of the gateway. A withdrawal that was in force and not stored is normally completed by
the next start (`withdrawn`). If the disk took nothing at all, the older consent is in force again (`granted`); this is why
the user must see "not confirmed" until the list or a `200` says otherwise. If the file that kept it was damaged, every
consent has ended (`not_asked`). If the page is closed before that, the next start of the application shows what is stored:
do not keep an open decision in the browser and send it later.

A change that reached the operation is carried out even if the page is gone or the request was cancelled.

## 8. Keeping the screen true

The backend decides at every request, and there is no push message for a changed consent. Another window or application may
have changed it.

* Read `list_consents` when the application starts, when its window becomes visible again, after every sign-in and after
  every `403 consent_required`. `GET /api/v1/features` also reports `devices.connection`, `analytics.session_summary` and
  `analytics.trends` as `requires_backend` while their consent is missing (`sessions.annotations` stays `available`, as notes
  can still be read).
* `GET /health/ready` names a withdrawal that is in force and not stored: `privacy_management` with the `state`
  `withdrawal_pending` (a restart keeps it) or `withdrawal_unprotected` (a restart would undo it: ask the user to free
  disk space and to leave the gateway running). Use it for the text on the screen, never as proof of a withdrawal.
* Do not store consents in `localStorage`, a service worker or a persisted query cache. Keep the last answer in memory, and
  drop it when a request fails.
* **When analytics are withdrawn or `consent_required` arrives, remove them from the screen and from memory**: charts,
  summaries, cached answers, tooltips, print previews, and requests in progress. The backend withholds an answer that is
  being computed; it cannot take back one the browser holds.
* Withdrawing `local_storage` leaves the stored history readable. Keep showing it, and mark that recording is off. The live
  screen shows the last value with its age, as after any disconnection.
* The history that a browser has cached is a copy outside the gateway. Retention does not reach it; drop it on `404`, on
  `410` and at sign-out.

## 9. Restart and restore

| event | consents | retention |
|---|---|---|
| page reload, sign-out, refresh, new enrolment, client revoked | unchanged | unchanged |
| restart of the gateway or the computer | unchanged. A withdrawal that was in force and not stored is stored now; for the exception see section 7 | unchanged |
| the file that keeps such a withdrawal is damaged, incomplete, or was written by another release | every grant that it does not end: `not_asked` with a time | unchanged |
| a release with a new notice | that purpose: `not_asked` with a time | unchanged |
| **a backup is restored** | every grant: `not_asked` with a time. A withdrawal that the backup holds stays | `records_days` back to `null` |
| the database was exchanged by hand and the gateway recognises it | as after a restore | as after a restore |

After a restore every application also has to enrol again and every device has to be registered again
([frontend-device-integration.md](frontend-device-integration.md) section 6.1). The gateway does not know what the user
decided after the backup was made, so it assumes nothing:

<!-- privacy-example: list_consents_restored list<ConsentRecord> -->
```json
[
  { "purpose": "local_storage", "status": "not_asked", "policy_version": "local-storage-1", "changed_at": "2026-12-25T15:20:07.228640Z" },
  { "purpose": "analytics", "status": "withdrawn", "policy_version": "analytics-1", "changed_at": "2026-12-25T15:20:05.391845Z" },
  { "purpose": "export", "status": "not_asked", "policy_version": "export-1", "changed_at": null }
]
```

The order that works: enrol, read `list_consents`, ask for what is needed, register the devices, connect, and offer the
retention setting again. A user who had withdrawn after the backup was made is shown as `not_asked`, not as `withdrawn`
(unless that withdrawal was still waiting to be stored: then it is `withdrawn`). Nothing is processed in either case.

## 10. Example client

```ts
type Purpose = "local_storage" | "analytics" | "export";
interface ConsentRecord {
  purpose: Purpose; status: "granted" | "withdrawn" | "not_asked"; policy_version: string; changed_at: string | null;
}

const json = { "Content-Type": "application/json" };

export const privacy = {
  consents: async (): Promise<ConsentRecord[]> => (await api("/api/v1/consents")).json(),
  // `shown` is the version whose full text the user had on the screen
  grant: async (purpose: Purpose, shown: string): Promise<ConsentRecord> =>
    (await api("/api/v1/consents", {
      method: "POST", headers: json, body: JSON.stringify({ purpose, policy_version: shown }),
    })).json(),
  withdraw: async (purpose: Purpose): Promise<ConsentRecord> => {
    if (purpose === "analytics") analyticsCache.clear();   // before the answer: the user has decided
    return (await api(`/api/v1/consents/${purpose}/withdrawal`, { method: "POST" })).json();
  },
};
// After a decision without a 2xx (section 7). `now`: this purpose in a fresh list_consents, null without a 200.
// Show `status` as it is; `next` never means "send it again".
export const afterUnconfirmed = (sent: "withdrawal" | "grant", now: ConsentRecord | null) => ({
  status: now?.status ?? "unknown",
  next: now === null ? "read_again"
    : (now.status === "granted") === (sent === "grant") ? "finished"
    : "user_decides",
});
export const allows = (list: ConsentRecord[] | null, purpose: Purpose) =>
  list?.find((c) => c.purpose === purpose)?.status === "granted";
```

`api` is the wrapper of the authentication guide: it adds the credential, refreshes once on `401` and throws on an error.

## 11. Before release

1. A new installation asks before the first connection, and no device connects before the user has agreed.
2. The whole notice is shown, its version is the one that is sent, and an unknown version is not asked for.
3. Every state of section 2 has its own display; a failed request shows none of them as granted.
4. Withdrawing analytics clears charts and caches, also those of a request that was in progress.
5. Withdrawing storage says that stored recordings stay.
6. A shorter retention period is confirmed with its consequence; keeping longer is not.
7. `logs_days` promises nothing.
8. The privacy screen mentions backups, and states the encryption as reported.
9. After a restore the questions are asked again.
10. With the gateway answering `503` to a withdrawal, stopped, or cut off, the screen never says that recording has
    stopped. No code path sends a decision that the user has not just made: not after a `503`, a timeout, a reload or a
    restart, and not in a retry layer.
11. After an error that follows a grant, the screen shows what `list_consents` says, also if that is "granted".
12. No wording claims legal compliance, a diagnosis, or consent to a study.
