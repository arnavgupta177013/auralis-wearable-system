/*
  Auralis - stress model D on the ESP32-C3 / ESP32 (perfboard / breadboard prototype: MAX30100 PPG, ADS1115 EDA)
  STRESS DETECTION ONLY (WESAD lab stressor). Not panic or anxiety detection, not a medical device.
  The model is validated on WESAD wrist data only; on this prototype it is UNVALIDATED.

  Boards and pins: board_config.h (the only place GPIO numbers are defined).
    Seeed Studio XIAO ESP32-C3 (perfboard prototype, primary target): pin profile "compile_test" until the
      perfboard wiring is confirmed - I2C on the board-default D4/D5 (GPIO6/7), alert / haptic output DISABLED.
    Generic ESP32 DevKit (breadboard schematic v0.3, legacy): I2C SDA 21 / SCL 22, alert LED GPIO25.
  I2C devices (one bus):
    MAX30100 pulse board  0x57, part ID 0x11          + 2.2k pull-ups to 3V3 (breadboard R5/R6)
    MPU6500 (GY-521)      0x68, ID 0x70               motion: calibration check + diagnostics only
    ADS1115 16-bit ADC    0x48-0x4B, found automatically
      AIN0: EDA     3V3 -- 330k -- AIN0 -- electrode A ~ skin ~ electrode B -- GND
      AIN1: TEMP    3V3 -- 10k (1 %) -- AIN1 -- NTC 10k -- GND       (printed only; not a model input)
      AIN3: SUPPLY  wired straight to 3V3 (ratiometric reference for both dividers)
  Interrupt lines are not used (the MAX30100 FIFO and the MPU6500 are polled).
  The planned custom PCB uses a MAX30102: it needs its own FIFO driver feeding ppg_frontend.h, and renewed sampling,
  signal-quality, feature-parity and physical validation. Not implemented here.

  No external libraries: MAX30100, ADS1115 and MPU6500 are read with plain Wire calls. (MAX30100lib is no longer
  used: its FIFO read stalls permanently once the FIFO is full, and it hides the overflow counter.)

  This sketch is only hardware glue. All decisions are made by portable, host-tested C headers:
    max30100_fifo.h        register map, configuration bytes, FIFO pointer / overflow arithmetic
    ppg_frontend.h         sample clock (host timestamps), validity, polarity, resampling to the 64 Hz grid, G1 ring
    eda_frontend.h         ADS1115 frame -> one 4 Hz EDA sample in uS, integrity checks
    inference_pipeline.h   warm-up, calibration validity, window gating with reason codes, alert policy
    auralis_features.h     C port of src/stream_ref.py (unchanged feature arithmetic)
    stress_lr_D_w30.h      model D, copied unchanged from software/ml-models/wesad_edge_model/models/
    signal_quality_checks.h, inference_status.h, analog_front_end.h, dsp_consts.h
  Host tests: software/ml-models/wesad_edge_model/tests/test_embedded_pipeline.py (synthetic + real-WESAD replay).

  After power-on (Serial Monitor 115200):
    1. ZERO, 3 s: keep the EDA electrodes OFF the skin and apart (measures the circuit's offset; subtracted later).
    2. Put the EDA electrodes on and a fingertip on the pulse sensor.
    3. 60 s of valid EDA (filter warm-up), then 5 min CALIBRATION: sit still, relaxed, no talking (the alert LED, if
       configured, blinks). A rejected calibration is repeated automatically (reason printed).
    4. RUNNING: one line every 5 s with the window status and reasons. Alert LED (if configured) on = ACTIVE alert
       (valid windows only).
  Serial commands:  c = recalibrate   z = redo the zero step (restarts the pipeline)   v = toggle CSV output

  Two builds of this one sketch (firmware/esp32/tools/firmware_build.py; see README.md in this folder):
    normal       (default)                     the behaviour above
    diagnostic   (-DAURALIS_DIAGNOSTIC_BUILD=1)  verification, benchmark and sensor-diagnostic menu
                                                (diagnostic_firmware.h, device_verification.h). The alert pin, if
                                                any, is held LOW at compile time: no actuator can switch on in this
                                                build.
  Both builds use the same production headers; the diagnostic code is not compiled into the normal build.

  IMPORTANT: no prototype recordings may be used as study data before IEC approval. Do not flash without approval.
*/

