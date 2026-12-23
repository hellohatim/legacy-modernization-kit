"""Parse prisma/schema.prisma into entities and enums (parser-derived, confidence 1.0)."""
from __future__ import annotations

import re

_BLOCK = re.compile(r"^\s*(model|enum)\s+(\w+)\s*\{")
_FIELD = re.compile(r"^(\w+)\s+([A-Za-z0-9_]+)(\[\])?(\?)?\s*(.*)$")


def parse_prisma(text: str, repo: str, path: str) -> dict:
    lines = text.splitlines()
    blocks: list[dict] = []
    i = 0
    while i < len(lines):
        m = _BLOCK.match(lines[i])
        if not m:
            i += 1
            continue
        kind, name, start = m.group(1), m.group(2), i + 1
        j = i + 1
        while j < len(lines) and lines[j].strip() != "}":
            j += 1
        blocks.append({"kind": kind, "name": name, "start": start, "end": j + 1, "body": [(k + 1, lines[k]) for k in range(i + 1, j)]})
        i = j + 1

    model_names = {b["name"] for b in blocks if b["kind"] == "model"}
    enum_names = {b["name"] for b in blocks if b["kind"] == "enum"}
    entities, enums = [], []
    for b in blocks:
        evidence = f"EVD-{repo}:{path}:{b['start']}-{b['end']}"
        if b["kind"] == "enum":
            values = []
            for _, raw in b["body"]:
                s = raw.split("//")[0].strip()
                if s and not s.startswith("@@"):
                    values.append(s.split()[0])
            enums.append({"id": f"ENUM-{b['name']}", "name": b["name"], "values": values, "evidence": evidence})
            continue
        fields, relations, block_attrs, enum_refs, table = [], [], [], [], None
        for ln, raw in b["body"]:
            s = raw.split("//")[0].strip()
            if not s:
                continue
            if s.startswith("@@"):
                block_attrs.append(s)
                mm = re.match(r'@@map\("([^"]+)"\)', s)
                if mm:
                    table = mm.group(1)
                continue
            fm = _FIELD.match(s)
            if not fm:
                continue
            fname, ftype, is_list, optional, attrs = fm.group(1), fm.group(2), bool(fm.group(3)), bool(fm.group(4)), fm.group(5).strip()
            fields.append({"name": fname, "type": ftype, "list": is_list, "optional": optional, "attributes": attrs, "line": ln})
            if ftype in model_names:
                rel = {"field": fname, "target": f"ENT-{ftype}", "list": is_list, "optional": optional}
                rm = re.search(r"@relation\(([^)]*)\)", attrs)
                if rm:
                    rel["relation"] = rm.group(1)
                relations.append(rel)
            elif ftype in enum_names:
                enum_refs.append(f"ENUM-{ftype}")
        entities.append({"id": f"ENT-{b['name']}", "name": b["name"], "table": table or b["name"], "fields": fields,
                         "relations": relations, "block_attributes": block_attrs, "enums": sorted(set(enum_refs)),
                         "evidence": evidence})
    return {"entities": entities, "enums": enums}
