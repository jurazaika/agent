import datetime
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

AGENT_DIR = Path(__file__).resolve().parents[1]
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))


from foxagent import alerts as alerts_mod, config, daily as daily_mod, history, llm, outages, reporting, state as state_mod, telegram  # noqa: E402

TZ = datetime.timezone(datetime.timedelta(hours=2))
NOW = datetime.datetime(2026, 12, 23, 18, 0, tzinfo=TZ)
EPOCH = NOW.timestamp()


class AlertHelpersTests(unittest.TestCase):
    def test_make_alert_and_normalize_legacy_string(self):
        a = alerts_mod.make_alert("grid.high_import", "Високий імпорт: 6 кВт", "critical")
        self.assertEqual(
            a,
            {
                "id": "grid.high_import",
                "severity": "critical",
                "message": "Високий імпорт: 6 кВт",
            },
        )
        self.assertEqual(alerts_mod.make_alert("x", "m", "unknown")["severity"], "warning")

        legacy = alerts_mod.normalize_alert("Помилка API real/query: errno=1")
        self.assertEqual(legacy["id"], "legacy.Помилка API real/query")
        self.assertEqual(legacy["severity"], "warning")
        self.assertEqual(legacy["message"], "Помилка API real/query: errno=1")

    def test_diff_alerts_uses_stable_id_and_severity(self):
        prev = [
            alerts_mod.make_alert("grid.high_import", "6.0 кВт", "critical"),
            alerts_mod.make_alert("battery.low_soc", "SoC 20%", "warning"),
        ]
        # Той самий ID+severity з іншим текстом — це не новий алерт.
        curr_same = [
            alerts_mod.make_alert("grid.high_import", "6.2 кВт", "critical"),
            alerts_mod.make_alert("battery.low_soc", "SoC 19%", "warning"),
        ]
        alerts, new_alerts, changed = alerts_mod.diff_alerts(prev, curr_same)
        self.assertFalse(changed)
        self.assertEqual(new_alerts, [])
        self.assertEqual(alerts[0]["message"], "6.2 кВт")

        # Зміна severity — новий алерт для тієї ж проблеми.
        curr_escalated = [
            alerts_mod.make_alert("grid.high_import", "6.2 кВт", "warning"),
            alerts_mod.make_alert("battery.low_soc", "SoC 19%", "warning"),
        ]
        _, new_alerts, changed = alerts_mod.diff_alerts(prev, curr_escalated)
        self.assertTrue(changed)
        self.assertEqual([a["id"] for a in new_alerts], ["grid.high_import"])

        # Зникнення одного з алертів — changed, але без нових алертів.
        curr_partial = [alerts_mod.make_alert("battery.low_soc", "SoC 19%", "warning")]
        _, new_alerts, changed = alerts_mod.diff_alerts(prev, curr_partial)
        self.assertTrue(changed)
        self.assertEqual(new_alerts, [])

    def test_unique_alerts_dedups_identical_signatures(self):
        alerts = [
            alerts_mod.make_alert("a", "first", "warning"),
            alerts_mod.make_alert("a", "second", "warning"),
            alerts_mod.make_alert("a", "third", "critical"),
        ]
        out = alerts_mod.unique_alerts(alerts)
        self.assertEqual(
            [(a["id"], a["severity"], a["message"]) for a in out],
            [("a", "warning", "first"), ("a", "critical", "third")],
        )

    def test_format_alert_line_has_severity_label(self):
        line = alerts_mod.format_alert_line(alerts_mod.make_alert("x", "Текст", "critical"))
        self.assertEqual(line, "[КРИТИЧНО] Текст")

    def test_update_daily_stats_with_structured_alerts(self):
        old = alerts_mod.make_alert("battery.low_soc", "SoC 20%", "warning")
        state = {"last_alerts": [old], "daily_stats": {}}
        stats = daily_mod.update_daily_stats(
            state,
            "2026-12-23",
            "18:00",
            {"SoC": 99},
            [alerts_mod.make_alert("battery.low_soc", "SoC 19%", "warning")],
            [],
        )
        self.assertEqual(stats["events"], [])

        stats = daily_mod.update_daily_stats(
            state,
            "2026-12-23",
            "18:01",
            {"SoC": 99},
            [alerts_mod.make_alert("battery.low_soc", "SoC 19%", "critical")],
            [],
        )
        self.assertEqual(len(stats["events"]), 1)
        self.assertIn("[АЛЕРТ] SoC 19%", stats["events"][0])

    def test_audit_scheduler_v3_returns_structured_issues(self):
        sch = {
            "enable": True,
            "groups": [
                {
                    "enable": True,
                    "starthour": 1,
                    "startminute": 0,
                    "endhour": 5,
                    "endminute": 0,
                    "workmode": "Feedin",
                    "importlimit": 6000,
                }
            ],
        }
        issues = alerts_mod.audit_scheduler_v3(sch)
        by_id = {a["id"]: a for a in issues}
        self.assertIn("scheduler_v3.g1.workmode", by_id)
        self.assertEqual(by_id["scheduler_v3.g1.workmode"]["severity"], "critical")
        self.assertIn("scheduler_v3.g1.import_limit", by_id)
        self.assertIn("Scheduler V3 #1", by_id["scheduler_v3.g1.import_limit"]["message"])

    def test_load_state_normalizes_old_alerts_and_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "state.json"
            state_file.write_text(
                json.dumps({"last_alerts": ["Старий алерт: деталі"]}),
                encoding="utf-8",
            )
            with mock.patch.object(config, "STATE_FILE", state_file):
                state = state_mod.load_state()
        self.assertEqual(state["last_alerts"][0]["id"], "legacy.Старий алерт")
        self.assertEqual(state["tg_outbox"], [])
        self.assertEqual(state["tg_sent_history"], [])
        self.assertIsNone(state["last_daily_attempt_ts"])
        self.assertIsNone(state["last_history_prune_date"])