#include <Wire.h>
#include "esp_timer.h"
#include "esp_system.h"
#include "board_config.h"
#include "firmware_identity.h"
#include "max30100_fifo.h"
#include "ppg_frontend.h"
#include "eda_frontend.h"
#include "acquisition_schedule.h"
#include "inference_pipeline.h"

#if AURALIS_DIAGNOSTIC_BUILD
#define DIAG(x) x
#else
#define DIAG(x)
#endif

// ------------------------------------------------------------------ pins and settings
const int PIN_SDA = AURALIS_PIN_SDA, PIN_SCL = AURALIS_PIN_SCL;   // board_config.h
const int PIN_ALERT = AURALIS_PIN_ALERT;                            // < 0: no actuator configured (disabled)
const uint8_t PPG_SR = MAX30100_SR_100, PPG_PW = MAX30100_PW_1600US;   // 100 sps, 16-bit
const uint8_t PPG_IR_PA = 0x8;                                         // 27.1 mA (data sheet LED current table)
const uint32_t PPG_POLL_US = 20000;                                    // FIFO (16 samples = 160 ms) polled every 20 ms
const uint32_t PPG_SILENCE_REINIT_US = 2000000;                        // no new sample for 2 s: re-initialise
// Analog front end (ADS1115): schematic values. Measure the actual resistors and enter them for best accuracy.
const float R_EDA_OHM       = 330000.0f;
const float R_NTC_FIXED_OHM = 10000.0f;
const float NTC_R0_OHM      = 10000.0f;
const float NTC_T0_C        = 25.0f;
const float NTC_BETA_K      = 3950.0f;    // NOT stated by the seller: calibrate against a reference thermometer
const float TEMP_OFFSET_C   = 0.0f;
const int64_t EDA_TICK_US   = 250000;     // 4 Hz, on the same host clock as the PPG grid (250000 = 16 x 15625)

// ------------------------------------------------------------------ state
static inference_pipeline IP;
static ppg_frontend PPG;
static ppg_fe_config ppgCfg;
static eda_fe_config edaCfg;
static eda_frame frame;
static auralis_inference_status st;
enum SketchPhase { ZEROING, PIPELINE };
SketchPhase sketchPhase = ZEROING;
int64_t phaseStartUs = 0;
bool csvOut = false, mpuOk = false;
unsigned long i2cErrorsPpg = 0, i2cErrorsAds = 0, ppgReinits = 0;
unsigned long edaTicksMissed = 0, edaTicksSkipped = 0;     // EDA periods without a frame (loop stalls), dropped periods
static eda_tick_clock edaClock;

// The only path to the alert actuator. The diagnostic build holds it off unconditionally; without a configured
// (confirmed) pin nothing is driven at all.
static inline void setAlertOutput(bool on) {
#if AURALIS_PIN_ALERT < 0
  (void)on;
#elif AURALIS_DIAGNOSTIC_BUILD
  (void)on;
  digitalWrite(PIN_ALERT, LOW);
#else
  digitalWrite(PIN_ALERT, on ? HIGH : LOW);
#endif
}

// First statement of setup() in both builds: the actuator pin (if any) becomes an output driven LOW. Until then the
// pin is a high-impedance input, so the actuator driver needs its own pull-down (electrical assumption).
static inline void alertOutputInit() {
#if AURALIS_PIN_ALERT >= 0
  digitalWrite(PIN_ALERT, LOW);
  pinMode(PIN_ALERT, OUTPUT);
  digitalWrite(PIN_ALERT, LOW);
#endif
}

