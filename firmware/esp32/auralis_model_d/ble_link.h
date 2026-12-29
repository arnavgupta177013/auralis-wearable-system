/*
 * ble_link.h - BLE session layer of AURALIS: connection lifecycle, security policy, transmission scheduling with
 * bounded memory, fragmentation onto the negotiated MTU, command reception, authorization and execution through
 * the existing command paths, and communication counters. Plain C99 (also C++), transport independent: the ESP32
 * glue (ble_transport_esp32.h) supplies a blk_hal and posts stack events into a bounded inbox; the host tests drive
 * the same code with a simulated transport.
 *
 * Concurrency model
 *   - BLE stack callbacks (Bluedroid BTC task) ONLY call blk_post(): one bounded copy into the inbox under the
 *     hal lock (a spinlock on the device), no other work, never a blocking call. A full inbox drops the event and
 *     counts it (inbox_overflows).
 *   - Everything else (session state, queues, security decisions, command execution, transmission) runs in the
 *     firmware loop through blk_service(), with bounded work per call: <= BLK_EVENTS_PER_PASS inbox events,
 *     <= BLK_CMDS_PER_PASS commands, <= BLK_FRAGS_PER_PASS notifications. No lock is held while the stack is called.
 *   - The only value read by a stack callback is `pairing_allowed` (one byte, written by the loop).
 *
 * Safety boundary
 *   - The link never reads a sensor, never classifies and never drives an output. It transmits copies of records the
 *     firmware already produced and calls the sketch's executor only for the two existing state-changing commands,
 *     which are refused unless explicitly enabled (AURALIS_BLE_STATE_COMMANDS) AND the link is MITM-authenticated.
 *   - Connection state never feeds the progress watchdog, never changes calibration or alert logic, and a disconnect
 *     only clears communication state.
 *
 * Delivery semantics: notifications are not acknowledged by the client. Nothing is guaranteed to arrive; losses are
 * made visible instead (per-session message sequence, per-type record sequences, event sequence, SESSION_START gap
 * accounting, drop counters). State records are "latest value" slots: a newer record replaces an unsent older one,
 * a record older than its age limit is dropped, and nothing is buffered while no session is active.
 */
#ifndef AURALIS_BLE_LINK_H
#define AURALIS_BLE_LINK_H

#include <stdint.h>
#include <string.h>
#include "ble_protocol.h"
#include "ble_records.h"

/* ---- engineering parameters (PROVISIONAL; host-tested, physical behaviour NOT RUN) ---- */
#define BLK_INBOX             16      /* stack events buffered between two loop passes                       */
#define BLK_WRITE_MAX         64      /* largest accepted COMMAND write (one fragment)                       */
#define BLK_EVENTS_PER_PASS   8
#define BLK_CMDS_PER_PASS     1
#define BLK_FRAGS_PER_PASS    4
#define BLK_CMDQ              4       /* decoded commands waiting for execution                              */
#define BLK_EVQ               8       /* EVENT messages waiting in a session                                 */
#define BLK_RSQ               4       /* CMD_RESPONSE messages waiting                                       */
#define BLK_DUP_CACHE         8       /* recent request ids per session (duplicate / replay detection)       */
#define BLK_TX_CREDITS        4       /* notifications handed to the stack and not yet confirmed            */
#define BLK_CREDIT_TIMEOUT_MS 250u    /* credits restored if the stack reports no completion (counted)       */
#define BLK_TX_RETRY_MAX      8       /* busy retries of one fragment before the message is aborted           */
#define BLK_TX_FRAGMENT_GAP_MS 1500u /* a started message whose next fragment has not gone out within this time
                                         is aborted: the client discards a partial message after
                                         BLP_REASM_TIMEOUT_MS (2000 ms) without a fragment; 500 ms latency margin */
#define BLK_ADV_BACKOFF_MIN_MS 1000u  /* advertising restart back-off after a failure, doubling ...            */
#define BLK_ADV_BACKOFF_MAX_MS 30000u /* ... up to 30 s (never a busy loop)                                    */
#define BLK_SECURE_TIMEOUT_MS 30000u  /* a connection that is not encrypted within 30 s is closed             */
#define BLK_PAIRING_WINDOW_MS 120000u /* bonding window opened locally (serial console) for new clients        */
#define BLK_INFERENCE_MAX_AGE_MS 10000u /* an unsent inference record older than this is dropped as stale      */
#define BLK_STATUS_MAX_AGE_MS 5000u   /* an unsent status record older than this is dropped (fresh one requested) */
#define BLK_STATUS_PERIOD_MS  10000u  /* status refresh in a session (plus every change)                        */
#define BLK_DIAG_PERIOD_MS    30000u
#define BLK_RATE_BURST        4       /* command token bucket: 4 commands ...                                   */
#define BLK_RATE_REFILL_MS    250u    /* ... refilled one per 250 ms                                             */
#define BLK_STATE_CMD_MIN_MS  10000u  /* at most one state-changing command per 10 s                            */

/* stack -> link events */
typedef enum {
    BLK_EV_NONE = 0, BLK_EV_CONNECT, BLK_EV_DISCONNECT, BLK_EV_MTU, BLK_EV_SUBSCRIBE, BLK_EV_AUTH, BLK_EV_WRITE,
    BLK_EV_CONGEST, BLK_EV_TX_DONE, BLK_EV_PAIRING_REJECTED, BLK_EV_ADV_FAILED
} blk_ev_kind;
/* AUTH value bits (= esp_ble_auth_req_t bits) */
#define BLK_AUTH_BOND 0x01u
#define BLK_AUTH_MITM 0x04u
#define BLK_AUTH_SC   0x08u
#define BLK_CONN_UNKNOWN 0xFFFFu   /* connection id for a stack event the transport could not attribute */

