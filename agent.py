import argparse
import datetime
import hashlib
import json
import os
import random
import re
import socket
import struct
import sys
import time
from pathlib import Path
import requests

BASE_DIR = Path(__file__).resolve().parent
ENV_FILE = BASE_DIR / ".env"
STATE_FILE = BASE_DIR / "state.json"
LOCK_FILE = BASE_DIR / "agent.lock"
HISTORY_FILE = BASE_DIR / "history.jsonl"
HISTORY_KEEP_DAYS = 14
DAILY_ARCHIVE_FILE = BASE_DIR / "daily_stats.jsonl"
DAILY_ARCHIVE_VERSION = 1
BASE_URL = "https://www.foxesscloud.com"
BATTERY_CAPACITY_KWH = 10.24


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


def llm_call_deadline(llm_deadline_at: float, cap_sec: float, min_sec: float = 2.0) -> float | None:
    """Повертає ліміт часу для одного LLM-виклику з урахуванням бюджету всього запуску."""
    left = llm_deadline_at - time.monotonic()
    if left <= min_sec:
        return None
    return min(float(cap_sec), left)


def is_fast_gemini_model(model: str) -> bool:
    """lite-моделі Gemini швидко відповідають; не-lite thinking-моделі можуть думати 15+ с."""
    return "lite" in (model or "").lower()

# Пороги перевірки
LIMITS = {
    "max_grid_import_kw": 5.0,    # запас до автомата 25А
    "min_soc": 25.0,
    "max_bat_temp": 45.0,
    "max_inv_temp": 65.0,
    "min_voltage": 200.0,
    "max_voltage": 248.0,
    "grid_off_v": 50.0,
    "grid_on_v": 150.0,
    "max_telemetry_age_min": 30,  # алерт, якщо хмара не отримувала свіжі дані >30 хв
    # Перевірки активних груп Scheduler V3
    "max_import_limit_w": 5000,   # ліміт імпорту з мережі (Вт)
    "max_export_limit_w": 0,      # 0 = експорт заборонено (Вт)
    "max_fd_pwr_w": 5000,         # макс. потужність примусового заряду/розряду (Вт)
    "forbidden_work_modes": {"Feedin", "ForceDischarge", "ForceDischarge(BAT)"},
    "forbidden_second_modes": {"Feedin"},
}

COUNTER_KEYS = (
    "gridConsumption",
    "loads",
    "chargeEnergyToTal",
    "dischargeEnergyToTal",
    "energyThroughput",
    "batCycleCount",
)

INVERTER_TODAY_KEYS = (
    "gridConsumptionToday",
    "loadsToday",
    "chargeEnergyToday",
    "dischargeEnergyToday",
)

FAULT_BIT_MAPS: tuple[dict[int, str], ...] = (
    # Word 0: 31034..31035 (мережа, інвертор, EPS, зв'язок)
    {
        0: "GridLost (відсутня мережа)",
        1: "GridVoltFault (напруга мережі поза межами)",
        2: "GridFreqFault (частота мережі поза межами)",
        3: "PvVoltFault (перенапруга PV)",
        4: "BusVoltFault (помилка напруги шини DC)",
        5: "BatVoltFault (напруга АКБ поза межами)",
        6: "InvOverCurrent (перевантаження струмом інвертора)",
        7: "DciFault (постійна складова струму в мережі)",
        8: "ResidualCurrentFault (витік струму / ПЗВ)",
        9: "PvIsoFault (низький опір ізоляції)",
        10: "OverTempFault (перегрів інвертора)",
        11: "ConsistentFault (розбіжність вимірювань контролерів)",
        12: "GroundFault (помилка заземлення)",
        13: "SpiCommFault (внутрішній збій SPI)",
        14: "SciCommFault (збій зв'язку між контролерами)",
        15: "RelayFault (несправність вихідного реле)",
        16: "EpsOverLoad (перевантаження резервного виходу EPS)",
        17: "EpsVoltFault (помилка напруги EPS)",
        18: "EpsBatLow (низький заряд АКБ у режимі EPS)",
        20: "MeterLost (втрата зв'язку з лічильником / CT)",
        21: "BmsLost (втрата зв'язку з BMS батареї)",
    },
    # Word 1: 31036..31037 (апаратна частина)
    {
        0: "EepromFault (помилка пам'яті EEPROM)",
        1: "FanFault (несправність вентилятора)",
        2: "BatRelayFault (несправність реле АКБ)",
        3: "BuckBoostFault (помилка DC-DC перетворювача)",
        4: "NtcFault (обрив або КЗ датчика температури)",
    },
    # Word 2: 31038..31039 (BMS батареї)
    {
        0: "BmsCellOverVolt (перезаряд комірки АКБ)",
        1: "BmsCellUnderVolt (глибокий розряд комірки АКБ)",
        2: "BmsChargeOverCurrent (перевищення струму заряду BMS)",
        3: "BmsDischargeOverCurrent (перевищення струму розряду BMS)",
        4: "BmsOverTemp (перегрів АКБ у BMS)",
        5: "BmsUnderTemp (переохолодження АКБ у BMS)",
        6: "BmsCellImbalance (розбалансування комірок АКБ)",
        7: "BmsInternalFault (внутрішня помилка BMS)",
    },
    # Word 3: 31040..31041 (додаткові коди BMS/системи)
    {},
)


def decode_fox_faults(fault_words: list[int]) -> tuple[list[str], bool]:
    descriptions: list[str] = []
    grid_lost = False
    for idx, word in enumerate(fault_words):
        if word == 0:
            continue
        if idx == 0 and (word & 1):
            grid_lost = True
        bit_map = FAULT_BIT_MAPS[idx] if idx < len(FAULT_BIT_MAPS) else {}
        unknown_mask = 0
        for bit in range(32):
            if word & (1 << bit):
                if idx == 0 and bit == 0:
                    continue  # GridLost обробляється окремо як відключення мережі
                if bit in bit_map:
                    descriptions.append(f"{bit_map[bit]} [F{idx + 1}:0x{1 << bit:x}]")
                else:
                    unknown_mask |= 1 << bit
        if unknown_mask:
            descriptions.append(f"Невідомий код F{idx + 1}: 0x{unknown_mask:08x}")
    return descriptions, grid_lost


# P100/H3-SMART (протокол V1.05.04): alarm words 39067..39069 (16 біт кожне).
P100_FAULT_BIT_MAPS: tuple[tuple[str | None, ...], ...] = (
    (
        "PV Over-voltage",
        "DC arc fault",
        "String reverse connection",
        None,
        None,
        None,
        None,
        "Grid Lost Fault",
        "Grid Voltage Fault",
        None,
        None,
        "Grid Frequency Fault",
        None,
        None,
        "Output Over-current Fault",
        "Output DC Over-current Fault",
    ),
    (
        "Residual Current Consistency Fault",
        "Ground Connection Fault",
        "Low Insulation Resistance Fault",
        "Inverter Over-temperature Fault",
        None,
        None,
        None,
        None,
        None,
        "Energy Storage Equipment Abnormal Fault",
        "Isolated Island Fault",
        None,
        None,
        None,
        "Off-grid Output Overload Fault",
        None,
    ),
    (
        None,
        None,
        None,
        "External Fan Fault",
        "Energy Storage Reverse Connection Fault",
        None,
        None,
        None,
        None,
        "Meter Lost Fault",
        "BMS Lost Fault",
        None,
        None,
        None,
        None,
        None,
    ),
)
P100_GRID_LOST_MASKS = {"Grid Voltage Fault", "Grid Frequency Fault"}


def decode_p100_faults(alarm_words: list[int]) -> tuple[list[str], bool]:
    """Декодує тривоги 39067..39069; Grid Lost не додає в список помилок."""
    names: list[str] = []
    unknown_codes: list[str] = []
    grid_lost = False
    for idx, word in enumerate(alarm_words):
        if not word:
            continue
        bit_map = P100_FAULT_BIT_MAPS[idx] if idx < len(P100_FAULT_BIT_MAPS) else ()
        unknown_mask = 0
        for bit in range(16):
            if not word & (1 << bit):
                continue
            name = bit_map[bit] if bit < len(bit_map) else None
            if idx == 0 and bit == 7:
                grid_lost = True
                continue
            if name is None:
                unknown_mask |= 1 << bit
            else:
                names.append(name)
        if unknown_mask:
            unknown_codes.append(f"Alarm{idx + 1}: 0x{unknown_mask:04x}")
    if grid_lost:
        suppressed = P100_GRID_LOST_MASKS
        names = [name for name in names if name not in suppressed]
    return names + unknown_codes, grid_lost


def fox_headers(path: str) -> dict:
    ts = str(int(time.time() * 1000))
    raw = f"{path}\r\n{FOX_API_KEY}\r\n{ts}"
    sig = hashlib.md5(raw.encode("utf-8")).hexdigest()
    return {
        "token": FOX_API_KEY,
        "timestamp": ts,
        "signature": sig,
        "lang": "en",
        "Content-Type": "application/json",
    }


def fox_get(path: str, params: dict) -> dict:
    r = requests.get(
        BASE_URL + path,
        headers=fox_headers(path),
        params=params,
        timeout=15,
    )
    r.raise_for_status()
    return r.json()


