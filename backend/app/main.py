from __future__ import annotations

import asyncio
import io
import json
import os
import re
import secrets
import time
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import auth, console, metrics, sessions as sess
from .config import BASE_DIR, COOKIE_NAME, HOST, JARVIS_ROOT, PORT, ensure_dirs
from .db import audit, db, init_db, row_to_dict

app = FastAPI(title="NZX OS", docs_url=None, redoc_url=None)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

STATIC_DIR = BASE_DIR / "frontend" / "dist"
RATE: Dict[str, List[float]] = {}


def rate_limit(key: str, limit: int = 10, window: int = 60) -> None:
    now = time.time()
    bucket = [t for t in RATE.get(key, []) if now - t < window]
    if len(bucket) >= limit:
        raise HTTPException(429, "Too many requests")
    bucket.append(now)
    RATE[key] = bucket


def current_user(request: Request) -> Optional[dict]:
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        return None
    data = auth.read_token(token)
    if not data:
        return None
    user = auth.get_user(data.get("u", ""))
    return user


def require_user(request: Request) -> dict:
    user = current_user(request)
    if not user:
        raise HTTPException(401, "Not authenticated")
    return user


def require_admin(request: Request) -> dict:
    user = require_user(request)
    if user.get("role") != "admin":
        raise HTTPException(403, "Admin only")
    return user


class LoginBody(BaseModel):
    username: str
    password: str = Field(min_length=1)


class SessionBody(BaseModel):
    name: str
    command: str
    workdir: str = ""
    description: str = ""
    exit_command: str = ""


class SessionUpdate(BaseModel):
    name: Optional[str] = None
    command: Optional[str] = None
    workdir: Optional[str] = None
    description: Optional[str] = None
    enabled_boot: Optional[int] = None
    exit_command: Optional[str] = None


class AppBody(BaseModel):
    name: str
    url: str
    server_name: str = "local"
    description: str = ""
    icon: str = "◆"
    category: str = "Utilities"
    health_url: str = ""


class SendBody(BaseModel):
    text: str = ""
    enter: bool = True


class UserBody(BaseModel):
    username: str
    password: str = Field(min_length=8)
    role: str = "user"


class ChangePasswordBody(BaseModel):
    current_password: str = Field(min_length=1)
    new_password: str = Field(min_length=8)


class AgentBody(BaseModel):
    hostname: str = ""
    cpu: float = 0
    mem: float = 0
    mem_used: int = 0
    mem_total: int = 0
    disks: list = []
    load: list = []
    uptime_seconds: int = 0
    download_kbps: float = 0
    upload_kbps: float = 0


class ServerBody(BaseModel):
    name: str
    hostname: str = ""
    ip: str = ""
    os_name: str = ""
    notes: str = ""
    agent_url: str = ""


@app.on_event("startup")
def startup() -> None:
    ensure_dirs()
    init_db()
    pw_file = BASE_DIR / "data" / "INITIAL_ADMIN.txt"
    created = auth.ensure_admin(
        os.environ.get("NZX_ADMIN_USER", "admin"),
        os.environ.get("NZX_ADMIN_PASS", ""),
    )
    if created:
        pw_file.write_text(
            f"username: {os.environ.get('NZX_ADMIN_USER', 'admin')}\npassword: {created}\n",
            encoding="utf-8",
        )
        pw_file.chmod(0o600)
    # NZX_AUTO_START_SESSIONS
    # Start boot-enabled sessions without duplicating running tmux sessions.
    with db() as conn:
        boot_sessions = conn.execute(
            "SELECT id FROM sessions WHERE enabled_boot = 1"
        ).fetchall()

    for boot_session in boot_sessions:
        sid = int(boot_session["id"])
        ok, message = sess.start_session(sid)
        print(f"[NZX] Autostart session {sid}: {message}", flush=True)

    # Seed local server
    with db() as conn:
        n = conn.execute("SELECT COUNT(*) AS c FROM servers").fetchone()["c"]
        if n == 0:
            conn.execute(
                """INSERT INTO servers (name, hostname, ip, os_name, notes, agent_url, created_at)
                   VALUES ('local', ?, ?, 'Ubuntu', 'Local NZX OS host', '', ?)""",
                (
                    os.uname().nodename,
                    "127.0.0.1",
                    int(time.time()),
                ),
            )


