import datetime
import json

from . import config
from .constants import MONTHS_UK
from .daily import counter_delta
from .utils import to_float


def is_last_day_of_month(dt: datetime.datetime) -> bool:
    return (dt.date() + datetime.timedelta(days=1)).month != dt.month


MONTHLY_RESET_CONFIRM_READS = 2


def pending_reset_base(cur_total: float, cur_today: float | None) -> float:
    if cur_today is not None and 0 <= cur_today <= cur_total:
        return round(cur_total - cur_today, 1)
    return round(cur_total, 1)


def make_pending_monthly_reset(
    prev_total: float,
    cur_total: float,
    now_iso: str,
    cur_today: float | None = None,
) -> dict:
    base = pending_reset_base(cur_total, cur_today)
    return {
        "prev_total": round(prev_total, 1),
        "first_value": round(cur_total, 1),
        "min_value": round(cur_total, 1),
        "base_value": base,
        "count": 1,
        "first_seen": now_iso,
        "last_seen": now_iso,
    }


def seed_monthly_grid_from_history(
    now: datetime.datetime,
    cur_total: float,
    cur_today: float | None,
) -> dict:
    cur_month = now.strftime("%Y-%m")
    samples: list[tuple[datetime.datetime, float]] = []
    if config.HISTORY_FILE.exists():
        for line in config.HISTORY_FILE.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
                if rec.get("src") != "modbus":
                    continue
                dt = datetime.datetime.fromisoformat(rec["t"])
                if dt.tzinfo is not None:
                    dt = dt.astimezone().replace(tzinfo=None)
                if dt.year != now.year or dt.month != now.month or dt > now:
                    continue
                gc = to_float((rec.get("cnt") or {}).get("gridConsumption"))
                if gc is None or gc < 0:
                    continue
                samples.append((dt, gc))
            except (ValueError, KeyError, TypeError, json.JSONDecodeError):
                continue

    if samples:
        samples.sort(key=lambda x: x[0])
        first_dt, first_gc = samples[0]
        offset = 0.0
        seg_start = first_gc
        prev = first_gc
        for _, gc in samples[1:]:
            if gc < prev:
                offset += max(0.0, prev - seg_start)
                seg_start = gc
            prev = gc
        if cur_total < prev:
            offset += max(0.0, prev - seg_start)
            seg_start = cur_total
        acc = round(offset + max(0.0, cur_total - seg_start), 1)
        partial = not (first_dt.day == 1 and first_dt.hour == 0 and first_dt.minute <= 10)
        return {
            "month": cur_month,
            "started_at": first_dt.strftime("%Y-%m-%d"),
            "partial": partial,
            "offset_kwh": round(offset, 1),
            "seg_start_total": round(seg_start, 1),
            "last_total": round(cur_total, 1),
            "last_date": now.strftime("%Y-%m-%d"),
            "accumulated_kwh": acc,
            "history": {},
        }

    if cur_today is not None and 0 <= cur_today <= cur_total:
        seg_start = round(cur_total - cur_today, 1)
    else:
        seg_start = cur_total
    return {
        "month": cur_month,
        "started_at": now.strftime("%Y-%m-%d"),
        "partial": now.day > 1,
        "offset_kwh": 0.0,
        "seg_start_total": round(seg_start, 1),
        "last_total": round(cur_total, 1),
        "last_date": now.strftime("%Y-%m-%d"),
        "accumulated_kwh": round(max(0.0, cur_total - seg_start), 1),
        "history": {},
    }


