"""Declared service lifecycle inside an isolated runtime (WP1).

A project environment often declares services (a database, a dev server, a
queue). WP1 requires them to be started from their contract, waited on with a
real health check, logged, and stopped on **every** exit path — never left
running after the task ends.

The manager refuses ``LOCAL_TRUSTED``: starting project services on the user's
host is exactly the ambient execution this work package removes. A runtime that
cannot own a persistent process reports ``UNSUPPORTED`` instead of pretending
the service is up, and :meth:`ServiceManager.require_ready` blocks the task when
a required service is not healthy.

Health is a real command executed in the runtime. A process that merely exists
is not healthy.
"""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass
from typing import Any, Callable, Protocol

from mayaworkbench.errors import PolicyError, RuntimeUnavailable

__all__ = [
    "ISOLATED_SERVICE_PROFILES",
    "ServiceContract",
    "ServiceManager",
    "ServiceProcess",
    "ServiceRuntime",
    "ServiceState",
]

#: Only an isolated runtime may start project services.
ISOLATED_SERVICE_PROFILES = frozenset({"ROOTLESS_CONTAINER"})

_MAX_LOG_CHARS = 4_000


class ServiceProcess(Protocol):  # pragma: no cover - structural typing only
    pid: int | None

    def output(self) -> str: ...

    def stop(self) -> bool: ...


class ServiceRuntime(Protocol):  # pragma: no cover - structural typing only
    @property
    def trust_profile(self) -> str: ...

    def spawn(self, argv: list[str], *, name: str) -> ServiceProcess: ...

    def exec(self, argv: list[str], *, timeout_seconds: int) -> Any: ...


@dataclass(frozen=True)
class ServiceContract:
    """One declared service: how to start it and how to prove it is healthy."""

    name: str
    argv: tuple[str, ...]
    health_argv: tuple[str, ...] | None = None
    startup_timeout_seconds: int = 30
    poll_interval_seconds: float = 0.5
    required: bool = True

    def __post_init__(self) -> None:
        if not self.name:
            raise ValueError("a service contract needs a name")
        if not self.argv or not all(part for part in self.argv):
            raise ValueError(f"service {self.name!r} has no start command")
        if self.health_argv is not None and not all(part for part in self.health_argv):
            raise ValueError(f"service {self.name!r} has an empty health command")
        if self.startup_timeout_seconds < 1:
            raise ValueError(f"service {self.name!r} needs a positive startup timeout")

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "argv": list(self.argv),
            "health_argv": list(self.health_argv) if self.health_argv else None,
            "startup_timeout_seconds": self.startup_timeout_seconds,
            "required": self.required,
        }


@dataclass(frozen=True)
class ServiceState:
    """What actually happened to one service."""

    name: str
    status: str
    pid: int | None
    healthy: bool
    detail: str = ""
    log_sha256: str = ""
    log_tail: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "status": self.status,
            "pid": self.pid,
            "healthy": self.healthy,
            "detail": self.detail,
            "log_sha256": self.log_sha256,
            "log_tail": self.log_tail,
        }


@dataclass
class _Running:
    contract: ServiceContract
    process: ServiceProcess
    state: ServiceState


