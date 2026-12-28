BATTERY_CAPACITY_KWH = 10.24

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
