/*
 * diagnostic_firmware.h - the DIAGNOSTIC build of auralis_model_d.ino (compiled only with AURALIS_DIAGNOSTIC_BUILD=1;
 * included at the end of the sketch, so it sees the sketch's sensor glue and pipeline step).
 *
 * The alert actuator is disabled at compile time in this build (setAlertOutput() always writes LOW, or nothing when
 * board_config.h configures no alert pin). The pipeline still computes its alert decision; diagnostics record that
 * decision as "actuator_requested" but no pin switches.
 * Boards: XIAO ESP32-C3 (primary; single RISC-V core, native USB CDC serial, no FPU) and the legacy ESP32 DevKit.
 *
 * Serial menu (115200 baud, one command per line). Every result is an "AUR1 <json> *<crc32>" evidence record
 * (device_verification.h, schema auralis.device-evidence v1) for firmware/esp32/tools/device_evidence.py.
 * Human-readable lines (without the AUR1 prefix) are ignored by the parser.
 *   h            help                         i   identity (hello record again) and memory
 *   a            tests 1-4 below in order (no sensors needed)
 *   m            1 model-level parity          g   2 gate, alert and calibration rule checks
 *   e            3 end-to-end synthetic scenarios (simulated sensors)
 *   b            4 latency benchmarks (CPU cycle counter, synthetic workload)
 *   z            EDA zero step (electrode terminals OPEN, 3.5 s)
 *   p            MAX30100 diagnostics (60 s)   o <label>   PPG polarity bench step (10 s, reflective target)
 *   d            ADS1115 / EDA diagnostics (30 s, fixed bench resistor on the electrode terminals)
 *   r <ohms>     EDA resistor bench step (20 s) with the stated nominal resistor on the electrode terminals
 *   t            temperature (NTC) and motion (MPU6500) interface readings
 *   f <fault>    guided PHYSICAL fault step: ppg_unplug, ppg_contact, eda_open, eda_short, ads_unplug
 *   s [minutes]  continuous-operation soak (default 120 min), x stops it
 *   (USB bench link builds, AURALIS_SERIAL_LINK=1: lines starting "AURL" belong to the link, serial_link_codec.h;
 *    a gateway subscription starts the same live run as 's' and its end stops it)
 *   w            watchdog and reset-reason report (task watchdog configuration, progress watchdog, reset history)
 *   W            watchdog stall bench test: 10 s live, then acquisition stops while the loop keeps running; the
 *                progress watchdog withholds its feed and the task watchdog must reset the device (~5-7.5 s)
 *   u            device-status record (contract auralis.device_status v1, with the optional hardware object)
 *   P            power and board-IO monitor (30 s): USB_DET, USB host detection, battery ADC, interlock reasons,
 *                status LED pattern and event-button events, one power_monitor record per second. It never starts a
 *                conversion, so it never excites an electrode (P4; other boards report not_sensed)
 * The progress watchdog (task-watchdog user "auralis_progress") is subscribed only during live runs (liveReset()
 * until the end of the command); the verification and benchmark runs keep the pre-existing watchdog behaviour.
 * Bench use only: no worn or participant testing, no stress induction (see the hardware validation guide).
 */
#ifndef AURALIS_DIAGNOSTIC_FIRMWARE_H
#define AURALIS_DIAGNOSTIC_FIRMWARE_H

#include "esp_cpu.h"
#include "esp_random.h"
#include "sdkconfig.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

// CPU cycle counter through the ESP-IDF HAL: ESP32-C3 (RISC-V) machine performance counter CSR 0x7E2, ESP32
// (Xtensa) CCOUNT. Both are 32-bit and wrap (C3 at 160 MHz: every 26.8 s); every timed region is far shorter and is
// computed as an unsigned difference, which is exact across one wrap. The counter is checked against esp_timer at
// run time (timer_check record) before any benchmark: a counter that is stopped or runs at the wrong rate makes the
// latency results INCOMPLETE in the host parser.
#define DV_CYCLES() ((uint32_t)esp_cpu_get_cycle_count())
#if CONFIG_IDF_TARGET_ARCH_RISCV
#define DV_TIMER_NAME "riscv_pccr"
#else
#define DV_TIMER_NAME "xtensa_ccount"
#endif
#define DV_YIELD() vTaskDelay(1)
#define DV_BENCH_ALLOC(n) malloc(n)        // benchmark sample buffers: heap, for the benchmark run only
#define DV_BENCH_FREE(p) free(p)
#include "device_verification.h"

// The verification harness and the live pipeline share the loop task: give it room and measure what is used.
SET_LOOP_TASK_STACK_SIZE(16 * 1024);

static dv_out dvo;
static bool sensorsOk = false;
static uint32_t bootId = 0;
static bool liveActive = false;                 // a live run owns the progress watchdog until the command ends
static uint32_t statusSeq = 0, statusSig = 0xFFFFFFFFu;

static void diagSink(const char *line, void *ctx) {
  (void)ctx;
  Serial.println(line);
  if (strstr(line, "\"type\":\"test_begin\"")) Serial.flush();   // UART idle before any timed region starts
}

// ------------------------------------------------------------------ live accumulators (reset per live test)
struct DiagAcc {
  // PPG
  unsigned long polls, samples, saturated, belowContact; int fifoMax; uint32_t pollMaxUs;
  uint32_t rawMin, rawMax; double rawSum, rawSq;
  // EDA frames
  unsigned long frames, integrityInvalid, noContact, shorted, convErrors, validG; uint32_t invalidBits;
  double nodeCodeSum; unsigned long nodeFrames; double gSum, rawGSum, rawGSq; unsigned long rawGN;
  int64_t lastTick; int64_t periodMaxUs, periodMinUs;
  // windows and loop
  unsigned long windows, windowsValid, actuatorOnInvalid, actuatorRequested; uint32_t reasonsSeen;
  uint32_t pushMaxUs, loopMaxUs; unsigned long loopOver20ms;
};
static DiagAcc acc;
static bool soakActive = false;
static uint32_t telemetrySeq = 0;
static int64_t liveStartUs = 0;

static const uint32_t EDA_INTEGRITY_BITS = EDA_INVALID_NO_SUPPLY | EDA_INVALID_FEW_CONVERSIONS | EDA_INVALID_ADC_RAIL |
                                           EDA_INVALID_OUT_OF_RANGE;

static void accReset() {
  memset(&acc, 0, sizeof acc);
  acc.rawMin = 0xFFFFFFFFu; acc.periodMinUs = INT64_MAX; acc.lastTick = -1;
}

// ------------------------------------------------------------------ hooks called by the sketch (DIAG(...))
void diagOnPpgPoll(int64_t now, int available, const uint32_t *raw, int n, uint32_t durUs) {
  (void)now;
  acc.polls++;
  if (available > acc.fifoMax) acc.fifoMax = available;
  if (durUs > acc.pollMaxUs) acc.pollMaxUs = durUs;
  for (int i = 0; i < n; i++) {
    uint32_t v = raw[i];
    acc.samples++;
    if (v < acc.rawMin) acc.rawMin = v;
    if (v > acc.rawMax) acc.rawMax = v;
    acc.rawSum += v; acc.rawSq += (double)v * v;
    if (v >= ppgCfg.full_scale_code) acc.saturated++;
    if (v < ppgCfg.contact_min_code) acc.belowContact++;
  }
}

