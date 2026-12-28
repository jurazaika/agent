import datetime
import json
from pathlib import Path

from . import config
from .utils import fmt_hhmm, to_float


def _tariff_naive(dt: datetime.datetime) -> datetime.datetime:
    """Локальний настінний час без tzinfo (history зберігає локальний час із зсувом)."""
    return dt.replace(tzinfo=None) if dt.tzinfo is not None else dt


def _night_intervals_for_day(
    day: datetime.date,
    night_start_min: int,
    night_end_min: int,
) -> list[tuple[datetime.datetime, datetime.datetime]]:
    midnight = datetime.datetime.combine(day, datetime.time(0, 0))
    if night_start_min == night_end_min:
        return []
    if night_start_min < night_end_min:
        return [(
            midnight + datetime.timedelta(minutes=night_start_min),
            midnight + datetime.timedelta(minutes=night_end_min),
        )]
    return [
        (midnight + datetime.timedelta(minutes=night_start_min), midnight + datetime.timedelta(days=1)),
        (midnight, midnight + datetime.timedelta(minutes=night_end_min)),
    ]


def is_night_tariff_time(
    dt: datetime.datetime,
    night_start_min: int | None = None,
    night_end_min: int | None = None,
) -> bool:
    ns = config.TARIFF_NIGHT_START_MIN if night_start_min is None else night_start_min
    ne = config.TARIFF_NIGHT_END_MIN if night_end_min is None else night_end_min
    sec = dt.hour * 3600 + dt.minute * 60 + dt.second + dt.microsecond / 1_000_000
    start_s = ns * 60
    end_s = ne * 60
    if ns == ne:
        return False
    if ns < ne:
        return start_s <= sec < end_s
    return sec >= start_s or sec < end_s


def split_interval_tariff_seconds(
    start: datetime.datetime,
    end: datetime.datetime,
    night_start_min: int | None = None,
    night_end_min: int | None = None,
) -> tuple[float, float]:
    """Повертає (day_sec, night_sec) для інтервалу [start, end) у локальному часі."""
    ns = config.TARIFF_NIGHT_START_MIN if night_start_min is None else night_start_min
    ne = config.TARIFF_NIGHT_END_MIN if night_end_min is None else night_end_min
    if end <= start:
        return 0.0, 0.0
    total = (end - start).total_seconds()
    night = 0.0
    day = start.date()
    last_day = (end - datetime.timedelta(microseconds=1)).date()
    while day <= last_day:
        for a, b in _night_intervals_for_day(day, ns, ne):
            lo = max(start, a)
            hi = min(end, b)
            if hi > lo:
                night += (hi - lo).total_seconds()
        day += datetime.timedelta(days=1)
    night = max(0.0, min(total, night))
    return total - night, night


def load_tariff_history_samples(path: Path | None = None) -> list[tuple[datetime.datetime, float]]:
    """Читає з history.jsonl пари (локальний час, gridConsumption кВт·год)."""
    target = Path(path) if path is not None else config.HISTORY_FILE
    samples: list[tuple[datetime.datetime, float]] = []
    if not target.exists():
        return samples
    try:
        raw = target.read_text(encoding="utf-8")
    except OSError as exc:
        print(f"[TARIFF WARN] не вдалося прочитати {target.name}: {exc}")
        return samples
    for line in raw.splitlines():
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
            dt = datetime.datetime.fromisoformat(rec["t"])
            gc = to_float((rec.get("cnt") or {}).get("gridConsumption"))
        except (ValueError, KeyError, TypeError, AttributeError, json.JSONDecodeError):
            continue
        if gc is None or gc < 0:
            continue
        samples.append((_tariff_naive(dt), gc))
    samples.sort(key=lambda x: x[0])
    return samples


