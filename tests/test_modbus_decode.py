import sys
import unittest
from pathlib import Path

AGENT_DIR = Path(__file__).resolve().parents[1]
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))


from foxagent import modbus as modbus_mod  # noqa: E402


def put32(regs: dict[int, int], addr: int, value: int) -> None:
    raw = value & 0xFFFFFFFF
    regs[addr] = (raw >> 16) & 0xFFFF
    regs[addr + 1] = raw & 0xFFFF


def put16s(regs: dict[int, int], addr: int, value: int) -> None:
    regs[addr] = value & 0xFFFF


def base_regs() -> dict[int, int]:
    """Реалістичний зріз регістрів P100-6-H (протокол V1.5.4.0)."""
    regs: dict[int, int] = {}
    # Legacy-блок 31000..31044 (фолбек/сумісні поля)
    regs.update({
        31006: 2221,
        31007: 12,
        31009: 4997,
        31010: 2214,
        31011: 16,
        31013: 4999,
        31018: 382,
        31019: 425,
        31020: 2126,
        31021: 0,
        31022: 0,
        31023: 354,
        31024: 97,
        31025: 0,
        31026: 500,
        31033: 16384,
    })
    # Лічильники 32000..32023
    put32(regs, 32003, 740)
    regs[32005] = 1
    put32(regs, 32006, 269)
    regs[32008] = 0
    put32(regs, 32012, 1887)
    regs[32014] = 24
    put32(regs, 32021, 1421)
    regs[32023] = 21
    # BMS 37609..37624
    regs.update({
        37609: 2124,
        37610: 0,
        37611: 354,
        37612: 97,
        37624: 100,
    })
    # Статуси/тривоги 39063..39069
    regs.update({
        39063: 4,
        39065: 0,
        39066: 0,
        39067: 0,
        39068: 0,
        39069: 0,
    })
    # Мережа/PV 39120..39175
    put32(regs, 39126, 1200)
    put32(regs, 39136, -66)
    regs[39138] = 381
    regs[39139] = 4997
    regs[39141] = 382
    put32(regs, 39168, -179)
    # EPS/навантаження/АКБ 39200..39245
    regs[39201] = 2214
    put32(regs, 39204, 1600)
    put32(regs, 39210, 183)
    put32(regs, 39216, 183)
    regs[39218] = 4999
    put32(regs, 39225, 155)
    put32(regs, 39237, 0)
    # Налаштування 46609..46611
    regs.update({46609: 15, 46610: 100, 46611: 40})
    return regs


