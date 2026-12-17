# Monitor

A **consent-based, multi-user activity logger**. Each participant installs an
**agent** on their own Windows machine. While they're logged in, it records the
focused window and how long it was in focus, idle gaps and running apps, all as
text. Events sync to a central **server** with a web dashboard. A regular user
sees only their own activity. An admin sees everyone's.

The agent records nothing until its user accepts the consent notice and logs in,
and nothing after they log out. There are no keystrokes, screenshots or hidden installs.
The full spec and rules are in [CLAUDE.md](CLAUDE.md).

| Phase | What | State |
|---|---|---|
| 0 | Scaffold, schemas | done |
| 1 | Windows collector → local buffer | done |
| 2 | Server, auth, roles, sync, dashboard | done |
| 3 | Browser tabs: Chrome, Edge, Brave, Firefox (extension + native host) | done |
| 4 | PowerShell history with secret redaction | done |
| 5A | HTTPS, background agent (Task Scheduler), admin force-logout, install guide | done |
| 5B | CSV export, charts | done |
| X-A | macOS / Linux collector + zsh/bash history | done |
| X-B | macOS / Linux browser host + launchd / systemd background service | done |
| P | Packages: one CLI, PyInstaller builds, per-OS installers | done |
| 6 | Tray app, notifications, admin user management, Windows `setup.exe` | done |

## Install for friends (no Python needed)

