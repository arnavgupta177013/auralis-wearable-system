/*
 * serial_link_codec.h - line framing of the USB bench link (serial_link_esp32.h). Plain C99 (also C++), no Arduino
 * code: host tests (test/serial_link_tests.c) drive the same functions.
 *
 * The bench link carries the BLE protocol's own bytes (ble_protocol.h) over the USB CDC serial port, as text lines
 * that never collide with the console output or the "AUR1 <json> *<crc32>" evidence records:
 *
 *   host -> device   "AURL HELLO"        identity request; the device answers with an INFO line
 *                    "AURL OPEN"         the host takes the link (one host at a time; a new OPEN replaces the old)
 *                    "AURL SUB"          the host subscribes to DATA: the link starts a session
 *                    "AURL UNSUB"        the session ends; the link stays open
 *                    "AURL CLOSE"        the host releases the link
 *   device -> host   "AURL I <hex>"      the DEVICE_INFO message (what the BLE INFO characteristic holds)
 *                    "AURL F <hex>"      one DATA fragment (what one BLE notification holds), lower-case hex
 *                    "AURL S <word>"     acknowledgement: open, sub, unsub, closed, not_open, unknown
 *
 * Framing, CRC, reassembly, sequence numbers and gap accounting are those of the BLE protocol: the gateway feeds the
 * fragment bytes to the same gate as BLE notifications. A line is at most SLK_LINE_MAX characters. A host line the
 * codec does not know is answered with "AURL S unknown" and changes nothing. The link never accepts commands from
 * the host over this channel: there is no line for COMMAND writes.
 */
#ifndef AURALIS_SERIAL_LINK_CODEC_H
#define AURALIS_SERIAL_LINK_CODEC_H

#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <stdio.h>
#include <math.h>

#define SLK_PREFIX       "AURL"
#define SLK_PREFIX_LEN   4
#define SLK_FRAGMENT_MAX 517u                              /* BLP_ATT_MTU_MAX: no fragment is longer            */
#define SLK_LINE_MAX     (SLK_PREFIX_LEN + 3u + 2u * SLK_FRAGMENT_MAX + 1u)  /* "AURL F " + hex + '\n'        */
#define SLK_HOST_TIMEOUT_MS 30000u                         /* a host that sends nothing for 30 s is gone         */

typedef enum { SLK_NONE = 0, SLK_HELLO, SLK_OPEN, SLK_SUB, SLK_UNSUB, SLK_CLOSE, SLK_UNKNOWN } slk_cmd;

/* 1 when the line belongs to the bench link ("AURL" alone or followed by a space), 0 for any console line. */
static inline int slk_is_link_line(const char *line) {
    if (!line || strncmp(line, SLK_PREFIX, SLK_PREFIX_LEN) != 0) return 0;
    return line[SLK_PREFIX_LEN] == 0 || line[SLK_PREFIX_LEN] == ' ';
}

/* The host command of a link line (exact words, upper case, optional trailing spaces). */
static inline slk_cmd slk_parse(const char *line) {
    if (!slk_is_link_line(line)) return SLK_NONE;
    const char *w = line + SLK_PREFIX_LEN;
    while (*w == ' ') w++;
    size_t n = 0;
    while (w[n] && w[n] != ' ') n++;
    const char *rest = w + n;
    while (*rest == ' ') rest++;
    if (*rest) return SLK_UNKNOWN;                         /* no command takes an argument */
    if (n == 5 && !strncmp(w, "HELLO", 5)) return SLK_HELLO;
    if (n == 4 && !strncmp(w, "OPEN", 4)) return SLK_OPEN;
    if (n == 3 && !strncmp(w, "SUB", 3)) return SLK_SUB;
    if (n == 5 && !strncmp(w, "UNSUB", 5)) return SLK_UNSUB;
    if (n == 5 && !strncmp(w, "CLOSE", 5)) return SLK_CLOSE;
    return SLK_UNKNOWN;
}