#if AURALIS_DIAGNOSTIC_BUILD   // hooks implemented in diagnostic_firmware.h (live measurements, telemetry)
void diagOnPpgPoll(int64_t now, int available, const uint32_t *raw, int n, uint32_t durUs);
void diagOnEdaFrame(const eda_frame &f, const eda_sample &s, int64_t tick);
void diagOnWindow(const auralis_inference_status &s, uint32_t pushUs);
void diagOnLoop(uint32_t loopUs, int ticks, int64_t skipped);
void diagSetup();
void diagLoop();
#endif

// ------------------------------------------------------------------ I2C helpers
bool regWrite8(uint8_t addr, uint8_t reg, uint8_t v) {
  Wire.beginTransmission(addr); Wire.write(reg); Wire.write(v); return Wire.endTransmission() == 0;
}
int regRead(uint8_t addr, uint8_t reg, uint8_t *b, uint8_t n) {
  Wire.beginTransmission(addr); Wire.write(reg);
  if (Wire.endTransmission(false) != 0) return 0;
  if (Wire.requestFrom(addr, n) != n) return 0;
  for (uint8_t k = 0; k < n; k++) b[k] = Wire.read();
  return n;
}

// ------------------------------------------------------------------ MAX30100 (register level)
bool ppgInit() {
  uint8_t id = 0;
  if (regRead(MAX30100_I2C_ADDR, MAX30100_REG_PART_ID, &id, 1) != 1 || id != MAX30100_PART_ID_VALUE) return false;
  // Data sheet: the RESET bit returns to 0 by itself when the reset sequence is complete. An incomplete reset is a
  // failure (the caller retries), not a silent success.
  if (!regWrite8(MAX30100_I2C_ADDR, MAX30100_REG_MODE, MAX30100_MODE_RESET)) return false;
  bool resetDone = false;
  for (int k = 0; k < 20 && !resetDone; k++) {
    uint8_t m = 0xFF; delay(2);
    resetDone = regRead(MAX30100_I2C_ADDR, MAX30100_REG_MODE, &m, 1) == 1 && !(m & MAX30100_MODE_RESET);
  }
  if (!resetDone) return false;
  // FIFO_WR_PTR can only be written while MODE[2:0] is nonzero, so the pointers are cleared (as the data sheet
  // recommends before a new conversion) right after HR mode is set, well before the first 10 ms conversion ends.
  return regWrite8(MAX30100_I2C_ADDR, MAX30100_REG_INT_ENABLE, 0x00)
      && regWrite8(MAX30100_I2C_ADDR, MAX30100_REG_SPO2_CONFIG, max30100_spo2_config(1, PPG_SR, PPG_PW))
      && regWrite8(MAX30100_I2C_ADDR, MAX30100_REG_LED_CONFIG, max30100_led_config(0x0, PPG_IR_PA))
      && regWrite8(MAX30100_I2C_ADDR, MAX30100_REG_MODE, MAX30100_MODE_HR_ONLY)
      && regWrite8(MAX30100_I2C_ADDR, MAX30100_REG_FIFO_WR_PTR, 0)
      && regWrite8(MAX30100_I2C_ADDR, MAX30100_REG_OVF_COUNTER, 0)
      && regWrite8(MAX30100_I2C_ADDR, MAX30100_REG_FIFO_RD_PTR, 0);
}

int64_t ppgLastPollUs = 0, ppgLastSampleUs = 0;
uint32_t ppgRaw[MAX30100_FIFO_DEPTH];
ppg_out_sample ppgOut[PPG_FE_MAX_OUT_PER_BURST];

