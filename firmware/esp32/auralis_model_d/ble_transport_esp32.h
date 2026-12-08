/*
 * ble_transport_esp32.h - Bluedroid (ESP32 Arduino core 3.1.3 "BLE" library, Apache-2.0) transport for ble_link.h.
 * Compiled only when AURALIS_BLE_ENABLED=1 (firmware_build.py --ble). Both ESP32 and ESP32-C3 use the same code.
 *
 * GATT database (UUIDs in ble_protocol.h; registry documentation/system-architecture/telemetry/ble-gatt-registry-v1.json):
 *   service  7a3e0001-...           primary, advertised (128-bit UUID only; no data, no serial number)
 *   INFO     7a3e0002-...  read     DEVICE_INFO message                        permission: encrypted read
 *   DATA     7a3e0003-...  notify   device -> client fragments                 CCCD: encrypted read / write
 *   COMMAND  7a3e0004-...  write    client -> device fragments (with response) permission: encrypted write
 *
 * Security (what the stack is configured to do; physical behaviour NOT verified):
 *   LE Secure Connections only (legacy pairing refused: ESP_BLE_SM_ONLY_ACCEPT_SPECIFIED_SEC_AUTH), bonding, 128-bit
 *   keys, IO capability NoInputNoOutput -> "Just Works": the link is encrypted and protected against passive
 *   eavesdropping, but NOT authenticated against a man in the middle during pairing (no display, keypad or OOB channel
 *   exists on this hardware). New bonds are accepted only while the pairing window is open (serial command 'b',
 *   physical access, 120 s); a bonded client re-encrypts with its stored keys at any time. Characteristic permissions
 *   make the stack refuse every read, write and subscription on an unencrypted link. If any security parameter
 *   cannot be set, initialisation FAILS (BLE stays off); there is no insecure fallback.
 *
 * Callback rules: the stack's GAP / GATTS callbacks run in the Bluedroid task. They only copy the event into the
 * link's bounded inbox (blk_post) and, for the pairing decision, read one byte. All processing happens in loop().
 * BLECharacteristic::indicate() is not used (it blocks until the client confirms); notifications are sent with
 * esp_ble_gatts_send_indicate(..., false), which copies the data and returns.
 */
#ifndef AURALIS_BLE_TRANSPORT_ESP32_H
#define AURALIS_BLE_TRANSPORT_ESP32_H

#if AURALIS_BLE_ENABLED
#include <BLEDevice.h>
#include <BLEServer.h>
#include <BLEUtils.h>
#include <BLE2902.h>
#include "esp_gap_ble_api.h"
#include "esp_gatts_api.h"
#include "ble_link.h"

#if CONFIG_IDF_TARGET_ESP32 && defined(AURALIS_DIAGNOSTIC_BUILD) && AURALIS_DIAGNOSTIC_BUILD
/* Found with firmware_build.py --board esp32_devkit --ble: the diagnostic build's static buffers plus the classic
   ESP32 Bluedroid controller's DRAM reservation overflow dram0_0_seg by about 13.5 kB. The normal DevKit build with
   BLE fits; the primary XIAO ESP32-C3 targets fit in both modes. */
#error "BLE is not supported in the diagnostic build on the classic ESP32 (DevKit): static DRAM does not fit; use the normal build or the XIAO ESP32-C3"
#endif

static ble_link BLE_LINK;
static portMUX_TYPE bleMux = portMUX_INITIALIZER_UNLOCKED;
static BLEServer *bleServer = nullptr;
static BLECharacteristic *bleData = nullptr, *bleCmd = nullptr, *bleInfo = nullptr;
static BLE2902 *bleCccd = nullptr;
static volatile uint16_t bleGattsIf = ESP_GATT_IF_NONE;
static volatile uint16_t bleDataHandle = 0, bleCmdHandle = 0, bleCccdHandle = 0;
// remote address per connection id (needed to close a link); written in the stack task under bleMux
struct BlePeer { uint8_t used; uint16_t conn; esp_bd_addr_t bda; };
static BlePeer blePeers[4];
static uint32_t bleInitStep = 0;            // last completed initialisation step (reported on failure)

