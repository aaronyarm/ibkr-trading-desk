#!/usr/bin/env bash
# Runs every 2 minutes. Tells Telegram when the desk service is down or the paper Gateway unit
# gave up (systemd start limit). The desk itself reports everything else; it cannot report its own death.
set -u
# Read two keys; never source the file (root must not execute anything a service user could write).
value() { grep -m1 "^$1=" /opt/desk/desk.env 2>/dev/null | cut -d= -f2-; }
DESK_TELEGRAM_TOKEN=$(value DESK_TELEGRAM_TOKEN)
DESK_TELEGRAM_CHAT=$(value DESK_TELEGRAM_CHAT)
[ -n "${DESK_TELEGRAM_TOKEN:-}" ] && [ -n "${DESK_TELEGRAM_CHAT:-}" ] || exit 0
STATE=/var/lib/desk-watch
mkdir -p "$STATE"

send() {
  curl -s -m 15 -o /dev/null "https://api.telegram.org/bot${DESK_TELEGRAM_TOKEN}/sendMessage" \
    --data-urlencode "chat_id=${DESK_TELEGRAM_CHAT}" --data-urlencode "text=Desk · $1"
}

# check NAME OK_COMMAND DOWN_TEXT UP_TEXT: alert once when it breaks, once when it recovers.
check() {
  local name=$1 ok=$2 down=$3 up=$4
  if eval "$ok"; then
    if [ -e "$STATE/$name" ]; then rm -f "$STATE/$name"; send "$up"; fi
  elif [ ! -e "$STATE/$name" ]; then
    touch "$STATE/$name"; send "$down"
  fi
}

# A deploy restarts the desk for a few seconds; only a desk still silent 30 s later is down.
desk_up() {
  curl -s -m 8 -o /dev/null -f http://127.0.0.1:8787/api/state && return 0
  sleep 30
  curl -s -m 8 -o /dev/null -f http://127.0.0.1:8787/api/state
}
check desk "desk_up" \
  "The desk service is not answering. Orders are off; stops already at IB still work. Check: systemctl status desk" \
  "The desk service is answering again."
check gateway "! systemctl is-failed --quiet ibgateway-paper.service" \
  "IB Gateway (paper) failed to start 3 times and systemd stopped retrying. Check the login: journalctl -u ibgateway-paper" \
  "IB Gateway (paper) is no longer in a failed state."
check gateway-live "! systemctl is-failed --quiet ibgateway-live.service"   "IB Gateway (LIVE) failed to start 3 times and systemd stopped retrying. Live orders are off; stops already at IB still work. Check the login or the IBKR Mobile approval: journalctl -u ibgateway-live"   "IB Gateway (LIVE) is no longer in a failed state."
