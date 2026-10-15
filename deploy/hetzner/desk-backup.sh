#!/usr/bin/env bash
# Nightly consistent copy of the desk database (audit log, settings, lists). Keeps 14 days on the
# server; the PC pulls the newest one each morning so a copy also lives off the server.
set -euo pipefail
DEST=/var/backups/desk
umask 077
mkdir -p "$DEST" && chmod 700 "$DEST"
STAMP=$(date -u +%Y-%m-%d)
/opt/desk/backend/.venv/bin/python - "$DEST/desk-$STAMP.sqlite" <<'PY'
import sqlite3, sys
src = sqlite3.connect("file:/opt/desk/backend/data/desk.sqlite?mode=ro", uri=True)
dst = sqlite3.connect(sys.argv[1])
src.backup(dst)
dst.close()
PY
gzip -f "$DEST/desk-$STAMP.sqlite"
ln -sfn "$DEST/desk-$STAMP.sqlite.gz" "$DEST/latest.sqlite.gz"
find "$DEST" -name 'desk-*.sqlite.gz' -mtime +14 -delete