typedef struct { uint8_t kind, flag, len; uint16_t conn, value; uint8_t data[BLK_WRITE_MAX]; } blk_event;

/* link -> stack / sketch */
typedef struct {
    int (*adv_start)(void *ctx);                                       /* 0 = started                         */
    int (*notify)(void *ctx, uint16_t conn, const uint8_t *d, uint16_t n); /* 0 sent, >0 busy (retry), <0 error */
    int (*disconnect)(void *ctx, uint16_t conn);
    void (*clear_subscription)(void *ctx);                             /* forget the CCCD value of a session   */
    void (*lock)(void *ctx);                                           /* inbox lock (spinlock on the device)  */
    void (*unlock)(void *ctx);
    /* executes an enabled state-changing command through the EXISTING firmware path; returns BLP_RES_OK or
       BLP_RES_REFUSED_STATE with *detail = the path's own result code */
    uint8_t (*execute)(void *ctx, uint8_t cmd, uint8_t *detail);
    void (*states)(void *ctx, uint8_t *rel_state, uint8_t *am_state);  /* current states for responses         */
    void *ctx;
} blk_hal;

typedef enum { BLK_OFF = 0, BLK_FAILED, BLK_ADVERTISING, BLK_CONNECTED, BLK_SECURED, BLK_ACTIVE, BLK_BACKOFF,
               BLK_STATE_COUNT } blk_state;
static const char *const BLK_STATE_NAMES[BLK_STATE_COUNT] = {
    "off", "init_failed", "advertising", "connected", "secured", "active", "advertising_backoff" };

/* counters (COMM_DIAG order) */
typedef struct {
    uint32_t connections, disconnections, reconnects, messages_sent, fragments_sent, tx_failures, tx_retries,
             messages_aborted, congestion_events, credit_timeouts, dropped_superseded, dropped_stale,
             dropped_queue_full, dropped_no_session, queue_high_water, rx_fragments, rx_messages, protocol_errors,
             reasm_timeouts, security_failures, unauthorized_requests, commands_accepted, commands_rejected,
             rate_limited, duplicates, second_client_rejections, adv_starts, adv_failures, init_failures,
             inbox_overflows;
} blk_counters;
#define BLK_COUNTER_N 30

typedef struct { uint8_t *buf; uint16_t cap, len; uint8_t used, type, flags; uint32_t created_ms; } blk_slot;
enum { BLK_S_SESSION = 0, BLK_S_INFO, BLK_S_INFERENCE, BLK_S_STATUS, BLK_S_DIAG, BLK_S_COUNT };

typedef struct {
    blk_hal hal;
    blk_state state;
    uint8_t init_ok, adv_active, state_commands_enabled, synthetic;
    uint8_t diag_build;                        /* set once by the sketch in the diagnostic build: every message the
                                                  link builds carries DIAG_BUILD, as DEVICE_INFO does (the gateway
                                                  faults a session whose records disagree with its DEVICE_INFO) */
    uint32_t adv_next_ms, adv_backoff_ms;
    /* connection and security */
    uint8_t connected, subscribed, encrypted, bonded, mitm, sc;
    uint8_t wired;                             /* set once by a wired transport (USB bench link, serial_link_esp32.h):
                                                  a point-to-point cable instead of a radio. 0 for BLE, always   */
    uint16_t conn, mtu;
    uint32_t connected_ms;
    uint32_t pair_until_ms; uint8_t pair_open;
    volatile uint8_t pairing_allowed;          /* read by the stack's security-request callback */
    /* session */
    uint8_t session_active, had_session;
    uint16_t session_id, tx_seq;
    uint32_t session_end_ms;
    uint32_t inference_seq, event_seq;         /* records produced since boot (sequence of every record) */
    uint32_t inf_missed, ev_missed;            /* produced while no session was active, or queued and not delivered */
    uint32_t next_status_ms, next_diag_ms;
    uint8_t want_status;                       /* the sketch should offer a fresh DEVICE_STATUS          */
    /* inbox (stack -> loop) */
    blk_event inbox[BLK_INBOX]; uint8_t in_head, in_n;
    /* transmit */
    uint8_t m_session[BLP_MSG_OVERHEAD + BLP_BODY_SESSION_START], m_info[BLP_MAX_MESSAGE];
    uint8_t m_inf[BLP_MSG_OVERHEAD + BLP_BODY_INFERENCE], m_status[BLP_MAX_MESSAGE];
    uint8_t m_diag[BLP_MSG_OVERHEAD + BLP_BODY_COMM_DIAG];
    uint8_t last_inf[BLP_MSG_OVERHEAD + BLP_BODY_INFERENCE]; uint16_t last_inf_len; uint32_t last_inf_ms;
    uint8_t info_msg[BLP_MAX_MESSAGE]; uint16_t info_len;
    blk_slot slot[BLK_S_COUNT];
    uint8_t evq[BLK_EVQ][BLP_MSG_OVERHEAD + BLP_BODY_EVENT]; uint8_t ev_head, ev_n;
    uint8_t rsq[BLK_RSQ][BLP_MSG_OVERHEAD + BLP_BODY_CMD_RESPONSE]; uint8_t rs_head, rs_n;
    uint8_t cur[BLP_MAX_MESSAGE]; uint16_t cur_len, cur_seq, cur_mtu; uint8_t cur_active, cur_next, cur_count, cur_retries; uint32_t cur_last_ms;
    uint8_t credits, congested; uint32_t last_send_ms;
    /* receive and commands */
    uint8_t rxbuf[BLP_CMD_MAX_MESSAGE]; blp_reasm rx;
    blp_command cmdq[BLK_CMDQ]; uint8_t cq_head, cq_n;
    uint16_t dup_req[BLK_DUP_CACHE]; uint8_t dup_cmd[BLK_DUP_CACHE], dup_res[BLK_DUP_CACHE], dup_n, dup_next;
    uint32_t tokens_ms, rate_ms;               /* token bucket as a time credit, last refill            */
    uint32_t last_state_cmd_ms; uint8_t state_cmd_seen;
    blk_counters c;
} ble_link;

