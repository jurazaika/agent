import datetime

from . import config
from .constants import MONTHS_UK
from .tariff import _valid_tariff_kwh, tariff_cost_fields
from .telegram import enqueue_telegram
from .utils import format_duration_minutes, to_float


def aggregate_archive_days(
    archive: dict,
    start_date: datetime.date,
    end_date: datetime.date,
) -> dict:
    days = archive.get("days") if isinstance(archive, dict) else {}
    if not isinstance(days, dict):
        days = {}
    energy_totals = {"grid": 0.0, "load": 0.0, "charge": 0.0, "discharge": 0.0}
    energy_seen = {k: False for k in energy_totals}
    outage_seen = False
    outage_count = 0
    outage_minutes = 0
    min_soc = max_soc = max_load_kw = max_bat_t = soh = None
    min_volt = max_volt = max_inv_t = None
    zero_volt_checks = 0
    grid_lost_checks = 0
    tariff_day = 0.0
    tariff_night = 0.0
    tariff_days = 0
    days_with_data = 0
    missing_dates: list[str] = []
    expected_days = 0
    cursor = start_date
    while cursor <= end_date:
        expected_days += 1
        rec = days.get(cursor.isoformat())
        if not isinstance(rec, dict):
            missing_dates.append(cursor.isoformat())
            cursor += datetime.timedelta(days=1)
            continue
        days_with_data += 1
        energy = rec.get("energy_kwh") if isinstance(rec.get("energy_kwh"), dict) else {}
        for key in energy_totals:
            val = to_float(energy.get(key))
            if val is not None:
                energy_totals[key] += val
                energy_seen[key] = True
        outage = rec.get("outage") if isinstance(rec.get("outage"), dict) else None
        if outage is not None:
            outage_seen = True
            outage_count += int(to_float(outage.get("count")) or 0)
            outage_minutes += int(to_float(outage.get("total_duration_min")) or 0)
        val = to_float(rec.get("min_soc"))
        if val is not None:
            min_soc = val if min_soc is None else min(min_soc, val)
        val = to_float(rec.get("max_soc"))
        if val is not None:
            max_soc = val if max_soc is None else max(max_soc, val)
        val = to_float(rec.get("max_load_kw"))
        if val is not None:
            max_load_kw = val if max_load_kw is None else max(max_load_kw, val)
        val = to_float(rec.get("max_bat_t"))
        if val is not None:
            max_bat_t = val if max_bat_t is None else max(max_bat_t, val)
        val = to_float(rec.get("min_volt"))
        if val is not None:
            min_volt = val if min_volt is None else min(min_volt, val)
        val = to_float(rec.get("max_volt"))
        if val is not None:
            max_volt = val if max_volt is None else max(max_volt, val)
        val = to_float(rec.get("max_inv_t"))
        if val is not None:
            max_inv_t = val if max_inv_t is None else max(max_inv_t, val)
        val = to_float(rec.get("zero_volt_checks"))
        if val is not None:
            zero_volt_checks += int(val)
        val = to_float(rec.get("grid_lost_checks"))
        if val is not None:
            grid_lost_checks += int(val)
        tk = _valid_tariff_kwh(rec)
        if tk is not None:
            tariff_day += tk["day_kwh"]
            tariff_night += tk["night_kwh"]
            tariff_days += 1
        val = to_float(rec.get("soh"))
        if val is not None:
            soh = val
        cursor += datetime.timedelta(days=1)
    return {
        "start": start_date.isoformat(),
        "end": end_date.isoformat(),
        "expected_days": expected_days,
        "days_with_data": days_with_data,
        "missing_dates": missing_dates,
        "energy": {
            k: (round(energy_totals[k], 3) if energy_seen[k] else None)
            for k in energy_totals
        },
        "outage_seen": outage_seen,
        "outage_count": outage_count,
        "outage_minutes": outage_minutes,
        "min_soc": min_soc,
        "max_soc": max_soc,
        "max_load_kw": max_load_kw,
        "max_bat_t": max_bat_t,
        "min_volt": min_volt,
        "max_volt": max_volt,
        "max_inv_t": max_inv_t,
        "zero_volt_checks": zero_volt_checks,
        "grid_lost_checks": grid_lost_checks,
        "tariff": (
            {
                "day_kwh": round(tariff_day, 2),
                "night_kwh": round(tariff_night, 2),
                "total_kwh": round(tariff_day + tariff_night, 2),
                "days": tariff_days,
            }
            if tariff_days > 0
            else None
        ),
        "soh": soh,
    }