The person running the server builds one package per OS (see
[Build the packages](#build-the-packages)) and sends it with the **server address**
(`https://…`) and either your **username and password** or an **invite code**
(then you create your own account: **Create account…** in the login window), and,
only for a LAN test server, **`ca.pem`**. Every package runs the same `setup`: it asks for the server address,
connects your browsers, installs the background start-up, and then shows the
**consent notice** and the **login**. Nothing is recorded before you accept and log
in, and nothing after you log out.

**What you see afterwards, on every OS:** as soon as you log in, recording starts and
a notification says **"Monitoring started"**. The **Monitor icon** sits in the
system tray (Windows: click the **^** next to the clock if it's hidden; macOS: the
menu bar; Linux: your panel's tray). Its dot shows the state: **green** = recording,
**amber** = paused, **gray** = logged out. Its menu has **Pause / Resume
recording**, **Log out**, **Log in…**, **Open dashboard** and **Quit Monitor**.
Pausing or logging out stops recording at once and notifies "Monitoring paused".
If your login ends without you (it expired, you changed your password, or the admin
ended it), you get "Please log in again". It all starts by itself at every sign-in.

These builds aren't signed with paid certificates, so Windows and macOS warn the
first time. That's expected; the steps below say exactly what to click.

### Windows (`monitor-agent-<version>-windows-setup.exe`)

1. Double-click the setup file. **"Windows protected your PC"** (SmartScreen) →
   **More info** → **Run anyway**.
2. Click **Install** (no admin rights; it goes to `%LOCALAPPDATA%\Programs\Monitor`),
   keep **"Set up the agent now"** ticked and click **Finish**.
3. Enter the server address (and `ca.pem` only if you were sent one). Then the
   notice: **I agree**, then log in. The tray icon turns green.

Remove it in **Settings → Apps → Installed apps → Monitor Agent**.

### Windows, from the zip (`monitor-agent-<version>-windows-x64.zip`)

1. Optional, fewer warnings: right-click the zip → **Properties** → tick **Unblock** → OK.
2. Right-click → **Extract All**, open the folder, double-click **`install.cmd`**.
   - "Do you want to run this file?" → **Run**.
   - **"Windows protected your PC"** (SmartScreen) → **More info** → **Run anyway**.
3. A console window installs to `%LOCALAPPDATA%\Programs\Monitor` (no admin rights)
   and asks for the server address. Then the notice opens: **I agree**, then log in.

It starts at every sign-in. Remove it in **Settings → Apps → Installed apps →
Monitor Agent**. A PowerShell user can pass everything at once:
`.\install.cmd -ServerUrl https://monitor.example.com [-CaFile .\ca.pem]`.

### macOS (`monitor-agent-<version>-macos-<arch>.dmg`)

1. Open the `.dmg` and drag **Monitor Agent** onto **Applications**.
2. Open **Applications** and double-click **Monitor Agent**. macOS says it can't
   check it for malicious software (it isn't notarized):
   - **macOS 15+**: click **Done**, open **System Settings → Privacy & Security**,
     scroll to "“Monitor Agent” was blocked…", click **Open Anyway**, enter your
     password, then **Open**.
   - **macOS 14 and earlier**: Control-click the app → **Open** → **Open**.
3. Enter the server address. Then the notice: **I agree**, then log in.
4. For window titles, allow **System Settings → Privacy & Security → Screen
   Recording → Monitor Agent** (it never captures the screen; it's how macOS gates
   titles).

The app has no window or Dock icon. Download the arm64 build for Apple Silicon and
x86_64 for Intel Macs.

### Linux (`monitor-agent-<version>-linux-x86_64.tar.gz`)

```bash
tar xzf monitor-agent-*-linux-*.tar.gz && cd monitor-agent-*/
./install.sh            # or: ./install.sh --server-url https://monitor.example.com
```

It installs to `~/.local/lib/monitor-agent` (command `monitor-agent` in
`~/.local/bin`), asks for the server address, and starts a systemd user service that
shows the notice and the login. Focus time needs an X11 session (on Wayland only
running apps and shell history are recorded). Remove with `./install.sh --uninstall`
(add `--remove-data` to withdraw consent and delete the data).

### Browser tabs, the same on every OS

The installer already connected the agent to every installed browser (the extension
IDs are fixed). Load the extension from the package's `extension` folder; copy it
somewhere permanent first:
- **Chrome / Edge / Brave / Chromium**: `chrome://extensions` → **Developer mode** →
  **Load unpacked** → `extension/chromium`.
- **Firefox**: `about:debugging` → **This Firefox** → **Load Temporary Add-on** →
  `extension/firefox/manifest.json` (temporary: repeat after restarting Firefox).

### Check that it works

- `monitor-agent status` (Windows: `& "$env:LOCALAPPDATA\Programs\Monitor\monitor-agent.exe" status`;
  macOS: `"/Applications/Monitor Agent.app/Contents/MacOS/monitor-agent" status`)
  should say **Logged in: yes**.
- Switch between two apps for a few seconds, wait ~15 s, then open the server address
  in a browser and log in: today's **Window** events and the "focus time" chart show
  them. With the extension loaded, **Source → Browser** shows the sites.

| To… | Command |
|---|---|
| pause / resume | tray menu **Pause / Resume recording** (or `monitor-agent logout` / `login`) |
| stop / start the background agent | `monitor-agent service stop` / `start` |
| change the server | `monitor-agent configure` |
| withdraw consent | `monitor-agent consent --withdraw` |

### Build the packages

Each package is built **on its own OS** (PyInstaller doesn't cross-compile). The
scripts use a separate build venv (`requirements-build.txt` = agent deps +
PyInstaller) and build outside Google Drive. `--dry-run` / `-DryRun` checks
everything and prints the steps without building.

| OS | Command (in `agent/`) | Output |
|---|---|---|
| Windows | `.\packaging\build_windows.ps1` | `%LOCALAPPDATA%\Monitor\build\monitor-agent-<v>-windows-setup.exe` (needs [Inno Setup 6](https://jrsoftware.org/isinfo.php): `winget install --id JRSoftware.InnoSetup -e --scope user`) and `…-windows-x64.zip` |
| macOS | `./packaging/build_macos.sh` | `~/Library/Caches/monitor-build/monitor-agent-<v>-macos-<arch>.dmg` |
| Linux | `./packaging/build_linux.sh` | `~/.cache/monitor-build/monitor-agent-<v>-linux-<arch>.tar.gz` |

- `python packaging/check_build.py --platform <win32|darwin|linux>` checks the spec,
  installer files, versions, the fixed extension ID, the tray icon and that
  pystray / Pillow (and, on macOS, pyobjc UserNotifications) are listed, without
  building.
- **macOS** (on a Mac, Xcode command-line tools + python.org Python 3.11+):
  `git clone https://github.com/leekhithnunna/Moni.git && cd Moni/agent &&
  ./packaging/build_macos.sh` → the `.dmg` above. Build once per architecture
  (arm64 on Apple Silicon, x86_64 on Intel).
- **Linux** (on the oldest distro you support, with `python3-venv` and
  `python3-tk`): `git clone … && cd Moni/agent && ./packaging/build_linux.sh` →
  the tarball (program + `install.sh` + `extension/`).
- Windows ships two programs in one folder: `monitor-agent.exe` (console: commands
  and the browser host, which needs stdin) and `monitor-agentw.exe` (no window: the
  sign-in task). If a host is ever started without a console, it falls back to the
  OS-level stdin handle.
- Linux: build on the oldest distribution you support (glibc), with `python3-tk`.
  macOS: build with python.org Python on each architecture; the app is ad-hoc
  signed, not notarized.
- Signing for real (optional, paid): a Windows code-signing certificate stops
  SmartScreen; an Apple Developer ID + notarization stops Gatekeeper.

## Join as a participant (install guide)

Installing from source, with Python. Most friends should use the packages above.
For friends whose activity will be logged. From the person running the server, get
three things: the **server address** (`https://…`), your **username and password**,
and, only for a LAN test server, a file called **`ca.pem`**. Then follow the section
for your system. Every system works the same way: the agent shows a notice first,
records **nothing** until you accept it and log in, and stops recording when you log
out.

Browser tabs are optional (see [Browser tabs](#browser-tabs-chrome-edge-brave-firefox)).
The Chromium extension has a fixed ID, `ehgecooddbpifehofiaefhjamkhhjaap` (pinned by
the `key` in its manifest), so the commands below use it as is.

### Windows

You need [Python 3.11+](https://www.python.org/downloads/) (tick **Add python.exe to
PATH**) and [Git](https://git-scm.com/download/win). Open **PowerShell** and paste one
block at a time.

```powershell
# 1. Get the code into a normal folder (not Google Drive or OneDrive)
git clone https://github.com/leekhithnunna/Moni.git "$HOME\Monitor"
cd "$HOME\Monitor\agent"

# 2. Create the Python environment (one time, a minute or two)
python -m venv "$env:LOCALAPPDATA\Monitor\venvs\agent"
& "$env:LOCALAPPDATA\Monitor\venvs\agent\Scripts\Activate.ps1"
pip install -r requirements.txt
Copy-Item .env.example .env
```

If PowerShell says running scripts is disabled, run
`Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`, answer **Y**, and repeat step 2.

```powershell
# 3. Point the agent at the server (use the address you were given)
(Get-Content .env) -replace '^MONITOR_SERVER_URL=.*', 'MONITOR_SERVER_URL=https://monitor.example.com' | Set-Content .env
# LAN test server only: save the ca.pem you were sent into this folder, then
(Get-Content .env) -replace '^MONITOR_CA_FILE=.*', 'MONITOR_CA_FILE=./ca.pem' | Set-Content .env
```

```powershell
# 4. Optional, browser tabs (add -Firefox for Firefox)
.\scripts\register_native_host.ps1 -ExtensionId ehgecooddbpifehofiaefhjamkhhjaap
```

```powershell
# 5. First run: read the notice, type  I agree , then log in.
python -m monitor_agent.collector.loop
#    When it says "Recording as <you>", press Ctrl+C.

# 6. Keep it running in the background from now on (starts at every sign-in, no window)
.\scripts\install_agent_task.ps1
```

| To… | Run (in `agent\`, venv active) |
|---|---|
| pause recording | `python -m monitor_agent.auth logout` |
| resume | `python -m monitor_agent.auth login` |
| stop the background agent | `.\scripts\install_agent_task.ps1 -Stop` |
| remove it completely | `.\scripts\install_agent_task.ps1 -Uninstall`, then `python -m monitor_agent.consent --withdraw` |
| check it | `.\scripts\install_agent_task.ps1 -Status` and `data\logs\agent.log` |

### macOS

You need Python 3.11+ **from [python.org](https://www.python.org/downloads/macos/)**
(it includes the Tk toolkit the login window uses; with Homebrew Python, also run
`brew install python-tk`) and Git (`xcode-select --install`). Open **Terminal**.

```bash
# 1–2. Code + Python environment
git clone https://github.com/leekhithnunna/Moni.git ~/Monitor
cd ~/Monitor/agent
python3 -m venv ~/.local/share/monitor/venvs/agent
source ~/.local/share/monitor/venvs/agent/bin/activate
pip install -r requirements.txt
cp .env.example .env

# 3. Point the agent at the server
sed -i '' 's|^MONITOR_SERVER_URL=.*|MONITOR_SERVER_URL=https://monitor.example.com|' .env
# LAN test server only (ca.pem saved in this folder):
sed -i '' 's|^MONITOR_CA_FILE=.*|MONITOR_CA_FILE=./ca.pem|' .env

# 4. Optional, browser tabs: writes the host manifest for every browser you have
python -m monitor_agent.ingest.register_host   # every installed browser, fixed IDs

# 5. First run: notice -> "I agree" -> log in; Ctrl+C once it says "Recording as <you>"
python -m monitor_agent.collector.loop

# 6. Background: a launchd agent that starts at every login
python -m monitor_agent.service install
```

**Window titles need Screen Recording permission.** Without it the agent records
which app is focused but not its window title (it never captures the screen; this is
only how macOS gates reading titles). Open **System Settings → Privacy & Security →
Screen Recording** and turn on your terminal app for step 5. The background agent is
run by Python itself, so after step 6 add the venv's Python there too: click **+**,
press **⌘⇧G**, and paste the path printed by `python -c "import sys,os;
print(os.path.realpath(sys.executable))"`. Then `python -m monitor_agent.service stop`
and `start` so it takes effect.

### Linux

You need Python 3.11+, venv, Tk and Git, e.g. on Debian/Ubuntu:
`sudo apt install python3 python3-venv python3-tk git`
(Fedora: `sudo dnf install python3 python3-tkinter git`). Open a terminal.

```bash
# 1–2. Code + Python environment
git clone https://github.com/leekhithnunna/Moni.git ~/Monitor
cd ~/Monitor/agent
python3 -m venv ~/.local/share/monitor/venvs/agent
source ~/.local/share/monitor/venvs/agent/bin/activate
pip install -r requirements.txt
cp .env.example .env

# 3. Point the agent at the server
sed -i 's|^MONITOR_SERVER_URL=.*|MONITOR_SERVER_URL=https://monitor.example.com|' .env
# LAN test server only (ca.pem saved in this folder):
sed -i 's|^MONITOR_CA_FILE=.*|MONITOR_CA_FILE=./ca.pem|' .env

# 4. Optional, browser tabs: writes the host manifest for every browser you have
python -m monitor_agent.ingest.register_host   # every installed browser, fixed IDs

# 5. First run: notice -> "I agree" -> log in; Ctrl+C once it says "Recording as <you>"
python -m monitor_agent.collector.loop

# 6. Background: a systemd user service that starts with your desktop session
python -m monitor_agent.service install
```

- **Focus time and window titles need an X11 session.** On Wayland (the default on most
  GNOME/KDE desktops) the agent records running apps and shell history only, and
  says so in its log. Check with `echo $XDG_SESSION_TYPE`; pick an "on Xorg" session
  at the login screen to record windows too.
- **Snap or Flatpak browsers** (e.g. Ubuntu's Firefox snap, Flathub Chrome) are
  sandboxed and don't read manifests from your home folder, so tabs won't be
  recorded from them. Use the distribution's `.deb`/`.rpm` browser instead.
- If your desktop doesn't start `graphical-session.target` (some minimal window
  managers), install with `python -m monitor_agent.service install --target default.target`.

### Everyday commands on macOS and Linux

| To… | Run (in `~/Monitor/agent`, venv active) |
|---|---|
| pause recording | `python -m monitor_agent.auth logout` |
| resume | `python -m monitor_agent.auth login` |
| stop the background agent (graceful) | `python -m monitor_agent.service stop` |
| start it again | `python -m monitor_agent.service start` |
| check it | `python -m monitor_agent.service status` and `data/logs/agent.log` |
| remove it completely | `python -m monitor_agent.service uninstall`, `python -m monitor_agent.ingest.register_host --uninstall`, then `python -m monitor_agent.consent --withdraw` |

On every system you can see your own activity at the server address in a browser.
The admin can see it too: that's what the notice you accepted says.

The rest of this README is for whoever runs the server.

## One-time setup (Windows, PowerShell, Python 3.11+)

The venvs live **outside Google Drive**: a venv is thousands of small files and
Drive syncs them far too slowly. The code and databases stay in the Drive folder.

```powershell
# Server
cd "L:\My Drive\Monitor\server"
python -m venv $env:LOCALAPPDATA\Monitor\venvs\server
& $env:LOCALAPPDATA\Monitor\venvs\server\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env   # then set JWT_SECRET and SESSION_SECRET (see below)
# First admin, from server\.env (never in the code): set
#   SEED_ADMIN_USERNAME=admin@gmail.com
#   SEED_ADMIN_PASSWORD=<a strong password, at least 8 characters>
python -m monitor_server.db   # creates that admin if it doesn't exist yet
# Optional: let friends create their own accounts with an invite code
#   REGISTRATION_CODE=<a code you share only with them>   (empty = off)

# Agent (in a new terminal)
cd "L:\My Drive\Monitor\agent"
python -m venv $env:LOCALAPPDATA\Monitor\venvs\agent
& $env:LOCALAPPDATA\Monitor\venvs\agent\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env   # MONITOR_SERVER_URL defaults to http://127.0.0.1:8000
```

Generate each secret with:
`python -c "import secrets; print(secrets.token_urlsafe(48))"`.
If PowerShell blocks `Activate.ps1`, run
`Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once.

## Run the server

```powershell
# server venv, in server\
python -m monitor_server.db              # creates/upgrades the DB; first run asks for the admin
python -m monitor_server.manage add-user alice    # one account per participant (asks for a password)
python -m monitor_server.manage list-users
python -m monitor_server.web.app         # serves on WEB_HOST:WEB_PORT (127.0.0.1:8000)
```

Other management commands: `set-password NAME` (ends that user's sessions),
`set-role NAME admin|user`, and `force-logout NAME`.

**Force logout** ends every login a user has (all their agents and dashboard
sessions). Their agents notice within one `SYNC_INTERVAL`, even with nothing to
upload, then stop recording until that person logs in again. Admins can also do
it from the dashboard (**Accounts → Force logout**) or the API:
`POST /api/users/{id}/revoke` with an admin Bearer token.

## HTTPS

Passwords and activity must not cross a network in plain text. Plain `http://` is
fine only on `127.0.0.1`. Pick one of these:

### A. Your LAN, with a self-signed certificate (testing)

```powershell
# server venv, in server\
python scripts\make_dev_cert.py --host 192.168.1.20      # your PC's LAN IP or name; localhost is always included
```

It writes `server\data\tls\` (git-ignored): `server.pem` + `server-key.pem` for the
server, and `ca.pem` for the agents. Then in `server\.env`:

```ini
WEB_HOST=0.0.0.0
WEB_PORT=8443
SSL_CERTFILE=./data/tls/server.pem
SSL_KEYFILE=./data/tls/server-key.pem
```

Start it with `python -m monitor_server.web.app`. The log should say
`Serving https://…`. The plain `uvicorn …` command doesn't read `SSL_*`. Setting only
one of the two, or naming a missing file, stops the server instead of quietly
serving HTTP.

On each agent: copy `ca.pem` into `agent\`, then set
`MONITOR_SERVER_URL=https://192.168.1.20:8443` and `MONITOR_CA_FILE=./ca.pem`.
The agent always verifies the certificate; there is no "ignore TLS errors" switch.
Browsers will warn about the dashboard until you trust `ca.pem` (or click through,
on your own LAN only). Keep `server-key.pem` and `ca-key.pem` private.

Try it locally first:

```powershell
curl.exe --ssl-no-revoke --cacert data\tls\ca.pem https://localhost:8443/health   # {"status":"ok"}
```

(`--ssl-no-revoke` because Windows curl otherwise looks for a revocation list that
a private CA doesn't have. Python and browsers don't need it.)

### B. Friends over the internet: Caddy + Let's Encrypt

Needs a domain name pointing at your public IP, and ports 80 and 443 forwarded to
this PC. [Caddy](https://caddyserver.com/download) gets and renews the certificate
by itself. Keep the server on `WEB_HOST=127.0.0.1`, `WEB_PORT=8000`, no `SSL_*`.
Make a file called `Caddyfile`:

```
monitor.example.com {
    reverse_proxy 127.0.0.1:8000
}
```

Then run `caddy run` next to it, and `python -m monitor_server.web.app` as usual. Agents use
`MONITOR_SERVER_URL=https://monitor.example.com` and no `MONITOR_CA_FILE`. Caddy
runs on the same PC, so the server trusts its `X-Forwarded-Proto` header
(`FORWARDED_ALLOW_IPS=127.0.0.1`). The dashboard cookie is then marked `Secure` and
HSTS is sent.

### C. Friends over the internet: Cloudflare Tunnel

No port forwarding or public IP needed. Install
[cloudflared](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/),
keep the server on `127.0.0.1:8000`, and:

```powershell
cloudflared tunnel --url http://127.0.0.1:8000     # quick test: prints a random https://….trycloudflare.com address
```

For a stable address on your own domain (managed by Cloudflare):

```powershell
cloudflared tunnel login
cloudflared tunnel create monitor
cloudflared tunnel route dns monitor monitor.example.com
cloudflared tunnel run --url http://127.0.0.1:8000 monitor
```

Agents use `MONITOR_SERVER_URL=https://monitor.example.com`. Trade-off: Cloudflare
decrypts the traffic at its edge, so it can see passwords and activity in transit.
Caddy (B) keeps TLS end to end on your own machine.

## Run the agent

```powershell
# agent venv, in agent\
python -m monitor_agent.collector.loop
```

On first run the agent shows the consent notice. Type `I agree` to accept, then log in.
It records and syncs every `SYNC_INTERVAL` seconds while you're logged in. Stop it with
**Ctrl+C**: that closes open events and makes a final sync.

| Command | What it does |
|---|---|
| `python -m monitor_agent.auth login` / `logout` / `status` | log in or out; status shows the buffer |
| `python -m monitor_agent.consent --status` / `--withdraw` | withdrawing consent also logs you out |
| `python -m monitor_agent.collector.loop --report` | recent buffered events as a table |
| `python -m monitor_agent.collector.loop --force` | testing: records while logged out; those events never sync |

The loop can run without anyone logged in. It records nothing until someone logs in
from another terminal, then starts within one poll. Only one agent runs per buffer
DB: a second copy exits straight away.

### One command for everything

Every agent job is also a subcommand of `python -m monitor_agent` (installed as
`monitor-agent` in the venv). This is the command surface the packaged executable
will have; the module commands above keep working.

| Command | Same as |
|---|---|
| `monitor-agent` / `monitor-agent run [--background\|--report\|--stop\|--force]` | `python -m monitor_agent.collector.loop …` |
| `monitor-agent configure [--server-url URL] [--ca-file ca.pem\|--no-ca] [--show] [--gui]` | edit `MONITOR_SERVER_URL` / `MONITOR_CA_FILE` in `.env` (new) |
| `monitor-agent login` / `logout` / `status` | `python -m monitor_agent.auth …` (status also shows the config and data folders) |
| `monitor-agent consent --status\|--withdraw` | `python -m monitor_agent.consent …` |
| `monitor-agent register --extension-id ID [--firefox] [--list] [--uninstall]` | `python -m monitor_agent.ingest.register_host …` |
| `monitor-agent service install\|start\|stop\|status\|uninstall\|show` | `python -m monitor_agent.service …` |
| `monitor-agent native-host` | started by the browser, never by hand |

`configure` turns a bare host name into `https://…`, warns about plain `http://`
outside your LAN, copies a CA file next to `.env` as `ca.pem`, and checks that the
server answers (it saves either way). Run from a checkout, `.env` and `data/` stay in
`agent/` exactly as before. A packaged (frozen) build keeps them in a per-user
folder instead: `%LOCALAPPDATA%\Monitor`, `~/Library/Application Support/Monitor`
or `~/.config/monitor`, and on its first launch it asks for the server address
before anything else (cancel = it exits, nothing recorded).

## Run the agent on macOS or Linux

The same agent runs on macOS and Linux (Python 3.11+). It records the focused app
and window title, idle time, running apps, zsh/bash history and (with the extension)
browser tabs. The step-by-step install, including the background service and
browser-host registration, is in the [install guide](#join-as-a-participant-install-guide);
this section explains what each OS allows.

```bash
git clone https://github.com/leekhithnunna/Moni.git ~/Monitor
cd ~/Monitor/agent
python3 -m venv ~/.local/share/monitor/venvs/agent
source ~/.local/share/monitor/venvs/agent/bin/activate
pip install -r requirements.txt          # pulls pyobjc on macOS, python-xlib on Linux
cp .env.example .env                     # set MONITOR_SERVER_URL=https://...
python -m monitor_agent.collector.loop   # consent notice, then log in
python -m monitor_agent.collector.loop --report   # check what it recorded
```

Stop it with Ctrl+C, or `python -m monitor_agent.collector.loop --stop` from
another terminal (the agent handles SIGTERM like Ctrl+C).

**Background service** (`python -m monitor_agent.service install|start|stop|status|uninstall|show`):

| | macOS | Linux |
|---|---|---|
| file | `~/Library/LaunchAgents/com.monitor.agent.plist` | `~/.config/systemd/user/monitor-agent.service` |
| starts | at login (`RunAtLoad`, GUI session only) | with `graphical-session.target` |
| stop | `launchctl bootout` → SIGTERM | `systemctl --user stop` → SIGTERM |
| restarts | only after a crash, at most once a minute | only after a crash (`Restart=on-failure`, 60 s) |

Both run `python -m monitor_agent.collector.loop --background`: the consent and login
windows appear on first start, declining exits cleanly (and the service stays
stopped), and SIGTERM closes open events and does a final sync. `show` prints the
file without installing it.

**Browser host** (`python -m monitor_agent.ingest.register_host`): writes a small
launcher script and a `com.monitor.agent.json` manifest into each installed
browser's `NativeMessagingHosts` folder (`~/Library/Application Support/…` on
macOS, `~/.config/…` and `~/.mozilla/native-messaging-hosts` on Linux). Options:
`--extension-id ID` (repeat for several), `--firefox`, `--browser NAME` to force one,
`--list` to preview, `--uninstall`. It works on Windows too (writes the HKCU keys),
equivalent to `register_native_host.ps1`.

**macOS: allow window titles.** macOS hides other apps' window titles until the
program reading them has **Screen Recording** permission. On the first run the agent
logs a message saying so; until you allow it, it records which app is in focus
with an empty title. To allow it, open **System Settings → Privacy & Security →
Screen Recording**, turn on your terminal app (Terminal, iTerm, …), then quit and
reopen the terminal and start the agent again. The agent never captures the
screen; this is only how macOS gates reading titles. It doesn't need Accessibility
permission. Idle time and the list of running apps need no permission.

**Linux: X11 needed for windows.** Focus time and idle come from X11 (EWMH
`_NET_ACTIVE_WINDOW` and the XScreenSaver extension). On **Wayland**, which most
current GNOME and KDE desktops use by default, other programs aren't allowed to see
the focused window or your input. The agent detects that (`XDG_SESSION_TYPE=wayland`),
says so at startup, and records running apps and shell history only. To record
windows too, choose an Xorg session on the login screen (for example the gear icon →
"Ubuntu on Xorg"). Check with `echo $XDG_SESSION_TYPE`.

**Shell history:** `~/.zsh_history` and `~/.bash_history` (or `$HISTFILE`) are
read like PowerShell's file: only new commands, redacted, never twice, and nothing
while logged out or with `TERMINAL_LOGGING=off`.
- zsh with `setopt EXTENDED_HISTORY` (the macOS default) and bash with
  `HISTTIMEFORMAT` set store when each command ran, and those times are used.
  Without them, the time is when the agent read the command.
- bash only writes its file when a shell exits. Add
  `PROMPT_COMMAND="history -a"` to `~/.bashrc` to make it write after every command.
  Timestamped commands from before you logged in are dropped even if they arrive late.

Not yet on macOS/Linux: the stored login token is kept unencrypted in the agent
DB (there's no Windows DPAPI there), so keep `agent/data/` private and
`JWT_EXPIRY_HOURS` short.

## Run the agent in the background (Task Scheduler)

```powershell
# agent venv exists; in agent\ (no admin rights needed)
.\scripts\install_agent_task.ps1              # register "Monitor Agent" + start it now
.\scripts\install_agent_task.ps1 -Status
.\scripts\install_agent_task.ps1 -Stop        # flush open events and exit
.\scripts\install_agent_task.ps1 -Uninstall   # stop + remove the task (data and login are kept)
```

The task runs `pythonw -m monitor_agent.collector.loop --background` at **your**
sign-in, in your session only, with no console window. The consent gate still
applies:

- **No consent yet:** a window shows the full notice. **Decline** (or closing it)
  means nothing is recorded and the agent exits.
- **Logged out:** a login window appears. **Not now** keeps the agent running but
  recording nothing. Log in later with `python -m monitor_agent.auth login`, and
  recording starts within one poll.
- If a login ends while it runs (logout, force logout, or `JWT_EXPIRY_HOURS`
  expiry), recording stops. It asks again at the next sign-in, or you can log in
  from a terminal.

The log is at `agent\data\logs\agent.log` (`AGENT_LOG`). `-Stop` (or
`python -m monitor_agent.collector.loop --stop`) asks the agent to shut down like
Ctrl+C: it closes open events, makes a final sync and checkpoints the DB. Ending
the task in Task Scheduler kills the process instead, so the event in progress is lost.

## Browser tabs (Chrome, Edge, Brave, Firefox)

The extension in `extension\chromium` reports the active tab of the focused browser
window to a small **native host** program. The browser starts that program, and it
writes `source='browser'` events into the agent's buffer. The collector loop syncs
them with everything else.

What's stored for each tab:
- **App:** the browser (chrome, edge or brave).
- **Title:** the tab title, with secrets stripped.
- **Domain.**
- **URL, cut down:** the query string, `#fragment`, any `user:pass@`, and
  secret-looking path parts are removed before anything is written. Local `file:`
  paths are never kept.

Incognito tabs are never seen. Nothing is recorded while the agent is logged out.

**1. Load the extension (in each browser you use).**

| Browser | Open | Then |
|---|---|---|
| Chrome | `chrome://extensions` | turn on **Developer mode** (top right) |
| Edge | `edge://extensions` | turn on **Developer mode** (left sidebar) |
| Brave | `brave://extensions` | turn on **Developer mode** (top right) |

Click **Load unpacked** and pick `L:\My Drive\Monitor\extension\chromium`.

**2. Check its ID.** The extension's card should show the ID
**`ehgecooddbpifehofiaefhjamkhhjaap`** in every browser: the manifest pins it with a
public `key`, so it doesn't depend on the folder. (Loaded before version 0.1.0?
Reload it; the ID changed once, so register again.)

**3. Register the native host** (agent venv must exist; no admin needed):

```powershell
pwsh -ExecutionPolicy Bypass -File "L:\My Drive\Monitor\agent\scripts\register_native_host.ps1" -ExtensionId ehgecooddbpifehofiaefhjamkhhjaap
# same result, any OS:  python -m monitor_agent register   (all installed browsers)
```

The script writes the host manifest and a launcher to
`%LOCALAPPDATA%\Monitor\native-host\`. It then points these registry keys at the
manifest:

- `HKCU\Software\Google\Chrome\NativeMessagingHosts\com.monitor.agent`
- `HKCU\Software\Microsoft\Edge\NativeMessagingHosts\com.monitor.agent`
- `HKCU\Software\BraveSoftware\Brave-Browser\NativeMessagingHosts\com.monitor.agent`

`agent\scripts\com.monitor.agent.template.json` shows the manifest format.
To undo all of this, run the same script with `-Uninstall`.

**4. Reload the extension.** Click the ↻ icon on its card, or restart the browser, so it
connects to the newly registered host.

**5. Check it end to end.**

```powershell
# agent venv, in agent\
python -m monitor_agent.auth status        # must say "Logged in: yes"
python -m monitor_agent.collector.loop     # keep this running: it does the syncing
```

Switch between a few tabs, then click into a different app so the last tab closes.
In a second terminal, run:

```powershell
python -m monitor_agent.collector.loop --report --source browser
```

Within `SYNC_INTERVAL` seconds (15 by default) the events reach the server. On the
dashboard, set **Source** to **Browser**: the table becomes **Time by site**, and the
event list shows `chrome · github.com` and similar.

**If nothing shows up:**
- On the extension's card, click **Inspect views: service worker**, then open **Console**.
  - "Specified native messaging host not found" or "Access to the specified native
    messaging host is forbidden": the ID you registered doesn't match. Repeat step 3
    with the ID on the card, then step 4.
- Check the host's log at `agent\data\logs\native_host.log`. It never logs URLs or
  titles. For more detail, run `setx NATIVE_HOST_DEBUG 1` and restart the browser.
- A tab counts only while its browser window has focus. Tabs left open less than
  `BROWSER_MIN_EVENT_SEC` (1 s) are skipped, and so is time after you go idle.

### Firefox

`extension\firefox` is the same extension for Firefox (Manifest V2 with a persistent
background page, so its connection to the agent isn't dropped while you read a
page). It has a fixed add-on id, `tab-activity@monitor-agent.local`, and the
Firefox host manifest allows exactly that id (`"allowed_extensions"`, not Chromium's
`"allowed_origins"`). Events are stored as `source='browser'`, app `firefox`, with
the same URL cutting and redaction. Private windows are never seen.

1. **Register the Firefox host** (no admin needed; reads the id from the extension's manifest):

   ```powershell
   pwsh -ExecutionPolicy Bypass -File "L:\My Drive\Monitor\agent\scripts\register_native_host.ps1" -Firefox
   # Chromium browsers too, in one go:  ... -Firefox -ExtensionId <chromium-id>
   ```

   It writes `%LOCALAPPDATA%\Monitor\native-host\com.monitor.agent.firefox.json` and
   points `HKCU\Software\Mozilla\NativeMessagingHosts\com.monitor.agent` at it.
   Undo with `-Uninstall -Firefox`.
2. **Load the add-on:** open `about:debugging#/runtime/this-firefox`, click
   **Load Temporary Add-on…**, and pick `extension\firefox\manifest.json`. A temporary
   add-on stays until Firefox restarts; load it again after a restart. (A permanent
   install needs the add-on signed by Mozilla, for example as an unlisted add-on on
   addons.mozilla.org.)
3. **Confirm the id:** the add-on's card shows **Extension ID
   `tab-activity@monitor-agent.local`**. If it shows something else, register with
   `-GeckoId <that id>`.
4. **Check it:** with the agent logged in and the collector loop running, switch
   between a few Firefox tabs, then click into another app. Then run
   `python -m monitor_agent.collector.loop --report --source browser` and look for
   rows with app `firefox`. Within `SYNC_INTERVAL` they're on the dashboard
   (Source = Browser).

If nothing shows up, click **Inspect** on the add-on's card in `about:debugging`
and look at the Console. "No such native application com.monitor.agent" means the
registry key or manifest is missing; run step 1 again. Also check
`agent\data\logs\native_host.log`: each start logs the calling add-on id.

## Terminal commands (PowerShell history)

The agent reads PowerShell's own history file, the one PSReadLine writes for
Up-arrow recall:
`%APPDATA%\Microsoft\Windows\PowerShell\PSReadLine\ConsoleHost_history.txt`.
It does not capture keystrokes or terminal output. Every command is redacted before
it's stored (tokens, `--password=…`, `$env:API_KEY = …`, `user:pass@` in URLs, and so on).

No setup is needed: it's on by default and runs inside the collector loop, about
every `SYNC_INTERVAL` seconds.

```powershell
# agent venv, in agent\
python -m monitor_agent.collector.loop                            # log in; commands are read from now on
# ...type some commands in another PowerShell window, wait ~15 s...
python -m monitor_agent.collector.loop --report --source terminal # view them
```

- **Off switch:** set `TERMINAL_LOGGING=off` in `agent\.env` and restart the agent.
  While it's off, the file isn't read at all. Turning it back on doesn't pick up
  commands typed while it was off.
- **Only new commands count.** History from before you logged in, or from while you
  were logged out or the agent wasn't running, is never recorded.
- **Times are approximate.** The history file has no timestamps, so each event's
  time is when the agent read the command (up to one `SYNC_INTERVAL` late).
  Terminal events have no duration; the report and dashboard show `-`.
- A command shows up only after you press Enter. Multi-line commands (backtick
  continuations) become one event.
- `TERMINAL_HISTORY_PATH` points at a different file (for example, a custom
  PSReadLine `HistorySavePath`). bash and zsh (macOS/Linux) are stubs for now.

## Open the dashboard

Browse to <http://127.0.0.1:8000> and sign in.

- **User:** their own focus time, idle time, time by app, and the event list.
- **Admin:** also a **User** picker (one user, or All users), a **Time by user** table,
  a **Terminal commands** card, and **Accounts**: each user's active logins and
  last-seen time, with a **Force logout** button.
- **Users** (admin, top bar): every account with role, active logins and last seen;
  **Make admin / Make user** (the last admin can never be demoted), **Force logout**,
  and **Add user** (username, which may be an email, password, role). The same from
  the command line: `python -m monitor_server.manage set-role NAME admin|user`, and
  over the API (Bearer, admin only): `POST /api/users`, `POST /api/users/{id}/role`.
- **Create account** (only while `REGISTRATION_CODE` is set in `server/.env`): the
  login page links to `/register`, where a new user picks a username and password
  and types your invite code. The agent's login window has the same thing
  (**Create account…**), and so does `monitor-agent signup`. New accounts are
  always regular users; change or empty the code to stop further sign-ups.
- **Password** (everyone, top bar): change your own password. It needs the current
  one, and afterwards every login of yours ends (dashboard and agents), so log in again
  with the new password. The seeded admin should do this right after the first sign-in.
- **Filters:** date range (Today / 7 days / 30 days, or pick dates), source, and
  **Visible-window apps only**. That toggle hides process events for background
  helpers: it keeps only apps the agent saw with a visible window, or whose
  window the user focused.

- **Charts:** **Focus time per day** (one column per local day; *Show as table*
  under it), **Time per app** (focused windows) and **Time per site** (active browser
  tab), each top 10 with the rest folded into *Other*. Hover or tab to a bar for its
  exact value. They follow the User and date filters, and the light/dark setting of
  your system.
- **CSV:** **Events CSV** downloads the event list with the current filters (user,
  dates, source, visible-window toggle). **Totals CSV** downloads time by app and
  time by site, per user, for the selected dates. A user only ever gets their own
  rows; an admin gets the picked user, or everyone. Cells that start with `=`, `+`,
  `-` or `@` get a leading `'`, so spreadsheet apps can't run them as formulas.

All dashboard data comes from the role-scoped `/api` endpoints, so the page can't
show more than the API allows. The charts are drawn by the dashboard's own script
(no chart library or CDN), so the page loads nothing from other sites.

The same data from a script, with a Bearer token:

```powershell
curl.exe -s -o events.csv "http://127.0.0.1:8000/api/export/events.csv?from=2026-12-01T00:00:00Z" -H "Authorization: Bearer $token"
curl.exe -s -o totals.csv "http://127.0.0.1:8000/api/export/totals.csv" -H "Authorization: Bearer $token"
curl.exe -s "http://127.0.0.1:8000/api/daily?tz_offset=330" -H "Authorization: Bearer $token"   # per local day (UTC+5:30)
```

## Check that events arrive (curl)

```powershell
$body = @{username="alice"; password="<alice's password>"; device_name="curl"} | ConvertTo-Json
$body | Set-Content login.json
$token = (curl.exe -s -X POST http://127.0.0.1:8000/auth/login -H "Content-Type: application/json" --data-binary "@login.json" | ConvertFrom-Json).token
Remove-Item login.json

curl.exe -s "http://127.0.0.1:8000/api/events?limit=5" -H "Authorization: Bearer $token"
curl.exe -s "http://127.0.0.1:8000/api/totals?group_by=app" -H "Authorization: Bearer $token"
curl.exe -s "http://127.0.0.1:8000/api/events?user_id=1" -H "Authorization: Bearer $token"   # 403 for a non-admin
```

API docs are at <http://127.0.0.1:8000/docs>.

## Tests

From the repo root, run with each venv. The suite for the other package skips itself.

```powershell
& $env:LOCALAPPDATA\Monitor\venvs\server\Scripts\python.exe -m pytest tests
& $env:LOCALAPPDATA\Monitor\venvs\agent\Scripts\python.exe -m pytest tests
```

## Security and storage notes

- **Plain HTTP is for this machine only.** `WEB_HOST=127.0.0.1` by default. For
  anything else use one of the [HTTPS](#https) options; the server warns at startup
  if it listens beyond localhost without TLS.
- **Dashboard writes:** **Force logout** is a form post checked against a
  per-session CSRF token, on top of the `SameSite=Strict` cookie. The cookie alone
  never authorizes an `/api` write.
- **Passwords** are hashed with argon2. **Tokens** are JWTs tied to a server-side
  session. Logging out, changing the password, or logging in again on the same device
  revokes the old token. On the agent the token is encrypted with Windows DPAPI.
  The copy Drive syncs, and the backups, can't be used on another account.
- **SQLite on Google Drive:** connections use WAL, `synchronous=FULL` and a busy
  timeout. The agent backs up its DB on every start (`agent\data\backups\`, newest
  10). Never let two machines use the same DB file through Drive. Friends should
  `git clone` the repo to a normal local folder.
- `.env`, `data/` and `*.db` are git-ignored.
