# USB bench link: the wearable on its USB cable, end to end (bench only)

This guide runs the whole data path on the bench:

**wearable sensors → firmware (diagnostic bench build) → USB cable → gateway (bench mode) → encrypted store → API →
dashboard.**

> **Bench only. Never connect a person.** The bench firmware excites the EDA electrodes without the battery-only
> interlock, for resistor fixtures. A USB cable connects the board to a mains-powered computer. Connect test fixtures
> only: a resistor on the electrode terminals and a reflective target over the pulse sensor. Do not put the
> electrodes or the pulse sensor on yourself or anyone else. Human-subject data collection stays disabled until the
> ethical approval exists.

## What is real and what is not

| Path element | On this bench path |
|---|---|
| MAX30100, ADS1115, MPU6500, NTC | real sensors, read by the firmware's own acquisition |
| Window features, signal checks, Model D decision | the firmware's own on-device pipeline: `valid`, `withheld` or `not_ready` with its reasons |
| USB link | the BLE protocol's own messages, carried as `AURL` text lines (`serial_link_codec.h`) |
| Gateway | the same gate, compatibility check, validation, storage and API as for BLE |
| Dashboard | records labelled **Bench data** (bench-only firmware); the Device Manager (scan, port, connect, disconnect, stages), live values, raw bench readings, charts, recording |
| Raw readings | the firmware's own sensor values once a second (`AURL R`), kept in the gateway's memory only, never stored or scored |

Without a pulsatile optical source, the pulse sensor finds no beats. Its windows are then `withheld` and the heart-rate
tile shows "—" with the number of beats detected. Over a fixed resistor, the 5-minute calibration may be rejected
(`eda_flat`). The model then gives no score, and the dashboard says why. Neither is a fault of the link. The bench
fixtures show what each sensor measures, not physiology. The gyroscope is not read by this firmware; motion is the
accelerometer's spread in g. The as-built board has no battery reading and no vibration motor.

## Changes in this release

### 0.6.0 (29 Dec 2026): Device Manager, raw readings, start scripts

- **Firmware**
  - `serial_link_codec.h` gains `slk_raw` and `slk_format_raw`: one `AURL R` line a second while the gateway is
    subscribed, with the IR counts (minimum, maximum, count), the EDA node and reference voltages, the raw and
    corrected conductance with its invalid bits, the NTC temperature, the measured supply and the acceleration
    magnitude. Missing values are `nan`. Red is not acquired by this firmware and is not sent; there is no gyroscope.
  - `serial_link_esp32.h` sends it, skipping a second when the host is slow (`serRawSkipped`); the hooks in
    `auralis_model_d.ino` compile only with `--serial-link`. The window records, the signal checks and the Model D
    decision are unchanged; the `--ble` builds without `--serial-link` are byte-for-byte the same size as before.
- **Backend** (four operations, additive; the matrix now has 54)
  - `GET /bench/usb/ports` (`read`): the serial ports, with the last probe's outcome (`auralis`, `busy`,
    `not_auralis`) and which one is selected or held. Outside bench mode it answers `enabled: false` and lists nothing.
  - `PUT /bench/usb/port` (`write`): selects one port, or `null` for every Espressif port. Outside bench mode a named
    port is refused (409 `bench_mode_off`); an unknown one is 404.
  - `GET /bench/usb/raw` (`read`): the last 120 raw lines from the connected board, from memory.
  - `POST /devices/{device_id}/disconnection` (`write`): ends the connection without revoking the device; it can be
    connected again at once.
  - Nothing else changed: the gate, the consent checks, the bench-only admission and `PHYSICAL_COLLECTION_AUTHORISED`
    (`False`) are as before. Contracts regenerated (`export-contracts`).
