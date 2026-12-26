"""WorkflowBackend (docs/14 §7, §11): where an engagement's orchestration state lives.

Progress state is one document - {"version", "created", "updated", "phases", "units", "counters"} - changed only through
granular updates, so a person answering a question and a running orchestrator never overwrite each other. Events are
append-only. Locks, stop requests and the active runner coordinate processes working on the same engagement.
"""
from __future__ import annotations

import contextlib
import json
import os
import threading
import time
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Iterator

from .util import atomic_write_text, now_iso, pid_alive
from .workspace import Workspace


def new_state() -> dict:
    return {"version": 1, "created": now_iso(), "phases": {}, "units": {}, "counters": {"crt": 0, "q": 0, "runs": 0}}


class WorkflowBackend(ABC):
    name = "backend"

    # ----- progress state ----------------------------------------------------------
    @abstractmethod
    def read_state(self) -> dict:
        """A snapshot of the whole state document (callers may modify it freely)."""

    @abstractmethod
    def update_phase(self, phase_id: str, fields: dict, drop: tuple[str, ...] = ()) -> dict:
        """Merge `fields` into a phase (created as pending if missing), remove `drop` keys; returns the new phase."""

    @abstractmethod
    def update_unit(self, phase_id: str, unit_id: str, fields: dict, drop: tuple[str, ...] = (), replace: bool = False) -> dict:
        """Merge `fields` into a unit (or replace it entirely), remove `drop` keys; returns the new unit."""

    @abstractmethod
    def next_id(self, counter: str) -> int:
        """Increment and return a named counter (run ids, finding ids, question ids)."""

    # ----- events -------------------------------------------------------------------
    @abstractmethod
    def append_event(self, event: dict) -> None: ...

    @abstractmethod
    def read_events(self, start: int = 0) -> list[dict]:
        """Events from position `start` on, in the order they were appended."""

    # ----- coordination ---------------------------------------------------------------
    @abstractmethod
    def lock(self, name: str) -> contextlib.AbstractContextManager:
        """A named lock held by at most one process (and thread) at a time, e.g. around a shared test database."""

    @abstractmethod
    def request_stop(self) -> None: ...

    @abstractmethod
    def stop_requested(self) -> bool: ...

    @abstractmethod
    def clear_stop(self) -> None: ...

    @abstractmethod
    def runner(self) -> int | None:
        """Process id of the orchestrator currently driving the engagement, if it is alive."""

    @abstractmethod
    def set_runner(self, pid: int) -> None: ...

    @abstractmethod
    def clear_runner(self) -> None: ...

    def runner_is_local(self) -> bool:
        """Whether the active runner is a process on this machine (only then can it be killed from here)."""
        return True

    def pause_requested(self) -> bool:
        return False

    def request_pause(self) -> None:
        raise NotImplementedError

    def clear_pause(self) -> None:
        raise NotImplementedError

    def touch_runner(self) -> None:
        """Heartbeat of the active runner, called often and cheap; only shared backends need it (a process on another
        machine cannot be checked for liveness, so it counts as alive while its heartbeat is recent)."""


