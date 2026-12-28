# Fox ESS Avocado P100-6-H — агент моніторингу

[English](README.md) | **Українська**

Агент моніторингу та сповіщень, створений спеціально для гібридного інвертора **Fox ESS серії Avocado P100-6-H** (6 кВт) з акумуляторною батареєю 10.24 кВт·год. Це не універсальний інструмент для всіх Fox ESS: Modbus-декодер, карта регістрів, алерти й ліміти розраховані саме на Avocado P100-6-H. Агент збирає телеметрію в реальному часі через Modbus TCP (з резервним переходом на FoxCloud API), веде облік енергії, відключень мережі й двотарифних витрат, надсилає алерти в Telegram і формує добові, тижневі та місячні звіти з опційним аналізом Gemini (LLM).

> **Область застосування:** карта регістрів, декодер і пороги розраховані на Fox ESS Avocado P100-6-H (протокол Modbus V1.05.04). Інші моделі Fox ESS можуть використовувати інші Modbus-регістри й не підтримуються «з коробки».

> Повідомлення й звіти для користувача в Telegram — українською. Технічна документація доступна [англійською](README.md) та українською (цей файл).

## Можливості

- **Телеметрія** — читання регістрів інвертора через Modbus TCP за картою Avocado P100-6-H із автоматичним переходом на FoxCloud real-time API у разі помилки.
- **Порогові алерти** — помилки інвертора, високий імпорт з мережі, низький SoC батареї, температура батареї/інвертора, аномальна напруга мережі, застаріла хмарна телеметрія та недоступність джерел телеметрії.
- **Відстеження конфігурації FoxCloud** — опитування прапорця Scheduler, Scheduler V3, налаштувань SoC батареї та розкладу ForceCharge; сповіщення про зміни й аудит Scheduler V3 на небезпечні налаштування.
- **Надійна доставка в Telegram** — постійна черга outbox із повторами/backoff, дедуплікацією та історією надісланих повідомлень, тож збій Telegram не призводить до втрати алертів.
- **Денна статистика й архів** — денна статистика в пам'яті та збереження в JSONL-архів (`daily_stats.jsonl`); автоматична фіналізація завершених днів.
- **Звіти** — детерміновані тижневі й місячні дайджести та щоденний звіт за розкладом з опційним аналізом Gemini. Запити до Gemini використовують ланцюжок резервних моделей і жорсткі ліміти часу на запуск.
- **Відключення мережі** — детермінований облік відключень на основі історії телеметрії та прапорців втрати мережі.
- **Двотарифна оцінка** — оцінка розподілу споживання з мережі між денною та нічною зонами за сукупним лічильником інвертора, з опційним розрахунком вартості.
- **Історія** — вибірки телеметрії в `history.jsonl` з автоматичним очищенням (14 днів).
- **Надійна робота зі станом** — атомарний запис через тимчасовий файл, автоматичне відновлення з `state.json.bak` і lock одного екземпляра (`agent.lock`).
- **Режим dry-run** — повна перевірка без запису стану/історії/архіву та без надсилання повідомлень у Telegram.

## Структура проєкту

```
agent.py              тонка точка входу CLI (from foxagent.cli import main)
foxagent/
  app.py              оркестратор check_system() і допоміжні етапи
  cli.py              аргументи CLI, lock екземпляра, main()
  config.py           читання .env, шляхи й налаштування
  constants.py        пороги алертів, ємність АКБ, ключі лічильників
  utils.py            дрібні спільні хелпери (атомарний запис, парсинг тощо)
  foxcloud.py         клієнт FoxCloud API, розбір відповідей і diff конфігурації
  modbus.py           клієнт Modbus TCP і декодер регістрів P100-6-H
  alerts.py           структуровані алерти, дедуплікація, аудит Scheduler V3
  outages.py          детекція відключень мережі й детерміновані підсумки
  tariff.py           двотарифна оцінка та backfill
  state.py            читання/запис state.json, відновлення з .bak, lock
  daily.py            денна статистика й архів daily_stats.jsonl
  history.py          історія телеметрії та очищення
  monthly_grid.py     місячний лічильник імпорту з мережі
  digests.py          тижневі й місячні дайджести
  reporting.py        контекст звітів і промпти для LLM
  telegram.py         транспорт Telegram API й черга outbox
  llm.py              ланцюжок моделей Gemini з дедлайнами
tests/                набір тестів unittest (136 тестів)
PROJECT_NOTES.md      детальний журнал розробки (українською)
```

`agent.py` навмисно є лише точкою входу: уся логіка — у пакеті `foxagent/`. Під час деплою копіюйте **весь каталог `foxagent/`** разом з `agent.py`.

## Вимоги

