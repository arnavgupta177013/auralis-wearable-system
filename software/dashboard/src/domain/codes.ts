/**
 * Plain-language text for every stable code the contracts can emit.
 * Rule from the integration matrix: one message per stable code; unknown codes are shown
 * generically (never hidden, never mapped to a "good" state).
 */
import type { ConnectionState, ReliabilityState } from "./contracts";

export interface CodeText {
  title: string;
  detail: string;
  /** What the wearer can do on the device. The app never acts on the device itself. */
  action?: string;
}

export function describe(table: Record<string, CodeText>, code: string): CodeText {
  return (
    table[code] ?? {
      title: `Unrecognised code: ${code}`,
      detail: "This build does not have a description for this code. It is shown as reported and not interpreted.",
    }
  );
}

/** Inference withheld reasons, bit order of reasons_raw (inference_status.h). */
export const WITHHELD_REASONS: Record<string, CodeText> = {
  not_calibrated: { title: "Not calibrated", detail: "The wearable needs an accepted 5-minute resting calibration before it can classify windows.", action: "Start calibration on the wearable while seated and still." },
  calibrating: { title: "Calibrating", detail: "A calibration is in progress; windows are not classified until it finishes.", action: "Stay seated and still until calibration completes." },
  ppg_insufficient_data: { title: "Not enough pulse data", detail: "The optical sensor delivered too few samples in this 30 s window.", action: "Check that the sensor sits flat against the skin." },
  ppg_contact: { title: "Pulse sensor contact lost", detail: "The optical sensor reports poor skin contact.", action: "Tighten the strap slightly so the sensor window touches the skin." },
  ppg_saturated: { title: "Pulse signal saturated", detail: "The optical signal hit the sensor's limit, usually from ambient light or pressure.", action: "Shield the sensor from bright light and loosen the strap a little." },
  ppg_discontinuity: { title: "Pulse signal interrupted", detail: "The optical stream had a discontinuity inside the window.", action: "Keep the wrist still for the next window." },
  ppg_stale: { title: "Pulse data stale", detail: "No fresh optical samples arrived within the expected time.", action: "If this persists, restart the wearable." },
  ppg_flat_railed: { title: "Pulse signal flat", detail: "The optical signal was flat or pinned at a rail.", action: "Reseat the wearable on the wrist." },
  ppg_low_quality: { title: "Pulse signal quality low", detail: "Beat detection quality was below the acceptance threshold.", action: "Reduce movement and check sensor contact." },
  hr_missing: { title: "Heart rate unavailable", detail: "No valid heart rate could be computed for this window.", action: "Keep still and check sensor contact." },
  eda_insufficient_data: { title: "Not enough skin-conductance data", detail: "Too few EDA samples arrived in this window.", action: "Check the electrode contact under the strap." },
  eda_invalid_sample: { title: "Invalid skin-conductance sample", detail: "An EDA sample failed the frame checks.", action: "Check that both electrodes touch the skin." },
  eda_flat: { title: "Skin-conductance signal flat", detail: "The EDA signal showed no variation, which usually means lost electrode contact.", action: "Reseat the electrodes; a gel pad may help." },
  eda_low: { title: "Skin conductance too low", detail: "EDA stayed below the usable range for this window.", action: "Check electrode contact; dry skin can cause this." },
  nonfinite_feature: { title: "Feature could not be computed", detail: "A model input was not a finite number, so no classification was made." },
  ppg_rate_implausible: { title: "Pulse sample rate implausible", detail: "The measured optical sample rate was outside the accepted range." },
  ppg_clock_unlocked: { title: "Pulse sample clock not locked", detail: "The device has not yet estimated a stable optical sample clock.", action: "Wait for the next few windows." },
  ppg_no_pulse_evidence: { title: "No pulse detected", detail: "The optical signal contained no evidence of a pulse.", action: "Check that the wearable is worn and the sensor touches the skin." },
};