void ppgService(int64_t now) {
  if (now - ppgLastPollUs < (int64_t)PPG_POLL_US) return;
  ppgLastPollUs = now;
  uint8_t p[3];
  if (regRead(MAX30100_I2C_ADDR, MAX30100_REG_FIFO_WR_PTR, p, 3) != 3) { i2cErrorsPpg++; return; }   // WR, OVF, RD
  int64_t tRead = esp_timer_get_time();                                // samples counted at this instant
  max30100_fifo_status fs = max30100_fifo_decode(p[0], p[1], p[2]);
  int n = 0;
  if (fs.available > 0) {
    uint8_t b[4 * MAX30100_FIFO_DEPTH];
    if (regRead(MAX30100_I2C_ADDR, MAX30100_REG_FIFO_DATA, b, (uint8_t)(4 * fs.available)) != 4 * fs.available) {
      i2cErrorsPpg++;
      ppg_fe_note_config_change(&PPG, tRead);                          // samples lost on the bus: discontinuity
      return;
    }
    for (int i = 0; i < fs.available; i++) ppgRaw[i] = max30100_decode_ir(b + 4 * i);
    n = fs.available;
    ppgLastSampleUs = tRead;
  }
  int m = ppg_fe_push_burst(&PPG, ppgRaw, n, fs.lost, fs.lost_unknown, tRead, ppgOut, PPG_FE_MAX_OUT_PER_BURST);
  for (int i = 0; i < m; i++) ip_push_bvp(&IP, &ppgOut[i]);
  DIAG(diagOnPpgPoll(now, fs.available, ppgRaw, n, (uint32_t)(esp_timer_get_time() - now)));
  if (now - ppgLastSampleUs > (int64_t)PPG_SILENCE_REINIT_US) {         // sensor silent: re-initialise
    ppgReinits++;
    Serial.println("MAX30100: no samples for 2 s - re-initialising (check SDA/SCL wires and R5/R6 pull-ups)");
    if (!ppgInit()) Serial.println("MAX30100 NOT FOUND on I2C");
    ppg_fe_note_config_change(&PPG, now);
    ppgLastSampleUs = now;
  }
}

// ------------------------------------------------------------------ ADS1115: EDA frames, temperature, supply
// One single-shot conversion at a time (128 SPS, ~7.8 ms), never blocking the loop. Within each 250 ms frame the
// supply (AIN3) is converted once, the thermistor (AIN1) once a second and the EDA node (AIN0) the rest of the time
// (~25 conversions): their mean is a 250 ms boxcar (12.5 cycles of 50 Hz hum).
uint8_t adsAddr = 0;
bool adsBusy = false, needSupply = true, needTemp = true;
int adsCh = 0; int64_t adsT = 0;
float supplyV = NAN, tempC = NAN;
uint32_t frameCount = 0;

bool adsWrite16(uint8_t reg, uint16_t v) {
  Wire.beginTransmission(adsAddr); Wire.write(reg); Wire.write(v >> 8); Wire.write(v & 0xFF);
  return Wire.endTransmission() == 0;
}
bool adsFind() {
  for (uint8_t a = 0x48; a <= 0x4B; a++) { Wire.beginTransmission(a); if (Wire.endTransmission() == 0) { adsAddr = a; return true; } }
  return false;
}
void adsStart(int ch) {
  adsCh = ch;
  if (adsWrite16(0x01, afe_ads_config(ch))) { adsBusy = true; adsT = esp_timer_get_time(); }
  else { i2cErrorsAds++; eda_frame_add_error(&frame); }
}
void adsService(int64_t now) {
  if (!adsAddr) return;
  if (adsBusy) {
    if (now - adsT < 9000) return;                    // 128 SPS conversion = 7.8 ms
    adsBusy = false;
    uint8_t b[2];
    if (regRead(adsAddr, 0x00, b, 2) != 2) { i2cErrorsAds++; eda_frame_add_error(&frame); }
    else {
      int16_t code = (int16_t)((b[0] << 8) | b[1]);
      if (adsCh == 0) eda_frame_add_node_code(&frame, code);
      else if (adsCh == 3) { eda_frame_add_supply_code(&frame, code); supplyV = code * AFE_ADS_LSB_V; needSupply = false; }
      else if (adsCh == 1) {
        float r = afe_ntc_ohm(code * AFE_ADS_LSB_V, supplyV, R_NTC_FIXED_OHM);
        tempC = afe_ntc_celsius(r, NTC_R0_OHM, NTC_BETA_K, NTC_T0_C) + TEMP_OFFSET_C;
        needTemp = false;
      }
    }
  }
  adsStart(needSupply ? 3 : (needTemp && !isnan(supplyV)) ? 1 : 0);
}
eda_sample edaFrameEnd(int64_t tick) {
  eda_sample s = eda_frame_finish(&frame, &edaCfg);
  DIAG(diagOnEdaFrame(frame, s, tick));
  (void)tick;
  eda_frame_reset(&frame);
  needSupply = true;                                  // fresh supply reading every frame
  if (++frameCount % 4 == 0) needTemp = true;         // temperature once a second
  return s;
}

