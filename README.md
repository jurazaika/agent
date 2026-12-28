# Fox ESS Avocado P100-6-H Monitoring Agent

**English** | [Українська](README.uk.md)

A monitoring and alerting agent built specifically for the **Fox ESS Avocado series P100-6-H** hybrid inverter (6 kW) with a 10.24 kWh battery pack. It is not a generic Fox ESS tool: the Modbus decoder, register map, alerts and limits target the Avocado P100-6-H. It collects real-time telemetry over Modbus TCP (with FoxCloud API fallback), tracks energy, grid outages and time-of-use tariffs, sends Telegram alerts, and produces daily, weekly and monthly reports with optional Gemini (LLM) analysis.

> **Scope:** the register map, decoder and thresholds are tailored to the Fox ESS Avocado P100-6-H (Modbus protocol V1.05.04). Other Fox ESS models may use different Modbus registers and are not supported out of the box.

> User-facing Telegram messages and reports are in Ukrainian. Technical documentation is available in English (this file) and [Ukrainian](README.uk.md).

## Features

- **Telemetry** — reads inverter registers over Modbus TCP using the Avocado P100-6-H register map, with automatic fallback to the FoxCloud real-time API.
- **Threshold alerts** — inverter faults, high grid import, low battery SoC, battery/inverter temperature, abnormal grid voltage, stale cloud telemetry and telemetry source failures.
- **FoxCloud configuration tracking** — polls Scheduler flag, Scheduler V3, battery SoC settings and ForceCharge schedule; reports changes and audits Scheduler V3 for unsafe settings.
- **Reliable Telegram delivery** — persistent outbox queue with retries/backoff, deduplication and sent history, so a Telegram outage does not lose alerts.
- **Daily stats and archive** — in-memory daily statistics persisted to a JSONL archive (`daily_stats.jsonl`); automatic daily finalization.
- **Reports** — deterministic weekly and monthly digests, plus a scheduled daily report with optional Gemini analysis. Gemini requests use a model fallback chain and strict per-run time budgets.
- **Grid outages** — deterministic outage tracking based on telemetry history and grid-loss flags.
- **Time-of-use tariff estimate** — day/night split of grid consumption estimated from the inverter's cumulative grid meter, with optional cost calculation.
- **History** — telemetry samples stored in `history.jsonl` and pruned automatically (14 days).
- **Robust state handling** — atomic writes via a temporary file, automatic recovery from `state.json.bak`, and a single-instance lock (`agent.lock`).
- **Dry-run mode** — full check without writing state/history/archive or sending Telegram messages.

## Project structure

```
agent.py              thin CLI entrypoint (from foxagent.cli import main)
foxagent/
  app.py              check_system() orchestrator and stage helpers
  cli.py              CLI arguments, instance lock, main()
  config.py           .env loading, paths and settings
  constants.py        alert thresholds, battery capacity, counter keys
  utils.py            small shared helpers (atomic write, parsing, etc.)
  foxcloud.py         FoxCloud API client, response parsing and config diffs
  modbus.py           Modbus TCP client and P100-6-H register decoder
  alerts.py           structured alerts, deduplication, Scheduler V3 audit
  outages.py          grid outage detection and deterministic summaries
  tariff.py           day/night tariff estimation and backfill
  state.py            state.json load/save, backup recovery, instance lock
  daily.py            daily statistics and daily_stats.jsonl archive
  history.py          telemetry history and pruning
  monthly_grid.py     monthly grid import counter
  digests.py          weekly and monthly digests
  reporting.py        report context and LLM prompts
  telegram.py         Telegram API transport and outbox queue
  llm.py              Gemini model chain with deadlines
tests/                unittest suite (136 tests)
PROJECT_NOTES.md      detailed development log (Ukrainian)
```

`agent.py` is intentionally only an entrypoint: all logic lives in the `foxagent/` package. When deploying, copy the **entire `foxagent/` directory** together with `agent.py`.

## Requirements

