/*
  Auralis - board and pin configuration (the only place GPIO numbers are defined)

  The board profile is selected automatically from the Arduino board macro set by the FQBN:
    ARDUINO_XIAO_ESP32C3   Seeed Studio XIAO ESP32-C3   perfboard prototype       PRIMARY target
    ARDUINO_ESP32_DEV      generic ESP32 DevKit          breadboard schematic v0.3  legacy, kept for comparison builds
  Any other board is a compile error: pins are never guessed.

  XIAO ESP32-C3 pin profiles
    compile_test (default, AURALIS_XIAO_WIRING_CONFIRMED 0)
      I2C on the XIAO's documented default I2C pins D4 = GPIO6 (SDA) and D5 = GPIO7 (SCL), so that the firmware
      compiles and can be inspected. This is NOT the confirmed perfboard wiring. The alert / haptic output is
      DISABLED (-1): no GPIO is ever driven as an actuator.
    perfboard_confirmed (AURALIS_XIAO_WIRING_CONFIRMED 1)
      Enter the GPIO numbers read from the physically inspected perfboard below, then set the flag to 1. Leave
      AURALIS_XIAO_CONFIRMED_ALERT at -1 unless the actuator wiring (driver, gate pull-down, supply) has been
      inspected and approved. Editing this file changes the firmware source digest, so evidence logs identify the
      pin configuration they were recorded with.

    perfboard_p1_* (AURALIS_HW_P1 1; firmware_build.py --board xiao_esp32c3_p1)
      XIAO ESP32-C3 perfboard P1, as documented by the P1 perfboard assembly manual (rev P1, 11 Dec 2026): series-sense
      switched two-channel EDA (EXC -- 100k -- skin -- node/AIN -- 330k -- RET), USB detection, battery sense, status
      LED, event button and a 2N7000 low-side haptic motor driver. The manual is the design source; the assembled
      board has NOT been checked against it, so every function stays unconfirmed by default. Every function has a documented pin (AURALIS_P1_PIN_*) and an
      EFFECTIVE pin (AURALIS_PIN_*) that stays -1 - the firmware never touches the GPIO - until that function's own
      confirmation flag is set. All flags default to 0, so the default P1 build drives no GPIO, never energises an
      electrode and never drives the motor. See "P1 confirmation flags" below.

  Interrupt lines: the firmware polls the MAX30100 FIFO and the MPU6500, so their INT pins are not used. If they are
  wired, enter them below so that they are checked for conflicts; the firmware never configures them (input).
  EDA, NTC temperature and supply sensing are ADS1115 channels (I2C): they use no ESP32 GPIO.

  Hardware lineage (do not mix): ESP32 DevKit breadboard v0.3 (legacy) -> XIAO ESP32-C3 perfboard P1 (current) ->
  custom PCB "Rev C" (future, planned from January 2027; NOT implemented here). The earlier provisional "Rev C perfboard"
  profile (AURALIS_HW_REVC, board xiao_esp32c3_revc, pin map of 2026-12-07) assumed a different EDA topology and is
  retired: its macros are refused below, and its confirmation flags do not carry over to P1 (historical builds remain
  reproducible from commit 54f14a0).

  Checks (compile time, static_assert): every pin is a GPIO broken out on the board header; on the ESP32-C3 the
  SPI-flash pins (GPIO11-17) and USB D-/D+ (GPIO18/19) are refused; the actuator may not use a strapping pin
  (C3: GPIO2/8/9; ESP32: GPIO0/2/5/12/15) or the ROM boot-log UART TX pin (C3: GPIO21; ESP32: GPIO1), because those
  pins can change level during reset and boot; no two functions may share a pin.
  Sources: Seeed XIAO ESP32-C3 pin map (wiki), variants/XIAO_ESP32C3/pins_arduino.h in esp32:esp32 3.1.3,
  Espressif ESP32-C3 / ESP32 datasheets (strapping and flash pins).
*/
#ifndef AURALIS_BOARD_CONFIG_H
#define AURALIS_BOARD_CONFIG_H

