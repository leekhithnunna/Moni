// Monitor: tab activity, Firefox port of extension/chromium/background.js.
//
// Same logic and the same message shape as the Chromium extension:
//   {browser: "firefox", url, title, ts}   url = null -> no Firefox tab is in focus
// sent to the local Monitor agent ("com.monitor.agent") through native messaging.
// The agent cuts URLs down (no query strings, no credentials) before storing, and
// records nothing while its user is logged out.
//
// Differences from Chromium:
// - browser.* promise API (no callbacks, no chrome.runtime.lastError).
// - A persistent background page (Manifest V2). Firefox suspends MV3 background
//   scripts when idle, which would drop the native port mid-tab.
// - Private windows: "incognito": "not_allowed" in the manifest, so the extension
//   never runs there; while one is focused, no Firefox tab counts as in focus.
"use strict";

const HOST = "com.monitor.agent";
const BROWSER = "firefox";
const DEBOUNCE_MS = 300;       // coalesce bursts (e.g. focus NONE -> new window on switch)
const RECONNECT_MS = 30_000;   // after the host fails to start, retry this often at most

let port = null;
let lastSentKey = null;
let lastConnectFailure = 0;
let timer = null;

function connect() {
  if (port) return port;
  if (Date.now() - lastConnectFailure < RECONNECT_MS) return null;
  try {
    port = browser.runtime.connectNative(HOST);
  } catch (err) {
    console.warn("Monitor: cannot start native host:", err);
    lastConnectFailure = Date.now();
    return null;
  }
  port.onDisconnect.addListener((p) => {
    // Host not registered / not installed, or it exited. Firefox reports the
    // reason on the port itself.
    if (p.error) {
      console.warn("Monitor: native host disconnected:", p.error.message);
      lastConnectFailure = Date.now();
    }
    port = null;
    lastSentKey = null; // resend the current tab after reconnecting
  });
  return port;
}

function send(message) {
  const p = connect();
  if (!p) return;
  try {
    p.postMessage(message);
  } catch (err) {
    console.warn("Monitor: send failed:", err);
    port = null;
    lastSentKey = null;
  }
}

async function activeTabOfFocusedWindow() {
  let win;
  try {
    win = await browser.windows.getLastFocused({ windowTypes: ["normal"] });
  } catch {
    return null; // no browser windows left
  }
  if (!win || !win.focused || win.state === "minimized" || win.incognito) return null;
  const [tab] = await browser.tabs.query({ active: true, windowId: win.id });
  if (!tab || tab.incognito || !tab.url) return null;
  return tab;
}

async function report() {
  const tab = await activeTabOfFocusedWindow();
  const message = tab
    ? { browser: BROWSER, url: tab.url, title: tab.title || "", ts: Date.now() }
    : { browser: BROWSER, url: null, title: null, ts: Date.now() };
  const key = tab ? `${tab.id}\n${tab.url}\n${tab.title}` : "none";
  if (key === lastSentKey) return;
  lastSentKey = key;
  send(message);
}

function scheduleReport() {
  clearTimeout(timer);
  timer = setTimeout(() => {
    report().catch((err) => console.warn("Monitor: report failed:", err));
  }, DEBOUNCE_MS);
}

browser.tabs.onActivated.addListener(scheduleReport);
browser.tabs.onUpdated.addListener((_tabId, changeInfo, tab) => {
  if (tab.active && (changeInfo.url !== undefined || changeInfo.title !== undefined)) {
    scheduleReport();
  }
});
browser.tabs.onRemoved.addListener(scheduleReport);
browser.windows.onFocusChanged.addListener(scheduleReport);
browser.windows.onRemoved.addListener(scheduleReport);
browser.runtime.onStartup.addListener(scheduleReport);
browser.runtime.onInstalled.addListener(scheduleReport);
// Report the current state as soon as the page loads.
scheduleReport();
