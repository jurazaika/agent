import contextlib
import datetime
import io
import sys
import unittest
from pathlib import Path
from unittest import mock

import requests

AGENT_DIR = Path(__file__).resolve().parents[1]
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))


from foxagent import (  # noqa: E402
    alerts as alerts_mod,
    app,
    config,
    daily,
    digests,
    foxcloud,
    history,
    llm,
    modbus,
    monthly_grid,
    outages,
    reporting,
    state as state_mod,
    tariff,
    telegram,
    utils,
)


NOW = datetime.datetime(2026, 12, 28, 21, 5, 0)
NOW_EPOCH = 1766940000.0
RUN_TS = "2026-12-28 21:05:00"


class TelemetryStageTests(unittest.TestCase):
    def test_modbus_failure_falls_back_to_cloud(self):
        metrics = {"SoC": 80, "RVolt": 230.0, "gridConsumptionPower": 1.0}
        with (
            mock.patch.object(config, "MODBUS_ENABLED", True),
            mock.patch.object(modbus, "read_modbus_telemetry", side_effect=OSError("down")),
            mock.patch.object(foxcloud, "fox_post", return_value={"errno": 0, "result": {}}),
            mock.patch.object(
                foxcloud, "parse_realtime", return_value=(metrics, "2026-12-28 21:00:00")
            ),
            mock.patch.object(foxcloud, "parse_fox_time", return_value=None),
            mock.patch.object(outages, "is_grid_absent", return_value=False),
        ):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                got_metrics, got_ts, source, alerts = app._collect_telemetry({}, RUN_TS)

        self.assertEqual(got_metrics, metrics)
        self.assertEqual(got_ts, "2026-12-28 21:00:00")
        self.assertEqual(source, "cloud-fallback")
        self.assertEqual(alerts, [])
        self.assertIn("[MODBUS WARN 2026-12-28 21:05:00] OSError: down", out.getvalue())

    def test_network_error_when_both_sources_down(self):
        with (
            mock.patch.object(config, "MODBUS_ENABLED", True),
            mock.patch.object(modbus, "read_modbus_telemetry", side_effect=OSError("down")),
            mock.patch.object(foxcloud, "fox_post", side_effect=requests.ConnectionError("boom")),
        ):
            with contextlib.redirect_stdout(io.StringIO()):
                metrics, ts, source, alerts = app._collect_telemetry({}, RUN_TS)

        self.assertEqual(metrics, {})
        self.assertEqual(ts, "")
        self.assertEqual(source, "cloud")
        self.assertEqual([a["id"] for a in alerts], ["telemetry.modbus_cloud_unreachable"])
        self.assertIn("Modbus (OSError: down)", alerts[0]["message"])
        self.assertIn("FoxCloud (ConnectionError)", alerts[0]["message"])

    def test_cloud_errno_adds_api_alert(self):
        with (
            mock.patch.object(config, "MODBUS_ENABLED", False),
            mock.patch.object(foxcloud, "fox_post", return_value={"errno": 7, "msg": "bad"}),
            mock.patch.object(foxcloud, "parse_realtime") as parse,
        ):
            metrics, ts, source, alerts = app._collect_telemetry({}, RUN_TS)

        self.assertEqual(metrics, {})
        self.assertEqual(ts, "")
        self.assertEqual(source, "cloud")
        parse.assert_not_called()
        self.assertEqual([a["id"] for a in alerts], ["api.real_query"])
        self.assertIn("errno=7", alerts[0]["message"])

    def test_metric_alerts_keep_order(self):
        metrics = {
            "currentFaultCount": 2,
            "currentFault": "F99",
            "gridConsumptionPower": 25.0,
            "SoC": 10,
            "batTemperature": 55.0,
            "invTemperation": 80.0,
            "RVolt": 260.0,
        }
        with (
            mock.patch.object(config, "MODBUS_ENABLED", True),
            mock.patch.object(
                modbus, "read_modbus_telemetry", return_value=(metrics, "2026-12-28 21:05:00")
            ),
            mock.patch.object(outages, "is_grid_absent", return_value=False),
        ):
            got_metrics, _, source, alerts = app._collect_telemetry({}, RUN_TS)

        self.assertEqual(got_metrics, metrics)
        self.assertEqual(source, "modbus")
        self.assertEqual(
            [a["id"] for a in alerts],
            [
                "inverter.fault",
                "grid.high_import",
                "battery.low_soc",
                "battery.high_temp",
                "inverter.high_temp",
                "grid.voltage_abnormal",
            ],
        )

    def test_stale_cloud_telemetry_alert(self):
        old = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=90)
        with (
            mock.patch.object(config, "MODBUS_ENABLED", False),
            mock.patch.object(foxcloud, "fox_post", return_value={"errno": 0, "result": {}}),
            mock.patch.object(
                foxcloud, "parse_realtime", return_value=({"SoC": 80, "RVolt": 230.0}, "old-ts")
            ),
            mock.patch.object(foxcloud, "parse_fox_time", return_value=old),
            mock.patch.object(outages, "is_grid_absent", return_value=False),
        ):
            _, ts, source, alerts = app._collect_telemetry({}, RUN_TS)

        self.assertEqual(ts, "old-ts")
        self.assertEqual(source, "cloud")
        self.assertEqual([a["id"] for a in alerts], ["telemetry.stale_cloud"])
        self.assertIn("(old-ts)", alerts[0]["message"])