void diagOnEdaFrame(const eda_frame &f, const eda_sample &s, int64_t tick) {
  acc.frames++;
  acc.invalidBits |= s.invalid;
  acc.convErrors += (unsigned long)f.errors;
  if (s.invalid & EDA_INTEGRITY_BITS) acc.integrityInvalid++;
  if (s.invalid & EDA_INVALID_NO_CONTACT) acc.noContact++;
  if (s.invalid & EDA_INVALID_SHORTED) acc.shorted++;
  if (f.n_node > 0) { acc.nodeCodeSum += (double)f.node_sum / f.n_node; acc.nodeFrames++; }
  if (!s.invalid) { acc.gSum += s.conductance_us; acc.validG++; }
  if (!(s.invalid & EDA_INTEGRITY_BITS) && isfinite(s.raw_us)) {
    acc.rawGSum += s.raw_us; acc.rawGSq += (double)s.raw_us * s.raw_us; acc.rawGN++;
  }
  if (acc.lastTick >= 0) {
    int64_t d = tick - acc.lastTick;
    if (d > acc.periodMaxUs) acc.periodMaxUs = d;
    if (d < acc.periodMinUs) acc.periodMinUs = d;
  }
  acc.lastTick = tick;
}

void diagOnWindow(const auralis_inference_status &s, uint32_t pushUs) {
  acc.windows++;
  if (s.inference == AURALIS_INFERENCE_VALID) acc.windowsValid++;
  else if (s.actuator_on) acc.actuatorOnInvalid++;
  if (s.actuator_on) acc.actuatorRequested++;
  acc.reasonsSeen |= s.reasons;
  if (pushUs > acc.pushMaxUs) acc.pushMaxUs = pushUs;
  if (soakActive) dv_emit_telemetry(&dvo, &s, "live", (uint32_t)((esp_timer_get_time() - liveStartUs) / 1000), telemetrySeq++);
}

void diagOnLoop(uint32_t loopUs, int ticks, int64_t skipped) {
  (void)ticks; (void)skipped;
  if (loopUs > acc.loopMaxUs) acc.loopMaxUs = loopUs;
  if (loopUs > PPG_POLL_US) acc.loopOver20ms++;
}

// ------------------------------------------------------------------ helpers
static char lineBuf[64]; static int lineLen = 0;

// Non-blocking line reader: returns true when a complete line is in lineBuf.
static bool readLine() {
  while (Serial.available()) {
    char c = (char)Serial.read();
    if (c == '\r' || c == '\n') {
      if (lineLen == 0) continue;
      lineBuf[lineLen] = 0; lineLen = 0;
      SER_ONLY(if (serLine(lineBuf)) continue;)        // USB bench link line: handled there, never a menu command
      return true;
    }
    if (lineLen < (int)sizeof lineBuf - 1) lineBuf[lineLen++] = c;
  }
  return false;
}

static bool stopRequested() {
  if (readLine() && (lineBuf[0] == 'x' || lineBuf[0] == 'X')) return true;
  SER_ONLY(if (serLiveShouldStop()) return true;)      // the bench link's host unsubscribed, closed or went away
  return false;
}

static void emitMemory(const char *when) {
  dv_begin(&dvo, "memory");
  dv_s(&dvo, "when", when);
  dv_u(&dvo, "free_heap", ESP.getFreeHeap()); dv_u(&dvo, "min_free_heap", ESP.getMinFreeHeap());
  dv_u(&dvo, "largest_free_block", ESP.getMaxAllocHeap());
  dv_u(&dvo, "loop_stack_bytes", getArduinoLoopTaskStackSize());
  dv_u(&dvo, "stack_hwm_bytes", uxTaskGetStackHighWaterMark(NULL));   // ESP-IDF: StackType_t is a byte
  dv_end(&dvo);
}

static void emitIdentity() {
  dv_begin(&dvo, "identity");
  dv_s(&dvo, "chip", ESP.getChipModel()); dv_i(&dvo, "chip_revision", ESP.getChipRevision());
  dv_i(&dvo, "cores", ESP.getChipCores());
  dv_i(&dvo, "cpu_mhz", getCpuFrequencyMhz()); dv_s(&dvo, "idf", ESP.getSdkVersion());
  dv_s(&dvo, "arduino_core", ESP_ARDUINO_VERSION_STR);
  dv_u(&dvo, "flash_bytes", ESP.getFlashChipSize()); dv_u(&dvo, "app_bytes", ESP.getSketchSize());
  dv_s(&dvo, "app_md5", ESP.getSketchMD5().c_str());
  dv_s(&dvo, "board", AURALIS_BOARD_ID); dv_s(&dvo, "pin_profile", AURALIS_PIN_PROFILE);
  dv_b(&dvo, "pins_confirmed", AURALIS_PINS_CONFIRMED);
  dv_i(&dvo, "pin_sda", PIN_SDA); dv_i(&dvo, "pin_scl", PIN_SCL);
  if (PIN_ALERT >= 0) dv_i(&dvo, "pin_alert", PIN_ALERT); else dv_null(&dvo, "pin_alert");
  dv_b(&dvo, "usb_cdc_serial", ARDUINO_USB_CDC_ON_BOOT ? 1 : 0);
  dv_b(&dvo, "actuator_disabled", 1); dv_b(&dvo, "sensors_ok", sensorsOk);
  dv_end(&dvo);
}

// Firmware identity record (also re-sent by the 'i' command, for a terminal opened after boot).
static void emitHello() {
  dv_hello(&dvo, "esp32", AURALIS_BOARD_ID, "diagnostic", AURALIS_SOURCE_DIGEST, AURALIS_FIRMWARE_VERSION,
           getCpuFrequencyMhz(), resetReasonName(esp_reset_reason()), bootId);
}

// The diagnostic menu runs long loops inside one loop() call, so the Arduino core's loop-task yield (every 2 s
// between loop() calls) never happens. On the single-core ESP32-C3 nothing else runs unless this task blocks, so
// live runs yield the same way the core does: one short block every 2 s.
static int64_t lastYieldUs = 0;
static void liveStep() {
  pipelineStep(false);
  int64_t now = esp_timer_get_time();
  if (now - lastYieldUs >= 2000000) { lastYieldUs = now; vTaskDelay(5); }
}

// Cycle-counter check against esp_timer (independent 1 us system timer), outside any timed region. A counter that is
// stopped, or runs at a rate other than cpu_mhz, is reported here and voids the latency results in the host parser.
static void emitTimerCheck() {
  const int64_t windowUs = 200000;                 // 200 ms: 32e6 cycles at 160 MHz, far below one 2^32 wrap
  vTaskDelay(1);
  int64_t t0 = esp_timer_get_time();
  uint32_t c0 = DV_CYCLES();
  while (esp_timer_get_time() - t0 < windowUs) {}
  uint32_t c1 = DV_CYCLES();
  int64_t t1 = esp_timer_get_time();
  double us = (double)(t1 - t0), cycles = (double)(uint32_t)(c1 - c0);
  dv_begin(&dvo, "timer_check");
  dv_s(&dvo, "timer", DV_TIMER_NAME); dv_s(&dvo, "reference", "esp_timer");
  dv_i(&dvo, "cpu_mhz", getCpuFrequencyMhz());
  dv_f(&dvo, "reference_us", us); dv_f(&dvo, "cycles", cycles);
  dv_f(&dvo, "cycles_per_us", us > 0 ? cycles / us : NAN);
  dv_end(&dvo);
}