/** Calibration rejection flags (calibration.flags_raw bit names). */
export const CALIBRATION_FLAGS: Record<string, CodeText> = {
  sigma_invalid: { title: "Calibration statistics invalid", detail: "The EDA variability measured during calibration was zero or not a number.", action: "Repeat calibration after checking electrode contact." },
  eda_flat: { title: "Skin conductance flat during calibration", detail: "The EDA signal did not vary during the rest period.", action: "Reseat the electrodes and recalibrate." },
  eda_low: { title: "Skin conductance too low during calibration", detail: "EDA stayed below the usable range.", action: "Check electrode contact and recalibrate." },
  ppg_poor: { title: "Pulse signal poor during calibration", detail: "Optical quality was too low for a reliable baseline.", action: "Check sensor contact and keep still." },
  motion: { title: "Movement during calibration", detail: "Motion was detected during the rest period.", action: "Sit still, hand resting, and recalibrate." },
  sigma_out_of_range: { title: "Calibration statistics out of range", detail: "The measured EDA variability was outside the accepted range.", action: "Recalibrate at rest." },
  warn_sigma_outside_wesad: { title: "Baseline unlike training data", detail: "Accepted, but the EDA variability lies outside the range seen in WESAD. Treat classifications with extra caution." },
  warn_motion_unchecked: { title: "Motion not checked", detail: "Accepted, but motion could not be checked because the motion sensor is not validated." },
};

/** Reliability faults (FAULT_NAMES). */
export const FAULTS: Record<string, CodeText> = {
  ppg_sensor: { title: "Pulse sensor fault", detail: "The optical sensor stopped responding on the I²C bus.", action: "Restart the wearable. If it repeats, report the device." },
  eda_sensor: { title: "Skin-conductance converter fault", detail: "The ADS1115 EDA converter stopped responding.", action: "Restart the wearable. If it repeats, report the device." },
  ppg_needs_attention: { title: "Pulse sensor needs attention", detail: "Repeated optical read errors; the driver is attempting recovery.", action: "Wait for recovery, then restart the wearable if it does not clear." },
  eda_needs_attention: { title: "EDA converter needs attention", detail: "Repeated EDA read errors; the driver is attempting recovery.", action: "Wait for recovery, then restart the wearable if it does not clear." },
  repeated_reset_latched: { title: "Repeated abnormal resets", detail: "The wearable restarted abnormally several times in a row and latched a fault.", action: "Power the wearable off and on. Report the device if the latch returns." },
  signal_loss: { title: "Prolonged signal loss", detail: "Valid physiological signal has been absent for an extended period.", action: "Check that the wearable is worn correctly." },
  progress_stall: { title: "Processing stalled", detail: "The acquisition pipeline stopped making progress; the watchdog flagged it.", action: "Restart the wearable." },
  power_interlock: { title: "Power interlock active", detail: "Monitoring is limited while USB power is connected or the battery state is unsafe or unknown.", action: "Disconnect USB to resume monitoring." },
  eda_excitation_fault: { title: "EDA excitation fault", detail: "The EDA excitation readback did not match the commanded state.", action: "Restart the wearable. Report the device if it repeats." },
};

/** Alert-manager inhibit reasons (INHIBIT_NAMES). The app can only display these. */
export const INHIBITS: Record<string, CodeText> = {
  no_actuator: { title: "No vibration motor configured", detail: "This build has no actuator output, so the wearable cannot vibrate." },
  diagnostic_build: { title: "Diagnostic firmware", detail: "Vibration alerts are disabled on diagnostic builds." },
  not_ready: { title: "Monitoring not ready", detail: "The wearable is not in the monitoring-ready state." },
  invalid_window: { title: "Latest window not valid", detail: "The most recent window was withheld or not ready." },
  signal_loss: { title: "Signal lost", detail: "Alerts pause while the physiological signal is lost." },
  not_calibrated: { title: "Not calibrated", detail: "Alerts require an accepted calibration." },
  latched_fault: { title: "Latched fault", detail: "Alerts are blocked until the latched fault is cleared on the wearable." },
  no_active_alert: { title: "No model alert", detail: "The model is not currently signalling a pattern." },
  pulse_gap: { title: "Between vibration pulses", detail: "The motor is in the off interval of its pulse pattern." },
  power_interlock: { title: "Power interlock", detail: "Vibration is blocked while USB power is connected or battery state is unsafe." },
};

