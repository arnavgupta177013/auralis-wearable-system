# Frontend session analytics and trends integration guide

| item | value |
|---|---|
| audience | the frontend developer of the companion application (browser client) |
| status | served since 24 Dec 2026, usable since 25 Dec 2026 when the local user consents (section 2); verified with synthetic recordings and the consent of a synthetic user only |
| contract | `software/backend/contracts/openapi/implemented-v1.json` (served operations); schemas `SessionAnalytics` and `TrendBucket` in `contracts/schemas/`; [application-api-contract.md](application-api-contract.md) section 1.4 |
| prerequisites | [frontend-authentication-integration.md](frontend-authentication-integration.md) (enrolment, access credential, refresh); [frontend-session-integration.md](frontend-session-integration.md) (sessions, coverage, paging); [frontend-privacy-consent-integration.md](frontend-privacy-consent-integration.md) (asking for consent) |
| what the frontend owns | charts, wording, local time display, showing missing data as missing |
| what the backend owns | every count, share, episode and bucket. The frontend never derives them from single windows and never recomputes a decision |

The JSON examples are answers of the real application to a synthetic history, with the consent of a synthetic user. An automated test
validates them against the generated schemas and compares them with the application's answers to the same history. The
records behind them carry the origins `device_live` and `simulated` as labels only; nothing was measured.

## 1. Operations

Both need `Authorization: Bearer <access credential>` and consent to analytics. Both only read.

| operation | request | scope | answers |
|---|---|---|---|
| `get_session_analytics` | `GET /api/v1/sessions/{session_id}/analytics` | `read` | `SessionAnalytics` |
| `get_trends` | `GET /api/v1/analytics/trends` | `read` | array of `TrendBucket` (not a page: no cursor) |

| parameter of `get_trends` | value | |
|---|---|---|
| `device_id` | a device identifier | required; one device per request |
| `from` | UTC time with `Z`, **included** | required |
| `to` | UTC time with `Z`, **excluded**, later than `from` | required |
| `bucket` | `hour` or `day` | default `day` |
| `origin` | `device_live`, `device_synthetic` or `simulated` | default `device_live`; one origin per request |

`get_session_analytics` has no parameter. A parameter that is not listed, or one given twice, answers `422`, and so does an
unknown or an empty `origin`. Rate limits are
those of every read: 20 per second with a burst of 40.

```http
GET /api/v1/analytics/trends?device_id=dev_4f0c2a9be17d43c58a6e0b12&from=2026-12-01T00:00:00Z&to=2026-12-08T00:00:00Z&bucket=day
```

Times need the `Z`; an offset such as `+01:00` or a bare date is refused.

## 2. Consent

Signing in is not consent. Until the local user has consented to analytics, both operations answer:

<!-- analytics-example: consent_required ErrorResponse -->
```json
{
  "error": {
    "code": "consent_required",
    "message": "The local user has not consented to analytics.",
    "correlation_id": "fb73c940b73741b681b07c725dcecb08",
    "retryable": false,
    "details": []
  }
}
```

The user gives this consent with `grant_consent` for the purpose `analytics`, and can withdraw it at any time. How to ask,
which text to show and how to keep the state true is in
[frontend-privacy-consent-integration.md](frontend-privacy-consent-integration.md). A new installation refuses until then, and
so does one after a restored backup or a changed notice. For the analytics screens:

* Read `GET /api/v1/features` at start-up. `analytics.session_summary` and `analytics.trends` are `available` only when both the
  encrypted store and the consent are there; otherwise `requires_backend` with the reason in `detail`.
* Show "Analytics need your consent" with a way to the question, not an error, and **no chart**. Never keep a consent of
  your own in the browser: the backend decides at every request.
* Do not repeat the request in a loop (`retryable` is `false`). The rest of the application works without consent.
* `403` has two codes. `consent_required` is this state; `forbidden` means that the credential lacks the scope `read`.
* After a withdrawal the next request is refused, and one in progress is refused as well, also if the user agrees again
  before it ends: send it again. Remove what is on the screen and in memory when `consent_required` arrives.

## 3. A session summary

