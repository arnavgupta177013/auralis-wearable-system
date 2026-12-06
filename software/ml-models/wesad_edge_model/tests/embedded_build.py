"""
Compile and run the firmware's portable C test programs (firmware/esp32/auralis_model_d/test/) on the host.

Host compilation proves that the portable C code builds and behaves as specified on a PC compiler. It is NOT an ESP32
build (different compiler, floating-point contraction and libm) and says nothing about timing on the device.
"""

import subprocess
from pathlib import Path

from src import export_esp32

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[2]
FIRMWARE = REPO / "firmware" / "esp32" / "auralis_model_d"
BUILD = ROOT / "build" / "embedded_tests"


def compile_c(source: Path, exe_name: str, defines=()) -> Path:
    """Compile one C file (warnings are errors) with gcc, clang or MSVC. Returns the executable path."""
    cc = export_esp32.find_host_compiler()
    if cc is None:
        raise RuntimeError("no host C compiler (gcc / clang / MSVC cl) found")
    BUILD.mkdir(parents=True, exist_ok=True)
    exe = BUILD / (exe_name + ".exe")
    if cc[0] == "msvc":
        dflags = " ".join(f"/D{d}" for d in defines)
        cmd = (f'cl /nologo /O2 /fp:precise /W4 /WX /wd4996 {dflags} /I"{FIRMWARE}" "{source}" '
               f'/Fe:"{exe}" /Fo:"{BUILD / (exe_name + ".obj")}"')
        bat = BUILD / f"build_{exe_name}.bat"
        pre = f'call "{cc[1]}" >nul\r\n' if cc[1] else ""
        bat.write_text("@echo off\r\n" + pre + cmd + "\r\n", encoding="ascii")
        r = subprocess.run(["cmd", "/c", str(bat)], capture_output=True, text=True)
    else:
        r = subprocess.run([cc[1], "-O2", "-std=c99", "-Wall", "-Wextra", "-Werror", "-ffp-contract=off",
                            *[f"-D{d}" for d in defines], f"-I{FIRMWARE}", str(source), "-o", str(exe), "-lm"],
                           capture_output=True, text=True)
    if r.returncode != 0 or not exe.exists():
        raise RuntimeError(f"compile failed ({cc[0]}):\n{r.stdout}\n{r.stderr}")
    return exe


def run_groups(exe: Path, group: str) -> dict:
    """Run one test group. Returns {"pass": [...], "fail": [(name, detail)], "info": [...], "returncode": int}."""
    r = subprocess.run([str(exe), group], capture_output=True, text=True, timeout=1800)
    out = {"pass": [], "fail": [], "info": [], "returncode": r.returncode, "stdout": r.stdout, "stderr": r.stderr}
    for line in r.stdout.splitlines():
        if line.startswith("PASS "):
            out["pass"].append(line[5:].strip())
        elif line.startswith("FAIL "):
            name, _, detail = line[5:].partition(":")
            out["fail"].append((name.strip(), detail.strip()))
        elif line.startswith("INFO "):
            out["info"].append(line[5:].strip())
    return out
