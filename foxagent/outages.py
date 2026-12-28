import datetime
import json

from . import config
from .constants import BATTERY_CAPACITY_KWH, LIMITS
from .telegram import enqueue_telegram
from .utils import format_duration_minutes, to_float


def is_grid_absent(metrics: dict, state: dict) -> bool:
    if not metrics:
        return False
    rvolt = to_float(metrics.get("RVolt"))
    grid_lost_flag = bool(metrics.get("gridLostFlag"))
    was_outage = bool((state.get("outage") or {}).get("active"))
    return (
        grid_lost_flag
        or (rvolt is not None and rvolt < LIMITS["grid_off_v"])
        or (was_outage and rvolt is not None and rvolt < LIMITS["grid_on_v"])
    )


def evaluate_grid_outage(
    now: datetime.datetime,
    ts_display: str,
    ts_short: str,
    metrics: dict,
    state: dict,
    stats: dict,
    allow_tg: bool = True,
) -> bool:
    if not metrics:
        return False
    rvolt = to_float(metrics.get("RVolt"))
    grid_lost_flag = bool(metrics.get("gridLostFlag"))
    if rvolt is None and not grid_lost_flag:
        return False

    is_grid_down = is_grid_absent(metrics, state)
    soc = to_float(metrics.get("SoC"))
    eps_kw = to_float(metrics.get("EPSPower"))
    load_kw = to_float(metrics.get("loadsPower"))
    dis_kw = to_float(metrics.get("batDischargePower"))
    backup_kw = next(
        (v for v in (eps_kw, load_kw, dis_kw) if v is not None and v > 0),
        0.0,
    )

    outage = state.get("outage") or {"active": False}
    events = stats.setdefault("events", [])
    state_changed = False

    if is_grid_down:
        min_soc_cfg = to_float((state.get("last_battery_soc") or {}).get("minSoc"))
        if min_soc_cfg is None:
            min_soc_cfg = 15.0

        usable_pct = max(0.0, (soc or 0.0) - min_soc_cfg)
        usable_kwh = (usable_pct / 100.0) * BATTERY_CAPACITY_KWH
        if backup_kw >= 0.02:
            est_mins = int(round((usable_kwh / backup_kw) * 60))
            if est_mins > 48 * 60:
                runtime_str = ">48 год"
            else:
                runtime_str = f"~{format_duration_minutes(est_mins)}"
        else:
            runtime_str = "— (навантаження ~0 Вт)"

        if not outage.get("active"):
            soc_txt = f"{soc:.0f}%" if soc is not None else "—"
            started_iso = now.astimezone().isoformat(timespec="seconds")
            msg = (
                f"FoxESS {config.DEVICE_SN} ({ts_display}) — ВІДКЛЮЧЕННЯ МЕРЕЖІ:\n"
                f"• Заряд АКБ: SoC {soc_txt} (резерв minSoc {min_soc_cfg:.0f}%)\n"
                f"• Навантаження EPS: {backup_kw:.2f} кВт\n"
                f"• Орієнтовний запас автономності: {runtime_str}"
            )
            state_changed = True
            state["outage"] = {
                "active": True,
                "started_at": started_iso,
                "start_soc": soc,
                "min_soc": soc,
                "max_eps_kw": round(backup_kw, 3),
            }
            enqueue_telegram(
                state,
                msg,
                label="OUTAGE",
                now=now,
                dedup_key=f"outage.lost.{started_iso}",
                allow_tg=allow_tg,
            )
            events.append(
                f"{ts_short} [МЕРЕЖА] Відключення мережі (SoC {soc_txt}, EPS {backup_kw:.2f} кВт)"
            )
        else:
            if soc is not None:
                prev_min = to_float(outage.get("min_soc"))
                outage["min_soc"] = soc if prev_min is None else min(prev_min, soc)
            prev_max_eps = to_float(outage.get("max_eps_kw")) or 0.0
            outage["max_eps_kw"] = round(max(prev_max_eps, backup_kw), 3)
            state["outage"] = outage

    elif not is_grid_down and rvolt is not None and outage.get("active"):
        state_changed = True
        duration_str = "невідомо"
        started_raw = outage.get("started_at")
        if started_raw:
            try:
                start_dt = datetime.datetime.fromisoformat(started_raw)
                now_aware = now.astimezone()
                if start_dt.tzinfo is None:
                    start_dt = start_dt.replace(tzinfo=now_aware.tzinfo)
                elapsed_min = int(round((now_aware - start_dt).total_seconds() / 60.0))
                duration_str = format_duration_minutes(elapsed_min)
            except ValueError:
                pass

        start_soc = to_float(outage.get("start_soc"))
        if start_soc is not None and soc is not None:
            spent = max(0.0, round(start_soc - soc, 1))
            soc_line = f"{start_soc:.0f}% -> {soc:.0f}% (витрачено {spent:g}%)"
        elif soc is not None:
            soc_line = f"{soc:.0f}%"
        else:
            soc_line = "—"

        max_eps = to_float(outage.get("max_eps_kw")) or 0.0
        msg = (
            f"FoxESS {config.DEVICE_SN} ({ts_display}) — МЕРЕЖУ ВІДНОВЛЕНО:\n"
            f"• Напруга мережі: {rvolt:.1f} V\n"
            f"• Тривалість відключення: {duration_str}\n"
            f"• Заряд АКБ: {soc_line}\n"
            f"• Пік навантаження EPS: {max_eps:.2f} кВт"
        )
        enqueue_telegram(
            state,
            msg,
            label="GRID-RESTORED",
            now=now,
            dedup_key=f"outage.restored.{started_raw or ts_short}",
            allow_tg=allow_tg,
        )
        events.append(
            f"{ts_short} [МЕРЕЖА] Відновлено ({rvolt:.1f} V, тривалість {duration_str}, АКБ {soc_line})"
        )
        state["outage"] = {"active": False}

    if len(events) > 25:
        stats["events"] = events[-25:]
    return state_changed


