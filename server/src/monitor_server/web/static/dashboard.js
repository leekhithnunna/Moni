// Monitor dashboard. Every number comes from the role-scoped /api endpoints
// (authenticated by the session cookie). All agent-supplied text goes in with
// textContent, never innerHTML.
"use strict";

const ME = {
  id: Number(document.body.dataset.userId),
  role: document.body.dataset.role,
};
const IS_ADMIN = ME.role === "admin";
const PAGE_SIZE = 200;
const $ = (sel) => document.querySelector(sel);

const state = { offset: 0, loadToken: 0, notice: "" };

// ---------- formatting ----------

function fmtDuration(sec) {
  if (sec === null || sec === undefined) return "open";
  sec = Math.round(sec);
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  if (h) return `${h}h ${String(m).padStart(2, "0")}m`;
  if (m) return `${m}m ${String(s).padStart(2, "0")}s`;
  return `${s}s`;
}

function fmtTime(iso) {
  const d = new Date(iso);
  return d.toLocaleString(undefined, {
    month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit",
  });
}

function el(tag, text, cls) {
  const node = document.createElement(tag);
  if (text !== undefined && text !== null) node.textContent = text;
  if (cls) node.className = cls;
  return node;
}

// ---------- dates (inputs are local calendar days, API wants UTC instants) ----------

function ymd(d) {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}
function localMidnight(value) {
  const [y, m, d] = value.split("-").map(Number);
  return new Date(y, m - 1, d);
}
function setRange(name) {
  const today = new Date();
  const days = { today: 0, "7d": 6, "30d": 29 }[name];
  const from = new Date(today.getFullYear(), today.getMonth(), today.getDate() - days);
  $("#f-from").value = ymd(from);
  $("#f-to").value = ymd(today);
  markRange(name);
}
function markRange(name) {
  document.querySelectorAll(".chip").forEach((c) =>
    c.setAttribute("aria-pressed", String(c.dataset.range === name)));
}

// ---------- API ----------

function baseParams() {
  const p = new URLSearchParams();
  if (IS_ADMIN && $("#f-user").value) p.set("user_id", $("#f-user").value);
  if ($("#f-from").value) p.set("from", localMidnight($("#f-from").value).toISOString());
  if ($("#f-to").value) {
    const end = localMidnight($("#f-to").value);
    end.setDate(end.getDate() + 1); // "To" day is inclusive
    p.set("to", end.toISOString());
  }
  if ($("#f-visible").checked) p.set("visible_only", "true");
  return p;
}

async function api(path, params) {
  const res = await fetch(`${path}?${params}`, { credentials: "same-origin" });
  if (res.status === 401) {
    window.location.href = "/login";
    throw new Error("Signed out");
  }
  if (!res.ok) {
    let detail = res.statusText;
    try { detail = (await res.json()).detail || detail; } catch { /* not JSON */ }
    throw new Error(`${res.status}: ${detail}`);
  }
  return res.json();
}

function totals(extra) {
  const p = baseParams();
  for (const [k, v] of Object.entries(extra)) p.set(k, v);
  return api("/api/totals", p);
}

// ---------- rendering ----------

function shareCell(value, max) {
  const td = el("td");
  const wrap = el("div", null, "share");
  const bar = el("div", null, "bar");
  const fill = el("span");
  const pct = max > 0 ? (100 * value) / max : 0;
  fill.style.width = `${pct.toFixed(1)}%`;
  bar.appendChild(fill);
  bar.title = fmtDuration(value);
  wrap.append(bar, el("span", `${Math.round(pct)}%`, "pct"));
  td.appendChild(wrap);
  return td;
}

function emptyRow(tbody, cols, text) {
  const tr = el("tr");
  const td = el("td", text, "empty");
  td.colSpan = cols;
  tr.appendChild(td);
  tbody.appendChild(tr);
}

