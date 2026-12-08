"""把 lifeRestart v2.1 的 xlsx 数据转换成插件使用的 JSON。"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import openpyxl

ROOT = Path(__file__).resolve().parent.parent
SRC = Path("/tmp/lr2")
DATA = ROOT / "data"


def rows(name: str):
    wb = openpyxl.load_workbook(SRC / f"{name}.xlsx", read_only=True, data_only=True)
    ws = wb[wb.sheetnames[0]]
    data = list(ws.iter_rows(values_only=True))
    return data[0], data[2:]


def value(v):
    if v is None:
        return None
    if isinstance(v, str):
        v = v.strip()
        return v or None
    return v


def int_or(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def first(pairs, key):
    for k, v in pairs:
        if k == key:
            v = value(v)
            if v is not None:
                return v
    return None


def write(name: str, data):
    path = DATA / f"{name}.json"
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(name, len(data))


def convert_talents():
    hdr, data = rows("talents")
    out = {}
    for r in data:
        if not r or r[0] is None:
            continue
        pairs = list(zip(hdr, r))
        tid = str(first(pairs, "$id"))
        item = {
            "id": tid,
            "name": str(first(pairs, "name") or ""),
            "description": str(first(pairs, "description") or ""),
            "grade": int_or(first(pairs, "grade")),
        }
        status = first(pairs, "status")
        if status is not None:
            item["status"] = int_or(status)
        cond = first(pairs, "condition")
        if cond:
            item["condition"] = str(cond)
        effects = {}
        for key, val in pairs:
            if not key or not str(key).startswith("effect:"):
                continue
            val = value(val)
            if val is not None:
                effects[str(key).split(":", 1)[1]] = int_or(val)
        if effects:
            item["effect"] = effects
        exclusive = []
        for key, val in pairs:
            if key == "exclusive" or (key and str(key).startswith("exclude[]")):
                val = value(val)
                if val is not None:
                    exclusive.append(str(val))
        expanded = []
        for x in exclusive:
            for part in x.replace("[", "").replace("]", "").split(","):
                part = part.strip()
                if part:
                    expanded.append(part)
        if expanded:
            item["exclusive"] = list(dict.fromkeys(expanded))
        out[tid] = item
    write("talents", out)


def convert_events():
    hdr, data = rows("events")
    out = {}
    for r in data:
        if not r or r[0] is None:
            continue
        pairs = list(zip(hdr, r))
        eid = int_or(first(pairs, "$id"))
        item = {"id": eid, "event": str(first(pairs, "event") or "")}
        post = first(pairs, "postEvent")
        if post:
            item["postEvent"] = str(post)
        inc = first(pairs, "include")
        exc = first(pairs, "exclude")
        if inc:
            item["include"] = str(inc)
        if exc:
            item["exclude"] = str(exc)
        if first(pairs, "NoRandom"):
            item["NoRandom"] = 1
        effects = {}
        for key, val in pairs:
            if not key or not str(key).startswith("effect:"):
                continue
            val = value(val)
            if val is not None:
                effects[str(key).split(":", 1)[1]] = int_or(val)
        if effects:
            item["effect"] = effects
        branches = []
        for key, val in pairs:
            if key and str(key).startswith("branch[]"):
                val = value(val)
                if val is not None:
                    branches.append(str(val))
        if branches:
            item["branch"] = branches
        out[str(eid)] = item
    write("events", out)


def convert_age():
    hdr, data = rows("age")
    out = {}
    for r in data:
        if not r or r[0] is None:
            continue
        age = str(int_or(r[0]))
        events = []
        for v in r[1:]:
            v = value(v)
            if v is not None:
                events.append(v)
        out[age] = {"age": age, "event": events}
    write("age", out)


def convert_achievement():
    hdr, data = rows("achievement")
    out = {}
    for r in data:
        if not r or r[0] is None:
            continue
        d = dict(zip(hdr, r))
        aid = str(int_or(d.get("$id")))
        item = {
            "id": int_or(d.get("$id")),
            "name": str(d.get("name") or ""),
            "description": str(d.get("description") or ""),
            "grade": int_or(d.get("grade")),
            "condition": str(d.get("condition") or ""),
            "hide": int_or(d.get("hide")),
            "opportunity": str(d.get("opportunity") or ""),
        }
        out[aid] = item
    write("achievement", out)


def convert_character():
    hdr, data = rows("character")
    out = {}
    for r in data:
        if not r or r[0] is None:
            continue
        d = dict(zip(hdr, r))
        cid = str(int_or(d.get("$id")))
        item = {
            "id": int_or(d.get("$id")),
            "name": str(d.get("name") or ""),
            "property": {
                key.split(":", 1)[1]: int_or(val)
                for key, val in d.items()
                if key and str(key).startswith("property:") and value(val) is not None
            },
            "talent": [
                int_or(val)
                for key, val in d.items()
                if key and str(key).startswith("talent[]") and value(val) is not None
            ],
        }
        out[cid] = item
    write("characters", out)


def main():
    backup = DATA / "backup_20261208_before_upstream"
    if not backup.exists():
        backup.mkdir()
        for p in DATA.glob("*.json"):
            shutil.copy2(p, backup / p.name)
        print("backup:", backup)
    convert_talents()
    convert_events()
    convert_age()
    convert_achievement()
    convert_character()


if __name__ == "__main__":
    main()