class ServiceManager:
    """Start, health-check, log and stop the services declared by a task."""

    def __init__(
        self,
        runtime: ServiceRuntime,
        contracts: list[ServiceContract] | tuple[ServiceContract, ...],
        *,
        log: Callable[[str], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.runtime = runtime
        self.contracts = tuple(contracts)
        self.log = log
        self._clock = clock
        self._sleep = sleep
        self._running: dict[str, _Running] = {}
        self._states: dict[str, ServiceState] = {}
        self._started = False

    # ------------------------------------------------------------------ query
    @property
    def states(self) -> dict[str, ServiceState]:
        return dict(self._states)

    @property
    def ready(self) -> bool:
        """True when every required service is healthy."""

        if not self.contracts:
            return True
        for contract in self.contracts:
            state = self._states.get(contract.name)
            if contract.required and (state is None or not state.healthy):
                return False
        return True

    def require_ready(self) -> None:
        """Block the task when a required service is not healthy."""

        if self.ready:
            return
        failed = [
            f"{contract.name} ({self._states.get(contract.name).status if contract.name in self._states else 'not started'})"
            for contract in self.contracts
            if contract.required
            and (contract.name not in self._states or not self._states[contract.name].healthy)
        ]
        raise RuntimeUnavailable(
            "the declared services are not ready",
            hint="; ".join(failed)
            + ". A service failure blocks the implementation task rather than "
            "running it against a half-provisioned environment.",
        )

    # ------------------------------------------------------------------ start
    def start_all(self) -> dict[str, ServiceState]:
        """Start every declared service in order and wait for its health check."""

        if not self.contracts:
            self._started = True
            return {}
        profile = str(getattr(self.runtime, "trust_profile", ""))
        if profile not in ISOLATED_SERVICE_PROFILES:
            raise PolicyError(
                f"service orchestration is refused for trust profile {profile!r}",
                hint="Services are started only inside an isolated runtime; a host "
                "process is not an isolated environment.",
            )
        if not callable(getattr(self.runtime, "spawn", None)):
            detail = "the runtime cannot own a persistent process, so no service was started"
            for contract in self.contracts:
                self._states[contract.name] = ServiceState(
                    contract.name, "UNSUPPORTED", None, False, detail
                )
            self._started = True
            return self.states

        blocked: str | None = None
        for contract in self.contracts:
            if blocked is not None and contract.required:
                self._states[contract.name] = ServiceState(
                    contract.name,
                    "BLOCKED",
                    None,
                    False,
                    f"an earlier required service failed: {blocked}",
                )
                continue
            if blocked is not None:
                self._states[contract.name] = ServiceState(
                    contract.name,
                    "SKIPPED",
                    None,
                    False,
                    f"an earlier required service failed: {blocked}",
                )
                continue
            running = self._start_one(contract)
            self._states[contract.name] = running.state
            if contract.required and not running.state.healthy:
                blocked = f"{contract.name} ({running.state.status})"
        self._started = True
        return self.states

    def _start_one(self, contract: ServiceContract) -> _Running:
        try:
            process = self.runtime.spawn(list(contract.argv), name=contract.name)
        except Exception as exc:  # noqa: BLE001 - a failed start is the outcome
            detail = f"{type(exc).__name__}: {exc}"[:400]
            self._emit(f"[{contract.name}] start failed: {detail}\n")
            return _Running(
                contract,
                _NullProcess(),
                ServiceState(contract.name, "FAILED", None, False, detail),
            )
        healthy, detail = self._wait_for_health(contract)
        log = self._capture(process)
        state = ServiceState(
            name=contract.name,
            status="RUNNING" if healthy else "FAILED",
            pid=getattr(process, "pid", None),
            healthy=healthy,
            detail=detail,
            log_sha256=hashlib.sha256(log.encode("utf-8")).hexdigest() if log else "",
            log_tail=log[-_MAX_LOG_CHARS:],
        )
        if not healthy:
            # Never leave a failed service consuming resources.
            try:
                process.stop()
            except Exception:  # noqa: BLE001 - cleanup must not mask the failure
                pass
        self._emit(f"[{contract.name}] {state.status}: {detail}\n")
        running = _Running(contract, process, state)
        if healthy:
            self._running[contract.name] = running
        return running

    def _wait_for_health(self, contract: ServiceContract) -> tuple[bool, str]:
        if contract.health_argv is None:
            return True, "no health command was declared; the process started"
        deadline = self._clock() + contract.startup_timeout_seconds
        attempts = 0
        last = "the health command never ran"
        while True:
            attempts += 1
            try:
                result = self.runtime.exec(
                    list(contract.health_argv), timeout_seconds=contract.startup_timeout_seconds
                )
            except Exception as exc:  # noqa: BLE001 - a probe failure is not health
                last = f"health probe raised {type(exc).__name__}: {exc}"[:300]
            else:
                code = getattr(result, "exit_code", None)
                if code is None:
                    code = 0 if getattr(result, "succeeded", False) else 1
                if code == 0:
                    return True, f"healthy after {attempts} probe(s)"
                last = f"health probe exited {code}"
            if self._clock() >= deadline:
                return False, (
                    f"not healthy within {contract.startup_timeout_seconds}s "
                    f"({attempts} probe(s)); last: {last}"
                )
            self._sleep(contract.poll_interval_seconds)

    # ------------------------------------------------------------------- stop
    def stop_all(self) -> dict[str, bool]:
        """Stop every started service. Safe to call repeatedly."""

        stopped: dict[str, bool] = {}
        for name, running in list(self._running.items()):
            try:
                stopped[name] = bool(running.process.stop())
            except Exception:  # noqa: BLE001 - cleanup must not mask the outcome
                stopped[name] = False
            log = self._capture(running.process)
            previous = self._states.get(name)
            self._states[name] = ServiceState(
                name,
                "STOPPED" if stopped[name] else "FAILED",
                running.process.pid if hasattr(running.process, "pid") else previous.pid
                if previous
                else None,
                False,
                "stopped" if stopped[name] else "the runtime did not confirm the stop",
                previous.log_sha256 if previous else "",
                (previous.log_tail if previous else "") or log[-_MAX_LOG_CHARS:],
            )
            del self._running[name]
        return stopped

    def _capture(self, process: ServiceProcess) -> str:
        try:
            return str(process.output() or "")
        except Exception:  # noqa: BLE001 - a closed stream is not an error
            return ""

    def _emit(self, text: str) -> None:
        if self.log is not None:
            try:
                self.log(text)
            except Exception:  # noqa: BLE001 - a broken sink must not fail a run
                pass

    # -------------------------------------------------------------- lifecycle
    def __enter__(self) -> "ServiceManager":
        self.start_all()
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        del exc_type, exc, traceback
        self.stop_all()

    def describe(self) -> dict[str, Any]:
        return {
            "services": {name: state.as_dict() for name, state in sorted(self._states.items())},
            "ready": self.ready,
            "started": self._started,
        }


class _NullProcess:
    """A placeholder process for a start that failed before a handle existed."""

    pid: int | None = None

    def output(self) -> str:
        return ""

    def stop(self) -> bool:
        return True