// Restart the live acquisition and pipeline from a clean state (after a long verification run the FIFO and the EDA
// clock are stale). Counters are zeroed so each live record covers only its own run.
static void liveReset() {
  delay(10);                                     // let a pending ADS1115 conversion finish
  adsBusy = false; needSupply = true; needTemp = true;
  if (sensorsOk && !ppgInit()) Serial.println("MAX30100 re-initialisation failed");
  ppg_fe_init(&PPG, &ppgCfg);
  int64_t now = esp_timer_get_time();
  ppgLastPollUs = 0; ppgLastSampleUs = now;
  eda_frame_reset(&frame);
  eda_tick_reset(&edaClock, EDA_TICK_US);
  startPipeline();
  sketchPhase = PIPELINE;
  i2cErrorsPpg = i2cErrorsAds = ppgReinits = 0; edaTicksMissed = edaTicksSkipped = 0;
  accReset();
  liveStartUs = now;
  uint32_t ms = millis();                        // reliability layer: fresh managers, same reset history
  rel_init(&REL, REL.reset_class, REL.consecutive_abnormal_resets, mpuOk, ms);
  am_init(&AM, NULL, AURALIS_ACTUATOR_ENABLED, 1, ms);
  edaEmptyFrames = 0;
  rel_set_startup_complete(&REL, &IP, ms);       // the zero from boot (or 'z') applies to this run
  liveActive = true; statusSeq = 0; statusSig = 0xFFFFFFFFu;
  watchdogStart(PW_CP_ACQUISITION);
}

static long statusWindowIndex() { return acc.windows ? (long)st.window_index : -1; }

// Hardware object of device status (P4 fields; the fixed-divider boards report their inert defaults).
static void fillHwStatus(dv_hw_status *h) {
  memset(h, 0, sizeof *h);
  h->board = AURALIS_BOARD_ID; h->hw_revision = AURALIS_HW_REVISION; h->pin_profile = AURALIS_PIN_PROFILE;
  h->pins_confirmed = AURALIS_PINS_CONFIRMED;
  h->perm_eda_excitation = AURALIS_P4_EXCITATION_PERMITTED; h->perm_finger_eda = AURALIS_P4_FINGER_PERMITTED;
  h->perm_power_sense = AURALIS_P4_POWER_SENSE; h->perm_status_led = AURALIS_PIN_STATUS_LED >= 0;
  h->perm_motor = AURALIS_ACTUATOR_ENABLED && AURALIS_ACTUATOR_PWM; h->bench_only = AURALIS_P4_BENCH_ONLY;
  h->eda_topology = AURALIS_EDA_SWITCHED ? "switched" : "fixed_divider";
  h->excitation_state = AURALIS_EDA_SWITCHED ? EDX_CHANNEL_NAMES[EXC.active] : "not_present";
  h->excitation_fault = EDX_FAULT_NAMES[EXC.fault]; h->excitation_selects = EXC.selects; h->excitation_discarded = EXC.discarded;
  h->wrist_last_valid = wristLastValid;
  h->finger_status = !AURALIS_EDA_SWITCHED ? "not_present" : AURALIS_P4_FINGER_PERMITTED ? "disabled_acquisition_budget" : "not_permitted";
  h->power_sensed = AURALIS_P4_POWER_SENSE;
  h->usb = AURALIS_P4_POWER_SENSE ? PS_USB_NAMES[PWR.usb] : "not_sensed";
  h->battery_mv = batteryMvReport();
  h->battery_state = batteryStateName();
  h->interlock_active = REL.power_inhibit; h->interlock_raw = AURALIS_P4_FAMILY ? PWR.reasons : 0u; h->interlock_epoch = PWR.epoch;
  h->actuator_backend = PIN_ALERT < 0 ? "none" : AURALIS_ACTUATOR_PWM ? "pwm" : "gpio";
  h->actuator_configured = 0;                       // the diagnostic build never drives the actuator
  h->actuator_fault = actuatorFaultId();
  h->led_pattern = AURALIS_PIN_STATUS_LED >= 0 ? SI_PATTERN_NAMES[statusLedPattern()] : "not_configured";
  h->button_events = AURALIS_PIN_BUTTON >= 0 ? (long)BTN.seq : -1; h->button_stuck = BTN.stuck;
}

static void emitDeviceStatus(uint32_t nowMs) {
#ifdef CONFIG_ESP_TASK_WDT_TIMEOUT_S
  dv_wdt_info wd = { wdtSubscribed ? 1 : 0, (long)CONFIG_ESP_TASK_WDT_TIMEOUT_S, resetReasonName(bootReason) };
#else
  dv_wdt_info wd = { wdtSubscribed ? 1 : 0, -1L, resetReasonName(bootReason) };
#endif
  dv_hw_status hw; fillHwStatus(&hw);
  dv_emit_device_status(&dvo, &REL, &IP, &AM, &PW, &wd, "diagnostic", "live",
                        (uint32_t)((esp_timer_get_time() - liveStartUs) / 1000), statusSeq++, statusWindowIndex(), nowMs, &hw);
}

// device_status on every change of state, alert state, faults or calibration outcome during live runs.
void diagOnStatus(uint32_t nowMs) {
  if (!liveActive) return;
  uint32_t sig = (uint32_t)REL.state | ((uint32_t)AM.state << 4) | (rel_faults(&REL) << 8) |
                 ((uint32_t)REL.last_cal_outcome << 16) | ((uint32_t)REL.last_invalidation << 20);
  if (sig == statusSig) return;
  statusSig = sig;
  emitDeviceStatus(nowMs);
}

static bool needSensors() {
  if (sensorsOk) return true;
  Serial.println("Sensors not available (see the boot messages): live test NOT RUN.");
  return false;
}

// Runs the live pipeline for durMs (x aborts). Returns false if aborted.
static bool liveRun(uint32_t durMs) {
  int64_t end = esp_timer_get_time() + (int64_t)durMs * 1000;
  while (esp_timer_get_time() < end) {
    liveStep();
    if (stopRequested()) return false;
  }
  return true;
}

static double sdOf(double sum, double sq, unsigned long n) {
  if (n < 2) return NAN;
  double m = sum / n, v = (sq - n * m * m) / (n - 1);
  return v > 0 ? sqrt(v) : 0.0;
}

static bool adsReadConfig(uint16_t *v) {
  uint8_t b[2];
  if (regRead(adsAddr, 0x01, b, 2) != 2) return false;
  *v = (uint16_t)((b[0] << 8) | b[1]); return true;
}

// One blocking single-shot conversion (diagnostics only; the pipeline never blocks).
static bool adsBlockingRead(int ch, int16_t *code) {
  if (!adsWrite16(0x01, afe_ads_config(ch))) return false;
  for (int k = 0; k < 20; k++) {
    delay(2);
    uint16_t c;
    if (adsReadConfig(&c) && (c & 0x8000u)) {
      uint8_t b[2];
      if (regRead(adsAddr, 0x00, b, 2) != 2) return false;
      *code = (int16_t)((b[0] << 8) | b[1]); return true;
    }
  }
  return false;
}

// ------------------------------------------------------------------ verification tests 1-4 (no sensors)
static long runModelParity() { return dv_run_model_parity(&dvo); }
static long runRuleChecks() { return dv_run_gate_cases(&dvo) + dv_run_alert_seqs(&dvo) + dv_run_cal_cases(&dvo); }
static long runE2e() { return dv_run_e2e(&dvo); }
static long runBenchmarks() {
  emitTimerCheck();
  emitMemory("before_benchmarks");
  long f = dv_run_benchmarks(&dvo, getCpuFrequencyMhz());
  emitMemory("after_benchmarks");
  return f;
}