def _combine_date_at_hour(day: datetime.date, hour: int, tz=None) -> datetime.datetime:
    if tz is not None:
        return datetime.datetime.combine(day, datetime.time(hour=hour), tzinfo=tz)
    return datetime.datetime.combine(day, datetime.time(hour=hour))


def weekly_digest_period(now: datetime.datetime) -> tuple[datetime.date, datetime.date]:
    """Останній завершений календарний тиждень (Пн–Нд)."""
    monday = now.date() - datetime.timedelta(days=now.weekday())
    end_date = monday - datetime.timedelta(days=1)
    start_date = end_date - datetime.timedelta(days=6)
    return start_date, end_date


def monthly_digest_period(now: datetime.datetime) -> tuple[datetime.date, datetime.date]:
    """Попередній календарний місяць."""
    first_current = now.date().replace(day=1)
    end_date = first_current - datetime.timedelta(days=1)
    start_date = end_date.replace(day=1)
    return start_date, end_date


def weekly_digest_key(now: datetime.datetime) -> str:
    start_date, end_date = weekly_digest_period(now)
    return f"{start_date.isoformat()}..{end_date.isoformat()}"


def monthly_digest_key(now: datetime.datetime) -> str:
    start_date, _ = monthly_digest_period(now)
    return start_date.strftime("%Y-%m")


def _weekly_digest_due(now: datetime.datetime) -> bool:
    monday = now.date() - datetime.timedelta(days=now.weekday())
    return now >= _combine_date_at_hour(monday, config.WEEKLY_REPORT_HOUR, now.tzinfo)


def _monthly_digest_due(now: datetime.datetime) -> bool:
    first_current = now.date().replace(day=1)
    return now >= _combine_date_at_hour(first_current, config.MONTHLY_REPORT_HOUR, now.tzinfo)


def should_send_weekly_digest(now: datetime.datetime, state: dict) -> bool:
    if not config.WEEKLY_DIGEST_ENABLED or state.get("last_weekly_report_key") == weekly_digest_key(now):
        return False
    return _weekly_digest_due(now)


def should_send_monthly_digest(now: datetime.datetime, state: dict) -> bool:
    if not config.MONTHLY_DIGEST_ENABLED or state.get("last_monthly_report_key") == monthly_digest_key(now):
        return False
    return _monthly_digest_due(now)


def _fmt_kwh_value(value: float | None) -> str:
    return f"{value:.1f} кВт·год" if value is not None else "—"


def _format_digest_text(
    title: str,
    agg: dict,
    prev_agg: dict | None,
    prev_label: str,
) -> str:
    lines = [
        title,
        f"• Днів з даними: {agg['days_with_data']}/{agg['expected_days']}",
    ]
    missing = agg.get("missing_dates") or []
    if missing:
        shown = [datetime.date.fromisoformat(d).strftime("%d.%m") for d in missing[:7]]
        suffix = f" та ще {len(missing) - 7}" if len(missing) > 7 else ""
        lines.append(f"• Немає даних: {', '.join(shown)}{suffix}")

    for key, label in (
        ("grid", "З мережі"),
        ("load", "Навантаження"),
        ("charge", "Заряд АКБ"),
        ("discharge", "Розряд АКБ"),
    ):
        val = agg["energy"].get(key)
        line = f"• {label}: {_fmt_kwh_value(val)}"
        if prev_agg is not None and val is not None:
            prev_val = prev_agg["energy"].get(key)
            if prev_val is not None:
                line += f" ({prev_label}: {prev_val:.1f}, {val - prev_val:+.1f})"
        lines.append(line)

    tariff = agg.get("tariff")
    if config.TARIFF_ENABLED and isinstance(tariff, dict) and tariff.get("day_kwh") is not None:
        tariff_line = (
            f"• З мережі за зонами: день {tariff['day_kwh']:.1f}, "
            f"ніч {tariff['night_kwh']:.1f} кВт·год"
        )
        cost = tariff_cost_fields(tariff["day_kwh"], tariff["night_kwh"])
        if cost:
            tariff_line += f" (вартість {cost['total_cost']:.2f} {cost['currency']})"
        lines.append(tariff_line)

    if agg.get("outage_seen"):
        mins = int(agg.get("outage_minutes") or 0)
        dur = format_duration_minutes(mins) if mins > 0 else "0 хв"
        lines.append(f"• Відключення: {agg.get('outage_count', 0)}, сумарно {dur}")
    else:
        lines.append("• Відключення: —")
    if int(agg.get("grid_lost_checks") or 0) > 0:
        lines.append(f"• Мережа: {int(agg['grid_lost_checks'])} відключень")

    if agg.get("min_soc") is not None or agg.get("max_soc") is not None:
        min_s = agg.get("min_soc")
        max_s = agg.get("max_soc")
        if min_s is not None and max_s is not None:
            lines.append(f"• SoC: min {min_s:.0f}% / max {max_s:.0f}%")
        else:
            soc_val = f"{min_s:.0f}%" if min_s is not None else f"{max_s:.0f}%"
            lines.append(f"• SoC: {soc_val}")
    if agg.get("max_load_kw") is not None or agg.get("max_bat_t") is not None:
        extras = []
        if agg.get("max_load_kw") is not None:
            extras.append(f"макс. навантаження {agg['max_load_kw']:.2f} кВт")
        if agg.get("max_bat_t") is not None:
            extras.append(f"макс. T АКБ {agg['max_bat_t']:.1f} °C")
        lines.append(f"• Піки: {', '.join(extras)}")
    if agg.get("min_volt") is not None or agg.get("max_volt") is not None:
        min_v = agg.get("min_volt")
        max_v = agg.get("max_volt")
        if min_v is not None and max_v is not None:
            lines.append(f"• Напряження: min {min_v:.1f} V / max {max_v:.1f} V")
        else:
            val = min_v if min_v is not None else max_v
            lines.append(f"• Напряження: {'min ' if min_v is not None else 'max '}{val:.1f} V")
    if agg.get("max_inv_t") is not None:
        lines.append(f"• T інвертора: max {agg['max_inv_t']:.1f} °C")
    if int(agg.get("zero_volt_checks") or 0) > 0:
        lines.append(f"• Нульових перевірок Volt: {int(agg['zero_volt_checks'])}")
    if agg.get("soh") is not None:
        lines.append(f"• SOH: {agg['soh']:.0f}%")
    return "\n".join(lines)