// ---------------------------------------------------------------- XIAO ESP32-C3 perfboard wiring (teammate to fill in)
#ifndef AURALIS_XIAO_WIRING_CONFIRMED
#define AURALIS_XIAO_WIRING_CONFIRMED 0          // 1 only after the perfboard wiring has been physically inspected
#endif
#define AURALIS_XIAO_CONFIRMED_SDA     (-1)      // GPIO number (not the Dn label) of the I2C SDA line
#define AURALIS_XIAO_CONFIRMED_SCL     (-1)      // GPIO number of the I2C SCL line
#define AURALIS_XIAO_CONFIRMED_ALERT   (-1)      // alert LED / haptic driver input; -1 = actuator disabled
#define AURALIS_XIAO_CONFIRMED_PPG_INT (-1)      // MAX30100 INT if wired (unused by the firmware); -1 = not wired
#define AURALIS_XIAO_CONFIRMED_MPU_INT (-1)      // MPU6500 INT if wired (unused by the firmware); -1 = not wired

// ---------------------------------------------------------------- actuator confirmation (separate from the pin map)
// 1 only after the hardware owner has inspected and bench-tested the actuator path on THIS board: driver transistor
// or driver IC, gate/base pull-down that holds the output off while the GPIO is high-impedance (reset, boot, flashing,
// watchdog reset), flyback protection for a motor, supply current and the motor's permitted duty cycle (see the
// hardware validation guide, actuator section). Until then the alert manager runs and its output is simulated only.
#ifndef AURALIS_XIAO_ACTUATOR_CONFIRMED
#define AURALIS_XIAO_ACTUATOR_CONFIRMED 0
#endif
#ifndef AURALIS_DEVKIT_ACTUATOR_CONFIRMED
#define AURALIS_DEVKIT_ACTUATOR_CONFIRMED 0      // the breadboard LED on GPIO25 is documented, not physically validated
#endif

// ---------------------------------------------------------------- retired provisional profile (refused)
#if defined(AURALIS_HW_REVC) || defined(AURALIS_REVC_WIRING_CONFIRMED) || defined(AURALIS_REVC_EDA_EXCITATION_CONFIRMED) || \
    defined(AURALIS_REVC_FINGER_EDA_CONFIRMED) || defined(AURALIS_REVC_POWER_SENSE_CONFIRMED) || \
    defined(AURALIS_REVC_STATUS_LED_CONFIRMED) || defined(AURALIS_REVC_MOTOR_CONFIRMED) || \
    defined(AURALIS_REVC_MOTOR_PWM_HZ) || defined(AURALIS_REVC_MOTOR_DUTY_PERMILLE) || defined(AURALIS_REVC_BENCH_EXCITATION)
#error "AURALIS_HW_REVC / AURALIS_REVC_* belong to the retired provisional profile (superseded EDA topology). Use the P1 perfboard profile (AURALIS_HW_P1, AURALIS_P1_* flags, re-confirmed on the assembled board); Rev C now names the future custom PCB, which is not implemented."
#endif

// ---------------------------------------------------------------- P1 confirmation flags (all 0 = nothing driven)
// Each flag is set to 1 only by the hardware owner after the check named in the hardware validation guide (section
// "P1 perfboard") has been done on THIS assembled board. Compiling never confirms anything.
#ifndef AURALIS_HW_P1
#define AURALIS_HW_P1 0                          // 1 = XIAO ESP32-C3 perfboard P1 profile (XIAO ESP32-C3 only)
#endif
#ifndef AURALIS_P1_WIRING_CONFIRMED
#define AURALIS_P1_WIRING_CONFIRMED 0            // pin map continuity-checked against the assembled perfboard
#endif
#ifndef AURALIS_P1_EDA_EXCITATION_CONFIRMED
#define AURALIS_P1_EDA_EXCITATION_CONFIRMED 0    // wrist EXC/RET network, resistors and settle measured unpowered/bench
#endif
#ifndef AURALIS_P1_FINGER_EDA_CONFIRMED
#define AURALIS_P1_FINGER_EDA_CONFIRMED 0        // finger network and AIN2 wiring confirmed (pins stay high-Z:
                                                 // finger acquisition is disabled in every build)
