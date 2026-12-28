import datetime
import json
import os
from pathlib import Path

from . import config
from .alerts import diff_alerts, unique_alerts
from .constants import COUNTER_KEYS, INVERTER_TODAY_KEYS
from .outages import compute_day_outages, is_grid_absent
from .tariff import compute_day_tariff_kwh
from .utils import atomic_write_text, to_float, update_max, update_min


def update_daily_stats(
    state: dict,
    today_str: str,
    ts_short: str,
    metrics: dict,
    alerts: list[str],
    change_events: list[str],
) -> dict:
    stats = state.get("daily_stats") or {}
    if stats.get("date") != today_str:
        stats = {
            "date": today_str,
            "checks": 0,
            "zero_volt_checks": 0,
            "grid_lost_checks": 0,
            "min_soc": None,
            "max_soc": None,
            "min_volt": None,
            "max_volt": None,
            "max_grid_kw": None,
            "max_load_kw": None,
            "max_bat_t": None,
            "max_inv_t": None,
            "start_counters": {},
            "last_counters": {},
            "last_inverter_today": {},
            "last_soh": None,
            "events": [],
        }

    stats["checks"] = int(stats.get("checks", 0)) + 1

    if metrics:
        update_min(stats, "min_soc", to_float(metrics.get("SoC")))
        update_max(stats, "max_soc", to_float(metrics.get("SoC")))

        rvolt = to_float(metrics.get("RVolt"))
        if rvolt is not None:
            if is_grid_absent(metrics, state):
                stats["zero_volt_checks"] = int(stats.get("zero_volt_checks", 0)) + 1
            elif rvolt > 0:
                update_min(stats, "min_volt", rvolt)
                update_max(stats, "max_volt", rvolt)

        if metrics.get("gridLostFlag"):
            stats["grid_lost_checks"] = int(stats.get("grid_lost_checks", 0)) + 1

        update_max(stats, "max_grid_kw", to_float(metrics.get("gridConsumptionPower")))
        update_max(stats, "max_load_kw", to_float(metrics.get("loadsPower")))
        update_max(stats, "max_bat_t", to_float(metrics.get("batTemperature")))
        update_max(stats, "max_inv_t", to_float(metrics.get("invTemperation")))

        start_c = stats.setdefault("start_counters", {})
        last_c = stats.setdefault("last_counters", {})
        for key in COUNTER_KEYS:
            val = to_float(metrics.get(key))
            if val is not None:
                start_c.setdefault(key, val)
                last_c[key] = val

        last_today = stats.setdefault("last_inverter_today", {})
        for key in INVERTER_TODAY_KEYS:
            val = to_float(metrics.get(key))
            if val is not None:
                last_today[key] = val
        soh = to_float(metrics.get("SOH"))
        if soh is not None:
            stats["last_soh"] = soh

    events = stats.setdefault("events", [])
    for e in change_events:
        events.append(f"{ts_short} [ЗМІНА] {e}")
    _, _, alerts_changed = diff_alerts(state.get("last_alerts"), alerts)
    if alerts_changed:
        for a in unique_alerts(alerts):
            events.append(f"{ts_short} [АЛЕРТ] {a['message']}")
    if len(events) > 25:
        stats["events"] = events[-25:]

    state["daily_stats"] = stats
    return stats


def counter_delta(start: dict, last: dict, key: str) -> float | None:
    s = to_float(start.get(key))
    e = to_float(last.get(key))
    if s is None or e is None or e < s:
        return None
    return round(e - s, 3)


def _normalize_archive_day(record, fallback_date: str | None = None) -> dict | None:
    if not isinstance(record, dict):
        return None
    date_str = record.get("date") or fallback_date
    if not isinstance(date_str, str):
        return None
    try:
        datetime.date.fromisoformat(date_str)
    except ValueError:
        return None
    out = dict(record)
    out["date"] = date_str
    out["complete"] = True
    return out


