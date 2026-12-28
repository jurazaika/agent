import datetime
import random
import socket
import struct
import time

from . import config
from .utils import is_enabled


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
            with socket.create_connection((config.MODBUS_HOST, config.MODBUS_PORT), timeout=4.0) as sock:
                sock.settimeout(3.0)
                tid = 0
                for start, count in core_blocks:
                    tid += 1
                    regs.update(_modbus_read_block(sock, tid, config.MODBUS_UNIT_ID, start, count, fc=3))
                    time.sleep(0.05)
                for start, count in optional_blocks:
                    tid += 1
                    try:
                        regs.update(_modbus_read_block(sock, tid, config.MODBUS_UNIT_ID, start, count, fc=3))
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
