/*
 * Host harness for the sketch's actuator glue: the region of auralis_model_d.ino between ">>> actuator glue" and
 * "<<< actuator glue" (extracted by tests/test_embedded_reliability.py into actuator_glue_extract.inc), compiled
 * with the real board_config.h and alert_manager.h against a fake GPIO, esp_timer and critical section.
 *
 *   usage: actuator_glue_host <scenario>       output: "PASS <name>" / "FAIL <name>"; exit code = failures
 *
 * It checks the wiring and the compile-time gating of the production code. It says nothing about the real esp_timer
 * dispatch latency, the GPIO or any external circuit.
 *
 * Rev C PWM backend (AURALIS_ACTUATOR_PWM): the fake GPIO matrix and LEDC model "energised" as: pin routed to the
 * LEDC signal AND a non-zero duty set. Routing the pin back to the GPIO output (latch LOW) is "off" whatever the LEDC
 * does. Extra checks: initialisation never energises, the duty is never changed while the pin is routed to LEDC,
 * and a PWM set-up error latches the actuator fault.
 */
#ifdef _MSC_VER                                 /* held builds use none of the fake timer; CHECK(constant) is meant */
#pragma warning(disable: 4127 4505)
#else
#pragma GCC diagnostic ignored "-Wunused-function"
#endif
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

/* ------------------------------------------------------------------ fake Arduino / ESP-IDF */
typedef int esp_err_t;
#define ESP_OK 0
#define ESP_ERR_NO_MEM 0x101
#define ESP_ERR_INVALID_ARG 0x102
#define ESP_ERR_INVALID_STATE 0x103
#define LOW 0
#define HIGH 1
#define OUTPUT 1
typedef struct fake_timer *esp_timer_handle_t;
typedef enum { ESP_TIMER_TASK } esp_timer_dispatch_t;
typedef struct {
    void (*callback)(void *);
    void *arg;
    esp_timer_dispatch_t dispatch_method;
    const char *name;
    bool skip_unhandled_events;
} esp_timer_create_args_t;
typedef int portMUX_TYPE;
#define portMUX_INITIALIZER_UNLOCKED 0
#define ESP_FAIL (-1)
/* fake GPIO matrix / LEDC (ESP-IDF 5.3 names used by the sketch's PWM backend) */
typedef int gpio_num_t;
#define SIG_GPIO_OUT_IDX 128
#define FAKE_LEDC_SIG0 45
typedef enum { LEDC_LOW_SPEED_MODE = 0 } ledc_mode_t;
typedef enum { LEDC_CHANNEL_0 = 0 } ledc_channel_t;
typedef enum { LEDC_TIMER_0 = 0 } ledc_timer_t;
typedef enum { LEDC_TIMER_10_BIT = 10 } ledc_timer_bit_t;
typedef enum { LEDC_AUTO_CLK = 0 } ledc_clk_cfg_t;
typedef enum { LEDC_INTR_DISABLE = 0 } ledc_intr_type_t;
typedef struct { ledc_mode_t speed_mode; ledc_timer_bit_t duty_resolution; ledc_timer_t timer_num; uint32_t freq_hz;
                 ledc_clk_cfg_t clk_cfg; } ledc_timer_config_t;
typedef struct { int gpio_num; ledc_mode_t speed_mode; ledc_channel_t channel; ledc_intr_type_t intr_type;
                 ledc_timer_t timer_sel; uint32_t duty; int hpoint; } ledc_channel_config_t;
static const struct { int sig_out0_idx; } ledc_periph_signal[1] = { { FAKE_LEDC_SIG0 } };

static struct {
    int level, high_writes, writes, high_without_timer, high_unlocked, lock_depth;
    int creates, starts, stops, armed;
    esp_err_t create_rc, start_rc, stop_rc;      /* injected results (0 = behave like the real timer) */
    int fire_inside_start;                       /* callback pre-empts between arming and the caller's next step */
    int64_t now, expiry;
    uint64_t armed_us;
    void (*cb)(void *);
    char log[1024];
    /* PWM backend model */
    int routed_ledc, latch, ledc_duty, ledc_configured, duty_set_while_routed, energised_during_init, in_init;
    uint32_t ledc_freq;
    esp_err_t ledc_timer_rc, ledc_channel_rc, ledc_duty_rc;
} F;