class CloudConfigTests(unittest.TestCase):
    def _poll_all_ok(self, state, now_epoch=1000.0):
        st = dict(state)
        with (
            mock.patch("time.sleep") as sleep,
            mock.patch.object(
                foxcloud,
                "fox_post",
                side_effect=[
                    {"errno": 0, "result": {"enable": True}},
                    {"errno": 0, "result": {"anything": 1}},
                ],
            ),
            mock.patch.object(
                foxcloud,
                "fox_get",
                side_effect=[
                    {"errno": 0, "result": {"minSoc": 15, "minSocOnGrid": 40}},
                    {"errno": 0, "result": {"time": []}},
                ],
            ),
            mock.patch.object(
                foxcloud,
                "extract_scheduler_v3",
                return_value={"enable": True, "groups": [{"g": 1}]},
            ),
            mock.patch.object(foxcloud, "diff_scheduler_v3", return_value=["v3 changed"]),
            mock.patch.object(
                foxcloud,
                "extract_battery_soc",
                return_value={"minSoc": 15, "minSocOnGrid": 40},
            ),
            mock.patch.object(foxcloud, "diff_battery_soc", return_value=["soc changed"]),
            mock.patch.object(foxcloud, "extract_force_charge", return_value={"time": [1]}),
            mock.patch.object(foxcloud, "diff_force_charge", return_value=[]),
            mock.patch.object(foxcloud, "fmt_force_charge", return_value="1: ON"),
            mock.patch.object(
                alerts_mod, "audit_scheduler_v3", return_value=[{"id": "scheduler.audit"}]
            ),
        ):
            result = app._poll_cloud_config(now_epoch, st, "modbus", True)
        return st, result, sleep

    def test_poll_updates_state_and_returns_summaries(self):
        st, (changes, alerts, sch, soc, fc, tag), sleep = self._poll_all_ok(
            {
                "last_scheduler_enable": False,
                "last_scheduler_v3": {"enable": False},
                "last_battery_soc": {"minSoc": 10},
                "last_force_charge_time": {},
            }
        )

        self.assertEqual(changes[0], "Змінився статус Scheduler flag: False -> True")
        self.assertEqual(changes[1:], ["v3 changed", "soc changed"])
        self.assertEqual([a["id"] for a in alerts], ["scheduler.audit"])
        self.assertEqual(sch, "SchV3=ON(1 grp)")
        self.assertEqual(soc, "MinSoC=15%/OnGrid=40%")
        self.assertEqual(fc, "FC=1: ON")
        self.assertEqual(tag, "")
        self.assertTrue(st["last_scheduler_enable"])
        self.assertEqual(st["last_scheduler_v3"], {"enable": True, "groups": [{"g": 1}]})
        self.assertEqual(st["last_battery_soc"], {"minSoc": 15, "minSocOnGrid": 40})
        self.assertEqual(st["last_force_charge_time"], {"time": [1]})
        self.assertEqual(st["last_cloud_config_ts"], 1000)
        self.assertEqual(sleep.call_args_list, [mock.call(0.5)] * 4)

    def test_partial_api_failure_keeps_cache_ts_and_collects_errors(self):
        st = {}
        with (
            mock.patch("time.sleep") as sleep,
            mock.patch.object(foxcloud, "fox_post", return_value={"errno": 5, "msg": "x"}),
            mock.patch.object(foxcloud, "fox_get", return_value={"errno": 6, "msg": "y"}),
        ):
            changes, alerts, sch, soc, fc, tag = app._poll_cloud_config(1000.0, st, "modbus", True)

        self.assertEqual(changes, [])
        self.assertEqual(
            [a["id"] for a in alerts],
            [
                "cloud.scheduler_flag_error",
                "cloud.scheduler_v3_error",
                "cloud.battery_soc_error",
                "cloud.force_charge_error",
            ],
        )
        self.assertEqual((sch, soc, fc, tag), ("SchV3=ERR", "SoCCfg=ERR", "FC=ERR", ""))
        self.assertNotIn("last_cloud_config_ts", st)
        self.assertEqual(sleep.call_count, 4)

    def test_cached_config_does_not_hit_network(self):
        state = {
            "last_cloud_config_ts": 940.0,
            "last_scheduler_v3": {"enable": True, "groups": [{"a": 1}, {"b": 2}]},
            "last_battery_soc": {"minSoc": 15, "minSocOnGrid": 40},
            "last_force_charge_time": {"time": [1]},
        }
        cached_alert = {"id": "scheduler.audit.cached"}
        with (
            mock.patch.object(config, "CLOUD_CONFIG_INTERVAL_MIN", 20),
            mock.patch("time.sleep") as sleep,
            mock.patch.object(foxcloud, "fox_post") as post,
            mock.patch.object(foxcloud, "fox_get") as get,
            mock.patch.object(foxcloud, "fmt_force_charge", return_value="FC FMT"),
            mock.patch.object(alerts_mod, "audit_scheduler_v3", return_value=[cached_alert]) as audit,
        ):
            changes, alerts, sch, soc, fc, tag = app._poll_cloud_config(1000.0, state, "modbus", False)

        post.assert_not_called()
        get.assert_not_called()
        sleep.assert_not_called()
        audit.assert_called_once_with(state["last_scheduler_v3"])
        self.assertEqual(changes, [])
        self.assertEqual(alerts, [cached_alert])
        self.assertEqual(sch, "SchV3=ON(2 grp)")
        self.assertEqual(soc, "MinSoC=15%/OnGrid=40%")
        self.assertEqual(fc, "FC=FC FMT")
        self.assertEqual(tag, " [cfg=cached 1m]")


