"""Deterministic harvest for Java Struts 1/2 + JSP + simple JDBC/Hibernate entities."""
from __future__ import annotations

import re
from typing import Any
from xml.etree import ElementTree

from .common import empty_ep, line_of

ACTION_CLASS = re.compile(r"\bclass\s+(\w+)\s+extends\s+(?:Action|DispatchAction|MappingDispatchAction|ActionSupport)\b")
STRUTS2_ACTION = re.compile(r"@Action\s*\(\s*(?:value\s*=\s*)?[\"']([^\"']+)[\"']")
SQL_TABLE = re.compile(r"\b(?:FROM|INTO|UPDATE|JOIN)\s+([A-Za-z_][\w\.]*)", re.I)
ENTITY_ANN = re.compile(r"@Entity\b")
TABLE_ANN = re.compile(r"@Table\s*\(\s*name\s*=\s*[\"']([^\"']+)[\"']")
CLASS_NAME = re.compile(r"\bclass\s+(\w+)")
ROLE = re.compile(r"(?:isUserInRole|hasRole|checkRole)\s*\(\s*[\"']([^\"']+)[\"']")
REQUEST_ROLE = re.compile(r"<auth-constraint>.*?<role-name>\s*([^<]+)\s*</role-name>", re.S)


def _xml(text: str):
    try:
        return ElementTree.fromstring(text)
    except ElementTree.ParseError:
        return None


def _jsp_path(files: dict[str, str], fpath: str) -> str:
    cand = fpath.lstrip("/")
    if cand in files:
        return cand
    for p in files:
        if p.endswith("/" + cand) or p.endswith(cand):
            return p
    return cand


FIELD = re.compile(r"^\s*(?:private|protected|public)\s+([\w.<>,\s]+?)\s+(\w+)\s*[;=]", re.M)


