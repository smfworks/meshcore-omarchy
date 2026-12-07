// MeshCore for Omarchy web UI. Everything from the mesh is rendered as text
// (never as HTML).
import * as maplibregl from "./vendor/maplibre/maplibre-gl.mjs";
import { describeRequestError } from "./errors.js";
import { createFlash } from "./flash.js";

const state = {
  status: null,
  contacts: [],
  channels: [],
  heard: [],
  conversations: [],
  current: null, // {kind, peer}
  messages: [],
  map: null,
  markers: new Map(),
};

// ---- helpers --------------------------------------------------------------
function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (v !== false && v !== null && v !== undefined) el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) {
    if (c === null || c === undefined || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}
const $ = (id) => document.getElementById(id);

async function api(method, path, body) {
  let res;
  try {
    res = await fetch(path, {
      method,
      headers: body ? { "Content-Type": "application/json" } : {},
      body: body ? JSON.stringify(body) : undefined,
      credentials: "same-origin",
    });
  } catch (err) {
    const wrapped = new Error(describeRequestError(err, null, 0));
    wrapped.cause = err;
    throw wrapped;
  }
  const data = res.status === 204 ? null : await res.json().catch(() => null);
  if (!res.ok) {
    const err = new Error(describeRequestError(null, data, res.status));
    err.status = res.status;
    err.data = data;
    throw err;
  }
  return data;
}

function toast(text, bad = false) {
  const t = $("toast");
  t.textContent = text;
  t.className = bad ? "bad" : "";
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => t.classList.add("hidden"), 4000);
}