#endif
#ifndef AURALIS_P1_POWER_SENSE_CONFIRMED
#define AURALIS_P1_POWER_SENSE_CONFIRMED 0       // USB_DET (GPIO8) and VBAT_SENSE (GPIO2) dividers, boot levels checked
#endif
#ifndef AURALIS_P1_STATUS_LED_CONFIRMED
#define AURALIS_P1_STATUS_LED_CONFIRMED 0        // LED + series resistor on GPIO21 checked (boot-log UART TX pin)
#endif
#ifndef AURALIS_P1_MOTOR_CONFIRMED
#define AURALIS_P1_MOTOR_CONFIRMED 0             // motor, 2N7000, gate pull-down, flyback diode, ratings verified
#endif
#ifndef AURALIS_P1_MOTOR_PWM_HZ
#define AURALIS_P1_MOTOR_PWM_HZ 0                // no default: enter the frequency approved for the fitted motor
#endif
#ifndef AURALIS_P1_MOTOR_DUTY_PERMILLE
#define AURALIS_P1_MOTOR_DUTY_PERMILLE 0         // no default (65 % = 650 is only a proposal): enter the approved duty
#endif
#ifndef AURALIS_P1_BENCH_EXCITATION
#define AURALIS_P1_BENCH_EXCITATION 0            // BENCH ONLY (resistor fixtures, never a person): diagnostic build may
#endif                                           // excite the electrodes without the battery-only interlock

#if !AURALIS_HW_P1 && (AURALIS_P1_WIRING_CONFIRMED || AURALIS_P1_EDA_EXCITATION_CONFIRMED || \
    AURALIS_P1_FINGER_EDA_CONFIRMED || AURALIS_P1_POWER_SENSE_CONFIRMED || AURALIS_P1_STATUS_LED_CONFIRMED || \
    AURALIS_P1_MOTOR_CONFIRMED || AURALIS_P1_BENCH_EXCITATION)
#error "AURALIS_P1_* flags are set but the P1 profile is not selected (AURALIS_HW_P1=1)"
#endif

// ---------------------------------------------------------------- profile selection
#if defined(ARDUINO_XIAO_ESP32C3) && AURALIS_HW_P1
#define AURALIS_BOARD_ID          "xiao_esp32c3_p1"
#define AURALIS_BOARD_IS_ESP32C3  1
#define AURALIS_HW_REVISION       "perfboard_p1"
#if AURALIS_XIAO_WIRING_CONFIRMED || AURALIS_XIAO_ACTUATOR_CONFIRMED
#error "AURALIS_XIAO_* flags belong to the generic XIAO profile; the P1 profile uses AURALIS_P1_* flags"
#endif
// Documented P1 assignments (GPIO numbers; XIAO pad in brackets). Used for conflict checks and the manifest.
// Source: P1 assembly manual, pin map and schematics (pp. 9-14). ADS1115 at 0x48 (ADDR to GND): AIN0 wrist node,
// AIN1 NTC, AIN2 finger node (not acquired), AIN3 wired to 3V3 (ratiometric reference).
#define AURALIS_P1_PIN_SDA       6             // D4  I2C SDA, 2.2k to 3V3 (MAX30100 0x57, MPU6500 0x68, ADS1115 0x48)
#define AURALIS_P1_PIN_SCL       7             // D5  I2C SCL, 2.2k to 3V3
#define AURALIS_P1_PIN_VBAT      2             // D0  VBAT_DIV: VBAT_SW -- 200k -- GPIO2 -- 200k || 100 nF -- GND (STRAPPING)
#define AURALIS_P1_PIN_EXC_W     3             // D1  wrist EXC: GPIO3 -- R3 100k -- E1 (skin) E2 = node AIN0
#define AURALIS_P1_PIN_RET_W     4             // D2  wrist RET: node AIN0 -- R4 330k -- GPIO4
#define AURALIS_P1_PIN_EXC_F     5             // D3  finger EXC: GPIO5 -- R5 100k -- finger electrodes, node AIN2
#define AURALIS_P1_PIN_RET_F     10            // D10 finger RET: node AIN2 -- R6 330k -- GPIO10
#define AURALIS_P1_PIN_LED       21            // D6  status LED, 330 ohm                     (U0TXD: boot log, idle high)
#define AURALIS_P1_PIN_MOTOR     20            // D7  2N7000 gate via R13 100 ohm, R14 100k to GND (U0RXD: weak pull-up
                                               //     after reset; see p1SafeStateInit and the correction register)