// ------------------------------------------------------------------ sensor diagnostics
static void emitPpgStats(const char *phase) {
  float rate = ppg_fe_rate_hz(&PPG);
  dv_begin(&dvo, "ppg_stats");
  dv_s(&dvo, "phase", phase);
  dv_f(&dvo, "elapsed_s", (esp_timer_get_time() - liveStartUs) * 1e-6);
  dv_f(&dvo, "rate_hz", rate > 0.0f ? (double)rate : NAN);
  dv_b(&dvo, "clock_locked", ppg_fe_clock_locked(&PPG)); dv_b(&dvo, "rate_plausible", ppg_fe_rate_plausible(&PPG));
  dv_u(&dvo, "polls", acc.polls); dv_u(&dvo, "samples", acc.samples);
  dv_u(&dvo, "lost_overflow", PPG.diag.samples_lost_overflow); dv_u(&dvo, "overflow_events", PPG.diag.overflow_events);
  dv_u(&dvo, "overflow_count_unknown", PPG.diag.overflow_count_unknown);
  dv_i(&dvo, "fifo_max", acc.fifoMax); dv_u(&dvo, "poll_max_us", acc.pollMaxUs);
  if (acc.samples) { dv_u(&dvo, "raw_min", acc.rawMin); dv_u(&dvo, "raw_max", acc.rawMax); }
  else { dv_null(&dvo, "raw_min"); dv_null(&dvo, "raw_max"); }
  dv_f(&dvo, "raw_mean", acc.samples ? acc.rawSum / acc.samples : NAN);
  dv_u(&dvo, "saturated", acc.saturated); dv_u(&dvo, "below_contact", acc.belowContact);
  dv_u(&dvo, "contact_min_code_provisional", ppgCfg.contact_min_code); dv_u(&dvo, "full_scale_code", ppgCfg.full_scale_code);
  dv_b(&dvo, "flat_railed", ppg_fe_flat_railed(&PPG));
  dv_u(&dvo, "timing_resyncs", PPG.diag.timing_resyncs); dv_u(&dvo, "config_changes", PPG.diag.config_changes);
  dv_u(&dvo, "i2c_errors", i2cErrorsPpg); dv_u(&dvo, "reinits", ppgReinits);
  // acquisition integrity (ppg_integrity.h) and the frozen beat rule on the latest 30 s: bench procedure R8
  const ppg_integrity *pi = &IP.pi; bool anyBlock = pi->blocks_pass + pi->blocks_fail > 0;
  dv_u(&dvo, "pulse_blocks_pass", pi->blocks_pass); dv_u(&dvo, "pulse_blocks_fail", pi->blocks_fail);
  dv_u(&dvo, "pulse_blocks_unevaluated", pi->blocks_unevaluated);
  if (anyBlock) { dv_f(&dvo, "pulse_ratio_min", pi->ratio_min); dv_f(&dvo, "pulse_ratio_max", pi->ratio_max); dv_f(&dvo, "pulse_ratio_last", pi->last_ratio); }
  else { dv_null(&dvo, "pulse_ratio_min"); dv_null(&dvo, "pulse_ratio_max"); dv_null(&dvo, "pulse_ratio_last"); }
  if (IP.fe.bvp_run >= FE_N_BVP) {
    for (int i = 0; i < FE_N_BVP; i++) fe_bvp_win[i] = IP.fe.r_bvp[(IP.fe.h_bvp + i) % FE_N_BVP];
    int nb = 0; float q = 0.0f; float hr = fe_hr_window(fe_bvp_win, FE_N_BVP, &nb, &q);
    if (isfinite(hr)) dv_f(&dvo, "beat_rule_hr_bpm", hr); else dv_null(&dvo, "beat_rule_hr_bpm");
    dv_i(&dvo, "beat_rule_n_beats", nb); dv_f(&dvo, "beat_rule_quality", q);
    dv_b(&dvo, "beat_rule_accepts", isfinite(hr) && (double)q >= AURALIS_PPG_QUALITY_MIN && nb >= AURALIS_MIN_BEATS_PER_WINDOW);
  } else { dv_null(&dvo, "beat_rule_hr_bpm"); dv_null(&dvo, "beat_rule_n_beats"); dv_null(&dvo, "beat_rule_quality"); dv_null(&dvo, "beat_rule_accepts"); }
  dv_end(&dvo);
}

static void testMax30100() {
  dv_test_begin(&dvo, "max30100", 1);
  uint8_t id = 0, rev = 0, mode = 0, spo2 = 0, led = 0;
  bool okId = regRead(MAX30100_I2C_ADDR, MAX30100_REG_PART_ID, &id, 1) == 1;
  bool okRev = regRead(MAX30100_I2C_ADDR, 0xFE, &rev, 1) == 1;
  if (okId && id == MAX30100_PART_ID_VALUE) liveReset();
  bool okCfg = regRead(MAX30100_I2C_ADDR, MAX30100_REG_MODE, &mode, 1) == 1
            && regRead(MAX30100_I2C_ADDR, MAX30100_REG_SPO2_CONFIG, &spo2, 1) == 1
            && regRead(MAX30100_I2C_ADDR, MAX30100_REG_LED_CONFIG, &led, 1) == 1;
  dv_begin(&dvo, "max30100_id");
  if (okId) dv_i(&dvo, "part_id", id); else dv_null(&dvo, "part_id");
  if (okRev) dv_i(&dvo, "rev_id", rev); else dv_null(&dvo, "rev_id");
  if (okCfg) { dv_i(&dvo, "mode", mode); dv_i(&dvo, "spo2_config", spo2); dv_i(&dvo, "led_config", led); }
  else { dv_null(&dvo, "mode"); dv_null(&dvo, "spo2_config"); dv_null(&dvo, "led_config"); }
  dv_f(&dvo, "led_ir_ma_nominal", 27.1); dv_i(&dvo, "configured_sps", 100);
  dv_end(&dvo);
  if (!okId || id != MAX30100_PART_ID_VALUE || !needSensors()) { dv_test_end(&dvo, "max30100", 1, 1, 0); return; }
  Serial.println("MAX30100: 60 s acquisition (bench: reflective target or uncovered sensor; x aborts)");
  bool done = true;
  for (int k = 0; k < 6 && done; k++) { done = liveRun(10000); emitPpgStats(done && k == 5 ? "final" : "interim"); }
  dv_test_end(&dvo, "max30100", 1, done ? 0 : 1, 0);
}

static void testPolarity(const char *label) {
  if (!needSensors()) return;
  liveReset();
  Serial.printf("Polarity step '%s': hold the reflective target still for 10 s\n", label);
  bool done = liveRun(10000);
  dv_begin(&dvo, "polarity_step");
  dv_s(&dvo, "label", label); dv_u(&dvo, "samples", acc.samples);
  dv_f(&dvo, "raw_mean", acc.samples ? acc.rawSum / acc.samples : NAN);
  dv_f(&dvo, "raw_sd", sdOf(acc.rawSum, acc.rawSq, acc.samples));
  dv_b(&dvo, "complete", done); dv_b(&dvo, "invert_polarity_configured", ppgCfg.invert_polarity);
  dv_end(&dvo);
}

static void emitEdaFrameStats() {
  dv_begin(&dvo, "eda_frame_stats");
  dv_u(&dvo, "frames", acc.frames); dv_u(&dvo, "invalid_frames", acc.integrityInvalid);
  dv_u(&dvo, "invalid_bits", acc.invalidBits); dv_u(&dvo, "conversion_errors", acc.convErrors);
  dv_u(&dvo, "no_contact_frames", acc.noContact); dv_u(&dvo, "shorted_frames", acc.shorted);
  dv_f(&dvo, "node_mean_code", acc.nodeFrames ? acc.nodeCodeSum / acc.nodeFrames : NAN);
  dv_f(&dvo, "conductance_mean_us", acc.validG ? acc.gSum / acc.validG : NAN);
  dv_f(&dvo, "raw_conductance_mean_us", acc.rawGN ? acc.rawGSum / acc.rawGN : NAN);
  dv_f(&dvo, "zero_us", edaCfg.zero_us); dv_f(&dvo, "node_offset_v", edaCfg.node_offset_v); dv_f(&dvo, "supply_v", supplyV);
  dv_s(&dvo, "eda_conversion", edaCfg.topology == EDA_TOPOLOGY_SERIES_SENSE ? "series_sense" : "fixed_divider");
  if (acc.periodMaxUs > 0) { dv_i(&dvo, "frame_period_max_us", (long)acc.periodMaxUs); dv_i(&dvo, "frame_period_min_us", (long)acc.periodMinUs); }
  else { dv_null(&dvo, "frame_period_max_us"); dv_null(&dvo, "frame_period_min_us"); }
  dv_u(&dvo, "ticks_missed", edaTicksMissed); dv_u(&dvo, "ticks_skipped", edaTicksSkipped);
  dv_u(&dvo, "i2c_errors", i2cErrorsAds);
  dv_end(&dvo);
}