def _serialize_archive_days(days: dict) -> str:
    lines = []
    for date_str in sorted(days):
        rec = days.get(date_str)
        if isinstance(rec, dict):
            lines.append(json.dumps(rec, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
    return "\n".join(lines) + ("\n" if lines else "")


def _backup_archive_file(target: Path) -> None:
    """Зберігає поточну версію архіву у <target>.bak перед переписом."""
    backup = target.with_name(target.name + ".bak")
    try:
        data = target.read_bytes()
        with open(backup, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
    except OSError as exc:
        print(f"[ARCHIVE WARN] {backup}: {exc}")


def load_daily_archive(path: Path | None = None) -> dict:
    """Читає JSONL-архів (один завершений день на рядок).

    Пошкоджені рядки пропускаються, дублікати дат — останній запис перемагає.
    Якщо були пошкодження/дублікати, файл атомарно переписується вже очищеним.
    """
    target = Path(path) if path is not None else config.DAILY_ARCHIVE_FILE
    days: dict[str, dict] = {}
    bad_lines = 0
    duplicates = 0
    encoding_errors = False
    if not target.exists():
        return {"version": config.DAILY_ARCHIVE_VERSION, "days": days}
    try:
        raw_bytes = target.read_bytes()
    except OSError as exc:
        print(f"[ARCHIVE WARN] не вдалося прочитати {target.name}: {exc}")
        return {"version": config.DAILY_ARCHIVE_VERSION, "days": days}
    try:
        raw = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        raw = raw_bytes.decode("utf-8", errors="replace")
        encoding_errors = True

    for line in raw.splitlines():
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            bad_lines += 1
            continue
        normalized = _normalize_archive_day(rec)
        if normalized is None:
            bad_lines += 1
            continue
        if normalized["date"] in days:
            duplicates += 1
        days[normalized["date"]] = normalized

    if bad_lines or duplicates or encoding_errors:
        print(
            f"[ARCHIVE WARN] {target.name}: пошкоджених рядків={bad_lines}, "
            f"дублікатів={duplicates}, проблем кодування={int(encoding_errors)} — очищаю архів"
        )
        try:
            if target.exists() and target.stat().st_size > 0:
                _backup_archive_file(target)
            atomic_write_text(target, _serialize_archive_days(days))
        except OSError as exc:
            print(f"[ARCHIVE WARN] не вдалося переписати {target.name}: {exc}")
    return {"version": config.DAILY_ARCHIVE_VERSION, "days": days}


def append_daily_archive_record(record: dict, path: Path | None = None) -> bool:
    """Дописує один завершений день у JSONL-архів (append + fsync)."""
    target = Path(path) if path is not None else config.DAILY_ARCHIVE_FILE
    normalized = _normalize_archive_day(record)
    if normalized is None:
        print("[ARCHIVE WARN] відмова дописувати некоректний запис дня")
        return False
    line = json.dumps(normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
    needs_newline = False
    try:
        if target.exists() and target.stat().st_size > 0:
            with open(target, "rb") as rf:
                rf.seek(-1, os.SEEK_END)
                needs_newline = rf.read(1) != b"\n"
        payload = (("\n" if needs_newline else "") + line).encode("utf-8")
        with open(target, "ab") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        return True
    except OSError as exc:
        print(f"[ARCHIVE WARN] не вдалося дописати {target.name}: {exc}")
        return False


def build_day_record(date_str: str, stats: dict) -> dict:
    stats = stats if isinstance(stats, dict) else {}
    start_c = stats.get("start_counters") if isinstance(stats.get("start_counters"), dict) else {}
    last_c = stats.get("last_counters") if isinstance(stats.get("last_counters"), dict) else {}
    deltas: dict[str, float] = {}
    for key in COUNTER_KEYS:
        delta = counter_delta(start_c, last_c, key)
        if delta is not None:
            deltas[key] = delta

    inv_today: dict[str, float] = {}
    raw_today = stats.get("last_inverter_today")
    if isinstance(raw_today, dict):
        for key in INVERTER_TODAY_KEYS:
            val = to_float(raw_today.get(key))
            if val is not None:
                inv_today[key] = val

    energy = {
        "grid": inv_today.get("gridConsumptionToday", deltas.get("gridConsumption")),
        "load": inv_today.get("loadsToday", deltas.get("loads")),
        "charge": inv_today.get("chargeEnergyToday", deltas.get("chargeEnergyToTal")),
        "discharge": inv_today.get("dischargeEnergyToday", deltas.get("dischargeEnergyToTal")),
    }
    energy = {
        k: round(float(v), 3) if isinstance(v, (int, float)) and not isinstance(v, bool) else None
        for k, v in energy.items()
    }

    record = {
        "date": date_str,
        "checks": int(to_float(stats.get("checks")) or 0),
        "zero_volt_checks": int(to_float(stats.get("zero_volt_checks")) or 0),
        "grid_lost_checks": int(to_float(stats.get("grid_lost_checks")) or 0),
        "energy_kwh": energy,
        "counter_deltas": deltas,
        "inverter_today_kwh": inv_today,
        "soh": to_float(stats.get("last_soh")),
        "events": [str(e) for e in (stats.get("events") or [])][-10:],
        "complete": True,
    }
    for key in (
        "min_soc", "max_soc", "min_volt", "max_volt",
        "max_grid_kw", "max_load_kw", "max_bat_t", "max_inv_t",
    ):
        record[key] = to_float(stats.get(key))
    return record


def finalize_stale_daily_archive(
    archive: dict,
    now: datetime.datetime,
    state: dict,
) -> list[dict]:
    """Закриває попередній день перед скиданням daily_stats.

    Повертає лише нові записи, які треба дописати в JSONL. Якщо день уже є в архіві
    (наприклад, процес впав між append і save_state), повторно він не створюється.
    """
    days = archive.setdefault("days", {})
    today_str = now.strftime("%Y-%m-%d")
    now_iso = now.astimezone().isoformat(timespec="seconds")
    old_stats = state.get("daily_stats") if isinstance(state.get("daily_stats"), dict) else {}
    old_date = old_stats.get("date") if isinstance(old_stats.get("date"), str) else None
    outage_state = state.get("outage") if isinstance(state.get("outage"), dict) else None
    if not old_date or old_date >= today_str or old_date in days:
        return []
    try:
        datetime.date.fromisoformat(old_date)
    except ValueError:
        return []
    rec = build_day_record(old_date, old_stats)
    rec["finished_at"] = now_iso
    rec["outage"] = compute_day_outages(now, old_date, outage_state=outage_state)
    tariff_kwh = compute_day_tariff_kwh(old_date)
    if tariff_kwh is not None:
        rec["tariff_kwh"] = tariff_kwh
    days[old_date] = rec
    return [rec]
