#!/usr/bin/env bash
# Deploy the committed HEAD to the Hetzner desk. Run from Git Bash on the PC:  tools/deploy_server.sh
# Builds the page and ships code + page. On the server it unpacks into a staging folder and runs the
# tests there, so a failing suite never touches the running desk's files. Only then does it keep a
# rollback copy, swap the code and page in, refresh units and timers, and restart the desk. The desk
# reconnects to the running Gateway by itself; Gateway itself is not restarted.
#
# Refuses during market hours (9:25 to the close, New York, on a trading day) and while an armed
# entry is sending or working, because a restart there can miss or strand it.
# DESK_DEPLOY_FORCE=1 tools/deploy_server.sh  deploys anyway.
set -euo pipefail
HOST=${DESK_HOST:-hetzner-sa}
FORCE=${DESK_DEPLOY_FORCE:-0}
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
ssh "$HOST" "DESK_DEPLOY_FORCE=$FORCE bash -s" <<'REMOTE'
set -euo pipefail
# DESK_ROOT, SYSTEMD_DIR and POLKIT_DIR exist only so this block can be dry-run on a scratch tree.
DESK=${DESK_ROOT:-/opt/desk}
SYSTEMD_DIR=${SYSTEMD_DIR:-/etc/systemd/system}
POLKIT_DIR=${POLKIT_DIR:-/etc/polkit-1/rules.d}
PY=$DESK/backend/.venv/bin/python
cd "$DESK"
STAGE=$DESK/.stage
ROLLBACK=$DESK/.rollback

# 1. Not while the market is open or an armed entry is in flight.
if [ "${DESK_DEPLOY_FORCE:-0}" != "1" ]; then
  if ! (cd "$DESK/backend" && DESK_DATA="$DESK/backend/data/desk.sqlite" "$PY" - <<'PY'
import os, sqlite3, sys
from datetime import datetime, time, timedelta
from app import calendar
from app.bars import NY

now = datetime.now(NY)
day = now.date()
if calendar.is_trading_day(day):
    start = datetime.combine(day, time(9, 25), NY)
    close = datetime.combine(day, calendar.close_time(day), NY) + timedelta(minutes=5)
    if start <= now < close:
        print(f"Market hours in New York ({now:%H:%M}). A restart now can miss an armed entry or a trail.")
        sys.exit(1)
try:
    conn = sqlite3.connect(f"file:{os.environ['DESK_DATA']}?mode=ro", uri=True)
    busy = conn.execute("select symbol, status from armed_entries where status in ('sending', 'working')").fetchall()
except sqlite3.Error:
    busy = []
if busy:
    print("Armed entries in flight: " + ", ".join(f"{s} {st}" for s, st in busy))
    sys.exit(1)
PY
  ); then
    echo "Not deployed. Set DESK_DEPLOY_FORCE=1 to deploy anyway." >&2
    rm -f /tmp/desk.tgz /tmp/dist.tgz
    exit 1
  fi
fi

# 2. Unpack into staging and test there. The running desk's files are untouched until this passes.
rm -rf "$STAGE" && mkdir -p "$STAGE"
tar -xzf /tmp/desk.tgz -C "$STAGE"
mkdir -p "$STAGE/frontend" && tar -xzf /tmp/dist.tgz -C "$STAGE/frontend"
if ! cmp -s backend/requirements.txt "$STAGE/backend/requirements.txt"; then
  backend/.venv/bin/pip install -q -r "$STAGE/backend/requirements.txt"
fi
chown -R desk:desk "$STAGE"
if ! (cd "$STAGE/backend" && runuser -u desk -- "$PY" -m pytest -q -p no:cacheprovider > "$STAGE/pytest.log" 2>&1); then
  tail -30 "$STAGE/pytest.log"
  echo "Tests failed on the server. Nothing was changed; the desk keeps running the old code." >&2
  rm -f /tmp/desk.tgz /tmp/dist.tgz
  exit 1
fi
tail -1 "$STAGE/pytest.log"

# 3. Keep the running code and page for a rollback, then swap the new ones in.
mkdir -p "$ROLLBACK" && chmod 700 "$ROLLBACK"
# A failed copy stops the deploy here, before anything is swapped.
tar -czf "$ROLLBACK/previous.tgz" --exclude=backend/.venv --exclude=backend/data --exclude=desk.env \
  -C "$DESK" backend frontend/dist deploy tools
# The Python packages are replaced whole, so a module deleted in the repo is gone on the server too.
rm -rf backend/app backend/tests backend/tools
tar -xzf /tmp/desk.tgz -C "$DESK"
rm -rf frontend/dist.old && { [ ! -d frontend/dist ] || mv frontend/dist frontend/dist.old; } && mv "$STAGE/frontend/dist" frontend/dist && rm -rf frontend/dist.old
rm -rf "$STAGE" /tmp/desk.tgz /tmp/dist.tgz

# 4. Units, timers, ownership, restart.
chmod +x deploy/hetzner/*.sh
for unit in ibgateway-paper.service desk.service desk-watch.service desk-watch.timer desk-backup.service desk-backup.timer; do
  cp deploy/hetzner/$unit "$SYSTEMD_DIR/"
done
install -m 644 deploy/hetzner/50-desk-gateway.rules "$POLKIT_DIR/50-desk-gateway.rules"
systemctl daemon-reload
systemctl enable -q --now desk-watch.timer desk-backup.timer
# The desk user owns only what it runs. Scripts that root runs from timers, and the env file, stay root's.
chown root:root "$DESK" && chown -R root:root "$DESK/deploy" "$DESK/tools"
chown -R desk:desk "$DESK/backend" "$DESK/frontend"
chown root:root "$DESK/desk.env" && chmod 600 "$DESK/desk.env"
systemctl restart desk
sleep 4
systemctl is-active desk
curl -s -o /dev/null -w "desk answers: %{http_code}\n" http://127.0.0.1:8787/api/state
echo "Rollback copy: $ROLLBACK/previous.tgz (tar -xzf it into $DESK, then systemctl restart desk)"
REMOTE
echo "Deployed $(git rev-parse --short HEAD)"
