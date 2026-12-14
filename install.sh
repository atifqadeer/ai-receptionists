#!/usr/bin/env bash
# ============================================================
#  AI Receptionist - one-click installer for Linux
#
#  Run it from the project folder:
#      bash install.sh
#  (or right-click install.sh > "Run as program" in your file manager)
#
#  It installs everything the app needs, sets it up to start on its own
#  when the computer boots, and prints the address to open:
#      Dashboard  http://<this-server's-IP>:3010   (from any computer on the network)
#  The backend API (port 8010) stays private to this machine; the dashboard
#  passes its requests on, so only port 3010 needs to be reachable.
#
#  Safe to run again: it updates what is there and keeps your data.
#
#  Options (environment variables):
#      SKIP_MODELS=1           don't download the speech models (~530 MB)
#      MYSQL_ROOT_PASSWORD=..  if your MySQL/MariaDB root user has a password
#      NO_BROWSER=1            don't open the browser at the end
# ============================================================
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKEND_DIR="$APP_DIR/python-backend"
RUNTIME_DIR="$APP_DIR/.runtime"
VENV_DIR="$BACKEND_DIR/.venv-linux"   # separate from the Windows .venv
NODE_MAJOR=22
DB_NAME="ai_receptionist"
DB_USER="ai_receptionist"
FRONTEND_PORT=3010
BACKEND_PORT=8010

# ---------- output helpers ----------
if [ -t 1 ]; then B=$'\e[1m'; G=$'\e[32m'; Y=$'\e[33m'; R=$'\e[31m'; N=$'\e[0m'; else B=; G=; Y=; R=; N=; fi
step() { printf '\n%s==> %s%s\n' "$B" "$*" "$N"; }
ok()   { printf '%s  ✔ %s%s\n' "$G" "$*" "$N"; }
warn() { printf '%s  ! %s%s\n' "$Y" "$*" "$N"; }
die()  { printf '\n%s  ✖ %s%s\n' "$R" "$*" "$N" >&2; pause_if_gui; exit 1; }
pause_if_gui() { if [ ! -t 0 ] && [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]; then sleep 15; fi; }
trap 'die "Install stopped at line $LINENO. Fix the error above and run install.sh again."' ERR

# Double-clicked without a terminal? Re-open in one so the user sees progress.
if [ ! -t 1 ] && [ -z "${AIR_IN_TERMINAL:-}" ] && [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]; then
  export AIR_IN_TERMINAL=1
  for term in x-terminal-emulator gnome-terminal konsole xfce4-terminal mate-terminal xterm; do
    if command -v "$term" >/dev/null 2>&1; then
      case "$term" in
        gnome-terminal) exec gnome-terminal -- bash "$APP_DIR/install.sh" ;;
        *)              exec "$term" -e bash "$APP_DIR/install.sh" ;;
      esac
    fi
  done
fi

# ---------- who runs what ----------
if [ "$(id -u)" -eq 0 ]; then
  SUDO=""
  RUN_USER="$(stat -c %U "$APP_DIR")"          # the app runs as the folder's owner
else
  command -v sudo >/dev/null 2>&1 || die "sudo is needed to install system packages. Install sudo, or run this script as root."
  SUDO="sudo"
  RUN_USER="$(id -un)"
fi
RUN_GROUP="$(id -gn "$RUN_USER")"
RUN_HOME="$(getent passwd "$RUN_USER" | cut -d: -f6)"

as_user() {   # run a command as the app user, from any starting user
  if [ "$(id -un)" = "$RUN_USER" ]; then "$@"; else sudo -u "$RUN_USER" -H "$@"; fi
}

echo "${B}AI Receptionist - Linux installer${N}"
echo "  Folder : $APP_DIR"
echo "  Runs as: $RUN_USER"
[ -n "$SUDO" ] && { echo; echo "You may be asked for your password (for installing system packages)."; $SUDO -v; }

TMP_DIR="$RUNTIME_DIR/tmp"
as_user mkdir -p "$RUNTIME_DIR" "$TMP_DIR"