- **Dashboard**
  - Device page: the **Auralis Device Manager** card. Scan USB Ports, the port list, Connect / Reconnect / Disconnect,
    Refresh Ports; device status, operating mode, device identity, last telemetry; the six stages from "USB device
    detected" to "Live monitoring operational", each with its evidence; the four sensors; the live readings; the raw
    bench readings.
  - Connect is held until "Store what the wearable sends" is agreed.
- **Scripts**: `scripts\windows\Setup-Auralis.ps1`, `Start-Auralis.ps1`, `Stop-Auralis.ps1`, `Check-Auralis.ps1`
  (sections 4 and 5).

### 0.5.0 (29 Dec 2026): the USB bench link

- **Firmware**
  - `serial_link_esp32.h` is a second, wired transport of the link layer (`ble_link.h`), compiled only with
    `--ble --serial-link` in the diagnostic build.
  - `serial_link_codec.h` holds the line framing.
  - `ble_link.h` gains a `wired` flag. A session may run on the cable without BLE encryption. COMMAND writes stay
    refused, and the flag is set only by the USB glue.
  - `ble_link.h` gains a `diag_build` flag. Every message of a diagnostic build now carries `DIAG_BUILD`, as
    DEVICE_INFO does. Before this, the gateway faulted every diagnostic session (`build_changed`), over BLE as well.
  - `diagnostic_firmware.h`: a gateway subscription starts the live run (`s`) and its end stops it.
- **Backend**
  - `gateway/usb_serial_bench.py` is the transport.
  - `AURALIS_BACKEND_BENCH_USB_SERIAL` enables it and `AURALIS_BACKEND_BENCH_USB_SERIAL_PORT` optionally names the
    port.
  - The gateway admits this one transport only with the setting. Physical BLE stays refused
    (`PHYSICAL_COLLECTION_AUTHORISED` is still `False`).
  - The transport admits only DEVICE_INFO with the diagnostic-build flag.
  - `pyserial` is an optional, hash-locked extra (`requirements/bench.txt`).
- **Dashboard**
  - The backend mode labels these records "Bench data".
  - The device page names the USB bench link and shows the bench warning.

## 0. Before you flash: the hardware owner's confirmations

The bench configuration needs three confirmation flags. Set each one only after its check has been done on *this*
assembled board:

| Flag (`firmware/esp32/auralis_model_d/board_config.h`) | Check that must be done first | Guide |
|---|---|---|
| `AURALIS_P4_AS_BUILT_WIRING_CONFIRMED` | continuity of the as-built pin map, unpowered | `esp32-hardware-validation-guide.md`, "Perfboard P4 as built", AB-0 |
| `AURALIS_P4_AS_BUILT_EDA_EXCITATION_CONFIRMED` | wrist EXC/RET network, resistors and settling measured on a bench | same guide, P4-E (and AB-E) |
| `AURALIS_P4_AS_BUILT_BENCH_EXCITATION` | the bench is resistor fixtures only (never a person) | same guide, P4-E |

Then change these three lines in `board_config.h` from `0` to `1`. Leave every other flag as it is: the motor and the
USB detection stay unconfirmed.

```c
#define AURALIS_P4_AS_BUILT_WIRING_CONFIRMED 1
#define AURALIS_P4_AS_BUILT_EDA_EXCITATION_CONFIRMED 1
#define AURALIS_P4_AS_BUILT_BENCH_EXCITATION 1
```

`firmware_build.py --define` overrides are compile-only checks. The tool refuses to print an upload command for them,
by design. The flags therefore go into the file.

## 1. Toolchain (Windows, once)

PowerShell, from any folder:

