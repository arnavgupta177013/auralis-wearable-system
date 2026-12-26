# Frontend authentication integration guide

| item | value |
|---|---|
| audience | the frontend developer of the companion application (browser client) |
| status | served since 20 Dec 2026 (ADR-B11 amendment in [backend-architecture-decisions.md](backend-architecture-decisions.md)) |
| contract | `software/backend/contracts/openapi/implemented-v1.json` (served operations); [application-api-contract.md](application-api-contract.md) section 1.1 |
| what the frontend owns | the enrolment screen, holding the access credential in memory, one refresh at a time, reacting to 401 / 403 / 429 / 503, opening the WebSocket with a ticket |
| what the backend owns | issuing, storing, rotating and revoking every credential, every authorisation decision, the cookie, rate limits. The frontend never stores, inspects or validates a credential beyond sending it |

The frontend never decides what a user may do. It shows what the backend allows and reacts to refusals. Presentation
modes (for example a simplified or clinician-style view) are display choices, not permissions.

## 1. Development topology

```text
browser page  http://127.0.0.1:5173   (frontend dev server)
        │  fetch(..., { credentials: "include" })
        ▼
backend       http://127.0.0.1:8765   (python -m auralis_backend serve)
```

* Start the backend with the page's exact origin allowed:

  ```powershell
  $env:AURALIS_BACKEND_CORS_ALLOWED_ORIGINS = '["http://127.0.0.1:5173"]'
  .\.venv\Scripts\python.exe -m auralis_backend serve
  ```

  With no allowed origin, no browser page can enrol. Wildcards are refused at start-up.
* **Use the same host name for the page and the backend** (`127.0.0.1` for both, or `localhost` for both, each
  listed exactly). The refresh cookie is `SameSite=Strict`: a page on `localhost` calling `127.0.0.1` is cross-site
  and the browser will not send the cookie, so every reload would need a new enrolment.
* A dev-server proxy is not needed and not recommended: the backend checks `Origin` and `Host` itself.
* **Run one frontend origin per host name at a time.** Cookies ignore the port, so two configured frontends on the
  same host (for example `:5173` and `:4173`) share one refresh cookie: enrolling in one replaces the other's, and
  the backend refuses refresh and logout from the origin that did not enrol (403, nothing changes). Web Locks and
  `BroadcastChannel` (section 4) do not cross origins either.
* There is no development bypass, default user or test token. Every development session enrols like a real one.
* Without storage (`AURALIS_BACKEND_STORAGE_ENABLED` unset), credentials live in memory: restarting the backend ends
  every session, and the page must enrol again. With storage enabled, sessions survive a restart; access
  credentials do not (the page refreshes).

## 2. Enrolment (first use of a browser)

```mermaid
sequenceDiagram
    participant P as Page
    participant B as Backend
    participant C as Gateway console
    P->>B: POST /api/v1/auth/enrolment-codes {label, scopes?}
    B->>C: one-time code, its reference, origin, label, scopes
    B-->>P: 202 {code_ref, expires_at, delivery: gateway_console}
    Note over P: show code_ref; ask the user to type the code shown on the console
    P->>B: POST /api/v1/auth/enrolment {code}
    B-->>P: 201 AuthSession + Set-Cookie auralis_refresh (HttpOnly)
```

1. Ask for a code. `label` is how the client appears in the client list (1-64 characters: letters, digits,
   spaces and `._-`, starting with a letter or digit); `scopes` may be omitted (you get `read`, `write`, `export`). Request `admin` only on the screens that
   manage clients or set the retention period, and say why: the console shows the requested scopes to the person who reads the code.
2. Show `code_ref` (8 hex digits) so the user can match it with the console line, and a countdown to `expires_at`
   (5 minutes).
3. The user types the code shown on the console. Send it from the **same page origin** (a code presented from another
   origin is spent and refused).
4. Keep `access_token` in a JavaScript variable (module scope or a state store that is not persisted). The refresh
   cookie is set by the browser; JavaScript cannot read it, and should not try.

At most 4 codes can be outstanding and at most 16 clients enrolled. 409 `conflict` on enrolment means the client
limit is reached: an administrator revokes a client first.

## 3. Calling the API

The authentication operations take different credentials:

