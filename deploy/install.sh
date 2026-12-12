#!/usr/bin/env bash
# Run ON the VM as root: sudo bash install.sh <path-to-quarri-tarball>
# Idempotent. Creates its own user and directories, never touches Theta's files, firewall,
# Caddy, Postgres or SSH. Binds to 127.0.0.1 only.
set -euo pipefail

TARBALL="${1:?usage: install.sh <tarball>}"
[ "$(id -u)" -eq 0 ] || { echo "run as root"; exit 1; }
command -v python3.12 >/dev/null || { echo "python3.12 not found"; exit 1; }

id quarri >/dev/null 2>&1 || useradd --system --home-dir /opt/quarri --shell /usr/sbin/nologin quarri
install -d -o quarri -g quarri -m 0750 /opt/quarri /opt/quarri/tmp

# Replace the app code atomically; keep the venv.
rm -rf /opt/quarri/app.new && install -d /opt/quarri/app.new
tar -xzf "$TARBALL" -C /opt/quarri/app.new
rm -rf /opt/quarri/app.old
[ -d /opt/quarri/app ] && mv /opt/quarri/app /opt/quarri/app.old
mv /opt/quarri/app.new /opt/quarri/app
chown -R root:root /opt/quarri/app && chmod -R go-w,a+rX /opt/quarri/app

[ -x /opt/quarri/venv/bin/python ] || python3.12 -m venv /opt/quarri/venv
/opt/quarri/venv/bin/pip install --quiet --upgrade pip
/opt/quarri/venv/bin/pip install --quiet -r /opt/quarri/app/backend/requirements.txt

install -m 0644 /opt/quarri/app/deploy/quarri.service /etc/systemd/system/quarri.service
systemctl daemon-reload
systemctl enable quarri >/dev/null
systemctl restart quarri

for _ in $(seq 1 30); do
  curl -sf http://127.0.0.1:8765/healthz && { echo; echo "quarri is up"; exit 0; }
  sleep 1
done
echo "quarri did not become healthy; see: journalctl -u quarri -n 50" >&2
exit 1
