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
      DISABLED (-1): no GPIO is ever driven as an actuator. Not for the assembled perfboard: its XIAO reports GPIO6 /
      GPIO7 unusable and runs I2C on GPIO5 / GPIO10 (use the as-built profile).
    perfboard_confirmed (AURALIS_XIAO_WIRING_CONFIRMED 1)
      Enter the GPIO numbers read from the physically inspected perfboard below, then set the flag to 1. Leave
      AURALIS_XIAO_CONFIRMED_ALERT at -1 unless the actuator wiring (driver, gate pull-down, supply) has been
      inspected and approved. Editing this file changes the firmware source digest, so evidence logs identify the
      pin configuration they were recorded with.

    perfboard_p4_as_built_* (AURALIS_HW_P4_AS_BUILT 1; firmware_build.py --board xiao_esp32c3_p4_as_built)
      The XIAO ESP32-C3 perfboard P4 AS ASSEMBLED by the hardware owner (firmware hand-over of 14 Dec 2026). The
      circuit is the P4 circuit (assembly manual rev P4, 12 Dec 2026): series-sense switched wrist EDA (EXC -- 100k --
      skin -- node/AIN0 -- 330k -- RET), USB detection, status LED, event button, 2N7000 low-side haptic motor driver,
      MPU6500 or MPU6050 motion module (motion_sensor.h). It differs from the P4 manual in its pin map and capabilities:
        - I2C on GPIO5 (SDA, pad D3) and GPIO10 (SCL, pad D10): GPIO6 / GPIO7 are reported unusable on this XIAO;
        - status LED on GPIO2 (pad D0, STRAPPING pin), active HIGH through a reported 290 ohm resistor: GPIO21 is
          reported stuck at 0 V on this XIAO;
        - NO battery-voltage divider: battery voltage cannot be measured (AURALIS_BATTERY_SENSE_NOT_FITTED);
        - NO finger EDA: its pins are now the I2C bus.
      This is not a new hardware revision (no "P5" has been issued); it is the identity of this assembled board.
      Every function has a documented pin (AURALIS_P4_AS_BUILT_PIN_*) and an EFFECTIVE pin (AURALIS_PIN_*) that stays
      -1 - the firmware never touches the GPIO - until that function's own confirmation flag is set. The I2C bus is the
      exception (a bus, never an output). All flags default to 0, so the default build drives no GPIO, never energises
      an electrode and never drives the motor. See "As-built confirmation flags" below.

  Interrupt lines: the firmware polls the MAX30100 FIFO and the motion sensor, so their INT pins are not used. If they are
  wired, enter them below so that they are checked for conflicts; the firmware never configures them (input).
  EDA, NTC temperature and supply sensing are ADS1115 channels (I2C): they use no ESP32 GPIO.

  Hardware lineage (do not mix): ESP32 DevKit breadboard v0.3 (legacy) -> XIAO ESP32-C3 perfboard P1 (retired) ->
  XIAO ESP32-C3 perfboard P4 as designed (retired) -> XIAO ESP32-C3 perfboard P4 as built (current) -> custom PCB
  "Rev C" (future, planned from January 2027; NOT implemented here; it keeps I2C on GPIO6/7 and the LED on GPIO21 on a
  different XIAO). Retired profiles are refused below and their confirmation flags never carry over: the earlier
  provisional "Rev C perfboard" (AURALIS_HW_REVC, board xiao_esp32c3_revc; superseded EDA topology; historical builds
  reproducible from commit 54f14a0), perfboard P1 (AURALIS_HW_P1 / AURALIS_P1_*, board xiao_esp32c3_p1; historical
  builds from commit 3437875) and the as-designed P4 pin map (AURALIS_HW_P4 / AURALIS_P4_*, board xiao_esp32c3_p4;
  I2C, LED and battery sense differ from the assembled board; historical builds from commit 72ed46a).

  Checks (compile time, static_assert): every pin is a GPIO broken out on the board header; on the ESP32-C3 the
  SPI-flash pins (GPIO11-17) and USB D-/D+ (GPIO18/19) are refused; the actuator may not use a strapping pin
  (C3: GPIO2/8/9; ESP32: GPIO0/2/5/12/15) or the ROM boot-log UART TX pin (C3: GPIO21; ESP32: GPIO1), because those
  pins can change level during reset and boot; no two functions may share a pin, and no other function may use an
  I2C pin. As-built profile: no assignment may use the pads reported unusable on this XIAO (GPIO6, GPIO7, GPIO21).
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
#define AURALIS_XIAO_CONFIRMED_MPU_INT (-1)      // MPU6500/6050 INT if wired (unused by the firmware); -1 = not wired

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
#error "AURALIS_HW_REVC / AURALIS_REVC_* belong to the retired provisional profile (superseded EDA topology). Use the as-built P4 perfboard profile (AURALIS_HW_P4_AS_BUILT, AURALIS_P4_AS_BUILT_* flags, re-confirmed on the assembled board); Rev C now names the future custom PCB, which is not implemented."
#endif

