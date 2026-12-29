/*
 * serial_link_esp32.h - the USB bench link: a second, wired transport for ble_link.h over the USB CDC serial port.
 * Compiled only with AURALIS_SERIAL_LINK=1, which needs AURALIS_BLE_ENABLED=1 (firmware_build.py --ble) and the
 * diagnostic build (auralis_model_d.ino refuses anything else).
 *
 * What it is for: bench tests of the whole data path (device -> USB -> gateway -> store -> API -> dashboard) with the
 * diagnostic firmware's bench-only configuration (AURALIS_P4_AS_BUILT_BENCH_EXCITATION: resistor fixtures, never a
 * person). It carries the records the firmware already produces, byte for byte as BLE notifications carry them, in
 * the text lines of serial_link_codec.h. Framing, CRC, sequence numbers and gap accounting are the BLE protocol's.
 *
 * What it is not: a second command interface. The host can take the link, subscribe and release it; it can never
 * write the COMMAND characteristic, so no state-changing command reaches the firmware through it. The link is marked
 * `wired` (ble_link.h): sessions run without BLE encryption because the cable is a point-to-point connection under
 * the operator's physical control, the same access the serial console already has; the link reports itself as not
 * encrypted and not bonded in COMM_DIAG.
 *
 * Live runs: a subscription is the request for a bench live run (diagnostic_firmware.h serialBenchRun): the soak loop
 * runs while the host stays subscribed and stops when it unsubscribes, closes, stops sending for SLK_HOST_TIMEOUT_MS
 * or the USB host goes away. Every record is flagged by the diagnostic build's DEVICE_INFO.
 *
 * Raw samples: once a second while subscribed, an "AURL R" line carries the latest values the acquisition already
 * holds (MAX30100 infrared counts, the ADS1115 EDA frame, the NTC temperature and supply, the accelerometer
 * magnitude). Copies for the bench operator: never part of a record, never read back by the pipeline, skipped rather
 * than delayed when the host is slow. The gateway keeps them in memory only.
 *
 * Concurrency: every event is posted from the firmware loop (serial input is read there), so no lock is needed.
 */
#ifndef AURALIS_SERIAL_LINK_ESP32_H
#define AURALIS_SERIAL_LINK_ESP32_H

#if AURALIS_BLE_ENABLED && AURALIS_SERIAL_LINK
#include "ble_link.h"
#include "serial_link_codec.h"

static ble_link SER_LINK;
static uint16_t serConn = 0;            // connection id of the current host (a new OPEN takes a new one)
static uint8_t serOpen = 0, serSubscribed = 0, serLiveRequested = 0, serLiveActive = 0;
static uint32_t serLastHostMs = 0;
static char serOut[SLK_LINE_MAX + 1];
// Bench raw-sample line (serial_link_codec.h "AURL R"): fed from the acquisition glue, sent once a second while the
// host is subscribed. Copies only; nothing here is read back by the pipeline.
static slk_raw SER_RAW;
static uint32_t serRawLastMs = 0, serRawSent = 0, serRawSkipped = 0;
static char serRawOut[SLK_RAW_LINE_MAX];
static void serRawPpg(const uint32_t *v, int n) { slk_raw_ppg(&SER_RAW, v, n); }
static void serRawEda(const eda_sample *e) { slk_raw_eda(&SER_RAW, e->node_v, e->ref_v, e->raw_us, e->conductance_us, e->invalid); }
static void serRawTemp(float tempC, float supplyV) { slk_raw_temp(&SER_RAW, tempC, supplyV); }
static void serRawMotion(float g) { slk_raw_motion(&SER_RAW, g); }
static void serRawBeat(float bpm, float quality, int beats) { slk_raw_beat(&SER_RAW, bpm, quality, beats); }

static void serPost(uint8_t kind, uint16_t value, uint8_t flag) {
  blk_event e; memset(&e, 0, sizeof e);
  e.kind = kind; e.conn = serConn; e.value = value; e.flag = flag;
  blk_post(&SER_LINK, &e);
}

static int serHalAdvStart(void *) { return 0; }        // nothing to advertise: the link waits for a host's OPEN
static int serHalNotify(void *, uint16_t conn, const uint8_t *d, uint16_t n) {
  if (!serOpen || conn != serConn) return -1;
  size_t len = slk_format(serOut, sizeof serOut, 'F', d, n);
  if (len == 0) return -1;
  if (Serial.availableForWrite() < (int)len) return 1;  // host not reading fast enough: the link retries (bounded)
  Serial.write((const uint8_t *)serOut, len);
  serPost(BLK_EV_TX_DONE, 0, 1);                       // written synchronously: the credit comes back at once
  return 0;
}
#define SER_USB_GONE_MS 2000u
static void serRelease(const char *why) {
  if (serOpen) serPost(BLK_EV_DISCONNECT, 0, 0);
  serOpen = 0; serSubscribed = 0; serLiveRequested = 0;
  Serial.printf("AURL S closed\n");
  Serial.printf("USB bench link closed (%s)\n", why);
}
static int serHalDisconnect(void *, uint16_t conn) { if (serOpen && conn == serConn) serRelease("link layer"); return 0; }

