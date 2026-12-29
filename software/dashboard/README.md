# Auralis web dashboard

Browser frontend for the Auralis research wearable, built against the contracts in
`software/backend/contracts` (protocol 1.3, firmware 0.7.0, hardware line `perfboard_p4_as_built`).

> **Research prototype, not a medical device.** Auralis indicates stress-like patterns resembling a laboratory
> stressor response. It does not diagnose any condition.

**One build, two data modes, chosen when the page loads** (`src/app/dataMode.ts`):

- **Backend** (the default of `npm run dev`, `npm run build`, `npm run start`): every value comes from the local
  gateway (`software/backend`) at `http://127.0.0.1:8765`. When the gateway is unreachable the screens say so; nothing
  is simulated in its place. The strip at the top names the records' origin: simulated (the gateway's synthetic
  transport), synthetic bench data, **Bench data** (the wearable on its USB bench link), or device data.
- **Demonstration**: "Explore the demonstration" on the sign-in page (or "Open the doctor portal demonstration" on the
  doctor sign-in) switches this browser tab to the in-browser simulator and the synthetic cohort, with "Simulated
  data" on every screen and a "Leave demonstration" button. A new tab starts in backend mode again. The choice lives
  in the tab's `sessionStorage` (`auralis.data-mode`); it never reaches the gateway and grants nothing.
- `npm run dev:demo`, `npm run build:demo` and `npm run build:single` build a demonstration-only site (no switch),
  for previews without a gateway.

**Two portals.** The patient portal (`/app`) runs on the gateway. The doctor portal (`/clinic`) needs backend support
that does not exist yet (one local identity, no clinician scope, no consent purpose for clinical review): in backend
mode `/clinic` is the **Doctor sign-in** page, which says exactly what is missing and shows no patient data. The
proposal is `documentation/system-architecture/doctor-portal-access-proposal.md` (not implemented; needs approval).

On Windows, `scripts\windows\Start-Auralis.ps1` starts the gateway and this site together (see the repository's
`scripts\windows` and `documentation/setup-guides/usb-bench-link.md`). The wearable on its USB cable is bench only,
never a person.

## Phase-I review build (30 Dec 2026)

`npm run dev:review` and `npm run build:review` (or `VITE_SCOPE=review`) build only the five screens the review needs,
each backed by operations the backend already serves:

| screen | route | backend operations it stands in for |
|---|---|---|
| Login | `/sign-in` | `request_enrolment_code`, `enrol_client` (code shown on the gateway console; simulated on the page) |
| Live dashboard | `/app/live` | realtime stream, `get_live_snapshot`, `get_device_health` |
| Device | `/app/device` | `get_device`, `get_device_compatibility`, `get_device_capabilities`, `get_device_health`, `request_connection`, `list_feature_availability` |
| Recording | `/app/recording` | `list_sessions`, `get_session`, `list_session_inferences`, `get_session_analytics` |
| Consent | `/app/consent` | `list_consents`, `grant_consent`, `withdraw_consent`, `get_privacy_summary` |

Exports and notifications are not served by the backend yet (`planned-v1.json`); their controls say so. Every other
screen is in the default build.

### What the screens show for the as-built P4

Board: Seeed XIAO ESP32-C3 on the P4 perfboard, MAX30100 (pulse), MPU6500 (motion), ADS1115 (skin conductance and
skin temperature).

* Shown: heart rate (bpm, valid windows only), skin conductance (µS), motion (g, `signal.motion_sd_g`, diagnostic and
  unvalidated), signal quality (`signal.ppg_quality` plus the window's own checks), alert state (stress-like pattern,
  no stress-like pattern, withheld, not ready).
* Skin temperature comes from `status.diagnostic_measurements.skin_temp_c` and is always labelled **uncalibrated**.
* Not shown as working: battery percentage (the board has no divider; the contract reports `battery_state:
  "not_fitted"`, shown as **"Battery reading unavailable"**), finger EDA, and vibration (no actuator is configured;
  shown as **"Not available on this board"**). HRV is not shown.
* Wording: always "stress-like pattern". Never "panic attack detected", a stress percentage or a diagnosis.
* Every screen carries the **"Simulated data"** strip and the footer **"Research prototype, not a medical device"**.

### Consent

The consent screen follows `documentation/system-architecture/frontend-privacy-consent-integration.md`: three
purposes in a fixed order, the notice text shown in full from the bundled `consent-notices.json` (a copy of
`contracts/catalogue/consent-notices.json`; replace both together), agreeing never preselected, refusing as easy as
agreeing, the version shown is the version sent, a failed request is reconciled by reading `list_consents` again.
Withdrawing `local_storage` disconnects the wearable; nothing resumes until **Connect again** on the Device screen,
which needs a new grant, and the time in between stays a gap. The analytics consent gates only the episode summary
on the Recording screen; the stored windows stay readable.

## Run it

Requires Node.js 22 (22.22 or later) or 24.

```bash
npm ci
npm run dev            # http://127.0.0.1:5173  every screen on the local gateway (open exactly this address)
npm run build          # dist/
npm run start          # serve dist/ on http://127.0.0.1:5173 (what Start-Auralis.ps1 runs)
npm run dev:demo       # demonstration-only site (no gateway)
npm run dev:review     # the five Phase-I review screens on the local gateway
npm test               # Vitest: contracts, stream handling, cohort, review build, gateway history
npm run typecheck
npm run build:single   # one self-contained dist-single/index.html (demonstration) for previews
```

On Windows PowerShell, if `npm` is blocked ("running scripts is disabled"), use `npm.cmd ci` and `npm.cmd run dev`,
or run `Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned` once.