class TelegramOutboxTests(unittest.TestCase):
    def test_enqueue_dedup_and_truncate(self):
        state = {}
        first = telegram.enqueue_telegram(
            state, "Привіт", label="CHANGE", now=NOW, dedup_key="change:1"
        )
        self.assertIsNotNone(first)
        self.assertEqual(first["label"], "CHANGE")
        self.assertEqual(first["attempts"], 0)
        self.assertEqual(first["dedup_key"], "change:1")

        duplicate = telegram.enqueue_telegram(
            state, "Інший текст", label="CHANGE", now=NOW, dedup_key="change:1"
        )
        self.assertIsNone(duplicate)
        self.assertEqual(len(state["tg_outbox"]), 1)

        long_item = telegram.enqueue_telegram(state, "x" * 5000, label="LLM", now=NOW)
        self.assertIsNotNone(long_item)
        self.assertLessEqual(len(long_item["text"]), 3930)
        self.assertTrue(long_item["text"].endswith("(обрізано)"))

    def test_enqueue_trims_oldest_when_queue_full(self):
        state = {}
        with mock.patch.object(config, "TG_OUTBOX_MAX_ITEMS", 2):
            telegram.enqueue_telegram(state, "one", label="A", now=NOW)
            telegram.enqueue_telegram(state, "two", label="A", now=NOW)
            telegram.enqueue_telegram(state, "three", label="A", now=NOW)
        texts = [m["text"] for m in state["tg_outbox"]]
        self.assertEqual(texts, ["two", "three"])

    def test_flush_success_records_history(self):
        state = {}
        telegram.enqueue_telegram(state, "one", label="A", now=NOW)
        telegram.enqueue_telegram(state, "two", label="B", now=NOW)
        with mock.patch.object(telegram, "send_telegram_once", return_value=(True, None, False)) as send:
            result = telegram.flush_telegram_outbox(state, now=NOW)
        self.assertEqual(result, {"sent": 2, "failed": 0, "dropped": 0, "pending": 0})
        self.assertEqual(state["tg_outbox"], [])
        self.assertEqual(len(state["tg_sent_history"]), 2)
        self.assertEqual(state["tg_sent_history"][0]["label"], "A")
        self.assertEqual(send.call_count, 2)

    def test_flush_failure_backoff_and_stops(self):
        state = {}
        telegram.enqueue_telegram(state, "one", label="A", now=NOW)
        telegram.enqueue_telegram(state, "two", label="B", now=NOW)
        with mock.patch.object(
            telegram, "send_telegram_once", return_value=(False, "timeout", False)
        ) as send:
            result = telegram.flush_telegram_outbox(state, now=NOW)
        self.assertEqual(result["failed"], 1)
        self.assertEqual(result["pending"], 2)
        self.assertEqual(send.call_count, 1)
        item = state["tg_outbox"][0]
        self.assertEqual(item["attempts"], 1)
        self.assertEqual(item["next_attempt_ts"], int(EPOCH + 60))

        # Ще не настав час повтору — жодних мережевих спроб.
        with mock.patch.object(telegram, "send_telegram_once", return_value=(True, None, False)) as send:
            result = telegram.flush_telegram_outbox(state, now=NOW + datetime.timedelta(seconds=30))
        self.assertEqual(send.call_count, 0)
        self.assertEqual(result["pending"], 2)

        # Після backoff — доставляє обидва повідомлення по порядку.
        with mock.patch.object(telegram, "send_telegram_once", return_value=(True, None, False)) as send:
            result = telegram.flush_telegram_outbox(state, now=NOW + datetime.timedelta(seconds=61))
        self.assertEqual(result["sent"], 2)
        self.assertEqual(state["tg_outbox"], [])
        self.assertEqual(send.call_count, 2)

    def test_flush_permanent_error_drops_and_continues(self):
        state = {}
        telegram.enqueue_telegram(state, "bad", label="A", now=NOW)
        telegram.enqueue_telegram(state, "good", label="B", now=NOW)
        with mock.patch.object(
            telegram,
            "send_telegram_once",
            side_effect=[(False, "HTTP 400: bad", True), (True, None, False)],
        ):
            result = telegram.flush_telegram_outbox(state, now=NOW)
        self.assertEqual(result, {"sent": 1, "failed": 0, "dropped": 1, "pending": 0})
        self.assertEqual(len(state["tg_sent_history"]), 1)
        self.assertEqual(state["tg_sent_history"][0]["label"], "B")

    def test_flush_allow_tg_false_leaves_queue_intact(self):
        state = {}
        telegram.enqueue_telegram(state, "one", label="A", now=NOW)
        with mock.patch.object(telegram, "send_telegram_once") as send:
            result = telegram.flush_telegram_outbox(state, now=NOW, allow_tg=False)
        self.assertEqual(result["pending"], 1)
        self.assertEqual(send.call_count, 0)
        self.assertEqual(len(state["tg_outbox"]), 1)

    def test_flush_drops_expired_messages(self):
        state = {}
        telegram.enqueue_telegram(state, "old", label="A", now=NOW)
        with mock.patch.object(config, "TG_OUTBOX_MAX_AGE_HOURS", 1):
            with mock.patch.object(telegram, "send_telegram_once") as send:
                result = telegram.flush_telegram_outbox(
                    state, now=NOW + datetime.timedelta(hours=2)
                )
        self.assertEqual(send.call_count, 0)
        self.assertEqual(result["dropped"], 1)
        self.assertEqual(state["tg_outbox"], [])

    def test_flush_respects_max_items_per_run(self):
        state = {}
        telegram.enqueue_telegram(state, "one", label="A", now=NOW)
        telegram.enqueue_telegram(state, "two", label="B", now=NOW)
        with mock.patch.object(telegram, "send_telegram_once", return_value=(True, None, False)) as send:
            result = telegram.flush_telegram_outbox(state, now=NOW, max_items=1)
        self.assertEqual(result["sent"], 1)
        self.assertEqual(result["pending"], 1)
        self.assertEqual(send.call_count, 1)

    def test_enqueue_dedup_against_sent_history(self):
        state = {"tg_sent_history": [{"dedup_key": "daily_report.2026-12-23"}]}
        item = telegram.enqueue_telegram(
            state,
            "report",
            label="LLM",
            now=NOW,
            dedup_key="daily_report.2026-12-23",
        )
        self.assertIsNone(item)
        self.assertEqual(state.get("tg_outbox", []), [])

    def test_enqueue_allow_tg_false_does_not_queue(self):
        state = {}
        with mock.patch("builtins.print") as printed:
            item = telegram.enqueue_telegram(
                state, "тільки консоль", label="ALERT", now=NOW, allow_tg=False
            )
        self.assertIsNone(item)
        self.assertEqual(state.get("tg_outbox", []), [])
        printed.assert_called_once_with("[ALERT]\nтільки консоль")


