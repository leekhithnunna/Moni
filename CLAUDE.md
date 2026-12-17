# CLAUDE.md — Monitor (Multi-User Activity Logger, client–server)

> Claude Code reads this file on every turn. Follow it strictly. When a request
> conflicts with this file, point out the conflict before acting.

## 0. Repo & status

- Git remote: https://github.com/leekhithnunna/Moni.git
- Workflow: one commit per completed phase; push to `origin`. `.env`, `data/` and
  `*.db` are git-ignored and must never be committed.
- Phase status:
  - Phase 0 — Scaffold: **DONE**
  - Phase 1 — Agent collector (Windows, local buffer): **DONE**
  - Phase 2 — Server + auth + roles + sync + dashboards: **DONE** (2A + 2B)
  - Phase 3 — Browser tabs (Chromium): **DONE**
  - Phase 4 — Terminal: **DONE**
  - Phase 5 — Polish & deploy: **DONE** (5A deploy & ops, 5B CSV + charts)
  - Phase 6 — Tray, notifications, admin & installers (final): **DONE**

## 1. Project overview

Monitor is a **consent-based, multi-user activity logger** with a client–server
design:

- An **agent** runs on each participant's own machine and records, as
  structured text logs:
  - Which applications/processes are open and running.
  - Which window is in focus and **for how long** (start, stop, duration).
  - Open browser tabs across Chromium browsers (Chrome, Edge, Brave) and Firefox.
  - Terminal/shell command activity (from shell history, not live capture).
- A central **server** stores all agents' data and serves a web dashboard.
- **Roles:** a regular **user** sees only their own activity; an **admin** sees
  **all users' activity** ("all the monitors").

Login/logout gating: the agent starts **logged out** and records **nothing**
until that machine's user logs in. Logging out stops recording and stops syncing.

Output is **text/tabular only** — no screenshots, no screen video, no images.

## 2. Scope and non-goals

In scope:
- Per-machine agent that logs activity and syncs it to the central server.
- Central server with role-based access (user vs admin) and a web dashboard.
- Each user sees own data; admin sees everyone's.

Explicit NON-goals (do not build these):
- No keystroke logging / live terminal I/O capture (keylogger territory).
- No screenshots or screen recording.
- No silent, hidden, or remote install on anyone's machine.
- No collection from a user who has not installed the agent and logged in.

## 3. Golden rules (ethics, consent, privacy, security)

1. **Consent-first.** Every monitored person installs the agent themselves,
   creates/uses their own account, and is shown a clear notice that an admin can
   view their activity. No covert monitoring — ever.
2. First launch of the agent shows a consent screen; recording cannot start until
   the user accepts and logs in.
3. Nothing is recorded or synced while the agent is logged out.
4. Passwords stored only as a strong hash (argon2 preferred). Never plaintext.
5. The server authenticates agents with a bearer token (JWT). Tokens are stored
   on the agent and are revocable server-side (logout, password change, admin
   force-logout). The JWT also lands in agent DB backups, which sync to Drive —
   so keep `JWT_EXPIRY_HOURS` short.
6. **Strict per-user data isolation** on the server: a `user` role can only ever
   read their own events; only an `admin` role can read others'. Enforce this in
   the API layer, not just the UI.
7. Use **HTTPS/TLS** for all agent↔server traffic in any real deployment. Plain
   HTTP is allowed only on localhost/LAN during development, and this must be
   documented.
8. Never log secrets (tokens, passwords) that may appear in window titles or
   shell history — redact via `redact.py` before storing.
9. No third-party telemetry or analytics. Data goes only to the user's own server.

## 3a. Storage on Google Drive (IMPORTANT)

The whole project — code AND databases — lives inside a Google Drive synced
folder (user's choice). To keep SQLite safe there:

- **Always open SQLite via `sqlite_util.get_connection()`** — it sets
  `journal_mode=WAL`, `synchronous=FULL`, `busy_timeout=5000`, and closes cleanly.
  The server reuses this same helper.
- Backups use SQLite's native backup API (not a file copy, which can miss `-wal`
  data), written to `data/backups/`, keeping the newest 10. On shutdown the `-wal`
  file is checkpointed into the main `.db` so Drive sees one complete file.
- A transient "database is locked" (Drive mid-sync) is retried, never fatal.
- **venvs do NOT live on Drive** — they are created under
  `%LOCALAPPDATA%\Monitor\venvs\{server,agent}` (Drive syncing a venv is unusably
  slow). The code and DBs stay in Drive.
- **Hard rule:** two machines must NEVER write to the same DB file through Drive.
  Distribute to friends via `git clone`, so each machine has its own local DB.
  The local copy of a DB is always the source of truth; the Drive copy may lag.

## 4. Tech stack

- Language: **Python 3.11+** for both agent and server.
- Agent collector: `psutil` (processes), `pywin32` (active window + idle on
  Windows). Local buffer in SQLite; syncs via `httpx`.
