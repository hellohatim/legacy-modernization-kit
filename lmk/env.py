"""Local runtime environments for characterization and parity (P1b, P2, P6-P8).

- A throwaway PostgreSQL container (tmpfs storage, its own name and port) - never the application's own database.
  The schema comes from the application's migration files; data comes only from the kit's synthetic fixtures.
- The legacy application, run from a copy of the *pinned commit* under `env/legacy/<repo>` with secret files removed.
  (This copy is executed locally only; agents keep working on the redacted snapshot.)
- The target application, built and run from `target/<name>` in the workspace.
"""
from __future__ import annotations

import glob
import os
import shutil
import socket
import subprocess
import time
import urllib.error
import urllib.request
from abc import ABC, abstractmethod
from pathlib import Path

from .harvest.source import ENV_SAFE, SECRET_FILE_RE, _iter_head
from .util import kill_pid, pid_alive, read_json, slugify, truncate, write_json


class EnvError(RuntimeError):
    pass


def extend_tool_path() -> None:
    """Tools installed during this session (rustup, mingw) may not be on the inherited PATH yet."""
    extra = [Path.home() / ".cargo" / "bin"]
    extra += [Path(p) for p in glob.glob(str(Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Packages"
                                             / "BrechtSanders.WinLibs*" / "mingw64" / "bin"))]
    path = os.environ.get("PATH", "")
    for d in extra:
        if d.is_dir() and str(d).lower() not in path.lower():
            path = f"{d}{os.pathsep}{path}"
    os.environ["PATH"] = path


def which(cmd: str) -> str:
    extend_tool_path()
    exe = shutil.which(cmd)
    if not exe:
        raise EnvError(f"`{cmd}` is not installed or not on PATH")
    return exe


def render(value, ctx: dict):
    if isinstance(value, str):
        for k, v in ctx.items():
            value = value.replace("{" + k + "}", str(v))
        return value
    if isinstance(value, list):
        return [render(v, ctx) for v in value]
    if isinstance(value, dict):
        return {k: render(v, ctx) for k, v in value.items()}
    return value


def _flags() -> dict:
    return {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}


def run_cmd(cmd: list[str], cwd: Path, env: dict | None = None, timeout: int = 1800, log: Path | None = None) -> tuple[int, str]:
    full_env = {**os.environ, **(env or {})}
    exe = which(cmd[0])
    try:
        p = subprocess.run([exe, *cmd[1:]], cwd=str(cwd), env=full_env, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout, stdin=subprocess.DEVNULL, **_flags())
        out = (p.stdout or "") + (p.stderr or "")
        code = p.returncode
    except subprocess.TimeoutExpired as exc:
        out, code = f"timed out after {timeout}s\n{exc.stdout or ''}", 124
    if log:
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a", encoding="utf-8") as fh:
            fh.write(f"\n$ {' '.join(cmd)}  (cwd {cwd})\n{out}\n[exit {code}]\n")
    return code, out


