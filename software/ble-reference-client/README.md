# AURALIS BLE reference client

Reference decoder and client for the AURALIS BLE protocol v1.3 (records of v1.0, v1.1 and v1.2 devices decode too)
([specification](../../documentation/system-architecture/ble-communication-protocol.md)).

| module | needs | what it does |
|---|---|---|
| `auralis_ble/protocol.py` | standard library | framing, CRC, fragmentation, bounded reassembly, body decoders, mapping to the serial telemetry / device-status records |
| `auralis_ble/session.py` | standard library | notifications → decoded records; sequence-gap and data-gap accounting; command building and timeouts |
| `auralis_ble/simulated.py` | standard library | replays the C-encoded golden vectors as notifications, with loss / duplication / reordering injection |
| `auralis_ble/vectors.py` | standard library | checks the golden vectors against this decoder |
| `auralis_ble/bleak_transport.py` | `bleak` (optional) | scan, connect, pair, subscribe, read-only queries over the radio. **Written, not run against a device.** |

What the records are: the firmware's own inference status, device status, events and communication counters.
The score is an uncalibrated logistic-regression logit for lab-stressor (WESAD TSST) stress detection: not a
probability, not a clinical measure, not panic or anxiety detection. Records flagged `"synthetic": true` are
generated test data and never measurements.

## Without hardware (Windows PowerShell, from the repository root)

```
cd software\ble-reference-client
python -m auralis_ble vectors                         # decode the golden vectors: expect "21/21 vectors decoded as expected"
python -m auralis_ble simulate --out sim.jsonl        # synthetic session over the simulated transport
python -m auralis_ble simulate --drop 0.05 --swap 0.1 # fault injection: gaps and reassembly errors are counted
python -m auralis_ble decode 0100060000...            # decode one message given as hex
```

These need only Python 3.9 or newer; nothing is installed.

## With a device (bench only; not run in this work)

Only on the bench, with no person connected to the device, after flashing has been approved (hardware validation
guide, BLE section). Use an isolated virtual environment:

```
cd software\ble-reference-client
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m auralis_ble scan                            # lists devices advertising the AURALIS service
```

Then open the device's pairing window (serial `b` in the normal build, `K` in the diagnostic build; 120 s) and,
within the window:

```
python -m auralis_ble connect AA:BB:CC:DD:EE:FF --pair --seconds 120 --out session.jsonl
deactivate
```

Windows may also show its own pairing prompt; accept it only for the device whose window you just opened. The
pairing is Just Works: the link is encrypted, but pairing is not protected against an active man-in-the-middle.
The client sends only read-only queries; state-changing commands are refused by the default firmware, and
prohibited commands (actuator, safety, latch, model, GPIO, firmware) are always refused.

Output: one JSON object per line. Inference and device-status records carry `canonical`, the equivalent of the
serial record (`tm` / `ds` object), which can be checked with `firmware/esp32/tools/telemetry_contract.py`.
The final `summary` line holds the gap and error counters.

## Tests

`software/ml-models/wesad_edge_model/tests/test_ble_communication.py` (run by `python -m tests.run_tests selfcontained`)
covers this package: C table parity, golden vectors, serial ↔ BLE parity, reassembly rules, simulated faults.

Adapter check (isolated environment only; skipped where bleak is not installed, so not part of the repository
tiers): `tests/test_bleak_adapter.py` verifies the installed bleak equals the pin, binds every call the adapter makes
against the real `BleakClient` / `BleakScanner.discover` signatures, builds scan results from bleak's own
`BLEDevice` / `AdvertisementData`, runs `run_session` against a fake client serving the SYNTHETIC golden stream at
MTU 23 and 247 (read-only `get_comm_diag` queries, written with response), and runs the CLI offline commands:

```
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Result 2026-12-09: 5/5 passed with bleak 0.22.3 (backend bleak-winrt 1.2.0, typing_extensions 4.16.0) on CPython
3.11.6, Windows.
Re-run 2026-12-14 with client 1.3.0 (protocol 1.3 vectors): 5/5 passed, same environment. No radio was used: connection, pairing, notification delivery and throughput on a device remain
NOT RUN (hardware validation guide, B-tests).
