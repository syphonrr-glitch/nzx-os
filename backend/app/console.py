"""Admin command prompt on the NZX host, independent of managed sessions."""
from __future__ import annotations

import asyncio
import os
import pwd
import secrets
import socket
from contextlib import suppress
from ipaddress import ip_address, ip_network
from urllib.parse import urlsplit

from fastapi import WebSocket, WebSocketDisconnect

from . import auth
from .config import COOKIE_NAME
from .db import audit

# Each socket gets a separate tmux server. Never target the services socket.
_active: dict[asyncio.Event, tuple[int, str]] = {}


def disconnect(token: str) -> None:
    for stop, (_, session) in _active.items():
        if session == token:
            stop.set()


def allowed_origin(ws: WebSocket) -> bool:
    host = ws.headers.get("host", "")
    origin = ws.headers.get("origin", "")
    if not host:
        return False
    if origin == "https://" + host:
        return True
    if origin != "http://" + host:
        return False
    # Support SSH forwards and direct connections over the Tailscale VPN.
    try:
        name = urlsplit(origin).hostname
        return name in ("localhost", "127.0.0.1", "::1") or ip_address(name) in ip_network("100.64.0.0/10")
    except (ValueError, TypeError):
        return False


def admin(token: str) -> dict | None:
    data = auth.read_token(token) if token else None
    if not data or data.get("r") != "admin":
        return None
    user = auth.get_user(data.get("u", ""))
    return user if user and user["role"] == "admin" else None


def keys(line: str) -> bytes:
    if line == "\x03":
        return b"send-keys C-c\n"
    if len(line.encode()) > 4096 or any(ord(c) < 32 or ord(c) == 127 for c in line):
        raise ValueError("Expected a single command line")
    # Only hex bytes enter tmux's control language, never shell or tmux syntax.
    raw = line.encode()
    chunks = [b"send-keys -H " + raw[i:i+256].hex(" ").encode() + b"\n"
              for i in range(0, len(raw), 256)]
    return b"".join(chunks) + b"send-keys Enter\n"


async def snapshots(ws: WebSocket, proc, target: list[str], account: str) -> None:
    previous = None
    while await proc.stdout.read(65536):
        # Coalesce output into bounded plain-text snapshots. No idle polling.
        await asyncio.sleep(0.12)
        capture = await asyncio.create_subprocess_exec(
            *target, "capture-pane", "-p", "-J", "-S", "-400",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            data, _ = await asyncio.wait_for(capture.communicate(), 3)
        finally:
            if capture.returncode is None:
                with suppress(ProcessLookupError):
                    capture.kill()
                await capture.wait()
        if capture.returncode:
            return
        screen = data[-131072:].decode("utf-8", "replace").rstrip("\n")
        if screen != previous:
            await ws.send_json({"host": socket.gethostname(), "user": account, "screen": screen})
            previous = screen


async def serve(ws: WebSocket, token: str, user: dict, stop: asyncio.Event) -> None:
    account = pwd.getpwuid(os.geteuid())
    env = {
        "PATH": os.defpath + ":/usr/local/bin:/usr/local/sbin:/usr/sbin:/sbin",
        "HOME": account.pw_dir, "USER": account.pw_name, "LOGNAME": account.pw_name,
        "LANG": "C.UTF-8", "SHELL": "/bin/bash", "HISTFILE": "/dev/null",
        "PS1": r"\u@\h:\w\$ ",
    }
    if "TMUX_TMPDIR" in os.environ:
        env["TMUX_TMPDIR"] = os.environ["TMUX_TMPDIR"]
    target = ["tmux", "-L", "nzx-console-" + secrets.token_hex(16)]
    proc = await asyncio.create_subprocess_exec(
        *target, "-f", "/dev/null", "-C", "new-session", "-s", "console",
        "-c", account.pw_dir, "/usr/bin/env", "-u", "TMUX", "-u", "TMUX_PANE",
        "/bin/bash", "--noprofile", "--norc", "-i",
        ";", "set-option", "destroy-unattached", "on",
        ";", "refresh-client", "-C", "120x32",
        env=env, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    output = asyncio.create_task(snapshots(ws, proc, target, account.pw_name))
    revoked = asyncio.create_task(stop.wait())
    incoming = asyncio.create_task(ws.receive_text())
    try:
        while True:
            done, _ = await asyncio.wait(
                (output, revoked, incoming), timeout=10, return_when=asyncio.FIRST_COMPLETED,
            )
            if output in done:
                await output
                return
            if revoked in done:
                return
            current = await asyncio.to_thread(admin, token)
            if not current or current["id"] != user["id"] or current["password_hash"] != user["password_hash"]:
                return
            if incoming in done and not stop.is_set():
                proc.stdin.write(keys(incoming.result()))
                await proc.stdin.drain()
                incoming = asyncio.create_task(ws.receive_text())
    finally:
        for task in (output, revoked, incoming):
            task.cancel()
        await asyncio.gather(output, revoked, incoming, return_exceptions=True)
        # EOF detaches this control client. destroy-unattached ends its shell.
        proc.stdin.close()
        try:
            await asyncio.wait_for(proc.communicate(), 2)
        except asyncio.TimeoutError:
            with suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()


async def console_socket(ws: WebSocket) -> None:
    token = ws.cookies.get(COOKIE_NAME, "")
    user = await asyncio.to_thread(admin, token) if allowed_origin(ws) else None
    if not user or os.geteuid() == 0:
        await ws.close(code=1008)
        return
    if sum(uid == user["id"] for uid, _ in _active.values()) >= 2:
        await ws.close(code=1013)
        return

    stop = asyncio.Event()
    _active[stop] = (user["id"], token)
    try:
        await ws.accept()
        await asyncio.to_thread(audit, user["username"], "console.open", socket.gethostname())
        await serve(ws, token, user, stop)
    except (WebSocketDisconnect, BrokenPipeError, ConnectionResetError):
        pass
    except ValueError:
        await ws.close(code=1008)
    except (OSError, asyncio.TimeoutError):
        await ws.close(code=1011)
    finally:
        _active.pop(stop, None)
        with suppress(RuntimeError, WebSocketDisconnect):
            await ws.close()
        await asyncio.to_thread(audit, user["username"], "console.close", socket.gethostname())
