"""Kubernetes worker dispatcher and pod parity lab (docs/14 §4, roadmap M11c).

`k8s_mode: local` runs the worker entrypoint on this machine (tests, and a laptop standing in for a cluster).
`k8s_mode: cluster` creates one Job per task with kubectl. The worker clones the workspace repo, checks out the
task's starting commit, runs the agent, and pushes `tasks/<id>`. The dispatcher fetches that branch and keeps
only the allowed paths. The lab in cluster mode talks to sidecar URLs in config; in local mode it uses the same
processes as `parity_lab: local`.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable

from .backend import BackendError
from .env import AppServer, EnvError, LocalLab, ParityLab, Postgres
from .gitops import WorkspaceGit
from .tasks import Task, TaskResult, WorktreeDispatcher
from .worker import execute, result_from
from .workspace import Workspace


def cluster_reachable() -> bool:
    if not shutil.which("kubectl"):
        return False
    r = subprocess.run(["kubectl", "cluster-info"], capture_output=True, text=True, timeout=15)
    return r.returncode == 0


def job_manifest(task_id: str, spec: dict, cfg, image: str, ns: str) -> dict:
    """One Job, one worker. Spec is mounted from a ConfigMap created alongside the Job."""
    name = f"lmk-{task_id.lower()}"
    timeout = int(cfg.get("agent_runtime.timeout_s", 1800)) + 120
    env = [{"name": n, "valueFrom": {"secretKeyRef": {"name": "lmk-runtime", "key": n, "optional": True}}}
           for n in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "COPILOT_GITHUB_TOKEN", "GH_TOKEN")]
    env += [{"name": "LMK_HEADLESS", "value": "1"},
            {"name": "VAULT_ADDR", "value": cfg.get("deployment.vault_addr") or os.environ.get("VAULT_ADDR", "")}]
    script = (
        "set -euo pipefail\n"
        "git clone --no-checkout \"$LMK_REPO\" /ws\n"
        "cd /ws\n"
        "git fetch origin \"$LMK_BASE_REF\"\n"
        "git checkout --detach FETCH_HEAD\n"
        "mkdir -p tasks-out\n"
        "python -m lmk.worker --spec /spec/task.json --result tasks-out/result.json\n"
        "git add -A\n"
        "git -c user.name=lmk -c user.email=lmk@localhost commit -m \"lmk task $LMK_TASK\" --allow-empty\n"
        "git push origin \"HEAD:refs/heads/tasks/$LMK_TASK\"\n"
    )
    return {
        "apiVersion": "batch/v1", "kind": "Job",
        "metadata": {"name": name, "namespace": ns, "labels": {"app": "lmk-worker", "lmk-task": task_id}},
        "spec": {
            "backoffLimit": 0,
            "activeDeadlineSeconds": timeout,
            "template": {
                "metadata": {"labels": {"app": "lmk-worker", "lmk-task": task_id}},
                "spec": {
                    "restartPolicy": "Never",
                    "serviceAccountName": cfg.get("deployment.k8s_worker_sa", "lmk-worker"),
                    "containers": [{
                        "name": "worker", "image": image,
                        "command": ["/bin/bash", "-lc", script],
                        "env": env + [
                            {"name": "LMK_REPO", "value": spec["repo"]},
                            {"name": "LMK_BASE_REF", "value": spec["base_ref"]},
                            {"name": "LMK_TASK", "value": task_id},
                        ],
                        "volumeMounts": [{"name": "spec", "mountPath": "/spec", "readOnly": True}],
                    }],
                    "volumes": [{"name": "spec", "configMap": {"name": f"{name}-spec"}}],
                },
            },
        },
    }


class K8sJobDispatcher(WorktreeDispatcher):
    """One task, one worker. Local mode runs `lmk.worker` here; cluster mode submits a Job and waits."""

    name = "k8s-job"

    def __init__(self, ws: Workspace, git: WorkspaceGit, cfg):
        super().__init__(ws, git)
        self.cfg = cfg
        self.mode = cfg.get("deployment.k8s_mode", "cluster")
        self.engine = None

    def bind(self, engine) -> None:
        self.engine = engine

    def run(self, task: Task, work: Callable[[Path], Any]) -> TaskResult:
        if self.mode == "cluster":
            return self._run_cluster(task)
        return self._run_local(task, work)

    def _run_local(self, task: Task, work: Callable[[Path], Any]) -> TaskResult:
        base = self.git.snapshot(f"lmk task {task.id} base ({task.phase}/{task.unit})")
        path, branch = self.ws.lmk / "worktrees" / task.id, f"tasks/{task.id}"
        self.git.add_worktree(path, branch, base)
        try:
            value = self._run_worker_local(task, path, work)
            commit = self.git.commit_worktree(path, f"lmk task {task.id} ({task.phase}/{task.unit})")
            return self._merge(task, base, commit, value)
        finally:
            self.git.remove_worktree(path, branch)

    def _run_worker_local(self, task: Task, cwd: Path, work: Callable[[Path], Any]):
        spec = getattr(task, "payload", None)
        if spec and self.engine is not None:
            spec = {**spec, "cwd": str(cwd), "workspace": str(self.ws.root)}
            prompt = Path(spec["prompt_path"])
            dest = cwd / self.ws.rel(prompt) if prompt.is_absolute() else cwd / prompt
            if prompt.exists() and dest != prompt:
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(prompt.read_bytes())
                spec["prompt_path"] = str(dest)
            return result_from(execute(spec, registry=self.engine.registry))
        return work(cwd)

    def _run_cluster(self, task: Task) -> TaskResult:
        if not cluster_reachable():
            raise BackendError("deployment.worker_dispatcher: k8s-job needs a reachable cluster, "
                               "or set deployment.k8s_mode: local to run the worker on this machine")
        spec = getattr(task, "payload", None)
        if not spec:
            raise BackendError("k8s-job cluster mode needs a task payload")
        repo_url = self.cfg.get("deployment.workspace_repo")
        if not repo_url:
            raise BackendError("k8s-job cluster mode needs deployment.workspace_repo so the worker can clone")
        from .githost import make_git_host, workspace_remote
        url, token = workspace_remote(self.cfg)
        auth = make_git_host(self.cfg).authenticated_url(url or repo_url, token)
        base = self.git.snapshot(f"lmk task {task.id} base ({task.phase}/{task.unit})")
        base_ref = f"refs/heads/lmk-base-{task.id}"
        self.git.push(auth, f"{base}:{base_ref}")
        image = self.cfg.get("deployment.worker_image", "lmk-worker:local")
        ns = self.cfg.get("deployment.k8s_namespace", "lmk")
        job = f"lmk-{task.id.lower()}"
        worker_spec = {
            **spec,
            "workspace": "/ws",
            "cwd": "/ws",
            "prompt_path": f"/ws/.lmk/runs/{task.id}/prompt.md",
            "run_dir": f"/ws/.lmk/runs/{task.id}",
            "repo": auth,
            "base_ref": base_ref,
            "writable_dirs": ["/cache"],
        }
        cm = {"apiVersion": "v1", "kind": "ConfigMap",
              "metadata": {"name": f"{job}-spec", "namespace": ns},
              "data": {"task.json": json.dumps(worker_spec)}}
        man = job_manifest(task.id, worker_spec, self.cfg, image, ns)
        tasks_dir = self.ws.lmk / "tasks"
        tasks_dir.mkdir(parents=True, exist_ok=True)
        cm_path, job_path = tasks_dir / f"{task.id}.cm.json", tasks_dir / f"{task.id}.job.json"
        cm_path.write_text(json.dumps(cm), encoding="utf-8")
        job_path.write_text(json.dumps(man), encoding="utf-8")
        subprocess.run(["kubectl", "apply", "-f", str(cm_path)], check=True, capture_output=True)
        subprocess.run(["kubectl", "apply", "-f", str(job_path)], check=True, capture_output=True)
        deadline = time.time() + int(self.cfg.get("agent_runtime.timeout_s", 1800)) + 180
        branch_ref = f"refs/heads/tasks/{task.id}"
        while time.time() < deadline:
            fetch = subprocess.run(["git", "-C", str(self.ws.root), "fetch", auth, f"{branch_ref}:refs/lmk/result/{task.id}"],
                                   capture_output=True, text=True)
            if fetch.returncode == 0:
                commit = subprocess.run(["git", "-C", str(self.ws.root), "rev-parse", f"refs/lmk/result/{task.id}"],
                                        capture_output=True, text=True, check=True).stdout.strip()
                raw = self.git.blob(commit, "tasks-out/result.json")
                value = result_from(json.loads(raw.decode("utf-8")))
                return self._merge(task, base, commit, value)
            time.sleep(3)
        raise BackendError(f"worker job {job} did not finish")

    def _merge(self, task: Task, base: str, commit: str, value) -> TaskResult:
        result = TaskResult(value=value, base=base, commit=commit)
        from .scope import is_allowed
        from .tasks import PROTECTED
        for status, rel in self.git.changed_paths(base, commit):
            if rel.startswith("tasks-out/"):
                continue
            if is_allowed(rel, task.allowed):
                self._apply(commit, status, rel)
                result.applied.append(rel)
            elif rel.startswith(PROTECTED):
                result.reverted.append(rel)
            else:
                result.dropped.append(rel)
        return result


class SidecarServer:
    """A lab service that already runs as a sidecar or a shared lab URL; start/stop are no-ops."""

    def __init__(self, name: str, url: str, health: str = "/"):
        self.name, self.base_url, self.health = name, url.rstrip("/"), health
        self.port = 0
        self.log = Path(".")

    def healthy(self) -> bool:
        try:
            with urllib.request.urlopen(self.base_url + self.health, timeout=10) as r:
                return r.status < 500
        except Exception:
            return False

    def start(self) -> None:
        if not self.healthy():
            raise EnvError(f"{self.name} sidecar at {self.base_url} is not healthy")

    def stop(self) -> None:
        return None


class SidecarDB(Postgres):
    def __init__(self, eng, url: str):
        super().__init__(eng)
        self._url = url

    def url(self, db: str | None = None) -> str:
        return self._url

    def up(self) -> None:
        return None

    def down(self) -> None:
        return None

    def running(self) -> bool:
        return True


class PodLab(LocalLab):
    """`parity_lab: k8s-pod`. Cluster mode talks to sidecar URLs; local mode starts the same processes as LocalLab."""

    name = "k8s-pod"

    def __init__(self, eng):
        super().__init__(eng)
        self.mode = eng.cfg.get("deployment.k8s_mode", "cluster")
        lab = eng.cfg.get("deployment.lab", {}) or {}
        self._legacy_url = lab.get("legacy_url")
        self._target_url = lab.get("target_url")
        self._db_url = lab.get("db_url")
        if self.mode == "cluster" and self._db_url:
            self.db = SidecarDB(eng, self._db_url)

    def _use_sidecars(self) -> bool:
        return self.mode == "cluster" and bool(self._legacy_url)

    def prepare_legacy(self) -> str:
        if self._use_sidecars():
            return f"legacy sidecar at {self._legacy_url}"
        return super().prepare_legacy()

    def legacy(self) -> AppServer:
        if self._use_sidecars():
            return SidecarServer("legacy", self._legacy_url, self.leg.get("health", "/"))  # type: ignore[return-value]
        return super().legacy()

    def target(self) -> AppServer:
        if self.mode == "cluster" and self._target_url:
            return SidecarServer("target", self._target_url, self.tgt.get("health", self.leg.get("health", "/")))  # type: ignore[return-value]
        return super().target()

    def down(self) -> None:
        if self._use_sidecars():
            return
        super().down()


def make_k8s_dispatcher(cfg, ws, git) -> K8sJobDispatcher:
    return K8sJobDispatcher(ws, git, cfg)
