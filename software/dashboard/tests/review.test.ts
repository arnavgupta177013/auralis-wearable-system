import { describe, expect, it } from "vitest";
import { createMockSource, type ConsoleLine } from "../src/data/mock/mockSource";
import { Simulator } from "../src/data/mock/simulator";
import { ApiError } from "../src/data/adapter";
import notices from "../src/data/catalogue/consent-notices.json";

/** Phase-I review build: as-built P4 hardware, consent procedure, enrolment and the recording timeline. */
describe("review build", () => {
  it("simulates the as-built P4: no battery reading, no actuator, protocol 1.3, motion and uncalibrated skin temperature", () => {
    const msgs: Record<string, unknown>[] = [];
    const sim = new Simulator({ scenario: "typical_session", seed: 1, emit: (b) => msgs.push(...(b as Record<string, unknown>[])) });
    sim.start();
    sim.stop();
    const statuses = msgs.filter((m) => m.type === "device_status") as { record: { status: Record<string, any>; provenance: { protocol_minor: number } } }[];
    const windows = msgs.filter((m) => m.type === "inference_window") as { record: { window: { signal: { motion_sd_g: number | null } } } }[];
    expect(statuses.length).toBeGreaterThan(0);
    expect(windows.length).toBeGreaterThan(0);
    for (const s of statuses) {
      const st = s.record.status;
      expect(s.record.provenance.protocol_minor).toBe(3);
      expect(st.hardware.power.battery_mv).toBeNull();
      expect(st.hardware.power.battery_state).toBe("not_fitted");
      expect(st.hardware.actuator.configured).toBe(false);
      expect(st.hardware.board).toBe("xiao_esp32c3_p4_as_built");
      expect(st.alert.actuator_commanded).toBe(false);
      expect(st.alert.inhibit).toContain("no_actuator");
      expect(st.diagnostic_measurements.skin_temp_status).toBe("uncalibrated_beta");
    }
    expect(windows.every((w) => typeof w.record.window.signal.motion_sd_g === "number")).toBe(true);
  });

  it("grants only the notice version in force, and storage withdrawal blocks reconnecting", async () => {
    const { source } = createMockSource(1, "typical_session");
    const list = await source.rest.list_consents();
    expect(list.map((c) => c.purpose)).toEqual(["local_storage", "analytics", "export"]);
    for (const c of list) expect(notices.notices.some((n) => n.policy_version === c.policy_version)).toBe(true);
    await expect(source.rest.grant_consent({ purpose: "export", policy_version: "export-0" })).rejects.toBeInstanceOf(ApiError);
    const granted = await source.rest.grant_consent({ purpose: "export", policy_version: "export-1" });
    expect(granted.status).toBe("granted");
    await source.rest.withdraw_consent("local_storage");
    await expect(source.rest.request_connection("dev")).rejects.toMatchObject({ code: "consent_required" });
    await source.rest.grant_consent({ purpose: "local_storage", policy_version: "local-storage-1" });
    await expect(source.rest.request_connection("dev")).resolves.toEqual({ device_id: "dev_0000000000simp4wearable01", accepted: true, state: "connecting", reason: null });
    const summary = await source.rest.get_privacy_summary();
    expect(summary.consents).toHaveLength(3);
  });

  it("enrols only with the code printed on the gateway console", async () => {
    const { source, demo } = createMockSource(1, "typical_session");
    let line: ConsoleLine | null = null;
    demo.onConsole((l) => (line = l));
    const receipt = await source.rest.request_enrolment_code({ label: "Review laptop" });
    expect(receipt.delivery).toBe("gateway_console");
    expect(line).not.toBeNull();
    expect(line!.code_ref).toBe(receipt.code_ref);
    await expect(source.rest.enrol_client({ code: "aur_ec_wrong" })).rejects.toMatchObject({ status: 401 });
    const session = await source.rest.enrol_client({ code: line!.code });
    expect(session.token_type).toBe("Bearer");
    await expect(source.rest.enrol_client({ code: line!.code })).rejects.toMatchObject({ status: 401 });
    await expect(source.rest.request_enrolment_code({ label: "<script>" })).rejects.toBeInstanceOf(ApiError);
  });

  it("generates a recording whose windows agree with its summary", async () => {
    const { source } = createMockSource(1, "typical_session");
    const sessions = await source.rest.list_sessions();
    const s = sessions.items.find((x) => !x.open)!;
    const [t, a] = await Promise.all([source.rest.list_session_inferences(s.session_id), source.rest.get_session_analytics(s.session_id)]);
    const count = (st: string) => t.points.filter((p) => p.state === st).length;
    expect(t.points.length).toBe(s.coverage.windows.observed);
    expect(count("not_ready")).toBe(s.coverage.windows.not_ready);
    expect(count("withheld")).toBe(s.coverage.windows.withheld);
    expect(count("valid")).toBe(s.coverage.windows.valid);
    expect(t.points.filter((p) => p.state !== "valid").every((p) => p.hr_bpm === null)).toBe(true);
    const inEpisodes = a.alert_episodes.reduce((n, e) => n + (e.last_device_seq - e.first_device_seq), 0);
    expect(t.points.filter((p) => p.smoothed_alert).length).toBeLessThanOrEqual(inEpisodes);
    expect(t.points.filter((p) => p.smoothed_alert).length).toBeGreaterThan(0);
  });
});
