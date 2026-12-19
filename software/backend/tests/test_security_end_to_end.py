"""Leak checks across the running system: with logging at DEBUG, a synthetic gateway session, readiness, the storage
commands and their failure paths must never emit key material (in any encoding), and nothing written to the storage
directory may hold a plaintext marker of the stored data. Positive controls show the searches can find what they
look for."""

from __future__ import annotations

import argparse
import asyncio
import base64
import logging
import random

from fastapi.testclient import TestClient

from _store import FakeProtector, make_store
from _synthetic import ScriptedTransport, SyntheticWearable
from auralis_backend import __main__ as cli
from auralis_backend import cli_storage
from auralis_backend.app import create_app
from auralis_backend.ble.reconnect import ReconnectPolicy
from auralis_backend.domain.sessions import ConnectionState
from auralis_backend.gateway.service import GatewayConfig, GatewayService
from auralis_backend.ingestion.service import IngestionConfig, IngestionService
from auralis_backend.persistence.store import KEY_RING_NAME
from auralis_backend.security.keys import KeyRing
from auralis_backend.settings import Settings

PEER = "SYN-PEER-ADDRESS-7F3A"
FAST = ReconnectPolicy(base_delay_s=0.01, max_delay_s=0.02, max_attempts=2, jitter_fraction=0.0)


def key_encodings(root) -> list[str]:
    ring = KeyRing.load(root / KEY_RING_NAME, FakeProtector())
    out: list[str] = []
    for purpose in ("database", "cursor"):
        for key_id in ring.key_ids(purpose):
            m = ring.by_id(key_id).material
            out += [m.hex(), m.hex().upper(), base64.b64encode(m).decode(), base64.urlsafe_b64encode(m).decode()]
    return out


def leaks(text: str, root) -> list[str]:
    return [e for e in (*key_encodings(root), PEER) if e in text]


def test_a_full_synthetic_session_leaks_no_key_and_no_peer_address(tmp_path, caplog, capsys):
    root = tmp_path / "store"
    caplog.set_level(logging.DEBUG)

    async def session() -> None:
        store = make_store(root)
        ing = IngestionService(store, IngestionConfig(flush_interval_s=0.002))
        ing.start()
        t = ScriptedTransport()
        t.add(PEER, SyntheticWearable(), connect_failures=1)
        gw = GatewayService(
            t, store, ing, config=GatewayConfig(tick_interval_s=0.05, reconnect=FAST), rng=random.Random(3)
        )
        gw.start()
        w = await gw.add_device(PEER)
        loop = asyncio.get_running_loop()
        end = loop.time() + 5
        while w.link.state is not ConnectionState.STREAMING:
            assert loop.time() < end
            await asyncio.sleep(0.02)
        t.emit(PEER, 6)
        t.active[PEER].drop_link()
        while w.link.state is not ConnectionState.STREAMING:
            assert loop.time() < end
            await asyncio.sleep(0.02)
        t.emit(PEER, 2)
        status = gw.status()
        await gw.stop()
        await ing.stop()
        store.rotate_cursor_key()
        store.backup()
        store.close()
        print(status)

    asyncio.run(session())
    settings = Settings(environment="test", storage_enabled=True, storage_dir=root)
    for cmd, args in (
        ("storage-status", {}),
        ("storage-backup", {}),
        ("storage-rotate-key", {"purpose": "database"}),
        ("storage-retention", {"older_than_days": 36500}),
    ):
        assert (
            cli_storage.run_storage_command(cmd, settings, argparse.Namespace(**args), protector=FakeProtector()) == 0
        )
    # failure paths: wrong key, unknown backup
    assert cli_storage.run_storage_command(
        "storage-status", settings, argparse.Namespace(), protector=FakeProtector(b"wrong")
    )
    assert cli_storage.run_storage_command(
        "storage-restore",
        settings,
        argparse.Namespace(backup="backup-20261201T120000000000Z-abcdef"),
        protector=FakeProtector(),
    )
    with TestClient(create_app(settings, key_protector=FakeProtector()), base_url="http://127.0.0.1") as c:
        ready = c.get("/health/ready").text
    assert cli.main(["check-config"]) == 0
    out = capsys.readouterr()
    emitted = "\n".join((caplog.text, out.out, out.err, ready))
    assert leaks(emitted, root) == []
    # every database and backup file, and the key ring, holds no key in clear and no peer address
    for f in root.rglob("*"):
        if f.is_file():
            data = f.read_bytes()
            assert not any(e.encode() in data for e in key_encodings(root)), f.name
            assert PEER.encode() not in data, f.name
            assert not any(m in data for m in _raw_keys(root)), f.name


def _raw_keys(root) -> list[bytes]:
    ring = KeyRing.load(root / KEY_RING_NAME, FakeProtector())
    return [ring.by_id(k).material for p in ("database", "cursor") for k in ring.key_ids(p)]


def test_positive_controls_the_searches_find_what_they_look_for(tmp_path):
    root = tmp_path / "store"
    make_store(root).close()
    encodings = key_encodings(root)
    assert len(encodings) >= 8  # two purposes, four encodings each
    assert leaks(f"log line {encodings[0]} end", root) == [encodings[0]]
    assert leaks(f"device {PEER} connected", root) == [PEER]
    raw = _raw_keys(root)[0]
    assert raw in b"prefix" + raw + b"suffix"