function renderApps(rows, source) {
  const label = {
    window: "Focus time by app",
    process: "Open time by app (closed processes)",
    browser: "Time by site (active tab)",
  };
  $("#apps-title").textContent = label[source] || "Focus time by app";
  $("#apps-table thead th").textContent = source === "browser" ? "Site" : "App";
  const tbody = $("#apps-table tbody");
  tbody.replaceChildren();
  if (!rows.length) return emptyRow(tbody, 3, "No activity in this range.");
  const sum = rows.reduce((a, r) => a + r.total_sec, 0);
  for (const r of rows) {
    const tr = el("tr");
    const name = source === "browser" ? r.domain || "(browser page)" : r.app_name || "(unknown)";
    tr.append(el("td", name), el("td", fmtDuration(r.total_sec), "num"),
      shareCell(r.total_sec, sum));
    tbody.appendChild(tr);
  }
}

function renderUsers(focusRows, idleRows) {
  const tbody = $("#users-table tbody");
  tbody.replaceChildren();
  const idleBy = new Map(idleRows.map((r) => [r.user_id, r.total_sec]));
  const users = new Map(focusRows.map((r) => [r.user_id, { name: r.username, focus: r.total_sec }]));
  for (const r of idleRows) if (!users.has(r.user_id)) users.set(r.user_id, { name: r.username, focus: 0 });
  if (!users.size) return emptyRow(tbody, 4, "No activity in this range.");
  const sum = [...users.values()].reduce((a, u) => a + u.focus, 0);
  for (const [id, u] of [...users.entries()].sort((a, b) => b[1].focus - a[1].focus)) {
    const tr = el("tr");
    tr.append(el("td", u.name), el("td", fmtDuration(u.focus), "num"),
      el("td", fmtDuration(idleBy.get(id) || 0), "num"), shareCell(u.focus, sum));
    tbody.appendChild(tr);
  }
}

function renderTiles(focusRows, idleRows, appRows) {
  const sum = (rows) => rows.reduce((a, r) => a + r.total_sec, 0);
  $("#t-focus").textContent = fmtDuration(sum(focusRows));
  $("#t-idle").textContent = fmtDuration(sum(idleRows));
  $("#t-apps").textContent = appRows.length >= 1000 ? "1000+" : String(appRows.length);
  $("#t-switches").textContent = String(focusRows.reduce((a, r) => a + r.events, 0));
}

function appendEvents(rows) {
  const tbody = $("#events-table tbody");
  const cols = IS_ADMIN ? 7 : 6;
  if (!rows.length && state.offset === 0) emptyRow(tbody, cols, "No events in this range.");
  for (const e of rows) {
    const tr = el("tr");
    tr.appendChild(el("td", fmtTime(e.start_ts), "time"));
    if (IS_ADMIN) tr.appendChild(el("td", e.username));
    tr.appendChild(el("td", e.device_name || "–"));
    const src = el("td");
    src.appendChild(el("span", e.source, "src"));
    tr.appendChild(src);
    const app = el("td", e.app_name || "–");
    if (e.source === "browser" && e.extra && e.extra.domain) {
      app.appendChild(el("span", ` · ${e.extra.domain}`, "sub"));
      app.title = e.extra.url || "";
    }
    tr.appendChild(app);
    const title = el("td", e.title || "", "title");
    title.title = e.title || "";
    tr.appendChild(title);
    // Terminal commands are point events (history files have no durations).
    tr.appendChild(el("td", e.source === "terminal" ? "–" : fmtDuration(e.duration_sec), "num"));
    tbody.appendChild(tr);
  }
  $("#more").hidden = rows.length < PAGE_SIZE;
}

function setStatus(text, isError) {
  const s = $("#status");
  s.textContent = text;
  s.classList.toggle("error", Boolean(isError));
}

// ---------- loading ----------

async function loadEvents(token) {
  const p = baseParams();
  if ($("#f-source").value) p.set("source", $("#f-source").value);
  p.set("limit", String(PAGE_SIZE));
  p.set("offset", String(state.offset));
  const rows = await api("/api/events", p);
  if (token === state.loadToken) appendEvents(rows);
}

