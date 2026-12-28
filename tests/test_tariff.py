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


from foxagent import config, daily as daily_mod, digests, history, reporting, tariff, utils  # noqa: E402

TZ = datetime.timezone(datetime.timedelta(hours=2))
NS = 23 * 60
NE = 7 * 60


def dt(text: str) -> datetime.datetime:
    return datetime.datetime.fromisoformat(text)


def write_history(path: Path, rows: list[dict]) -> None:
    path.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
        encoding="utf-8",
    )


def hist_rec(t: str, gc, src: str = "modbus") -> dict:
    row = {"t": t, "src": src}
    if gc is not None:
        row["cnt"] = {"gridConsumption": gc}
    return row


def tariff_defaults(**overrides):
    values = {
        "TARIFF_ENABLED": True,
        "TARIFF_NIGHT_START_MIN": NS,
        "TARIFF_NIGHT_END_MIN": NE,
        "TARIFF_DAY_RATE": 4.32,
        "TARIFF_NIGHT_RATE": 2.16,
        "TARIFF_CURRENCY": "грн",
        "TARIFF_MAX_POWER_KW": 20.0,
    }
    values.update(overrides)
    return mock.patch.multiple(config, **values)


class TariffHelperTests(unittest.TestCase):
    def test_parse_hhmm_and_fmt(self):
        self.assertEqual(utils.parse_hhmm_minutes("23:00", 0), 1380)
        self.assertEqual(utils.parse_hhmm_minutes("7:05", 0), 425)
        self.assertEqual(utils.parse_hhmm_minutes("24:00", 123), 123)
        self.assertEqual(utils.parse_hhmm_minutes("bad", 123), 123)
        self.assertEqual(utils.parse_hhmm_minutes(None, 123), 123)
        self.assertEqual(utils.fmt_hhmm(1380), "23:00")
        self.assertEqual(utils.fmt_hhmm(420), "07:00")
        self.assertEqual(utils.fmt_hhmm(1440), "00:00")

    def test_is_night_tariff_time_crossing_midnight_and_same_day(self):
        self.assertTrue(tariff.is_night_tariff_time(dt("2026-12-24T23:00:00"), NS, NE))
        self.assertTrue(tariff.is_night_tariff_time(dt("2026-12-24T23:59:59"), NS, NE))
        self.assertTrue(tariff.is_night_tariff_time(dt("2026-12-25T00:00:00"), NS, NE))
        self.assertTrue(tariff.is_night_tariff_time(dt("2026-12-25T06:59:59"), NS, NE))
        self.assertFalse(tariff.is_night_tariff_time(dt("2026-12-25T07:00:00"), NS, NE))
        self.assertFalse(tariff.is_night_tariff_time(dt("2026-12-24T22:59:59"), NS, NE))
        self.assertFalse(tariff.is_night_tariff_time(dt("2026-12-24T12:00:00"), NS, NE))
        # Нічне вікно в межах однієї доби (напр. 02:00–05:00).
        self.assertTrue(tariff.is_night_tariff_time(dt("2026-12-24T02:00:00"), 120, 300))
        self.assertFalse(tariff.is_night_tariff_time(dt("2026-12-24T05:00:00"), 120, 300))
        self.assertFalse(tariff.is_night_tariff_time(dt("2026-12-24T23:30:00"), 120, 300))
        # Порожнє вікно — усе день.
        self.assertFalse(tariff.is_night_tariff_time(dt("2026-12-24T02:00:00"), 300, 300))

    def test_split_interval_tariff_seconds_boundaries(self):
        d, n = tariff.split_interval_tariff_seconds(
            dt("2026-12-24T22:57:00"), dt("2026-12-24T23:03:00"), NS, NE
        )
        self.assertAlmostEqual(d, 180.0)
        self.assertAlmostEqual(n, 180.0)

        d, n = tariff.split_interval_tariff_seconds(
            dt("2026-12-24T23:57:00"), dt("2026-12-25T00:03:00"), NS, NE
        )
        self.assertEqual(d, 0.0)
        self.assertAlmostEqual(n, 360.0)

        d, n = tariff.split_interval_tariff_seconds(
            dt("2026-12-25T06:57:00"), dt("2026-12-25T07:03:00"), NS, NE
        )
        self.assertAlmostEqual(d, 180.0)
        self.assertAlmostEqual(n, 180.0)

        d, n = tariff.split_interval_tariff_seconds(
            dt("2026-12-24T21:00:00"), dt("2026-12-24T22:00:00"), NS, NE
        )
        self.assertEqual(d, 3600.0)
        self.assertEqual(n, 0.0)

        self.assertEqual(
            tariff.split_interval_tariff_seconds(
                dt("2026-12-24T10:00:00"), dt("2026-12-24T10:00:00"), NS, NE
            ),
            (0.0, 0.0),
        )

    def test_split_interval_same_day_night_window(self):
        d, n = tariff.split_interval_tariff_seconds(
            dt("2026-12-24T01:50:00"), dt("2026-12-24T02:10:00"), 120, 300
        )
        self.assertAlmostEqual(d, 600.0)
        self.assertAlmostEqual(n, 600.0)