// ---------------------------------------------------------------- retired perfboard P1 profile (refused)
// P4 replaced P1 (assembly manual rev P4: USB_DET divider 200k / 330k instead of 68k / 100k, MPU6500 or MPU6050
// module). No alias: a P1 flag is never read as a later flag, and P1 confirmations do not carry over.
#if defined(AURALIS_HW_P1) || defined(AURALIS_P1_WIRING_CONFIRMED) || defined(AURALIS_P1_EDA_EXCITATION_CONFIRMED) || \
    defined(AURALIS_P1_FINGER_EDA_CONFIRMED) || defined(AURALIS_P1_POWER_SENSE_CONFIRMED) || \
    defined(AURALIS_P1_STATUS_LED_CONFIRMED) || defined(AURALIS_P1_MOTOR_CONFIRMED) || \
    defined(AURALIS_P1_MOTOR_PWM_HZ) || defined(AURALIS_P1_MOTOR_DUTY_PERMILLE) || defined(AURALIS_P1_BENCH_EXCITATION)
#error "AURALIS_HW_P1 / AURALIS_P1_* belong to the retired perfboard P1 profile. Use the as-built P4 perfboard profile (AURALIS_HW_P4_AS_BUILT, AURALIS_P4_AS_BUILT_* flags, firmware_build.py --board xiao_esp32c3_p4_as_built); every flag must be confirmed again on the assembled board."
#endif

// ---------------------------------------------------------------- retired as-designed P4 profile (refused)
// The assembled P4 board differs from the P4 manual's pin map (I2C GPIO5/10 instead of 6/7, LED GPIO2 instead of 21,
// no battery divider, no finger EDA). No alias: an as-designed P4 flag is never read as an as-built flag, because each
// confirmation was given for the documented pin map. Historical builds: commit 72ed46a.
#if defined(AURALIS_HW_P4) || defined(AURALIS_P4_WIRING_CONFIRMED) || defined(AURALIS_P4_EDA_EXCITATION_CONFIRMED) || \
    defined(AURALIS_P4_FINGER_EDA_CONFIRMED) || defined(AURALIS_P4_POWER_SENSE_CONFIRMED) || \
    defined(AURALIS_P4_STATUS_LED_CONFIRMED) || defined(AURALIS_P4_MOTOR_CONFIRMED) || \
    defined(AURALIS_P4_MOTOR_PWM_HZ) || defined(AURALIS_P4_MOTOR_DUTY_PERMILLE) || defined(AURALIS_P4_BENCH_EXCITATION)
#error "AURALIS_HW_P4 / AURALIS_P4_* belong to the retired as-designed P4 profile (pin map of the assembly manual). Use the as-built profile (AURALIS_HW_P4_AS_BUILT, AURALIS_P4_AS_BUILT_* flags, firmware_build.py --board xiao_esp32c3_p4_as_built) and confirm each function again on the assembled board."
#endif