class ArchiveAndRuntimeStateTests(unittest.TestCase):
    def test_prepare_daily_archive_backfills_and_writes(self):
        archive = {"days": {}}
        sentinel = object()
        record = {"date": "2026-12-27"}
        with (
            mock.patch.object(config, "DAILY_ARCHIVE_FILE", sentinel),
            mock.patch.object(daily, "load_daily_archive", return_value=archive),
            mock.patch.object(
                daily, "finalize_stale_daily_archive", return_value=[record]
            ) as finalize,
            mock.patch.object(daily, "append_daily_archive_record", return_value=True) as append,
            mock.patch.object(tariff, "backfill_archive_tariffs", return_value=True) as backfill,
            mock.patch.object(daily, "_backup_archive_file") as backup,
            mock.patch.object(daily, "_serialize_archive_days", return_value="SER") as serialize,
            mock.patch.object(utils, "atomic_write_text") as write,
        ):
            result = app._prepare_daily_archive(NOW, {"x": 1}, RUN_TS, False)

        self.assertIs(result, archive)
        finalize.assert_called_once_with(archive, NOW, {"x": 1})
        append.assert_called_once_with(record)
        backfill.assert_called_once_with(archive, NOW)
        backup.assert_called_once_with(sentinel)
        serialize.assert_called_once_with({})
        write.assert_called_once_with(sentinel, "SER")

    def test_prepare_daily_archive_dry_run_skips_writes(self):
        archive = {"days": {}}
        with (
            mock.patch.object(daily, "load_daily_archive", return_value=archive),
            mock.patch.object(
                daily, "finalize_stale_daily_archive", return_value=[{"date": "2026-12-27"}]
            ),
            mock.patch.object(daily, "append_daily_archive_record") as append,
            mock.patch.object(tariff, "backfill_archive_tariffs") as backfill,
            mock.patch.object(daily, "_backup_archive_file") as backup,
            mock.patch.object(utils, "atomic_write_text") as write,
        ):
            result = app._prepare_daily_archive(NOW, {}, RUN_TS, True)

        self.assertIs(result, archive)
        append.assert_not_called()
        backfill.assert_not_called()
        backup.assert_not_called()
        write.assert_not_called()

    def test_prepare_daily_archive_error_returns_none(self):
        with mock.patch.object(daily, "load_daily_archive", side_effect=RuntimeError("boom")):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                result = app._prepare_daily_archive(NOW, {}, RUN_TS, False)

        self.assertIsNone(result)
        self.assertIn(
            "[ARCHIVE WARN 2026-12-28 21:05:00] не вдалося підготувати архів: RuntimeError: boom",
            out.getvalue(),
        )

    def test_runtime_state_updates_alerts_history_and_prune(self):
        state = {"last_alerts": [], "last_history_prune_date": "2026-12-27"}
        metrics = {"SoC": 80}
        alert = alerts_mod.make_alert("grid.high_import", "Високий імпорт", "critical")
        stats = {"date": "2026-12-28"}
        with (
            mock.patch.object(config, "HISTORY_SAMPLE_INTERVAL_MIN", 5),
            mock.patch.object(daily, "update_daily_stats", return_value=stats) as update_daily,
            mock.patch.object(monthly_grid, "update_monthly_grid") as update_grid,
            mock.patch.object(outages, "evaluate_grid_outage", return_value=False) as eval_outage,
            mock.patch.object(history, "append_history_sample") as append_history,
            mock.patch.object(history, "prune_history") as prune,
        ):
            result = app._update_runtime_state(
                state,
                NOW,
                NOW_EPOCH,
                "2026-12-28",
                "21:05",
                RUN_TS,
                metrics,
                "modbus",
                [alert],
                ["changed"],
                True,
                False,
            )

        got_stats, alerts, new_alerts, alerts_changed, prev_alerts = result
        self.assertEqual(got_stats, stats)
        self.assertEqual(alerts, [alert])
        self.assertEqual(new_alerts, [alert])
        self.assertTrue(alerts_changed)
        self.assertEqual(prev_alerts, [])
        update_daily.assert_called_once_with(
            state, "2026-12-28", "21:05", metrics, [alert], ["changed"]
        )
        update_grid.assert_called_once_with(state, NOW, metrics, "modbus")
        eval_outage.assert_called_once_with(
            NOW, RUN_TS, "21:05", metrics, state, stats, allow_tg=True
        )
        append_history.assert_called_once_with(NOW, metrics, [alert], "modbus")
        prune.assert_called_once_with(NOW)
        self.assertEqual(state["last_history_sample_ts"], int(NOW_EPOCH))
        self.assertEqual(state["last_history_prune_date"], "2026-12-28")

    def test_runtime_state_dry_run_does_not_write_history_or_prune(self):
        state = {"last_alerts": []}
        with (
            mock.patch.object(daily, "update_daily_stats", return_value={"date": "2026-12-28"}),
            mock.patch.object(monthly_grid, "update_monthly_grid"),
            mock.patch.object(outages, "evaluate_grid_outage", return_value=False),
            mock.patch.object(history, "append_history_sample") as append_history,
            mock.patch.object(history, "prune_history") as prune,
        ):
            app._update_runtime_state(
                state, NOW, NOW_EPOCH, "2026-12-28", "21:05", RUN_TS, {"SoC": 80},
                "modbus", [], [], True, True,
            )

        append_history.assert_not_called()
        prune.assert_not_called()
        self.assertNotIn("last_history_sample_ts", state)
        self.assertNotIn("last_history_prune_date", state)

    def test_tariff_and_digest_errors_are_non_fatal(self):
        with (
            mock.patch.object(config, "TARIFF_ENABLED", True),
            mock.patch.object(tariff, "build_tariff_summary", side_effect=RuntimeError("tboom")),
        ):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                result = app._calculate_tariff_summary(NOW, RUN_TS, {"SoC": 80}, {"days": {}})
        self.assertIsNone(result)
        self.assertIn("[TARIFF WARN 2026-12-28 21:05:00]", out.getvalue())

        with mock.patch.object(
            digests, "maybe_enqueue_digests", side_effect=RuntimeError("dboom")
        ) as maybe_digests:
            with contextlib.redirect_stdout(io.StringIO()) as out:
                app._maybe_enqueue_digests({}, {"days": {}}, NOW, RUN_TS, True)
        maybe_digests.assert_called_once_with({}, {"days": {}}, NOW, allow_tg=True)
        self.assertIn("[ARCHIVE WARN 2026-12-28 21:05:00]", out.getvalue())

        with mock.patch.object(digests, "maybe_enqueue_digests") as maybe_digests:
            app._maybe_enqueue_digests({}, None, NOW, RUN_TS, True)
        maybe_digests.assert_not_called()


