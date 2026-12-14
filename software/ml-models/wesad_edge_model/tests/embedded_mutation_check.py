"""
Mutation check of the embedded C tests (manual tool, not part of a test tier; ~3 minutes with MSVC).

Each entry below injects one deliberate defect into a COPY of firmware/esp32/auralis_model_d (in the git-ignored
build folder) and recompiles test/pipeline_unit_tests.c (pipeline mutants), test/reliability_tests.c (reliability,
alert-management, progress-watchdog and power-interlock mutants, the "R" list), test/perfboard_tests.c (P4
excitation, conversion, power-safety and board-I/O mutants, the "P" list) or the sketch's actuator glue in
test/actuator_glue_host.cpp under the confirmed P4 motor configuration (PWM backend, the "G" list) or
test/ble_tests.c (BLE framing, reassembly, record null rules, link security, command authorization, queue bounds and
session handling, the "B" list) or test/motion_tests.c (MPU6500 / MPU6050 identity, configuration read-back, fault
detection and bounded recovery, the "MO" list). Every mutant
must make at least one check fail ("KILLED"); a "SURVIVED" mutant means the tests cannot see that defect. A mutant that
does not compile is reported as COMPILE ERROR and counted as surviving (never as a kill).

    python -m tests.embedded_mutation_check [all | pipeline | reliability | perfboard | glue | ble | motion | source]

"source" (also part of "all") runs the S list: in-place mutants of files that only Python-level tests can see,
restored byte-exactly after each run (the bytes read just before the mutation are written back in a finally block and
their SHA-256 is verified), so uncommitted work in those files is preserved, never reset from git.
"""
import hashlib, os, shutil, sys, subprocess
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests import embedded_build as EB
SCR = EB.BUILD / "mutants"
M = [
 ("inference_pipeline.h", "if (isnan(w->hr_mean)) R |= AURALIS_R_HR_MISSING;", "if (0) R |= AURALIS_R_HR_MISSING;", "hr_missing_gate_removed"),
 ("inference_pipeline.h", "int wa = (inf == AURALIS_INFERENCE_VALID) ? auralis_window_alert(xin) : 0;", "int wa = auralis_window_alert(xin);", "alert_on_withheld_window"),
 ("inference_pipeline.h", "if (fe->eda_run < IP_EDA_NEED)", "if (fe->eda_run < FE_N_EDA)", "eda_settle_removed"),
 ("inference_pipeline.h", "if (fe->bvp_run < IP_BVP_NEED)", "if (fe->bvp_run < FE_N_BVP)", "bvp_settle_removed"),
 ("inference_pipeline.h", "t_us - ip->last_bvp_t > IP_STALE_US", "t_us - ip->last_bvp_t > 1000000000LL", "stale_check_removed"),
 ("inference_pipeline.h", "nxt = (prev == AURALIS_ALERT_NONE) ? AURALIS_ALERT_NONE : AURALIS_ALERT_SUSPENDED_SIGNAL_LOSS;", "nxt = prev;", "alert_held_through_loss"),
 ("inference_pipeline.h", "if (fm > AURALIS_CAL_MOTION_MAX_FRAC)", "if (fm > 1e9)", "cal_motion_rule_removed"),
 ("inference_pipeline.h", "if (range < AURALIS_EDA_FLAT_RANGE_US) r |= AURALIS_CAL_EDA_FLAT;", "if (range < -1.0) r |= AURALIS_CAL_EDA_FLAT;", "cal_flat_rule_removed"),
 ("inference_pipeline.h", "if (ip->phase == AURALIS_PHASE_CALIBRATING) {     /* calibration", "if (0) {     /* calibration", "cal_interruption_ignored"),
 ("ppg_frontend.h", "    if (lost > 0) {", "    if (0) {", "overflow_not_discarded"),
 ("ppg_frontend.h", "if (raw < fe->cfg.contact_min_code) {\n        fe->diag.contact_invalid_samples++;", "if (0) {\n        fe->diag.contact_invalid_samples++;", "contact_check_removed"),
 ("ppg_frontend.h", "float v = fe->cfg.invert_polarity ? -(float)raw : (float)raw;", "float v = (float)raw;", "polarity_ignored"),
 ("ppg_frontend.h", "if (r < -tol || r > T + tol) {", "if (r < -tol * 1e9 || r > T + tol * 1e9) {", "timing_fault_not_detected"),
 ("ppg_frontend.h", "fe->t_newest = t_at - 0.5 * T;", "fe->t_newest = t_at - 1.5 * T;", "phase_off_by_one_period"),
 ("ppg_frontend.h", "*period = snt / snn;", "*period = snt / snn * 1.002;", "rate_estimate_biased_0.2pct"),
 ("auralis_features.h", "    fe_eda_reset(s);\n    s->r_lp", "    s->r_lp", "invalid_eda_no_filter_reset"),
 ("eda_frontend.h", "if (f->rail) s.invalid |= EDA_INVALID_ADC_RAIL;", "", "adc_rail_check_removed"),
 ("signal_quality_checks.h", "return (double)c / (double)n > AURALIS_PPG_RAIL_FRAC;", "return (double)c / (double)n >= AURALIS_PPG_RAIL_FRAC;", "g1_boundary_inclusive"),
]
R = [
 ("alert_manager.h", "am->commanded_on = (uint8_t)(am->policy_on && !(inh & AM_I_PERMISSION_MASK));", "am->commanded_on = am->policy_on;", "actuator_ignores_permission"),
 ("alert_manager.h", "#define AM_I_PERMISSION_MASK 0x27Fu", "#define AM_I_PERMISSION_MASK 0x27Bu", "not_ready_does_not_inhibit"),
 ("alert_manager.h", "#define AM_I_PERMISSION_MASK 0x27Fu", "#define AM_I_PERMISSION_MASK 0x07Fu", "interlock_does_not_withdraw_permission"),
 ("alert_manager.h", "    if (c->power_inhibit) inh |= AM_I_POWER_INTERLOCK;", "", "interlock_inhibit_not_reported"),
 ("alert_manager.h", "if (c->signal_loss || c->latched || c->loss_window || c->power_inhibit) return 1;", "if (c->signal_loss || c->latched || c->loss_window) return 1;", "interlock_not_fault_class"),
 ("reliability_manager.h", "    if (rm->power_inhibit) return REL_STARTUP; ", "    if (0) return REL_STARTUP; ", "interlock_does_not_hold_state"),
 ("reliability_manager.h", "if (rm->ppg.fault || rm->eda.fault || rm->excitation_fault) return REL_SENSOR_FAULT;", "if (rm->ppg.fault || rm->eda.fault) return REL_SENSOR_FAULT;", "excitation_fault_not_sensor_fault"),
 ("reliability_manager.h", "    if (rm->power_inhibit) f |= REL_F_POWER_INTERLOCK;", "", "interlock_fault_not_reported"),
 ("alert_manager.h", "if (on_for >= am->cfg.max_continuous_on_ms) {", "if (on_for >= 0xFFFFFFFFu) {", "continuous_on_cap_removed"),
 ("alert_manager.h", "am->fresh_valid >= AM_FRESH_VALID_WINDOWS && !am->rearm_needs_negative", "am->fresh_valid >= 1 && !am->rearm_needs_negative", "fresh_evidence_one_window"),
 ("alert_manager.h", "(uint32_t)(now_ms - am->cooldown_start_ms) >= am->cfg.cooldown_ms) am__set(am, AM_IDLE, now_ms);", "1) am__set(am, AM_IDLE, now_ms);", "cooldown_skipped"),
 ("alert_manager.h", "return n < am->cfg.max_alerts_per_window;", "return 1;", "rate_limit_removed"),
 ("reliability_manager.h", "return rm->window_class == REL_WC_VALID && rel_calibration_valid(ip) &&", "return rm->window_class == REL_WC_VALID &&", "ready_without_calibration"),
 ("reliability_manager.h", "!rm->loss_now && !rm->ppg.fault && !rm->eda.fault && rm->startup_complete && !rm->latched &&", "!rm->ppg.fault && !rm->eda.fault && rm->startup_complete && !rm->latched &&", "ready_during_signal_loss"),
 ("reliability_manager.h", "rm->latched = consecutive_abnormal >= REL_LATCH_ABNORMAL_RESETS;", "rm->latched = 0;", "reset_latch_removed"),
 ("reliability_manager.h", "REL_SENSOR_RETRY_MAX_MS : h->backoff_ms * 2u;", "REL_SENSOR_RETRY_MAX_MS : h->backoff_ms;", "no_exponential_backoff"),
 ("reliability_manager.h", "rm->loss_now = (uint8_t)loss;", "rm->loss_now = 0;", "immediate_loss_detection_removed"),
 ("reliability_manager.h", "if (rm->eda_invalid_run >= REL_CAL_INVALIDATE_EDA_SAMPLES && ip->cal_state == AURALIS_CAL_VALID) {", "if (0) {", "prolonged_eda_loss_keeps_calibration"),
 ("ppg_integrity.h", "return sy * 6.0 * (double)nd > AURALIS_PPG_PULSE_POWER_RATIO_MIN * sd * (double)ny;", "return sy * 6.0 * (double)nd >= AURALIS_PPG_PULSE_POWER_RATIO_MIN * sd * (double)ny;", "integrity_boundary_inclusive"),
 ("ppg_integrity.h", "if (ny == 0 || nd == 0 || !(sd > 0.0) || !(sy > 0.0)) return 0;", "if (ny == 0 || nd == 0) return 0;", "integrity_accepts_noise_free_input"),
 ("ppg_integrity.h", "#define AURALIS_PPG_PULSE_POWER_RATIO_MIN 1.0 ", "#define AURALIS_PPG_PULSE_POWER_RATIO_MIN 0.05 ", "integrity_limit_below_noise_gain"),
 ("ppg_integrity.h", "#define AURALIS_PPG_PULSE_POWER_RATIO_MIN 1.0 ", "#define AURALIS_PPG_PULSE_POWER_RATIO_MIN 20.0 ", "integrity_limit_rejects_valid_pulses"),
 ("ppg_integrity.h", "else { v = PPGI_FAIL; p->blocks_fail++; p->last_fail_us = t_us; }", "else { v = PPGI_FAIL; p->blocks_fail++; p->last_fail_us = p->last_fail_us + 0 * t_us; }", "integrity_failure_not_recorded"),
 ("ppg_integrity.h", "static inline void ppgi_reset_segment(ppg_integrity *p) {\n    p->sy = p->sd = 0.0; p->ny = p->nd = 0; p->nx = 0;", "static inline void ppgi_reset_segment(ppg_integrity *p) {\n    (void)p;", "integrity_block_spans_reset"),
 ("inference_pipeline.h", "if (ip__within(t_us, ip->pi.last_fail_us, IP_PPG_HORIZON_US)) R |= AURALIS_R_PPG_NO_PULSE_EVIDENCE;", "if (0) R |= AURALIS_R_PPG_NO_PULSE_EVIDENCE;", "integrity_does_not_withhold"),
 ("inference_pipeline.h", "if (ip__within(t_us, ip->pi.last_fail_us, IP_PPG_HORIZON_US)) R |= AURALIS_R_PPG_NO_PULSE_EVIDENCE;", "if (ip__within(t_us, ip->pi.last_fail_us, (int64_t)(FE_WIN_S * 1e6))) R |= AURALIS_R_PPG_NO_PULSE_EVIDENCE;", "integrity_horizon_shortened"),
 ("inference_pipeline.h", "    if (fe->n_eda % PPGI_BLOCK_EDA_N == 0) ppgi_close_block(&ip->pi, t_us);", "", "integrity_blocks_never_closed"),
 ("reliability_manager.h", "    if (ip->pi.last_fail_us > e) e = ip->pi.last_fail_us;", "", "integrity_not_an_acquisition_event"),
 ("reliability_manager.h", "int ongoing = rm->eda_invalid_run > 0 || ppgi_failing(&ip->pi);", "int ongoing = rm->eda_invalid_run > 0;", "integrity_loss_not_ongoing"),
 ("progress_watchdog.h", "if (stale || !pw->required) { pw->withheld++; return 0; }", "if (!pw->required) { pw->withheld++; return 0; }", "watchdog_fed_while_stalled"),
 ("progress_watchdog.h", "if ((pw->required & (1u << i)) && !pw_fresh(pw, i, now_ms)) stale |= 1u << i;", "if (i == 0 && (pw->required & 1u) && !pw_fresh(pw, 0, now_ms)) stale |= 1u;", "watchdog_checks_one_checkpoint"),
 ("actuator_output.h", "    if (rc != 0) {                                                       /* not armed", "    if (0) {                                                       /* not armed", "arm_failure_ignored"),
 ("actuator_output.h", "if (create_rc != 0) ao__fault", "if (0) ao__fault", "create_failure_ignored"),
 ("actuator_output.h", "if (ao->fault != AO_FAULT_NONE) return;\n", "", "fault_does_not_latch"),
 ("actuator_output.h", "else if (h->now_us() < ao->deadline_us) ao->stale_callbacks++;", "else if (0) ao->stale_callbacks++;", "stale_callback_accepted"),
 ("actuator_output.h", "if (rc != 0 && !(rc == AO_ERR_NOT_RUNNING && h->now_us() >= deadline)) ao__fault", "if (rc == AO_ERR_NOT_RUNNING && h->now_us() < deadline) ao__fault", "stop_error_ignored"),
 ("actuator_output.h", "rc == AO_ERR_NOT_RUNNING && h->now_us() >= deadline", "rc == AO_ERR_NOT_RUNNING && deadline >= 0", "lost_timer_treated_as_expired"),
 ("actuator_output.h", "if (ao->phase == AO_ARMING && h->now_us() < ao->deadline_us) {", "if (1) {", "high_after_expiry_while_arming"),
 ("actuator_output.h", "ao->tripped = 1; ao->cap_trips++;", "ao->cap_trips++;", "rearm_after_cap_trip"),
 ("actuator_output.h", "if (ao->phase != AO_OFF || ao->tripped) {", "if (ao->tripped) {", "repeated_on_extends_the_cap"),
 ("actuator_output.h", "    h->pin_low(); ao->phase = AO_OFF; ao->tripped = 0;\n", "    ao->phase = AO_OFF; ao->tripped = 0;\n", "off_command_leaves_pin"),
 ("actuator_output.h", "am->hw_actuator = 0; am->commanded_on = 0;", "am->commanded_on = 0;", "fault_keeps_actuator_permission"),
]
P = [
 ("eda_excitation.h", "    edx_idle(e, now_us);                                  /* break: every pin high-impedance first */", "", "no_break_before_make"),
 ("eda_excitation.h", "if ((rc = h->set_latch(p.ret, 0)) || (rc = h->drive(p.ret))) {", "if ((rc = h->set_latch(p.exc, 1)) || (rc = h->drive(p.exc))) {", "exc_driven_before_ret"),
 ("eda_excitation.h", "if (h->read_pad(p.ret) != 0 || h->read_pad(p.exc) != 1) {", "if (0) {", "readback_removed"),
 ("eda_excitation.h", "           t_start_us >= e->settled_at_us;", "           t_start_us + e->settle_us >= e->settled_at_us;", "conversion_accepted_during_settle"),
 ("eda_excitation.h", "c != EDX_IDLE && now_us >= e->settled_at_us;", "c != EDX_IDLE && now_us >= 0;", "node_ready_during_settle"),
 # (the generation bump in edx_idle is defence in depth: idle sets active = IDLE and every reselect bumps the generation
 #  and restarts the settle, so removing it is an equivalent mutant and is not listed)
 ("eda_excitation.h", "    e->active = c; e->generation++; e->selects++;\n    e->settled_at_us = now_us + e->settle_us;", "    e->active = c; e->generation++; e->selects++;", "select_without_settle"),
 ("eda_excitation.h", "if (!e->permitted || e->fault != EDX_FAULT_NONE || !edx_available(e, c)) {", "if (e->fault != EDX_FAULT_NONE || !edx_available(e, c)) {", "excitation_ignores_permission"),
 ("eda_excitation.h", "if (e->fault == EDX_FAULT_NONE) { e->fault = f; e->fault_rc = rc; }", "(void)e; (void)f; (void)rc;", "excitation_fault_not_latched"),
 ("eda_excitation.h", "c != EDX_IDLE && gen == e->generation &&", "c != EDX_IDLE && (gen | 1u) != 0u &&", "stale_generation_conversion_accepted"),
 # P4 series-sense conversion (eda_frontend.h)
 ("eda_frontend.h", "return r_sense_ohm * (v_ref - v_node) / v_node - r_exc_ohm;", "return r_sense_ohm * v_node / (v_ref - v_node) - r_exc_ohm;", "p4_formula_reversed_superseded_ratio"),
 ("eda_frontend.h", "return r_sense_ohm * (v_ref - v_node) / v_node - r_exc_ohm;", "return r_exc_ohm * (v_ref - v_node) / v_node - r_sense_ohm;", "p4_resistor_placement_swapped"),
 ("eda_frontend.h", "return r_sense_ohm * (v_ref - v_node) / v_node - r_exc_ohm;", "return r_sense_ohm * (v_ref - v_node) / v_node;", "p4_r_exc_ignored"),
 ("eda_frontend.h", "    if (!(v > 0.0)) { s.invalid |= EDA_INVALID_NO_CONTACT; return s; }        /* open electrodes */", "    if (!(v > 0.0)) { s.conductance_us = 0.0f; return s; }", "p4_open_reported_as_zero"),
 ("eda_frontend.h", "    if (!(r_skin > 0.0)) { s.invalid |= EDA_INVALID_SHORTED; return s; }      /* short / beyond the short level */", "    if (!(r_skin > 1.0)) r_skin = 1.0;", "p4_short_clamped_not_flagged"),
 ("eda_frontend.h", "    if (!(isfinite(vref) && vref >= (double)c->ref_min_v && vref <= (double)c->ref_max_v)) s.invalid |= EDA_INVALID_NO_SUPPLY;\n", "", "p4_reference_window_removed"),
 ("eda_frontend.h", " * (double)AFE_ADS_LSB_V - (double)c->node_offset_v;", " * (double)AFE_ADS_LSB_V;", "p4_zero_offset_not_subtracted"),
 ("eda_frontend.h", "return isfinite(v_open) && fabs(v_open) <= (double)EDA_P4_ZERO_MAX_V;", "return isfinite(v_open);", "p4_any_zero_offset_accepted"),
 ("eda_frontend.h", "    c->topology = EDA_TOPOLOGY_SERIES_SENSE;\n", "", "p4_config_keeps_fixed_divider"),
 ("eda_frontend.h", "if (f->n_node < c->min_node_conversions || f->n_node <= 0) s.invalid |= EDA_INVALID_FEW_CONVERSIONS;", "if (f->n_node <= 0) s.invalid |= EDA_INVALID_FEW_CONVERSIONS;", "few_conversions_accepted"),
 ("eda_frontend.h", "f->node_sum = 0; f->n_node = 0; f->supply_code = 0; f->have_supply = 0;", "f->node_sum = 0; f->n_node = 0;", "stale_reference_reused_across_frames"),
 ("eda_frontend.h", "        return c->r_exc_ohm == 0.0f && c->node_offset_v == 0.0f;", "        return 1;", "fixed_divider_config_not_validated"),
 ("power_safety.h", "    if (p->permitted && !ok) p->epoch++;", "", "interlock_epoch_not_counted"),
 ("power_safety.h", "else if ((uint32_t)(now_ms - p->batt_above_since_ms) >= p->cfg.batt_release_ms) p->batt_low = 0;", "else p->batt_low = 0;", "battery_release_without_dwell"),
 ("power_safety.h", "if (p->batt_filtered_mv >= p->cfg.batt_release_mv) {", "if (p->batt_filtered_mv >= p->cfg.batt_low_mv) {", "battery_hysteresis_removed"),
 ("power_safety.h", "    else if ((uint32_t)(now_ms - p->usb_absent_since_ms) < p->cfg.usb_absent_ms) r |= PS_R_USB_SETTLING;", "", "usb_removal_not_debounced"),
 ("power_safety.h", "if (level == 0 && host > 0) {", "if (0) {", "usb_host_conflict_ignored"),
 ("power_safety.h", "    if ((uint32_t)(now_ms - p->batt_last_valid_ms) >= p->cfg.batt_stale_ms) { p->batt_have = 0; p->batt_n = 0; p->batt_above = 0; }", "", "stale_battery_trusted"),
 ("power_safety.h", "int ok = p->bench_override ? 1 : r == 0;", "int ok = p->bench_override ? 1 : (r & ~PS_R_BATTERY_LOW) == 0;", "low_battery_permitted"),
 # battery divider not fitted (as-built P4): capability absence must inhibit, refuse readings and be reported as such
 ("power_safety.h", "    if (!p->cfg.battery_fitted) r |= PS_R_BATTERY_NOT_FITTED;", "    if (!p->cfg.battery_fitted) r |= 0u;", "unfitted_battery_permits"),
 ("power_safety.h", "if (!p->cfg.battery_fitted) { p->unfitted_readings++; return; }", "if (!p->cfg.battery_fitted) { p->unfitted_readings++; }", "unfitted_battery_reading_accepted"),
 ("power_safety.h", 'if (!p->cfg.battery_fitted) return "not_fitted";', 'if (!p->cfg.battery_fitted) return "unknown";', "unfitted_battery_reported_as_unknown"),
 ("power_safety.h", "(p->cfg.battery_fitted ? (PS_R_BATTERY_UNKNOWN | PS_R_BATTERY_LOW) : PS_R_BATTERY_NOT_FITTED);", "(PS_R_BATTERY_UNKNOWN | PS_R_BATTERY_LOW);", "unfitted_battery_initial_reason_wrong"),
 ("power_safety.h", "    c->battery_fitted = 1u;", "    c->battery_fitted = 0u;", "fitted_battery_default_lost"),
 ("status_indicator.h", "    if (power_inhibit) return SI_POWER_INHIBIT;", "    (void)power_inhibit;", "led_hides_interlock"),
 ("event_button.h", "if (b->stable_pressed && !b->stuck && (uint32_t)(now_ms - b->pressed_since_ms) >= EB_STUCK_MS) {", "if (0) {", "stuck_button_not_detected"),
]
G = [
 ("auralis_model_d.ino", "  gpio_set_level((gpio_num_t)PIN_ALERT, 0);\n  esp_rom_gpio_connect_out_signal(PIN_ALERT, SIG_GPIO_OUT_IDX, false, false);", "  gpio_set_level((gpio_num_t)PIN_ALERT, 0);", "pwm_off_does_not_reroute"),
 ("auralis_model_d.ino", "c.timer_sel = LEDC_TIMER_0; c.duty = 0; c.hpoint = 0;", "c.timer_sel = LEDC_TIMER_0; c.duty = 1023; c.hpoint = 0;", "pwm_channel_starts_energised"),
 ("auralis_model_d.ino", "  rc = ledc_channel_config(&c);\n  actPinLow();", "  actPinHigh();\n  rc = ledc_channel_config(&c);\n  actPinLow();", "pwm_routed_during_init"),
 ("auralis_model_d.ino", "  if (rc != ESP_OK) return rc;\n  return ledc_update_duty(", "  return ledc_update_duty(", "pwm_duty_error_ignored"),
 ("auralis_model_d.ino", "  int rc = ledc_timer_config(&t);\n  if (rc != ESP_OK) return rc;", "  int rc = ledc_timer_config(&t);", "pwm_timer_error_ignored"),
]
B = [   # BLE protocol / link / records (test/ble_tests.c)
 ("ble_protocol.h", "if ((uint32_t)out->body_len + BLP_MSG_OVERHEAD != len) return BLP_E_LENGTH;", "", "length_validation_removed"),
 ("ble_protocol.h", "if (out->major != BLP_PROTO_MAJOR) return BLP_E_VERSION;", "", "major_version_not_checked"),
 ("ble_protocol.h", "if (blp_crc16(m, (uint32_t)len - 2u) != crc) return BLP_E_CRC;", "(void)crc;", "crc_not_checked"),
 ("ble_protocol.h", "if (cnt == 0 || cnt > BLP_MAX_FRAGMENTS || idx >= cnt) return blp__reasm_fail(r, BLP_E_COUNT_FIELD);", "if (cnt == 0) return blp__reasm_fail(r, BLP_E_COUNT_FIELD);", "fragment_bounds_not_checked"),
 ("ble_protocol.h", "if (total > r->cap) return blp__reasm_fail(r, BLP_E_OVERSIZE);", "", "declared_length_trusted"),
 ("ble_protocol.h", "        return blp__reasm_fail(r, idx != r->next ? BLP_E_ORDER : BLP_E_COUNT_FIELD);", "        (void)0;", "fragment_order_not_checked"),
 ("ble_protocol.h", "        return blp__reasm_fail(r, BLP_E_CONFLICT);", "        return BLP_OK;", "conflicting_duplicate_accepted"),
 ("ble_protocol.h", "if (last != (r->len == r->total)) return blp__reasm_fail(r, BLP_E_LENGTH);", "", "early_end_not_checked"),
 ("ble_protocol.h", "if (r->active && (uint32_t)(now_ms - r->last_ms) >= r->timeout_ms)", "if (r->active && (uint32_t)(now_ms - r->last_ms) >= 0xFFFFFFFFu)", "reassembly_timeout_removed"),
 ("ble_protocol.h", "return (uint16_t)(att_mtu - 3u - BLP_FRAG_HDR);", "return (uint16_t)(att_mtu - 3u);", "fragment_exceeds_att_payload"),
 ("ble_protocol.h", "    if (!isfinite(f)) u = BLP_NAN_BITS; else memcpy(&u, &f, 4);", "    memcpy(&u, &f, 4); if (!isfinite(f)) u = 0;", "missing_value_sent_as_zero"),
 ("ble_records.h", "blp_f32(&w, valid ? st->logit : NAN);", "blp_f32(&w, st->logit);", "score_sent_for_withheld_window"),
 ("ble_records.h", "blp_u8(&w, blr__tri(valid, st->window_alert));", "blp_u8(&w, st->window_alert ? 1u : 0u);", "decision_sent_for_withheld_window"),
 ("ble_records.h", "if (rm->power_inhibit != wt->power) {", "if (0) {", "power_interlock_event_missing"),
 ("ble_link.h", "    if (!l->encrypted) { l->c.unauthorized_requests++; return; }", "", "unencrypted_write_accepted"),
 ("ble_link.h", "int ready = l->connected && blk__link_authorized(l) && l->subscribed;", "int ready = l->connected && l->subscribed;", "transmit_before_encryption"),
 ("ble_link.h", "if (!(e->value & BLK_AUTH_SC)) { l->c.security_failures++; blk__disconnect_now(l); break; }", "", "legacy_pairing_accepted"),
 ("ble_link.h", "if (l->connected && !l->encrypted && (uint32_t)(now_ms - l->connected_ms) >= BLK_SECURE_TIMEOUT_MS) {", "if (0) {", "unencrypted_connection_kept"),
 ("ble_link.h", "    if (blp_cmd_is_prohibited(c->cmd)) r = BLP_RES_PROHIBITED;", "    if (blp_cmd_is_prohibited(c->cmd)) r = l->hal.execute(l->hal.ctx, c->cmd, detail);", "prohibited_command_executed"),
 ("ble_link.h", "if (!l->state_commands_enabled) r = BLP_RES_DISABLED_IN_CONFIGURATION;", "if (0) r = BLP_RES_DISABLED_IN_CONFIGURATION;", "state_command_configuration_ignored"),
 ("ble_link.h", "        else if (!(l->bonded && l->mitm)) r = BLP_RES_REQUIRES_AUTHENTICATED_PAIRING;\n", "", "state_command_without_mitm"),
 ("ble_link.h", "        else if (l->state_cmd_seen && (uint32_t)(now_ms - l->last_state_cmd_ms) < BLK_STATE_CMD_MIN_MS) { l->c.rate_limited++; r = BLP_RES_RATE_LIMITED; }\n", "", "state_command_interval_removed"),
 ("ble_link.h", "if (l->tokens_ms < BLK_RATE_REFILL_MS) { l->c.rate_limited++; return BLP_RES_RATE_LIMITED; }", "", "command_rate_limit_removed"),
 ("ble_link.h", "if (l->dup_req[i] == c->request_id && l->dup_cmd[i] == c->cmd)", "if (0)", "duplicate_request_reexecuted"),
 ("ble_link.h", "if (l->cq_n >= BLK_CMDQ) { blk__respond(l, c.request_id, c.cmd, BLP_RES_BUSY, 0, now_ms); return; }", "if (l->cq_n >= BLK_CMDQ) return;", "busy_not_reported"),
 ("ble_link.h", "for (int i = 0; i < BLK_CMDS_PER_PASS && l->cq_n && l->rs_n < BLK_RSQ; i++) {", "for (int i = 0; i < BLK_CMDS_PER_PASS && l->cq_n; i++) {", "executed_command_response_dropped"),
 ("ble_link.h", "    if (l->ev_n >= BLK_EVQ) { l->c.dropped_queue_full++; return 0; }", "    if (l->ev_n >= BLK_EVQ) { l->ev_n--; }", "event_queue_unbounded_or_uncounted"),
 ("ble_link.h", "if ((uint32_t)(now_ms - s->created_ms) > BLK_INFERENCE_MAX_AGE_MS) { l->c.dropped_stale++; continue; }", "", "stale_inference_sent"),
 ("ble_link.h", "    if (!l->last_inf_len || (uint32_t)(now_ms - l->last_inf_ms) > BLK_INFERENCE_MAX_AGE_MS) return;", "    (void)now_ms; if (!l->last_inf_len) return;", "stale_snapshot_queued_at_session_start"),
 ("ble_link.h", "        if (!l->connected || e->conn != l->conn) break;\n        if (!e->flag)", "        if (!l->connected) break;\n        if (!e->flag)", "auth_outcome_not_bound_to_connection"),
 ("ble_link.h", "    if (l->cur_active && l->cur_next > 0 && (uint32_t)(now_ms - l->cur_last_ms) >= BLK_TX_FRAGMENT_GAP_MS) {", "    if (0) {", "stalled_message_finished_after_client_timeout"),
 ("ble_link.h", "        if (!e->flag) {                                   /* the stack did not send a fragment", "        if (0) {                                   /* the stack did not send a fragment", "failed_completion_ignored"),
 ("ble_link.h", "        if (!l->connected || e->conn != l->conn) break;\n        if (l->credits < BLK_TX_CREDITS) l->credits++;", "        if (l->credits < BLK_TX_CREDITS) l->credits++;", "completion_of_other_connection_applied"),
 ("ble_link.h", "    if (!l->session_active) return;\n    blk__clear_session_data(l);\n", "    if (!l->session_active) return;\n", "session_end_keeps_pending_work"),
 ("ble_link.h", "    l->ev_missed += l->ev_n;\n", "", "undelivered_events_not_reported"),
 ("ble_link.h", "    l->cq_n = 0; l->cq_head = 0; l->dup_n = 0; l->dup_next = 0;", "    l->dup_n = 0; l->dup_next = 0;", "pending_command_survives_disconnect"),
 ("ble_link.h", "            l->c.second_client_rejections++;\n            if (l->hal.disconnect) l->hal.disconnect(l->hal.ctx, e->conn);\n            break;", "            l->c.second_client_rejections++;", "second_client_replaces_first"),
 ("ble_link.h", "        if (l->congested || l->credits == 0) return;", "        if (l->congested) return;", "credit_limit_ignored"),
 ("ble_records.h", "blp_u8(&w, blp_code(BLP_BOARD_NAMES, BLP_BOARD_CODES, d->board));", "blp_u8(&w, blp_code(BLP_BOARD_NAMES, 5, d->board));", "as_built_board_code_dropped_from_device_info"),
 ("ble_protocol.h", '"xiao_esp32c3_p1", "xiao_esp32c3_p4",\n                                                              "xiao_esp32c3_p4_as_built" };', '"xiao_esp32c3_p1", "xiao_esp32c3_p4_as_built",\n                                                              "xiao_esp32c3_p4" };', "as_built_reuses_retired_board_code_4"),
 ("ble_protocol.h", '"perfboard_p4", "perfboard_p4_as_built" };', '"perfboard_p4_as_built", "perfboard_p4" };', "as_built_reuses_retired_revision_code_4"),
 ("ble_protocol.h", "#define BLP_PROTO_MINOR   3", "#define BLP_PROTO_MINOR   2", "protocol_minor_not_bumped_for_code_5"),
]
MO = [  # motion sensor (motion_sensor.h, test/motion_tests.c)
 ("motion_sensor.h", "    if (who == 0x00 || who == 0xFF) return MS_MODEL_NONE;\n    return MS_MODEL_UNSUPPORTED;", "    if (who == 0x00 || who == 0xFF) return MS_MODEL_NONE;\n    return MS_MODEL_MPU6500;", "unsupported_identity_used_as_mpu6500"),
 ("motion_sensor.h", "    if (who == 0x00 || who == 0xFF) return MS_MODEL_NONE;\n", "", "bus_value_0xff_used_as_device"),
 ("motion_sensor.h", "&& (s->model != MS_MODEL_MPU6500 || s->hal.write(s->hal.ctx, MS_REG_ACCEL_CONFIG2, MS_ACCEL2_VALUE) == 1);", "&& s->hal.write(s->hal.ctx, MS_REG_ACCEL_CONFIG2, MS_ACCEL2_VALUE) == 1;", "accel_config2_written_on_mpu6050"),
 ("motion_sensor.h", "    if ((v & MS_ACCEL_MASK) != MS_ACCEL_VALUE) return MS_FAULT_CONFIG;", "    if (0) return MS_FAULT_CONFIG;", "range_not_read_back"),
 ("motion_sensor.h", "    if ((v & MS_PWR_MASK) != MS_PWR_RUN) return MS_FAULT_CONFIG;", "    if (0) return MS_FAULT_CONFIG;", "sleep_not_read_back"),
 ("motion_sensor.h", "        if ((v & MS_ACCEL2_MASK) != MS_ACCEL2_VALUE) return MS_FAULT_CONFIG;", "        if (0) return MS_FAULT_CONFIG;", "accel_filter_not_read_back"),
 ("motion_sensor.h", "    if (ms_classify(v) != s->model) return ms_supported(ms_classify(v)) ? MS_FAULT_MODEL_CHANGED : MS_FAULT_IDENTITY;", "", "identity_not_reverified"),
 ("motion_sensor.h", "    if ((cfg & MS_ACCEL_MASK) != MS_ACCEL_VALUE) { s->rejected_samples++; ms__fault(s, MS_FAULT_CONFIG, now_ms); return 0; }", "", "per_sample_range_check_removed"),
 ("motion_sensor.h", "        if (++s->same_count >= MS_FROZEN_SAMPLES - 1u) {", "        if (0 && ++s->same_count) {", "frozen_output_not_detected"),
 ("motion_sensor.h", "        if ((uint32_t)(now_ms - s->t_mark_ms) < MS_RESET_WAIT_MS) return;", "", "reset_wait_skipped"),
 ("motion_sensor.h", "        if ((uint32_t)(now_ms - s->t_mark_ms) < MS_WAKE_WAIT_MS) return;", "", "wake_wait_skipped"),
 ("motion_sensor.h", "        if ((uint32_t)(now_ms - s->t_mark_ms) < MS_RETRY_MS) return;", "", "recovery_not_rate_limited"),
 ("motion_sensor.h", "        if (s->failed_attempts >= MS_MAX_FAILED_ATTEMPTS) { s->state = MS_ST_LOST; return; }", "", "recovery_unbounded"),
 ("motion_sensor.h", "            if (ms_supported(m)) { s->fault = MS_FAULT_MODEL_CHANGED; s->faults++; s->state = MS_ST_LOST; }\n            return;", "            if (!ms_supported(m)) return;\n            s->model = m;", "replacement_device_accepted"),
 ("motion_sensor.h", "    if (!s->configured_at_boot) s->state = MS_ST_ABSENT;", "    if (0) s->state = MS_ST_ABSENT;", "failed_boot_configuration_retried"),
 ("motion_sensor.h", "    if (s->state != MS_ST_READY) return 0;", "    if (s->state == MS_ST_ABSENT) return 0;", "sample_delivered_while_not_ready"),
 ("motion_sensor.h", "        if (++s->consecutive_read_errors >= MS_MAX_READ_ERRORS) ms__fault(s, MS_FAULT_BUS, now_ms);\n        return 0;\n    }\n    uint8_t cfg", "        ++s->consecutive_read_errors;\n        return 0;\n    }\n    uint8_t cfg", "persistent_read_errors_never_fault"),
 ("motion_sensor.h", "    s->consecutive_read_errors = 0;\n    if ((cfg", "    if ((cfg", "isolated_read_errors_accumulate_to_fault"),
 ("motion_sensor.h", "#define MS_LSB_PER_G           8192.0f", "#define MS_LSB_PER_G           16384.0f", "wrong_accelerometer_scale"),
 ("motion_sensor.h", "#define MS_ACCEL_VALUE         0x08", "#define MS_ACCEL_VALUE         0x00", "configured_at_2g"),
 ("motion_sensor.h", "        if ((uint32_t)(now_ms - s->t_verify_ms) >= MS_VERIFY_MS) {", "        if (0) {", "periodic_verification_removed"),
 ("motion_sensor.h", "        if (s->configured_at_boot) s->recoveries++;\n        s->configured_at_boot = 1;", "        s->configured_at_boot = 1;", "recovery_not_counted"),
]
# Source-level mutants (the "S" list): files outside the C host tests (board_config.h guards, sketch-only ESP-IDF code,
# the build tool, the Python reference client). They are applied IN PLACE, the named Python test modules are run in a
# subprocess, and the original bytes are restored in a finally block and verified by SHA-256 before the next mutant.
S = [
 ("firmware/esp32/auralis_model_d/board_config.h", '#error "AURALIS_HW_REVC / AURALIS_REVC_* belong to the retired provisional profile',
  '#define AURALIS_RETIRED_PROFILE_SEEN 1 // "AURALIS_HW_REVC / AURALIS_REVC_* belong to the retired provisional profile', "retired_profile_accepted",
  ["tests.test_perfboard_hardware.BoardConfigGuards"]),
 ("firmware/esp32/auralis_model_d/board_config.h", '#error "AURALIS_HW_P1 / AURALIS_P1_* belong to the retired perfboard P1 profile',
  '#define AURALIS_RETIRED_P1_SEEN 1 // "AURALIS_HW_P1 / AURALIS_P1_* belong to the retired perfboard P1 profile', "retired_p1_profile_accepted",
  ["tests.test_perfboard_hardware.BoardConfigGuards"]),
 ("firmware/esp32/auralis_model_d/board_config.h", '#error "AURALIS_HW_P4 / AURALIS_P4_* belong to the retired as-designed P4 profile',
  '#define AURALIS_RETIRED_P4_SEEN 1 // "AURALIS_HW_P4 / AURALIS_P4_* belong to the retired as-designed P4 profile', "retired_as_designed_p4_accepted",
  ["tests.test_perfboard_hardware.BoardConfigGuards"]),
 ("firmware/esp32/auralis_model_d/board_config.h", '#error "The as-built perfboard has no battery-voltage divider',
  '#define AURALIS_BATTERY_FLAG_SEEN 1 // "The as-built perfboard has no battery-voltage divider', "battery_sense_flag_accepted",
  ["tests.test_perfboard_hardware.BoardConfigGuards"]),
 ("firmware/esp32/auralis_model_d/board_config.h", '#error "The as-built perfboard has no finger EDA',
  '#define AURALIS_FINGER_FLAG_SEEN 1 // "The as-built perfboard has no finger EDA', "finger_flag_accepted",
  ["tests.test_perfboard_hardware.BoardConfigGuards"]),
 ("firmware/esp32/auralis_model_d/board_config.h", '#define AURALIS_BOARD_ID          "xiao_esp32c3_p4_as_built"', '#define AURALIS_BOARD_ID          "xiao_esp32c3_p4"',
  "as_built_reports_the_retired_p4_identity", ["tests.test_perfboard_hardware.P4ProfileIdentity"]),
 ("firmware/esp32/auralis_model_d/board_config.h", "#if AURALIS_MOTOR_CONFIRMED\n#define AURALIS_PIN_ALERT      AURALIS_P4_AS_BUILT_PIN_MOTOR",
  "#if 1\n#define AURALIS_PIN_ALERT      AURALIS_P4_AS_BUILT_PIN_MOTOR", "motor_pin_without_confirmation",
  ["tests.test_perfboard_hardware.HardwareProbe"]),
 ("firmware/esp32/auralis_model_d/board_config.h", "#define AURALIS_ACTUATOR_ENABLED  ((AURALIS_PIN_ALERT >= 0) && AURALIS_MOTOR_CONFIRMED)",
  "#define AURALIS_ACTUATOR_ENABLED  (AURALIS_P4_AS_BUILT_WIRING_CONFIRMED)", "actuator_enabled_without_motor_confirmation",
  ["tests.test_perfboard_hardware.P4ProfileIdentity"]),
 # compile-time (static_assert) kills: the as-built pin map must not use damaged pads or make GPIO2 a battery input
 ("firmware/esp32/auralis_model_d/board_config.h", "#define AURALIS_P4_AS_BUILT_PIN_SDA       5 ", "#define AURALIS_P4_AS_BUILT_PIN_SDA       6 ",
  "sda_on_damaged_pad", ["tests.test_perfboard_hardware.BoardConfigGuards"]),
 ("firmware/esp32/auralis_model_d/board_config.h", "#define AURALIS_P4_AS_BUILT_PIN_LED       2 ", "#define AURALIS_P4_AS_BUILT_PIN_LED       21",
  "led_on_damaged_boot_log_pad", ["tests.test_perfboard_hardware.BoardConfigGuards"]),
 ("firmware/esp32/auralis_model_d/board_config.h", "#define AURALIS_PIN_VBAT       (-1)                 // not fitted",
  "#define AURALIS_PIN_VBAT       2                    // not fitted", "gpio2_used_as_battery_input",
  ["tests.test_perfboard_hardware.BoardConfigGuards"]),
 ("firmware/esp32/auralis_model_d/board_config.h", "#define AURALIS_BATTERY_SENSE_NOT_FITTED 1 ",
  "#define AURALIS_BATTERY_SENSE_NOT_FITTED 0 ", "as_built_claims_a_battery_divider",
  ["tests.test_perfboard_hardware.BoardConfigGuards"]),
 ("firmware/esp32/auralis_model_d/board_config.h", "#define AURALIS_P4_AS_BUILT_PIN_EXC_W     3 ", "#define AURALIS_P4_AS_BUILT_PIN_EXC_W     9 ",
  "excitation_on_strapping_pin", ["tests.test_perfboard_hardware.BoardConfigGuards"]),
 ("firmware/esp32/auralis_model_d/board_config.h", "#define AURALIS_PIN_EDA_EXC_F  (-1) ", "#define AURALIS_PIN_EDA_EXC_F  AURALIS_P4_AS_BUILT_PIN_SDA ",
  "finger_excitation_on_i2c_pin", ["tests.test_perfboard_hardware.BoardConfigGuards"]),
 ("firmware/esp32/auralis_model_d/auralis_model_d.ino", "  edx_pins f = { -1, -1 };",
  "  edx_pins f = { AURALIS_PIN_EDA_EXC_F, AURALIS_PIN_EDA_RET_F };", "finger_channel_excitable",
  ["tests.test_perfboard_hardware.P4StaticSafety"]),
 ("firmware/esp32/auralis_model_d/auralis_model_d.ino", "m.pull_up_en = GPIO_PULLUP_DISABLE; m.pull_down_en = GPIO_PULLDOWN_ENABLE;",
  "m.pull_up_en = GPIO_PULLUP_ENABLE; m.pull_down_en = GPIO_PULLDOWN_DISABLE;", "motor_gate_left_pulled_up",
  ["tests.test_perfboard_hardware.P4StaticSafety"]),
 ("firmware/esp32/auralis_model_d/auralis_model_d.ino", "#if AURALIS_EDA_SWITCHED\n  eda_fe_p4_config(&edaCfg);",
  "#if 0\n  eda_fe_p4_config(&edaCfg);", "p4_sketch_uses_fixed_divider_conversion",
  ["tests.test_perfboard_hardware.P4StaticSafety"]),
 ("firmware/esp32/auralis_model_d/auralis_model_d.ino", "!REL.eda.fault && !zeroHeld);", "!REL.eda.fault);",
  "zero_hold_keeps_excitation_on", ["tests.test_perfboard_hardware.P4StaticSafety"]),
 ("firmware/esp32/auralis_model_d/auralis_model_d.ino", "if (++zeroRejects >= ZERO_MAX_REJECTS) {", "if (0 && ++zeroRejects >= ZERO_MAX_REJECTS) {",
  "zero_retries_unbounded", ["tests.test_perfboard_hardware.P4StaticSafety"]),
 ("firmware/esp32/auralis_model_d/auralis_model_d.ino", "u.pull_up_en = GPIO_PULLUP_DISABLE; u.pull_down_en = GPIO_PULLDOWN_DISABLE;",
  "u.pull_up_en = GPIO_PULLUP_ENABLE; u.pull_down_en = GPIO_PULLDOWN_DISABLE;", "gpio21_released_with_pull_up",
  ["tests.test_perfboard_hardware.P4StaticSafety"]),
 ("firmware/esp32/auralis_model_d/auralis_model_d.ino", "(lvl != 0) == (AURALIS_STATUS_LED_ACTIVE_HIGH != 0) ? HIGH : LOW",
  "(lvl != 0) ? LOW : HIGH", "status_led_polarity_inverted", ["tests.test_perfboard_hardware.P4StaticSafety"]),
 ("firmware/esp32/auralis_model_d/auralis_model_d.ino", "(AURALIS_P4_POWER_SENSE && !AURALIS_BATTERY_SENSE_NOT_FITTED) ? (uint32_t)BLP_CAP_BATTERY_VOLTAGE",
  "AURALIS_P4_POWER_SENSE ? (uint32_t)BLP_CAP_BATTERY_VOLTAGE", "battery_capability_advertised_without_divider",
  ["tests.test_perfboard_hardware.P4StaticSafety"]),
 ("firmware/esp32/auralis_model_d/auralis_model_d.ino", "pc.battery_fitted = AURALIS_BATTERY_SENSE_NOT_FITTED ? 0u : 1u;",
  "pc.battery_fitted = 1u;", "interlock_configured_with_a_battery_divider", ["tests.test_perfboard_hardware.P4StaticSafety"]),
 ("firmware/esp32/auralis_model_d/auralis_model_d.ino", "  Wire.begin(PIN_SDA, PIN_SCL);",
  "  Wire.begin(PIN_SDA, PIN_SCL); pinMode(PIN_SDA, INPUT_PULLUP);", "i2c_pin_reconfigured_after_wire_begin",
  ["tests.test_perfboard_hardware.P4StaticSafety"]),
 ("firmware/esp32/auralis_model_d/auralis_model_d.ino", "(!AURALIS_BATTERY_SENSE_NOT_FITTED && AURALIS_P4_POWER_SENSE && PWR.batt_have) ? (long)PWR.batt_filtered_mv : -1;",
  "(AURALIS_P4_POWER_SENSE) ? (long)PWR.batt_filtered_mv : -1;", "battery_voltage_reported_without_divider",
  ["tests.test_perfboard_hardware.P4StaticSafety"]),
 ("firmware/esp32/tools/telemetry_contract.py", '    if state == "not_fitted" and not perm["bench_only"] and not pw["interlock_active"]:',
  '    if False:', "validator_accepts_interlock_release_without_battery_measurement",
  ["tests.test_perfboard_hardware.AsBuiltDeviceStatus"]),
 ("firmware/esp32/tools/telemetry_contract.py", '    if (state == "not_fitted") != (board in BOARDS_WITHOUT_BATTERY_SENSE):',
  '    if False:', "validator_accepts_not_fitted_on_any_board", ["tests.test_perfboard_hardware.AsBuiltDeviceStatus"]),
 ("firmware/esp32/tools/telemetry_contract.py", '    if ("battery_not_fitted" in reasons) != (state == "not_fitted"):',
  '    if False:', "validator_accepts_missing_not_fitted_reason", ["tests.test_perfboard_hardware.AsBuiltDeviceStatus"]),
 ("firmware/esp32/tools/telemetry_contract.py", '    if state == "not_fitted" and reasons & {"battery_unknown", "battery_low"}:',
  '    if False:', "validator_accepts_battery_readings_without_divider", ["tests.test_perfboard_hardware.AsBuiltDeviceStatus"]),
 ("firmware/esp32/tools/firmware_build.py", '    "xiao_esp32c3_p4": ("the as-designed P4 profile is retired',
  '    "xiao_esp32c3_p4_unused": ("the as-designed P4 profile is retired', "as_designed_p4_board_id_without_migration_message",
  ["tests.test_perfboard_hardware.HardwareProbe"]),
 ("firmware/esp32/tools/firmware_build.py", "    if a.board in RETIRED_BOARDS:\n", "    if False:\n", "retired_board_id_built",
  ["tests.test_perfboard_hardware.HardwareProbe"]),
 ("firmware/esp32/tools/firmware_build.py", '    "xiao_esp32c3_p1": ("the perfboard P1 profile is retired',
  '    "xiao_esp32c3_p1_unused": ("the perfboard P1 profile is retired', "p1_board_id_without_migration_message",
  ["tests.test_perfboard_hardware.HardwareProbe"]),
 ("firmware/esp32/tools/firmware_build.py", '                       "source": "compile_only_override" if overrides else "board_config.h",\n',
  '                       "source": "board_config.h",\n                       "status_override": "approved values entered in board_config.h (not measured)",\n',
  "override_motor_values_reported_as_entered",
  ["tests.test_perfboard_hardware.HardwareProbe"]),
 ("firmware/esp32/tools/firmware_build.py", '        return ("compile-only override values (--define): NOT approved, not measured, NOT authorised for motor "\n',
  '        return ("approved values entered in board_config.h (--define): not measured, for motor "\n',
  "override_motor_values_called_approved",
  ["tests.test_perfboard_hardware.HardwareProbe"]),
 ("software/ble-reference-client/auralis_ble/protocol.py", 'HW_REVISION = ["breadboard_v0.3", "generic", "rev_c", "perfboard_p1", "perfboard_p4", "perfboard_p4_as_built"]',
  'HW_REVISION = ["breadboard_v0.3", "generic", "rev_c", "perfboard_p1", "perfboard_p4_as_built"]', "client_p4_revision_code_reused_for_as_built",
  ["tests.test_ble_communication.BleNameTables", "tests.test_ble_communication.BleGoldenVectors"]),
 ("software/ble-reference-client/auralis_ble/protocol.py", '"xiao_esp32c3_p1", "xiao_esp32c3_p4",\n         "xiao_esp32c3_p4_as_built"]',
  '"xiao_esp32c3_p1", "xiao_esp32c3_p4"]', "client_cannot_decode_as_built_board",
  ["tests.test_ble_communication.BleNameTables", "tests.test_ble_communication.BleGoldenVectors"]),
 ("software/ble-reference-client/auralis_ble/protocol.py", '"xiao_esp32c3_p1", "xiao_esp32c3_p4",\n         "xiao_esp32c3_p4_as_built"]',
  '"xiao_esp32c3_p1", "xiao_esp32c3_p4_as_built"]', "client_board_codes_renumbered",
  ["tests.test_ble_communication.BleNameTables", "tests.test_ble_communication.BleGoldenVectors"]),
 ("software/ble-reference-client/auralis_ble/protocol.py", 'BATTERY = ["not_sensed", "unknown", "ok", "low", "recovering", "not_fitted"]',
  'BATTERY = ["not_sensed", "unknown", "ok", "low", "recovering"]', "client_cannot_decode_battery_not_fitted",
  ["tests.test_ble_communication.BleNameTables", "tests.test_ble_communication.BleGoldenVectors"]),
 ("firmware/esp32/auralis_model_d/auralis_model_d.ino", "  pinMode(AURALIS_PIN_USB_DET, INPUT);",
  "  pinMode(AURALIS_PIN_USB_DET, INPUT_PULLDOWN);", "usb_det_internal_pulldown",
  ["tests.test_perfboard_hardware.P4UsbDetectDivider"]),
 ("firmware/esp32/auralis_model_d/auralis_model_d.ino", "    if (ms_sample(&MOT, nowMs, &g)) ip_push_motion(&IP, g);",
  "    (void)ms_sample(&MOT, nowMs, &g); ip_push_motion(&IP, g);", "unvalidated_motion_reaches_pipeline",
  ["tests.test_perfboard_hardware.MotionStaticSafety"]),
 ("firmware/esp32/auralis_model_d/auralis_model_d.ino", "  if (!ms_ready(&MOT)) {",
  "  if (0) {", "unverified_motion_sensor_used",
  ["tests.test_perfboard_hardware.MotionStaticSafety"]),
 ("documentation/system-architecture/telemetry/device-status-v1.schema.json", '"xiao_esp32c3_p1", "xiao_esp32c3_p4",',
  '"xiao_esp32c3_p1",', "status_schema_without_retired_p4_board", ["tests.test_perfboard_hardware.P4DeviceStatus"]),
 ("documentation/system-architecture/telemetry/device-status-v1.schema.json", '"low", "recovering", "not_fitted"],',
  '"low", "recovering"],', "status_schema_without_battery_not_fitted", ["tests.test_perfboard_hardware.AsBuiltDeviceStatus"]),
]
GLUE_DEFINES = ("ARDUINO_XIAO_ESP32C3", "AURALIS_HW_P4_AS_BUILT=1", "AURALIS_DIAGNOSTIC_BUILD=0",
                "AURALIS_P4_AS_BUILT_WIRING_CONFIRMED=1", "AURALIS_P4_AS_BUILT_USB_DETECT_CONFIRMED=1",
                "AURALIS_P4_AS_BUILT_MOTOR_CONFIRMED=1", "AURALIS_P4_AS_BUILT_MOTOR_PWM_HZ=1000",
                "AURALIS_P4_AS_BUILT_MOTOR_DUTY_PERMILLE=650")    # compile-only values, not approved
