import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

AGENT_DIR = Path(__file__).resolve().parents[1]
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))


from foxagent import app, config  # noqa: E402


class DryRunTests(unittest.TestCase):
    @mock.patch("foxagent.modbus.read_modbus_telemetry")
    @mock.patch("foxagent.state.save_state")
    @mock.patch("foxagent.history.append_history_sample")
    @mock.patch("foxagent.daily.append_daily_archive_record")
    @mock.patch("foxagent.telegram.enqueue_telegram")
    @mock.patch("foxagent.telegram.flush_telegram_outbox")
    def test_dry_run_does_not_persist_or_enqueue(
        self,
        mock_flush,
        mock_enqueue,
        mock_archive_append,
        mock_history_append,
        mock_save_state,
        mock_modbus,
    ):
        mock_modbus.return_value = (
            {
                "gridConsumptionPower": 1.2,
                "loadsPower": 0.8,
                "SoC": 85,
                "RVolt": 230.0,
                "batTemperature": 25.0,
                "invTemperation": 30.0,
            },
            None,
        )
        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "state.json"
            history_file = Path(tmp) / "history.jsonl"
            archive_file = Path(tmp) / "daily_stats.jsonl"

            with mock.patch.object(config, "STATE_FILE", state_file), \
                 mock.patch.object(config, "HISTORY_FILE", history_file), \
                 mock.patch.object(config, "DAILY_ARCHIVE_FILE", archive_file), \
                 mock.patch("foxagent.config.FOX_API_KEY", "dummy_key"):
                app.check_system(dry_run=True)

            mock_save_state.assert_not_called()
            mock_history_append.assert_not_called()
            mock_archive_append.assert_not_called()
            mock_enqueue.assert_not_called()
            mock_flush.assert_not_called()
            self.assertFalse(state_file.exists())
            self.assertFalse(history_file.exists())