<!-- analytics-example: get_session_analytics SessionAnalytics -->
```json
{
  "session_id": "ses_62e185e74d56d79dba4b553d",
  "coverage": {
    "windows": { "observed": 19, "valid": 15, "withheld": 2, "not_ready": 2 },
    "expected_windows": 20,
    "missing_windows_reported": 1,
    "unobserved_ms": null,
    "valid_fraction_of_observed": 0.7894736842105263
  },
  "positive_smoothed_windows": 7,
  "positive_fraction_of_valid": 0.4666666666666667,
  "alert_episodes": [
    {
      "session_id": "ses_62e185e74d56d79dba4b553d",
      "first_device_seq": 4,
      "last_device_seq": 6,
      "windows": 3,
      "interval": {
        "earliest": "2026-12-01T09:59:50.012000Z",
        "latest": "2026-12-01T10:00:15.016000Z",
        "method": "receipt_bounded_provisional_delivery_limit"
      },
      "kind": "smoothed_model_alert",
      "interpretation": "pattern_resembling_laboratory_stressor_response",
      "interrupted_by": "none"
    },
    {
      "session_id": "ses_62e185e74d56d79dba4b553d",
      "first_device_seq": 9,
      "last_device_seq": 10,
      "windows": 2,
      "interval": {
        "earliest": "2026-12-01T10:00:15.022000Z",
        "latest": "2026-12-01T10:00:35.024000Z",
        "method": "receipt_bounded_provisional_delivery_limit"
      },
      "kind": "smoothed_model_alert",
      "interpretation": "pattern_resembling_laboratory_stressor_response",
      "interrupted_by": "withheld_window"
    },
    {
      "session_id": "ses_62e185e74d56d79dba4b553d",
      "first_device_seq": 15,
      "last_device_seq": 16,
      "windows": 2,
      "interval": {
        "earliest": "2026-12-01T10:00:45.034000Z",
        "latest": "2026-12-01T10:01:05.036000Z",
        "method": "receipt_bounded_provisional_delivery_limit"
      },
      "kind": "smoothed_model_alert",
      "interpretation": "pattern_resembling_laboratory_stressor_response",
      "interrupted_by": "data_gap"
    }
  ],
  "withheld_reasons": [
    { "reason": "ppg_contact", "windows": 2 },
    { "reason": "eda_flat", "windows": 1 }
  ],
  "calibration_outcomes": { "accepted": 1 },
  "gaps": 1,
  "limitations": [
    "Model D detects a pattern resembling the WESAD laboratory stressor response; it does not diagnose stress, anxiety or panic.",
    "Shares are of valid windows only; 4 of 19 observed windows were not valid, 1 were reported missing, and the device reported no duration without a connection.",
    "The score is an uncalibrated logit compared with a fixed threshold; neither it nor a share of windows is a probability.",
    "Device and gateway clocks are not synchronised: episode times are bounds on the gateway clock, and a lower bound rests on an assumed delivery limit that has not been measured.",
    "Physical hardware behaviour has not been verified for this record set.",
    "1 conflicting re-deliveries of windows are stored but not counted; the first delivery counts."
  ]
}
```

This is the session with the windows `R R N N P P P N N P P W W N N P P x N N` (R not ready, N negative, P positive, W withheld,
x never received), numbered from 0.

### Coverage and the share

| field | meaning | show |
|---|---|---|
| `coverage.windows.observed` | windows the gateway received | the basis of everything else |
| `valid`, `withheld`, `not_ready` | their states; they add up to `observed` | always beside the share |
| `coverage.missing_windows_reported` | windows the device made and the gateway never got | "1 window missing" |
| `coverage.valid_fraction_of_observed` | `valid / observed`; `null` when nothing was observed. **Not a share of the time worn** | "79 % of the received windows could be evaluated" |
| `positive_smoothed_windows` | valid windows whose smoothed device decision was positive | a count |
| `positive_fraction_of_valid` | `positive_smoothed_windows / valid`; **`null` without any valid window** | "7 of 15 evaluated windows (47 %)" |

The share answers one question: of the windows the device could evaluate, in how many did it report the pattern? It is a
frequency of decisions. It is **not** a probability, a stress level, a severity or a score of the person, and two sessions
with different coverage cannot be compared by it alone. Always give the denominator with it; below a coverage you choose,
show the counts without a percentage.