function ago(epochSeconds) {
  if (!epochSeconds) return "never";
  const s = Math.max(0, Date.now() / 1000 - epochSeconds);
  if (s < 90) return `${Math.round(s)}s ago`;
  if (s < 5400) return `${Math.round(s / 60)}m ago`;
  if (s < 172800) return `${Math.round(s / 3600)}h ago`;
  return `${Math.round(s / 86400)}d ago`;
}
const clock = (epoch) => new Date(epoch * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
const bytes = (s) => new TextEncoder().encode(s).length;

function contactName(key) {
  const c = state.contacts.find((x) => x.public_key === key || x.public_key.startsWith(key));
  return c ? c.name : key.slice(0, 12);
}
function channelName(idx) {
  const c = state.channels.find((x) => String(x.idx) === String(idx));
  return c ? c.name : `Channel ${idx}`;
}
function isPublic(conv) {
  if (!conv || conv.kind !== "channel") return false;
  const c = state.channels.find((x) => String(x.idx) === String(conv.peer));
  return !!(c && c.is_public);
}

// ---- tabs -----------------------------------------------------------------
const flash = createFlash({ api, h, toast, root: $("tab-flash") });
document.querySelectorAll("#tabs button").forEach((b) =>
  b.addEventListener("click", () => showTab(b.dataset.tab)),
);
function showTab(name) {
  document.querySelectorAll("#tabs button").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
  document.querySelectorAll(".tab").forEach((s) => s.classList.toggle("active", s.id === `tab-${name}`));
  if (name === "map") ensureMap();
  if (name === "ai") loadAudit();
  if (name === "contacts") loadContacts();
  if (name === "flash") flash.show();
}

// ---- status ---------------------------------------------------------------
function renderStatus() {
  const st = state.status;
  if (!st) return;
  $("link-dot").className = `dot ${st.connected ? "ok" : "bad"}`;
  const me = st.self || {};
  $("node-name").textContent = me.name || "MeshCore";
  const bits = [];
  setRadioOnline(!!st.connected);
  if (!st.connected) bits.push(st.last_error || "Radio offline");
  if (st.battery_mv) bits.push(`${(st.battery_mv / 1000).toFixed(2)} V`);
  if (st.noise_floor !== null && st.noise_floor !== undefined) bits.push(`noise ${st.noise_floor} dBm`);
  if (st.airtime) bits.push(`air ${st.airtime.duty_pct.toFixed(2)}%`);
  $("node-meta").textContent = bits.join(" · ");

  const radio = me.radio || {};
  const dev = st.device || {};
  kv($("radio-info"), [
    ["Link", st.connected ? "connected" : `offline${st.last_error ? ` — ${st.last_error}` : ""}`],
    ["Device", dev.model ? `${dev.model}, firmware ${dev.firmware} (${dev.firmware_build})` : "—"],
    ["Node", me.name ? `${me.name} (${me.public_key_prefix}…)` : "—"],
    ["Radio", radio.freq_mhz ? `${radio.freq_mhz} MHz · BW ${radio.bw_khz} kHz · SF${radio.sf} · CR 4/${radio.cr}` : "—"],
    ["TX power", radio.tx_power_dbm ? `${radio.tx_power_dbm} dBm (max ${me.max_tx_power_dbm})` : "—"],
    ["Battery", st.battery_mv ? `${st.battery_mv} mV` : "—"],
    ["Noise floor", st.noise_floor ?? "—"],
    ["Last RSSI / SNR", st.last_rssi !== undefined && st.last_rssi !== null ? `${st.last_rssi} dBm / ${st.last_snr} dB` : "—"],
    ["Packets heard (1 h)", st.rx_last_hour ? st.rx_last_hour.packets : 0],
    ["Contacts", st.contacts],
  ]);
  const air = st.airtime || {};
  kv($("airtime"), [
    ["All transmissions", `${(air.used_s || 0).toFixed(2)} s (${(air.duty_pct || 0).toFixed(3)}%)`],
    ["AI bot", `${(air.bot_used_s || 0).toFixed(2)} s of ${(air.bot_budget_s || 0).toFixed(0)} s budget`],
  ]);
  if (st.maps) {
    const m = st.maps;
    kv($("maps-info"), m.state === "absent"
      ? [["State", "not downloaded (run: mcx maps download)"]]
      : [
          ["State", m.state],
          ["Build", m.build],
          ["Chunks", `${m.chunks_done} of ${m.chunks_total}`],
          ["On disk", `${(m.bytes_done / 1e9).toFixed(2)} GB${m.state === "partial" ? ` of ~${(m.bytes_estimated / 1e9).toFixed(1)} GB estimated so far` : ""}`],
          ["Max zoom", m.maxzoom],
        ]);
  }
  const bot = st.bot;
  $("bot-tag").textContent = bot.tag;
  $("bot-state").textContent = bot.killed ? "killed" : bot.active ? "on" : "off";
  $("bot-state").className = `pill ${bot.killed ? "bad" : bot.active ? "ok" : ""}`;
  if (!state.botDirty) {
    $("bot-enabled").checked = bot.enabled;
    $("bot-contacts").value = bot.allow_contacts.join("\n");
    $("bot-channels").value = bot.allow_channels.join("\n");
  }
}
function kv(dl, rows) {
  dl.replaceChildren(...rows.flatMap(([k, v]) => [h("dt", {}, k), h("dd", {}, String(v))]));
}

// ---- conversations ----------------------------------------------------------
async function loadConversations() {
  [state.channels, state.conversations] = await Promise.all([
    api("GET", "/api/channels"),
    api("GET", "/api/conversations"),
  ]);
  renderConversations();
}
function renderConversations() {
  const items = [];
  for (const ch of state.channels) {
    const conv = state.conversations.find((c) => c.kind === "channel" && c.peer === String(ch.idx));
    items.push({ kind: "channel", peer: String(ch.idx), title: `# ${ch.name}`, sub: ch.is_public ? "public" : "", last: conv?.last_at });
  }
  for (const conv of state.conversations.filter((c) => c.kind === "dm")) {
    items.push({ kind: "dm", peer: conv.peer, title: contactName(conv.peer), sub: "direct", last: conv.last_at });
  }
  $("conv-list").replaceChildren(
    ...items.map((it) =>
      h("button", {
        class: `conv ${state.current && state.current.kind === it.kind && state.current.peer === it.peer ? "active" : ""}`,
        onclick: () => openConversation(it.kind, it.peer),
      }, h("span", { class: "title" }, it.title), h("span", { class: "muted small" }, it.last ? ago(it.last) : it.sub)),
    ),
  );
}
async function openConversation(kind, peer) {
  state.current = { kind, peer };
  showTab("chats");
  $("chat-title").textContent = kind === "channel" ? `# ${channelName(peer)}` : contactName(peer);
  $("chat-title").classList.remove("muted");
  $("composer").classList.remove("hidden");
  $("public-warning").classList.toggle("hidden", !isPublic(state.current));
  $("btn-summarize").disabled = false;
  $("summary").classList.add("hidden");
  state.messages = await api("GET", `/api/messages?kind=${kind}&peer=${encodeURIComponent(peer)}`);
  renderMessages();
  renderConversations();
  updateCounter();
}
function renderMessages() {
  const box = $("messages");
  box.replaceChildren(
    ...state.messages.map((m) => {
      let who = m.direction === "out" ? "me" : m.sender || "?";
      let text = m.text;
      if (m.kind === "channel") {
        const i = text.indexOf(": ");
        if (i > 0 && i < 40) { who = m.direction === "out" ? "me" : text.slice(0, i); text = text.slice(i + 2); }
      }
      const meta = [clock(m.at)];
      if (m.direction === "in" && m.snr !== null && m.snr !== undefined) meta.push(`SNR ${m.snr}`);
      if (m.direction === "in" && m.path_len !== null && m.path_len !== undefined) meta.push(m.path_len === 255 || m.path_len < 0 ? "flood" : `${m.path_len} hop`);
      if (m.direction === "out") meta.push(m.status);
      if (m.ai) meta.push("ai");
      return h("div", { class: `msg ${m.direction}` },
        h("div", { class: "who small" }, who),
        h("div", { class: "body" }, text),
        h("div", { class: "meta small muted" }, meta.join(" · ")));
    }),
  );
  box.scrollTop = box.scrollHeight;
}
function onMessage(m) {
  if (!m) return;
  if (state.current && m.kind === state.current.kind && m.peer === state.current.peer) {
    const i = state.messages.findIndex((x) => x.id === m.id);
    if (i >= 0) state.messages[i] = m; else state.messages.push(m);
    renderMessages();
  }
  const conv = state.conversations.find((c) => c.kind === m.kind && c.peer === m.peer);
  if (conv) conv.last_at = m.at; else state.conversations.unshift({ kind: m.kind, peer: m.peer, last_at: m.at });
  renderConversations();
}

function setRadioOnline(online) {
  const note = $("radio-offline-note");
  if (note) note.classList.toggle("hidden", online);
  for (const id of ["btn-send", "btn-advert", "btn-advert-flood", "btn-refresh"]) {
    const el = $(id);
    if (!el) continue;
    el.disabled = !online;
    el.title = online ? "" : "Radio offline — plug in a USB companion to use this";
  }
}

// ---- composer -------------------------------------------------------------
let estimateTimer;
function updateCounter() {
  const text = $("text").value;
  const limit = state.current?.kind === "dm" ? 150 : Math.min(150, 158 - bytes(state.status?.self?.name || ""));
  $("counter").textContent = `${bytes(text)}/${limit} bytes`;
  $("counter").classList.toggle("bad", bytes(text) > limit);
  clearTimeout(estimateTimer);
  if (!text || !state.current) return;
  estimateTimer = setTimeout(async () => {
    try {
      const est = await api("POST", "/api/estimate", { ...state.current, text });
      $("counter").textContent = `${est.bytes}/${est.limit} bytes · ~${est.airtime_s.toFixed(2)} s on air`;
    } catch { /* radio offline: keep the byte count */ }
  }, 250);
}
$("text").addEventListener("input", updateCounter);
$("composer").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const text = $("text").value.trim();
  if (!text || !state.current) return;
  const body = { ...state.current, text };
  if (isPublic(state.current)) {
    if (!confirm(`Send to the Public channel? Everyone in range will see:\n\n${text}`)) return;
    body.confirm_public = true;
  }
  $("btn-send").disabled = true;
  try {
    const m = await api("POST", "/api/send", body);
    $("text").value = "";
    updateCounter();
    onMessage(m);
  } catch (e) { toast(e.message, true); }
  finally { $("btn-send").disabled = !(state.status && state.status.connected); }
});
async function aiCall(button, path, body, apply) {
  const label = button.textContent;
  button.disabled = true;
  button.textContent = "thinking…";
  try { apply(await api("POST", path, body)); }
  catch (e) { toast(e.message, true); }
  finally { button.disabled = false; button.textContent = label; }
}
$("btn-draft").addEventListener("click", () =>
  aiCall($("btn-draft"), "/api/ai/draft", { ...state.current, intent: $("text").value }, (r) => { $("text").value = r.text; updateCounter(); }));
