"""End-to-end flows: browser journeys replayed against legacy and target with role/label locators (Playwright).

A flow is a list of user steps plus assertions. It creates the data it checks (names carry a per-run suffix), so the same flow can
run on systems with different databases: the local legacy copy, the production legacy app (inside a dedicated test building),
and the rebuilt target. Production runs go through a guard that blocks pages and requests with effects outside the test building.
"""
from __future__ import annotations

import fnmatch
import json
import re
import secrets
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .util import read_yaml

FLOW_DIR = "parity/flows"
FILES_DIR = "parity/files"
ROLES = ("owner", "admin", "tenant", "anonymous")
STEP_KINDS = ("goto", "fill", "select", "check", "uncheck", "click", "upload", "expect_url", "expect_text", "expect_no_text",
              "expect_visible", "expect_hidden", "expect_field", "save_url", "accept_dialog")
LOCATOR_KEYS = ("role", "name", "label", "text", "placeholder", "within")
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@(?!example\.test\b)[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
PHONE = re.compile(r"(?<!\w)\+?\d[\d\s-]{8,}\d(?!\w)")
STEP_TIMEOUT_MS = 10_000


def flow_file(group: str) -> str:
    return f"{FLOW_DIR}/{group}.yaml"


def load_flows(root: Path, group: str) -> list[dict]:
    data = read_yaml(root / flow_file(group), {}) or {}
    return [f for f in data.get("flows") or [] if isinstance(f, dict)]


def load_flow_doc(root: Path, group: str) -> dict:
    return read_yaml(root / flow_file(group), {}) or {}


def redact(text: str) -> str:
    """Mask e-mail addresses and phone numbers that are not obviously synthetic before text is shown to a model."""
    return PHONE.sub("<phone>", EMAIL.sub("<email>", text))


def _paths_of(flow: dict) -> list[str]:
    return [str(s["goto"]) for s in flow.get("steps") or [] if isinstance(s, dict) and "goto" in s]


def blocked_path(path: str, blocked: list[str]) -> str | None:
    p = path.split("?", 1)[0]
    for b in blocked:
        if p == b or p.startswith(b.rstrip("/") + "/") or fnmatch.fnmatch(p, b):
            return b
    return None


def validate_flows(root: Path, group: str, ep_ids: set[str], rule_ids: set[str], known_ids: set[str] | None = None) -> list[str]:
    """`ep_ids`: the group's pages and actions (coverage); `known_ids`: every in-scope entry point (a flow may pass through others)."""
    known = (known_ids or set()) | ep_ids
    doc = read_yaml(root / flow_file(group), None)
    if not isinstance(doc, dict) or not isinstance(doc.get("flows"), list) or not doc["flows"]:
        return [f"{flow_file(group)} must be a mapping with a non-empty `flows` list"]
    errs, ids = [], set()
    for i, fl in enumerate(doc["flows"]):
        where = f"flows[{i}] ({fl.get('id', '?') if isinstance(fl, dict) else '?'})"
        if not isinstance(fl, dict):
            errs.append(f"{where} is not a mapping"); continue
        fid = str(fl.get("id", ""))
        if not fid.startswith(f"FLOW-{group}-"):
            errs.append(f"{where}: id must start with FLOW-{group}-")
        if fid in ids:
            errs.append(f"{where}: duplicate id")
        ids.add(fid)
        if fl.get("role") not in ROLES:
            errs.append(f"{where}: role must be one of {', '.join(ROLES)}")
        for c in fl.get("covers") or []:
            if c not in known:
                errs.append(f"{where}: covers {c!r}, which is not an in-scope entry point id (copy ids exactly from the entry point list)")
        for r in fl.get("rules") or []:
            if r not in rule_ids:
                errs.append(f"{where}: unknown rule id {r}")
        steps = fl.get("steps")
        if not isinstance(steps, list) or not steps:
            errs.append(f"{where}: steps must be a non-empty list"); continue
        if not any(isinstance(s, dict) and any(str(k).startswith("expect") for k in s) for s in steps):
            errs.append(f"{where}: a flow needs at least one expect_* step")
        for j, s in enumerate(steps):
            if not isinstance(s, dict) or len(s) != 1 or next(iter(s)) not in STEP_KINDS:
                errs.append(f"{where} steps[{j}]: each step is a one-key mapping, one of {', '.join(STEP_KINDS)}"); continue
            kind, arg = next(iter(s.items()))
            if kind in ("fill", "select", "check", "uncheck", "click", "upload", "expect_visible", "expect_hidden", "expect_field"):
                if isinstance(arg, str):
                    continue
                extra = sorted(set(arg) - set(LOCATOR_KEYS) - {"value", "option", "file", "exact"}) if isinstance(arg, dict) else []
                if extra:
                    errs.append(f"{where} steps[{j}] {kind}: unknown keys {extra} "
                                "(CSS selectors are not allowed - flows must use what a user sees)")
                elif not isinstance(arg, dict) or not any(k in arg for k in ("role", "label", "text", "placeholder")):
                    errs.append(f"{where} steps[{j}] {kind}: needs a locator (role+name, label, text or placeholder)")
            if kind == "goto" and not str(arg).startswith(("/", "{{")):
                errs.append(f"{where} steps[{j}] goto: use an app-relative path starting with /")
            if kind == "upload" and isinstance(arg, dict) and not (root / FILES_DIR / str(arg.get("file", ""))).is_file():
                errs.append(f"{where} steps[{j}] upload: file {arg.get('file')!r} must exist under {FILES_DIR}/")
    for i, n in enumerate(doc.get("not_testable") or []):
        if not isinstance(n, dict) or set(n) - {"entry_point", "reason"}:
            errs.append(f"not_testable[{i}]: must be a mapping with exactly `entry_point` and `reason`, got {json.dumps(n, default=str)[:120]}")
        elif n.get("entry_point") not in known:
            errs.append(f"not_testable[{i}]: {n.get('entry_point')!r} is not an in-scope entry point id (copy ids exactly from the entry point list)")
        elif not str(n.get("reason") or "").strip():
            errs.append(f"not_testable[{i}] ({n['entry_point']}): `reason` is empty")
    return errs


def coverage(doc: dict, ep_ids: set[str], passing: set[str]) -> list[str]:
    covered = {c for f in doc.get("flows") or [] if isinstance(f, dict) and f.get("id") in passing for c in f.get("covers") or []}
    skipped = {n.get("entry_point") for n in doc.get("not_testable") or [] if isinstance(n, dict)}
    return sorted(ep_ids - covered - skipped)


# ---------------------------------------------------------------------------------------------------------------- sessions
@dataclass
class Target:
    """One system a flow can run against."""
    name: str                                  # legacy-local | legacy-prod | target
    base_url: str
    cookies: dict[str, list[dict]]             # role -> cookies to install (session + building pin)
    building_cookie: tuple[str, str] | None = None  # (cookie, value); with `guard`, flows may not switch away from it
    guard: bool = False                        # production: block pages/requests outside the test building
    blocked: list[str] = field(default_factory=list)
    roles: tuple[str, ...] = ROLES


def mint_session(legacy_dir: Path, secret: str, email: str, name: str, cookie_name: str) -> str:
    """An Auth.js v5 session token (JWE, dir + A256CBC-HS512) made with the app's own library and the local dummy secret."""
    script = ("const { encode } = await import('next-auth/jwt');"
              "const [email, name, secret, salt] = process.argv.slice(1);"
              "process.stdout.write(await encode({ token: { email, name, sub: email }, secret, salt, maxAge: 30 * 86400 }));")
    problem = ""
    for attempt in range(3):
        try:
            r = subprocess.run(["node", "--input-type=module", "-e", script, email, name, secret, cookie_name], cwd=str(legacy_dir),
                               capture_output=True, text=True, timeout=120, shell=False)
        except subprocess.TimeoutExpired:
            problem = "node timed out after 120s"
        else:
            if r.returncode == 0 and r.stdout.strip():
                return r.stdout.strip()
            problem = f"node exited with {r.returncode}: {r.stderr.strip()[:300] or '(no output)'}"
        time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"could not mint a session token for {email}: {problem}")


