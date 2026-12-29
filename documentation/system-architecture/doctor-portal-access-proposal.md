# Doctor portal access: proposal (not implemented)

| field | value |
|---|---|
| status | **proposal, awaiting owner approval**. Nothing in this document is implemented. |
| date | 29 Dec 2026 |
| scope | how a doctor could see a participant's data through the gateway without weakening ADR-B05 or ADR-B11 |
| touches protected contracts | yes: the operation-permission matrix (`auth/policy.py`), the OpenAPI security scheme and the consent purposes. Each change below is marked and needs approval first. |
| frontend today | `software/dashboard/src/features/auth/DoctorSignIn.tsx`: in backend mode the doctor portal shows this gap and offers the labelled demonstration; no doctor route reads gateway data |

## 1. Why the doctor portal cannot read gateway data today

The facts, from [backend-architecture-decisions.md](backend-architecture-decisions.md):

1. **One identity.** The gateway has one local identity (ADR-B11), and every consent belongs to it as a constant subject
   (amendment choice 32). There is no second person whose role could be "doctor".
2. **Scopes, not roles.** A client holds `read`, `write`, `export` and, when asked for at enrolment and shown on the
   console, `admin` (choice 4). No scope says "may see this participant's data on their behalf".
3. **Every principal is the local operator.** Object-level checks exist for devices and data origins (choices 16 and
   17), but every principal of this release has full access to both; restricted principals exist only in tests.
4. **Loopback only.** The gateway binds 127.0.0.1 (ADR-B05). A doctor on another computer cannot reach it, and making
   it reachable is the security milestone (ADR-B11 condition 19: adversarial verification and TLS), which is not done.
5. **Presentation modes grant nothing.** The website's demonstration, bench and research labels are not roles.

So any "doctor account" that could be made today would be a second client of the same participant, with the
participant's own scopes: an unrestricted view of their data, outside any consent of theirs. The brief forbids that
("Do not grant unrestricted patient access or bypass consent requirements"), and so does ADR-B11 condition 4. The
portal therefore shows the gap instead.

## 2. Exact gaps

| # | gap | where it lives | needed for |
|---|---|---|---|
| G1 | no scope for read-only clinical review | `auth/policy.py` (`Scope`, `OPERATION_POLICIES`), OpenAPI `localBearer` scopes | stage A |
| G2 | no consent purpose for sharing with a clinician | `domain/application.py` `ConsentPurpose` (`local_storage`, `analytics`, `export`) and the notice versions (choice 33) | stage A |
| G3 | no restricted principal in production: `ResourceAccess` is always full | `auth/` principal construction | stage A |
| G4 | no audit record of who looked at what | `observability.py` events | stage A |
| G5 | one subject only: consents, sessions and devices are not keyed by participant | consent subject (choice 32), store schema | stage B |
| G6 | no network exposure, no TLS, no federated identity | ADR-B05, ADR-B11 alternative (c) | stage B |

## 3. Proposal, stage A: a doctor at this gateway, for its one participant

The smallest change that gives a doctor a real, consented, read-only view. It adds no database, no second process
and no network exposure, and every piece reuses a mechanism that exists.

1. **Scope `clinical_read`** (G1, protected contract: additive). Granted only by the existing console-confirmed
   enrolment: the console line that prints the enrolment code also prints "clinical review, read only". A client with
   `clinical_read` holds no other scope; enrolment refuses the combination with `write`, `export` or `admin`.
2. **The operations it may call** are a fixed list in the matrix, each also allowed to `read` as today:
   `get_local_identity`, `list_devices`, `get_device`, `get_device_health`, `get_live_snapshot`, `list_sessions`,
   `get_session`, `list_session_gaps`, `list_session_inferences`, `list_session_events`, `list_session_status`,
   `list_session_annotations`, `get_session_analytics`, `get_trends`, `list_consents`, `create_realtime_ticket`.
   Never: consent decisions, retention, deletion, export, device registration or revocation, connection, the USB bench
   operations, client management, preferences, annotations, the simulator. Deny by default stays: an operation not on
   the list answers 403 `insufficient_scope`, like any missing scope.
3. **Consent purpose `clinical_review`** (G2, protected contract: additive enum value with its own notice version).
   Only the participant's client (`write`) can grant it; a `clinical_read` client can neither grant nor withdraw it.
   Every `clinical_read` request is admitted only under the grant in force, taken at admission and checked again
   before the answer, exactly as analytics consent is (choices 31 and 40). Analytics operations need `analytics` as
   well. A withdrawal takes effect before it is stored (choice 36), so the doctor's next request is refused.
4. **A restricted principal** (G3). A `clinical_read` client gets the `ResourceAccess` that choices 16 and 17 already
   enforce: readable origin `device_live` only (never `device_synthetic` bench fixtures or the `simulated` history),
   and the devices the participant named when granting. The object-level tests that today use substituted principals become tests of a
   real one.
5. **Audit** (G4). One privacy-aware log event per admitted `clinical_read` request (`clinical.read`, with the
   operation, the client and the object identifiers, never values), and one per refusal. The participant's privacy
   summary gains a count of clinical reads (additive field, protected contract).
6. **Ending it.** The participant withdraws `clinical_review`, or revokes the doctor's client with the existing
   `revoke_auth_client` (`admin`); both already end credentials and connections at once.
7. **Frontend.** With a `clinical_read` session, `/clinic` shows one patient, the participant of this gateway, built
   from the operations above; the demonstration with synthetic patients stays separate and labelled.

What stage A does not give: more than one patient, or a doctor anywhere but at this computer. Both need stage B.

## 4. Stage B (not proposed now): several participants, a remote doctor

Needs a subject per participant (G5: consent subject, sessions and devices keyed by participant, a migration of the
encrypted store) and network exposure (G6), which ADR-B05 and ADR-B11 allow only after the security milestone: TLS,
adversarial verification and, for a remote or public client, OAuth 2.0 / OIDC with PKCE (ADR-B11 alternative (c),
RFC 7636, RFC 8252, RFC 9700). That is a separate milestone and is not part of this task.

## 5. Approvals needed before any of stage A is built

1. Extending the authorisation architecture with the scope `clinical_read` and its fixed operation list (G1).
2. The consent purpose `clinical_review` and the wording of its notice (G2; like the other notices, an owner decision).
3. That a doctor's client is enrolled only at the gateway's console, in person.
4. Whether clinical review may ever include exports (this proposal: no).
5. Ethics: a doctor reviewing a real participant's data falls under the study protocol; until the IEC approval, only
   bench fixtures and synthetic data, as today.
6. Scheduling stage B's security milestone, if a remote doctor is wanted at all.

## 6. Verification stage A would need

The scope matrix with the new scope (every operation, allowed and refused); enrolment refusing `clinical_read`
combined with another scope; consent refused, granted, withdrawn while a request waits, and unavailable; origin and
device restriction (synthetic history invisible; an unshared device answers like an unknown one); audit events with no
values; revocation ending a live connection; and the existing suites unchanged.

## 7. Rejected

| alternative | why |
|---|---|
| give the doctor the participant's credential, or a second client with the same scopes | unrestricted access outside any consent; ADR-B11 condition 4 |
| a website-only "doctor role" switch | the gateway would still serve everything to the same client; the role would be decoration |
| a separate doctor database or service | duplicates the store and its consent logic; the brief forbids a second database |
| exposing the gateway on the LAN for a doctor's laptop now | ADR-B05: prohibited until the security milestone |