export const INTERLOCKS: Record<string, CodeText> = {
  not_sensed: { title: "Power not sensed", detail: "This hardware cannot sense USB or battery state." },
  usb_present: { title: "USB connected", detail: "Monitoring and vibration are inhibited while USB power is present." },
  usb_unknown: { title: "USB state unknown", detail: "The USB sense input could not be read reliably." },
  usb_settling: { title: "USB state settling", detail: "USB was just connected or removed; waiting for a stable reading." },
  battery_unknown: { title: "Battery state unknown", detail: "The battery voltage reading is not available." },
  battery_low: { title: "Battery low", detail: "The uncalibrated battery voltage is below the low threshold.", action: "Charge the wearable with the device switched off." },
};

/** Compatibility findings (ble-session-compatibility.md section 4). */
export const FINDINGS: Record<string, CodeText> = {
  pin_profile_provisional: { title: "Wiring not confirmed", detail: "The pin profile is provisional: the perfboard wiring has not been confirmed against the schematic." },
  retired_hardware_profile: { title: "Retired hardware profile", detail: "This device reports the retired provisional Rev C profile, whose EDA values are not interpretable.", action: "Flash firmware 0.6.0 for the P4 perfboard." },
  legacy_hardware_target: { title: "Older hardware target", detail: "The device reports an older hardware line than P4." },
  legacy_protocol_minor: { title: "Older protocol minor version", detail: "The device speaks an older minor version of the BLE protocol; some fields may be absent." },
  newer_minor_version_accepted: { title: "Newer protocol minor version", detail: "The device speaks a newer minor version; unknown fields are ignored." },
  model_identity_mismatch: { title: "Different model on device", detail: "The model digest does not match frozen Model D, so its outputs cannot be interpreted.", action: "Flash the release firmware." },
  build_identity_unknown: { title: "Unofficial build", detail: "The firmware source digest is not a known release build." },
  build_identity_required: { title: "Build identity missing", detail: "The device did not report a firmware build identity." },
  build_flag_mismatch: { title: "Build flags disagree", detail: "The diagnostic flag and the reported build type disagree." },
  missing_mandatory_capability: { title: "Required capability missing", detail: "The device does not declare a capability the gateway requires." },
  capability_not_supported_ignored: { title: "Capability ignored", detail: "The device declares a capability this gateway does not use." },
  gatt_service_missing: { title: "AURALIS service missing", detail: "The device does not expose the AURALIS GATT service." },
  gatt_characteristic_missing: { title: "BLE characteristic missing", detail: "A required GATT characteristic is not present." },
  gatt_property_missing: { title: "BLE characteristic property missing", detail: "A GATT characteristic lacks a required property." },
  gatt_command_channel_unavailable: { title: "Command channel unavailable", detail: "The command characteristic is not available; status queries are limited." },
  diagnostic_build: { title: "Diagnostic firmware", detail: "The wearable runs the diagnostic build: the alert output is held off, and its records are bench data, not monitoring." },
  synthetic_device_data: { title: "Synthetic device data", detail: "The device declares SYNTHETIC test data. It is kept apart from measurements and never shown as one." },
  inconsistent_security_declaration: { title: "Security declaration inconsistent", detail: "The declared BLE security level does not match the observed link.", action: "Remove the pairing in the OS Bluetooth settings and pair again." },
  identity_conflict: { title: "Identity conflict", detail: "This device's identity conflicts with another registered device." },
  invalid_identity_combination: { title: "Invalid identity combination", detail: "The board, hardware revision and pin profile do not form a known combination." },
  device_info_malformed: { title: "Device information malformed", detail: "DEVICE_INFO could not be decoded." },
  device_info_timeout: { title: "Device information not received", detail: "The device did not send DEVICE_INFO in time." },
  message_limits_exceed_gateway: { title: "Message limits too large", detail: "The device's declared message size exceeds what the gateway accepts." },
  boot_id_reuse_detected: { title: "Boot identifier reused", detail: "The device reused a boot identifier; records are kept separate." },
  device_time_regressed: { title: "Device clock went backwards", detail: "The device's uptime counter regressed within one boot." },
};