case "$(uname -m)" in
  x86_64|amd64)  NODE_ARCH="x64" ;;
  aarch64|arm64) NODE_ARCH="arm64" ;;
  *) die "Unsupported processor: $(uname -m). This installer supports 64-bit Intel/AMD and ARM." ;;
esac

# ============================================================
step "1/8  Installing system packages"
# ============================================================
if   command -v apt-get >/dev/null 2>&1; then PM=apt
elif command -v dnf     >/dev/null 2>&1; then PM=dnf
elif command -v yum     >/dev/null 2>&1; then PM=yum
elif command -v pacman  >/dev/null 2>&1; then PM=pacman
elif command -v zypper  >/dev/null 2>&1; then PM=zypper
else die "No supported package manager found (apt, dnf, yum, pacman, zypper)."; fi

case "$PM" in
  apt)
    $SUDO env DEBIAN_FRONTEND=noninteractive apt-get update -y
    $SUDO env DEBIAN_FRONTEND=noninteractive apt-get install -y \
      curl ca-certificates tar xz-utils unzip python3 python3-venv python3-dev build-essential mariadb-server ;;
  dnf|yum)
    $SUDO "$PM" install -y curl ca-certificates tar xz unzip python3 python3-devel gcc gcc-c++ mariadb-server ;;
  pacman)
    $SUDO pacman -Sy --needed --noconfirm curl ca-certificates tar xz unzip python base-devel mariadb
    if [ ! -d /var/lib/mysql/mysql ]; then
      $SUDO mariadb-install-db --user=mysql --basedir=/usr --datadir=/var/lib/mysql >/dev/null
    fi ;;
  zypper)
    $SUDO zypper --non-interactive install curl ca-certificates tar xz unzip python3 python3-devel gcc gcc-c++ mariadb ;;
esac
ok "System packages ready ($PM)"

HAS_SYSTEMD=0
if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then HAS_SYSTEMD=1; fi

# ============================================================
step "2/8  Starting the database (MariaDB)"
# ============================================================
DB_SERVICE=""
if [ "$HAS_SYSTEMD" = 1 ]; then
  for s in mariadb mysql mysqld; do
    if systemctl cat "$s.service" >/dev/null 2>&1; then DB_SERVICE="$s"; break; fi
  done
  [ -n "$DB_SERVICE" ] || die "MariaDB was installed but its service was not found."
  $SUDO systemctl enable --now "$DB_SERVICE" >/dev/null
else
  # No systemd (e.g. WSL without systemd, containers): start it the old way.
  $SUDO service mariadb start 2>/dev/null || $SUDO service mysql start 2>/dev/null || true
fi
for _ in $(seq 1 30); do
  if $SUDO mysqladmin ${MYSQL_ROOT_PASSWORD:+-p"$MYSQL_ROOT_PASSWORD"} -u root ping >/dev/null 2>&1; then break; fi
  sleep 1
done
$SUDO mysqladmin ${MYSQL_ROOT_PASSWORD:+-p"$MYSQL_ROOT_PASSWORD"} -u root ping >/dev/null 2>&1 \
  || die "Can't reach MariaDB as root. If root has a password, run: MYSQL_ROOT_PASSWORD='...' bash install.sh"
ok "MariaDB is running"

# ============================================================
step "3/8  Choosing Python"
# ============================================================
PYTHON=""
for p in python3.12 python3.11 python3.10 python3; do
  if command -v "$p" >/dev/null 2>&1 && "$p" -c 'import sys; sys.exit(0 if (3,10) <= sys.version_info[:2] <= (3,12) else 1)' 2>/dev/null; then
    PYTHON="$(command -v "$p")"; break
  fi
done
USE_UV=0
if [ -z "$PYTHON" ]; then
  # The pinned packages need Python 3.10-3.12. Fetch a private Python 3.12 with uv.
  warn "System Python is $(python3 --version 2>&1 | cut -d' ' -f2); the app needs 3.10-3.12. Downloading a private Python 3.12..."
  as_user mkdir -p "$RUNTIME_DIR/uv"
  if [ ! -x "$RUNTIME_DIR/uv/uv" ]; then
    as_user sh -c "curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR='$RUNTIME_DIR/uv' UV_NO_MODIFY_PATH=1 sh" >/dev/null
  fi
  USE_UV=1
  ok "Using a private Python 3.12"
