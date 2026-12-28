# Feature traceability: requirement → screen → contract → test

Source: `documentation/system-architecture/frontend-api-integration-matrix.md` at main @ 72ed46a. Status legend: **Mocked** = implemented against deterministic synthetic fixtures with the contract shape; **Partial** = some aspects implemented; **Blocked** = waits on a gateway operation; **Deferred** = not in this delivery. No row is live-integrated: nothing beyond `/health/*` is served by the gateway yet.

| # | section | feature | class | screen | operations (planned) | status | evidence |
|---|---|---|---|---|---|---|---|
| 1 | 2.1 Device onboarding and pairing | device discovery | P4 · BE · PV | Device (pairing dialog, compatibility, connection log) | `start_scan`, `get_discovery` | Mocked | Scan flow on fixtures (S01) |
| 2 | 2.1 Device onboarding and pairing | supported-device identification | P4 · BE | Device (pairing dialog, compatibility, connection log) | `get_discovery` | Mocked | tests/stream.test.ts (reconnection, foreign device) |
| 3 | 2.1 Device onboarding and pairing | compatibility status | P4 · BE | Device (pairing dialog, compatibility, connection log) | `get_device_compatibility` | Mocked | tests/stream.test.ts (reconnection, foreign device) |
| 4 | 2.1 Device onboarding and pairing | pairing guidance | P4 · FE · PV | Device (pairing dialog, compatibility, connection log) | `get_discovery` (`guidance`), `get_device_compatibility` | Mocked | Guided dialog on fixtures; OS dialog needs PHY |
| 5 | 2.1 Device onboarding and pairing | connection progress | P4 · BE | Device (pairing dialog, compatibility, connection log) | `request_connection`, `get_device_health` | Mocked | tests/stream.test.ts (reconnection, foreign device) |
| 6 | 2.1 Device onboarding and pairing | connection failure reasons | P4 · BE | Device (pairing dialog, compatibility, connection log) | `get_device_compatibility`, `get_device_health` | Mocked | tests/stream.test.ts (reconnection, foreign device) |
| 7 | 2.1 Device onboarding and pairing | recovery and reconnection | P4 · BE · PV | Device (pairing dialog, compatibility, connection log) | `request_connection` | Mocked | tests/stream.test.ts (reconnection, foreign device) |
| 8 | 2.1 Device onboarding and pairing | device registration and management | P4 · BE | Device (pairing dialog, compatibility, connection log) | `register_device`, `list_devices`, `get_device`, `update_device`, `revoke_device` | Mocked, read-only | get_device/list_devices shown; rename/revoke UI not built |
| 9 | 2.2 Device health | battery information | P4 · BE · PV | Device; Overview (power, readiness) | `get_device_health` | Mocked | tests/format.test.ts (no battery %, em dash) |
| 10 | 2.2 Device health | firmware version | P4 · BE | Device; Overview (power, readiness) | `get_device` | Mocked | tests/format.test.ts (no battery %, em dash) |
| 11 | 2.2 Device health | hardware revision | P4 · BE | Device; Overview (power, readiness) | `get_device` | Mocked | tests/format.test.ts (no battery %, em dash) |
| 12 | 2.2 Device health | protocol version | P4 · BE | Device; Overview (power, readiness) | `get_device` | Mocked | tests/format.test.ts (no battery %, em dash) |
| 13 | 2.2 Device health | connectivity | P4 · BE | Device; Overview (power, readiness) | `get_device_health` | Mocked | tests/format.test.ts (no battery %, em dash) |
| 14 | 2.2 Device health | last-seen information | P4 · BE | Device; Overview (power, readiness) | `get_device`, `get_device_health` | Mocked | tests/format.test.ts (no battery %, em dash) |
| 15 | 2.2 Device health | synchronisation status | P4 · BE | Device; Overview (power, readiness) | `get_sync_status` | Mocked | tests/format.test.ts (no battery %, em dash) |
| 16 | 2.2 Device health | device faults | P4 · BE | Device; Overview (power, readiness) | `get_device_health` | Mocked | tests/format.test.ts (no battery %, em dash) |
| 17 | 2.2 Device health | supported capabilities | P4 · BE | Device; Overview (power, readiness) | `get_device_capabilities` | Mocked | tests/format.test.ts (no battery %, em dash) |
| 18 | 2.3 Live physiological monitoring | supported physiological features | P4 · BE | Overview; Live monitoring | `list_feature_availability`, `get_device_capabilities` | Mocked | tests/stream.test.ts (state mapping, stale, incompatible) |
| 19 | 2.3 Live physiological monitoring | current inference | P4 · BE | Overview; Live monitoring | `get_live_snapshot` | Mocked | tests/stream.test.ts (state mapping, stale, incompatible) |
| 20 | 2.3 Live physiological monitoring | inference validity | P4 · BE | Overview; Live monitoring | `get_live_snapshot` | Mocked | tests/stream.test.ts (state mapping, stale, incompatible) |
| 21 | 2.3 Live physiological monitoring | signal-quality indicators | P4 · BE · PV | Overview; Live monitoring | `get_live_snapshot` | Mocked | tests/stream.test.ts (state mapping, stale, incompatible) |
| 22 | 2.3 Live physiological monitoring | calibration state | P4 · BE | Overview; Live monitoring | `get_live_snapshot` | Mocked | tests/stream.test.ts (state mapping, stale, incompatible) |
| 23 | 2.3 Live physiological monitoring | data freshness | P4 · BE | Overview; Live monitoring | `get_live_snapshot` | Mocked | tests/stream.test.ts (state mapping, stale, incompatible) |
| 24 | 2.3 Live physiological monitoring | device and session provenance | P4 · BE | Overview; Live monitoring | `get_live_snapshot`, `get_session` | Mocked | tests/stream.test.ts (state mapping, stale, incompatible) |
| 25 | 2.4 Stress insights and analytics | historical trends | P4 · BE | Sessions; Session detail | `get_trends` | Mocked | Screenshot review |
| 26 | 2.4 Stress insights and analytics | valid-observation coverage | P4 · BE | Sessions; Session detail | `get_session_analytics`, `get_trends` | Mocked | Screenshot review |
| 27 | 2.4 Stress insights and analytics | session summaries | P4 · BE | Sessions; Session detail | `list_sessions`, `get_session`, `get_session_analytics` | Mocked | Screenshot review |
| 28 | 2.4 Stress insights and analytics | stress episodes (where justified) | P4 · BE | Sessions; Session detail | `get_session_analytics` | Mocked | Screenshot review |
| 29 | 2.4 Stress insights and analytics | signal-quality summaries | P4 · BE | Sessions; Session detail | `get_session_analytics` | Mocked | Screenshot review |
| 30 | 2.4 Stress insights and analytics | plain-language explanations | P4 · BE · FE | Sessions; Session detail | `get_session_analytics` | Mocked | Screenshot review |
| 31 | 2.4 Stress insights and analytics | uncertainty and limitations | P4 · BE | Sessions; Session detail | `get_session_analytics` | Mocked | Screenshot review |
| 32 | 2.5 Calibration and reliability | calibration progress | P4 · BE | Calibration; Device (faults) | `get_live_snapshot` | Mocked | tests/format.test.ts (fault/flag text coverage) |
| 33 | 2.5 Calibration and reliability | calibration readiness | P4 · BE | Calibration; Device (faults) | `get_live_snapshot` | Mocked | tests/format.test.ts (fault/flag text coverage) |
| 34 | 2.5 Calibration and reliability | failure reasons | P4 · BE | Calibration; Device (faults) | `list_session_events` | Mocked | tests/format.test.ts (fault/flag text coverage) |
| 35 | 2.5 Calibration and reliability | fault states | P4 · BE | Calibration; Device (faults) | `get_device_health` | Mocked | tests/format.test.ts (fault/flag text coverage) |
| 36 | 2.5 Calibration and reliability | recovery guidance | P4 · FE | Calibration; Device (faults) | - (static text keyed by fault and reason codes) | Mocked | tests/format.test.ts (fault/flag text coverage) |
| 37 | 2.5 Calibration and reliability | alert state and inhibition reasons | P4 · BE | Calibration; Device (faults) | `get_live_snapshot` | Mocked | tests/format.test.ts (fault/flag text coverage) |
| 38 | 2.6 History and offline experience | historical records | P4 · BE | Live (gaps); Sessions; Alerts (gap timeline) | `list_session_inferences`, `list_session_status`, `list_session_events` | Mocked | tests/stream.test.ts (delivery faults, gaps) |
| 39 | 2.6 History and offline experience | incremental sync cursors | P4 · BE | Live (gaps); Sessions; Alerts (gap timeline) | `get_sync_changes` | Blocked | Needs get_sync_changes from gateway; resync_required handled in stream state |
| 40 | 2.6 History and offline experience | pagination | P4 · BE | Live (gaps); Sessions; Alerts (gap timeline) | all list operations | Partial | Adapter returns Page<T>; mock returns single page |
| 41 | 2.6 History and offline experience | filtering | P4 · BE | Live (gaps); Sessions; Alerts (gap timeline) | `list_sessions` (`device_id`, `started_after`, `started_before`, `origin`), `list_session_inferences` (`state`), `list_session_events` (`kind`) | Deferred | Session filters not yet exposed in UI |
| 42 | 2.6 History and offline experience | data-gap representation | P4 · BE | Live (gaps); Sessions; Alerts (gap timeline) | `list_session_gaps` | Mocked | tests/stream.test.ts (delivery faults, gaps) |
| 43 | 2.6 History and offline experience | last synchronisation time | P4 · BE · FE | Live (gaps); Sessions; Alerts (gap timeline) | `get_sync_status` | Mocked | tests/stream.test.ts (delivery faults, gaps) |
| 44 | 2.6 History and offline experience | stale-data semantics | P4 · BE | Live (gaps); Sessions; Alerts (gap timeline) | all live views | Mocked | tests/stream.test.ts (delivery faults, gaps) |
| 45 | 2.6 History and offline experience | offline cache contract | FE | Live (gaps); Sessions; Alerts (gap timeline) | - | Partial | In-memory server cache + stream store, cleared on sign-out/deletion; no persistent offline cache yet (needs storage decision with backend) |
| 46 | 2.6 History and offline experience | history recovery after disconnection | FW · RM | Live (gaps); Sessions; Alerts (gap timeline) | - | Deferred (FW/RM) | Stated as unavailable on Device, Live and gap text |
| 47 | 2.7 User preferences | notification preferences | P4 · BE | Settings (display, notifications, goal) | `get_preferences`, `replace_preferences` | Mocked | Screenshot review |
| 48 | 2.7 User preferences | display units and presentation | FE · BE | Settings (display, notifications, goal) | same | Mocked | Screenshot review |
| 49 | 2.7 User preferences | privacy settings | P4 · BE | Settings (display, notifications, goal) | `get_privacy_summary`, `replace_retention` | Mocked | Screenshot review |
| 50 | 2.7 User preferences | consent settings | P4 · BE | Settings (display, notifications, goal) | `list_consents`, `grant_consent`, `withdraw_consent` | Mocked | Screenshot review |
| 51 | 2.7 User preferences | user-defined goals | FE (limited) | Settings (display, notifications, goal) | - | Mocked | Screenshot review |
| 52 | 2.8 Privacy and data lifecycle | data access | P4 · BE | Settings (privacy); Session export | `get_privacy_summary`, `create_export` | Mocked | Screenshot review |
| 53 | 2.8 Privacy and data lifecycle | consent management | P4 · BE | Settings (privacy); Session export | `list_consents`, `grant_consent` | Mocked | Screenshot review |
| 54 | 2.8 Privacy and data lifecycle | consent withdrawal | P4 · BE | Settings (privacy); Session export | `withdraw_consent` | Mocked | Screenshot review |
| 55 | 2.8 Privacy and data lifecycle | data retention | P4 · BE | Settings (privacy); Session export | `get_privacy_summary`, `replace_retention` | Mocked | Screenshot review |
| 56 | 2.8 Privacy and data lifecycle | data export | P4 · BE | Settings (privacy); Session export | `create_export`, `get_export`, `download_export` | Mocked | Screenshot review |
| 57 | 2.8 Privacy and data lifecycle | data deletion | P4 · BE | Settings (privacy); Session export | `create_deletion_request`, `get_deletion_request` | Mocked | Screenshot review |
| 58 | 2.8 Privacy and data lifecycle | device / session authorisation | P4 · BE | Settings (privacy); Session export | `revoke_device`, scopes | Mocked | Closing 4001 → sign-out tested; scopes come from backend |
| 59 | 2.8 Privacy and data lifecycle | local identity lifecycle | P4 · BE | Settings (privacy); Session export | `get_local_identity` | Mocked | Synthetic identity, in-memory token, expiry via closing 4001 |
| 60 | 2.9 Notifications | application-level events | P4 · BE | Notifications panel; Alerts | `list_notifications`, `acknowledge_notification` | Mocked | Screenshot review |
| 61 | 2.9 Notifications | connection and recovery | P4 · BE | Notifications panel; Alerts | same | Mocked | Screenshot review |
| 62 | 2.9 Notifications | calibration and signal quality | P4 · BE | Notifications panel; Alerts | same | Mocked | Screenshot review |
| 63 | 2.9 Notifications | battery and device health | P4 · BE · PV | Notifications panel; Alerts | same | Mocked | Screenshot review |
| 64 | 2.9 Notifications | stress-related events | P4 · BE | Notifications panel; Alerts | same | Mocked | Screenshot review |
| 65 | 2.9 Notifications | wearable alert behaviour | P4 (device) · PV | Notifications panel; Alerts | read-only: `get_live_snapshot` | Mocked, read-only | No control operation anywhere in UI |
| 66 | 2.10 Product experience | glanceable interfaces | FE | All screens | - | Mocked | Screenshot review |
| 67 | 2.10 Product experience | responsive desktop and mobile layouts | FE | All screens | - | Mocked | Screenshot review |
| 68 | 2.10 Product experience | accessible state indicators | FE | All screens | - | Mocked | Screenshot review |
| 69 | 2.10 Product experience | meaningful trends | P4 · BE | All screens | - | Mocked | Screenshot review |
| 70 | 2.10 Product experience | clear synchronisation status | P4 · BE | All screens | - | Mocked | Screenshot review |
| 71 | 2.10 Product experience | explicit offline behaviour | FE | All screens | - | Mocked | Screenshot review |
| 72 | 2.10 Product experience | guided onboarding and recovery | P4 · BE · FE | All screens | - | Mocked | Screenshot review |
| 73 | 2.10 Product experience | trustworthy data explanations | P4 · BE | All screens | - | Mocked | Screenshot review |
| 74 | 2.10 Product experience | premium visual experience | FE | All screens | - | Mocked | Screenshot review |