```powershell
$tc = "$env:LOCALAPPDATA\auralis-toolchain"
New-Item -ItemType Directory -Force "$tc\arduino-cli\1.6.0" | Out-Null
Invoke-WebRequest https://github.com/arduino/arduino-cli/releases/download/v1.6.0/arduino-cli_1.6.0_Windows_64bit.zip -OutFile "$tc\arduino-cli.zip"
Expand-Archive "$tc\arduino-cli.zip" -DestinationPath "$tc\arduino-cli\1.6.0" -Force
@"
board_manager:
  additional_urls:
    - https://espressif.github.io/arduino-esp32/package_esp32_index.json
directories:
  data: $tc\data
  downloads: $tc\downloads
  user: $tc\user
"@ | Set-Content "$tc\arduino-cli.yaml"
& "$tc\arduino-cli\1.6.0\arduino-cli.exe" --config-file "$tc\arduino-cli.yaml" core update-index
& "$tc\arduino-cli\1.6.0\arduino-cli.exe" --config-file "$tc\arduino-cli.yaml" core install esp32:esp32@3.1.3
```

`firmware_build.py` finds this toolchain by itself (`%LOCALAPPDATA%\auralis-toolchain`).

## 2. Build the bench firmware

From the repository root (`auralis-wearable-system`):

```powershell
python firmware\esp32\tools\firmware_build.py --board xiao_esp32c3_p4_as_built --mode diagnostic --ble --serial-link --clean
```

Expected output:

- `pin profile perfboard_p4_as_built_wiring_confirmed, confirmed`
- `diagnostic: OK, warnings 0`. In this environment the same configuration (0.6.0, with the raw `AURL R` line)
  compiled at 1,212,914 of 1,310,720 B flash and 142,348 of 327,680 B static RAM.
- the manifest at `firmware\esp32\build\xiao_esp32c3_p4_as_built-ble-serial\build_manifest.json`, with
  `"usb_bench_link"` under `communication`.

## 3. Flash (you run it)

1. Plug the XIAO in with a **data** cable. List the ports (read-only) and note the one that appears when the board is
   plugged in:
   ```powershell
   python firmware\esp32\tools\firmware_build.py --list-ports
   ```
2. Print the upload command. The tool never runs it; replace `COM5` with your port:
   ```powershell
   python firmware\esp32\tools\firmware_build.py --board xiao_esp32c3_p4_as_built --mode diagnostic --ble --serial-link --print-upload-command --port COM5
   ```
3. Check the port and the `--input-dir ...xiao_esp32c3_p4_as_built-ble-serial\diagnostic` folder in the printed
   command, then run that command. If it cannot connect, put the XIAO into its bootloader: hold **BOOT**, press and
   release **RESET**, release BOOT, then run it again.
4. Open a serial monitor once to check the boot:
   ```powershell
   & "$env:LOCALAPPDATA\auralis-toolchain\arduino-cli\1.6.0\arduino-cli.exe" --config-file "$env:LOCALAPPDATA\auralis-toolchain\arduino-cli.yaml" monitor -p COM5 --config baudrate=115200
   ```
   Expect:
   - `Auralis model D - DIAGNOSTIC BUILD`
   - `*** BENCH-ONLY EXCITATION CONFIGURATION: resistor fixtures only. NEVER connect a person. ***`
   - `USB bench link: ready`

   With the electrode terminals **open**, type `z` and press Enter (zero step, 3.5 s). The firmware keeps the open-
   electrode offset until the next reset.
5. **Close the serial monitor.** The gateway needs the port to itself.

## 4. Start the gateway in bench mode

### With the scripts (recommended)