@app.get("/api/health")
def health():
    return {"status": "ok", "name": "NZX OS"}


@app.post("/api/auth/login")
def login(body: LoginBody, request: Request, response: Response):
    rate_limit(f"login:{request.client.host if request.client else 'x'}", 8, 60)
    ok, msg, token = auth.login(body.username, body.password)
    if not ok or not token:
        raise HTTPException(401, msg)
    response.set_cookie(
        COOKIE_NAME,
        token,
        httponly=True,
        samesite="lax",
        max_age=14 * 86400,
        secure=False,  # set True when only behind HTTPS
    )
    user = auth.get_user(body.username)
    audit(body.username, "login", "success")
    return {"ok": True, "username": user["username"], "role": user["role"]}


@app.post("/api/auth/logout")
async def logout(request: Request, response: Response, user: dict = Depends(require_user)):
    console.disconnect(request.cookies[COOKIE_NAME])
    response.delete_cookie(COOKIE_NAME)
    await asyncio.to_thread(audit, user["username"], "logout", "")
    return {"ok": True}


@app.get("/api/auth/me")
def me(user: dict = Depends(require_user)):
    return {"username": user["username"], "role": user["role"]}


@app.post("/api/auth/change-password")
def change_password(body: ChangePasswordBody, request: Request, user: dict = Depends(require_user)):
    rate_limit(f"changepw:{request.client.host if request.client else 'x'}", 8, 60)
    ok, msg = auth.change_password(user["username"], body.current_password, body.new_password)
    if not ok:
        raise HTTPException(400, msg)
    audit(user["username"], "password.change", "")
    return {"ok": True}


@app.get("/api/metrics")
def get_metrics(user: dict = Depends(require_user)):
    return metrics.collect()


@app.websocket("/ws/metrics")
async def ws_metrics(ws: WebSocket):
    await ws.accept()
    # Cookie auth
    token = ws.cookies.get(COOKIE_NAME)
    data = auth.read_token(token) if token else None
    if not data:
        await ws.close(code=4401)
        return
    try:
        while True:
            await ws.send_json(metrics.collect())
            await asyncio.sleep(2)
    except WebSocketDisconnect:
        return
    except Exception:
        try:
            await ws.close()
        except Exception:
            pass


app.websocket("/ws/console")(console.console_socket)


@app.get("/api/sessions")
def api_sessions(include_external: bool = False, user: dict = Depends(require_user)):
    return sess.list_sessions(include_external=include_external and user["role"] == "admin")


@app.post("/api/sessions")
def api_session_create(body: SessionBody, user: dict = Depends(require_admin)):
    ok, msg, row = sess.create_session(
        body.name, body.command, body.workdir, body.description, body.exit_command
    )
    if not ok:
        raise HTTPException(400, msg)
    audit(user["username"], "session.create", body.name)
    return row


@app.patch("/api/sessions/{sid}")
def api_session_update(sid: int, body: SessionUpdate, user: dict = Depends(require_admin)):
    ok, msg, row = sess.update_session(sid, **body.model_dump(exclude_unset=True))
    if not ok:
        raise HTTPException(400, msg)
    audit(user["username"], "session.update", str(sid))
    return row


@app.delete("/api/sessions/{sid}")
def api_session_delete(sid: int, user: dict = Depends(require_admin)):
    ok, msg = sess.delete_session(sid)
    if not ok:
        raise HTTPException(400, msg)
    audit(user["username"], "session.delete", str(sid))
    return {"ok": True}


@app.post("/api/sessions/{sid}/start")
def api_session_start(sid: int, user: dict = Depends(require_admin)):
    ok, msg = sess.start_session(sid)
    if not ok:
        raise HTTPException(400, msg)
    audit(user["username"], "session.start", str(sid))
    return {"ok": True, "message": msg}


@app.post("/api/sessions/{sid}/stop")
def api_session_stop(sid: int, user: dict = Depends(require_admin)):
    ok, msg = sess.stop_session(sid)
    if not ok:
        raise HTTPException(400, msg)
    audit(user["username"], "session.stop", str(sid))
    return {"ok": True, "message": msg}