def compute_tariff_split_from_samples(
    samples: list[tuple[datetime.datetime, float]],
    start: datetime.datetime,
    end: datetime.datetime,
    night_start_min: int | None = None,
    night_end_min: int | None = None,
) -> dict:
    """Розподіляє приріст gridConsumption між денною і нічною зонами за інтервалами.

    Приріст між сусідніми записами ділиться пропорційно тривалості частин інтервалу
    в кожній зоні (з урахуванням меж вікна [start, end)). Падіння лічильника
    обробляються як у monthly_grid: одиничний хибний нуль ігнорується, справжнє
    скидання підтверджується TARIFF_RESET_CONFIRM_SAMPLES записами нижче anchor.
    """
    ns = config.TARIFF_NIGHT_START_MIN if night_start_min is None else night_start_min
    ne = config.TARIFF_NIGHT_END_MIN if night_end_min is None else night_end_min
    start = _tariff_naive(start)
    end = _tariff_naive(end)
    out = {"day_kwh": 0.0, "night_kwh": 0.0, "total_kwh": 0.0, "intervals": 0, "skipped_jumps": 0}
    if end <= start or not samples:
        return out

    by_ts: dict[datetime.datetime, float] = {}
    for t, gc in samples:
        gv = to_float(gc)
        if gv is None or gv < 0:
            continue
        by_ts[_tariff_naive(t)] = gv
    points = sorted(by_ts.items(), key=lambda x: x[0])
    if len(points) < 2:
        return out

    day_kwh = 0.0
    night_kwh = 0.0
    intervals = 0
    skipped_jumps = 0
    max_kw = config.TARIFF_MAX_POWER_KW if config.TARIFF_MAX_POWER_KW and config.TARIFF_MAX_POWER_KW > 0 else 20.0

    def add_interval(t1: datetime.datetime, g1: float, t2: datetime.datetime, g2: float) -> None:
        nonlocal day_kwh, night_kwh, intervals, skipped_jumps
        total_sec = (t2 - t1).total_seconds()
        if total_sec <= 0:
            return
        delta = g2 - g1
        if delta < 0:
            return
        lo = max(t1, start)
        hi = min(t2, end)
        if hi <= lo:
            return
        if delta > max_kw * total_sec / 3600.0 + 0.25:
            skipped_jumps += 1
            return
        intervals += 1
        if delta <= 0:
            return
        day_sec, night_sec = split_interval_tariff_seconds(lo, hi, ns, ne)
        if day_sec > 0:
            day_kwh += delta * day_sec / total_sec
        if night_sec > 0:
            night_kwh += delta * night_sec / total_sec

    anchor_t, anchor_gc = points[0]
    pending: tuple[datetime.datetime, float] | None = None
    for t, gc in points[1:]:
        if gc < anchor_gc - 1e-9:
            if pending is None:
                pending = (t, gc)
            else:
                # Другий послідовний запис нижче anchor — підтверджене скидання.
                low_t, low_gc = pending
                anchor_t, anchor_gc = low_t, low_gc
                pending = None
                if gc >= anchor_gc:
                    add_interval(anchor_t, anchor_gc, t, gc)
                    anchor_t, anchor_gc = t, gc
                else:
                    pending = (t, gc)
            continue
        # gc >= anchor_gc: якщо був pending — це хибний нуль, інтервал від anchor.
        pending = None
        add_interval(anchor_t, anchor_gc, t, gc)
        anchor_t, anchor_gc = t, gc

    total = day_kwh + night_kwh
    out.update(
        day_kwh=round(day_kwh, 2),
        night_kwh=round(night_kwh, 2),
        total_kwh=round(total, 2),
        intervals=intervals,
        skipped_jumps=skipped_jumps,
    )
    return out


def compute_tariff_split(
    start: datetime.datetime,
    end: datetime.datetime,
    extra_points: list[tuple[datetime.datetime, float]] | None = None,
    path: Path | None = None,
    night_start_min: int | None = None,
    night_end_min: int | None = None,
) -> dict:
    samples = load_tariff_history_samples(path)
    if extra_points:
        samples = list(samples) + list(extra_points)
    return compute_tariff_split_from_samples(samples, start, end, night_start_min, night_end_min)


def compute_day_tariff_kwh(
    day_str: str,
    samples: list[tuple[datetime.datetime, float]] | None = None,
    path: Path | None = None,
) -> dict | None:
    """Повний календарний день (00:00–24:00): словник day_kwh/night_kwh або None."""
    try:
        day = datetime.date.fromisoformat(str(day_str))
    except (TypeError, ValueError):
        return None
    if samples is None:
        samples = load_tariff_history_samples(path)
    start = datetime.datetime.combine(day, datetime.time(0, 0))
    end = start + datetime.timedelta(days=1)
    split = compute_tariff_split_from_samples(samples, start, end)
    if split["intervals"] <= 0:
        return None
    return {"day_kwh": split["day_kwh"], "night_kwh": split["night_kwh"]}


