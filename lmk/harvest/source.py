"""Read-only source snapshot with secret filtering and redaction (docs/01 §8, llm_data_policy).

The live repository is never written to. We copy a pinned view (committed HEAD by default) into the workspace,
leave secret-bearing files out, and redact secret-looking strings in everything that is copied. Agents only ever
read the snapshot.
"""
from __future__ import annotations

import fnmatch
import hashlib
import io
import re
import subprocess
import tarfile
from pathlib import Path
from typing import Any

from ..util import no_console_kwargs

SECRET_FILE_RE = re.compile(
    r"(^|/)(\.env(\..*)?|.*\.(pem|key|p12|pfx|jks|keystore|kdbx)|id_(rsa|dsa|ecdsa|ed25519).*|"
    r".*(credentials|service[-_]?account|secrets?)\.(json|ya?ml|toml)|\.npmrc|\.netrc|\.pgpass)$", re.I)
ENV_SAFE = {".env.example", ".env.sample", ".env.template", ".env.dist", ".env.defaults"}
EXCLUDE_DIRS = {"node_modules", ".next", ".git", "coverage", "dist", "build", ".turbo", ".vercel", "__pycache__",
                ".venv", "venv", ".idea", ".vscode", ".gradle", "target", "obj", ".cache", ".nyc_output", "out"}
BINARY_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".bmp", ".woff", ".woff2", ".ttf", ".eot", ".otf",
              ".pdf", ".zip", ".gz", ".tgz", ".7z", ".rar", ".mp4", ".mov", ".mp3", ".wav", ".exe", ".dll", ".so",
              ".dylib", ".class", ".jar", ".mdb", ".accdb", ".frx", ".ocx", ".bin", ".sqlite", ".db"}
LOCKFILES = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "Cargo.lock", "composer.lock", "Gemfile.lock"}
GENERATED_SUFFIX = (".tsbuildinfo", ".min.js", ".min.css", ".map")
MAX_BYTES = 400_000

LANG = {".ts": "typescript", ".tsx": "typescript", ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript",
        ".cjs": "javascript", ".json": "json", ".md": "markdown", ".sql": "sql", ".prisma": "prisma", ".css": "css",
        ".html": "html", ".jsp": "jsp", ".jspx": "jsp", ".yml": "yaml", ".yaml": "yaml", ".toml": "toml", ".xml": "xml",
        ".properties": "properties", ".py": "python",
        ".java": "java", ".cs": "csharp", ".vb": "vb", ".frm": "vb6", ".bas": "vb6", ".cls": "vb6", ".vbp": "vb6",
        ".php": "php", ".rb": "ruby", ".go": "go", ".sh": "shell", ".ps1": "powershell", ".txt": "text"}

REDACTIONS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S), "[REDACTED:private-key]"),
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), "[REDACTED:aws-key]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b"), "[REDACTED:github-token]"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"), "[REDACTED:api-key]"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"), "[REDACTED:google-api-key]"),
    (re.compile(r"\bGOCSPX-[A-Za-z0-9_-]{20,}\b"), "[REDACTED:google-oauth-secret]"),
    (re.compile(r"(?i)\b((?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis|amqp)://)[^:\s/@'\"]+:[^@\s'\"]+@"), r"\1[REDACTED:credentials]@"),
    (re.compile(r"(?im)^(\s*(?:export\s+)?[A-Z0-9_]*(?:SECRET|TOKEN|PASSWORD|PRIVATE_KEY|API_KEY)[A-Z0-9_]*\s*=\s*)"
                r"(?![\"']?\s*$)(?![\"']?(?:example|changeme|your[-_a-z]*|<|xxx|\.\.\.))[^\s#]+"), r"\1[REDACTED:secret]"),
]


def git(repo: Path, *args: str, binary: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=not binary,
                          encoding=None if binary else "utf-8", errors=None if binary else "replace", **no_console_kwargs())


def is_git_repo(repo: Path) -> bool:
    r = git(repo, "rev-parse", "--is-inside-work-tree")
    return r.returncode == 0 and r.stdout.strip() == "true"


def redact(text: str) -> tuple[str, int]:
    count = 0
    for pat, repl in REDACTIONS:
        text, n = pat.subn(repl, text)
        count += n
    return text, count


def exclusion_reason(path: str, size: int, extra_globs: list[str]) -> str | None:
    p = path.replace("\\", "/")
    parts = p.split("/")
    name = parts[-1]
    if any(part in EXCLUDE_DIRS for part in parts[:-1]):
        return "excluded-dir"
    if name in ENV_SAFE:
        pass
    elif SECRET_FILE_RE.search(p):
        return "secret-file"
    if name in LOCKFILES:
        return "lockfile"
    if name.endswith(GENERATED_SUFFIX):
        return "generated"
    if Path(name).suffix.lower() in BINARY_EXT:
        return "binary"
    if size > MAX_BYTES:
        return "too-large"
    for g in extra_globs:
        if fnmatch.fnmatch(p, g) or fnmatch.fnmatch(name, g):
            return "scope-exclude"
    return None


def _iter_head(repo: Path, rev: str = "HEAD"):
    proc = subprocess.Popen(["git", "-C", str(repo), "archive", "--format=tar", rev],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, **no_console_kwargs())
    assert proc.stdout is not None
    try:
        with tarfile.open(fileobj=proc.stdout, mode="r|") as tar:
            for m in tar:
                if m.isfile():
                    f = tar.extractfile(m)
                    yield m.name, (f.read() if f else b"")
    except tarfile.ReadError as exc:
        err = proc.stderr.read().decode("utf-8", "replace").strip() if proc.stderr else ""
        raise RuntimeError(f"`git archive HEAD` produced no data for {repo}: {err or exc}") from exc
    err = proc.stderr.read().decode("utf-8", "replace") if proc.stderr else ""
    rc = proc.wait()
    proc.stdout.close()
    if proc.stderr:
        proc.stderr.close()
    if rc != 0:
        raise RuntimeError(f"git archive failed: {err.strip()}")


