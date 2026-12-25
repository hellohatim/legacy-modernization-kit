"""The `postgres` WorkflowBackend (docs/14 §11.1): an engagement's state, events, counters, locks, stop request and
active runner in one shared database, so several people and machines can work on the same engagement.

Every change is one atomic statement (an upsert that merges JSON), so writers never overwrite each other and no
client-side read-modify-write is needed. Named locks are Postgres advisory locks; they vanish with their connection,
so a crashed process cannot leave one behind. Events carry a `pg_notify` so followers can wait instead of poll.
"""
from __future__ import annotations

import os
import socket
import threading
import time
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from .backend import BackendError, WorkflowBackend, new_state
from .util import pid_alive

SCHEMA_VERSION = 1
SCHEMA = """
CREATE TABLE IF NOT EXISTS lmk_schema (version int NOT NULL);
CREATE TABLE IF NOT EXISTS engagements (
    id text PRIMARY KEY,
    created timestamptz NOT NULL DEFAULT now(),
    updated timestamptz NOT NULL DEFAULT now(),
    stop_requested boolean NOT NULL DEFAULT false,
    runner_host text, runner_pid integer, runner_beat timestamptz
);
CREATE TABLE IF NOT EXISTS phases (
    engagement text NOT NULL REFERENCES engagements(id) ON DELETE CASCADE,
    phase_id text NOT NULL,
    seq bigserial,
    data jsonb NOT NULL,
    PRIMARY KEY (engagement, phase_id)
);
CREATE TABLE IF NOT EXISTS units (
    engagement text NOT NULL REFERENCES engagements(id) ON DELETE CASCADE,
    phase_id text NOT NULL,
    unit_id text NOT NULL,
    seq bigserial,
    data jsonb NOT NULL,
    PRIMARY KEY (engagement, phase_id, unit_id)
);
CREATE TABLE IF NOT EXISTS counters (
    engagement text NOT NULL REFERENCES engagements(id) ON DELETE CASCADE,
    name text NOT NULL,
    value bigint NOT NULL,
    PRIMARY KEY (engagement, name)
);
CREATE TABLE IF NOT EXISTS events (
    seq bigserial PRIMARY KEY,
    engagement text NOT NULL REFERENCES engagements(id) ON DELETE CASCADE,
    data jsonb NOT NULL
);
CREATE INDEX IF NOT EXISTS events_by_engagement ON events (engagement, seq);
"""
FOREIGN_RUNNER_FRESH_S = 90      # a runner on another host counts as alive while its heartbeat is this recent
HEARTBEAT_EVERY_S = 20
_SCHEMA_LOCK_KEY = 7_262_001     # advisory lock that serialises schema creation across processes
_schema_ready: set[str] = set()
_schema_guard = threading.Lock()


class PgLock:
    """A named advisory lock held on its own connection: exclusive across processes, hosts and threads, re-entrant."""

    _shared: dict[tuple[str, str], tuple[threading.RLock, threading.local]] = {}
    _guard = threading.Lock()

    def __init__(self, dsn: str, engagement: str, name: str):
        self.dsn, self.key = dsn, f"lmk:{engagement}:{name}"
        with PgLock._guard:
            self._tlock, self._local = PgLock._shared.setdefault((dsn, self.key), (threading.RLock(), threading.local()))

    def __enter__(self) -> "PgLock":
        self._tlock.acquire()
        depth = getattr(self._local, "depth", 0)
        if depth == 0:
            try:
                conn = psycopg.connect(self.dsn, autocommit=True)
                conn.execute("SELECT pg_advisory_lock(hashtextextended(%s, 0))", (self.key,))
                self._local.conn = conn
            except BaseException:
                self._tlock.release()
                raise
        self._local.depth = depth + 1
        return self

    def __exit__(self, *exc: Any) -> None:
        self._local.depth -= 1
        try:
            if self._local.depth == 0:
                self._local.conn.close()  # closing the connection releases the advisory lock
        finally:
            self._tlock.release()