def _valid_tariff_kwh(record) -> dict | None:
    if not isinstance(record, dict):
        return None
    tk = record.get("tariff_kwh")
    if not isinstance(tk, dict):
        return None
    day = to_float(tk.get("day_kwh"))
    night = to_float(tk.get("night_kwh"))
    if day is None or night is None or day < 0 or night < 0:
        return None
    return {"day_kwh": round(day, 2), "night_kwh": round(night, 2)}


def backfill_archive_tariffs(
    archive: dict,
    now: datetime.datetime,
    path: Path | None = None,
) -> int:
    """Доповнює завершені дні архіву tariff_kwh з history.jsonl (лише якщо є дані)."""
    days = archive.get("days") if isinstance(archive, dict) else None
    if not isinstance(days, dict) or not days:
        return 0
    today_str = _tariff_naive(now).strftime("%Y-%m-%d")
    samples = load_tariff_history_samples(path)
    changed = 0
    for date_str, rec in days.items():
        if not isinstance(date_str, str) or not isinstance(rec, dict):
            continue
        if date_str >= today_str:
            continue
        if _valid_tariff_kwh(rec) is not None:
            continue
        tk = compute_day_tariff_kwh(date_str, samples=samples)
        if tk is None:
            continue
        rec["tariff_kwh"] = tk
        changed += 1
    return changed


def tariff_cost_fields(day_kwh, night_kwh) -> dict:
    """Вартість за денним і нічним тарифом; порожній dict, якщо тарифи не задані."""
    day_val = to_float(day_kwh)
    night_val = to_float(night_kwh)
    if day_val is None or night_val is None:
        return {}
    if config.TARIFF_DAY_RATE is None or config.TARIFF_NIGHT_RATE is None:
        return {}
    day_cost = round(day_val * config.TARIFF_DAY_RATE, 2)
    night_cost = round(night_val * config.TARIFF_NIGHT_RATE, 2)
    return {
        "day_cost": day_cost,
        "night_cost": night_cost,
        "total_cost": round(day_cost + night_cost, 2),
        "currency": config.TARIFF_CURRENCY,
    }


def build_tariff_summary(
    now: datetime.datetime,
    archive: dict | None = None,
    metrics: dict | None = None,
    history_path: Path | None = None,
    samples: list[tuple[datetime.datetime, float]] | None = None,
) -> dict | None:
    """Денна/нічна оцінка споживання з мережі: сьогодні та з початку місяця."""
    if not config.TARIFF_ENABLED:
        return None
    now_naive = _tariff_naive(now)
    today = now_naive.date()
    if samples is None:
        samples = load_tariff_history_samples(history_path)
    extra_points: list[tuple[datetime.datetime, float]] = []
    if isinstance(metrics, dict):
        gc = to_float(metrics.get("gridConsumption"))
        if gc is not None and gc >= 0:
            extra_points.append((now_naive, gc))
    today_start = datetime.datetime.combine(today, datetime.time(0, 0))
    today_split = compute_tariff_split_from_samples(
        list(samples) + extra_points, today_start, now_naive
    )
    today_has = today_split["intervals"] > 0

    today_block: dict = {
        "date": today.isoformat(),
        "has_data": today_has,
        "day_kwh": today_split["day_kwh"] if today_has else None,
        "night_kwh": today_split["night_kwh"] if today_has else None,
        "total_kwh": today_split["total_kwh"] if today_has else None,
    }
    if today_has:
        today_block.update(tariff_cost_fields(today_block["day_kwh"], today_block["night_kwh"]))

    days = archive.get("days") if isinstance(archive, dict) else None
    if not isinstance(days, dict):
        days = {}
    m_day = 0.0
    m_night = 0.0
    days_with = 0
    first_date: datetime.date | None = None
    last_date: datetime.date | None = None
    for dnum in range(1, today.day + 1):
        d = datetime.date(today.year, today.month, dnum)
        if d == today:
            if not today_has:
                continue
            dk, nk = today_split["day_kwh"], today_split["night_kwh"]
        else:
            tk = _valid_tariff_kwh(days.get(d.isoformat()))
            if tk is None:
                tk = compute_day_tariff_kwh(d.isoformat(), samples=samples)
            if tk is None:
                continue
            dk, nk = tk["day_kwh"], tk["night_kwh"]
        m_day += dk
        m_night += nk
        days_with += 1
        if first_date is None:
            first_date = d
        last_date = d

    m_day = round(m_day, 2)
    m_night = round(m_night, 2)
    month_block: dict = {
        "month": today.strftime("%Y-%m"),
        "has_data": days_with > 0,
        "days_expected": today.day,
        "days_with_data": days_with,
        "first_date": first_date.isoformat() if first_date else None,
        "last_date": last_date.isoformat() if last_date else None,
        "partial": days_with < today.day,
        "day_kwh": m_day if days_with > 0 else None,
        "night_kwh": m_night if days_with > 0 else None,
        "total_kwh": round(m_day + m_night, 2) if days_with > 0 else None,
    }
    if days_with > 0:
        month_block.update(tariff_cost_fields(m_day, m_night))
    return {
        "enabled": True,
        "estimated": True,
        "source": "gridConsumption counter (history.jsonl + daily archive), оцінка",
        "night_start": fmt_hhmm(config.TARIFF_NIGHT_START_MIN),
        "night_end": fmt_hhmm(config.TARIFF_NIGHT_END_MIN),
        "currency": config.TARIFF_CURRENCY,
        "rates": {
            "day": config.TARIFF_DAY_RATE,
            "night": config.TARIFF_NIGHT_RATE,
            "configured": config.TARIFF_DAY_RATE is not None and config.TARIFF_NIGHT_RATE is not None,
        },
        "today": today_block,
        "month": month_block,
    }