From the repository root:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\windows\Setup-Auralis.ps1              # once
powershell -ExecutionPolicy Bypass -File scripts\windows\Start-Auralis.ps1 -Mode Bench   # every time
powershell -ExecutionPolicy Bypass -File scripts\windows\Check-Auralis.ps1 -Ports        # which COM port is the XIAO
powershell -ExecutionPolicy Bypass -File scripts\windows\Stop-Auralis.ps1                # at the end
```

`Start-Auralis.ps1 -Mode Bench` checks the setup and that ports 8765 and 5173 are free, opens the gateway in its own
window (keep it open: the enrolment code appears there), serves the website on 127.0.0.1:5173, waits until both
answer and the gateway reports `usb_serial_bench`, and opens the sign-in page. `-Mode Research` starts the same
application without the USB link; `-Mode Demo` serves the website only, for the labelled demonstration. The default
mode, and a fixed COM port if more than one Espressif board is plugged in, go in `scripts\windows\auralis.local.env`
(made from `auralis.env.example` by the setup; not committed). The scripts never flash firmware and set no other
setting.

### By hand

Once, in `software\backend` (Python 3.11):

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --require-hashes --no-deps -r requirements\development.txt
.\.venv\Scripts\python.exe -m pip install --require-hashes --no-deps -r requirements\bench.txt
.\.venv\Scripts\python.exe -m pip install --no-deps --no-build-isolation -e ..\ble-reference-client -e .
.\.venv\Scripts\python.exe -m pip check
```

(An existing `.venv` from the backend README only needs the `bench.txt` line.)

Every time:

```powershell
cd software\backend
$env:AURALIS_BACKEND_STORAGE_ENABLED = "true"
$env:AURALIS_BACKEND_CORS_ALLOWED_ORIGINS = '["http://127.0.0.1:5173"]'
$env:AURALIS_BACKEND_BENCH_USB_SERIAL = "true"
# only if more than one Espressif board is plugged in:
# $env:AURALIS_BACKEND_BENCH_USB_SERIAL_PORT = "COM5"
.\.venv\Scripts\python.exe -m auralis_backend serve
```

Expect `BENCH MODE: USB serial bench link enabled ... NEVER connect a person`. The server listens on
`http://127.0.0.1:8765`. Leave this window open: enrolment codes are printed here.

## 5. Start the website

(The start script does this.) By hand, in a second PowerShell window, in `software\dashboard` (Node 20 or later):

```powershell
npm ci
npm run dev
```

Open **http://127.0.0.1:5173** (use exactly this address, not `localhost`: the session cookie is bound to it).
`npm run dev` is backend mode: every value comes from the gateway, and nothing is simulated when it is unreachable.
(`npm run dev:demo` is the simulated demonstration.)

## 6. Connect and see the readings

1. **Sign in:** name the browser, press "Request a code", and type the code printed in the gateway window.
2. **Consent:** agree to "Store what the wearable sends". Without it, nothing connects or is stored, and the Device
   Manager holds Connect with a link to the consent page.
3. **Device → Auralis Device Manager.**
   - **Scan USB Ports.** The list shows every serial port and what the gateway found on it: "answered as the bench
     firmware", "busy at the last scan" (another program has it open) or "did not answer as the bench firmware".
   - Leave "Automatic: every Espressif USB port", or pick the XIAO's port.
   - **Connect Device.** The first time, the gateway registers the board it found (Device → Pair a device also works).
   - The stages turn green in order: USB device detected, Serial communication established, Device authorised,
     Sensors available, Valid telemetry received, Live monitoring operational. A stage that stays grey says what is
     missing.
   - **Raw bench readings** update every two seconds: IR counts, EDA node and reference voltages, conductance with its
     equivalent resistance, NTC temperature, supply voltage, acceleration magnitude. Labelled "Bench diagnostic, live".
   - **Disconnect Device** ends the connection without removing the device; **Reconnect Device** brings it back.
4. **Live dashboard:**
   - the strip at the top says **Bench data**;
   - the pills say "Gateway connected" and "Wearable: live";
   - the first window arrives within about 30 s.
5. **Recording:** a completed session (after an unplug or a gateway restart) appears with its stored windows and gaps.

## 7. Physical acceptance procedure (bench, together)

Record each result as PASS / FAIL / NOT RUN with the time and what you saw. Nothing below involves a person.