def build_weekly_digest(archive: dict, now: datetime.datetime) -> str | None:
    start_date, end_date = weekly_digest_period(now)
    agg = aggregate_archive_days(archive, start_date, end_date)
    if agg["days_with_data"] == 0:
        return None
    prev = aggregate_archive_days(
        archive,
        start_date - datetime.timedelta(days=7),
        end_date - datetime.timedelta(days=7),
    )
    prev_arg = prev if prev["days_with_data"] > 0 else None
    title = (
        f"FoxESS — тижневий підсумок "
        f"({start_date.strftime('%d.%m.%Y')}–{end_date.strftime('%d.%m.%Y')}):"
    )
    return _format_digest_text(title, agg, prev_arg, "попередній тиждень")


def build_monthly_digest(archive: dict, now: datetime.datetime) -> str | None:
    start_date, end_date = monthly_digest_period(now)
    agg = aggregate_archive_days(archive, start_date, end_date)
    if agg["days_with_data"] == 0:
        return None
    prev_end = start_date - datetime.timedelta(days=1)
    prev_start = prev_end.replace(day=1)
    prev = aggregate_archive_days(archive, prev_start, prev_end)
    prev_arg = prev if prev["days_with_data"] > 0 else None
    title = f"FoxESS — підсумок за {MONTHS_UK[end_date.month]} {end_date.year}:"
    return _format_digest_text(title, agg, prev_arg, "попередній місяць")


def maybe_enqueue_digests(
    state: dict,
    archive: dict,
    now: datetime.datetime,
    allow_tg: bool = True,
) -> list[str]:
    enqueued: list[str] = []
    if should_send_weekly_digest(now, state):
        text = build_weekly_digest(archive, now)
        if text:
            key = weekly_digest_key(now)
            enqueue_telegram(
                state,
                text,
                label="WEEKLY",
                now=now,
                dedup_key=f"weekly_digest.{key}",
                allow_tg=allow_tg,
            )
            if allow_tg:
                state["last_weekly_report_key"] = key
            enqueued.append("weekly")
            print(f"[DIGEST {now.strftime('%Y-%m-%d %H:%M:%S')}] weekly {key}")
    if should_send_monthly_digest(now, state):
        text = build_monthly_digest(archive, now)
        if text:
            key = monthly_digest_key(now)
            enqueue_telegram(
                state,
                text,
                label="MONTHLY",
                now=now,
                dedup_key=f"monthly_digest.{key}",
                allow_tg=allow_tg,
            )
            if allow_tg:
                state["last_monthly_report_key"] = key
            enqueued.append("monthly")
            print(f"[DIGEST {now.strftime('%Y-%m-%d %H:%M:%S')}] monthly {key}")
    return enqueued