def _format_tariff_kwh_part(item: dict, currency: str) -> str:
    day = item.get("day_kwh")
    night = item.get("night_kwh")
    if day is None or night is None:
        return "немає даних"
    total = item.get("total_kwh")
    if total is None:
        total = round(day + night, 2)
    text = f"день {day:.2f} + ніч {night:.2f} = {total:.2f} кВт·год"
    if item.get("total_cost") is not None:
        text += (
            f"; {item['total_cost']:.2f} {currency} "
            f"(день {item['day_cost']:.2f}, ніч {item['night_cost']:.2f})"
        )
    return text


def _short_dm(iso_date: str | None) -> str:
    if isinstance(iso_date, str) and len(iso_date) >= 10:
        return f"{iso_date[8:10]}.{iso_date[5:7]}"
    return "?"


def format_tariff_summary_block(summary: dict | None) -> str:
    if not isinstance(summary, dict) or not summary.get("enabled"):
        return ""
    ns = summary.get("night_start") or fmt_hhmm(config.TARIFF_NIGHT_START_MIN)
    ne = summary.get("night_end") or fmt_hhmm(config.TARIFF_NIGHT_END_MIN)
    currency = summary.get("currency") or config.TARIFF_CURRENCY
    rates = summary.get("rates") if isinstance(summary.get("rates"), dict) else {}
    lines = [
        "Споживання з мережі за тарифними зонами "
        f"(ніч {ns}–{ne}, оцінка за лічильником інвертора):"
    ]
    today = summary.get("today") if isinstance(summary.get("today"), dict) else {}
    today_label = _short_dm(today.get("date"))
    if today.get("has_data"):
        lines.append(f"• Сьогодні ({today_label}): {_format_tariff_kwh_part(today, currency)}")
    else:
        lines.append(f"• Сьогодні ({today_label}): немає даних")

    month = summary.get("month") if isinstance(summary.get("month"), dict) else {}
    if month.get("has_data"):
        first = _short_dm(month.get("first_date"))
        last = _short_dm(month.get("last_date"))
        dd = int(to_float(month.get("days_with_data")) or 0)
        de = int(to_float(month.get("days_expected")) or 0)
        if month.get("partial"):
            period = f"з {first} по {last}, дані за {dd} з {de} дн."
        else:
            period = f"{first}–{last}"
        lines.append(f"• За місяць ({period}): {_format_tariff_kwh_part(month, currency)}")
    else:
        lines.append("• За місяць: немає даних")

    if rates.get("configured"):
        lines.append(
            f"• Тариф: день {rates.get('day')} {currency}/кВт·год, "
            f"ніч {rates.get('night')} {currency}/кВт·год"
        )
    else:
        lines.append("• Тариф: не задано — показано лише кВт·год")
    return "\n".join(lines)
