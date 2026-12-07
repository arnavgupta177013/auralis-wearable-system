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

  Interrupt lines: the firmware polls the MAX30100 FIFO and the MPU6500, so their INT pins are not used. If they are
  wired, enter them below so that they are checked for conflicts; the firmware never configures them (input).
  EDA, NTC temperature and supply sensing are ADS1115 channels (I2C): they use no ESP32 GPIO.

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

// ---------------------------------------------------------------- profile selection
#if defined(ARDUINO_XIAO_ESP32C3)
#define AURALIS_BOARD_ID          "xiao_esp32c3"
#define AURALIS_BOARD_IS_ESP32C3  1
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

// The physical actuator may be energised only with a pin AND a confirmed actuator path (and never in the diagnostic
// build, which the sketch enforces separately). XIAO: also requires the confirmed perfboard wiring.
#if defined(ARDUINO_XIAO_ESP32C3)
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
#endif  // __cplusplus

#endif  // AURALIS_BOARD_CONFIG_H