#define portENTER_CRITICAL(m) ((void)(m), F.lock_depth++)
#define portEXIT_CRITICAL(m) ((void)(m), F.lock_depth--)

static void digitalWrite(int pin, int level) {
    (void)pin;
    F.writes++;
    if (level == HIGH) {
        F.high_writes++;
        if (!F.armed) F.high_without_timer++;
        if (!F.lock_depth) F.high_unlocked++;
    }
    F.level = level;
}
static void pinMode(int pin, int mode) { (void)pin; (void)mode; }
static void pwm_update_level(void) {
    int on = F.routed_ledc ? (F.ledc_duty > 0) : F.latch;
    if (on && F.level == LOW) {
        F.high_writes++;
        if (!F.armed) F.high_without_timer++;
        if (!F.lock_depth) F.high_unlocked++;
        if (F.in_init) F.energised_during_init++;
    }
    F.level = on ? HIGH : LOW;
}
static esp_err_t gpio_set_level(gpio_num_t pin, uint32_t level) { (void)pin; F.latch = (int)level; pwm_update_level(); return ESP_OK; }
static void esp_rom_gpio_connect_out_signal(uint32_t pin, uint32_t sig, bool inv, bool oen_inv) {
    (void)pin; (void)inv; (void)oen_inv;
    F.writes++;
    F.routed_ledc = sig == (uint32_t)(FAKE_LEDC_SIG0 + LEDC_CHANNEL_0);
    pwm_update_level();
}
static esp_err_t ledc_timer_config(const ledc_timer_config_t *t) { if (F.ledc_timer_rc) return F.ledc_timer_rc; F.ledc_freq = t->freq_hz; return ESP_OK; }
static esp_err_t ledc_channel_config(const ledc_channel_config_t *c) {
    if (F.ledc_channel_rc) return F.ledc_channel_rc;
    F.ledc_configured = 1; F.routed_ledc = 1; F.ledc_duty = (int)c->duty; pwm_update_level();   /* IDF routes the pin */
    return ESP_OK;
}
static esp_err_t ledc_set_duty(ledc_mode_t m, ledc_channel_t ch, uint32_t duty) {
    (void)m; (void)ch;
    if (F.ledc_duty_rc) return F.ledc_duty_rc;
    if (F.routed_ledc) F.duty_set_while_routed++;
    F.ledc_duty = (int)duty; pwm_update_level();
    return ESP_OK;
}
static esp_err_t ledc_update_duty(ledc_mode_t m, ledc_channel_t ch) { (void)m; (void)ch; return ESP_OK; }
static int64_t esp_timer_get_time(void) { return F.now; }
static esp_err_t esp_timer_create(const esp_timer_create_args_t *a, esp_timer_handle_t *out) {
    F.creates++;
    if (F.create_rc) return F.create_rc;
    F.cb = a->callback;
    *out = (esp_timer_handle_t)&F;
    return ESP_OK;
}
static esp_err_t esp_timer_start_once(esp_timer_handle_t t, uint64_t us) {
    F.starts++;
    if (!t) return ESP_ERR_INVALID_ARG;
    if (F.start_rc) return F.start_rc;
    if (F.armed) return ESP_ERR_INVALID_STATE;
    F.armed = 1; F.armed_us = us; F.expiry = F.now + (int64_t)us;
    if (F.fire_inside_start) { F.now = F.expiry; F.armed = 0; F.cb(NULL); }
    return ESP_OK;
}
static esp_err_t esp_timer_stop(esp_timer_handle_t t) {
    F.stops++;
    if (!t) return ESP_ERR_INVALID_ARG;
    if (F.stop_rc) return F.stop_rc;
    if (!F.armed) return ESP_ERR_INVALID_STATE;
    F.armed = 0;
    return ESP_OK;
}
static struct {
    void printf(const char *fmt, ...) {
        size_t n = strlen(F.log);
        va_list ap; va_start(ap, fmt);
        vsnprintf(F.log + n, sizeof F.log - n, fmt, ap);
        va_end(ap);
    }
} Serial;

/* ------------------------------------------------------------------ production code under test */
#include "board_config.h"
#include "alert_manager.h"
#include "actuator_output.h"
static const int PIN_ALERT = AURALIS_PIN_ALERT;
static alert_manager AM;
#include "actuator_glue_extract.inc"