- Server: **FastAPI** + `uvicorn`, **SQLite** (stdlib `sqlite3`; swappable for
  Postgres later), event-based schema.
- Auth: `argon2-cffi` for password hashing, **JWT** (`pyjwt`) for agent/API
  tokens, signed session cookie (`itsdangerous`) for the web dashboard.
- Dashboard: FastAPI-served HTML/JS, dependency-light. React optional, post-MVP.
- Browser tabs (Phase 3): WebExtension (Manifest V3) + native-messaging host on
  the agent side.
- Packaging: each package is installed editable — `requirements.txt` begins with
  `-e .` so `python -m monitor_server...` / `python -m monitor_agent...` resolve.
- Config via `.env` (`python-dotenv`) in both `server/` and `agent/`; paths
  resolve relative to each package root so commands work from any folder.

Agent OS support: **Windows** (full), **macOS** and **Linux/X11** (collector,
shell history, browser host via `register_host.py`, launchd / systemd user service
via `service.py`). OS code
sits behind the provider protocols in `collector/base.py`; `make_providers()`
picks the adapter by `sys.platform` at runtime, and the loop is platform-neutral.
OS deps use environment markers in agent/requirements.txt (pywin32 / pyobjc-framework-Quartz / python-xlib).

## 5. Architecture

```
  Friend A machine            Friend B machine            Your machine
 +----------------+          +----------------+          +----------------+
 |  Monitor agent |          |  Monitor agent |          |  Monitor agent |
 |  - collector   |          |  - collector   |          |  - collector   |
 |  - local buffer|          |  - local buffer|          |  - local buffer|
 |  - login+sync  |          |  - login+sync  |          |  - login+sync  |
 +--------+-------+          +--------+-------+          +--------+-------+
          |  HTTPS (JWT)              |                           |
          +--------------------------+---------------------------+
                                     v
                       +-----------------------------+
                       |      Monitor server         |
                       |  FastAPI + SQLite           |
                       |  - /auth/login -> JWT       |
                       |  - /events (ingest, upsert) |
                       |  - /api/events (role-scoped)|
                       |  - web dashboard            |
                       +-----------------------------+
                          user -> own data
                          admin -> ALL users' data
```

Key ideas:
- **Log change-events, not snapshots.** The agent polls the foreground window
  every `POLL_INTERVAL`s and writes an event only when the active window changes
  (or idle starts/ends); duration is computed on close.
- **Events can be updated after creation.** A `window`/`process` event gets its
  `end_ts`/`duration_sec` when it closes (e.g. a process still running is written
  on start and updated on exit). So sync and ingest are **update-safe**, not
  insert-only (see below).
- **Offline-safe, update-safe sync.** The agent stores events in a local SQLite
  queue; it POSTs unsynced events, marks them synced on success, and **re-marks an
  event unsynced if its `end_ts`/`duration` later changes** so the update is sent.
  The server **upserts** on `(user_id, client_event_id)` — updating the existing
  row, never duplicating, never losing a mid-send update.
- **Recording gated by agent login.** The agent records/syncs only while its
  user is logged in (temporary `--force` flag allows recording without login for
  pre-Phase-2 testing only).
- **Access control server-side.** Every read endpoint checks the caller's role:
  `user` is forced to `user_id = self`; `admin` may pass any/all `user_id`.

## 6. Directory structure