def _iter_worktree(repo: Path, tracked_only_git: bool):
    if is_git_repo(repo):
        r = git(repo, "ls-files", "--cached", "--others", "--exclude-standard", "-z")
        names = [n for n in r.stdout.split("\0") if n]
    else:
        names = [p.relative_to(repo).as_posix() for p in repo.rglob("*") if p.is_file()]
    for n in names:
        f = repo / n
        try:
            if f.is_file():
                yield n, f.read_bytes()
        except OSError:
            continue


def snapshot_repo(repo_cfg: dict, dest: Path, mode: str = "head", extra_excludes: list[str] | None = None) -> dict[str, Any]:
    """Copy a filtered, redacted, pinned view of the repo into `dest`. Returns a manifest dict."""
    repo = Path(repo_cfg["path"]).expanduser().resolve()
    if not repo.is_dir():
        raise FileNotFoundError(f"repo path does not exist: {repo}")
    repo_id = repo_cfg["id"]
    extra = list(extra_excludes or [])
    gitrepo = is_git_repo(repo)
    manifest: dict[str, Any] = {"repo_id": repo_id, "path": str(repo), "git": gitrepo, "mode": mode, "files": [],
                                "excluded": [], "dirty": [], "untracked": []}
    if gitrepo:
        manifest["commit"] = git(repo, "rev-parse", "HEAD").stdout.strip()
        manifest["branch"] = git(repo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
        manifest["commit_subject"] = git(repo, "log", "-1", "--format=%s").stdout.strip()
        manifest["committed_at"] = git(repo, "log", "-1", "--format=%cI").stdout.strip()
        for line in git(repo, "status", "--porcelain=v1", "-uall").stdout.splitlines():
            code, path = line[:2], line[3:].strip().strip('"')
            (manifest["untracked"] if code == "??" else manifest["dirty"]).append(path)
        source_iter = _iter_head(repo) if mode == "head" else _iter_worktree(repo, True)
    else:
        manifest["mode"] = "directory"
        source_iter = _iter_worktree(repo, False)

    if dest.exists():
        for old in sorted(dest.rglob("*"), reverse=True):
            if old.is_file():
                old.unlink()
    dest.mkdir(parents=True, exist_ok=True)

    for name, data in source_iter:
        name = name.replace("\\", "/")
        reason = exclusion_reason(name, len(data), extra)
        if reason:
            manifest["excluded"].append({"path": name, "reason": reason})
            continue
        if b"\0" in data[:4096]:
            manifest["excluded"].append({"path": name, "reason": "binary"})
            continue
        text = data.decode("utf-8", errors="replace")
        text, n_red = redact(text)
        out = dest / name
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8", newline="\n")
        manifest["files"].append({
            "path": name, "bytes": len(text.encode("utf-8")), "lines": text.count("\n") + (0 if text.endswith("\n") or not text else 1),
            "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(), "language": LANG.get(Path(name).suffix.lower(), "other"),
            "redactions": n_red,
        })
    manifest["files"].sort(key=lambda f: f["path"])
    manifest["excluded"].sort(key=lambda f: f["path"])
    manifest["totals"] = {
        "files": len(manifest["files"]), "lines": sum(f["lines"] for f in manifest["files"]),
        "excluded": len(manifest["excluded"]), "redactions": sum(f["redactions"] for f in manifest["files"]),
    }
    return manifest


def estate_sizing_markdown(manifests: list[dict]) -> str:
    out = ["# Estate sizing", ""]
    for m in manifests:
        out += [f"## {m['repo_id']}", ""]
        if m.get("commit"):
            out += [f"- Commit: `{m['commit'][:12]}` on `{m.get('branch')}` - {m.get('commit_subject', '')}",
                    f"- Snapshot mode: **{m['mode']}**"]
        else:
            out += [f"- Snapshot mode: **{m['mode']}** (not a git repository)"]
        t = m["totals"]
        out += [f"- Files read: **{t['files']}** ({t['lines']:,} lines) - excluded: {t['excluded']} - secret redactions: {t['redactions']}", ""]
        langs: dict[str, list[int]] = {}
        for f in m["files"]:
            langs.setdefault(f["language"], [0, 0])
            langs[f["language"]][0] += 1
            langs[f["language"]][1] += f["lines"]
        out += ["| Language | Files | Lines |", "|---|---:|---:|"]
        for lang, (n, lines) in sorted(langs.items(), key=lambda kv: -kv[1][1]):
            out.append(f"| {lang} | {n} | {lines:,} |")
        reasons: dict[str, int] = {}
        for e in m["excluded"]:
            reasons[e["reason"]] = reasons.get(e["reason"], 0) + 1
        if reasons:
            out += ["", "Excluded: " + ", ".join(f"{k} x{v}" for k, v in sorted(reasons.items()))]
        if m["dirty"] or m["untracked"]:
            out += ["", f"> **Uncommitted work exists** ({len(m['dirty'])} modified, {len(m['untracked'])} untracked files). "
                    f"In `{m['mode']}` mode these were {'NOT ' if m['mode'] == 'head' else ''}included. "
                    "They are listed in `evidence/reports/source-manifest-" + m["repo_id"] + ".json`."]
        out.append("")
    return "\n".join(out)
