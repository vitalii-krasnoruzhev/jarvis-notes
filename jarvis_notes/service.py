"""Start at login: a LaunchAgent that runs a copy of the code outside ~/Documents."""
import os
import plistlib
import shutil
import subprocess
from pathlib import Path

LABEL = "local.jarvis-notes"
PLIST = Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"


def _launchctl(*args) -> int:
    return subprocess.run(["/bin/launchctl", *args], capture_output=True, timeout=30).returncode


def install(config, python: str) -> int:
    uninstall(quiet=True)
    target = config.home / "app" / "jarvis_notes"
    fresh = target.with_name("jarvis_notes.new")
    shutil.rmtree(fresh, ignore_errors=True)
    shutil.copytree(Path(__file__).parent, fresh, ignore=shutil.ignore_patterns("__pycache__"))
    shutil.rmtree(target, ignore_errors=True)
    os.replace(fresh, target)
    log = str(config.home / "service.log")
    PLIST.parent.mkdir(exist_ok=True)
    PLIST.write_bytes(plistlib.dumps({
        "Label": LABEL, "ProgramArguments": [python, "-B", "-m", "jarvis_notes", "run"],
        "WorkingDirectory": str(target.parent), "RunAtLoad": True, "KeepAlive": True, "ThrottleInterval": 30,
        "Umask": 0o077, "StandardOutPath": log, "StandardErrorPath": log, "ProcessType": "Background"}))
    if _launchctl("bootstrap", f"gui/{os.getuid()}", str(PLIST)):
        print("Не удалось включить автозапуск.")
        return 1
    print("Jarvis Notes работает в фоне и будет запускаться при входе.")
    return 0


def uninstall(quiet: bool = False) -> int:
    import time
    _launchctl("bootout", f"gui/{os.getuid()}/{LABEL}")
    for _ in range(50):  # a long poll may take a moment to end
        if _launchctl("print", f"gui/{os.getuid()}/{LABEL}"):
            break
        time.sleep(0.2)
    PLIST.unlink(missing_ok=True)
    if not quiet:
        print("Автозапуск выключен, сервис остановлен. Заметки и настройки на месте.")
    return 0