```
Monitor/
  CLAUDE.md
  README.md
  pytest.ini               # disables pytest cache dir (Drive locked it)
  server/
    .env.example
    requirements.txt       # starts with -e .
    pyproject.toml
    src/monitor_server/
      __init__.py
      config.py
      db.py                # schema init + migrations + first admin
      manage.py            # user admin CLI (add-user, set-password, set-role,
                           # force-logout); last-admin guard; seed_admin
      models.py
      auth.py              # hashing, JWT issue/verify, role checks
      deps.py              # FastAPI deps (current_user, require_admin, dashboard_form_admin)
      sqlite_util.py       # (shared) WAL get_connection + native backups
      api/
        __init__.py
        routes_auth.py     # POST /auth/login, /auth/logout
        routes_ingest.py   # POST /events  (upsert)
        routes_events.py   # GET /api/events, /api/users (role-scoped)
        routes_admin.py    # POST /api/users, /{id}/role, /{id}/revoke (admin)
        routes_export.py   # GET /api/export/events.csv, totals.csv (role-scoped)
      web/
        app.py             # FastAPI app factory + dashboard routes
        templates/         # login, dashboard (user + admin views)
        static/
    scripts/
      make_dev_cert.py     # local CA + server cert for LAN HTTPS testing
  agent/
    .env.example
    requirements.txt       # starts with -e .
    pyproject.toml
    src/monitor_agent/
      __init__.py
      config.py            # BASE_DIR/.env; reload() after configure
      runtime.py           # frozen detection, app dir, launch_command()
      configure.py         # server URL + CA -> .env (CLI / console / GUI)
      __main__.py          # single CLI: run, configure, login, register, service, ...
      sqlite_util.py       # WAL get_connection + native backups (reused by server)
      buffer.py            # local SQLite queue (pending_events, agent_state)
      redact.py            # strip secrets from titles/commands; redact_url (rule 8)
      gate.py              # decide_recording(): consent + login, shared by loop & host
      auth.py              # agent login; token DPAPI-encrypted at rest
      sync.py              # push unsynced + updated events (owner-scoped)
      consent.py           # first-run consent gate (+ --withdraw)
      net.py               # the one httpx client factory (TLS verify + MONITOR_CA_FILE)
      gui.py               # tkinter consent/login dialogs for --background mode
      login_flow.py        # consent + login dialogs flow (`login --gui`)
      tray.py              # pystray tray app: states, menu, supervises collector
      notify.py            # notify(): Windows toast / macOS UN / notify-send
      assets/              # icon.png (tray) + icon.ico (exe, setup.exe)
      collector/
        __init__.py
        base.py            # provider protocols, make_providers(), agent_instance()
        macos.py           # pyobjc: NSWorkspace + CGWindowList, CGEventSource idle
        linux.py           # python-xlib: EWMH + XScreenSaver; Wayland -> degraded
        posix.py           # flock single-instance + SIGTERM stop (mac/linux)
        windows.py         # Windows adapter (pywin32); unwraps host apps;
                           # single-instance mutex + named stop event
        idle.py
        processes.py       # running-process snapshot (grouped by app)
        loop.py            # main loop: consent/login -> collect -> buffer -> sync
      ingest/
        shell_history.py   # Phase 4
        native_host.py     # browser native-messaging host -> source='browser'
        host_manifest.py   # manifest JSON (allowed_origins / allowed_extensions)
        register_host.py   # cross-platform host registration (dirs / HKCU)
      service.py           # background runner: launchd / systemd user / Task Scheduler
    scripts/
      register_native_host.ps1   # Phase 3
      install_agent_task.ps1     # Task Scheduler at-logon task (-Stop/-Status/-Uninstall)
    packaging/             # PyInstaller spec + build_{windows.ps1,macos.sh,linux.sh}
      build_config.py      # names, hidden imports, installer files (spec + checks)
      check_build.py       # spec/installer/version/extension-id check (no build)
      windows/ macos/ linux/   # install.ps1+install.cmd+.iss / INSTALL.txt / install.sh
    requirements-build.txt # build-only: -r requirements.txt + pyinstaller
  extension/               # Phase 3: chromium/ and firefox/
  tests/
    agent/                 # test_collector.py etc.
  data/
    backups/               # rotating SQLite backups (git-ignored)
```

## 7. Data model

### Server DB

```sql
CREATE TABLE users (
  id            INTEGER PRIMARY KEY,
  username      TEXT UNIQUE NOT NULL,
  password_hash TEXT NOT NULL,
  role          TEXT NOT NULL DEFAULT 'user' CHECK (role IN ('user','admin')),
  display_name  TEXT,
  created_at    TEXT NOT NULL
);

-- Each physical machine an agent runs on, owned by a user.
CREATE TABLE devices (
  id          INTEGER PRIMARY KEY,
  user_id     INTEGER NOT NULL REFERENCES users(id),
  device_name TEXT NOT NULL,
  created_at  TEXT NOT NULL,
  last_seen   TEXT
);

-- Login->logout windows reported by the agent. Recording only inside these.
CREATE TABLE auth_sessions (
  id         INTEGER PRIMARY KEY,
  user_id    INTEGER NOT NULL REFERENCES users(id),
  device_id  INTEGER REFERENCES devices(id),
  login_at   TEXT NOT NULL,
  logout_at  TEXT
);

-- Core activity log from all users.
-- source: 'window' | 'process' | 'idle' | 'browser' | 'terminal'
CREATE TABLE activity_events (
  id           INTEGER PRIMARY KEY,
  user_id      INTEGER NOT NULL REFERENCES users(id),
  device_id    INTEGER REFERENCES devices(id),
  session_id   INTEGER REFERENCES auth_sessions(id),
  source       TEXT NOT NULL,
  app_name     TEXT,
  title        TEXT,              -- redacted of secrets
  extra        TEXT,              -- JSON (e.g. has_visible_window for processes)
  start_ts     TEXT NOT NULL,     -- ISO 8601
  end_ts       TEXT,
  duration_sec INTEGER,
  client_event_id TEXT            -- agent's local id; upsert key
);
CREATE INDEX idx_events_user  ON activity_events(user_id);
CREATE INDEX idx_events_start ON activity_events(start_ts);
CREATE UNIQUE INDEX idx_events_dedup ON activity_events(user_id, client_event_id);
```

