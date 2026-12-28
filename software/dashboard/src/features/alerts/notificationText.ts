/** App notification codes. Wording rules: model alerts never above "attention", never "stress attack". */
export const NOTIFICATION_TEXT: Record<string, { title: string; detail: string }> = {
  link_lost: { title: "Wearable connection lost", detail: "The gateway is reconnecting. Data from the gap cannot be recovered." },
  link_restored: { title: "Wearable reconnected", detail: "Live data resumed. The missing period is marked as a gap." },
  calibration_accepted: { title: "Calibration accepted", detail: "The wearable can now classify windows." },
  calibration_rejected: { title: "Calibration rejected", detail: "Movement was detected. Sit still and start calibration again on the wearable." },
  signal_degraded: { title: "Signal quality dropped", detail: "Some windows were withheld. Check sensor and electrode contact." },
  battery_low: { title: "Battery low", detail: "The uncalibrated battery reading is below the low threshold. Monitoring is limited." },
  latched_fault: { title: "Wearable needs attention", detail: "A persistent fault was latched. Power the wearable off and on." },
  wearable_signalled_pattern: { title: "The wearable signalled a pattern", detail: "A pattern resembling a laboratory stressor response. This is not a diagnosis." },
  pattern_alert_inhibited: { title: "Pattern signalled, vibration inhibited", detail: "The model signalled a pattern, but the wearable was not permitted to vibrate." },
};