| operation | `operationId` | credential | also required |
|---|---|---|---|
| `POST /api/v1/auth/enrolment-codes` | `request_enrolment_code` | none (public bootstrap) | allowed `Origin`, `X-Auralis-Request: 1`, JSON body |
| `POST /api/v1/auth/enrolment` | `enrol_client` | the one-time code in the body (public bootstrap) | the same origin that asked for the code, `X-Auralis-Request: 1`, JSON body |
| `POST /api/v1/auth/session/refresh` | `refresh_session` | the refresh cookie | the origin that enrolled, `X-Auralis-Request: 1` |
| `POST /api/v1/auth/session/logout` | `end_session` | the refresh cookie | the origin that enrolled, `X-Auralis-Request: 1` |
| every other `/api/v1` operation | | `Authorization: Bearer <access credential>` | the scope the contract names |

```ts
const API = "http://127.0.0.1:8765";
type Access = { token: string; expiresAt: number }; // expiresAt from Date.now(): one clock per machine
let access: Access | null = null; // memory only, per tab

function api(path: string, init: RequestInit = {}): Promise<Response> {
  const headers = new Headers(init.headers);
  if (access) headers.set("Authorization", `Bearer ${access.token}`);
  return fetch(API + path, { ...init, headers, credentials: "include" });
}

const BOOTSTRAP = { "X-Auralis-Request": "1", "Content-Type": "application/json" }; // the four above
```

`X-Auralis-Request: 1` is the CSRF protection: a cross-site form cannot send it, and its presence makes the browser
send a CORS pre-flight. Send `Content-Type: application/json` with every body (415 otherwise).

**Query parameters are strict** (every operation, since 24 Dec 2026). Send only the parameters an operation lists, each
once, with the published name (`limit`, not `Limit` or `page_size`). Anything else answers `422
request_validation_failed` and has no effect; before, the authentication and device operations ignored it. Valid requests
are unchanged. The usual causes in a frontend are a cache-busting parameter (`?_=1735…`), a shared helper that adds
common parameters to every call, and an optional value sent as the text `undefined` or `null`:

```ts
// Leaves out what is not set. A list is never expected: no operation takes a parameter twice.
function query(params: Record<string, string | number | null | undefined>): string {
  const q = new URLSearchParams();
  for (const [name, value] of Object.entries(params)) if (value != null && value !== "") q.set(name, String(value));
  const text = q.toString();
  return text ? `?${text}` : "";
}
api("/api/v1/devices" + query({ limit: 20, cursor: next })); // `next` null on the first page: no `cursor` at all
```

| request | answer |
|---|---|
| `GET /api/v1/devices?limit=20` | 200 |
| `GET /api/v1/devices?limit=20&cursor=<page.next_cursor>` | 200 |
| `GET /api/v1/devices?limit=20&limit=20` | 422, issue `repeated_parameter` |
| `GET /api/v1/devices?page_size=20` | 422, issue `extra_forbidden` |
| `GET /api/v1/devices?cursor=undefined` | 422, `location` `["query", "cursor"]` |
| `GET /api/v1/identity?_=1735034400` | 422, issue `extra_forbidden` |
| `POST /api/v1/auth/session/refresh?_=1735034400` | 422; the refresh cookie is not rotated and stays valid |

There is no need for cache busting: every response carries `Cache-Control: no-store`. The error does not say which name
was wrong (it is your input); compare the request with the operation's list in the contract.

**Aborting a request** (`AbortController`) ends your wait, not necessarily the work: a database read that has begun runs to
its end in the backend, and a write that was submitted may be stored. An aborted read needs nothing. After an aborted
write you do not know the outcome: read the state again, or repeat the request with the **same** `Idempotency-Key` where
the operation takes one. Aborting never starts or repeats a write.

**Never** put a credential in `localStorage`, `sessionStorage`, IndexedDB, a cookie of your own, a URL, a log line,
an analytics event or an error report. A page reload loses the access credential by design; the page refreshes
instead (section 4).

## 4. Refresh: one at a time per browser

The access credential lives 15 minutes (`expires_in_s` in the response; use it for timers rather than comparing
clocks with the backend). Refresh about a minute before it expires, after a reload, and once after a 401.

Strict rotation: every refresh replaces the cookie, and a cookie presented after it was replaced is treated as stolen
and ends the session. The browser's cookie jar is shared by all tabs of the profile, but each tab has its own memory.
So:

* **Web Locks** (`navigator.locks`, same origin, all tabs) make sure only one refresh is in flight. A refresh that
  waited for the lock sends the cookie the previous one installed, which is correct. Web Locks do **not** share the
  access credential and do not cross origins.
* **`BroadcastChannel`** (same origin, memory only, nothing persisted) shares the new access credential, so other
  tabs need not refresh too, and announces the end of the session. A message that arrives late only costs one extra
  refresh, which is safe because it runs under the lock with the current cookie.