def port_open(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


# --------------------------------------------------------------------------------------------- database
class Postgres:
    def __init__(self, eng):
        c = eng.cfg.get("environment.db", {}) or {}
        self.eng = eng
        self.name = f"lmk-{slugify(eng.engagement)}-pg"
        self.image = c.get("image", "postgres:17")
        self.port = int(c.get("port", 55432))
        self.user = c.get("user", "lmk")
        self.password = c.get("password", "lmk-local-only")
        self.db = c.get("database", "app")
        self.log = eng.ws.lmk / "env" / "db.log"

    def url(self, db: str | None = None) -> str:
        return f"postgresql://{self.user}:{self.password}@127.0.0.1:{self.port}/{db or self.db}"

    def _docker(self, *args: str, input_text: str | None = None, timeout: int = 300) -> subprocess.CompletedProcess:
        return subprocess.run([which("docker"), *args], input=input_text, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout, **({} if input_text is not None else {"stdin": subprocess.DEVNULL}), **_flags())

    def running(self) -> bool:
        r = self._docker("inspect", "-f", "{{.State.Running}}", self.name)
        return r.returncode == 0 and r.stdout.strip() == "true"

    def up(self) -> None:
        if self.running():
            return
        self._docker("rm", "-f", self.name)
        if port_open(self.port):
            raise EnvError(f"port {self.port} is already in use; set environment.db.port in kit.config.yaml")
        r = self._docker("run", "-d", "--name", self.name, "-e", f"POSTGRES_USER={self.user}", "-e", f"POSTGRES_PASSWORD={self.password}",
                         "-e", "POSTGRES_DB=postgres", "-p", f"127.0.0.1:{self.port}:5432", "--tmpfs", "/var/lib/postgresql/data",
                         "--label", "lmk=1", self.image, timeout=900)
        if r.returncode != 0:
            raise EnvError(f"could not start the database container: {truncate(r.stderr, 300)}")
        for _ in range(120):
            if self._docker("exec", self.name, "pg_isready", "-U", self.user, "-d", "postgres").returncode == 0 and \
                    self.psql("select 1").returncode == 0:
                return
            time.sleep(1)
        raise EnvError("the database container did not become ready within 120s")

    def down(self) -> None:
        self._docker("rm", "-f", self.name)

    def psql(self, sql: str, db: str = "postgres") -> subprocess.CompletedProcess:
        return self._docker("exec", "-i", self.name, "psql", "-U", self.user, "-d", db, "-v", "ON_ERROR_STOP=1", "-q", "-X",
                            input_text=sql, timeout=600)

    def build(self, migrations: list[Path], fixture_sql: str, db: str | None = None) -> list[str]:
        """(Re)create `<db>_seed` from migrations + fixtures, then `<db>` as a copy of it. Returns problems (empty = ok)."""
        db = db or self.db
        seed = f"{db}_seed"
        r = self.psql(f'DROP DATABASE IF EXISTS "{db}" WITH (FORCE);\nDROP DATABASE IF EXISTS "{seed}" WITH (FORCE);\nCREATE DATABASE "{seed}";')
        if r.returncode != 0:
            return [f"could not create database: {truncate(r.stderr, 300)}"]
        for m in migrations:
            r = self.psql(m.read_text(encoding="utf-8"), seed)
            if r.returncode != 0:
                return [f"migration {m.parent.name} failed: {truncate(r.stderr, 400)}"]
        r = self.psql(fixture_sql, seed)
        if r.returncode != 0:
            return [f"the fixture SQL failed to load: {truncate(r.stderr, 600)}"]
        r = self.psql(f'CREATE DATABASE "{db}" TEMPLATE "{seed}";')
        if r.returncode != 0:
            return [f"could not copy the seeded database: {truncate(r.stderr, 300)}"]
        return []

    def reset(self, db: str | None = None) -> None:
        db = db or self.db
        r = self.psql(f'DROP DATABASE IF EXISTS "{db}" WITH (FORCE);\nCREATE DATABASE "{db}" TEMPLATE "{db}_seed";')
        if r.returncode != 0:
            raise EnvError(f"database reset failed: {truncate(r.stderr, 300)}")


# --------------------------------------------------------------------------------------------- app servers
class AppServer:
    """A long-running HTTP server process (legacy or target) with a pid file, a log, and a health probe."""

    def __init__(self, eng, name: str, cwd: Path, cmd: list[str], port: int, env: dict, health: str, start_timeout: int = 120):
        self.eng, self.name, self.cwd, self.cmd, self.port, self.env, self.health = eng, name, cwd, cmd, port, env, health
        self.start_timeout = start_timeout
        self.dir = eng.ws.lmk / "env"
        self.pid_file = self.dir / f"{name}.json"
        self.log = self.dir / f"{name}.log"

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def _pid(self) -> int:
        return int((read_json(self.pid_file, {}) or {}).get("pid", 0))

    def healthy(self) -> bool:
        try:
            with urllib.request.urlopen(self.base_url + self.health, timeout=10) as r:
                return r.status < 500
        except urllib.error.HTTPError as e:
            return e.code < 500
        except OSError:
            return False

    def start(self) -> None:
        if pid_alive(self._pid()) and self.healthy():
            return
        self.stop()
        if port_open(self.port):
            raise EnvError(f"port {self.port} is already in use; change the port for '{self.name}' in kit.config.yaml")
        self.dir.mkdir(parents=True, exist_ok=True)
        exe = self.cmd[0]
        exe_path = self.cwd / exe
        if os.name == "nt" and not exe_path.suffix and (exe_path.with_suffix(".exe")).exists():
            exe_path = exe_path.with_suffix(".exe")
        exe = str(exe_path) if exe_path.exists() else which(exe)
        logf = self.log.open("a", encoding="utf-8")
        logf.write(f"\n===== start {time.strftime('%Y-%m-%d %H:%M:%S')}: {' '.join(self.cmd)}\n")
        logf.flush()
        flags = (subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW) if os.name == "nt" else 0
        proc = subprocess.Popen([exe, *self.cmd[1:]], cwd=str(self.cwd), env={**os.environ, **self.env}, stdout=logf,
                                stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, creationflags=flags,
                                start_new_session=os.name != "nt")
        write_json(self.pid_file, {"pid": proc.pid, "port": self.port, "cmd": self.cmd})
        deadline = time.time() + self.start_timeout
        while time.time() < deadline:
            if proc.poll() is not None:
                raise EnvError(f"{self.name} exited during start-up (code {proc.returncode}); last log lines:\n{self.tail()}")
            if self.healthy():
                return
            time.sleep(1)
        self.stop()
        raise EnvError(f"{self.name} did not answer {self.health} within {self.start_timeout}s; last log lines:\n{self.tail()}")

    def stop(self) -> None:
        pid = self._pid()
        if pid and pid_alive(pid):
            kill_pid(pid)
            for _ in range(20):
                if not pid_alive(pid):
                    break
                time.sleep(0.25)
        if self.pid_file.exists():
            self.pid_file.unlink()

    def tail(self, n: int = 25) -> str:
        if not self.log.exists():
            return ""
        return "\n".join(self.log.read_text(encoding="utf-8", errors="replace").splitlines()[-n:])


# --------------------------------------------------------------------------------------------- legacy + target
class ParityLab(ABC):
    """The test environment a check runs against (docs/14 §7): the test database, the legacy app and the target app.

    Checks use only this interface, so they do not care whether these are processes on the machine or containers in the
    check's pod. Besides the methods, an implementation provides `repo_id`, `db` (build/reset/up/url), `legacy_dir` and
    `target_dir`; `legacy()` and `target()` return a service with `base_url`, `port`, `healthy()`, `start()`, `stop()`.
    """

    name = "lab"
    repo_id: str
    legacy_dir: Path
    target_dir: Path

    @abstractmethod
    def migrations(self) -> list[Path]: ...

    @abstractmethod
    def legacy_commit(self) -> str: ...

    @abstractmethod
    def prepare_legacy(self) -> str:
        """Make the legacy app runnable at the pinned commit; idempotent. Returns a note for the ledger."""

    @abstractmethod
    def legacy_env(self, port: int) -> dict: ...

    @abstractmethod
    def legacy(self) -> "AppServer": ...

    @abstractmethod
    def build_target(self) -> tuple[bool, str]: ...

    @abstractmethod
    def test_target(self) -> tuple[bool, str]: ...

    @abstractmethod
    def target(self) -> "AppServer": ...

    @abstractmethod
    def down(self) -> None: ...


class LocalLab(ParityLab):
    """`parity_lab: local`: a Postgres container and the legacy and target apps as processes on this machine."""

    name = "local"

    def __init__(self, eng):
        self.eng = eng
        self.ws = eng.ws
        self.db = Postgres(eng)
        self.leg = eng.cfg.get("environment.legacy", {}) or {}
        self.tgt = eng.cfg.get("modernization.target", {}) or {}
        self.repo_id = self.leg.get("repo") or eng.cfg.repos[0]["id"]
        self.repo_cfg = next(r for r in eng.cfg.repos if r["id"] == self.repo_id)
        self.legacy_dir = self.ws.root / "env" / "legacy" / self.repo_id
        self.target_dir = self.ws.root / self.tgt.get("dir", f"target/{self.tgt.get('name', 'app')}")
        self.build_log = self.ws.lmk / "env" / "build.log"

    # ----- shared
    def ctx(self, port: int) -> dict:
        return {"db_url": self.db.url(), "port": port}

    def migrations(self) -> list[Path]:
        pattern = self.leg.get("migrations_glob", "prisma/migrations/*/migration.sql")
        files = sorted(Path(p) for p in glob.glob(str(self.ws.source_dir(self.repo_id) / pattern)))
        if not files:
            raise EnvError(f"no migration files match {pattern} in the snapshot of {self.repo_id}")
        return files

    # ----- legacy
    def legacy_commit(self) -> str:
        return str(self.eng.state.unit("P0-intake", self.repo_id).get("commit") or "HEAD")

    def prepare_legacy(self) -> str:
        """Copy the pinned commit (minus secret files), install dependencies and build. Idempotent per commit."""
        commit = self.legacy_commit()
        marker = self.legacy_dir / ".lmk-built"
        if marker.exists() and marker.read_text(encoding="utf-8").strip() == commit:
            return "already built"
        if self.legacy_dir.exists():
            shutil.rmtree(self.legacy_dir, ignore_errors=True)
        self.legacy_dir.mkdir(parents=True, exist_ok=True)
        removed = 0
        for name, data in _iter_head(Path(self.repo_cfg["path"]), commit):
            base = name.rsplit("/", 1)[-1]
            if base not in ENV_SAFE and SECRET_FILE_RE.search(name):
                removed += 1
                continue
            dest = self.legacy_dir / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
        env = self.legacy_env(int(self.leg.get("port", 3200)))
        for step in ("install", "build"):
            cmd = self.leg.get(step)
            if not cmd:
                continue
            code, out = run_cmd(render(cmd, self.ctx(0)), self.legacy_dir, env, timeout=2400, log=self.build_log)
            if code != 0:
                raise EnvError(f"legacy {step} failed (`{' '.join(cmd)}`), see {self.ws.rel(self.build_log)}:\n{truncate(out[-1500:], 1500)}")
        marker.write_text(commit, encoding="utf-8")
        return f"built commit {commit[:12]} ({removed} secret file(s) left out)"

    def legacy_env(self, port: int) -> dict:
        return {k: str(v) for k, v in render(self.leg.get("env", {}) or {}, self.ctx(port)).items()}

    def legacy(self) -> AppServer:
        port = int(self.leg.get("port", 3200))
        return AppServer(self.eng, "legacy", self.legacy_dir, render(self.leg.get("run"), self.ctx(port)), port, self.legacy_env(port),
                         self.leg.get("health", "/"), int(self.leg.get("start_timeout_s", 120)))

    # ----- target
    def target_env(self, port: int) -> dict:
        return {k: str(v) for k, v in render(self.tgt.get("env", {}) or {}, self.ctx(port)).items()}

    def build_target(self) -> tuple[bool, str]:
        cmd = self.tgt.get("build", ["cargo", "build"])
        if not (self.target_dir / self.tgt.get("manifest", "Cargo.toml")).exists():
            return False, f"{self.ws.rel(self.target_dir)}/{self.tgt.get('manifest', 'Cargo.toml')} does not exist yet"
        code, out = run_cmd(list(cmd), self.target_dir, timeout=2400, log=self.build_log)
        return code == 0, out

    def test_target(self) -> tuple[bool, str]:
        cmd = self.tgt.get("test")
        if not cmd:
            return True, "no test command configured"
        code, out = run_cmd(list(cmd), self.target_dir, timeout=2400, log=self.build_log)
        return code == 0, out

    def target(self) -> AppServer:
        port = int(self.tgt.get("port", 3201))
        return AppServer(self.eng, "target", self.target_dir, render(self.tgt.get("run"), self.ctx(port)), port, self.target_env(port),
                         self.tgt.get("health", self.leg.get("health", "/")), int(self.tgt.get("start_timeout_s", 60)))

    def down(self) -> None:
        for s in (self.legacy(), self.target()):
            s.stop()
        self.db.down()


def make_lab(eng) -> ParityLab:
    kind = eng.cfg.get("deployment.parity_lab", "local")
    if kind == "local":
        return LocalLab(eng)
    if kind == "k8s-pod":
        raise EnvError("deployment.parity_lab: k8s-pod is not available yet (roadmap M11c); use local")
    raise EnvError(f"unknown deployment.parity_lab '{kind}' (local | k8s-pod)")


def compiler_errors(out: str, limit: int = 25) -> str:
    """Keep the useful part of a compiler log: error/warning headlines with their location lines."""
    lines = out.splitlines()
    keep: list[str] = []
    for i, line in enumerate(lines):
        if line.startswith("error") or line.lstrip().startswith("-->"):
            keep.append(line)
            if line.startswith("error"):
                keep += lines[i + 1:i + 4]
        if len(keep) > limit * 4:
            break
    return "\n".join(keep) if keep else "\n".join(lines[-40:])
