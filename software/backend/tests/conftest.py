"""Shared fixtures. Every device value used by the tests is synthetic (see _wire.py)."""

from __future__ import annotations

from collections.abc import Callable, Iterator

import pytest
from fastapi.testclient import TestClient
from hypothesis import settings as hypothesis_settings

from _harness import Clock, Harness, new_harness
from auralis_backend.app import create_app
from auralis_backend.settings import Settings

# Reproducible property tests: the same examples on every run, and no example database written to disk.
hypothesis_settings.register_profile("repository", database=None, derandomize=True, print_blob=True)
hypothesis_settings.load_profile("repository")


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def make_link(clock: Clock) -> Callable[..., Harness]:
    def make(**kw: object) -> Harness:
        return new_harness(clock, **kw)  # type: ignore[arg-type]

    return make


@pytest.fixture
def harness(make_link: Callable[..., Harness]) -> Harness:
    return make_link()


@pytest.fixture
def settings() -> Settings:
    return Settings(environment="test", log_format="text")


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings), base_url="http://127.0.0.1:8765") as c:
        yield c