static inline void blk__set_state(ble_link *l) {
    blk_state s;
    if (!l->init_ok) s = l->state == BLK_OFF ? BLK_OFF : BLK_FAILED;
    else if (!l->connected) s = l->adv_active ? BLK_ADVERTISING : BLK_BACKOFF;
    else if (l->session_active) s = BLK_ACTIVE;
    else if (l->encrypted) s = BLK_SECURED;
    else s = BLK_CONNECTED;
    l->state = s;
}

/* init_ok: the stack and GATT database were created. A failed initialisation leaves the link in BLK_FAILED: every
   offer returns at once, nothing is retried at run time (a retry would block the loop) and the physiological and
   safety system runs exactly as without BLE. */
static inline void blk_init(ble_link *l, const blk_hal *hal, int init_ok, uint32_t now_ms) {
    memset(l, 0, sizeof *l);
    if (hal) l->hal = *hal;
    l->init_ok = (uint8_t)(init_ok != 0);
    l->state = init_ok ? BLK_BACKOFF : BLK_FAILED;
    if (!init_ok) l->c.init_failures++;
    l->state_commands_enabled = AURALIS_BLE_STATE_COMMANDS ? 1 : 0;
    l->mtu = BLP_ATT_MTU_MIN;
    l->adv_next_ms = now_ms; l->adv_backoff_ms = BLK_ADV_BACKOFF_MIN_MS;
    l->slot[BLK_S_SESSION].buf = l->m_session; l->slot[BLK_S_SESSION].cap = (uint16_t)sizeof l->m_session;
    l->slot[BLK_S_INFO].buf = l->m_info;       l->slot[BLK_S_INFO].cap = (uint16_t)sizeof l->m_info;
    l->slot[BLK_S_INFERENCE].buf = l->m_inf;   l->slot[BLK_S_INFERENCE].cap = (uint16_t)sizeof l->m_inf;
    l->slot[BLK_S_STATUS].buf = l->m_status;   l->slot[BLK_S_STATUS].cap = (uint16_t)sizeof l->m_status;
    l->slot[BLK_S_DIAG].buf = l->m_diag;       l->slot[BLK_S_DIAG].cap = (uint16_t)sizeof l->m_diag;
    blp_reasm_init(&l->rx, l->rxbuf, (uint16_t)sizeof l->rxbuf, BLP_REASM_TIMEOUT_MS);
    l->tokens_ms = BLK_RATE_BURST * BLK_RATE_REFILL_MS; l->rate_ms = now_ms;
    blk__set_state(l);
}

static inline uint8_t blk__flags(const ble_link *l) {
    return (uint8_t)((l->synthetic ? BLP_F_SYNTHETIC : 0u) | (l->diag_build ? BLP_F_DIAG_BUILD : 0u));
}

/* DEVICE_INFO message, built once at start-up (static content) and re-sent at every session start / request. */
static inline int blk_set_info(ble_link *l, const uint8_t *body, uint16_t n, uint32_t now_ms) {
    l->info_len = blp_msg_build(l->info_msg, (uint16_t)sizeof l->info_msg, BLP_T_DEVICE_INFO, blk__flags(l), now_ms, body, n);
    return l->info_len != 0;
}

/* ---- stack side: the ONLY function a BLE callback may call ---- */
static inline int blk_post(ble_link *l, const blk_event *e) {
    int ok = 0;
    if (l->hal.lock) l->hal.lock(l->hal.ctx);
    if (l->in_n < BLK_INBOX) { l->inbox[(l->in_head + l->in_n) % BLK_INBOX] = *e; l->in_n++; ok = 1; }
    else l->c.inbox_overflows++;
    if (l->hal.unlock) l->hal.unlock(l->hal.ctx);
    return ok;
}
static inline int blk__take(ble_link *l, blk_event *e) {
    int ok = 0;
    if (l->hal.lock) l->hal.lock(l->hal.ctx);
    if (l->in_n) { *e = l->inbox[l->in_head]; l->in_head = (uint8_t)((l->in_head + 1) % BLK_INBOX); l->in_n--; ok = 1; }
    if (l->hal.unlock) l->hal.unlock(l->hal.ctx);
    return ok;
}

