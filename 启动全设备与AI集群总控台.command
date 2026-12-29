#!/bin/zsh
set -euo pipefail

PORT=20002
URL="http://127.0.0.1:$PORT"
SERVER="$(cd -- "$(dirname -- "$0")" && pwd)/backend/server.py"
LABEL=local.dual-mac-fleet-cockpit
DOMAIN="gui/$(/usr/bin/id -u)"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOG_DIR="$HOME/Library/Application Support/DualMacAgents"

ready() {
  /usr/bin/curl --noproxy '*' -fsS --max-time 1 "$URL/api/health" >/dev/null 2>&1
}

if ! ready; then
  echo "正在启动全设备中控台…"
  if /bin/launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1; then
    /bin/launchctl kickstart "$DOMAIN/$LABEL" >/dev/null 2>&1 &
  elif [[ -r "$PLIST" ]]; then
    /bin/launchctl bootstrap "$DOMAIN" "$PLIST"
  else
    mkdir -p "$LOG_DIR"
    nohup /usr/bin/env python3 -B "$SERVER" --host 127.0.0.1 --port "$PORT" \
      >>"$LOG_DIR/fleet-cockpit.stdout.log" 2>>"$LOG_DIR/fleet-cockpit.stderr.log" &
  fi
  for attempt in {1..24}; do
    if ready; then break; fi
    sleep 0.5
  done
fi

if ! ready; then
  print -u2 '中控台服务尚未就绪。'
  exit 1
fi

/usr/bin/open "$URL"
echo "全设备中控台已打开。"