export const CONNECTION_STATES: Record<ConnectionState, { label: string; detail: string; tone: Tone }> = {
  discovered: { label: "Found", detail: "The wearable is advertising and the gateway has seen it.", tone: "quiet" },
  connecting: { label: "Connecting", detail: "The gateway is opening a BLE link to the wearable.", tone: "quiet" },
  compatibility_checking: { label: "Checking compatibility", detail: "The gateway is checking firmware, protocol and model identity.", tone: "quiet" },
  compatible: { label: "Connected, starting session", detail: "Compatibility passed; waiting for the session to start.", tone: "teal" },
  streaming: { label: "Live", detail: "Records are arriving from the wearable through the gateway.", tone: "teal" },
  incompatible: { label: "Not supported", detail: "This device cannot be used with this gateway. See the findings below.", tone: "red" },
  reconnecting: { label: "Reconnecting", detail: "The BLE link dropped; the gateway is retrying.", tone: "amber" },
  disconnected: { label: "Disconnected", detail: "No BLE link to the wearable.", tone: "quiet" },
  faulted: { label: "Connection problem", detail: "The link was closed after repeated protocol errors.", tone: "red" },
};

export const RELIABILITY_STATES: Record<ReliabilityState, { label: string; detail: string; tone: Tone }> = {
  startup: { label: "Starting up", detail: "Sensors are initialising.", tone: "quiet" },
  calibration_required: { label: "Calibration required", detail: "No accepted calibration is held.", tone: "amber" },
  calibrating: { label: "Calibrating", detail: "Recording the 5-minute resting baseline.", tone: "quiet" },
  calibration_rejected: { label: "Calibration rejected", detail: "The last calibration did not pass its checks.", tone: "amber" },
  warmup: { label: "Warming up", detail: "Filters are settling before calibration or monitoring.", tone: "quiet" },
  monitoring_ready: { label: "Monitoring", detail: "Calibrated and eligible to classify windows.", tone: "teal" },
  degraded_signal: { label: "Signal degraded", detail: "Signal quality is too low for some windows.", tone: "amber" },
  sensor_fault: { label: "Sensor fault", detail: "A sensor reported a fault; recovery is in progress.", tone: "red" },
  recovery: { label: "Recovering", detail: "The device is recovering from a sensor fault.", tone: "amber" },
  latched_fault: { label: "Latched fault", detail: "A persistent fault needs action on the wearable.", tone: "red" },
};

export const GAP_KINDS: Record<string, CodeText> = {
  transport_sequence_gap: { title: "BLE messages missing", detail: "The transport sequence skipped; some messages were not received." },
  device_reported_missed: { title: "Device reported missed records", detail: "The wearable reported records it could not send." },
  inference_sequence_gap: { title: "Windows missing", detail: "Inference window numbers skipped; those windows were not received." },
  event_sequence_gap: { title: "Device events missing", detail: "Some device events were not received." },
  disconnected_interval: { title: "Disconnected", detail: "No link to the wearable. The device does not buffer, so this period cannot be recovered." },
  pre_admission_dropped: { title: "Records dropped before admission", detail: "Records arrived before the session was admitted and were discarded." },
  rejected_records: { title: "Records rejected", detail: "Records failed validation and were not stored." },
};

export const SENSOR_STATUS: Record<string, { label: string; tone: Tone }> = {
  ok: { label: "OK", tone: "teal" },
  fault: { label: "Fault", tone: "red" },
  recovering: { label: "Recovering", tone: "amber" },
  not_present: { label: "Not present", tone: "quiet" },
  needs_attention: { label: "Needs attention", tone: "amber" },
  present_unvalidated: { label: "Present, not validated", tone: "quiet" },
};

