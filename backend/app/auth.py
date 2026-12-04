from __future__ import annotations

import secrets
import time
from typing import Optional, Tuple

from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from passlib.context import CryptContext

from .config import COOKIE_NAME, SESSION_DAYS, get_secret
from .db import db, row_to_dict

pwd = CryptContext(schemes=["bcrypt"], deprecated="auto")


def hash_password(password: str) -> str:
    return pwd.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return pwd.verify(password, password_hash)
    except Exception:
        return False


def serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(get_secret(), salt="nzx-os-session")


def make_token(username: str, role: str) -> str:
    return serializer().dumps({"u": username, "r": role, "iat": int(time.time())})


def read_token(token: str) -> Optional[dict]:
    try:
        return serializer().loads(token, max_age=SESSION_DAYS * 86400)
    except (BadSignature, SignatureExpired, Exception):
        return None


def get_user(username: str) -> Optional[dict]:
    with db() as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE username = ? COLLATE NOCASE", (username,)
        ).fetchone()
    return row_to_dict(row)


def create_user(username: str, password: str, role: str = "admin") -> Tuple[bool, str]:
    username = (username or "").strip()
    if len(username) < 2:
        return False, "Username too short"
    if len(password) < 8:
        return False, "Password must be at least 8 characters"
    with db() as conn:
        exists = conn.execute(
            "SELECT 1 FROM users WHERE username = ? COLLATE NOCASE", (username,)
        ).fetchone()
        if exists:
            return False, "Username already exists"
        conn.execute(
            "INSERT INTO users (username, password_hash, role, created_at) VALUES (?, ?, ?, ?)",
            (username, hash_password(password), role, int(time.time())),
        )
    return True, "ok"


def ensure_admin(username: str, password: str) -> Optional[str]:
    """Create admin if no users exist. Returns plaintext password if created."""
    with db() as conn:
        n = conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
    if n > 0:
        return None
    if len(password) < 8:
        password = secrets.token_urlsafe(12)
    create_user(username, password, "admin")
    return password


def login(username: str, password: str) -> Tuple[bool, str, Optional[str]]:
    user = get_user(username)
    if not user or not verify_password(password, user["password_hash"]):
        return False, "Invalid username or password", None
    token = make_token(user["username"], user["role"])
    return True, "ok", token


def change_password(username: str, current_password: str, new_password: str) -> Tuple[bool, str]:
    user = get_user(username)
    if not user:
        return False, "User not found"
    if not verify_password(current_password, user["password_hash"]):
        return False, "Current password is incorrect"
    new_password = new_password or ""
    if len(new_password) < 8:
        return False, "New password must be at least 8 characters"
    if new_password == current_password:
        return False, "New password must differ from the current password"
    with db() as conn:
        conn.execute(
            "UPDATE users SET password_hash = ? WHERE id = ?",
            (hash_password(new_password), user["id"]),
        )
    return True, "ok"