`null` and `0` are different: `0` means that windows were evaluated and none was positive; `null` means that there is nothing to
divide by. Withheld and not ready windows are neither positive nor negative.

### Withheld reasons

`withheld_reasons` lists how many withheld windows carry each reason, the most frequent first. One window can have several
reasons, so **the numbers can add up to more than `withheld`** (here 3 for 2 windows): draw bars, not a pie. The names are the
device's (`ppg_contact`, `eda_flat`, ...); translate them, and show an unknown one as it is. Windows that were not ready are not
in the list.

### Alert episodes

An episode is an unbroken run of windows with a positive smoothed decision. The windows of all episodes add up to
`positive_smoothed_windows`.

| field | use |
|---|---|
| `first_device_seq`, `last_device_seq` | position in the session: the windows of [`list_session_inferences`](frontend-session-integration.md) with these numbers |
| `windows` | length in windows |
| `interval` | bounds of the time from the end of the first to the end of the last window, on the gateway's clock |
| `kind`, `interpretation` | constant: a smoothed model alert, a pattern resembling a laboratory stressor response |
| `interrupted_by` | why the run ends |

| `interrupted_by` | meaning | text |
|---|---|---|
| `none` | the next window was evaluated and negative | "ended" |
| `withheld_window` | the next window was withheld: the end was not observed | "not observed further: signal could not be evaluated" |
| `not_ready` | the device was not ready for the next window, for example while it calibrated: the end was not observed | "not observed further: device was not ready" |
| `data_gap` | the next window is missing | "not observed further: data missing" |
| `session_end` | nothing after it was recorded | "until the end of the recording"; in an open session, "so far" |

* Only the window directly after the run decides: `P P R W` ends with `not_ready`, `P P W R` with `withheld_window`, and
  `P P x R` with `data_gap`. A late delivery can change `data_gap` into one of the others.
* Treat a value you do not know as "not observed further". The two values `withheld_window` and `not_ready` were one until
  25 Dec 2026, before the operation was released: a type or a `switch` written against the earlier contract lacks `not_ready`.
* **All episodes are in the answer**, however many; the list is never cut. A session with more than 20,000 of them has no
  summary: `409 analytics_episode_limit_reached` (section 6). A day has 17,280 windows, so a session of a day never does.
* An episode never continues over a window that is withheld, not ready or missing. Two episodes with such a gap between them may
  have been one; do not join them.
* `interval` is a pair of bounds, not a start and an end. `earliest` rests on an assumed delivery limit, so the range is about 15 s
  wider than the episode, and `earliest` can be `null` (unknown, or the clock of the gateway was set back). Show "about 10:00 to 10:01",
  never seconds, and "until 10:01" without `earliest`. For a duration use `windows`: consecutive windows end 5 s apart.
* Never call an episode an attack, a stress episode of the person, anxiety or panic, and never count it as an event of a disease.

`calibration_outcomes` counts the finished calibrations by outcome (`accepted`, `rejected`, `interrupted`, `none`); an outcome that did not occur is
absent. `gaps` is the number of gap records of the session.

### Limitations

`limitations` holds sentences for the user. **Show all of them with every summary**, in a visible place or one click away. They
change with the data (origin, missing windows, conflicting deliveries, an open session), so do not replace them with a fixed
text and do not parse them.

## 4. Trends

Every bucket of the range is in the answer, in order, whether anything was received or not.

Three hours, asked for from 09:30 to 12:00 (`bucket=hour`):

<!-- analytics-example: get_trends_hour list<TrendBucket> -->
```json
[
  {
    "start": "2026-12-01T09:30:00Z",
    "end": "2026-12-01T10:00:00Z",
    "windows": { "observed": 3, "valid": 1, "withheld": 0, "not_ready": 2 },
    "positive_smoothed_windows": 0,
    "positive_fraction_of_valid": 0.0
  },
  {
    "start": "2026-12-01T10:00:00Z",
    "end": "2026-12-01T11:00:00Z",
    "windows": { "observed": 16, "valid": 14, "withheld": 2, "not_ready": 0 },
    "positive_smoothed_windows": 7,
    "positive_fraction_of_valid": 0.5
  },
  {
    "start": "2026-12-01T11:00:00Z",
    "end": "2026-12-01T12:00:00Z",
    "windows": { "observed": 0, "valid": 0, "withheld": 0, "not_ready": 0 },
    "positive_smoothed_windows": 0,
    "positive_fraction_of_valid": null
  }
]
```