// ------------------------------------------------------------------ MPU6500 (direct registers)
const uint8_t MPU_ADDR = 0x68;
int64_t tImu = 0;
bool mpuInit() {
  uint8_t id = 0; if (regRead(MPU_ADDR, 0x75, &id, 1) != 1 || id == 0 || id == 0xFF) return false;
  regWrite8(MPU_ADDR, 0x6B, 0x80); delay(100); regWrite8(MPU_ADDR, 0x6B, 0x01); delay(50);
  regWrite8(MPU_ADDR, 0x1A, 0x04); regWrite8(MPU_ADDR, 0x1C, 0x08); if (id != 0x68) regWrite8(MPU_ADDR, 0x1D, 0x04);
  Serial.printf("Motion sensor OK (chip ID 0x%02X)\n", id); return true;
}
void sampleMotion() {
  uint8_t b[6]; if (regRead(MPU_ADDR, 0x3B, b, 6) != 6) return;
  float x = (int16_t)(b[0] << 8 | b[1]) / 8192.0f, y = (int16_t)(b[2] << 8 | b[3]) / 8192.0f, z = (int16_t)(b[4] << 8 | b[5]) / 8192.0f;
  ip_push_motion(&IP, sqrtf(x * x + y * y + z * z));                  // +-4 g range: 8192 LSB/g
}

// ------------------------------------------------------------------ pipeline start and reporting
void startPipeline() {
  ip_config c; ip_default_config(&c); c.imu_present = mpuOk;
  ip_init(&IP, &c);
}

void printReasons(uint32_t r) {
  bool first = true;
  for (int i = 0; i < AURALIS_R_COUNT; i++)
    if (r & (1u << i)) { Serial.print(first ? "" : ","); Serial.print(AURALIS_REASON_NAMES[i]); first = false; }
  if (first) Serial.print("-");
}

const char *phaseName(auralis_phase p) {
  return p == AURALIS_PHASE_WAIT_SIGNAL ? "WAIT" : p == AURALIS_PHASE_WARMUP ? "WARM" : p == AURALIS_PHASE_CALIBRATING ? "CAL " : "RUN ";
}