/* ---- queues ---- */
static inline uint32_t blk__occupancy(const ble_link *l) {
    uint32_t n = (uint32_t)l->ev_n + l->rs_n + l->cq_n + (l->cur_active ? 1u : 0u);
    for (int i = 0; i < BLK_S_COUNT; i++) n += l->slot[i].used;
    return n;
}
static inline void blk__note_hw(ble_link *l) { uint32_t n = blk__occupancy(l); if (n > l->c.queue_high_water) l->c.queue_high_water = n; }

static inline void blk__clear_session_data(ble_link *l) {
    /* records queued but never delivered are part of the data gap reported by the next SESSION_START */
    l->ev_missed += l->ev_n;
    if (l->slot[BLK_S_INFERENCE].used && !(l->slot[BLK_S_INFERENCE].flags & BLP_F_SNAPSHOT)) l->inf_missed++;
    for (int i = 0; i < BLK_S_COUNT; i++) l->slot[i].used = 0;
    l->ev_n = l->rs_n = 0; l->ev_head = l->rs_head = 0;
    if (l->cur_active) { l->c.messages_aborted++; l->cur_active = 0; }
    l->cq_n = 0; l->cq_head = 0; l->dup_n = 0; l->dup_next = 0;
    blp_reasm_reset(&l->rx);
    l->want_status = 0;
}

/* a latest-value slot: replaces an unsent older record */
static inline int blk__slot_put(ble_link *l, int s, uint8_t type, uint8_t flags, const uint8_t *body, uint16_t n, uint32_t now_ms) {
    blk_slot *sl = &l->slot[s];
    if (sl->used) l->c.dropped_superseded++;
    sl->len = blp_msg_build(sl->buf, sl->cap, type, flags, now_ms, body, n);
    sl->used = sl->len != 0; sl->type = type; sl->flags = flags; sl->created_ms = now_ms;
    blk__note_hw(l);
    return sl->used;
}
static inline int blk__slot_copy(ble_link *l, int s, const uint8_t *msg, uint16_t n, uint32_t created_ms) {
    blk_slot *sl = &l->slot[s];
    if (n == 0 || n > sl->cap) return 0;
    if (sl->used) l->c.dropped_superseded++;
    memcpy(sl->buf, msg, n); sl->len = n; sl->used = 1; sl->created_ms = created_ms; sl->type = msg[2];
    blk__note_hw(l);
    return 1;
}

/* ---- producers (called by the sketch where the records are produced) ---- */
/* One INFERENCE record per window. Kept as the latest record for session-start snapshots; sent only in a session. */
static inline int blk_offer_inference(ble_link *l, const auralis_inference_status *st, uint32_t now_ms) {
    if (!l->init_ok) return 0;
    uint8_t body[BLP_BODY_INFERENCE];
    uint16_t n = blr_inference_body(body, (uint16_t)sizeof body, st, l->inference_seq++);
    l->last_inf_len = blp_msg_build(l->last_inf, (uint16_t)sizeof l->last_inf, BLP_T_INFERENCE, blk__flags(l), now_ms, body, n);
    l->last_inf_ms = now_ms;
    if (!l->session_active) { l->inf_missed++; l->c.dropped_no_session++; return 0; }
    return blk__slot_put(l, BLK_S_INFERENCE, BLP_T_INFERENCE, blk__flags(l), body, n, now_ms);
}

/* One EVENT. Every event takes a sequence number, delivered or not, so the client can see gaps. */
static inline int blk_offer_event(ble_link *l, const blr_event *e, uint32_t now_ms) {
    if (!l->init_ok) return 0;
    uint8_t body[BLP_BODY_EVENT];
    uint16_t n = blr_event_body(body, (uint16_t)sizeof body, l->event_seq++, e);
    if (!l->session_active) { l->ev_missed++; l->c.dropped_no_session++; return 0; }
    if (l->ev_n >= BLK_EVQ) { l->c.dropped_queue_full++; return 0; }
    uint8_t *dst = l->evq[(l->ev_head + l->ev_n) % BLK_EVQ];
    if (!blp_msg_build(dst, (uint16_t)sizeof l->evq[0], BLP_T_EVENT, blk__flags(l), now_ms, body, n)) return 0;
    l->ev_n++; blk__note_hw(l);
    return 1;
}

/* DEVICE_STATUS (on every change, periodically, and whenever blk_wants_status() asks). snapshot = re-sent state. */
static inline int blk_offer_status(ble_link *l, const uint8_t *body, uint16_t n, int snapshot, uint32_t now_ms) {
    if (!l->init_ok || !l->session_active) return 0;
    l->want_status = 0;
    l->next_status_ms = now_ms + BLK_STATUS_PERIOD_MS;
    return blk__slot_put(l, BLK_S_STATUS, BLP_T_DEVICE_STATUS, (uint8_t)(blk__flags(l) | (snapshot ? BLP_F_SNAPSHOT : 0u)), body, n, now_ms);
}
static inline int blk_wants_status(const ble_link *l) { return l->session_active && l->want_status; }

