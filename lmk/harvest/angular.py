"""Deterministic harvest for AngularJS and Angular 2+ apps: routes, components, HTTP calls."""
from __future__ import annotations

import re
from typing import Any

from .common import empty_ep, line_of

NG_MODULE = re.compile(r"angular\.module\s*\(\s*['\"]([^'\"]+)['\"]")
WHEN = re.compile(r"""\.(?:when|state)\(\s*['\"]([^'\"]+)['\"]""")
ROUTE_PATH = re.compile(r"""path\s*:\s*['\"]([^'\"]*)['\"]""")
COMPONENT = re.compile(r"""(?:component\s*:\s*(\w+)|controller\s*:\s*['\"]?(\w+)|templateUrl\s*:\s*['\"]([^'\"]+)['\"])""")
HTTP_CALL = re.compile(r"""\.(?:get|post|put|patch|delete)\s*(?:<[^>]+>)?\s*\(\s*['\"]([^'\"]+)['\"]""", re.I)
HTTP_CLIENT = re.compile(r"""this\.http\.(get|post|put|patch|delete)\s*(?:<[^>]+>)?\s*\(\s*['\"]([^'\"]+)['\"]""", re.I)
NG_CONTROLLER = re.compile(r"""\.(?:controller|component)\(\s*['\"]([^'\"]+)['\"]""")
SELECTOR = re.compile(r"""selector\s*:\s*['\"]([^'\"]+)['\"]""")
CAN_ACTIVATE = re.compile(r"canActivate\s*:\s*\[([^\]]+)\]")


def harvest_angular(repo: str, files: dict[str, str]) -> dict[str, Any]:
    eps: list[dict] = []
    guards: list[dict] = []
    file_info: dict[str, dict] = {}
    http_by_file: dict[str, list[str]] = {}

    for path, text in files.items():
        if not path.endswith((".js", ".ts", ".html")):
            continue
        file_info[path] = {"path": path, "lines": text.count("\n") + 1,
                           "is_test": bool(re.search(r"(\.spec\.|\.test\.)", path)),
                           "imports": [], "models_read": [], "models_write": [], "raw_sql": False,
                           "guards": []}
        calls = [m.group(1) for m in HTTP_CALL.finditer(text)]
        calls += [m.group(2) for m in HTTP_CLIENT.finditer(text)]
        http_by_file[path] = calls
        for g in CAN_ACTIVATE.findall(text):
            for name in re.findall(r"\w+", g):
                guards.append({"name": name, "defined_in": path})
                file_info[path]["guards"].append(name)

        if path.endswith((".js", ".ts")):
            for m in WHEN.finditer(text):
                route = m.group(1)
                start = line_of(text, m.start())
                eps.append(empty_ep(f"EP-{repo}:ngroute:{route}", "ui_route", path, start, start + 8, route=route))
            # Angular router config objects: { path: 'loans', component: LoansComponent }
            if "Routes" in text or "RouterModule" in text or "forRoot" in text or "path:" in text:
                for m in ROUTE_PATH.finditer(text):
                    route = "/" + m.group(1).lstrip("/") if m.group(1) else "/"
                    start = line_of(text, m.start())
                    window = text[m.start(): m.start() + 240]
                    extra = {}
                    cm = COMPONENT.search(window)
                    if cm:
                        extra["function"] = cm.group(1) or cm.group(2)
                    ep = empty_ep(f"EP-{repo}:ngroute:{route}", "ui_route", path, start, start + 8, route=route, **extra)
                    ep["guards_direct"] = file_info[path]["guards"]
                    eps.append(ep)
            for m in NG_CONTROLLER.finditer(text):
                start = line_of(text, m.start())
                eps.append(empty_ep(f"EP-{repo}:ngctrl:{m.group(1)}", "ui_route", path, start, start + 5,
                                    function=m.group(1), route="/" + m.group(1)))
            for m in SELECTOR.finditer(text):
                start = line_of(text, m.start())
                eps.append(empty_ep(f"EP-{repo}:ngcmp:{m.group(1)}", "ui_route", path, start, start + 5,
                                    function=m.group(1), route=m.group(1)))
        for url in calls:
            start = 1
            method = "GET"
            eps.append(empty_ep(f"EP-{repo}:nghttp:{url}", "http_endpoint", path, start, start + 1,
                                route=url, method=method))

    uniq = {ep["id"]: ep for ep in eps}
    frameworks = ["Angular"]
    if any(NG_MODULE.search(t) for t in files.values()):
        frameworks.append("AngularJS")
    return {"entry_points": list(uniq.values()), "guards": guards, "entities": [], "files": file_info,
            "tested_by": {}, "frameworks": frameworks, "http_calls": http_by_file}