export const ERROR_CODES: Record<string, CodeText> = {
  annotation_session_limit_reached: { title: "Note limit reached for this recording", detail: "This recording already has the maximum number of notes the gateway keeps for one session." },
  annotation_storage_limit_reached: { title: "Note storage is full", detail: "The gateway has reached its limit for stored notes. Existing notes are kept." },
  analytics_episode_limit_reached: { title: "Too many episodes to summarise", detail: "This recording has more stress-like pattern episodes than one summary can list. The recording itself is unchanged." },
  request_validation_failed: { title: "Request rejected", detail: "The request did not match the API contract." },
  malformed_request: { title: "Malformed request", detail: "The gateway could not parse the request." },
  untrusted_host: { title: "Untrusted host", detail: "The request came from an origin the gateway does not trust." },
  not_found: { title: "Not found", detail: "The requested resource does not exist." },
  method_not_allowed: { title: "Not allowed", detail: "This operation is not available on this resource." },
  payload_too_large: { title: "Request too large", detail: "Request bodies are limited to 64 KiB." },
  not_ready: { title: "Gateway starting", detail: "The gateway is not ready yet. Try again shortly." },
  internal_error: { title: "Gateway error", detail: "The gateway hit an unexpected error. The correlation ID helps diagnose it." },
  unauthenticated: { title: "Signed out", detail: "Your session has ended. Sign in again to continue." },
  forbidden: { title: "Not permitted", detail: "Your access does not include this operation." },
  unsupported_media_type: { title: "Unsupported format", detail: "The gateway does not accept this content type." },
  rate_limited: { title: "Too many requests", detail: "Wait a moment and try again." },
  conflict: { title: "Conflict", detail: "The resource changed or already exists." },
  precondition_failed: { title: "Changed elsewhere", detail: "These settings were changed elsewhere. Reload them and apply your change again." },
  idempotency_key_reused: { title: "Duplicate request", detail: "This request was already submitted with different content." },
  cursor_invalid: { title: "Sync position invalid", detail: "The sync cursor is not valid. History will be reloaded." },
  cursor_expired: { title: "Sync position expired", detail: "The sync cursor expired. History will be rebuilt from a fresh snapshot." },
  device_not_found: { title: "Device not found", detail: "This device is not registered with the gateway." },
  device_incompatible: { title: "Device not supported", detail: "This device failed the compatibility check." },
  device_revoked: { title: "Device revoked", detail: "This device's registration was revoked; it cannot connect." },
  session_not_found: { title: "Session not found", detail: "This recording session does not exist or was deleted." },
  consent_required: { title: "Consent needed", detail: "This feature needs your consent. You can grant it in Privacy settings." },
  export_not_ready: { title: "Export not ready", detail: "The export is still being prepared." },
  export_expired: { title: "Export expired", detail: "This export link expired. Create a new export." },
  deletion_in_progress: { title: "Deletion in progress", detail: "A deletion request is running. Try again when it finishes." },
  subscription_limit_reached: { title: "Too many live connections", detail: "At most 4 live connections and 8 devices are allowed." },
  service_unavailable: { title: "Gateway unavailable", detail: "The gateway cannot serve requests right now." },
  // Raised by this app, not by the gateway.
  gateway_unreachable: { title: "Gateway unreachable", detail: "Nothing answered at the gateway address. Start the gateway (python -m auralis_backend serve) and keep this page on http://127.0.0.1." },
  not_served: { title: "Not available in this version", detail: "The gateway does not serve this operation yet, so nothing is shown in its place." },
  response_validation_failed: { title: "Unexpected answer from the gateway", detail: "The gateway's answer did not match the contract this app was built for, so none of it is shown." },
  live_read_failed: { title: "Live data could not be read", detail: "Reading the latest window from the gateway failed. The last values are kept with their age." },
  device_required: { title: "No device", detail: "Register a device first." },
};

/** Device capabilities declared in DEVICE_INFO, with what the app does with each. */
export const CAPABILITIES: Record<string, string> = {
  inference: "30 s inference windows from frozen Model D",
  device_status: "Reliability, calibration, sensors and alert-manager status",
  hardware_status: "Board identity, power sensing and EDA front-end status",
  events: "State transitions (alert, reliability, calibration, faults)",
  comm_diag: "BLE link diagnostics",
  cmd_query: "Status query command",
  cmd_recalibrate: "Recalibration command (not offered by this app)",
  cmd_dismiss_alert: "Alert dismissal command (not offered by this app)",
  skin_temperature_uncalibrated: "Skin temperature, uncalibrated, diagnostics only",
  motion_diagnostic: "Motion level, diagnostics only",
  battery_voltage: "Uncalibrated battery voltage",
  event_button: "Wearer event button markers",
  finger_eda: "Finger EDA (not available on P4)",
  raw_ppg_stream: "Raw optical waveform (not available)",
  le_secure_connections: "BLE LE Secure Connections",
  bonding_window: "Bonding window on the device",
  synthetic_source: "Synthetic test source",
};

export type Tone = "teal" | "amber" | "red" | "quiet";
