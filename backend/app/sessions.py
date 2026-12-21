from __future__ import annotations

import os
import shlex
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .config import TMUX_PREFIX
from .db import db, row_to_dict


def _tmux(*args: str, check: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["tmux", *args],
        capture_output=True,
        text=True,
        check=check,
    )


def tmux_name(session_id: int) -> str:
    return f"{TMUX_PREFIX}{session_id}"


def _shell_quote(value: str) -> str:
    """Single-quote a shell argument, safe for embedding in a -lc command."""
    return "'" + value.replace("'", "'\"'\"'") + "'"


def tmux_running(name: str) -> bool:
    r = _tmux("has-session", "-t", "=" + name)
    return r.returncode == 0


def list_sessions(include_external: bool = False) -> List[Dict[str, Any]]:
    with db() as conn:
        rows = conn.execute("SELECT * FROM sessions ORDER BY id").fetchall()
    # One consistent snapshot per refresh, including exact names like nzx-1 vs nzx-10.
    result = _tmux("list-sessions", "-F", "#{session_name}")
    running = set(result.stdout.splitlines()) if result.returncode == 0 else set()
    out = []
    for row in rows:
        d = row_to_dict(row)
        assert d
        name = tmux_name(d["id"])
        d["status"] = "running" if name in running else "stopped"
        d["tmux"] = name
        running.discard(name)
        out.append(d)
    if include_external:
        for name in sorted(running):
            out.append({"name": name, "tmux": name, "status": "running", "external": True})
    return out


def get_session(sid: int) -> Optional[Dict[str, Any]]:
    with db() as conn:
        row = conn.execute("SELECT * FROM sessions WHERE id = ?", (sid,)).fetchone()
    d = row_to_dict(row)
    if not d:
        return None
    name = tmux_name(d["id"])
    d["status"] = "running" if tmux_running(name) else "stopped"
    d["tmux"] = name
    return d


def create_session(
    name: str,
    command: str,
    workdir: str = "",
    description: str = "",
    exit_command: str = "",
) -> Tuple[bool, str, Optional[dict]]:
    name = (name or "").strip()
    command = (command or "").strip()
    if not name or not command:
        return False, "Name and command required", None
    workdir = (workdir or "").strip() or str(Path.home())
    if not Path(workdir).is_dir():
        return False, f"Working directory does not exist: {workdir}", None
    exit_command = (exit_command or "").strip()
    now = int(time.time())
    with db() as conn:
        cur = conn.execute(
            """INSERT INTO sessions
                   (name, description, command, workdir, exit_command, enabled_boot, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, 0, ?, ?)""",
            (name, description.strip(), command, workdir, exit_command, now, now),
        )
        sid = cur.lastrowid
    return True, "created", get_session(int(sid))


def update_session(sid: int, **fields: Any) -> Tuple[bool, str, Optional[dict]]:
    allowed = {"name", "description", "command", "workdir", "enabled_boot", "exit_command"}
    updates = {k: v for k, v in fields.items() if k in allowed and v is not None}
    if not updates:
        return False, "Nothing to update", get_session(sid)
    if "workdir" in updates and not Path(str(updates["workdir"])).is_dir():
        return False, "Working directory does not exist", None
    updates["updated_at"] = int(time.time())
    cols = ", ".join(f"{k} = ?" for k in updates)
    vals = list(updates.values()) + [sid]
    with db() as conn:
        conn.execute(f"UPDATE sessions SET {cols} WHERE id = ?", vals)
    return True, "updated", get_session(sid)


def delete_session(sid: int) -> Tuple[bool, str]:
    s = get_session(sid)
    if not s:
        return False, "Not found"
    if s["status"] == "running":
        stop_session(sid)
    with db() as conn:
        conn.execute("DELETE FROM sessions WHERE id = ?", (sid,))
    return True, "deleted"


def start_session(sid: int) -> Tuple[bool, str]:
    s = get_session(sid)
    if not s:
        return False, "Not found"
    name = tmux_name(sid)
    if tmux_running(name):
        return True, "already running"
    workdir = s["workdir"] or str(Path.home())
    cd = f"cd {shlex.quote(workdir)} && {{ {s['command']}; }}"
    exit_command = (s.get("exit_command") or "").strip()
    if exit_command:
        # On-exit mode: run the notice command, keep the final logs visible
        # for 30 seconds, then close the tmux session so the panel truthfully
        # reports "Stopped" instead of lingering on a dead pane.
        inner = (
            f"{cd}; "
            "exit_code=$?; "
            'printf "\\n[NZX] Process exited with code %s\\n" "$exit_code"; '
            f"SAI_EXIT_CODE=$exit_code bash -lc {_shell_quote(exit_command)}; "
            "notice_rc=$?; "
            'printf "[NZX] Offline notice exit code %s\\n" "$notice_rc"; '
            "sleep 30; "
            "exit 0"
        )
    else:
        # Default mode: stay alive after exit so scrollback/logs remain.
        inner = (
            f"{cd}; "
            "exit_code=$?; "
            'printf "\\n[NZX] Process exited with code %s\\n" "$exit_code"; '
            "sleep 3600"
        )
    r = _tmux("new-session", "-d", "-s", name, "bash", "-lc", inner)
    if r.returncode != 0:
        return False, (r.stderr or r.stdout or "tmux failed").strip()
    return True, "started"


def stop_session(sid: int) -> Tuple[bool, str]:
    s = get_session(sid)
    name = tmux_name(sid)
    if not tmux_running(name):
        return True, "already stopped"
    exit_command = ((s or {}).get("exit_command") or "").strip()
    if exit_command:
        # Manual stop also counts as "closed": fire the notice before the
        # pane is destroyed so the Offline card still goes out.
        env = dict(os.environ)
        env["SAI_EXIT_CODE"] = "130"
        try:
            subprocess.run(
                ["bash", "-lc", exit_command],
                cwd=(s.get("workdir") or str(Path.home())),
                env=env,
                capture_output=True,
                text=True,
                timeout=25,
            )
        except Exception:
            pass
    _tmux("kill-session", "-t", "=" + name)
    return True, "stopped"


def restart_session(sid: int) -> Tuple[bool, str]:
    stop_session(sid)
    time.sleep(0.4)
    return start_session(sid)


def send_input(sid: int, text: str, enter: bool = True) -> Tuple[bool, str]:
    name = tmux_name(sid)
    if not tmux_running(name):
        return False, "Session is not running"
    # tmux send-keys interprets the string; do not pass a raw shell.
    args = ["send-keys", "-t", "=" + name, "-l", "--", text]
    r = _tmux(*args)
    if r.returncode != 0:
        return False, (r.stderr or "send failed").strip()
    if enter:
        r2 = _tmux("send-keys", "-t", "=" + name, "Enter")
        if r2.returncode != 0:
            return False, (r2.stderr or "enter failed").strip()
    return True, "sent"


def session_logs(sid: int, lines: int = 200) -> str:
    name = tmux_name(sid)
    if not tmux_running(name):
        return "[session not running]"
    lines = max(20, min(lines, 2000))
    r = _tmux("capture-pane", "-t", "=" + name, "-p", "-S", f"-{lines}")
    return r.stdout if r.returncode == 0 else (r.stderr or "capture failed")
