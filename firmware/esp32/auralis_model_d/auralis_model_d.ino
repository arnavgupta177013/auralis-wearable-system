/*
  Auralis - stress model D on the ESP32-C3 / ESP32 (perfboard / breadboard prototype: MAX30100 PPG, ADS1115 EDA)
  STRESS DETECTION ONLY (WESAD lab stressor). Not panic or anxiety detection, not a medical device.
  The model is validated on WESAD wrist data only; on this prototype it is UNVALIDATED.

  Boards and pins: board_config.h (the only place GPIO numbers are defined).
    Generic Seeed Studio XIAO ESP32-C3: pin profile "compile_test" - I2C on the board-default D4/D5 (GPIO6/7),
      alert / haptic output DISABLED.
    Generic ESP32 DevKit (breadboard schematic v0.3, legacy): I2C SDA 21 / SCL 22, alert LED GPIO25.
    XIAO ESP32-C3 perfboard P4 as built (AURALIS_HW_P4_AS_BUILT=1, primary target, PROVISIONAL): I2C on GPIO5 /
      GPIO10, switched wrist EDA (eda_excitation.h), USB interlock (power_safety.h; NO battery divider, so the
      battery-only condition is never confirmed), status LED GPIO2, event button, PWM haptic motor. No finger EDA.
      Every output stays unconfigured until its confirmation flag in board_config.h is set; the default build drives
      no GPIO and never leaves the power-interlock hold. Integration documents:
      documentation/system-architecture/perfboard-p4-as-built-hardware-reconciliation.md and
      documentation/system-architecture/perfboard-p4-hardware-integration.md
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
    actuator_output.h      fail-closed actuator output (HIGH only with an armed off-timer)
    inference_pipeline.h   warm-up, calibration validity, window gating with reason codes, alert policy
    auralis_features.h     C port of src/stream_ref.py (unchanged feature arithmetic)
    stress_lr_D_w30.h      model D, copied unchanged from software/ml-models/wesad_edge_model/models/
    signal_quality_checks.h, inference_status.h, analog_front_end.h, dsp_consts.h
  Host tests: software/ml-models/wesad_edge_model/tests/test_embedded_pipeline.py (synthetic + real-WESAD replay).

  After power-on (Serial Monitor 115200):
    1. ZERO, 3 s: keep the EDA electrodes OFF the skin and apart (measures the circuit's offset; subtracted later).
    2. Put the EDA electrodes on and a fingertip on the pulse sensor.
    3. 60 s of valid EDA (filter warm-up), then 5 min CALIBRATION: sit still, relaxed, no talking. A rejected
       calibration is repeated automatically (reason printed). The actuator stays off during calibration.
    4. RUNNING: one line every 5 s with the window status, reasons, reliability state and alert state.
  Reliability layer (reliability_manager.h, alert_manager.h, progress_watchdog.h; design document
  documentation/system-architecture/embedded-reliability-and-alert-management.md): a reliability state machine
  decides when inference results may drive an alert (monitoring_ready only); a downstream alert manager applies
  fresh-evidence, cool-down, rate-limit, dismissal and a bounded output pattern; the actuator is driven only when the
  board configuration confirms it (AURALIS_ACTUATOR_ENABLED, off by default on both boards) and an esp_timer
  off-timer caps every activation; missing or failing sensors are retried with bounded back-off instead of halting;
  a task-watchdog user is fed only while acquisition makes progress; repeated abnormal resets latch a fault that
  inhibits alerts until cleared. A STATUS line is printed on every state change.
  Serial commands:  c = recalibrate   z = redo the zero step (restarts the pipeline)   d = dismiss the active alert
                    s = status        L = clear a latched fault                         v = toggle CSV output
                    BLE builds only:  b = open the 120 s pairing window   B = remove all bonds   n = BLE status

  BLE (optional, firmware_build.py --ble; AURALIS_BLE_ENABLED=1): peripheral with one versioned GATT service
  (ble_protocol.h wire format, ble_records.h record mapping, ble_link.h session / security / scheduling,
  ble_transport_esp32.h Bluedroid glue). It only transmits copies of the records this sketch already produces and
  accepts read-only queries; it never drives an output, never feeds the watchdog and is not needed for safe local
  operation. Specification: documentation/system-architecture/ble-communication-protocol.md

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
#include "esp_attr.h"
#include "esp_task_wdt.h"
#include "sdkconfig.h"
#include "board_config.h"
#include "firmware_identity.h"
#include "max30100_fifo.h"
#include "ppg_frontend.h"
#include "eda_frontend.h"
#include "acquisition_schedule.h"
#include "inference_pipeline.h"
#include "reliability_manager.h"
#include "alert_manager.h"
#include "actuator_output.h"
#include "progress_watchdog.h"
#include "eda_excitation.h"
#include "power_safety.h"
#include "status_indicator.h"
#include "event_button.h"
#include "motion_sensor.h"
#include "ble_protocol.h"
#if AURALIS_BLE_ENABLED
#include "ble_transport_esp32.h"
#define BLE_ONLY(x) x
#else
#define BLE_ONLY(x)
#endif
// USB bench link (serial_link_esp32.h): a second, wired transport of the same link layer, for bench tests of the data
// path with the diagnostic build's bench-only configuration. Off unless AURALIS_SERIAL_LINK=1.
#ifndef AURALIS_SERIAL_LINK
#define AURALIS_SERIAL_LINK 0
#endif
#if AURALIS_SERIAL_LINK
#if !AURALIS_BLE_ENABLED
#error "AURALIS_SERIAL_LINK needs the link layer: build with --ble (AURALIS_BLE_ENABLED=1)"
#endif
#if !(defined(AURALIS_DIAGNOSTIC_BUILD) && AURALIS_DIAGNOSTIC_BUILD)
#error "AURALIS_SERIAL_LINK (USB bench link) is for the diagnostic build only"
#endif
#include "serial_link_esp32.h"
#define SER_ONLY(x) x
#else
#define SER_ONLY(x)
#endif
#if AURALIS_P4_FAMILY
#include "driver/gpio.h"
#include "driver/ledc.h"
#include "esp_rom_gpio.h"
#include "soc/gpio_sig_map.h"
#include "soc/ledc_periph.h"
#endif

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
#if AURALIS_EDA_SWITCHED
// P4 perfboard, series-sense wrist channel (eda_frontend.h): EXC -- R3 -- skin -- node (AIN0) -- R4 -- RET.
// Nominal values from the assembly manual; replace them by the EFFECTIVE values of the known-resistor bench
// calibration (R4 effective includes the ADS1115 input loading, which the zero step cannot see).
const float R_EDA_OHM       = EDA_P4_R_SENSE_OHM;   // R4 330 kOhm, node to RET
const float R_EDA_EXC_OHM   = EDA_P4_R_EXC_OHM;     // R3 100 kOhm, EXC to electrode E1
#else
const float R_EDA_OHM       = 330000.0f;    // fixed divider (DevKit breadboard v0.3): 3V3 -- 330k -- node
const float R_EDA_EXC_OHM   = 0.0f;         // fixed divider: no excitation resistor
#endif
// Battery divider of a board that has one (VBAT -- R_top -- ADC pin -- R_bottom -- GND), nominal 200k / 200k: measure
// and enter. The as-built perfboard has NO divider (AURALIS_PIN_VBAT is -1): no ADC pin is ever configured or sampled.
const float VBAT_R_TOP_OHM = 200000.0f, VBAT_R_BOTTOM_OHM = 200000.0f;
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
enum SketchPhase { ZEROING, PIPELINE, POWER_HOLD };   // POWER_HOLD: P4 interlock (no excitation, no inference)
SketchPhase sketchPhase = ZEROING;
#if AURALIS_EDA_SWITCHED
// Bounded zero step (P4): after ZERO_MAX_REJECTS consecutive rejected zero steps the wrist excitation is released (all
// electrode pins high-impedance) and the device stays in the startup state until an explicit 'z'. It never retries
// indefinitely with the electrodes excited. Only 'z' (or a reset) clears the hold; a power-interlock restart does not.
const uint8_t ZERO_MAX_REJECTS = 3;
uint8_t zeroRejects = 0;
bool zeroHeld = false;
[[maybe_unused]] static void clearZeroHold() { zeroRejects = 0; zeroHeld = false; }
#endif
int64_t phaseStartUs = 0;
bool csvOut = false, mpuOk = false;
unsigned long i2cErrorsPpg = 0, i2cErrorsAds = 0, ppgReinits = 0;
unsigned long edaTicksMissed = 0, edaTicksSkipped = 0;     // EDA periods without a frame (loop stalls), dropped periods
static eda_tick_clock edaClock;

// Reliability layer (reliability_manager.h, alert_manager.h, progress_watchdog.h; design document
// documentation/system-architecture/embedded-reliability-and-alert-management.md). The pipeline above is unchanged;
// these managers only observe it and decide whether the actuator may be driven.
static reliability_manager REL;
static alert_manager AM;
static progress_watchdog PW;
RTC_NOINIT_ATTR static rel_reset_record resetRecord;      // survives software / watchdog / panic / brownout resets
static esp_reset_reason_t bootReason = ESP_RST_UNKNOWN;
static esp_task_wdt_user_handle_t wdtUser = NULL;
static bool wdtSubscribed = false, resetCountCleared = false;
uint32_t edaEmptyFrames = 0;                                // consecutive ADS1115 frames without any conversion
// >>> actuator glue (host-tested: test/actuator_glue_host.cpp compiles exactly this region)
// The only path to the alert actuator. Without a configured pin nothing is driven at all; the diagnostic build and
// any build whose actuator wiring is not confirmed in board_config.h (AURALIS_ACTUATOR_ENABLED) hold it LOW. Only
// the normal build with a confirmed actuator can drive it HIGH, and only through actuator_output.h: an esp_timer
// one-shot is armed first and forces the pin LOW at the alert manager's continuous-on cap even if the loop stops
// (the progress watchdog resets the device later). A timer error latches the pin LOW until reset. This is a software
// cut-off: it depends on the MCU, on esp_timer task dispatch and on the external circuit.
#if AURALIS_PIN_ALERT >= 0 && AURALIS_ACTUATOR_ENABLED && !AURALIS_DIAGNOSTIC_BUILD
static_assert(AO_ERR_NOT_RUNNING == ESP_ERR_INVALID_STATE, "actuator_output.h expects the esp_timer error code");
static esp_timer_handle_t actuatorCapTimer = NULL;
static actuator_output ACT;                       // zeroed: nothing is driven before actuatorCapInit()
static portMUX_TYPE actuatorMux = portMUX_INITIALIZER_UNLOCKED;   // loop task <-> esp_timer task (either core)
#if AURALIS_ACTUATOR_PWM
// P4 motor (PWM backend). The LEDC channel runs continuously at the approved duty but reaches the pin only while
// it is routed to it: on = GPIO matrix connects the pin to the LEDC output signal; off = the pin is reconnected to
// its GPIO output latch, which is always LOW. Both are register writes (no driver call, no lock, no logging), so they
// are safe inside the critical section and in the esp_timer callback, and "off" does not depend on the LEDC state.
// A GPIO LOW write alone would NOT stop a pin that is routed to LEDC: every off path goes through actPinLow().
static const ledc_channel_t MOTOR_LEDC_CH = LEDC_CHANNEL_0;
static void actPinLow() {
  gpio_set_level((gpio_num_t)PIN_ALERT, 0);
  esp_rom_gpio_connect_out_signal(PIN_ALERT, SIG_GPIO_OUT_IDX, false, false);
}
static void actPinHigh() {
  esp_rom_gpio_connect_out_signal(PIN_ALERT, ledc_periph_signal[LEDC_LOW_SPEED_MODE].sig_out0_idx + MOTOR_LEDC_CH, false, false);
}
// PWM set-up with the APPROVED frequency and duty (board_config.h; no default exists). The channel is configured
// with duty 0 and the pin is parked on the LOW latch before the duty is set, so initialisation never energises the
// motor. Any error is returned and latches the actuator fault (ao_init_backend): no PWM, pin LOW until reset.
static int actuatorBackendInit() {
  ledc_timer_config_t t = {};
  t.speed_mode = LEDC_LOW_SPEED_MODE; t.duty_resolution = LEDC_TIMER_10_BIT; t.timer_num = LEDC_TIMER_0;
  t.freq_hz = AURALIS_MOTOR_PWM_HZ; t.clk_cfg = LEDC_AUTO_CLK;
  int rc = ledc_timer_config(&t);
  if (rc != ESP_OK) return rc;
  ledc_channel_config_t c = {};
  c.gpio_num = PIN_ALERT; c.speed_mode = LEDC_LOW_SPEED_MODE; c.channel = MOTOR_LEDC_CH; c.intr_type = LEDC_INTR_DISABLE;
  c.timer_sel = LEDC_TIMER_0; c.duty = 0; c.hpoint = 0;
  rc = ledc_channel_config(&c);
  actPinLow();
  if (rc != ESP_OK) return rc;
  rc = ledc_set_duty(LEDC_LOW_SPEED_MODE, MOTOR_LEDC_CH, (1023u * (uint32_t)AURALIS_MOTOR_DUTY_PERMILLE + 500u) / 1000u);
  if (rc != ESP_OK) return rc;
  return ledc_update_duty(LEDC_LOW_SPEED_MODE, MOTOR_LEDC_CH);
}
#else
static void actPinLow() { digitalWrite(PIN_ALERT, LOW); }
static void actPinHigh() { digitalWrite(PIN_ALERT, HIGH); }
static int actuatorBackendInit() { return 0; }    // plain GPIO output (DevKit LED): configured by alertOutputInit()
#endif
static int actTimerStart(uint64_t us) { return esp_timer_start_once(actuatorCapTimer, us); }
static int actTimerStop() { return esp_timer_stop(actuatorCapTimer); }
static int64_t actNowUs() { return esp_timer_get_time(); }
static void actLock() { portENTER_CRITICAL(&actuatorMux); }
static void actUnlock() { portEXIT_CRITICAL(&actuatorMux); }
static const ao_hal actuatorHal = { actPinLow, actPinHigh, actTimerStart, actTimerStop, actNowUs, actLock, actUnlock };
static void actuatorCapExpired(void *arg) {
  (void)arg;
  ao_timer_expired(&ACT);
}
static void actuatorFaultService() {
  if (ao_take_fault(&ACT, &AM))
    Serial.printf("ACTUATOR %s FAULT: %s failed (esp_err 0x%X). Output held LOW; actuator disabled until reset.\n",
                  ACT.fault == AO_FAULT_OUTPUT_INIT ? "OUTPUT" : "TIMER", AO_FAULT_NAMES[ACT.fault], (unsigned)ACT.fault_rc);
}
#endif
static inline void setAlertOutput(bool on) {
#if AURALIS_PIN_ALERT < 0
  (void)on;
#elif AURALIS_DIAGNOSTIC_BUILD || !AURALIS_ACTUATOR_ENABLED
  (void)on;
  digitalWrite(PIN_ALERT, LOW);
#else
  ao_set(&ACT, on, (uint64_t)AM.cfg.max_continuous_on_ms * 1000ULL);
  actuatorFaultService();
#endif
}
static inline void actuatorCapInit() {
#if AURALIS_PIN_ALERT >= 0 && AURALIS_ACTUATOR_ENABLED && !AURALIS_DIAGNOSTIC_BUILD
  esp_timer_create_args_t a = {};
  a.callback = actuatorCapExpired; a.dispatch_method = ESP_TIMER_TASK; a.name = "auralis_act_cap";
  actuatorCapTimer = NULL;
  int outputRc = actuatorBackendInit();             // before the timer: a failed backend is never armed
  ao_init_backend(&ACT, &actuatorHal, esp_timer_create(&a, &actuatorCapTimer), outputRc);
  actuatorFaultService();
#endif
}
// Text appended to the actuator part of the STATUS line.
static inline const char *actuatorNote() {
#if !AURALIS_ACTUATOR_ENABLED
  return " (not configured)";
#elif AURALIS_PIN_ALERT >= 0 && !AURALIS_DIAGNOSTIC_BUILD
  return ACT.fault != AO_FAULT_NONE ? " (ACTUATOR FAULT: held LOW until reset)" : ACT.cap_trips ? " (off-timer cap tripped)" : "";
#else
  return "";
#endif
}

// Structured actuator state for device status (fault name) - both builds.
static inline const char *actuatorFaultId() {
#if AURALIS_PIN_ALERT >= 0 && AURALIS_ACTUATOR_ENABLED && !AURALIS_DIAGNOSTIC_BUILD
  return AO_FAULT_IDS[ACT.fault % AO_FAULT_COUNT];
#else
  return "none";
#endif
}

// First statement of setup() in both builds: the actuator pin (if any) becomes an output driven LOW. Until then the
// pin is in its reset state, so the actuator driver needs its own pull-down (electrical assumption). On P4 the reset
// state of GPIO20 is NOT high-impedance: it has the internal pull-up (see p4SafeStateInit, correction register C11). Core 3.1.3
// ignores a digitalWrite() to a pin that pinMode() has not yet attached (it only logs), so the level that counts is
// the write after pinMode(); the GPIO output latch is 0 after reset, so pinMode(OUTPUT) itself drives LOW.
static inline void alertOutputInit() {
#if AURALIS_PIN_ALERT >= 0
  digitalWrite(PIN_ALERT, LOW);
  pinMode(PIN_ALERT, OUTPUT);
  digitalWrite(PIN_ALERT, LOW);
#endif
}

// <<< actuator glue

// ------------------------------------------------------------------ P4 perfboard hardware (both builds)
// Switched EDA excitation (eda_excitation.h), USB / battery interlock (power_safety.h), status LED and event button.
// On the other boards these objects exist but are inert: no pin is configured (board_config.h pins are -1) and the
// power interlock is not used (the fixed-divider boards have no power sensing).
static edx_state EXC;                         // zeroed: hal NULL, nothing touched before p4HardwareInit()
static power_safety PWR;
static event_button BTN;
static uint32_t adsGen = 0;                   // excitation generation when the running ADS1115 conversion started
#if AURALIS_PIN_USB_DET >= 0
static uint32_t lastUsbMs = 0;
#endif
#if AURALIS_PIN_VBAT >= 0
static uint32_t lastBattMs = 0;
#endif
#if AURALIS_PIN_BUTTON >= 0
static uint32_t lastBtnMs = 0;
#endif
[[maybe_unused]] static long battMv = -1;                      // last battery measurement (mV at the cell), -1 = none / invalid
[[maybe_unused]] static int ledLevel = -1;
static uint32_t powerHoldEntries = 0;
// Battery reporting: one expression for the STATUS line, the serial device-status record and the BLE record, so they
// always agree. A board without a divider reports "not_fitted" and a null voltage: never a substitute value.
[[maybe_unused]] static const char *batteryStateName() {
  return AURALIS_BATTERY_SENSE_NOT_FITTED ? "not_fitted" : AURALIS_P4_POWER_SENSE ? ps_battery_state(&PWR) : "not_sensed";
}
[[maybe_unused]] static long batteryMvReport() {
  return (!AURALIS_BATTERY_SENSE_NOT_FITTED && AURALIS_P4_POWER_SENSE && PWR.batt_have) ? (long)PWR.batt_filtered_mv : -1;
}
// Bit of a pin for a gpio_config() mask: 0 for an unassigned pin (-1), so an absent function never adds a pin (and
// no negative shift is ever evaluated).
[[maybe_unused]] static uint64_t pinBit(int pin) { return pin >= 0 ? (1ULL << pin) : 0ULL; }
static uint8_t wristLastValid = 0;            // latest wrist EDA sample valid (device status)
#if AURALIS_EDA_SWITCHED
// ESP-IDF GPIO calls with error codes (the Arduino wrappers return nothing). Pins are first set up by gpio_config()
// (GPIO function in the IO MUX, input, no pull-up / pull-down, no interrupt); afterwards only the direction and the
// output latch change. Driven pins use INPUT_OUTPUT so that the pad level can be read back.
static int edxSetLatch(int pin, int level) { return gpio_set_level((gpio_num_t)pin, (uint32_t)level); }
static int edxDrive(int pin) { return gpio_set_direction((gpio_num_t)pin, GPIO_MODE_INPUT_OUTPUT); }
static int edxRelease(int pin) { return gpio_set_direction((gpio_num_t)pin, GPIO_MODE_INPUT); }
static int edxReadPad(int pin) { return gpio_get_level((gpio_num_t)pin); }
static const edx_hal edxHal = { edxSetLatch, edxDrive, edxRelease, edxReadPad };
#endif

[[maybe_unused]] static int usbHostSeen() {
#if AURALIS_BOARD_IS_ESP32C3 && ARDUINO_USB_CDC_ON_BOOT
  return HWCDC::isPlugged() ? 1 : 0;          // USB Serial/JTAG sees SOF frames from a host (not a bare charger)
#else
  return -1;
#endif
}

// One battery measurement: 16 ADC conversions (calibrated mV), the first discarded (sample capacitor charging from
// the ~100 kOhm divider source), scaled by the divider. About 1 ms once a second. -1 on an implausible ADC result.
[[maybe_unused]] static long readBatteryMv() {
#if AURALIS_PIN_VBAT >= 0
  (void)analogReadMilliVolts(AURALIS_PIN_VBAT);
  uint32_t sum = 0;
  for (int k = 0; k < 15; k++) sum += analogReadMilliVolts(AURALIS_PIN_VBAT);
  float pinMv = sum / 15.0f;
  if (!(pinMv > 0.0f)) return -1;
  return (long)(pinMv * (VBAT_R_TOP_OHM + VBAT_R_BOTTOM_OHM) / VBAT_R_BOTTOM_OHM + 0.5f);
#else
  return -1;
#endif
}

// As-built P4 safe-state normalisation: the second statement of setup() (right after alertOutputInit(), which acts
// only when the motor is confirmed; this function acts on the motor pin only when it is not), in every build of the
// as-built profile. It never enables an output driver; it only makes pins passive that the ROM leaves unsafe:
//   GPIO20 (motor gate, 2N7000 via R13 100 ohm, R14 100k to GND): after reset it is U0RXD with the internal weak
//     pull-up (~45 kOhm) enabled, which with R14 = 100k holds the gate near 3.3 * 100 / 145 = 2.3 V, inside the 2N7000
//     threshold range (0.8-3.0 V): the motor may conduct partially during boot and, without this function, for as
//     long as the firmware never configures the pin. Here the pull-up is removed and the pull-down added, so the
//     gate sits at 0 V. The reset/boot interval before this code runs is NOT covered by firmware: it needs a
//     hardware change, PROPOSED and not approved (correction register C11: a smaller R14 or a pin without a reset
//     pull-up), confirmed by measuring the gate during reset, boot and flashing.
//     Skipped when the motor is confirmed: alertOutputInit() then drives the pin LOW (before this would matter).
//     Restarts: ESP-IDF v5.3.2 esp_restart_noos() (panic, task-watchdog panic, brownout interrupt) performs a CPU
//     reset that does NOT reset LEDC or the GPIO matrix; until setup() runs again the pin keeps its last routing
//     (LOW latch, or the motor PWM if the crash happened while the motor was on). Not controllable by this sketch.
//   GPIO21 (U0TXD, pad D6): reported stuck at 0 V on this XIAO, and no function is assigned to it. After the boot
//     log the ROM leaves the UART TX driver idling HIGH on that pad; it is released to a high-impedance input without
//     pulls, so the firmware does not keep driving a pad that reads 0 V. The boot-log drive before setup() cannot be
//     prevented by firmware.
//   GPIO2 (status LED, strapping pin, active HIGH): floating input at reset. When the LED is not confirmed it is made
//     a high-impedance input without pulls (LED off); when it is confirmed, p4HardwareInit() drives it LOW (off).
//   GPIO6 / GPIO7 (pads reported unusable) are never configured.
static void p4SafeStateInit() {
#if AURALIS_P4_FAMILY
#if AURALIS_PIN_ALERT < 0
  gpio_config_t m = {};
  m.pin_bit_mask = 1ULL << AURALIS_P4_AS_BUILT_PIN_MOTOR; m.mode = GPIO_MODE_INPUT;
  m.pull_up_en = GPIO_PULLUP_DISABLE; m.pull_down_en = GPIO_PULLDOWN_ENABLE; m.intr_type = GPIO_INTR_DISABLE;
  (void)gpio_config(&m);
#endif
  gpio_config_t u = {};
  u.pin_bit_mask = 1ULL << AURALIS_P4_AS_BUILT_UNUSABLE_GPIO_C; u.mode = GPIO_MODE_INPUT;
  u.pull_up_en = GPIO_PULLUP_DISABLE; u.pull_down_en = GPIO_PULLDOWN_DISABLE; u.intr_type = GPIO_INTR_DISABLE;
  (void)gpio_config(&u);
#if AURALIS_PIN_STATUS_LED < 0
  gpio_config_t l = {};
  l.pin_bit_mask = 1ULL << AURALIS_P4_AS_BUILT_PIN_LED; l.mode = GPIO_MODE_INPUT;
  l.pull_up_en = GPIO_PULLUP_DISABLE; l.pull_down_en = GPIO_PULLDOWN_DISABLE; l.intr_type = GPIO_INTR_DISABLE;
  (void)gpio_config(&l);
#endif
#endif
}

// Called once in setup() before the sensors. Only confirmed functions touch their pins.
static void p4HardwareInit() {
  uint32_t ms = millis();
  ps_config pc; ps_default_config(&pc);
  pc.battery_fitted = AURALIS_BATTERY_SENSE_NOT_FITTED ? 0u : 1u;   // as-built: no divider, reported as not_fitted
  ps_init(&PWR, &pc, AURALIS_P4_POWER_SENSE, AURALIS_P4_BENCH_ONLY, ms);
  eb_init(&BTN);
#if AURALIS_EDA_SWITCHED
  int cfgRc = 0;
#if AURALIS_PIN_EDA_EXC_W >= 0
  gpio_config_t g = {};
  // Only assigned pins: on the as-built board the finger pins are -1 (GPIO5 / GPIO10 are SDA / SCL and must never be
  // reconfigured after Wire.begin()), so the mask holds the wrist EXC / RET pins only.
  g.pin_bit_mask = pinBit(AURALIS_PIN_EDA_EXC_W) | pinBit(AURALIS_PIN_EDA_RET_W) | pinBit(AURALIS_PIN_EDA_EXC_F) |
                   pinBit(AURALIS_PIN_EDA_RET_F);
  g.mode = GPIO_MODE_INPUT; g.pull_up_en = GPIO_PULLUP_DISABLE; g.pull_down_en = GPIO_PULLDOWN_DISABLE;
  g.intr_type = GPIO_INTR_DISABLE;
  cfgRc = gpio_config(&g);
#endif
  edx_pins w = { AURALIS_PIN_EDA_EXC_W, AURALIS_PIN_EDA_RET_W };
  // Finger EDA: NEVER given to the excitation module (finger acquisition is disabled: timing budget, and the finger
  // channel is not a model input). The as-built board has no finger channel at all.
  edx_pins f = { -1, -1 };
  edx_init(&EXC, &edxHal, w, f, EDX_SETTLE_US_DEFAULT);
  if (cfgRc) edx__fault(&EXC, EDX_FAULT_GPIO, cfgRc);
#endif
#if AURALIS_PIN_USB_DET >= 0
  pinMode(AURALIS_PIN_USB_DET, INPUT);           // external 200k / 330k divider sets the level; NO internal pull: a
                                                 // ~45k pull-down would put USB-present at the VIL limit (0.83 V, may
                                                 // read absent), a pull-up would make battery-only undefined (2.42 V)
                                                 // (correction register P4-01)
#endif
#if AURALIS_PIN_VBAT >= 0
  analogSetPinAttenuation(AURALIS_PIN_VBAT, ADC_11db);
#endif
#if AURALIS_PIN_STATUS_LED >= 0
  pinMode(AURALIS_PIN_STATUS_LED, OUTPUT); digitalWrite(AURALIS_PIN_STATUS_LED, AURALIS_STATUS_LED_ACTIVE_HIGH ? LOW : HIGH);
  ledLevel = 0;                                  // off
#endif
#if AURALIS_PIN_BUTTON >= 0
  pinMode(AURALIS_PIN_BUTTON, INPUT);            // strapping pin: no internal pull is added by the firmware
#endif
}

// P4 EDA excitation: the wrist channel is excited whenever acquisition is permitted, otherwise every pin is
// high-impedance. Called before every ADS1115 decision (adsService), so a USB insertion, a low battery or an ADS1115
// fault stops the excitation at the next loop pass; a conversion that spans a change is discarded (generation).
static void excitationService(int64_t now) {
#if AURALIS_EDA_SWITCHED
  EXC.permitted = (uint8_t)(AURALIS_P4_EXCITATION_PERMITTED && PWR.permitted && sketchPhase != POWER_HOLD &&
                            !REL.eda.fault && !zeroHeld);
  if (EXC.permitted) edx_select(&EXC, EDX_WRIST, now);
  else if (EXC.active != EDX_IDLE) edx_idle(&EXC, now);
  if (EXC.fault != EDX_FAULT_NONE && !REL.excitation_fault) {
    rel_set_excitation_fault(&REL, &IP, 1, millis());
    Serial.printf("EDA EXCITATION FAULT: %s (code 0x%X). All electrode pins high-impedance until reset.\n",
                  EDX_FAULT_NAMES[EXC.fault], (unsigned)EXC.fault_rc);
  }
#else
  (void)now;
#endif
}

static void printPowerReasons(uint32_t r) {
  bool first = true;
  for (int i = 0; i < PS_R_COUNT; i++) if (r & (1u << i)) { Serial.print(first ? "" : ","); Serial.print(PS_REASON_NAMES[i]); first = false; }
  if (first) Serial.print("-");
}

void startPipeline();
void startZero(int64_t now);
void reliabilityService(int64_t nowUs);

// Interlock: enter the hold at once (excitation off, pipeline and calibration discarded, alert inhibited in the same
// pass); leave it only through a new zero step, so monitoring restarts from fresh acquisition and a new calibration.
[[maybe_unused]] static void enterPowerHold(int64_t now, const char *why) {
  uint32_t ms = millis();
  if (EXC.hal && EXC.active != EDX_IDLE) edx_idle(&EXC, now);
  sketchPhase = POWER_HOLD; powerHoldEntries++;
  startPipeline();
  rel_note_pipeline_restart(&REL, &IP, ms);
  rel_set_power_inhibit(&REL, &IP, 1, ms);
  Serial.printf("POWER INTERLOCK (%s): monitoring and EDA excitation held [", why);
  printPowerReasons(PWR.reasons);
  Serial.println("]. Battery-only operation is required; restarts from the zero step.");
  reliabilityService(esp_timer_get_time());       // alert manager and actuator off in this pass
}

static void powerService(int64_t now) {
#if AURALIS_P4_FAMILY
  uint32_t ms = millis();
#if AURALIS_PIN_USB_DET >= 0
  if ((uint32_t)(ms - lastUsbMs) >= 10u) { lastUsbMs = ms; ps_note_usb(&PWR, digitalRead(AURALIS_PIN_USB_DET) ? 1 : 0, usbHostSeen(), ms); }
#endif
#if AURALIS_PIN_VBAT >= 0
  if ((uint32_t)(ms - lastBattMs) >= 1000u) { lastBattMs = ms; battMv = readBatteryMv(); ps_note_battery(&PWR, battMv, ms); }
#endif
  int ok = ps_service(&PWR, ms);
  if (!ok && sketchPhase != POWER_HOLD) enterPowerHold(now, "inhibited");
  else if (ok && sketchPhase == POWER_HOLD) {
    rel_set_power_inhibit(&REL, &IP, 0, ms);
    Serial.println(AURALIS_P4_BENCH_ONLY ? "BENCH-ONLY configuration: interlock bypassed for resistor fixtures. NEVER connect a person."
                                           : "Battery-only condition confirmed: acquisition restarts.");
    startZero(now);
    rel_note_pipeline_restart(&REL, &IP, ms);
  }
#else
  (void)now;
#endif
}

// Status LED pattern: one function for the LED and the device-status record (so both always agree).
[[maybe_unused]] static si_pattern statusLedPattern() {
  int fault = (rel_faults(&REL) & (REL_F_PPG_SENSOR | REL_F_EDA_SENSOR | REL_F_LATCHED | REL_F_EXCITATION)) != 0 ||
              strcmp(actuatorFaultId(), "none") != 0;
  return si_select(REL.power_inhibit, fault, (int)REL.state);
}

#if AURALIS_BLE_ENABLED
[[maybe_unused]] static void bleOnButton(const eb_event &e);
#endif

// Status LED and event button (P4, confirmed only). Non-blocking; at most EB_QUEUE events printed per pass.
static void boardIoService() {
  uint32_t ms = millis();
#if AURALIS_PIN_STATUS_LED >= 0
  int lvl = si_level(statusLedPattern(), ms);
  if (lvl != ledLevel) { digitalWrite(AURALIS_PIN_STATUS_LED, (lvl != 0) == (AURALIS_STATUS_LED_ACTIVE_HIGH != 0) ? HIGH : LOW); ledLevel = lvl; }
#endif
#if AURALIS_PIN_BUTTON >= 0
  if ((uint32_t)(ms - lastBtnMs) >= 5u) {
    lastBtnMs = ms;
    eb_sample(&BTN, digitalRead(AURALIS_PIN_BUTTON) == LOW, ms);
    eb_event e;
    while (eb_pop(&BTN, &e)) {
      Serial.printf("EVENT button %s seq %lu t_ms %lu\n", e.kind == EB_PRESS ? "press" : "release",
                    (unsigned long)e.seq, (unsigned long)e.t_ms);
      BLE_ONLY(bleOnButton(e));                        // generic event only: no command semantics
    }
  }
#endif
  (void)ms;
}

#if AURALIS_DIAGNOSTIC_BUILD   // hooks implemented in diagnostic_firmware.h (live measurements, telemetry)
void diagOnPpgPoll(int64_t now, int available, const uint32_t *raw, int n, uint32_t durUs);
void diagOnEdaFrame(const eda_frame &f, const eda_sample &s, int64_t tick);
void diagOnWindow(const auralis_inference_status &s, uint32_t pushUs);
void diagOnLoop(uint32_t loopUs, int ticks, int64_t skipped);
void diagOnStatus(uint32_t nowMs);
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

// Bounded recovery (reliability_manager.h): during a fault the bus is not polled; one re-initialisation is attempted
// when due (2 s, then exponential back-off to 32 s), and the fault clears only when samples arrive again.
void ppgService(int64_t now) {
  if (now - ppgLastPollUs < (int64_t)PPG_POLL_US) return;
  ppgLastPollUs = now;
  uint32_t nowMs = millis();
  pw_mark(&PW, PW_CP_PPG_SERVICE, nowMs);                              // loop progress, whatever the sensor state
  if (REL.ppg.fault && !REL.ppg.awaiting_data) {
    if (!rsh_recovery_due(&REL.ppg, nowMs)) return;
    bool ok = ppgInit();
    rsh_recovery_result(&REL.ppg, ok, millis());
    ppgReinits++;
    Serial.printf("MAX30100: recovery attempt %lu %s (next in %lu s if needed)\n", (unsigned long)REL.ppg.attempts,
                  ok ? "re-initialised, waiting for samples" : "FAILED", (unsigned long)(REL.ppg.backoff_ms / 1000));
    if (!ok) return;
    ppg_fe_note_config_change(&PPG, esp_timer_get_time());
    ppgLastSampleUs = esp_timer_get_time();
    return;
  }
  uint8_t p[3];
  if (regRead(MAX30100_I2C_ADDR, MAX30100_REG_FIFO_WR_PTR, p, 3) != 3) {   // WR, OVF, RD
    i2cErrorsPpg++; rsh_comm_error(&REL.ppg, 0, nowMs); return;            // count only; silence declares the fault
  }
  int64_t tRead = esp_timer_get_time();                                // samples counted at this instant
  max30100_fifo_status fs = max30100_fifo_decode(p[0], p[1], p[2]);
  int n = 0;
  if (fs.available > 0) {
    uint8_t b[4 * MAX30100_FIFO_DEPTH];
    if (regRead(MAX30100_I2C_ADDR, MAX30100_REG_FIFO_DATA, b, (uint8_t)(4 * fs.available)) != 4 * fs.available) {
      i2cErrorsPpg++; rsh_comm_error(&REL.ppg, 0, nowMs);
      ppg_fe_note_config_change(&PPG, tRead);                          // samples lost on the bus: discontinuity
      return;
    }
    for (int i = 0; i < fs.available; i++) ppgRaw[i] = max30100_decode_ir(b + 4 * i);
    n = fs.available;
    SER_ONLY(serRawPpg(ppgRaw, n));                                      // bench raw-sample line: a copy
    ppgLastSampleUs = tRead;
    rsh_data_ok(&REL.ppg);                                             // samples flow: healthy (clears a fault)
  }
  int m = ppg_fe_push_burst(&PPG, ppgRaw, n, fs.lost, fs.lost_unknown, tRead, ppgOut, PPG_FE_MAX_OUT_PER_BURST);
  for (int i = 0; i < m; i++) ip_push_bvp(&IP, &ppgOut[i]);
  DIAG(diagOnPpgPoll(now, fs.available, ppgRaw, n, (uint32_t)(esp_timer_get_time() - now)));
  if (now - ppgLastSampleUs > (int64_t)PPG_SILENCE_REINIT_US) {         // sensor silent for 2 s: fault
    bool first = !REL.ppg.fault;
    rsh_fault(&REL.ppg, nowMs);                                        // while awaiting data: a failed recovery
    ppgLastSampleUs = now;
    if (first) Serial.println("MAX30100: no samples for 2 s - SENSOR FAULT, bounded recovery started "
                              "(check SDA/SCL wires and R5/R6 pull-ups)");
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
  adsGen = EXC.generation;                            // P4: a conversion spanning an excitation change is discarded
  if (adsWrite16(0x01, afe_ads_config(ch))) { adsBusy = true; adsT = esp_timer_get_time(); }
  else { i2cErrorsAds++; eda_frame_add_error(&frame); rsh_comm_error(&REL.eda, 0, millis()); }
}
// During an ADS1115 fault no conversion is started (frames stay empty, so every EDA sample is invalid); one bounded
// re-detection is attempted when due, and the fault clears only when a frame holds conversions again.
void adsService(int64_t now) {
  excitationService(now);                             // P4: excitation follows the interlock and ADS1115 health
  if (REL.eda.fault && !REL.eda.awaiting_data) {
    uint32_t nowMs = millis();
    if (!rsh_recovery_due(&REL.eda, nowMs)) return;
    bool ok = adsFind();
    rsh_recovery_result(&REL.eda, ok, millis());
    adsBusy = false;
    Serial.printf("ADS1115: recovery attempt %lu %s\n", (unsigned long)REL.eda.attempts,
                  ok ? "found, waiting for conversions" : "FAILED");
    return;
  }
  if (!adsAddr) return;
  if (adsBusy) {
    if (now - adsT < 9000) return;                    // 128 SPS conversion = 7.8 ms
    adsBusy = false;
    uint8_t b[2];
    if (regRead(adsAddr, 0x00, b, 2) != 2) { i2cErrorsAds++; eda_frame_add_error(&frame); rsh_comm_error(&REL.eda, 0, millis()); }
    else {
      int16_t code = (int16_t)((b[0] << 8) | b[1]);
#if AURALIS_EDA_SWITCHED
      // P4: only conversions that started on the settled, still-excited wrist node count (eda_excitation.h rule 7).
      if (adsCh == 0) { if (edx_conversion_valid(&EXC, EDX_WRIST, adsGen, adsT)) eda_frame_add_node_code(&frame, code); else EXC.discarded++; }
#else
      if (adsCh == 0) eda_frame_add_node_code(&frame, code);
#endif
      else if (adsCh == 3) { eda_frame_add_supply_code(&frame, code); supplyV = code * AFE_ADS_LSB_V; needSupply = false; }
      else if (adsCh == 1) {
        float r = afe_ntc_ohm(code * AFE_ADS_LSB_V, supplyV, R_NTC_FIXED_OHM);
        tempC = afe_ntc_celsius(r, NTC_R0_OHM, NTC_BETA_K, NTC_T0_C) + TEMP_OFFSET_C;
        needTemp = false;
        SER_ONLY(serRawTemp(tempC, supplyV));                          // bench raw-sample line: a copy
      }
    }
  }
#if AURALIS_EDA_SWITCHED
  int next = edx_next_ads_channel(needSupply, needTemp, !isnan(supplyV), edx_node_ready(&EXC, EDX_WRIST, now));
  if (next >= 0) adsStart(next);                      // node not excited or settling: no conversion is started
#else
  adsStart(needSupply ? 3 : (needTemp && !isnan(supplyV)) ? 1 : 0);
#endif
}
eda_sample edaFrameEnd(int64_t tick) {
  eda_sample s = eda_frame_finish(&frame, &edaCfg);
  DIAG(diagOnEdaFrame(frame, s, tick));
  (void)tick;
  // ADS1115 health: conversions arrived (healthy, clears a fault), or REL_EDA_FAULT_FRAMES empty frames in a row
  // (2 s) declare a fault. Electrode contact problems are signal quality, not a sensor fault: they keep conversions.
  if (frame.n_node > 0 || frame.have_supply) { edaEmptyFrames = 0; rsh_data_ok(&REL.eda); }
  else if (++edaEmptyFrames >= REL_EDA_FAULT_FRAMES) {
    bool first = !REL.eda.fault;
    rsh_fault(&REL.eda, millis()); edaEmptyFrames = 0;
    if (first) Serial.println("ADS1115: no conversions for 2 s - SENSOR FAULT, bounded recovery started");
  }
  eda_frame_reset(&frame);
  needSupply = true;                                  // fresh supply reading every frame
  if (++frameCount % 4 == 0) needTemp = true;         // temperature once a second
  return s;
}

// P4 power hold: the frame is discarded (no EDA sample, no ADS1115 health decision: without excitation a frame
// holds no node conversion by design); the reference is still converted every frame and the NTC once a second.
void edaFrameDiscard() {
  eda_frame_reset(&frame);
  needSupply = true;
  if (++frameCount % 4 == 0) needTemp = true;
}

// ------------------------------------------------------------------ motion sensor (MPU6500 or MPU6050, motion_sensor.h)
// Identity-specific configuration, read-back verification, per-sample range check, frozen-output detection and
// bounded non-blocking recovery live in motion_sensor.h (host-tested). Motion feeds only the calibration motion check.
static motion_sensor MOT;
static ms_state motLastState = MS_ST_ABSENT;
int64_t tImu = 0;
static int motRead(void *, uint8_t reg, uint8_t *b, uint8_t n) { return regRead(MS_I2C_ADDR, reg, b, n); }
static int motWrite(void *, uint8_t reg, uint8_t v) { return regWrite8(MS_I2C_ADDR, reg, v) ? 1 : 0; }
static const ms_hal MOT_HAL = { motRead, motWrite, NULL };
bool mpuInit() {                                       // boot only (setup): bounded wait for reset and wake-up
  uint32_t t0 = millis();
  if (!ms_begin(&MOT, &MOT_HAL, t0)) {
    if (MOT.model == MS_MODEL_UNSUPPORTED)
      Serial.printf("Motion sensor at 0x%02X reports WHO_AM_I 0x%02X: unsupported device (MPU6500 0x70 or MPU6050 0x68 "
                    "expected), not used.\n", MS_I2C_ADDR, MOT.who_am_i);
    return false;
  }
  while (ms_busy(&MOT) && millis() - t0 < 2u * (MS_RESET_WAIT_MS + MS_WAKE_WAIT_MS)) { delay(5); ms_step(&MOT, millis()); }
  motLastState = MOT.state;
  if (!ms_ready(&MOT)) {
    Serial.printf("Motion sensor %s (WHO_AM_I 0x%02X) failed its configuration check (%s): not used.\n",
                  MS_MODEL_NAMES[MOT.model], MOT.who_am_i, MS_FAULT_NAMES[MOT.fault]);
    return false;
  }
  Serial.printf("Motion sensor OK: %s (WHO_AM_I 0x%02X), +-4 g, configuration verified\n", MS_MODEL_NAMES[MOT.model], MOT.who_am_i);
  return true;
}
void motionService(int64_t nowUs) {                    // every loop pass, only when the sensor was configured at boot
  uint32_t nowMs = millis();
  ms_step(&MOT, nowMs);                                // periodic verification and non-blocking recovery
  if (nowUs - tImu >= 20000) {
    tImu = nowUs;
    float g;
    if (ms_sample(&MOT, nowMs, &g)) {
      ip_push_motion(&IP, g);                          // +-4 g range: 8192 LSB/g
      SER_ONLY(serRawMotion(g));                       // bench raw-sample line: a copy
    }
  }
  REL.imu_read_errors = ms_error_count(&MOT);          // counted, never gating
  if (MOT.state != motLastState) {
    motLastState = MOT.state;
    Serial.printf("Motion sensor %s: %s (last fault %s); motion samples %s\n", MS_MODEL_NAMES[MOT.model],
                  MS_STATE_NAMES[MOT.state], MS_FAULT_NAMES[MOT.fault], ms_ready(&MOT) ? "resumed" : "suspended");
  }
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
    Serial.printf("%.2f,%d,%d,%d,0x%lX,%.2f,%.5f,%.0f,%.4f,%d,%d,%d,%d,%.3f,%d,%.4f,%.4f,%.4f,%.3f,%.2f,%lu,%lu,%lu,%lu,%lu,"
                  "%s,%s,%d,0x%lX,%.3f,%lu\n",
                  s.window_end_us * 1e-6, (int)s.phase, (int)s.cal_state, (int)s.inference, (unsigned long)s.reasons,
                  s.hr_mean_bpm, s.eda_slope_rel, s.scr_count_rel, s.logit, s.window_alert, s.smoothed_alert,
                  (int)s.alert_state, s.actuator_on, s.ppg_quality, s.n_beats, s.eda_mean_us, s.eda_range_us, s.motion_sd_g,
                  s.ppg_rate_hz, tempC, PPG.diag.contact_invalid_samples, PPG.diag.overflow_events, PPG.diag.timing_resyncs,
                  s.diag.eda_invalid_samples, i2cErrorsPpg + i2cErrorsAds,
                  REL_STATE_NAMES[REL.state], AM_STATE_NAMES[AM.state], (int)AM.commanded_on, (unsigned long)rel_faults(&REL),
                  IP.pi.last_ratio, IP.pi.blocks_fail);
    return;
  }
  const char *inf = s.inference == AURALIS_INFERENCE_VALID ? "VALID   " : s.inference == AURALIS_INFERENCE_WITHHELD ? "WITHHELD" : "NOTREADY";
  const char *al = s.alert_state == AURALIS_ALERT_ACTIVE ? "ACTIVE" : s.alert_state == AURALIS_ALERT_SUSPENDED_SIGNAL_LOSS ? "SUSPENDED" : "none";
  Serial.printf("[%s] t=%5.0f %s HR %5.1f slope %7.4f SCR %2.0f z %6.3f | win %d sm %d policy %s alert %s | %s | EDA %.3f uS | %.1f sps | pulse %.2f | %.2f C | ",
                phaseName(s.phase), s.window_end_us * 1e-6, inf, s.hr_mean_bpm, s.eda_slope_rel, s.scr_count_rel, s.logit,
                s.window_alert, s.smoothed_alert, al, AM_STATE_NAMES[AM.state], REL_STATE_NAMES[REL.state], s.eda_mean_us,
                s.ppg_rate_hz, IP.pi.last_ratio, tempC);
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
    case ESP_RST_USB: return "usb";              case ESP_RST_JTAG: return "jtag";
    case ESP_RST_EFUSE: return "efuse";          case ESP_RST_PWR_GLITCH: return "power_glitch";
    case ESP_RST_CPU_LOCKUP: return "cpu_lockup";
    default: return "unknown";
  }
}

// Abnormal resets count towards the repeated-reset latch; power-on clears the history; anything else (software
// restart, external pin, USB, JTAG, deep sleep, unknown) keeps the count unchanged.
rel_reset_class resetClass(esp_reset_reason_t r) {
  switch (r) {
    case ESP_RST_POWERON: return REL_RESET_POWER_ON;
    case ESP_RST_PANIC: case ESP_RST_INT_WDT: case ESP_RST_TASK_WDT: case ESP_RST_WDT: case ESP_RST_BROWNOUT:
    case ESP_RST_PWR_GLITCH: case ESP_RST_CPU_LOCKUP: case ESP_RST_EFUSE: return REL_RESET_ABNORMAL;
    default: return REL_RESET_OTHER;
  }
}

// ------------------------------------------------------------------ reliability layer (both builds)
// Called once in setup(), before the sensors: reset history, managers, progress watchdog.
void reliabilityInit() {
  bootReason = esp_reset_reason();
  rel_reset_class rc = resetClass(bootReason);
  uint32_t consecutive = rel_reset_record_update(&resetRecord, rc);
  uint32_t now = millis();
  rel_init(&REL, rc, consecutive, 0, now);
  am_init(&AM, NULL, AURALIS_ACTUATOR_ENABLED, AURALIS_DIAGNOSTIC_BUILD, now);
  pw_init(&PW, 0, now);                           // nothing required until acquisition starts
  actuatorCapInit();
  if (REL.latched)
    Serial.printf("LATCHED FAULT: %lu abnormal resets in a row (last: %s). Alerts are inhibited; monitoring continues. "
                  "Check the device, then send 'L' to clear.\n", (unsigned long)consecutive, resetReasonName(bootReason));
}

// Task watchdog user "auralis_progress" (ESP-IDF task watchdog, pinned sdkconfig: 5 s timeout, panic on timeout).
// It is fed only while every required progress checkpoint is fresh (progress_watchdog.h), so a loop that keeps
// running but no longer services the sensors also resets the device. The watchdog itself is not reconfigured.
void watchdogStart(uint32_t required) {
  pw_init(&PW, required, millis());
#if CONFIG_ESP_TASK_WDT_EN
  if (!wdtSubscribed) wdtSubscribed = esp_task_wdt_add_user("auralis_progress", &wdtUser) == ESP_OK;
  if (!wdtSubscribed) Serial.println("Task watchdog user could not be added: progress watchdog NOT active.");
#endif
}
void watchdogStop() {
#if CONFIG_ESP_TASK_WDT_EN
  if (wdtSubscribed && esp_task_wdt_delete_user(wdtUser) == ESP_OK) { wdtSubscribed = false; wdtUser = NULL; }
#endif
  pw_init(&PW, 0, millis());
}
void watchdogService(uint32_t nowMs) {
  int ok = pw_check(&PW, nowMs);
  REL.progress_stall = PW.stalled_mask;            // reported as a fault while stale (the reset follows)
#if CONFIG_ESP_TASK_WDT_EN
  if (ok && wdtSubscribed) esp_task_wdt_reset_user(wdtUser);
#else
  (void)ok;
#endif
}

void printStatus() {
  uint32_t f = rel_faults(&REL);
  Serial.printf("STATUS %s | alert %s | calibration %s | faults 0x%lX", REL_STATE_NAMES[REL.state], AM_STATE_NAMES[AM.state],
                rel_calibration_valid(&IP) ? "valid" : "not valid", (unsigned long)f);
  for (int b = 0; b < REL_F_COUNT; b++) if (f & (1u << b)) Serial.printf(" %s", REL_FAULT_NAMES[b]);
  Serial.printf(" | inhibit 0x%lX | actuator %s%s | watchdog %s | resets in a row %lu\n", (unsigned long)AM.inhibit,
                AM.commanded_on ? "ON" : "off", actuatorNote(),
                wdtSubscribed ? "active" : "inactive", (unsigned long)REL.consecutive_abnormal_resets);
#if AURALIS_P4_FAMILY
  Serial.printf("  POWER interlock %s [", PWR.permitted ? "clear" : "ACTIVE"); printPowerReasons(PWR.reasons);
  Serial.printf("] usb %s battery %s", AURALIS_P4_POWER_SENSE ? PS_USB_NAMES[PWR.usb] : "not_sensed", batteryStateName());
  if (batteryMvReport() >= 0) Serial.printf(" %ld mV (uncalibrated)", batteryMvReport());
  Serial.printf(" | EDA excitation %s%s, %lu discarded conversions\n", EDX_CHANNEL_NAMES[EXC.active],
                EXC.fault != EDX_FAULT_NONE ? " (FAULT)" : "", (unsigned long)EXC.discarded);
#endif
}

// Per loop: signal-loss detection, state, alert management, the actuator command and the progress watchdog.
void reliabilityService(int64_t nowUs) {
  uint32_t nowMs = millis();
  ip_ppg_status ps; ip_ppg_status_from_frontend(&PPG, &ps);
  rel_state before = REL.state; am_state aBefore = AM.state;
  rel_service(&REL, &IP, &ps, nowUs, nowMs);
  if (REL.healthy_uptime_reached && !resetCountCleared) {   // 10 min without a reset: the reset series is over
    rel_reset_record_clear_consecutive(&resetRecord); resetCountCleared = true;
  }
  am_context c = am_context_from(&REL, &IP);
  setAlertOutput(am_service(&AM, &c, nowMs) != 0);
  watchdogService(nowMs);
  if (REL.state != before || AM.state != aBefore) printStatus();
  DIAG(diagOnStatus(nowMs));
}

void printIdentity() {
  Serial.printf("Firmware %s %s, %s build, source digest %08lx (0 = not built with firmware_build.py), model %s/%s "
                "digest %08lx, reset reason %s\n", AURALIS_FIRMWARE_NAME, AURALIS_FIRMWARE_VERSION,
                AURALIS_DIAGNOSTIC_BUILD ? "DIAGNOSTIC" : "normal", (unsigned long)AURALIS_SOURCE_DIGEST,
                AURALIS_MODEL_CONFIG, AURALIS_FEATURE_SPEC_VERSION, (unsigned long)auralis_model_digest(),
                resetReasonName(esp_reset_reason()));
  Serial.printf("Board %s, pin profile %s (%s): SDA GPIO%d, SCL GPIO%d, alert output %s\n", AURALIS_BOARD_ID,
                AURALIS_PIN_PROFILE, AURALIS_PINS_CONFIRMED ? "wiring confirmed" : "wiring NOT confirmed",
                PIN_SDA, PIN_SCL, PIN_ALERT < 0 ? "DISABLED (no pin)" : AURALIS_DIAGNOSTIC_BUILD ? "held LOW (diagnostic build)"
                : AURALIS_ACTUATOR_ENABLED ? "enabled (bounded pattern, esp_timer off-timer)" : "held LOW (actuator not confirmed)");
#if AURALIS_P4_FAMILY
  Serial.printf("Hardware revision %s (PROVISIONAL, physical wiring and electrical safety NOT verified by firmware): "
                "wiring %s, EDA excitation %s, finger EDA %s, USB detection %s, battery voltage %s, status LED %s, motor %s\n",
                AURALIS_HW_REVISION, AURALIS_PINS_CONFIRMED ? "confirmed" : "NOT confirmed",
                AURALIS_P4_EXCITATION_PERMITTED ? "permitted" : "DISABLED", AURALIS_P4_FINGER_PERMITTED ? "wired (acquisition disabled)" : "NOT AVAILABLE",
                AURALIS_P4_POWER_SENSE ? "enabled" : "DISABLED",
                AURALIS_BATTERY_SENSE_NOT_FITTED ? "NOT FITTED (battery-only operation can never be confirmed)" : AURALIS_P4_POWER_SENSE ? "enabled" : "DISABLED",
                AURALIS_PIN_STATUS_LED >= 0 ? "enabled" : "DISABLED",
                AURALIS_ACTUATOR_ENABLED ? "PWM configured (never commanded without a confirmed battery-only condition)" : "DISABLED");
#if AURALIS_P4_BENCH_ONLY
  Serial.println("*** BENCH-ONLY EXCITATION CONFIGURATION: resistor fixtures only. NEVER connect a person. ***");
#endif
#endif
  Serial.printf("BLE %s (protocol %d.%d; state-changing BLE commands %s)\n", AURALIS_BLE_ENABLED ? "compiled in" : "not compiled in",
                BLP_PROTO_MAJOR, BLP_PROTO_MINOR, AURALIS_BLE_STATE_COMMANDS ? "need a MITM-authenticated bond" : "disabled");
}

// ------------------------------------------------------------------ BLE communication (AURALIS_BLE_ENABLED, both builds)
// Producer side of ble_link.h. Every value is copied from the records above (inference status, reliability manager,
// alert manager, watchdog, power interlock, hardware object): no measurement, decision or output is made here.
#if AURALIS_BLE_ENABLED
static blr_watch bleWatch;
static long bleLastWindow = -1;                       // window index of the latest published window (-1 = none)
static uint32_t bleBootId = 0;

// Hardware object: the same expressions as the serial device-status record (diagnostic_firmware.h fillHwStatus).
static void bleFillHw(blr_hw_status *h) {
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
  h->actuator_fault = actuatorFaultId();
#if AURALIS_PIN_ALERT >= 0 && AURALIS_ACTUATOR_ENABLED && !AURALIS_DIAGNOSTIC_BUILD
  h->actuator_configured = 1; h->cap_trips = ACT.cap_trips; h->stale_callbacks = ACT.stale_callbacks;
#endif
  h->led_pattern = AURALIS_PIN_STATUS_LED >= 0 ? SI_PATTERN_NAMES[statusLedPattern()] : "not_configured";
  h->button_events = AURALIS_PIN_BUTTON >= 0 ? (long)BTN.seq : -1; h->button_stuck = BTN.stuck;
}

static void bleOfferStatus(int snapshot) {
  uint32_t ms = millis();
  blr_wdt_info wd;
  wd.subscribed = wdtSubscribed ? 1 : 0;
#ifdef CONFIG_ESP_TASK_WDT_TIMEOUT_S
  wd.timeout_s = (long)CONFIG_ESP_TASK_WDT_TIMEOUT_S;
#else
  wd.timeout_s = -1;
#endif
  wd.reset_reason = resetReasonName(bootReason);
  blr_diag_meas dm; dm.skin_temp_c = tempC; dm.supply_v = supplyV;
  blr_hw_status hw; bleFillHw(&hw);
  uint8_t body[BLP_MAX_BODY];
  uint16_t n = blr_status_body(body, sizeof body, &REL, &IP, &AM, &PW, &wd, bleLastWindow, ms, &dm, &hw);
  if (n) blk_offer_status(&BLE_LINK, body, n, snapshot, ms);
  SER_ONLY(if (n) blk_offer_status(&SER_LINK, body, n, snapshot, ms));
}

// Existing command paths only (the same calls as the serial 'c' and 'd' commands). Reached only when the link layer
// has authorised a state-changing command, which requires AURALIS_BLE_STATE_COMMANDS=1 and a MITM-authenticated bond.
static uint8_t bleExecute(void *, uint8_t cmd, uint8_t *detail) {
  uint32_t ms = millis();
  if (cmd == BLP_CMD_RECALIBRATE) {
    rel_cmd_result r = rel_cmd_request_recalibration(&REL, &IP, ms);
    *detail = (uint8_t)r;
    Serial.printf("BLE recalibration request: %s\n", REL_CMD_NAMES[r]);
    return r == REL_CMD_ACCEPTED ? BLP_RES_OK : BLP_RES_REFUSED_STATE;
  }
  if (cmd == BLP_CMD_DISMISS_ALERT) {
    int ok = am_dismiss(&AM, ms);
    *detail = ok ? 0 : 1;
    Serial.printf("BLE alert dismissal: %s\n", ok ? "dismissed (cool-down follows)" : "no active alert");
    return ok ? BLP_RES_OK : BLP_RES_REFUSED_STATE;
  }
  return BLP_RES_UNSUPPORTED_COMMAND;
}
static void bleStates(void *, uint8_t *rel, uint8_t *am) { *rel = (uint8_t)REL.state; *am = (uint8_t)AM.state; }

[[maybe_unused]] static void bleOnButton(const eb_event &e) {
  blr_event ev; ev.kind = BLP_EV_BUTTON; ev.a = e.kind; ev.b = 0; ev.detail = e.seq; ev.t_ms = e.t_ms;
  blk_offer_event(&BLE_LINK, &ev, millis());
  SER_ONLY(blk_offer_event(&SER_LINK, &ev, millis()));
}

static void bleOpenPairing() {
  if (!BLE_LINK.init_ok) { Serial.println("BLE: not running (initialisation failed or BLE disabled)"); return; }
  blk_open_pairing_window(&BLE_LINK, millis());
  Serial.println("BLE: pairing window open for 120 s (LE Secure Connections, Just Works: encrypted, NOT MITM-protected). "
                 "Pair only in a controlled setting.");
}

static void blePrintStatus() {
  const blk_counters &c = BLE_LINK.c;
  Serial.printf("BLE %s | session %u mtu %u subscribed %u encrypted %u bonded %u mitm %u pairing %s | bonds %d\n",
                BLK_STATE_NAMES[BLE_LINK.state], BLE_LINK.session_id, BLE_LINK.mtu, BLE_LINK.subscribed,
                BLE_LINK.encrypted, BLE_LINK.bonded, BLE_LINK.mitm, BLE_LINK.pair_open ? "open" : "closed", bleBondCount());
  Serial.printf("  connections %lu disconnections %lu sent %lu msgs / %lu frags, tx failures %lu, aborted %lu, dropped "
                "superseded %lu stale %lu full %lu no-session %lu, queue hwm %lu, security failures %lu, unauthorized %lu, "
                "protocol errors %lu, commands %lu ok / %lu refused\n",
                (unsigned long)c.connections, (unsigned long)c.disconnections, (unsigned long)c.messages_sent,
                (unsigned long)c.fragments_sent, (unsigned long)c.tx_failures, (unsigned long)c.messages_aborted,
                (unsigned long)c.dropped_superseded, (unsigned long)c.dropped_stale, (unsigned long)c.dropped_queue_full,
                (unsigned long)c.dropped_no_session, (unsigned long)c.queue_high_water, (unsigned long)c.security_failures,
                (unsigned long)c.unauthorized_requests, (unsigned long)c.protocol_errors,
                (unsigned long)c.commands_accepted, (unsigned long)c.commands_rejected);
}

// Called once in setup() before acquisition. A failure leaves the link in BLK_FAILED (no runtime retries): the
// monitoring, alert and safety behaviour is then exactly that of a build without BLE.
#if AURALIS_SERIAL_LINK
// The beat rate the 'p' sensor test reports (same buffer and rule as the model's heart rate), for the bench display once
// per window. It does not wait for the calibration. No contact, a flat signal or a refused window gives no rate: the
// 30 s buffer keeps old samples after contact is lost.
static void serBeatUpdate() {
  int nb = 0; float q = NAN, hr = NAN;
  if (IP.fe.bvp_run >= FE_N_BVP && SER_RAW.ir_last >= ppgCfg.contact_min_code && !ppg_fe_flat_railed(&PPG)) {
    for (int i = 0; i < FE_N_BVP; i++) fe_bvp_win[i] = IP.fe.r_bvp[(IP.fe.h_bvp + i) % FE_N_BVP];
    hr = fe_hr_window(fe_bvp_win, FE_N_BVP, &nb, &q);
    if (!isfinite(hr) || !((double)q >= AURALIS_PPG_QUALITY_MIN) || nb < AURALIS_MIN_BEATS_PER_WINDOW) hr = NAN;
  }
  serRawBeat(hr, q, nb);
}
#endif
static void bleStart(uint32_t bootId) {
  bleBootId = bootId;
  blr_device_info d; memset(&d, 0, sizeof d);
  d.diagnostic_build = AURALIS_DIAGNOSTIC_BUILD; d.security_level = BLP_SEC_LESC_JUST_WORKS_BONDED;
  d.capabilities = BLP_CAP_INFERENCE | BLP_CAP_DEVICE_STATUS | BLP_CAP_HARDWARE_STATUS | BLP_CAP_EVENTS | BLP_CAP_COMM_DIAG |
                   BLP_CAP_CMD_QUERY | BLP_CAP_SKIN_TEMP_UNCALIBRATED | BLP_CAP_SECURE_CONNECTIONS | BLP_CAP_BONDING_WINDOW |
                   (mpuOk ? (uint32_t)BLP_CAP_MOTION_DIAG : 0u) | ((AURALIS_P4_POWER_SENSE && !AURALIS_BATTERY_SENSE_NOT_FITTED) ? (uint32_t)BLP_CAP_BATTERY_VOLTAGE : 0u) |
                   (AURALIS_PIN_BUTTON >= 0 ? (uint32_t)BLP_CAP_EVENT_BUTTON : 0u);
  // state-changing commands are advertised only if they could ever be accepted (never with Just Works pairing)
  d.source_digest32 = AURALIS_SOURCE_DIGEST; d.model_digest = auralis_model_digest(); d.boot_id = bootId;
  d.reset_reason = resetReasonName(bootReason); d.board = AURALIS_BOARD_ID; d.hw_revision = AURALIS_HW_REVISION;
  d.pin_profile = AURALIS_PIN_PROFILE; d.fw_name = AURALIS_FIRMWARE_NAME; d.fw_version = AURALIS_FIRMWARE_VERSION;
  d.model_config = AURALIS_MODEL_CONFIG; d.feature_spec = AURALIS_FEATURE_SPEC_VERSION;
  d.window_s = AURALIS_WINDOW_S; d.step_s = AURALIS_STEP_S; d.status_period_s = BLK_STATUS_PERIOD_MS / 1000u;
  d.diag_period_s = BLK_DIAG_PERIOD_MS / 1000u; d.cal_duration_s = AURALIS_CAL_DURATION_S;
  uint8_t body[BLP_MAX_BODY], msg[BLP_MAX_MESSAGE];
  uint16_t n = blr_info_body(body, sizeof body, &d);
  uint16_t mlen = n ? blp_msg_build(msg, sizeof msg, BLP_T_DEVICE_INFO, AURALIS_DIAGNOSTIC_BUILD ? BLP_F_DIAG_BUILD : 0, millis(), body, n) : 0;
  // USB bench link builds never start the radio: the gateway takes this build over the cable only, and the radio's
  // start-up current browned out the P4 perfboard on USB (restart loop inside bleTransportInit, 29 Dec 2026).
  bool ok = mlen != 0 && !AURALIS_SERIAL_LINK && bleTransportInit(msg, mlen);
  blk_hal hal = {};
  hal.adv_start = bleHalAdvStart; hal.notify = bleHalNotify; hal.disconnect = bleHalDisconnect;
  hal.clear_subscription = bleHalClearSubscription; hal.lock = bleLock; hal.unlock = bleUnlock;
  hal.execute = bleExecute; hal.states = bleStates; hal.ctx = nullptr;
  blk_init(&BLE_LINK, &hal, ok, millis());
  BLE_LINK.diag_build = AURALIS_DIAGNOSTIC_BUILD ? 1 : 0;   // records carry DIAG_BUILD like DEVICE_INFO (diag build)
  if (ok) blk_set_info(&BLE_LINK, body, n, millis());
  SER_ONLY(serStart(body, n, bleStates, millis()));   // independent of the BLE stack: works when BLE failed
#if AURALIS_SERIAL_LINK
  Serial.println("BLE: radio off in the USB bench link build");
  return;
#endif
  Serial.printf("BLE: %s (protocol %d.%d, Bluedroid, core library BLE %s)%s\n", ok ? "advertising as \"" BLP_DEVICE_NAME "\"" : "INITIALISATION FAILED",
                BLP_PROTO_MAJOR, BLP_PROTO_MINOR, ESP_ARDUINO_VERSION_STR,
                ok ? "" : " - BLE stays off; monitoring and safety behaviour are unaffected");
  if (!ok) Serial.printf("BLE: failed at initialisation step %lu\n", (unsigned long)bleInitStep);
}

// Every loop pass: link service (bounded), transition events, status refresh.
static void bleService() {
  uint32_t ms = millis();
  blk_service(&BLE_LINK, ms);
  SER_ONLY(serService(ms));
  if (!BLE_LINK.init_ok SER_ONLY(&& !SER_LINK.init_ok)) return;
  blr_event ev[BLR_WATCH_MAX];
  int n = blr_watch_poll(&bleWatch, &REL, &AM, AURALIS_P4_FAMILY ? PWR.reasons : 0u,
                         blp_code(BLP_ACT_FAULT_NAMES, 5, actuatorFaultId()), ms, ev);
  for (int i = 0; i < n; i++) { blk_offer_event(&BLE_LINK, &ev[i], ms); SER_ONLY(blk_offer_event(&SER_LINK, &ev[i], ms)); }
  if (n || blk_wants_status(&BLE_LINK) SER_ONLY(|| blk_wants_status(&SER_LINK))) bleOfferStatus(n == 0);
}
#endif

// ------------------------------------------------------------------ sensors (both builds)
// Returns false, after printing why, when a required sensor (MAX30100, ADS1115) is missing. The device does not halt:
// a missing sensor is a fault with bounded recovery (reliabilityInit() must have run).
bool sensorsInit() {
  Wire.begin(PIN_SDA, PIN_SCL);
  Wire.setClock(400000);
  mpuOk = mpuInit();
  if (!mpuOk) Serial.println("Motion sensor not found: calibration motion check disabled (warning flag set).");
  REL.imu_present = mpuOk;
  ppg_fe_default_config(&ppgCfg);
  ppgCfg.nominal_rate_hz = max30100_sample_rate_hz(PPG_SR);
  ppgCfg.full_scale_code = max30100_full_scale_code(PPG_PW);
  ppg_fe_init(&PPG, &ppgCfg);
  ppgLastSampleUs = esp_timer_get_time();
#if AURALIS_EDA_SWITCHED
  eda_fe_p4_config(&edaCfg);                          // series-sense conversion, reference window, offset 0 until zeroed
#else
  eda_fe_default_config(&edaCfg);                     // fixed divider: arithmetic unchanged
#endif
  edaCfg.r_series_ohm = R_EDA_OHM;
  edaCfg.r_exc_ohm = R_EDA_EXC_OHM;
  eda_frame_reset(&frame);
  bool ok = true;
  if (ppgInit()) Serial.println("MAX30100 OK: IR only, 100 sps nominal (rate measured), 16 bit, resampled to the 64 Hz grid");
  else { Serial.println("MAX30100 NOT FOUND (part ID 0x11 at 0x57) - check SDA/SCL, R5/R6 pull-ups. Retrying with back-off.");
         rsh_fault(&REL.ppg, millis()); rsh_recovery_result(&REL.ppg, 0, millis()); ok = false; }
  if (adsFind()) Serial.printf("ADS1115 OK at 0x%02X: AIN0 EDA, AIN1 temperature, AIN3 supply\n", adsAddr);
  else { Serial.println("ADS1115 NOT FOUND (0x48-0x4B) - check its VDD/GND/SDA/SCL. Retrying with back-off.");
         rsh_fault(&REL.eda, millis()); rsh_recovery_result(&REL.eda, 0, millis()); ok = false; }
  return ok;
}

// ------------------------------------------------------------------ pipeline step (both builds)
// Zero step, electrodes open. Fixed divider: the open-circuit conductance (ADS1115 input loading) in uS, subtracted.
// P4 series-sense: the open-electrode node voltage (RET level + ADC offset; ~0 V), subtracted from the node voltage,
// accepted only if |V| <= EDA_P4_ZERO_MAX_V; otherwise the zero step is repeated (never a silently large offset).
double zeroSum = 0; uint32_t zeroN = 0;
const uint32_t ZERO_MIN_FRAMES = 8;              // valid zero frames needed (3 s normally gives 12)
bool zeroWaitNoted = false;

void startZero(int64_t now) {
  zeroSum = 0; zeroN = 0; zeroWaitNoted = false; sketchPhase = ZEROING; phaseStartUs = now; startPipeline();
#if AURALIS_EDA_SWITCHED
  edaCfg.node_offset_v = 0.0f;                   // a new zero step never reuses an earlier offset
#endif
  Serial.println("\n[1/4] ZERO: keep the EDA electrodes OFF the skin and apart (3 s)...");
}

// Serial commands (an internal command interface; a future BLE interface needs authentication first).
void handleCommand(char c, int64_t now) {
  uint32_t ms = millis();
  if (c == 'c') Serial.printf("Recalibration request: %s\n", REL_CMD_NAMES[rel_cmd_request_recalibration(&REL, &IP, ms)]);
  if (c == 'z') {
#if AURALIS_EDA_SWITCHED
    clearZeroHold();                             // the only way out of a held zero step (besides a reset)
#endif
    startZero(now); rel_note_pipeline_restart(&REL, &IP, ms);
  }
  if (c == 'd') Serial.println(am_dismiss(&AM, ms) ? "Alert dismissed (cool-down follows)." : "No active alert to dismiss.");
  if (c == 's') printStatus();
  if (c == 'L') {
    rel_cmd_result r = rel_cmd_clear_latch(&REL, &IP, ms);
    if (r == REL_CMD_ACCEPTED) rel_reset_record_clear_consecutive(&resetRecord);
    Serial.printf("Clear latched fault: %s%s\n", REL_CMD_NAMES[r], r == REL_CMD_ACCEPTED ? " (a new calibration is required)" : "");
  }
#if AURALIS_BLE_ENABLED
  if (c == 'b') bleOpenPairing();
  if (c == 'B') { int n = bleRemoveAllBonds(); Serial.printf("BLE: %d bond(s) removed\n", n); }
  if (c == 'n') blePrintStatus();
#endif
  if (c == 'v') { csvOut = !csvOut; Serial.printf("CSV output %s\n", csvOut ? "on" : "off");
                  if (csvOut) Serial.println("t_s,phase,cal_state,inference,reasons,hr_mean,eda_slope_rel,scr_count_rel,logit,"
                                             "window_alert,smoothed_alert,alert_state,actuator,ppg_quality,n_beats,eda_mean_uS,"
                                             "eda_range_uS,motion_sd_g,ppg_rate_hz,temp_C,ppg_contact_invalid,ppg_overflows,"
                                             "ppg_timing_resyncs,eda_invalid,i2c_errors,reliability_state,alert_manager_state,"
                                             "actuator_commanded,faults,ppg_pulse_ratio,ppg_pulse_blocks_failed"); }
}

// One EDA sample into the pipeline. The reliability layer sees every sample; a completed window is classified,
// handed to the alert manager, reported, and the actuator command is updated at once.
void pushEdaSample(const eda_sample *e, int64_t t, const ip_ppg_status *ps) {
  DIAG(int64_t t0 = esp_timer_get_time());
  SER_ONLY(serRawEda(e));                              // bench raw-sample line: a copy
  int got = ip_push_eda(&IP, e, t, ps, &st);
  wristLastValid = (uint8_t)(e->invalid == 0 && isfinite(e->conductance_us));
  uint32_t ms = millis();
  rel_note_eda_sample(&REL, &IP, e->invalid == 0 && isfinite(e->conductance_us), ms);
  if (got) {
    DIAG(uint32_t pushUs = (uint32_t)(esp_timer_get_time() - t0));
    BLE_ONLY(bleLastWindow = (long)st.window_index);
    rel_on_window(&REL, &IP, ps, &st, ms);
    am_context c = am_context_from(&REL, &IP);
    am_on_window(&AM, &c, &st, ms);
    report(st);
    reliabilityService(esp_timer_get_time());          // every window updates the actuator command
    BLE_ONLY(blk_offer_inference(&BLE_LINK, &st, millis()));   // a copy of the published record; nothing waits
    SER_ONLY(serBeatUpdate());                         // bench raw-sample line: display only, independent of calibration
    SER_ONLY(blk_offer_inference(&SER_LINK, &st, millis()));   // the same record on the USB bench link
    DIAG(diagOnWindow(st, pushUs));
  }
}

// EDA ticks: every 250 ms on the host clock (acquisition_schedule.h). After a loop stall the frame that was being
// accumulated comes first, then one invalid sample per missed period, in time order (at most 40).
void edaTickStep(int64_t now) {
  int64_t tick = 0, skipped = 0;
  int nTicks = eda_tick_poll(&edaClock, now, 41, &tick, &skipped);
  if (nTicks == 0) return;
  pw_mark(&PW, PW_CP_EDA_TICK, millis());               // loop progress, whatever the ADS1115 state
  edaTicksMissed += (unsigned long)(nTicks - 1); edaTicksSkipped += (unsigned long)skipped;
  if (sketchPhase == POWER_HOLD) { edaFrameDiscard(); return; }   // no sample, nothing reaches the pipeline
  eda_sample s = edaFrameEnd(tick);

  if (sketchPhase == ZEROING) {
#if AURALIS_EDA_SWITCHED
    if (zeroHeld) return;                               // excitation released; waiting for 'z'
    // A zero frame counts only with a complete, in-window reference and enough settled node conversions.
    bool zeroFrameOk = isfinite(s.node_v) && !(s.invalid & (EDA_INVALID_NO_SUPPLY | EDA_INVALID_FEW_CONVERSIONS |
                                                            EDA_INVALID_ADC_RAIL | EDA_INVALID_CONFIG));
    if (now - phaseStartUs >= 500000 && zeroFrameOk) { zeroSum += s.node_v; zeroN++; }   // skip the first 0.5 s
#else
    if (now - phaseStartUs >= 500000 && isfinite(s.raw_us)) { zeroSum += s.raw_us; zeroN++; }   // skip the first 0.5 s
#endif
    if (now - phaseStartUs < 3500000) return;
    if (zeroN < ZERO_MIN_FRAMES) {                      // ADS1115 missing or faulted: wait (startup state, no alert)
      if (!zeroWaitNoted) { Serial.println("Zero: waiting for valid ADS1115 frames..."); zeroWaitNoted = true; }
      return;
    }
#if AURALIS_EDA_SWITCHED
    double vOpen = zeroSum / zeroN;
    if (!eda_series_zero_acceptable(vOpen)) {
      Serial.printf("Zero REJECTED: open-electrode node %.4f V (limit +-%.4f V). Electrodes touching skin or each other, "
                    "leakage, or a RET fault.\n", vOpen, (double)EDA_P4_ZERO_MAX_V);
      if (++zeroRejects >= ZERO_MAX_REJECTS) {
        zeroHeld = true;
        if (EXC.hal && EXC.active != EDX_IDLE) edx_idle(&EXC, now);
        Serial.printf("Zero REJECTED %u times in a row: EDA excitation stopped (electrode pins high-impedance). "
                      "Check the electrodes, then send 'z'.\n", (unsigned)zeroRejects);
        return;
      }
      Serial.printf("Repeating the zero step (%u of %u).\n", (unsigned)zeroRejects + 1u, (unsigned)ZERO_MAX_REJECTS);
      startZero(now);
      return;
    }
    zeroRejects = 0;
    edaCfg.node_offset_v = (float)vOpen;
    Serial.printf("Zero: open-electrode node %.5f V (subtracted from the node voltage). Reference %.3f V.\n", vOpen, supplyV);
#else
    edaCfg.zero_us = (float)(zeroSum / zeroN);
    Serial.printf("Zero: %.3f uS with nothing connected (subtracted from all EDA). Supply %.3f V.\n", edaCfg.zero_us, supplyV);
    if (edaCfg.zero_us > 1.0f) Serial.println("  WARNING: high zero. Were the electrodes touching skin or each other? Send 'z' to redo.");
#endif
    Serial.println("[2/4] Put the EDA electrodes on the skin and a fingertip on the pulse sensor.");
    sketchPhase = PIPELINE;
    rel_set_startup_complete(&REL, &IP, millis());
    return;
  }

  ip_ppg_status ps; ip_ppg_status_from_frontend(&PPG, &ps);
  auralis_phase before = IP.phase;
  pushEdaSample(&s, tick, &ps);
  for (int k = 1; k < nTicks; k++) {
    eda_sample bad; bad.conductance_us = NAN; bad.raw_us = NAN; bad.node_v = NAN; bad.ref_v = NAN; bad.invalid = EDA_INVALID_FEW_CONVERSIONS;
    pushEdaSample(&bad, tick + (int64_t)k * EDA_TICK_US, &ps);
  }
  if (IP.phase != before) {
    if (IP.phase == AURALIS_PHASE_WARMUP && before == AURALIS_PHASE_WAIT_SIGNAL) Serial.println("[3/4] EDA contact: 60 s warm-up, sit still.");
    if (IP.phase == AURALIS_PHASE_CALIBRATING) Serial.println("[3/4] CALIBRATION 300 s: sit still and relaxed, hand still, no talking.");
    if (IP.phase == AURALIS_PHASE_RUNNING)
      Serial.println(!AURALIS_ACTUATOR_ENABLED ? "[4/4] RUNNING. Alert output not configured (status and alerts on serial only)."
                                               : "[4/4] RUNNING. Output on = bounded alert pattern (ready state, valid windows only).");
    if (IP.phase == AURALIS_PHASE_WARMUP && before == AURALIS_PHASE_CALIBRATING) Serial.println("Calibration interrupted or rejected: back to warm-up.");
  }
  DIAG(diagOnLoop((uint32_t)(esp_timer_get_time() - now), nTicks, skipped));
}

void pipelineStep(bool readCommands) {
  int64_t now = esp_timer_get_time();
  powerService(now);                                   // P4 interlock first: it may stop the excitation now
  ppgService(now);
  if (mpuOk) motionService(now);
  adsService(now);
  if (readCommands && Serial.available()) handleCommand(Serial.read(), now);
  edaTickStep(now);
  reliabilityService(esp_timer_get_time());            // every loop: loss detection, alert manager, actuator, watchdog
  boardIoService();                                    // P4 status LED and event button (if confirmed)
  BLE_ONLY(bleService());                              // bounded, non-blocking; last: acquisition is serviced first
}

// ------------------------------------------------------------------ setup / loop
void setup() {
  alertOutputInit();
  p4SafeStateInit();                                   // P4 only: motor gate pulled down, LED pin released (no driver)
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
  reliabilityInit();
  p4HardwareInit();
  if (!sensorsInit()) Serial.println("Continuing: missing sensors are retried with back-off; no alert until all are healthy.");
  BLE_ONLY(bleStart(esp_random()));                    // before acquisition starts; failure leaves BLE off only
  eda_tick_reset(&edaClock, EDA_TICK_US);
  startPipeline();
  sketchPhase = ZEROING; phaseStartUs = esp_timer_get_time();
#if AURALIS_P4_FAMILY
  enterPowerHold(phaseStartUs, "startup");             // P4: no excitation until battery-only is confirmed
#else
  Serial.println("\n[1/4] ZERO: keep the EDA electrodes OFF the skin and apart (3 s)...");
#endif
  watchdogStart(PW_CP_ACQUISITION);
  printStatus();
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