static inline uint16_t blk_diag_body(const ble_link *l, uint8_t *out, uint16_t cap) {
    blp_wr w; blp_wr_init(&w, out, cap);
    blp_u8(&w, (uint32_t)l->state); blp_u16(&w, l->mtu); blp_u8(&w, l->subscribed);
    blp_u8(&w, l->encrypted); blp_u8(&w, l->bonded); blp_u8(&w, l->mitm); blp_u8(&w, l->pair_open);
    const uint32_t *v = &l->c.connections;
    for (int i = 0; i < BLK_COUNTER_N; i++) blp_u32(&w, v[i]);
    return w.overflow ? 0 : w.n;
}
static inline void blk__queue_diag(ble_link *l, int snapshot, uint32_t now_ms) {
    uint8_t body[BLP_BODY_COMM_DIAG];
    uint16_t n = blk_diag_body(l, body, (uint16_t)sizeof body);
    blk__slot_put(l, BLK_S_DIAG, BLP_T_COMM_DIAG, (uint8_t)(blk__flags(l) | (snapshot ? BLP_F_SNAPSHOT : 0u)), body, n, now_ms);
    l->next_diag_ms = now_ms + BLK_DIAG_PERIOD_MS;
}
static inline void blk__queue_info(ble_link *l) {
    if (l->info_len) blk__slot_copy(l, BLK_S_INFO, l->info_msg, l->info_len, l->last_send_ms);
}
/* snapshot of the latest inference record (flag SNAPSHOT: it is not a new window) */
static inline void blk__queue_inference_snapshot(ble_link *l, uint32_t now_ms) {
    if (!l->last_inf_len || (uint32_t)(now_ms - l->last_inf_ms) > BLK_INFERENCE_MAX_AGE_MS) return;
    if (blk__slot_copy(l, BLK_S_INFERENCE, l->last_inf, l->last_inf_len, l->last_inf_ms)) {
        blk_slot *sl = &l->slot[BLK_S_INFERENCE];
        sl->buf[3] |= BLP_F_SNAPSHOT;                                     /* flags byte; CRC recomputed */
        uint16_t crc = blp_crc16(sl->buf, (uint32_t)sl->len - 2u);
        sl->buf[sl->len - 2] = (uint8_t)(crc & 0xFFu); sl->buf[sl->len - 1] = (uint8_t)(crc >> 8);
    }
}

/* ---- session ---- */
static inline void blk__start_session(ble_link *l, uint32_t now_ms) {
    blk__clear_session_data(l);
    l->session_active = 1; l->session_id++; l->tx_seq = 0;
    l->credits = BLK_TX_CREDITS; l->congested = 0; l->last_send_ms = now_ms;
    l->tokens_ms = BLK_RATE_BURST * BLK_RATE_REFILL_MS; l->rate_ms = now_ms; l->state_cmd_seen = 0;
    uint8_t body[BLP_BODY_SESSION_START];
    blp_wr w; blp_wr_init(&w, body, (uint16_t)sizeof body);
    blp_u16(&w, l->session_id); blp_u8(&w, l->had_session ? 0u : 1u); blp_u8(&w, 0);
    blp_u32(&w, 0);                                       /* boot id: carried by DEVICE_INFO; reserved here       */
    blp_u32(&w, l->event_seq); blp_u32(&w, l->inference_seq);
    blp_u32(&w, l->had_session ? (uint32_t)(now_ms - l->session_end_ms) : 0xFFFFFFFFu);
    blp_u32(&w, l->ev_missed); blp_u32(&w, l->inf_missed);
    blk__slot_put(l, BLK_S_SESSION, BLP_T_SESSION_START, blk__flags(l), body, w.n, now_ms);
    l->ev_missed = 0; l->inf_missed = 0; l->had_session = 1;
    blk__queue_info(l);
    blk__queue_inference_snapshot(l, now_ms);
    blk__queue_diag(l, 1, now_ms);
    l->want_status = 1;                                   /* the sketch offers a fresh status on its next pass    */
    l->next_status_ms = now_ms + BLK_STATUS_PERIOD_MS;
}
static inline void blk__end_session(ble_link *l, uint32_t now_ms) {
    if (!l->session_active) return;
    blk__clear_session_data(l);
    l->session_active = 0; l->session_end_ms = now_ms;
}

static inline void blk__disconnect_now(ble_link *l) { if (l->hal.disconnect) l->hal.disconnect(l->hal.ctx, l->conn); }

/* ---- commands ---- */
static inline void blk__respond(ble_link *l, uint16_t req, uint8_t cmd, uint8_t result, uint8_t detail, uint32_t now_ms) {
    if (result == BLP_RES_OK) l->c.commands_accepted++; else l->c.commands_rejected++;
    if (!l->session_active) return;                       /* no session: nobody to answer (counted above)        */
    if (l->rs_n >= BLK_RSQ) { l->c.dropped_queue_full++; return; }
    uint8_t rel = 0xFF, am = 0xFF, body[BLP_BODY_CMD_RESPONSE];
    if (l->hal.states) l->hal.states(l->hal.ctx, &rel, &am);
    uint16_t n = blp_response_body(body, req, cmd, result, detail, rel, am);
    if (blp_msg_build(l->rsq[(l->rs_head + l->rs_n) % BLK_RSQ], (uint16_t)sizeof l->rsq[0], BLP_T_CMD_RESPONSE, blk__flags(l), now_ms, body, n)) {
        l->rs_n++; blk__note_hw(l);
    }
}

/* A session needs an LE Secure Connections link, or the wired bench link (physical access to the cable, the same
   access the serial console has). A wired link is never "encrypted" and never bonded: commands that need either
   (every COMMAND write and every state-changing command) stay refused on it. */
static inline int blk__link_authorized(const ble_link *l) { return l->connected && ((l->encrypted && l->sc) || l->wired); }

/* Policy for one decoded command (order: authorization, rate, duplicate, command class, configuration, security
   strength, state-command rate, execution). Returns the result code; *detail receives the executor's detail. */
