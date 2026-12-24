#!/usr/bin/env bash
# Runs the server half of deploy_server.sh on a scratch tree, with systemctl and curl stubbed.
# Needs root and Linux. It creates a "desk" user and writes /tmp/desk.tgz, so it is for CI or a
# throwaway machine and refuses to run where a desk is installed.
set -euo pipefail
[ ! -e /opt/desk ] || { echo "A desk is installed here. Not running." >&2; exit 1; }
[ "$(id -u)" = 0 ] || { echo "Run as root." >&2; exit 1; }
REPO=$(cd "$(dirname "$0")/.." && pwd)
WORK=$(mktemp -d) && chmod 755 "$WORK"
trap 'rm -rf "$WORK"' EXIT
export DESK_ROOT=$WORK/desk SYSTEMD_DIR=$WORK/systemd POLKIT_DIR=$WORK/polkit DESK_DEPLOY_FORCE=1
D=$DESK_ROOT
id desk >/dev/null 2>&1 || useradd --system desk
mkdir -p "$D/backend/data" "$D/frontend/dist" "$SYSTEMD_DIR" "$POLKIT_DIR" "$WORK/bin"
touch "$D/desk.env"
printf '#!/bin/sh\nexit 0\n' > "$WORK/bin/systemctl"
printf '#!/bin/sh\necho stub curl\n' > "$WORK/bin/curl"
printf '#!/bin/sh\nexit 0\n' > "$WORK/bin/sleep"
chmod +x "$WORK/bin/"*
export PATH=$WORK/bin:$PATH

# The block between <<'REMOTE' and REMOTE is what runs on the server.
sed -n "/<<'REMOTE'\$/,/^REMOTE\$/p" "$REPO/tools/deploy_server.sh" | sed '1d;$d' > "$WORK/remote.sh"
grep -q 'pytest' "$WORK/remote.sh"

# release NAME REQUIREMENTS TEST_BODY: pack a tiny desk the way deploy_server.sh does.
release() {
  local r=$WORK/release
  rm -rf "$r" && mkdir -p "$r/backend/app" "$r/backend/tests" "$r/backend/tools" "$r/tools" "$r/dist"
  echo "NAME = '$1'" > "$r/backend/app/__init__.py"
  printf '%b' "$2" > "$r/backend/requirements.txt"
  printf '[pytest]\npythonpath = .\n' > "$r/backend/pytest.ini"
  printf 'def test_it():\n    %s\n' "$3" > "$r/backend/tests/test_it.py"
  cp -r "$REPO/deploy" "$r/deploy" && echo "$1" > "$r/dist/index.html" && touch "$r/tools/x"
  tar -czf /tmp/desk.tgz -C "$r" backend deploy tools
  tar -czf /tmp/dist.tgz -C "$r" dist
}
deploy() { bash "$WORK/remote.sh" > "$WORK/log" 2>&1; }
code() { sed "s/NAME = '\(.*\)'/\1/" "$D/backend/app/__init__.py"; }
version() { "$D/backend/.venv/bin/python" -c 'import iniconfig, importlib.metadata as m; print(m.version("iniconfig"))'; }
envs() { find "$D/venvs" -mindepth 1 -maxdepth 1 | wc -l; }
check() {
  if [ "$2" != "$3" ]; then echo "FAIL $1: got '$2', want '$3'"; cat "$WORK/log"; exit 1; fi
  echo "ok   $1"
}
must() { deploy || { echo "FAIL $1: deploy failed"; cat "$WORK/log"; exit 1; }; }
must_fail() { if deploy; then echo "FAIL $1: deploy went through"; cat "$WORK/log"; exit 1; fi; }

V1='pytest==8.3.4\niniconfig==2.0.0\n'
V2='pytest==8.3.4\niniconfig==2.1.0\n'

# A server from before venvs/: a real backend/.venv.
release zero "$V1" 'pass'
tar -xzf /tmp/desk.tgz -C "$D"
python3 -m venv "$D/backend/.venv"
"$D/backend/.venv/bin/python" -m pip install -q -r "$D/backend/requirements.txt"
touch "$D/backend/.venv/adopted"

release one "$V1" 'pass'
must "first deploy"
check "first deploy swaps the code" "$(code)" one
check "the old environment is kept, not rebuilt" "$(ls "$D/backend/.venv/adopted")" "$D/backend/.venv/adopted"
check "backend/.venv is a link" "$(test -L "$D/backend/.venv" && echo yes)" yes

release bad "$V2" 'import importlib.metadata as m; assert m.version("iniconfig") == "2.1.0"; assert False'
must_fail "failing tests"
check "failing tests keep the code" "$(code)" one
check "failing tests keep the packages" "$(version)" 2.0.0

release broken 'no-such-package-for-desk==1.0\n' 'pass'
must_fail "failed install"
check "a failed install keeps the code" "$(code)" one
check "a failed install keeps the packages" "$(version)" 2.0.0

release two "$V2" 'import importlib.metadata as m; assert m.version("iniconfig") == "2.1.0"'
must "new packages"
check "new packages: code" "$(code)" two
check "new packages: version" "$(version)" 2.1.0
check "the desk user can run it" "$(runuser -u desk -- "$D/backend/.venv/bin/python" -c 'import iniconfig; print("yes")')" yes

tar -xzf "$D/.rollback/previous.tgz" -C "$D"
check "rollback: code" "$(code)" one
check "rollback: packages" "$(version)" 2.0.0

release three "$V2" 'pass'
must "deploy after a rollback"
check "after a rollback: packages" "$(version)" 2.1.0
release four "$V2" 'pass'
must "same packages again"
check "unused environments are removed" "$(envs)" 1
echo "Deploy tests passed"