class TariffSplitTests(unittest.TestCase):
    def setUp(self):
        self._patcher = tariff_defaults()
        self._patcher.start()

    def tearDown(self):
        self._patcher.stop()

    def test_full_day_split_by_zones(self):
        samples = [
            (dt("2026-12-24T06:50:00"), 12.0),
            (dt("2026-12-24T07:00:00"), 12.0),
            (dt("2026-12-24T07:10:00"), 12.2),  # 0.2 день
            (dt("2026-12-24T12:00:00"), 13.0),  # 0.8 день
            (dt("2026-12-24T22:50:00"), 13.0),
            (dt("2026-12-24T23:00:00"), 13.0),
            (dt("2026-12-24T23:10:00"), 13.2),  # 0.2 ніч
            (dt("2026-12-24T23:40:00"), 13.5),  # 0.3 ніч
            (dt("2026-12-24T23:50:00"), 15.0),  # 1.5 ніч
            (dt("2026-12-25T00:10:00"), 15.0),  # поза вікном дня 24.12
        ]
        split = tariff.compute_tariff_split_from_samples(
            samples, dt("2026-12-24T00:00:00"), dt("2026-12-25T00:00:00")
        )
        self.assertAlmostEqual(split["day_kwh"], 1.0, places=2)
        self.assertAlmostEqual(split["night_kwh"], 2.0, places=2)
        self.assertAlmostEqual(split["total_kwh"], 3.0, places=2)
        self.assertEqual(split["intervals"], 9)  # нульові інтервали теж валідні
        self.assertEqual(split["skipped_jumps"], 0)

    def test_interval_crossing_boundary_splits_proportionally(self):
        samples = [
            (dt("2026-12-24T22:55:00"), 10.0),
            (dt("2026-12-24T23:05:00"), 10.2),  # 0.2 навпіл: 0.1 день / 0.1 ніч
        ]
        split = tariff.compute_tariff_split_from_samples(
            samples, dt("2026-12-24T00:00:00"), dt("2026-12-25T00:00:00")
        )
        self.assertAlmostEqual(split["day_kwh"], 0.1, places=2)
        self.assertAlmostEqual(split["night_kwh"], 0.1, places=2)

        samples = [
            (dt("2026-12-25T06:55:00"), 10.0),
            (dt("2026-12-25T07:05:00"), 10.4),  # 0.4 навпіл: 0.2 день / 0.2 ніч
        ]
        split = tariff.compute_tariff_split_from_samples(
            samples, dt("2026-12-25T00:00:00"), dt("2026-12-26T00:00:00")
        )
        self.assertAlmostEqual(split["day_kwh"], 0.2, places=2)
        self.assertAlmostEqual(split["night_kwh"], 0.2, places=2)

    def test_window_clips_interval_and_baseline_before_start(self):
        samples = [
            (dt("2026-12-24T22:50:00"), 10.0),
            (dt("2026-12-24T23:05:00"), 10.2),  # 15 хв, у вікні 23:00–23:30 лише 5 хв
            (dt("2026-12-24T23:30:00"), 10.4),  # 0.2 у вікні
            (dt("2026-12-24T23:50:00"), 10.4),
        ]
        split = tariff.compute_tariff_split_from_samples(
            samples, dt("2026-12-24T23:00:00"), dt("2026-12-24T23:30:00")
        )
        # Перший інтервал: 0.2 * (5/15) = 0.0667, другий: 0.2 → разом 0.2667
        self.assertAlmostEqual(split["night_kwh"], 0.27, places=2)
        self.assertEqual(split["day_kwh"], 0.0)

    def test_false_zero_is_ignored(self):
        samples = [
            (dt("2026-12-24T10:00:00"), 100.0),
            (dt("2026-12-24T10:05:00"), 0.0),     # хибний нуль
            (dt("2026-12-24T10:10:00"), 100.1),   # повернення → 0.1 за 10 хв
        ]
        split = tariff.compute_tariff_split_from_samples(
            samples, dt("2026-12-24T00:00:00"), dt("2026-12-25T00:00:00")
        )
        self.assertAlmostEqual(split["day_kwh"], 0.1, places=2)
        self.assertEqual(split["night_kwh"], 0.0)
        self.assertEqual(split["skipped_jumps"], 0)

    def test_confirmed_reset_starts_new_segment(self):
        samples = [
            (dt("2026-12-24T10:00:00"), 100.0),
            (dt("2026-12-24T10:05:00"), 0.0),
            (dt("2026-12-24T10:10:00"), 0.1),  # друге падіння нижче anchor → reset
            (dt("2026-12-24T10:15:00"), 0.2),
        ]
        split = tariff.compute_tariff_split_from_samples(
            samples, dt("2026-12-24T00:00:00"), dt("2026-12-25T00:00:00")
        )
        self.assertAlmostEqual(split["day_kwh"], 0.2, places=2)
        self.assertEqual(split["night_kwh"], 0.0)
        self.assertEqual(split["skipped_jumps"], 0)
        self.assertEqual(split["intervals"], 2)

    def test_persistent_false_zero_jump_is_capped(self):
        samples = [
            (dt("2026-12-24T10:00:00"), 100.0),
            (dt("2026-12-24T10:05:00"), 0.0),
            (dt("2026-12-24T10:10:00"), 0.0),
            (dt("2026-12-24T10:15:00"), 100.2),  # стрибок 100 кВт·год за 5 хв
            (dt("2026-12-24T10:20:00"), 100.3),
        ]
        split = tariff.compute_tariff_split_from_samples(
            samples, dt("2026-12-24T00:00:00"), dt("2026-12-25T00:00:00")
        )
        self.assertAlmostEqual(split["day_kwh"], 0.1, places=2)
        self.assertEqual(split["skipped_jumps"], 1)

    def test_duplicate_timestamps_last_wins_and_no_samples(self):
        samples = [
            (dt("2026-12-24T10:00:00"), 10.0),
            (dt("2026-12-24T10:00:00"), 10.0),
            (dt("2026-12-24T10:05:00"), 10.2),
        ]
        split = tariff.compute_tariff_split_from_samples(
            samples, dt("2026-12-24T00:00:00"), dt("2026-12-25T00:00:00")
        )
        self.assertAlmostEqual(split["day_kwh"], 0.2, places=2)
        self.assertEqual(split["intervals"], 1)
        empty = tariff.compute_tariff_split_from_samples(
            [], dt("2026-12-24T00:00:00"), dt("2026-12-25T00:00:00")
        )
        self.assertEqual(empty["intervals"], 0)
        self.assertEqual(empty["day_kwh"], 0.0)

    def test_load_history_samples_skips_bad_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "history.jsonl"
            path.write_text(
                "\n".join([
                    "not json",
                    json.dumps(hist_rec("2026-12-24T10:05:00+02:00", 10.2)),
                    json.dumps(hist_rec("2026-12-24T10:00:00+02:00", 10.0, src="cloud")),
                    json.dumps({"t": "bad", "cnt": {"gridConsumption": 1}}),
                    json.dumps({"t": "2026-12-24T10:10:00+02:00"}),
                ]) + "\n",
                encoding="utf-8",
            )
            samples = tariff.load_tariff_history_samples(path)
        self.assertEqual(
            samples,
            [
                (dt("2026-12-24T10:00:00"), 10.0),
                (dt("2026-12-24T10:05:00"), 10.2),
            ],
        )

    def test_compute_day_tariff_kwh(self):
        samples = [
            (dt("2026-12-24T10:00:00"), 10.0),
            (dt("2026-12-24T10:10:00"), 10.2),
            (dt("2026-12-24T22:50:00"), 10.4),
            (dt("2026-12-24T23:50:00"), 10.4),
        ]
        day = tariff.compute_day_tariff_kwh("2026-12-24", samples=samples)
        self.assertAlmostEqual(day["day_kwh"], 0.4, places=2)
        self.assertEqual(day["night_kwh"], 0.0)
        self.assertIsNone(tariff.compute_day_tariff_kwh("bad-date", samples=samples))
        self.assertIsNone(tariff.compute_day_tariff_kwh("2026-12-20", samples=samples))