void report(const auralis_inference_status &s) {
  static auralis_cal_state lastCal = AURALIS_CAL_NONE;
  if (s.cal_state != lastCal) {
    if (s.cal_state == AURALIS_CAL_VALID)
      Serial.printf("Calibration accepted: sigma_lp_cal %.6g, sigma_ph_cal %.6g uS (flags 0x%lX)\n", IP.fe.sigma_lp_cal,
                    IP.fe.sigma_ph_cal, (unsigned long)s.cal_result);
    else if (s.cal_state == AURALIS_CAL_REJECTED)
      Serial.printf("Calibration REJECTED (flags 0x%lX): check contact, sit still; repeating.\n", (unsigned long)s.cal_result);
    lastCal = s.cal_state;
  }
  if (csvOut) {
    Serial.printf("%.2f,%d,%d,%d,0x%lX,%.2f,%.5f,%.0f,%.4f,%d,%d,%d,%d,%.3f,%d,%.4f,%.4f,%.4f,%.3f,%.2f,%lu,%lu,%lu,%lu,%lu\n",
                  s.window_end_us * 1e-6, (int)s.phase, (int)s.cal_state, (int)s.inference, (unsigned long)s.reasons,
                  s.hr_mean_bpm, s.eda_slope_rel, s.scr_count_rel, s.logit, s.window_alert, s.smoothed_alert,
                  (int)s.alert_state, s.actuator_on, s.ppg_quality, s.n_beats, s.eda_mean_us, s.eda_range_us, s.motion_sd_g,
                  s.ppg_rate_hz, tempC, PPG.diag.contact_invalid_samples, PPG.diag.overflow_events, PPG.diag.timing_resyncs,
                  s.diag.eda_invalid_samples, i2cErrorsPpg + i2cErrorsAds);
    return;
  }
  const char *inf = s.inference == AURALIS_INFERENCE_VALID ? "VALID   " : s.inference == AURALIS_INFERENCE_WITHHELD ? "WITHHELD" : "NOTREADY";
  const char *al = s.alert_state == AURALIS_ALERT_ACTIVE ? "ACTIVE" : s.alert_state == AURALIS_ALERT_SUSPENDED_SIGNAL_LOSS ? "SUSPENDED" : "none";
  Serial.printf("[%s] t=%5.0f %s HR %5.1f slope %7.4f SCR %2.0f z %6.3f | win %d sm %d alert %s | EDA %.3f uS | %.1f sps | %.2f C | ",
                phaseName(s.phase), s.window_end_us * 1e-6, inf, s.hr_mean_bpm, s.eda_slope_rel, s.scr_count_rel, s.logit,
                s.window_alert, s.smoothed_alert, al, s.eda_mean_us, s.ppg_rate_hz, tempC);
  printReasons(s.reasons);
  Serial.println();
}

// ------------------------------------------------------------------ identity (both builds)
const char *resetReasonName(esp_reset_reason_t r) {
  switch (r) {
    case ESP_RST_POWERON: return "power_on";     case ESP_RST_EXT: return "external_pin";
    case ESP_RST_SW: return "software";          case ESP_RST_PANIC: return "panic";
    case ESP_RST_INT_WDT: return "interrupt_wdt"; case ESP_RST_TASK_WDT: return "task_wdt";
    case ESP_RST_WDT: return "other_wdt";        case ESP_RST_DEEPSLEEP: return "deep_sleep";
    case ESP_RST_BROWNOUT: return "brownout";    case ESP_RST_SDIO: return "sdio";
    default: return "unknown";
  }
}

void printIdentity() {
  Serial.printf("Firmware %s %s, %s build, source digest %08lx (0 = not built with firmware_build.py), model %s/%s "
                "digest %08lx, reset reason %s\n", AURALIS_FIRMWARE_NAME, AURALIS_FIRMWARE_VERSION,
                AURALIS_DIAGNOSTIC_BUILD ? "DIAGNOSTIC" : "normal", (unsigned long)AURALIS_SOURCE_DIGEST,
                AURALIS_MODEL_CONFIG, AURALIS_FEATURE_SPEC_VERSION, (unsigned long)auralis_model_digest(),
                resetReasonName(esp_reset_reason()));
  Serial.printf("Board %s, pin profile %s (%s): SDA GPIO%d, SCL GPIO%d, alert output %s\n", AURALIS_BOARD_ID,
                AURALIS_PIN_PROFILE, AURALIS_PINS_CONFIRMED ? "wiring confirmed" : "wiring NOT confirmed",
                PIN_SDA, PIN_SCL, PIN_ALERT < 0 ? "DISABLED" : (AURALIS_DIAGNOSTIC_BUILD ? "held LOW" : "enabled"));
}

