"""End-to-end checks against a disposable NZX and isolated tmux socket."""
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

BACKEND = Path(__file__).resolve().parents[1]


def check(url, password, env):
    def tmux(*args):
        subprocess.run(["tmux", *args], env=env, check=True, timeout=5)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=shutil.which("google-chrome"))
        page = browser.new_page()
        page.set_default_timeout(10000)
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.route("https://fonts.**/*", lambda route: route.abort())
        page.goto(url, wait_until="domcontentloaded")
        find = page.locator
        find("#login-user").fill("tester")
        find("#login-pass").fill(password)
        find("#login-form button").click()
        find('[data-view="console"]').click()
        expect(find("#console-state")).to_have_text("Live")
        expect(find("#console-host")).to_contain_text("@" + socket.gethostname())
        line = find("#console-line")
        line.fill("echo one-$((6*7)); sleep 1; echo two-$((10*2))")
        line.press("Enter")
        screen = find("#console-screen")
        expect(screen).to_contain_text("one-42")
        expect(screen).not_to_contain_text("two-20")
        expect(screen).to_contain_text("two-20")
        line.press("ArrowUp")
        expect(line).to_have_value(re.compile("^echo one-"))
        line.press("ArrowDown")
        expect(line).to_have_value("")
        find("#console-toggle").click()
        expect(line).to_be_disabled()
        find("#console-toggle").click()
        expect(find("#console-state")).to_have_text("Live")
        expect(screen).not_to_contain_text("two-20")
        print("Live output, history and reconnect passed", flush=True)

        response = page.request.post(url + "/api/sessions", data={"name": "Demo", "command": "bash -i"})
        assert response.ok, response.status
        sid = response.json()["id"]
        name = f"nzx-{sid}"
        tmux("new-session", "-d", "-s", name, "bash", "--norc", "-i")
        tmux("new-session", "-d", "-s", "manual", "sleep", "60")
        polls = {"/api/sessions": [], f"/api/sessions/{sid}/logs": []}

        def count(request):
            key = request.url.split("?")[0].removeprefix(url)
            if key in polls:
                polls[key].append(time.monotonic())

        page.on("request", count)
        find('[data-view="sessions"]').click()
        grid = find("#session-grid")
        expect(grid).to_contain_text("manual")
        expect(grid.locator('[data-action="stop"]')).to_have_count(1)
        find('[data-action="logs"]').click()
        expect(find("#logs-status")).to_contain_text("Updated")
        cmd = find("#sess-cmd")
        cmd.fill("unfinished draft")
        tmux("send-keys", "-t", name, "echo tick-$((6*7))", "Enter")
        tmux("kill-session", "-t", "manual")
        expect(find("#sess-term")).to_contain_text("tick-42", timeout=8000)
        expect(grid).not_to_contain_text("manual", timeout=8000)
        expect(cmd).to_have_value("unfinished draft")
        for key, stamps in polls.items():
            assert len(stamps) == 2 and 4.5 < stamps[1] - stamps[0] < 6.5, (key, stamps)
        cmd.fill("echo sent-$((7*7))")
        cmd.press("Enter")
        expect(find("#sess-term")).to_contain_text("sent-49", timeout=8000)
        expect(cmd).to_have_value("")
        find("#modal-cancel").click()
        tmux("kill-session", "-t", name)
        expect(grid).to_contain_text("Stopped", timeout=8000)
        find("#logout").click()
        expect(find("#login")).to_be_visible()
        before = {k: len(v) for k, v in polls.items()}
        page.wait_for_timeout(5300)
        assert before == {k: len(v) for k, v in polls.items()}
        assert not errors, errors
        print("Session and log timers, drafts, send, status changes and logout passed")
        browser.close()


def main():
    with tempfile.TemporaryDirectory() as folder, socket.socket() as listener:
        Path(folder, "frontend").symlink_to(BACKEND.parent / "frontend", target_is_directory=True)
        password = secrets.token_urlsafe(20)
        env = dict(os.environ, NZX_ROOT=folder, NZX_ADMIN_USER="tester", NZX_ADMIN_PASS=password,
                   TMUX_TMPDIR=folder)
        env.pop("TMUX", None)
        listener.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        fd = listener.fileno()
        process = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--fd", str(fd), "--log-level", "warning"],
            cwd=BACKEND, env=env, pass_fds=(fd,),
        )
        try:
            for _ in range(80):
                try:
                    with urllib.request.urlopen(url + "/api/health", timeout=1):
                        break
                except OSError:
                    time.sleep(0.1)
            else:
                raise RuntimeError("Test NZX did not start")
            check(url, password, env)
        finally:
            process.terminate()
            try:
                process.wait(timeout=6)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            for name in ("manual", "nzx-1"):
                subprocess.run(["tmux", "kill-session", "-t", "=" + name], env=env,
                               stderr=subprocess.DEVNULL, timeout=5)


if __name__ == "__main__":
    main()