static inline uint8_t blk__decide(ble_link *l, const blp_command *c, uint32_t now_ms, uint8_t *detail) {
    *detail = 0;
    if (!blk__link_authorized(l)) { l->c.unauthorized_requests++; return BLP_RES_NOT_AUTHORIZED; }
    if (l->tokens_ms < BLK_RATE_REFILL_MS) { l->c.rate_limited++; return BLP_RES_RATE_LIMITED; }
    l->tokens_ms -= BLK_RATE_REFILL_MS;
    for (int i = 0; i < l->dup_n; i++)
        if (l->dup_req[i] == c->request_id && l->dup_cmd[i] == c->cmd) { l->c.duplicates++; *detail = l->dup_res[i]; return BLP_RES_DUPLICATE; }
    uint8_t r;
    if (blp_cmd_is_prohibited(c->cmd)) r = BLP_RES_PROHIBITED;
    else if (blp_cmd_is_query(c->cmd)) {
        if (c->cmd == BLP_CMD_GET_DEVICE_INFO || c->cmd == BLP_CMD_GET_SNAPSHOT) blk__queue_info(l);
        if (c->cmd == BLP_CMD_GET_STATUS || c->cmd == BLP_CMD_GET_SNAPSHOT) l->want_status = 1;
        if (c->cmd == BLP_CMD_GET_SNAPSHOT) blk__queue_inference_snapshot(l, now_ms);
        if (c->cmd == BLP_CMD_GET_COMM_DIAG || c->cmd == BLP_CMD_GET_SNAPSHOT) blk__queue_diag(l, 1, now_ms);
        r = BLP_RES_OK;
    } else if (blp_cmd_is_state_changing(c->cmd)) {
        if (!l->state_commands_enabled) r = BLP_RES_DISABLED_IN_CONFIGURATION;
        else if (!(l->bonded && l->mitm)) r = BLP_RES_REQUIRES_AUTHENTICATED_PAIRING;
        else if (l->state_cmd_seen && (uint32_t)(now_ms - l->last_state_cmd_ms) < BLK_STATE_CMD_MIN_MS) { l->c.rate_limited++; r = BLP_RES_RATE_LIMITED; }
        else {
            l->state_cmd_seen = 1; l->last_state_cmd_ms = now_ms;
            r = l->hal.execute ? l->hal.execute(l->hal.ctx, c->cmd, detail) : (uint8_t)BLP_RES_UNSUPPORTED_COMMAND;
        }
    } else r = BLP_RES_UNSUPPORTED_COMMAND;
    uint8_t k;
    if (l->dup_n < BLK_DUP_CACHE) k = l->dup_n++; else k = (uint8_t)(l->dup_next++ % BLK_DUP_CACHE);
    l->dup_req[k] = c->request_id; l->dup_cmd[k] = c->cmd; l->dup_res[k] = r;
    return r;
}

/* one complete client message from the reassembler */
static inline void blk__on_message(ble_link *l, uint16_t len, uint32_t now_ms) {
    blp_command c;
    l->c.rx_messages++;
    uint8_t res = blp_command_decode(l->rxbuf, len, &c);
    if (res != BLP_RES_OK) { l->c.protocol_errors++; blk__respond(l, c.request_id, c.cmd, res, 0, now_ms); return; }
    if (l->cq_n >= BLK_CMDQ) { blk__respond(l, c.request_id, c.cmd, BLP_RES_BUSY, 0, now_ms); return; }
    l->cmdq[(l->cq_head + l->cq_n) % BLK_CMDQ] = c; l->cq_n++; blk__note_hw(l);
}

static inline void blk__on_write(ble_link *l, const blk_event *e, uint32_t now_ms) {
    if (!l->connected || e->conn != l->conn) return;
    if (!l->encrypted) { l->c.unauthorized_requests++; return; }   /* the stack's permissions should already refuse */
    l->c.rx_fragments++;
    if (e->len > BLK_WRITE_MAX || e->flag) { l->c.protocol_errors++; return; }   /* flag: truncated by the glue */
    int done = 0; uint16_t mlen = 0;
    uint32_t to_before = l->rx.errors[BLP_E_TIMEOUT];
    blp_status s = blp_reasm_push(&l->rx, e->data, e->len, now_ms, &done, &mlen);
    l->c.reasm_timeouts += l->rx.errors[BLP_E_TIMEOUT] - to_before;
    if (s != BLP_OK) { l->c.protocol_errors++; return; }
    if (done) blk__on_message(l, mlen, now_ms);
}