def harvest_struts(repo: str, files: dict[str, str]) -> dict[str, Any]:
    eps: list[dict] = []
    guards: list[dict] = []
    entities: list[dict] = []
    file_info: dict[str, dict] = {}
    guard_defs: dict[str, str] = {}

    for path, text in files.items():
        file_info[path] = {"path": path, "lines": text.count("\n") + 1, "is_test": "/test/" in path.replace("\\", "/").lower(),
                           "imports": [], "models_read": [], "models_write": [], "raw_sql": bool(SQL_TABLE.search(text)),
                           "guards": ROLE.findall(text)}

    # Struts 1: struts-config.xml actions
    for path, text in files.items():
        if not path.endswith("struts-config.xml") and "struts-config" not in path:
            if not path.endswith(".xml") or "<struts-config" not in text:
                continue
        root = _xml(text)
        if root is None:
            continue
        for action in root.iter("action"):
            route = action.get("path") or ""
            cls = action.get("type") or ""
            jsp = action.get("forward") or ""
            start = 1
            ep = empty_ep(f"EP-{repo}:struts:{route or cls}", "http_endpoint", path, start, start + 1,
                          route=route if route.startswith("/") else f"/{route}", method="POST",
                          function=cls, form=action.get("name"))
            if jsp:
                ep["kind"] = "ui_route"
            roles = ROLE.findall(text)
            ep["guards_direct"] = roles
            eps.append(ep)
            for fwd in action.findall("forward"):
                fpath = fwd.get("path") or ""
                if fpath.endswith((".jsp", ".html")):
                    loc = _jsp_path(files, fpath)
                    eps.append(empty_ep(f"EP-{repo}:jsp:{fpath}", "ui_route", loc, 1, 1, route=fpath if fpath.startswith("/") else "/" + fpath))

    # Struts 2: struts.xml package/action
    for path, text in files.items():
        if not (path.endswith("struts.xml") or "<struts>" in text[:400]):
            continue
        root = _xml(text)
        if root is None:
            continue
        for pkg in root.iter("package"):
            ns = (pkg.get("namespace") or "").rstrip("/")
            for action in pkg.findall("action"):
                name = action.get("name") or ""
                cls = action.get("class") or ""
                route = f"{ns}/{name}".replace("//", "/")
                if not route.startswith("/"):
                    route = "/" + route
                ep = empty_ep(f"EP-{repo}:struts2:{route}", "http_endpoint", path, 1, 1,
                              route=route, method="GET", function=cls)
                eps.append(ep)
                for result in action.findall("result"):
                    jsp = (result.text or "").strip()
                    if jsp.endswith((".jsp", ".html")):
                        loc = _jsp_path(files, jsp)
                        eps.append(empty_ep(f"EP-{repo}:jsp:{jsp}", "ui_route", loc, 1, 1,
                                            route=jsp if jsp.startswith("/") else "/" + jsp))

    # web.xml servlet / filter security
    for path, text in files.items():
        if not path.endswith("web.xml"):
            continue
        for role in REQUEST_ROLE.findall(text):
            guard_defs[role.strip()] = path
        root = _xml(text)
        if root is None:
            continue
        for servlet in root.iter("servlet"):
            name = (servlet.findtext("servlet-name") or "").strip()
            cls = (servlet.findtext("servlet-class") or "").strip()
            if "ActionServlet" in cls or name:
                mapping = None
                for m in root.iter("servlet-mapping"):
                    if (m.findtext("servlet-name") or "").strip() == name:
                        mapping = (m.findtext("url-pattern") or "").strip()
                if mapping:
                    eps.append(empty_ep(f"EP-{repo}:servlet:{mapping}", "http_endpoint", path, 1, 1,
                                        route=mapping, method="*", function=cls or name))

    # Action classes and annotated Struts 2 actions
    for path, text in files.items():
        if not path.endswith(".java"):
            continue
        m = ACTION_CLASS.search(text)
        if m:
            route = "/" + m.group(1).replace("Action", "").lower()
            start = line_of(text, m.start())
            ep = empty_ep(f"EP-{repo}:action:{m.group(1)}", "server_action", path, start, start + 20,
                          function=m.group(1), route=route, method="POST")
            ep["guards_direct"] = ROLE.findall(text)
            tables = sorted({t.split(".")[-1] for t in SQL_TABLE.findall(text)})
            ep["models_direct"] = {"read": tables, "write": tables}
            ep["slice_models"] = {"read": tables, "write": tables}
            ep["raw_sql"] = bool(tables)
            eps.append(ep)
        for m in STRUTS2_ACTION.finditer(text):
            route = m.group(1) if m.group(1).startswith("/") else "/" + m.group(1)
            start = line_of(text, m.start())
            eps.append(empty_ep(f"EP-{repo}:struts2:{route}", "http_endpoint", path, start, start + 5,
                                route=route, method="GET"))
        if ENTITY_ANN.search(text):
            cname = CLASS_NAME.search(text)
            table = TABLE_ANN.search(text)
            name = cname.group(1) if cname else Path_stem(path)
            start = line_of(text, cname.start()) if cname else 1
            end = max(start, text.count("\n"))
            fields = [{"name": n, "type": t.strip(), "list": False, "optional": True, "attributes": "", "line": line_of(text, m.start())}
                      for m in FIELD.finditer(text) for t, n in [m.groups()]]
            entities.append({"id": f"ENT-{name}", "name": name, "table": table.group(1) if table else name.lower(),
                             "fields": fields, "relations": [], "block_attributes": [], "enums": [],
                             "evidence": f"EVD-{repo}:{path}:{start}-{min(max(end, start), start + 40)}", "file": path})
        for role in ROLE.findall(text):
            guard_defs.setdefault(role, path)

    # JSP screens not already reached from forwards
    seen_jsp = {e.get("file") for e in eps if e["kind"] == "ui_route"} | {e.get("route") for e in eps if e["kind"] == "ui_route"}
    for path in files:
        if path.endswith((".jsp", ".jspx")) and path not in seen_jsp and f"/{path}" not in seen_jsp:
            eps.append(empty_ep(f"EP-{repo}:jsp:{path}", "ui_route", path, 1, files[path].count("\n") + 1, route="/" + path))

    # de-dupe by id
    uniq = {}
    for ep in eps:
        uniq[ep["id"]] = ep
    guards = [{"name": n, "defined_in": f} for n, f in sorted(guard_defs.items())]
    return {"entry_points": list(uniq.values()), "guards": guards, "entities": entities, "files": file_info,
            "tested_by": {}, "frameworks": ["Java Struts"]}


def Path_stem(path: str) -> str:
    return path.rsplit("/", 1)[-1].removesuffix(".java")