// ---------------------------------------------------------------- functions the as-built board does not have (refused)
#if defined(AURALIS_P4_AS_BUILT_FINGER_EDA_CONFIRMED)
#error "The as-built perfboard has no finger EDA: GPIO5 / GPIO10 carry the I2C bus. No finger flag exists."
#endif
#if defined(AURALIS_P4_AS_BUILT_POWER_SENSE_CONFIRMED) || defined(AURALIS_P4_AS_BUILT_BATTERY_SENSE_CONFIRMED) || \
    defined(AURALIS_P4_AS_BUILT_PIN_VBAT)
#error "The as-built perfboard has no battery-voltage divider: battery voltage cannot be measured or confirmed. Only USB detection exists (AURALIS_P4_AS_BUILT_USB_DETECT_CONFIRMED)."
#endif

// ---------------------------------------------------------------- as-built confirmation flags (all 0 = nothing driven)
// Each flag is set to 1 only by the hardware owner after the check named in the hardware validation guide (section
// "As-built P4 perfboard") has been done on THIS assembled board. Compiling never confirms anything.
#ifndef AURALIS_HW_P4_AS_BUILT
#define AURALIS_HW_P4_AS_BUILT 0                       // 1 = XIAO ESP32-C3 perfboard P4 as built (XIAO ESP32-C3 only)
#endif
#ifndef AURALIS_P4_AS_BUILT_WIRING_CONFIRMED
#define AURALIS_P4_AS_BUILT_WIRING_CONFIRMED 0         // as-built pin map continuity-checked on the assembled board
#endif
#ifndef AURALIS_P4_AS_BUILT_EDA_EXCITATION_CONFIRMED
#define AURALIS_P4_AS_BUILT_EDA_EXCITATION_CONFIRMED 0 // wrist EXC/RET network, resistors and settle measured on a bench
#endif
#ifndef AURALIS_P4_AS_BUILT_USB_DETECT_CONFIRMED
#define AURALIS_P4_AS_BUILT_USB_DETECT_CONFIRMED 0     // USB_DET divider on GPIO8 and its boot level checked (there is
#endif                                                 // no battery divider: this confirms USB detection only)
#ifndef AURALIS_P4_AS_BUILT_STATUS_LED_CONFIRMED
#define AURALIS_P4_AS_BUILT_STATUS_LED_CONFIRMED 0     // LED + series resistor on GPIO2 (strapping pin) and boot checked
#endif
#ifndef AURALIS_P4_AS_BUILT_MOTOR_CONFIRMED
#define AURALIS_P4_AS_BUILT_MOTOR_CONFIRMED 0          // motor, 2N7000, gate pull-down, flyback diode, ratings verified
#endif
#ifndef AURALIS_P4_AS_BUILT_MOTOR_PWM_HZ
#define AURALIS_P4_AS_BUILT_MOTOR_PWM_HZ 0             // no default: enter the frequency approved for the fitted motor
#endif
#ifndef AURALIS_P4_AS_BUILT_MOTOR_DUTY_PERMILLE
#define AURALIS_P4_AS_BUILT_MOTOR_DUTY_PERMILLE 0      // no default: enter the approved duty
#endif
#ifndef AURALIS_P4_AS_BUILT_BENCH_EXCITATION
#define AURALIS_P4_AS_BUILT_BENCH_EXCITATION 0         // BENCH ONLY (resistor fixtures, never a person): diagnostic build
#endif                                                 // may excite the electrodes without the battery-only interlock

#if !AURALIS_HW_P4_AS_BUILT && (AURALIS_P4_AS_BUILT_WIRING_CONFIRMED || AURALIS_P4_AS_BUILT_EDA_EXCITATION_CONFIRMED || \
    AURALIS_P4_AS_BUILT_USB_DETECT_CONFIRMED || AURALIS_P4_AS_BUILT_STATUS_LED_CONFIRMED || \
    AURALIS_P4_AS_BUILT_MOTOR_CONFIRMED || AURALIS_P4_AS_BUILT_BENCH_EXCITATION)
#error "AURALIS_P4_AS_BUILT_* flags are set but the as-built profile is not selected (AURALIS_HW_P4_AS_BUILT=1)"
#endif

