# Monitor — macOS Installation Guide

## What this is
Monitor records your app, browser, and terminal activity and syncs it to a server
your admin runs, so you and your admin can see how time is spent. It records **only
while you are logged in**, and you can pause or log out at any time. Nothing is
recorded until you accept the consent notice and sign in.

## Before you start
- macOS 12 or later.
- From your admin, you need: the **server address** (e.g. `https://your-server`),
  your **username**, and your **password**.

## Install
1. Open the `.dmg` file and **drag "Monitor Agent" into Applications**.
2. Open **Applications** and launch **Monitor Agent**.
3. macOS will warn that it is from an unidentified developer (the app is safe but not
   notarized):
   - **macOS 15 or later:** click **Done**, then go to
     **System Settings -> Privacy & Security**, scroll down, and click **Open Anyway**.
   - **macOS 14 or earlier:** **Control-click** the app in Applications, then **Open**.

## First-time setup
1. Enter the **server address** your admin gave you.
2. Read the consent notice and click **I agree**. (Declining means nothing is recorded.)
3. **Log in** with your username and password.
   - **New user?** If your admin gave you an **invite code** instead of an account,
     click **Create account…** in the login window, choose a username and a
     password (at least 8 characters), type the invite code, and click
     **Create account**. You are logged in right away.
4. Recording starts and a **"Monitoring started"** notification appears.

## Allow window titles (recommended)
To record which window/app is in focus, grant Screen Recording permission:
**System Settings -> Privacy & Security -> Screen Recording** -> enable **Monitor Agent**,
then quit and reopen it. Without this, running apps and terminal history are still
recorded, but window titles are not.

## Using it
- The Monitor icon sits in the **menu bar** (top-right).
  - **Green** dot = recording, **Amber** = paused, **Gray** = logged out.
- The menu has: **Pause/Resume**, **Log out**, **Log in**, **Open dashboard**, **Quit**.
- Pause or Log out stops recording immediately and shows "Monitoring paused".
- Monitor starts again automatically each time you log in to your Mac.

## Browser tabs (optional)
Load the bundled `extension/chromium` folder in Chrome/Edge/Brave via
**Extensions -> Developer mode -> Load unpacked**. It connects automatically.

## Verify it is working
- Open the dashboard (menu -> **Open dashboard**) and sign in; today's activity
  should appear within about 15 seconds.
- Or run in Terminal:
  `"/Applications/Monitor Agent.app/Contents/MacOS/monitor-agent" status` -> it should
  say **Logged in: yes**.

## Uninstall
Quit from the menu bar, then drag **Monitor Agent** from Applications to the Trash.
Your recorded data on the server is kept.

## Troubleshooting
- **Window titles blank:** grant Screen Recording (see above), then restart the app.
- **"Please log in again":** your session expired. Menu -> **Log in**.
- **App won't open:** redo the "Open Anyway" / Control-click step above.