@app.post("/api/sessions/{sid}/restart")
def api_session_restart(sid: int, user: dict = Depends(require_admin)):
    ok, msg = sess.restart_session(sid)
    if not ok:
        raise HTTPException(400, msg)
    audit(user["username"], "session.restart", str(sid))
    return {"ok": True, "message": msg}


@app.get("/api/sessions/{sid}/logs")
def api_session_logs(sid: int, lines: int = 200, user: dict = Depends(require_user)):
    return {"logs": sess.session_logs(sid, lines)}


@app.post("/api/sessions/{sid}/send")
def api_session_send(sid: int, body: SendBody, user: dict = Depends(require_admin)):
    ok, msg = sess.send_input(sid, body.text, body.enter)
    if not ok:
        raise HTTPException(400, msg)
    audit(user["username"], "session.send", f"{sid}")
    return {"ok": True}


@app.get("/api/apps")
def api_apps(user: dict = Depends(require_user)):
    with db() as conn:
        rows = conn.execute("SELECT * FROM apps ORDER BY category, name").fetchall()
    return [row_to_dict(r) for r in rows]


@app.post("/api/apps")
def api_apps_create(body: AppBody, user: dict = Depends(require_admin)):
    with db() as conn:
        cur = conn.execute(
            """INSERT INTO apps (name, url, server_name, description, icon, category, health_url, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                body.name,
                body.url,
                body.server_name,
                body.description,
                body.icon,
                body.category,
                body.health_url,
                int(time.time()),
            ),
        )
        aid = cur.lastrowid
        row = conn.execute("SELECT * FROM apps WHERE id = ?", (aid,)).fetchone()
    audit(user["username"], "app.create", body.name)
    return row_to_dict(row)


@app.delete("/api/apps/{aid}")
def api_apps_delete(aid: int, user: dict = Depends(require_admin)):
    with db() as conn:
        conn.execute("DELETE FROM apps WHERE id = ?", (aid,))
    audit(user["username"], "app.delete", str(aid))
    return {"ok": True}


def _public_server(row: dict) -> dict:
    token = row.get("agent_token") or ""
    out = dict(row)
    out.pop("agent_token", None)
    out["has_agent"] = bool(token)
    out["token_hint"] = token[-4:] if token else ""
    if out.get("last_metrics"):
        try:
            out["metrics"] = json.loads(out["last_metrics"])
        except Exception:
            out["metrics"] = None
    else:
        out["metrics"] = None
    out.pop("last_metrics", None)
    return out


@app.get("/api/servers")
def api_servers(user: dict = Depends(require_user)):
    with db() as conn:
        rows = conn.execute("SELECT * FROM servers ORDER BY name").fetchall()
    return [_public_server(row_to_dict(r)) for r in rows]


@app.post("/api/servers")
def api_servers_create(body: ServerBody, user: dict = Depends(require_admin)):
    token = secrets.token_hex(16)
    with db() as conn:
        try:
            cur = conn.execute(
                """INSERT INTO servers (name, hostname, ip, os_name, notes, agent_url, created_at, agent_token)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    body.name,
                    body.hostname,
                    body.ip,
                    body.os_name,
                    body.notes,
                    body.agent_url,
                    int(time.time()),
                    token,
                ),
            )
        except Exception as e:
            raise HTTPException(400, str(e))
        row = conn.execute("SELECT * FROM servers WHERE id = ?", (cur.lastrowid,)).fetchone()
    audit(user["username"], "server.create", body.name)
    return _public_server(row_to_dict(row))


@app.post("/api/servers/{sid}/rotate-token")
def api_rotate_token(sid: int, user: dict = Depends(require_admin)):
    token = secrets.token_hex(16)
    with db() as conn:
        conn.execute("UPDATE servers SET agent_token = ? WHERE id = ?", (token, sid))
        row = conn.execute("SELECT * FROM servers WHERE id = ?", (sid,)).fetchone()
    if not row:
        raise HTTPException(404, "Not found")
    audit(user["username"], "server.token", str(sid))
    return _public_server(row_to_dict(row))


@app.delete("/api/servers/{sid}")
def api_servers_delete(sid: int, user: dict = Depends(require_admin)):
    with db() as conn:
        row = conn.execute("SELECT * FROM servers WHERE id = ?", (sid,)).fetchone()
        if not row:
            raise HTTPException(404, "Not found")
        if row["name"] == "local":
            raise HTTPException(400, "Cannot remove the local server")
        conn.execute("DELETE FROM servers WHERE id = ?", (sid,))
    audit(user["username"], "server.delete", row["name"])
    return {"ok": True}