def update_monthly_grid(
    state: dict,
    now: datetime.datetime,
    metrics: dict,
    telemetry_source: str,
) -> None:
    if telemetry_source != "modbus" or not metrics:
        return
    cur_total = to_float(metrics.get("gridConsumption"))
    if cur_total is None or cur_total < 0:
        return
    cur_today = to_float(metrics.get("gridConsumptionToday"))
    cur_month = now.strftime("%Y-%m")
    mg = state.get("monthly_grid") or {}
    now_s = now.strftime("%Y-%m-%d %H:%M:%S")
    now_iso = now.astimezone().isoformat(timespec="seconds")

    if not mg or not mg.get("month"):
        state["monthly_grid"] = seed_monthly_grid_from_history(now, cur_total, cur_today)
        return

    prev_month = str(mg["month"])
    if cur_month < prev_month:
        return

    if cur_month > prev_month:
        offset = to_float(mg.get("offset_kwh")) or 0.0
        seg_start = to_float(mg.get("seg_start_total"))
        last_total = to_float(mg.get("last_total"))
        pending = mg.get("pending_reset")
        if isinstance(pending, dict):
            p_prev = to_float(pending.get("prev_total"))
            if p_prev is None or last_total is None or abs(p_prev - last_total) > 0.05:
                pending = None
        else:
            pending = None

        if pending is not None and cur_total >= (to_float(pending.get("prev_total")) or 0.0):
            # Хибне падіння наприкінці місяця: лічильник повернувся до норми.
            print(
                f"[MONTHLY WARN {now_s}] скидання gridConsumption не підтверджено "
                f"({pending.get('prev_total')} -> {pending.get('min_value')} -> {cur_total:.1f}), ігнорую"
            )
            pending = None

        if last_total is not None and seg_start is not None and cur_total < last_total:
            # Падіння на межі місяця (або продовження pending з минулого місяця).
            # Старий місяць закриваємо за останнім підтвердженим last_total,
            # а в новому чекаємо підтвердження скидання.
            p_prev = last_total
            if pending is None:
                pending = make_pending_monthly_reset(last_total, cur_total, now_iso, cur_today)
                p_min = to_float(pending.get("min_value"))
                p_base = to_float(pending.get("base_value"))
                p_count = int(to_float(pending.get("count")) or 1)
            else:
                p_min = to_float(pending.get("min_value"))
                p_min = cur_total if p_min is None else min(p_min, cur_total)
                p_base = to_float(pending.get("base_value"))
                if p_base is None:
                    p_base = p_min
                p_base = min(p_base, pending_reset_base(cur_total, cur_today))
                p_count = int(to_float(pending.get("count")) or 0) + 1
            if p_min is None:
                p_min = cur_total
            if p_base is None:
                p_base = p_min

            closed_kwh = round(offset + max(0.0, p_prev - seg_start), 1)
            new_mg = {
                "month": cur_month,
                "started_at": f"{cur_month}-01",
                "partial": now.day > 1,
                "offset_kwh": 0.0,
                "seg_start_total": round(p_prev, 1),
                "last_total": round(p_prev, 1),
                "last_date": now.strftime("%Y-%m-%d"),
                "accumulated_kwh": 0.0,
                "history": {},
            }
            if p_count >= MONTHLY_RESET_CONFIRM_READS:
                new_seg = round(min(p_min, p_base), 1)
                new_mg["seg_start_total"] = new_seg
                new_mg["last_total"] = round(cur_total, 1)
                new_mg["accumulated_kwh"] = round(max(0.0, cur_total - new_seg), 1)
                print(
                    f"[MONTHLY WARN {now_s}] підтверджено скидання gridConsumption на межі місяця: "
                    f"{p_prev:.1f} -> {p_min:.1f}"
                )
            else:
                updated = dict(pending)
                updated.update(
                    min_value=round(p_min, 1),
                    base_value=round(p_base, 1),
                    count=p_count,
                    last_seen=now_iso,
                )
                new_mg["pending_reset"] = updated
                print(
                    f"[MONTHLY WARN {now_s}] gridConsumption впав {p_prev:.1f} -> {cur_total:.1f} "
                    "на межі місяця: очікую підтвердження скидання"
                )

            history = dict(mg.get("history") or {})
            history[prev_month] = {
                "kwh": closed_kwh,
                "started_at": mg.get("started_at"),
                "partial": bool(mg.get("partial", False)),
                "closed_at": now_iso,
            }
            for old_key in sorted(history)[:-24]:
                history.pop(old_key, None)
            new_mg["history"] = history
            state["monthly_grid"] = new_mg
            return

        if last_total is None or seg_start is None:
            boundary_total = cur_total
            closed_kwh = round(to_float(mg.get("accumulated_kwh")) or 0.0, 1)
        elif cur_total < last_total:
            closed_kwh = round(offset + max(0.0, last_total - seg_start), 1)
            if cur_today is not None and 0 <= cur_today <= cur_total:
                boundary_total = round(cur_total - cur_today, 1)
            else:
                boundary_total = cur_total
        else:
            if cur_today is not None and 0 <= cur_today <= cur_total:
                cand = round(cur_total - cur_today, 1)
                boundary_total = cand if cand >= last_total else cur_total
            else:
                boundary_total = cur_total
            closed_kwh = round(offset + max(0.0, boundary_total - seg_start), 1)

        history = dict(mg.get("history") or {})
        history[prev_month] = {
            "kwh": closed_kwh,
            "started_at": mg.get("started_at"),
            "partial": bool(mg.get("partial", False)),
            "closed_at": now_iso,
        }
        for old_key in sorted(history)[:-24]:
            history.pop(old_key, None)

        state["monthly_grid"] = {
            "month": cur_month,
            "started_at": f"{cur_month}-01",
            "partial": now.day > 1,
            "offset_kwh": 0.0,
            "seg_start_total": round(boundary_total, 1),
            "last_total": round(cur_total, 1),
            "last_date": now.strftime("%Y-%m-%d"),
            "accumulated_kwh": round(max(0.0, cur_total - boundary_total), 1),
            "history": history,
        }
        return

    offset = to_float(mg.get("offset_kwh")) or 0.0
    seg_start = to_float(mg.get("seg_start_total"))
    last_total = to_float(mg.get("last_total"))
    if seg_start is None or last_total is None:
        seg_start = cur_total
        last_total = cur_total

    pending = mg.get("pending_reset")
    if not isinstance(pending, dict):
        pending = None
    p_prev = to_float(pending.get("prev_total")) if pending else None
    p_min = to_float(pending.get("min_value")) if pending else None
    p_base = to_float(pending.get("base_value")) if pending else None
    p_count = int(to_float(pending.get("count")) or 0) if pending else 0
    if pending is not None and (p_prev is None or abs(p_prev - last_total) > 0.05):
        pending = None
        mg.pop("pending_reset", None)

    confirmed_reset = False
    if pending is not None and cur_total >= p_prev:
        # Хибний нуль/збій: лічильник повернувся до попереднього рівня або вище.
        mg.pop("pending_reset", None)
        pending = None
        print(
            f"[MONTHLY WARN {now_s}] скидання gridConsumption не підтверджено "
            f"({p_prev:.1f} -> {p_min:.1f} -> {cur_total:.1f}), ігнорую"
        )
    elif pending is not None:
        p_min = cur_total if p_min is None else min(p_min, cur_total)
        base_candidate = pending_reset_base(cur_total, cur_today)
        p_base = base_candidate if p_base is None else min(p_base, base_candidate)
        p_count += 1
        if p_count < MONTHLY_RESET_CONFIRM_READS:
            pending["min_value"] = round(p_min, 1)
            pending["base_value"] = round(p_base, 1)
            pending["count"] = p_count
            pending["last_seen"] = now_iso
            mg["pending_reset"] = pending
            state["monthly_grid"] = mg
            return
        mg.pop("pending_reset", None)
        pending = None
        offset += max(0.0, p_prev - seg_start)
        seg_start = round(min(p_min, p_base), 1)
        confirmed_reset = True
        print(
            f"[MONTHLY WARN {now_s}] підтверджено скидання gridConsumption: "
            f"{p_prev:.1f} -> {p_min:.1f} (offset_kwh={offset:.1f})"
        )

    if pending is None and not confirmed_reset and cur_total < last_total:
        # Різке зменшення лічильника не застосовуємо одразу: чекаємо підтвердження.
        mg["pending_reset"] = make_pending_monthly_reset(last_total, cur_total, now_iso, cur_today)
        state["monthly_grid"] = mg
        print(
            f"[MONTHLY WARN {now_s}] gridConsumption впав {last_total:.1f} -> {cur_total:.1f}: "
            "очікую підтвердження скидання"
        )
        return

    mg["offset_kwh"] = round(offset, 1)
    mg["seg_start_total"] = round(seg_start, 1)
    mg["last_total"] = round(cur_total, 1)
    mg["last_date"] = now.strftime("%Y-%m-%d")
    mg["accumulated_kwh"] = round(offset + max(0.0, cur_total - seg_start), 1)
    state["monthly_grid"] = mg