| # | Step | Expected |
|---|---|---|
| 1 | Boot with the serial monitor (section 3.4) | bench banner, `USB bench link: ready`, source digest equal to the manifest's `source_digest32` |
| 2 | `z` with the terminals open, then close the monitor | `Zero: open-electrode node ...` within ±2 mV |
| 3 | Gateway in bench mode, website, sign in, consent | `/health/ready` shows `ble_transport` `usb_serial_bench` |
| 4 | Scan with the serial monitor still open | the board is **not** listed (port busy); close the monitor and scan again: it is listed |
| 5 | Register | Device page: "USB bench link", "Bench only: never connect a person", compatibility `compatible` with the warnings `diagnostic_build` and `gatt_command_channel_unavailable` |
| 6 | 1 MΩ fixture on the electrode terminals | Skin conductance about **1.0 µS** (P4-E table); 470 kΩ about 2.13 µS; 220 kΩ about 4.55 µS; the chart follows each change within one or two windows |
| 7 | Terminals open, then shorted (wire link) | open: `no_contact`; short: `shorted`; no value shown as a reading |
| 8 | Reflective target over the MAX30100, then removed | signal-quality tile and heart-rate tile ("N pulse beats detected"); without a pulsatile source the window stays withheld with its reason |
| 9 | Move and tap the board, then leave it still | Motion tile rises (g) and falls back; the gyroscope is not read |
| 10 | NTC at room temperature, then near a warm object (not your skin) | Skin temperature (uncalibrated) follows; it is marked uncalibrated |
| 11 | Unplug the USB cable | within about 30 s: "Reconnecting" or "Wearable disconnected", the last values greyed with their age, never shown as current |
| 12 | Plug it back in | the gateway reconnects by itself (reconnection policy) or "Connect" on the Device page; live again; the gap is in the timeline and the recording |
| 13 | Stop the gateway (Ctrl+C), start it again | website: "Gateway unreachable" while it is down (no simulated values); after the restart the session comes back without enrolling again; press "Connect" if the device stays disconnected |
| 14 | Withdraw "Store what the wearable sends" | the connection ends; reconnecting needs the consent again |
| 15 | Device Manager: Scan USB Ports with the monitor open, then closed | the port reads "busy at the last scan", then "answered as the bench firmware" |
| 16 | Raw bench readings with the 1 MΩ fixture | conductance about 1.0 µS and equivalent resistance about 1.0 MΩ; IR counts change when the target moves |
| 17 | Disconnect Device, then Reconnect Device | live ends ("Disconnected"), the device stays registered; reconnecting resumes |
| 18 | Doctor portal (`#/clinic`) | "Doctor sign-in" with what the backend still needs and no patient data; the demonstration only after "Open the doctor portal demonstration", labelled simulated |

Keep the gateway window's output and a screenshot of each step.

## Troubleshooting

| Symptom | Cause and remedy |
|---|---|
| Scan finds nothing | a serial monitor still holds the port ("busy at the last scan" in the Device Manager); close it. `Check-Auralis.ps1 -Ports` lists the ports. Two Espressif boards: pick the port in the Device Manager, or set `AURALIS_BACKEND_BENCH_USB_SERIAL_PORT` in `auralis.local.env` |
| Device Manager says "The gateway is not running the USB bench link" | start with `Start-Auralis.ps1 -Mode Bench` (or `AURALIS_MODE=bench` in `auralis.local.env`) |
| Raw bench readings stay empty | the board runs bench firmware from before 0.6.0; build and flash again (sections 2 and 3) |
| `refused: ... pyserial is not installed` | `pip install --require-hashes -r requirements\bench.txt` |
| Connection keeps failing with `bench_firmware_required` | the board runs a normal build; flash the bench build (section 2) |
| "Monitoring unavailable on this device" | the board runs a build without the bench configuration: the battery-only interlock holds monitoring |
| Sign-in loops after a reload | open the site at `http://127.0.0.1:5173`, not `localhost` |
| No windows, only status | sensors missing at boot (`sensors_ok false` in the boot records); the live run needs the MAX30100 and the ADS1115 |