// ---------------------------------------------------------------- profile selection
#if defined(ARDUINO_XIAO_ESP32C3) && AURALIS_HW_P4_AS_BUILT
#define AURALIS_BOARD_ID          "xiao_esp32c3_p4_as_built"
#define AURALIS_BOARD_IS_ESP32C3  1
#define AURALIS_HW_REVISION       "perfboard_p4_as_built"
#define AURALIS_P4_FAMILY         1      // P4 circuit family: switched EDA, USB interlock, LED, button, PWM motor
#if AURALIS_XIAO_WIRING_CONFIRMED || AURALIS_XIAO_ACTUATOR_CONFIRMED
#error "AURALIS_XIAO_* flags belong to the generic XIAO profile; the as-built profile uses AURALIS_P4_AS_BUILT_* flags"
#endif
// Reported as-built assignments (GPIO numbers; XIAO pad in brackets). Source: firmware hand-over of 14 Dec 2026
// (hardware owner), circuit from assembly manual rev P4. ADS1115 at 0x48 (ADDR to GND): AIN0 wrist node, AIN1 NTC,
// AIN3 wired to 3V3 (ratiometric reference); AIN2 (former finger node) is not acquired.
#define AURALIS_P4_AS_BUILT_PIN_SDA       5    // D3  I2C SDA, 2.2k to 3V3 (MAX30100 0x57, MPU6500/6050 0x68, ADS1115 0x48)
#define AURALIS_P4_AS_BUILT_PIN_SCL       10   // D10 I2C SCL, 2.2k to 3V3
#define AURALIS_P4_AS_BUILT_PIN_LED       2    // D0  status LED, active HIGH, 290 ohm reported (STRAPPING pin)
#define AURALIS_P4_AS_BUILT_PIN_EXC_W     3    // D1  wrist EXC: GPIO3 -- R3 100k -- E1 (skin) E2 = node AIN0
#define AURALIS_P4_AS_BUILT_PIN_RET_W     4    // D2  wrist RET: node AIN0 -- R4 330k -- GPIO4
#define AURALIS_P4_AS_BUILT_PIN_MOTOR     20   // D7  2N7000 gate via R13 100 ohm, R14 100k to GND (U0RXD: weak pull-up
                                               //     after reset; see p4SafeStateInit and register C11)
#define AURALIS_P4_AS_BUILT_PIN_USB_DET   8    // D8  USB_DET: 5V -- R10 200k -- GPIO8 -- R11 330k -- GND (STRAPPING pin;
                                               //     ~3.11 V at 5.0 V, source ~125 kOhm: never enable an internal pull)
#define AURALIS_P4_AS_BUILT_PIN_BUTTON    9    // D9  event button to GND (XIAO BOOT pull-up)  (STRAPPING / BOOT)
// Pads reported unusable on THIS XIAO (D4 and D5 read 3.3 V, D6 reads 0 V whatever is driven; reflow did not help).
// No function is assigned to them. GPIO21 (U0TXD) is additionally released after boot (p4SafeStateInit): the ROM
// leaves the UART TX driver idling HIGH on a pad that reads 0 V. Remapping does not make the other pads reliable.
#define AURALIS_P4_AS_BUILT_UNUSABLE_GPIO_A 6  // D4
#define AURALIS_P4_AS_BUILT_UNUSABLE_GPIO_B 7  // D5
#define AURALIS_P4_AS_BUILT_UNUSABLE_GPIO_C 21 // D6 (U0TXD, boot log)
#if AURALIS_P4_AS_BUILT_WIRING_CONFIRMED
#define AURALIS_PIN_PROFILE       "perfboard_p4_as_built_wiring_confirmed"
#else
#define AURALIS_PIN_PROFILE       "perfboard_p4_as_built_provisional"
#endif
#define AURALIS_PINS_CONFIRMED    AURALIS_P4_AS_BUILT_WIRING_CONFIRMED
#define AURALIS_PIN_SDA           AURALIS_P4_AS_BUILT_PIN_SDA   // I2C is a bus, not an output: used in every build
#define AURALIS_PIN_SCL           AURALIS_P4_AS_BUILT_PIN_SCL
#define AURALIS_PIN_PPG_INT       (-1)                          // interrupt wiring not reported (polled anyway)
#define AURALIS_PIN_MPU_INT       (-1)
#define AURALIS_EDA_SWITCHED      1                              // switched excitation (eda_excitation.h), series-sense
                                                                 // conversion (eda_frontend.h EDA_TOPOLOGY_SERIES_SENSE)