def _agent_script(base: str, token: str, name: str) -> str:
    return f'''#!/usr/bin/env python3
"""NZX OS agent for {name}. Stdlib only. Run: python3 nzx-agent.py"""
import json, os, time, urllib.request

TOKEN = {token!r}
URL = {base.rstrip("/") + "/api/agent/report"!r}

def read():
    def meminfo():
        data = {{}}
        try:
            for line in open("/proc/meminfo"):
                k, v = line.split(":", 1)
                data[k] = int(v.strip().split()[0]) * 1024
        except Exception:
            pass
        total = data.get("MemTotal", 0)
        avail = data.get("MemAvailable", data.get("MemFree", 0))
        used = max(total - avail, 0)
        pct = (used / total * 100) if total else 0
        return used, total, pct
    cpu = 0.0
    try:
        def snap():
            parts = open("/proc/stat").readline().split()
            nums = list(map(int, parts[1:8]))
            idle = nums[3] + (nums[4] if len(nums) > 4 else 0)
            return sum(nums), idle
        a, ia = snap(); time.sleep(0.2); b, ib = snap()
        cpu = 100 * (1 - (ib - ia) / max(b - a, 1))
    except Exception:
        pass
    used, total, pct = meminfo()
    load = []
    try:
        load = [round(x, 2) for x in os.getloadavg()]
    except Exception:
        pass
    host = os.uname().nodename if hasattr(os, "uname") else ""
    return {{
        "hostname": host,
        "cpu": round(cpu, 1),
        "mem": round(pct, 1),
        "mem_used": used,
        "mem_total": total,
        "load": load,
    }}

def main():
    print("NZX agent ->", URL)
    while True:
        try:
            body = json.dumps(read()).encode()
            req = urllib.request.Request(URL, data=body, method="POST")
            req.add_header("Content-Type", "application/json")
            req.add_header("Authorization", "Bearer " + TOKEN)
            with urllib.request.urlopen(req, timeout=8) as resp:
                resp.read()
        except Exception as e:
            print("report failed:", e)
        time.sleep(5)

if __name__ == "__main__":
    main()
'''


LINUX_AGENT = '''#!/usr/bin/env python3
"""NZX OS agent for Ubuntu, Debian, SteamOS, and other Linux. Stdlib only."""
import json, os, time, urllib.request

TOKEN = {token!r}
URL = {url!r}

_last_net = None

def cpu_percent():
    def snap():
        parts = open("/proc/stat", encoding="ascii").readline().split()[1:]
        nums = list(map(int, parts[:7]))
        idle = nums[3] + (nums[4] if len(nums) > 4 else 0)
        return sum(nums), idle
    a, ia = snap()
    time.sleep(0.2)
    b, ib = snap()
    return round(100 * (1 - (ib - ia) / max(b - a, 1)), 1)

def memory():
    data = {{}}
    for line in open("/proc/meminfo", encoding="ascii"):
        k, v = line.split(":", 1)
        data[k] = int(v.strip().split()[0]) * 1024
    total = data.get("MemTotal", 0)
    avail = data.get("MemAvailable", data.get("MemFree", 0))
    used = max(total - avail, 0)
    pct = round(100 * used / total, 1) if total else 0
    return used, total, pct

def network_rates():
    global _last_net
    rx = tx = 0
    try:
        for line in open("/proc/net/dev").readlines()[2:]:
            iface, values = line.split(":", 1)
            if iface.strip() == "lo":
                continue
            nums = list(map(int, values.split()))
            rx += nums[0]
            tx += nums[8]
    except Exception:
        pass
    now = time.time()
    down = up = 0.0
    if _last_net is not None:
        elapsed = max(now - _last_net[2], 0.001)
        down = round(max(0.0, (rx - _last_net[0]) / 1024.0 / elapsed), 1)
        up = round(max(0.0, (tx - _last_net[1]) / 1024.0 / elapsed), 1)
    _last_net = (rx, tx, now)
    return down, up

def disk_stats():
    result = []
    seen = set()
    try:
        for line in open("/proc/mounts"):
            parts = line.split()
            if len(parts) < 3:
                continue
            device, mount, fs = parts[:3]
            if fs in ("proc", "sysfs", "devtmpfs", "devpts", "tmpfs",
                      "cgroup", "cgroup2", "squashfs", "overlay",
                      "securityfs", "pstore", "debugfs", "tracefs"):
                continue
            if mount in seen:
                continue
            seen.add(mount)
            try:
                stat = os.statvfs(mount)
                total = stat.f_blocks * stat.f_frsize
                free = stat.f_bavail * stat.f_frsize
                used = total - free
                if total:
                    result.append({{
                        "device": device,
                        "mount": mount,
                        "total": total,
                        "used": used,
                        "free": free,
                        "percent": round(used / total * 100, 1),
                    }})
            except Exception:
                pass
    except Exception:
        pass
    return result

def read():
    used, total, pct = memory()
    try:
        load = [round(x, 2) for x in os.getloadavg()]
    except OSError:
        load = []
    try:
        uptime = int(float(open("/proc/uptime").read().split()[0]))
    except Exception:
        uptime = 0
    down, up = network_rates()
    return {{
        "hostname": os.uname().nodename,
        "cpu": cpu_percent(),
        "mem": pct,
        "mem_used": used,
        "mem_total": total,
        "disks": disk_stats(),
        "load": load,
        "uptime_seconds": uptime,
        "download_kbps": down,
        "upload_kbps": up,
    }}

def main():
    print("NZX agent ->", URL)
    while True:
        try:
            body = json.dumps(read()).encode()
            req = urllib.request.Request(URL, data=body, method="POST")
            req.add_header("Content-Type", "application/json")
            req.add_header("Authorization", "Bearer " + TOKEN)
            with urllib.request.urlopen(req, timeout=8) as resp:
                resp.read()
            print("report ok", flush=True)
        except Exception as exc:
            print("report failed:", exc, flush=True)
        time.sleep(5)

if __name__ == "__main__":
    main()
'''