// ------------------------------------------------------------------ sensors (both builds)
// Returns false, after printing why, when a required sensor (MAX30100, ADS1115) is missing.
bool sensorsInit() {
  Wire.begin(PIN_SDA, PIN_SCL);
  Wire.setClock(400000);
  mpuOk = mpuInit();
  if (!mpuOk) Serial.println("Motion sensor not found: calibration motion check disabled (warning flag set).");
  if (!ppgInit()) { Serial.println("MAX30100 NOT FOUND (part ID 0x11 at 0x57) - check SDA/SCL, R5/R6 pull-ups."); return false; }
  ppg_fe_default_config(&ppgCfg);
  ppgCfg.nominal_rate_hz = max30100_sample_rate_hz(PPG_SR);
  ppgCfg.full_scale_code = max30100_full_scale_code(PPG_PW);
  ppg_fe_init(&PPG, &ppgCfg);
  ppgLastSampleUs = esp_timer_get_time();
  Serial.println("MAX30100 OK: IR only, 100 sps nominal (rate measured), 16 bit, resampled to the 64 Hz grid");
  if (!adsFind()) { Serial.println("ADS1115 NOT FOUND (0x48-0x4B) - check its VDD/GND/SDA/SCL."); return false; }
  Serial.printf("ADS1115 OK at 0x%02X: AIN0 EDA, AIN1 temperature, AIN3 supply\n", adsAddr);
  eda_fe_default_config(&edaCfg);
  edaCfg.r_series_ohm = R_EDA_OHM;
  eda_frame_reset(&frame);
  return true;
}

// ------------------------------------------------------------------ pipeline step (both builds)
float zeroSum = 0; uint32_t zeroN = 0;

void startZero(int64_t now) {
  zeroSum = 0; zeroN = 0; sketchPhase = ZEROING; phaseStartUs = now; startPipeline();
  Serial.println("\n[1/4] ZERO: keep the EDA electrodes OFF the skin and apart (3 s)...");
}

void handleCommand(char c, int64_t now) {
  if (c == 'c') { ip_request_recalibration(&IP); Serial.println("Recalibration requested."); }
  if (c == 'z') startZero(now);
  if (c == 'v') { csvOut = !csvOut; Serial.printf("CSV output %s\n", csvOut ? "on" : "off");
                  if (csvOut) Serial.println("t_s,phase,cal_state,inference,reasons,hr_mean,eda_slope_rel,scr_count_rel,logit,"
                                             "window_alert,smoothed_alert,alert_state,actuator,ppg_quality,n_beats,eda_mean_uS,"
                                             "eda_range_uS,motion_sd_g,ppg_rate_hz,temp_C,ppg_contact_invalid,ppg_overflows,"
                                             "ppg_timing_resyncs,eda_invalid,i2c_errors"); }
}

// One EDA sample into the pipeline; a completed window is reported and drives the actuator.
void pushEdaSample(const eda_sample *e, int64_t t, const ip_ppg_status *ps) {
  DIAG(int64_t t0 = esp_timer_get_time());
  if (ip_push_eda(&IP, e, t, ps, &st)) {
    DIAG(uint32_t pushUs = (uint32_t)(esp_timer_get_time() - t0));
    report(st);
    setAlertOutput(st.actuator_on);
    DIAG(diagOnWindow(st, pushUs));
  }
}

