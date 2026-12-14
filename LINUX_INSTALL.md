# Installing AI Receptionist on Linux

One command installs everything, starts the app, and sets it to start on its
own whenever the computer boots.

## Install

1. Copy the project folder to the Linux machine (git clone, or a zip).
2. Open a terminal in that folder and run:

   ```bash
   bash install.sh
   ```

   Or, in your file manager: right-click `install.sh` → **Run as a Program**
   (on some desktops: Properties → Permissions → "Allow executing" first).

3. Type your password when asked. When it's done (5–15 minutes the first
   time, mostly downloads) it prints the address to open, for example
   **http://192.168.1.50:3010**. Open it from any computer on your network
   and sign in. Only port 3010 needs to be reachable: the dashboard passes
   API requests on to the backend, which stays private to the server.

Then put your API keys in `python-backend/.env` (for example
`OPENAI_API_KEY`) and run `ai-receptionist restart`.

### What the installer does

| Step | What |
|---|---|
| System packages | curl, unzip, Python 3, build tools, **MariaDB** (via apt, dnf, yum, pacman or zypper) |
| Database | Starts MariaDB, creates the `ai_receptionist` database and a user with a random password, and writes `DATABASE_URL` into `python-backend/.env` |
| Python | Uses system Python 3.10–3.12; if yours is newer/older it downloads a private Python 3.12 into `.runtime/` |
| Backend | Creates `python-backend/.venv-linux` and installs `requirements.txt` |
| Speech models | Downloads Vosk (68 MB) and Whisper small.en (~480 MB) into `python-backend/models/` if missing |
| Dashboard | Uses Node.js 20+ if installed, otherwise downloads Node.js 22 into `.runtime/`; runs `npm ci` and `npm run build` |
| Services | `ai-receptionist-backend` (port 8010, this machine only) and `ai-receptionist-web` (port 3010, open to your network; opens it in the firewall if ufw/firewalld is on) as systemd services, running as your user |
| Shortcuts | `ai-receptionist` command, an app-menu entry and a desktop icon |

Running `install.sh` again is safe: it updates packages, rebuilds the
dashboard and keeps your `.env`, data and database.

**Supported:** Ubuntu 22.04+, Debian 11+, Linux Mint, Fedora, RHEL/Rocky/Alma 9,
Arch/Manjaro, openSUSE — 64-bit Intel/AMD or ARM.

### Options

```bash
SKIP_MODELS=1 bash install.sh                  # skip the 530 MB speech models
MYSQL_ROOT_PASSWORD='secret' bash install.sh   # your MariaDB/MySQL root has a password
NO_BROWSER=1 bash install.sh                   # don't open the browser at the end
```

## Everyday use

```bash
ai-receptionist status      # is it running?
ai-receptionist restart     # after editing python-backend/.env
ai-receptionist logs        # live logs (Ctrl+C to leave)
ai-receptionist stop
ai-receptionist start
ai-receptionist open        # open the dashboard
ai-receptionist crm         # Mock CRM test server on port 8100
ai-receptionist update      # after pulling new code
ai-receptionist uninstall   # removes services/shortcuts, keeps your data
```

## Using it from another computer

For security the API only answers requests from the same machine. On a
headless server, reach the dashboard through an SSH tunnel:

```bash
ssh -L 3000:localhost:3010 -L 8000:localhost:8010 user@your-server
```

then open http://localhost:3010 on your own computer.

## Moving from Windows

Copying the whole folder from Windows is fine: the installer ignores the
Windows `.venv` and replaces the Windows `node_modules`. To keep your data,
also copy `python-backend/data/` and export/import the MySQL database:

```bash
# on Windows (XAMPP shell):  mysqldump -u root ai_receptionist > backup.sql
# on Linux, after install:
sudo mysql ai_receptionist < backup.sql
```

## Troubleshooting

- **Something failed during install** — read the red message, fix it, and run
  `bash install.sh` again.
- **Dashboard says the backend is not reachable** — `ai-receptionist logs`
  shows why (often a missing key in `.env` or the database not running:
  `sudo systemctl status mariadb`).
- **Port 3000 or 8000 already in use** — stop the other program, then
  `ai-receptionist restart`.
- **WSL / containers without systemd** — the app runs in the background but
  won't start at boot; run `ai-receptionist start` after each restart.