#define AURALIS_P1_PIN_USB_DET   8             // D8  USB_DET: 5V -- 68k -- GPIO8 -- 100k -- GND    (STRAPPING pin)
#define AURALIS_P1_PIN_BUTTON    9             // D9  event button to GND (XIAO BOOT pull-up)  (STRAPPING / BOOT)
#if AURALIS_P1_WIRING_CONFIRMED
#define AURALIS_PIN_PROFILE       "perfboard_p1_wiring_confirmed"
#else
#define AURALIS_PIN_PROFILE       "perfboard_p1_provisional"
#endif
#define AURALIS_PINS_CONFIRMED    AURALIS_P1_WIRING_CONFIRMED
#define AURALIS_PIN_SDA           AURALIS_P1_PIN_SDA      // I2C is a bus, not an output: used in every P1 build
#define AURALIS_PIN_SCL           AURALIS_P1_PIN_SCL
#define AURALIS_PIN_PPG_INT       (-1)                      // interrupt wiring not confirmed (polled anyway)
#define AURALIS_PIN_MPU_INT       (-1)
#define AURALIS_EDA_SWITCHED      1                          // switched excitation (eda_excitation.h), series-sense
                                                             // conversion (eda_frontend.h EDA_TOPOLOGY_SERIES_SENSE)

#if (AURALIS_P1_EDA_EXCITATION_CONFIRMED || AURALIS_P1_FINGER_EDA_CONFIRMED || AURALIS_P1_POWER_SENSE_CONFIRMED || \
     AURALIS_P1_STATUS_LED_CONFIRMED || AURALIS_P1_MOTOR_CONFIRMED || AURALIS_P1_BENCH_EXCITATION) && \
    !AURALIS_P1_WIRING_CONFIRMED
#error "P1: a function confirmation flag is set before AURALIS_P1_WIRING_CONFIRMED (pin map not confirmed)"
#endif
#if AURALIS_P1_FINGER_EDA_CONFIRMED && !AURALIS_P1_EDA_EXCITATION_CONFIRMED
#error "P1: finger EDA needs the confirmed excitation network (AURALIS_P1_EDA_EXCITATION_CONFIRMED)"
#endif
#if AURALIS_P1_EDA_EXCITATION_CONFIRMED && !AURALIS_P1_POWER_SENSE_CONFIRMED && !AURALIS_P1_BENCH_EXCITATION
#error "P1: electrode excitation needs the confirmed USB/battery interlock (AURALIS_P1_POWER_SENSE_CONFIRMED)"
#endif
#if AURALIS_P1_BENCH_EXCITATION && !(defined(AURALIS_DIAGNOSTIC_BUILD) && AURALIS_DIAGNOSTIC_BUILD)
#error "P1: AURALIS_P1_BENCH_EXCITATION is for the diagnostic build on a resistor bench only"
#endif
#if AURALIS_P1_BENCH_EXCITATION && !AURALIS_P1_EDA_EXCITATION_CONFIRMED
#error "P1: the bench excitation configuration still needs the confirmed excitation network"
#endif
#if AURALIS_P1_MOTOR_CONFIRMED && !AURALIS_P1_POWER_SENSE_CONFIRMED
#error "P1: the motor needs the confirmed USB/battery interlock (AURALIS_P1_POWER_SENSE_CONFIRMED)"
#endif
#if AURALIS_P1_MOTOR_CONFIRMED && (AURALIS_P1_MOTOR_PWM_HZ < 100 || AURALIS_P1_MOTOR_PWM_HZ > 40000 || \
    AURALIS_P1_MOTOR_DUTY_PERMILLE < 1 || AURALIS_P1_MOTOR_DUTY_PERMILLE > 1000)
#error "P1: the motor needs an approved AURALIS_P1_MOTOR_PWM_HZ (100-40000) and AURALIS_P1_MOTOR_DUTY_PERMILLE (1-1000)"
#endif

