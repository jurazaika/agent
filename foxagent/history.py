import datetime
import json

from . import config
from .constants import COUNTER_KEYS
from .daily import counter_delta
from .utils import to_float


def append_history_sample(
    now: datetime.datetime,
    metrics: dict,
    alerts: list[str],
    telemetry_source: str,
) -> None:
    if not metrics:
        return
    cnt = {}
    for k in COUNTER_KEYS:
        val = to_float(metrics.get(k))
        if val is not None:
            cnt[k] = val
    record = {
        "t": now.astimezone().isoformat(timespec="seconds"),
        "src": "modbus" if telemetry_source == "modbus" else "cloud",
        "soc": to_float(metrics.get("SoC")),
        "v": to_float(metrics.get("RVolt")),
        "grid": to_float(metrics.get("gridConsumptionPower")),
        "load": to_float(metrics.get("loadsPower")),
        "eps": to_float(metrics.get("EPSPower")),
        "chg": to_float(metrics.get("batChargePower")),
        "dis": to_float(metrics.get("batDischargePower")),
        "bv": to_float(metrics.get("batVolt")),
        "bt": to_float(metrics.get("batTemperature")),
        "it": to_float(metrics.get("invTemperation")),
        "al": len(alerts),
        "cnt": cnt,
    }
    if metrics.get("gridLostFlag"):
        record["gl"] = True
    with config.HISTORY_FILE.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")


def load_history_window(
    now: datetime.datetime,
    hours: int = 24,
) -> tuple[str, dict]:
    if not config.HISTORY_FILE.exists():
        return "", {}
    now_local = now.astimezone().replace(tzinfo=None) if now.tzinfo is not None else now
    cutoff = now_local - datetime.timedelta(hours=hours)
    rows = []
    first_cnt: dict[str, float] = {}
    last_cnt: dict[str, float] = {}

    for line in config.HISTORY_FILE.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
            dt = datetime.datetime.fromisoformat(rec["t"])
            if dt.tzinfo is not None:
                dt = dt.astimezone().replace(tzinfo=None)
        except (ValueError, KeyError, TypeError, json.JSONDecodeError):
            continue
        if dt < cutoff or dt > now_local:
            continue

        def fnum(val, dec: int = 1) -> str:
            v = to_float(val)
            return "" if v is None else f"{v:.{dec}f}"

        src_raw = str(rec.get("src") or "").strip()
        src_short = "m" if src_raw == "modbus" else ("c" if src_raw else "")

        rows.append(
            ",".join([
                dt.strftime("%m-%d %H:%M"),
                src_short,
                fnum(rec.get("soc"), 0),
                fnum(rec.get("v"), 1),
                fnum(rec.get("grid"), 2),
                fnum(rec.get("load"), 2),
                fnum(rec.get("eps"), 2),
                fnum(rec.get("chg"), 2),
                fnum(rec.get("dis"), 2),
                fnum(rec.get("bv"), 1),
                fnum(rec.get("bt"), 1),
                fnum(rec.get("it"), 1),
                str(rec.get("al", 0)),
            ])
        )
        cnt = rec.get("cnt") or {}
        for k in COUNTER_KEYS:
            v = to_float(cnt.get(k))
            if v is not None:
                first_cnt.setdefault(k, v)
                last_cnt[k] = v

    if not rows:
        return "", {}

    csv_text = (
        "time,src,soc%,V,grid_kW,load_kW,eps_kW,chg_kW,dis_kW,batV,batT,invT,al\n"
        + "\n".join(rows)
    )
    deltas = {}
    for k in COUNTER_KEYS:
        d = counter_delta(first_cnt, last_cnt, k)
        if d is not None:
            deltas[f"{k}_delta_{hours}h"] = d
    return csv_text, deltas


def prune_history(now: datetime.datetime, keep_days: int = config.HISTORY_KEEP_DAYS) -> None:
    if not config.HISTORY_FILE.exists():
        return
    cutoff = now - datetime.timedelta(days=keep_days)
    kept = []
    for line in config.HISTORY_FILE.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
            dt = datetime.datetime.fromisoformat(rec["t"])
            if dt.tzinfo is not None:
                dt = dt.astimezone().replace(tzinfo=None)
        except (ValueError, KeyError, TypeError, json.JSONDecodeError):
            continue
        if dt >= cutoff:
            kept.append(line)
    tmp = config.HISTORY_FILE.with_suffix(".jsonl.tmp")
    tmp.write_text("\n".join(kept) + ("\n" if kept else ""), encoding="utf-8")
    tmp.replace(config.HISTORY_FILE)
