import contextlib
import datetime
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

AGENT_DIR = Path(__file__).resolve().parents[1]
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))


from foxagent import config, daily as daily_mod, digests, history, outages, state as state_mod, utils  # noqa: E402

TZ = datetime.timezone(datetime.timedelta(hours=2))


def rec(t, v=220.0, soc=None, eps=None, **extra):
    row = {"t": t, "src": "modbus", "v": v, "soc": soc, "eps": eps}
    row.update(extra)
    return row


def write_history(path: Path, rows: list[dict]) -> None:
    path.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
        encoding="utf-8",
    )


def day_stats(date_str: str = "2026-12-23", **overrides) -> dict:
    stats = {
        "date": date_str,
        "checks": 1440,
        "zero_volt_checks": 1,
        "grid_lost_checks": 0,
        "min_soc": 90.0,
        "max_soc": 98.0,
        "min_volt": 210.0,
        "max_volt": 230.0,
        "max_grid_kw": 1.5,
        "max_load_kw": 1.2,
        "max_bat_t": 35.0,
        "max_inv_t": 40.0,
        "start_counters": {
            "gridConsumption": 100.0,
            "loads": 200.0,
            "chargeEnergyToTal": 10.0,
            "dischargeEnergyToTal": 5.0,
        },
        "last_counters": {
            "gridConsumption": 104.5,
            "loads": 205.2,
            "chargeEnergyToTal": 12.0,
            "dischargeEnergyToTal": 7.5,
        },
        "last_inverter_today": {
            "gridConsumptionToday": 4.6,
            "loadsToday": 5.3,
            "chargeEnergyToday": 2.1,
            "dischargeEnergyToday": 2.6,
        },
        "last_soh": 100.0,
        "events": ["12:00 [АЛЕРТ] тест"],
    }
    stats.update(overrides)
    return stats


def archive_day(
    date_str: str,
    grid: float = 4.0,
    load: float = 5.0,
    charge: float = 2.0,
    discharge: float = 2.5,
    outage_count: int = 0,
    outage_min: int = 0,
    grid_lost: int = 0,
    min_soc: float = 90.0,
    max_soc: float = 98.0,
    soh: float = 100.0,
    **extra,
) -> dict:
    record = {
        "date": date_str,
        "checks": 288,
        "energy_kwh": {
            "grid": grid,
            "load": load,
            "charge": charge,
            "discharge": discharge,
        },
        "outage": {
            "count": outage_count,
            "total_duration_min": outage_min,
            "total_duration_text": utils.format_duration_minutes(outage_min) if outage_min > 0 else "0 хв",
            "outages": [],
        },
        "min_soc": min_soc,
        "max_soc": max_soc,
        "max_load_kw": 1.2,
        "max_bat_t": 35.0,
        "min_volt": 200.0,
        "max_volt": 250.0,
        "max_inv_t": 40.0,
        "zero_volt_checks": 0,
        "grid_lost_checks": grid_lost,
        "soh": soh,
        "complete": True,
    }
    record.update(extra)
    return record


def make_archive(days: list[dict]) -> dict:
    return {"version": 1, "days": {d["date"]: d for d in days}}