- **Fox ESS Avocado series P100-6-H** inverter (6 kW, 10.24 kWh battery)
- Python 3.10+ (production runs on Python 3.14)
- [`requests`](https://pypi.org/project/requests/) — the only third-party dependency
- Network access to the inverter over Modbus TCP (optional; can be disabled with `MODBUS_ENABLED=false`)
- FoxCloud API key
- Telegram bot token and chat ID (for notifications)
- Gemini API key (optional; without it LLM analysis and the daily report are skipped)

```bash
python -m venv .venv
# Linux/macOS: source .venv/bin/activate
# Windows:     .venv\Scripts\activate
pip install requests
```

## Configuration

All settings are read from `.env` in the project root by `foxagent/config.py` (existing environment variables take precedence). `.env` is git-ignored and should have restrictive permissions (`chmod 600`). Never commit secrets.

### Core

| Variable | Default | Description |
| --- | --- | --- |
| `FOX_API_KEY` | — | **Required.** FoxCloud API key. The agent exits if it is missing. |
| `FOX_DEVICE_SN` | built-in fallback | Inverter serial number. Set it explicitly in `.env`. |

### Telemetry

| Variable | Default | Description |
| --- | --- | --- |
| `MODBUS_ENABLED` | `true` | Use Modbus TCP first; `false` uses FoxCloud only. |
| `MODBUS_HOST` | built-in fallback | Inverter Modbus IP address. Set it explicitly in `.env`. |
| `MODBUS_PORT` | `502` | Modbus TCP port. |
| `MODBUS_UNIT_ID` | `247` | Modbus unit ID. |
| `CLOUD_CONFIG_INTERVAL_MIN` | `20` | How often (minutes) to poll FoxCloud configuration. |
| `HISTORY_SAMPLE_INTERVAL_MIN` | `5` | Minimum interval (minutes) between samples in `history.jsonl`. |

### Telegram

| Variable | Default | Description |
| --- | --- | --- |
| `TG_BOT_TOKEN` | — | Telegram bot token. |
| `TG_CHAT_ID` | — | Target Telegram chat ID. |
| `TG_OUTBOX_MAX_ITEMS` | `50` | Maximum items kept in the outbox queue. |
| `TG_OUTBOX_MAX_AGE_HOURS` | `48` | Outbox items older than this are dropped. |
| `TG_SENT_HISTORY_MAX` | `100` | Number of deduplication keys kept in sent history. |

### LLM and reports

| Variable | Default | Description |
| --- | --- | --- |
| `GEMINI_API_KEY` | — | Gemini API key (optional). |
| `GEMINI_MODEL` | `gemini-3.5-flash-lite` | Default model for both alert and daily analysis. |
| `GEMINI_ALERT_MODEL` | `GEMINI_MODEL` | Comma-separated fallback chain for alert analysis. |
| `GEMINI_DAILY_MODEL` | `GEMINI_MODEL` | Comma-separated fallback chain for the daily report. |
| `LLM_ON_ALERT` | `true` | Attach an LLM explanation to new alerts. |
| `DAILY_REPORT_HOUR` | `21` | Local hour when the daily report becomes due. |
| `DAILY_RETRY_MIN` | `5` | Minimum minutes between daily report attempts. |
| `WEEKLY_DIGEST_ENABLED` | `true` | Enable the weekly digest (last completed Mon–Sun, sent Monday after the report hour). |
| `WEEKLY_REPORT_HOUR` | `9` | Local hour after which the weekly digest is due. |
| `MONTHLY_DIGEST_ENABLED` | `true` | Enable the monthly digest (previous calendar month, sent on the 1st after the report hour). |
| `MONTHLY_REPORT_HOUR` | `9` | Local hour after which the monthly digest is due. |

Time budgets and Gemini timeouts are code constants in `foxagent/config.py`: `LLM_TOTAL_BUDGET_SEC=45`, `ALERT_LLM_DEADLINE_SEC=15`, `DAILY_LLM_DEADLINE_SEC=35`, `GEMINI_DAILY_FAST_TIMEOUT_SEC=15`, `GEMINI_DAILY_SLOW_TIMEOUT_SEC=30`, `GEMINI_FAST_FALLBACK_RESERVE_SEC=15`.

### Tariff

| Variable | Default | Description |
| --- | --- | --- |
| `TARIFF_ENABLED` | `true` | Enable tariff estimates in reports and digests. |
| `TARIFF_NIGHT_START` | `23:00` | Start of the night tariff window (local time, `HH:MM`). |
| `TARIFF_NIGHT_END` | `07:00` | End of the night tariff window (`HH:MM`, may cross midnight). |
| `TARIFF_DAY_RATE` | unset | Day price per kWh. If either rate is missing, only kWh are shown. |
| `TARIFF_NIGHT_RATE` | unset | Night price per kWh. |
| `TARIFF_CURRENCY` | `грн` | Currency label. |
| `TARIFF_MAX_POWER_KW` | `20.0` | Sanity cap against meter spikes (kW). |

### Example `.env`

```dotenv
FOX_API_KEY=your_foxcloud_api_key
FOX_DEVICE_SN=your_inverter_serial

MODBUS_ENABLED=true
MODBUS_HOST=192.168.1.50
MODBUS_PORT=502
MODBUS_UNIT_ID=247

TG_BOT_TOKEN=your_telegram_bot_token
TG_CHAT_ID=your_telegram_chat_id

GEMINI_API_KEY=your_gemini_api_key
GEMINI_MODEL=gemini-3.5-flash-lite
LLM_ON_ALERT=true
DAILY_REPORT_HOUR=21

TARIFF_ENABLED=true
TARIFF_NIGHT_START=23:00
TARIFF_NIGHT_END=07:00
TARIFF_DAY_RATE=4.32
TARIFF_NIGHT_RATE=2.16
TARIFF_CURRENCY=грн
```

## Usage

The agent is designed to be run once per minute (e.g. by a systemd timer). Each run performs one full check cycle and exits.

```bash
python agent.py
```

| Flag | Description |
| --- | --- |
| `--dry-run` | Run the full check without writing state/history/archive and without sending Telegram messages. |
| `--no-tg` | Do not send Telegram messages; print to console only. |
| `--force-cloud` | Poll FoxCloud configuration immediately, ignoring the cache interval. |
| `--analyze` | Force LLM analysis now, even if the daily report is not due. |
| `--test-tg` | Send a test Telegram message and exit (does not modify state; respects `--no-tg`). |

Examples:

```bash
python agent.py --dry-run
python agent.py --test-tg
python agent.py --analyze --no-tg
python agent.py --force-cloud
```

## How a run works

`check_system()` in `foxagent/app.py` orchestrates the following stages:

1. **Telemetry** — read Modbus TCP; on a Modbus error fall back to the FoxCloud real-time API. Compute metric alerts and print a warning if Modbus fails.
2. **FoxCloud configuration** — polled every `CLOUD_CONFIG_INTERVAL_MIN` minutes (or when cloud telemetry was used / `--force-cloud`): Scheduler flag, Scheduler V3 (with audit), battery SoC settings and ForceCharge schedule. Changes generate notifications; cached values are used between polls.
3. **Daily archive** — finalize stale days, backfill tariff data, append new records and rewrite `daily_stats.jsonl` (skipped in `--dry-run`). Archive errors are non-fatal.
4. **Runtime state** — update daily stats, monthly grid counter, outage tracking, alert diff, append a history sample, prune old history.
5. **Tariff and digests** — build the day/night tariff summary and enqueue weekly/monthly digests when due.
6. **Save state** — persist progress before sending notifications.
7. **Notifications** — enqueue configuration changes, new alerts (optionally with Gemini analysis) and a recovery notice when all alerts clear. Everything goes through the Telegram outbox.
8. **Daily report** — when due (or with `--analyze`), build the report context, request Gemini analysis and enqueue the report; retries are throttled by `DAILY_RETRY_MIN`.
9. **Save state, flush outbox, save state** — deliver queued Telegram messages (skipped in `--dry-run`).
10. **Summary line** — print an `OK [...]` line when there are no alerts or changes.

A single-instance lock (`agent.lock`) prevents overlapping runs; a second instance exits immediately with a `[SKIP ...]` message. In `--dry-run` mode state, history and archive are not written and Telegram is not called.

## Alerts

Alert limits are defined in `foxagent/constants.py` (`LIMITS`):

| Alert | Condition | Severity |
| --- | --- | --- |
| `inverter.fault` | `currentFaultCount != 0` or non-empty `currentFault` | critical |
| `grid.high_import` | grid consumption power > 5.0 kW | critical |
| `battery.low_soc` | SoC < 25% | warning |
| `battery.high_temp` | battery temperature > 45 °C | critical |
| `inverter.high_temp` | inverter temperature > 65 °C | critical |
| `grid.voltage_abnormal` | grid voltage < 200 V or > 248 V (grid present) | warning |
| `telemetry.stale_cloud` | FoxCloud telemetry older than 30 minutes | warning |
| `telemetry.modbus_cloud_unreachable` | both Modbus and FoxCloud failed | critical |
| `telemetry.cloud_network_error` / `api.real_query` | FoxCloud telemetry source error | critical |
| `cloud.*` | FoxCloud config API error (Scheduler flag/V3, battery SoC, ForceCharge); cached values are kept | warning |
| `scheduler_v3.*` | forbidden work mode, export limit > 0 W, import limit > 5000 W, or fdPwr > 5000 W | critical |

Alert messages and Telegram reports are generated in Ukrainian.

## Data files

All runtime files live in the project root next to `agent.py` and are git-ignored:

| File | Purpose |
| --- | --- |
| `.env` | Secrets and configuration (mode `600`). |
| `state.json` | Current agent state, written atomically via a temporary file. |
| `state.json.bak` | Previous valid state, used for automatic recovery if `state.json` is corrupted. Keep it. |
| `history.jsonl` | Telemetry samples; pruned after 14 days. |
| `daily_stats.jsonl` | Archive of completed days (JSONL). `daily_stats.jsonl.bak` is created before rewrites. |
| `agent.log` | Runtime log (when stdout/stderr are redirected there by the service). |
| `agent.lock` | Single-instance lock file (PID of the running instance). |

## Testing

```bash
python -m unittest discover -s tests -p "test_*.py" -v
```

The suite has **136 tests** and does not require network access, real credentials or a real inverter — external calls are mocked.

| Test file | Coverage |
| --- | --- |
| `tests/test_check_system.py` | `check_system()` stages: telemetry, cloud config, archive, runtime state, notifications, daily report, outbox, orchestration |
| `tests/test_dry_run.py` | Dry-run behaviour of `check_system()` |
| `tests/test_modbus_decode.py` | P100-6-H Modbus register decoding |
| `tests/test_monthly_grid.py` | Monthly grid counter and reset protection |
| `tests/test_alerts_outbox.py` | Alerts, Telegram outbox, LLM deadlines, pruning |
| `tests/test_outage_summary.py` | Deterministic grid outage accounting and reporting context |
| `tests/test_daily_archive.py` | Daily archive (JSONL), finalization, outage clipping, weekly/monthly digests |
| `tests/test_tariff.py` | Day/night tariff split, reset protection, costs, archive backfill, digest lines |
| `tests/test_state_lock.py` | `state.json` validation/recovery and single-instance lock |

## Deployment

A typical Linux deployment uses a systemd oneshot service triggered by a minutely timer.

1. Copy `agent.py` and the **entire `foxagent/` directory** into the working directory (for example `/opt/foxess-agent`). Copying only `agent.py` is not enough.
2. Create `.env` in that directory with `chmod 600` and fill in the settings. Keep runtime files (`state.json`, `history.jsonl`, `daily_stats.jsonl`, `agent.log`) in the same directory — all paths are resolved relative to the parent of the `foxagent/` package.
3. Add systemd units and enable the timer:

`/etc/systemd/system/foxess-agent.service`:

```ini
[Unit]
Description=Fox ESS Avocado P100-6-H monitoring agent
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
User=foxagent
WorkingDirectory=/opt/foxess-agent
ExecStart=/usr/bin/python3 /opt/foxess-agent/agent.py
TimeoutStartSec=120
StandardOutput=append:/opt/foxess-agent/agent.log
StandardError=append:/opt/foxess-agent/agent.log
```

`/etc/systemd/system/foxess-agent.timer`:

```ini
[Unit]
Description=Run Fox ESS Avocado P100-6-H monitoring agent every minute

[Timer]
OnCalendar=minutely
Unit=foxess-agent.service

[Install]
WantedBy=timers.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now foxess-agent.timer
```

The agent only makes outbound connections (HTTPS to FoxCloud, Telegram and Gemini APIs; Modbus TCP to the inverter on the local network), so no inbound ports need to be opened. `agent.log` should be rotated (for example with `logrotate`).

## Security notes

- Keep `.env` private (`chmod 600`) and never commit it. The repository `.gitignore` excludes secrets, runtime data, logs and backups.
- State files contain operational data and shouldn't be published.
- Only the dependencies listed above are required; there is no telemetry sent to third parties other than the configured FoxCloud, Telegram and Gemini APIs.

## Documentation

- [`PROJECT_NOTES.md`](PROJECT_NOTES.md) — detailed Ukrainian engineering log: development history, design decisions, deployment notes and refactoring steps.
- [`README.uk.md`](README.uk.md) — Ukrainian version of this README.