/* "AURL <tag> <hex>\n" into out; returns the number of characters (without a terminating NUL, which is written
   when there is room), or 0 when out is too small or n is 0 or larger than SLK_FRAGMENT_MAX. */
static inline size_t slk_format(char *out, size_t cap, char tag, const uint8_t *d, uint16_t n) {
    static const char hx[] = "0123456789abcdef";
    size_t need = SLK_PREFIX_LEN + 3u + 2u * (size_t)n + 1u;
    if (!out || !d || n == 0 || n > SLK_FRAGMENT_MAX || cap < need) return 0;
    memcpy(out, SLK_PREFIX, SLK_PREFIX_LEN);
    out[SLK_PREFIX_LEN] = ' '; out[SLK_PREFIX_LEN + 1] = tag; out[SLK_PREFIX_LEN + 2] = ' ';
    char *p = out + SLK_PREFIX_LEN + 3;
    for (uint16_t i = 0; i < n; i++) { *p++ = hx[d[i] >> 4]; *p++ = hx[d[i] & 15]; }
    *p++ = '\n';
    if ((size_t)(p - out) < cap) *p = 0;
    return need;
}

/* Hex text (even length, 0-9 a-f A-F) into bytes; returns the byte count or -1 (bad digit, odd length, too long).
   Used by the host tests to read back what the device wrote; the gateway has its own decoder. */
static inline int slk_unhex(const char *s, size_t len, uint8_t *out, size_t cap) {
    if (len % 2u || len / 2u > cap) return -1;
    for (size_t i = 0; i < len; i += 2) {
        int v = 0;
        for (int k = 0; k < 2; k++) {
            char c = s[i + (size_t)k]; int d;
            if (c >= '0' && c <= '9') d = c - '0';
            else if (c >= 'a' && c <= 'f') d = c - 'a' + 10;
            else if (c >= 'A' && c <= 'F') d = c - 'A' + 10;
            else return -1;
            v = v * 16 + d;
        }
        out[i / 2u] = (uint8_t)v;
    }
    return (int)(len / 2u);
}


/* ---------------------------------------------------------------------------------- bench raw-sample line
 * "AURL R k=v ...": once a second while the host is subscribed, the latest values the firmware already acquired, for
 * the bench operator to see the sensors working before a window can be scored. Diagnostic only: copied from the
 * acquisition, never fed back into it, never part of a record, never stored by the gateway. Keys (all always present;
 * a value the firmware does not hold is "nan", a count with nothing in it is 0):
 *   ms        firmware uptime at the line (ms)
 *   ir ir_min ir_max ir_n   MAX30100 infrared raw counts (16 bit): last, min and max of the ir_n samples since the
 *             last line. The red LED is not acquired by this firmware, so there is no red value.
 *   node_v ref_v raw_us eda_us eda_inv eda_n   ADS1115 EDA frame (the last of eda_n since the last line): node and
 *             reference (AIN3) voltage, divider conductance before the zero step, skin conductance fed to the model,
 *             EDA_INVALID_* bits (hex)
 *   temp_c supply_v         NTC thermistor temperature (uncalibrated beta) and the supply voltage (AIN3)
 *   motion_g motion_n       accelerometer magnitude (g): last of motion_n samples. The motion driver returns the
 *             magnitude only; no axis and no gyroscope value is acquired. */
typedef struct {
    uint16_t ir_last, ir_min, ir_max, ir_n;
    float node_v, ref_v, raw_us, eda_us;
    uint32_t eda_invalid;
    uint16_t eda_n;
    float temp_c, supply_v;
    float motion_g;
    uint16_t motion_n;
    float hr_bpm, hr_q;                       /* bench beat rate over the last 30 s; NAN: the beat rule refused it */
    uint16_t hr_n;                            /* beats found in those 30 s */
} slk_raw;

#define SLK_RAW_LINE_MAX 320u