Note: `source` is free TEXT (no CHECK) so new sources like `idle` are allowed.

### Agent local DB (buffer)

```sql
CREATE TABLE pending_events (
  client_event_id TEXT PRIMARY KEY,   -- uuid4
  payload         TEXT NOT NULL,      -- JSON of the event
  synced          INTEGER NOT NULL DEFAULT 0,   -- 0 pending, 1 synced, -1 rejected;
                                                -- reset to 0 when event updated
  created_at      TEXT NOT NULL,
  owner           TEXT,               -- username recorded for; NULL = --force data,
                                      -- never uploaded. Sync sends only owner = logged-in user
  updated_at      TEXT
);
CREATE TABLE agent_state (
  id           INTEGER PRIMARY KEY CHECK (id = 1),
  is_logged_in INTEGER NOT NULL DEFAULT 0,
  username     TEXT,
  token        TEXT,                  -- JWT; cleared on logout
  consented    INTEGER NOT NULL DEFAULT 0,
  consented_at TEXT,
  paused       INTEGER NOT NULL DEFAULT 0   -- tray Pause; a new login resets it (v6)
);
```

Sync marks a row synced only if its payload is unchanged since it was read, so
an update made mid-upload is never lost.

## 8. API contract (server)

- `POST /auth/login` — body `{username, password, device_name}` -> `{token, role}`.
  Also opens an `auth_sessions` row and upserts the device.
- `POST /auth/logout` — closes the current `auth_sessions` row.
- `POST /events` — auth: Bearer JWT. Body: list of events. **Upsert** on
  `(user_id, client_event_id)`: insert new, or UPDATE `end_ts`/`duration_sec`/etc.
  on an existing row. `user_id` is taken from the token, never the body.
- `GET /api/events?user_id=&from=&to=` — role-scoped:
  - `user`: `user_id` is forced to the caller; any other value is rejected (403).
  - `admin`: may pass a specific `user_id` or omit it to get all users.
- `GET /api/users` — **admin only**; lists users (+ `active_sessions`, `last_seen`)
  for the admin dashboard.
- `POST /api/users` — **admin only**, Bearer: `{username, password, role?,
  display_name?}` → 201 `{user_id, username, role}`; 400 bad name/weak password,
  409 name taken. Usernames: lowercase `a-z 0-9 _ . @ + -` (emails allowed).
