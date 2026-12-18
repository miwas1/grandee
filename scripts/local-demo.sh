#!/usr/bin/env bash
# Start an offline-runtime demo with a disposable SQLite project store.
set -euo pipefail
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
mode="${1:---measured}"
case "$mode" in
  --measured) enabled=1 ;;
  --legacy) enabled=0 ;;
  *) printf 'Usage: %s [--measured|--legacy]\n' "$0" >&2; exit 2 ;;
esac
umask 077
state=$(mktemp -d "${TMPDIR:-/tmp}/grandee-demo.XXXXXX")
export GRANDEE_DB_ENGINE=sqlite
export GRANDEE_DB_PATH="$state/demo.sqlite3"
export GRANDEE_MEDIA_ROOT="$state/media"
export GRANDEE_SIMILARITY_CACHE_DIR="$state/similarity"
export GRANDEE_CLAUDE_CACHE_DIR="$state/claude-cache"
export GRANDEE_API_PORT="${GRANDEE_API_PORT:-8000}"
export GRANDEE_WEB_PORT="${GRANDEE_WEB_PORT:-5175}"
export GRANDEE_ENABLE_WALL_MEASUREMENTS=$enabled
export GRANDEE_ENABLE_TYPED_BOQ_LINKS=$enabled
export GRANDEE_ENABLE_MEASURED_BOQ=$enabled
export GRANDEE_ENABLE_DIMENSIONS=$enabled
export GRANDEE_PDFIUM_VECTOR_EXTRACTOR=0
export GRANDEE_GROUP_WINDOW_LIGHTS=0
export GRANDEE_ALLOW_CLAUDE_LABEL_REVIEW=0
export GRANDEE_ALLOW_CLAUDE_DETECTION=0
export GRANDEE_ALLOW_CLAUDE_DIMENSIONS=0
export GRANDEE_ALLOW_CLAUDE_DESCRIPTIONS=0
export GRANDEE_ENABLE_AI_REVIEW=0
unset ANTHROPIC_API_KEY GRANDEE_ANTHROPIC_API_KEY

cd "$root/backend"
if [[ ! -x .venv/bin/python ]]; then
  if command -v uv >/dev/null; then
    uv venv --python 3.12 .venv
    uv pip sync --python .venv/bin/python requirements.txt
  else
    python3.12 -m venv .venv
    .venv/bin/python -m pip install -r requirements.txt
  fi
fi
.venv/bin/python manage.py migrate --noinput
.venv/bin/python -c 'from pathlib import Path; from grids.synthetic import build; import sys; Path(sys.argv[1]).write_bytes(build("complete")[0])' "$state/measured-control.pdf"
if [[ ! -x "$root/frontend/node_modules/.bin/vite" ]]; then
  npm --prefix "$root/frontend" ci
fi

api_pid=
web_pid=
cleanup() {
  if [[ -n "$web_pid" ]]; then kill "$web_pid" 2>/dev/null || true; fi
  if [[ -n "$api_pid" ]]; then kill "$api_pid" 2>/dev/null || true; fi
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
.venv/bin/python manage.py runserver "127.0.0.1:$GRANDEE_API_PORT" --noreload &
api_pid=$!
cd "$root/frontend"
node node_modules/vite/bin/vite.js &
web_pid=$!
printf '\nOpen http://127.0.0.1:%s\n' "$GRANDEE_WEB_PORT"
printf 'Demo storage and measured-control.pdf are in %s\n\n' "$state"
wait -n "$api_pid" "$web_pid"
