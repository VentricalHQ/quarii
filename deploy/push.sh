#!/usr/bin/env bash
# Run on the Mac. Packages the app, copies it to the Theta VM and runs install.sh there.
# Same key and address convention as Theta's deploy README. Run it after 16:00 IST or at weekends.
# Files are streamed over plain ssh (scp was intermittently reset by the VM), with a few retries.
set -euo pipefail

VM_IP="${VM_IP:-129.225.117.147}"
SSH_KEY="${SSH_KEY:-$HOME/Ashwin/secret/algo/algo_oracle}"
HERE="$(cd "$(dirname "$0")/.." && pwd)"
TAR="$(mktemp -t quarri).tgz"
trap 'rm -f "$TAR"' EXIT
vm() { ssh -i "$SSH_KEY" -o IdentitiesOnly=yes -o ConnectTimeout=20 "ubuntu@$VM_IP" "$@"; }

# retry <attempts> <command...>: retries only transport failures; the command must be safe to repeat.
retry() {
  local n="$1"; shift
  for i in $(seq 1 "$n"); do
    "$@" && return 0
    echo "attempt $i/$n failed; retrying in 8s" >&2
    sleep 8
  done
  return 1
}

upload() { vm "cat > $2" < "$1"; }  # upload <local> <remote>

# Build the UI so the VM never needs Node. web/dist ships in the tarball.
( cd "$HERE/web" && npm ci --no-audit --no-fund >/dev/null && npm run build >/dev/null )
[ -f "$HERE/web/dist/index.html" ] || { echo "web build failed" >&2; exit 1; }

tar -czf "$TAR" -C "$HERE" --exclude='.venv' --exclude='__pycache__' --exclude='.pytest_cache' \
  --exclude='.git' --exclude='node_modules' backend web deploy
LOCAL_SIZE=$(wc -c < "$TAR" | tr -d ' ')

retry 4 upload "$TAR" /tmp/quarri.tgz
REMOTE_SIZE=$(vm 'wc -c < /tmp/quarri.tgz' | tr -d ' ')
[ "$LOCAL_SIZE" = "$REMOTE_SIZE" ] || { echo "upload size mismatch: local $LOCAL_SIZE, remote $REMOTE_SIZE" >&2; exit 1; }

retry 4 upload "$HERE/deploy/install.sh" /tmp/quarri-install.sh
vm 'sudo bash /tmp/quarri-install.sh /tmp/quarri.tgz && rm -f /tmp/quarri.tgz /tmp/quarri-install.sh'

cat <<EOF

Private access (no public exposure): open a tunnel and browse http://127.0.0.1:8765
  ssh -i "$SSH_KEY" -o IdentitiesOnly=yes -L 8765:127.0.0.1:8765 ubuntu@$VM_IP
EOF