#define AURALIS_BATTERY_SENSE_NOT_FITTED 1                       // no VBAT divider: power_safety.h reports not_fitted

#if (AURALIS_P4_AS_BUILT_EDA_EXCITATION_CONFIRMED || AURALIS_P4_AS_BUILT_USB_DETECT_CONFIRMED || \
     AURALIS_P4_AS_BUILT_STATUS_LED_CONFIRMED || AURALIS_P4_AS_BUILT_MOTOR_CONFIRMED || \
     AURALIS_P4_AS_BUILT_BENCH_EXCITATION) && !AURALIS_P4_AS_BUILT_WIRING_CONFIRMED
#error "As-built: a function confirmation flag is set before AURALIS_P4_AS_BUILT_WIRING_CONFIRMED (pin map not confirmed)"
#endif
#if AURALIS_P4_AS_BUILT_EDA_EXCITATION_CONFIRMED && !AURALIS_P4_AS_BUILT_USB_DETECT_CONFIRMED && \
    !AURALIS_P4_AS_BUILT_BENCH_EXCITATION
#error "As-built: electrode excitation needs the confirmed USB detection (AURALIS_P4_AS_BUILT_USB_DETECT_CONFIRMED)"
#endif
#if AURALIS_P4_AS_BUILT_BENCH_EXCITATION && !(defined(AURALIS_DIAGNOSTIC_BUILD) && AURALIS_DIAGNOSTIC_BUILD)
#error "As-built: AURALIS_P4_AS_BUILT_BENCH_EXCITATION is for the diagnostic build on a resistor bench only"
#endif
#if AURALIS_P4_AS_BUILT_BENCH_EXCITATION && !AURALIS_P4_AS_BUILT_EDA_EXCITATION_CONFIRMED
#error "As-built: the bench excitation configuration still needs the confirmed excitation network"
#endif
#if AURALIS_P4_AS_BUILT_MOTOR_CONFIRMED && !AURALIS_P4_AS_BUILT_USB_DETECT_CONFIRMED
#error "As-built: the motor needs the confirmed USB detection (AURALIS_P4_AS_BUILT_USB_DETECT_CONFIRMED)"
#endif
#if AURALIS_P4_AS_BUILT_MOTOR_CONFIRMED && (AURALIS_P4_AS_BUILT_MOTOR_PWM_HZ < 100 || \
    AURALIS_P4_AS_BUILT_MOTOR_PWM_HZ > 40000 || AURALIS_P4_AS_BUILT_MOTOR_DUTY_PERMILLE < 1 || \
    AURALIS_P4_AS_BUILT_MOTOR_DUTY_PERMILLE > 1000)
#error "As-built: the motor needs an approved AURALIS_P4_AS_BUILT_MOTOR_PWM_HZ (100-40000) and _MOTOR_DUTY_PERMILLE (1-1000)"
#endif