// Effective permissions (compile time). Runtime interlocks (power_safety.h) apply on top of these.
#define AURALIS_P1_EXCITATION_PERMITTED (AURALIS_P1_EDA_EXCITATION_CONFIRMED)
#define AURALIS_P1_FINGER_PERMITTED     (AURALIS_P1_FINGER_EDA_CONFIRMED)
#define AURALIS_P1_POWER_SENSE          (AURALIS_P1_POWER_SENSE_CONFIRMED)
#define AURALIS_P1_BENCH_ONLY           (AURALIS_P1_BENCH_EXCITATION)
#if AURALIS_P1_EXCITATION_PERMITTED
#define AURALIS_PIN_EDA_EXC_W  AURALIS_P1_PIN_EXC_W
#define AURALIS_PIN_EDA_RET_W  AURALIS_P1_PIN_RET_W
#define AURALIS_PIN_EDA_EXC_F  AURALIS_P1_PIN_EXC_F    // configured as high-impedance inputs and never driven: finger
#define AURALIS_PIN_EDA_RET_F  AURALIS_P1_PIN_RET_F    // acquisition is disabled (the excitation module gets no finger pins)
#else
#define AURALIS_PIN_EDA_EXC_W  (-1)
#define AURALIS_PIN_EDA_RET_W  (-1)
#define AURALIS_PIN_EDA_EXC_F  (-1)
#define AURALIS_PIN_EDA_RET_F  (-1)
#endif
#if AURALIS_P1_POWER_SENSE
#define AURALIS_PIN_VBAT       AURALIS_P1_PIN_VBAT
#define AURALIS_PIN_USB_DET    AURALIS_P1_PIN_USB_DET
#else
#define AURALIS_PIN_VBAT       (-1)
#define AURALIS_PIN_USB_DET    (-1)
#endif
#if AURALIS_P1_STATUS_LED_CONFIRMED
#define AURALIS_PIN_STATUS_LED AURALIS_P1_PIN_LED
#else
#define AURALIS_PIN_STATUS_LED (-1)
#endif
#if AURALIS_P1_WIRING_CONFIRMED
#define AURALIS_PIN_BUTTON     AURALIS_P1_PIN_BUTTON   // input, no pull: events only
#else
#define AURALIS_PIN_BUTTON     (-1)
#endif
#if AURALIS_P1_MOTOR_CONFIRMED
#define AURALIS_PIN_ALERT      AURALIS_P1_PIN_MOTOR
#else
#define AURALIS_PIN_ALERT      (-1)                      // motor gate never configured or driven
#endif
#define AURALIS_ACTUATOR_PWM   1                          // motor backend: LEDC PWM switched through the GPIO matrix

#elif defined(ARDUINO_XIAO_ESP32C3)
#define AURALIS_BOARD_ID          "xiao_esp32c3"
#define AURALIS_BOARD_IS_ESP32C3  1
#define AURALIS_HW_REVISION       "generic"
#if AURALIS_XIAO_WIRING_CONFIRMED
#define AURALIS_PIN_PROFILE       "perfboard_confirmed"
#define AURALIS_PINS_CONFIRMED    1
#define AURALIS_PIN_SDA           AURALIS_XIAO_CONFIRMED_SDA
#define AURALIS_PIN_SCL           AURALIS_XIAO_CONFIRMED_SCL
#define AURALIS_PIN_ALERT         AURALIS_XIAO_CONFIRMED_ALERT
#define AURALIS_PIN_PPG_INT       AURALIS_XIAO_CONFIRMED_PPG_INT
#define AURALIS_PIN_MPU_INT       AURALIS_XIAO_CONFIRMED_MPU_INT
#if (AURALIS_XIAO_CONFIRMED_SDA < 0) || (AURALIS_XIAO_CONFIRMED_SCL < 0)
#error "AURALIS_XIAO_WIRING_CONFIRMED is 1 but the confirmed SDA/SCL GPIOs have not been entered in board_config.h"
#endif
#else
#define AURALIS_PIN_PROFILE       "compile_test"
#define AURALIS_PINS_CONFIRMED    0
#define AURALIS_PIN_SDA           6              // D4, board default SDA - wiring NOT confirmed
#define AURALIS_PIN_SCL           7              // D5, board default SCL - wiring NOT confirmed
#define AURALIS_PIN_ALERT         (-1)           // actuator disabled until its wiring is confirmed
#define AURALIS_PIN_PPG_INT       (-1)
#define AURALIS_PIN_MPU_INT       (-1)
#endif

#elif defined(ARDUINO_ESP32_DEV)
#define AURALIS_BOARD_ID          "esp32_devkit"
#define AURALIS_BOARD_IS_ESP32C3  0
#define AURALIS_HW_REVISION       "breadboard_v0.3"
#if AURALIS_HW_P1
#error "The P1 profile (AURALIS_HW_P1=1) exists only for the XIAO ESP32-C3"
#endif
#define AURALIS_PIN_PROFILE       "breadboard_schematic_v0.3"
#define AURALIS_PINS_CONFIRMED    0              // documented in the breadboard schematic; not physically validated
#define AURALIS_PIN_SDA           21
#define AURALIS_PIN_SCL           22
#define AURALIS_PIN_ALERT         25             // 330 ohm + LED to GND (schematic v0.3)
#define AURALIS_PIN_PPG_INT       (-1)
#define AURALIS_PIN_MPU_INT       (-1)