class OutageDecouplingTests(unittest.TestCase):
    def test_outage_state_changes_and_messages_queue_without_telegram(self):
        state = {"outage": {"active": False}, "last_battery_soc": {"minSoc": 15}}
        stats = {}
        down_metrics = {
            "RVolt": 0.0,
            "SoC": 80.0,
            "EPSPower": 0.5,
            "loadsPower": 0.5,
            "batDischargePower": 0.5,
        }
        ts_display = "2026-12-23 18:00:00 EET+0200"
        changed = outages.evaluate_grid_outage(
            NOW, ts_display, "18:00", down_metrics, state, stats
        )
        self.assertTrue(changed)
        self.assertTrue(state["outage"]["active"])
        self.assertEqual(state["outage"]["start_soc"], 80.0)
        self.assertEqual(len(state["tg_outbox"]), 1)
        self.assertEqual(state["tg_outbox"][0]["label"], "OUTAGE")
        self.assertTrue(any("[МЕРЕЖА] Відключення" in e for e in stats["events"]))

        # Повторний запуск під час того ж відключення не дублює повідомлення.
        changed = outages.evaluate_grid_outage(
            NOW + datetime.timedelta(minutes=1),
            ts_display,
            "18:01",
            down_metrics,
            state,
            stats,
        )
        self.assertFalse(changed)
        self.assertEqual(len(state["tg_outbox"]), 1)

        up_metrics = {
            "RVolt": 220.0,
            "SoC": 78.0,
            "EPSPower": 0.0,
            "loadsPower": 0.3,
            "batDischargePower": 0.0,
        }
        changed = outages.evaluate_grid_outage(
            NOW + datetime.timedelta(minutes=10),
            ts_display,
            "18:10",
            up_metrics,
            state,
            stats,
        )
        self.assertTrue(changed)
        self.assertFalse(state["outage"]["active"])
        labels = [m["label"] for m in state["tg_outbox"]]
        self.assertEqual(labels, ["OUTAGE", "GRID-RESTORED"])
        self.assertTrue(any("[МЕРЕЖА] Відновлено" in e for e in stats["events"]))