static inline void slk_raw_reset(slk_raw *r) {
    /* counts and the IR range restart; the last value of each slow quantity is kept (it is still the latest) */
    r->ir_n = 0; r->ir_min = 0xFFFFu; r->ir_max = 0; r->eda_n = 0; r->motion_n = 0;
}

static inline void slk_raw_init(slk_raw *r) {
    memset(r, 0, sizeof *r);
    r->node_v = r->ref_v = r->raw_us = r->eda_us = r->temp_c = r->supply_v = r->motion_g = r->hr_bpm = r->hr_q = NAN;
    slk_raw_reset(r);
}

static inline void slk_raw_ppg(slk_raw *r, const uint32_t *v, int n) {
    for (int i = 0; i < n; i++) {
        uint16_t x = (uint16_t)(v[i] > 0xFFFFu ? 0xFFFFu : v[i]);   /* the MAX30100 sample is 16 bit */
        r->ir_last = x;
        if (x < r->ir_min) r->ir_min = x;
        if (x > r->ir_max) r->ir_max = x;
        if (r->ir_n < 0xFFFFu) r->ir_n++;
    }
}

static inline void slk_raw_eda(slk_raw *r, float node_v, float ref_v, float raw_us, float eda_us, uint32_t invalid) {
    r->node_v = node_v; r->ref_v = ref_v; r->raw_us = raw_us; r->eda_us = eda_us; r->eda_invalid = invalid;
    if (r->eda_n < 0xFFFFu) r->eda_n++;
}

static inline void slk_raw_temp(slk_raw *r, float temp_c, float supply_v) { r->temp_c = temp_c; r->supply_v = supply_v; }

static inline void slk_raw_motion(slk_raw *r, float g) {
    r->motion_g = g;
    if (r->motion_n < 0xFFFFu) r->motion_n++;
}

/* The beat rate for the bench display only: never part of a record, never a model input. */
static inline void slk_raw_beat(slk_raw *r, float bpm, float quality, int beats) {
    r->hr_bpm = bpm; r->hr_q = quality; r->hr_n = (uint16_t)(beats < 0 ? 0 : beats);
}

/* Writes the line (with '\n') and returns its length, or 0 when out is too small. Non-finite values print "nan". */
static inline size_t slk_format_raw(char *out, size_t cap, uint32_t ms, const slk_raw *r) {
    char f[9][24];
    const float v[9] = {r->node_v, r->ref_v, r->raw_us, r->eda_us, r->temp_c, r->supply_v, r->motion_g, r->hr_bpm, r->hr_q};
    const int dig[9] = {4, 4, 4, 4, 2, 3, 4, 1, 2};
    for (int i = 0; i < 9; i++) {
        if (isfinite(v[i])) snprintf(f[i], sizeof f[i], "%.*f", dig[i], (double)v[i]);
        else snprintf(f[i], sizeof f[i], "nan");
    }
    int n = snprintf(out, cap,
                     "AURL R ms=%lu ir=%u ir_min=%u ir_max=%u ir_n=%u node_v=%s ref_v=%s raw_us=%s eda_us=%s eda_inv=%lx "
                     "eda_n=%u temp_c=%s supply_v=%s motion_g=%s motion_n=%u hr_bpm=%s hr_q=%s hr_n=%u\n",
                     (unsigned long)ms, (unsigned)(r->ir_n ? r->ir_last : 0), (unsigned)(r->ir_n ? r->ir_min : 0),
                     (unsigned)(r->ir_n ? r->ir_max : 0), (unsigned)r->ir_n, f[0], f[1], f[2], f[3],
                     (unsigned long)r->eda_invalid, (unsigned)r->eda_n, f[4], f[5], f[6], (unsigned)r->motion_n, f[7], f[8],
                     (unsigned)r->hr_n);
    if (n <= 0 || (size_t)n >= cap) return 0;
    return (size_t)n;
}

#endif /* AURALIS_SERIAL_LINK_CODEC_H */
