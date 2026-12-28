import datetime
import json

from . import config
from .constants import BATTERY_CAPACITY_KWH, COUNTER_KEYS, LIMITS
from .daily import counter_delta
from .history import load_history_window
from .monthly_grid import get_monthly_grid_summary
from .outages import compute_history_outages
from .tariff import build_tariff_summary
from .utils import to_float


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
    if tariff_summary is None and config.TARIFF_ENABLED:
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
        "device_sn": config.DEVICE_SN,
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
        has_api_key = bool(config.GEMINI_API_KEY)
    if not has_api_key or now.hour < config.DAILY_REPORT_HOUR:
        return False
    today_str = now.strftime("%Y-%m-%d")
    if state.get("last_daily_report_date") == today_str:
        return False
    last_attempt = to_float(state.get("last_daily_attempt_ts"))
    if last_attempt is not None:
        epoch = now.timestamp() if now_epoch is None else now_epoch
        if epoch - last_attempt < config.DAILY_RETRY_MIN * 60:
            return False
    return True