```ts
type Refreshed = "ok" | "ended" | "retry";
const channel = new BroadcastChannel("auralis-auth");
channel.onmessage = (e: MessageEvent) => {
  if (e.data.type === "access") access = e.data.access; // another tab refreshed
  if (e.data.type === "ended") { access = null; showEnrolment(); } // logout or end of session elsewhere
};

let inThisTab: Promise<Refreshed> | null = null; // one refresh per tab even without Web Locks

// `refused`: the access credential a request was just refused with (401), which must not be reused.
function refresh(refused: string | null = null): Promise<Refreshed> {
  const run = () => refreshHoldingLock(refused);
  inThisTab ??= (navigator.locks ? navigator.locks.request("auralis-refresh", run) : run())
    .finally(() => { inThisTab = null; });
  return inThisTab;
}

async function refreshHoldingLock(refused: string | null): Promise<Refreshed> {
  // Renewed meanwhile by another tab (its message arrived): use that one, unless it is the credential just refused.
  if (access && access.token !== refused && access.expiresAt - Date.now() > 60_000) return "ok";
  const r = await fetch(`${API}/api/v1/auth/session/refresh`, {
    method: "POST", credentials: "include", headers: { "X-Auralis-Request": "1" },
  });
  if (r.status === 200) {
    const s = await r.json();
    access = { token: s.access_token, expiresAt: Date.now() + s.expires_in_s * 1000 };
    channel.postMessage({ type: "access", access });
    return "ok";
  }
  if (r.status === 401) { // the session has ended; the response cleared the cookie
    access = null;
    channel.postMessage({ type: "ended" });
    return "ended";
  }
  return "retry"; // 429 or 503: the session is intact; 403: a configuration error (see the table below)
}

async function call(path: string, init: RequestInit = {}): Promise<Response> {
  if (!access || access.expiresAt - Date.now() < 60_000) await refresh();
  const sent = access?.token ?? null;
  const r = await api(path, init);
  if (r.status !== 401) return r;
  return (await refresh(sent)) === "ok" ? api(path, init) : r; // once; never refresh in a loop
}
```

| refresh answer | meaning | what the page does |
|---|---|---|
| 200 | new access credential; the cookie was replaced | use it; post it to the other tabs |
| 401 | the session has ended: expired, revoked, logged out, reused cookie, or the family reached its maximum number of renewals; the cookie was cleared | drop the access credential, tell the other tabs, show the enrolment screen. Do not refresh again |
| 403 | the request's origin is not the one that enrolled, or a required header is missing; nothing changed | do not retry; it is a configuration or programming error (section 1) |
| 429 | too many refreshes | keep the current access credential while it lasts; retry once after `Retry-After` seconds |
| 503 | authentication temporarily unavailable (store failing, clock uncertain, gateway stopping) | keep the session and the current access credential; retry after `Retry-After`, backing off; show "temporarily unavailable" |

Consequences of strict rotation:

* Never run two refreshes in parallel (tabs without the lock, retries, effect double-invocation in development).
* Do not abort a refresh request once sent (for example on navigation). If its response is lost, the browser keeps
  the replaced cookie, the next refresh answers 401, and the user enrols again. This is the price of reuse
  detection; it cannot be avoided by the frontend.
* Without Web Locks (an old browser), concurrent refreshes from several tabs can end the session: support one tab,
  or accept re-enrolment. Without `BroadcastChannel`, each tab refreshes for itself under the lock: safe, but every
  tab uses renewals.
* A family of credentials can be renewed at most 8 192 times (about 3 100 renewals in 30 days at one refresh every
  14 minutes for the whole browser). Refresh only when needed, share the result between tabs, and expect a 401
  that sends the user to the enrolment screen if a loop or many uncoordinated tabs exhaust it.
* After a backend restart every access credential is gone: the next request answers 401, the refresh renews it with
  storage enabled, and answers 401 (enrol again) without storage. While the backend starts or stops, requests answer
  503.

The session itself ends after 7 days without a refresh, and after 30 days in any case.

## 5. Reacting to refusals