def get_monthly_grid_summary(
    state: dict,
    now: datetime.datetime,
    metrics: dict,
    stats: dict,
) -> dict:
    cur_month = now.strftime("%Y-%m")
    mg = state.get("monthly_grid") or {}
    today_grid = to_float(metrics.get("gridConsumptionToday"))
    if today_grid is None:
        today_grid = counter_delta(
            stats.get("start_counters") or {},
            stats.get("last_counters") or {},
            "gridConsumption",
        )
    mtd_kwh = to_float(mg.get("accumulated_kwh")) if mg.get("month") == cur_month else None
    prev_key = (now.date().replace(day=1) - datetime.timedelta(days=1)).strftime("%Y-%m")
    prev_rec = (mg.get("history") or {}).get(prev_key)
    return {
        "source": "gridConsumption / gridConsumptionToday (NOT loads/EPS)",
        "month": cur_month,
        "month_name_uk": MONTHS_UK[now.month],
        "is_last_day_of_month": is_last_day_of_month(now),
        "today_grid_kwh": round(today_grid, 1) if today_grid is not None else None,
        "month_to_date_grid_kwh": round(mtd_kwh, 1) if mtd_kwh is not None else None,
        "started_at": mg.get("started_at") if mg.get("month") == cur_month else None,
        "partial_month": bool(mg.get("partial", False)) if mg.get("month") == cur_month else None,
        "last_modbus_date": mg.get("last_date") if mg.get("month") == cur_month else None,
        "previous_month": prev_key if isinstance(prev_rec, dict) else None,
        "previous_month_grid_kwh": prev_rec.get("kwh") if isinstance(prev_rec, dict) else None,
        "previous_month_started_at": prev_rec.get("started_at") if isinstance(prev_rec, dict) else None,
        "previous_month_partial": bool(prev_rec.get("partial", False)) if isinstance(prev_rec, dict) else None,
    }