## Monitoring dashboards (added 28 Dec 2026, not in the integration matrix)

These come from the upgrade brief for the patient and clinician experience. All run on the synthetic cohort;
none has a gateway operation yet.

| # | area | feature | screen | status | evidence |
|---|---|---|---|---|---|
| D1 | Clinician overview | totals, active monitoring, recent readings, need review | `/clinic` | Mocked | tests/cohort.test.ts (status), screenshot review |
| D2 | Clinician overview | attention queue, recent alerts, recent activity | `/clinic` | Mocked | flow check: acknowledge from overview |
| D3 | Patient management | searchable, filterable list; status, connectivity, last sync | `/clinic/patients` | Mocked | screenshot review, URL-held filters |
| D4 | Patient management | profile and history | `/clinic/patients/:id` (Notes and history) | Mocked | screenshot review |
| D5 | Individual monitoring | latest HR, HRV (sim), EDA against baseline | record snapshot | Mocked | live participant agrees with patient Home |
| D6 | Individual monitoring | trends, date ranges, comparisons, baseline, previous period, event timeline | Monitoring tab | Mocked | tests/cohort.test.ts (series = daily summaries, bucketing) |
| D7 | Clinical review | episodes with associated readings and check-ins | Episodes tab | Mocked | screenshot review |
| D8 | Clinical review | GAD-7, BAI, HAM-A history with bands | Questionnaires tab | Mocked | tests/cohort.test.ts (bands, GAD-7 alert) |
| D9 | Clinical review | historical reports | Reports tab, `/clinic/reports` | Mocked | download via artifact capability |
| D10 | Alerts | physiological change, unusual pattern, disconnection, missing data, questionnaire | `/clinic/alerts` | Mocked | tests/cohort.test.ts (every alert kind) |
| D11 | Alerts | review and acknowledgement status, bulk actions, thresholds | inbox, Alerts tab | Mocked | tests/cohort.test.ts (threshold recompute, shared review) |
| D12 | Patient dashboard | latest readings, daily/weekly/monthly summaries, baseline comparison | `/app`, `/app/trends` | Mocked | screenshot review |
| D13 | Patient dashboard | activity timeline, unusual-pattern indicators | `/app` (Your day), Trends | Mocked | screenshot review |
| D14 | Patient dashboard | symptoms and questionnaire history | `/app/checkins` | Mocked | flow check: check-in and GAD-7 reach clinician |
| D15 | Patient dashboard | notifications and status | Home (From your care team), bell | Mocked | flow check: clinician review reaches patient |
| D16 | Both | clearly labelled simulated data | strip, sim tags, fictional tags | Mocked | axe and screenshot review |