class DailyArchiveTests(unittest.TestCase):
    def test_build_day_record_prefers_inverter_today_and_falls_back_to_deltas(self):
        record = daily_mod.build_day_record("2026-12-23", day_stats())
        self.assertEqual(record["energy_kwh"]["grid"], 4.6)
        self.assertEqual(record["energy_kwh"]["load"], 5.3)
        self.assertEqual(record["energy_kwh"]["charge"], 2.1)
        self.assertEqual(record["energy_kwh"]["discharge"], 2.6)
        self.assertEqual(record["counter_deltas"]["gridConsumption"], 4.5)
        self.assertEqual(record["counter_deltas"]["dischargeEnergyToTal"], 2.5)
        self.assertEqual(record["soh"], 100.0)
        self.assertTrue(record["complete"])
        self.assertEqual(record["zero_volt_checks"], 1)
        self.assertEqual(record["events"], ["12:00 [АЛЕРТ] тест"])

        stats = day_stats()
        stats.pop("last_inverter_today")
        record = daily_mod.build_day_record("2026-12-23", stats)
        self.assertEqual(record["energy_kwh"], {
            "grid": 4.5,
            "load": 5.2,
            "charge": 2.0,
            "discharge": 2.5,
        })

    def test_update_daily_stats_collects_inverter_today_and_soh(self):
        state = {"last_alerts": [], "daily_stats": {}}
        stats = daily_mod.update_daily_stats(
            state,
            "2026-12-23",
            "10:00",
            {
                "SoC": 97,
                "SOH": 99.5,
                "gridConsumptionToday": 1.2,
                "loadsToday": 1.5,
                "chargeEnergyToday": 0.4,
                "dischargeEnergyToday": 0.6,
            },
            [],
            [],
        )
        self.assertEqual(stats["last_soh"], 99.5)
        self.assertEqual(stats["last_inverter_today"], {
            "gridConsumptionToday": 1.2,
            "loadsToday": 1.5,
            "chargeEnergyToday": 0.4,
            "dischargeEnergyToday": 0.6,
        })
        # Наступний виклик без цих полів не затирає останні значення.
        stats = daily_mod.update_daily_stats(
            state, "2026-12-23", "10:01", {"SoC": 97}, [], []
        )
        self.assertEqual(stats["last_soh"], 99.5)
        self.assertEqual(stats["last_inverter_today"]["gridConsumptionToday"], 1.2)

    def test_update_daily_stats_counts_grid_lost_checks(self):
        state = {"last_alerts": [], "daily_stats": {}}
        stats = daily_mod.update_daily_stats(
            state, "2026-12-23", "10:00", {"gridLostFlag": True}, [], []
        )
        self.assertEqual(stats["grid_lost_checks"], 1)
        # Наступний виклик без gridLostFlag не збиває лічильник.
        stats = daily_mod.update_daily_stats(state, "2026-12-23", "10:01", {}, [], [])
        self.assertEqual(stats["grid_lost_checks"], 1)

    def test_build_day_record_includes_grid_lost_checks(self):
        record = daily_mod.build_day_record("2026-12-23", day_stats(grid_lost_checks=2))
        self.assertEqual(record["grid_lost_checks"], 2)

    def test_aggregate_sums_grid_lost_checks(self):
        archive = make_archive([
            archive_day("2026-12-21", grid_lost=1),
            archive_day("2026-12-22", grid_lost=2),
        ])
        agg = digests.aggregate_archive_days(
            archive, datetime.date(2026, 12, 21), datetime.date(2026, 12, 22)
        )
        self.assertEqual(agg["grid_lost_checks"], 3)

    def test_weekly_digest_includes_grid_lost_block(self):
        now = datetime.datetime(2026, 12, 28, 9, 0, tzinfo=TZ)
        archive = make_archive([archive_day("2026-12-27", grid=4.0, load=5.0, grid_lost=2)])
        text = digests.build_weekly_digest(archive, now)
        self.assertIsNotNone(text)
        self.assertIn("Мережа: 2 відключень", text)

    def test_archive_append_load_and_compact_corrupt_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "daily_stats.jsonl"
            first = archive_day("2026-12-22", grid=3.0)
            second = archive_day("2026-12-23", grid=4.0)
            self.assertTrue(daily_mod.append_daily_archive_record(first, path))
            self.assertTrue(daily_mod.append_daily_archive_record(second, path))
            loaded = daily_mod.load_daily_archive(path)
            self.assertEqual(sorted(loaded["days"]), ["2026-12-22", "2026-12-23"])
            self.assertEqual(loaded["days"]["2026-12-22"]["energy_kwh"]["grid"], 3.0)

            # Дублікат: останній запис перемагає, файл переписується без дублікатів.
            duplicate = archive_day("2026-12-22", grid=99.0)
            self.assertTrue(daily_mod.append_daily_archive_record(duplicate, path))
            with open(path, "a", encoding="utf-8") as fh:
                fh.write("not json\n")
            loaded = daily_mod.load_daily_archive(path)
            self.assertEqual(sorted(loaded["days"]), ["2026-12-22", "2026-12-23"])
            self.assertEqual(loaded["days"]["2026-12-22"]["energy_kwh"]["grid"], 99.0)
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("not json", text)
            lines = [line for line in text.splitlines() if line.strip()]
            self.assertEqual(len(lines), 2)

            # Бекап перед переписанням (compaction) має весь попередній вміст.
            backup = path.with_name(path.name + ".bak")
            self.assertTrue(backup.exists())
            backup_lines = [l for l in backup.read_text(encoding="utf-8").splitlines() if l.strip()]
            self.assertEqual(len(backup_lines), 4)

            # Численний JSON рядок не є записом дня.
            path.write_text("[]\n", encoding="utf-8")
            loaded = daily_mod.load_daily_archive(path)
            self.assertEqual(loaded["days"], {})

    def test_append_rejects_invalid_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "daily_stats.jsonl"
            self.assertFalse(daily_mod.append_daily_archive_record({"date": "bad"}, path))
            self.assertFalse(path.exists())

    def test_finalize_stale_archive_creates_record_with_outage(self):
        rows = [
            rec("2026-12-23T23:50:00+02:00", v=0.5, soc=95, eps=0.4),
        ]
        now = datetime.datetime(2026, 12, 24, 0, 0, 30, tzinfo=TZ)
        state = {"daily_stats": day_stats("2026-12-23"), "outage": {"active": False}}
        archive = {"version": 1, "days": {}}
        with tempfile.TemporaryDirectory() as tmp:
            hist = Path(tmp) / "history.jsonl"
            write_history(hist, rows)
            with mock.patch.object(config, "HISTORY_FILE", hist):
                records = daily_mod.finalize_stale_daily_archive(archive, now, state)
        self.assertEqual(len(records), 1)
        prev = records[0]
        self.assertEqual(prev["date"], "2026-12-23")
        self.assertTrue(prev["complete"])
        self.assertIn("finished_at", prev)
        self.assertEqual(prev["energy_kwh"]["grid"], 4.6)
        self.assertEqual(prev["outage"]["count"], 1)
        self.assertEqual(prev["outage"]["total_duration_min"], 10)
        self.assertEqual(prev["outage"]["total_duration_text"], "10 хв")
        self.assertIn("2026-12-23", archive["days"])

        # Повторний виклик не створює дублікат для того ж дня.
        self.assertEqual(daily_mod.finalize_stale_daily_archive(archive, now, state), [])

    def test_finalize_skips_current_and_already_archived_days(self):
        now = datetime.datetime(2026, 12, 24, 12, 0, tzinfo=TZ)
        state = {"daily_stats": day_stats("2026-12-24"), "outage": {"active": False}}
        archive = {"version": 1, "days": {"2026-12-23": archive_day("2026-12-23")}}
        self.assertEqual(daily_mod.finalize_stale_daily_archive(archive, now, state), [])