// Effective permissions (compile time). Runtime interlocks (power_safety.h) apply on top of these: without a battery
// measurement the battery-only condition can never be established, so monitoring, normal-build excitation and the
// motor stay inhibited at run time whatever is confirmed here (only the diagnostic bench configuration bypasses it).
#define AURALIS_P4_EXCITATION_PERMITTED (AURALIS_P4_AS_BUILT_EDA_EXCITATION_CONFIRMED)
#define AURALIS_P4_FINGER_PERMITTED     0           // no finger channel on this board
#define AURALIS_P4_POWER_SENSE          (AURALIS_P4_AS_BUILT_USB_DETECT_CONFIRMED)   // USB detection only
#define AURALIS_P4_BENCH_ONLY           (AURALIS_P4_AS_BUILT_BENCH_EXCITATION)
#define AURALIS_MOTOR_CONFIRMED         (AURALIS_P4_AS_BUILT_MOTOR_CONFIRMED)
#define AURALIS_MOTOR_PWM_HZ            AURALIS_P4_AS_BUILT_MOTOR_PWM_HZ
#define AURALIS_MOTOR_DUTY_PERMILLE     AURALIS_P4_AS_BUILT_MOTOR_DUTY_PERMILLE
#if AURALIS_P4_EXCITATION_PERMITTED
#define AURALIS_PIN_EDA_EXC_W  AURALIS_P4_AS_BUILT_PIN_EXC_W
#define AURALIS_PIN_EDA_RET_W  AURALIS_P4_AS_BUILT_PIN_RET_W
#else
#define AURALIS_PIN_EDA_EXC_W  (-1)
#define AURALIS_PIN_EDA_RET_W  (-1)
#endif
#define AURALIS_PIN_EDA_EXC_F  (-1)                 // never configured: GPIO5 / GPIO10 are the I2C bus
#define AURALIS_PIN_EDA_RET_F  (-1)
#define AURALIS_PIN_VBAT       (-1)                 // not fitted: GPIO2 is the status LED, never an ADC input
#if AURALIS_P4_POWER_SENSE
#define AURALIS_PIN_USB_DET    AURALIS_P4_AS_BUILT_PIN_USB_DET
#else
#define AURALIS_PIN_USB_DET    (-1)
#endif
#if AURALIS_P4_AS_BUILT_STATUS_LED_CONFIRMED
#define AURALIS_PIN_STATUS_LED AURALIS_P4_AS_BUILT_PIN_LED
#else
#define AURALIS_PIN_STATUS_LED (-1)
#endif
#define AURALIS_STATUS_LED_ACTIVE_HIGH 1            // reported: GPIO2 -- 290 ohm -- LED -- GND (HIGH = on)
#if AURALIS_P4_AS_BUILT_WIRING_CONFIRMED
#define AURALIS_PIN_BUTTON     AURALIS_P4_AS_BUILT_PIN_BUTTON   // input, no pull: events only
#else
#define AURALIS_PIN_BUTTON     (-1)
#endif
#if AURALIS_MOTOR_CONFIRMED
#define AURALIS_PIN_ALERT      AURALIS_P4_AS_BUILT_PIN_MOTOR
#else
#define AURALIS_PIN_ALERT      (-1)                 // motor gate never configured or driven
#endif
#define AURALIS_ACTUATOR_PWM   1                    // motor backend: LEDC PWM switched through the GPIO matrix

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
#if AURALIS_HW_P4_AS_BUILT
#error "The as-built perfboard profile (AURALIS_HW_P4_AS_BUILT=1) exists only for the XIAO ESP32-C3"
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

// Defaults for the boards without the P4-family functions (fixed-divider EDA, no power sense, LED / GPIO actuator).
// Their battery state is "not_sensed" (no power sensing at all), as before; only the as-built profile says
// "not_fitted".
#ifndef AURALIS_EDA_SWITCHED
#define AURALIS_EDA_SWITCHED      0
#define AURALIS_P4_FAMILY         0
#define AURALIS_P4_EXCITATION_PERMITTED 0
#define AURALIS_P4_FINGER_PERMITTED     0
#define AURALIS_P4_POWER_SENSE          0
#define AURALIS_P4_BENCH_ONLY           0
#define AURALIS_BATTERY_SENSE_NOT_FITTED 0
#define AURALIS_MOTOR_CONFIRMED         0
#define AURALIS_MOTOR_PWM_HZ            0
#define AURALIS_MOTOR_DUTY_PERMILLE     0
#define AURALIS_PIN_EDA_EXC_W  (-1)
#define AURALIS_PIN_EDA_RET_W  (-1)
#define AURALIS_PIN_EDA_EXC_F  (-1)
#define AURALIS_PIN_EDA_RET_F  (-1)
#define AURALIS_PIN_VBAT       (-1)
#define AURALIS_PIN_USB_DET    (-1)
#define AURALIS_PIN_STATUS_LED (-1)
#define AURALIS_STATUS_LED_ACTIVE_HIGH 1
#define AURALIS_PIN_BUTTON     (-1)
#define AURALIS_ACTUATOR_PWM   0
#endif