Four days (`bucket=day`). The second has no records; on the third every window was withheld:

<!-- analytics-example: get_trends_day list<TrendBucket> -->
```json
[
  {
    "start": "2026-12-01T00:00:00Z",
    "end": "2026-12-02T00:00:00Z",
    "windows": { "observed": 19, "valid": 15, "withheld": 2, "not_ready": 2 },
    "positive_smoothed_windows": 7,
    "positive_fraction_of_valid": 0.4666666666666667
  },
  {
    "start": "2026-12-02T00:00:00Z",
    "end": "2026-12-03T00:00:00Z",
    "windows": { "observed": 0, "valid": 0, "withheld": 0, "not_ready": 0 },
    "positive_smoothed_windows": 0,
    "positive_fraction_of_valid": null
  },
  {
    "start": "2026-12-03T00:00:00Z",
    "end": "2026-12-04T00:00:00Z",
    "windows": { "observed": 4, "valid": 0, "withheld": 4, "not_ready": 0 },
    "positive_smoothed_windows": 0,
    "positive_fraction_of_valid": null
  },
  {
    "start": "2026-12-04T00:00:00Z",
    "end": "2026-12-05T00:00:00Z",
    "windows": { "observed": 4, "valid": 4, "withheld": 0, "not_ready": 0 },
    "positive_smoothed_windows": 2,
    "positive_fraction_of_valid": 0.5
  }
]
```

* **Buckets are UTC hours and days**, `start` included, `end` excluded. The first and the last are cut at `from` and `to`, as the
  first hour above. Day buckets are therefore not the user's local days. For local days ask for hours and add the counts up over
  the local day (a zone with a half-hour offset cannot be composed exactly; say so or stay with UTC days).
* When you add buckets up, add the **counts** and divide again: `sum(positive) / sum(valid)`. Never average the shares.
* A window belongs to the bucket in which the **gateway received it**, because the device has no clock of its own. A window that
  arrives late is counted when it arrives.
* **At most 366 buckets**: 366 days or 15 days and 6 hours by the hour. One more answers `422`.
* A device that does not exist or is not accessible has empty buckets as well, not a `404`. Take `device_id` from `list_devices`.
  An origin the credential may not see answers in the same way.

### Origins

A trend counts the records of **one** origin: `device_live` unless `origin` names another. Origins are never added up, by the
backend or by you.

| `origin` | records | show |
|---|---|---|
| omitted or `device_live` | what a wearable measured | the normal screen |
| `device_synthetic` | test data a real device sent in its test mode | the badge "synthetic", in every chart and export |
| `simulated` | records of the simulated transport, for development and demonstrations | the badge "simulated", in every chart and export |

A device that only simulates therefore has empty buckets until you ask for `origin=simulated`:

```http
GET /api/v1/analytics/trends?device_id=dev_b2e19f7c50aa4d3e8c71f604&from=2026-12-01T00:00:00Z&to=2026-12-02T00:00:00Z&origin=simulated
```

<!-- analytics-example: get_trends_simulated list<TrendBucket> -->
```json
[
  {
    "start": "2026-12-01T00:00:00Z",
    "end": "2026-12-02T00:00:00Z",
    "windows": { "observed": 8, "valid": 7, "withheld": 0, "not_ready": 1 },
    "positive_smoothed_windows": 4,
    "positive_fraction_of_valid": 0.5714285714285714
  }
]
```

A `TrendBucket` does not repeat the origin, so keep it with the answer (and in the key of a query cache). Let the user choose
an origin only in a development or demonstration view, and never fall back to another one when `device_live` is empty: an
empty chart is the right answer there. `get_session_analytics` needs no such parameter. It serves a session of any origin:
show the badge of `RecordingSession.origin`.

### Drawing them

