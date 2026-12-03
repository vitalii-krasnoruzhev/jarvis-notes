"""Settings and private files. Nothing secret lives in the project directory."""
import json
import os
import secrets
import subprocess
from pathlib import Path

DEFAULT_VAULT = Path.home() / "Library/Mobile Documents/iCloud~md~obsidian/Documents/Jarvis Notes"
INBOX = "Входящие"
TRASH = "Корзина"
DEFAULT_SECTIONS = {
    "Идеи": "мысли, задумки, «а что если», творческие идеи",
    "Проекты": "всё о проектах и разработке: планы, решения, ошибки, Jarvis",
    "Дела": "что нужно сделать, купить, куда сходить, кому позвонить",
    "Личное": "о себе, людях, здоровье, событиях, впечатлениях",
    "Знания": "факты, инструкции, полезная информация, выводы, рецепты",
    "Ссылки": "адреса сайтов, видео, статьи, что посмотреть или почитать",
}
KEYCHAIN_SERVICE = "com.jarvis.notes.telegram"


class Config:
    def __init__(self, home: Path | None = None):
        self.home = Path(home or os.environ.get("JARVIS_NOTES_HOME")
                         or Path.home() / "Library/Application Support/Jarvis Notes")
        self.home.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = self.home / "config.json"
        self.values = {"vault": str(DEFAULT_VAULT), "model": "google/gemma-4-26b-a4b-qat",
                       "model_url": "http://127.0.0.1:1234/v1", "port": 8765, "owner_id": None, "topic": None,
                       "sections": DEFAULT_SECTIONS}
        if self.path.exists():
            self.values.update(json.loads(self.path.read_text("utf-8")))

    def __getitem__(self, key):
        return self.values[key]

    def set(self, key, value):
        self.values[key] = value
        private_write(self.path, json.dumps(self.values, ensure_ascii=False, indent=1))

    @property
    def vault(self) -> Path:
        return Path(self.values["vault"])

    @property
    def database(self) -> Path:
        return self.home / "journal.sqlite3"

    def http_token(self) -> str:
        path = self.home / "http_token"
        if not path.exists():
            private_write(path, secrets.token_urlsafe(32))
        return path.read_text("utf-8").strip()

    def pairing_code(self) -> str:
        path = self.home / "pairing_code"
        if not path.exists():
            private_write(path, f"{secrets.randbelow(10**8):08d}")
        return path.read_text("utf-8").strip()

    def clear_pairing_code(self):
        (self.home / "pairing_code").unlink(missing_ok=True)


def private_write(path: Path, text: str):
    temporary = path.with_name(path.name + ".tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.replace(temporary, path)


def telegram_token() -> str | None:
    result = subprocess.run(["/usr/bin/security", "find-generic-password", "-a", "jarvis", "-s",
                             KEYCHAIN_SERVICE, "-w"], capture_output=True, text=True, timeout=20)
    return result.stdout.strip() or None if result.returncode == 0 else None


def ask_telegram_token() -> bool:
    """macOS asks for the token itself; it never reaches argv, the shell history or a file."""
    return subprocess.run(["/usr/bin/security", "add-generic-password", "-U", "-a", "jarvis", "-s",
                           KEYCHAIN_SERVICE, "-w"], timeout=300).returncode == 0