static void testAds1115() {
  dv_test_begin(&dvo, "ads1115", 1);
  bool found = adsAddr != 0 || adsFind();
  delay(10); adsBusy = false;
  uint16_t written = (uint16_t)(afe_ads_config(0) & 0x7FFFu), readBack = 0;   // OS = 0: no conversion started
  bool wr = found && adsWrite16(0x01, written);
  bool rd = wr && adsReadConfig(&readBack);
  int16_t sc = 0; bool okS = found && adsBlockingRead(3, &sc);
  dv_begin(&dvo, "ads1115_config");
  dv_b(&dvo, "found", found); if (found) dv_i(&dvo, "address", adsAddr); else dv_null(&dvo, "address");
  dv_i(&dvo, "config_written", written); if (rd) dv_i(&dvo, "config_read", readBack); else dv_null(&dvo, "config_read");
  dv_b(&dvo, "config_match", rd && (readBack & 0x7FFFu) == written);
  dv_f(&dvo, "supply_v", okS ? sc * (double)AFE_ADS_LSB_V : NAN);
  dv_f(&dvo, "gain_fs_v", 4.096); dv_i(&dvo, "rate_sps", 128);
  dv_end(&dvo);
  if (!found || !needSensors()) { dv_test_end(&dvo, "ads1115", 1, 1, 0); return; }
  liveReset();
  Serial.println("ADS1115/EDA: 30 s of frames (fixed bench resistor on the electrode terminals; x aborts)");
  bool done = liveRun(30000);
  emitEdaFrameStats();
  dv_test_end(&dvo, "ads1115", 1, done ? 0 : 1, 0);
}

static void edaZero() {
  if (!needSensors()) return;
  liveReset();
  zeroSum = 0; zeroN = 0; sketchPhase = ZEROING; phaseStartUs = esp_timer_get_time();
  Serial.println("EDA zero: electrode terminals OPEN (nothing connected), 3.5 s");
  int64_t end = esp_timer_get_time() + 10000000;          // bounded: 10 s without enough valid frames fails
  while (sketchPhase == ZEROING && esp_timer_get_time() < end) liveStep();
  bool done = sketchPhase == PIPELINE;                    // P4: a power hold ends the zero step incomplete
  if (sketchPhase == ZEROING) sketchPhase = PIPELINE;     // previous zero kept
  dv_begin(&dvo, "eda_zero"); dv_f(&dvo, "zero_us", edaCfg.zero_us); dv_f(&dvo, "node_offset_v", edaCfg.node_offset_v);
  dv_u(&dvo, "frames", zeroN);
  dv_b(&dvo, "completed", done); dv_end(&dvo);
}

static void testResistor(double ohms) {
  if (!needSensors()) return;
  if (!(ohms > 0)) { Serial.println("usage: r <ohms>   e.g. r 1000000"); return; }
  liveReset();
  Serial.printf("Resistor step %.0f ohm: 20 s\n", ohms);
  bool done = liveRun(20000);
  double rawMean = acc.rawGN ? acc.rawGSum / acc.rawGN : NAN;
  dv_begin(&dvo, "eda_resistor_step");
  dv_f(&dvo, "nominal_ohm", ohms);
  // skin conductance in the model's unit. Fixed divider: raw (divider conductance) - zero. P4 series-sense: raw_us is
  // already the skin conductance (offset-corrected node voltage through R_skin = R4 (Vref - V) / V - R3).
  bool series = edaCfg.topology == EDA_TOPOLOGY_SERIES_SENSE;
  double meanUs = series ? rawMean : rawMean - edaCfg.zero_us;
  dv_f(&dvo, "mean_us", meanUs);
  dv_s(&dvo, "topology", AURALIS_EDA_SWITCHED ? "switched" : "fixed_divider");
  dv_s(&dvo, "eda_conversion", series ? "series_sense" : "fixed_divider");
  dv_f(&dvo, "r_exc_ohm_configured", edaCfg.r_exc_ohm); dv_f(&dvo, "node_offset_v", edaCfg.node_offset_v);
  dv_f(&dvo, "raw_mean_us", rawMean); dv_f(&dvo, "sd_us", sdOf(acc.rawGSum, acc.rawGSq, acc.rawGN));
  dv_u(&dvo, "frames", acc.rawGN); dv_u(&dvo, "invalid", acc.integrityInvalid); dv_u(&dvo, "invalid_bits", acc.invalidBits);
  dv_f(&dvo, "zero_us", edaCfg.zero_us);
  dv_b(&dvo, "zero_done", series ? edaCfg.node_offset_v != 0.0f : edaCfg.zero_us != 0.0f);
  dv_f(&dvo, "r_series_ohm_configured", R_EDA_OHM); dv_f(&dvo, "supply_v", supplyV); dv_b(&dvo, "complete", done);
  dv_end(&dvo);
}

static void testTempMotion() {
  if (!needSensors()) return;
  delay(10); adsBusy = false;
  int16_t s = 0, c = 0; long sum = 0; int n = 0;
  bool okS = adsBlockingRead(3, &s);
  for (int k = 0; k < 16; k++) if (adsBlockingRead(1, &c)) { sum += c; n++; }
  double vs = okS ? s * (double)AFE_ADS_LSB_V : NAN, v = n ? (double)sum / n * AFE_ADS_LSB_V : NAN;
  float r = afe_ntc_ohm((float)v, (float)vs, R_NTC_FIXED_OHM);
  dv_begin(&dvo, "ntc_reading");
  dv_i(&dvo, "conversions", n); dv_f(&dvo, "node_v", v); dv_f(&dvo, "supply_v", vs); dv_f(&dvo, "ntc_ohm", r);
  dv_f(&dvo, "temp_c", afe_ntc_celsius(r, NTC_R0_OHM, NTC_BETA_K, NTC_T0_C) + TEMP_OFFSET_C);
  dv_f(&dvo, "beta_k", NTC_BETA_K); dv_b(&dvo, "beta_calibrated", 0); dv_f(&dvo, "r_fixed_ohm", R_NTC_FIXED_OHM);
  dv_s(&dvo, "model_input", "none");
  dv_end(&dvo);
  uint8_t who = 0; bool okW = regRead(MS_I2C_ADDR, MS_REG_WHO_AM_I, &who, 1) == 1;
  double ms = 0, mq = 0; unsigned long mn = 0;
  for (int k = 0; k < 100 && mpuOk; k++) {             // validated samples only (motion_sensor.h checks)
    float g;
    ms_step(&MOT, millis());
    if (ms_sample(&MOT, millis(), &g)) { ms += g; mq += (double)g * g; mn++; }
    delay(20);
  }
  dv_begin(&dvo, "motion_stats");
  dv_b(&dvo, "present", mpuOk); if (okW) dv_i(&dvo, "who_am_i", who); else dv_null(&dvo, "who_am_i");
  dv_u(&dvo, "samples", mn); dv_f(&dvo, "mean_g", mn ? ms / mn : NAN); dv_f(&dvo, "sd_g", sdOf(ms, mq, mn));
  dv_s(&dvo, "use", "calibration motion check and diagnostics only; not a model input");
  dv_end(&dvo);
}