def cookie(name: str, value: str, base_url: str) -> dict:
    u = urlparse(base_url)
    return {"name": name, "value": value, "domain": u.hostname, "path": "/", "httpOnly": True, "secure": u.scheme == "https", "sameSite": "Lax"}


# ---------------------------------------------------------------------------------------------------------------- runner
class FlowError(Exception):
    pass


def _render(v: Any, vars: dict[str, str]) -> Any:
    if isinstance(v, str):
        return re.sub(r"\{\{(\w+)\}\}", lambda m: vars.get(m.group(1), m.group(0)), v)
    if isinstance(v, dict):
        return {k: _render(x, vars) for k, x in v.items()}
    return v


def _scope(page, name: str, exact: bool):
    """The part of the page a `within` names: a named dialog/form/region/group, else the innermost section/card whose heading
    (or legend) is `name` and that holds controls, else the innermost list item / row / card containing the text."""
    page.get_by_text(name, exact=exact).filter(visible=True).first.wait_for(state="visible")
    for role in ("dialog", "form", "region", "group", "listitem", "row", "article"):
        loc = page.get_by_role(role, name=name, exact=exact)
        if loc.count():
            return loc.first
    title = page.get_by_role("heading", name=name, exact=exact).or_(page.locator("legend", has_text=name))
    controls = page.locator("input, select, textarea, button, a[href]")
    box = page.locator("section, form, fieldset, article, li, tr, div").filter(has=title).filter(has=controls)
    if box.count():
        return box.last
    box = page.locator("li, tr, article, section, fieldset, form").filter(has_text=name)
    if box.count():
        return box.last
    raise FlowError(f"nothing on the page is titled {name!r} (within)")