class TariffSummaryTests(unittest.TestCase):
    def _make_history(self, tmp: str) -> Path:
        path = Path(tmp) / "history.jsonl"
        write_history(path, [
            hist_rec("2026-12-24T10:00:00+02:00", 60.0),
            hist_rec("2026-12-24T10:10:00+02:00", 60.5),   # 0.5 день
            hist_rec("2026-12-24T23:00:00+02:00", 61.0),   # 0.5 день до 23:00
            hist_rec("2026-12-24T23:55:00+02:00", 61.0),
            hist_rec("2026-12-25T00:00:00+02:00", 61.0),
            hist_rec("2026-12-25T00:30:00+02:00", 61.4),   # 0.4 ніч
            hist_rec("2026-12-25T07:00:00+02:00", 61.4),
            hist_rec("2026-12-25T08:00:00+02:00", 62.0),   # 0.6 день
        ])
        return path

    def test_tariff_cost_fields(self):
        with tariff_defaults():
            cost = tariff.tariff_cost_fields(10.0, 5.0)
            self.assertEqual(cost["day_cost"], 43.2)
            self.assertEqual(cost["night_cost"], 10.8)
            self.assertEqual(cost["total_cost"], 54.0)
            self.assertEqual(cost["currency"], "грн")
        with tariff_defaults(TARIFF_DAY_RATE=None):
            self.assertEqual(tariff.tariff_cost_fields(10.0, 5.0), {})

    def test_build_summary_today_and_month_with_archive_fallback(self):
        now = dt("2026-12-25T12:00:00+02:00")
        archive = {
            "version": 1,
            "days": {
                "2026-12-23": {"date": "2026-12-23", "tariff_kwh": {"day_kwh": 2.0, "night_kwh": 1.0}},
                "2026-12-24": {"date": "2026-12-24"},  # tariff_kwh відсутній → беремо з history
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            hist = self._make_history(tmp)
            with tariff_defaults():
                summary = tariff.build_tariff_summary(
                    now, archive=archive, metrics={"gridConsumption": 62.3}, history_path=hist
                )
        self.assertEqual(summary["night_start"], "23:00")
        self.assertEqual(summary["night_end"], "07:00")
        today = summary["today"]
        self.assertTrue(today["has_data"])
        self.assertAlmostEqual(today["day_kwh"], 0.9, places=2)
        self.assertAlmostEqual(today["night_kwh"], 0.4, places=2)
        self.assertAlmostEqual(today["total_kwh"], 1.3, places=2)
        self.assertEqual(today["day_cost"], 3.89)
        self.assertEqual(today["night_cost"], 0.86)
        self.assertEqual(today["total_cost"], 4.75)

        month = summary["month"]
        self.assertTrue(month["has_data"])
        self.assertEqual(month["days_with_data"], 3)
        self.assertEqual(month["days_expected"], 25)
        self.assertTrue(month["partial"])
        self.assertEqual(month["first_date"], "2026-12-23")
        self.assertEqual(month["last_date"], "2026-12-25")
        self.assertAlmostEqual(month["day_kwh"], 3.9, places=2)
        self.assertAlmostEqual(month["night_kwh"], 1.4, places=2)
        self.assertAlmostEqual(month["total_kwh"], 5.3, places=2)
        self.assertEqual(month["day_cost"], 16.85)
        self.assertEqual(month["night_cost"], 3.02)
        self.assertEqual(month["total_cost"], 19.87)

    def test_build_summary_disabled_and_without_data(self):
        now = dt("2026-12-25T12:00:00+02:00")
        with tariff_defaults(TARIFF_ENABLED=False):
            self.assertIsNone(tariff.build_tariff_summary(now, archive={"days": {}}))
        with tempfile.TemporaryDirectory() as tmp:
            hist = Path(tmp) / "empty.jsonl"
            with tariff_defaults():
                summary = tariff.build_tariff_summary(now, archive={"days": {}}, history_path=hist)
        self.assertFalse(summary["today"]["has_data"])
        self.assertFalse(summary["month"]["has_data"])
        self.assertIsNone(summary["today"]["day_kwh"])
        self.assertIsNone(summary["month"]["total_kwh"])

    def test_format_summary_block_with_and_without_rates(self):
        now = dt("2026-12-25T12:00:00+02:00")
        with tempfile.TemporaryDirectory() as tmp:
            hist = self._make_history(tmp)
            with tariff_defaults():
                summary = tariff.build_tariff_summary(
                    now, archive={"days": {}}, metrics={"gridConsumption": 62.3}, history_path=hist
                )
            text = tariff.format_tariff_summary_block(summary)
            self.assertIn("ніч 23:00–07:00", text)
            self.assertIn("оцінка за лічильником інвертора", text)
            self.assertIn("• Сьогодні (25.12): день 0.90 + ніч 0.40 = 1.30 кВт·год; 4.75 грн (день 3.89, ніч 0.86)", text)
            self.assertIn("• За місяць (з 24.12 по 25.12, дані за 2 з 25 дн.):", text)
            self.assertIn("• Тариф: день 4.32 грн/кВт·год, ніч 2.16 грн/кВт·год", text)

            with tariff_defaults(TARIFF_DAY_RATE=None, TARIFF_NIGHT_RATE=None):
                summary_no_rates = tariff.build_tariff_summary(
                    now, archive={"days": {}}, metrics={"gridConsumption": 62.3}, history_path=hist
                )
            text_no_rates = tariff.format_tariff_summary_block(summary_no_rates)
            self.assertNotIn("грн (день", text_no_rates)
            self.assertIn("• Тариф: не задано — показано лише кВт·год", text_no_rates)

        self.assertEqual(tariff.format_tariff_summary_block(None), "")
        self.assertEqual(tariff.format_tariff_summary_block({"enabled": False}), "")
        empty_text = tariff.format_tariff_summary_block({
            "enabled": True,
            "night_start": "23:00",
            "night_end": "07:00",
            "currency": "грн",
            "today": {"date": "2026-12-25", "has_data": False},
            "month": {"has_data": False},
        })
        self.assertIn("• Сьогодні (25.12): немає даних", empty_text)
        self.assertIn("• За місяць: немає даних", empty_text)

    def test_backfill_archive_tariffs(self):
        now = dt("2026-12-25T12:00:00+02:00")
        archive = {
            "version": 1,
            "days": {
                "2026-12-23": {"date": "2026-12-23", "tariff_kwh": {"day_kwh": 8.0, "night_kwh": 9.0}},
                "2026-12-24": {"date": "2026-12-24"},
                "2026-12-25": {"date": "2026-12-25"},
                "2026-12-20": {"date": "2026-12-20"},
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            hist = self._make_history(tmp)
            with tariff_defaults():
                changed = tariff.backfill_archive_tariffs(archive, now, path=hist)
        self.assertEqual(changed, 1)
        # Існуючий tariff_kwh не перезаписується.
        self.assertEqual(archive["days"]["2026-12-23"]["tariff_kwh"], {"day_kwh": 8.0, "night_kwh": 9.0})
        # 12-24 заповнено з history (0.5+0.5 день).
        self.assertEqual(archive["days"]["2026-12-24"]["tariff_kwh"], {"day_kwh": 1.0, "night_kwh": 0.0})
        # Поточний день і день поза history не чіпаємо.
        self.assertNotIn("tariff_kwh", archive["days"]["2026-12-25"])
        self.assertNotIn("tariff_kwh", archive["days"]["2026-12-20"])

    def test_finalize_archive_adds_tariff_kwh(self):
        rows = [
            {"t": "2026-12-23T10:00:00+02:00", "src": "modbus", "v": 220.0, "cnt": {"gridConsumption": 50.0}},
            {"t": "2026-12-23T10:10:00+02:00", "src": "modbus", "v": 220.0, "cnt": {"gridConsumption": 50.2}},
            {"t": "2026-12-23T22:50:00+02:00", "src": "modbus", "v": 220.0, "cnt": {"gridConsumption": 50.3}},
            {"t": "2026-12-23T23:50:00+02:00", "src": "modbus", "v": 0.5, "cnt": {"gridConsumption": 50.3}},
        ]
        now = dt("2026-12-24T00:00:30+02:00")
        state = {"daily_stats": {"date": "2026-12-23", "checks": 10}, "outage": {"active": False}}
        archive = {"version": 1, "days": {}}
        with tempfile.TemporaryDirectory() as tmp:
            hist = Path(tmp) / "history.jsonl"
            write_history(hist, rows)
            with tariff_defaults(), mock.patch.object(config, "HISTORY_FILE", hist):
                records = daily_mod.finalize_stale_daily_archive(archive, now, state)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["tariff_kwh"], {"day_kwh": 0.3, "night_kwh": 0.0})

    def test_aggregate_and_digest_include_tariff(self):
        archive = {
            "version": 1,
            "days": {
                "2026-12-21": {
                    "date": "2026-12-21", "complete": True,
                    "energy_kwh": {"grid": 4.0, "load": 5.0},
                    "tariff_kwh": {"day_kwh": 2.0, "night_kwh": 1.0},
                },
                "2026-12-22": {
                    "date": "2026-12-22", "complete": True,
                    "energy_kwh": {"grid": 4.5, "load": 5.5},
                    "tariff_kwh": {"day_kwh": 1.0, "night_kwh": 0.5},
                },
            },
        }
        agg = digests.aggregate_archive_days(
            archive, datetime.date(2026, 12, 21), datetime.date(2026, 12, 22)
        )
        self.assertEqual(agg["tariff"], {
            "day_kwh": 3.0, "night_kwh": 1.5, "total_kwh": 4.5, "days": 2,
        })
        now = dt("2026-12-28T09:00:00+02:00")
        with tariff_defaults():
            text = digests.build_weekly_digest(archive, now)
        self.assertIn("• З мережі за зонами: день 3.0, ніч 1.5 кВт·год (вартість 16.20 грн)", text)

    def test_snapshot_context_and_prompt_include_tariff_summary(self):
        now = dt("2026-12-25T12:00:00+02:00")
        with tempfile.TemporaryDirectory() as tmp:
            hist = self._make_history(tmp)
            with tariff_defaults(), mock.patch.object(config, "HISTORY_FILE", hist):
                ctx = reporting.build_snapshot_context(
                    "2026-12-25 12:00:00",
                    "modbus",
                    {"SoC": 98, "gridConsumption": 62.3},
                    {"outage": {"active": False}},
                    {"start_counters": {}, "last_counters": {}},
                    [],
                    [],
                    now=now,
                    history_hours=24,
                )
        self.assertIsNotNone(ctx["tariff_summary"])
        self.assertAlmostEqual(ctx["tariff_summary"]["today"]["total_kwh"], 1.3, places=2)
        prompt = reporting.make_daily_prompt(ctx)
        self.assertIn("tariff_summary", prompt)
        self.assertIn("не перераховуй", prompt)


if __name__ == "__main__":
    unittest.main()
