from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(os.environ.get("NZX_ROOT", Path(__file__).resolve().parents[2]))
DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "nzx.db"
SECRET_FILE = DATA_DIR / "secret.key"
HOST = os.environ.get("NZX_HOST", "127.0.0.1")
PORT = int(os.environ.get("NZX_PORT", "9100"))
COOKIE_NAME = "nzx_session"
SESSION_DAYS = 14
JARVIS_ROOT = Path(os.environ.get("JARVIS_ROOT", str(BASE_DIR)))
TMUX_PREFIX = "nzx-"


def ensure_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    (DATA_DIR / "audit").mkdir(exist_ok=True)


def get_secret() -> str:
    ensure_dirs()
    if SECRET_FILE.exists():
        return SECRET_FILE.read_text(encoding="utf-8").strip()
    import secrets

    s = secrets.token_hex(32)
    SECRET_FILE.write_text(s, encoding="utf-8")
    SECRET_FILE.chmod(0o600)
    return s