/* ---- events ---- */
static inline void blk__on_event(ble_link *l, const blk_event *e, uint32_t now_ms) {
    switch (e->kind) {
    case BLK_EV_CONNECT:
        if (l->connected) {                                   /* one client at a time: refuse the second */
            l->c.second_client_rejections++;
            if (l->hal.disconnect) l->hal.disconnect(l->hal.ctx, e->conn);
            break;
        }
        l->connected = 1; l->conn = e->conn; l->mtu = BLP_ATT_MTU_MIN; l->subscribed = 0;
        l->encrypted = l->bonded = l->mitm = l->sc = 0; l->connected_ms = now_ms; l->adv_active = 0;
        if (l->c.connections) l->c.reconnects++;
        l->c.connections++;
        blp_reasm_reset(&l->rx);
        break;
    case BLK_EV_DISCONNECT:
        if (!l->connected || e->conn != l->conn) break;       /* the refused second client, or stale */
        blk__end_session(l, now_ms);
        blk__clear_session_data(l);
        l->connected = 0; l->subscribed = 0; l->encrypted = l->bonded = l->mitm = l->sc = 0; l->mtu = BLP_ATT_MTU_MIN;
        if (l->hal.clear_subscription) l->hal.clear_subscription(l->hal.ctx);
        l->c.disconnections++;
        l->adv_active = 0; l->adv_next_ms = now_ms; l->adv_backoff_ms = BLK_ADV_BACKOFF_MIN_MS;
        break;
    case BLK_EV_MTU:
        if (l->connected && e->conn == l->conn)
            l->mtu = e->value < BLP_ATT_MTU_MIN ? (uint16_t)BLP_ATT_MTU_MIN : e->value > BLP_ATT_MTU_MAX ? (uint16_t)BLP_ATT_MTU_MAX : e->value;
        break;
    case BLK_EV_SUBSCRIBE:
        if (l->connected && e->conn == l->conn) l->subscribed = (uint8_t)((e->value & 1u) != 0);
        break;
    case BLK_EV_AUTH:
        /* bound to the connection it belongs to: a refused second client's pairing outcome never changes (or ends)
           the current session; an outcome the transport could not attribute arrives as BLK_CONN_UNKNOWN */
        if (!l->connected || e->conn != l->conn) break;
        if (!e->flag) { l->c.security_failures++; blk__disconnect_now(l); break; }
        if (!(e->value & BLK_AUTH_SC)) { l->c.security_failures++; blk__disconnect_now(l); break; }   /* no legacy pairing */
        l->encrypted = 1; l->sc = 1;
        l->bonded = (uint8_t)((e->value & BLK_AUTH_BOND) != 0); l->mitm = (uint8_t)((e->value & BLK_AUTH_MITM) != 0);
        break;
    case BLK_EV_WRITE: blk__on_write(l, e, now_ms); break;
    case BLK_EV_CONGEST: if (e->flag && !l->congested) l->c.congestion_events++; l->congested = e->flag; break;
    case BLK_EV_TX_DONE:                                  /* raised by the stack for every notification it took */
        if (!l->connected || e->conn != l->conn) break;
        if (l->credits < BLK_TX_CREDITS) l->credits++;
        if (!e->flag) {                                   /* the stack did not send a fragment: the client cannot
                                                             complete the message it belongs to */
            l->c.tx_failures++;
            if (l->cur_active && l->cur_next > 0) { l->c.messages_aborted++; l->cur_active = 0; }
        }
        break;
    case BLK_EV_PAIRING_REJECTED: l->c.security_failures++; l->c.unauthorized_requests++; break;
    case BLK_EV_ADV_FAILED:
        l->adv_active = 0; l->c.adv_failures++;
        l->adv_next_ms = now_ms + l->adv_backoff_ms;
        l->adv_backoff_ms = l->adv_backoff_ms >= BLK_ADV_BACKOFF_MAX_MS / 2 ? BLK_ADV_BACKOFF_MAX_MS : l->adv_backoff_ms * 2u;
        break;
    default: break;
    }
}

/* ---- transmission ---- */
static inline int blk__select(ble_link *l, uint32_t now_ms) {
    const uint8_t *src = NULL; uint16_t n = 0;
    for (;;) {
        if (l->slot[BLK_S_SESSION].used) { blk_slot *s = &l->slot[BLK_S_SESSION]; src = s->buf; n = s->len; s->used = 0; break; }
        if (l->rs_n) { src = l->rsq[l->rs_head]; n = (uint16_t)sizeof l->rsq[0]; l->rs_head = (uint8_t)((l->rs_head + 1) % BLK_RSQ); l->rs_n--; break; }
        if (l->ev_n) { src = l->evq[l->ev_head]; n = (uint16_t)sizeof l->evq[0]; l->ev_head = (uint8_t)((l->ev_head + 1) % BLK_EVQ); l->ev_n--; break; }
        if (l->slot[BLK_S_INFO].used) { blk_slot *s = &l->slot[BLK_S_INFO]; src = s->buf; n = s->len; s->used = 0; break; }
        if (l->slot[BLK_S_INFERENCE].used) {
            blk_slot *s = &l->slot[BLK_S_INFERENCE]; s->used = 0;
            if ((uint32_t)(now_ms - s->created_ms) > BLK_INFERENCE_MAX_AGE_MS) { l->c.dropped_stale++; continue; }
            src = s->buf; n = s->len; break;
        }
        if (l->slot[BLK_S_STATUS].used) {
            blk_slot *s = &l->slot[BLK_S_STATUS]; s->used = 0;
            if ((uint32_t)(now_ms - s->created_ms) > BLK_STATUS_MAX_AGE_MS) { l->c.dropped_stale++; l->want_status = 1; continue; }
            src = s->buf; n = s->len; break;
        }
        if (l->slot[BLK_S_DIAG].used) { blk_slot *s = &l->slot[BLK_S_DIAG]; src = s->buf; n = s->len; s->used = 0; break; }
        return 0;
    }
    memcpy(l->cur, src, n);
    l->cur_len = n; l->cur_mtu = l->mtu; l->cur_seq = l->tx_seq++; l->cur_next = 0; l->cur_retries = 0;
    l->cur_count = (uint8_t)blp_frag_count(n, l->cur_mtu); l->cur_active = 1;
    return 1;
}