$("btn-compress").addEventListener("click", () =>
  aiCall($("btn-compress"), "/api/ai/compress", { kind: state.current.kind, text: $("text").value }, (r) => { $("text").value = r.text; updateCounter(); }));
$("btn-summarize").addEventListener("click", () =>
  aiCall($("btn-summarize"), "/api/ai/summarize", state.current, (r) => { $("summary").textContent = r.text; $("summary").classList.remove("hidden"); }));

// ---- contacts & nodes -------------------------------------------------------
async function loadContacts() {
  [state.contacts, state.heard] = await Promise.all([api("GET", "/api/contacts"), api("GET", "/api/heard")]);
  renderContacts();
  renderMarkers();
}
function renderContacts() {
  const rows = state.contacts.map((c) =>
    h("tr", {},
      h("td", {}, c.name || c.public_key.slice(0, 12), h("div", { class: "muted small mono" }, `${c.public_key.slice(0, 12)}…`)),
      h("td", {}, c.type),
      h("td", {}, c.out_path_len < 0 ? "flood" : `${c.out_path_len} hop(s)`),
      h("td", {}, ago(c.last_advert)),
      h("td", { class: "actions" },
        h("button", { class: "ghost small", onclick: () => openConversation("dm", c.public_key) }, "Message"),
        h("button", { class: "ghost small", onclick: () => openNode(c) }, c.type === "chat" ? "Path" : "Admin"))));
  $("contacts").replaceChildren(...(rows.length ? rows : [h("tr", {}, h("td", { colspan: 5, class: "muted" }, "No contacts on the radio yet."))]));
  $("heard").replaceChildren(...(state.heard.length ? state.heard.map((n) =>
    h("tr", {}, h("td", {}, n.name || "?"), h("td", { class: "mono small" }, `${n.public_key.slice(0, 12)}…`),
      h("td", {}, h("button", { class: "ghost small", onclick: async () => {
        try { await api("POST", `/api/heard/${n.public_key}/add`); toast(`Added ${n.name}`); loadContacts(); }
        catch (e) { toast(e.message, true); } } }, "Add")))) : [h("tr", {}, h("td", { class: "muted" }, "Nothing heard yet."))]));
}
function openNode(c) {
  const panel = $("node-panel");
  const out = h("pre", { class: "small" });
  const run = async (label, fn) => {
    out.textContent = `${label}… (this transmits)`;
    try { out.textContent = JSON.stringify(await fn(), null, 2); }
    catch (e) { out.textContent = `${label} failed: ${e.message}`; }
  };
  const key = c.public_key;
  const pw = h("input", { type: "password", placeholder: "admin or guest password", autocomplete: "off" });
  const traceIn = h("input", { placeholder: "repeater hashes, e.g. a1,b2", value: c.out_path ? c.out_path.match(/../g)?.join(",") || "" : "" });
  const isServer = c.type !== "chat";
  panel.replaceChildren(
    h("div", { class: "bar" }, h("strong", {}, c.name), h("span", { class: "muted small mono" }, ` ${key.slice(0, 12)}…`),
      h("span", { class: "spacer" }), h("button", { class: "ghost small", onclick: () => panel.classList.add("hidden") }, "Close")),
    isServer ? h("div", { class: "row" }, pw,
      h("button", { onclick: () => run("Login", () => api("POST", `/api/node/${key}/login`, { password: pw.value })) }, "Login"),
      h("button", { class: "ghost", onclick: () => run("Logout", () => api("POST", `/api/node/${key}/logout`)) }, "Logout")) : null,
    h("div", { class: "row" },
      isServer ? h("button", { class: "ghost", onclick: () => run("Status", () => api("POST", `/api/node/${key}/request/status`)) }, "Status") : null,
      h("button", { class: "ghost", onclick: () => run("Telemetry", () => api("POST", `/api/node/${key}/request/telemetry`)) }, "Telemetry"),
      isServer ? h("button", { class: "ghost", onclick: () => run("Neighbours", () => api("POST", `/api/node/${key}/request/neighbours`)) }, "Neighbours") : null,
      h("button", { class: "ghost", onclick: () => run("Path discovery", () => api("POST", `/api/node/${key}/request/path`)) }, "Discover path")),
    h("div", { class: "row" }, traceIn,
      h("button", { class: "ghost", onclick: () => run("Trace", () => api("POST", "/api/trace", { path: traceIn.value })) }, "Trace")),
    out);
  panel.classList.remove("hidden");
  panel.scrollIntoView({ behavior: "smooth" });
}
$("btn-refresh").addEventListener("click", async () => {
  try { await api("POST", "/api/refresh"); await loadContacts(); await loadConversations(); toast("Re-read contacts and channels"); }
  catch (e) { toast(e.message, true); }
});