/* ------------------------------------------------------------------ scenarios */
static int g_fail = 0;
#define CHECK(name, cond) do { if (cond) printf("PASS %s\n", name); else { g_fail++; \
    printf("FAIL %s: level %d high_writes %d starts %d stops %d log [%s]\n", name, F.level, F.high_writes, F.starts, \
           F.stops, F.log); } } while (0)

/* setup() order of the sketch: pin LOW first, alert manager, then the off-timer. */
static void boot(void) {
    F.in_init = 1;
    alertOutputInit();
    am_init(&AM, NULL, AURALIS_ACTUATOR_ENABLED, AURALIS_DIAGNOSTIC_BUILD, 0);
    actuatorCapInit();
    F.in_init = 0;
}
static void expire(void) { F.now = F.expiry; F.armed = 0; F.cb(NULL); }
static int reported(const char *what) { return strstr(F.log, "ACTUATOR TIMER FAULT") && strstr(F.log, what); }
static int reported_output(void) { return strstr(F.log, "ACTUATOR OUTPUT FAULT") && strstr(F.log, "output init"); }
static int held_low_after_fault(void) {
    int highs = F.high_writes;
    F.create_rc = F.start_rc = F.stop_rc = 0;                 /* the timer "works" again: still latched */
    for (int k = 0; k < 5; k++) { setAlertOutput(false); F.now += 10000000; setAlertOutput(true); }
    return F.level == LOW && F.high_writes == highs && AM.hw_actuator == 0 && AM.commanded_on == 0;
}

