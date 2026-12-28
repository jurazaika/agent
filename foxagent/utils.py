import os
import re
from pathlib import Path


def parse_hhmm_minutes(raw, default_minutes: int = 0) -> int:
    """Парсить 'HH:MM' у хвилини від 00:00; некоректне значення → default."""
    if isinstance(raw, str):
        m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", raw)
        if m:
            hh, mm = int(m.group(1)), int(m.group(2))
            if 0 <= hh <= 23 and 0 <= mm <= 59:
                return hh * 60 + mm
    return default_minutes


def fmt_hhmm(minutes: int) -> str:
    minutes = int(minutes) % (24 * 60)
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def to_float(value) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def is_enabled(value, default: bool = True) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def fmt_hm(t: dict | None) -> str:
    if not isinstance(t, dict):
        return "??:??"
    try:
        return f"{int(t['hour']):02d}:{int(t['minute']):02d}"
    except (KeyError, TypeError, ValueError):
        return "??:??"


def format_duration_minutes(total_minutes: int) -> str:
    mins = max(1, int(total_minutes))
    hours, rem = divmod(mins, 60)
    if hours == 0:
        return f"{rem} хв"
    if rem == 0:
        return f"{hours} год"
    return f"{hours} год {rem} хв"


def update_min(stats: dict, key: str, value: float | None) -> None:
    if value is None:
        return
    cur = stats.get(key)
    stats[key] = value if cur is None else min(cur, value)


def update_max(stats: dict, key: str, value: float | None) -> None:
    if value is None:
        return
    cur = stats.get(key)
    stats[key] = value if cur is None else max(cur, value)


def atomic_write_text(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
