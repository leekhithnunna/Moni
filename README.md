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
| 3 | Browser tabs: Chrome, Edge, Brave (MV3 extension + native host) | done |
| 4 | PowerShell history with secret redaction | next |
| 5 | TLS, CSV export, Task Scheduler, install guide | — |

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

Other management commands: `set-password NAME` (ends that user's sessions) and
`set-role NAME admin|user`.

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
from another terminal, then starts within one poll.

## Browser tabs (Chrome, Edge, Brave)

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

**2. Copy its ID.** The extension's card shows an **ID** of 32 letters a–p. It's
usually the same in every browser for the same folder, but check each one.

**3. Register the native host** (agent venv must exist; no admin needed):

```powershell
pwsh -ExecutionPolicy Bypass -File "L:\My Drive\Monitor\agent\scripts\register_native_host.ps1" -ExtensionId <id>
# different IDs per browser? list them all:  -ExtensionId <id1>,<id2>,<id3>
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
- **Admin:** also a **User** picker (one user, or All users) and a **Time by user** table.
- **Filters:** date range (Today / 7 days / 30 days, or pick dates), source, and
  **Visible-window apps only**. That toggle hides process events for background
  helpers: it keeps only apps the agent saw with a visible window, or whose
  window the user focused.

All dashboard data comes from the role-scoped `/api` endpoints, so the page can't
show more than the API allows.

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

- **Plain HTTP is for this machine or your LAN only.** `WEB_HOST=127.0.0.1` by
  default. TLS comes in Phase 5; until then don't expose the server to the internet.
- **Passwords** are hashed with argon2. **Tokens** are JWTs tied to a server-side
  session. Logging out, changing the password, or logging in again on the same device
  revokes the old token. On the agent the token is encrypted with Windows DPAPI.
  The copy Drive syncs, and the backups, can't be used on another account.
- **SQLite on Google Drive:** connections use WAL, `synchronous=FULL` and a busy
  timeout. The agent backs up its DB on every start (`agent\data\backups\`, newest
  10). Never let two machines use the same DB file through Drive. Friends should
  `git clone` the repo to a normal local folder.
- `.env`, `data/` and `*.db` are git-ignored.