// ------------------------------------------------------------------ guided physical faults
enum FaultKind { F_PPG_UNPLUG, F_PPG_CONTACT, F_EDA_OPEN, F_EDA_SHORT, F_ADS_UNPLUG, F_COUNT };
static const char *const FAULT_NAMES[F_COUNT] = { "ppg_unplug", "ppg_contact", "eda_open", "eda_short", "ads_unplug" };
static const char *const FAULT_APPLY[F_COUNT] = {
  "disconnect the MAX30100 board's SDA wire", "remove the reflective target from the PPG sensor",
  "disconnect the bench resistor from the electrode terminals", "short the electrode terminals together",
  "disconnect the ADS1115 board's SDA wire" };

struct FaultSnap { unsigned long i2cPpg, reinits, contact, samples, i2cAds, noContact, shorted, integrity, frames; };
static FaultSnap faultSnap() {
  FaultSnap s;
  s.i2cPpg = i2cErrorsPpg; s.reinits = ppgReinits; s.contact = PPG.diag.contact_invalid_samples; s.samples = acc.samples;
  s.i2cAds = i2cErrorsAds; s.noContact = acc.noContact; s.shorted = acc.shorted; s.integrity = acc.integrityInvalid;
  s.frames = acc.frames;
  return s;
}
// Fault indication between two snapshots taken about one second apart.
static bool faultPresent(int f, const FaultSnap &a, const FaultSnap &b) {
  switch (f) {
    case F_PPG_UNPLUG: return b.i2cPpg > a.i2cPpg || b.reinits > a.reinits || b.samples == a.samples;
    case F_PPG_CONTACT: return b.contact > a.contact;
    case F_EDA_OPEN: return b.noContact > a.noContact;
    case F_EDA_SHORT: return b.shorted > a.shorted;
    default: return b.i2cAds > a.i2cAds || b.integrity > a.integrity || b.frames == a.frames;
  }
}

// Waits up to timeoutS for the fault indication to become `want` for holdS consecutive seconds. Returns the time
// in seconds until that state began, or -1 on time-out / abort.
static double waitFaultState(int f, bool want, int holdS, int timeoutS) {
  int64_t t0 = esp_timer_get_time(); int run = 0; double first = -1;
  FaultSnap a = faultSnap();
  for (int s = 0; s < timeoutS; s++) {
    if (!liveRun(1000)) return -1;
    FaultSnap b = faultSnap();
    bool present = faultPresent(f, a, b);
    a = b;
    if (present == want) { if (run++ == 0) first = (esp_timer_get_time() - t0) * 1e-6 - 1.0; if (run >= holdS) return first < 0 ? 0 : first; }
    else run = 0;
  }
  return -1;
}

static void testFault(const char *name) {
  int f = 0; while (f < F_COUNT && strcmp(name, FAULT_NAMES[f])) f++;
  if (f == F_COUNT) {
    Serial.print("faults:"); for (int k = 0; k < F_COUNT; k++) { Serial.print(' '); Serial.print(FAULT_NAMES[k]); }
    Serial.println(); return;
  }
  if (!needSensors()) return;
  liveReset();
  Serial.printf("Fault %s: 10 s healthy baseline...\n", name);
  double base = waitFaultState(f, false, 5, 10);
  bool baselineOk = base >= 0;
  double det = -1, rec = -1;
  if (baselineOk) {
    Serial.printf("APPLY NOW: %s (waiting up to 60 s)\n", FAULT_APPLY[f]);
    det = waitFaultState(f, true, 2, 60);
    if (det >= 0) { Serial.println("Detected. RESTORE the connection now (waiting up to 60 s)"); rec = waitFaultState(f, false, 3, 60); }
  } else Serial.println("Baseline not healthy: fix the bench set-up first.");
  Serial.println("Send y if the fault was applied physically as described, n otherwise (30 s)");
  bool confirmed = false; int64_t end = esp_timer_get_time() + 30000000LL;
  while (esp_timer_get_time() < end) { liveStep(); if (readLine()) { confirmed = lineBuf[0] == 'y' || lineBuf[0] == 'Y'; break; } }
  dv_begin(&dvo, "fault_step");
  dv_s(&dvo, "fault", name); dv_s(&dvo, "origin", "physical"); dv_b(&dvo, "baseline_ok", baselineOk);
  dv_b(&dvo, "detected", det >= 0); if (det >= 0) dv_f(&dvo, "detect_s", det); else dv_null(&dvo, "detect_s");
  dv_b(&dvo, "recovered", rec >= 0); if (rec >= 0) dv_f(&dvo, "recovery_s", rec); else dv_null(&dvo, "recovery_s");
  dv_u(&dvo, "reasons_seen", acc.reasonsSeen); dv_b(&dvo, "actuator_seen", acc.actuatorOnInvalid > 0);
  dv_b(&dvo, "pin_high_seen", 0); dv_b(&dvo, "operator_confirmed", confirmed);
  dv_u(&dvo, "i2c_errors_ppg", i2cErrorsPpg); dv_u(&dvo, "i2c_errors_ads", i2cErrorsAds); dv_u(&dvo, "ppg_reinits", ppgReinits);
  dv_s(&dvo, "timing_note", "detect_s and recovery_s include operator reaction time (from the prompt)");
  dv_end(&dvo);
}

// ------------------------------------------------------------------ continuous operation
static void emitHealth(const char *type, bool completed) {
  double ppgN = (double)acc.samples + PPG.diag.samples_lost_overflow;
  double edaN = (double)acc.frames + edaTicksMissed + edaTicksSkipped;
  dv_begin(&dvo, type);
  dv_f(&dvo, "uptime_s", (esp_timer_get_time() - liveStartUs) * 1e-6);
  if (!strcmp(type, "soak_end")) dv_b(&dvo, "completed", completed);
  dv_f(&dvo, "ppg_loss_fraction", ppgN > 0 ? PPG.diag.samples_lost_overflow / ppgN : NAN);
  dv_f(&dvo, "eda_loss_fraction", edaN > 0 ? (edaTicksMissed + edaTicksSkipped) / edaN : NAN);
  dv_u(&dvo, "deadline_misses", edaTicksMissed + edaTicksSkipped);
  dv_u(&dvo, "loop_max_us", acc.loopMaxUs); dv_u(&dvo, "loop_over_20ms", acc.loopOver20ms);
  dv_u(&dvo, "window_push_max_us", acc.pushMaxUs);
  dv_u(&dvo, "free_heap", ESP.getFreeHeap()); dv_u(&dvo, "min_free_heap", ESP.getMinFreeHeap());
  dv_u(&dvo, "stack_hwm_bytes", uxTaskGetStackHighWaterMark(NULL));
  dv_u(&dvo, "i2c_errors", i2cErrorsPpg + i2cErrorsAds); dv_u(&dvo, "ppg_reinits", ppgReinits);
  dv_u(&dvo, "ppg_overflow_events", PPG.diag.overflow_events);
  dv_u(&dvo, "windows", acc.windows); dv_u(&dvo, "windows_valid", acc.windowsValid);
  dv_u(&dvo, "actuator_on_invalid", acc.actuatorOnInvalid);
  dv_s(&dvo, "phase", DV_PHASE_NAMES[(int)IP.phase & 3]);
  dv_s(&dvo, "workload", "bench: all sensors connected, PPG facing a fixed target, fixed resistor on the EDA terminals, "
                         "MAX30100 100 sps polled every 20 ms, ADS1115 4 Hz frames, telemetry per window at 115200 baud");
  dv_end(&dvo);
}