void pipelineStep(bool readCommands) {
  int64_t now = esp_timer_get_time();
  ppgService(now);
  if (mpuOk && now - tImu >= 20000) { tImu = now; sampleMotion(); }
  adsService(now);
  if (readCommands && Serial.available()) handleCommand(Serial.read(), now);

  // ---- EDA ticks: every 250 ms on the host clock (acquisition_schedule.h). After a loop stall the frame that was
  //      being accumulated comes first, then one invalid sample per missed period, in time order (at most 40).
  int64_t tick = 0, skipped = 0;
  int nTicks = eda_tick_poll(&edaClock, now, 41, &tick, &skipped);
  if (nTicks == 0) return;
  edaTicksMissed += (unsigned long)(nTicks - 1); edaTicksSkipped += (unsigned long)skipped;
  eda_sample s = edaFrameEnd(tick);

  if (sketchPhase == ZEROING) {
    if (now - phaseStartUs >= 500000 && isfinite(s.raw_us)) { zeroSum += s.raw_us; zeroN++; }   // skip the first 0.5 s
    if (now - phaseStartUs < 3500000) return;
    edaCfg.zero_us = zeroN ? zeroSum / zeroN : 0.0f;
    Serial.printf("Zero: %.3f uS with nothing connected (subtracted from all EDA). Supply %.3f V.\n", edaCfg.zero_us, supplyV);
    if (edaCfg.zero_us > 1.0f) Serial.println("  WARNING: high zero. Were the electrodes touching skin or each other? Send 'z' to redo.");
    Serial.println("[2/4] Put the EDA electrodes on the skin and a fingertip on the pulse sensor.");
    sketchPhase = PIPELINE;
    return;
  }

  ip_ppg_status ps; ip_ppg_status_from_frontend(&PPG, &ps);
  auralis_phase before = IP.phase;
  pushEdaSample(&s, tick, &ps);
  for (int k = 1; k < nTicks; k++) {
    eda_sample bad; bad.conductance_us = NAN; bad.raw_us = NAN; bad.invalid = EDA_INVALID_FEW_CONVERSIONS;
    pushEdaSample(&bad, tick + (int64_t)k * EDA_TICK_US, &ps);
  }
  if (IP.phase != before) {
    if (IP.phase == AURALIS_PHASE_WARMUP && before == AURALIS_PHASE_WAIT_SIGNAL) Serial.println("[3/4] EDA contact: 60 s warm-up, sit still.");
    if (IP.phase == AURALIS_PHASE_CALIBRATING) Serial.println("[3/4] CALIBRATION 300 s: sit still and relaxed, hand still, no talking.");
    if (IP.phase == AURALIS_PHASE_RUNNING)
      Serial.println(PIN_ALERT < 0 ? "[4/4] RUNNING. Alert output disabled (no alert pin configured)."
                                   : "[4/4] RUNNING. LED on = ACTIVE alert (valid windows only).");
    if (IP.phase == AURALIS_PHASE_WARMUP && before == AURALIS_PHASE_CALIBRATING) Serial.println("Calibration interrupted or rejected: back to warm-up.");
  }
  int64_t last = tick + (int64_t)(nTicks - 1) * EDA_TICK_US;
  if (IP.phase == AURALIS_PHASE_CALIBRATING) setAlertOutput(((last / EDA_TICK_US) % 8) == 0);   // blink every 2 s
  else if (IP.phase != AURALIS_PHASE_RUNNING) setAlertOutput(false);
  DIAG(diagOnLoop((uint32_t)(esp_timer_get_time() - now), nTicks, skipped));
}

// ------------------------------------------------------------------ setup / loop
void setup() {
  alertOutputInit();
#if AURALIS_DIAGNOSTIC_BUILD
  diagSetup();
#else
  Serial.begin(115200);
#if ARDUINO_USB_CDC_ON_BOOT
  // Serial is the native USB CDC port (XIAO ESP32-C3). Never block acquisition on it: with no terminal, or one that
  // stops reading, output is dropped instead of stalling loop() for up to the 100 ms default timeout per write.
  Serial.setTxTimeoutMs(0);
#endif
  delay(300);
  Serial.println("\nAuralis model D (stress detection; UNVALIDATED on this prototype)");
  printIdentity();
  if (!sensorsInit()) { Serial.println("Halting."); while (true) delay(1000); }
  eda_tick_reset(&edaClock, EDA_TICK_US);
  startPipeline();
  sketchPhase = ZEROING; phaseStartUs = esp_timer_get_time();
  Serial.println("\n[1/4] ZERO: keep the EDA electrodes OFF the skin and apart (3 s)...");
#endif
}

void loop() {
#if AURALIS_DIAGNOSTIC_BUILD
  diagLoop();
#else
  pipelineStep(true);
#endif
}

#if AURALIS_DIAGNOSTIC_BUILD
#include "diagnostic_firmware.h"
#endif