async function loadAll() {
  const token = ++state.loadToken; // ignore responses from superseded loads
  state.offset = 0;
  $("#events-table tbody").replaceChildren();
  setStatus("Loading…");
  const chosen = $("#f-source").value;
  const appSource = ["process", "browser"].includes(chosen) ? chosen : "window";
  const appGroup = appSource === "browser" ? "domain" : "app";
  try {
    const [apps, appCount, focus, idle] = await Promise.all([
      totals({ source: appSource, group_by: appGroup, limit: "50" }),
      totals({ source: "window", group_by: "app", limit: "1000" }),
      totals({ source: "window", group_by: "user" }),
      totals({ source: "idle", group_by: "user" }),
      loadEvents(token),
    ]);
    if (token !== state.loadToken) return;
    renderApps(apps, appSource);
    renderTiles(focus, idle, appCount);
    if (IS_ADMIN) renderUsers(focus, idle);
    setStatus(`${state.notice}Updated ${new Date().toLocaleTimeString()}`);
    state.notice = "";
  } catch (err) {
    if (token === state.loadToken) setStatus(`Couldn't load: ${err.message}`, true);
  }
}

// Admin: one row per account with a Force logout form. The form posts to the
// dashboard route with the per-session CSRF token; the server re-checks admin.
function renderAccounts(users) {
  const tbody = $("#accounts-table tbody");
  tbody.replaceChildren();
  for (const u of users) {
    const tr = el("tr");
    tr.append(el("td", u.username), el("td", u.role),
      el("td", String(u.active_sessions), "num"),
      el("td", u.last_seen ? fmtTime(u.last_seen) : "–"));
    const td = el("td", null, "num");
    const form = el("form");
    form.method = "post";
    form.action = "/dashboard/force-logout";
    for (const [name, value] of [["user_id", String(u.id)], ["csrf", document.body.dataset.csrf]]) {
      const input = el("input");
      input.type = "hidden";
      input.name = name;
      input.value = value;
      form.appendChild(input);
    }
    const self = u.id === ME.id;
    const btn = el("button", "Force logout", "ghost danger");
    btn.type = "submit";
    btn.disabled = u.active_sessions === 0 && !self;
    form.appendChild(btn);
    form.addEventListener("submit", (ev) => {
      const msg = self
        ? "This ends your own logins too, including this dashboard. Continue?"
        : `End all of ${u.username}'s logins? Their agents stop recording until they log in again.`;
      if (!window.confirm(msg)) ev.preventDefault();
    });
    td.appendChild(form);
    tr.appendChild(td);
    tbody.appendChild(tr);
  }
}

async function loadUsers() {
  const users = await api("/api/users", new URLSearchParams());
  const select = $("#f-user");
  for (const u of users) {
    const opt = el("option", u.display_name ? `${u.display_name} (${u.username})` : u.username);
    opt.value = String(u.id);
    select.appendChild(opt);
  }
  renderAccounts(users);
}

// After a force logout the server redirects to /dashboard?revoked=name&ended=n.
function takeRevokedNotice() {
  const q = new URLSearchParams(window.location.search);
  if (!q.has("revoked")) return;
  const n = Number(q.get("ended")) || 0;
  state.notice = `Force-logged-out ${q.get("revoked")}: ${n} login${n === 1 ? "" : "s"} ended. `;
  history.replaceState(null, "", "/dashboard");
}

// ---------- wiring ----------

document.addEventListener("DOMContentLoaded", async () => {
  setRange("today");
  document.querySelectorAll(".chip").forEach((c) =>
    c.addEventListener("click", () => { setRange(c.dataset.range); loadAll(); }));
  for (const id of ["#f-from", "#f-to"]) {
    $(id).addEventListener("change", () => { markRange(null); loadAll(); });
  }
  for (const id of ["#f-source", "#f-visible"]) $(id).addEventListener("change", loadAll);
  if (IS_ADMIN) {
    $("#f-user").addEventListener("change", loadAll);
    try { await loadUsers(); } catch (err) { setStatus(`Couldn't load users: ${err.message}`, true); }
  }
  $("#more").addEventListener("click", async () => {
    state.offset += PAGE_SIZE;
    try { await loadEvents(state.loadToken); } catch (err) { setStatus(err.message, true); }
  });
  takeRevokedNotice();
  loadAll();
});
