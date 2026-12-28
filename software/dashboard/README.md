# Auralis web dashboard

Browser frontend for the Auralis research wearable, built against the contracts in
`software/backend/contracts` (protocol 1.3, firmware 0.7.0, hardware line `perfboard_p4_as_built`).

> **Research prototype, not a medical device.** Auralis indicates stress-like patterns resembling a laboratory
> stressor response. It does not diagnose any condition. The backend cannot reach the prototype yet, so **every
> value in this build is simulated**, and every screen says so.

## Phase-I review build (30 Dec 2026)

The default build contains only the five screens the review needs, each backed by operations the backend already
serves:

| screen | route | backend operations it stands in for |
|---|---|---|
| Login | `/sign-in` | `request_enrolment_code`, `enrol_client` (code shown on the gateway console; simulated on the page) |
| Live dashboard | `/app/live` | realtime stream, `get_live_snapshot`, `get_device_health` |
| Device | `/app/device` | `get_device`, `get_device_compatibility`, `get_device_capabilities`, `get_device_health`, `request_connection`, `list_feature_availability` |
| Recording | `/app/recording` | `list_sessions`, `get_session`, `list_session_inferences`, `get_session_analytics` |
| Consent | `/app/consent` | `list_consents`, `grant_consent`, `withdraw_consent`, `get_privacy_summary` |

Exports, notifications and settings are **not** in this build because the backend does not serve them yet
(`planned-v1.json`). The patient app, clinician dashboard and the other wearable screens are kept in the code and
routed only in the full build (`npm run dev:full`); nothing was deleted.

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
npm run dev            # http://localhost:5173  review build
npm run dev:full       # every screen, including the patient app and clinician dashboard
npm test               # Vitest: contracts, stream handling, cohort, review build
npm run typecheck
npm run build          # dist/
npm run build:single   # one self-contained dist-single/index.html for demos
```

On Windows PowerShell, if `npm` is blocked ("running scripts is disabled"), use `npm.cmd ci` and `npm.cmd run dev`,
or run `Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned` once.

**Login in the review build:** keep or change the browser name, choose **Request a code**, then **Copy the code into
the form** on the simulated gateway console and **Sign in**. Credentials live in memory only, so a reload signs you out
(ADR-B11). **Simulator controls** in the top strip switch scenarios (signal degradation, connection loss, stale data,
delivery faults, malformed messages, incompatible device, calibration).

## Connecting the backend

`src/data/adapter.ts` is the only interface the screens use; method names are the backend `operationId`s.
`src/data/mock/` implements it on simulated data, and `src/data/http.ts` maps each operation to its path. To switch an
operation to the real gateway, implement it in `createHttpSource` following
`frontend-authentication-integration.md` (same host name for page and backend, `credentials: "include"`,
`X-Auralis-Request: 1`, access token in memory) and swap the source in `src/main.tsx`. `list_session_inferences` is
consumed in a reduced form (`SessionTimeline`); the HTTP adapter maps the stored records to it.

## Structure

```
src/
  app/scope.ts          which screens this build routes (review or full)
  app/Shell.tsx         navigation, "Simulated data" strip, footer
  domain/               Zod contracts and types, code texts, live state mapping
  data/adapter.ts       transport-independent interface (operationIds)
  data/mock/            simulator (as-built P4) and REST mock
  data/catalogue/       consent notices bundled from the contracts
  features/auth/        login (enrolment)
  features/live/        live dashboard
  features/device/      device page
  features/sessions/    recording
  features/consent/     consent
  features/…            patient app, clinician dashboard and other screens (full build)
tests/                  Vitest suites with fixtures copied from the contracts
```

## Changelog

- **0.4.0 (29 Dec 2026)**: Phase-I review build (login by enrolment code, live dashboard, device, one recording,
  consent) for the as-built P4; contracts synced to protocol 1.3 and firmware 0.7.0; simulator reports no battery
  divider and no actuator; new design system (soft palette, serif headings and figures, pill controls) across every
  screen; 4 new tests (44 total); axe WCAG 2 A/AA clean on all review screens in light and dark; no sideways overflow
  at 390 px.
- **0.3.0 (28 Dec 2026)**: patient app and clinician dashboard on a shared synthetic cohort.
- **0.2.0 (25 Dec 2026)**: landing, command menu, stale-state handling, accessibility fixes.
- **0.1.0 (13 Dec 2026)**: first build.

## Known limitations

- Nothing is connected to the backend yet; every value is simulated. Physical hardware is not validated.
- The consent notice texts are technical drafts, not approved by the project owner, a legal adviser or an ethics
  committee, and agreeing in the app is not research-participant consent.
- Motion is unvalidated and diagnostic only; skin temperature is uncalibrated.
- A manual screen-reader pass and a committed Playwright end-to-end suite are still to do.