static void soak(long minutes);
#if AURALIS_SERIAL_LINK
// USB bench link: a subscription is the request for a live run. It uses the soak loop (telemetry and device-status
// evidence lines as with 's') and runs while the gateway stays subscribed; a run that reaches its length restarts.
#ifndef AURALIS_SERIAL_LINK_RUN_MINUTES
#define AURALIS_SERIAL_LINK_RUN_MINUTES 120
#endif
static void serialBenchRun() {
  serLiveBegin();
  Serial.println(AURALIS_P4_BENCH_ONLY
                   ? "*** USB bench link: live run while the gateway is subscribed. Resistor fixtures only: NEVER connect a person. ***"
                   : "USB bench link: live run while the gateway is subscribed (the power interlock still applies).");
  do { soak(AURALIS_SERIAL_LINK_RUN_MINUTES); } while (sensorsOk && serStillSubscribed());
  serLiveEnd();
  if (liveActive) { liveActive = false; watchdogStop(); }
  Serial.println("USB bench link: live run ended");
}
#endif

static void soak(long minutes) {
  if (!needSensors()) return;
  if (minutes <= 0) minutes = 120;
  liveReset();
  soakActive = true; telemetrySeq = 0;
  Serial.printf("Soak %ld min: telemetry per window, health every 60 s, x stops\n", minutes);
  bool done = true;
  for (long m = 0; m < minutes && done; m++) { done = liveRun(60000); emitHealth("health", false); emitDeviceStatus(millis()); }
  soakActive = false;
  emitHealth("soak_end", done);
}

// ------------------------------------------------------------------ watchdog and reset reason
static void watchdogReport() {
  dv_begin(&dvo, "watchdog");
  dv_s(&dvo, "reset_reason", resetReasonName(esp_reset_reason()));
#ifdef CONFIG_ESP_TASK_WDT_EN
  dv_b(&dvo, "task_wdt_enabled", 1);
#else
  dv_b(&dvo, "task_wdt_enabled", 0);
#endif
#ifdef CONFIG_ESP_TASK_WDT_TIMEOUT_S
  dv_i(&dvo, "task_wdt_timeout_s", CONFIG_ESP_TASK_WDT_TIMEOUT_S);
#else
  dv_null(&dvo, "task_wdt_timeout_s");
#endif
#ifdef CONFIG_ESP_TASK_WDT_CHECK_IDLE_TASK_CPU0
  dv_b(&dvo, "idle_cpu0_watched", 1);
#else
  dv_b(&dvo, "idle_cpu0_watched", 0);
#endif
#ifdef CONFIG_ESP_TASK_WDT_CHECK_IDLE_TASK_CPU1
  dv_b(&dvo, "idle_cpu1_watched", 1);
#else
  dv_b(&dvo, "idle_cpu1_watched", 0);
#endif
#ifdef CONFIG_ESP_INT_WDT
  dv_b(&dvo, "interrupt_wdt_enabled", 1);
#else
  dv_b(&dvo, "interrupt_wdt_enabled", 0);
#endif
#ifdef CONFIG_ESP_BROWNOUT_DET
  dv_b(&dvo, "brownout_detector", 1);
#else
  dv_b(&dvo, "brownout_detector", 0);
#endif
#ifdef CONFIG_FREERTOS_UNICORE
  dv_b(&dvo, "freertos_unicore", 1);
#else
  dv_b(&dvo, "freertos_unicore", 0);
#endif
  dv_b(&dvo, "loop_task_watched", 0);
  dv_b(&dvo, "progress_user_subscribed", wdtSubscribed);
  dv_s(&dvo, "progress_user_scope", "normal build: always after setup; diagnostic build: live runs only");
  dv_u(&dvo, "progress_stale_limit_ms", PW_STALE_MS);
  dv_u(&dvo, "progress_feeds", PW.feeds); dv_u(&dvo, "progress_withheld", PW.withheld);
  dv_u(&dvo, "progress_stall_events", PW.stall_events);
  dv_s(&dvo, "reset_class", REL_RESET_CLASS_NAMES[REL.reset_class % 3]);
  dv_u(&dvo, "consecutive_abnormal_resets", REL.consecutive_abnormal_resets);
  dv_b(&dvo, "repeated_reset_latched", REL.latched);
  dv_s(&dvo, "note", "loop task not subscribed (enableLoopWDT not called); the task-watchdog user auralis_progress is fed "
                     "only while acquisition makes progress; see the reliability design document");
  dv_end(&dvo);
}

// Bench test: the loop keeps running and keeps calling the watchdog service, but acquisition stops, so the progress
// checkpoints go stale and the feed is withheld. Expected: task-watchdog reset ~PW_STALE_MS + 5 s after the stop.
static void testWatchdogStall() {
  if (!needSensors()) return;
  liveReset();
  if (!wdtSubscribed) {
    dv_begin(&dvo, "error"); dv_s(&dvo, "error", "watchdog_stall_not_run: task-watchdog user not subscribed"); dv_end(&dvo);
    return;
  }
  Serial.println("Watchdog stall test: 10 s live, then acquisition stops. Expected: reset by the task watchdog.");
  if (!liveRun(10000)) return;
  dv_begin(&dvo, "watchdog_stall_begin"); dv_u(&dvo, "stale_limit_ms", PW_STALE_MS);
#ifdef CONFIG_ESP_TASK_WDT_TIMEOUT_S
  dv_i(&dvo, "timeout_s", CONFIG_ESP_TASK_WDT_TIMEOUT_S);
#else
  dv_null(&dvo, "timeout_s");
#endif
  dv_end(&dvo);
  Serial.flush();
  int64_t t0 = esp_timer_get_time();
  while (esp_timer_get_time() - t0 < 20000000) { vTaskDelay(10); watchdogService(millis()); }   // no checkpoint marks
  dv_begin(&dvo, "watchdog_stall_end"); dv_b(&dvo, "reset_occurred", 0); dv_u(&dvo, "withheld", PW.withheld);
  dv_end(&dvo);
}

// ------------------------------------------------------------------ menu
static void printHelp() {
  Serial.println("DIAGNOSTIC BUILD - alert actuator disabled. Commands:");
  Serial.println("  a tests 1-4 | m model parity | g rule checks | e end-to-end | b benchmarks");
  Serial.println("  z EDA zero | p MAX30100 60 s | o <label> polarity step | d ADS1115/EDA 30 s | r <ohms> resistor step");
  Serial.println("  t temperature/motion | f <fault> physical fault | s [min] soak (x stops) | w watchdog | i identity | h help");
  Serial.println("  W watchdog stall test (resets the device) | u device status | P power / board-IO monitor 30 s");
  if (AURALIS_BLE_ENABLED) Serial.println("  k BLE communication record | K open the BLE pairing window (120 s)");
}

void diagSetup() {          // the alert pin (if any) was already driven LOW by setup()
  setAlertOutput(false);
  Serial.setTxBufferSize(4096);
  Serial.begin(115200);
#if ARDUINO_USB_CDC_ON_BOOT
  // Native USB CDC (XIAO ESP32-C3): output written before a terminal opens the port is dropped. Wait up to 15 s for
  // the host so the boot records are not lost; after that, 'i' re-sends the identity records at any time.
  for (int k = 0; k < 150 && !Serial; k++) delay(100);
#endif
  delay(300);
  Serial.println("\nAuralis model D - DIAGNOSTIC BUILD (stress detection; UNVALIDATED on this prototype)");
  printIdentity();
  dv_out_init(&dvo, diagSink, 0);
  bootId = esp_random();
  emitHello();
  reliabilityInit();
  p4HardwareInit();
  sensorsOk = sensorsInit();
  BLE_ONLY(bleStart(bootId));                         // BLE builds: same link as the normal build (records flagged diag)
  emitIdentity();
  emitMemory("boot");
  eda_tick_reset(&edaClock, EDA_TICK_US);
  startPipeline();
  sketchPhase = PIPELINE;
#if AURALIS_P4_FAMILY
  enterPowerHold(esp_timer_get_time(), "startup");  // released only by the interlock (or the bench-only configuration)
#endif
  printHelp();
}