static void bleLock(void *) { portENTER_CRITICAL(&bleMux); }
static void bleUnlock(void *) { portEXIT_CRITICAL(&bleMux); }

static void blePostSimple(uint8_t kind, uint16_t conn, uint16_t value, uint8_t flag) {
  blk_event e; e.kind = kind; e.conn = conn; e.value = value; e.flag = flag; e.len = 0;
  blk_post(&BLE_LINK, &e);
}

static int bleHalAdvStart(void *) { BLEDevice::startAdvertising(); return 0; }   // asynchronous; failure -> GAP event
static int bleHalNotify(void *, uint16_t conn, const uint8_t *d, uint16_t n) {
  uint16_t gif = bleGattsIf, h = bleDataHandle;
  if (gif == ESP_GATT_IF_NONE || h == 0) return -1;
  esp_err_t rc = esp_ble_gatts_send_indicate((esp_gatt_if_t)gif, conn, h, n, (uint8_t *)d, false);
  if (rc == ESP_OK) return 0;
  return rc == ESP_ERR_NO_MEM ? 1 : -1;                // stack buffers full: retry later; anything else: error
}
static int bleHalDisconnect(void *, uint16_t conn) {
  esp_bd_addr_t bda; bool found = false;
  portENTER_CRITICAL(&bleMux);
  for (auto &p : blePeers) if (p.used && p.conn == conn) { memcpy(bda, p.bda, sizeof bda); found = true; }
  portEXIT_CRITICAL(&bleMux);
  return found ? (int)esp_ble_gap_disconnect(bda) : -1;
}
static void bleHalClearSubscription(void *) { if (bleCccd) bleCccd->setNotifications(false); }

// GATT server events (Bluedroid task): copy only.
static void bleGattsEvent(esp_gatts_cb_event_t event, esp_gatt_if_t gatts_if, esp_ble_gatts_cb_param_t *param) {
  switch (event) {
    case ESP_GATTS_CONNECT_EVT:
      bleGattsIf = gatts_if;
      portENTER_CRITICAL(&bleMux);
      for (auto &p : blePeers) if (!p.used || p.conn == param->connect.conn_id) {
        p.used = 1; p.conn = param->connect.conn_id; memcpy(p.bda, param->connect.remote_bda, sizeof p.bda); break;
      }
      portEXIT_CRITICAL(&bleMux);
      blePostSimple(BLK_EV_CONNECT, param->connect.conn_id, 0, 0);
      break;
    case ESP_GATTS_DISCONNECT_EVT:
      portENTER_CRITICAL(&bleMux);
      for (auto &p : blePeers) if (p.used && p.conn == param->disconnect.conn_id) p.used = 0;
      portEXIT_CRITICAL(&bleMux);
      blePostSimple(BLK_EV_DISCONNECT, param->disconnect.conn_id, (uint16_t)param->disconnect.reason, 0);
      break;
    case ESP_GATTS_MTU_EVT: blePostSimple(BLK_EV_MTU, param->mtu.conn_id, param->mtu.mtu, 0); break;
    case ESP_GATTS_CONF_EVT: blePostSimple(BLK_EV_TX_DONE, param->conf.conn_id, 0, param->conf.status == ESP_GATT_OK); break;
    case ESP_GATTS_CONGEST_EVT: blePostSimple(BLK_EV_CONGEST, param->congest.conn_id, 0, param->congest.congested ? 1 : 0); break;
    case ESP_GATTS_WRITE_EVT: {
      const uint16_t h = param->write.handle;
      if (h == bleCccdHandle && param->write.len >= 2) {
        blePostSimple(BLK_EV_SUBSCRIBE, param->write.conn_id, (uint16_t)(param->write.value[0] | (param->write.value[1] << 8)), 0);
      } else if (h == bleCmdHandle) {
        blk_event e; e.kind = BLK_EV_WRITE; e.conn = param->write.conn_id; e.value = 0;
        e.flag = (param->write.is_prep || param->write.len > BLK_WRITE_MAX) ? 1 : 0;   // long / queued writes refused
        e.len = (uint8_t)(param->write.len > BLK_WRITE_MAX ? BLK_WRITE_MAX : param->write.len);
        memcpy(e.data, param->write.value, e.len);
        blk_post(&BLE_LINK, &e);
      }
      break;
    }
    default: break;
  }
}

