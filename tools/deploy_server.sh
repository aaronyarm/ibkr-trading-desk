#!/usr/bin/env bash
# Deploy the committed HEAD to the Hetzner desk. Run from Git Bash on the PC:  tools/deploy_server.sh
# Builds the page, ships code + page, installs requirements if they changed, refreshes units and
# timers, runs the tests on the server, then restarts the desk. The desk reconnects to the running
# Gateway by itself; Gateway itself is not restarted.
set -euo pipefail
HOST=${DESK_HOST:-hetzner-sa}
ROOT=$(cd "$(dirname "$0")/.." && pwd)
cd "$ROOT"
if [ -n "$(git status --porcelain -- backend frontend/src deploy)" ]; then
  echo "Uncommitted changes in backend, frontend/src or deploy. Commit first: the server gets HEAD." >&2
  exit 1
fi
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
(cd frontend && npm run build >/dev/null)
git -c core.autocrlf=false archive --format=tar.gz -o "$TMP/desk.tgz" HEAD
tar --force-local -czf "$TMP/dist.tgz" -C frontend dist
scp -q "$TMP/desk.tgz" "$TMP/dist.tgz" "$HOST:/tmp/"
ssh "$HOST" 'bash -s' <<'REMOTE'
set -euo pipefail
cd /opt/desk
old_req=$(sha256sum backend/requirements.txt | cut -d" " -f1)
tar -xzf /tmp/desk.tgz -C /opt/desk
rm -rf frontend/dist.new && mkdir frontend/dist.new && tar -xzf /tmp/dist.tgz -C frontend/dist.new
rm -rf frontend/dist.old && mv frontend/dist frontend/dist.old && mv frontend/dist.new/dist frontend/dist && rm -rf frontend/dist.new frontend/dist.old
rm -f /tmp/desk.tgz /tmp/dist.tgz
if [ "$old_req" != "$(sha256sum backend/requirements.txt | cut -d" " -f1)" ]; then
  backend/.venv/bin/pip install -q -r backend/requirements.txt
fi
chmod +x deploy/hetzner/*.sh
for unit in ibgateway-paper.service desk.service desk-watch.service desk-watch.timer desk-backup.service desk-backup.timer; do
  cp deploy/hetzner/$unit /etc/systemd/system/
done
install -m 644 deploy/hetzner/50-desk-gateway.rules /etc/polkit-1/rules.d/50-desk-gateway.rules
systemctl daemon-reload
systemctl enable -q --now desk-watch.timer desk-backup.timer
(cd backend && .venv/bin/python -m pytest -q -p no:cacheprovider 2>&1 | tail -1)
# The desk user owns only what it runs. Scripts that root runs from timers, and the env file, stay root's.
chown root:root /opt/desk && chown -R root:root /opt/desk/deploy /opt/desk/tools
chown -R desk:desk /opt/desk/backend /opt/desk/frontend
chown root:root /opt/desk/desk.env && chmod 600 /opt/desk/desk.env
systemctl restart desk
sleep 4
systemctl is-active desk
curl -s -o /dev/null -w "desk answers: %{http_code}\n" http://127.0.0.1:8787/api/state
REMOTE
echo "Deployed $(git rev-parse --short HEAD)"
