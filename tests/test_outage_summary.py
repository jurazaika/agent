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


from foxagent import config, history, outages, reporting  # noqa: E402

TZ = datetime.timezone(datetime.timedelta(hours=2))
NOW = datetime.datetime(2026, 12, 24, 12, 0, tzinfo=TZ)


def rec(t, v=220.0, soc=None, eps=None, **extra):
    row = {"t": t, "src": "modbus", "v": v, "soc": soc, "eps": eps}
    row.update(extra)
    return row


def write_history(path: Path, rows: list[dict]) -> None:
    path.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
        encoding="utf-8",
    )


class OutageSummaryTests(unittest.TestCase):
    def test_two_outages_and_outside_window_ignored(self):
        rows = [
            # Старе відключення поза 24-годинним вікном.
            rec("2026-12-22T10:00:00+02:00", v=1.0, soc=90, eps=0.3),
            rec("2026-12-22T11:00:00+02:00", v=220.0, soc=89, eps=0.2),
            rec("2026-12-23T17:00:00+02:00", v=225.0, soc=99, eps=0.2),
            rec("2026-12-23T18:02:03+02:00", v=1.4, soc=98, eps=0.487),
            rec("2026-12-23T18:07:00+02:00", v=1.1, soc=98, eps=0.31),
            rec("2026-12-23T19:22:04+02:00", v=0.8, soc=93, eps=0.536),
            rec("2026-12-23T19:29:04+02:00", v=220.2, soc=93, eps=0.343),
            rec("2026-12-24T09:00:00+02:00", v=0.5, soc=90, eps=0.2),
            # Проміжна напруга під час активного відключення не закриває інтервал.
            rec("2026-12-24T09:06:00+02:00", v=90.0, soc=89, eps=1.5),
            rec("2026-12-24T09:12:00+02:00", v=225.0, soc=88, eps=0.1),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            hist = Path(tmp) / "history.jsonl"
            write_history(hist, rows)
            with mock.patch.object(config, "HISTORY_FILE", hist):
                summary = outages.compute_history_outages(NOW, hours=24)

        self.assertEqual(summary["outage_count"], 2)
        self.assertEqual(summary["samples"], 8)
        self.assertEqual(summary["total_duration_min"], 99)
        self.assertEqual(summary["total_duration_text"], "1 год 39 хв")
        self.assertFalse(summary["has_ongoing_outage"])

        first, second = summary["outages"]
        self.assertEqual(first["start_local"], "23.12 18:02")
        self.assertEqual(first["end_local"], "23.12 19:29")
        self.assertEqual(first["duration_min"], 87)
        self.assertEqual(first["duration_text"], "1 год 27 хв")
        self.assertFalse(first["ongoing"])
        self.assertEqual(first["soc_start"], 98.0)
        self.assertEqual(first["soc_min"], 93.0)
        self.assertEqual(first["eps_peak_kw"], 0.54)
        self.assertEqual(first["min_grid_v"], 0.8)

        self.assertEqual(second["start_local"], "24.12 09:00")
        self.assertEqual(second["end_local"], "24.12 09:12")
        self.assertEqual(second["duration_min"], 12)
        self.assertEqual(second["duration_text"], "12 хв")
        self.assertEqual(second["soc_start"], 90.0)
        self.assertEqual(second["soc_min"], 89.0)
        self.assertEqual(second["eps_peak_kw"], 1.5)

    def test_ongoing_outage_uses_state_start_if_earlier(self):
        rows = [
            rec("2026-12-24T11:30:00+02:00", v=0.9, soc=95, eps=0.4),
            rec("2026-12-24T11:40:00+02:00", v=0.8, soc=94, eps=0.5),
        ]
        state = {"active": True, "started_at": "2026-12-24T11:25:00+02:00"}
        with tempfile.TemporaryDirectory() as tmp:
            hist = Path(tmp) / "history.jsonl"
            write_history(hist, rows)
            with mock.patch.object(config, "HISTORY_FILE", hist):
                summary = outages.compute_history_outages(NOW, hours=24, outage_state=state)

        self.assertEqual(summary["outage_count"], 1)
        self.assertTrue(summary["has_ongoing_outage"])
        item = summary["outages"][0]
        self.assertTrue(item["ongoing"])
        self.assertIsNone(item["end"])
        self.assertEqual(item["start_local"], "24.12 11:25")
        self.assertEqual(item["duration_min"], 35)
        self.assertEqual(item["duration_text"], "35 хв")

    def test_active_state_without_low_history_row_creates_ongoing_outage(self):
        rows = [rec("2026-12-24T11:00:00+02:00", v=220.0, soc=95, eps=0.2)]
        state = {"active": True, "started_at": "2026-12-24T11:50:00+02:00"}
        with tempfile.TemporaryDirectory() as tmp:
            hist = Path(tmp) / "history.jsonl"
            write_history(hist, rows)
            with mock.patch.object(config, "HISTORY_FILE", hist):
                summary = outages.compute_history_outages(NOW, hours=24, outage_state=state)

        self.assertEqual(summary["outage_count"], 1)
        item = summary["outages"][0]
        self.assertTrue(item["ongoing"])
        self.assertEqual(item["start_local"], "24.12 11:50")
        self.assertEqual(item["duration_min"], 10)
        self.assertEqual(summary["total_duration_text"], "10 хв")

    def test_no_outages_and_residual_voltage_without_active_not_counted(self):
        rows = [
            rec("2026-12-24T10:00:00+02:00", v=220.0, soc=99, eps=0.2),
            rec("2026-12-24T10:05:00+02:00", v=90.0, soc=99, eps=0.2),
            rec("2026-12-24T10:10:00+02:00", v=None, soc=99, eps=0.2),
            rec("2026-12-24T10:15:00+02:00", v=225.0, soc=99, eps=0.2),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            hist = Path(tmp) / "history.jsonl"
            write_history(hist, rows)
            with mock.patch.object(config, "HISTORY_FILE", hist):
                summary = outages.compute_history_outages(NOW, hours=24)

        self.assertEqual(summary["outage_count"], 0)
        self.assertEqual(summary["outages"], [])
        self.assertEqual(summary["total_duration_min"], 0)
        self.assertEqual(summary["total_duration_text"], "0 хв")
        self.assertFalse(summary["has_ongoing_outage"])

    def test_grid_lost_flag_with_high_voltage_starts_and_restores_outage(self):
        rows = [
            rec("2026-12-24T10:00:00+02:00", v=220.0, soc=97, eps=0.4, gl=True),
            rec("2026-12-24T10:05:00+02:00", v=221.0, soc=97, eps=0.3),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            hist = Path(tmp) / "history.jsonl"
            write_history(hist, rows)
            with mock.patch.object(config, "HISTORY_FILE", hist):
                summary = outages.compute_history_outages(NOW, hours=24)

        self.assertEqual(summary["outage_count"], 1)
        item = summary["outages"][0]
        self.assertEqual(item["duration_min"], 5)
        self.assertFalse(item["ongoing"])

    def test_format_outage_summary_block(self):
        summary = {
            "window_hours": 24,
            "outage_count": 1,
            "total_duration_text": "35 хв",
            "outages": [
                {
                    "start_local": "24.12 11:25",
                    "end_local": None,
                    "ongoing": True,
                    "duration_text": "35 хв",
                    "soc_start": 95.0,
                    "soc_min": 94.0,
                    "eps_peak_kw": 0.5,
                }
            ],
        }
        text = outages.format_outage_summary_block(summary)
        self.assertIn("Відключення мережі за останні 24 год:", text)
        self.assertIn("• 1. 24.12 11:25–триває — 35 хв (SoC 95%→94%, пік EPS 0.50 кВт)", text)
        self.assertIn("• Усього відключень: 1; сумарна тривалість: 35 хв", text)

        empty = outages.format_outage_summary_block(
            {"window_hours": 24, "outage_count": 0, "outages": []}
        )
        self.assertEqual(empty, "Відключення мережі за останні 24 год:\n• Не зафіксовано")
        self.assertEqual(outages.format_outage_summary_block(None), "")

    def test_build_context_includes_outage_summary_and_prompts_use_it(self):
        rows = [
            rec("2026-12-24T09:00:00+02:00", v=0.5, soc=90, eps=0.2),
            rec("2026-12-24T09:12:00+02:00", v=225.0, soc=88, eps=0.1),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            hist = Path(tmp) / "history.jsonl"
            write_history(hist, rows)
            with mock.patch.object(config, "HISTORY_FILE", hist):
                ctx = reporting.build_snapshot_context(
                    "2026-12-24 12:00:00 EET+0200",
                    "modbus",
                    {"SoC": 98, "RVolt": 220.0, "loadsPower": 0.3},
                    {"outage": {"active": False}},
                    {"start_counters": {}, "last_counters": {}},
                    [],
                    [],
                    now=NOW,
                    history_hours=24,
                )

        self.assertEqual(ctx["outage_summary"]["outage_count"], 1)
        self.assertEqual(ctx["outage_summary"]["total_duration_text"], "12 хв")
        daily = reporting.make_daily_prompt(ctx)
        alert = reporting.make_alert_prompt(ctx)
        self.assertIn("outage_summary", daily)
        self.assertIn('"outage_count": 1', daily)
        self.assertIn('"total_duration_text": "12 хв"', daily)
        self.assertIn("не перераховуй тривалість", daily)
        self.assertNotIn("суммароно", daily)
        self.assertIn("outage_summary", alert)

    def test_append_history_sample_stores_grid_lost_flag_only_when_true(self):
        with tempfile.TemporaryDirectory() as tmp:
            hist = Path(tmp) / "history.jsonl"
            with mock.patch.object(config, "HISTORY_FILE", hist):
                history.append_history_sample(
                    NOW,
                    {"SoC": 95, "RVolt": 220.0, "gridLostFlag": True},
                    [],
                    "modbus",
                )
                history.append_history_sample(
                    NOW + datetime.timedelta(minutes=5),
                    {"SoC": 95, "RVolt": 220.0},
                    [],
                    "modbus",
                )
            rows = [json.loads(line) for line in hist.read_text(encoding="utf-8").splitlines()]
        self.assertTrue(rows[0].get("gl") is True)
        self.assertNotIn("gl", rows[1])


if __name__ == "__main__":
    unittest.main()