// GAP events (Bluedroid task): copy only.
static void bleGapEvent(esp_gap_ble_cb_event_t event, esp_ble_gap_cb_param_t *param) {
  if (event == ESP_GAP_BLE_AUTH_CMPL_EVT) {
    const esp_ble_auth_cmpl_t &a = param->ble_security.auth_cmpl;
    // AUTH_CMPL carries the peer address, not a connection id: resolve it so the link applies the outcome only to
    // the connection it belongs to (GATTS CONNECT, which fills blePeers, precedes it in the same Bluedroid task)
    uint16_t conn = BLK_CONN_UNKNOWN;
    portENTER_CRITICAL(&bleMux);
    for (auto &p : blePeers) if (p.used && memcmp(p.bda, a.bd_addr, sizeof p.bda) == 0) { conn = p.conn; break; }
    portEXIT_CRITICAL(&bleMux);
    blePostSimple(BLK_EV_AUTH, conn, (uint16_t)a.auth_mode, a.success ? 1 : 0);
  } else if (event == ESP_GAP_BLE_ADV_START_COMPLETE_EVT && param->adv_start_cmpl.status != ESP_BT_STATUS_SUCCESS) {
    blePostSimple(BLK_EV_ADV_FAILED, 0, (uint16_t)param->adv_start_cmpl.status, 0);
  }
}

// Pairing decision: only while the locally opened pairing window is open. Numeric comparison / passkey entry cannot
// happen on this hardware (no display, no keypad): every such request is refused.
class AuralisBleSecurity : public BLESecurityCallbacks {
  uint32_t onPassKeyRequest() override { return 0; }
  void onPassKeyNotify(uint32_t) override {}
  bool onConfirmPIN(uint32_t) override { return false; }
  bool onSecurityRequest() override {
    bool ok = BLE_LINK.pairing_allowed != 0;
    if (!ok) blePostSimple(BLK_EV_PAIRING_REJECTED, 0, 0, 0);
    return ok;
  }
  void onAuthenticationComplete(esp_ble_auth_cmpl_t) override {}   // handled in bleGapEvent
};
static AuralisBleSecurity bleSecurity;

static bool bleSetSec(esp_ble_sm_param_t p, void *v, uint8_t n) { return esp_ble_gap_set_security_param(p, v, n) == ESP_OK; }