else
  ok "Using $PYTHON ($("$PYTHON" --version 2>&1))"
fi

# ============================================================
step "4/8  Installing the backend (Python packages)"
# ============================================================
if [ -d "$VENV_DIR" ] && ! "$VENV_DIR/bin/python" -c 'import sys' >/dev/null 2>&1; then
  as_user rm -rf "$VENV_DIR"   # broken or from another machine: rebuild it
fi
if [ ! -x "$VENV_DIR/bin/python" ]; then
  if [ "$USE_UV" = 1 ]; then
    as_user env UV_PYTHON_INSTALL_DIR="$RUNTIME_DIR/python" "$RUNTIME_DIR/uv/uv" venv --seed --python 3.12 "$VENV_DIR" >/dev/null
  else
    as_user "$PYTHON" -m venv "$VENV_DIR"
  fi
fi
as_user "$VENV_DIR/bin/python" -m pip install --upgrade pip wheel >/dev/null
as_user "$VENV_DIR/bin/python" -m pip install -r "$BACKEND_DIR/requirements.txt"
ok "Backend packages installed"

# ---------- database user + .env ----------
ENV_FILE="$BACKEND_DIR/.env"
if [ ! -f "$ENV_FILE" ]; then
  as_user cp "$BACKEND_DIR/.env.example" "$ENV_FILE"
  ok "Created python-backend/.env from .env.example"
fi
# Reuse the password from an earlier run, so re-installing doesn't break anything.
DB_PASS="$("$VENV_DIR/bin/python" - "$ENV_FILE" "$DB_USER" <<'PY'
import re, sys
text = open(sys.argv[1], encoding="utf-8").read()
m = re.search(r"^DATABASE_URL=mysql\+pymysql://" + re.escape(sys.argv[2]) + r":([A-Za-z0-9]+)@", text, re.M)
print(m.group(1) if m else "")
PY
)"
[ -n "$DB_PASS" ] || DB_PASS="$("$VENV_DIR/bin/python" -c 'import secrets; print(secrets.token_hex(16))')"