def _locator(page, arg: Any, visible: bool = True):
    """First matching element a user can see (hidden duplicates, e.g. <option>s of a closed select, are skipped)."""
    if isinstance(arg, str):
        return page.get_by_text(arg, exact=False).filter(visible=True).first
    exact = bool(arg.get("exact", False))
    scope = _scope(page, str(arg["within"]), False) if arg.get("within") else page
    if "role" in arg:
        loc = scope.get_by_role(arg["role"], name=arg.get("name"), exact=exact) if arg.get("name") else scope.get_by_role(arg["role"])
    elif "label" in arg:
        loc = scope.get_by_label(arg["label"], exact=exact)
    elif "placeholder" in arg:
        loc = scope.get_by_placeholder(arg["placeholder"], exact=exact)
    else:
        loc = scope.get_by_text(arg["text"], exact=exact)
    return (loc.filter(visible=True) if visible else loc).first


def _excerpt(page, n: int | None = 2500, part: str = "main") -> str:
    """Redacted accessibility tree of the page's main content (falls back to the body), cut to `n` characters."""
    snap = ""
    for sel in (part, "body"):
        try:
            loc = page.locator(sel)
            if loc.count():
                snap = loc.first.aria_snapshot(timeout=3000)
                break
        except Exception:  # noqa: BLE001
            continue
    if not snap:
        try:
            snap = page.inner_text("body", timeout=3000)
        except Exception:  # noqa: BLE001
            snap = ""
    return redact(snap)[:n] if n else redact(snap)