| bucket | `observed` | `valid` | `positive_fraction_of_valid` | draw |
|---|---|---|---|---|
| nothing received | 0 | 0 | `null` | an empty slot; the line breaks |
| only withheld or not ready | > 0 | 0 | `null` | a hatched slot, "worn, could not be evaluated"; the line breaks |
| evaluated, none positive | > 0 | > 0 | `0` | a point or bar at 0 |
| evaluated, some positive | > 0 | > 0 | > 0 | the share, with the counts in the tooltip |

**Unavailable is never plotted as zero.** Use a stacked bar of the counts (`positive`, `valid - positive`, `withheld`, `not_ready`) as the main chart; it shows
the coverage without further explanation. If you draw the share, make thin data visible, for example by opacity from
`valid`, and scale the axis 0 to 100 % as "share of evaluated windows".

```ts
type TrendBucket = components["schemas"]["TrendBucket"];

/** null keeps a gap in the line; most chart libraries need `connectNulls: false`. */
const points = (buckets: TrendBucket[]) =>
  buckets.map((b) => ({
    x: Date.parse(b.start),
    y: b.positive_fraction_of_valid === null ? null : 100 * b.positive_fraction_of_valid,
    label:
      b.windows.valid > 0
        ? `${b.positive_smoothed_windows} of ${b.windows.valid} evaluated windows`
        : b.windows.observed > 0
          ? "received, but none could be evaluated"
          : "no data",
  }));
```

`b.positive_fraction_of_valid || 0`, `?? 0` and `Number(null)` all turn "unknown" into "none". Do not use them here.

## 5. Types and requests

Generate the types from the served contract; do not write them by hand:

```powershell
npx openapi-typescript software/backend/contracts/openapi/implemented-v1.json -o src/api/schema.d.ts
```

Generate them again after every change of the contract. Types generated before 25 Dec 2026 lack the value `not_ready` of
`interrupted_by`, the parameter `origin` and the code `analytics_episode_limit_reached`. With a mapping such as the one
below, the compiler then names every place that does not handle a value:

```ts
type Interruption = components["schemas"]["AlertEpisode"]["interrupted_by"];

const ENDED: Record<Interruption, string> = {
  none: "ended",
  withheld_window: "not observed further: signal could not be evaluated",
  not_ready: "not observed further: device was not ready",
  data_gap: "not observed further: data missing",
  session_end: "until the end of the recording",
};
const ended = (e: { interrupted_by: string }) => ENDED[e.interrupted_by as Interruption] ?? "not observed further";
```

```ts
type SessionAnalytics = components["schemas"]["SessionAnalytics"];

async function sessionAnalytics(id: string, signal?: AbortSignal): Promise<SessionAnalytics> {
  const r = await call(`/api/v1/sessions/${encodeURIComponent(id)}/analytics`, { signal });
  if (!r.ok) throw await apiError(r); // status, error.code, error.retryable, Retry-After
  return r.json();
}

const iso = (d: Date) => d.toISOString(); // always UTC with "Z"

type Origin = "device_live" | "device_synthetic" | "simulated";

async function trends(device: string, from: Date, to: Date, bucket: "hour" | "day", origin: Origin = "device_live", signal?: AbortSignal) {
  const q = query({ device_id: device, from: iso(from), to: iso(to), bucket, origin });
  const r = await call("/api/v1/analytics/trends" + q, { signal });
  if (!r.ok) throw await apiError(r);
  return (await r.json()) as TrendBucket[];
}
```

`call` and `query` are the helpers of the authentication guide (sections 3 and 4): the first adds the credential and refreshes
it once after a `401`, the second leaves out what is not set. `apiError` stands for your own error type.

## 6. Errors

| status and code | meaning | do |
|---|---|---|
| `401 unauthenticated` | the access credential expired or was revoked | refresh once and repeat; if that fails, sign in again and drop the analytics from memory |
| `403 consent_required` | no consent to analytics | section 2: explain, no chart, no retry |
| `403 forbidden` | the scope `read` is missing | hide the screen |
| `404 session_not_found` | no such session, deleted, **or not accessible**; not distinguished | "This recording is not available" |
| `409 analytics_episode_limit_reached` | the session has more than 20,000 alert episodes; nothing of the summary is in the answer | "This recording is too fragmented for a summary". Offer its coverage (`get_session`) and its windows (`list_session_inferences`). Do not repeat it automatically: the same records give the same refusal. It is not final, because a late record can join two episodes; ask again when the user opens the recording later |
| `422 request_validation_failed` | `details` names the parameter; `invalid_range`: `to` is not after `from`; `too_many_buckets` | correct the request; do not retry unchanged |
| `429 rate_limited` | too many requests | wait `Retry-After` seconds |
| `503`, `retryable: true` | stopping, a read failed, the consent could not be checked, too many summaries are waiting, or too many requests of any kind are in progress | wait `Retry-After`, then repeat |
| `503`, `retryable: false` | the encrypted store is disabled | show the message |