$SUDO mysql -u root ${MYSQL_ROOT_PASSWORD:+-p"$MYSQL_ROOT_PASSWORD"} <<SQL
CREATE DATABASE IF NOT EXISTS \`$DB_NAME\` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE USER IF NOT EXISTS '$DB_USER'@'localhost' IDENTIFIED BY '$DB_PASS';
CREATE USER IF NOT EXISTS '$DB_USER'@'127.0.0.1' IDENTIFIED BY '$DB_PASS';
ALTER USER '$DB_USER'@'localhost' IDENTIFIED BY '$DB_PASS';
ALTER USER '$DB_USER'@'127.0.0.1' IDENTIFIED BY '$DB_PASS';
GRANT ALL PRIVILEGES ON \`$DB_NAME\`.* TO '$DB_USER'@'localhost';
GRANT ALL PRIVILEGES ON \`$DB_NAME\`.* TO '$DB_USER'@'127.0.0.1';
FLUSH PRIVILEGES;
SQL

# Point the app at that user. Only a root login (the Windows/XAMPP default) or
# our own user is replaced; a DATABASE_URL you set to another server is kept.
as_user "$VENV_DIR/bin/python" - "$ENV_FILE" "$DB_USER" "$DB_PASS" "$DB_NAME" <<'PY'
import re, sys
path, user, pw, db = sys.argv[1:5]
text = open(path, encoding="utf-8").read()
new_url = f"mysql+pymysql://{user}:{pw}@127.0.0.1:3306/{db}?charset=utf8mb4"
def fix(m):
    cur = m.group(1)
    if cur.startswith("mysql+pymysql://root:") or cur.startswith(f"mysql+pymysql://{user}:") or not cur.strip():
        return f"DATABASE_URL={new_url}"
    return m.group(0)
text, n = re.subn(r"^DATABASE_URL=(.*)$", fix, text, count=1, flags=re.M)
if n == 0:
    text += f"\nDATABASE_URL={new_url}\n"
# The API only answers this computer anyway; don't listen on the network.
text = re.sub(r"^APP_HOST=.*$", "APP_HOST=127.0.0.1", text, flags=re.M)
open(path, "w", encoding="utf-8", newline="\n").write(text)
PY
chmod 600 "$ENV_FILE"
ok "Database '$DB_NAME' and user '$DB_USER' ready (password saved in python-backend/.env)"

# ============================================================
step "5/8  Speech models"
# ============================================================
MODELS_DIR="$BACKEND_DIR/models"
as_user mkdir -p "$MODELS_DIR"
if [ "${SKIP_MODELS:-0}" = 1 ]; then
  warn "Skipped (SKIP_MODELS=1). SIP calls need them; run install.sh again without it later."
else
  if [ ! -d "$MODELS_DIR/vosk-model-small-en-us-0.15" ]; then
    echo "  Downloading Vosk model (68 MB)..."
    TMPZIP="$TMP_DIR/vosk-model.zip"
    as_user curl -fL --progress-bar -o "$TMPZIP" https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip
    as_user unzip -qo "$TMPZIP" -d "$MODELS_DIR"
    as_user rm -f "$TMPZIP"
  fi
  ok "Vosk model ready"
  if [ ! -f "$MODELS_DIR/whisper-small.en/model.bin" ]; then
    echo "  Downloading Whisper model (~480 MB, this can take a few minutes)..."
    as_user "$VENV_DIR/bin/python" -c "from huggingface_hub import snapshot_download; snapshot_download('Systran/faster-whisper-small.en', local_dir='$MODELS_DIR/whisper-small.en')"
  fi
  ok "Whisper model ready"
fi

# ============================================================
step "6/8  Installing the dashboard (Node.js + build)"
# ============================================================
NODE_BIN=""
if command -v node >/dev/null 2>&1 && [ "$(node -p 'process.versions.node.split(".")[0]' 2>/dev/null || echo 0)" -ge 20 ]; then
  NODE_BIN="$(dirname "$(command -v node)")"
  ok "Using system Node.js $(node --version)"
else
  NODE_DIR="$RUNTIME_DIR/node"
  if [ ! -x "$NODE_DIR/bin/node" ] || [ "$("$NODE_DIR/bin/node" -p 'process.versions.node.split(".")[0]')" != "$NODE_MAJOR" ]; then
    echo "  Downloading Node.js $NODE_MAJOR LTS..."
    BASE="https://nodejs.org/dist/latest-v$NODE_MAJOR.x"
    SUMS="$(curl -fsSL "$BASE/SHASUMS256.txt")"
    FILE="$(printf '%s\n' "$SUMS" | awk '{print $2}' | grep -m1 -E "^node-v[0-9.]+-linux-$NODE_ARCH\.tar\.xz$" || true)"
    [ -n "$FILE" ] || die "Could not find a Node.js download for linux-$NODE_ARCH."
    as_user curl -fL --progress-bar -o "$TMP_DIR/$FILE" "$BASE/$FILE"
    (cd "$TMP_DIR" && printf '%s\n' "$SUMS" | grep " $FILE\$" | sha256sum -c - >/dev/null) || die "Node.js download is corrupt (checksum mismatch)."
    as_user rm -rf "$NODE_DIR"
    as_user mkdir -p "$NODE_DIR"
    as_user tar -xJf "$TMP_DIR/$FILE" -C "$NODE_DIR" --strip-components=1
    as_user rm -f "$TMP_DIR/$FILE"
  fi
  NODE_BIN="$NODE_DIR/bin"
  ok "Using private Node.js $("$NODE_BIN/node" --version)"
fi
export PATH="$NODE_BIN:$PATH"

cd "$APP_DIR"
# node_modules copied from Windows holds Windows-only binaries: npm ci replaces it.
if ! as_user env PATH="$PATH" npm ci --no-audit --no-fund; then
  warn "npm ci failed; trying npm install"
  as_user env PATH="$PATH" npm install --no-audit --no-fund
fi
# VITE_SAME_ORIGIN_API=1: the dashboard calls the API at its own address
# (vite.config.js passes it on), so it works from other computers.
if ! as_user env PATH="$PATH" VITE_SAME_ORIGIN_API=1 npm run build; then
  # Known npm bug with optional native packages (rollup/esbuild): reinstall once.
  warn "Build failed; reinstalling packages and retrying once"
  as_user rm -rf node_modules
  as_user env PATH="$PATH" npm install --no-audit --no-fund
  as_user env PATH="$PATH" VITE_SAME_ORIGIN_API=1 npm run build
fi
ok "Dashboard built (dist/)"

# ============================================================
step "7/8  Setting it up to run in the background"
# ============================================================
CTL="$APP_DIR/linux/ai-receptionist.sh"
chmod +x "$CTL" "$APP_DIR/install.sh"
# Settings the control script reads (written fresh on every install).
as_user tee "$RUNTIME_DIR/install.conf" >/dev/null <<CONF
APP_DIR="$APP_DIR"
BACKEND_DIR="$BACKEND_DIR"
VENV_DIR="$VENV_DIR"
NODE_BIN="$NODE_BIN"
RUN_USER="$RUN_USER"
FRONTEND_PORT="$FRONTEND_PORT"
BACKEND_PORT="$BACKEND_PORT"
HAS_SYSTEMD="$HAS_SYSTEMD"
DB_SERVICE="$DB_SERVICE"
CONF
$SUDO ln -sf "$CTL" /usr/local/bin/ai-receptionist
ok "Command installed: ai-receptionist (start | stop | restart | status | logs | open | uninstall)"

if [ "$HAS_SYSTEMD" = 1 ]; then
  DB_DEP=""
  [ -n "$DB_SERVICE" ] && DB_DEP="$DB_SERVICE.service"
  $SUDO tee /etc/systemd/system/ai-receptionist-backend.service >/dev/null <<UNIT
[Unit]
Description=AI Receptionist - backend API (port $BACKEND_PORT)
After=network-online.target $DB_DEP
Wants=network-online.target $DB_DEP

[Service]
Type=simple
User=$RUN_USER
Group=$RUN_GROUP
WorkingDirectory=$BACKEND_DIR
Environment=PYTHONUNBUFFERED=1
ExecStart=$VENV_DIR/bin/python -m uvicorn main:app --host 127.0.0.1 --port $BACKEND_PORT
Restart=on-failure
RestartSec=5
TimeoutStopSec=20

[Install]
WantedBy=multi-user.target
UNIT
  $SUDO tee /etc/systemd/system/ai-receptionist-web.service >/dev/null <<UNIT
[Unit]
Description=AI Receptionist - dashboard (port $FRONTEND_PORT)
After=network.target ai-receptionist-backend.service

[Service]
Type=simple
User=$RUN_USER
Group=$RUN_GROUP
WorkingDirectory=$APP_DIR
Environment=PATH=$NODE_BIN:/usr/local/bin:/usr/bin:/bin
Environment=AI_BACKEND_PORT=$BACKEND_PORT
ExecStart=$NODE_BIN/node $APP_DIR/node_modules/vite/bin/vite.js preview --host 0.0.0.0 --port $FRONTEND_PORT --strictPort
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
UNIT
  $SUDO systemctl daemon-reload
  $SUDO systemctl enable ai-receptionist-backend.service ai-receptionist-web.service >/dev/null 2>&1
  $SUDO systemctl restart ai-receptionist-backend.service ai-receptionist-web.service
  ok "Services installed and started (they start on their own at boot)"
else
  warn "systemd not found: the app won't start on its own at boot. Start it with: ai-receptionist start"
  as_user "$CTL" restart >/dev/null
  ok "Started in the background"
fi

# ---------- firewall: let other computers reach the dashboard ----------
if command -v ufw >/dev/null 2>&1 && $SUDO ufw status 2>/dev/null | grep -q "Status: active"; then
  $SUDO ufw allow "$FRONTEND_PORT/tcp" >/dev/null && ok "Firewall (ufw): opened port $FRONTEND_PORT"
elif command -v firewall-cmd >/dev/null 2>&1 && $SUDO firewall-cmd --state >/dev/null 2>&1; then
  $SUDO firewall-cmd --permanent --add-port="$FRONTEND_PORT/tcp" >/dev/null \
    && $SUDO firewall-cmd --reload >/dev/null && ok "Firewall (firewalld): opened port $FRONTEND_PORT"
fi

# ---------- app menu + desktop icon ----------
if [ -n "$RUN_HOME" ] && [ -d "$RUN_HOME" ]; then
  APPS_DIR="$RUN_HOME/.local/share/applications"
  as_user mkdir -p "$APPS_DIR"
  as_user tee "$APPS_DIR/ai-receptionist.desktop" >/dev/null <<DESK
[Desktop Entry]
Type=Application
Name=AI Receptionist
Comment=Open the AI Receptionist dashboard
Exec=$CTL open
Icon=$APP_DIR/linux/icon.svg
Terminal=false
Categories=Office;Network;
DESK
  as_user chmod +x "$APPS_DIR/ai-receptionist.desktop"
  DESKTOP_DIR="$(as_user sh -c 'command -v xdg-user-dir >/dev/null && xdg-user-dir DESKTOP || echo "$HOME/Desktop"' 2>/dev/null || true)"
  if [ -n "$DESKTOP_DIR" ] && [ -d "$DESKTOP_DIR" ]; then
    as_user cp "$APPS_DIR/ai-receptionist.desktop" "$DESKTOP_DIR/ai-receptionist.desktop"
    as_user chmod +x "$DESKTOP_DIR/ai-receptionist.desktop"
    as_user gio set "$DESKTOP_DIR/ai-receptionist.desktop" metadata::trusted true >/dev/null 2>&1 || true
  fi
  ok "Added 'AI Receptionist' to the app menu and desktop"
fi

# ============================================================
step "8/8  Checking that it works"
# ============================================================
up=0
for _ in $(seq 1 90); do
  if curl -fsS "http://127.0.0.1:$BACKEND_PORT/health" >/dev/null 2>&1 \
     && curl -fsS "http://127.0.0.1:$FRONTEND_PORT/" >/dev/null 2>&1; then up=1; break; fi
  sleep 1
done
trap - ERR
if [ "$up" = 1 ]; then
  ok "Backend and dashboard are answering"
else
  warn "The app has not answered yet. The last log lines:"
  if [ "$HAS_SYSTEMD" = 1 ]; then
    $SUDO journalctl --no-pager -n 25 -u ai-receptionist-backend -u ai-receptionist-web 2>/dev/null || true
  else
    tail -n 25 "$RUNTIME_DIR/logs/backend.log" "$RUNTIME_DIR/logs/web.log" 2>/dev/null || true
  fi
  warn "More with: ai-receptionist logs"
fi
SERVER_IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
[ -n "$SERVER_IP" ] || SERVER_IP="<this-server's-IP>"

cat <<DONE

${G}${B}AI Receptionist is installed.${N}

  Dashboard : http://$SERVER_IP:$FRONTEND_PORT   (open it from any computer on your network)
             http://localhost:$FRONTEND_PORT   (on this machine)
  Settings  : $ENV_FILE   (add your OPENAI_API_KEY etc., then: ai-receptionist restart)

  ai-receptionist status | restart | logs | stop | uninstall

DONE

if [ "${NO_BROWSER:-0}" != 1 ] && [ "$up" = 1 ] && [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ] && [ "$(id -un)" = "$RUN_USER" ]; then
  xdg-open "http://localhost:$FRONTEND_PORT" >/dev/null 2>&1 || true
fi
pause_if_gui
