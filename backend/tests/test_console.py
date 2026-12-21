"""Run with python -m unittest discover -s tests from backend/ on Linux."""
import asyncio
import os
import shutil
import socket
import subprocess
import unittest
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch

from starlette.websockets import WebSocket, WebSocketDisconnect

from app import console, sessions


class ConsoleTests(unittest.TestCase):
    def test_same_origin(self):
        def check(host, origin):
            return console.allowed_origin(SimpleNamespace(headers={"host": host, "origin": origin}))

        self.assertTrue(check("admin.example.org", "https://admin.example.org"))
        self.assertTrue(check("127.0.0.1:9100", "http://127.0.0.1:9100"))
        self.assertTrue(check("100.80.1.2:9100", "http://100.80.1.2:9100"))
        self.assertFalse(check("admin.example.org", "https://admin.example.org.evil.test"))
        self.assertFalse(check("admin.example.org", "http://admin.example.org"))
        self.assertFalse(check("admin.example.org", ""))

    def test_role_checked_against_current_user(self):
        with patch.object(console.auth, "read_token", return_value={"r": "admin", "u": "a"}), \
             patch.object(console.auth, "get_user", return_value={"role": "user"}):
            self.assertIsNone(console.admin("test"))
        self.assertIsNone(console.admin(""))

    def test_line_protocol(self):
        self.assertEqual(console.keys("\x03"), b"send-keys C-c\n")
        self.assertEqual(console.keys(""), b"send-keys Enter\n")
        self.assertEqual(console.keys("a;"), b"send-keys -H 61 3b\nsend-keys Enter\n")
        for line in ("x\nexit", "\r", "\0", "a" * 4097):
            with self.assertRaises(ValueError):
                console.keys(line)

    def test_one_snapshot_and_exact_matches(self):
        @contextmanager
        def fake_db():
            rows = [{"id": 1}, {"id": 10}]
            yield SimpleNamespace(execute=lambda sql: SimpleNamespace(fetchall=lambda: rows))

        result = subprocess.CompletedProcess([], 0, "nzx-10\nmanual\n", "")
        with patch.object(sessions, "db", fake_db), patch.object(sessions, "_tmux", return_value=result) as tmux:
            rows = sessions.list_sessions(include_external=True)
            tmux.assert_called_once_with("list-sessions", "-F", "#{session_name}")
            self.assertEqual([s["status"] for s in rows], ["stopped", "running", "running"])
            self.assertTrue(rows[-1]["external"])
            self.assertNotIn("id", rows[-1])
            self.assertEqual(len(sessions.list_sessions()), 2)


class SocketTests(unittest.IsolatedAsyncioTestCase):
    async def test_anonymous_socket_denied_before_accept(self):
        sent = []

        async def send(event):
            sent.append(event)

        headers = [(b"host", b"test"), (b"origin", b"https://test")]
        ws = WebSocket({"type": "websocket", "headers": headers}, None, send)
        await console.console_socket(ws)
        self.assertEqual([m["type"] for m in sent], ["websocket.close"])
        self.assertEqual(sent[0]["code"], 1008)

    @unittest.skipUnless(shutil.which("tmux") and os.geteuid() != 0, "requires tmux and non-root Linux")
    async def test_real_interactive_shell(self):
        events, commands = asyncio.Queue(), asyncio.Queue()
        ws = SimpleNamespace(send_json=events.put, receive_text=commands.get)
        user = {"id": 1, "password_hash": "stub"}
        stop = asyncio.Event()

        async def until(marker):
            while True:
                data = await events.get()
                self.assertEqual(data["host"], socket.gethostname())
                if marker in data["screen"]:
                    return data["screen"]

        with patch.object(console, "admin", return_value=user):
            job = asyncio.create_task(console.serve(ws, "test", user, stop))
            try:
                await asyncio.wait_for(until("$"), 6)
                await commands.put("cd /tmp && export CHECK=ready")
                await commands.put("echo $CHECK-$(pwd); sleep 30")
                await asyncio.wait_for(until("ready-/tmp"), 6)
                await commands.put("\x03")
                await asyncio.wait_for(until("^C"), 6)
                await commands.put("echo $CHECK-again")
                await asyncio.wait_for(until("ready-again"), 6)
            finally:
                stop.set()
                await asyncio.wait_for(job, 5)