GLUE_SCENARIOS = ("normal", "create_fail", "start_fail", "stop_fail", "stop_not_running_early", "stop_after_expiry",
                  "stale_callback", "cap_trip", "expiry_while_arming", "reboot_recovery", "pwm_init",
                  "pwm_timer_config_fail", "pwm_channel_config_fail", "pwm_duty_fail")
FW = EB.FIRMWARE
survived = []
only = sys.argv[1] if len(sys.argv) > 1 else "all"           # all | pipeline | reliability | perfboard | glue | ble | motion
jobs = ([(e, "pipeline_unit_tests.c") for e in M] if only in ("all", "pipeline") else []) + \
       ([(e, "reliability_tests.c") for e in R] if only in ("all", "reliability") else []) + \
       ([(e, "perfboard_tests.c") for e in P] if only in ("all", "perfboard") else []) + \
       ([(e, "glue") for e in G] if only in ("all", "glue") else []) + \
       ([(e, "ble_tests.c") for e in B] if only in ("all", "ble") else []) + \
       ([(e, "motion_tests.c") for e in MO] if only in ("all", "motion") else [])
for i, ((f, old, new, name), test) in enumerate(jobs):
    d = SCR / f"m{i}"
    if d.exists(): shutil.rmtree(d)
    shutil.copytree(FW, d, ignore=None if test == "glue" else shutil.ignore_patterns("*.ino"))
    p = d / f; s = p.read_text(encoding="utf-8")
    assert s.count(old) == 1, (name, s.count(old))
    p.write_text(s.replace(old, new), encoding="utf-8", newline="\n")
    try:
        if test == "glue":
            region = p.read_text(encoding="utf-8").split("// >>> actuator glue", 1)[1].split("// <<< actuator glue", 1)[0]
            inc = d / "glue_inc"; inc.mkdir()
            (inc / "actuator_glue_extract.inc").write_text("// extracted (mutant)" + region, encoding="utf-8")
            exe = EB.compile_c(d / "test" / "actuator_glue_host.cpp", f"mut{i}", GLUE_DEFINES, cxx=True, includes=[inc])
        else:
            exe = EB.compile_c(d / "test" / test, f"mut{i}")
    except RuntimeError as e:
        print(f"{name}: COMPILE ERROR"); survived.append(name); continue
    fails = []
    for scenario in (GLUE_SCENARIOS if test == "glue" else ("all",)):
        r = subprocess.run([str(exe), scenario], capture_output=True, text=True, timeout=1800)
        fails += [l[5:].split(":")[0] for l in r.stdout.splitlines() if l.startswith("FAIL ")]
        if r.returncode != 0 and not fails:
            fails.append(f"{scenario}: exit {r.returncode}")
    print(f"{name}: {'KILLED' if fails else 'SURVIVED'} {fails[:4]}")
    if not fails: survived.append(name)
