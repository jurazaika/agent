# Fox ESS Avocado P100-6-H monitoring agent — робочі нотатки

Останнє оновлення: 2026-12-28 (модуляризація `agent.py` у пакет `foxagent/`, декомпозиція `check_system()` на етапи, README англійською й українською, реліз v1.0.0).

Цей файл — основне джерело контексту для подальшого розвитку агента.
Після кожного етапу оновлювати розділи «Поточний стан», «Зроблено» та «Наступні кроки».
Секрети (API-ключі, токени, паролі, приватні ключі) тут не зберігати.

## 1. Що це і де працює

- Fox ESS серії Avocado P100-6-H (6 кВт, АКБ 10.24 кВт·год) + моніторинг через Modbus і FoxCloud. Агент розрахований саме на цю модель (карта регістрів, декодер, ліміти), а не на довільні Fox ESS.
- Продакшн: VPS `<user>@<VPS_IP>`, hostname `<VPS_HOSTNAME>`, порт 22.
- ОС: Ubuntu 26.04.1 LTS, kernel 7.0.0-1017-oracle, Python 3.14.4, `requests 2.32.5`.
- Таймзона: `Europe/Kyiv` (EET/EEST), NTP активний.
- Робоча директорія продакшну: `/opt/foxess-agent`.
- Локальна dev-копія коду: `<repo_dir>` (та сама `agent.py`; саме тут вести правки й тести).
- Запуск: systemd timer `foxess-agent.timer` (`OnCalendar=minutely`) → oneshot `foxess-agent.service`.
  - `User=<user>`, `WorkingDirectory=/opt/foxess-agent`
  - `ExecStart=/usr/bin/python3 /opt/foxess-agent/agent.py`
  - `TimeoutStartSec=120` (було 90; піднято на етапі 2 для запасу часу), stdout/stderr дописуються в `/opt/foxess-agent/agent.log`.

## 2. Доступ і правила роботи

- Доступ до VPS: SSH-ключ і реквізити підключення зберігаються локально поза репозиторієм і в публічній документації не наводяться.
- Ніколи не виводити в чат/логи/нотатки вміст `.env`, токени, API-ключі, приватні ключі.
- Перед змінами на сервері: знімок/бекап, перевірка синтаксису, тести на копії, атомарний деплой, перевірка логів і `state.json`.
- Scheduler V3 зараз OFF; ForceCharge 24/7 увімкнено **навмисно** — не вважати це багом і не змінювати без запиту.
- Після встановлення двотарифного лічильника планується перехід на нічний Scheduler V3.

## 3. Конфігурація (без значень секретів)

`.env` (права `600`, власник `<user>:<user>`) містить ключі:

- `FOX_API_KEY`, `FOX_DEVICE_SN`, `MODBUS_HOST`
- `TG_BOT_TOKEN`, `TG_CHAT_ID`
- `GEMINI_API_KEY`, `GEMINI_ALERT_MODEL`, `GEMINI_DAILY_MODEL`
- `DAILY_REPORT_HOUR=21`, `LLM_ON_ALERT=1`

Інші параметри за замовчуванням: порт 502, unit 247, cloud-config кожні 20 хв, історія кожні 5 хв, зберігання історії 14 днів.
Нові (етап 2, дефолти в коді, можна перевизначити в `.env`): `DAILY_RETRY_MIN=5` (було 15; змінено на етапі 3), `TG_OUTBOX_MAX_ITEMS=50`, `TG_OUTBOX_MAX_AGE_HOURS=48`, `TG_SENT_HISTORY_MAX=100`; бюджет часу LLM на запуск `LLM_TOTAL_BUDGET_SEC=45` (alert≤15 с, daily≤35 с).
Етап 3 (константи в коді): `GEMINI_DAILY_FAST_TIMEOUT_SEC=15` (lite-моделі), `GEMINI_DAILY_SLOW_TIMEOUT_SEC=30` (thinking-моделі без `lite` у назві), `GEMINI_FAST_FALLBACK_RESERVE_SEC=15` — резерв часу для швидкої lite-моделі, якщо вона є далі в ланцюжку.
- Етап 5 (дефолти в коді, увімкнено): `WEEKLY_DIGEST_ENABLED=True`, `WEEKLY_REPORT_HOUR=9`, `MONTHLY_DIGEST_ENABLED=True`, `MONTHLY_REPORT_HOUR=9`.
- Етап 6 (двотарифний облік, дефолти в коді): `TARIFF_ENABLED=True`, `TARIFF_NIGHT_START=23:00`, `TARIFF_NIGHT_END=07:00` (нічне вікно, Europe/Kyiv; можна перевизначити в `.env`), `TARIFF_CURRENCY=грн`. Тарифи **задані в `.env`** (2026-12-25, локально і на VPS): `TARIFF_DAY_RATE=4.32` (день 07:00–23:00, коефіцієнт 1.0), `TARIFF_NIGHT_RATE=2.16` (ніч 23:00–07:00, коефіцієнт 0.5), `TARIFF_NIGHT_START=23:00`, `TARIFF_NIGHT_END=07:00`, `TARIFF_ENABLED=True`; якщо хоч один тариф не заданий — блок показує лише кВт·год без вартості. `TARIFF_MAX_POWER_KW=20` — запобіжник проти стрибків лічильника.

## 4. Файли проєкту

Локально (`<repo_dir>`):
- `agent.py` — тонка точка входу CLI (`from foxagent.cli import main`); уся логіка в пакеті `foxagent/`.
- `foxagent/` — пакет модулів агента: `config.py` (шляхи/`.env`/налаштування), `constants.py`, `utils.py`, `foxcloud.py`, `modbus.py`, `telegram.py`, `llm.py`, `alerts.py`, `outages.py`, `tariff.py`, `state.py`, `daily.py`, `history.py`, `monthly_grid.py`, `digests.py`, `reporting.py`, `app.py` (`check_system()`), `cli.py` (`parse_args()`, `main()`). При деплої копіювати **весь каталог `foxagent/`**, а не лише `agent.py`.
- `tests/test_monthly_grid.py` — тести місячного обліку (unittest).
- `tests/test_alerts_outbox.py` — тести алертів, Telegram outbox, дедлайнів LLM, prune (unittest).
- `tests/test_outage_summary.py` — тести детермінованого обліку відключень і контексту/промптів (unittest).
- `tests/test_modbus_decode.py` — тести декодування регістрів P100-6-H (SoC/SOH/АКБ/EPS/навантаження/помилки) (unittest).
- `tests/test_state_lock.py` — тести валідації/відновлення `state.json` і single-instance lock (unittest).
- `tests/test_daily_archive.py` — тести архіву daily stats (JSONL), finalize, outage clipping та тижневих/місячних дайджестів (unittest).
- `tests/test_dry_run.py` — тести dry-run режиму `check_system()` (unittest).
- `tests/test_check_system.py` — тести етапів `check_system()` (телеметрія, cloud-конфіг, архів, оновлення стану, сповіщення, daily-звіт, orchestration) (unittest).
- `tests/test_tariff.py` — тести двотарифного обліку (нічне вікно, розподіл приросту gridConsumption між зонами, false zero/скидання, вартість, зведення, архів/дайджести) (unittest).
- `README.md` — README проєкту англійською (основна сторінка GitHub); `README.uk.md` — українською; посилання на перемикання мови на початку обох файлів.
- `PROJECT_NOTES.md` — ці нотатки.
- `.env`, `state.json`, `history.jsonl`, `agent.log` — локальні копії можуть відставати від VPS.
- `daily_stats.jsonl` — архів завершених днів (локально ще немає, коду створюється при finalize/запиті).
- `agent.py.bak-*` — історичні бекапи перед попередніми правками.

