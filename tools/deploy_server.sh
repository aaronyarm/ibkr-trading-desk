#!/usr/bin/env bash
# Deploy the committed HEAD to the Hetzner desk. Run from Git Bash on the PC:  tools/deploy_server.sh
# Builds the page and ships code + page. On the server it unpacks into a staging folder and runs the
# tests there, so a failing suite never touches the running desk's files. Only then does it keep a
# rollback copy, swap the code and page in, refresh units and timers, and restart the desk. Python
# packages live in one environment per requirements.txt, so new packages never touch the running
# desk's either, and a rollback brings the old ones back. tools/test_deploy.sh tests this. The desk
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
VENVS=$DESK/venvs
LINK=$DESK/backend/.venv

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
# One environment per requirements.txt and Python version, named by their hash. It is never changed
# once built (.complete), so the running desk's packages stay as they are whatever happens below.
VENV=$VENVS/$( { tr -d '\r' < "$STAGE/backend/requirements.txt"; python3 -V; } | sha256sum | cut -c1-12)
ADOPT=0
if [ ! -L "$LINK" ] && cmp -s backend/requirements.txt "$STAGE/backend/requirements.txt"; then
  # First deploy with this layout and the same packages: keep the environment the desk already runs.
  ADOPT=1
  TEST_PY=$PY
else
  if [ ! -e "$VENV/.complete" ]; then
    echo "Building a Python environment for the new requirements"
    rm -rf "$VENV" && mkdir -p "$VENVS"
    if ! (umask 022 && python3 -m venv "$VENV" && "$VENV/bin/python" -m pip install -q --disable-pip-version-check -r "$STAGE/backend/requirements.txt" && touch "$VENV/.complete"); then
      rm -rf "$VENV" /tmp/desk.tgz /tmp/dist.tgz
      echo "Installing the packages failed. Nothing was changed; the desk keeps running the old code." >&2
      exit 1
    fi
  fi
  TEST_PY=$VENV/bin/python
fi
chown -R desk:desk "$STAGE"
if ! (cd "$STAGE/backend" && runuser -u desk -- "$TEST_PY" -m pytest -q -p no:cacheprovider > "$STAGE/pytest.log" 2>&1); then
  tail -30 "$STAGE/pytest.log"
  echo "Tests failed on the server. Nothing was changed; the desk keeps running the old code." >&2
  rm -f /tmp/desk.tgz /tmp/dist.tgz
  exit 1
fi
tail -1 "$STAGE/pytest.log"

# 3. Keep the running code and page for a rollback, then swap the new ones in.
# backend/.venv becomes a link to an environment in venvs/, so the rollback copy carries the link too.
if [ ! -L "$LINK" ]; then
  mkdir -p "$VENVS"
  if [ "$ADOPT" = 1 ]; then OLD=$VENV; else OLD=$VENVS/before-venvs; fi
  rm -rf "$OLD" && mv "$LINK" "$OLD" && ln -s "$OLD" "$LINK"
  touch "$OLD/.complete"
fi
OLD_VENV=$(readlink "$LINK")
mkdir -p "$ROLLBACK" && chmod 700 "$ROLLBACK"
# A failed copy stops the deploy here, before anything is swapped.
tar -czf "$ROLLBACK/previous.tgz" --exclude=backend/data --exclude=desk.env \
  -C "$DESK" backend frontend/dist deploy tools
# The Python packages are replaced whole, so a module deleted in the repo is gone on the server too.
rm -rf backend/app backend/tests backend/tools
tar -xzf /tmp/desk.tgz -C "$DESK"
rm -rf frontend/dist.old && { [ ! -d frontend/dist ] || mv frontend/dist frontend/dist.old; } && mv "$STAGE/frontend/dist" frontend/dist && rm -rf frontend/dist.old
ln -sfn "$VENV" "$LINK.new" && mv -T "$LINK.new" "$LINK"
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
# Keep the environment in use and the one the rollback copy points to.
for old in "$VENVS"/*; do
  [ "$old" = "$VENV" ] || [ "$old" = "$OLD_VENV" ] || rm -rf "$old"
done
echo "Rollback copy: $ROLLBACK/previous.tgz (tar -xzf it into $DESK, then systemctl restart desk)"
REMOTE
echo "Deployed $(git rev-parse --short HEAD)"