- Інвертор **Fox ESS серії Avocado P100-6-H** (6 кВт, АКБ 10.24 кВт·год)
- Python 3.10+ (у продакшні — Python 3.14)
- [`requests`](https://pypi.org/project/requests/) — єдина стороння залежність
- Мережевий доступ до інвертора через Modbus TCP (опційно; можна вимкнути через `MODBUS_ENABLED=false`)
- API-ключ FoxCloud
- Токен Telegram-бота й chat ID (для сповіщень)
- API-ключ Gemini (опційно; без нього LLM-аналіз і щоденний звіт пропускаються)

```bash
python -m venv .venv
# Linux/macOS: source .venv/bin/activate
# Windows:     .venv\Scripts\activate
pip install requests
```

## Конфігурація

Усі налаштування читаються з `.env` у корені проєкту (`foxagent/config.py`); уже задані змінні оточення мають пріоритет. `.env` додано до `.gitignore`, його права мають бути обмеженими (`chmod 600`). Ніколи не комітьте секрети.

### Основне

| Змінна | За замовчуванням | Опис |
| --- | --- | --- |
| `FOX_API_KEY` | — | **Обов'язково.** API-ключ FoxCloud. Без нього агент завершується з помилкою. |
| `FOX_DEVICE_SN` | вбудований fallback | Серійний номер інвертора. Явно задайте в `.env`. |

### Телеметрія

| Змінна | За замовчуванням | Опис |
| --- | --- | --- |
| `MODBUS_ENABLED` | `true` | Спочатку Modbus TCP; `false` — лише FoxCloud. |
| `MODBUS_HOST` | вбудований fallback | IP-адреса інвертора для Modbus. Явно задайте в `.env`. |
| `MODBUS_PORT` | `502` | Порт Modbus TCP. |
| `MODBUS_UNIT_ID` | `247` | Unit ID Modbus. |
| `CLOUD_CONFIG_INTERVAL_MIN` | `20` | Як часто (у хвилинах) опитувати конфігурацію FoxCloud. |
| `HISTORY_SAMPLE_INTERVAL_MIN` | `5` | Мінімальний інтервал (у хвилинах) між вибірками в `history.jsonl`. |

### Telegram

| Змінна | За замовчуванням | Опис |
| --- | --- | --- |
| `TG_BOT_TOKEN` | — | Токен Telegram-бота. |
| `TG_CHAT_ID` | — | ID цільового чату Telegram. |
| `TG_OUTBOX_MAX_ITEMS` | `50` | Максимум елементів у черзі outbox. |
| `TG_OUTBOX_MAX_AGE_HOURS` | `48` | Елементи outbox старші за цей вік відкидаються. |
| `TG_SENT_HISTORY_MAX` | `100` | Кількість ключів дедуплікації в історії надісланих. |

### LLM і звіти

| Змінна | За замовчуванням | Опис |
| --- | --- | --- |
| `GEMINI_API_KEY` | — | API-ключ Gemini (опційно). |
| `GEMINI_MODEL` | `gemini-3.5-flash-lite` | Модель за замовчуванням для алертів і щоденного звіту. |
| `GEMINI_ALERT_MODEL` | `GEMINI_MODEL` | Ланцюжок резервних моделей через кому для аналізу алертів. |
| `GEMINI_DAILY_MODEL` | `GEMINI_MODEL` | Ланцюжок резервних моделей через кому для щоденного звіту. |
| `LLM_ON_ALERT` | `true` | Додавати LLM-пояснення до нових алертів. |
| `DAILY_REPORT_HOUR` | `21` | Локальна година, коли стає доступним щоденний звіт. |
| `DAILY_RETRY_MIN` | `5` | Мінімальний інтервал (хвилин) між спробами щоденного звіту. |
| `WEEKLY_DIGEST_ENABLED` | `true` | Увімкнути тижневий дайджест (останній завершений пн–нд, надсилається в понеділок після години звіту). |
| `WEEKLY_REPORT_HOUR` | `9` | Локальна година, після якої надсилається тижневий дайджест. |
| `MONTHLY_DIGEST_ENABLED` | `true` | Увімкнути місячний дайджест (попередній календарний місяць, надсилається 1-го числа після години звіту). |
| `MONTHLY_REPORT_HOUR` | `9` | Локальна година, після якої надсилається місячний дайджест. |

Ліміти часу й таймаути Gemini — константи в `foxagent/config.py`: `LLM_TOTAL_BUDGET_SEC=45`, `ALERT_LLM_DEADLINE_SEC=15`, `DAILY_LLM_DEADLINE_SEC=35`, `GEMINI_DAILY_FAST_TIMEOUT_SEC=15`, `GEMINI_DAILY_SLOW_TIMEOUT_SEC=30`, `GEMINI_FAST_FALLBACK_RESERVE_SEC=15`.

### Тарифи

| Змінна | За замовчуванням | Опис |
| --- | --- | --- |
| `TARIFF_ENABLED` | `true` | Увімкнути тарифну оцінку у звітах і дайджестах. |
| `TARIFF_NIGHT_START` | `23:00` | Початок нічного вікна (локальний час, `HH:MM`). |
| `TARIFF_NIGHT_END` | `07:00` | Кінець нічного вікна (`HH:MM`, може перетинати північ). |
| `TARIFF_DAY_RATE` | не задано | Денна ціна за кВт·год. Якщо хоч один тариф не задано, показуються лише кВт·год. |
| `TARIFF_NIGHT_RATE` | не задано | Нічна ціна за кВт·год. |
| `TARIFF_CURRENCY` | `грн` | Позначка валюти. |
| `TARIFF_MAX_POWER_KW` | `20.0` | Запобіжник проти стрибків лічильника (кВт). |

### Приклад `.env`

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

## Використання

Агент розрахований на запуск раз на хвилину (наприклад, через systemd timer). Кожен запуск виконує один повний цикл перевірки й завершується.

```bash
python agent.py
```

| Прапорець | Опис |
| --- | --- |
| `--dry-run` | Повна перевірка без запису стану/історії/архіву й без надсилання повідомлень у Telegram. |
| `--no-tg` | Не надсилати в Telegram, лише виводити в консоль. |
| `--force-cloud` | Опитати конфігурацію FoxCloud негайно, ігноруючи інтервал кешу. |
| `--analyze` | Примусово виконати LLM-аналіз зараз, навіть якщо щоденний звіт ще не на часі. |
| `--test-tg` | Надіслати тестове повідомлення в Telegram і вийти (не змінює стан; враховує `--no-tg`). |

Приклади:

```bash
python agent.py --dry-run
python agent.py --test-tg
python agent.py --analyze --no-tg
python agent.py --force-cloud
```

## Як працює запуск

`check_system()` у `foxagent/app.py` керує такими етапами:

1. **Телеметрія** — читання через Modbus TCP; у разі помилки Modbus — резервний перехід на FoxCloud real-time API. Обчислюються алерти за метриками; при збої Modbus друкується попередження.
2. **Конфігурація FoxCloud** — опитується кожні `CLOUD_CONFIG_INTERVAL_MIN` хвилин (або коли телеметрія отримана з хмари / задано `--force-cloud`): прапорець Scheduler, Scheduler V3 (з аудитом), налаштування SoC батареї й розклад ForceCharge. Зміни формують сповіщення; між опитуваннями використовуються кешовані значення.
3. **Денний архів** — фіналізація застарілих днів, backfill тарифів, додавання нових записів і перезапис `daily_stats.jsonl` (у `--dry-run` не виконується). Помилки архіву не є фатальними.
4. **Стан виконання** — оновлення денної статистики, місячного лічильника Grid, обліку відключень, diff алертів, додавання вибірки історії, очищення старої історії.
5. **Тариф і дайджести** — формування двотарифного підсумку й постановка тижневого/місячного дайджесту в чергу, коли настав час.
6. **Збереження стану** — фіксація прогресу перед надсиланням сповіщень.
7. **Сповіщення** — постановка в чергу змін конфігурації, нових алертів (опційно з аналізом Gemini) та повідомлення про відновлення, коли всі алерти зникли. Усе проходить через Telegram outbox.
8. **Щоденний звіт** — коли настав час (або з `--analyze`), формується контекст звіту, запитується аналіз Gemini і звіт ставиться в чергу; повтори обмежуються `DAILY_RETRY_MIN`.
9. **Збереження стану, відправка outbox, збереження стану** — доставка повідомлень Telegram (у `--dry-run` не виконується).
10. **Рядок підсумку** — друк рядка `OK [...]`, якщо немає алертів і змін.

Lock одного екземпляра (`agent.lock`) запобігає перекриттю запусків; другий екземпляр одразу завершується з повідомленням `[SKIP ...]`. У режимі `--dry-run` стан, історія й архів не записуються, а Telegram не викликається.

## Алерти

Пороги визначені в `foxagent/constants.py` (`LIMITS`):

| Алерт | Умова | Важливість |
| --- | --- | --- |
| `inverter.fault` | `currentFaultCount != 0` або непорожній `currentFault` | critical |
| `grid.high_import` | потужність споживання з мережі > 5.0 кВт | critical |
| `battery.low_soc` | SoC < 25% | warning |
| `battery.high_temp` | температура батареї > 45 °C | critical |
| `inverter.high_temp` | температура інвертора > 65 °C | critical |
| `grid.voltage_abnormal` | напруга мережі < 200 В або > 248 В (мережа присутня) | warning |
| `telemetry.stale_cloud` | хмарна телеметрія старша за 30 хвилин | warning |
| `telemetry.modbus_cloud_unreachable` | недоступні і Modbus, і FoxCloud | critical |
| `telemetry.cloud_network_error` / `api.real_query` | помилка джерела хмарної телеметрії | critical |
| `cloud.*` | помилка API конфігурації FoxCloud (Scheduler flag/V3, SoC батареї, ForceCharge); кешовані значення зберігаються | warning |
| `scheduler_v3.*` | заборонений work mode, export limit > 0 Вт, import limit > 5000 Вт або fdPwr > 5000 Вт | critical |

Тексти алертів і звітів Telegram формуються українською.

## Файли даних

Усі робочі файли лежать у корені проєкту поруч з `agent.py` і додані до `.gitignore`:

| Файл | Призначення |
| --- | --- |
| `.env` | Секрети й налаштування (права `600`). |
| `state.json` | Поточний стан агента; атомарний запис через тимчасовий файл. |
| `state.json.bak` | Попередній валідний стан для автоматичного відновлення, якщо `state.json` пошкоджено. Не видаляти. |
| `history.jsonl` | Вибірки телеметрії; очищаються через 14 днів. |
| `daily_stats.jsonl` | Архів завершених днів (JSONL). Перед перезаписом створюється `daily_stats.jsonl.bak`. |
| `agent.log` | Робочий лог (коли stdout/stderr перенаправлені туди сервісом). |
| `agent.lock` | Файл lock одного екземпляра (PID запущеного процесу). |

## Тестування

```bash
python -m unittest discover -s tests -p "test_*.py" -v
```

Набір містить **136 тестів** і не потребує мережі, справжніх облікових даних чи реального інвертора — зовнішні виклики замокані.

| Файл тестів | Що покриває |
| --- | --- |
| `tests/test_check_system.py` | Етапи `check_system()`: телеметрія, cloud-конфіг, архів, стан, сповіщення, щоденний звіт, outbox, оркестрація |
| `tests/test_dry_run.py` | Поведінка `check_system()` у dry-run |
| `tests/test_modbus_decode.py` | Декодування Modbus-регістрів P100-6-H |
| `tests/test_monthly_grid.py` | Місячний лічильник Grid і захист від хибного скидання |
| `tests/test_alerts_outbox.py` | Алерти, Telegram outbox, дедлайни LLM, очищення |
| `tests/test_outage_summary.py` | Детермінований облік відключень і контекст звітів |
| `tests/test_daily_archive.py` | Денний архів (JSONL), фіналізація, clipping відключень, тижневі/місячні дайджести |
| `tests/test_tariff.py` | Двотарифний розподіл, захист від скидань, вартість, backfill архіву, рядки дайджестів |
| `tests/test_state_lock.py` | Валідація/відновлення `state.json` і lock одного екземпляра |

## Деплой

Типовий деплой на Linux — systemd oneshot-сервіс, який запускає timer щохвилини.

1. Скопіюйте `agent.py` і **весь каталог `foxagent/`** у робочий каталог (наприклад, `/opt/foxess-agent`). Копіювання лише `agent.py` недостатньо.
2. Створіть `.env` у цьому каталозі з правами `chmod 600` і заповніть налаштування. Робочі файли (`state.json`, `history.jsonl`, `daily_stats.jsonl`, `agent.log`) тримайте в тому самому каталозі — усі шляхи обчислюються відносно батьківського каталогу пакета `foxagent/`.
3. Додайте systemd-юніти та увімкніть timer:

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

Агент робить лише вихідні з'єднання (HTTPS до FoxCloud, Telegram і Gemini API; Modbus TCP до інвертора в локальній мережі), тому вхідні порти відкривати не потрібно. Для `agent.log` варто налаштувати ротацію (наприклад, через `logrotate`).

## Безпека

- Тримайте `.env` приватним (`chmod 600`) і ніколи не комітьте його. `.gitignore` репозиторію виключає секрети, робочі дані, логи й бекапи.
- Файли стану містять робочі дані й не призначені для публікації.
- Потрібні лише перелічені вище залежності; жодних даних не надсилається третім сторонам, крім налаштованих API FoxCloud, Telegram і Gemini.

## Документація

- [`PROJECT_NOTES.md`](PROJECT_NOTES.md) — детальний журнал розробки українською: історія змін, рішення, нотатки деплою та кроки рефакторингу.
- [`README.md`](README.md) — англійська версія цього README.