// ---- map --------------------------------------------------------------------
async function ensureMap() {
  if (state.map) { state.map.resize(); return; }
  const info = await api("GET", "/api/maps");
  if (info.state === "absent" || !info.chunks_done) {
    $("map-note").textContent = "The offline map has not been downloaded yet. Run: mcx maps download";
    $("map-note").classList.remove("hidden");
  } else if (info.state === "partial") {
    $("map-note").textContent = `Map download in progress (${info.chunks_done}/${info.chunks_total} regions). Missing areas fill in as they finish.`;
    $("map-note").classList.remove("hidden");
  }
  const origin = window.location.origin;
  const style = {
    version: 8,
    glyphs: info.assets ? `${origin}/map-assets/fonts/{fontstack}/{range}.pbf` : undefined,
    sprite: info.assets ? `${origin}/map-assets/sprites/v4/dark` : undefined,
    sources: {
      protomaps: {
        type: "vector",
        tiles: [`${origin}/tiles/{z}/{x}/{y}.mvt`],
        maxzoom: info.tile_maxzoom || 15,
        attribution: "© OpenStreetMap contributors · Protomaps",
      },
    },
    layers: globalThis.basemaps.layers("protomaps", globalThis.basemaps.namedFlavor("dark"), info.assets ? { lang: "en" } : undefined),
  };
  if (!info.assets) style.layers = style.layers.filter((l) => l.type !== "symbol");
  state.map = new maplibregl.Map({ container: "map", style, center: [-98.5, 39.5], zoom: 3.6, maxZoom: 18, attributionControl: { compact: true } });
  state.map.addControl(new maplibregl.NavigationControl(), "top-right");
  state.map.addControl(new maplibregl.ScaleControl({ unit: "imperial" }));
  state.map.on("load", renderMarkers);
}
function renderMarkers() {
  if (!state.map) return;
  const nodes = [
    ...state.contacts.map((c) => ({ ...c, kind: c.type, heard: false })),
    ...state.heard.map((n) => ({ ...n, kind: "heard", heard: true })),
  ].filter((n) => n.lat || n.lon);
  const me = state.status?.self;
  if (me && (me.lat || me.lon)) nodes.push({ public_key: "self", name: me.name, lat: me.lat, lon: me.lon, kind: "self" });
  const seen = new Set();
  for (const n of nodes) {
    seen.add(n.public_key);
    let marker = state.markers.get(n.public_key);
    if (!marker) {
      const el = h("div", { class: `pin ${n.kind}`, title: n.name });
      marker = new maplibregl.Marker({ element: el })
        .setPopup(new maplibregl.Popup({ offset: 12 }).setDOMContent(h("div", {}, h("strong", {}, n.name || "?"), h("div", { class: "small" }, n.kind))));
      marker.addTo(state.map);
      state.markers.set(n.public_key, marker);
    }
    marker.setLngLat([n.lon, n.lat]);
  }
  for (const [key, marker] of state.markers) if (!seen.has(key)) { marker.remove(); state.markers.delete(key); }
}

