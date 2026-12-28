import datetime
import hashlib
import json
import re
import time

import requests

from . import config
from .utils import fmt_hm, is_enabled


def fox_headers(path: str) -> dict:
    ts = str(int(time.time() * 1000))
    raw = f"{path}\r\n{config.FOX_API_KEY}\r\n{ts}"
    sig = hashlib.md5(raw.encode("utf-8")).hexdigest()
    return {
        "token": config.FOX_API_KEY,
        "timestamp": ts,
        "signature": sig,
        "lang": "en",
        "Content-Type": "application/json",
    }


def fox_get(path: str, params: dict) -> dict:
    r = requests.get(
        config.BASE_URL + path,
        headers=fox_headers(path),
        params=params,
        timeout=15,
    )
    r.raise_for_status()
    return r.json()


def fox_post(path: str, payload: dict) -> dict:
    r = requests.post(
        config.BASE_URL + path,
        headers=fox_headers(path),
        json=payload,
        timeout=15,
    )
    r.raise_for_status()
    return r.json()


def parse_realtime(rt_resp: dict) -> tuple[dict, str]:
    result = rt_resp.get("result") or []
    if not result:
        return {}, ""
    entry = result[0]
    metrics = {item["variable"]: item["value"] for item in entry.get("datas", [])}
    return metrics, entry.get("time", "")


def parse_fox_time(ts_str: str) -> datetime.datetime | None:
    if not ts_str:
        return None
    m = re.match(
        r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})(?:\s+\S*?([+-])(\d{2}):?(\d{2}))?\s*$",
        ts_str.strip(),
    )
    if not m:
        return None
    dt = datetime.datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")
    if m.group(2):
        sign = 1 if m.group(2) == "+" else -1
        tz = datetime.timezone(
            datetime.timedelta(
                hours=sign * int(m.group(3)),
                minutes=sign * int(m.group(4)),
            )
        )
        return dt.replace(tzinfo=tz)
    return dt.replace(tzinfo=datetime.datetime.now().astimezone().tzinfo)


def extract_scheduler_v3(sch_resp: dict) -> dict:
    res = sch_resp.get("result") or {}
    groups = res.get("groups") or []
    return {
        "enable": is_enabled(res.get("enable"), default=False),
        "groups": groups if isinstance(groups, list) else [],
    }


def extract_battery_soc(resp: dict) -> dict:
    res = resp.get("result") or {}
    return {
        "minSoc": res.get("minSoc"),
        "minSocOnGrid": res.get("minSocOnGrid"),
    }


def extract_force_charge(resp: dict) -> dict:
    res = resp.get("result") or {}
    return {
        "enable1": is_enabled(res.get("enable1"), default=False),
        "start1": fmt_hm(res.get("startTime1")),
        "end1": fmt_hm(res.get("endTime1")),
        "enable2": is_enabled(res.get("enable2"), default=False),
        "start2": fmt_hm(res.get("startTime2")),
        "end2": fmt_hm(res.get("endTime2")),
    }


def fmt_force_charge(fc: dict) -> str:
    w1 = f"1:{'ON' if fc['enable1'] else 'OFF'}({fc['start1']}-{fc['end1']})"
    w2 = f"2:{'ON' if fc['enable2'] else 'OFF'}({fc['start2']}-{fc['end2']})"
    return f"{w1},{w2}"


def diff_scheduler_v3(old: dict | None, new: dict) -> list[str]:
    if old is None:
        return []
    changes = []
    if old.get("enable") != new.get("enable"):
        changes.append(f"Scheduler V3 enable: {old.get('enable')} -> {new.get('enable')}")

    old_groups = old.get("groups") or []
    new_groups = new.get("groups") or []
    if len(old_groups) != len(new_groups):
        changes.append(f"Кількість груп Scheduler V3: {len(old_groups)} -> {len(new_groups)}")

    for idx in range(max(len(old_groups), len(new_groups))):
        if idx >= len(old_groups):
            summary = json.dumps(new_groups[idx], ensure_ascii=False)
            changes.append(f"Додано групу #{idx + 1}: {summary}")
        elif idx >= len(new_groups):
            changes.append(f"Видалено групу #{idx + 1}")
        elif old_groups[idx] != new_groups[idx]:
            og, ng = old_groups[idx], new_groups[idx]
            if isinstance(og, dict) and isinstance(ng, dict):
                field_diffs = [
                    f"{k}: {og.get(k)!r} -> {ng.get(k)!r}"
                    for k in sorted(set(og) | set(ng))
                    if og.get(k) != ng.get(k)
                ]
                if field_diffs:
                    changes.append(f"Змінено групу #{idx + 1}: " + ", ".join(field_diffs))
            else:
                changes.append(f"Змінено групу #{idx + 1}: {og} -> {ng}")

    if len(changes) > 15:
        extra = len(changes) - 15
        changes = changes[:15] + [f"... та ще {extra} змін(и)"]
    return changes


def diff_battery_soc(old: dict | None, new: dict) -> list[str]:
    if old is None:
        return []
    return [
        f"SoC-ліміт {k}: {old.get(k)!r} -> {new.get(k)!r}%"
        for k in ("minSoc", "minSocOnGrid")
        if old.get(k) != new.get(k)
    ]


def diff_force_charge(old: dict | None, new: dict) -> list[str]:
    if old is None:
        return []
    changes = []
    for idx in ("1", "2"):
        en_k, s_k, e_k = f"enable{idx}", f"start{idx}", f"end{idx}"
        if (old.get(en_k), old.get(s_k), old.get(e_k)) != (
            new.get(en_k),
            new.get(s_k),
            new.get(e_k),
        ):
            old_s = f"{'ON' if old.get(en_k) else 'OFF'} ({old.get(s_k)}-{old.get(e_k)})"
            new_s = f"{'ON' if new.get(en_k) else 'OFF'} ({new.get(s_k)}-{new.get(e_k)})"
            changes.append(f"ForceCharge вікно #{idx}: {old_s} -> {new_s}")
    return changes
