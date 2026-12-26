"""Loopback demonstration of the session analytics and trends, without a wearable.

    .venv\\Scripts\\python.exe tools\\session_analytics_demo.py                      # run, print the JSON report
    .venv\\Scripts\\python.exe tools\\session_analytics_demo.py --examples FILE      # also write the answers it shows

The application is the real one, served by Uvicorn on 127.0.0.1 with the configuration, rate limits, console enrolment
and encrypted store that ``serve`` uses (see ``device_api_demo.py``, whose driver this tool shares). It reads a short
history that is written first: windows made up from golden protocol vectors, taken through the session gate. They carry
the origin ``device_live``, the one a trend counts unless another is named, and a second device has ``simulated``
records. Both are labels of the simulated link, and nothing in the history was measured.

The application runs twice on that history. In the first run the synthetic user has not consented to analytics, so both
operations refuse. In the second the consent is given, and later withdrawn, through the authenticated operations, as an
application does it for its user (``privacy_api_demo.py`` shows those in full).

Each check is listed with its observed value and was worked out by hand from the pattern of the history; the exit
status is 0 only if all pass. Credentials are never printed, and the logs of both runs are searched for them.
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import shutil
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))

from _analytics import guide_history
from _devices import AdvertisingTransport
from auralis_backend.domain.application import ConsentPurpose
from auralis_backend.persistence.store import StorageConfig, TelemetryStore
from auralis_backend.security.keys import DpapiProtector
from device_api_demo import API, ENTROPY, EVIDENCE_LABEL, Console, Driver, Secrets, Step, served
from session_api_demo import answer, stored

CONSENT = [403, "consent_required"]
TRENDS = "/analytics/trends"


def write_history(root: Path) -> dict[str, str]:
    store = TelemetryStore(StorageConfig(root), DpapiProtector(entropy=ENTROPY))
    store.open()
    try:
        store.change_consent(ConsentPurpose.LOCAL_STORAGE, "granted")  # the synthetic user's
        ids: dict[str, str] = guide_history(store)
        return ids
    finally:
        store.close()


def span(device: str, start: str, end: str, bucket: str) -> dict[str, str]:
    return {"device_id": device, "from": f"{start}Z", "to": f"{end}Z", "bucket": bucket}


def counts(buckets: list[dict[str, Any]]) -> list[list[Any]]:
    """Observed, valid, withheld and not ready windows, positive ones and their share, for each bucket."""
    return [
        [
            *(b["windows"][k] for k in ("observed", "valid", "withheld", "not_ready")),
            b["positive_smoothed_windows"],
            b["positive_fraction_of_valid"],
        ]
        for b in buckets
    ]


async def without_consent(root: Path, ids: dict[str, str], secrets: Secrets, log: io.StringIO) -> list[Step]:
    console, steps = Console(), []
    async with served(root, AdvertisingTransport(), console, log) as (client, _):
        d = Driver(client, secrets)
        await d.enrol(console, "Demo viewer", ["read"])
        client.cookies.clear()
        s = Step("1 without consent", "none was given: both operations refuse, the history stays readable")
        summary = await d.get(f"/sessions/{ids['session']}/analytics")
        trend = await d.get(TRENDS, params=span(ids["device"], "2026-12-01T00:00:00", "2026-12-05T00:00:00", "day"))
        s.check("get_session_analytics", answer(summary), answer(summary) == CONSENT)
        s.check("get_trends", answer(trend), answer(trend) == CONSENT)
        detail = await d.get(f"/sessions/{ids['session']}")
        s.check("get_session", detail.status_code, detail.status_code == 200)
        ready = {c["name"]: c for c in (await client.get("/health/ready")).json()["components"]}["session_analytics"]
        s.check("readiness", [ready["status"], ready["state"]], ready["state"] == "consent_required")
        features = {f["feature"]: f["status"] for f in (await d.get("/features")).json()}
        s.check("feature", features["analytics.trends"], features["analytics.trends"] == "requires_backend")
        steps.append(s)
    return steps


async def with_consent(  # noqa: PLR0915 - one workflow, in the order a frontend follows it
    root: Path, ids: dict[str, str], secrets: Secrets, log: io.StringIO
) -> tuple[list[Step], dict[str, Any]]:
    console, steps = Console(), []
    async with served(root, AdvertisingTransport(), console, log) as (client, app):
        d, writer = Driver(client, secrets), Driver(client, secrets)
        await d.enrol(console, "Demo viewer", ["read"])
        await writer.enrol(console, "Demo writer", ["write"])
        client.cookies.clear()
        await writer.decide("analytics")
        tables = ("records", "gaps", "recording_sessions", "change_log")
        before = {t: stored(app, t) for t in tables}

        s = Step("2 session summary", "synthetic consent: every number with its denominator")
        r = await d.get(f"/sessions/{ids['session']}/analytics")
        summary = r.json()
        windows = summary["coverage"]["windows"]
        s.check("observed, valid, withheld, not ready", windows, list(windows.values()) == [19, 15, 2, 2])
        share = [summary["positive_smoothed_windows"], summary["positive_fraction_of_valid"]]
        s.check("positive windows, share of valid ones", share, share == [7, 7 / 15])
        reasons = {x["reason"]: x["windows"] for x in summary["withheld_reasons"]}
        s.check("reasons of 2 withheld windows", reasons, reasons == {"ppg_contact": 2, "eda_flat": 1})
        s.check("calibrations", summary["calibration_outcomes"], summary["calibration_outcomes"] == {"accepted": 1})
        conflict = [x for x in summary["limitations"] if x.startswith("1 conflicting")]
        s.check("the conflicting delivery is disclosed", len(conflict), len(conflict) == 1)
        steps.append(s)

        s = Step("3 alert episodes", "runs of positive windows; none continues over a window that says nothing")
        episodes = [
            [e["first_device_seq"], e["last_device_seq"], e["windows"], e["interrupted_by"]]
            for e in summary["alert_episodes"]
        ]
        wanted = [[4, 6, 3, "none"], [9, 10, 2, "withheld_window"], [15, 16, 2, "data_gap"]]
        s.check("first, last, windows, end", episodes, episodes == wanted)
        last = (await d.get(f"/sessions/{ids['last']}/analytics")).json()
        end = [e["interrupted_by"] for e in last["alert_episodes"]]
        s.check("a session that ends in an alert", end, end == ["session_end"])
        simulated = (await d.get(f"/sessions/{ids['simulated_session']}/analytics")).json()["alert_episodes"]
        end = [[e["first_device_seq"], e["last_device_seq"], e["interrupted_by"]] for e in simulated]
        s.check("ended by a window that is not ready", end, end == [[1, 2, "not_ready"], [5, 6, "none"]])
        steps.append(s)

        s = Step("4 hours", "the session on both sides of 10:00 UTC, and an hour without records")
        r = await d.get(TRENDS, params=span(ids["device"], "2026-12-01T09:30:00", "2026-12-01T12:00:00", "hour"))
        hours = r.json()
        got = counts(hours)
        s.check("buckets", got, got == [[3, 1, 0, 2, 0, 0.0], [16, 14, 2, 0, 7, 0.5], [0, 0, 0, 0, 0, None]])
        first = [hours[0]["start"], hours[0]["end"]]
        s.check("the first one is cut", first, first == ["2026-12-01T09:30:00Z", "2026-12-01T10:00:00Z"])
        steps.append(s)

        s = Step("5 days", "a day without records and one with withheld windows only have no share: null, not zero")
        r = await d.get(TRENDS, params=span(ids["device"], "2026-12-01T00:00:00", "2026-12-05T00:00:00", "day"))
        days = r.json()
        got = counts(days)
        s.check(
            "buckets",
            got,
            got == [[19, 15, 2, 2, 7, 7 / 15], [0, 0, 0, 0, 0, None], [4, 0, 4, 0, 0, None], [4, 4, 0, 0, 2, 0.5]],
        )
        steps.append(s)

        s = Step("6 origins", "one origin per trend: device_live unless another is named, and never added up")
        day = span(ids["simulated"], "2026-12-01T00:00:00", "2026-12-02T00:00:00", "day")
        unnamed = await d.get(TRENDS, params=day)
        s.check("a simulated device without origin", counts(unnamed.json()), counts(unnamed.json())[0][0] == 0)
        r = await d.get(TRENDS, params=day | {"origin": "simulated"})
        named = r.json()
        s.check("with origin=simulated", counts(named), counts(named) == [[8, 7, 0, 1, 4, 4 / 7]])
        r = await d.get(TRENDS, params=day | {"origin": "device_synthetic"})
        s.check("with origin=device_synthetic", counts(r.json()), counts(r.json())[0][0] == 0)
        live = span(ids["device"], "2026-12-01T00:00:00", "2026-12-05T00:00:00", "day")
        r = await d.get(TRENDS, params=live | {"origin": "device_live"})
        s.check("naming the default changes nothing", r.json() == days, r.json() == days)
        r = await d.get(TRENDS, params=day | {"origin": "all"})
        s.check("an unknown origin", answer(r), answer(r) == [422, "request_validation_failed"])
        steps.append(s)

        s = Step("7 refusals", "limits, unknown objects, credentials")
        wide = await d.get(TRENDS, params=span(ids["device"], "2026-01-01T00:00:00", "2027-01-03T00:00:00", "day"))
        s.check("367 days", answer(wide), answer(wide) == [422, "request_validation_failed"])
        year = await d.get(TRENDS, params=span(ids["device"], "2026-01-01T00:00:00", "2027-01-02T00:00:00", "day"))
        s.check("366 days", [year.status_code, len(year.json())], (year.status_code, len(year.json())) == (200, 366))
        unknown = await d.get("/sessions/ses_" + "0" * 24 + "/analytics")
        s.check("unknown session", answer(unknown), answer(unknown) == [404, "session_not_found"])
        scope = await writer.get(f"/sessions/{ids['session']}/analytics")
        s.check("without the scope read", answer(scope), answer(scope) == [403, "forbidden"])
        nobody = await client.get(f"{API}/sessions/{ids['session']}/analytics")
        s.check("without a credential", answer(nobody), nobody.status_code == 401)
        steps.append(s)

        s = Step("8 withdrawal", "the next request is refused, and nothing derived was stored")
        await writer.decide("analytics", withdraw=True)
        r = await d.get(f"/sessions/{ids['session']}/analytics")
        s.check("get_session_analytics", answer(r), answer(r) == CONSENT)
        after = {t: stored(app, t) for t in tables}
        s.check("rows", after, after == before)
        steps.append(s)
    s = Step("9 stop", "clean shutdown")
    unfinished = app.state.runtime.unfinished_at_shutdown
    s.check("unfinished", unfinished, unfinished == [])
    steps.append(s)
    return steps, {
        "get_session_analytics": summary,
        "get_trends_hour": hours,
        "get_trends_day": days,
        "get_trends_simulated": named,
        "consent_required": r.json(),
        "too_many_buckets": wide.json(),
    }


async def demo(root: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    secrets, log = Secrets(), io.StringIO()
    store = root / "store"
    ids = write_history(store)
    steps = await without_consent(store, ids, secrets, log)
    more, examples = await with_consent(store, ids, secrets, log)
    steps += more
    text = log.getvalue()
    s = Step("logs", "no credential and no number of a summary in the logs of either run")
    s.check("positive control: refusals are logged", True, "analytics.consent_required" in text)
    leaked = sum(v in text for v in secrets.values)
    s.check("credentials searched, found", [len(secrets.values), leaked], len(secrets.values) >= 6 and leaked == 0)
    named = [k for k in ("positive_smoothed_windows", "alert_episodes", "withheld_reasons") if k in text]
    s.check("fields of a summary", named, named == [])
    s.check("physical BLE library imported", "bleak" in sys.modules, "bleak" not in sys.modules)
    steps.append(s)
    report = {
        "evidence": EVIDENCE_LABEL,
        "consent": "of a synthetic user, given and withdrawn through the authenticated operations",
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "steps": [{"step": x.name, "what": x.what, "passed": x.passed, "checks": x.checks} for x in steps],
        "passed": all(x.passed for x in steps),
    }
    return report, examples


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--examples", type=Path, help="write the answers the frontend guide shows to this file")
    args = parser.parse_args(argv)
    root = Path(tempfile.mkdtemp(prefix="auralis-analytics-demo-"))
    try:
        report, examples = asyncio.run(demo(root))
    finally:
        shutil.rmtree(root, ignore_errors=True)
    if args.examples:
        args.examples.write_text(json.dumps(examples, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=1))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
