"""P2e - End-to-end flows: browser journeys per group, validated against legacy (local copy and production test building)."""
from __future__ import annotations

import base64
import os
import time
from pathlib import Path

from ..critique import CritiqueLoop
from ..e2e import (FILES_DIR, Target, blocked_path, cookie, coverage, describe_failure, flow_file, load_flow_doc, load_flows,
                   mint_session, run_flows, validate_flows, _paths_of)
from ..engine import AgentSpec, Engine
from ..env import ParityLab, make_lab
from ..parity import call
from ..prompts import flows_task
from ..util import read_json, truncate, write_json
from .common import P2E, features_for, flow_endpoints, load_eps, repo_ids, slice_groups
from .p1b import endpoint_lines
from .p2 import all_rule_ids, ensure_legacy

CHECK_LOCK = "test-database"  # backend lock: checks share the test database (reset before and after) - one at a time
_TOKENS: dict[tuple[str, str], str] = {}
_TINY_PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
_TINY_PDF = (b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj 2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj "
             b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 200]>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n")


def ensure_files(eng: Engine) -> list[str]:
    d = eng.ws.root / FILES_DIR
    d.mkdir(parents=True, exist_ok=True)
    for name, data in (("sample.png", _TINY_PNG), ("sample.pdf", _TINY_PDF)):
        if not (d / name).exists():
            (d / name).write_bytes(data)
    return sorted(p.name for p in d.iterdir() if p.is_file())


def local_system(eng: Engine, env: ParityLab, name: str, base: str) -> Target:
    cfg = eng.cfg.get("e2e", {}) or {}
    sess = cfg.get("sessions") or {}
    cname = sess.get("cookie", "authjs.session-token")
    bname = cfg.get("building_cookie")
    secret = str((env.leg.get("env") or {}).get("AUTH_SECRET", ""))
    cookies: dict[str, list[dict]] = {"anonymous": []}
    pin = None
    for role in ("owner", "admin", "tenant"):
        u = sess.get(role)
        if not u:
            continue
        key = (u["email"], cname)
        if key not in _TOKENS:
            _TOKENS[key] = mint_session(env.legacy_dir, secret, u["email"], u.get("name", u["email"]), cname)
        cs = [cookie(cname, _TOKENS[key], base)]
        if role == "owner" and bname and u.get("building"):
            cs.append(cookie(bname, u["building"], base))
            pin = (bname, u["building"])
        cookies[role] = cs
    return Target(name, base, cookies, pin, roles=tuple(cookies))


def prod_building_file(eng: Engine) -> Path:
    return eng.ws.lmk / "e2e-prod.json"


def prod_session(eng: Engine) -> tuple[str, str, str]:
    """(url, cookie name, token) of the production owner session; the token file lives outside the workspace."""
    prod = eng.cfg.get("e2e.production", {}) or {}
    f = Path(os.path.expanduser(str(prod.get("session_file", ""))))
    if not f.is_file():
        raise RuntimeError(f"production session file {f} is missing (copy the session cookie value of a signed-in owner into it)")
    return str(prod["url"]).rstrip("/"), prod.get("cookie", "__Secure-authjs.session-token"), f.read_text(encoding="utf-8").strip()


def prod_setup(eng: Engine, echo=print) -> str:
    """Check the production session and make sure the test building exists; records and returns its id."""
    from playwright.sync_api import sync_playwright
    prod = eng.cfg.get("e2e.production", {}) or {}
    name = (prod.get("test_building") or {}).get("name", "LMK Test Building")
    url, cname, token = prod_session(eng)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(base_url=url)
        ctx.add_cookies([cookie(cname, token, url)])
        page = ctx.new_page()
        page.goto("/", wait_until="domcontentloaded")
        if "/login" in page.url or "/register" in page.url:
            raise RuntimeError(f"the production session is not signed in as an admin (landed on {page.url.split('?')[0]})")
        opt = page.locator("select option", has_text=name)
        if not opt.count():
            echo(f"creating building '{name}' on production")
            page.goto("/settings", wait_until="domcontentloaded")
            page.get_by_placeholder("Building name").fill(name)
            page.get_by_role("button", name="Add building").click()
            page.wait_for_timeout(3000)
            page.goto("/", wait_until="domcontentloaded")
            opt = page.locator("select option", has_text=name)
        if not opt.count():
            raise RuntimeError(f"building '{name}' was not found after creating it")
        bid = opt.first.get_attribute("value")
        browser.close()
    write_json(prod_building_file(eng), {"name": name, "id": bid})
    return bid


_PROD_SKIP_NOTED: set[str] = set()


