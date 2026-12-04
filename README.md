# NZX OS

A self-hosted Linux control centre for system metrics, remote agent reports and tmux session management.

## Stack
- FastAPI + Uvicorn (`127.0.0.1:9100`)
- Liquid-glass SPA (`frontend/`)
- SQLite (`data/nzx.db`)
- tmux-backed **manual** sessions

## Install on Linux

```bash
# upload / copy project to e.g. /tmp/NZX-OS then:
bash /tmp/NZX-OS/scripts/install.sh
```

## Access
- Local: `http://127.0.0.1:9100/`
- Or SSH tunnel from your PC:
  `ssh -L 9100:127.0.0.1:9100 user@your-server`

Default admin is created on first start — see `data/INITIAL_ADMIN.txt`.

## Sessions (code runner)

Each session runs one shell command in a dedicated tmux pane (`nzx-<id>`).
Admins can Start / Restart / Stop, view logs, and send keystrokes from the
**Sessions** page.

Optional **Run after exit** field (`exit_command`, set via Create or Edit):

- When the main command exits, this shell command runs with `SAI_EXIT_CODE`
  set to the main process exit code.
- The pane keeps the final logs visible for 30 seconds, then the tmux session
  closes so the panel shows **Stopped** truthfully.
- When the field is empty, the legacy behaviour applies: the pane stays open
  for one hour after exit so scrollback remains available.

API: `POST /api/sessions` and `PATCH /api/sessions/{id}` accept
`exit_command` (string; empty disables it).

## Local development

From the repository root on Linux:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r backend/requirements.txt
.venv/bin/python -m uvicorn --app-dir backend app.main:app --host 127.0.0.1 --port 9100
```

Install tmux to use the Sessions page. The first start creates local state under
`data/`. The Windows agent download requires a clean
`agent-templates/windows.zip` template supplied by the operator.

## Licence

MIT. See [LICENSE](LICENSE).