def fox_post(path: str, payload: dict) -> dict:
    r = requests.post(
        BASE_URL + path,
        headers=fox_headers(path),
        json=payload,
        timeout=15,
    )
    r.raise_for_status()
    return r.json()


def s16(val: int) -> int:
    return val - 65536 if val >= 32768 else val


def u32(regs: dict[int, int], addr: int) -> int:
    return (regs[addr] << 16) | regs[addr + 1]


def s32(regs: dict[int, int], addr: int) -> int:
    v = u32(regs, addr)
    return v - 4294967296 if v >= 2147483648 else v


def _recv_exact(sock: socket.socket, size: int) -> bytes:
    buf = bytearray()
    while len(buf) < size:
        chunk = sock.recv(size - len(buf))
        if not chunk:
            raise ConnectionError("Modbus TCP з'єднання закрито віддаленим вузлом")
        buf.extend(chunk)
    return bytes(buf)


def _modbus_read_block(
    sock: socket.socket,
    tid: int,
    unit_id: int,
    start: int,
    count: int,
    fc: int = 3,
) -> dict[int, int]:
    req = struct.pack(">HHHBBHH", tid, 0, 6, unit_id, fc, start, count)
    sock.sendall(req)
    hdr = _recv_exact(sock, 7)
    r_tid, _, length, _ = struct.unpack(">HHHB", hdr)
    if r_tid != tid or length < 3:
        raise ValueError(f"Некоректний MBAP-заголовок Modbus (tid={r_tid}, len={length})")
    body = _recv_exact(sock, length - 1)
    r_fc = body[0]
    if r_fc != fc:
        exc_code = body[1] if len(body) > 1 else -1
        raise ValueError(f"Modbus exception fc=0x{r_fc:02x} code={exc_code}")
    n_bytes = body[1]
    if n_bytes != count * 2 or len(body) < 2 + n_bytes:
        raise ValueError(f"Очікувалося {count * 2} байт, отримано {n_bytes}")
    regs = struct.unpack(f">{count}H", body[2:2 + n_bytes])
    return {start + i: v for i, v in enumerate(regs)}


def _extract_inverter_rtc(regs: dict[int, int]) -> str:
    local_tz = datetime.datetime.now().astimezone().tzinfo
    if all(addr in regs for addr in range(49222, 49228)):
        try:
            dt = datetime.datetime(
                regs[49222],
                regs[49223],
                regs[49224],
                regs[49225],
                regs[49226],
                regs[49227],
                tzinfo=local_tz,
            )
            return dt.strftime("%Y-%m-%d %H:%M:%S %Z%z")
        except ValueError:
            pass
    return datetime.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %Z%z")


def decode_modbus_metrics(regs: dict[int, int]) -> dict:
    """Декодує holding-регістри P100-6-H (карта H3-SMART/EVO, протокол V1.05.04).

    Пріоритет у нових регістрів P100/H3-SMART; старі 31000/39152 лишаються
    фолбеком лише там, де вони реально збігаються з новими (напр. 31022).
    """
    if 39237 in regs and 39238 in regs:
        bat_w = s32(regs, 39237)  # W, мінус = заряд, плюс = розряд
    elif 31022 in regs:
        bat_w = s16(regs[31022])
    else:
        bat_w = 0

    if 39168 in regs and 39169 in regs:
        grid_w = -s32(regs, 39168)  # P100: у 39168..39169 мінус = імпорт, плюс = експорт
    else:
        grid_w = 0

    if 39216 in regs and 39217 in regs:
        eps_w = s32(regs, 39216)  # combined EPS power, W
    elif 39210 in regs and 39211 in regs:
        eps_w = s32(regs, 39210)  # R-phase EPS power, W
    elif 39211 in regs:
        eps_w = s16(regs[39211])
    else:
        eps_w = 0

    if 39225 in regs and 39226 in regs:
        load_w = s32(regs, 39225)  # combined load power, W (без власного споживання інвертора)
    else:
        load_w = max(0, grid_w + bat_w)

    if 39126 in regs and 39127 in regs:
        rcurrent = round(s32(regs, 39126) * 0.001, 1)
    else:
        rcurrent = round(s16(regs.get(31007, 0)) * 0.1, 1)

    if 39204 in regs and 39205 in regs:
        eps_current = round(s32(regs, 39204) * 0.001, 1)
    else:
        eps_current = round(s16(regs.get(31011, 0)) * 0.1, 1)

    if 39136 in regs and 39137 in regs:
        reactive_var = round(float(s32(regs, 39136)), 1)  # сирий регістр уже в VAr
    else:
        reactive_var = None

    if all(addr in regs for addr in (39067, 39068, 39069)):
        fault_list, grid_lost = decode_p100_faults(
            [regs[39067], regs[39068], regs[39069]]
        )
    else:
        raw_fault_words = [
            u32(regs, addr) if addr in regs and addr + 1 in regs else 0
            for addr in (31034, 31036, 31038, 31040)
        ]
        fault_list, grid_lost = decode_fox_faults(raw_fault_words)

    inverter_status = regs.get(39063)
    island_mode = bool(u32(regs, 39065) & 1) if 39065 in regs and 39066 in regs else False
    alarm_words = [int(regs.get(addr, 0)) for addr in (39067, 39068, 39069)]

    metrics: dict = {
        "SoC": float(regs.get(37612, regs.get(31024, 0))),
        "SOH": float(regs.get(37624, regs.get(31025, 0))),
        "RVolt": round(s16(regs.get(39123, regs.get(31006, 0))) * 0.1, 1),
        "RCurrent": rcurrent,
        "RFreq": round(s16(regs.get(39139, regs.get(31009, 0))) * 0.01, 2),
        "EPSVolt": round(s16(regs.get(39201, regs.get(31010, 0))) * 0.1, 1),
        "EPSCurrent": eps_current,
        "EPSFreq": round(s16(regs.get(39218, regs.get(31013, 0))) * 0.01, 2),
        "EPSPower": round(max(0, eps_w) / 1000.0, 3),
        "batVolt": round(s16(regs.get(37609, regs.get(31020, 0))) * 0.1, 1),
        "batCurrent": round(s16(regs.get(37610, regs.get(31021, 0))) * 0.1, 1),
        "batTemperature": round(s16(regs.get(37611, regs.get(31023, 0))) * 0.1, 1),
        "invTemperation": round(s16(regs.get(39141, regs.get(31018, 0))) * 0.1, 1),
        "ambientTemperation": round(s16(regs.get(31019, 0)) * 0.1, 1),
        "maxChargeCurrent": round(regs.get(31026, 0) * 0.1, 1),
        "inverterStatus": inverter_status,
        "islandMode": island_mode,
        "alarmWords": alarm_words,
        "gridLostFlag": grid_lost,
        "gridConsumptionPower": round(max(0, grid_w) / 1000.0, 3),
        "feedinPower": round(abs(grid_w) / 1000.0, 3) if grid_w < 0 else 0.0,
        "gridReactivePowerVAr": reactive_var,
        "gridPowerFactor": round(s16(regs.get(39138, 0)) * 0.001, 3),
        "loadsPower": round(max(0, load_w) / 1000.0, 3),
        "batChargePower": round(abs(bat_w) / 1000.0, 3) if bat_w < 0 else 0.0,
        "batDischargePower": round(bat_w / 1000.0, 3) if bat_w > 0 else 0.0,
        "chargeEnergyToTal": round(u32(regs, 32003) * 0.1, 1),
        "chargeEnergyToday": round(regs[32005] * 0.1, 1),
        "dischargeEnergyToTal": round(u32(regs, 32006) * 0.1, 1),
        "dischargeEnergyToday": round(regs[32008] * 0.1, 1),
        "gridConsumption": round(u32(regs, 32012) * 0.1, 1),
        "gridConsumptionToday": round(regs[32014] * 0.1, 1),
        "loads": round(u32(regs, 32021) * 0.1, 1),
        "loadsToday": round(regs[32023] * 0.1, 1),
        "localMinSoc": regs.get(46609),
        "localMaxSoc": regs.get(46610),
        "localMinSocOnGrid": regs.get(46611),
        "currentFaultCount": len(fault_list),
        "currentFault": "; ".join(fault_list),
    }
    if 48000 in regs:
        metrics["localSchedulerEnable"] = is_enabled(regs[48000], default=False)

    return metrics