def format_grid_summary_block(
    state: dict,
    now: datetime.datetime,
    metrics: dict,
    stats: dict,
) -> str:
    info = get_monthly_grid_summary(state, now, metrics, stats)
    today_val = info["today_grid_kwh"]
    mtd_val = info["month_to_date_grid_kwh"]
    today_txt = f"{today_val:.1f} кВт·год" if today_val is not None else "немає даних"
    day_short = now.strftime("%d.%m")
    m_name = info["month_name_uk"]
    partial = bool(info["partial_month"])
    started_at = info["started_at"] or ""
    start_short = f"{started_at[8:10]}.{started_at[5:7]}" if len(started_at) == 10 else f"01.{now:%m}"

    lines: list[str] = []
    if info["is_last_day_of_month"]:
        lines.append("Споживання з мережі (Grid, не EPS) — підсумок місяця:")
        lines.append(f"• За сьогодні ({day_short}): {today_txt}")
        if mtd_val is not None:
            period = (
                f"з {start_short}, неповний місяць"
                if partial
                else f"01.{now:%m}–{day_short}"
            )
            lines.append(
                f"• Усього за {m_name} {now.year} ({period}, станом на {now:%H:%M}; "
                f"до 24:00 ще нараховується): {mtd_val:.1f} кВт·год"
            )
        else:
            lines.append(f"• Усього за {m_name} {now.year}: немає накопичених даних")
    else:
        lines.append("Споживання з мережі (Grid, не EPS):")
        lines.append(f"• За сьогодні ({day_short}): {today_txt}")
        if mtd_val is not None:
            if partial:
                lines.append(
                    f"• З {start_short} по {day_short} (неповний місяць): {mtd_val:.1f} кВт·год"
                )
            elif now.day == 1:
                lines.append(f"• З 1-го числа ({day_short}): {mtd_val:.1f} кВт·год")
            else:
                lines.append(
                    f"• З 1-го числа (01.{now:%m}–{day_short}): {mtd_val:.1f} кВт·год"
                )
        else:
            lines.append("• З 1-го числа: немає накопичених даних")

    if now.day == 1 and info["previous_month_grid_kwh"] is not None:
        pm_y, pm_m = info["previous_month"].split("-")
        pm_name = MONTHS_UK[int(pm_m)]
        pm_kwh = info["previous_month_grid_kwh"]
        pm_start = info["previous_month_started_at"] or ""
        pm_s_short = f"{pm_start[8:10]}.{pm_start[5:7]}" if len(pm_start) == 10 else f"01.{pm_m}"
        period = f"з {pm_s_short} до 24:00" if info["previous_month_partial"] else "увесь місяць до 24:00"
        lines.append(f"• Повний підсумок за {pm_name} {pm_y} ({period}): {pm_kwh:.1f} кВт·год")

    return "\n".join(lines)