**Login, backend mode:** start the gateway (`software/backend/README.md`, with `AURALIS_BACKEND_STORAGE_ENABLED=true`
and `AURALIS_BACKEND_CORS_ALLOWED_ORIGINS=["http://127.0.0.1:5173"]`), choose **Request a code**, type the code the
gateway prints on its console and **Sign in**. The access credential stays in memory; after a reload the gateway
restores the session from its HttpOnly cookie (ADR-B11). Without a wearable, `software/backend/tools/frontend_dev_gateway.py`
serves the real application with a synthetic wearable.

**Login, demo mode:** choose **Request a code**, then **Copy the code into the form** on the simulated gateway console
and **Sign in**. **Simulator controls** in the top strip switch scenarios.

## The backend connection

`src/data/adapter.ts` is the only interface the screens use; method names are the backend `operationId`s.

- `src/data/http.ts` implements it on the served API, as the integration guides say:
  - the access credential in memory only, the HttpOnly refresh cookie (`credentials: "include"`) and
    `X-Auralis-Request: 1`;
  - one refresh at a time (Web Locks), shared between tabs (BroadcastChannel), and one refresh after a 401;
  - strict query parameters, the error envelope, and `Idempotency-Key` on registration.
- Planned operations reject with `not_served`, and their screens say "not available in this version".
- `src/data/live.ts` is the live feed. The WebSocket stream is not served yet, so it polls `get_live_snapshot`:
  - every 5 s while streaming and 12 s otherwise, one request at a time, paused while the tab is hidden, and waiting
    out `Retry-After`;
  - the stored windows, status records and gaps are read by re-requesting the cursor of the last page held, and
    reconciled from the start about every 5 minutes;
  - it hands them to the stream store as validated realtime messages.
- Connection state and freshness are the backend's own values.
- `src/data/mock/` is the demo implementation.
- `tests/fixtures/gateway_responses.json` holds responses of the real backend application with its synthetic wearable.
  `tests/backend.test.ts` checks them against the app's schemas.

## Structure

```
src/
  app/dataMode.ts       backend or demonstration, chosen per tab at page load
  app/scope.ts          which screens this build routes (full, or the review build)
  app/Shell.tsx         navigation, "Simulated data" strip, footer
  domain/               Zod contracts and types, code texts, live state mapping
  data/adapter.ts       transport-independent interface (operationIds)
  data/mock/            simulator (as-built P4) and REST mock
  data/catalogue/       consent notices bundled from the contracts
  features/auth/        login (enrolment), doctor sign-in
  features/live/        live dashboard
  features/device/      device page and the Auralis Device Manager (USB bench link)
  features/sessions/    recording
  features/consent/     consent
  features/patient/     patient portal; Gateway* pages read the gateway, the others the demonstration
  data/gatewayHistory.ts  sessions, inferences, gaps, analytics and annotations over a date range
  features/…            clinician dashboard (demonstration) and the other screens
tests/                  Vitest suites with fixtures copied from the contracts
```

## Changelog

- **0.6.0 (29 Dec 2026)**
  - One build with both portals; the data mode is chosen per tab at page load ("Explore the demonstration",
    "Leave demonstration"), never silently.
  - Patient portal on the gateway: Home, Trends and Check-ins read sessions, inferences, gaps, analytics and
    annotations (check-ins are stored as session annotations); HRV and questionnaires say they are not available.
  - Device page: the Auralis Device Manager (Scan USB Ports, port selection, Connect / Reconnect / Disconnect,
    Refresh Ports, the six connection stages, sensor status, live and raw bench readings).
  - Settings: this browser's scopes and sign-out; with `admin`, the enrolled browsers and revocation; device removal.
  - Doctor sign-in in backend mode instead of any patient data; proposal written for the backend support.
  - 69 tests.

- **0.5.0 (29 Dec 2026)**
  - White theme: colour tokens only, layout unchanged; checked element by element against the 0.4.0 captures.
  - Backend mode on the real gateway (HTTP adapter, polling live feed); demo mode only as an explicit build.
  - USB bench link: "Bench data" label, bench warning, and the link type on the device page.
  - Doctor portal and the cohort-backed patient screens say what the backend still needs instead of showing synthetic
    data.
  - 63 tests.

- **0.4.0 (29 Dec 2026)**: Phase-I review build (login by enrolment code, live dashboard, device, one recording,
  consent) for the as-built P4; contracts synced to protocol 1.3 and firmware 0.7.0; simulator reports no battery
  divider and no actuator; new design system (soft palette, serif headings and figures, pill controls) across every
  screen; 4 new tests (44 total); axe WCAG 2 A/AA clean on all review screens in light and dark; no sideways overflow
  at 390 px.
- **0.3.0 (28 Dec 2026)**: patient app and clinician dashboard on a shared synthetic cohort.
- **0.2.0 (25 Dec 2026)**: landing, command menu, stale-state handling, accessibility fixes.
- **0.1.0 (13 Dec 2026)**: first build.

## Known limitations

- Physical hardware is not validated: the USB bench path is verified end to end only with an emulated bench link, the
  bench firmware is compile-verified, and the physical steps are in `documentation/setup-guides/usb-bench-link.md`.
- The doctor portal shows no patient data from the gateway: the backend has one local identity, no clinician scope
  and no consent purpose for clinical review (proposal, not implemented:
  `documentation/system-architecture/doctor-portal-access-proposal.md`).
- Raw bench readings: IR only (the firmware does not acquire red), acceleration magnitude only (no axes, no
  gyroscope); the bench firmware must be 0.6.0 or later to send them.
- The consent notice texts are technical drafts, not approved by the project owner, a legal adviser or an ethics
  committee, and agreeing in the app is not research-participant consent.
- Motion is unvalidated and diagnostic only; skin temperature is uncalibrated.
- A manual screen-reader pass and a committed Playwright end-to-end suite are still to do.
