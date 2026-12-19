"""Application lifecycle: component readiness and ownership of background tasks.

* ``ComponentRegistry`` records the state of every backend component. A component that has not been implemented in
  this release is registered as ``not_implemented`` and is never reported as ready.
* ``TaskSupervisor`` owns every background task the application starts. Tasks are bounded in number, named, and
  cancelled and awaited at shutdown within a timeout; a task failure is logged and recorded, never silently lost,
  and never takes the process down.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Coroutine
from dataclasses import dataclass, field
from typing import Any

from .contracts.api_models import ComponentStatusName
from .observability import OperationalEvent, get_logger, log_event

#: Component readiness states; the same enumeration the readiness API reports.
ComponentStatus = ComponentStatusName

_log = get_logger(__name__)


@dataclass(frozen=True)
class ComponentState:
    name: str
    status: ComponentStatus
    required: bool
    detail: str
    state: str | None = None


class ComponentRegistry:
    """Named component states. ``ready`` (overall) is true only if every required component is READY."""

    def __init__(self) -> None:
        self._states: dict[str, ComponentState] = {}

    def set(self, name: str, status: ComponentStatus, *, required: bool, detail: str, state: str | None = None) -> None:
        if status is ComponentStatus.NOT_IMPLEMENTED and required:
            raise ValueError(f"component {name!r}: a not-implemented component cannot be required")
        self._states[name] = ComponentState(name, status, required, detail, state)

    def states(self) -> list[ComponentState]:
        return [self._states[k] for k in sorted(self._states)]

    def ready(self) -> bool:
        required = [s for s in self._states.values() if s.required]
        return bool(required) and all(s.status is ComponentStatus.READY for s in required)


class TaskLimitError(RuntimeError):
    """Raised when a new task would exceed the supervisor's bound."""


@dataclass
class TaskRecord:
    name: str
    task: asyncio.Task[Any]
    started_monotonic: float


@dataclass
class TaskSupervisor:
    """Bounded owner of the application's background tasks."""

    max_tasks: int = 32
    _tasks: dict[str, TaskRecord] = field(default_factory=dict)
    failures: list[tuple[str, str]] = field(default_factory=list)
    _closed: bool = False

    def spawn(self, name: str, coro: Coroutine[Any, Any, Any]) -> asyncio.Task[Any]:
        """Start ``coro`` as a supervised task. Names are unique while the task runs."""
        if self._closed:
            coro.close()
            raise RuntimeError("supervisor is shut down; no new tasks may start")
        if name in self._tasks:
            coro.close()
            raise ValueError(f"a task named {name!r} is already running")
        if len(self._tasks) >= self.max_tasks:
            coro.close()
            raise TaskLimitError(f"task limit {self.max_tasks} reached")
        task = asyncio.get_running_loop().create_task(coro, name=name)
        self._tasks[name] = TaskRecord(name, task, time.monotonic())
        task.add_done_callback(self._on_done)
        return task

    def _on_done(self, task: asyncio.Task[Any]) -> None:
        name = task.get_name()
        self._tasks.pop(name, None)
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            self.failures.append((name, type(exc).__name__))
            log_event(_log, OperationalEvent.TASK_FAILED, logging.ERROR, task=name, exception_type=type(exc).__name__)

    @property
    def running(self) -> list[str]:
        return sorted(self._tasks)

    async def shutdown(self, timeout_s: float) -> list[str]:
        """Cancel every task and wait at most ``timeout_s``. Returns the names of tasks that did not finish."""
        self._closed = True
        records = list(self._tasks.values())
        for r in records:
            r.task.cancel()
            log_event(_log, OperationalEvent.TASK_CANCELLED_AT_SHUTDOWN, task=r.name)
        if not records:
            return []
        _, pending = await asyncio.wait([r.task for r in records], timeout=timeout_s)
        return sorted(t.get_name() for t in pending)
