// Monitor: tab activity (Manifest V3 service worker).
//
// Watches which tab is active in the FOCUSED browser window and sends each
// change to the local Monitor agent through native messaging:
//   {browser, url, title, ts}    url = null -> no tab of this browser is in focus
// The agent cuts URLs down (no query strings, no credentials) before storing,
// and records nothing while its user is logged out. Incognito is never seen
// ("incognito": "not_allowed" in the manifest).
"use strict";

const HOST = "com.monitor.agent";
const DEBOUNCE_MS = 300;       // coalesce bursts (e.g. focus NONE -> new window on switch)
const RECONNECT_MS = 30_000;   // after the host fails to start, retry this often at most

let port = null;
let lastSentKey = null;
let lastConnectFailure = 0;
let timer = null;

function browserName() {
  if (navigator.brave) return "brave";
  const brands = (navigator.userAgentData && navigator.userAgentData.brands) || [];
  const names = brands.map((b) => b.brand);
  if (names.includes("Microsoft Edge")) return "edge";
  if (names.includes("Google Chrome")) return "chrome";
  return "chromium";
}
const BROWSER = browserName();

function connect() {
  if (port) return port;
  if (Date.now() - lastConnectFailure < RECONNECT_MS) return null;
  try {
    port = chrome.runtime.connectNative(HOST);
  } catch (err) {
    console.warn("Monitor: cannot start native host:", err);
    lastConnectFailure = Date.now();
    return null;
  }
  port.onDisconnect.addListener(() => {
    // Host not registered / not installed, or it exited.
    const err = chrome.runtime.lastError;
    if (err) {
      console.warn("Monitor: native host disconnected:", err.message);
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
    win = await chrome.windows.getLastFocused({ windowTypes: ["normal"] });
  } catch {
    return null; // no browser windows left
  }
  if (!win || !win.focused || win.state === "minimized") return null;
  const [tab] = await chrome.tabs.query({ active: true, windowId: win.id });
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

chrome.tabs.onActivated.addListener(scheduleReport);
chrome.tabs.onUpdated.addListener((_tabId, changeInfo, tab) => {
  if (tab.active && (changeInfo.url !== undefined || changeInfo.title !== undefined)) {
    scheduleReport();
  }
});
chrome.tabs.onRemoved.addListener(scheduleReport);
chrome.windows.onFocusChanged.addListener(scheduleReport);
chrome.windows.onRemoved.addListener(scheduleReport);
chrome.runtime.onStartup.addListener(scheduleReport);
chrome.runtime.onInstalled.addListener(scheduleReport);
// The service worker can be restarted at any time; report the current state.
scheduleReport();