def run_flow(browser, tgt: Target, flow: dict, root: Path, shots: Path | None = None) -> dict:
    """Replay one flow. Returns {id, ok, step, error, excerpt, violations}."""
    vars = {"run": secrets.token_hex(3)}
    role = flow.get("role", "owner")
    out = {"id": flow["id"], "system": tgt.name, "role": role, "ok": False, "step": None, "error": "", "excerpt": "", "violations": []}
    if role not in tgt.roles:
        out.update(ok=None, error=f"role {role} is not available on {tgt.name}")
        return out
    ctx = browser.new_context(base_url=tgt.base_url, ignore_https_errors=False)
    host = urlparse(tgt.base_url).hostname
    if tgt.guard:
        def guard(route, request):
            u = urlparse(request.url)
            if u.hostname != host:
                if request.method == "GET" and request.resource_type in ("image", "font", "stylesheet"):
                    return route.continue_()
                out["violations"].append(f"{request.method} {u.hostname}{u.path} (other host)")
                return route.abort()
            b = blocked_path(u.path, tgt.blocked)
            if b and (request.method != "GET" or request.resource_type == "document"):
                out["violations"].append(f"{request.method} {u.path} (blocked on production: {b})")
                return route.abort()
            return route.continue_()
        ctx.route("**/*", guard)
    if tgt.cookies.get(role):
        ctx.add_cookies(tgt.cookies[role])
    page = ctx.new_page()
    page.set_default_timeout(STEP_TIMEOUT_MS)
    page.on("dialog", lambda d: d.accept())
    try:
        for i, step in enumerate(flow.get("steps") or []):
            out["step"] = i
            kind, arg = next(iter(step.items()))
            arg = _render(arg, vars)
            if kind == "goto":
                page.goto(str(arg), wait_until="domcontentloaded")
            elif kind == "fill":
                _locator(page, arg).fill(str(arg.get("value", "")))
            elif kind == "select":
                _locator(page, arg).select_option(label=str(arg.get("option", "")))
            elif kind in ("check", "uncheck"):
                getattr(_locator(page, arg), kind)()
            elif kind == "click":
                _locator(page, arg).click()
                page.wait_for_load_state("domcontentloaded")
            elif kind == "upload":
                _locator(page, arg, visible=False).set_input_files(str(root / FILES_DIR / arg["file"]))
            elif kind == "expect_url":
                pat = str(arg)
                page.wait_for_url(lambda u: fnmatch.fnmatch(urlparse(u).path, pat.split("?")[0]), timeout=STEP_TIMEOUT_MS)
            elif kind == "expect_text":
                page.get_by_text(str(arg), exact=False).filter(visible=True).first.wait_for(state="visible")
            elif kind == "expect_no_text":
                page.wait_for_load_state("domcontentloaded")
                try:
                    page.get_by_text(str(arg), exact=False).filter(visible=True).first.wait_for(state="hidden")
                except Exception:  # noqa: BLE001
                    raise FlowError(f"text {arg!r} is still visible after {STEP_TIMEOUT_MS // 1000}s but should not be") from None
            elif kind == "expect_visible":
                _locator(page, arg).wait_for(state="visible")
            elif kind == "expect_hidden":
                _locator(page, arg, visible=False).wait_for(state="hidden")
            elif kind == "expect_field":
                loc, want = _locator(page, arg), str(arg.get("value", ""))
                got = loc.input_value()
                if got != want and loc.evaluate("e => e.tagName") == "SELECT":  # a user sees the selected option's text
                    got = loc.evaluate("e => (e.selectedOptions[0] && e.selectedOptions[0].textContent || '').trim()")
                if got != want:
                    raise FlowError(f"field {arg.get('label') or arg.get('name')!r} has {got!r}, expected {arg.get('value')!r}")
            elif kind == "save_url":
                vars[str(arg)] = urlparse(page.url).path
            elif kind == "accept_dialog":
                pass  # dialogs are always accepted
            if tgt.guard and tgt.building_cookie:
                name, want = tgt.building_cookie
                have = next((c["value"] for c in ctx.cookies() if c["name"] == name), want)
                if have != want:
                    out["violations"].append(f"the selected building changed to {have} (pinned to the test building)")
                    ctx.add_cookies([cookie(name, want, tgt.base_url)])
            if out["violations"]:
                raise FlowError("production guard: " + "; ".join(out["violations"]))
        out["ok"] = True
        out["step"] = None
    except Exception as exc:  # noqa: BLE001 - every failure is reported to the author/builder
        msg = str(exc).split("\n")[0]
        out["error"] = redact(f"{type(exc).__name__}: {msg}")[:400]
        out["excerpt"] = _excerpt(page)
        if shots is not None:
            shots.mkdir(parents=True, exist_ok=True)
            full = shots / f"{flow['id']}.page.txt"
            full.write_text(f"URL: {urlparse(page.url).path}\nFailed step {out['step']}: {out['error']}\n\n{_excerpt(page, 60_000, 'body')}\n",
                            encoding="utf-8")
            try:
                out["page_file"] = full.relative_to(root).as_posix()
            except ValueError:
                out["page_file"] = str(full)
            try:
                page.screenshot(path=str(shots / f"{flow['id']}.png"), full_page=True)
            except Exception:  # noqa: BLE001
                pass
    finally:
        ctx.close()
    return out


def run_flows(tgt: Target, flows: list[dict], root: Path, shots: Path | None = None) -> list[dict]:
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            return [run_flow(browser, tgt, f, root, shots) for f in flows]
        finally:
            browser.close()


def describe_failure(r: dict, flow: dict) -> str:
    steps = flow.get("steps") or []
    at = f"step {r['step'] + 1} `{json.dumps(steps[r['step']])}`" if r.get("step") is not None and r["step"] < len(steps) else "setup"
    return f"{r['id']} ({r['role']}) failed on {r['system']} at {at}: {r['error']}"
