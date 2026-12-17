# Monitor — Linux Installation Guide

## What this is
Monitor records your app, browser, and terminal activity and syncs it to a server
your admin runs, so you and your admin can see how time is spent. It records **only
while you are logged in**, and you can pause or log out at any time. Nothing is
recorded until you accept the consent notice and sign in.

## Before you start
- A 64-bit Linux desktop.
- From your admin, you need: the **server address** (e.g. `https://your-server`),
  your **username**, and your **password**.

## Install
1. Extract the package and run the installer:
   ```bash
   tar xzf monitor-agent-0.1.0-linux-x64.tar.gz
   cd monitor-agent-0.1.0-linux-x64
   ./install.sh
   ```
   This installs per-user and sets up a background service that starts at login.

## First-time setup
1. Enter the **server address** your admin gave you.
2. Read the consent notice and click/type **I agree**. (Declining means nothing is recorded.)
3. **Log in** with your username and password.
   - **New user?** If your admin gave you an **invite code** instead of an account,
     click **Create account…** in the login window, choose a username and a
     password (at least 8 characters), type the invite code, and click
     **Create account**. You are logged in right away.
4. Recording starts and a **"Monitoring started"** notification appears.

## Using it
- The Monitor icon appears in the **system tray / top bar**.
  - **Green** dot = recording, **Amber** = paused, **Gray** = logged out.
- The menu has: **Pause/Resume**, **Log out**, **Log in**, **Open dashboard**, **Quit**.
- Pause or Log out stops recording immediately and shows "Monitoring paused".
- Monitor starts again automatically each time you log in.

## Important Linux notes
- **GNOME hides tray icons.** If you see no icon, install the **AppIndicator**
  GNOME extension. Monitor still records without a visible tray icon.
- **Wayland limitation:** on a Wayland session, only **running apps and terminal
  history** are recorded. Window-focus and idle tracking need an **X11** session
  (they are blocked on Wayland by design). Log in with an "Xorg"/"X11" session to
  get full window tracking.
- **Snap/Flatpak browsers** cannot connect the tab extension; use a normally
  installed browser if you want browser-tab tracking.

## Browser tabs (optional)
Load the bundled `extension/chromium` folder in Chrome/Chromium/Edge/Brave via
**Extensions -> Developer mode -> Load unpacked**. It connects automatically.

## Verify it is working
- Open the dashboard (tray menu -> **Open dashboard**) and sign in; today's activity
  should appear within about 15 seconds.
- Or run in a terminal: `monitor-agent status` -> it should say **Logged in: yes**.
  (If the login window does not appear, run `monitor-agent login` in a terminal.)

## Service control
```bash
monitor-agent service status
monitor-agent service stop
monitor-agent service start
monitor-agent service uninstall
```

## Uninstall
Run `monitor-agent service uninstall`, then delete the extracted folder. Your
recorded data on the server is kept.