// Called once from bleStart(): the same DEVICE_INFO body as BLE (the firmware's identity does not depend on the link).
static void serStart(const uint8_t *infoBody, uint16_t n, void (*states)(void *, uint8_t *, uint8_t *), uint32_t ms) {
  slk_raw_init(&SER_RAW);
  blk_hal hal; memset(&hal, 0, sizeof hal);
  hal.adv_start = serHalAdvStart; hal.notify = serHalNotify; hal.disconnect = serHalDisconnect;
  hal.states = states;                                 // no execute: the wired link never runs a command
  blk_init(&SER_LINK, &hal, 1, ms);
  SER_LINK.wired = 1;
  SER_LINK.diag_build = 1;                             // this link exists only in the diagnostic build
  if (!blk_set_info(&SER_LINK, infoBody, n, ms)) SER_LINK.init_ok = 0;
  Serial.printf("USB bench link: %s (\"AURL\" lines on this serial port; the gateway takes the port while it runs)\n",
                SER_LINK.init_ok ? "ready" : "INITIALISATION FAILED");
}

// One complete line from the serial console. Returns 1 when it belonged to the bench link (and was handled).
static int serLine(const char *line) {
  if (!slk_is_link_line(line)) return 0;
  serLastHostMs = millis();
  if (!SER_LINK.init_ok) { Serial.printf("AURL S unavailable\n"); return 1; }
  switch (slk_parse(line)) {
    case SLK_HELLO: {
      size_t len = slk_format(serOut, sizeof serOut, 'I', SER_LINK.info_msg, SER_LINK.info_len);
      if (len) Serial.write((const uint8_t *)serOut, len);
      break;
    }
    case SLK_OPEN:
      if (serOpen) serPost(BLK_EV_DISCONNECT, 0, 0);   // the previous host is gone (its port was closed)
      serConn++; serOpen = 1; serSubscribed = 0; serLiveRequested = 0;
      serPost(BLK_EV_CONNECT, 0, 0);
      serPost(BLK_EV_MTU, BLP_ATT_MTU_LOCAL, 0);
      Serial.printf("AURL S open\n");
      break;
    case SLK_SUB:
      if (!serOpen) { Serial.printf("AURL S not_open\n"); break; }
      serPost(BLK_EV_SUBSCRIBE, 1, 0);
      serSubscribed = 1; serLiveRequested = 1;
      Serial.printf("AURL S sub\n");
      break;
    case SLK_UNSUB:
      if (serOpen) serPost(BLK_EV_SUBSCRIBE, 0, 0);
      serSubscribed = 0; serLiveRequested = 0;
      Serial.printf("AURL S unsub\n");
      break;
    case SLK_CLOSE:
      serRelease("host");
      break;
    default:
      Serial.printf("AURL S unknown\n");
      break;
  }
  return 1;
}

// Every loop pass (from bleService): host presence, then the link's own bounded service, then the raw-sample line.
static void serService(uint32_t ms) {
  // "Serial" reads false for a moment when the host is slow to collect a burst (HWCDC clears its flag on a transmit
  // timeout). Only an absence that lasts is an unplugged cable.
  static uint32_t usbSeenMs = 0;
  if (!serOpen || Serial) usbSeenMs = ms;
  if (serOpen && (uint32_t)(ms - serLastHostMs) > SLK_HOST_TIMEOUT_MS) serRelease("host silent");
  else if (serOpen && (uint32_t)(ms - usbSeenMs) > SER_USB_GONE_MS) serRelease("USB gone");
  blk_service(&SER_LINK, ms);
  if (serOpen && serSubscribed && (uint32_t)(ms - serRawLastMs) >= 1000u) {
    serRawLastMs = ms;
    size_t len = slk_format_raw(serRawOut, sizeof serRawOut, ms, &SER_RAW);
    // Never waits: when the host is behind, this second's line is skipped (records always have priority).
    if (len && Serial.availableForWrite() >= (int)len) { Serial.write((const uint8_t *)serRawOut, len); serRawSent++; }
    else serRawSkipped++;
    slk_raw_reset(&SER_RAW);
  }
}

// Live-run control for diagnostic_firmware.h.
static bool serWantsLive() { return serLiveRequested && serOpen && serSubscribed; }
static void serLiveBegin() { serLiveRequested = 0; serLiveActive = 1; }
static void serLiveEnd() { serLiveActive = 0; }
static bool serStillSubscribed() { return serOpen && serSubscribed; }
static bool serLiveShouldStop() { return serLiveActive && !(serOpen && serSubscribed); }

#endif /* AURALIS_BLE_ENABLED && AURALIS_SERIAL_LINK */
#endif /* AURALIS_SERIAL_LINK_ESP32_H */