- `POST /api/users/{id}/role` — **admin only**, Bearer: `{role: user|admin}`;
  404 unknown id; **409 when it would demote the last admin** (checked inside the
  same UPDATE, so concurrent demotions can't both pass). CLI: `manage set-role NAME
  admin|user` (same guard). There is no delete-user feature (so the "never delete
  the last admin" rule holds trivially; add the same guard if one is ever built).
- `POST /auth/register` — **public**, no auth: `{username, password, invite_code}`
  → 201 `{user_id, username, role:"user"}`. Only when `REGISTRATION_CODE` is set
  in server/.env (empty = off → 403); a wrong code → 403 (constant-time compare +
  an argon2-length delay); 409 name taken; 400 bad name/weak password. **Always
  creates role `user`, never admin.** It doesn't log in; the client logs in next.
  Dashboard twin: `GET/POST /register` (public form like `/login`: reads/writes
  no cookie; link on the login page only while registration is on) →
  `/login?registered=1`. Agent: login window "Create account…" (sign-up, then
  automatic login) and CLI `monitor-agent signup`.
- `POST /auth/password` — any role, Bearer: `{current_password, new_password}` →
  204; 400 wrong current / weak / unchanged. Argon2 re-hash, then **every session
  of that user ends** (agents + dashboard): all their tokens are revoked.
- `POST /api/users/{id}/revoke` — **admin only**, Bearer: force-logout = close all
  of that user's open sessions (agents + dashboard) → `{user_id, username,
  sessions_ended}`; 404 for an unknown id. CLI: `manage force-logout NAME`.
  Agents check `GET /api/me` when they have nothing to upload, so a revoke stops
  recording within one `SYNC_INTERVAL`.
- `GET /api/totals?user_id=&from=&to=&source=&group_by=app|user|user_app` — summed
  durations, same role scoping as `/api/events`.
- `GET /api/me` — the caller's identity.
- `GET /api/daily?user_id=&from=&to=&source=window&tz_offset=` — summed durations
  per local day (`tz_offset` = viewer's UTC offset in minutes; an event counts on
  the day it started). Same role scoping.
- `GET /api/export/events.csv` (same filters as `/api/events`, up to
  `EXPORT_MAX_ROWS`) and `GET /api/export/totals.csv` (time by app + time by site,
  per user) — role-scoped like `/api/events`, built on `scoped_filters`; text cells
  starting with `= + - @` get a leading `'` (CSV injection).
- `visible_only=true` (events + totals): drop `process` events unless
  `extra.has_visible_window` is true or the user focused a window of that app.
- Ingest upsert only moves forward: `end_ts` only to a later end; the
  `has_visible_window` flag is sticky. A stale copy can't undo a newer one.
- Logout (or a password change, or a new login on the same device) closes the
  session; its JWT is then rejected → server-side revocation.
- Dashboard: `/login`, `/logout`, `/dashboard`. Session cookie (itsdangerous-signed
  JWT, HttpOnly, SameSite=Strict) authenticates **GET/HEAD only** on `/api`; API
  writes need a Bearer token. Dashboard sessions have no device and cannot upload
  events.
  - **Documented exceptions** to the read-only cookie rule — dashboard form routes
    (not `/api`), each needing the session cookie **plus** the per-session CSRF
    token (`auth.csrf_token`):
    - `POST /dashboard/force-logout` (Phase 5A) — admin (`deps.dashboard_form_admin`).
    - `POST /dashboard/users` (create) and `POST /dashboard/users/{id}/role`
      (promote/demote, last-admin guard) — admin (`dashboard_form_admin`); the
      Users page is `GET /dashboard/users` (non-admins are redirected).
    - `POST /account/password` — any signed-in user, for themselves
      (`deps.dashboard_form_user`); needs the current password; on success every
      session ends, the cookie is cleared → `/login?changed=1`.
    The last three were approved with the final phase (the user asked for a Users
    page and a change-password form). Every `/api` write still requires a Bearer
    token; `POST /logout` only ends the caller's own session. Do not add other
    cookie writes without asking.
  - Admin dashboard: user picker + all users' totals, charts, events, sites and a
    "Terminal commands" card (`source=terminal`), Accounts card (force-logout) and
    the Users page; a top nav (`_topbar.html`): Dashboard · Users (admin) ·
    Password · Sign out.
- HTTPS: `python -m monitor_server.web.app` serves TLS when `SSL_CERTFILE` and
  `SSL_KEYFILE` are both set (one alone or a missing file = refuse to start).
  Behind Caddy/cloudflared, `X-Forwarded-Proto` is trusted from
  `FORWARDED_ALLOW_IPS` only. HSTS is sent on HTTPS responses.

Every endpoint that reads others' data MUST call the `require_admin` dependency.

## 9. Coding conventions

- Type hints everywhere; `ruff` + `black`; small functions.
- No bare `except`; use the `logging` module.
- Config only via `config.py` (no magic numbers in logic).
- All SQLite access through `sqlite_util.get_connection()`.
- Platform code only in adapter modules behind the `ActiveWindowProvider` protocol.
- Access-control checks live in `deps.py` / the API layer, not the templates.
- No new dependency without adding it to the relevant `requirements.txt`.
- Keep every phase runnable; never leave the app broken.

## 10. Build roadmap (phases)

Build strictly in order; don't start a phase until the previous one runs.

- **Phase 0 — Scaffold: DONE.** Both trees, env/requirements/pyproject, schema
  init, agent buffer + queue functions. Idempotent inits.
- **Phase 1 — Agent collector (Windows): DONE.** Active-window + durations,
  process snapshots (grouped by app; `extra.has_visible_window` flag), idle
  detection (`source='idle'`, focus ends at last input), redaction, WAL-safe DB +
  rotating backups, `--force` and `--report` CLI, 15 tests passing.
- **Phase 2 — Server + auth + roles + sync + dashboards (split 2A/2B): DONE.**
  33 server + 28 agent tests passing.
  - 2A: server auth (argon2 + JWT), role-scoped API (section 8) with **update-safe
    upsert** ingest; agent consent gate, login (stores JWT), update-safe sync loop;
    records/syncs only while logged in. First-run creates the admin.
  - 2B: dashboard — user sees own; admin sees a user picker + all users; date
    filter + "visible-window processes only" toggle; all reads via the API.
- **Phase 3 — Browser tabs (Chromium): DONE.** `extension/chromium` (MV3, tabs +
  nativeMessaging, incognito not allowed) reports the active tab of the focused
  window to host `com.monitor.agent` (`agent/.../ingest/native_host.py`): one host
  process per browser, writing to the same buffer DB (WAL; migrations use
  BEGIN IMMEDIATE so concurrent first-starts are safe). Browser events are written
  on close, like window events. They end on tab change, browser blur, idle, logout
  or disconnect; events under 1s are dropped. Stored URL: no query, fragment or
  credentials, secret-looking path segments redacted, `file:` paths dropped;
  extra = {domain, url}. Registration: `agent/scripts/register_native_host.ps1`
  (HKCU keys for Chrome, Edge, Brave; `-Uninstall`). Dashboard: Source=Browser shows
  time by site (`/api/totals?group_by=domain`). **Firefox: DONE** —
  `extension/firefox` (MV2 persistent background, `browser.*` API, fixed gecko id
  `tab-activity@monitor-agent.local`, incognito not_allowed), same message shape
  and host; host manifest uses `allowed_extensions` and the registry key
  `HKCU\Software\Mozilla\NativeMessagingHosts\com.monitor.agent`
  (`register_native_host.ps1 -Firefox`). Manifests are generated by
  `ingest/host_manifest.py`.
- **Phase 4 — Terminal: DONE.** `ingest/shell_history.py` reads PowerShell
  `ConsoleHost_history.txt` into `source='terminal'` point events (redacted title,
  end/duration null, start_ts = ingestion time, extra = {shell, time:"ingested",
  seq}). The loop calls it at recording start, every `SYNC_INTERVAL`, and at stop.
  A byte offset + tail hash (buffer v4 `ingest_offsets`) prevents duplicates and
  survives PSReadLine trimming; tracking starts at end-of-file whenever recording
  (re)starts, so nothing typed while logged out/off is stored. `TERMINAL_LOGGING`
  (default on) and `TERMINAL_HISTORY_PATH` in agent/.env. bash/zsh are stubs.
- **Cross-platform agent (split A/B).**
  - **A — collector + shell history on macOS/Linux: DONE** (see section 12).
  - **B — host registration + background services: DONE.** `ingest/register_host.py`
    (cross-platform; writes launcher + `com.monitor.agent.json` into each installed
    browser's NativeMessagingHosts dir on mac/linux, HKCU keys on Windows; `--firefox`,
    `--list`, `--uninstall`). `service.py install|start|stop|status|uninstall|show`:
    launchd agent `~/Library/LaunchAgents/com.monitor.agent.plist` (RunAtLoad, Aqua,
    KeepAlive only on failure) / systemd user unit `monitor-agent.service`
    (graphical-session.target, SIGTERM stop, Restart=on-failure); Windows delegates
    to `install_agent_task.ps1`. Both run `loop --background`.
- **Packaging (split A/B).**
  - **A — frozen-ready refactor: DONE.** One CLI, `python -m monitor_agent <cmd>`
    (`__main__.py`; console script `monitor-agent`): `run` (default), `configure`,
    `login`, `logout`, `status`, `consent`, `register`, `service`, `native-host`.
    The old `python -m monitor_agent.<module>` entry points still work (same
    `main()`s). `runtime.py` detects `sys.frozen`: frozen → `.env`/`data/` in the
    per-user app dir (`%LOCALAPPDATA%\Monitor`, `~/Library/Application Support/Monitor`,
    `~/.config/monitor`), and launchd/systemd/Task Scheduler/native-host launchers
    run `<exe> run --background` / `<exe> native-host` (`runtime.launch_command`).
    Unfrozen paths and commands are unchanged. `configure.py` writes
    MONITOR_SERVER_URL (+ CA copied to `ca.pem`) into that `.env` and reloads
    settings in place; a frozen first launch without a URL asks (GUI or console)
    before anything else — cancel = exit, nothing recorded.
  - **B — PyInstaller build + per-OS installers: DONE.** `agent/packaging/`:
    one spec (`monitor_agent.spec`, driven by `build_config.py`) — Windows onedir
    with `monitor-agent.exe` (console: CLI + native host) + `monitor-agentw.exe`
    (windowless: sign-in task); macOS `Monitor Agent.app` (LSUIElement, ad-hoc
    signed) in a .dmg; Linux onefile in a tarball. `build_windows.ps1` /
    `build_macos.sh` / `build_linux.sh` (separate build venv from
    `requirements-build.txt`, build dirs outside Drive, `-DryRun`/`--dry-run`) run
    `check_build.py` first. Installers (`windows/install.ps1` + `install.cmd`,
    `windows/monitor-agent.iss` for Inno Setup, `linux/install.sh`, macOS
    drag-to-Applications) all run `monitor-agent setup` = configure → register
    (every installed browser) → service install (which then shows consent + login).
    A frozen double-click: `setup` first time, then `run --background`. Native host:
    registration targets the console exe; a windowless start reopens the OS stdin
    handle. The Chromium extension has a fixed id (public `key` in its manifest):
    `host_manifest.CHROMIUM_EXTENSION_ID`, so `register` needs no options.
    Only the Windows package is built and tested here; mac/linux are built on
    those OSes. Unsigned: SmartScreen / Gatekeeper steps in README.
- **Phase 5 — Polish & deploy (split 5A/5B).**
  - **5A — deploy & ops: DONE.** Server TLS switch (`SSL_CERTFILE`/`SSL_KEYFILE`,
    `scripts/make_dev_cert.py` local CA; README: Caddy + Let's Encrypt or
    Cloudflare Tunnel). Agent trusts an extra CA via `MONITOR_CA_FILE` (never an
    off switch for verification). Background agent: `install_agent_task.ps1`
    registers a per-user at-logon task running `pythonw … --background` (tkinter
    consent + login dialogs, log to `AGENT_LOG`; decline = exit 0, nothing
    recorded); one agent per buffer DB (named mutex); `--stop` = graceful stop via a
    named event. Admin force-logout: API + CLI + dashboard Accounts card. Friend
    install guide in README.
  - **5B — dashboard polish: DONE.** Events/Totals CSV links (follow the filters;
    `/api/export/*.csv`), charts in plain HTML/CSS drawn by dashboard.js (no
    library, no CDN, CSP unchanged): focus time per day (`/api/daily`), time per app,
    time per site; top 10 + Other, hover/focus tooltips, light/dark tokens.

- **Phase 6 — Tray, notifications, admin & installers (final): DONE.**
  - **Tray** (`tray.py`, pystray + Pillow): `monitor-agent run` = the tray (the
    normal way); `run --headless` = the old console collector (also what the tray
    runs as its child, with `MONITOR_TRAY_CHILD=1`, which skips the collector's own
    dialogs). The tray records nothing itself: it supervises the collector
    (restart 30 s after a crash; a clean exit 0 = `run --stop`/`service stop` → the
    tray quits too) and reads/writes the shared `agent_state` (consent, login,
    `paused`). States: logged-out (or consent needed) / recording / paused; icon
    dot gray / green / amber. Menu: status line, Log in… (logged out), Pause ↔
    Resume, Log out, Open dashboard, Quit Monitor. Login/consent dialogs run in a
    `login --gui` child (macOS main-thread rule); exit 0 in, 1 not, 2 declined,
    3 no GUI. One tray per buffer DB (lock `<TOKEN_STORE>.tray`). No tray possible
    (no display / no backend) → falls back to headless. Logs: `tray.log` next to
    `AGENT_LOG`.
  - **Pause** = `agent_state.paused` (buffer v6) checked in `gate.decide_recording`
    (collector **and** browser host; even `--force`); a new login starts unpaused.
  - **Notifications** (`notify.notify(title, msg)`, never raises, False when no
    backend): Windows = the tray icon's balloon/toast, else a hidden PowerShell
    WinRT toast; macOS = UserNotifications (pyobjc) inside the .app, else
    `osascript`; Linux = `notify-send`. Sent by the tray on every transition:
    login/resume → "Monitoring started"; pause/logout → "Monitoring paused";
    session ended without the user (expiry, password change, admin revoke) →
    "Please log in again"; no consent → "Consent needed".
  - **Auto-start**: the at-sign-in service starts the tray (`run --background`;
    `service install --headless` / `install_agent_task.ps1 -Headless` = bare
    collector). A logged-out tray opens consent + login at once; a logged-in tray
    starts recording with a notification. Still consent-first: nothing is recorded
    before consent + login, and Pause / Log out stop it within one poll.
  - **Admin**: first admin from `SEED_ADMIN_USERNAME` / `SEED_ADMIN_PASSWORD`
    (server/.env, never in source) via `python -m monitor_server.db`, created only
    if absent (never reset). Users page + API + `manage set-role` (last-admin
    guard); change-my-password API + dashboard form (revokes every token).
  - **Self-registration** (user-approved): new users create their own `user`
    account with the admin's invite code (`REGISTRATION_CODE`; off when empty)
    from the agent's login window ("Create account…"), `monitor-agent signup`
    or the dashboard's `/register`. Consent is still shown before the login /
    sign-up window, and nothing is recorded before login.
  - **Installers**: Windows `setup.exe` (Inno Setup 6, per-user, icon) + zip; mac
    .dmg / linux tarball scripts updated (built on those OSes only). Every setup:
    server address → consent → login → tray running + starts at every sign-in.

## 11. Running & testing

```powershell
# venvs live OUTSIDE Drive, under %LOCALAPPDATA%\Monitor\venvs\

# ----- SERVER -----
cd "L:\My Drive\Monitor\server"
& $env:LOCALAPPDATA\Monitor\venvs\server\Scripts\Activate.ps1
pip install -r requirements.txt
python -m monitor_server.db                 # init DB + first admin (prompts)
python -m monitor_server.web.app            # WEB_HOST/WEB_PORT; HTTPS when SSL_* set
python -m monitor_server.manage force-logout alice
python -m monitor_server.manage set-role alice admin   # or user; last admin is kept

# ----- AGENT (each participant's machine) -----
cd "L:\My Drive\Monitor\agent"
& $env:LOCALAPPDATA\Monitor\venvs\agent\Scripts\Activate.ps1
pip install -r requirements.txt
python -m monitor_agent.collector.loop            # consent + login, then record/sync
python -m monitor_agent.collector.loop --force    # record without login (testing only)
python -m monitor_agent.collector.loop --report   # recent buffered events as a table
.\scripts\install_agent_task.ps1                  # background at sign-in (-Stop/-Status/-Uninstall)
python -m monitor_agent --help                    # the single CLI (= frozen monitor-agent)
python -m monitor_agent run                       # the tray app (normal way)
python -m monitor_agent run --headless            # console collector, no tray

# ----- PACKAGES (each on its own OS; outputs land outside Drive) -----
.\packaging\build_windows.ps1 [-DryRun]           # zip + install.cmd (+ Inno setup.exe)
./packaging/build_macos.sh [--dry-run]            # .app in a .dmg
./packaging/build_linux.sh [--dry-run]            # onefile in a tarball + install.sh
```

- Stop the loop with **Ctrl+C** (not by closing the window) so open events flush;
  a background agent with `--stop` (or `install_agent_task.ps1 -Stop`).
- Tests: `python -m pytest tests` with each venv (the other suite auto-skips), run
  from the repo root. Mock the active-window provider and the HTTP client.
- Required auth test: a `user` token cannot read another user's events (expect 403).
- Required sync test: an updated event upserts (no duplicate row).

## 12. Platform notes (Windows agent first)

- Active window: `win32gui.GetForegroundWindow()` + `GetWindowText()`; map to
  process via `win32process.GetWindowThreadProcessId()` + `psutil.Process`. Host
  processes (e.g. Settings) are unwrapped to the real app.
- Idle: `win32api.GetLastInputInfo()` + `GetTickCount()`; beyond `IDLE_THRESHOLD`
  close the current focus event (ending at last input) and log an `idle` gap.
- PowerShell history:
  `%APPDATA%\Microsoft\Windows\PowerShell\PSReadLine\ConsoleHost_history.txt`.

macOS / Linux (Part A):
- macOS: frontmost app via NSWorkspace; title = first on-screen layer-0 window of
  that PID in CGWindowListCopyWindowInfo, which needs **Screen Recording**
  permission (checked with CGPreflightScreenCaptureAccess; without it: app only,
  empty title, guidance logged). Idle via CGEventSourceSecondsSinceLastEventType.
- Linux: X11 only (`_NET_ACTIVE_WINDOW`, `_NET_WM_NAME`, `_NET_WM_PID`,
  MIT-SCREEN-SAVER). Wayland (XDG_SESSION_TYPE=wayland) or no DISPLAY: window and
  idle off with a clear message; processes + shell history continue.
- History: ~/.zsh_history (EXTENDED_HISTORY `: <epoch>:<dur>;cmd`, metafied
  bytes decoded) and ~/.bash_history (`#<epoch>` with HISTTIMEFORMAT). Real
  times are used when present; timestamped commands older than the tracking
  start (buffer v5 `ingest_offsets.since`) are dropped.
- Single instance + `--stop`: flock on `<TOKEN_STORE>.lock` + SIGTERM.
- Token at rest is unencrypted off Windows (no DPAPI) — a known gap.
- Background (Part B): under launchd the Screen Recording grant must go to the
  venv's real Python binary, not the terminal. Linux needs `python3-tk` for the
  dialogs; snap/flatpak browsers ignore home-dir host manifests.

## 13. Config keys (.env)

Server (`server/.env`):
```
DB_PATH=./data/monitor.db       # stays on Drive (user choice); WAL-safe via sqlite_util
JWT_SECRET=change-me            # python -c "import secrets; print(secrets.token_urlsafe(48))"
JWT_EXPIRY_HOURS=12
SESSION_SECRET=change-me
WEB_HOST=127.0.0.1              # set 0.0.0.0 only for LAN testing; use TLS for real
WEB_PORT=8000
SSL_CERTFILE=                   # both set = HTTPS (scripts/make_dev_cert.py for LAN)
SSL_KEYFILE=
FORWARDED_ALLOW_IPS=127.0.0.1   # proxies trusted for X-Forwarded-Proto
EXPORT_MAX_ROWS=100000          # most event rows per CSV export
SEED_ADMIN_USERNAME=            # e.g. admin@gmail.com; created by `python -m monitor_server.db`
SEED_ADMIN_PASSWORD=            # only if absent; never committed; change it after first login
REGISTRATION_CODE=              # empty = no self-sign-up; set = invite code for new users
```
Agent (`agent/.env`):
```
MONITOR_SERVER_URL=http://127.0.0.1:8000
POLL_INTERVAL=2
IDLE_THRESHOLD=60
SYNC_INTERVAL=15
TOKEN_STORE=./data/agent_state.db   # stays on Drive; never shared across machines
TERMINAL_LOGGING=on                 # off = shell history never read
TERMINAL_HISTORY_PATH=              # empty = PSReadLine default
MONITOR_CA_FILE=                    # extra CA to trust (LAN self-signed); empty = system
AGENT_LOG=./data/logs/agent.log     # --background mode log
```