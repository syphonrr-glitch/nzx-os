#!/bin/bash
set -euo pipefail

NZX_ROOT="${NZX_ROOT:-/opt/nzx-os}"
SRC_DIR="$(cd "$(dirname "$0")/.." && pwd)"

echo "==> Installing NZX OS into $NZX_ROOT"

sudo mkdir -p "$NZX_ROOT"
sudo chown -R "$(whoami):$(whoami)" "$NZX_ROOT"

# Copy tree (preserve data if re-run)
rsync -a --exclude data --exclude .venv "$SRC_DIR/" "$NZX_ROOT/"
mkdir -p "$NZX_ROOT/data"

export PATH="${HOME}/.local/bin:/usr/local/bin:$PATH"

if command -v uv >/dev/null 2>&1; then
  uv python install 3.12 || true
  uv venv --python 3.12 "$NZX_ROOT/.venv"
  uv pip install --python "$NZX_ROOT/.venv/bin/python" -r "$NZX_ROOT/backend/requirements.txt"
else
  python3 -m venv "$NZX_ROOT/.venv"
  "$NZX_ROOT/.venv/bin/pip" install --upgrade pip
  "$NZX_ROOT/.venv/bin/pip" install -r "$NZX_ROOT/backend/requirements.txt"
fi

# tmux required for sessions
if ! command -v tmux >/dev/null 2>&1; then
  sudo apt-get update -qq
  sudo apt-get install -y tmux
fi

# systemd unit
sudo tee /etc/systemd/system/nzx-os.service >/dev/null << EOF
[Unit]
Description=NZX OS Control Centre
After=network.target

[Service]
Type=simple
User=$(whoami)
Group=$(whoami)
WorkingDirectory=$NZX_ROOT/backend
Environment=NZX_ROOT=$NZX_ROOT
Environment=NZX_HOST=127.0.0.1
Environment=NZX_PORT=9100
Environment=NZX_ADMIN_USER=admin
ExecStart=$NZX_ROOT/.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 9100
Restart=on-failure
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable nzx-os.service
sudo systemctl restart nzx-os.service
sleep 2
sudo systemctl status nzx-os.service --no-pager || true

echo
echo "Health:"
curl -s http://127.0.0.1:9100/api/health || true
echo
if [[ -f "$NZX_ROOT/data/INITIAL_ADMIN.txt" ]]; then
  echo "Initial admin credentials:"
  cat "$NZX_ROOT/data/INITIAL_ADMIN.txt"
else
  echo "Admin user already exists (no INITIAL_ADMIN.txt)."
fi
echo
echo "Local UI:  http://127.0.0.1:9100/"
echo "SSH tunnel example: ssh -L 9100:127.0.0.1:9100 user@your-server"
echo "Caddy /nzx route NOT applied yet — approve before production."