def prod_system(eng: Engine) -> Target | None:
    """The production test building as a flow target; None while no production session has been provided."""
    prod = eng.cfg.get("e2e.production", {}) or {}
    if not prod.get("url"):
        return None
    try:
        url, cname, token = prod_session(eng)
    except RuntimeError as exc:
        if str(eng.ws.root) not in _PROD_SKIP_NOTED:
            _PROD_SKIP_NOTED.add(str(eng.ws.root))
            eng.ledger.emit("decision", summary=f"production flows skipped for now: {exc}; they run as soon as the file exists")
        return None
    with eng.backend.lock("production-setup"):
        bid = (prod.get("test_building") or {}).get("id") or (read_json(prod_building_file(eng), {}) or {}).get("id")
        if not bid:
            bid = prod_setup(eng, echo=lambda *_: None)
            eng.ledger.emit("decision", summary=f"production test building ready (id {bid}); owner flows are pinned to it")
    bname = eng.cfg.get("e2e.building_cookie")
    cookies = {"owner": [cookie(cname, token, url), cookie(bname, bid, url)], "anonymous": []}
    return Target("legacy-prod", url, cookies, (bname, bid), guard=True, blocked=list(prod.get("blocked") or []),
                  roles=tuple(prod.get("roles") or ("owner", "anonymous")))


def legacy_systems(eng: Engine, env: ParityLab) -> dict[str, Target]:
    out = {"legacy-local": local_system(eng, env, "legacy-local", env.legacy().base_url)}
    p = prod_system(eng)
    if p:
        out["legacy-prod"] = p
    return out


def prod_eligible(flow: dict, prod: Target | None) -> bool:
    return bool(prod) and flow.get("role") in prod.roles and not any(blocked_path(p, prod.blocked) for p in _paths_of(flow))


def fresh_db(eng: Engine, env: ParityLab) -> None:
    """Restore the seeded dataset (flows write to it; API oracles assume it) and wait until the servers answer again."""
    env.db.reset()
    for srv in (env.legacy(), env.target()):
        if srv.healthy():
            for _ in range(10):
                if call(srv.base_url, {"request": {"method": "GET", "path": srv.health, "auth": "none"}}, {})["status"] not in (0, 500, 502, 503):
                    break
                time.sleep(1)


def check_legacy(eng: Engine, env: ParityLab, group: str, ep_ids: set[str]) -> tuple[list[dict], dict]:
    """Run the group's flows on every applicable legacy system. Returns (findings, results)."""
    flows = load_flows(eng.ws.root, group)
    doc = load_flow_doc(eng.ws.root, group)
    by_id = {f["id"]: f for f in flows}
    with eng.backend.lock(CHECK_LOCK):
        ensure_legacy(eng, env)
        systems = legacy_systems(eng, env)
        prod = systems.get("legacy-prod")
        fresh_db(eng, env)
        try:
            shots = eng.ws.root / "parity" / "results" / "screenshots" / group
            runs = run_flows(systems["legacy-local"], flows, eng.ws.root, shots / "legacy-local")
            runs += run_flows(systems["legacy-local"], flows, eng.ws.root, shots / "legacy-local")
            eligible = [f for f in flows if prod_eligible(f, prod)]
            if eligible:
                runs += run_flows(prod, eligible, eng.ws.root, shots / "legacy-prod")
        finally:
            fresh_db(eng, env)
    findings, failed = [], set()
    for r in runs:
        if r["ok"] is None:
            continue
        if r["violations"]:
            failed.add(r["id"])
            findings.append({"criterion": "E5", "target": [r["id"]], "statement": f"{r['id']} triggered the production guard: {'; '.join(r['violations'])[:300]}",
                             "evidence": [{"ref": "check:prod-guard", "summary": "; ".join(r["violations"])[:200]}],
                             "suggested_fix": "Keep production flows inside the test building; flows needing blocked pages run on the local copy only."})
        elif not r["ok"]:
            failed.add(r["id"])
            findings.append({"criterion": "E4", "target": [r["id"]], "statement": describe_failure(r, by_id[r["id"]]),
                             "evidence": [{"ref": f"check:flow-run {r['system']}", "summary": truncate("Main content at failure (accessibility tree): " + r["excerpt"], 1500)}]
                             + ([{"ref": r["page_file"], "summary": "full accessibility tree of the page at failure (read it for exact roles, names and labels)"}]
                                if r.get("page_file") else []),
                             "suggested_fix": "Read the full page tree in the evidence file and the component source for the exact role/name/label "
                                              "(a field without an associated <label> needs `placeholder` or role textbox + name; a plain section "
                                              "is addressed with `within: <its heading>`), or fix the expectation."})
    passing = {f["id"] for f in flows} - failed
    for ep in coverage(doc, ep_ids, passing):
        findings.append({"criterion": "E1", "target": [ep], "statement": f"{ep} is not exercised by a passing flow and not listed under not_testable.",
                         "evidence": [{"ref": "check:flow-coverage", "summary": f"{len(passing)} passing flow(s)"}],
                         "suggested_fix": "Add a flow that opens the page / triggers the action (list it in `covers`), or explain under not_testable."})
    results = {"group": group, "flows": len(flows), "passing": sorted(passing), "prod_flows": len([f for f in flows if prod_eligible(f, prod)]),
               "runs": [{k: v for k, v in r.items() if k != "excerpt"} for r in runs]}
    write_json(eng.ws.root / f"parity/results/flows-legacy-{group}.json", results)
    # dedupe: the two local runs report the same failure twice
    seen, unique = set(), []
    for f in findings:
        key = (f["criterion"], tuple(f["target"]))
        if key not in seen:
            seen.add(key)
            unique.append(f)
    return unique, results