static inline void blk__transmit(ble_link *l, uint32_t now_ms) {
    if (!l->session_active || !l->hal.notify) return;
    if (l->cur_active && l->cur_next > 0 && (uint32_t)(now_ms - l->cur_last_ms) >= BLK_TX_FRAGMENT_GAP_MS) {
        l->c.messages_aborted++; l->cur_active = 0;        /* the client has (or will have) discarded the partial message */
    }
    if (l->credits == 0 && (uint32_t)(now_ms - l->last_send_ms) >= BLK_CREDIT_TIMEOUT_MS) { l->credits = BLK_TX_CREDITS; l->c.credit_timeouts++; }
    for (int k = 0; k < BLK_FRAGS_PER_PASS; k++) {
        if (l->congested || l->credits == 0) return;
        if (!l->cur_active && !blk__select(l, now_ms)) return;
        uint8_t frag[BLP_ATT_MTU_MAX];
        uint16_t fl = blp_frag_build(frag, l->cur, l->cur_len, l->cur_seq, l->cur_next, l->cur_mtu);
        if (!fl) { l->c.messages_aborted++; l->cur_active = 0; continue; }
        int rc = l->hal.notify(l->hal.ctx, l->conn, frag, fl);
        if (rc == 0) {
            l->credits--; l->last_send_ms = now_ms; l->c.fragments_sent++; l->cur_retries = 0; l->cur_last_ms = now_ms;
            if (++l->cur_next >= l->cur_count) { l->cur_active = 0; l->c.messages_sent++; }
        } else if (rc > 0) {
            l->c.tx_retries++;
            if (++l->cur_retries > BLK_TX_RETRY_MAX) { l->c.tx_failures++; l->c.messages_aborted++; l->cur_active = 0; }
            return;
        } else {
            l->c.tx_failures++; l->c.messages_aborted++; l->cur_active = 0;
            return;
        }
    }
}

/* ---- local control (serial console; physical access to the device) ---- */
static inline void blk_open_pairing_window(ble_link *l, uint32_t now_ms) { l->pair_until_ms = now_ms + BLK_PAIRING_WINDOW_MS; l->pair_open = 1; l->pairing_allowed = 1; }
static inline void blk_close_pairing_window(ble_link *l) { l->pair_open = 0; l->pairing_allowed = 0; }

/* ---- the loop entry: bounded work, never blocks ---- */
static inline void blk_service(ble_link *l, uint32_t now_ms) {
    if (!l->init_ok) { blk__set_state(l); return; }
    blk_event e;
    for (int i = 0; i < BLK_EVENTS_PER_PASS && blk__take(l, &e); i++) blk__on_event(l, &e, now_ms);
    if (l->pair_open && (int32_t)(now_ms - l->pair_until_ms) >= 0) blk_close_pairing_window(l);
    if (!l->connected && !l->adv_active && (int32_t)(now_ms - l->adv_next_ms) >= 0) {
        if (l->hal.adv_start && l->hal.adv_start(l->hal.ctx) == 0) { l->adv_active = 1; l->c.adv_starts++; }
        else {
            l->c.adv_failures++; l->adv_next_ms = now_ms + l->adv_backoff_ms;
            l->adv_backoff_ms = l->adv_backoff_ms >= BLK_ADV_BACKOFF_MAX_MS / 2 ? BLK_ADV_BACKOFF_MAX_MS : l->adv_backoff_ms * 2u;
        }
    }
    if (l->connected && !l->encrypted && !l->wired && (uint32_t)(now_ms - l->connected_ms) >= BLK_SECURE_TIMEOUT_MS) {
        l->c.security_failures++; l->connected_ms = now_ms; blk__disconnect_now(l);
    }
    int ready = l->connected && blk__link_authorized(l) && l->subscribed;
    if (ready && !l->session_active) blk__start_session(l, now_ms);
    else if (!ready && l->session_active) blk__end_session(l, now_ms);
    if (blp_reasm_tick(&l->rx, now_ms)) l->c.reasm_timeouts++;
    {                                                     /* token bucket: elapsed time is the credit, capped */
        uint32_t cap = BLK_RATE_BURST * BLK_RATE_REFILL_MS, el = (uint32_t)(now_ms - l->rate_ms);
        l->rate_ms = now_ms;
        l->tokens_ms = (cap - l->tokens_ms) <= el ? cap : l->tokens_ms + el;
    }
    /* a command is executed only when its response has a free slot, so an executed command is never left unanswered */
    for (int i = 0; i < BLK_CMDS_PER_PASS && l->cq_n && l->rs_n < BLK_RSQ; i++) {
        blp_command c = l->cmdq[l->cq_head]; l->cq_head = (uint8_t)((l->cq_head + 1) % BLK_CMDQ); l->cq_n--;
        uint8_t detail = 0, r = blk__decide(l, &c, now_ms, &detail);
        blk__respond(l, c.request_id, c.cmd, r, detail, now_ms);
    }
    if (l->session_active) {
        if ((int32_t)(now_ms - l->next_status_ms) >= 0) l->want_status = 1;
        if ((int32_t)(now_ms - l->next_diag_ms) >= 0) blk__queue_diag(l, 0, now_ms);
    }
    blk__transmit(l, now_ms);
    blk__set_state(l);
}

#endif /* AURALIS_BLE_LINK_H */