def _history_datetime(raw) -> datetime.datetime | None:
    try:
        dt = datetime.datetime.fromisoformat(str(raw))
    except (ValueError, TypeError):
        return None
    if dt.tzinfo is None:
        dt = dt.astimezone()
    return dt


def _duration_minutes_from_seconds(total_seconds: float) -> int:
    if total_seconds <= 0:
        return 0
    return max(1, int(round(total_seconds / 60.0)))


def compute_history_outages(
    now: datetime.datetime,
    hours: int = 24,
    outage_state: dict | None = None,
) -> dict:
    """Детерміновано обчислює відключення мережі з history.jsonl за вікно."""
    now_aware = now if now.tzinfo is not None else now.astimezone()
    window_start = now_aware - datetime.timedelta(hours=hours)
    records: list[tuple[datetime.datetime, dict]] = []
    if config.HISTORY_FILE.exists():
        for line in config.HISTORY_FILE.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(rec, dict):
                continue
            dt = _history_datetime(rec.get("t"))
            if dt is None or dt < window_start or dt > now_aware:
                continue
            records.append((dt, rec))
    records.sort(key=lambda item: item[0])

    state_start = None
    if isinstance(outage_state, dict) and outage_state.get("active"):
        state_start = _history_datetime(outage_state.get("started_at"))
        if state_start is not None and (state_start > now_aware or state_start < window_start):
            state_start = None

    def new_outage(dt: datetime.datetime, rec: dict) -> dict:
        soc = to_float(rec.get("soc"))
        eps = to_float(rec.get("eps"))
        v = to_float(rec.get("v"))
        return {
            "_start_dt": dt,
            "start": dt.isoformat(timespec="seconds"),
            "start_local": dt.strftime("%d.%m %H:%M"),
            "end": None,
            "end_local": None,
            "duration_min": 0,
            "duration_text": "0 хв",
            "ongoing": False,
            "soc_start": round(soc, 1) if soc is not None else None,
            "soc_min": round(soc, 1) if soc is not None else None,
            "eps_peak_kw": round(eps, 2) if eps is not None else None,
            "min_grid_v": round(v, 1) if v is not None else None,
        }

    def update_outage(item: dict, rec: dict) -> None:
        soc = to_float(rec.get("soc"))
        if soc is not None:
            prev = item.get("soc_min")
            item["soc_min"] = round(soc if prev is None else min(prev, soc), 1)
        eps = to_float(rec.get("eps"))
        if eps is not None:
            prev = item.get("eps_peak_kw")
            item["eps_peak_kw"] = round(eps if prev is None else max(prev, eps), 2)
        v = to_float(rec.get("v"))
        if v is not None:
            prev_v = item.get("min_grid_v")
            item["min_grid_v"] = round(v if prev_v is None else min(prev_v, v), 1)

    def finish_outage(item: dict, end_dt: datetime.datetime, ongoing: bool) -> None:
        start_dt = item.pop("_start_dt")
        mins = _duration_minutes_from_seconds((end_dt - start_dt).total_seconds())
        item["duration_min"] = mins
        item["duration_text"] = format_duration_minutes(mins) if mins > 0 else "0 хв"
        item["ongoing"] = ongoing
        if ongoing:
            item["end"] = None
            item["end_local"] = None
        else:
            item["end"] = end_dt.isoformat(timespec="seconds")
            item["end_local"] = end_dt.strftime("%d.%m %H:%M")

    outages: list[dict] = []
    current: dict | None = None
    for dt, rec in records:
        v = to_float(rec.get("v"))
        lost_flag = bool(rec.get("gl"))
        if current is None:
            grid_down = lost_flag or (v is not None and v < LIMITS["grid_off_v"])
            if grid_down:
                current = new_outage(dt, rec)
            continue

        # Під час активного відключення проміжна напруга (50..150 В) не є відновленням.
        if not lost_flag and v is not None and v >= LIMITS["grid_on_v"]:
            finish_outage(current, dt, ongoing=False)
            outages.append(current)
            current = None
        else:
            update_outage(current, rec)

    if current is not None:
        if state_start is not None and state_start < current["_start_dt"]:
            current["_start_dt"] = state_start
            current["start"] = state_start.isoformat(timespec="seconds")
            current["start_local"] = state_start.strftime("%d.%m %H:%M")
        finish_outage(current, now_aware, ongoing=True)
        outages.append(current)
    elif state_start is not None:
        # state вважає відключення активним, але у вікні history немає низького запису.
        current = new_outage(state_start, {})
        finish_outage(current, now_aware, ongoing=True)
        outages.append(current)

    total_min = sum(int(o.get("duration_min") or 0) for o in outages)
    return {
        "window_hours": int(hours),
        "window_start": window_start.isoformat(timespec="seconds"),
        "window_end": now_aware.isoformat(timespec="seconds"),
        "samples": len(records),
        "outage_count": len(outages),
        "total_duration_min": total_min,
        "total_duration_text": format_duration_minutes(total_min) if total_min > 0 else "0 хв",
        "has_ongoing_outage": any(bool(o.get("ongoing")) for o in outages),
        "method": (
            "history.jsonl: RVolt<50 В або gridLostFlag — початок; RVolt>=150 В без gridLostFlag — "
            "відновлення; проміжні значення під час активного відключення інтервал не переривають; "
            "дискретність ~5 хв, старт/відновлення фіксуються при зміні стану"
        ),
        "outages": outages,
    }