#else
#error "Unsupported board: build for esp32:esp32:XIAO_ESP32C3 (primary) or esp32:esp32:esp32 (legacy breadboard)"
#endif

// Defaults for the boards without the P1 functions (fixed-divider EDA, no power sense, LED / GPIO actuator).
#ifndef AURALIS_EDA_SWITCHED
#define AURALIS_EDA_SWITCHED      0
#define AURALIS_P1_EXCITATION_PERMITTED 0
#define AURALIS_P1_FINGER_PERMITTED     0
#define AURALIS_P1_POWER_SENSE          0
#define AURALIS_P1_BENCH_ONLY           0
#define AURALIS_PIN_EDA_EXC_W  (-1)
#define AURALIS_PIN_EDA_RET_W  (-1)
#define AURALIS_PIN_EDA_EXC_F  (-1)
#define AURALIS_PIN_EDA_RET_F  (-1)
#define AURALIS_PIN_VBAT       (-1)
#define AURALIS_PIN_USB_DET    (-1)
#define AURALIS_PIN_STATUS_LED (-1)
#define AURALIS_PIN_BUTTON     (-1)
#define AURALIS_ACTUATOR_PWM   0
#endif

// The physical actuator may be energised only with a pin AND a confirmed actuator path (and never in the diagnostic
// build, which the sketch enforces separately). XIAO: also requires the confirmed perfboard wiring. P1: the motor
// flag already requires the confirmed wiring and the power interlock (checked above).
#if defined(ARDUINO_XIAO_ESP32C3) && AURALIS_HW_P1
#define AURALIS_ACTUATOR_ENABLED  ((AURALIS_PIN_ALERT >= 0) && AURALIS_P1_MOTOR_CONFIRMED)
#elif defined(ARDUINO_XIAO_ESP32C3)
#define AURALIS_ACTUATOR_ENABLED  ((AURALIS_PIN_ALERT >= 0) && AURALIS_PINS_CONFIRMED && AURALIS_XIAO_ACTUATOR_CONFIRMED)
#else
#define AURALIS_ACTUATOR_ENABLED  ((AURALIS_PIN_ALERT >= 0) && AURALIS_DEVKIT_ACTUATOR_CONFIRMED)
#endif

// ---------------------------------------------------------------- compile-time pin checks
#ifdef __cplusplus
namespace auralis_board {
#if AURALIS_BOARD_IS_ESP32C3
// XIAO header: D0..D10 = GPIO2, 3, 4, 5, 6, 7, 21, 20, 8, 9, 10. GPIO11-17 (flash) and 18/19 (USB) are not broken out.
constexpr bool header_gpio(int p) { return (p >= 2 && p <= 10) || p == 20 || p == 21; }
constexpr bool unsafe_for_actuator(int p) { return p == 2 || p == 8 || p == 9 || p == 21; }
#else
// ESP32 DevKit: GPIO6-11 are the SPI flash, 34-39 are input only, 20/24/28-31 do not exist.
constexpr bool header_gpio(int p) {
  return p >= 0 && p <= 33 && !(p >= 6 && p <= 11) && p != 20 && p != 24 && !(p >= 28 && p <= 31);
}
constexpr bool unsafe_for_actuator(int p) { return p == 0 || p == 1 || p == 2 || p == 5 || p == 12 || p == 15; }
#endif
constexpr bool optional_ok(int p) { return p < 0 || header_gpio(p); }
constexpr bool distinct(int a, int b) { return a < 0 || b < 0 || a != b; }
}  // namespace auralis_board

static_assert(auralis_board::header_gpio(AURALIS_PIN_SDA), "SDA is not a usable GPIO on this board");
static_assert(auralis_board::header_gpio(AURALIS_PIN_SCL), "SCL is not a usable GPIO on this board");
static_assert(auralis_board::optional_ok(AURALIS_PIN_ALERT), "alert pin is not a usable GPIO on this board");
static_assert(AURALIS_PIN_ALERT < 0 || !auralis_board::unsafe_for_actuator(AURALIS_PIN_ALERT),
              "alert pin is a strapping or boot-log pin: it can change level during reset");