| status | `error.code` | meaning | what the page does |
|---|---|---|---|
| 401 | `unauthenticated` | no, unknown, expired or revoked credential (`WWW-Authenticate: Bearer`) | refresh once (section 4); if that fails, show the enrolment screen |
| 403 | `forbidden` | the client's scopes do not grant the operation, or the request's origin or headers are refused | do not retry and do not refresh; hide or disable the feature for this client |
| 404 | `not_found` | with a valid credential: no such resource, or a planned operation not served yet | show "not available in this version" for planned features |
| 409 | `conflict` | client limit on enrolment | ask an administrator to revoke a client |
| 422 | `request_validation_failed` | a field, a value or a query parameter is not valid (section 3); nothing happened | fix the request (a programming error); do not refresh or retry |
| 415 | `unsupported_media_type` | missing `Content-Type: application/json` | fix the request (a programming error) |
| 429 | `rate_limited` | too many requests, too many failed credentials, or too many outstanding codes or tickets | wait the `Retry-After` seconds; never retry in a loop |
| 503 | `service_unavailable` | authentication is temporarily unavailable | keep the session, show "temporarily unavailable", retry after `Retry-After` |
| 503 | `not_ready` | (health only) a required component is not ready | show the readiness detail |

`Retry-After` is in whole seconds. Wait at least that long, then retry once; after repeated 503 answers, back off
(for example double the wait up to a minute) instead of retrying at a fixed rate. `retryable` in the error body says
whether repeating the same request can succeed. **Never repeat `grant_consent` or `withdraw_consent` automatically**: the
user decides again ([frontend-privacy-consent-integration.md](frontend-privacy-consent-integration.md) section 7). Show `message` to developers only; it is not translated and may
change. `correlation_id` (also `X-Request-ID`) is what to quote in a bug report.

Readiness (`GET /health/ready`) has an `authentication` component. Its `state` is `volatile` (sessions end at
restart), `persistent`, `anchor_stale` (ready; a diagnostic file could not be written), `persistence_failed` or
`revocation_pending` (not ready: the credential store is failing; a revocation is in force but not yet recorded),
`storage_unavailable`, `credential_state_invalid` (an operator must run `auth-reset`), `initializing`, `stopping` or
`stopped`. A disconnected or absent wearable never affects authentication or readiness.

## 6. Identity, logout and client management

* `GET /api/v1/identity` (`read`): `{mode: "local_single_user", authenticated, token_expires_at, scopes}`. Use
  `scopes` to decide which controls to show; the backend enforces them anyway.
* `POST /api/v1/auth/session/logout` with `X-Auralis-Request: 1` and `credentials: "include"`, from the origin that
  enrolled: 204 whether or not a session existed; every credential of the client stops working and the cookie is
  cleared. From another configured origin it answers 403 and changes nothing (the cookie stays). 429 / 503 as
  anywhere else: the session is then still active; retry. After a 204, drop the access credential and post
  `{type: "ended"}` on the channel so the other tabs drop theirs; a tab that misses it gets 401 on its next request.
* `GET /api/v1/auth/clients` and `POST /api/v1/auth/clients/{client_id}/revocation` need `admin`. A revoked
  client's next request answers 401. A revocation answered with 503 is not confirmed: the client is already locked
  out of the running gateway, but repeat the revocation until it answers 200.

## 7. WebSocket (when the stream is served)

The stream (`/api/v1/ws`) is **not served yet**; the ticket operation and the admission are. The procedure will be:

```ts
const t = await (await call("/api/v1/realtime/tickets", { method: "POST" })).json(); // 201, read scope
const ws = new WebSocket(`ws://127.0.0.1:8765/api/v1/ws?ticket=${encodeURIComponent(t.ticket)}`);
```

* Ask for a new ticket for every connection attempt, immediately before opening it. A ticket is single use, lives
  30 s, is bound to the client and the page's origin, and is **spent by any attempt, also a refused one** (a refused
  origin included): never reuse a ticket after a failed attempt.
* Never put the access credential in the URL; the backend refuses it there.
* Refusals happen before the socket opens (the browser reports a failed connection; the HTTP status is 401, 403 or
  503). Close codes on an open socket: 4001 re-authenticate (refresh, then a new ticket), 4003 forbidden (do not
  retry the same subscription), 4009 too many connections (at most 4 per client), 1013 try again later.

## 8. Checklist

- [ ] `credentials: "include"` on every request to the backend
- [ ] `X-Auralis-Request: 1` on enrolment, refresh and logout; `Content-Type: application/json` with every body
- [ ] access credential in memory only; nothing in web storage, URLs or logs
- [ ] only listed query parameters, each once; unset ones left out, never `undefined` or `null` as text
- [ ] one refresh at a time (Web Locks); share the result and the end of the session with `BroadcastChannel`
- [ ] refresh before expiry and once after a 401; never in a loop
- [ ] 401 → refresh → enrolment; 403 → hide, never refresh; 429 / 503 → keep the session, wait `Retry-After`
- [ ] page and backend on the same host name, one frontend origin per host name, listed exactly
- [ ] a new ticket per WebSocket attempt