REPO = Path(__file__).resolve().parents[4]
if only in ("all", "source"):
    for f, old, new, name, tests in S:
        path = REPO / f
        orig = path.read_bytes()
        digest = hashlib.sha256(orig).hexdigest()
        text = orig.decode("utf-8")
        if "\r\n" in text:                            # CRLF working copy: the mutant strings are written with \n
            old, new = old.replace("\n", "\r\n"), new.replace("\n", "\r\n")
        assert text.count(old) == 1, (name, text.count(old))
        try:
            path.write_bytes(text.replace(old, new).encode("utf-8"))
            env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
            r = subprocess.run([sys.executable, "-m", "unittest", *tests], cwd=Path(__file__).resolve().parents[1],
                               capture_output=True, text=True, timeout=1800, env=env)
        finally:
            path.write_bytes(orig)
            assert hashlib.sha256(path.read_bytes()).hexdigest() == digest, f"{f} NOT RESTORED"
        killed = r.returncode != 0
        tail = [l for l in (r.stdout + r.stderr).splitlines() if l.startswith(("FAIL:", "ERROR:"))][:3]
        print(f"{name}: {'KILLED' if killed else 'SURVIVED'} {tail}")
        if not killed: survived.append(name)
print("SURVIVED:", survived)
sys.exit(1 if survived else 0)