class NotificationAndReportTests(unittest.TestCase):
    def test_new_alert_and_change_events_are_enqueued_with_llm_analysis(self):
        state = {}
        new_alert = alerts_mod.make_alert("grid.high_import", "Високий імпорт", "critical")
        ctx = {"outage_summary": None}
        with (
            mock.patch.object(config, "DEVICE_SN", "SN1"),
            mock.patch.object(config, "LLM_ON_ALERT", True),
            mock.patch.object(config, "GEMINI_API_KEY", "gkey"),
            mock.patch.object(config, "ALERT_LLM_DEADLINE_SEC", 15),
            mock.patch.object(config, "GEMINI_ALERT_MODELS", ["m1"]),
            mock.patch.object(llm, "llm_call_deadline", return_value=12.0) as deadline,
            mock.patch.object(reporting, "build_snapshot_context", return_value=ctx) as build_ctx,
            mock.patch.object(reporting, "make_alert_prompt", return_value="ALERT PROMPT"),
            mock.patch.object(
                llm, "call_gemini_chain", return_value=("ANALYSIS", "m1", None)
            ) as chain,
            mock.patch.object(telegram, "enqueue_telegram") as enqueue,
        ):
            app._notify_alerts_and_changes(
                state=state,
                alerts=[new_alert],
                new_alerts=[new_alert],
                alerts_changed=True,
                prev_alerts=[],
                change_events=["changed"],
                metrics={"SoC": 80},
                ts_display="TS",
                telemetry_source="modbus",
                stats={"date": "2026-12-28"},
                now=NOW,
                now_epoch=NOW_EPOCH,
                llm_deadline_at=100.0,
                daily_archive=None,
                tariff_summary=None,
                allow_tg=False,
                dry_run=False,
            )

        deadline.assert_called_once_with(100.0, 15)
        build_ctx.assert_called_once()
        chain.assert_called_once()
        self.assertEqual(chain.call_args.kwargs["task_label"], "alert")
        self.assertEqual(chain.call_args.kwargs["deadline_sec"], 12.0)
        self.assertEqual(enqueue.call_count, 2)
        first = enqueue.call_args_list[0]
        second = enqueue.call_args_list[1]
        self.assertEqual(first.args[0], state)
        self.assertEqual(first.args[1], "FoxESS SN1 (TS) — зміни налаштувань/розкладу:\n• changed")
        self.assertEqual(first.kwargs, {"label": "CHANGE", "now": NOW, "allow_tg": False})
        alert_msg = second.args[1]
        self.assertIn("FoxESS SN1 (TS) — АЛЕРТИ:", alert_msg)
        self.assertIn("• [КРИТИЧНО] Високий імпорт", alert_msg)
        self.assertIn("\n\nАналіз:\nANALYSIS", alert_msg)
        self.assertEqual(second.kwargs, {"label": "ALERT", "now": NOW, "allow_tg": False})

    def test_recovery_notification_sent_only_when_grid_present(self):
        old_alert = alerts_mod.make_alert("grid.high_import", "old", "critical")
        state = {}
        common = dict(
            state=state,
            alerts=[],
            new_alerts=[],
            alerts_changed=True,
            prev_alerts=[old_alert],
            change_events=[],
            metrics={"RVolt": 230.0},
            ts_display="TS",
            telemetry_source="modbus",
            stats={},
            now=NOW,
            now_epoch=NOW_EPOCH,
            llm_deadline_at=100.0,
            daily_archive=None,
            tariff_summary=None,
            allow_tg=True,
            dry_run=False,
        )
        with (
            mock.patch.object(config, "DEVICE_SN", "SN1"),
            mock.patch.object(outages, "is_grid_absent", return_value=False),
            mock.patch.object(telegram, "enqueue_telegram") as enqueue,
        ):
            app._notify_alerts_and_changes(**common)
        enqueue.assert_called_once_with(
            state,
            "FoxESS SN1 (TS): Усі показники повернулися в норму.",
            label="RECOVERY",
            now=NOW,
            allow_tg=True,
        )

        with (
            mock.patch.object(outages, "is_grid_absent", return_value=True),
            mock.patch.object(telegram, "enqueue_telegram") as enqueue,
        ):
            app._notify_alerts_and_changes(**common)
        enqueue.assert_not_called()

    def test_notify_dry_run_and_llm_off_do_not_enqueue(self):
        new_alert = alerts_mod.make_alert("inverter.fault", "fault", "critical")
        state = {}
        with (
            mock.patch.object(config, "DEVICE_SN", "SN1"),
            mock.patch.object(config, "LLM_ON_ALERT", False),
            mock.patch.object(telegram, "enqueue_telegram") as enqueue,
            mock.patch.object(llm, "call_gemini_chain") as chain,
        ):
            app._notify_alerts_and_changes(
                state, [new_alert], [new_alert], True, [], ["changed"], {},
                "TS", "modbus", {}, NOW, NOW_EPOCH, 100.0, None, None, True, True,
            )
        enqueue.assert_not_called()
        chain.assert_not_called()

    def test_daily_report_due_enqueues_full_message(self):
        state = {}
        ctx = {"outage_summary": {"minutes": 5}}
        with (
            mock.patch.object(config, "GEMINI_API_KEY", "gkey"),
            mock.patch.object(config, "GEMINI_DAILY_MODELS", ["m1", "m2"]),
            mock.patch.object(config, "GEMINI_DAILY_FAST_TIMEOUT_SEC", 15),
            mock.patch.object(config, "GEMINI_DAILY_SLOW_TIMEOUT_SEC", 30),
            mock.patch.object(config, "GEMINI_FAST_FALLBACK_RESERVE_SEC", 15),
            mock.patch.object(
                reporting, "should_generate_daily_report", return_value=True
            ) as should,
            mock.patch.object(reporting, "build_snapshot_context", return_value=ctx) as build_ctx,
            mock.patch.object(reporting, "make_daily_prompt", return_value="DAILY PROMPT"),
            mock.patch.object(llm, "llm_call_deadline", return_value=20.0) as deadline,
            mock.patch.object(
                llm, "call_gemini_chain", return_value=("REPORT", "model-x", None)
            ) as chain,
            mock.patch.object(monthly_grid, "format_grid_summary_block", return_value="GRID BLOCK"),
            mock.patch.object(tariff, "format_tariff_summary_block", return_value="TARIFF BLOCK"),
            mock.patch.object(outages, "format_outage_summary_block", return_value="OUTAGE BLOCK"),
            mock.patch.object(telegram, "enqueue_telegram") as enqueue,
        ):
            app._maybe_send_daily_report(
                state, NOW, NOW_EPOCH, "2026-12-28", "TS", "modbus",
                {"SoC": 80}, {"date": "2026-12-28"}, [], [], None, {"total": 1.5},
                100.0, False, True, False,
            )

        should.assert_called_once_with(
            NOW, state, has_api_key=True, now_epoch=NOW_EPOCH
        )
        build_ctx.assert_called_once()
        self.assertEqual(build_ctx.call_args.kwargs["history_hours"], 24)
        deadline.assert_called_once_with(100.0, config.DAILY_LLM_DEADLINE_SEC)
        chain.assert_called_once()
        self.assertEqual(chain.call_args.args[0], "DAILY PROMPT")
        self.assertEqual(chain.call_args.kwargs["models"], ["m1", "m2"])
        self.assertEqual(chain.call_args.kwargs["timeout"], 15)
        self.assertEqual(chain.call_args.kwargs["slow_timeout"], 30)
        self.assertEqual(chain.call_args.kwargs["fast_reserve_sec"], 15)
        self.assertEqual(chain.call_args.kwargs["deadline_sec"], 20.0)
        self.assertEqual(state["last_daily_attempt_ts"], int(NOW_EPOCH))
        self.assertEqual(state["last_daily_report_date"], "2026-12-28")
        enqueue.assert_called_once()
        msg = enqueue.call_args.args[1]
        self.assertEqual(
            msg,
            "FoxESS — добовий аналіз (TS) [model-x]:\n\nGRID BLOCK\n\nTARIFF BLOCK\n\n"
            "OUTAGE BLOCK\n\nREPORT",
        )
        self.assertEqual(
            enqueue.call_args.kwargs,
            {
                "label": "LLM",
                "now": NOW,
                "dedup_key": "daily_report.2026-12-28",
                "allow_tg": True,
            },
        )

    def test_daily_report_skipped_when_not_due(self):
        state = {}
        with (
            mock.patch.object(reporting, "should_generate_daily_report", return_value=False),
            mock.patch.object(reporting, "build_snapshot_context") as build_ctx,
            mock.patch.object(telegram, "enqueue_telegram") as enqueue,
        ):
            app._maybe_send_daily_report(
                state, NOW, NOW_EPOCH, "2026-12-28", "TS", "modbus", {}, {},
                [], [], None, None, 100.0, False, True, False,
            )
        build_ctx.assert_not_called()
        enqueue.assert_not_called()
        self.assertEqual(state, {})

    def test_daily_report_deadline_exhausted_prints_error(self):
        state = {}
        with (
            mock.patch.object(config, "GEMINI_API_KEY", "gkey"),
            mock.patch.object(config, "LLM_TOTAL_BUDGET_SEC", 45),
            mock.patch.object(reporting, "should_generate_daily_report", return_value=False),
            mock.patch.object(reporting, "build_snapshot_context", return_value={}),
            mock.patch.object(reporting, "make_daily_prompt", return_value="P"),
            mock.patch.object(llm, "llm_call_deadline", return_value=None),
            mock.patch.object(llm, "call_gemini_chain") as chain,
            mock.patch.object(telegram, "enqueue_telegram") as enqueue,
        ):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                app._maybe_send_daily_report(
                    state, NOW, NOW_EPOCH, "2026-12-28", "TS", "modbus", {}, {},
                    [], [], None, None, 100.0, True, True, False,
                )

        chain.assert_not_called()
        enqueue.assert_not_called()
        output = out.getvalue()
        self.assertIn("[LLM ERROR ", output)
        self.assertIn(
            "] daily: Пропущено LLM (daily): вичерпано бюджет часу запуску (45 с)",
            output,
        )
        self.assertNotIn("last_daily_attempt_ts", state)

    def test_flush_outbox_dry_run_and_summary_output(self):
        state = {}
        with mock.patch.object(telegram, "flush_telegram_outbox") as flush:
            with contextlib.redirect_stdout(io.StringIO()) as out:
                app._flush_telegram_outbox(state, NOW, True, True)
        flush.assert_not_called()
        self.assertEqual(out.getvalue(), "")

        with mock.patch.object(
            telegram,
            "flush_telegram_outbox",
            return_value={"sent": 2, "failed": 1, "dropped": 0, "pending": 1},
        ) as flush:
            with contextlib.redirect_stdout(io.StringIO()) as out:
                app._flush_telegram_outbox(state, NOW, False, False)
        flush.assert_called_once_with(state, now=NOW, allow_tg=False)
        self.assertIn(
            "[TG OUTBOX] sent=2 failed=1 dropped=0 pending=1", out.getvalue()
        )


