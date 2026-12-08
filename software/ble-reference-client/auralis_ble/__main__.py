"""Command line of the AURALIS BLE reference client.

    python -m auralis_ble vectors [FILE]             decode the golden vectors and check their expectations
    python -m auralis_ble simulate [--mtu N] [--drop P] [--duplicate P] [--swap P] [--out FILE.jsonl]
                                                     replay the synthetic session over the simulated transport
    python -m auralis_ble decode HEX                 decode one message given as hex
    python -m auralis_ble scan                       list advertising AURALIS devices (needs bleak)
    python -m auralis_ble connect ADDRESS [--pair] [--seconds N] [--out FILE.jsonl]
                                                     receive records from a device (needs bleak; NOT RUN in this work)

Output records are JSON lines. Records flagged "synthetic": true are generated test data, never measurements.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from . import protocol as P
from . import simulated as S
from .session import ClientSession
from .vectors import check_vector


def _writer(path):
    fh = open(path, "w", encoding="utf-8") if path else sys.stdout

    def write(rec):
        fh.write(json.dumps(rec, sort_keys=True) + "\n")
        fh.flush()
    return write, fh


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="auralis_ble", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("vectors"); v.add_argument("file", nargs="?", default=str(S.DEFAULT_VECTORS))
    s = sub.add_parser("simulate")
    s.add_argument("--mtu", type=int, default=P.ATT_MTU_MIN); s.add_argument("--seed", type=int, default=1)
    s.add_argument("--drop", type=float, default=0.0); s.add_argument("--duplicate", type=float, default=0.0)
    s.add_argument("--swap", type=float, default=0.0); s.add_argument("--out")
    d = sub.add_parser("decode"); d.add_argument("hex")
    sub.add_parser("scan")
    c = sub.add_parser("connect"); c.add_argument("address"); c.add_argument("--pair", action="store_true")
    c.add_argument("--seconds", type=float, default=60.0); c.add_argument("--out")
    a = ap.parse_args(argv)

    if a.cmd == "vectors":
        vecs = S.load_vectors(Path(a.file))
        bad = 0
        for vec in vecs:
            problems = check_vector(vec)
            print(("PASS " if not problems else "FAIL ") + vec["name"] + ("" if not problems else ": " + "; ".join(problems)))
            bad += bool(problems)
        print(f"{len(vecs) - bad}/{len(vecs)} vectors decoded as expected")
        return 1 if bad else 0
    if a.cmd == "decode":
        try:
            m = P.parse_message(bytes.fromhex(a.hex))
            print(json.dumps({"type": m.type_name, "flags": m.flags, "t_ms": m.t_ms, "data": P.decode(m)}, indent=2))
            return 0
        except P.ProtocolError as e:
            print(json.dumps({"error": e.kind, "detail": str(e)}))
            return 1
    if a.cmd == "simulate":
        link = S.SimulatedLink(S.session_stream(S.load_vectors()), a.mtu, a.seed, a.drop, a.duplicate, a.swap)
        sess, (write, fh) = ClientSession(), _writer(a.out)
        t = 0
        for frag in link.notifications():
            t += 5
            for rec in sess.on_notification(frag, t):
                write(rec)
        summary = {"type": "summary", "synthetic": True, "injected": link.injected, "stats": vars(sess.stats),
                   "reassembly_errors": {k: n for k, n in sess.reasm.errors.items() if n}}
        write(summary)
        if a.out:
            fh.close()
        return 0
    if a.cmd == "scan":
        from .bleak_transport import scan
        for dev in asyncio.run(scan()):
            print(json.dumps(dev))
        return 0
    if a.cmd == "connect":
        from .bleak_transport import run_session
        write, fh = _writer(a.out)
        stats = asyncio.run(run_session(a.address, write, a.seconds, a.pair))
        write({"type": "summary", "stats": vars(stats)})
        if a.out:
            fh.close()
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
