import json
import os
from pathlib import Path

from . import config
from .alerts import normalize_alert
from .utils import atomic_write_text


def state_backup_path() -> Path:
    return config.STATE_FILE.with_name(config.STATE_FILE.name + ".bak")


def _read_state_file(path: Path) -> tuple[dict | None, str | None]:
    if not path.exists():
        return None, "файл відсутній"
    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return None, f"{exc.__class__.__name__}: {exc}"
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        return None, f"некоректний JSON ({exc.msg}, рядок {exc.lineno})"
    if not isinstance(data, dict):
        return None, f"очікувався JSON-об'єкт, отримано {type(data).__name__}"
    return data, None


def _normalize_state(data: dict) -> dict:
    warnings: list[str] = []

    def ensure_dict(key: str, default_factory) -> None:
        value = data.get(key)
        if not isinstance(value, dict):
            if key in data and value is not None:
                warnings.append(f"{key}: очікувався об'єкт — скинуто")
            data[key] = default_factory()

    ensure_dict("outage", lambda: {"active": False})
    ensure_dict("daily_stats", dict)
    ensure_dict("monthly_grid", dict)

    for key in ("last_scheduler_v3", "last_battery_soc", "last_force_charge_time"):
        value = data.get(key)
        if value is not None and not isinstance(value, dict):
            warnings.append(f"{key}: очікувався об'єкт або null — скинуто на null")
            data[key] = None

    if not isinstance(data.get("last_alerts"), list):
        if "last_alerts" in data and data["last_alerts"] is not None:
            warnings.append("last_alerts: очікувався список — скинуто")
        data["last_alerts"] = []
    data["last_alerts"] = [normalize_alert(a) for a in data["last_alerts"]]

    for key in ("last_scheduler_enable", "last_cloud_config_ts", "last_history_sample_ts",
                "last_daily_report_date", "last_daily_attempt_ts", "last_history_prune_date",
                "last_weekly_report_key", "last_monthly_report_key"):
        data.setdefault(key, None)

    if not isinstance(data.get("tg_outbox"), list):
        if "tg_outbox" in data and data["tg_outbox"] is not None:
            warnings.append("tg_outbox: очікувався список — скинуто")
        data["tg_outbox"] = []
    else:
        cleaned = [m for m in data["tg_outbox"] if isinstance(m, dict)]
        if len(cleaned) != len(data["tg_outbox"]):
            warnings.append("tg_outbox: відкинуто некоректні елементи")
            data["tg_outbox"] = cleaned

    if not isinstance(data.get("tg_sent_history"), list):
        if "tg_sent_history" in data and data["tg_sent_history"] is not None:
            warnings.append("tg_sent_history: очікувався список — скинуто")
        data["tg_sent_history"] = []
    else:
        cleaned = [m for m in data["tg_sent_history"] if isinstance(m, dict)]
        if len(cleaned) != len(data["tg_sent_history"]):
            warnings.append("tg_sent_history: відкинуто некоректні елементи")
            data["tg_sent_history"] = cleaned

    for warn in warnings:
        print(f"[STATE WARN] {warn}")
    return data


def load_state() -> dict:
    backup = state_backup_path()
    data, err = _read_state_file(config.STATE_FILE)
    if data is None:
        if config.STATE_FILE.exists():
            print(
                f"[STATE WARN] {config.STATE_FILE.name} пошкоджено ({err}) — "
                f"намагаюся відновити з {backup.name}"
            )
            backup_data, backup_err = _read_state_file(backup)
            if backup_data is not None:
                data = backup_data
                try:
                    atomic_write_text(
                        config.STATE_FILE,
                        json.dumps(data, ensure_ascii=False, indent=2),
                    )
                    print(f"[STATE WARN] стан відновлено з {backup.name}")
                except OSError as exc:
                    print(f"[STATE ERROR] не вдалося записати відновлений стан: {exc}")
            else:
                print(
                    f"[STATE WARN] резервна копія недоступна ({backup_err}) — "
                    "старт із порожнім станом"
                )
                data = {}
        else:
            # Навмисний скид стану: відсутній state.json не відновлюємо зі старого .bak.
            data = {}
    return _normalize_state(data)


def save_state(state: dict) -> None:
    if not isinstance(state, dict):
        raise ValueError("state має бути dict")
    payload = json.dumps(state, ensure_ascii=False, indent=2)
    previous, _prev_err = _read_state_file(config.STATE_FILE)
    if previous is not None:
        try:
            atomic_write_text(
                state_backup_path(),
                config.STATE_FILE.read_text(encoding="utf-8"),
            )
        except OSError as exc:
            print(f"[STATE WARN] не вдалося оновити резервну копію стану: {exc}")
    atomic_write_text(config.STATE_FILE, payload)


def acquire_instance_lock(lock_path: Path | None = None):
    path = lock_path or config.LOCK_FILE
    try:
        fh = open(path, "a+", encoding="utf-8")
    except OSError as exc:
        print(f"[LOCK WARN] не вдалося відкрити {path}: {exc}")
        return None
    try:
        if os.name == "nt":
            import msvcrt

            fh.seek(0)
            if fh.read(1) == "":
                fh.write("0")
                fh.flush()
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            return fh
        import fcntl

        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        fh.seek(0)
        fh.truncate()
        fh.write(f"{os.getpid()}\n")
        fh.flush()
        return fh
    except OSError:
        try:
            fh.close()
        except OSError:
            pass
        return None


def release_instance_lock(fh) -> None:
    if fh is None:
        return
    try:
        if os.name == "nt":
            import msvcrt

            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass
    finally:
        try:
            fh.close()
        except OSError:
            pass