def read_modbus_telemetry() -> tuple[dict, str]:
    last_err: Exception | None = None
    regs: dict[int, int] = {}

    core_blocks = (
        (31000, 45),   # legacy-блок H1/H3: фолбек і сумісні поля
        (32000, 24),   # загальні та добові лічильники енергії (на P100 збігаються з cloud)
        (37609, 16),   # BMS: напруга/струм/температура/SoC/SOH (37609..37624)
        (39063, 7),    # статус інвертора та тривоги (39063..39069)
        (39120, 56),   # мережа/PV, реактивна потужність і PF, температури, лічильники
        (39200, 46),   # EPS, навантаження, потужність АКБ (P100/H3-SMART)
        (46609, 3),    # minSoc, maxSoc, minSocOnGrid
    )
    optional_blocks = (
        (48000, 1),    # локальний прапорець розкладу (не документований для P100)
        (49222, 6),    # внутрішній RTC-годинник інвертора
    )

    for attempt in range(3):
        try:
            regs = {}
            with socket.create_connection((MODBUS_HOST, MODBUS_PORT), timeout=4.0) as sock:
                sock.settimeout(3.0)
                tid = 0
                for start, count in core_blocks:
                    tid += 1
                    regs.update(_modbus_read_block(sock, tid, MODBUS_UNIT_ID, start, count, fc=3))
                    time.sleep(0.05)
                for start, count in optional_blocks:
                    tid += 1
                    try:
                        regs.update(_modbus_read_block(sock, tid, MODBUS_UNIT_ID, start, count, fc=3))
                    except (OSError, ValueError):
                        pass
                    time.sleep(0.03)
            last_err = None
            break
        except (OSError, ValueError) as exc:
            last_err = exc
            if attempt < 2:
                time.sleep(random.uniform(0.35, 1.15))

    if last_err is not None:
        raise last_err

    return decode_modbus_metrics(regs), _extract_inverter_rtc(regs)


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
    if not TG_BOT_TOKEN or not TG_CHAT_ID:
        print(f"[TG ERROR {ts_log}] Telegram не налаштовано (TG_BOT_TOKEN/TG_CHAT_ID) [{label}]")
        return False, "Telegram не налаштовано", False

    url = f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendMessage"
    try:
        r = requests.post(
            url,
            json={"chat_id": TG_CHAT_ID, "text": text},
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
    if not allow_tg or not TG_BOT_TOKEN or not TG_CHAT_ID:
        print(f"[{label}]\n{text}")
        return not allow_tg or bool(TG_BOT_TOKEN and TG_CHAT_ID)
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
    while len(outbox) > TG_OUTBOX_MAX_ITEMS:
        dropped = outbox.pop(0)
        print(
            f"[TG WARN] Черга Telegram переповнена ({TG_OUTBOX_MAX_ITEMS}), "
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
        if now_epoch - created_ts > TG_OUTBOX_MAX_AGE_HOURS * 3600:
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

    if len(history) > TG_SENT_HISTORY_MAX:
        del history[:-TG_SENT_HISTORY_MAX]
    state["tg_outbox"] = outbox
    state["tg_sent_history"] = history
    return {"sent": sent, "failed": failed, "dropped": dropped, "pending": len(outbox)}


def call_gemini(
    prompt: str,
    model: str | None = None,
    max_output_tokens: int = 2048,
    timeout: int = 35,
) -> tuple[str | None, str | None]:
    if not GEMINI_API_KEY:
        return None, "GEMINI_API_KEY не задано"

    target_model = (model or GEMINI_MODEL).strip()
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{target_model}:generateContent"
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.2,
            "maxOutputTokens": max_output_tokens,
        },
    }
    try:
        r = requests.post(
            url,
            headers={
                "x-goog-api-key": GEMINI_API_KEY,
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=timeout,
        )
    except requests.RequestException as exc:
        return None, f"Мережева помилка Gemini ({target_model}): {exc.__class__.__name__}"

    if r.status_code != 200:
        err_msg = ""
        try:
            err_msg = r.json().get("error", {}).get("message", "")
        except ValueError:
            pass
        return None, f"Gemini HTTP {r.status_code} ({target_model}): {err_msg[:200]}"

    try:
        data = r.json()
        candidates = data.get("candidates") or []
        if not candidates:
            return None, "Gemini повернув порожній список candidates"
        parts = candidates[0].get("content", {}).get("parts") or []
        text = "".join(
            p.get("text", "") for p in parts if isinstance(p, dict) and not p.get("thought")
        ).strip()
        if not text:
            fr = candidates[0].get("finishReason")
            think = (data.get("usageMetadata") or {}).get("thoughtsTokenCount")
            return None, f"Порожня відповідь ({target_model}, finish={fr}, think={think})"
        return text, None
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        return None, f"Помилка розбору відповіді Gemini: {exc}"


def call_gemini_chain(
    prompt: str,
    models: list[str],
    max_output_tokens: int = 2048,
    timeout: int = 35,
    task_label: str = "llm",
    retry_503_first: bool = False,
    retry_delay_sec: int = 5,
    deadline_sec: float | None = None,
    slow_timeout: float | None = None,
    fast_reserve_sec: float = 0.0,
) -> tuple[str | None, str | None, str | None]:
    if not GEMINI_API_KEY:
        return None, None, "GEMINI_API_KEY не задано"

    errors: list[str] = []
    started = time.monotonic()

    def remaining() -> float | None:
        if deadline_sec is None:
            return None
        return deadline_sec - (time.monotonic() - started)

    for idx, model in enumerate(models):
        fast_model = is_fast_gemini_model(model)
        has_fast_fallback = any(is_fast_gemini_model(m) for m in models[idx + 1:])
        attempts = 2 if (retry_503_first and idx == 0) else 1
        for attempt in range(attempts):
            rem = remaining()
            if rem is not None and rem <= 1.0:
                errors.append(f"Вичерпано ліміт часу ({deadline_sec:g} с) для {task_label}")
                return None, None, " | ".join(errors)
            base_timeout = float(timeout)
            if slow_timeout is not None and not fast_model:
                base_timeout = max(base_timeout, float(slow_timeout))
            allowed = base_timeout if rem is None else min(base_timeout, rem)
            # Повільна thinking-модель не має з'їдати весь бюджет: залишаємо час
            # на швидку lite-модель, яка стоїть далі в ланцюжку.
            if (
                rem is not None
                and not fast_model
                and has_fast_fallback
                and fast_reserve_sec > 0
            ):
                budget_for_slow = rem - float(fast_reserve_sec)
                if budget_for_slow <= 1.0:
                    now_s = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    print(
                        f"[LLM WARN {now_s}] {task_label}: {model} пропущено — замало часу "
                        f"в бюджеті (резерв {fast_reserve_sec:g} с для швидкої fallback-моделі)"
                    )
                    errors.append(
                        f"Пропущено ({model}): замало часу в бюджеті "
                        f"(резерв {fast_reserve_sec:g} с для швидкої моделі)"
                    )
                    break
                allowed = min(allowed, budget_for_slow)
            call_timeout = max(1.0, allowed)
            text, err = call_gemini(
                prompt,
                model=model,
                max_output_tokens=max_output_tokens,
                timeout=call_timeout,
            )
            now_s = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            if text:
                suffix = f" (attempt {attempt + 1})" if attempt > 0 else ""
                print(f"[LLM OK {now_s}] {task_label} model={model}{suffix}")
                return text, model, None
            err_txt = err or f"Порожня відповідь ({model})"
            if attempt == 0 and attempts > 1 and "HTTP 503" in err_txt:
                rem = remaining()
                if rem is not None and rem <= retry_delay_sec + 1.0:
                    errors.append(err_txt)
                    return None, None, " | ".join(errors)
                print(f"[LLM WARN {now_s}] {task_label} {err_txt} — повтор через {retry_delay_sec} с")
                time.sleep(retry_delay_sec)
                continue
            errors.append(err_txt)
            if idx + 1 < len(models):
                print(f"[LLM WARN {now_s}] {task_label} failed ({err_txt}) — перехід на {models[idx + 1]}")
            break
    return None, None, " | ".join(errors) if errors else "Немає доступних моделей"


def state_backup_path() -> Path:
    return STATE_FILE.with_name(STATE_FILE.name + ".bak")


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


def _atomic_write_text(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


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
    data, err = _read_state_file(STATE_FILE)
    if data is None:
        if STATE_FILE.exists():
            print(
                f"[STATE WARN] {STATE_FILE.name} пошкоджено ({err}) — "
                f"намагаюся відновити з {backup.name}"
            )
            backup_data, backup_err = _read_state_file(backup)
            if backup_data is not None:
                data = backup_data
                try:
                    _atomic_write_text(
                        STATE_FILE,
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
    previous, _prev_err = _read_state_file(STATE_FILE)
    if previous is not None:
        try:
            _atomic_write_text(
                state_backup_path(),
                STATE_FILE.read_text(encoding="utf-8"),
            )
        except OSError as exc:
            print(f"[STATE WARN] не вдалося оновити резервну копію стану: {exc}")
    _atomic_write_text(STATE_FILE, payload)


def acquire_instance_lock(lock_path: Path | None = None):
    path = lock_path or LOCK_FILE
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


def alert_key(msg: str) -> str:
    return msg.split(": ", 1)[0].strip()


ALERT_SEVERITIES = ("info", "warning", "critical")
SEVERITY_LABELS = {
    "info": "ІНФО",
    "warning": "ПОПЕРЕДЖЕННЯ",
    "critical": "КРИТИЧНО",
}


def make_alert(alert_id: str, message: str, severity: str = "warning") -> dict:
    sev = str(severity or "warning").strip().lower()
    if sev not in ALERT_SEVERITIES:
        sev = "warning"
    return {"id": str(alert_id), "severity": sev, "message": str(message)}


def normalize_alert(item) -> dict:
    if isinstance(item, dict):
        msg = str(item.get("message") or "")
        aid = str(item.get("id") or "").strip()
        sev = str(item.get("severity") or "warning").strip().lower()
        if sev not in ALERT_SEVERITIES:
            sev = "warning"
        return make_alert(aid or f"legacy.{alert_key(msg)}", msg, sev)
    msg = str(item)
    return make_alert(f"legacy.{alert_key(msg)}", msg, "warning")


def alert_signature(item) -> tuple[str, str]:
    a = normalize_alert(item)
    return a["id"], a["severity"]


def unique_alerts(alerts) -> list[dict]:
    seen = set()
    out: list[dict] = []
    for item in alerts or []:
        a = normalize_alert(item)
        sig = alert_signature(a)
        if sig not in seen:
            seen.add(sig)
            out.append(a)
    return out


def diff_alerts(prev_alerts, current_alerts) -> tuple[list[dict], list[dict], bool]:
    prev = unique_alerts(prev_alerts)
    curr = unique_alerts(current_alerts)
    prev_sigs = {alert_signature(a) for a in prev}
    curr_sigs = {alert_signature(a) for a in curr}
    new_alerts = [a for a in curr if alert_signature(a) not in prev_sigs]
    return curr, new_alerts, curr_sigs != prev_sigs


def format_alert_line(item) -> str:
    a = normalize_alert(item)
    return f"[{SEVERITY_LABELS.get(a['severity'], a['severity'])}] {a['message']}"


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


def parse_realtime(rt_resp: dict) -> tuple[dict, str]:
    result = rt_resp.get("result") or []
    if not result:
        return {}, ""
    entry = result[0]
    metrics = {item["variable"]: item["value"] for item in entry.get("datas", [])}
    return metrics, entry.get("time", "")


def parse_fox_time(ts_str: str) -> datetime.datetime | None:
    if not ts_str:
        return None
    m = re.match(
        r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})(?:\s+\S*?([+-])(\d{2}):?(\d{2}))?\s*$",
        ts_str.strip(),
    )
    if not m:
        return None
    dt = datetime.datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")
    if m.group(2):
        sign = 1 if m.group(2) == "+" else -1
        tz = datetime.timezone(
            datetime.timedelta(
                hours=sign * int(m.group(3)),
                minutes=sign * int(m.group(4)),
            )
        )
        return dt.replace(tzinfo=tz)
    return dt.replace(tzinfo=datetime.datetime.now().astimezone().tzinfo)


def extract_scheduler_v3(sch_resp: dict) -> dict:
    res = sch_resp.get("result") or {}
    groups = res.get("groups") or []
    return {
        "enable": is_enabled(res.get("enable"), default=False),
        "groups": groups if isinstance(groups, list) else [],
    }


def extract_battery_soc(resp: dict) -> dict:
    res = resp.get("result") or {}
    return {
        "minSoc": res.get("minSoc"),
        "minSocOnGrid": res.get("minSocOnGrid"),
    }


def extract_force_charge(resp: dict) -> dict:
    res = resp.get("result") or {}
    return {
        "enable1": is_enabled(res.get("enable1"), default=False),
        "start1": fmt_hm(res.get("startTime1")),
        "end1": fmt_hm(res.get("endTime1")),
        "enable2": is_enabled(res.get("enable2"), default=False),
        "start2": fmt_hm(res.get("startTime2")),
        "end2": fmt_hm(res.get("endTime2")),
    }


def fmt_force_charge(fc: dict) -> str:
    w1 = f"1:{'ON' if fc['enable1'] else 'OFF'}({fc['start1']}-{fc['end1']})"
    w2 = f"2:{'ON' if fc['enable2'] else 'OFF'}({fc['start2']}-{fc['end2']})"
    return f"{w1},{w2}"


def diff_scheduler_v3(old: dict | None, new: dict) -> list[str]:
    if old is None:
        return []
    changes = []
    if old.get("enable") != new.get("enable"):
        changes.append(f"Scheduler V3 enable: {old.get('enable')} -> {new.get('enable')}")

    old_groups = old.get("groups") or []
    new_groups = new.get("groups") or []
    if len(old_groups) != len(new_groups):
        changes.append(f"Кількість груп Scheduler V3: {len(old_groups)} -> {len(new_groups)}")

    for idx in range(max(len(old_groups), len(new_groups))):
        if idx >= len(old_groups):
            summary = json.dumps(new_groups[idx], ensure_ascii=False)
            changes.append(f"Додано групу #{idx + 1}: {summary}")
        elif idx >= len(new_groups):
            changes.append(f"Видалено групу #{idx + 1}")
        elif old_groups[idx] != new_groups[idx]:
            og, ng = old_groups[idx], new_groups[idx]
            if isinstance(og, dict) and isinstance(ng, dict):
                field_diffs = [
                    f"{k}: {og.get(k)!r} -> {ng.get(k)!r}"
                    for k in sorted(set(og) | set(ng))
                    if og.get(k) != ng.get(k)
                ]
                if field_diffs:
                    changes.append(f"Змінено групу #{idx + 1}: " + ", ".join(field_diffs))
            else:
                changes.append(f"Змінено групу #{idx + 1}: {og} -> {ng}")

    if len(changes) > 15:
        extra = len(changes) - 15
        changes = changes[:15] + [f"... та ще {extra} змін(и)"]
    return changes


def diff_battery_soc(old: dict | None, new: dict) -> list[str]:
    if old is None:
        return []
    return [
        f"SoC-ліміт {k}: {old.get(k)!r} -> {new.get(k)!r}%"
        for k in ("minSoc", "minSocOnGrid")
        if old.get(k) != new.get(k)
    ]


def diff_force_charge(old: dict | None, new: dict) -> list[str]:
    if old is None:
        return []
    changes = []
    for idx in ("1", "2"):
        en_k, s_k, e_k = f"enable{idx}", f"start{idx}", f"end{idx}"
        if (old.get(en_k), old.get(s_k), old.get(e_k)) != (
            new.get(en_k),
            new.get(s_k),
            new.get(e_k),
        ):
            old_s = f"{'ON' if old.get(en_k) else 'OFF'} ({old.get(s_k)}-{old.get(e_k)})"
            new_s = f"{'ON' if new.get(en_k) else 'OFF'} ({new.get(s_k)}-{new.get(e_k)})"
            changes.append(f"ForceCharge вікно #{idx}: {old_s} -> {new_s}")
    return changes


def audit_scheduler_v3(sch_v3: dict) -> list[dict]:
    issues: list[dict] = []
    if not sch_v3.get("enable"):
        return issues

    for idx, raw_group in enumerate(sch_v3.get("groups") or [], start=1):
        if not isinstance(raw_group, dict):
            continue
        g = {k.lower(): v for k, v in raw_group.items()}
        if not is_enabled(g.get("enable"), default=True):
            continue

        sh, sm = g.get("starthour", "?"), g.get("startminute", "?")
        eh, em = g.get("endhour", "?"), g.get("endminute", "?")
        try:
            window = f"{int(sh):02d}:{int(sm):02d}-{int(eh):02d}:{int(em):02d}"
        except (TypeError, ValueError):
            window = f"{sh}:{sm}-{eh}:{em}"
        prefix = f"Scheduler V3 #{idx} ({window})"

        work_mode = str(g.get("workmode") or "").strip()
        if work_mode in LIMITS["forbidden_work_modes"]:
            issues.append(
                make_alert(
                    f"scheduler_v3.g{idx}.workmode",
                    f"{prefix}: небажаний workMode={work_mode}",
                    "critical",
                )
            )

        second_mode = str(g.get("secondworkmode") or "").strip()
        if second_mode in LIMITS["forbidden_second_modes"]:
            issues.append(
                make_alert(
                    f"scheduler_v3.g{idx}.secondworkmode",
                    f"{prefix}: небажаний secondWorkMode={second_mode}",
                    "critical",
                )
            )

        import_w = to_float(g.get("importlimit"))
        if import_w is not None and import_w > LIMITS["max_import_limit_w"]:
            issues.append(
                make_alert(
                    f"scheduler_v3.g{idx}.import_limit",
                    f"{prefix}: importLimit={import_w:.0f} W > {LIMITS['max_import_limit_w']} W",
                    "critical",
                )
            )

        export_w = to_float(g.get("exportlimit"))
        if export_w is not None and export_w > LIMITS["max_export_limit_w"]:
            issues.append(
                make_alert(
                    f"scheduler_v3.g{idx}.export_limit",
                    f"{prefix}: exportLimit={export_w:.0f} W > {LIMITS['max_export_limit_w']} W",
                    "critical",
                )
            )

        fd_pwr = to_float(g.get("fdpwr"))
        if fd_pwr is not None and fd_pwr > LIMITS["max_fd_pwr_w"]:
            issues.append(
                make_alert(
                    f"scheduler_v3.g{idx}.fd_pwr",
                    f"{prefix}: fdPwr={fd_pwr:.0f} W > {LIMITS['max_fd_pwr_w']} W",
                    "critical",
                )
            )

    return issues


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
                f"FoxESS {DEVICE_SN} ({ts_display}) — ВІДКЛЮЧЕННЯ МЕРЕЖІ:\n"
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
            f"FoxESS {DEVICE_SN} ({ts_display}) — МЕРЕЖУ ВІДНОВЛЕНО:\n"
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


MONTHS_UK = {
    1: "січень",
    2: "лютий",
    3: "березень",
    4: "квітень",
    5: "травень",
    6: "червень",
    7: "липень",
    8: "серпень",
    9: "вересень",
    10: "жовтень",
    11: "листопад",
    12: "грудень",
}


def is_last_day_of_month(dt: datetime.datetime) -> bool:
    return (dt.date() + datetime.timedelta(days=1)).month != dt.month


# Скільки послідовних modbus-читань із нижчим gridConsumption потрібно,
# щоб вважати скидання лічильника справжнім (захист від хибних нулів).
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
    if HISTORY_FILE.exists():
        for line in HISTORY_FILE.read_text(encoding="utf-8").splitlines():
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
    target = Path(path) if path is not None else DAILY_ARCHIVE_FILE
    days: dict[str, dict] = {}
    bad_lines = 0
    duplicates = 0
    encoding_errors = False
    if not target.exists():
        return {"version": DAILY_ARCHIVE_VERSION, "days": days}
    try:
        raw_bytes = target.read_bytes()
    except OSError as exc:
        print(f"[ARCHIVE WARN] не вдалося прочитати {target.name}: {exc}")
        return {"version": DAILY_ARCHIVE_VERSION, "days": days}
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
            _atomic_write_text(target, _serialize_archive_days(days))
        except OSError as exc:
            print(f"[ARCHIVE WARN] не вдалося переписати {target.name}: {exc}")
    return {"version": DAILY_ARCHIVE_VERSION, "days": days}


def append_daily_archive_record(record: dict, path: Path | None = None) -> bool:
    """Дописує один завершений день у JSONL-архів (append + fsync)."""
    target = Path(path) if path is not None else DAILY_ARCHIVE_FILE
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
    with HISTORY_FILE.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")


def load_history_window(
    now: datetime.datetime,
    hours: int = 24,
) -> tuple[str, dict]:
    if not HISTORY_FILE.exists():
        return "", {}
    now_local = now.astimezone().replace(tzinfo=None) if now.tzinfo is not None else now
    cutoff = now_local - datetime.timedelta(hours=hours)
    rows = []
    first_cnt: dict[str, float] = {}
    last_cnt: dict[str, float] = {}

    for line in HISTORY_FILE.read_text(encoding="utf-8").splitlines():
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
    ns = TARIFF_NIGHT_START_MIN if night_start_min is None else night_start_min
    ne = TARIFF_NIGHT_END_MIN if night_end_min is None else night_end_min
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
    ns = TARIFF_NIGHT_START_MIN if night_start_min is None else night_start_min
    ne = TARIFF_NIGHT_END_MIN if night_end_min is None else night_end_min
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
    target = Path(path) if path is not None else HISTORY_FILE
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
    ns = TARIFF_NIGHT_START_MIN if night_start_min is None else night_start_min
    ne = TARIFF_NIGHT_END_MIN if night_end_min is None else night_end_min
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
    max_kw = TARIFF_MAX_POWER_KW if TARIFF_MAX_POWER_KW and TARIFF_MAX_POWER_KW > 0 else 20.0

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
    if TARIFF_DAY_RATE is None or TARIFF_NIGHT_RATE is None:
        return {}
    day_cost = round(day_val * TARIFF_DAY_RATE, 2)
    night_cost = round(night_val * TARIFF_NIGHT_RATE, 2)
    return {
        "day_cost": day_cost,
        "night_cost": night_cost,
        "total_cost": round(day_cost + night_cost, 2),
        "currency": TARIFF_CURRENCY,
    }


def build_tariff_summary(
    now: datetime.datetime,
    archive: dict | None = None,
    metrics: dict | None = None,
    history_path: Path | None = None,
    samples: list[tuple[datetime.datetime, float]] | None = None,
) -> dict | None:
    """Денна/нічна оцінка споживання з мережі: сьогодні та з початку місяця."""
    if not TARIFF_ENABLED:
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
        "night_start": fmt_hhmm(TARIFF_NIGHT_START_MIN),
        "night_end": fmt_hhmm(TARIFF_NIGHT_END_MIN),
        "currency": TARIFF_CURRENCY,
        "rates": {
            "day": TARIFF_DAY_RATE,
            "night": TARIFF_NIGHT_RATE,
            "configured": TARIFF_DAY_RATE is not None and TARIFF_NIGHT_RATE is not None,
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
    ns = summary.get("night_start") or fmt_hhmm(TARIFF_NIGHT_START_MIN)
    ne = summary.get("night_end") or fmt_hhmm(TARIFF_NIGHT_END_MIN)
    currency = summary.get("currency") or TARIFF_CURRENCY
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
    if HISTORY_FILE.exists():
        for line in HISTORY_FILE.read_text(encoding="utf-8").splitlines():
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
    return now >= _combine_date_at_hour(monday, WEEKLY_REPORT_HOUR, now.tzinfo)


def _monthly_digest_due(now: datetime.datetime) -> bool:
    first_current = now.date().replace(day=1)
    return now >= _combine_date_at_hour(first_current, MONTHLY_REPORT_HOUR, now.tzinfo)


def should_send_weekly_digest(now: datetime.datetime, state: dict) -> bool:
    if not WEEKLY_DIGEST_ENABLED or state.get("last_weekly_report_key") == weekly_digest_key(now):
        return False
    return _weekly_digest_due(now)


def should_send_monthly_digest(now: datetime.datetime, state: dict) -> bool:
    if not MONTHLY_DIGEST_ENABLED or state.get("last_monthly_report_key") == monthly_digest_key(now):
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
    if TARIFF_ENABLED and isinstance(tariff, dict) and tariff.get("day_kwh") is not None:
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


def prune_history(now: datetime.datetime, keep_days: int = HISTORY_KEEP_DAYS) -> None:
    if not HISTORY_FILE.exists():
        return
    cutoff = now - datetime.timedelta(days=keep_days)
    kept = []
    for line in HISTORY_FILE.read_text(encoding="utf-8").splitlines():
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
    tmp = HISTORY_FILE.with_suffix(".jsonl.tmp")
    tmp.write_text("\n".join(kept) + ("\n" if kept else ""), encoding="utf-8")
    tmp.replace(HISTORY_FILE)


def build_snapshot_context(
    ts_display: str,
    telemetry_source: str,
    metrics: dict,
    state: dict,
    stats: dict,
    alerts: list[str],
    change_events: list[str],
    now: datetime.datetime | None = None,
    history_hours: int = 24,
    archive: dict | None = None,
    tariff_summary: dict | None = None,
) -> dict:
    start_c = stats.get("start_counters") or {}
    last_c = stats.get("last_counters") or {}
    deltas = {}
    for key in COUNTER_KEYS:
        d = counter_delta(start_c, last_c, key)
        if d is not None:
            deltas[f"{key}_delta_today"] = d

    inverter_today = {
        k: metrics[k]
        for k in (
            "gridConsumptionToday",
            "loadsToday",
            "chargeEnergyToday",
            "dischargeEnergyToday",
        )
        if k in metrics
    }

    now_dt = now or datetime.datetime.now()
    timeline_csv, rolling_deltas = load_history_window(
        now_dt,
        hours=history_hours,
    )
    outage_summary = compute_history_outages(
        now_dt,
        hours=history_hours,
        outage_state=state.get("outage"),
    )
    if tariff_summary is None and TARIFF_ENABLED:
        tariff_summary = build_tariff_summary(now_dt, archive=archive, metrics=metrics)

    today_stats_ctx = {
        "date": stats.get("date"),
        "checks": stats.get("checks"),
        "zero_volt_checks": stats.get("zero_volt_checks"),
        "min_soc": stats.get("min_soc"),
        "max_soc": stats.get("max_soc"),
        "min_volt": stats.get("min_volt"),
        "max_volt": stats.get("max_volt"),
        "max_grid_kw": stats.get("max_grid_kw"),
        "max_load_kw": stats.get("max_load_kw"),
        "max_bat_t": stats.get("max_bat_t"),
        "max_inv_t": stats.get("max_inv_t"),
        "deltas_since_first_check_today": deltas,
        "events_today": stats.get("events") or [],
    }
    if inverter_today:
        today_stats_ctx["inverter_daily_counters_kwh"] = inverter_today
    today_stats_ctx["monthly_grid_kwh"] = get_monthly_grid_summary(
        state, now_dt, metrics, stats
    )

    return {
        "device": f"Fox ESS P100-6-H (6 kW / {BATTERY_CAPACITY_KWH} kWh)",
        "device_sn": DEVICE_SN,
        "telemetry_source": telemetry_source,
        "timestamp": ts_display,
        "outage_state": state.get("outage") or {"active": False},
        "outage_summary": outage_summary,
        "tariff_summary": tariff_summary,
        "current_metrics": {
            k: metrics.get(k)
            for k in (
                "SoC",
                "SOH",
                "ResidualEnergy",
                "RVolt",
                "RCurrent",
                "RFreq",
                "EPSVolt",
                "EPSCurrent",
                "EPSFreq",
                "EPSPower",
                "gridConsumptionPower",
                "feedinPower",
                "gridReactivePowerVAr",
                "gridPowerFactor",
                "loadsPower",
                "batChargePower",
                "batDischargePower",
                "batVolt",
                "batCurrent",
                "batTemperature",
                "invTemperation",
                "ambientTemperation",
                "inverterStatus",
                "islandMode",
                "currentFault",
                "currentFaultCount",
                "maxChargeCurrent",
                "maxDischargeCurrent",
                "batCycleCount",
                "energyThroughput",
                "localMinSoc",
                "localMaxSoc",
                "localMinSocOnGrid",
                "localSchedulerEnable",
            )
            if k in metrics
        },
        "cloud_settings": {
            "scheduler_flag_enable": state.get("last_scheduler_enable"),
            "scheduler_v3": state.get("last_scheduler_v3"),
            "battery_soc": state.get("last_battery_soc"),
            "force_charge_time": state.get("last_force_charge_time"),
        },
        "configured_limits": {
            "max_grid_import_kw": LIMITS["max_grid_import_kw"],
            "min_soc": LIMITS["min_soc"],
            "max_bat_temp": LIMITS["max_bat_temp"],
            "max_inv_temp": LIMITS["max_inv_temp"],
            "min_voltage": LIMITS["min_voltage"],
            "max_voltage": LIMITS["max_voltage"],
            "max_telemetry_age_min": LIMITS["max_telemetry_age_min"],
            "max_import_limit_w": LIMITS["max_import_limit_w"],
            "max_export_limit_w": LIMITS["max_export_limit_w"],
            "max_fd_pwr_w": LIMITS["max_fd_pwr_w"],
        },
        "today_stats": today_stats_ctx,
        "rolling_window_hours": history_hours,
        "rolling_window_deltas": rolling_deltas,
        "active_alerts": alerts,
        "recent_changes": change_events,
        "timeline_csv": timeline_csv,
    }


def format_prompt_data(context: dict) -> str:
    ctx = dict(context)
    timeline_csv = ctx.pop("timeline_csv", "")
    parts = [f"JSON:\n{json.dumps(ctx, ensure_ascii=False)}"]
    if timeline_csv:
        parts.append(f"Часовий ряд (CSV):\n{timeline_csv}")
    return "\n\n".join(parts)


def make_daily_prompt(context: dict) -> str:
    return (
        "Ти — інженер-моніторингу домашнього гібридного інвертора Fox ESS P100-6-H.\n"
        "Зроби стислий, практичний звіт українською мовою для Telegram (до 1200 символів, "
        "простий текст без markdown-заголовків і без зірочок для жирного шрифту).\n"
        "Правила: опирайся лише на наведені нижче JSON і CSV; не вигадуй причини, числа, події чи інтервали; "
        "якщо даних немає — так і напиши.\n"
        "Відключення мережі вже детерміновано обчислені в `outage_summary` (кількість, інтервали, тривалість) "
        "і додані окремим блоком у повідомленні. Використовуй саме ці цифри, не перераховуй тривалість "
        "і не додавай відключень, яких немає в `outage_summary`. Поле `zero_volt_checks` у `today_stats` — "
        "це лише кількість перевірок із відсутньою мережею, а не кількість відключень. "
        "Тарифні зони (день/ніч) уже обчислені в `tariff_summary` (day_kwh, night_kwh, вартість) "
        "і додані окремим блоком у повідомленні: використовуй саме ці цифри, не перераховуй їх "
        "і не вигадуй тарифів, якщо вартість відсутня.\n"
        "Структура:\n"
        "1. Загальний стан: норма чи є нюанси (SoC, напруга мережі, EPS, температури, активні алерти).\n"
        "2. Хронологія за останні 24 години: на основі `timeline_csv`, `rolling_window_deltas`, `today_stats` "
        "та `inverter_daily_counters_kwh` — діапазон і динаміка SoC/напруги, пікові навантаження й температури, "
        "чи працював заряд/розряд. Щодо відключень коротко підсумуй `outage_summary` (скільки разів, "
        "загальна тривалість, чи триває зараз), без самостійних розрахунків.\n"
        "3. Налаштування: зверни увагу, якщо ForceCharge активний цілодобово, змінено minSoc/minSocOnGrid/"
        "Scheduler V3 або є розбіжність між cloud_settings і локальними localMinSocOnGrid/localSchedulerEnable.\n"
        "4. Що перевірити: лише за реальної аномалії чи ризику; якщо все чисто — напиши, що все в нормі.\n\n"
        f"{format_prompt_data(context)}"
    )


def make_alert_prompt(context: dict) -> str:
    return (
        "Ти — інженер-моніторингу гібридного інвертора Fox ESS P100-6-H.\n"
        "Дай дуже короткий практичний коментар (2–4 речення, простий текст українською без markdown) "
        "до спрацьованих алертів: наскільки ситуація критична і що конкретно перевірити в першу чергу.\n"
        "Правила: опирайся лише на `active_alerts`, `current_metrics`, `outage_summary` і короткий часовий ряд CSV "
        "за останні 2 години; не вигадуй причин, чисел чи подій. Якщо в `outage_summary` є активне відключення, "
        "використай його готову тривалість, не рахуй самостійно.\n\n"
        f"{format_prompt_data(context)}"
    )


def should_generate_daily_report(
    now: datetime.datetime,
    state: dict,
    has_api_key: bool | None = None,
    now_epoch: float | None = None,
) -> bool:
    if has_api_key is None:
        has_api_key = bool(GEMINI_API_KEY)
    if not has_api_key or now.hour < DAILY_REPORT_HOUR:
        return False
    today_str = now.strftime("%Y-%m-%d")
    if state.get("last_daily_report_date") == today_str:
        return False
    last_attempt = to_float(state.get("last_daily_attempt_ts"))
    if last_attempt is not None:
        epoch = now.timestamp() if now_epoch is None else now_epoch
        if epoch - last_attempt < DAILY_RETRY_MIN * 60:
            return False
    return True


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Fox ESS hybrid monitoring agent (Modbus TCP + Cloud)")
    p.add_argument("--test-tg", action="store_true", help="Надіслати тестове повідомлення в Telegram")
    p.add_argument("--analyze", action="store_true", help="Примусово виконати LLM-аналіз зараз")
    p.add_argument("--force-cloud", action="store_true", help="Примусово опитати налаштування FoxCloud")
    p.add_argument("--no-tg", action="store_true", help="Не слати в Telegram, лише виводити в консоль")
    p.add_argument("--dry-run", action="store_true", help="Виконати перевірку без збереження стану та відправки повідомлень")
    return p.parse_args()


def check_system(
    force_analyze: bool = False,
    allow_tg: bool = True,
    force_cloud: bool = False,
    dry_run: bool = False,
) -> None:
    if not FOX_API_KEY:
        print(f"[ERROR] FOX_API_KEY не задано (перевірте {ENV_FILE})")
        sys.exit(1)

    now = datetime.datetime.now()
    today_str = now.strftime("%Y-%m-%d")
    ts_short = now.strftime("%H:%M")
    run_ts = now.strftime("%Y-%m-%d %H:%M:%S")

    state = load_state()
    llm_deadline_at = time.monotonic() + LLM_TOTAL_BUDGET_SEC
    alerts: list[dict] = []
    change_events: list[str] = []
    metrics: dict = {}
    ts = ""
    telemetry_source = "cloud"
    modbus_err: str | None = None

    # 1. Телеметрія реального часу: спочатку локально через Modbus TCP, fallback на FoxCloud
    if MODBUS_ENABLED:
        try:
            metrics, ts = read_modbus_telemetry()
            telemetry_source = "modbus"
        except (OSError, ValueError) as exc:
            modbus_err = f"{exc.__class__.__name__}: {exc}"
            print(f"[MODBUS WARN {run_ts}] {modbus_err} — fallback на FoxCloud")

    if not metrics:
        try:
            rt = fox_post("/op/v0/device/real/query", {"sn": DEVICE_SN})
            if rt.get("errno") != 0:
                alerts.append(
                    make_alert(
                        "api.real_query",
                        f"Помилка API real/query: {rt.get('msg')} (errno={rt.get('errno')})",
                        "critical",
                    )
                )
            else:
                metrics, ts = parse_realtime(rt)
                telemetry_source = "cloud-fallback" if modbus_err else "cloud"
        except requests.RequestException as exc:
            if modbus_err:
                alerts.append(
                    make_alert(
                        "telemetry.modbus_cloud_unreachable",
                        f"Недоступний і Modbus ({modbus_err}), і FoxCloud ({exc.__class__.__name__})",
                        "critical",
                    )
                )
            else:
                alerts.append(
                    make_alert(
                        "telemetry.cloud_network_error",
                        f"Мережева помилка real/query: {exc.__class__.__name__}",
                        "critical",
                    )
                )

    ts_display = ts or run_ts

    if metrics:
        fault_count = str(metrics.get("currentFaultCount", "0"))
        fault_code = str(metrics.get("currentFault", "")).strip()
        if fault_count != "0" or fault_code:
            alerts.append(
                make_alert(
                    "inverter.fault",
                    f"Помилка інвертора ({fault_count}): {fault_code}",
                    "critical",
                )
            )

        grid_kw = to_float(metrics.get("gridConsumptionPower")) or 0.0
        if grid_kw > LIMITS["max_grid_import_kw"]:
            alerts.append(
                make_alert(
                    "grid.high_import",
                    f"Високий імпорт з мережі: {grid_kw:.2f} кВт",
                    "critical",
                )
            )

        soc = to_float(metrics.get("SoC"))
        if soc is not None and soc < LIMITS["min_soc"]:
            alerts.append(
                make_alert("battery.low_soc", f"Низький заряд батареї: SoC {soc:.0f}%", "warning")
            )

        bat_t = to_float(metrics.get("batTemperature"))
        if bat_t is not None and bat_t > LIMITS["max_bat_temp"]:
            alerts.append(
                make_alert(
                    "battery.high_temp",
                    f"Висока температура батареї: {bat_t:.1f} °C",
                    "critical",
                )
            )

        inv_t = to_float(metrics.get("invTemperation"))
        if inv_t is not None and inv_t > LIMITS["max_inv_temp"]:
            alerts.append(
                make_alert(
                    "inverter.high_temp",
                    f"Висока температура інвертора: {inv_t:.1f} °C",
                    "critical",
                )
            )

        rvolt = to_float(metrics.get("RVolt"))
        if (
            not is_grid_absent(metrics, state)
            and rvolt is not None
            and (rvolt < LIMITS["min_voltage"] or rvolt > LIMITS["max_voltage"])
        ):
            alerts.append(
                make_alert(
                    "grid.voltage_abnormal",
                    f"Напруга мережі поза нормою: {rvolt:.1f} V",
                    "warning",
                )
            )

        if telemetry_source != "modbus":
            data_dt = parse_fox_time(ts)
            if data_dt is not None:
                age_min = (
                    datetime.datetime.now(datetime.timezone.utc)
                    - data_dt.astimezone(datetime.timezone.utc)
                ).total_seconds() / 60.0
                if age_min > LIMITS["max_telemetry_age_min"]:
                    alerts.append(
                        make_alert(
                            "telemetry.stale_cloud",
                            f"Застаріла телеметрія FoxCloud: пакет {age_min:.0f} хв тому ({ts})",
                            "warning",
                        )
                    )

    # Перевірка, чи настав час опитувати хмарні налаштування FoxCloud
    now_epoch = time.time()
    last_cfg_ts = to_float(state.get("last_cloud_config_ts"))
    interval_sec = max(60, CLOUD_CONFIG_INTERVAL_MIN * 60 - 15)
    should_poll_cloud = (
        force_cloud
        or telemetry_source != "modbus"
        or last_cfg_ts is None
        or (now_epoch - last_cfg_ts) >= interval_sec
    )

    if should_poll_cloud:
        cloud_cfg_ok = True

        # 2. Прапорець Scheduler
        time.sleep(0.5)
        try:
            sch_flag = fox_post("/op/v0/device/scheduler/get/flag", {"deviceSN": DEVICE_SN})
            if sch_flag.get("errno") != 0:
                cloud_cfg_ok = False
                alerts.append(
                    make_alert(
                        "cloud.scheduler_flag_error",
                        f"Помилка API scheduler/get/flag: {sch_flag.get('msg')} (errno={sch_flag.get('errno')})",
                        "warning",
                    )
                )
            else:
                cur_enable = is_enabled((sch_flag.get("result") or {}).get("enable"), default=False)
                prev_enable = state.get("last_scheduler_enable")
                if prev_enable is not None and cur_enable != prev_enable:
                    change_events.append(f"Змінився статус Scheduler flag: {prev_enable} -> {cur_enable}")
                state["last_scheduler_enable"] = cur_enable
        except requests.RequestException as exc:
            cloud_cfg_ok = False
            alerts.append(
                make_alert(
                    "cloud.scheduler_flag_error",
                    f"Мережева помилка scheduler/get/flag: {exc.__class__.__name__}",
                    "warning",
                )
            )

        # 3. Scheduler V3: diff-контроль та перевірка правил
        time.sleep(0.5)
        sch_v3_summary = "SchV3=ERR"
        try:
            sch_v3_resp = fox_post("/op/v3/device/scheduler/get", {"deviceSN": DEVICE_SN})
            if sch_v3_resp.get("errno") != 0:
                cloud_cfg_ok = False
                alerts.append(
                    make_alert(
                        "cloud.scheduler_v3_error",
                        f"Помилка API scheduler/v3/get: {sch_v3_resp.get('msg')} (errno={sch_v3_resp.get('errno')})",
                        "warning",
                    )
                )
            else:
                cur_v3 = extract_scheduler_v3(sch_v3_resp)
                change_events.extend(diff_scheduler_v3(state.get("last_scheduler_v3"), cur_v3))
                alerts.extend(audit_scheduler_v3(cur_v3))
                state["last_scheduler_v3"] = cur_v3
                sch_v3_summary = f"SchV3={'ON' if cur_v3['enable'] else 'OFF'}({len(cur_v3['groups'])} grp)"
        except requests.RequestException as exc:
            cloud_cfg_ok = False
            alerts.append(
                make_alert(
                    "cloud.scheduler_v3_error",
                    f"Мережева помилка scheduler/v3/get: {exc.__class__.__name__}",
                    "warning",
                )
            )

        # 4. Ліміти SoC (battery/soc/get)
        time.sleep(0.5)
        soc_cfg_summary = "SoCCfg=ERR"
        try:
            soc_resp = fox_get("/op/v0/device/battery/soc/get", {"sn": DEVICE_SN})
            if soc_resp.get("errno") != 0 or not isinstance(soc_resp.get("result"), dict):
                cloud_cfg_ok = False
                alerts.append(
                    make_alert(
                        "cloud.battery_soc_error",
                        f"Помилка API battery/soc/get: {soc_resp.get('msg')} (errno={soc_resp.get('errno')})",
                        "warning",
                    )
                )
            else:
                cur_soc_cfg = extract_battery_soc(soc_resp)
                change_events.extend(diff_battery_soc(state.get("last_battery_soc"), cur_soc_cfg))
                state["last_battery_soc"] = cur_soc_cfg
                soc_cfg_summary = (
                    f"MinSoC={cur_soc_cfg['minSoc']}%/"
                    f"OnGrid={cur_soc_cfg['minSocOnGrid']}%"
                )
        except requests.RequestException as exc:
            cloud_cfg_ok = False
            alerts.append(
                make_alert(
                    "cloud.battery_soc_error",
                    f"Мережева помилка battery/soc/get: {exc.__class__.__name__}",
                    "warning",
                )
            )

        # 5. Вікна примусового заряду (battery/forceChargeTime/get)
        time.sleep(0.5)
        fc_summary = "FC=ERR"
        try:
            fc_resp = fox_get("/op/v0/device/battery/forceChargeTime/get", {"sn": DEVICE_SN})
            if fc_resp.get("errno") != 0 or not isinstance(fc_resp.get("result"), dict):
                cloud_cfg_ok = False
                alerts.append(
                    make_alert(
                        "cloud.force_charge_error",
                        f"Помилка API forceChargeTime/get: {fc_resp.get('msg')} (errno={fc_resp.get('errno')})",
                        "warning",
                    )
                )
            else:
                cur_fc = extract_force_charge(fc_resp)
                change_events.extend(diff_force_charge(state.get("last_force_charge_time"), cur_fc))
                state["last_force_charge_time"] = cur_fc
                fc_summary = f"FC={fmt_force_charge(cur_fc)}"
        except requests.RequestException as exc:
            cloud_cfg_ok = False
            alerts.append(
                make_alert(
                    "cloud.force_charge_error",
                    f"Мережева помилка forceChargeTime/get: {exc.__class__.__name__}",
                    "warning",
                )
            )

        if cloud_cfg_ok:
            state["last_cloud_config_ts"] = int(now_epoch)
        cfg_tag = ""
    else:
        cached_v3 = state.get("last_scheduler_v3")
        if isinstance(cached_v3, dict):
            alerts.extend(audit_scheduler_v3(cached_v3))
            sch_v3_summary = f"SchV3={'ON' if cached_v3.get('enable') else 'OFF'}({len(cached_v3.get('groups') or [])} grp)"
        else:
            sch_v3_summary = "SchV3=—"

        cached_soc = state.get("last_battery_soc")
        if isinstance(cached_soc, dict):
            soc_cfg_summary = f"MinSoC={cached_soc.get('minSoc')}%/OnGrid={cached_soc.get('minSocOnGrid')}%"
        else:
            soc_cfg_summary = "SoCCfg=—"

        cached_fc = state.get("last_force_charge_time")
        fc_summary = f"FC={fmt_force_charge(cached_fc)}" if isinstance(cached_fc, dict) else "FC=—"
        age_m = int((now_epoch - (last_cfg_ts or now_epoch)) // 60)
        cfg_tag = f" [cfg=cached {age_m}m]"

    # Архів добової статистики: спочатку закриваємо попередній день перед скиданням daily_stats
    daily_archive = None
    try:
        daily_archive = load_daily_archive()
        for rec in finalize_stale_daily_archive(daily_archive, now, state):
            if not dry_run and not append_daily_archive_record(rec):
                daily_archive.get("days", {}).pop(rec.get("date"), None)
                raise OSError("не вдалося дописати запис дня в архів")
        # Доповнюємо старі завершені дні тарифним розподілом із history.jsonl (один раз).
        if not dry_run and backfill_archive_tariffs(daily_archive, now):
            _backup_archive_file(DAILY_ARCHIVE_FILE)
            _atomic_write_text(
                DAILY_ARCHIVE_FILE,
                _serialize_archive_days(daily_archive.get("days") or {}),
            )
    except Exception as exc:
        print(f"[ARCHIVE WARN {run_ts}] не вдалося підготувати архів: {exc.__class__.__name__}: {exc}")

    # Оновлюємо денну статистику, місячний лічильник Grid, відстеження відключень та історію
    stats = update_daily_stats(state, today_str, ts_short, metrics, alerts, change_events)
    update_monthly_grid(state, now, metrics, telemetry_source)
    outage_changed = evaluate_grid_outage(
        now, ts_display, ts_short, metrics, state, stats, allow_tg=allow_tg
    )

    last_hist_ts = to_float(state.get("last_history_sample_ts"))
    hist_interval_sec = max(60, HISTORY_SAMPLE_INTERVAL_MIN * 60 - 15)
    prev_alerts = unique_alerts(state.get("last_alerts") or [])
    alerts, new_alerts, alerts_changed = diff_alerts(prev_alerts, alerts)
    should_write_history = (
        outage_changed
        or bool(change_events)
        or alerts_changed
        or last_hist_ts is None
        or (now_epoch - last_hist_ts) >= hist_interval_sec
    )
    if should_write_history and metrics and not dry_run:
        append_history_sample(now, metrics, alerts, telemetry_source)
        state["last_history_sample_ts"] = int(now_epoch)

    # Щоденна чистка історії не залежить від доставки звіту в Telegram/LLM
    if state.get("last_history_prune_date") != today_str and not dry_run:
        prune_history(now)
        state["last_history_prune_date"] = today_str

    # Двотарифна оцінка споживання з мережі (день/ніч) для звітів і контексту LLM
    tariff_summary = None
    if TARIFF_ENABLED:
        try:
            tariff_summary = build_tariff_summary(now, archive=daily_archive, metrics=metrics)
        except Exception as exc:
            print(f"[TARIFF WARN {run_ts}] не вдалося розрахувати тариф: {exc.__class__.__name__}: {exc}")

    # Тижневий/місячний дайджест на основі завершених днів архіву
    if daily_archive is not None:
        try:
            maybe_enqueue_digests(state, daily_archive, now, allow_tg=allow_tg)
        except Exception as exc:
            print(f"[ARCHIVE WARN {run_ts}] не вдалося оновити архів/дайджест: {exc.__class__.__name__}: {exc}")

    # Спочатку фіксуємо стан/історію/outbox на диск, щоб збій LLM чи Telegram
    # не втратив оновлення стану (outage, alerts, monthly_grid, daily_stats).
    if not dry_run:
        save_state(state)

    # Одноразові сповіщення про зміни конфігурації — через outbox, без залежності від Telegram
    if change_events and not dry_run:
        msg = f"FoxESS {DEVICE_SN} ({ts_display}) — зміни налаштувань/розкладу:\n" + "\n".join(
            f"• {e}" for e in change_events
        )
        enqueue_telegram(state, msg, label="CHANGE", now=now, allow_tg=allow_tg)

    # Дедуплікація постійних алертів: стабільний ID + severity
    if alerts_changed:
        if alerts and new_alerts:
            msg = f"FoxESS {DEVICE_SN} ({ts_display}) — АЛЕРТИ:\n" + "\n".join(
                f"• {format_alert_line(a)}" for a in new_alerts
            )
            alert_deadline = (
                llm_call_deadline(llm_deadline_at, ALERT_LLM_DEADLINE_SEC)
                if LLM_ON_ALERT and GEMINI_API_KEY
                else None
            )
            if alert_deadline is not None:
                ctx = build_snapshot_context(
                    ts_display, telemetry_source, metrics, state, stats, alerts, change_events,
                    now=now, history_hours=2, archive=daily_archive, tariff_summary=tariff_summary,
                )
                analysis, _, err = call_gemini_chain(
                    make_alert_prompt(ctx),
                    models=GEMINI_ALERT_MODELS,
                    max_output_tokens=2048,
                    timeout=10,
                    deadline_sec=alert_deadline,
                    task_label="alert",
                    retry_503_first=False,
                )
                if analysis:
                    msg += f"\n\nАналіз:\n{analysis}"
                elif err:
                    now_s = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    print(f"[LLM ERROR {now_s}] alert: {err}")
            elif LLM_ON_ALERT and GEMINI_API_KEY:
                now_s = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                print(
                    f"[LLM WARN {now_s}] alert: пропущено LLM — вичерпано бюджет часу запуску "
                    f"({LLM_TOTAL_BUDGET_SEC} с)"
                )
            if not dry_run:
                enqueue_telegram(state, msg, label="ALERT", now=now, allow_tg=allow_tg)
        elif prev_alerts and not alerts:
            if not is_grid_absent(metrics, state):
                recovery_msg = f"FoxESS {DEVICE_SN} ({ts_display}): Усі показники повернулися в норму."
                if not dry_run:
                    enqueue_telegram(state, recovery_msg, label="RECOVERY", now=now, allow_tg=allow_tg)
    # Стан активних алертів фіксуємо завжди, навіть якщо Telegram недоступний
    state["last_alerts"] = alerts
    if not dry_run:
        save_state(state)

    # Щоденне вечірнє LLM-зведення або ручний запуск --analyze
    is_daily_due = should_generate_daily_report(
        now, state, has_api_key=bool(GEMINI_API_KEY), now_epoch=now_epoch
    )
    if force_analyze or is_daily_due:
        if is_daily_due and allow_tg:
            state["last_daily_attempt_ts"] = int(now_epoch)
        ctx = build_snapshot_context(
            ts_display, telemetry_source, metrics, state, stats, alerts, change_events,
            now=now, history_hours=24, archive=daily_archive, tariff_summary=tariff_summary,
        )
        prompt = make_daily_prompt(ctx)
        daily_deadline = llm_call_deadline(llm_deadline_at, DAILY_LLM_DEADLINE_SEC)
        report, used_model, err = None, None, None
        if daily_deadline is None:
            err = (
                f"Пропущено LLM (daily): вичерпано бюджет часу запуску "
                f"({LLM_TOTAL_BUDGET_SEC} с)"
            )
        else:
            report, used_model, err = call_gemini_chain(
                prompt,
                models=GEMINI_DAILY_MODELS,
                max_output_tokens=8192,
                timeout=GEMINI_DAILY_FAST_TIMEOUT_SEC,
                slow_timeout=GEMINI_DAILY_SLOW_TIMEOUT_SEC,
                fast_reserve_sec=GEMINI_FAST_FALLBACK_RESERVE_SEC,
                deadline_sec=daily_deadline,
                task_label="daily",
                retry_503_first=False,
                retry_delay_sec=5,
            )
        if report:
            header = "FoxESS — добовий аналіз" if not force_analyze else "FoxESS — позаплановий аналіз"
            grid_block = format_grid_summary_block(state, now, metrics, stats)
            tariff_block = format_tariff_summary_block(tariff_summary)
            outage_block = format_outage_summary_block(ctx.get("outage_summary"))
            msg_parts = [f"{header} ({ts_display}) [{used_model}]:", grid_block]
            if tariff_block:
                msg_parts.append(tariff_block)
            if outage_block:
                msg_parts.append(outage_block)
            msg_parts.append(report)
            full_msg = "\n\n".join(msg_parts)
            if not dry_run:
                enqueue_telegram(
                    state,
                    full_msg,
                    label="LLM",
                    now=now,
                    dedup_key=f"daily_report.{today_str}" if is_daily_due else None,
                    allow_tg=allow_tg,
                )
            if is_daily_due and allow_tg:
                state["last_daily_report_date"] = today_str
        else:
            now_s = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            print(f"[LLM ERROR {now_s}] daily: {err}")

    # Доставка черги Telegram; помилка не впливає на state/алерти/щоденний звіт
    if not dry_run:
        tg_stats = flush_telegram_outbox(state, now=now, allow_tg=allow_tg)
    else:
        tg_stats = {"sent": 0, "failed": 0, "dropped": 0, "pending": 0}
    if tg_stats["sent"] or tg_stats["failed"] or tg_stats["dropped"]:
        print(
            f"[TG OUTBOX] sent={tg_stats['sent']} failed={tg_stats['failed']} "
            f"dropped={tg_stats['dropped']} pending={tg_stats['pending']}"
        )

    if not dry_run:
        save_state(state)

    if not alerts and not change_events and metrics:
        print(
            f"OK [{run_ts}|src={telemetry_source}|data={ts_display}] SoC={metrics.get('SoC')}% | "
            f"Grid={metrics.get('gridConsumptionPower')}kW | "
            f"Load={metrics.get('loadsPower')}kW | "
            f"EPS={metrics.get('EPSPower', '-')}kW | "
            f"V={metrics.get('RVolt')}V | "
            f"BatT={metrics.get('batTemperature')}C | "
            f"InvT={metrics.get('invTemperation')}C | "
            f"{sch_v3_summary} | {soc_cfg_summary} | {fc_summary}{cfg_tag}"
        )


def main() -> None:
    args = parse_args()
    if args.test_tg:
        ok = send_telegram(
            f"Тест FoxEssAgent ({DEVICE_SN}): Telegram-сповіщення працюють.",
            label="TEST",
            allow_tg=not args.no_tg,
        )
        sys.exit(0 if ok else 1)
    lock_fh = acquire_instance_lock()
    if lock_fh is None:
        ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        print(f"[SKIP {ts}] інший екземпляр агента вже працює ({LOCK_FILE.name}) — запуск пропущено")
        return
    try:
        check_system(
            force_analyze=args.analyze,
            allow_tg=not args.no_tg,
            force_cloud=args.force_cloud,
            dry_run=getattr(args, "dry_run", False),
        )
    finally:
        release_instance_lock(lock_fh)


if __name__ == "__main__":
    main()