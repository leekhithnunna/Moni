# Monitor — Windows Installation Guide

## What this is
Monitor records your app, browser, and terminal activity and syncs it to a server
your admin runs, so you and your admin can see how time is spent. It records **only
while you are logged in**, and you can pause or log out at any time. Nothing is
recorded until you accept the consent notice and sign in.

## Before you start
- Windows 10 or 11.
- From your admin, you need: the **server address** (e.g. `https://your-server`),
  your **username**, and your **password**.

## Install
1. Double-click `monitor-agent-0.1.0-windows-setup.exe` (or `install.cmd` from the zip).
2. If Windows shows **"Windows protected your PC"** (SmartScreen), click
   **More info** -> **Run anyway**. The app is safe but is not code-signed.
3. Click **Install**. Keep **"Set up the agent now"** ticked, then click **Finish**.

## First-time setup
1. Enter the **server address** your admin gave you.
2. Read the consent notice and click **I agree**. (Declining means nothing is recorded.)
3. **Log in** with your username and password.
   - **New user?** If your admin gave you an **invite code** instead of an account,
     click **Create account…** in the login window, choose a username and a
     password (at least 8 characters), type the invite code, and click
     **Create account**. You are logged in right away.
4. Recording starts and a **"Monitoring started"** notification appears.

## Using it
- The Monitor icon sits in the **system tray** (click the `^` arrow next to the clock
  if it is hidden).
  - **Green** dot = recording, **Amber** = paused, **Gray** = logged out.
- The tray menu has: **Pause/Resume**, **Log out**, **Log in**, **Open dashboard**, **Quit**.
- Pause or Log out stops recording immediately and shows "Monitoring paused".
- Monitor starts again automatically every time you sign in to Windows.

## Browser tabs (optional)
To record browser tabs, open `chrome://extensions` (or `edge://`, `brave://`), turn on
**Developer mode**, click **Load unpacked**, and pick the bundled `extension\chromium`
folder. It connects automatically after that.

## Verify it is working
- Open the dashboard (tray menu -> **Open dashboard**) and sign in; today's activity
  should appear within about 15 seconds.
- Or run in a terminal:
  `"%LOCALAPPDATA%\Programs\Monitor\monitor-agent.exe" status` -> it should say
  **Logged in: yes**.

## Uninstall
**Settings -> Apps -> Monitor Agent -> Uninstall.** Your recorded data on the server
is kept.

## Troubleshooting
- **No tray icon:** click the `^` arrow near the clock; Windows may be hiding it.
- **"Please log in again":** your session expired. Tray menu -> **Log in**.
- **Nothing on the dashboard:** check the tray dot is green and the server address is
  correct (tray menu shows the state).