На VPS (`/opt/foxess-agent`):
- `agent.py` — точка входу CLI.
- `foxagent/` — весь пакет модулів (обов'язковий разом з `agent.py`; без нього запуск неможливий).
- `.env` — секрети, права `600` (лежить поруч із `foxagent/`; `config.BASE_DIR` вказує на `/opt/foxess-agent`).
- `state.json` — поточний стан (атомарний запис через `.tmp`), `state.json.bak` — попередній валідний стан для відновлення.
- `history.jsonl` — телеметрія.
- `daily_stats.jsonl` — архів завершених днів (JSONL, етап 5, частина 1).
- `agent.log` — лог запусків (stdout/stderr systemd); ротація через `/etc/logrotate.d/foxess-agent`.
- `agent.lock` — файл single-instance lock (PID останнього запуску).
- `tests/test_monthly_grid.py`, `tests/test_alerts_outbox.py`, `tests/test_outage_summary.py`, `tests/test_modbus_decode.py`, `tests/test_state_lock.py`, `tests/test_daily_archive.py`, `tests/test_dry_run.py`, `tests/test_check_system.py`, `tests/test_tariff.py` — тести на сервері (імпортують `foxagent.*` напряму).
- `PROJECT_NOTES.md` — копія цих нотаток.
- `agent.py.bak-*`, `state.json.bak-*` — старі/поточні бекапи. Старий `.env_bak` видалено на етапі 4 (частина 1).

## 5. Поточний стан (стаом на 2026-12-24)

- Джерело телеметрії: Modbus (з fallback на FoxCloud); мапінг регістрів виправлено за аудитом P100-6-H / протокол V1.5.4.0 (SOH=100%, minSocOnGrid=40% локально, потужність АКБ з `39237..39238`, EPS з `39216..39217`, навантаження з `39225..39226`).
- Scheduler V3: OFF (0 груп).
- ForceCharge: `1: ON 00:00–23:59`, `2: OFF` — навмисно.
- `minSoc=15%`, `minSocOnGrid=40%`, SoC ~97%.
- Активних алертів немає (`last_alerts=[]`, елементи — об'єкти `{id, severity, message}`).
- Telegram outbox: 0 елементів, `tg_sent_history`: 1; `last_history_prune_date=2026-12-24`.
- Місячний облік: `month=2026-12`, `started_at=2026-12-15`, `partial=True`, `offset_kwh=0.0`, `accumulated_kwh=67.5` (на момент перевірки 09:56), `pending_reset` відсутній.
- Денна статистика: `date=2026-12-24`, перевірки щохвилини.
- Архів daily stats: `daily_stats.jsonl` (JSONL) — 2026-12-24 (закрито 25.12 00:00), запис доповнено `tariff_kwh: {day_kwh: 6.3, night_kwh: 2.1}`.
- Двотарифний облік (етап 6, тарифи активні з 25.12 09:04 EET): день 4.32 грн/кВт·год (07:00–23:00), ніч 2.16 грн/кВт·год (23:00–07:00). Read-only перевірка на VPS о 09:05: 25.12 — день 0.30 + ніч 1.50 = 1.80 кВт·год, 4.54 грн (день 1.30, ніч 3.24); з 14.12 по 25.12 (дані за 12 з 25 дн.) — день 52.46 + ніч 27.54 = 80.00 кВт·год, 286.12 грн (день 226.63, ніч 59.49). Оцінка за лічильником інвертора; перший звіт із вартістю — добовий звіт 25.12 о 21:00 (`DAILY_REPORT_HOUR=21`).
- Тести: 113 (додано `tests/test_tariff.py` — 21 тест).
- Лог: запуски кожну хвилину, `OK`, `Result=success`; після деплою етапу 4 (частина 1) запуск 09:56:00 — `OK`, помилок/попереджень `[STATE WARN]`/`[LOCK WARN]`/`[SKIP]` немає.
- Стан: `state.json` валідний, `state.json.bak` створено (попередній валідний стан), `agent.lock` створюється/оновлюється (PID останнього запуску).
- Logrotate: `/etc/logrotate.d/foxess-agent` встановлено (weekly, rotate 8, maxsize 10M, compress, delaycompress, su <user> <user>, create 0644 <user> <user>); dry-run `logrotate -d` без помилок; активний `logrotate.timer`.
- Права: усі файли `/opt/foxess-agent` (включно з `agent.log`, `tests/`) належать `<user>:<user>`; root-власний `__pycache__` і застарілий `.env_bak` видалено; `.env` — `600 <user>:<user>`.

## 6. Що вже зроблено

### Етап 1 — захист місячного лічильника від хибного скидання (2026-12-23)

Проблема: різке зменшення `gridConsumption` (хибний 0 або збій Modbus) одразу трактувалося як скидання лічильника. Один хибний нуль завищував місячне споживання на величину попереднього сегмента.

Зміни в `agent.py`:
- новий `pending_reset` у `monthly_grid` (`state.json`): `prev_total`, `first_value`, `min_value`, `base_value`, `count`, `first_seen`, `last_seen`;
- падіння лічильника не застосовується одразу, а чекає підтвердження;
- після `MONTHLY_RESET_CONFIRM_READS = 2` послідовних modbus-читань нижче `prev_total` скидання підтверджується: `offset_kwh += prev_total - seg_start_total`, новий сегмент стартує з `min_value`/`base_value`;
- якщо лічильник повернувся до `prev_total` або вище — false zero ігнорується, статистика не змінюється;
- `pending_reset` зберігається в `state.json`, тому переживає окремі запуски systemd;
- cloud-fallback не змінює/не підтверджує pending;
- окремо оброблено перехід місяця (закриття старого місяця за останнім підтвердженим `last_total`, перенесення pending у новий місяць, збереження денного споживання першого дня);
- логи `[MONTHLY WARN ...]` при падінні/ігноруванні/підтвердженні скидання.

Тести: `tests/test_monthly_grid.py`, 15 тестів (unittest), усі проходять локально і на VPS.
Покриття: нормальне зростання, одиничний false zero, підтверджене скидання, кілька скидань, pending після JSON-перезавантаження, cloud fallback, перехід місяця (нормальний, з pending true/false, без pending, збереження today), seed з порожньої/пошкодженої історії.

Деплой на VPS (2026-12-23 17:05–17:06):
- `agent.py` замінено атомарно, SHA-256 `407e7718843d4987c8bda4527d1010ef01c4b98ccb2f900c1186398e4899537e`.
- Наступний запуск таймера 17:07:04: `OK`, `Result=success`, помилок немає.
- Поточний `accumulated_kwh=62.6` не змінився, `pending_reset` відсутній.

Бекапи:
- Повний знімок до покращень: `/var/backups/foxess-agent/foxess-agent-20261223-165922-pre-improvements.tar.gz` (+ `.sha256`, перевірено `sha256sum -c`).
- Швидкий відкат коду етапу 1: `/opt/foxess-agent/agent.py.bak-stage1-monthly`.
- Стан до деплою етапу 1: `/opt/foxess-agent/state.json.bak-stage1`.

Відкат етапу 1:
```bash
cd /opt/foxess-agent
cp -p agent.py.bak-stage1-monthly agent.py
# за потреби стану:
# cp -p state.json.bak-stage1 state.json
```

### Етап 2 — алерти, Telegram outbox, LLM-бюджет, prune (2026-12-23)

Проблеми: `evaluate_grid_outage`/алерти/зміни фіксувались лише після успішного `send_telegram`; `last_alerts` порівнювались грубо за префіксом; при недоступності Telegram події/стан губились; ланцюжок Gemini міг перевищити 90-с ліміт systemd; `prune_history` запускався лише після успішного добового звіту.

Зміни в `agent.py`:
- Структуровані алерти: `make_alert(id, message, severity)`, `normalize_alert`, `unique_alerts`, `diff_alerts`, `format_alert_line`; severity `info|warning|critical`. Старі рядкові `last_alerts` у state нормалізуються при `load_state` у `legacy.*`. Дедуплікація за стабільним `(id, severity)`, а не за префіксом тексту.
- `audit_scheduler_v3` повертає структуровані алерти з ID `scheduler_v3.gN.*`.
- Telegram outbox у `state.json`: `enqueue_telegram()` (dedup за `dedup_key` по черзі й `tg_sent_history`, обрізання тексту до ~3900, ліміт черги), `flush_telegram_outbox()` (FIFO, до 5 спроб/запуск, exp backoff 60с..1800с, постійні 4xx крім 429 відкидаються, прострочені >48 год відкидаються, історія надісланих до 100). `send_telegram()`/`send_telegram_once()` лишились для `--test-tg` і транспорту.
- Розділення: `evaluate_grid_outage` завжди оновлює `state["outage"]`, події та ставить повідомлення в outbox незалежно від Telegram; алерти/`last_alerts`/`change_events` фіксуються завжди; `state` зберігається до викликів LLM і після них, тож збій/таймаут LLM чи Telegram не втрачає стан. `--no-tg` лише друкує в консоль і не наповнює outbox (як і раніше).
- Зміни конфігурації (`CHANGE`) і алерти (`ALERT` з LLM-аналізом за наявності) йдуть через outbox; `RECOVERY` теж.
- LLM: загальний бюджет на запуск `LLM_TOTAL_BUDGET_SEC=45` через `llm_call_deadline()`; alert ≤15 с, daily ≤35 с; `call_gemini_chain` має `deadline_sec`, обмежує кожен HTTP timeout залишком і припиняє ланцюжок при вичерпанні. Добовий LLM-звіт додатково троттлиться `DAILY_RETRY_MIN=15` через `last_daily_attempt_ts` і `should_generate_daily_report()`; `last_daily_report_date` ставиться при постановці звіту в outbox.
- `prune_history()` виконується щодня один раз (`last_history_prune_date`) незалежно від LLM/Telegram, атомарно через `.tmp`.
- systemd: `TimeoutStartSec` 90 → 120 с (`/etc/systemd/system/foxess-agent.service`), `daemon-reload` виконано.

Тести: `tests/test_alerts_outbox.py` (22 нові тести) + `tests/test_monthly_grid.py` (15) = 37 тестів, усі проходять локально і на VPS у staging-копії (без `.env`/`__pycache__`). Покриття: нормалізація legacy-алертів, dedup/severity, outage без Telegram, enqueue/backoff/перманентні помилки/прострочення/ліміти/історія, `--no-tg`, таймаут ланцюжка Gemini і бюджет, троттл добового звіту, prune history.
Додатково перевірено на копії живого `state.json`/`history.jsonl` у staging: roundtrip load/save, prune (усі 2486 записів у межах 14 днів збережено).

Деплой на VPS (2026-12-23 17:20–17:21):
- `agent.py` замінено атомарно з `agent.py.stage2`, SHA-256 `bb4c4f2f57c76a87216c5d2e8934c6b6574a1c07732944852f9080f4311324a1`, розмір 101142 байти.
- Тести на VPS після деплою: 37 OK (`PYTHONDONTWRITEBYTECODE=1`).
- Наступний запуск таймера 17:21:04: `OK`, `Result=success`, помилок немає; `last_history_prune_date=2026-12-23`, `tg_outbox=[]`, `tg_sent_history=[]`, `last_alerts=[]`, `monthly_grid.accumulated_kwh=62.7`, `offset_kwh=0.0`.

Бекапи етапу 2 (VPS):
- `/opt/foxess-agent/agent.py.bak-stage2-pre` (попередній етап 1, SHA-256 `407e7718...9537e`).
- `/opt/foxess-agent/state.json.bak-stage2-pre`, `/opt/foxess-agent/history.jsonl.bak-stage2-pre`.
- `/opt/foxess-agent/PROJECT_NOTES.md.bak-stage2-pre`.
- `/etc/systemd/system/foxess-agent.service.bak-stage2-pre`.

Відкат етапу 2:
```bash
cd /opt/foxess-agent
sudo cp -p /etc/systemd/system/foxess-agent.service.bak-stage2-pre /etc/systemd/system/foxess-agent.service
sudo systemctl daemon-reload
cp -p agent.py.bak-stage2-pre agent.py
# за потреби стану/історії:
# cp -p state.json.bak-stage2-pre state.json
# cp -p history.jsonl.bak-stage2-pre history.jsonl
```

### Етап 3, частина 1 — захист daily LLM-ланцюжка від таймаутів thinking-моделей (2026-12-24)

Проблема: 23.12 добовий звіт прийшов о 21:46 замість 21:00. Таймер і Telegram спрацювали штатно; причина — Gemini. Після етапу 2 daily має `timeout=15` с на модель і дедлайн 35 с. Перші дві моделі ланцюжка (`gemini-3.6-flash`, `gemini-3.5-flash`) — thinking-моделі: навіть на тривіальний запит вони відповідають ~16–18 с, тому гарантовано падали в `ReadTimeout` (15 с). На третю `gemini-3.5-flash-lite` лишалося ~5 с, чого не вистачало; четверта модель не пробувалась. Ретрай-троттл 15 хв дав спроби 21:00, 21:16, 21:31, 21:46; о 21:46 lite встигла за ~3 с.

Зміни в `agent.py`:
- `is_fast_gemini_model(model)` — lite-моделі вважаються швидкими, не-lite — thinking.
- `call_gemini_chain(..., slow_timeout=None, fast_reserve_sec=0.0)`: для не-lite дозволено `slow_timeout` (30 с), але якщо далі в ланцюжку є lite-модель, під неї резервується `fast_reserve_sec` (15 с). Якщо після резерву на поточну спробу лишається ≤1 с, повільна модель пропускається з `[LLM WARN ... пропущено — замало часу в бюджеті]`.
- daily викликається з `timeout=15`, `slow_timeout=30`, `fast_reserve_sec=15`, `deadline_sec=35`; alert-ланцюжок без змін.
- `DAILY_RETRY_MIN` дефолт змінено 15 → 5 хв.

Тести: 4 нові тести в `tests/test_alerts_outbox.py` (резерв часу, пропуск другої повільної моделі, успіх lite-фолбеку, успіх повільної моделі в розширеному таймауті, розширений таймаут без lite-фолбеку); разом 41 тест, усі OK локально і на VPS у staging-копії без `.env`.

Деплой на VPS (2026-12-24 ~09:00 EET):
- `agent.py` замінено атомарно, SHA-256 `507c17cc0ea5f208d627b4ac3621b14021cec551291d67f54eff7a47153e3d46`, розмір 103270 байт.
- `tests/test_alerts_outbox.py` оновлено, SHA-256 `7f33277cf374b725e6b5fb742ec3542221654ff9a745496946129e11925377db`.
- Наступний запуск таймера 09:01:04: `OK`, `Result=success`, помилок немає.
- Smoke-тест ланцюжка (read-only, без зміни state): `gemini-3.6-flash` HTTP 503 (швидко) → `gemini-3.5-flash` ReadTimeout (19 с, резерв спрацював) → `gemini-3.5-flash-lite` OK за ~4 с; разом 24.03 с, у межах 35-с дедлайну.

Бекапи етапу 3 (VPS):
- `/opt/foxess-agent/agent.py.bak-stage3-pre` (попередній етап 2, SHA-256 `bb4c4f2f...4a1`).
- `/opt/foxess-agent/state.json.bak-stage3-pre`, `/opt/foxess-agent/PROJECT_NOTES.md.bak-stage3-pre`, `/opt/foxess-agent/tests/test_alerts_outbox.py.bak-stage3-pre`.
- Локально: `<repo_dir>\agent.py.bak-stage3-pre`.

Відкат етапу 3, частини 1:
```bash
cd /opt/foxess-agent
cp -p agent.py.bak-stage3-pre agent.py
cp -p tests/test_alerts_outbox.py.bak-stage3-pre tests/test_alerts_outbox.py
# за потреби стану:
# cp -p state.json.bak-stage3-pre state.json
```

### Етап 3, частина 2 — детермінований облік відключень і чистка промптів (2026-12-24)

Проблема: LLM доводилося самостійно рахувати інтервали/тривалість відключень із CSV та `zero_volt_checks`, через що звіт міг плутати періоди й сумувати час; у daily-промпті були помилки/неточності.

Зміни в `agent.py`:
- `append_history_sample()` додає `"gl": true` до запису history, якщо `gridLostFlag` активний (старі записи без поля читаються як `gl=false`).
- `compute_history_outages(now, hours, outage_state=None)` — детермінований розрахунок із `history.jsonl` за вікно (для daily 24 год): початок при `RVolt < 50 В` або `gridLostFlag`; відновлення при `RVolt >= 150 В` без `gridLostFlag`; проміжна напруга під час активного відключення інтервал не розриває; враховує активний `state["outage"]` (start із state, якщо він раніше за перший запис history). Повертає `outage_count`, `total_duration_min/text`, `has_ongoing_outage`, `samples`, `window_*`, `method` і список `outages` (start/end ISO+локально, duration_min/text, ongoing, soc_start/soc_min, eps_peak_kw, min_grid_v).
- `format_outage_summary_block()` — компактний детермінований блок для Telegram; додається в добовий/позаплановий LLM-звіт після блоку місячного Grid.
- `build_snapshot_context()` додає `outage_summary` у JSON-контекст (`build_snapshot_context` для alert використовує вікно 2 год, daily — 24 год); `load_history_window()` тепер коректно приймає aware `now`.
- `make_daily_prompt()` та `make_alert_prompt()` переписані: явні правила «лише наведені дані», заборона самостійно перераховувати тривалість/вигадувати інтервали, вказівка брати цифри з `outage_summary`, пояснення що `zero_volt_checks` — не кількість відключень; прибрано помилки й неточності.

Тести: новий `tests/test_outage_summary.py` — 8 тестів (два відключення + ігнорування поза вікном, проміжна напруга, ongoing + start із state, state без low-запису history, нуль відключень, `gridLostFlag`, формування блоку, контекст/промпти, запис `gl`); разом 49 тестів, усі OK локально і на VPS у staging-копії без `.env`. Перевірка на живому `history.jsonl` (read-only): для вікна 21.12 20:00 знайдено 1 відключення `18:02–19:29` = `1 год 27 хв`, SoC `98%→93%`, пік EPS `0.54 кВт`; за останні 24 год на момент перевірки — 0.

Деплой на VPS (2026-12-24 ~09:07–09:08 EET):
- `agent.py` замінено атомарно, SHA-256 `b73daa0649717a3f3c5eed98b59cd2eb32dbb3d5c5b9bd82407e019877863a2a`, розмір 111995 байт.
- `tests/test_outage_summary.py` додано, SHA-256 `b369553f002c9e842d39c0545d97ace53359135f1310cc23adb974f62bc7d10a`.
- Наступний запуск таймера 09:08:04: `OK`, `Result=success`, помилок немає; стан (місячний облік, алерти, outbox) збережено.

Бекапи етапу 3, частини 2 (VPS):
- `/opt/foxess-agent/agent.py.bak-stage3b-pre` (після частини 1, SHA-256 `507c17cc...3d46`).
- `/opt/foxess-agent/state.json.bak-stage3b-pre`, `/opt/foxess-agent/PROJECT_NOTES.md.bak-stage3b-pre`.
- Локально: `<repo_dir>\agent.py.bak-stage3b-pre`.

Відкат етапу 3, частини 2:
```bash
cd /opt/foxess-agent
cp -p agent.py.bak-stage3b-pre agent.py
# за потреби стану:
# cp -p state.json.bak-stage3b-pre state.json
rm -f tests/test_outage_summary.py
```

### Етап 3, частина 3 — аудит і виправлення Modbus-регістрів P100-6-H (2026-12-24)

Проблема: агент читав legacy-регістри `31000`/`39152`, частина з яких на P100-6-H (Avocado, протокол V1.5.4.0, master 1.30 / slave 1.01 / manager 1.24) не працює. Read-only аудит (FC03, unit 247) із звіркою з FoxCloud та картами H3-SMART/EVO (nathanmarlor, modbusconnect Avocado/MQ2200, evcc) виявив:
- `SOH`: `31025` = 0 замість `37624` = 100 (cloud 100).
- `localMinSocOnGrid`: `39152` = 0 замість `46611` = 40 (cloud 40); `46609` = 15 (`minSoc`), `46610` = 100 (`maxSoc`).
- Потужність АКБ: `31022` інколи 0, коли `39237..39238` = -52 Вт; `39237` s32 W, мінус = заряд, плюс = розряд (збігається з cloud `invBatPower`/`batChargePower`).
- EPS: `39211` — лише молодше слово; правильно combined `39216..39217` (s32 W) або R-фаза `39210..39211`; `39201`/`39204..05`/`39218` — V/I/Hz.
- Навантаження: `39225..39226` s32 W — пряме навантаження будинку (без власного споживання інвертора ~24 Вт); cloud `loadsPower` = grid + bat (включає інвертор).
- Реактивна потужність: `39136..39137` s32 (0.001 кВАр = сирий VAr; у замірі -66 ВАр), `39138` — power factor (0.001), а не реактивна.
- `31019` — температура навколишнього середовища (42.5°C = cloud `ambientTemperation`), не boost; поле перейменовано.
- Статуси: `39063` (bit0 standby, bit2 running, bit6 fault), `39065..39066` (u32, bit0 = island/off-grid), `39067..39069` — alarm words; старі `31027`/`31028`/`31033` не відповідають cloud `runningState`/`batStatusV2`. Тривоги `39067..39069` декодуються за H3_PRO/KH_133 бітовою картою (16 біт × 3); Grid Lost (bit7 слова 1) → `gridLostFlag`, не fault; Grid Voltage/Frequency Fault маскуються при Grid Lost, щоб не було хибного critical під час відключення. Legacy `31034..31040` — фолбек.
- Підтверджено правильними: SoC `31024`/`37612` = 97; `RVolt` `31006`/`39123`; `RFreq` `31009`/`39139`; `batT` `31023`/`37611`; `invT` `31018`/`39141`; `batV` `37609` = 212.4 (`31020` = 212.6); `batI` `37610`/`31021`; лічильники `320xx` (74.0 / 26.9 / 188.7 / 142.1) збігаються з cloud і новими `39605`/`39609`/`39617`; PV total `39149` = 15.7. `39424` (SoC з evcc) таймаутить — не читається; `39625` = 87.1 не є `gridConsumption`; `48000` = 0 збігається з cloud Scheduler OFF, але регістр не документований для P100 (лишається optional).

Зміни в `agent.py`:
- `decode_modbus_metrics(regs)` — чиста функція декодування P100 з пріоритетом нових регістрів і legacy-фолбеками; `read_modbus_telemetry()` читає блоки `(31000,45)`, `(32000,24)`, `(37609,16)`, `(39063,7)`, `(39120,56)`, `(39200,46)`, `(46609,3)` + optional `(48000,1)`, `(49222,6)` і повертає `decode_modbus_metrics(regs)`.
- `decode_p100_faults()` і `P100_FAULT_BIT_MAPS` — декодування тривог `39067..39069` з маскуванням Grid Lost.
- `current_metrics` контексту LLM: прибрано застарілі/неправильні `boostTemperation`, `batStatusV2`, `runningState`, `inverterStatusMask`; додано `ambientTemperation`, `inverterStatus`, `islandMode`, `gridPowerFactor`, `localMinSoc`, `localMaxSoc`.
- `SOH` з `37624`; `SoC`/`batVolt`/`batCurrent`/`batTemperature` з BMS `37609..37624`; `RVolt`/`RCurrent`/`RFreq` з `39123`/`39126`/`39139`; `EPSVolt`/`EPSCurrent`/`EPSFreq`/`EPSPower` з `39201`/`39204`/`39218`/`39216..17`; `gridConsumptionPower`/`feedinPower` з `39168..69`; `gridReactivePowerVAr` з `39136..37`; `loadsPower` з `39225..26`; потужність АКБ з `39237..38`.

Тести: новий `tests/test_modbus_decode.py` — 12 тестів (пріоритет P100-регістрів, АКБ 32-біт + fallback `31022`, EPS combined/R/legacy, навантаження пряме/баланс, знак мережі, islandMode по `39066`, fallback SoC/SOH, P100 faults + маскування Grid Lost + невідомі біти, legacy faults); разом 61 тест, усі OK локально і на VPS у staging-копії без `.env`.

Жива перевірка read-only перед деплоєм (staging, 09:46:53 EET): SoC 97, SOH 100, RVolt 219.8, RCurrent 1.3, RFreq 49.96, EPS 0.268 кВт / 219.2 В / 1.9 А / 49.98 Гц, loadsPower 0.241 при grid 0.265, reactive -66.0 ВАр, PF 0.359, localMinSoc 15 / max 100 / OnGrid 40, faults 0, лічильники 74.0 / 26.9 / 188.8 / 142.2 кВт·год.

Деплой на VPS (2026-12-24 09:47:10 EET):
- `agent.py` замінено атомарно, SHA-256 `df26f998bf03ffaea9bff55bce2e814353e5552a613a3b155455957ead99ec2c`, розмір 117339 байт.
- `tests/test_modbus_decode.py` додано, SHA-256 `b06a95d6eb9afc9fd82b06cc311f387e519b31a0a52b3d81ec8ad45972db6fcf`.
- Тести на VPS post-deploy staging: 61 OK. Запуск таймера 09:48:00: `OK`, `Result=success`, алерти 0, outbox 0, outage inactive, `monthly_grid.accumulated_kwh=67.5`, Scheduler OFF.

Бекапи етапу 3, частини 3 (VPS):
- `/opt/foxess-agent/agent.py.bak-stage3c-pre` (SHA-256 `b73daa06...3a2a`).
- `/opt/foxess-agent/state.json.bak-stage3c-pre`, `/opt/foxess-agent/PROJECT_NOTES.md.bak-stage3c-pre`.
- Локально: `<repo_dir>\agent.py.bak-stage3c-pre`.

Відкат етапу 3, частини 3:
```bash
cd /opt/foxess-agent
cp -p agent.py.bak-stage3c-pre agent.py
# за потреби стану:
# cp -p state.json.bak-stage3c-pre state.json
rm -f tests/test_modbus_decode.py
```

### Етап 4, частина 1 — захист state.json, single-instance lock, logrotate і права (2026-12-24)

Проблеми: `load_state()` падав на пошкодженому JSON; ручний запуск міг перетнутися з таймером (інвертор тримає лише одне TCP-з'єднання); `agent.log` не ротувався (3 МБ за 7 днів); частина файлів належала `root`, лежав застарілий `.env_bak`.

Зміни в `agent.py`:
- `state.json`: `_read_state_file()` перевіряє існування/читання/JSON/тип (очікується об'єкт); `_atomic_write_text()` пише через `.tmp` з `fsync` і `os.replace`; `load_state()` при пошкодженому/некоректному основному файлі відновлює його з `state.json.bak` (з `[STATE WARN]` і повідомленням у лог), якщо і бекап недоступний — стартує з порожнім станом; навмисно відсутній `state.json` стартує з порожнього стану, а не зі старого `.bak`.
- `_normalize_state()`: перевіряє типи полів (`outage`/`daily_stats`/`monthly_grid` — dict, `last_alerts`/`tg_outbox`/`tg_sent_history` — list, `last_scheduler_v3`/`last_battery_soc`/`last_force_charge_time` — dict/null), нормалізує legacy-алерти, відкидає некоректні елементи outbox/history, логує `[STATE WARN]` без падіння.
- `save_state()`: перед заміною `state.json` зберігає попередній валідний вміст у `state.json.bak`; пошкоджений основний файл не перезаписує хороший `.bak`; відмовляє для не-dict.
- Single-instance lock: `acquire_instance_lock()`/`release_instance_lock()` через `fcntl.flock(LOCK_EX|LOCK_NB)` на Linux і `msvcrt.locking` на Windows, файл `agent.lock` (на Linux пише PID); `main()` бере lock на весь `check_system()` і звільняє в `finally`; при зайнятому lock пише `[SKIP ...]` і завершується без роботи. `--test-tg` lock не бере (не звертається до інвертора/стану).
- `--test-tg` уже працює як безпечний режим: синхронна відправка без зміни `state.json`/історії/outbox.

Тести: новий `tests/test_state_lock.py` — 11 тестів (відновлення з `.bak` при пошкодженому/не-dict JSON, порожній старт при відсутньому основному файлі навіть із `.bak`, скидання некоректних типів полів, ротація попереднього стану в `.bak`, збереження хорошого `.bak` при пошкодженому основному, відмова не-dict, блокування другого екземпляра та звільнення lock, `main()` при зайнятому lock і звільнення lock при помилці); разом 72 тести OK локально і на VPS post-deploy staging без `.env`. Додатково на VPS перевірено cross-process lock (другий процес отримує `HELD`/`False`) і читання живого `state.json` новим парсером (без помилок, 15 ключів).

Деплой на VPS (2026-12-24 09:55:16 EET):
- `agent.py` замінено атомарно, SHA-256 `f0daa81207209ba473355d3c3dc425e196fe4544e668bc1bf9370e2f5c577f6b`, розмір 123337 байт.
- `tests/test_state_lock.py` додано, SHA-256 `77409980de99c9b84c07f6c7570517ba25c3a7b6ec1c869120bc5b1c7a0eb903`.
- Запуск таймера 09:56:00: `OK`, `Result=success`, `ExecMainStatus=0`, алерти 0, outbox 0, outage inactive, `monthly_grid.accumulated_kwh=67.5`, Scheduler OFF; `state.json.bak` валідний (15 ключів), `agent.lock` оновлено (PID 344917), `[STATE WARN]`/`[STATE ERROR]`/`[LOCK WARN]`/`[SKIP]` у лозі 0.
- Права: `agent.log` → `<user>:<user>`; видалено root-власний `__pycache__` і застарілий `.env_bak`; `find /opt/foxess-agent ! -user <user>` порожній; `.env` лишився `600 <user>:<user>`.
- Logrotate: створено `/etc/logrotate.d/foxess-agent` (`weekly`, `rotate 8`, `maxsize 10M`, `missingok`, `notifempty`, `compress`, `delaycompress`, `su <user> <user>`, `create 0644 <user> <user>`), права `644 root:root`; `logrotate -d` проходить без помилок (перемикає euid на ubuntu); `logrotate.timer` активний (наступний запуск 2026-12-25 00:19:48 EET). Примусову ротацію зараз не робили.

Бекапи етапу 4, частини 1 (VPS):
- `/opt/foxess-agent/agent.py.bak-stage4-pre` (SHA-256 `df26f998...d99ec2c`, продакшн етапу 3 частини 3).
- `/opt/foxess-agent/state.json.bak-stage4-pre`, `/opt/foxess-agent/PROJECT_NOTES.md.bak-stage4-pre`.
- Локально: `<repo_dir>\agent.py.bak-stage4-pre`.

Відкат етапу 4, частини 1:
```bash
cd /opt/foxess-agent
cp -p agent.py.bak-stage4-pre agent.py
rm -f tests/test_state_lock.py agent.lock state.json.bak
# за потреби стану (до першого запуску після деплою):
# cp -p state.json.bak-stage4-pre state.json
sudo rm -f /etc/logrotate.d/foxess-agent
```

### Етап 5, частина 1 — архів daily stats (JSONL) + детерміновані тижневі/місячні дайджести (2026-12-24)

Зміни в `agent.py`:
- `DAILY_ARCHIVE_FILE = BASE_DIR / "daily_stats.jsonl"` — JSONL, одна завершена дія за рядок, ключ — `date`. Дублікати: останній запис перемагає; файл переписується чисто. Некоректні рядки/JSON-массиви пропускаються (`[ARCHIVE WARN]`), файл переписується.
- `append_daily_archive_record()` — append + fsync; `load_daily_archive()` — повторна нормалізація (bad lines/duplicates/кодові помилки переписують файл); `_normalize_archive_day()` гарантує валідний `date` і `complete=True`.
- `build_day_record()` — запис дня: `complete=True`, `checks`, `zero_volt_checks`, `energy_kwh` (grid/load/charge/discharge), `counter_deltas`, `inverter_today_kwh`, `soh`, `events` (останні 10), min/max soc/volt, max grid/load kw, max bat temp, max inverter temp.
- `finalize_stale_daily_archive()` — створює запис попереднього дня (з `finished_at` і `outage` через `compute_day_outages`); idempotent (повторний виклик не створює дублікат).
- `check_system()`: load archive → finalize stale (записи append'яться) → `update_daily_stats()` → `maybe_enqueue_digests()`.
- `update_daily_stats()` збирає `last_inverter_today` (`gridConsumptionToday`/`loadsToday`/`chargeEnergyToday`/`dischargeEnergyToday`) і `last_soh` без перезапису.
- Дайджести (дефолти: `WEEKLY_DIGEST_ENABLED=True`, `WEEKLY_REPORT_HOUR=9`, `MONTHLY_DIGEST_ENABLED=True`, `MONTHLY_REPORT_HOUR=9`): тижневий — останній завершений пн–нд (ключ `start..end`), місячний — попередній календарний місяць (ключ `YYYY-MM`); тригер після години звіту; дедуп ключем `weekly_digest.<key>` / `monthly_digest.<key>`; текст детермінований, агрегуючи архів (energy, піки, SoC, напруга, T інвертора, zero_volt_checks, outage, SOH) і порівнює з попереднім тижнем/місяцем; надсилається лише якщо в архіві ≥1 день з даними.

Тести: новий `tests/test_daily_archive.py` — 15 тестів (архів JSONL append/load/compact, finalize, outage clipping, digest period/trigger/format/dedup, ключі дайджестів у `load_state`); разом 87 тест, усі OK локально і в staging-копії без `.env`.

Деплой на VPS (2026-12-24):
- Локальний бекап: `<repo_dir>\agent.py.bak-stage5b-pre` (SHA-256 `c035c1eb7568fcd8614013c7e119fb8412ef362298f965f3d782ec33f597a30c`).
- Деплой: `agent.py` (SHA-256 `c035c1eb7568fcd8614013c7e119fb8412ef362298f965f3d782ec33f597a30c`), `tests/test_daily_archive.py` (SHA-256 `65b42bf54b14405c41b343fc4e7fc1e53513431ce2e429d1754d2091fbfc6d9c`), `PROJECT_NOTES.md`.
- На VPS бекап production-версії: `/opt/foxess-agent/agent.py.bak-stage5b-pre` (SHA-256 `f0daa81207209ba473355d3c3dc425e196fe4544e668bc1bf9370e2f5c577f6b`) — збігається з локальним `.bak-stage5a-pre`.
- `daily_stats.jsonl` на VPS поки немає (коду створюється при finalize/запиті).
- Таймер `foxess-agent.timer` на VPS остановлено на момент деплою (щоб уникнути перекриття Modbus TCP) і після деплою запущено знову.
- Права: `agent.py`, `tests/test_daily_archive.py`, `PROJECT_NOTES.md` — `644 <user>:<user>`; бекапи — `644`.
- Тести на VPS post-deploy: 87 OK (`Ran 87 tests ... OK`), `PYTHONDONTWRITEBYTECODE=1`.

Бекапи/відкат етапу 5, частина 1:
- Локально: `<repo_dir>\agent.py.bak-stage5b-pre`.
- На VPS: `/opt/foxess-agent/agent.py.bak-stage5b-pre`.
- Відкат:
```bash
cd /opt/foxess-agent
cp -p agent.py.bak-stage5b-pre agent.py
rm -f tests/test_daily_archive.py daily_stats.jsonl
```

### Етап 5, частина 2 — backup `daily_stats.jsonl` + `grid_lost_checks` (2026-12-24)

Зміни в `agent.py`:
- `_backup_archive_file(target)` — перед переписанням файлу архіву (compaction у `load_daily_archive()` при bad lines/duplicates/кодові помилки) копіює поточний вміст у `<target>.bak` (тобто `daily_stats.jsonl.bak`).
- `update_daily_stats()` рахує `grid_lost_checks` (кількість спроб з `gridLostFlag: true`).
- `build_day_record()` додає `grid_lost_checks` до запису дня.
- `aggregate_archive_days()` сумує `grid_lost_checks`.
- `_format_digest_text()` додає рядок `• Мережа: N відключень`, якщо N>0.
- Відключення (outage) займалося в етапі 5, частина 1; тут додано мережа (`gridLostFlag`) — `grid_lost_checks`.
- `state.json` має автоматичний бекап (`state.json.bak`, етап 4); `history.jsonl.bak` зберігається окремо (ручний `cp`, як за домовленням).

Тести: нових 4 (update_daily_stats_counts_grid_lost_checks, build_day_record_includes_grid_lost_checks, aggregate_sums_grid_lost_checks, weekly_digest_includes_grid_lost_block) + перевірка backup у test_archive_append_load_and_compact_corrupt_lines; разом 91 тест, усі OK локально і в staging-копії без `.env`.

Деплой (2026-12-24):
- Локальні бекапи: `<repo_dir>\agent.py.bak-stage5c-pre`, `<repo_dir>\tests\test_daily_archive.py.bak-stage5c-pre`.
- Деплой: `agent.py` (SHA-256 `9b8949062e67cba307bd75a868e0ac7c37fb7ddee32e2b6af851dd162fe42afe`), `tests/test_daily_archive.py` (SHA-256 `691810b0fb182d7f464dab6ac2bbba3eb7329d252f39b29cafaeacde76a97eaa`).
- На VPS бекапи: `/opt/foxess-agent/agent.py.bak-stage5c-pre` (SHA-256 `c035c1eb7568fcd8614013c7e119fb8412ef362298f965f3d782ec33f597a30c`), `/opt/foxess-agent/tests/test_daily_archive.py.bak-stage5c-pre` (SHA-256 `65b42bf54b14405c41b343fc4e7fc1e53513431ce2e429d1754d2091fbfc6d9c`).

### Етап 6 — двотарифний облік споживання з мережі (2026-12-25)

Запит: додати розрахунок по денному і нічному тарифу.

Обмеження: офіційний двотарифний лічильник ще не встановлено, а інвертор віддає лише сумарний лічильник `gridConsumption` (крок 0.1 кВт·год) і потужність; окремих денних/нічних регістрів немає. Тому реалізовано **оцінку** за історією інвертора: приріст `gridConsumption` між сусідніми записами `history.jsonl` ділиться між денною і нічною зоною пропорційно тривалості частин інтервалу в кожній зоні (з урахуванням меж вікна). Похибка на межах зон — у межах кроку лічильника (≈0.1–0.2 кВт·год/добу); сума дня+ночі збігається з приростом лічильника.

Зміни в `agent.py`:
- Конфіг: `TARIFF_ENABLED` (дефолт True), `TARIFF_NIGHT_START` (23:00), `TARIFF_NIGHT_END` (07:00), `TARIFF_DAY_RATE`, `TARIFF_NIGHT_RATE` (грн/кВт·год, `None` = не задано), `TARIFF_CURRENCY` (грн), `TARIFF_MAX_POWER_KW` (20, запобіжник). Додано `env_float()`, `parse_hhmm_minutes()`, `fmt_hhmm()`.
- `is_night_tariff_time()`, `split_interval_tariff_seconds()` — нічне вікно (у т.ч. через північ і в межах доби), розбиття інтервалу на день/ніч у секундах.
- `load_tariff_history_samples()` — читання `(локальний час, gridConsumption)` з `history.jsonl` (пошкоджені рядки/записи без лічильника пропускаються).
- `compute_tariff_split_from_samples()` — розподіл приростів між зонами; захист від false zero (одиничне падіння ігнорується, повернення до anchor дає приріст від anchor) і від підтвердженого скидання (`TARIFF_RESET_CONFIRM_SAMPLES=2` записи нижче anchor), санітарний ліміт стрибка за потужністю (`TARIFF_MAX_POWER_KW`).
- `compute_tariff_split()`, `compute_day_tariff_kwh()` — зріз за довільним вікном / повний календарний день.
- `compute_tariff_cost_fields()`/`tariff_cost_fields()` — вартість день/ніч/разом, лише коли задані обидва тарифи.
- `build_tariff_summary()` — `today` (з живим записом поточного `gridConsumption` з metrics) і `month` (з початку місяця: завершені дні з архіву, відсутні — з history; позначки `partial`, `days_with_data`/`days_expected`); `format_tariff_summary_block()` — детермінований текстовий блок українською з приміткою «оцінка за лічильником інвертора».
- Архів: `finalize_stale_daily_archive()` додає `tariff_kwh: {day_kwh, night_kwh}`; `backfill_archive_tariffs()` доповнює старі завершені дні з history (у `check_system()` після успіху — `_backup_archive_file(DAILY_ARCHIVE_FILE)` + атомарний перезапис; у `--dry-run` не пишеться). `aggregate_archive_days()` сумує `tariff` (day/night/total/days), `_format_digest_text()` додає рядок «З мережі за зонами» (+ вартість, якщо тарифи задані).
- Звіт: `build_tariff_summary()` викликається в `check_system()` один раз; `format_tariff_summary_block()` додається в добовий/позаплановий звіт після блоку Grid; `tariff_summary` передається в `build_snapshot_context()` (параметри `archive`/`tariff_summary`), `make_daily_prompt()` наказує використовувати готові цифри й не вигадувати тарифи.
- `TARIFF_ENABLED=False` вимикає блок у звітах/контексті та рядок у дайджестах.

Тести: новий `tests/test_tariff.py` — 21 тест (parse HH:MM, нічне вікно, межі інтервалів, повний день, пропорційний поділ на межах, clipping вікна, false zero, підтверджене скидання, санітарний ліміт стрибка, дублікати/порожні дані, читання history, день, вартість, `build_tariff_summary` today/month + fallback з history, форматування з/без тарифів, backfill, finalize, aggregate+digest, snapshot context/prompt). Разом 113 тестів — усі OK локально і у staging-копії на VPS без `.env`.

Деплой на VPS (2026-12-25 08:58–08:59 EET):
- Бекапи: `/opt/foxess-agent/agent.py.bak-tariff-pre` (SHA-256 `9cb18d30...bd7404d`, етап 5), `/opt/foxess-agent/daily_stats.jsonl.bak-tariff-pre`, `/opt/foxess-agent/PROJECT_NOTES.md.bak-tariff-pre`, повний знімок `/var/backups/foxess-agent/foxess-agent-20261225-0858-pre-tariff.tar.gz` (+ `.sha256`, без `.env`).
- `agent.py` оновлено атомарно: SHA-256 `e96f5c408a57732d34b190721668494a5f42d5926865d4ac8090d0c1af11fbcd`, розмір 171054 байти.
- `tests/test_tariff.py` додано: SHA-256 `319c234209eef64350c07596af2ee37857b9983d0d655a1fe8dd384b37b070c8`, 22229 байт.
- Тести на VPS після деплою: `Ran 113 tests ... OK` (`PYTHONDONTWRITEBYTECODE=1`).
- Таймер на час заміни файлів зупинявся, потім запущено; наступні запуски 08:58/08:59 — `OK`, `Result=success`, помилок `[TARIFF WARN]`/`[ARCHIVE WARN]` немає.
- `daily_stats.jsonl` для 2026-12-24 доповнено через backfill: `tariff_kwh: {day_kwh: 6.3, night_kwh: 2.1}`; створено `daily_stats.jsonl.bak` (попередній вміст). `state.json` валідний, алерти 0, outbox 0, `monthly_grid.accumulated_kwh=75.2`.
- Read-only перевірка блоку на VPS (о 09:00, без тарифів): «Сьогодні (25.12): день 0.30 + ніч 1.50 = 1.80 кВт·год»; «За місяць (з 14.12 по 25.12, дані за 12 з 25 дн.): день 52.46 + ніч 27.54 = 80.00 кВт·год».

Тарифи (2026-12-25 09:04 EET, за даними користувача: день 07:00–23:00 — 4.32 грн/кВт·год, коеф. 1.0; ніч 23:00–07:00 — 2.16 грн/кВт·год, коеф. 0.5):
- Бекап `.env` на VPS: `/opt/foxess-agent/.env.bak-tariff-pre` (640 байт, права 600); локально: `<repo_dir>\.env.bak-tariff-pre`.
- У `/opt/foxess-agent/.env` і `<repo_dir>\.env` додано: `TARIFF_ENABLED=True`, `TARIFF_NIGHT_START=23:00`, `TARIFF_NIGHT_END=07:00`, `TARIFF_DAY_RATE=4.32`, `TARIFF_NIGHT_RATE=2.16` (тільки нові ключі, решта без змін; `.env` на VPS 754 байти, права 600). Перезапуск не потрібен: кожен запуск таймера перечитує `.env`.
- Перевірка: `agent.TARIFF_DAY_RATE=4.32`, `TARIFF_NIGHT_RATE=2.16`, вікно 23:00–07:00; на VPS і локально 113 тестів OK; запуск таймера 09:05:04 — `OK`, без `[TARIFF WARN]`/`[ARCHIVE WARN]`/Traceback; `daily_stats.jsonl` для 24.12 уже має `tariff_kwh` (6.3/2.1).
- Блок вартості прикладно (VPS, 09:05): «Сьогодні (25.12): день 0.30 + ніч 1.50 = 1.80 кВт·год; 4.54 грн (день 1.30, ніч 3.24)»; «За місяць (з 14.12 по 25.12, дані за 12 з 25 дн.): день 52.46 + ніч 27.54 = 80.00 кВт·год; 286.12 грн (день 226.63, ніч 59.49)»; «Тариф: день 4.32 грн/кВт·год, ніч 2.16 грн/кВт·год».
- `DAILY_REPORT_HOUR=21`: добовий звіт за 25.12 о 21:00 вперше вийде з блоком вартості в грн; тижневі/місячні дайджести — з рядком «З мережі за зонами» + вартість.

Відкат етапу 6:
```bash
cd /opt/foxess-agent
cp -p agent.py.bak-tariff-pre agent.py
cp -p daily_stats.jsonl.bak-tariff-pre daily_stats.jsonl
rm -f tests/test_tariff.py daily_stats.jsonl.bak
# PROJECT_NOTES.md за потреби: cp -p PROJECT_NOTES.md.bak-tariff-pre PROJECT_NOTES.md
```

## 7. Наступні кроки (узгоджений порядок)

### Етап 6 — двотарифний облік (виконано)
- [ВИКОНАНО] Оцінка споживання з мережі за денним/нічним тарифом: `tariff_kwh` в архіві, блок у добовому звіті, `tariff_summary` у контексті LLM, рядок у тижневих/місячних дайджестах, вартість у грн за `TARIFF_DAY_RATE`/`TARIFF_NIGHT_RATE`.
- [ВИКОНАНО] Тарифи вписано в `.env` (день 4.32, ніч 2.16, вікно 23:00–07:00), перевірено блок із вартістю на VPS.
- [ ] Побачити блок вартості в добовому звіті 25.12 о 21:00 (перевірити логи/Telegram).
- [ ] Після встановлення офіційного двотарифного лічильника — звірка оцінки з його показниками (за потреби додати ручне введення або фактичні регістри).

### Етап 5 — архів даних та дайджести
- [ВИКОНАНО, частина 1] Архів daily stats у JSONL (`daily_stats.jsonl`) + детерміновані тижневі/місячні дайджести (з `.env`-флагами `WEEKLY_DIGEST_ENABLED`/`MONTHLY_DIGEST_ENABLED`, дефолти вмикають).
- [ВИКОНАНО, частина 2] Backup для `daily_stats.jsonl` (`.bak` при переписанні/compaction) + `grid_lost_checks` у днях/дайджестах (рядок «Мережа»).

### Етап 2 — алерти, Telegram, LLM — ВИКОНАНО (див. розділ 6)

### Етап 3 — детерміновані розрахунки та промпти — ВИКОНАНО (див. розділ 6)
- [ВИКОНАНО, частина 1] Захист daily LLM-ланцюжка від таймаутів thinking-моделей і занадто довгого ретрай-інтервалу.
- [ВИКОНАНО, частина 2] Детермінований облік відключень у коді (`compute_history_outages`, `format_outage_summary_block`) і передача готових цифр у `outage_summary`; переписані daily/alert промпти.
- [ВИКОНАНО, частина 3] Read-only аудит Modbus-регістрів P100-6-H і виправлення мапінгу (`decode_modbus_metrics`, BMS `37609..37624`, налаштування `46609..46611`, статуси/тривоги `39063..39069`, АКБ `39237..39238`, EPS `39216..39217`, навантаження `39225..39226`, реактивна `39136..39137`).

### Етап 4 — надійність і структура
- [ВИКОНАНО, частина 1] Валідація/відновлення `state.json` (`state.json.bak`, атомарний запис, нормалізація типів), single-instance lock (`agent.lock`), logrotate для `agent.log`, власники файлів `<user>:<user>` і видалення застарілого `.env_bak`.
- [ ] Dry-run режим (`--dry-run` без змін `state.json`, історії та Telegram); `--test-tg` вже безпечний (не змінює стан).
- [ ] Cloud-конфіг все-або-нічого: часткові помилки API не мають оновлювати/стирати кеш налаштувань і генерувати diff-події.
- [ВИКОНАНО] Modularization: `agent.py` розбито на пакет `foxagent/` (18 модулів), `agent.py` — тонка точка входу; тести переведено на прямі імпорти з `foxagent.*` (див. розділ 10).
- [ВИКОНАНО] Декомпозиція `check_system()` у `foxagent/app.py` на етапи (телеметрія, cloud-конфіг, архів, оновлення стану, тариф/дайджести, сповіщення, daily LLM, Telegram outbox) з тестами `tests/test_check_system.py` (див. розділ 10, крок 13).
- [ ] Конфіг-валідація; прибрати хардкод лімітів/ємності/fallback SN у код (винести в `.env` з дефолтами).
- [ ] Автотести розширювати на кожен етап.
- [ ] Follow-up після аудиту регістрів: перевірити `pvPower` (`39118..39119`) вдень із PV, вирішити щодо `48000` у контексті LLM, перевірити `49203` (work mode) і sign `39237` під час активного заряду/розряду, подивитися добовий звіт 21:00.

## 8. Корисні команди

SSH із Windows (PowerShell):
```powershell
ssh -i "$env:USERPROFILE\.ssh\<SSH_KEY>" -o IdentitiesOnly=yes <user>@<VPS_IP>
```

Локальні тести:
```powershell
python -m unittest discover -s <repo_dir>\tests -p "test_*.py" -v
```

Тести на VPS:
```bash
cd /opt/foxess-agent
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v
```

Перевірка стану/логів на VPS:
```bash
tail -n 20 /opt/foxess-agent/agent.log
systemctl status foxess-agent.timer foxess-agent.service --no-pager
python3 - <<'PY'
import json
s = json.load(open('/opt/foxess-agent/state.json'))
print(s.get('monthly_grid'))
print(s.get('last_alerts'))
PY
```

Деплой `foxagent/` разом з `agent.py` (копіювати **весь каталог `foxagent/`**, а не лише `agent.py`; для тестів на VPS — також `tests/`):
```bash
# з Windows (спочатку прибрати старі staging-каталоги на VPS):
ssh -i "$env:USERPROFILE\.ssh\<SSH_KEY>" <user>@<VPS_IP> "cd /opt/foxess-agent && rm -rf foxagent.new tests.new"
scp -i "$env:USERPROFILE\.ssh\<SSH_KEY>" -r <repo_dir>\foxagent <user>@<VPS_IP>:/opt/foxess-agent/foxagent.new
scp -i "$env:USERPROFILE\.ssh\<SSH_KEY>" -r <repo_dir>\tests <user>@<VPS_IP>:/opt/foxess-agent/tests.new
scp -i "$env:USERPROFILE\.ssh\<SSH_KEY>" <repo_dir>\agent.py <user>@<VPS_IP>:/opt/foxess-agent/agent.py.new

# на VPS: атомарно підмінити пакет/тести/entrypoint і перевірити тестами
cd /opt/foxess-agent
rm -rf foxagent.old tests.old
mv foxagent foxagent.old
mv foxagent.new foxagent
mv tests tests.old
mv tests.new tests
mv -f agent.py.new agent.py
chmod 644 agent.py
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p "test_*.py"

# якщо тести не пройшли — відкат:
# rm -rf foxagent tests && mv foxagent.old foxagent && mv tests.old tests
# після успішного прогону:
rm -rf foxagent.old tests.old
```

Примітка: `.env`, `state.json`, `history.jsonl`, `daily_stats.jsonl`, `agent.log` лежать у корені `/opt/foxess-agent` і при заміні `foxagent/` не зачіпаються. `foxagent/config.py` визначає `BASE_DIR = Path(__file__).resolve().parent.parent`, тому шляхи залишаються правильними.

## 9. Важливі особливості коду (орієнтири)

Код розбито на пакет `foxagent/`; `agent.py` лише викликає `foxagent.cli.main()`. Нижче — орієнтири з прив'язкою до модулів.

- `foxagent/app.py: check_system()` — оркестратор одного запуску: telemetry → config → daily stats → monthly grid → outage → history → save_state → alerts/change outbox → save_state → daily LLM → flush_telegram_outbox → save_state → OK-лог. Етапи винесено в `_collect_telemetry()`, `_poll_cloud_config()`, `_prepare_daily_archive()`, `_update_runtime_state()`, `_calculate_tariff_summary()`, `_maybe_enqueue_digests()`, `_notify_alerts_and_changes()`, `_maybe_send_daily_report()`, `_flush_telegram_outbox()`, `_print_ok_summary()`.
- `foxagent/cli.py: main()`, `parse_args()` — CLI, lock, `--test-tg`, `--analyze`, `--force-cloud`, `--no-tg`, `--dry-run`, виклик `check_system()`, звільнення lock у `finally`.
- `foxagent/monthly_grid.py: update_monthly_grid()` — місячний лічильник (етап 1, захищений pending reset).
- `seed_monthly_grid_from_history()` — відновлення місячного обліку з `history.jsonl` (seed).
- `foxagent/daily.py: update_daily_stats()`, `counter_delta()` — денна статистика й архів `daily_stats.jsonl` (окремо, можливий аналогічний false-zero ризик у `start_counters`/`last_counters` — мати на увазі).
- `foxagent/outages.py: evaluate_grid_outage()` — детекція відключень/відновлення мережі; оновлює state/події/outbox без залежності від Telegram.
- `foxagent/outages.py: compute_history_outages()` — детермінований облік відключень із `history.jsonl` (вікно 24 год для daily, 2 год для alert); `format_outage_summary_block()` — готовий текстовий блок для Telegram.
- `foxagent/tariff.py` — двотарифний облік: `split_interval_tariff_seconds()`, `load_tariff_history_samples()`, `compute_tariff_split_from_samples()` (захист від false zero/скидання/стрибків), `compute_day_tariff_kwh()`, `backfill_archive_tariffs()`, `tariff_cost_fields()`, `build_tariff_summary()`, `format_tariff_summary_block()`; `tariff_kwh` у записах `daily_stats.jsonl`; `tariff_summary` у `build_snapshot_context()`; блок у добовому звіті та рядок «З мережі за зонами» в дайджестах. Тарифи/вікно: `TARIFF_*` у `.env` (дефолти: 23:00–07:00, без тарифів — лише кВт·год).
- `foxagent/alerts.py: make_alert()`, `normalize_alert()`, `diff_alerts()`, `unique_alerts()` — структуровані алерти (ID + severity) і дедуплікація.
- `foxagent/telegram.py: send_telegram_once()`, `send_telegram()` — транспорт Telegram; `enqueue_telegram()`, `flush_telegram_outbox()` — надійна черга з backoff/історією.
- `foxagent/llm.py: call_gemini_chain()`, `llm_call_deadline()`, `is_fast_gemini_model()`; `foxagent/reporting.py: should_generate_daily_report()` — ланцюжок моделей Gemini з дедлайнами, резервом часу для lite-fallback, загальний бюджет часу запуску і троттл добового звіту (5 хв).
- `foxagent/modbus.py: decode_modbus_metrics()`, `decode_p100_faults()` — декодування holding-регістрів P100-6-H (H3-SMART/EVO, протокол V1.05.04), включно з тривогами `39067..39069` і маскуванням Grid Lost; `read_modbus_telemetry()` — читання блоків і виклик декодера.
- `foxagent/reporting.py: build_snapshot_context()` — контекст для LLM/звіту (включно з `outage_summary`); `make_daily_prompt()`/`make_alert_prompt()` — промпти етапу 3; `foxagent/monthly_grid.py: format_grid_summary_block()` — блок місячного Grid у повідомленні.
- `foxagent/history.py: prune_history()` — щоденне очищення історії (не залежить від LLM/Telegram).
- `foxagent/state.py: load_state()`, `save_state()`, `_normalize_state()`, `_read_state_file()`; `foxagent/utils.py: atomic_write_text()` — стан: атомарний запис через `.tmp`, `state.json.bak` з попереднім валідним станом, відновлення з `.bak` при пошкодженому JSON, нормалізація типів/legacy-алертів.
- `foxagent/state.py: acquire_instance_lock()`, `release_instance_lock()` — single-instance lock (`agent.lock`: `fcntl.flock` на Linux, `msvcrt.locking` на Windows), використовується в `foxagent/cli.py: main()`.
- `/etc/logrotate.d/foxess-agent` — ротація `agent.log` (weekly, rotate 8, maxsize 10M, compress/delaycompress, su <user> <user>, create 0644 <user> <user>).
- `/var/backups/foxess-agent/` — повні знімки сервера для відкату.

## 10. Рефакторинг на модулі (2026-12-28)

Мета: розбити монолітний `agent.py` на пакет `foxagent/` без зміни поведінки.
Кожен крок — окремий коміт із записом у цьому журналі; після кожного кроку
`python -m unittest discover -s tests -p "test_*.py"` має проходити повністю
(кроки 1–12 — 113 тестів OK; після кроку 13 — 136 тестів OK).

### Крок 1 — фундамент: `config`, `constants`, `utils` (2026-12-28)
- Створено пакет `foxagent/` (`foxagent/__init__.py`).
- `foxagent/config.py` — шляхи від кореня проєкту (`Path(__file__).resolve().parent.parent`), `load_dotenv`, `env_bool/env_int/env_float`, `parse_model_chain`, усі налаштування з `.env` (Fox, Modbus, Telegram, Gemini, звіти, таймаути, тарифи). Конфіг читається при імпорті один раз; інші модулі звертаються через `config.NAME`.
- `foxagent/constants.py` — `BATTERY_CAPACITY_KWH`, `LIMITS`, `COUNTER_KEYS`, `INVERTER_TODAY_KEYS`, `MONTHS_UK`.
- `foxagent/utils.py` — `parse_hhmm_minutes`, `fmt_hhmm`, `to_float`, `is_enabled`, `fmt_hm`, `format_duration_minutes`, `update_min`, `update_max`, `atomic_write_text`.
- У `agent.py` прибрано ці визначення; решта коду звертається до налаштувань як `config.NAME`. Тести патчать `foxagent.config.*` замість `agent.*` для конфігураційних констант.
- Тести: 113 OK.
- Коміт: `refactor: extract config, constants and utils`.

### Крок 2 — інтеграції: `foxcloud`, `modbus`, `telegram`, `llm` (2026-12-28)
- `foxagent/foxcloud.py` — клієнт FoxCloud API (`fox_headers`, `fox_get`, `fox_post`), парсери realtime/Scheduler V3/SoC/ForceCharge, `fmt_force_charge`, diff-функції змін налаштувань.
- `foxagent/modbus.py` — карти fault-бітів, `decode_fox_faults`, `decode_p100_faults`, `s16/u32/s32`, читання блоків Modbus, `decode_modbus_metrics`, `read_modbus_telemetry`.
- `foxagent/telegram.py` — `send_telegram_once`, `send_telegram`, outbox (`enqueue_telegram`, `flush_telegram_outbox`) і допоміжні функції.
- `foxagent/llm.py` — `call_gemini`, `call_gemini_chain`, `llm_call_deadline`, `is_fast_gemini_model`.
- `agent.py` імпортує ці функції з пакета (реекспорт для сумісності тестів); тести патчать `foxagent.llm.call_gemini` і `foxagent.telegram.send_telegram_once` замість `agent.*`.
- Тести: 113 OK.
- Коміт: `refactor: extract external integrations into modules`.

### Крок 3 — алерти: `alerts.py` (2026-12-28)
- `foxagent/alerts.py` — `ALERT_SEVERITIES`, `SEVERITY_LABELS`, `alert_key`, `make_alert`, `normalize_alert`, `alert_signature`, `unique_alerts`, `diff_alerts`, `format_alert_line`, `audit_scheduler_v3`.
- `agent.py` імпортує ці функції з `foxagent.alerts` (реекспорт для сумісності тестів).
- Тести: 113 OK.
- Коміт: `refactor: extract alerts module`.

### Крок 4 — відключення мережі: `outages.py` (2026-12-28)
- `foxagent/outages.py` — `is_grid_absent`, `evaluate_grid_outage`, `compute_history_outages`, `compute_day_outages`, `format_outage_summary_block`, `_history_datetime`, `_duration_minutes_from_seconds`.
- Оцінка відключень використовує `telegram.enqueue_telegram`, константи та `format_duration_minutes`; залежності від інших доменних модулів немає.
- Тести: 113 OK.
- Коміт: `refactor: extract grid outage module`.

### Крок 5 — двотарифний облік: `tariff.py` (2026-12-28)
- `foxagent/tariff.py` — усі тарифні функції: `_tariff_naive`, `_night_intervals_for_day`, `is_night_tariff_time`, `split_interval_tariff_seconds`, `load_tariff_history_samples`, `compute_tariff_split_from_samples`, `compute_tariff_split`, `compute_day_tariff_kwh`, `_valid_tariff_kwh`, `backfill_archive_tariffs`, `tariff_cost_fields`, `build_tariff_summary`, `_format_tariff_kwh_part`, `_short_dm`, `format_tariff_summary_block`.
- Налаштування тарифів читаються з `foxagent.config`; історія — з `config.HISTORY_FILE`.
- Тести: 113 OK.
- Коміт: `refactor: extract tariff module`.

### Крок 6 — стан і lock: `state.py` (2026-12-28)
- `foxagent/state.py` — `state_backup_path`, `_read_state_file`, `_normalize_state`, `load_state`, `save_state`, `acquire_instance_lock`, `release_instance_lock`.
- Запис стану використовує `utils.atomic_write_text`; нормалізація алертів — `alerts.normalize_alert`; шляхи — `config.STATE_FILE`, `config.LOCK_FILE`.
- Тести: 113 OK.
- Коміт: `refactor: extract state module`.

### Крок 7 — денна статистика й архів: `daily.py` (2026-12-28)
- `foxagent/daily.py` — `update_daily_stats`, `counter_delta`, `_normalize_archive_day`, `_serialize_archive_days`, `_backup_archive_file`, `load_daily_archive`, `append_daily_archive_record`, `build_day_record`, `finalize_stale_daily_archive`.
- Залежності: `alerts` (diff/unique), `outages` (is_grid_absent/compute_day_outages), `tariff` (compute_day_tariff_kwh), `utils.atomic_write_text`.
- Тести: 113 OK.
- Коміт: `refactor: extract daily stats and archive module`.

### Крок 8 — історія телеметрії: `history.py` (2026-12-28)
- `foxagent/history.py` — `append_history_sample`, `load_history_window`, `prune_history`.
- Читання/запис `config.HISTORY_FILE`, `HISTORY_KEEP_DAYS`; `load_history_window` використовує `daily.counter_delta`.
- Тести: 113 OK.
- Коміт: `refactor: extract history module`.

### Крок 9 — місячний лічильник Grid: `monthly_grid.py` (2026-12-28)
- `foxagent/monthly_grid.py` — `MONTHLY_RESET_CONFIRM_READS`, `is_last_day_of_month`, `pending_reset_base`, `make_pending_monthly_reset`, `seed_monthly_grid_from_history`, `update_monthly_grid`, `get_monthly_grid_summary`, `format_grid_summary_block`.
- Захист від хибного скидання та seed з історії збережено без змін; залежності — `config`, `constants`, `daily.counter_delta`, `utils`.
- Тести: 113 OK.
- Коміт: `refactor: extract monthly grid module`.

### Крок 10 — тижневі/місячні дайджести: `digests.py` (2026-12-28)
- `foxagent/digests.py` — `aggregate_archive_days`, періоди/ключі тижня й місяця, `should_send_*`, `_format_digest_text`, `build_weekly_digest`, `build_monthly_digest`, `maybe_enqueue_digests`, `_combine_date_at_hour`, `_fmt_kwh_value`.
- Залежності: `tariff` (`tariff_cost_fields`, `_valid_tariff_kwh`), `telegram.enqueue_telegram`, `constants.MONTHS_UK`, `utils`.
- Тести: 113 OK.
- Коміт: `refactor: extract digest module`.

### Крок 11 — контекст і промпти: `reporting.py` (2026-12-28)
- `foxagent/reporting.py` — `build_snapshot_context`, `format_prompt_data`, `make_daily_prompt`, `make_alert_prompt`, `should_generate_daily_report`.
- Контекст збирає історію, відключення, тариф, місячний Grid і денний архів; залежності — `history`, `outages`, `tariff`, `monthly_grid`, `daily`.
- Тести: 113 OK.
- Коміт: `refactor: extract reporting context module`.

### Крок 12 — застосунок, CLI і тонкий `agent.py` (2026-12-28)
- `foxagent/app.py` — `check_system()` перенесено з `agent.py`; внутрішні виклики переведено на модульні (`alerts_mod`, `state_mod`, `daily`, `history`, `foxcloud`, `modbus`, `telegram`, `llm`, ...), локальні змінні `state`/`alerts` не конфліктують із модулями. Логіка звірена AST-порівнянням зі старою версією: єдина відмінність — `_atomic_write_text` → `utils.atomic_write_text` (той самий об'єкт).
- `foxagent/cli.py` — `parse_args()` і `main()`: lock, `--test-tg`, виклик `app.check_system()`, звільнення lock у `finally`.
- `agent.py` — тонка точка входу (6 рядків): `from foxagent.cli import main` і `if __name__ == "__main__": main()`.
- Тести переведено з `import agent` на прямі імпорти з `foxagent.*`; патчі таргетять модулі-власники (`foxagent.state`, `foxagent.modbus`, `foxagent.daily`, `foxagent.telegram`, `foxagent.app`, `foxagent.cli`, `foxagent.llm`); у `tests/test_alerts_outbox.py` додано `import time`.
- Тести: 113 OK.
- Коміт: `refactor: split app into package and make agent.py thin entrypoint`.

### Крок 13 — декомпозиція `check_system()` у `foxagent/app.py` (2026-12-28)
- Виділено етапи: `_collect_telemetry` (Modbus → FoxCloud fallback, алерти за метриками), `_poll_cloud_config` (Scheduler flag, Scheduler V3 audit, SoC, ForceCharge, cached-режим), `_prepare_daily_archive` (finalize/append/backfill), `_update_runtime_state` (daily stats, monthly grid, outage, diff алертів, історія, prune), `_calculate_tariff_summary`, `_maybe_enqueue_digests`, `_notify_alerts_and_changes` (CHANGE/ALERT/RECOVERY, LLM-аналіз алертів), `_maybe_send_daily_report`, `_flush_telegram_outbox`, `_print_ok_summary`.
- `check_system()` тепер лише оркеструє ці функції в тому самому порядку; `time.sleep(0.5)` між cloud-запитами, тексти повідомлень, схеми `state.json`/`history.jsonl`/`daily_stats.jsonl` і поведінка `--dry-run`/`--analyze` не змінювалися.
- Еквівалентність перевірено порівнянням зі старою версією з `HEAD` на 11 сценаріях (mocked): stdout, збережений стан, порядок викликів і винятки збігаються.
- Додано `tests/test_check_system.py` — 23 тести етапів і оркестрації `check_system()`.
- Тести: 136 OK.
- Коміт: `refactor: decompose check_system into stage helpers`.

### Крок 14 — документація: README англійською та українською (2026-12-28)
- Додано `README.md` (англійською, основна сторінка GitHub) і `README.uk.md` (українською) з перемикачем мови на початку.
- Зміст: огляд, можливості, структура пакета `foxagent/`, вимоги, таблиці всіх змінних `.env` з дефолтами й прикладом `.env` (без реальних секретів/серійників/адрес VPS), прапорці CLI, порядок етапів `check_system()`, таблиця алертів і порогів, робочі файли, запуск тестів (136), приклад systemd service/timer, безпека.
- Прибрано старі бекапи: локально 19 файлів `*.bak*`; на VPS — усі ручні `*.bak*` (код, нотатки, тести, старі `state.json.bak-*`, `tests.bak-refactor-pre`), залишено робочі `state.json.bak` і `daily_stats.jsonl.bak`, які використовує код.
- Тести: 136 OK (код не змінювався).
- Коміт: `docs: add English and Ukrainian README`.

### Крок 15 — реліз v1.0.0 і уточнення моделі (2026-12-28)
- У README (EN/UK), `--help` (`foxagent/cli.py`) і нотатках явно зазначено, що агент створено саме для Fox ESS серії Avocado P100-6-H, а не як універсальний засіб для всіх Fox ESS (карта Modbus-регістрів, декодер і ліміти — під цю модель).
- Створено перший GitHub-реліз `v1.0.0` з описом можливостей і складу релізу.
- Тести: 136 OK.
- Коміт: `docs: specify Avocado P100-6-H model and prepare v1.0.0 release`.

### Крок 16 — очищення публічного репозиторію від приватних даних (2026-12-28)
- `foxagent/config.py`: прибрано вбудовані fallback-значення `FOX_DEVICE_SN` і `MODBUS_HOST` — тепер вони читаються лише з `.env` (дефолт порожній). На VPS і локально `MODBUS_HOST` додано в `.env` (`.env` не в репозиторії), `FOX_DEVICE_SN` там уже був.
- `PROJECT_NOTES.md`, README і вся історія git: IP VPS, hostname, SSH-користувача/шлях до ключа, локальні шляхи й fallback-серійник/IP замінено на плейсхолдери (`<VPS_IP>`, `<VPS_HOSTNAME>`, `<user>`, `<SSH_KEY>`, `<DEVICE_SN>`, `<MODBUS_HOST>`, `<repo_dir>`).
- Історію переписано через `git filter-repo`; тег `v1.0.0` і GitHub-реліз перестворено на новому коміті, гілку `main` оновлено force-push.
- Тести: 136 OK локально і на VPS; на VPS задеплоєно оновлені `foxagent/` і документацію, контрольний запуск сервісу — `OK`.