class CheckSystemOrchestrationTests(unittest.TestCase):
    def test_stages_run_in_order_and_state_is_saved_between_them(self):
        state = {"initial": True}
        telemetry_alert = alerts_mod.make_alert("api.real_query", "telemetry", "critical")
        cloud_alert = alerts_mod.make_alert("cloud.scheduler_v3_error", "cloud", "warning")
        final_alerts = [telemetry_alert, cloud_alert]
        new_alerts = [telemetry_alert, cloud_alert]
        stats = {"date": "2026-12-28"}
        archive = {"days": {}}
        tariff_summary = {"total_kwh": 1.5}
        calls = []
        save_alerts = []

        def save_state(st):
            calls.append("save_state")
            save_alerts.append(st.get("last_alerts"))

        def collect(st, run_ts):
            calls.append("collect_telemetry")
            return {"SoC": 80}, "TS", "modbus", [telemetry_alert]

        def poll(now_epoch, st, source, force_cloud):
            calls.append("poll_cloud_config")
            return ["change"], [cloud_alert], "SCH", "SOC", "FC", ""

        def prepare(now, st, run_ts, dry_run):
            calls.append("prepare_daily_archive")
            return archive

        def update_runtime(*args, **kwargs):
            calls.append("update_runtime_state")
            return stats, final_alerts, new_alerts, True, []

        def calc_tariff(*args, **kwargs):
            calls.append("calculate_tariff_summary")
            return tariff_summary

        def enqueue_digests(*args, **kwargs):
            calls.append("maybe_enqueue_digests")

        def notify(*args, **kwargs):
            calls.append("notify_alerts_and_changes")

        def daily_report(*args, **kwargs):
            calls.append("maybe_send_daily_report")

        def flush(*args, **kwargs):
            calls.append("flush_telegram_outbox")

        def print_summary(*args, **kwargs):
            calls.append("print_ok_summary")

        with (
            mock.patch.object(config, "FOX_API_KEY", "key"),
            mock.patch.object(config, "LLM_TOTAL_BUDGET_SEC", 45),
            mock.patch.object(state_mod, "load_state", return_value=state) as load_state,
            mock.patch.object(state_mod, "save_state", side_effect=save_state),
            mock.patch.object(app, "_collect_telemetry", side_effect=collect),
            mock.patch.object(app, "_poll_cloud_config", side_effect=poll),
            mock.patch.object(app, "_prepare_daily_archive", side_effect=prepare),
            mock.patch.object(app, "_update_runtime_state", side_effect=update_runtime),
            mock.patch.object(app, "_calculate_tariff_summary", side_effect=calc_tariff),
            mock.patch.object(app, "_maybe_enqueue_digests", side_effect=enqueue_digests),
            mock.patch.object(app, "_notify_alerts_and_changes", side_effect=notify),
            mock.patch.object(app, "_maybe_send_daily_report", side_effect=daily_report),
            mock.patch.object(app, "_flush_telegram_outbox", side_effect=flush),
            mock.patch.object(app, "_print_ok_summary", side_effect=print_summary),
            mock.patch("time.monotonic", return_value=100.0),
            mock.patch("time.time", return_value=NOW_EPOCH),
        ):
            app.check_system()

        load_state.assert_called_once()
        self.assertEqual(
            calls,
            [
                "collect_telemetry",
                "poll_cloud_config",
                "prepare_daily_archive",
                "update_runtime_state",
                "calculate_tariff_summary",
                "maybe_enqueue_digests",
                "save_state",
                "notify_alerts_and_changes",
                "save_state",
                "maybe_send_daily_report",
                "flush_telegram_outbox",
                "save_state",
                "print_ok_summary",
            ],
        )
        self.assertEqual(state["last_alerts"], final_alerts)
        self.assertEqual(save_alerts, [None, final_alerts, final_alerts])

    def test_missing_api_key_exits_before_loading_state(self):
        with (
            mock.patch.object(config, "FOX_API_KEY", ""),
            mock.patch.object(state_mod, "load_state") as load_state,
        ):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                with self.assertRaises(SystemExit) as exc:
                    app.check_system()

        self.assertEqual(exc.exception.code, 1)
        load_state.assert_not_called()
        self.assertIn("[ERROR] FOX_API_KEY не задано", out.getvalue())


if __name__ == "__main__":
    unittest.main()