class DailyOutageHelperTests(unittest.TestCase):
    def test_compute_day_outages_clips_outage_across_midnight(self):
        rows = [
            rec("2026-12-23T23:50:00+02:00", v=0.5, soc=95, eps=0.3),
            rec("2026-12-24T00:20:00+02:00", v=220.0, soc=90, eps=0.2),
        ]
        now = datetime.datetime(2026, 12, 24, 0, 30, tzinfo=TZ)
        with tempfile.TemporaryDirectory() as tmp:
            hist = Path(tmp) / "history.jsonl"
            write_history(hist, rows)
            with mock.patch.object(config, "HISTORY_FILE", hist):
                day1 = outages.compute_day_outages(now, "2026-12-23")
                day2 = outages.compute_day_outages(now, "2026-12-24")
        self.assertEqual(day1["count"], 1)
        self.assertEqual(day1["total_duration_min"], 10)
        self.assertEqual(day2["count"], 1)
        self.assertEqual(day2["total_duration_min"], 20)

    def test_compute_day_outages_ongoing_and_empty(self):
        rows = [rec("2026-12-24T10:00:00+02:00", v=0.5, soc=95, eps=0.4)]
        now = datetime.datetime(2026, 12, 24, 10, 30, tzinfo=TZ)
        with tempfile.TemporaryDirectory() as tmp:
            hist = Path(tmp) / "history.jsonl"
            write_history(hist, rows)
            with mock.patch.object(config, "HISTORY_FILE", hist):
                today = outages.compute_day_outages(now, "2026-12-24")
                yesterday = outages.compute_day_outages(now, "2026-12-23")
                invalid = outages.compute_day_outages(now, "bad-date")
        self.assertEqual(today["count"], 1)
        self.assertTrue(today["outages"][0]["ongoing"])
        self.assertEqual(today["total_duration_min"], 30)
        self.assertEqual(yesterday["count"], 0)
        self.assertEqual(invalid["count"], 0)