class PostgresBackend(WorkflowBackend):
    name = "postgres"

    def __init__(self, dsn: str, engagement: str):
        self.dsn, self.engagement = dsn, engagement
        self.host = socket.gethostname()
        self._tl = threading.local()
        self._beat = 0.0
        self._ensure_schema()
        self._conn().execute("INSERT INTO engagements (id) VALUES (%s) ON CONFLICT DO NOTHING", (engagement,))

    # ----- connections ----------------------------------------------------------------
    def _connect(self) -> psycopg.Connection:
        try:
            return psycopg.connect(self.dsn, autocommit=True, connect_timeout=10)
        except psycopg.OperationalError as exc:
            raise BackendError(f"cannot reach the state database ({exc.__class__.__name__}: {str(exc).strip()[:200]})") from exc

    def _conn(self) -> psycopg.Connection:
        conn = getattr(self._tl, "conn", None)
        if conn is None or conn.closed or conn.broken:
            conn = self._tl.conn = self._connect()
        return conn

    def _ensure_schema(self) -> None:
        with _schema_guard:
            if self.dsn in _schema_ready:
                return
            conn = self._connect()
            try:
                with conn.transaction():
                    conn.execute("SELECT pg_advisory_xact_lock(%s)", (_SCHEMA_LOCK_KEY,))
                    conn.execute(SCHEMA)
                    row = conn.execute("SELECT max(version) FROM lmk_schema").fetchone()
                    if row[0] is None:
                        conn.execute("INSERT INTO lmk_schema VALUES (%s)", (SCHEMA_VERSION,))
                    elif row[0] > SCHEMA_VERSION:
                        raise BackendError(f"the state database is at schema version {row[0]}, newer than this lmk ({SCHEMA_VERSION})")
            finally:
                conn.close()
            _schema_ready.add(self.dsn)

    def _touch(self, conn: psycopg.Connection) -> None:
        conn.execute("UPDATE engagements SET updated = now() WHERE id = %s", (self.engagement,))

    # ----- progress state ----------------------------------------------------------
    def read_state(self) -> dict:
        conn = self._conn()
        with conn.transaction():
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")  # one snapshot for all four queries
            head = conn.execute("SELECT created, updated FROM engagements WHERE id = %s", (self.engagement,)).fetchone()
            phases = conn.execute("SELECT phase_id, data FROM phases WHERE engagement = %s ORDER BY seq", (self.engagement,)).fetchall()
            units = conn.execute("SELECT phase_id, unit_id, data FROM units WHERE engagement = %s ORDER BY seq", (self.engagement,)).fetchall()
            counters = conn.execute("SELECT name, value FROM counters WHERE engagement = %s", (self.engagement,)).fetchall()
        doc = new_state()
        doc["created"], doc["updated"] = head[0].isoformat(), head[1].isoformat()
        doc["phases"] = {pid: data for pid, data in phases}
        for pid, uid, data in units:
            doc["units"].setdefault(pid, {})[uid] = data
        doc["counters"].update({name: int(value) for name, value in counters})
        return doc

    def update_phase(self, phase_id: str, fields: dict, drop: tuple[str, ...] = ()) -> dict:
        conn = self._conn()
        with conn.transaction():
            row = conn.execute(
                "INSERT INTO phases (engagement, phase_id, data) VALUES (%s, %s, %s) "
                "ON CONFLICT (engagement, phase_id) DO UPDATE SET data = (phases.data - %s::text[]) || %s "
                "RETURNING data",
                (self.engagement, phase_id, Jsonb({"status": "pending", **fields}), list(drop), Jsonb(fields))).fetchone()
            self._touch(conn)
        return row[0]

    def update_unit(self, phase_id: str, unit_id: str, fields: dict, drop: tuple[str, ...] = (), replace: bool = False) -> dict:
        conn = self._conn()
        merge = "%s" if replace else "(units.data - %s::text[]) || %s"
        params: tuple = (self.engagement, phase_id, unit_id, Jsonb({"status": "pending", **fields} if not replace else dict(fields)))
        params += (Jsonb(fields),) if replace else (list(drop), Jsonb(fields))
        with conn.transaction():
            row = conn.execute(
                "INSERT INTO units (engagement, phase_id, unit_id, data) VALUES (%s, %s, %s, %s) "
                f"ON CONFLICT (engagement, phase_id, unit_id) DO UPDATE SET data = {merge} RETURNING data", params).fetchone()
            self._touch(conn)
        return row[0]

    def next_id(self, counter: str) -> int:
        conn = self._conn()
        with conn.transaction():
            row = conn.execute(
                "INSERT INTO counters (engagement, name, value) VALUES (%s, %s, 1) "
                "ON CONFLICT (engagement, name) DO UPDATE SET value = counters.value + 1 RETURNING value",
                (self.engagement, counter)).fetchone()
            self._touch(conn)
        return int(row[0])

    # ----- events -------------------------------------------------------------------
    def append_event(self, event: dict) -> None:
        conn = self._conn()
        with conn.transaction():
            conn.execute("INSERT INTO events (engagement, data) VALUES (%s, %s)", (self.engagement, Jsonb(event)))
            conn.execute("SELECT pg_notify('lmk_events', %s)", (self.engagement,))

    def read_events(self, start: int = 0) -> list[dict]:
        rows = self._conn().execute("SELECT data FROM events WHERE engagement = %s ORDER BY seq OFFSET %s",
                                    (self.engagement, max(start, 0))).fetchall()
        return [r[0] for r in rows]

    # ----- coordination ---------------------------------------------------------------
    def lock(self, name: str) -> PgLock:
        return PgLock(self.dsn, self.engagement, name)

    def request_stop(self) -> None:
        self._conn().execute("UPDATE engagements SET stop_requested = true WHERE id = %s", (self.engagement,))

    def stop_requested(self) -> bool:
        return bool(self._conn().execute("SELECT stop_requested FROM engagements WHERE id = %s", (self.engagement,)).fetchone()[0])

    def clear_stop(self) -> None:
        self._conn().execute("UPDATE engagements SET stop_requested = false WHERE id = %s", (self.engagement,))

    def runner(self) -> int | None:
        host, pid, age = self._conn().execute(
            "SELECT runner_host, runner_pid, extract(epoch FROM now() - runner_beat) FROM engagements WHERE id = %s",
            (self.engagement,)).fetchone()
        if pid is None:
            return None
        if host == self.host:
            return pid if pid_alive(pid) else None
        return pid if age is not None and age < FOREIGN_RUNNER_FRESH_S else None

    def runner_is_local(self) -> bool:
        row = self._conn().execute("SELECT runner_host FROM engagements WHERE id = %s", (self.engagement,)).fetchone()
        return row[0] in (None, self.host)

    def set_runner(self, pid: int) -> None:
        self._conn().execute("UPDATE engagements SET runner_host = %s, runner_pid = %s, runner_beat = now() WHERE id = %s",
                             (self.host, pid, self.engagement))

    def clear_runner(self) -> None:
        self._conn().execute("UPDATE engagements SET runner_host = NULL, runner_pid = NULL, runner_beat = NULL WHERE id = %s",
                             (self.engagement,))

    def touch_runner(self) -> None:
        if time.monotonic() - self._beat < HEARTBEAT_EVERY_S:
            return
        self._beat = time.monotonic()
        self._conn().execute("UPDATE engagements SET runner_beat = now() WHERE id = %s AND runner_host = %s AND runner_pid = %s",
                             (self.engagement, self.host, os.getpid()))