// The physical actuator may be energised only with a pin AND a confirmed actuator path (and never in the diagnostic
// build, which the sketch enforces separately). XIAO: also requires the confirmed perfboard wiring. As-built: the
// motor flag already requires the confirmed wiring and USB detection (checked above); at run time the battery-only
// interlock can never be satisfied without a battery measurement, so even a confirmed motor is never commanded.
#if defined(ARDUINO_XIAO_ESP32C3) && AURALIS_HW_P4_AS_BUILT
#define AURALIS_ACTUATOR_ENABLED  ((AURALIS_PIN_ALERT >= 0) && AURALIS_MOTOR_CONFIRMED)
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
// Every effective pin other than the I2C pair: none may be an I2C pin (a later pinMode / gpio_config on SDA or SCL
// detaches the pin from the I2C peripheral; the hand-over reports an all-zero bus after exactly that).
constexpr int OTHER_PINS[11] = { AURALIS_PIN_ALERT, AURALIS_PIN_PPG_INT, AURALIS_PIN_MPU_INT, AURALIS_PIN_EDA_EXC_W,
                                 AURALIS_PIN_EDA_RET_W, AURALIS_PIN_EDA_EXC_F, AURALIS_PIN_EDA_RET_F, AURALIS_PIN_VBAT,
                                 AURALIS_PIN_USB_DET, AURALIS_PIN_STATUS_LED, AURALIS_PIN_BUTTON };
constexpr bool i2c_pins_exclusive() {
  for (int i = 0; i < 11; i++)
    if (OTHER_PINS[i] >= 0 && (OTHER_PINS[i] == AURALIS_PIN_SDA || OTHER_PINS[i] == AURALIS_PIN_SCL)) return false;
  return true;
}
}  // namespace auralis_board

static_assert(auralis_board::header_gpio(AURALIS_PIN_SDA), "SDA is not a usable GPIO on this board");
static_assert(auralis_board::header_gpio(AURALIS_PIN_SCL), "SCL is not a usable GPIO on this board");
static_assert(auralis_board::optional_ok(AURALIS_PIN_ALERT), "alert pin is not a usable GPIO on this board");
static_assert(AURALIS_PIN_ALERT < 0 || !auralis_board::unsafe_for_actuator(AURALIS_PIN_ALERT),
              "alert pin is a strapping or boot-log pin: it can change level during reset");
static_assert(auralis_board::optional_ok(AURALIS_PIN_PPG_INT), "MAX30100 INT is not a usable GPIO on this board");
static_assert(auralis_board::optional_ok(AURALIS_PIN_MPU_INT), "motion sensor INT is not a usable GPIO on this board");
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
static_assert(auralis_board::i2c_pins_exclusive(), "an I2C pin is also assigned to another function");

