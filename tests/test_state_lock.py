import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

AGENT_DIR = Path(__file__).resolve().parents[1]
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))


from foxagent import app, cli, config, state as state_mod  # noqa: E402


def write_json(path: Path, data) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


class StateRecoveryTests(unittest.TestCase):
    def test_corrupt_main_recovers_from_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "state.json"
            backup = Path(tmp) / "state.json.bak"
            state_file.write_text("{broken json", encoding="utf-8")
            write_json(
                backup,
                {
                    "last_alerts": ["старий алерт"],
                    "monthly_grid": {"accumulated_kwh": 67.5},
                    "outage": {"active": False},
                },
            )
            with mock.patch.object(config, "STATE_FILE", state_file):
                state = state_mod.load_state()
            self.assertEqual(state["monthly_grid"]["accumulated_kwh"], 67.5)
            self.assertEqual(state["last_alerts"][0]["id"], "legacy.старий алерт")
            # Основний файл відновлено валідним JSON.
            restored = json.loads(state_file.read_text(encoding="utf-8"))
            self.assertEqual(restored["monthly_grid"]["accumulated_kwh"], 67.5)

    def test_corrupt_main_and_backup_gives_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "state.json"
            backup = Path(tmp) / "state.json.bak"
            state_file.write_text("not json", encoding="utf-8")
            backup.write_text("[1, 2, 3]", encoding="utf-8")
            with mock.patch.object(config, "STATE_FILE", state_file):
                state = state_mod.load_state()
            self.assertEqual(state["last_alerts"], [])
            self.assertEqual(state["outage"], {"active": False})
            self.assertEqual(state["daily_stats"], {})
            self.assertEqual(state["monthly_grid"], {})
            self.assertEqual(state["tg_outbox"], [])
            self.assertIsNone(state["last_daily_attempt_ts"])

    def test_non_object_json_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "state.json"
            backup = Path(tmp) / "state.json.bak"
            state_file.write_text('["not", "a", "dict"]', encoding="utf-8")
            write_json(backup, {"monthly_grid": {"x": 1}})
            with mock.patch.object(config, "STATE_FILE", state_file):
                state = state_mod.load_state()
            self.assertEqual(state["monthly_grid"], {"x": 1})

    def test_missing_main_starts_fresh_even_if_backup_exists(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "state.json"
            backup = Path(tmp) / "state.json.bak"
            write_json(backup, {"monthly_grid": {"accumulated_kwh": 999.0}})
            with mock.patch.object(config, "STATE_FILE", state_file):
                state = state_mod.load_state()
            self.assertEqual(state["monthly_grid"], {})
            self.assertFalse(state_file.exists())

    def test_bad_field_types_are_normalized(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "state.json"
            write_json(
                state_file,
                {
                    "last_alerts": "oops",
                    "outage": [],
                    "daily_stats": "bad",
                    "monthly_grid": 42,
                    "last_scheduler_v3": "bad",
                    "last_battery_soc": 123,
                    "last_force_charge_time": [],
                    "tg_outbox": {"not": "list"},
                    "tg_sent_history": [1, {"id": "ok"}],
                },
            )
            with mock.patch.object(config, "STATE_FILE", state_file):
                state = state_mod.load_state()
            self.assertEqual(state["last_alerts"], [])
            self.assertEqual(state["outage"], {"active": False})
            self.assertEqual(state["daily_stats"], {})
            self.assertEqual(state["monthly_grid"], {})
            self.assertIsNone(state["last_scheduler_v3"])
            self.assertIsNone(state["last_battery_soc"])
            self.assertIsNone(state["last_force_charge_time"])
            self.assertEqual(state["tg_outbox"], [])
            self.assertEqual(state["tg_sent_history"], [{"id": "ok"}])

    def test_save_state_rotates_previous_valid_state_to_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "state.json"
            backup = Path(tmp) / "state.json.bak"
            with mock.patch.object(config, "STATE_FILE", state_file):
                state_mod.save_state({"version": 1, "monthly_grid": {"accumulated_kwh": 1.0}})
                state_mod.save_state({"version": 2, "monthly_grid": {"accumulated_kwh": 2.0}})
            self.assertEqual(json.loads(state_file.read_text(encoding="utf-8"))["version"], 2)
            self.assertEqual(json.loads(backup.read_text(encoding="utf-8"))["version"], 1)
            self.assertFalse((Path(tmp) / "state.json.tmp").exists())
            self.assertFalse((Path(tmp) / "state.json.bak.tmp").exists())

    def test_save_state_does_not_overwrite_good_backup_with_corrupt_main(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "state.json"
            backup = Path(tmp) / "state.json.bak"
            write_json(backup, {"version": "good"})
            state_file.write_text("{corrupt", encoding="utf-8")
            with mock.patch.object(config, "STATE_FILE", state_file):
                state_mod.save_state({"version": "new"})
            self.assertEqual(json.loads(state_file.read_text(encoding="utf-8"))["version"], "new")
            self.assertEqual(json.loads(backup.read_text(encoding="utf-8"))["version"], "good")

    def test_save_state_rejects_non_dict(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "state.json"
            with mock.patch.object(config, "STATE_FILE", state_file):
                with self.assertRaises(ValueError):
                    state_mod.save_state([])  # type: ignore[arg-type]


class SingleInstanceLockTests(unittest.TestCase):
    def test_lock_blocks_second_instance_and_releases(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock_path = Path(tmp) / "agent.lock"
            first = state_mod.acquire_instance_lock(lock_path)
            self.assertIsNotNone(first)
            second = state_mod.acquire_instance_lock(lock_path)
            self.assertIsNone(second)
            state_mod.release_instance_lock(first)
            third = state_mod.acquire_instance_lock(lock_path)
            self.assertIsNotNone(third)
            state_mod.release_instance_lock(third)

    def test_main_skips_when_lock_busy(self):
        args = SimpleNamespace(test_tg=False, analyze=False, force_cloud=False, no_tg=False)
        with (
            mock.patch.object(cli, "parse_args", return_value=args),
            mock.patch.object(state_mod, "acquire_instance_lock", return_value=None),
            mock.patch.object(app, "check_system") as check,
        ):
            cli.main()
        check.assert_not_called()

    def test_main_releases_lock_even_on_error(self):
        args = SimpleNamespace(test_tg=False, analyze=False, force_cloud=False, no_tg=False)
        lock = object()
        with (
            mock.patch.object(cli, "parse_args", return_value=args),
            mock.patch.object(state_mod, "acquire_instance_lock", return_value=lock),
            mock.patch.object(state_mod, "release_instance_lock") as release,
            mock.patch.object(app, "check_system", side_effect=SystemExit(1)),
        ):
            with self.assertRaises(SystemExit):
                cli.main()
        release.assert_called_once_with(lock)


if __name__ == "__main__":
    unittest.main()