// 'P': power and board-IO monitor. Calls only the interlock and LED / button services, never adsService(), so no
// conversion is started and no electrode is excited by this command.
static void powerMonitor() {
  Serial.println("Power / board-IO monitor, 30 s (x aborts). No electrode is excited by this command.");
  int64_t end = esp_timer_get_time() + 30000000; uint32_t lastRec = 0; uint32_t n = 0;
  while (esp_timer_get_time() < end) {
    powerService(esp_timer_get_time());
    boardIoService();
    uint32_t ms = millis();
    if ((uint32_t)(ms - lastRec) >= 1000u) {
      lastRec = ms; n++;
      dv_begin(&dvo, "power_monitor");
      dv_s(&dvo, "board", AURALIS_BOARD_ID); dv_b(&dvo, "sensed", AURALIS_P4_POWER_SENSE);
#if AURALIS_PIN_USB_DET >= 0
      dv_i(&dvo, "usb_det_level", digitalRead(AURALIS_PIN_USB_DET));
#else
      dv_null(&dvo, "usb_det_level");
#endif
      { int hs = usbHostSeen(); if (hs >= 0) dv_b(&dvo, "usb_host_seen", hs); else dv_null(&dvo, "usb_host_seen"); }
      if (battMv >= 0) dv_i(&dvo, "battery_mv_reading", battMv); else dv_null(&dvo, "battery_mv_reading");
      if (PWR.batt_have) dv_i(&dvo, "battery_mv_filtered", (long)PWR.batt_filtered_mv); else dv_null(&dvo, "battery_mv_filtered");
      dv_s(&dvo, "battery_state", batteryStateName());
      dv_b(&dvo, "battery_sense_fitted", !AURALIS_BATTERY_SENSE_NOT_FITTED);
      dv_s(&dvo, "usb", AURALIS_P4_POWER_SENSE ? PS_USB_NAMES[PWR.usb] : "not_sensed");
      dv_b(&dvo, "permitted", PWR.permitted); dv_u(&dvo, "reasons_raw", AURALIS_P4_FAMILY ? PWR.reasons : 0u);
      dv_u(&dvo, "epoch", PWR.epoch); dv_u(&dvo, "host_conflicts", PWR.host_conflicts);
      dv_u(&dvo, "invalid_battery_readings", PWR.invalid_readings);
      dv_u(&dvo, "unfitted_battery_readings", PWR.unfitted_readings);
      dv_s(&dvo, "excitation", EDX_CHANNEL_NAMES[EXC.active]);
      dv_i(&dvo, "button_events", AURALIS_PIN_BUTTON >= 0 ? (long)BTN.seq : -1L); dv_b(&dvo, "button_stuck", BTN.stuck);
      dv_s(&dvo, "basis", "uncalibrated_adc_and_digital_input");
      dv_end(&dvo);
    }
    if (stopRequested()) break;
    delay(2);
  }
  Serial.printf("Power monitor: %lu records\n", (unsigned long)n);
}

#if AURALIS_BLE_ENABLED
// 'k': communication counters and memory in one record (runtime heap is the BLE stack's main unknown).
static void emitBleRecord() {
  const blk_counters &c = BLE_LINK.c;
  dv_begin(&dvo, "ble_status");
  dv_s(&dvo, "state", BLK_STATE_NAMES[BLE_LINK.state]); dv_i(&dvo, "protocol_major", BLP_PROTO_MAJOR);
  dv_i(&dvo, "protocol_minor", BLP_PROTO_MINOR); dv_u(&dvo, "session_id", BLE_LINK.session_id);
  dv_u(&dvo, "mtu", BLE_LINK.mtu); dv_b(&dvo, "subscribed", BLE_LINK.subscribed); dv_b(&dvo, "encrypted", BLE_LINK.encrypted);
  dv_b(&dvo, "bonded", BLE_LINK.bonded); dv_b(&dvo, "mitm", BLE_LINK.mitm); dv_b(&dvo, "pairing_window", BLE_LINK.pair_open);
  dv_i(&dvo, "bonds", bleBondCount());
  dv_u(&dvo, "connections", c.connections); dv_u(&dvo, "disconnections", c.disconnections);
  dv_u(&dvo, "messages_sent", c.messages_sent); dv_u(&dvo, "fragments_sent", c.fragments_sent);
  dv_u(&dvo, "tx_failures", c.tx_failures); dv_u(&dvo, "tx_retries", c.tx_retries); dv_u(&dvo, "messages_aborted", c.messages_aborted);
  dv_u(&dvo, "congestion_events", c.congestion_events); dv_u(&dvo, "credit_timeouts", c.credit_timeouts);
  dv_u(&dvo, "dropped_superseded", c.dropped_superseded); dv_u(&dvo, "dropped_stale", c.dropped_stale);
  dv_u(&dvo, "dropped_queue_full", c.dropped_queue_full); dv_u(&dvo, "dropped_no_session", c.dropped_no_session);
  dv_u(&dvo, "queue_high_water", c.queue_high_water); dv_u(&dvo, "protocol_errors", c.protocol_errors);
  dv_u(&dvo, "security_failures", c.security_failures); dv_u(&dvo, "unauthorized_requests", c.unauthorized_requests);
  dv_u(&dvo, "inbox_overflows", c.inbox_overflows);
  dv_u(&dvo, "free_heap", ESP.getFreeHeap()); dv_u(&dvo, "min_free_heap", ESP.getMinFreeHeap());
  dv_u(&dvo, "largest_free_block", ESP.getMaxAllocHeap()); dv_u(&dvo, "link_struct_bytes", (uint32_t)sizeof BLE_LINK);
  dv_end(&dvo);
}
#endif

void diagLoop() {
  setAlertOutput(false);
  BLE_ONLY(bleService());                             // idle between commands: the link keeps advertising / serving
  SER_ONLY(if (serWantsLive()) { serialBenchRun(); return; })
  if (!readLine()) { delay(5); return; }
  const char *arg = lineBuf + 1; while (*arg == ' ') arg++;
  long f = 0;
  switch (lineBuf[0]) {
    case 'h': printHelp(); break;
    case 'i': printIdentity(); emitHello(); emitIdentity(); emitMemory("request"); break;
    case 'a': f += runModelParity(); f += runRuleChecks(); f += runE2e(); f += runBenchmarks();
              dv_begin(&dvo, "done"); dv_i(&dvo, "device_failures", f); dv_end(&dvo); break;
    case 'm': runModelParity(); break;
    case 'g': runRuleChecks(); break;
    case 'e': runE2e(); break;
    case 'b': runBenchmarks(); break;
    case 'z': edaZero(); break;
    case 'p': testMax30100(); break;
    case 'o': testPolarity(*arg ? arg : "unlabelled"); break;
    case 'd': testAds1115(); break;
    case 'r': testResistor(atof(arg)); break;
    case 't': testTempMotion(); break;
    case 'f': testFault(arg); break;
    case 's': soak(atol(arg)); break;
    case 'w': watchdogReport(); break;
    case 'W': testWatchdogStall(); break;
    case 'u': emitDeviceStatus(millis()); break;
    case 'P': powerMonitor(); break;
#if AURALIS_BLE_ENABLED
    case 'k': emitBleRecord(); break;
    case 'K': bleOpenPairing(); break;
#endif
    default: Serial.println("unknown command (h for help)");
  }
  if (liveActive) { liveActive = false; watchdogStop(); }   // the progress watchdog belongs to live runs only
  emitMemory("after_command");
}

#endif /* AURALIS_DIAGNOSTIC_FIRMWARE_H */
