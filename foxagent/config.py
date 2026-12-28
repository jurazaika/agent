"""Конфігурація агента: шляхи, .env і похідні налаштування.

Значення читаються один раз при імпорті модуля. Інші модулі звертаються до них
через `config.NAME`, щоб тести могли підміняти їх у `foxagent.config`.
"""
import os
from pathlib import Path

from .utils import parse_hhmm_minutes


BASE_DIR = Path(__file__).resolve().parent.parent
ENV_FILE = BASE_DIR / ".env"
STATE_FILE = BASE_DIR / "state.json"
LOCK_FILE = BASE_DIR / "agent.lock"
HISTORY_FILE = BASE_DIR / "history.jsonl"
HISTORY_KEEP_DAYS = 14
DAILY_ARCHIVE_FILE = BASE_DIR / "daily_stats.jsonl"
DAILY_ARCHIVE_VERSION = 1
BASE_URL = "https://www.foxesscloud.com"


def load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in {'"', "'"}:
            val = val[1:-1]
        if key:
            os.environ.setdefault(key, val)


def env_bool(name: str, default: bool = False) -> bool:
    val = os.environ.get(name)
    if val is None or val.strip() == "":
        return default
    return val.strip().lower() in {"1", "true", "yes", "on"}


def env_int(name: str, default: int) -> int:
    val = os.environ.get(name)
    if val is None or val.strip() == "":
        return default
    try:
        return int(val.strip())
    except ValueError:
        return default


def env_float(name: str, default: float | None = None) -> float | None:
    val = os.environ.get(name)
    if val is None or val.strip() == "":
        return default
    try:
        return float(val.strip().replace(",", "."))
    except ValueError:
        return default


def parse_model_chain(raw: str, fallback: str) -> list[str]:
    chain: list[str] = []
    for part in (raw or "").split(","):
        m = part.strip().removeprefix("models/")
        if m and m not in chain:
            chain.append(m)
    if not chain and fallback:
        fb = fallback.strip().removeprefix("models/")
        if fb:
            chain.append(fb)
    return chain


load_dotenv(ENV_FILE)

FOX_API_KEY = os.environ.get("FOX_API_KEY", "").strip()
DEVICE_SN = os.environ.get("FOX_DEVICE_SN", "<DEVICE_SN>").strip()

MODBUS_ENABLED = env_bool("MODBUS_ENABLED", True)
MODBUS_HOST = os.environ.get("MODBUS_HOST", "<MODBUS_HOST>").strip()
MODBUS_PORT = env_int("MODBUS_PORT", 502)
MODBUS_UNIT_ID = env_int("MODBUS_UNIT_ID", 247)

CLOUD_CONFIG_INTERVAL_MIN = env_int("CLOUD_CONFIG_INTERVAL_MIN", 20)
HISTORY_SAMPLE_INTERVAL_MIN = env_int("HISTORY_SAMPLE_INTERVAL_MIN", 5)

TG_BOT_TOKEN = os.environ.get("TG_BOT_TOKEN", "").strip()
TG_CHAT_ID = os.environ.get("TG_CHAT_ID", "").strip()

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite").strip() or "gemini-3.5-flash-lite"
GEMINI_ALERT_MODELS = parse_model_chain(os.environ.get("GEMINI_ALERT_MODEL", ""), GEMINI_MODEL)
GEMINI_DAILY_MODELS = parse_model_chain(os.environ.get("GEMINI_DAILY_MODEL", ""), GEMINI_MODEL)
if len(GEMINI_DAILY_MODELS) == 1:
    for _m in GEMINI_ALERT_MODELS:
        if _m not in GEMINI_DAILY_MODELS:
            GEMINI_DAILY_MODELS.append(_m)
GEMINI_ALERT_MODEL = GEMINI_ALERT_MODELS[0]
GEMINI_DAILY_MODEL = GEMINI_DAILY_MODELS[0]

DAILY_REPORT_HOUR = env_int("DAILY_REPORT_HOUR", 21)
DAILY_RETRY_MIN = env_int("DAILY_RETRY_MIN", 5)
LLM_ON_ALERT = env_bool("LLM_ON_ALERT", True)

# Тижневий/місячний дайджест (детермінований, без LLM, з можливістю доганяти пропущений запуск).
# Тиждень — останній завершений пн–нд, надсилається щопонеділка після WEEKLY_REPORT_HOUR.
# Місяць — попередній календарний місяць, надсилається 1-го числа після MONTHLY_REPORT_HOUR.
WEEKLY_DIGEST_ENABLED = env_bool("WEEKLY_DIGEST_ENABLED", True)
WEEKLY_REPORT_HOUR = min(23, max(0, env_int("WEEKLY_REPORT_HOUR", 9)))
MONTHLY_DIGEST_ENABLED = env_bool("MONTHLY_DIGEST_ENABLED", True)
MONTHLY_REPORT_HOUR = min(23, max(0, env_int("MONTHLY_REPORT_HOUR", 9)))

TG_OUTBOX_MAX_ITEMS = env_int("TG_OUTBOX_MAX_ITEMS", 50)
TG_OUTBOX_MAX_AGE_HOURS = env_int("TG_OUTBOX_MAX_AGE_HOURS", 48)
TG_SENT_HISTORY_MAX = env_int("TG_SENT_HISTORY_MAX", 100)
ALERT_LLM_DEADLINE_SEC = 15
DAILY_LLM_DEADLINE_SEC = 35
LLM_TOTAL_BUDGET_SEC = 45
GEMINI_DAILY_FAST_TIMEOUT_SEC = 15
GEMINI_DAILY_SLOW_TIMEOUT_SEC = 30
GEMINI_FAST_FALLBACK_RESERVE_SEC = 15

# Двотарифний облік споживання з мережі (оцінка за лічильником gridConsumption інвертора).
# Нічне вікно за замовчуванням 23:00–07:00 (Europe/Kyiv), тарифи задаються в .env.
TARIFF_ENABLED = env_bool("TARIFF_ENABLED", True)
TARIFF_NIGHT_START_MIN = parse_hhmm_minutes(os.environ.get("TARIFF_NIGHT_START", "23:00"), 23 * 60)
TARIFF_NIGHT_END_MIN = parse_hhmm_minutes(os.environ.get("TARIFF_NIGHT_END", "07:00"), 7 * 60)
TARIFF_DAY_RATE = env_float("TARIFF_DAY_RATE")
TARIFF_NIGHT_RATE = env_float("TARIFF_NIGHT_RATE")
if TARIFF_DAY_RATE is not None and TARIFF_DAY_RATE < 0:
    TARIFF_DAY_RATE = None
if TARIFF_NIGHT_RATE is not None and TARIFF_NIGHT_RATE < 0:
    TARIFF_NIGHT_RATE = None
TARIFF_CURRENCY = os.environ.get("TARIFF_CURRENCY", "грн").strip() or "грн"
TARIFF_MAX_POWER_KW = env_float("TARIFF_MAX_POWER_KW", 20.0) or 20.0  # запобіжник проти стрибків лічильника
TARIFF_RESET_CONFIRM_SAMPLES = 2