int main(int argc, char **argv) {
    const char *s = argc > 1 ? argv[1] : "";
    memset(&F, 0, sizeof F);
    F.now = 1000000;
    if (!strcmp(s, "held")) {                       /* disabled, diagnostic or pin-less build */
        boot();
        for (int k = 0; k < 20; k++) { setAlertOutput(true); F.now += 500000; }
        setAlertOutput(false); setAlertOutput(true);
        CHECK("held_build_never_drives_high", F.high_writes == 0 && F.level == LOW);
        CHECK("held_build_uses_no_timer", F.creates == 0 && F.starts == 0);
        CHECK("no_pin_means_no_write", AURALIS_PIN_ALERT >= 0 || F.writes == 0);
    } else if (!strcmp(s, "normal")) {
        boot(); setAlertOutput(true);
        CHECK("energised_with_the_cap_armed", F.level == HIGH && F.armed && F.armed_us == 2000000u);
        CHECK("high_only_with_timer_armed_and_in_critical_section", !F.high_without_timer && !F.high_unlocked);
        setAlertOutput(true);
        CHECK("repeated_on_does_not_rearm", F.starts == 1);
        F.now += 1000000; setAlertOutput(false);
        CHECK("off_drives_low_and_stops_the_timer", F.level == LOW && !F.armed && F.stops == 1);
        setAlertOutput(true);
        CHECK("rearms_for_the_next_pulse", F.level == HIGH && F.starts == 2 && !F.log[0] && !F.lock_depth);
    } else if (!strcmp(s, "create_fail")) {
        F.create_rc = ESP_ERR_NO_MEM; boot(); setAlertOutput(true);
        CHECK("create_failure_never_drives_high", F.level == LOW && F.high_writes == 0);
        CHECK("create_failure_is_reported", reported("create"));
        CHECK("create_failure_stays_latched", held_low_after_fault());
    } else if (!strcmp(s, "start_fail")) {
        boot(); F.start_rc = ESP_ERR_INVALID_STATE; setAlertOutput(true);
        CHECK("arm_failure_never_drives_high", F.level == LOW && F.high_writes == 0);
        CHECK("arm_failure_is_reported", reported("start"));
        CHECK("arm_failure_stays_latched", held_low_after_fault());
    } else if (!strcmp(s, "stop_fail")) {
        boot(); setAlertOutput(true); F.stop_rc = ESP_ERR_INVALID_ARG; F.now += 1000000; setAlertOutput(false);
        CHECK("stop_failure_leaves_low", F.level == LOW);
        CHECK("stop_failure_is_reported", reported("stop"));
        CHECK("stop_failure_stays_latched", held_low_after_fault());
    } else if (!strcmp(s, "stop_not_running_early")) {
        boot(); setAlertOutput(true); F.armed = 0; F.now += 1000000; setAlertOutput(false);
        CHECK("timer_lost_before_its_deadline_is_a_fault", F.level == LOW && reported("stop"));
        CHECK("lost_timer_stays_latched", held_low_after_fault());
    } else if (!strcmp(s, "stop_after_expiry")) {   /* expired, callback not yet run: normal race, not a fault */
        boot(); setAlertOutput(true); F.now = F.expiry + 10; F.armed = 0; setAlertOutput(false);
        CHECK("off_after_expiry_is_not_a_fault", F.level == LOW && !F.log[0] && AM.hw_actuator == 1);
        F.cb(NULL); setAlertOutput(true);
        CHECK("late_callback_after_off_is_ignored", F.level == HIGH && F.armed);
    } else if (!strcmp(s, "stale_callback")) {
        boot(); setAlertOutput(true); F.now += 1000000; setAlertOutput(false); F.now += 4000000; setAlertOutput(true);
        F.now += 100000; F.cb(NULL);                /* callback of the first activation arrives now */
        CHECK("stale_callback_leaves_the_new_activation", F.level == HIGH && F.armed);
        expire();
        CHECK("own_expiry_still_forces_low", F.level == LOW);
    } else if (!strcmp(s, "cap_trip")) {
        boot(); setAlertOutput(true); expire();
        CHECK("cap_forces_low", F.level == LOW && F.high_writes == 1);
        setAlertOutput(true);
        CHECK("no_rearm_without_an_off_command", F.level == LOW && F.starts == 1);
        setAlertOutput(false); setAlertOutput(true);
        CHECK("off_command_rearms", F.level == HIGH && F.starts == 2 && !F.log[0]);
    } else if (!strcmp(s, "expiry_while_arming")) {
        boot(); F.fire_inside_start = 1; setAlertOutput(true);
        CHECK("expired_before_the_pin_write_never_drives_high", F.level == LOW && F.high_writes == 0);
    } else if (!strcmp(s, "pwm_init")) {             /* Rev C PWM backend only */
        boot();
        CHECK("pwm_init_never_energises", F.energised_during_init == 0 && F.level == LOW && F.high_writes == 0);
        CHECK("pwm_configured_with_approved_values", F.ledc_configured && F.ledc_freq == (uint32_t)AURALIS_REVC_MOTOR_PWM_HZ &&
              F.ledc_duty == (int)((1023u * (uint32_t)AURALIS_REVC_MOTOR_DUTY_PERMILLE + 500u) / 1000u));
        CHECK("pwm_duty_never_changed_while_routed", F.duty_set_while_routed == 0 && !F.routed_ledc);
        setAlertOutput(true); F.now += 500000; setAlertOutput(false);
        CHECK("pwm_off_reroutes_to_the_low_latch", !F.routed_ledc && F.latch == 0 && F.level == LOW && !F.armed);
    } else if (!strcmp(s, "pwm_timer_config_fail") || !strcmp(s, "pwm_channel_config_fail") || !strcmp(s, "pwm_duty_fail")) {
        if (!strcmp(s, "pwm_timer_config_fail")) F.ledc_timer_rc = ESP_FAIL;
        else if (!strcmp(s, "pwm_channel_config_fail")) F.ledc_channel_rc = ESP_FAIL;
        else F.ledc_duty_rc = ESP_FAIL;
        boot(); setAlertOutput(true);
        CHECK("pwm_failure_never_energises", F.level == LOW && F.high_writes == 0 && !F.routed_ledc);
        CHECK("pwm_failure_is_reported", reported_output());
        F.ledc_timer_rc = F.ledc_channel_rc = F.ledc_duty_rc = 0;
        CHECK("pwm_failure_stays_latched", held_low_after_fault());
    } else if (!strcmp(s, "reboot_recovery")) {
        boot(); F.start_rc = ESP_ERR_INVALID_STATE; setAlertOutput(true);
        F.start_rc = 0; F.log[0] = 0; F.armed = 0; boot();            /* device reset with a healthy timer */
        CHECK("reset_does_not_energise_by_itself", F.level == LOW && F.high_writes == 0);
        setAlertOutput(true);
        CHECK("healthy_timer_after_reset_works_again", F.level == HIGH && F.armed && AM.hw_actuator == 1);
    } else {
        printf("FAIL unknown_scenario: %s\n", s); g_fail++;
    }
    return g_fail;
}