// ---- AI tab -----------------------------------------------------------------
async function loadAudit() {
  const rows = await api("GET", "/api/ai/audit");
  $("audit").replaceChildren(...(rows.length ? rows.map((r) => h("tr", {},
    h("td", { class: "muted" }, clock(r.at)), h("td", {}, r.action), h("td", {}, r.outcome), h("td", { class: "muted" }, r.peer), h("td", {}, r.detail)))
    : [h("tr", {}, h("td", { class: "muted" }, "Nothing yet."))]));
}
for (const id of ["bot-enabled", "bot-contacts", "bot-channels"]) $(id).addEventListener("input", () => { state.botDirty = true; });
const lines = (id) => $(id).value.split("\n").map((s) => s.trim()).filter(Boolean);
$("bot-save").addEventListener("click", async () => {
  try {
    await api("POST", "/api/bot", { enabled: $("bot-enabled").checked, allow_contacts: lines("bot-contacts"), allow_channels: lines("bot-channels") });
    state.botDirty = false;
    $("bot-msg").textContent = "Saved.";
    $("bot-msg").className = "small ok";
  } catch (e) { $("bot-msg").textContent = e.message; $("bot-msg").className = "small bad"; }
  refreshStatus();
});
$("bot-kill").addEventListener("click", async () => { await api("POST", "/api/bot/kill"); refreshStatus(); loadAudit(); });
$("bot-revive").addEventListener("click", async () => { await api("POST", "/api/bot/revive"); refreshStatus(); loadAudit(); });