// Creates the stack, security configuration and GATT database. Returns false (and the step that failed) on any
// error; the caller then starts the link in BLK_FAILED. Runs once in setup(), before acquisition starts.
static bool bleTransportInit(const uint8_t *info_msg, uint16_t info_len) {
  bleInitStep = 1;
  BLEDevice::init(BLP_DEVICE_NAME);
  if (!BLEDevice::getInitialized()) return false;
  bleInitStep = 2;
  BLEDevice::setCustomGattsHandler(bleGattsEvent);
  BLEDevice::setCustomGapHandler(bleGapEvent);
  if (BLEDevice::setMTU(BLP_ATT_MTU_LOCAL) != ESP_OK) return false;
  bleInitStep = 3;                                     // security: LE Secure Connections + bonding, no fallback
  esp_ble_auth_req_t auth = ESP_LE_AUTH_REQ_SC_BOND;
  esp_ble_io_cap_t io = ESP_IO_CAP_NONE;
  uint8_t keySize = 16, initKey = ESP_BLE_ENC_KEY_MASK | ESP_BLE_ID_KEY_MASK, respKey = ESP_BLE_ENC_KEY_MASK | ESP_BLE_ID_KEY_MASK;
  uint8_t only = ESP_BLE_ONLY_ACCEPT_SPECIFIED_AUTH_ENABLE;
  if (!bleSetSec(ESP_BLE_SM_AUTHEN_REQ_MODE, &auth, sizeof auth) || !bleSetSec(ESP_BLE_SM_IOCAP_MODE, &io, sizeof io) ||
      !bleSetSec(ESP_BLE_SM_MAX_KEY_SIZE, &keySize, 1) || !bleSetSec(ESP_BLE_SM_SET_INIT_KEY, &initKey, 1) ||
      !bleSetSec(ESP_BLE_SM_SET_RSP_KEY, &respKey, 1) || !bleSetSec(ESP_BLE_SM_ONLY_ACCEPT_SPECIFIED_SEC_AUTH, &only, 1))
    return false;
  // The device never initiates security (no BLEDevice::setEncryptionLevel, no esp_ble_set_encryption). If it did,
  // Bluedroid's SMP_Pair() would mark the pairing as locally started (SMP_PAIR_FLAGS_WE_STARTED_DD) and the
  // central's Pairing Request would then be answered without ESP_GAP_BLE_SEC_REQ_EVT, i.e. without
  // onSecurityRequest() and therefore outside the pairing window (ESP-IDF v5.3.2 smp_act.c smp_proc_pair_cmd,
  // smp_api.c SMP_Pair, btm_ble.c btm_ble_set_encryption). The central starts pairing (or, if bonded, encryption)
  // when it meets the encrypted attribute permissions below; a link left unencrypted is closed by the link layer.
  BLEDevice::setSecurityCallbacks(&bleSecurity);
  bleInitStep = 4;                                     // GATT database
  bleServer = BLEDevice::createServer();
  if (!bleServer) return false;
  BLEService *svc = bleServer->createService(BLEUUID(BLP_UUID_SERVICE), 16, 0);
  if (!svc) return false;
  bleInfo = svc->createCharacteristic(BLP_UUID_INFO, BLECharacteristic::PROPERTY_READ);
  bleData = svc->createCharacteristic(BLP_UUID_DATA, BLECharacteristic::PROPERTY_NOTIFY);
  bleCmd = svc->createCharacteristic(BLP_UUID_COMMAND, BLECharacteristic::PROPERTY_WRITE);
  if (!bleInfo || !bleData || !bleCmd) return false;
  bleInfo->setAccessPermissions(ESP_GATT_PERM_READ_ENCRYPTED);
  bleData->setAccessPermissions(ESP_GATT_PERM_READ_ENCRYPTED);
  bleCmd->setAccessPermissions(ESP_GATT_PERM_WRITE_ENCRYPTED);
  bleCccd = new BLE2902();
  if (!bleCccd) return false;
  bleCccd->setAccessPermissions(ESP_GATT_PERM_READ_ENCRYPTED | ESP_GATT_PERM_WRITE_ENCRYPTED);
  bleData->addDescriptor(bleCccd);
  bleInfo->setValue((uint8_t *)info_msg, info_len);
  svc->start();
  bleDataHandle = bleData->getHandle(); bleCmdHandle = bleCmd->getHandle(); bleCccdHandle = bleCccd->getHandle();
  if (!bleDataHandle || !bleCmdHandle || !bleCccdHandle) return false;
  bleInitStep = 5;                                     // advertising content (started by the link)
  BLEAdvertising *adv = BLEDevice::getAdvertising();
  if (!adv) return false;
  adv->addServiceUUID(BLP_UUID_SERVICE);
  adv->setScanResponse(true);
  bleInitStep = 6;
  return true;
}

// Bond management (loop context, local console only).
static int bleBondCount() { return esp_ble_get_bond_device_num(); }
static int bleRemoveAllBonds() {
  int n = esp_ble_get_bond_device_num();
  if (n <= 0) return 0;
  if (n > 16) n = 16;
  esp_ble_bond_dev_t list[16];
  if (esp_ble_get_bond_device_list(&n, list) != ESP_OK) return -1;
  int removed = 0;
  for (int i = 0; i < n; i++) if (esp_ble_remove_bond_device(list[i].bd_addr) == ESP_OK) removed++;
  return removed;
}

#endif /* AURALIS_BLE_ENABLED */
#endif /* AURALIS_BLE_TRANSPORT_ESP32_H */
