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

SCHEMA_VERSION = 3
SCHEMA = """
CREATE TABLE IF NOT EXISTS lmk_schema (version int NOT NULL);
CREATE TABLE IF NOT EXISTS engagements (
    id text PRIMARY KEY,
    created timestamptz NOT NULL DEFAULT now(),
    updated timestamptz NOT NULL DEFAULT now(),
    stop_requested boolean NOT NULL DEFAULT false,
    paused boolean NOT NULL DEFAULT false,
    runner_host text, runner_pid integer, runner_beat timestamptz,
    lease_host text, lease_pid integer, lease_beat timestamptz,
    budget jsonb NOT NULL DEFAULT '{}'::jsonb
);
CREATE TABLE IF NOT EXISTS jobs (
    id bigserial PRIMARY KEY,
    engagement text NOT NULL REFERENCES engagements(id) ON DELETE CASCADE,
    kind text NOT NULL,
    payload jsonb NOT NULL DEFAULT '{}'::jsonb,
    status text NOT NULL DEFAULT 'queued',
    claimed_host text, claimed_pid integer,
    created timestamptz NOT NULL DEFAULT now(),
    claimed_at timestamptz, finished_at timestamptz,
    result jsonb, error text
);
CREATE INDEX IF NOT EXISTS jobs_queue ON jobs (engagement, status, id);
CREATE TABLE IF NOT EXISTS approvals (
    engagement text NOT NULL REFERENCES engagements(id) ON DELETE CASCADE,
    gate_id text NOT NULL,
    seq bigserial,
    data jsonb NOT NULL,
    PRIMARY KEY (engagement, gate_id)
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
                    elif row[0] < SCHEMA_VERSION:
                        self._migrate_schema(conn, int(row[0]))
                        conn.execute("UPDATE lmk_schema SET version = %s", (SCHEMA_VERSION,))
            finally:
                conn.close()
            _schema_ready.add(self.dsn)

    @staticmethod
    def _migrate_schema(conn: psycopg.Connection, from_version: int) -> None:
        if from_version < 2:
            conn.execute("ALTER TABLE engagements ADD COLUMN IF NOT EXISTS lease_host text")
            conn.execute("ALTER TABLE engagements ADD COLUMN IF NOT EXISTS lease_pid integer")
            conn.execute("ALTER TABLE engagements ADD COLUMN IF NOT EXISTS lease_beat timestamptz")
            conn.execute("ALTER TABLE engagements ADD COLUMN IF NOT EXISTS budget jsonb NOT NULL DEFAULT '{}'::jsonb")
        if from_version < 3:
            conn.execute("ALTER TABLE engagements ADD COLUMN IF NOT EXISTS paused boolean NOT NULL DEFAULT false")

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

    def pause_requested(self) -> bool:
        return bool(self._conn().execute("SELECT paused FROM engagements WHERE id = %s", (self.engagement,)).fetchone()[0])

    def request_pause(self) -> None:
        self._conn().execute("UPDATE engagements SET paused = true WHERE id = %s", (self.engagement,))

    def clear_pause(self) -> None:
        self._conn().execute("UPDATE engagements SET paused = false WHERE id = %s", (self.engagement,))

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

    # ----- lease (one orchestrator per engagement) ------------------------------------
    def acquire_lease(self, ttl_s: float = 45) -> bool:
        """Take the engagement lease if it is free, expired, or already ours. Returns False if another live holder has it."""
        # A live lease is never taken, including by the same process: a second orchestrator in-process must also refuse.
        row = self._conn().execute(
            "UPDATE engagements SET lease_host = %s, lease_pid = %s, lease_beat = now() "
            "WHERE id = %s AND (lease_pid IS NULL OR lease_beat IS NULL OR lease_beat < now() - (%s * interval '1 second')) "
            "RETURNING lease_pid",
            (self.host, os.getpid(), self.engagement, ttl_s)).fetchone()
        return row is not None

    def renew_lease(self) -> bool:
        row = self._conn().execute(
            "UPDATE engagements SET lease_beat = now() WHERE id = %s AND lease_host = %s AND lease_pid = %s RETURNING lease_pid",
            (self.engagement, self.host, os.getpid())).fetchone()
        return row is not None

    def release_lease(self) -> None:
        self._conn().execute(
            "UPDATE engagements SET lease_host = NULL, lease_pid = NULL, lease_beat = NULL "
            "WHERE id = %s AND lease_host = %s AND lease_pid = %s",
            (self.engagement, self.host, os.getpid()))

    def lease_holder(self, ttl_s: float = 45) -> dict | None:
        host, pid, age = self._conn().execute(
            "SELECT lease_host, lease_pid, extract(epoch FROM now() - lease_beat) FROM engagements WHERE id = %s",
            (self.engagement,)).fetchone()
        if pid is None or age is None or age >= ttl_s:
            return None
        return {"host": host, "pid": pid, "age_s": float(age)}

    # ----- job queue ------------------------------------------------------------------
    def enqueue(self, kind: str, payload: dict | None = None) -> int:
        row = self._conn().execute(
            "INSERT INTO jobs (engagement, kind, payload) VALUES (%s, %s, %s) RETURNING id",
            (self.engagement, kind, Jsonb(payload or {}))).fetchone()
        self._conn().execute("SELECT pg_notify('lmk_jobs', %s)", (self.engagement,))
        return int(row[0])

    def claim_job(self) -> dict | None:
        """Take the oldest queued job. Concurrent claimers skip locked rows (FOR UPDATE SKIP LOCKED)."""
        conn = self._conn()
        with conn.transaction():
            row = conn.execute(
                "UPDATE jobs SET status = 'running', claimed_host = %s, claimed_pid = %s, claimed_at = now() "
                "WHERE id = (SELECT id FROM jobs WHERE engagement = %s AND status = 'queued' "
                "ORDER BY id FOR UPDATE SKIP LOCKED LIMIT 1) "
                "RETURNING id, kind, payload, status",
                (self.host, os.getpid(), self.engagement)).fetchone()
        if not row:
            return None
        return {"id": int(row[0]), "kind": row[1], "payload": row[2], "status": row[3]}

    def finish_job(self, job_id: int, result: dict | None = None, error: str | None = None) -> None:
        self._conn().execute(
            "UPDATE jobs SET status = %s, result = %s, error = %s, finished_at = now() WHERE id = %s AND engagement = %s",
            ("failed" if error else "done", Jsonb(result) if result is not None else None, error, job_id, self.engagement))

    def requeue_stale_jobs(self, ttl_s: float = 45) -> int:
        """Jobs left 'running' by a dead orchestrator go back on the queue so a replacement can finish them."""
        row = self._conn().execute(
            "UPDATE jobs SET status = 'queued', claimed_host = NULL, claimed_pid = NULL, claimed_at = NULL "
            "WHERE engagement = %s AND status = 'running' AND claimed_at < now() - (%s * interval '1 second') "
            "RETURNING id",
            (self.engagement, ttl_s)).fetchall()
        return len(row)

    def job(self, job_id: int) -> dict | None:
        row = self._conn().execute(
            "SELECT id, kind, payload, status, result, error FROM jobs WHERE engagement = %s AND id = %s",
            (self.engagement, job_id)).fetchone()
        if not row:
            return None
        return {"id": int(row[0]), "kind": row[1], "payload": row[2], "status": row[3], "result": row[4], "error": row[5]}

    def queued_jobs(self) -> list[dict]:
        rows = self._conn().execute(
            "SELECT id, kind, payload, status FROM jobs WHERE engagement = %s AND status IN ('queued', 'running') ORDER BY id",
            (self.engagement,)).fetchall()
        return [{"id": int(r[0]), "kind": r[1], "payload": r[2], "status": r[3]} for r in rows]

    # ----- approvals and budget -------------------------------------------------------
    def list_approvals(self) -> list[dict]:
        rows = self._conn().execute("SELECT data FROM approvals WHERE engagement = %s ORDER BY seq", (self.engagement,)).fetchall()
        return [r[0] for r in rows]

    def get_approval(self, gate_id: str) -> dict | None:
        row = self._conn().execute("SELECT data FROM approvals WHERE engagement = %s AND gate_id = %s",
                                   (self.engagement, gate_id)).fetchone()
        return row[0] if row else None

    def put_approval(self, gate_id: str, data: dict) -> dict:
        self._conn().execute(
            "INSERT INTO approvals (engagement, gate_id, data) VALUES (%s, %s, %s) "
            "ON CONFLICT (engagement, gate_id) DO UPDATE SET data = EXCLUDED.data",
            (self.engagement, gate_id, Jsonb(data)))
        return data

    def read_budget(self) -> dict:
        row = self._conn().execute("SELECT budget FROM engagements WHERE id = %s", (self.engagement,)).fetchone()
        return dict(row[0] or {})

    def write_budget(self, data: dict) -> dict:
        self._conn().execute("UPDATE engagements SET budget = %s WHERE id = %s", (Jsonb(data), self.engagement))
        return data

    def import_snapshot(self, state: dict, events: list[dict], approvals: list[dict] | None = None) -> None:
        """Replace this engagement's progress with a local snapshot (used by `lmk migrate`)."""
        conn = self._conn()
        with conn.transaction():
            conn.execute("DELETE FROM events WHERE engagement = %s", (self.engagement,))
            conn.execute("DELETE FROM units WHERE engagement = %s", (self.engagement,))
            conn.execute("DELETE FROM phases WHERE engagement = %s", (self.engagement,))
            conn.execute("DELETE FROM counters WHERE engagement = %s", (self.engagement,))
            conn.execute("DELETE FROM approvals WHERE engagement = %s", (self.engagement,))
            for pid, data in (state.get("phases") or {}).items():
                conn.execute("INSERT INTO phases (engagement, phase_id, data) VALUES (%s, %s, %s)",
                             (self.engagement, pid, Jsonb(data)))
            for pid, units in (state.get("units") or {}).items():
                for uid, data in units.items():
                    conn.execute("INSERT INTO units (engagement, phase_id, unit_id, data) VALUES (%s, %s, %s, %s)",
                                 (self.engagement, pid, uid, Jsonb(data)))
            for name, value in (state.get("counters") or {}).items():
                conn.execute("INSERT INTO counters (engagement, name, value) VALUES (%s, %s, %s)",
                             (self.engagement, name, int(value)))
            for event in events:
                conn.execute("INSERT INTO events (engagement, data) VALUES (%s, %s)", (self.engagement, Jsonb(event)))
            for rec in approvals or []:
                conn.execute("INSERT INTO approvals (engagement, gate_id, data) VALUES (%s, %s, %s)",
                             (self.engagement, rec["id"], Jsonb(rec)))
            self._touch(conn)
