"""Dependency declarations, hash locks and the package boundary agree with each other and with the environment.

pyproject.toml declares the direct dependencies; requirements/*.in restate them for pip-compile; requirements/*.txt
are the hash-locked resolutions. A drift between them would make the documented installation produce an environment
other than the tested one.
"""

from __future__ import annotations

import ast
import re
import tomllib
from importlib import metadata
from pathlib import Path

import pytest

import auralis_backend

BACKEND = Path(__file__).resolve().parents[1]
REQUIREMENTS = BACKEND / "requirements"
CLIENT = BACKEND.parent / "ble-reference-client"
LOCAL_PACKAGE = "auralis-ble-reference-client"

_PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s\\]+)")


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _requirement(line: str) -> tuple[str, str]:
    """'name[extra]>=1,<2' -> ('name', '>=1,<2'); spaces are not significant."""
    text = line.replace(" ", "")
    m = re.match(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(\[[^\]]*\])?(.*)$", text)
    assert m, line
    return _norm(m.group(1)), m.group(3)


def _in_file(name: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for raw in (REQUIREMENTS / name).read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith(("-r ", "-c ")):
            continue
        key, spec = _requirement(line)
        out[key] = spec
    return out


def _lock(name: str) -> dict[str, str]:
    """Pinned versions of a pip-compile lock; every pin must carry at least one hash."""
    lines = (REQUIREMENTS / name).read_text(encoding="utf-8").splitlines()
    pins: dict[str, str] = {}
    for i, line in enumerate(lines):
        m = _PIN.match(line)
        if not m:
            continue
        assert line.rstrip().endswith("\\"), f"{name}: {line} has no hash"
        assert "--hash=sha256:" in lines[i + 1], f"{name}: {line} has no hash"
        pins[_norm(m.group(1))] = m.group(2)
    return pins


def _pyproject() -> dict[str, object]:
    return tomllib.loads((BACKEND / "pyproject.toml").read_text(encoding="utf-8"))


def _declared(section: list[str]) -> dict[str, str]:
    return dict(_requirement(r) for r in section)


def _version(v: str) -> tuple[int, ...]:
    assert re.fullmatch(r"\d+(\.\d+)*", v), f"non-numeric version {v!r}: extend this check before using it"
    return tuple(int(p) for p in v.split("."))


def _satisfies(version: str, spec: str) -> bool:
    for clause in filter(None, spec.split(",")):
        m = re.fullmatch(r"(>=|<=|==|<|>)(.+)", clause)
        assert m, clause
        have, want = _version(version), _version(m.group(2))
        ok = {
            ">=": have >= want,
            "<=": have <= want,
            "==": have == want,
            "<": have < want,
            ">": have > want,
        }[m.group(1)]
        if not ok:
            return False
    return True


def test_runtime_in_restates_the_declared_runtime_dependencies() -> None:
    project = _pyproject()["project"]
    assert isinstance(project, dict)
    declared = _declared(project["dependencies"])
    assert declared.pop(LOCAL_PACKAGE) == "==1.3.0"
    assert _in_file("runtime.in") == declared


def test_development_in_restates_the_declared_development_dependencies() -> None:
    project = _pyproject()["project"]
    assert isinstance(project, dict)
    declared = _declared(project["optional-dependencies"]["dev"])
    assert _in_file("development.in") == declared
    assert "-r runtime.in" in (REQUIREMENTS / "development.in").read_text(encoding="utf-8").splitlines()


@pytest.mark.parametrize(
    ("lock", "inputs"), [("runtime.txt", ["runtime.in"]), ("development.txt", ["runtime.in", "development.in"])]
)
def test_every_direct_dependency_is_hash_locked_within_its_range(lock: str, inputs: list[str]) -> None:
    pins = _lock(lock)
    for in_file in inputs:
        for name, spec in _in_file(in_file).items():
            assert name in pins, f"{name} is not locked in {lock}"
            assert _satisfies(pins[name], spec), f"{lock}: {name}=={pins[name]} violates {spec}"


def test_the_optional_ble_adapter_dependency_is_declared_pinned_and_hash_locked() -> None:
    project = _pyproject()["project"]
    assert isinstance(project, dict)
    declared = _declared(project["optional-dependencies"]["ble"])
    assert _in_file("ble.in") == declared == {"bleak": "==0.22.3"}
    assert "-c runtime.txt" in (REQUIREMENTS / "ble.in").read_text(encoding="utf-8").splitlines()
    client_pin = _in_file_at(CLIENT / "requirements.txt")
    assert client_pin == declared  # the reference client's own pin
    ble, runtime = _lock("ble.txt"), _lock("runtime.txt")
    assert ble["bleak"] == "0.22.3"
    shared = set(ble) & set(runtime)
    assert {k: ble[k] for k in shared} == {k: runtime[k] for k in shared}  # installable on top of the runtime lock
    assert "bleak" not in runtime  # never part of the runtime environment
    assert "bleak" not in _lock("development.txt")


def test_the_optional_bench_transport_dependency_is_declared_pinned_and_hash_locked() -> None:
    project = _pyproject()["project"]
    assert isinstance(project, dict)
    declared = _declared(project["optional-dependencies"]["bench"])
    assert _in_file("bench.in") == declared == {"pyserial": "==3.5"}
    assert "-c runtime.txt" in (REQUIREMENTS / "bench.in").read_text(encoding="utf-8").splitlines()
    bench, runtime = _lock("bench.txt"), _lock("runtime.txt")
    assert bench["pyserial"] == "3.5"
    shared = set(bench) & set(runtime)
    assert {k: bench[k] for k in shared} == {k: runtime[k] for k in shared}  # installable on top of the runtime lock
    assert "pyserial" not in runtime  # never part of the runtime environment: bench only
    assert "pyserial" not in _lock("development.txt")


def _in_file_at(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if line:
            key, spec = _requirement(line)
            out[key] = spec
    return out


def test_the_runtime_lock_is_the_development_lock_restricted_to_runtime() -> None:
    runtime, development = _lock("runtime.txt"), _lock("development.txt")
    assert {k: development.get(k) for k in runtime} == runtime


def test_the_local_package_is_never_locked_from_an_index() -> None:
    for lock in ("runtime.txt", "development.txt"):
        assert _norm(LOCAL_PACKAGE) not in _lock(lock)


def test_the_reference_client_version_is_the_pinned_one() -> None:
    text = (CLIENT / "auralis_ble" / "__init__.py").read_text(encoding="utf-8")
    m = re.search(r'^__version__ = "([^"]+)"', text, re.M)
    assert m
    assert m.group(1) == "1.3.0"
    assert metadata.version(LOCAL_PACKAGE) == "1.3.0"


def test_the_installed_environment_is_the_development_lock() -> None:
    """The tests run in the documented environment: every locked package is installed at its locked version."""
    wrong = {}
    for name, version in _lock("development.txt").items():
        try:
            have = metadata.version(name)
        except metadata.PackageNotFoundError:
            have = "missing"
        if have != version:
            wrong[name] = (have, version)
    assert not wrong, f"installed != locked (reinstall with README.md, 'Environment'): {wrong}"


def _code_strings(tree: ast.Module) -> list[str]:
    """String literals used by the code; docstrings, which may cite repository paths, are excluded."""
    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                docstrings.add(id(first.value))
    return [
        n.value
        for n in ast.walk(tree)
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docstrings
    ]


def test_the_package_reaches_its_dependencies_through_imports_only() -> None:
    """No run-time sys.path edits, no path into the ML workspaces and no user-specific absolute path in the code."""
    src = Path(auralis_backend.__file__).resolve().parent
    files = sorted(src.rglob("*.py"))
    assert len(files) > 20
    for path in files:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr == "path":
                assert not (isinstance(node.value, ast.Name) and node.value.id == "sys"), f"sys.path in {path}"
        for s in _code_strings(tree):
            assert "ml-models" not in s, (path, s)
            assert "auralis-wearable-system" not in s, (path, s)
            assert not re.search(r"[A-Za-z]:[\\/]Users", s), (path, s)
