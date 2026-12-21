"""Тихий запуск Nova с ярлыка на рабочем столе (без окна консоли)."""
import os
from pathlib import Path
import subprocess
import sys
import urllib.request
import webbrowser

BASE_DIR = Path(__file__).resolve().parent
NOVA_URL = "http://127.0.0.1:8000"
STATE_URL = f"{NOVA_URL}/api/state"


def is_nova_running(url: str = STATE_URL, timeout: float = 0.6) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return resp.status == 200
    except Exception:
        return False


def main() -> None:
    if is_nova_running():
        webbrowser.open(NOVA_URL)
        return

    py_exe = Path(sys.executable)
    pythonw = py_exe.with_name("pythonw.exe")
    runner = str(pythonw if pythonw.is_file() else py_exe)

    log_dir = Path(os.getenv("LOCALAPPDATA") or Path.home()) / "Nova"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "nova.log"

    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    with log_path.open("a", encoding="utf-8") as log_file:
        subprocess.Popen(
            [runner, str(BASE_DIR / "server.py")],
            cwd=str(BASE_DIR),
            stdin=subprocess.DEVNULL,
            stdout=log_file,
            stderr=log_file,
            creationflags=flags,
            close_fds=True,
        )


if __name__ == "__main__":
    main()