class LlmDeadlineTests(unittest.TestCase):
    def test_llm_call_deadline_caps_and_exhausts_budget(self):
        with mock.patch.object(time, "monotonic", return_value=100.0):
            self.assertEqual(llm.llm_call_deadline(140.0, 35), 35.0)
            self.assertEqual(llm.llm_call_deadline(110.0, 35), 10.0)
            self.assertIsNone(llm.llm_call_deadline(102.0, 35))
            self.assertIsNone(llm.llm_call_deadline(90.0, 15))

    def test_daily_retry_throttle_and_schedule(self):
        before = datetime.datetime(2026, 12, 23, 20, 0)
        now = datetime.datetime(2026, 12, 23, 21, 0)
        state = {}
        self.assertFalse(
            reporting.should_generate_daily_report(before, state, has_api_key=True, now_epoch=EPOCH)
        )
        self.assertFalse(
            reporting.should_generate_daily_report(now, state, has_api_key=False, now_epoch=EPOCH)
        )
        self.assertTrue(
            reporting.should_generate_daily_report(now, state, has_api_key=True, now_epoch=EPOCH)
        )

        state["last_daily_report_date"] = "2026-12-23"
        self.assertFalse(
            reporting.should_generate_daily_report(now, state, has_api_key=True, now_epoch=EPOCH)
        )

        state = {"last_daily_attempt_ts": int(EPOCH)}
        self.assertFalse(
            reporting.should_generate_daily_report(
                now, state, has_api_key=True, now_epoch=EPOCH + 60
            )
        )
        self.assertTrue(
            reporting.should_generate_daily_report(
                now,
                state,
                has_api_key=True,
                now_epoch=EPOCH + config.DAILY_RETRY_MIN * 60 + 1,
            )
        )

    def test_call_gemini_chain_obeys_total_deadline(self):
        with mock.patch.object(config, "GEMINI_API_KEY", "test-key"):
            with mock.patch.object(llm, "call_gemini", return_value=(None, "ReadTimeout")) as call:
                with mock.patch.object(time, "monotonic", side_effect=[0.0, 0.0, 100.0]):
                    text, model, err = llm.call_gemini_chain(
                        "prompt",
                        models=["m1", "m2"],
                        timeout=20,
                        deadline_sec=20,
                    )
        self.assertIsNone(text)
        self.assertIsNone(model)
        self.assertEqual(call.call_count, 1)
        self.assertIn("ліміт часу", err or "")

    def test_call_gemini_chain_reserves_time_for_fast_fallback(self):
        clock = [0.0]
        calls = []

        def fake_call(prompt, model=None, max_output_tokens=2048, timeout=35):
            calls.append((model, timeout))
            clock[0] += timeout
            return None, "ReadTimeout"

        with mock.patch.object(config, "GEMINI_API_KEY", "test-key"):
            with mock.patch.object(llm, "call_gemini", side_effect=fake_call):
                with mock.patch.object(time, "monotonic", side_effect=lambda: clock[0]):
                    text, model, err = llm.call_gemini_chain(
                        "prompt",
                        models=["slow-pro", "slow-pro-2", "fast-lite", "fast-lite-2"],
                        timeout=15,
                        slow_timeout=30,
                        fast_reserve_sec=15,
                        deadline_sec=35,
                    )
        self.assertIsNone(text)
        self.assertIsNone(model)
        self.assertEqual(calls, [("slow-pro", 20.0), ("fast-lite", 15.0)])
        self.assertIn("slow-pro-2", err or "")
        self.assertIn("Вичерпано", err or "")

    def test_call_gemini_chain_fast_fallback_succeeds_after_slow_timeout(self):
        clock = [0.0]
        calls = []

        def fake_call(prompt, model=None, max_output_tokens=2048, timeout=35):
            calls.append((model, timeout))
            if model == "fast-lite":
                clock[0] += 3.0
                return "report", None
            clock[0] += timeout
            return None, "ReadTimeout"

        with mock.patch.object(config, "GEMINI_API_KEY", "test-key"):
            with mock.patch.object(llm, "call_gemini", side_effect=fake_call):
                with mock.patch.object(time, "monotonic", side_effect=lambda: clock[0]):
                    text, model, err = llm.call_gemini_chain(
                        "prompt",
                        models=["slow-pro", "slow-pro-2", "fast-lite"],
                        timeout=15,
                        slow_timeout=30,
                        fast_reserve_sec=15,
                        deadline_sec=35,
                    )
        self.assertEqual(text, "report")
        self.assertEqual(model, "fast-lite")
        self.assertIsNone(err)
        self.assertEqual(calls, [("slow-pro", 20.0), ("fast-lite", 15.0)])
        self.assertEqual(clock[0], 23.0)

    def test_call_gemini_chain_slow_model_succeeds_within_reserved_timeout(self):
        clock = [0.0]
        calls = []

        def fake_call(prompt, model=None, max_output_tokens=2048, timeout=35):
            calls.append((model, timeout))
            clock[0] += 16.0
            return "slow report", None

        with mock.patch.object(config, "GEMINI_API_KEY", "test-key"):
            with mock.patch.object(llm, "call_gemini", side_effect=fake_call):
                with mock.patch.object(time, "monotonic", side_effect=lambda: clock[0]):
                    text, model, err = llm.call_gemini_chain(
                        "prompt",
                        models=["slow-pro", "slow-pro-2", "fast-lite"],
                        timeout=15,
                        slow_timeout=30,
                        fast_reserve_sec=15,
                        deadline_sec=35,
                    )
        self.assertEqual(text, "slow report")
        self.assertEqual(model, "slow-pro")
        self.assertIsNone(err)
        self.assertEqual(calls, [("slow-pro", 20.0)])

    def test_call_gemini_chain_slow_model_gets_extended_timeout_without_fast_fallback(self):
        clock = [0.0]
        calls = []

        def fake_call(prompt, model=None, max_output_tokens=2048, timeout=35):
            calls.append((model, timeout))
            clock[0] += timeout
            return None, "ReadTimeout"

        with mock.patch.object(config, "GEMINI_API_KEY", "test-key"):
            with mock.patch.object(llm, "call_gemini", side_effect=fake_call):
                with mock.patch.object(time, "monotonic", side_effect=lambda: clock[0]):
                    text, model, err = llm.call_gemini_chain(
                        "prompt",
                        models=["slow-pro"],
                        timeout=15,
                        slow_timeout=30,
                        fast_reserve_sec=15,
                        deadline_sec=35,
                    )
        self.assertIsNone(text)
        self.assertIsNone(model)
        self.assertIn("ReadTimeout", err or "")
        self.assertEqual(calls, [("slow-pro", 30.0)])

    def test_prune_history_keeps_recent_and_drops_corrupt(self):
        now = datetime.datetime(2026, 12, 23, 12, 0)
        with tempfile.TemporaryDirectory() as tmp:
            hist = Path(tmp) / "history.jsonl"
            old = {"t": (now - datetime.timedelta(days=20)).isoformat(), "src": "modbus"}
            recent = {"t": (now - datetime.timedelta(days=2)).isoformat(), "src": "modbus"}
            hist.write_text(
                "\n".join([json.dumps(old), "not json", json.dumps(recent)]) + "\n",
                encoding="utf-8",
            )
            with mock.patch.object(config, "HISTORY_FILE", hist):
                history.prune_history(now, keep_days=14)
            lines = [l for l in hist.read_text(encoding="utf-8").splitlines() if l.strip()]
        self.assertEqual(len(lines), 1)
        self.assertEqual(json.loads(lines[0])["t"], recent["t"])


if __name__ == "__main__":
    unittest.main()
