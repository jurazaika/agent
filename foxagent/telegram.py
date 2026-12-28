import datetime
import hashlib
import time

import requests

from . import config
from .utils import to_float


def _truncate_telegram_text(text: str, limit: int = 3900) -> str:
    if len(text) > limit:
        return text[:limit] + "\n... (обрізано)"
    return text


def send_telegram_once(
    text: str,
    label: str = "ALERT",
    allow_tg: bool = True,
    timeout: int = 10,
) -> tuple[bool, str | None, bool]:
    """Одна спроба доставки. Повертає (ok, error, permanent)."""
    text = _truncate_telegram_text(text)
    ts_log = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if not allow_tg:
        print(f"[{label}]\n{text}")
        return True, None, False
    if not config.TG_BOT_TOKEN or not config.TG_CHAT_ID:
        print(f"[TG ERROR {ts_log}] Telegram не налаштовано (TG_BOT_TOKEN/TG_CHAT_ID) [{label}]")
        return False, "Telegram не налаштовано", False

    url = f"https://api.telegram.org/bot{config.TG_BOT_TOKEN}/sendMessage"
    try:
        r = requests.post(
            url,
            json={"chat_id": config.TG_CHAT_ID, "text": text},
            timeout=timeout,
        )
    except requests.RequestException as exc:
        print(f"[TG ERROR {ts_log}] {label}: {exc.__class__.__name__}")
        return False, f"{exc.__class__.__name__}: {exc}", False

    if r.status_code != 200:
        desc = ""
        try:
            desc = r.json().get("description", "")
        except ValueError:
            pass
        print(f"[TG ERROR {ts_log}] {label} HTTP {r.status_code}: {desc}")
        permanent = 400 <= r.status_code < 500 and r.status_code != 429
        return False, f"HTTP {r.status_code}: {desc}", permanent
    msg_id = None
    try:
        msg_id = r.json().get("result", {}).get("message_id")
    except ValueError:
        pass
    print(f"[TG OK {ts_log}] {label} msg_id={msg_id}")
    return True, None, False


def send_telegram(text: str, label: str = "ALERT", allow_tg: bool = True) -> bool:
    """Синхронна доставка для --test-tg; робочі сповіщення йдуть через outbox."""
    text = _truncate_telegram_text(text)
    if not allow_tg or not config.TG_BOT_TOKEN or not config.TG_CHAT_ID:
        print(f"[{label}]\n{text}")
        return not allow_tg or bool(config.TG_BOT_TOKEN and config.TG_CHAT_ID)
    for attempt in range(2):
        ok, err, permanent = send_telegram_once(text, label=label, allow_tg=True, timeout=15)
        if ok:
            return True
        if permanent:
            break
        if attempt == 0:
            time.sleep(2)
    return False


def _make_outbox_id(state: dict, label: str, text: str, now_epoch: float) -> str:
    base = f"{label.lower()}-{int(now_epoch)}-{hashlib.sha1(text.encode('utf-8')).hexdigest()[:8]}"
    existing = {
        str(m.get("id"))
        for m in (state.get("tg_outbox") or [])
        if isinstance(m, dict)
    }
    candidate = base
    suffix = 2
    while candidate in existing:
        candidate = f"{base}-{suffix}"
        suffix += 1
    return candidate


