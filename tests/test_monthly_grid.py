import datetime
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

AGENT_DIR = Path(__file__).resolve().parents[1]
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))


from foxagent import config, history, monthly_grid  # noqa: E402

TZ = datetime.timezone(datetime.timedelta(hours=2))
NOW = datetime.datetime(2026, 12, 23, 17, 0, tzinfo=TZ)


def make_metrics(total, today=None):
    metrics = {"gridConsumption": total}
    if today is not None:
        metrics["gridConsumptionToday"] = today
    return metrics


def make_state(**overrides):
    mg = {
        "month": "2026-12",
        "started_at": "2026-12-15",
        "partial": True,
        "offset_kwh": 0.0,
        "seg_start_total": 10.0,
        "last_total": 50.0,
        "last_date": "2026-12-22",
        "accumulated_kwh": 40.0,
        "history": {},
    }
    mg.update(overrides)
    return {"monthly_grid": mg}


class MonthlyGridTests(unittest.TestCase):
    def test_normal_growth(self):
        state = make_state()
        monthly_grid.update_monthly_grid(state, NOW, make_metrics(55.5), "modbus")
        mg = state["monthly_grid"]
        self.assertAlmostEqual(mg["accumulated_kwh"], 45.5)
        self.assertAlmostEqual(mg["last_total"], 55.5)
        self.assertAlmostEqual(mg["seg_start_total"], 10.0)
        self.assertAlmostEqual(mg["offset_kwh"], 0.0)
        self.assertNotIn("pending_reset", mg)
        self.assertEqual(mg["last_date"], "2026-12-23")

    def test_single_false_zero_is_ignored(self):
        state = make_state()
        monthly_grid.update_monthly_grid(state, NOW, make_metrics(0.0), "modbus")
        mg = state["monthly_grid"]
        # Під час очікування підтвердження нічого не перераховано.
        self.assertAlmostEqual(mg["accumulated_kwh"], 40.0)
        self.assertAlmostEqual(mg["offset_kwh"], 0.0)
        self.assertAlmostEqual(mg["seg_start_total"], 10.0)
        self.assertAlmostEqual(mg["last_total"], 50.0)
        self.assertEqual(mg["pending_reset"]["count"], 1)
        self.assertEqual(mg["pending_reset"]["prev_total"], 50.0)

        later = NOW + datetime.timedelta(minutes=1)
        monthly_grid.update_monthly_grid(state, later, make_metrics(51.0), "modbus")
        mg = state["monthly_grid"]
        self.assertNotIn("pending_reset", mg)
        self.assertAlmostEqual(mg["accumulated_kwh"], 41.0)
        self.assertAlmostEqual(mg["offset_kwh"], 0.0)
        self.assertAlmostEqual(mg["seg_start_total"], 10.0)
        self.assertAlmostEqual(mg["last_total"], 51.0)

    def test_confirmed_reset_records_offset(self):
        state = make_state()
        monthly_grid.update_monthly_grid(state, NOW, make_metrics(0.0), "modbus")
        monthly_grid.update_monthly_grid(
            state, NOW + datetime.timedelta(minutes=1), make_metrics(0.5), "modbus"
        )
        mg = state["monthly_grid"]
        self.assertNotIn("pending_reset", mg)
        self.assertAlmostEqual(mg["offset_kwh"], 40.0)
        self.assertAlmostEqual(mg["seg_start_total"], 0.0)
        self.assertAlmostEqual(mg["last_total"], 0.5)
        self.assertAlmostEqual(mg["accumulated_kwh"], 40.5)

        state["monthly_grid"] = mg
        monthly_grid.update_monthly_grid(
            state, NOW + datetime.timedelta(minutes=2), make_metrics(3.0), "modbus"
        )
        self.assertAlmostEqual(state["monthly_grid"]["accumulated_kwh"], 43.0)

    def test_multiple_resets(self):
        state = make_state()
        monthly_grid.update_monthly_grid(state, NOW, make_metrics(0.0), "modbus")
        monthly_grid.update_monthly_grid(
            state, NOW + datetime.timedelta(minutes=1), make_metrics(0.0), "modbus"
        )
        self.assertAlmostEqual(state["monthly_grid"]["accumulated_kwh"], 40.0)
        monthly_grid.update_monthly_grid(
            state, NOW + datetime.timedelta(minutes=2), make_metrics(5.0), "modbus"
        )
        self.assertAlmostEqual(state["monthly_grid"]["accumulated_kwh"], 45.0)

        # Друге справжнє скидання: 5 -> 0
        monthly_grid.update_monthly_grid(
            state, NOW + datetime.timedelta(minutes=3), make_metrics(0.0), "modbus"
        )
        monthly_grid.update_monthly_grid(
            state, NOW + datetime.timedelta(minutes=4), make_metrics(0.2), "modbus"
        )
        mg = state["monthly_grid"]
        self.assertAlmostEqual(mg["offset_kwh"], 45.0)
        self.assertAlmostEqual(mg["seg_start_total"], 0.0)
        self.assertAlmostEqual(mg["last_total"], 0.2)
        self.assertAlmostEqual(mg["accumulated_kwh"], 45.2)

    def test_pending_reset_survives_state_reload(self):
        state = make_state()
        monthly_grid.update_monthly_grid(state, NOW, make_metrics(0.0), "modbus")
        reloaded = json.loads(json.dumps(state, ensure_ascii=False))
        monthly_grid.update_monthly_grid(
            reloaded, NOW + datetime.timedelta(minutes=1), make_metrics(0.0), "modbus"
        )
        mg = reloaded["monthly_grid"]
        self.assertAlmostEqual(mg["accumulated_kwh"], 40.0)
        self.assertAlmostEqual(mg["offset_kwh"], 40.0)
        self.assertAlmostEqual(mg["seg_start_total"], 0.0)

    def test_cloud_source_does_not_change_monthly_grid(self):
        state = make_state()
        before = json.dumps(state, sort_keys=True)
        monthly_grid.update_monthly_grid(state, NOW, make_metrics(0.0), "cloud")
        self.assertEqual(json.dumps(state, sort_keys=True), before)

    def test_pending_does_not_advance_on_cloud_fallback(self):
        state = make_state()
        monthly_grid.update_monthly_grid(state, NOW, make_metrics(0.0), "modbus")
        monthly_grid.update_monthly_grid(
            state, NOW + datetime.timedelta(minutes=1), make_metrics(0.0), "cloud"
        )
        self.assertEqual(state["monthly_grid"]["pending_reset"]["count"], 1)
        self.assertAlmostEqual(state["monthly_grid"]["last_total"], 50.0)

    def test_month_transition_normal(self):
        state = make_state(
            month="2026-11",
            started_at="2026-11-01",
            seg_start_total=50.0,
            last_total=100.0,
            offset_kwh=10.0,
            accumulated_kwh=60.0,
        )
        dec_now = datetime.datetime(2026, 12, 1, 0, 5, tzinfo=TZ)
        monthly_grid.update_monthly_grid(state, dec_now, make_metrics(102.0, 2.0), "modbus")
        mg = state["monthly_grid"]
        self.assertEqual(mg["month"], "2026-12")
        self.assertAlmostEqual(mg["history"]["2026-11"]["kwh"], 60.0)
        self.assertAlmostEqual(mg["offset_kwh"], 0.0)
        self.assertAlmostEqual(mg["seg_start_total"], 100.0)
        self.assertAlmostEqual(mg["last_total"], 102.0)
        self.assertAlmostEqual(mg["accumulated_kwh"], 2.0)
        self.assertNotIn("pending_reset", mg)

    def test_month_transition_with_pending_true_reset(self):
        state = make_state(
            month="2026-11",
            started_at="2026-11-01",
            seg_start_total=50.0,
            last_total=100.0,
            offset_kwh=10.0,
            accumulated_kwh=60.0,
        )
        dec_now = datetime.datetime(2026, 12, 1, 0, 0, tzinfo=TZ)
        monthly_grid.update_monthly_grid(state, dec_now, make_metrics(0.0, 0.0), "modbus")
        mg = state["monthly_grid"]
        self.assertEqual(mg["month"], "2026-12")
        self.assertAlmostEqual(mg["history"]["2026-11"]["kwh"], 60.0)
        self.assertAlmostEqual(mg["accumulated_kwh"], 0.0)
        self.assertAlmostEqual(mg["seg_start_total"], 100.0)
        self.assertEqual(mg["pending_reset"]["count"], 1)

        monthly_grid.update_monthly_grid(
            state, dec_now + datetime.timedelta(minutes=1), make_metrics(0.2, 0.2), "modbus"
        )
        mg = state["monthly_grid"]
        self.assertNotIn("pending_reset", mg)
        self.assertAlmostEqual(mg["seg_start_total"], 0.0)
        self.assertAlmostEqual(mg["last_total"], 0.2)
        self.assertAlmostEqual(mg["accumulated_kwh"], 0.2)
        self.assertAlmostEqual(mg["offset_kwh"], 0.0)

        monthly_grid.update_monthly_grid(
            state, dec_now + datetime.timedelta(minutes=2), make_metrics(3.0, 3.0), "modbus"
        )
        # Старий місяць не потрапляє в новий, 100 кВт·год не додаються.
        self.assertAlmostEqual(state["monthly_grid"]["accumulated_kwh"], 3.0)

    def test_month_transition_with_pending_false_drop(self):
        state = make_state(
            month="2026-11",
            started_at="2026-11-01",
            seg_start_total=50.0,
            last_total=100.0,
            offset_kwh=10.0,
            accumulated_kwh=60.0,
        )
        dec_now = datetime.datetime(2026, 12, 1, 0, 0, tzinfo=TZ)
        monthly_grid.update_monthly_grid(state, dec_now, make_metrics(0.0, 0.0), "modbus")
        monthly_grid.update_monthly_grid(
            state, dec_now + datetime.timedelta(minutes=1), make_metrics(101.0, 1.0), "modbus"
        )
        mg = state["monthly_grid"]
        self.assertNotIn("pending_reset", mg)
        self.assertEqual(mg["month"], "2026-12")
        self.assertAlmostEqual(mg["history"]["2026-11"]["kwh"], 60.0)
        self.assertAlmostEqual(mg["seg_start_total"], 100.0)
        self.assertAlmostEqual(mg["last_total"], 101.0)
        self.assertAlmostEqual(mg["accumulated_kwh"], 1.0)

    def test_month_transition_real_reset_without_pending(self):
        state = make_state(
            month="2026-11",
            started_at="2026-11-01",
            seg_start_total=50.0,
            last_total=100.0,
            offset_kwh=10.0,
            accumulated_kwh=60.0,
        )
        dec_now = datetime.datetime(2026, 12, 1, 0, 5, tzinfo=TZ)
        monthly_grid.update_monthly_grid(state, dec_now, make_metrics(1.0, 1.0), "modbus")
        mg = state["monthly_grid"]
        # Перше низьке читання на межі місяця ще перевіряється.
        self.assertEqual(mg["month"], "2026-12")
        self.assertAlmostEqual(mg["history"]["2026-11"]["kwh"], 60.0)
        self.assertEqual(mg["pending_reset"]["count"], 1)
        self.assertAlmostEqual(mg["accumulated_kwh"], 0.0)

        monthly_grid.update_monthly_grid(
            state, dec_now + datetime.timedelta(minutes=1), make_metrics(1.5, 1.5), "modbus"
        )
        mg = state["monthly_grid"]
        self.assertNotIn("pending_reset", mg)
        self.assertAlmostEqual(mg["seg_start_total"], 0.0)
        self.assertAlmostEqual(mg["accumulated_kwh"], 1.5)

    def test_month_transition_real_reset_keeps_today_consumption(self):
        state = make_state(
            month="2026-11",
            started_at="2026-11-01",
            seg_start_total=50.0,
            last_total=100.0,
            offset_kwh=10.0,
            accumulated_kwh=60.0,
        )
        dec_now = datetime.datetime(2026, 12, 1, 8, 0, tzinfo=TZ)
        monthly_grid.update_monthly_grid(state, dec_now, make_metrics(5.0, 5.0), "modbus")
        monthly_grid.update_monthly_grid(
            state, dec_now + datetime.timedelta(minutes=1), make_metrics(5.2, 5.2), "modbus"
        )
        mg = state["monthly_grid"]
        self.assertNotIn("pending_reset", mg)
        self.assertAlmostEqual(mg["seg_start_total"], 0.0)
        self.assertAlmostEqual(mg["last_total"], 5.2)
        self.assertAlmostEqual(mg["accumulated_kwh"], 5.2)

    def test_pending_from_previous_month_confirms_at_boundary(self):
        state = make_state(
            month="2026-11",
            started_at="2026-11-01",
            seg_start_total=50.0,
            last_total=100.0,
            offset_kwh=10.0,
            accumulated_kwh=60.0,
        )
        nov_now = datetime.datetime(2026, 11, 30, 23, 59, tzinfo=TZ)
        monthly_grid.update_monthly_grid(state, nov_now, make_metrics(0.0, 20.0), "modbus")
        self.assertEqual(state["monthly_grid"]["pending_reset"]["count"], 1)
        self.assertAlmostEqual(state["monthly_grid"]["accumulated_kwh"], 60.0)

        dec_now = datetime.datetime(2026, 12, 1, 0, 0, tzinfo=TZ)
        monthly_grid.update_monthly_grid(state, dec_now, make_metrics(0.0, 0.0), "modbus")
        mg = state["monthly_grid"]
        self.assertNotIn("pending_reset", mg)
        self.assertEqual(mg["month"], "2026-12")
        self.assertAlmostEqual(mg["history"]["2026-11"]["kwh"], 60.0)
        self.assertAlmostEqual(mg["seg_start_total"], 0.0)
        self.assertAlmostEqual(mg["accumulated_kwh"], 0.0)

    def test_seed_from_empty_or_corrupt_history_falls_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            hist = Path(tmp) / "history.jsonl"
            hist.write_text(
                "not json\n{}\n{\"t\":\"bad-date\",\"src\":\"modbus\"}\n",
                encoding="utf-8",
            )
            with mock.patch.object(config, "HISTORY_FILE", hist):
                seeded = monthly_grid.seed_monthly_grid_from_history(NOW, 123.4, 3.4)
        self.assertEqual(seeded["month"], "2026-12")
        self.assertEqual(seeded["started_at"], "2026-12-23")
        self.assertTrue(seeded["partial"])
        self.assertAlmostEqual(seeded["offset_kwh"], 0.0)
        self.assertAlmostEqual(seeded["seg_start_total"], 120.0)
        self.assertAlmostEqual(seeded["accumulated_kwh"], 3.4)

        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing.jsonl"
            with mock.patch.object(config, "HISTORY_FILE", missing):
                seeded = monthly_grid.seed_monthly_grid_from_history(NOW, 20.0, None)
        self.assertAlmostEqual(seeded["seg_start_total"], 20.0)
        self.assertAlmostEqual(seeded["accumulated_kwh"], 0.0)

    def test_state_with_missing_monthly_keys_initializes(self):
        state = {"monthly_grid": {}}
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing.jsonl"
            with mock.patch.object(config, "HISTORY_FILE", missing):
                monthly_grid.update_monthly_grid(state, NOW, make_metrics(12.0, 2.0), "modbus")
        mg = state["monthly_grid"]
        self.assertEqual(mg["month"], "2026-12")
        self.assertAlmostEqual(mg["accumulated_kwh"], 2.0)


if __name__ == "__main__":
    unittest.main()