#if AURALIS_HW_P4_AS_BUILT
// As-built: every reported assignment, whether or not it is enabled, is checked.
//  - Pads reported unusable on this XIAO (GPIO6, GPIO7, GPIO21) carry no function.
//  - Driven pins (electrode excitation / return, motor gate) are not strapping, boot-log or unusable pins.
//  - Strapping pins (GPIO2/8/9) carry exactly: the status LED (GPIO2, an OUTPUT, driven only after boot; GPIO2 does
//    not select the ESP32-C3 boot mode, datasheet note, register C15), USB_DET (GPIO8, input only) and the event
//    button (GPIO9, input only). Firmware cannot correct an external level that disturbs boot (hardware check).
//  - No battery divider and no finger channel: their effective pins are -1.
namespace auralis_board {
constexpr bool c3_strapping(int p) { return p == 2 || p == 8 || p == 9; }
constexpr bool asb_unusable(int p) {
  return p == AURALIS_P4_AS_BUILT_UNUSABLE_GPIO_A || p == AURALIS_P4_AS_BUILT_UNUSABLE_GPIO_B ||
         p == AURALIS_P4_AS_BUILT_UNUSABLE_GPIO_C;
}
constexpr int ASB_PINS[8] = { AURALIS_P4_AS_BUILT_PIN_SDA, AURALIS_P4_AS_BUILT_PIN_SCL, AURALIS_P4_AS_BUILT_PIN_LED,
                              AURALIS_P4_AS_BUILT_PIN_EXC_W, AURALIS_P4_AS_BUILT_PIN_RET_W,
                              AURALIS_P4_AS_BUILT_PIN_MOTOR, AURALIS_P4_AS_BUILT_PIN_USB_DET,
                              AURALIS_P4_AS_BUILT_PIN_BUTTON };
constexpr bool asb_all_header() {
  for (int i = 0; i < 8; i++) if (!header_gpio(ASB_PINS[i])) return false;
  return true;
}
constexpr bool asb_all_distinct() {
  for (int i = 0; i < 8; i++) for (int j = i + 1; j < 8; j++) if (ASB_PINS[i] == ASB_PINS[j]) return false;
  return true;
}
constexpr bool asb_none_unusable() {
  for (int i = 0; i < 8; i++) if (asb_unusable(ASB_PINS[i])) return false;
  return true;
}
constexpr bool asb_driven_pin_ok(int p) { return !c3_strapping(p) && p != 21 && !asb_unusable(p); }
}  // namespace auralis_board
static_assert(AURALIS_P4_AS_BUILT_UNUSABLE_GPIO_A == 6 && AURALIS_P4_AS_BUILT_UNUSABLE_GPIO_B == 7 &&
              AURALIS_P4_AS_BUILT_UNUSABLE_GPIO_C == 21, "As-built: the reported unusable pads are GPIO6, GPIO7, GPIO21");
static_assert(auralis_board::asb_all_header(), "As-built: a pin is not broken out on the XIAO header");
static_assert(auralis_board::asb_all_distinct(), "As-built: two functions are assigned to the same GPIO");
static_assert(auralis_board::asb_none_unusable(), "As-built: a function is assigned to a pad reported unusable");
static_assert(auralis_board::asb_driven_pin_ok(AURALIS_P4_AS_BUILT_PIN_EXC_W) &&
              auralis_board::asb_driven_pin_ok(AURALIS_P4_AS_BUILT_PIN_RET_W),
              "As-built: an electrode excitation / return pin is a strapping, boot-log or unusable pin");
static_assert(auralis_board::asb_driven_pin_ok(AURALIS_P4_AS_BUILT_PIN_MOTOR) &&
              !auralis_board::unsafe_for_actuator(AURALIS_P4_AS_BUILT_PIN_MOTOR),
              "As-built: the motor gate is on a strapping, boot-log or unusable pin");
static_assert(auralis_board::c3_strapping(AURALIS_P4_AS_BUILT_PIN_LED) &&
              auralis_board::c3_strapping(AURALIS_P4_AS_BUILT_PIN_USB_DET) &&
              auralis_board::c3_strapping(AURALIS_P4_AS_BUILT_PIN_BUTTON) &&
              !auralis_board::c3_strapping(AURALIS_P4_AS_BUILT_PIN_SDA) &&
              !auralis_board::c3_strapping(AURALIS_P4_AS_BUILT_PIN_SCL),
              "As-built: strapping-pin approval list no longer matches the assignments (re-review boot levels)");
static_assert(AURALIS_PIN_VBAT < 0 && AURALIS_BATTERY_SENSE_NOT_FITTED,
              "As-built: no battery divider is fitted; GPIO2 must never be a battery ADC input");
static_assert(AURALIS_PIN_EDA_EXC_F < 0 && AURALIS_PIN_EDA_RET_F < 0 && !AURALIS_P4_FINGER_PERMITTED,
              "As-built: no finger EDA (its pins are the I2C bus)");
static_assert(AURALIS_PIN_ALERT < 0 || AURALIS_PIN_ALERT == AURALIS_P4_AS_BUILT_PIN_MOTOR,
              "As-built: actuator is not the motor pin");
static_assert(AURALIS_STATUS_LED_ACTIVE_HIGH == 1, "As-built: the status LED is reported active HIGH");
#endif
#endif  // __cplusplus

#endif  // AURALIS_BOARD_CONFIG_H