def compute_day_outages(
    now: datetime.datetime,
    day_str: str,
    outage_state: dict | None = None,
) -> dict:
    """Відключення за конкретну локальну добу (інтервали обрізаються по межах доби)."""
    empty = {
        "count": 0,
        "total_duration_min": 0,
        "total_duration_text": "0 хв",
        "outages": [],
    }
    try:
        day_date = datetime.date.fromisoformat(str(day_str))
    except ValueError:
        return empty
    now_aware = now if now.tzinfo is not None else now.astimezone()
    day_start = datetime.datetime.combine(day_date, datetime.time.min, tzinfo=now_aware.tzinfo)
    day_end = day_start + datetime.timedelta(days=1)
    summary = compute_history_outages(now_aware, hours=48, outage_state=outage_state)
    outages: list[dict] = []
    for item in summary.get("outages") or []:
        if not isinstance(item, dict):
            continue
        start_dt = _history_datetime(item.get("start"))
        if start_dt is None:
            continue
        if item.get("ongoing") or not item.get("end"):
            end_dt = now_aware
        else:
            end_dt = _history_datetime(item.get("end")) or now_aware
        clip_start = max(start_dt, day_start)
        clip_end = min(end_dt, day_end)
        if clip_end <= clip_start:
            continue
        mins = _duration_minutes_from_seconds((clip_end - clip_start).total_seconds())
        outages.append({
            "start": clip_start.isoformat(timespec="seconds"),
            "end": clip_end.isoformat(timespec="seconds"),
            "start_local": clip_start.strftime("%d.%m %H:%M"),
            "end_local": clip_end.strftime("%d.%m %H:%M"),
            "duration_min": mins,
            "duration_text": format_duration_minutes(mins),
            "ongoing": bool(item.get("ongoing")) and now_aware < day_end,
            "soc_start": item.get("soc_start"),
            "soc_min": item.get("soc_min"),
            "eps_peak_kw": item.get("eps_peak_kw"),
        })
    total_min = sum(int(o.get("duration_min") or 0) for o in outages)
    return {
        "count": len(outages),
        "total_duration_min": total_min,
        "total_duration_text": format_duration_minutes(total_min) if total_min > 0 else "0 хв",
        "outages": outages,
    }


def format_outage_summary_block(summary: dict | None) -> str:
    if not isinstance(summary, dict):
        return ""
    hours = int(summary.get("window_hours") or 24)
    outages = summary.get("outages") or []
    lines = [f"Відключення мережі за останні {hours} год:"]
    if not outages:
        lines.append("• Не зафіксовано")
        return "\n".join(lines)
    for i, item in enumerate(outages, 1):
        start = item.get("start_local") or "?"
        if item.get("ongoing"):
            period = f"{start}–триває"
        else:
            period = f"{start}–{item.get('end_local') or '?'}"
        extras = []
        soc_start = item.get("soc_start")
        soc_min = item.get("soc_min")
        if soc_start is not None and soc_min is not None:
            extras.append(f"SoC {soc_start:.0f}%→{soc_min:.0f}%")
        eps_peak = item.get("eps_peak_kw")
        if eps_peak is not None:
            extras.append(f"пік EPS {eps_peak:.2f} кВт")
        suffix = f" ({', '.join(extras)})" if extras else ""
        lines.append(f"• {i}. {period} — {item.get('duration_text') or '0 хв'}{suffix}")
    lines.append(
        f"• Усього відключень: {summary.get('outage_count', len(outages))}; "
        f"сумарна тривалість: {summary.get('total_duration_text') or '0 хв'}"
    )
    return "\n".join(lines)