class DecodeModbusMetricsTests(unittest.TestCase):
    def test_p100_registers_preferred_over_legacy(self):
        regs = base_regs()
        m = modbus_mod.decode_modbus_metrics(regs)

        self.assertEqual(m["SoC"], 97.0)
        self.assertEqual(m["SOH"], 100.0)  # 37624, а не 31025=0
        self.assertEqual(m["localMinSoc"], 15)
        self.assertEqual(m["localMaxSoc"], 100)
        self.assertEqual(m["localMinSocOnGrid"], 40)  # 46611, а не 39152
        self.assertEqual(m["batVolt"], 212.4)  # 37609
        self.assertEqual(m["batCurrent"], 0.0)  # 37610
        self.assertEqual(m["batTemperature"], 35.4)  # 37611
        self.assertEqual(m["RVolt"], 222.1)
        self.assertEqual(m["RCurrent"], 1.2)
        self.assertEqual(m["RFreq"], 49.97)
        self.assertEqual(m["EPSVolt"], 221.4)
        self.assertEqual(m["EPSCurrent"], 1.6)
        self.assertEqual(m["EPSFreq"], 49.99)
        self.assertEqual(m["EPSPower"], 0.183)
        self.assertEqual(m["invTemperation"], 38.2)
        self.assertEqual(m["ambientTemperation"], 42.5)
        self.assertEqual(m["maxChargeCurrent"], 50.0)
        self.assertEqual(m["gridConsumptionPower"], 0.179)
        self.assertEqual(m["feedinPower"], 0.0)
        self.assertEqual(m["gridReactivePowerVAr"], -66.0)
        self.assertEqual(m["gridPowerFactor"], 0.381)
        self.assertEqual(m["loadsPower"], 0.155)
        self.assertEqual(m["batChargePower"], 0.0)
        self.assertEqual(m["batDischargePower"], 0.0)
        self.assertEqual(m["chargeEnergyToTal"], 74.0)
        self.assertEqual(m["chargeEnergyToday"], 0.1)
        self.assertEqual(m["dischargeEnergyToTal"], 26.9)
        self.assertEqual(m["dischargeEnergyToday"], 0.0)
        self.assertEqual(m["gridConsumption"], 188.7)
        self.assertEqual(m["gridConsumptionToday"], 2.4)
        self.assertEqual(m["loads"], 142.1)
        self.assertEqual(m["loadsToday"], 2.1)
        self.assertEqual(m["inverterStatus"], 4)
        self.assertFalse(m["islandMode"])
        self.assertFalse(m["gridLostFlag"])
        self.assertEqual(m["currentFaultCount"], 0)
        self.assertEqual(m["currentFault"], "")
        self.assertNotIn("boostTemperation", m)
        self.assertNotIn("gridStatus", m)

    def test_battery_power_uses_32bit_39237_with_legacy_fallback(self):
        regs = base_regs()
        put32(regs, 39237, -53)  # заряд
        m = modbus_mod.decode_modbus_metrics(regs)
        self.assertEqual(m["batChargePower"], 0.053)
        self.assertEqual(m["batDischargePower"], 0.0)

        put32(regs, 39237, 53)  # розряд
        m = modbus_mod.decode_modbus_metrics(regs)
        self.assertEqual(m["batChargePower"], 0.0)
        self.assertEqual(m["batDischargePower"], 0.053)

        # Якщо нових регістрів немає — працює legacy 31022.
        legacy = base_regs()
        legacy.pop(39237)
        legacy.pop(39238)
        legacy[31022] = 65483  # s16 = -53 (заряд)
        m = modbus_mod.decode_modbus_metrics(legacy)
        self.assertEqual(m["batChargePower"], 0.053)
        self.assertEqual(m["batDischargePower"], 0.0)

    def test_eps_power_prefers_combined_then_r_phase_then_legacy(self):
        regs = base_regs()
        put32(regs, 39216, 250)
        put32(regs, 39210, 183)
        self.assertEqual(modbus_mod.decode_modbus_metrics(regs)["EPSPower"], 0.25)

        regs.pop(39216)
        regs.pop(39217)
        self.assertEqual(modbus_mod.decode_modbus_metrics(regs)["EPSPower"], 0.183)

        regs.pop(39210)
        regs.pop(39211)
        regs[39211] = 207
        self.assertEqual(modbus_mod.decode_modbus_metrics(regs)["EPSPower"], 0.207)

    def test_load_power_prefers_direct_register_and_falls_back_to_balance(self):
        regs = base_regs()
        put32(regs, 39225, 155)
        self.assertEqual(modbus_mod.decode_modbus_metrics(regs)["loadsPower"], 0.155)

        regs.pop(39225)
        regs.pop(39226)
        put32(regs, 39237, -53)
        # grid 179 W (імпорт) + bat -53 W (заряд) = 126 W
        self.assertEqual(modbus_mod.decode_modbus_metrics(regs)["loadsPower"], 0.126)

    def test_grid_sign_and_export(self):
        regs = base_regs()
        put32(regs, 39168, 120)
        m = modbus_mod.decode_modbus_metrics(regs)
        self.assertEqual(m["gridConsumptionPower"], 0.0)
        self.assertEqual(m["feedinPower"], 0.12)

    def test_island_mode_reads_low_word_39066(self):
        regs = base_regs()
        regs[39065] = 0
        regs[39066] = 1
        self.assertTrue(modbus_mod.decode_modbus_metrics(regs)["islandMode"])
        regs[39065] = 1
        regs[39066] = 0
        self.assertFalse(modbus_mod.decode_modbus_metrics(regs)["islandMode"])

    def test_soh_and_soc_fallbacks(self):
        regs = base_regs()
        regs.pop(37624)
        regs[31025] = 99
        self.assertEqual(modbus_mod.decode_modbus_metrics(regs)["SOH"], 99.0)
        regs.pop(37612)
        regs[31024] = 88
        self.assertEqual(modbus_mod.decode_modbus_metrics(regs)["SoC"], 88.0)

    def test_p100_faults_grid_lost_is_not_counted_as_fault(self):
        regs = base_regs()
        regs[39067] = 0x0980  # Grid Lost + Grid Voltage + Grid Frequency
        m = modbus_mod.decode_modbus_metrics(regs)
        self.assertTrue(m["gridLostFlag"])
        self.assertEqual(m["currentFaultCount"], 0)
        self.assertEqual(m["currentFault"], "")
        self.assertEqual(m["alarmWords"], [0x0980, 0, 0])

    def test_p100_faults_decoded_from_39067_39069(self):
        regs = base_regs()
        regs[39067] = 0x0001  # PV Over-voltage
        regs[39068] = 0x0008  # Inverter Over-temperature
        regs[39069] = 0x0200  # Meter Lost
        m = modbus_mod.decode_modbus_metrics(regs)
        self.assertFalse(m["gridLostFlag"])
        self.assertEqual(m["currentFaultCount"], 3)
        self.assertEqual(
            m["currentFault"],
            "PV Over-voltage; Inverter Over-temperature Fault; Meter Lost Fault",
        )

    def test_p100_faults_grid_lost_masks_grid_voltage_and_frequency(self):
        regs = base_regs()
        regs[39067] = 0x0081  # Grid Lost + PV Over-voltage
        m = modbus_mod.decode_modbus_metrics(regs)
        self.assertTrue(m["gridLostFlag"])
        self.assertEqual(m["currentFaultCount"], 1)
        self.assertEqual(m["currentFault"], "PV Over-voltage")

    def test_p100_faults_unknown_bit_reported(self):
        faults, grid_lost = modbus_mod.decode_p100_faults([0x0040, 0, 0])
        self.assertFalse(grid_lost)
        self.assertEqual(faults, ["Alarm1: 0x0040"])

    def test_legacy_fault_fallback_when_p100_alarm_regs_missing(self):
        regs = base_regs()
        for addr in (39067, 39068, 39069):
            regs.pop(addr)
        put32(regs, 31034, 2)  # legacy Grid Voltage Fault (bit 1)
        m = modbus_mod.decode_modbus_metrics(regs)
        self.assertFalse(m["gridLostFlag"])
        self.assertEqual(m["currentFaultCount"], 1)
        self.assertIn("GridVoltFault", m["currentFault"])

        put32(regs, 31034, 1)  # legacy GridLost (bit 0) не є fault
        m = modbus_mod.decode_modbus_metrics(regs)
        self.assertTrue(m["gridLostFlag"])
        self.assertEqual(m["currentFaultCount"], 0)


if __name__ == "__main__":
    unittest.main()
