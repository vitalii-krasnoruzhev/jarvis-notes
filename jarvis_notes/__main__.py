"""Commands: setup | run | install | uninstall | say TEXT | status"""
import signal
import sys
import threading
import uuid

from . import service
from .config import Config, ask_telegram_token, telegram_token
from .core import Core
from .journal import Journal
from .model import Model
from .server import make_server
from .telegram import Bot, TelegramChannel, TelegramError


def build(config: Config) -> Core:
    from .vault import Vault
    return Core(Journal(config.database), Vault(config.vault, config["sections"]),
                Model(config["model_url"], config["model"]), config["sections"])


def setup(config: Config) -> int:
    print("Вставь токен бота из @BotFather (/mybots → бот → API Token). Символов не видно, спросит дважды.")
    if not ask_telegram_token():
        print("Токен не сохранён.")
        return 1
    try:
        name = Bot(telegram_token() or "").call("getMe")["username"]
    except TelegramError as exc:
        print(f"Telegram не принял токен ({exc}). Запусти setup ещё раз.")
        return 1
    print(f"Бот подключён: https://t.me/{name}")
    if config["owner_id"] is None:
        print(f"Запусти сервис и отправь в ветку для заметок (или боту лично): /notes {config.pairing_code()}")
    return 0


def keep_mirroring(channel, stop):
    while not stop.wait(2):
        try:
            channel.mirror()
        except TelegramError:
            stop.wait(20)
        except Exception as exc:
            print(f"mirror: {type(exc).__name__}", flush=True)
            stop.wait(60)


def run(config: Config) -> int:
    core, stop = build(config), threading.Event()
    for name in (signal.SIGINT, signal.SIGTERM):
        signal.signal(name, lambda *_: stop.set())
    try:
        server = make_server(core, config["port"], config.http_token())
    except OSError:
        print("Порт занят: похоже, Jarvis Notes уже запущен.")
        return 1
    threading.Thread(target=server.serve_forever, daemon=True).start()
    token = telegram_token()
    channel = TelegramChannel(core, config, Bot(token)) if token else None
    if channel:
        threading.Thread(target=channel.run, args=(stop,), daemon=True).start()
    print(f"Jarvis Notes: хранилище {config.vault}; Telegram {'включён' if channel else 'не настроен'}", flush=True)
    if channel:
        threading.Thread(target=keep_mirroring, args=(channel, stop), daemon=True).start()
    while not stop.is_set():
        try:
            for row, text in core.catch_up():
                if channel and row["source"] == "telegram":
                    channel.report(row, text)
        except Exception as exc:  # keep the service alive; the journal still holds the message
            print(f"catch up: {type(exc).__name__}", flush=True)
        stop.wait(60)
    server.shutdown()
    return 0


def main(argv) -> int:
    config = Config()
    command = argv[0] if argv else "status"
    if command == "setup":
        return setup(config)
    if command == "run":
        return run(config)
    if command == "install":
        return service.install(config, "/opt/homebrew/bin/python3.13")
    if command == "uninstall":
        return service.uninstall()
    if command == "say" and len(argv) > 1:
        print(build(config).handle("mac", str(uuid.uuid4()), " ".join(argv[1:])).text)
        return 0
    if command == "status":
        print(f"Хранилище: {config.vault} ({'есть' if config.vault.is_dir() else 'ещё не создано'})")
        print(f"Telegram: {'токен сохранён' if telegram_token() else 'не настроен'}, "
              f"владелец {'привязан' if config['owner_id'] else 'не привязан'}")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
