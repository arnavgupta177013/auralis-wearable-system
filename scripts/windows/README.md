# Windows scripts: set up, start, check and stop Auralis

Run them from the repository root in PowerShell (Windows PowerShell 5.1 or PowerShell 7). `-ExecutionPolicy Bypass`
applies to that one run only and changes no setting of the computer.

| step | command | what it does |
|---|---|---|
| once | `powershell -ExecutionPolicy Bypass -File scripts\windows\Setup-Auralis.ps1` | checks Python 3.11 and Node.js; makes `software\backend\.venv` from the hash-locked requirements (including `bench.txt` for the USB link); `npm ci` and `npm run build`; creates `auralis.local.env` from `auralis.env.example`. `-Toolchain` also installs arduino-cli 1.6.0 and the esp32 core 3.1.3 for building firmware |
| every time | `powershell -ExecutionPolicy Bypass -File scripts\windows\Start-Auralis.ps1 [-Mode Research\|Bench\|Demo]` | checks the setup and the ports, starts the gateway in its own window (the enrolment code appears there), serves the website on http://127.0.0.1:5173, waits until both answer and opens the sign-in page |
| any time | `powershell -ExecutionPolicy Bypass -File scripts\windows\Check-Auralis.ps1 [-Ports]` | read-only: installation, the running services and their readiness, the USB serial ports (the XIAO ESP32-C3 is vendor 303A) |
| at the end | `powershell -ExecutionPolicy Bypass -File scripts\windows\Stop-Auralis.ps1` | stops what Start-Auralis.ps1 started (the gateway first gracefully); deletes no data |

## Modes

| mode | gateway | website | data |
|---|---|---|---|
| `Research` (default) | normal: physical device collection stays refused (`PHYSICAL_COLLECTION_AUTHORISED` is `False`) | backend mode | what the gateway holds; nothing simulated in its place |
| `Bench` | USB bench link (`AURALIS_BACKEND_BENCH_USB_SERIAL=true`): only the diagnostic bench firmware is admitted | backend mode | labelled **Bench data**. **Test fixtures only, never a person** |
| `Demo` | not started | the demonstration, chosen on the sign-in page | synthetic, labelled "Simulated data" on every screen |

## Local settings

`auralis.local.env` (next to the scripts, not committed) may set only these keys; any other key is refused:

- `AURALIS_MODE`: `research`, `bench` or `demo`, the default when `-Mode` is not given
- `AURALIS_BACKEND_BENCH_USB_SERIAL_PORT`: one port name (for example `COM5`), only to choose between several
  Espressif boards in bench mode; the website's Device Manager can also choose the port
- `AURALIS_BACKEND_LOG_LEVEL`: `DEBUG`, `INFO`, `WARNING` or `ERROR`

The scripts keep no credentials, tokens, COM ports or absolute paths: every path is found relative to the scripts.
They never flash firmware and never change `board_config.h`; building and flashing the bench firmware is a separate
step that you run (`documentation\setup-guides\usb-bench-link.md`, sections 0 to 3).