def enqueue_telegram(
    state: dict,
    text: str,
    label: str = "ALERT",
    now: datetime.datetime | None = None,
    dedup_key: str | None = None,
    allow_tg: bool = True,
) -> dict | None:
    if not text:
        return None
    text = _truncate_telegram_text(text)
    if not allow_tg:
        # --no-tg: лише консоль, чергу не наповнюємо (як і стара поведінка send_telegram).
        print(f"[{label}]\n{text}")
        return None
    outbox = state.get("tg_outbox")
    if not isinstance(outbox, list):
        outbox = []
        state["tg_outbox"] = outbox
    if dedup_key:
        for item in outbox:
            if isinstance(item, dict) and item.get("dedup_key") == dedup_key:
                return None
        for item in reversed(state.get("tg_sent_history") or []):
            if isinstance(item, dict) and item.get("dedup_key") == dedup_key:
                return None
    now_dt = now or datetime.datetime.now()
    now_epoch = now_dt.timestamp()
    entry = {
        "id": _make_outbox_id(state, label, text, now_epoch),
        "dedup_key": dedup_key,
        "label": label,
        "text": text,
        "created_at": now_dt.astimezone().isoformat(timespec="seconds"),
        "created_ts": int(now_epoch),
        "attempts": 0,
        "next_attempt_ts": 0,
        "last_error": None,
    }
    outbox.append(entry)
    while len(outbox) > config.TG_OUTBOX_MAX_ITEMS:
        dropped = outbox.pop(0)
        print(
            f"[TG WARN] Черга Telegram переповнена ({config.TG_OUTBOX_MAX_ITEMS}), "
            f"відкидаю {dropped.get('label')} {dropped.get('id')}"
        )
    return entry


def flush_telegram_outbox(
    state: dict,
    now: datetime.datetime | None = None,
    allow_tg: bool = True,
    max_items: int = 5,
    timeout: int = 8,
) -> dict:
    outbox = state.get("tg_outbox")
    if not isinstance(outbox, list):
        outbox = []
        state["tg_outbox"] = outbox
    if not outbox or not allow_tg:
        return {"sent": 0, "failed": 0, "dropped": 0, "pending": len(outbox)}

    now_dt = now or datetime.datetime.now()
    now_epoch = now_dt.timestamp()
    history = state.get("tg_sent_history")
    if not isinstance(history, list):
        history = []
        state["tg_sent_history"] = history

    sent = 0
    failed = 0
    dropped = 0
    processed = 0
    idx = 0
    while idx < len(outbox):
        item = outbox[idx]
        if not isinstance(item, dict):
            outbox.pop(idx)
            dropped += 1
            continue
        created_ts = to_float(item.get("created_ts")) or now_epoch
        if now_epoch - created_ts > config.TG_OUTBOX_MAX_AGE_HOURS * 3600:
            outbox.pop(idx)
            dropped += 1
            print(f"[TG WARN] Відкидаю прострочене повідомлення {item.get('label')} {item.get('id')}")
            continue
        next_ts = to_float(item.get("next_attempt_ts")) or 0.0
        if next_ts > now_epoch:
            # Черга FIFO: не обганяємо повідомлення, яке чекає backoff.
            break
        if processed >= max_items:
            break
        processed += 1
        label = str(item.get("label") or "TG")
        ok, err, permanent = send_telegram_once(
            str(item.get("text") or ""),
            label=label,
            allow_tg=True,
            timeout=timeout,
        )
        if ok:
            attempts = int(to_float(item.get("attempts")) or 0) + 1
            history.append(
                {
                    "id": item.get("id"),
                    "dedup_key": item.get("dedup_key"),
                    "label": label,
                    "sent_at": now_dt.astimezone().isoformat(timespec="seconds"),
                    "attempts": attempts,
                }
            )
            outbox.pop(idx)
            sent += 1
            continue

        attempts = int(to_float(item.get("attempts")) or 0) + 1
        item["attempts"] = attempts
        item["last_error"] = (err or "unknown error")[:300]
        if permanent:
            outbox.pop(idx)
            dropped += 1
            print(
                f"[TG WARN] Постійна помилка доставки {label} {item.get('id')}: "
                f"{item.get('last_error')} — відкидаю"
            )
            continue
        backoff = min(1800, 60 * (2 ** min(attempts - 1, 5)))
        item["next_attempt_ts"] = int(now_epoch + backoff)
        failed += 1
        # Якщо Telegram недоступний — не блокуємо запуск рештою черги.
        break

    if len(history) > config.TG_SENT_HISTORY_MAX:
        del history[:-config.TG_SENT_HISTORY_MAX]
    state["tg_outbox"] = outbox
    state["tg_sent_history"] = history
    return {"sent": sent, "failed": failed, "dropped": dropped, "pending": len(outbox)}