def roles_text(eng: Engine) -> str:
    sess = eng.cfg.get("e2e.sessions", {}) or {}
    lines = []
    for role in ("owner", "admin", "tenant"):
        u = sess.get(role)
        if u:
            lines.append(f"\n  - `{role}`: {u.get('describes', u['email'])}")
    lines.append("\n  - `anonymous`: not signed in")
    return "".join(lines)


def prod_note(eng: Engine) -> str:
    prod = eng.cfg.get("e2e.production", {}) or {}
    if not prod.get("url"):
        return ""
    return ("- **Owner flows also run against the production app**, inside an otherwise empty test building "
            f"('{(prod.get('test_building') or {}).get('name', 'test building')}'): they must not rely on any existing room, tenant or invoice. "
            f"These paths are blocked on production (flows that open them run on the local copy only): {', '.join(prod.get('blocked') or [])}.")


def run_group(eng: Engine, env: ParityLab, group: str, eps: list[dict]) -> None:
    if eng.state.unit(P2E, group).get("status") == "done":
        return
    feps = flow_endpoints(eps)
    if not feps:
        eng.unit_done(P2E, group, flows=0, summary="no pages or server actions in this group")
        return
    eng.unit_started(P2E, group)
    ep_ids = {e["id"] for e in feps}
    rule_ids = all_rule_ids(eng)
    files = ensure_files(eng)
    feats = [f"model/features/{f['id']}.yaml" for f in features_for(eng, ep_ids)]
    out = flow_file(group)
    known = {e["id"] for e in load_eps(eng.ws, repo_ids(eng))}
    validate = lambda: validate_flows(eng.ws.root, group, ep_ids, rule_ids, known)  # noqa: E731
    if not (eng.ws.root / out).exists() or validate():
        res = eng.run_agent(AgentSpec(role="e2e-author", kind="producer", phase=P2E, unit=group, outputs=[out], validate=validate,
                                      prompt=flows_task(group, endpoint_lines(feps), feats, out, roles_text(eng), prod_note(eng), files)))
        if not res.ok:
            eng.state.set_unit(P2E, group, "failed", error="; ".join(res.errors)[:300])
            raise RuntimeError(f"e2e author failed for {group}: {'; '.join(res.errors)[:200]}")
    state: dict = {}

    def det() -> list[dict]:
        if validate():
            return []
        findings, state["results"] = check_legacy(eng, env, group, ep_ids)
        return findings

    loop = CritiqueLoop(eng, P2E, "P2e-flows", group, [out], "e2e-author", ["E1", "E2", "E3", "E4", "E5", "E6"],
                        det_check=det, validate_artifact=validate,
                        extra_context=(f"\nLatest legacy runs: `parity/results/flows-legacy-{group}.json`. Entry points of this group:\n{endpoint_lines(feps)}\n"
                                       f"Signed-in roles:{roles_text(eng)}\n{prod_note(eng)}\n"
                                       "Scope limits (do not raise findings about them): flows are browser journeys only; e-mail, WhatsApp and "
                                       "other external deliveries cannot be observed; rate limits are out of scope.\n"))
    r = loop.run()
    res = state.get("results") or {}
    eng.unit_done(P2E, group, critique=r.status, rounds=r.rounds, open_findings=len(r.open_findings), flows=res.get("flows", 0),
                  passing=len(res.get("passing", [])), prod_flows=res.get("prod_flows", 0),
                  summary=f"{len(res.get('passing', []))}/{res.get('flows', 0)} flows pass on legacy ({res.get('prod_flows', 0)} also on production); "
                          f"critique {r.status} after {r.rounds} round(s)")


def run(eng: Engine) -> None:
    env = make_lab(eng)
    ensure_legacy(eng, env)
    groups = slice_groups(eng)
    results = eng.parallel(list(groups.items()), lambda kv: run_group(eng, env, kv[0], kv[1]))
    failed = [(g, exc) for (g, _), _, exc in results if exc]
    if failed:
        raise RuntimeError("; ".join(f"{g}: {exc}" for g, exc in failed)[:400])
    eng.checkpoint("P2e end-to-end flows validated against legacy")
