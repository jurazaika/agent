from .constants import LIMITS
from .utils import is_enabled, to_float


def alert_key(msg: str) -> str:
    return msg.split(": ", 1)[0].strip()


ALERT_SEVERITIES = ("info", "warning", "critical")


SEVERITY_LABELS = {
    "info": "ІНФО",
    "warning": "ПОПЕРЕДЖЕННЯ",
    "critical": "КРИТИЧНО",
}


def make_alert(alert_id: str, message: str, severity: str = "warning") -> dict:
    sev = str(severity or "warning").strip().lower()
    if sev not in ALERT_SEVERITIES:
        sev = "warning"
    return {"id": str(alert_id), "severity": sev, "message": str(message)}


def normalize_alert(item) -> dict:
    if isinstance(item, dict):
        msg = str(item.get("message") or "")
        aid = str(item.get("id") or "").strip()
        sev = str(item.get("severity") or "warning").strip().lower()
        if sev not in ALERT_SEVERITIES:
            sev = "warning"
        return make_alert(aid or f"legacy.{alert_key(msg)}", msg, sev)
    msg = str(item)
    return make_alert(f"legacy.{alert_key(msg)}", msg, "warning")


def alert_signature(item) -> tuple[str, str]:
    a = normalize_alert(item)
    return a["id"], a["severity"]


def unique_alerts(alerts) -> list[dict]:
    seen = set()
    out: list[dict] = []
    for item in alerts or []:
        a = normalize_alert(item)
        sig = alert_signature(a)
        if sig not in seen:
            seen.add(sig)
            out.append(a)
    return out


def diff_alerts(prev_alerts, current_alerts) -> tuple[list[dict], list[dict], bool]:
    prev = unique_alerts(prev_alerts)
    curr = unique_alerts(current_alerts)
    prev_sigs = {alert_signature(a) for a in prev}
    curr_sigs = {alert_signature(a) for a in curr}
    new_alerts = [a for a in curr if alert_signature(a) not in prev_sigs]
    return curr, new_alerts, curr_sigs != prev_sigs


def format_alert_line(item) -> str:
    a = normalize_alert(item)
    return f"[{SEVERITY_LABELS.get(a['severity'], a['severity'])}] {a['message']}"


def audit_scheduler_v3(sch_v3: dict) -> list[dict]:
    issues: list[dict] = []
    if not sch_v3.get("enable"):
        return issues

    for idx, raw_group in enumerate(sch_v3.get("groups") or [], start=1):
        if not isinstance(raw_group, dict):
            continue
        g = {k.lower(): v for k, v in raw_group.items()}
        if not is_enabled(g.get("enable"), default=True):
            continue

        sh, sm = g.get("starthour", "?"), g.get("startminute", "?")
        eh, em = g.get("endhour", "?"), g.get("endminute", "?")
        try:
            window = f"{int(sh):02d}:{int(sm):02d}-{int(eh):02d}:{int(em):02d}"
        except (TypeError, ValueError):
            window = f"{sh}:{sm}-{eh}:{em}"
        prefix = f"Scheduler V3 #{idx} ({window})"

        work_mode = str(g.get("workmode") or "").strip()
        if work_mode in LIMITS["forbidden_work_modes"]:
            issues.append(
                make_alert(
                    f"scheduler_v3.g{idx}.workmode",
                    f"{prefix}: небажаний workMode={work_mode}",
                    "critical",
                )
            )

        second_mode = str(g.get("secondworkmode") or "").strip()
        if second_mode in LIMITS["forbidden_second_modes"]:
            issues.append(
                make_alert(
                    f"scheduler_v3.g{idx}.secondworkmode",
                    f"{prefix}: небажаний secondWorkMode={second_mode}",
                    "critical",
                )
            )

        import_w = to_float(g.get("importlimit"))
        if import_w is not None and import_w > LIMITS["max_import_limit_w"]:
            issues.append(
                make_alert(
                    f"scheduler_v3.g{idx}.import_limit",
                    f"{prefix}: importLimit={import_w:.0f} W > {LIMITS['max_import_limit_w']} W",
                    "critical",
                )
            )

        export_w = to_float(g.get("exportlimit"))
        if export_w is not None and export_w > LIMITS["max_export_limit_w"]:
            issues.append(
                make_alert(
                    f"scheduler_v3.g{idx}.export_limit",
                    f"{prefix}: exportLimit={export_w:.0f} W > {LIMITS['max_export_limit_w']} W",
                    "critical",
                )
            )

        fd_pwr = to_float(g.get("fdpwr"))
        if fd_pwr is not None and fd_pwr > LIMITS["max_fd_pwr_w"]:
            issues.append(
                make_alert(
                    f"scheduler_v3.g{idx}.fd_pwr",
                    f"{prefix}: fdPwr={fd_pwr:.0f} W > {LIMITS['max_fd_pwr_w']} W",
                    "critical",
                )
            )

    return issues