# --------------------------------------------------------------------------------------------- file locking
class FileLock:
    """Exclusive lock across processes (lock file) and threads (RLock). Blocks until acquired."""

    # per lock path: the thread lock and the per-thread re-entry depth, shared by every FileLock on that path
    _shared: dict[str, tuple[threading.RLock, threading.local]] = {}
    _guard = threading.Lock()

    def __init__(self, path: Path, poll_s: float = 0.05):
        self.path = Path(path)
        self.poll_s = poll_s
        key = os.path.normcase(os.path.abspath(self.path))  # lexical: must not depend on what exists yet
        with FileLock._guard:
            self._tlock, self._local = FileLock._shared.setdefault(key, (threading.RLock(), threading.local()))

    def __enter__(self) -> "FileLock":
        self._tlock.acquire()
        depth = getattr(self._local, "depth", 0)
        if depth == 0:
            try:
                self._local.fh = self._acquire_file()
            except BaseException:
                self._tlock.release()
                raise
        self._local.depth = depth + 1
        return self

    def __exit__(self, *exc: Any) -> None:
        self._local.depth -= 1
        try:
            if self._local.depth == 0:
                self._release_file(self._local.fh)
        finally:
            self._tlock.release()

    def _acquire_file(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(self.path, "a+b")
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                return fh
            except OSError:
                time.sleep(self.poll_s)

    @staticmethod
    def _release_file(fh) -> None:
        try:
            if os.name == "nt":
                import msvcrt
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        finally:
            fh.close()


def _replace_text(path: Path, text: str) -> None:
    """Atomic write; on Windows a reader holding the file open makes the rename fail briefly, so retry."""
    for attempt in range(40):
        try:
            atomic_write_text(path, text)
            return
        except PermissionError:
            if attempt == 39:
                raise
            time.sleep(0.05)


# --------------------------------------------------------------------------------------------- git-local
class FileBackend(WorkflowBackend):
    """Local mode (`workflow_backend: git-local`): files under `.lmk/`, committed with the workspace where useful."""

    name = "git-local"

    def __init__(self, ws: Workspace):
        self.ws = ws
        self._state_lock = FileLock(ws.lmk / "locks" / "state.lock")
        self._ledger_lock = FileLock(ws.lmk / "locks" / "ledger.lock")
        self._cache: dict | None = None
        self._cache_key: tuple[int, int] | None = None
        self._cache_guard = threading.Lock()

    # ----- progress state ----------------------------------------------------------
    def _file_key(self) -> tuple[int, int, int] | None:
        try:
            st = self.ws.state_file.stat()
            return st.st_ino, st.st_mtime_ns, st.st_size
        except FileNotFoundError:
            return None

    def _load(self, fresh: bool = False) -> dict:
        """Current document; re-read when the file changed, or always with `fresh` (mtime granularity can hide a change)."""
        with self._cache_guard:
            key = self._file_key()
            if fresh or self._cache is None or key != self._cache_key:
                data = None
                if key is not None:
                    for attempt in range(40):
                        try:
                            data = json.loads(self.ws.state_file.read_text(encoding="utf-8"))
                            break
                        except (PermissionError, json.JSONDecodeError):
                            if attempt == 39:
                                raise
                            time.sleep(0.05)
                self._cache = data or new_state()
                self._cache.setdefault("counters", {"crt": 0, "q": 0, "runs": 0})
                self._cache_key = key
            return self._cache

    def _store(self, data: dict) -> None:
        data["updated"] = now_iso()
        _replace_text(self.ws.state_file, json.dumps(data, indent=2, ensure_ascii=False) + "\n")
        with self._cache_guard:
            self._cache, self._cache_key = data, self._file_key()

    def read_state(self) -> dict:
        return json.loads(json.dumps(self._load()))

    def _locked_state(self) -> dict:
        """Working copy for a change; the caller holds the state lock, so nobody else writes until it stores."""
        return json.loads(json.dumps(self._load(fresh=True)))

    def update_phase(self, phase_id: str, fields: dict, drop: tuple[str, ...] = ()) -> dict:
        with self._state_lock:
            data = self._locked_state()
            p = data["phases"].setdefault(phase_id, {"status": "pending"})
            for k in drop:
                p.pop(k, None)
            p.update(fields)
            self._store(data)
            return dict(p)

    def update_unit(self, phase_id: str, unit_id: str, fields: dict, drop: tuple[str, ...] = (), replace: bool = False) -> dict:
        with self._state_lock:
            data = self._locked_state()
            units = data["units"].setdefault(phase_id, {})
            u = units[unit_id] = dict(fields) if replace else units.get(unit_id, {"status": "pending"})
            if not replace:
                for k in drop:
                    u.pop(k, None)
                u.update(fields)
            self._store(data)
            return dict(u)

    def next_id(self, counter: str) -> int:
        with self._state_lock:
            data = self._locked_state()
            n = data["counters"][counter] = data["counters"].get(counter, 0) + 1
            self._store(data)
            return n

    # ----- events -------------------------------------------------------------------
    def append_event(self, event: dict) -> None:
        line = json.dumps(event, ensure_ascii=False)
        with self._ledger_lock:
            self.ws.ledger_file.parent.mkdir(parents=True, exist_ok=True)
            with self.ws.ledger_file.open("a", encoding="utf-8", newline="\n") as fh:
                fh.write(line + "\n")

    def read_events(self, start: int = 0) -> list[dict]:
        return list(self._iter_events())[start:]

    def _iter_events(self) -> Iterator[dict]:
        path = self.ws.ledger_file
        if not path.exists():
            return
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    yield json.loads(line)
                except json.JSONDecodeError:
                    continue

    # ----- coordination ---------------------------------------------------------------
    def lock(self, name: str) -> FileLock:
        return FileLock(self.ws.lmk / "locks" / f"{name}.lock")

    @property
    def _stop_file(self) -> Path:
        return self.ws.lmk / "STOP"

    def request_stop(self) -> None:
        self._stop_file.parent.mkdir(parents=True, exist_ok=True)
        self._stop_file.write_text(f"stop requested {time.time()}")

    def stop_requested(self) -> bool:
        return self._stop_file.exists()

    def clear_stop(self) -> None:
        try:
            self._stop_file.unlink()
        except FileNotFoundError:
            pass

    def pause_requested(self) -> bool:
        return (self.ws.lmk / "PAUSE").exists()

    def request_pause(self) -> None:
        (self.ws.lmk / "PAUSE").write_text("paused\n", encoding="utf-8")

    def clear_pause(self) -> None:
        try:
            (self.ws.lmk / "PAUSE").unlink()
        except FileNotFoundError:
            pass

    def runner(self) -> int | None:
        try:
            pid = int(self.ws.pid_file.read_text().strip())
        except (FileNotFoundError, ValueError):
            return None
        return pid if pid_alive(pid) else None

    def set_runner(self, pid: int) -> None:
        self.ws.pid_file.parent.mkdir(parents=True, exist_ok=True)
        self.ws.pid_file.write_text(str(pid))

    def clear_runner(self) -> None:
        try:
            self.ws.pid_file.unlink()
        except OSError:
            pass


class BackendError(RuntimeError):
    pass


def make_backend(cfg, ws: Workspace) -> WorkflowBackend:
    kind = cfg.get("deployment.workflow_backend", "git-local")
    if kind == "git-local":
        return FileBackend(ws)
    if kind == "postgres":
        from .secret_refs import SecretError, resolve_secret
        try:
            dsn = resolve_secret(cfg.get("deployment.state_db"))
        except SecretError as exc:
            raise BackendError(f"deployment.state_db: {exc}") from exc
        if not dsn:
            raise BackendError("deployment.workflow_backend: postgres needs deployment.state_db (a connection URL or env://NAME)")
        try:
            from .pgbackend import PostgresBackend
        except ImportError as exc:
            raise BackendError('the postgres backend needs the psycopg driver: pip install "psycopg[binary]"') from exc
        return PostgresBackend(dsn, cfg.get("engagement.name", "engagement"))
    raise BackendError(f"unknown deployment.workflow_backend '{kind}' (git-local | postgres)")
