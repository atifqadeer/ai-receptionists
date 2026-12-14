#!/usr/bin/env bash
# ============================================================
#  AI Receptionist - control command (installed as `ai-receptionist`)
#
#    ai-receptionist start       start the backend and dashboard
#    ai-receptionist stop        stop them
#    ai-receptionist restart     restart (after editing python-backend/.env)
#    ai-receptionist status      show whether they are running
#    ai-receptionist logs        follow the logs (Ctrl+C to leave)
#    ai-receptionist open        open the dashboard in the browser
#    ai-receptionist crm         run the Mock CRM test server (port 8100)
#    ai-receptionist update      rebuild after pulling new code (runs install.sh)
#    ai-receptionist uninstall   remove services and shortcuts (keeps your data)
# ============================================================
set -euo pipefail

SELF="$(readlink -f "${BASH_SOURCE[0]}")"
APP_DIR="$(cd "$(dirname "$SELF")/.." && pwd)"
CONF="$APP_DIR/.runtime/install.conf"
[ -f "$CONF" ] || { echo "Not installed yet. Run: bash $APP_DIR/install.sh" >&2; exit 1; }
# shellcheck source=/dev/null
. "$CONF"

UNITS=(ai-receptionist-backend.service ai-receptionist-web.service)
URL="http://localhost:$FRONTEND_PORT"
LOG_DIR="$APP_DIR/.runtime/logs"
PID_DIR="$APP_DIR/.runtime/pids"
SUDO=""; [ "$(id -u)" -eq 0 ] || SUDO="sudo"

use_systemd() { [ "$HAS_SYSTEMD" = 1 ] && [ -f /etc/systemd/system/ai-receptionist-backend.service ]; }

# ---------- without systemd: plain background processes ----------
bg_running() { [ -f "$PID_DIR/$1.pid" ] && kill -0 "$(cat "$PID_DIR/$1.pid")" 2>/dev/null; }
bg_start() {
  mkdir -p "$LOG_DIR" "$PID_DIR"
  if ! bg_running backend; then
    (cd "$BACKEND_DIR" && PYTHONUNBUFFERED=1 nohup "$VENV_DIR/bin/python" -m uvicorn main:app \
        --host 127.0.0.1 --port "$BACKEND_PORT" >>"$LOG_DIR/backend.log" 2>&1 & echo $! >"$PID_DIR/backend.pid")
  fi
  if ! bg_running web; then
    (cd "$APP_DIR" && PATH="$NODE_BIN:$PATH" AI_BACKEND_PORT="$BACKEND_PORT" nohup "$NODE_BIN/node" node_modules/vite/bin/vite.js preview \
        --host 0.0.0.0 --port "$FRONTEND_PORT" --strictPort >>"$LOG_DIR/web.log" 2>&1 & echo $! >"$PID_DIR/web.pid")
  fi
}
bg_stop() {
  for n in web backend; do
    if bg_running "$n"; then
      kill "$(cat "$PID_DIR/$n.pid")" 2>/dev/null || true
      for _ in $(seq 1 20); do bg_running "$n" || break; sleep 0.5; done
    fi
    rm -f "$PID_DIR/$n.pid"
  done
}

health() {
  if curl -fsS "http://127.0.0.1:$BACKEND_PORT/health" >/dev/null 2>&1; then echo "  Backend   : running  (http://localhost:$BACKEND_PORT)"; else echo "  Backend   : NOT answering"; fi
  if curl -fsS "http://127.0.0.1:$FRONTEND_PORT/" >/dev/null 2>&1; then echo "  Dashboard : running  ($URL)"; else echo "  Dashboard : NOT answering"; fi
}

cmd="${1:-status}"
case "$cmd" in
  start)
    if use_systemd; then $SUDO systemctl start "${UNITS[@]}"; else bg_start; fi
    echo "Starting... open $URL" ;;
  stop)
    if use_systemd; then $SUDO systemctl stop "${UNITS[@]}"; else bg_stop; fi
    echo "Stopped." ;;
  restart)
    if use_systemd; then $SUDO systemctl restart "${UNITS[@]}"; else bg_stop; bg_start; fi
    echo "Restarted. open $URL" ;;
  status)
    if use_systemd; then
      systemctl --no-pager --lines=0 status "${UNITS[@]}" 2>/dev/null | grep -E '^●|Active:' || true
    fi
    health ;;
  logs)
    if use_systemd; then exec journalctl -f -n 100 -u ai-receptionist-backend -u ai-receptionist-web
    else mkdir -p "$LOG_DIR"; touch "$LOG_DIR/backend.log" "$LOG_DIR/web.log"; exec tail -n 100 -f "$LOG_DIR/backend.log" "$LOG_DIR/web.log"; fi ;;
  open)
    # Start it first if it isn't running (e.g. clicked the desktop icon after "stop").
    if ! curl -fsS "http://127.0.0.1:$FRONTEND_PORT/" >/dev/null 2>&1; then
      if use_systemd; then
        # The desktop icon has no terminal to ask for a password: try pkexec there.
        if [ -t 0 ]; then $SUDO systemctl start "${UNITS[@]}"; else pkexec systemctl start "${UNITS[@]}" 2>/dev/null || true; fi
      else bg_start; fi
      for _ in $(seq 1 30); do curl -fsS "http://127.0.0.1:$FRONTEND_PORT/" >/dev/null 2>&1 && break; sleep 1; done
    fi
    xdg-open "$URL" >/dev/null 2>&1 || echo "Open $URL in your browser." ;;
  crm)
    cd "$APP_DIR" && exec "$VENV_DIR/bin/python" mock-crm/server.py ;;
  update)
    exec bash "$APP_DIR/install.sh" ;;
  uninstall)
    echo "This removes the background services, the 'ai-receptionist' command and the shortcuts."
    echo "Your project folder, settings (.env), data and database are kept."
    read -r -p "Continue? [y/N] " a; [[ "$a" =~ ^[Yy] ]] || exit 0
    if use_systemd; then
      $SUDO systemctl disable --now "${UNITS[@]}" 2>/dev/null || true
      $SUDO rm -f /etc/systemd/system/ai-receptionist-backend.service /etc/systemd/system/ai-receptionist-web.service
      $SUDO systemctl daemon-reload
    else
      bg_stop
    fi
    $SUDO rm -f /usr/local/bin/ai-receptionist
    home="$(getent passwd "$RUN_USER" | cut -d: -f6)"
    desk="$(sudo -u "$RUN_USER" sh -c 'command -v xdg-user-dir >/dev/null && xdg-user-dir DESKTOP || echo "$HOME/Desktop"' 2>/dev/null || echo "$home/Desktop")"
    $SUDO rm -f "$home/.local/share/applications/ai-receptionist.desktop" "$desk/ai-receptionist.desktop"
    rm -f "$CONF"
    cat <<EOF
Uninstalled. To also delete the database, run:
  sudo mysql -e "DROP DATABASE ai_receptionist; DROP USER 'ai_receptionist'@'localhost'; DROP USER 'ai_receptionist'@'127.0.0.1';"
Then you can delete the folder: $APP_DIR
EOF
    ;;
  -h|--help|help)
    sed -n '3,14p' "$SELF" | sed 's/^#  \{0,1\}//' ;;
  *)
    echo "Unknown command: $cmd  (try: ai-receptionist help)" >&2; exit 1 ;;
esac