static_assert(auralis_board::optional_ok(AURALIS_PIN_PPG_INT), "MAX30100 INT is not a usable GPIO on this board");
static_assert(auralis_board::optional_ok(AURALIS_PIN_MPU_INT), "MPU6500 INT is not a usable GPIO on this board");
static_assert(auralis_board::distinct(AURALIS_PIN_SDA, AURALIS_PIN_SCL) &&
              auralis_board::distinct(AURALIS_PIN_ALERT, AURALIS_PIN_SDA) &&
              auralis_board::distinct(AURALIS_PIN_ALERT, AURALIS_PIN_SCL) &&
              auralis_board::distinct(AURALIS_PIN_PPG_INT, AURALIS_PIN_SDA) &&
              auralis_board::distinct(AURALIS_PIN_PPG_INT, AURALIS_PIN_SCL) &&
              auralis_board::distinct(AURALIS_PIN_PPG_INT, AURALIS_PIN_ALERT) &&
              auralis_board::distinct(AURALIS_PIN_MPU_INT, AURALIS_PIN_SDA) &&
              auralis_board::distinct(AURALIS_PIN_MPU_INT, AURALIS_PIN_SCL) &&
              auralis_board::distinct(AURALIS_PIN_MPU_INT, AURALIS_PIN_ALERT) &&
              auralis_board::distinct(AURALIS_PIN_MPU_INT, AURALIS_PIN_PPG_INT),
              "two functions are assigned to the same GPIO");

#if AURALIS_HW_P1
// P1: every documented assignment, whether or not it is enabled, is checked. The ESP32-C3 strapping pins
// (GPIO2/8/9) are approved ONLY for the input functions assigned to them (VBAT ADC, USB_DET, event button): firmware
// never drives them, and it cannot correct an external level that selects the wrong boot mode (hardware check).
// GPIO21 (ROM boot-log TX) carries only the status LED, never an electrode or the motor.
namespace auralis_board {
constexpr bool c3_strapping(int p) { return p == 2 || p == 8 || p == 9; }
constexpr int P1_PINS[11] = { AURALIS_P1_PIN_SDA, AURALIS_P1_PIN_SCL, AURALIS_P1_PIN_VBAT, AURALIS_P1_PIN_EXC_W,
                                AURALIS_P1_PIN_RET_W, AURALIS_P1_PIN_EXC_F, AURALIS_P1_PIN_RET_F, AURALIS_P1_PIN_LED,
                                AURALIS_P1_PIN_MOTOR, AURALIS_P1_PIN_USB_DET, AURALIS_P1_PIN_BUTTON };
constexpr bool p1_all_header() {
  for (int i = 0; i < 11; i++) if (!header_gpio(P1_PINS[i])) return false;
  return true;
}
constexpr bool p1_all_distinct() {
  for (int i = 0; i < 11; i++) for (int j = i + 1; j < 11; j++) if (P1_PINS[i] == P1_PINS[j]) return false;
  return true;
}
constexpr bool p1_driven_pin_ok(int p) { return !c3_strapping(p) && p != 21; }   // excitation / return / motor
}  // namespace auralis_board
static_assert(auralis_board::p1_all_header(), "P1: a pin is not broken out on the XIAO header");
static_assert(auralis_board::p1_all_distinct(), "P1: two functions are assigned to the same GPIO");
static_assert(auralis_board::p1_driven_pin_ok(AURALIS_P1_PIN_EXC_W) && auralis_board::p1_driven_pin_ok(AURALIS_P1_PIN_RET_W) &&
              auralis_board::p1_driven_pin_ok(AURALIS_P1_PIN_EXC_F) && auralis_board::p1_driven_pin_ok(AURALIS_P1_PIN_RET_F),
              "P1: an electrode excitation / return pin is a strapping or boot-log pin");
static_assert(!auralis_board::unsafe_for_actuator(AURALIS_P1_PIN_MOTOR),
              "P1: the motor gate is on a strapping or boot-log pin");
static_assert(auralis_board::c3_strapping(AURALIS_P1_PIN_VBAT) && auralis_board::c3_strapping(AURALIS_P1_PIN_USB_DET) &&
              auralis_board::c3_strapping(AURALIS_P1_PIN_BUTTON),
              "P1: strapping-pin approval list no longer matches the assignments (re-review boot levels)");
static_assert(AURALIS_PIN_ALERT < 0 || AURALIS_PIN_ALERT == AURALIS_P1_PIN_MOTOR, "P1: actuator is not the motor pin");
#endif
#endif  // __cplusplus

#endif  // AURALIS_BOARD_CONFIG_H