def _os_kind(name: str) -> str:
    key = (name or "").strip().lower().replace(" ", "")
    if key in {"windows", "win", "win10", "win11"}:
        return "windows"
    return "linux"


def _safe_name(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", name or "server").strip("-")
    return cleaned or "server"


def _linux_agent(base: str, token: str) -> str:
    return LINUX_AGENT.format(token=token, url=base.rstrip("/") + "/api/agent/report")


def _windows_agent_zip(base: str, token: str, name: str) -> bytes:
    template = BASE_DIR / "agent-templates" / "windows.zip"
    if not template.is_file():
        raise HTTPException(500, "Windows agent template is not installed")
    url = base.rstrip("/") + "/api/agent/report"
    out = io.BytesIO()
    with zipfile.ZipFile(template, "r") as src, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for item in src.infolist():
            data = src.read(item.filename)
            if item.filename.replace("\\", "/") == "nzx-agent.py":
                text = data.decode("utf-8")
                text = re.sub(r'(?m)^DEFAULT_URL = .*$', "DEFAULT_URL = " + json.dumps(url), text, count=1)
                text = re.sub(r'(?m)^TOKEN = .*$', "TOKEN = " + json.dumps(token), text, count=1)
                text = re.sub(r'(?m)^CF_ACCESS_CLIENT_ID = .*$', 'CF_ACCESS_CLIENT_ID = ""', text, count=1)
                text = re.sub(r'(?m)^CF_ACCESS_CLIENT_SECRET = .*$', 'CF_ACCESS_CLIENT_SECRET = ""', text, count=1)
                data = text.encode("utf-8")
            elif item.filename.replace("\\", "/") == "Quick start.txt":
                data = (
                    f"NZX Agent for Windows — {name}\n\n"
                    "1. Extract this whole ZIP.\n"
                    "2. Double-click Start NZX Agent.cmd.\n"
                    "3. Press R to start sending metrics. Leave the window open.\n"
                    "Press P first if you only want a local preview.\n"
                ).encode("utf-8")
            dst.writestr(item, data)
    return out.getvalue()


def _agent_for(row: dict, base: str) -> Response:
    token = row.get("agent_token") or ""
    kind = _os_kind(row.get("os_name") or "")
    label = _safe_name(row.get("name") or "server")
    if kind == "windows":
        blob = _windows_agent_zip(base, token, row.get("name") or "server")
        return Response(
            content=blob,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="nzx-agent-{label}-windows.zip"'},
        )
    script = _linux_agent(base, token)
    os_label = _safe_name(row.get("os_name") or "linux").lower()
    return Response(
        content=script,
        media_type="text/x-python",
        headers={"Content-Disposition": f'attachment; filename="nzx-agent-{label}-{os_label}.py"'},
    )


@app.get("/api/servers/{sid}/agent")
@app.get("/api/servers/{sid}/agent.py")
def api_agent_download(sid: int, request: Request, user: dict = Depends(require_admin)):
    with db() as conn:
        row = conn.execute("SELECT * FROM servers WHERE id = ?", (sid,)).fetchone()
    if not row:
        raise HTTPException(404, "Not found")
    data = row_to_dict(row)
    token = data.get("agent_token") or ""
    if not token:
        token = secrets.token_hex(16)
        with db() as conn:
            conn.execute("UPDATE servers SET agent_token = ? WHERE id = ?", (token, sid))
        data["agent_token"] = token
    return _agent_for(data, str(request.base_url))


@app.post("/api/agent/report")
def api_agent_report(body: AgentBody, request: Request):
    header = request.headers.get("authorization", "")
    token = header[7:].strip() if header.lower().startswith("bearer ") else ""
    if not token:
        raise HTTPException(401, "Missing token")
    payload = json.dumps(body.model_dump())
    with db() as conn:
        cur = conn.execute(
            "UPDATE servers SET last_seen = ?, last_metrics = ?, hostname = COALESCE(NULLIF(?, ''), hostname) WHERE agent_token = ?",
            (int(time.time()), payload, body.hostname, token),
        )
        if cur.rowcount == 0:
            raise HTTPException(401, "Bad token")
    return {"ok": True}


@app.get("/api/users")
def api_users(user: dict = Depends(require_admin)):
    with db() as conn:
        rows = conn.execute(
            "SELECT id, username, role, created_at FROM users ORDER BY id"
        ).fetchall()
    return [row_to_dict(r) for r in rows]


@app.post("/api/users")
def api_users_create(body: UserBody, user: dict = Depends(require_admin)):
    role = body.role if body.role in ("admin", "user") else "user"
    ok, msg = auth.create_user(body.username, body.password, role)
    if not ok:
        raise HTTPException(400, msg)
    audit(user["username"], "user.create", body.username)
    return {"ok": True}


@app.delete("/api/users/{uid}")
def api_users_delete(uid: int, user: dict = Depends(require_admin)):
    with db() as conn:
        target = conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
        if not target:
            raise HTTPException(404, "Not found")
        if target["username"].lower() == user["username"].lower():
            raise HTTPException(400, "You cannot remove yourself")
        admins = conn.execute(
            "SELECT COUNT(*) AS c FROM users WHERE role = 'admin'"
        ).fetchone()["c"]
        if target["role"] == "admin" and admins <= 1:
            raise HTTPException(400, "Cannot remove the last admin")
        conn.execute("DELETE FROM users WHERE id = ?", (uid,))
    audit(user["username"], "user.kick", target["username"])
    return {"ok": True}


# ---- SPA ----
FRONTEND_DIR = BASE_DIR / "frontend"
INDEX_HTML = FRONTEND_DIR / "index.html"
STATIC_PLAIN = FRONTEND_DIR / "static"

if STATIC_PLAIN.is_dir():
    app.mount("/static", StaticFiles(directory=str(STATIC_PLAIN)), name="static")
if STATIC_DIR.is_dir() and (STATIC_DIR / "assets").is_dir():
    app.mount("/assets", StaticFiles(directory=str(STATIC_DIR / "assets")), name="assets")


@app.get("/")
async def index():
    if STATIC_DIR.is_dir() and (STATIC_DIR / "index.html").is_file():
        return FileResponse(STATIC_DIR / "index.html")
    if INDEX_HTML.is_file():
        return HTMLResponse(INDEX_HTML.read_text(encoding="utf-8"))
    return HTMLResponse("<h1>NZX OS</h1><p>Frontend missing. Run install.</p>")


def run():
    import uvicorn

    uvicorn.run(
        "app.main:app",
        host=HOST,
        port=PORT,
        log_level="info",
    )


if __name__ == "__main__":
    run()