367 days, for example:

<!-- analytics-example: too_many_buckets ErrorResponse -->
```json
{
  "error": {
    "code": "request_validation_failed",
    "message": "The request did not pass validation.",
    "correlation_id": "ed54a7a56bf14e2b9d9af766b33b920a",
    "retryable": false,
    "details": [
      {
        "location": [
          "query",
          "to"
        ],
        "issue": "too_many_buckets",
        "message": "the range covers more than 366 buckets"
      }
    ]
  }
}
```

A session with too many episodes:

<!-- analytics-example: too_many_episodes ErrorResponse -->
```json
{
  "error": {
    "code": "analytics_episode_limit_reached",
    "message": "This session has more than 20000 alert episodes, so it has no summary. Its windows can be read.",
    "correlation_id": "0c5f6c0e8a3b4f0f9b0f5a7f3a3c2d11",
    "retryable": false,
    "details": []
  }
}
```

Branch on `error.code`, never on `message`.

## 7. Loading, refreshing, caching

| state | show |
|---|---|
| loading | a placeholder with the axes, never zeros |
| no consent, unavailable | the reason in words; no axes, no zeros |
| every bucket empty | "No recordings in this period" |
| no valid window in the period | "Recordings in this period could not be evaluated", with the withheld count |
| failed refresh | the last answer with its time, marked as not current |

* An answer describes the records committed when it was made. Nothing announces a change: ask again when the screen opens, after
  a session has ended, and at most once a minute while an open session is shown (`RecordingSession.open`).
* **Past buckets and closed sessions can still change**: retention deletes sessions, a restored backup replaces them, a late
  record is counted when it arrives. Do not keep an answer for longer than the screen lives, and do not store it in `localStorage`: it is
  health-related personal data.
* Cancel a request that is no longer needed (`AbortController`). The server still finishes a summary it has begun.
* The server computes one summary at a time and lets the others wait. Ask for the summaries on the screen, not for those of a
  whole list. A waiting summary also occupies one of the 32 requests that the application admits at a time by default, for all
  operations and clients together. When they are taken, every operation under `/api`, live values included, answers `503`
  until one ends.
* A summary of 24 hours is typically answered in well under 100 ms. An unbroken session of a month takes about
  a second, the largest permitted answer (20,000 episodes, 7.5 MB) two to four when others ask as well; show progress.

## 8. Claims

| the data say | allowed | never |
|---|---|---|
| 47 % of valid windows positive | "In 7 of 15 evaluated windows the device reported a pattern resembling a laboratory stressor response" | "47 % stress", "47 % probability", "stressed for 47 % of the day" |
| an episode | "pattern reported from about 10:00 to 10:01" | "stress attack", "panic attack", "anxiety episode" |
| no positive window | "no pattern reported in the evaluated windows" | "calm", "relaxed", "healthy", "no stress" |
| withheld or missing windows | "could not be evaluated", "missing" | leaving them out of the picture, or counting them as negative |

The model was trained on a laboratory data set and has not been validated clinically or in daily life. Its score is an uncalibrated
logit, and neither it nor any share is a probability.

## 9. Checklist

1. `403 consent_required` has its own screen, without a retry and without a chart.
2. No `null` becomes 0, in a chart, a tooltip, an average or an export.
3. Every share stands beside its denominator and the coverage.
4. Shares of several buckets are computed from sums of counts.
5. Buckets are labelled UTC, or composed from hours into local days.
6. Episodes are not joined, and `interrupted_by` is visible, with a text for `not_ready` and for an unknown value.
7. `limitations` are shown with every summary.
8. Simulated and synthetic sessions and trends carry their badge, and no chart mixes origins.
9. No wording of section 8, last column, appears anywhere.
