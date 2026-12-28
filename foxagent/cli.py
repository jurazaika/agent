import argparse
import datetime
import sys

from . import app, config, state, telegram


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Fox ESS Avocado P100-6-H monitoring agent (Modbus TCP + Cloud)"
    )
    p.add_argument("--test-tg", action="store_true", help="Надіслати тестове повідомлення в Telegram")
    p.add_argument("--analyze", action="store_true", help="Примусово виконати LLM-аналіз зараз")
    p.add_argument("--force-cloud", action="store_true", help="Примусово опитати налаштування FoxCloud")
    p.add_argument("--no-tg", action="store_true", help="Не слати в Telegram, лише виводити в консоль")
    p.add_argument("--dry-run", action="store_true", help="Виконати перевірку без збереження стану та відправки повідомлень")
    return p.parse_args()


def main() -> None:
    args = parse_args()
    if args.test_tg:
        ok = telegram.send_telegram(
            f"Тест FoxEssAgent ({config.DEVICE_SN}): Telegram-сповіщення працюють.",
            label="TEST",
            allow_tg=not args.no_tg,
        )
        sys.exit(0 if ok else 1)
    lock_fh = state.acquire_instance_lock()
    if lock_fh is None:
        ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        print(f"[SKIP {ts}] інший екземпляр агента вже працює ({config.LOCK_FILE.name}) — запуск пропущено")
        return
    try:
        app.check_system(
            force_analyze=args.analyze,
            allow_tg=not args.no_tg,
            force_cloud=args.force_cloud,
            dry_run=getattr(args, "dry_run", False),
        )
    finally:
        state.release_instance_lock(lock_fh)