// ---- adverts ----------------------------------------------------------------
async function advert(flood) {
  const what = flood ? "a flood advert (repeated across the mesh)" : "a zero-hop advert (nodes in direct range)";
  if (!confirm(`Transmit ${what} with your node name and position?`)) return;
  try { await api("POST", "/api/advert", { flood, confirm: true }); toast("Advert sent"); }
  catch (e) { toast(e.message, true); }
}
$("btn-advert").addEventListener("click", () => advert(false));
$("btn-advert-flood").addEventListener("click", () => advert(true));

// ---- live updates -----------------------------------------------------------
async function refreshStatus() {
  try { state.status = await api("GET", "/api/status"); renderStatus(); }
  catch (e) { if (e.status === 401) document.body.replaceChildren(h("p", { class: "note" }, "Session expired. Reopen with: mcx open")); }
}
function connectSocket() {
  const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
  ws.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    switch (msg.type) {
      case "status": case "stats": {
        const maps = state.status?.maps;
        state.status = { ...msg.data, maps: msg.data.maps || maps };
        renderStatus();
        break;
      }
      case "message": onMessage(msg.data); break;
      case "contacts": state.contacts = msg.data; renderContacts(); renderMarkers(); renderConversations(); break;
      case "channels": state.channels = msg.data; renderConversations(); break;
      case "heard": state.heard = msg.data; renderContacts(); renderMarkers(); break;
      case "flash": flash.onEvent(msg.data); break;
      case "audit": if ($("tab-ai").classList.contains("active")) loadAudit(); break;
    }
  };
  ws.onclose = () => { $("link-dot").className = "dot bad"; setTimeout(connectSocket, 3000); };
}

try {
  await refreshStatus();
  await Promise.all([loadContacts(), loadConversations()]);
} catch (e) {
  state.status = {
    connected: false,
    last_error: e.message || describeRequestError(e, e.data, e.status),
    bot: { tag: "[ai]", enabled: false, active: false, killed: false, allow_contacts: [], allow_channels: [] },
  };
  renderStatus();
  toast(state.status.last_error, true);
}
connectSocket();
setInterval(refreshStatus, 60000);
const firstChannel = state.channels.find((c) => !c.is_public) || state.channels[0];
if (firstChannel) await openConversation("channel", String(firstChannel.idx));
const wantTab = new URLSearchParams(location.hash.slice(1)).get("tab");
if (wantTab && document.getElementById(`tab-${wantTab}`)) showTab(wantTab);