class DigestTests(unittest.TestCase):
    def test_weekly_and_monthly_periods_and_triggers(self):
        monday = datetime.datetime(2026, 12, 28, 9, 0, tzinfo=TZ)
        start, end = digests.weekly_digest_period(monday)
        self.assertEqual(start, datetime.date(2026, 12, 21))
        self.assertEqual(end, datetime.date(2026, 12, 27))
        self.assertEqual(digests.weekly_digest_key(monday), "2026-12-21..2026-12-27")
        self.assertTrue(digests.should_send_weekly_digest(monday, {}))
        self.assertFalse(digests.should_send_weekly_digest(monday.replace(hour=8, minute=59), {}))
        # Доганяє: тиждень уже завершено, але не надіслано.
        tuesday = monday + datetime.timedelta(days=1)
        self.assertTrue(digests.should_send_weekly_digest(tuesday, {}))
        self.assertFalse(digests.should_send_weekly_digest(monday, {
            "last_weekly_report_key": "2026-12-21..2026-12-27"
        }))

        jan1 = datetime.datetime(2027, 1, 1, 9, 0, tzinfo=TZ)
        start, end = digests.monthly_digest_period(jan1)
        self.assertEqual(start, datetime.date(2026, 12, 1))
        self.assertEqual(end, datetime.date(2026, 12, 31))
        self.assertEqual(digests.monthly_digest_key(jan1), "2026-12")
        self.assertTrue(digests.should_send_monthly_digest(jan1, {}))
        self.assertFalse(digests.should_send_monthly_digest(jan1.replace(hour=8), {}))
        # Доганяє: місяць вже завершено, але не надіслано.
        feb1 = jan1 + datetime.timedelta(days=1)
        self.assertTrue(digests.should_send_monthly_digest(feb1, {}))
        self.assertFalse(digests.should_send_monthly_digest(jan1, {
            "last_monthly_report_key": "2026-12"
        }))

    def test_weekly_digest_aggregates_and_compares(self):
        now = datetime.datetime(2026, 12, 28, 9, 0, tzinfo=TZ)
        archive = make_archive([
            # Поточний тиждень: 21, 22, 23 грудня; 24–27 відсутні.
            archive_day("2026-12-21", grid=4.0, load=5.0, charge=2.0, discharge=2.5,
                        outage_count=1, outage_min=30, min_soc=90, max_soc=98, soh=99),
            archive_day("2026-12-22", grid=6.0, load=7.0, charge=3.0, discharge=2.0,
                        outage_count=1, outage_min=15, min_soc=85, max_soc=100, soh=100),
            archive_day("2026-12-23", grid=5.0, load=6.0, charge=2.5, discharge=3.0,
                        outage_count=0, outage_min=0, min_soc=88, max_soc=97, soh=100),
            # Попередній тиждень: 14 і 15 грудня.
            archive_day("2026-12-14", grid=3.0, load=4.0, charge=1.0, discharge=1.5),
            archive_day("2026-12-15", grid=2.0, load=3.0, charge=1.0, discharge=1.5),
        ])
        text = digests.build_weekly_digest(archive, now)
        self.assertIsNotNone(text)
        self.assertIn("тижневий підсумок (21.12.2026–27.12.2026):", text)
        self.assertIn("Днів з даними: 3/7", text)
        self.assertIn("Немає даних: 24.12, 25.12, 26.12, 27.12", text)
        self.assertIn("З мережі: 15.0 кВт·год (попередній тиждень: 5.0, +10.0)", text)
        self.assertIn("Навантаження: 18.0 кВт·год (попередній тиждень: 7.0, +11.0)", text)
        self.assertIn("Заряд АКБ: 7.5 кВт·год", text)
        self.assertIn("Розряд АКБ: 7.5 кВт·год", text)
        self.assertIn("Відключення: 2, сумарно 45 хв", text)
        self.assertIn("SoC: min 85% / max 100%", text)
        self.assertIn("Напряження: min 200.0 V / max 250.0 V", text)
        self.assertIn("T інвертора: max 40.0 °C", text)
        self.assertIn("SOH: 100%", text)
        self.assertIsNone(digests.build_weekly_digest(make_archive([]), now))

    def test_monthly_digest_aggregates_previous_month_and_compares(self):
        now = datetime.datetime(2027, 1, 1, 9, 0, tzinfo=TZ)
        archive = make_archive([
            archive_day("2026-12-01", grid=4.0, load=5.0, charge=2.0, discharge=2.5,
                        outage_count=2, outage_min=60),
            archive_day("2026-12-02", grid=3.5, load=4.5, charge=1.5, discharge=2.0,
                        outage_count=0, outage_min=0),
            archive_day("2026-11-30", grid=2.0, load=3.0, charge=1.0, discharge=1.0),
        ])
        text = digests.build_monthly_digest(archive, now)
        self.assertIsNotNone(text)
        self.assertIn("підсумок за грудень 2026:", text)
        self.assertIn("Днів з даними: 2/31", text)
        self.assertIn("З мережі: 7.5 кВт·год (попередній місяць: 2.0, +5.5)", text)
        self.assertIn("Відключення: 2, сумарно 1 год", text)
        self.assertIsNone(digests.build_monthly_digest(make_archive([]), now))

    def test_maybe_enqueue_digests_enqueues_once_and_sets_keys(self):
        now = datetime.datetime(2026, 12, 28, 9, 0, tzinfo=TZ)
        archive = make_archive([
            archive_day("2026-12-27", grid=4.0, load=5.0),
        ])
        state = {}
        enqueued = digests.maybe_enqueue_digests(state, archive, now, allow_tg=True)
        self.assertEqual(enqueued, ["weekly"])
        self.assertEqual(len(state["tg_outbox"]), 1)
        item = state["tg_outbox"][0]
        self.assertEqual(item["label"], "WEEKLY")
        self.assertEqual(item["dedup_key"], "weekly_digest.2026-12-21..2026-12-27")
        self.assertIn("тижневий підсумок", item["text"])
        self.assertEqual(state["last_weekly_report_key"], "2026-12-21..2026-12-27")

        again = digests.maybe_enqueue_digests(state, archive, now, allow_tg=True)
        self.assertEqual(again, [])
        self.assertEqual(len(state["tg_outbox"]), 1)

        # Місячний дайджест: 1 січня 2027, попередній місяць у архіві.
        jan1 = datetime.datetime(2027, 1, 1, 9, 0, tzinfo=TZ)
        monthly_archive = make_archive([archive_day("2026-12-31", grid=4.0, load=5.0)])
        enqueued = digests.maybe_enqueue_digests(state, monthly_archive, jan1, allow_tg=True)
        self.assertEqual(enqueued, ["monthly"])
        self.assertEqual(state["tg_outbox"][-1]["label"], "MONTHLY")
        self.assertEqual(state["last_monthly_report_key"], "2026-12")

    def test_maybe_enqueue_digests_no_data_skips_without_key(self):
        now = datetime.datetime(2026, 12, 28, 9, 0, tzinfo=TZ)
        state = {}
        enqueued = digests.maybe_enqueue_digests(state, make_archive([]), now, allow_tg=True)
        self.assertEqual(enqueued, [])
        self.assertNotIn("tg_outbox", state)
        self.assertIsNone(state.get("last_weekly_report_key"))

    def test_maybe_enqueue_digests_no_tg_prints_without_mutating_state(self):
        now = datetime.datetime(2026, 12, 28, 9, 0, tzinfo=TZ)
        archive = make_archive([archive_day("2026-12-27", grid=4.0, load=5.0)])
        state = {}
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            enqueued = digests.maybe_enqueue_digests(state, archive, now, allow_tg=False)
        self.assertEqual(enqueued, ["weekly"])
        self.assertIn("тижневий підсумок", buf.getvalue())
        self.assertNotIn("tg_outbox", state)
        self.assertNotIn("last_weekly_report_key", state)

    def test_load_state_adds_digest_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "state.json"
            state_file.write_text(json.dumps({"last_alerts": []}), encoding="utf-8")
            with mock.patch.object(config, "STATE_FILE", state_file):
                state = state_mod.load_state()
        self.assertIsNone(state["last_weekly_report_key"])
        self.assertIsNone(state["last_monthly_report_key"])


if __name__ == "__main__":
    unittest.main()
