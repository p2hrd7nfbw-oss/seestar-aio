// All-in-One Seestar: the page's script (plain JavaScript, no build step).
// Layout of this file, top to bottom: helpers and the error log; the playlist (queue); targets and weather; polling of the
// scope status; camera, focus and device panels; the live stack view; the Atlas map and mosaic planner; the Sky tab (Aladin);
// the Frames, Library and Calibration panels; the Sky View (dome/panorama) and horizon tools; and the draggable panel layout.
// It talks to the Python server (backend/server.py) only through /api/... calls, mostly with api() and post().
// While the window is hidden or minimised nobody can see the page, so the fast pollers (3 s or quicker) skip their turn
// instead of asking the server over and over. They pick up again within a few seconds of the window coming back.
(function () {
  const _setInterval = window.setInterval.bind(window);
  window.setInterval = (fn, ms, ...args) => _setInterval(function () {
    if (ms <= 3000 && document.hidden) return;
    return fn.apply(this, arguments);
  }, ms, ...args);
})();
// Shorthand for document.getElementById.
const $ = (id) => document.getElementById(id);
// Call the app's server and return the JSON reply ({} if the reply is not JSON). Every page-to-server read goes through this.
const api = async (path, opts) => (await fetch(path, opts)).json().catch(() => ({}));
// POST a JSON body to the server and return the raw fetch response.
const post = (path, body) => fetch(path, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body || {}) });

let aladin = null, fovOverlay = null, objCat = null, selected = null, pendingSlew = null;
let queue = [], cfg = {}, lastStatus = null, wasConnected = false, runnerState = {}, _hzLastError = null;

// Seestar filter wheel names are Dark / IR / LP; the first word of each label is what gets matched.
function colorQ() { return `t=${Date.now()}`; }
const FILTERS = ["LP (dual-band)", "IR (UV/IR cut)", "Dark"];
// Right ascension in degrees as hours and minutes, e.g. '5h 35m'.
const fmtRA = (deg) => { const h = deg / 15; const hh = Math.floor(h), m = Math.floor((h - hh) * 60); return `${hh}h ${String(m).padStart(2, "0")}m`; };
// Declination in degrees with sign, one decimal.
const fmtDec = (d) => `${d < 0 ? "-" : "+"}${Math.abs(d).toFixed(1)}°`;

// ---------- error log ----------
const _errLog = [];
// Add an entry to the in-page error log (newest first, at most 200) and show the badge on the error-log button.
function logError(source, message) {
  const entry = { time: new Date().toLocaleTimeString(), source, message };
  _errLog.unshift(entry);
  if (_errLog.length > 200) _errLog.pop();
  // Show badge on error log button
  const badge = $("err-log-badge");
  if (badge) { badge.hidden = false; badge.textContent = Math.min(_errLog.length, 99); }
  _renderErrLog();
}
// Draw the list of recorded errors in the error-log window.
function _renderErrLog() {
  const list = $("err-log-list");
  if (!list) return;
  if (_errLog.length === 0) { list.innerHTML = '<div style="color:var(--muted);font-size:12px;padding:8px 0">No errors recorded.</div>'; return; }
  list.innerHTML = _errLog.map(e =>
    `<div style="padding:6px 0;border-bottom:1px solid var(--border);font-size:12px">
      <span style="color:var(--muted)">${e.time}</span>
      <span style="color:#ffa198;margin:0 6px">[${e.source}]</span>
      <span>${e.message}</span>
    </div>`
  ).join("");
}
// Open the error-log window and clear its badge.
function showErrLog() { $("err-log-modal").hidden = false; _renderErrLog(); const badge = $("err-log-badge"); if (badge) { badge.hidden = true; badge.textContent = ""; } }
// Close the error-log window.
function hideErrLog() { $("err-log-modal").hidden = true; }

// ---------- slewing (with solar-filter safety) ----------
async function slew(obj, confirmed = false) {
  const solveEl = $("solve-on-slew");
  const solve = solveEl ? solveEl.checked : true;
  const r = await post("/api/slew", { ra: obj.ra, dec: obj.dec, name: obj.name, solar_filter_confirmed: confirmed, solve });
  const j = await r.json().catch(() => ({}));
  if (r.status === 409 && j.needs_solar_confirmation) { pendingSlew = obj; $("solar-dialog").hidden = false; return; }
  if (!r.ok || j.ok === false) {
    const msg = j.error || `Slew failed (HTTP ${r.status})`;
    logError("slew", msg);
    // Show inline in activity bar too
    const actEl = $("act-text");
    if (actEl) { actEl.textContent = "⚠ " + msg; setTimeout(() => { if (actEl.textContent.startsWith("⚠")) actEl.textContent = ""; }, 8000); }
    return;
  }
  if (aladin) aladin.gotoRaDec(obj.ra, obj.dec);
  _lastSolveRunning = solve;  // so the status box shows immediately
}
// ---------- slew to typed coordinates ----------
// Accepts 5h35m17s, 05:35:17, "5 35 17", or a plain number (RA unit chosen in the box); Dec as -5d23m28s, -5:23:28 or -5.39.
function parseCoord(text, plainUnit) {
  const t = String(text || "").trim().toLowerCase();
  if (!t) return null;
  const neg = /^[-−–]/.test(t);
  const nums = t.replace(/[−–]/g, "-").match(/\d+(?:\.\d+)?/g);
  if (!nums || nums.length > 3) return null;
  const v = nums.map(Number);
  const val = v[0] + (v[1] || 0) / 60 + (v[2] || 0) / 3600;
  const hasH = /h/.test(t), hasDeg = /[d°]/.test(t);
  return { value: neg ? -val : val, sexagesimal: nums.length > 1 || hasH || hasDeg, hours: hasH };
}
$("goto-go").onclick = async () => {
  const msg = $("goto-msg"); msg.textContent = "";
  const ra = parseCoord($("goto-ra").value), dec = parseCoord($("goto-dec").value);
  if (!ra || !dec) { msg.textContent = "Enter both RA and Dec, for example 5h 35m 17s and -5° 23' 28\"."; return; }
  const unit = ra.hours ? "h" : (ra.sexagesimal ? "h" : $("goto-ra-unit").value);   // h/m/s or "5 35 17" means hours
  let raDeg = unit === "h" ? ra.value * 15 : ra.value;
  if (raDeg < 0 || raDeg >= 360 || Math.abs(dec.value) > 90) { msg.textContent = "Out of range: RA is 0 to 24 h (0 to 360°), Dec is -90 to +90°."; return; }
  msg.textContent = `Slewing to RA ${(raDeg / 15).toFixed(4)} h, Dec ${dec.value.toFixed(3)}°`;
  await slew({ ra: raDeg, dec: dec.value, name: `RA ${(raDeg / 15).toFixed(3)}h Dec ${dec.value.toFixed(2)}` });
};
["goto-ra", "goto-dec"].forEach((id) => $(id).addEventListener("keydown", (e) => { if (e.key === "Enter") $("goto-go").click(); }));
$("solar-yes").onclick = () => { $("solar-dialog").hidden = true; const p = pendingSlew; pendingSlew = null; if (p) slew(p, true); };
$("solar-no").onclick = () => { $("solar-dialog").hidden = true; pendingSlew = null; };

// ---------- queue (editable) ----------
async function saveQueue(rerender = true) {
  await fetch("/api/queue", { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify(queue) });
  if (rerender) renderQueue();
}
// Add a target to the playlist with the exposure and gain typed in the Exposure panel (30 frames, first filter) and save the playlist.
function addToQueue(o) {
  queue.push({ name: o.name, ra: o.ra, dec: o.dec, exposure_s: +$("exp").value || 10, gain: +$("gain").value || 80, frames: 30, filter: FILTERS[0] });
  saveQueue();
}
// Small labelled number box; calls onchange with the value limited to min..max.
function numInput(label, value, min, max, onchange) {
  const l = document.createElement("label"); l.className = "mini"; l.append(label + " ");
  const i = document.createElement("input"); i.type = "number"; i.value = value; i.min = min; i.max = max;
  i.onchange = () => onchange(Math.max(min, Math.min(max, +i.value || min)));
  l.append(i); return l;
}
// Redraw the playlist rows and keep the Atlas panel boxes in step.
function renderQueue() {
  try { window.AtlasView && AtlasView.drawQueue(); } catch (e) {}   // keep the Atlas panel boxes in step
  $("queue-empty").hidden = queue.length > 0;
  $("queue").innerHTML = "";
  queue.forEach((q, i) => {
    const li = document.createElement("li");
    if (runnerState.running && runnerState.index === i) li.className = "active";
    const head = document.createElement("div");
    head.innerHTML = `<b>${q.name}</b>`;
    for (const [label, fn] of [["▲", () => i > 0 && ([queue[i - 1], queue[i]] = [queue[i], queue[i - 1]])], ["▼", () => i < queue.length - 1 && ([queue[i + 1], queue[i]] = [queue[i], queue[i + 1]])], ["✕", () => queue.splice(i, 1)]]) {
      const b = document.createElement("button"); b.textContent = label; b.onclick = () => { fn(); saveQueue(); }; head.append(b);
    }
    const fields = document.createElement("div"); fields.className = "fields";
    fields.append(
      numInput("frames", q.frames, 1, 9999, (v) => { q.frames = v; saveQueue(false); }),
      numInput("exp s", q.exposure_s, 1, 60, (v) => { q.exposure_s = v; saveQueue(false); }),
      numInput("gain", q.gain ?? 80, 0, 600, (v) => { q.gain = v; saveQueue(false); }),
    );
    const sel = document.createElement("select");
    FILTERS.forEach((f) => { const o = new Option(f, f); if (f === q.filter) o.selected = true; sel.add(o); });
    sel.onchange = () => { q.filter = sel.value; saveQueue(false); };
    fields.append(sel);
    li.append(head, fields); $("queue").append(li);
  });
}
$("btn-run").onclick = async () => {
  const r = await post("/api/queue/run"); const j = await r.json();
  if (!j.ok) alert(j.error);
};
$("btn-stop-run").onclick = () => post("/api/queue/stop");

// Ask the server what the playlist is doing and update the Run/Stop buttons and the status line.
async function pollRunner() {
  const prev = runnerState.index, prevRunning = runnerState.running;
  runnerState = await api("/api/queue/state");
  $("btn-run").hidden = !!runnerState.running; $("btn-stop-run").hidden = !runnerState.running;
  const st = $("run-state");
  if (runnerState.running) st.textContent = `${runnerState.phase} (${(runnerState.index ?? 0) + 1}/${queue.length})`;
  else if (runnerState.error) st.innerHTML = `<span class="warn">${runnerState.error}</span>`;
  else st.textContent = "";
  if (prev !== runnerState.index || prevRunning !== runnerState.running) renderQueue();
  syncQueue();
}
// Keep the playlist on screen equal to the server's, so changes made elsewhere (the Atlas mosaic planner, Claude, a clear)
// show up without a reload. Skipped while a playlist field is being edited so typing is never overwritten.
async function syncQueue() {
  const ae = document.activeElement;
  if (ae && ae.closest && ae.closest("#queue")) return;
  const q = await api("/api/queue");
  if (!Array.isArray(q) || JSON.stringify(q) === JSON.stringify(queue)) return;
  queue = q; renderQueue();
}
// Live sync: the server counts every change made through the API (by this window, Claude, anything). When the count moves,
// re-read the lists on screen. When the page files themselves change on disk, reload the window so new code shows up.
let _syncRev = null, _syncUi = null;
// Check the server's change counter. If the page files changed, reload the page; if something changed through the API (Claude, or another window), re-read the data shown here.
async function pollRev() {
  const r = await api("/api/rev");
  if (r.rev === undefined) return;
  if (_syncRev === null) { _syncRev = r.rev; _syncUi = r.ui; return; }
  if (r.ui !== _syncUi) { location.reload(); return; }
  if (r.rev === _syncRev) return;
  _syncRev = r.rev;
  syncQueue(); loadLog(); loadCalLibrary(); loadFrames(); loadTargets();
  api("/api/config").then((c) => { if (c && c.mode) cfg = c; });
  try { Browse.refresh(); } catch (e) {}
  try { AtlasView.reload(); } catch (e) {}
}
// F5 / Ctrl+R do nothing inside the desktop window, so handle them here.
document.addEventListener("keydown", (e) => {
  if (e.key === "F5" || ((e.ctrlKey || e.metaKey) && (e.key === "r" || e.key === "R"))) { e.preventDefault(); location.reload(); }
});

// ---------- object card ----------
const DTYPE = { G: "Galaxy", OC: "Open cluster", GC: "Globular cluster", EN: "Nebula", PN: "Planetary nebula", SNR: "Supernova remnant", RN: "Reflection nebula", AST: "Asterism", star: "Star" };
// Show the object card for a clicked target or map object (name, type, position, altitude and the buttons).
function showObject(o) {
  const full = (lastTargets.find((t) => t.id === o.id)) || o;  // gives map-clicked objects their altitude
  o = { ...o, ...full }; selected = o; $("obj-card").hidden = false; $("obj-name").textContent = o.id && o.id !== o.name ? `${o.name} (${o.id})` : o.name;
  const bits = [o.type === "solar_system" ? "Solar system" : o.type === "queue" ? "Playlist panel" : (DTYPE[o.dtype] || "Deep sky"), `RA ${fmtRA(o.ra)}`, `Dec ${fmtDec(o.dec)}`];
  if (o.mag != null) bits.push(`mag ${o.mag}`);
  if (o.size) bits.push(`${o.size}'`);
  if (o.alt != null) bits.push(`alt ${o.alt.toFixed(0)}°`);
  $("obj-info").textContent = bits.join("  ·  ");
  const canFav = o.kind === "dso";
  $("obj-fav").hidden = !canFav; if (canFav) $("obj-fav").textContent = favs.has(o.id) ? "★ Favorite" : "☆ Favorite";
}
$("obj-fav").onclick = () => selected && toggleFav(selected.id);
$("obj-slew").onclick = () => selected && slew(selected);
$("obj-queue").onclick = () => selected && addToQueue(selected);

// ---------- panels ----------
let lastTargets = [];
// Load tonight's target list from the server and draw it: favourites first, then the best visible targets, then a few not yet up.
async function loadTargets() {
  const ts = await api("/api/targets"); lastTargets = ts;
  $("targets").innerHTML = "";
  // Favorites (above the horizon) first, then the best of tonight; keep the list short and scannable.
  const shown = ts.filter((t) => t.favorite).concat(ts.filter((t) => !t.favorite && t.visible).slice(0, 15), ts.filter((t) => !t.favorite && !t.visible).slice(0, 3));
  shown.forEach((t) => {
    const li = document.createElement("li"); if (!t.visible) li.className = "blocked";
    li.innerHTML = `<button class="fav" title="Favorite">${t.favorite ? "★" : "☆"}</button><a href="#">${t.name}</a> <span class="alt">${t.id !== t.name ? t.id + ", " : ""}alt ${t.alt}° (${t.alt_in_2h}° in 2h)</span>`;
    li.querySelector(".fav").onclick = () => toggleFav(t.id);
    li.querySelector("a").onclick = (e) => { e.preventDefault(); showObject(t); aladin && aladin.gotoRaDec(t.ra, t.dec); };
    const q = document.createElement("button"); q.textContent = "+"; q.onclick = () => addToQueue(t); li.append(q);
    $("targets").append(li);
  });
  return ts;
}

// ---------- saved settings (favorites, layout, map filters) live in user_state.json on disk ----------
let UI = { favorites: [], layout: null, max_mag: 11, min_size: 0, types: null, show_dso: true, show_stars: true, show_grid: true, sv_mode: "dome", sv_eq: true, sv_names: false, sv_trace: false, horizon: [] };
const favs = new Set();
let saveTimer = null;
// Save the named UI settings to the server a moment later (waits for further changes first so a slider drag sends one request).
function saveState(keys) {
  clearTimeout(saveTimer);
  saveTimer = setTimeout(() => {
    const body = {}; for (const k of keys) body[k] = UI[k];
    fetch("/api/state", { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify(body) });
  }, 300);
}
// Add or remove a favourite target, save it, then redraw the list and the map.
async function toggleFav(id) {
  favs.has(id) ? favs.delete(id) : favs.add(id);
  UI.favorites = [...favs];
  await fetch("/api/state", { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify({ favorites: UI.favorites }) });
  await loadTargets(); refreshMap();
  if (selected && selected.id === id) showObject(selected);
}

const VERDICT_TIP = "Poor: clouds over 70%, wind or gusts above 19 km/h (Force 3), or 30%+ chance of rain. Fair: clouds over 30% or wind above about 13 km/h. Otherwise good. My rule of thumb.";
// Small coloured badge for an imaging verdict (good, fair or poor).
const vBadge = (v) => `<span class="badge ${v === "good" ? "ok" : v === "fair" ? "fair" : "bad"}" title="${VERDICT_TIP}">${v}</span>`;
// Fetch the weather summary and show it, with the hourly outlook chart.
async function loadWeather() {
  const w = await api("/api/weather");
  $("wx-src").textContent = `(${w.source})`;
  if (w.cloud_pct == null && w.wind_kmh == null) {
    $("weather").innerHTML = `<span class="muted">Weather unavailable. The forecast covers the United States only and needs the internet.</span>`; if (w.error) $("weather").title = w.error; $("wx-chart").hidden = true; $("wx-hours").textContent = ""; return;
  }
  const gust = w.gust_kmh ? ` (gusts ${Math.round(w.gust_kmh)})` : "";
  const temp = w.temp_c != null ? `${w.temp_c.toFixed(1)}°C / ${w.temp_f}°F` : "?";
  $("weather").innerHTML = `Now ${w.verdict_now ? vBadge(w.verdict_now) : ""} · next 6 h (average) ${w.verdict_6h ? vBadge(w.verdict_6h) : ""}<br>` +
    `Clouds ${w.cloud_pct ?? "?"}% · Wind ${Math.round(w.wind_kmh ?? 0)} km/h${gust} · ${temp}` +
    (w.wind_warning ? `<div class="warn">Wind above Force 3. Seestar manual says don't use it.</div>` : "");
  drawWxChart(w.hours || []);
}
// Draw the hourly weather chart (cloud, wind and verdict per hour) on its canvas.
function drawWxChart(hours) {
  const cv = $("wx-chart"); if (!hours.length) { cv.hidden = true; $("wx-hours").textContent = ""; return; }
  cv.hidden = false;
  const g = cv.getContext("2d"), W = cv.width, H = cv.height, L = 30, R = 30, T = 14, B = 26, n = hours.length, pw = W - L - R, ph = H - T - B;
  g.clearRect(0, 0, W, H); g.font = "10px system-ui"; g.textAlign = "center";
  // Left edge of hour i on the chart.
  const x = (i) => L + (pw * (i + 0.5)) / n, WMAX = 40;
  g.strokeStyle = "#30363d"; g.fillStyle = "#8b949e";
  for (const p of [0, 50, 100]) { const y = T + ph * (1 - p / 100); g.beginPath(); g.moveTo(L, y); g.lineTo(W - R, y); g.stroke(); g.textAlign = "right"; g.fillText(p + "%", L - 3, y + 3); }
  g.textAlign = "left"; for (const v of [0, 20, 40]) g.fillText(v, W - R + 3, T + ph * (1 - v / WMAX) + 3);
  hours.forEach((h, i) => {  // cloud cover bars
    const bh = ph * ((h.cloud_pct ?? 0) / 100);
    g.fillStyle = "rgba(88,166,255,.45)"; g.fillRect(x(i) - pw / n / 2 + 4, T + ph - bh, pw / n - 8, bh);
    g.fillStyle = "#8b949e"; g.textAlign = "center"; g.fillText(h.hour, x(i), H - 12);
  });
  const line = (key, color, dash) => {  // wind line
    g.strokeStyle = color; g.setLineDash(dash || []); g.beginPath();
    hours.forEach((h, i) => { const v = Math.min(h[key] ?? 0, WMAX), y = T + ph * (1 - v / WMAX); i ? g.lineTo(x(i), y) : g.moveTo(x(i), y); });
    g.stroke(); g.setLineDash([]);
  };
  line("wind_kmh", "#f0883e"); line("gust_kmh", "#f0883e", [3, 3]);
  g.strokeStyle = "#f85149"; g.setLineDash([2, 4]); const yl = T + ph * (1 - 19 / WMAX); g.beginPath(); g.moveTo(L, yl); g.lineTo(W - R, yl); g.stroke(); g.setLineDash([]);
  g.fillStyle = "#58a6ff"; g.textAlign = "left"; g.fillText("clouds %", L, 9); g.fillStyle = "#f0883e"; g.fillText("wind km/h (dashed: gusts; red: Force 3 limit)", L + 52, 9);
  $("wx-hours").innerHTML = "Temp: " + hours.map((h) => `${h.hour} ${h.temp_c != null ? Math.round(h.temp_c) + "°" : "?"}`).join(" · ");
}

const ACT = { last: "", hist: [] };
// Poll what the app is doing (the activity bar at the top: text and progress).
async function pollActivity() {
  let a; try { a = await api("/api/activity"); } catch (e) { return; }
  $("act-text").textContent = a.text; $("act-fill").style.width = a.progress == null ? (a.busy ? "100%" : "0") : Math.round(a.progress * 100) + "%";
  $("act-fill").style.opacity = a.progress == null && a.busy ? 0.25 : 1;
  const key = a.text.replace(/, \d+ of [\d.]+ s$/, "").replace(/\d+ of \d+/g, "#");   // log changes of activity, not every second of an exposure
  if (key !== ACT.last) {
    ACT.last = key; ACT.hist.unshift(new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" }) + "  " + a.text.replace(/, \d+ of [\d.]+ s$/, ""));
    ACT.hist = ACT.hist.slice(0, 10);
  }
  $("act-hist").innerHTML = ACT.hist.map((t) => `<div>${t}</div>`).join("");
}
// Poll the scope status and update the whole page: connection state, position, battery, capture progress, buttons and the preview. A garbled or failed reply is treated as a hiccup, not a disconnect.
async function pollStatus() {
  let s = await api("/api/status");
  // A failed/garbled reply ({} from a server error or network blip) is NOT a disconnect: keep the last known screen.
  if (!s || s.connected === undefined) {
    if (lastStatus && lastStatus.connected) { $("mode").textContent = (lastStatus.kind || "") + " · connection hiccup…"; return; }
    s = { connected: false, kind: (lastStatus && lastStatus.kind) || "" };
  }
  lastStatus = s;
  try { window.ObsMode && ObsMode.onStatus(s); } catch (e) {}
  $("mode").textContent = s.kind + (s.connected ? " · connected" : " · not connected");
  $("mode").className = "pill" + (s.connected ? " live" : "");
  const rows = s.connected ? [
    ["Target", s.target || "-"], ["Pointing", `${fmtRA(s.ra)}  ${fmtDec(s.dec)}`],
    ["State", s.slewing ? "slewing" : s.tracking ? "tracking" : "idle"],
    ["Frames", s.frames ?? "-"], ["Exposure", s.exposure_s ? `${s.exposure_s}s @ gain ${s.gain}` : "-"],
    ["Filter", s.filter || "-"],
    ["Sensor temp", s.sensor_temp_c != null ? `${(+s.sensor_temp_c).toFixed(1)}°C` : "-"],
    ["Battery", s.battery != null ? `${s.battery}%` : "not available over Alpaca"],
    ...(s.link_issue ? [["Link", `<span class="warn">${s.link_issue}</span>`]] : []),
    ...(s.error ? [["Error", `<span class="warn">${s.error}</span>`]] : []),
  ] : [["State", "not connected"], ...(s.link_lost && s.error ? [["Error", `<span class="warn">${s.error}</span>`]] : [])];
  $("status").innerHTML = rows.map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join("");
  $("btn-cap").textContent = s.capturing ? "Stop capture" : "Start capture";

  // Nothing is shown in the preview until the telescope is connected.
  $("capture-row").hidden = !s.connected;
  $("btn-connect").hidden = !!s.connected; $("btn-disconnect").hidden = !s.connected;
  $("btn-enlarge").hidden = !s.connected;
  if (s.connected) { const fs = $("filt"); if (!fs.options.length) FILTERS.forEach((f) => fs.add(new Option(f, f))); if (!filtTouched) { const m = [...fs.options].find((o) => o.value.split(" ")[0].toLowerCase() === String(s.filter || "").toLowerCase()); if (m) fs.value = m.value; } }
  $("preview-card").querySelector("h2 small").textContent = s.connected ? (Stack.view === "stack" ? "(live stack, auto-stretched)" : "(auto-stretched, display only)") : "(connect to see frames)";
  $("stack-row").hidden = !s.connected; $("stack-opts").hidden = !s.connected;
  if (!s.connected) $("stack-hist").hidden = true;
  if (s.connected) $("preview").src = (Stack.view === "stack" && Stack.frames > 0) ? "/api/stack.png?n=" + Stack.frames + "&" + stackQ() : "/api/preview.png?" + colorQ();
  else { $("preview").removeAttribute("src"); $("preview").hidden = true; $("preview-note").hidden = true; if (window._stopHorizonLiveFeed) window._stopHorizonLiveFeed(); }
  if (s.connected && !wasConnected) {  // start the inputs from what the camera is actually set to
    if (s.gain != null) $("gain").value = s.gain;
    if (s.exposure_s) $("exp").value = s.exposure_s;
    initCameraSelector();  // detect wide camera now that scope is connected
    $("btn-devices").hidden = false;  // show devices button
  }
  if (!s.connected) {
    $("btn-devices").hidden = true;
    $("camera-selector").hidden = true;
    const hzLbl = $("hz-cam-label"); if (hzLbl) hzLbl.hidden = true;
  }

  if (s.connected && aladin) {
    if (fovOverlay) drawFov(s);
    if (!wasConnected) aladin.gotoRaDec(s.ra, s.dec);  // center on the telescope the first time it connects
  }
  wasConnected = !!s.connected;

  // Poll plate-solve status when connected on real scope
  if (s.connected && s.kind === "alpaca") pollSolveStatus();
}

// ---------- plate solving ----------
let _lastSolveRunning = false;
let _lastSolveResult = null;   // persists last finished solve so result stays on screen
async function pollSolveStatus() {
  let st; try { st = await api("/api/solve/status"); } catch (e) { return; }
  const el = $("solve-status");
  if (!st) { el.hidden = true; _lastSolveRunning = false; return; }

  if (st.running) {
    _lastSolveRunning = true;
    el.hidden = false;
    el.innerHTML = `<span class="muted" style="font-size:12px">🔭 Plate-solving attempt ${st.attempt}…</span>`;
  } else if (_lastSolveRunning) {
    // just finished — capture result and show it
    _lastSolveRunning = false;
    _lastSolveResult = st;
    el.hidden = false;
    if (st.error) {
      el.innerHTML = `<span class="warn" style="font-size:12px">⚠ Solve failed: ${st.error}</span>`;
    } else {
      const off = st.offset_deg != null ? ` offset ${st.offset_deg.toFixed(2)}°` : "";
      const ra  = st.solved_ra  != null ? ` RA ${(st.solved_ra/15).toFixed(4)}h` : "";
      const dec = st.solved_dec != null ? ` Dec ${st.solved_dec.toFixed(2)}°` : "";
      el.innerHTML = `<span style="font-size:12px;color:#3fb950">✓ Centered —${off}${st.synced ? " (mount synced)" : ""}${ra}${dec}</span>`;
    }
  } else if (_lastSolveResult && !st.running) {
    // show the last result while idle (no new solve in progress)
    el.hidden = false;
    const s = _lastSolveResult;
    if (s.error) {
      el.innerHTML = `<span class="warn" style="font-size:12px">⚠ Last solve failed: ${s.error}</span>`;
    } else {
      const off = s.offset_deg != null ? ` offset ${s.offset_deg.toFixed(2)}°` : "";
      const ra  = s.solved_ra  != null ? ` RA ${(s.solved_ra/15).toFixed(4)}h` : "";
      const dec = s.solved_dec != null ? ` Dec ${s.solved_dec.toFixed(2)}°` : "";
      el.innerHTML = `<span style="font-size:12px;color:#3fb950">✓ Centered —${off}${s.synced ? " (mount synced)" : ""}${ra}${dec}</span>`;
    }
  } else {
    el.hidden = true;
  }
}

// Fill in the ASTAP (plate solver) settings box from the server.
async function initSolveSettings() {
  let cfg; try { cfg = await api("/api/solve/config"); } catch (e) { return; }
  if (cfg.astap_path) $("astap-path").value = cfg.astap_path;
  $("astap-status").textContent = cfg.status || (cfg.available ? "ASTAP ready" : "ASTAP not found");
}

$("astap-save").onclick = async () => {
  const path = $("astap-path").value.trim();
  $("astap-status").textContent = "Saving…";
  const r = await (await post("/api/solve/config", { astap_path: path || null })).json();
  $("astap-status").textContent = r.status || (r.available ? "ASTAP ready" : "ASTAP not found");
};
$("astap-test").onclick = async () => {
  $("astap-status").textContent = "Testing…";
  const r = await api("/api/solve/config");
  $("astap-status").textContent = r.status || (r.available ? "ASTAP ready" : "ASTAP not found");
};

// ---------- camera selector ----------
let _activeCam = "telephoto";

// After connecting, ask which cameras exist and set up the camera selector.
async function initCameraSelector() {
  // Called after connect so the scope has had a chance to find all devices
  let info;
  try { info = await api("/api/camera"); } catch (e) { return; }
  _applyCameraInfo(info);
}

// Highlight the button of the active camera.
function _setCamButtons(name) {
  document.querySelectorAll(".cam-btn").forEach(b => {
    b.classList.toggle("active-cam", b.dataset.cam === name);
  });
}

document.querySelectorAll(".cam-btn").forEach(btn => {
  btn.onclick = async () => {
    const cam = btn.dataset.cam;
    $("cam-status").textContent = "Switching…";
    const r = await post("/api/camera/select", { camera: cam });
    if (!r.ok) { $("cam-status").textContent = r.error || "Failed"; return; }
    _activeCam = cam;
    _setCamButtons(cam);
    $("cam-status").textContent = cam === "wide" ? "Wide angle active" : "Telephoto active";
    setTimeout(() => { $("cam-status").textContent = ""; }, 3000);
  };
});

// ---------- daytime (contrast) autofocus ----------
let _dfChart = null;

// Poll the daytime contrast focus and update its buttons, state line and curve.
async function pollDayfocus() {
  let st; try { st = await api("/api/dayfocus"); } catch (e) { return; }
  const btn = $("btn-df"), stop = $("btn-df-stop"), lbl = $("df-state");
  btn.hidden = st.running; stop.hidden = !st.running;
  if (st.running) {
    lbl.textContent = st.phase || "running…";
  } else if (st.error) {
    lbl.textContent = "✖ " + st.error;
  } else if (st.best !== null && st.best !== undefined) {
    lbl.textContent = `✓ Best focus at ${st.best}${st.final_contrast !== undefined ? ` (contrast ${st.final_contrast.toFixed(0)})` : ""}`;
  } else {
    lbl.textContent = "";
  }
  // Draw contrast chart
  const cv = $("df-plot");
  if (st.results && st.results.length > 1) {
    cv.hidden = false;
    const ctx = cv.getContext("2d");
    ctx.clearRect(0, 0, cv.width, cv.height);
    const pts = st.results;
    const xs = pts.map(r => r.position), ys = pts.map(r => r.contrast);
    const mx = Math.max(...xs), mn = Math.min(...xs), my = Math.max(...ys), mny = Math.min(...ys);
    const pad = 24, pw = cv.width - 2 * pad, ph = cv.height - 2 * pad;
    // Map a focuser position to a canvas x coordinate.
    const tx = p => pad + (mx === mn ? pw / 2 : (p - mn) / (mx - mn) * pw);
    // Map a sharpness value to a canvas y coordinate.
    const ty = v => pad + ph - (my === mny ? ph / 2 : (v - mny) / (my - mny) * ph);
    ctx.strokeStyle = "#58a6ff"; ctx.lineWidth = 1.5; ctx.beginPath();
    pts.forEach((r, i) => i === 0 ? ctx.moveTo(tx(r.position), ty(r.contrast)) : ctx.lineTo(tx(r.position), ty(r.contrast)));
    ctx.stroke();
    ctx.fillStyle = "#58a6ff";
    pts.forEach(r => { ctx.beginPath(); ctx.arc(tx(r.position), ty(r.contrast), 2.5, 0, 2 * Math.PI); ctx.fill(); });
    if (st.best !== null && st.best !== undefined) {
      ctx.strokeStyle = "#f85149"; ctx.lineWidth = 1; ctx.setLineDash([3, 3]);
      ctx.beginPath(); ctx.moveTo(tx(st.best), pad); ctx.lineTo(tx(st.best), pad + ph); ctx.stroke();
      ctx.setLineDash([]);
    }
  } else { cv.hidden = true; }
}

$("btn-df").onclick = async () => {
  const r = await post("/api/dayfocus/start", { step: +$("df-step").value, count: +$("df-count").value, exposure_s: +$("df-exp").value });
  if (!r.ok) { $("df-state").textContent = "✖ " + (r.error || "Failed"); return; }
  $("df-state").textContent = "Starting…";
  pollDayfocus(); setInterval(pollDayfocus, 1500);
};
$("btn-df-stop").onclick = () => post("/api/dayfocus/stop");

// ---------- devices modal ----------
function _devFacts(facts) {
  return Object.entries(facts || {}).map(([k, v]) => `${k}: ${v}`).join(" · ");
}

// Reload the Devices panel from the server: each device with its connection state, facts and a reconnect button.
async function refreshDevices() {
  const list = $("devices-list");
  list.innerHTML = '<div style="color:var(--muted);font-size:12px">Loading…</div>';
  let r; try { r = await api("/api/devices"); } catch (e) { list.innerHTML = `<div style="color:#ffa198">Error: ${e}</div>`; return; }
  if (!r.ok || !r.devices) { list.innerHTML = `<div style="color:#ffa198">${r.error || "Failed"}</div>`; return; }
  list.innerHTML = "";
  for (const dev of r.devices) {
    const row = document.createElement("div");
    row.className = "dev-row";
    const facts = _devFacts(dev.facts);
    row.innerHTML = `
      <span class="dev-dot ${dev.connected ? "ok" : "err"}"></span>
      <div class="dev-info">
        <div class="dev-label">${dev.label}</div>
        ${facts ? `<div class="dev-facts">${facts}</div>` : ""}
        ${dev.error ? `<div class="dev-error">✖ ${dev.error}</div>` : ""}
      </div>
      ${!dev.connected ? `<button class="dev-reconnect" data-id="${dev.id}">↺ Reconnect</button>` : ""}
    `;
    list.appendChild(row);
  }
  // Wire per-device reconnect buttons
  list.querySelectorAll(".dev-reconnect").forEach(btn => {
    btn.onclick = async () => {
      btn.textContent = "…"; btn.disabled = true;
      const r2 = await post("/api/devices/reconnect", { id: btn.dataset.id });
      if (!r2.ok) { btn.textContent = "↺"; btn.disabled = false; }
      else {
        // If wide camera connected, re-init camera selector
        if (btn.dataset.id === "camera_wide" && r2.camera_info) {
          _applyCameraInfo(r2.camera_info);
        }
      }
      await refreshDevices();
    };
  });
}

// Apply camera info from the server: remember the active camera and show the selector only when a wide camera exists.
function _applyCameraInfo(info) {
  _activeCam = info.active || "telephoto";
  const hasWide = (info.cameras || []).some(c => c.name === "wide" && c.available);
  $("camera-selector").hidden = !hasWide;
  const hzLbl = $("hz-cam-label");
  if (hzLbl) hzLbl.hidden = !hasWide;
  _setCamButtons(_activeCam);
}

// ── Cloud map (Weather tab): live NASA GOES infrared + hourly forecast cloud cover grid ──
const CloudMap = (function () {
  const SAT_URLS = [  // tried in order if tiles fail to load
    { url: "https://gibs.earthdata.nasa.gov/wms/epsg3857/best/wms.cgi", layer: "GOES-East_ABI_Band13_Clean_Infrared" },
    { url: "https://gibs.earthdata.nasa.gov/wms/epsg3857/nrt/wms.cgi", layer: "GOES-East_ABI_Band13_Clean_Infrared_v0_NRT_ZENJPEG" },
    { url: "https://gibs.earthdata.nasa.gov/wms/epsg3857/best/wms.cgi", layer: "GOES-East_ABI_Band13_Clean_Infrared_v0_NRT_ZENJPEG" },
  ];
  const GRID_N = 6, STEP = 0.5;   // 13 x 13 points, 0.5 degree apart (about +/-3 degrees around you)
  let map = null, sat = null, satIdx = 0, satOk = 0, satErr = 0, satTimer = null;
  let rects = [], fc = null, fcTimer = null, fcLoaded = 0, playTimer = null, here = [0, 0];
  // Show a short note next to the cloud map title.
  const note = (t) => { $("cm-note").textContent = t ? "(" + t + ")" : ""; };

  // Create the satellite cloud layer for the current satellite source.
  function makeSat() {
    const s = SAT_URLS[satIdx];
    satOk = 0; satErr = 0;
    sat = L.tileLayer.wms(s.url, { layers: s.layer, format: "image/png", transparent: true, version: "1.3.0", opacity: 0.7, attribution: "NASA GIBS / NOAA GOES" });
    // The satellite picture has black where there is no cloud (and the JPEG layers have no see-through at all).
    // "screen" blending makes black vanish, so the map shows through and only the clouds light up.
    sat.on("add", () => { const c = sat.getContainer(); if (c) c.style.mixBlendMode = "screen"; });
    sat.on("tileload", () => { satOk++; });
    sat.on("tileerror", () => {
      satErr++;
      if (satOk === 0 && satErr >= 6 && satIdx < SAT_URLS.length - 1) {   // nothing loads: try the next source
        satIdx++; map.removeLayer(sat); makeSat(); if ($("cm-sat").checked) sat.addTo(map);
      } else if (satOk === 0 && satErr >= 6) note("satellite imagery didn't load");
    });
  }
  function refreshSat() {   // GOES updates every 5-10 minutes
    if (!sat || !$("cm-sat").checked) return;
    sat.setParams({ _t: Math.floor(Date.now() / 300000) });
    const d = new Date(); note("satellite refreshed " + d.toTimeString().slice(0, 5));
  }

  // Style of a forecast cloud cell: more cloud means more opaque white.
  function colorFor(p) { return { fillColor: "#ffffff", fillOpacity: Math.min(0.85, (p / 100) * 0.85), stroke: false }; }
  // Show forecast hour i on the cloud map (cell shading, tooltips and the time label).
  function showHour(i) {
    if (!fc) return;
    const idx = fc.start + i;
    rects.forEach((r) => { const p = r._series[idx]; r._pct = p == null ? 0 : p; r.setStyle(colorFor(r._pct)); r.setTooltipContent(`${Math.round(r._pct)}% cloud`); });
    const t = fc.times[idx];
    if (t) {
      const d = new Date(t);
      $("cm-time").textContent = (i === 0 ? "now · " : "+" + i + "h · ") + d.toLocaleString([], { weekday: "short", hour: "numeric" });
    }
  }
  // Download the cloud forecast for a grid around the site and build the map cells. Skips the download if one was loaded in the last 30 minutes.
  async function loadForecast() {
    if (fc && Date.now() - fcLoaded < 30 * 60000) return;
    note("loading forecast…");
    const lats = [], lons = [];
    for (let a = -GRID_N; a <= GRID_N; a++) for (let b = -GRID_N; b <= GRID_N; b++) { lats.push((here[0] + a * STEP).toFixed(3)); lons.push((here[1] + b * STEP).toFixed(3)); }
    try {
      const u = `https://api.open-meteo.com/v1/forecast?latitude=${lats.join(",")}&longitude=${lons.join(",")}&hourly=cloud_cover&forecast_days=3&timezone=auto`;
      const j = await (await fetch(u)).json();
      const arr = Array.isArray(j) ? j : [j];
      const times = arr[0].hourly.time;
      const now = Date.now();
      let start = times.findIndex((t) => new Date(t).getTime() + 3600000 > now); if (start < 0) start = 0;
      rects.forEach((r) => map.removeLayer(r)); rects = [];
      arr.forEach((o, k) => {
        const lat = o.latitude, lon = o.longitude, h = STEP / 2;
        const r = L.rectangle([[lat - h, lon - h], [lat + h, lon + h]], colorFor(0)).bindTooltip("", { sticky: true });
        r._series = o.hourly.cloud_cover; rects.push(r);
        if ($("cm-fc").checked) r.addTo(map);
      });
      fc = { times, start }; fcLoaded = Date.now();
      $("cm-slider").max = Math.min(47, times.length - start - 1);
      showHour(+$("cm-slider").value); note("forecast: Open-Meteo");
    } catch (e) { note("forecast unavailable"); }
  }

  // Create the cloud map (once) and start its layers and timers; just resizes it if it already exists.
  function init() {
    if (map) { setTimeout(() => map.invalidateSize(), 50); return; }
    if (!window.L) { note("map library didn't load — offline?"); return; }
    if (cfg && cfg.latitude != null) here = [cfg.latitude, cfg.longitude];
    map = L.map("cm-map", { zoomControl: true, worldCopyJump: true }).setView(here, 6);
    // Basemap: Esri dark gray (no key needed). CARTO now shows "API KEY REQUIRED" on its tiles, so it is no longer used.
    // If Esri tiles fail repeatedly, fall back to plain OpenStreetMap, darkened with CSS.
    const base = L.tileLayer("https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Base/MapServer/tile/{z}/{y}/{x}", { maxZoom: 9, attribution: "Tiles © Esri" }).addTo(map);
    let tileErrs = 0;
    base.on("tileerror", () => {
      if (++tileErrs !== 6) return;
      map.removeLayer(base);
      const osm = L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 9, attribution: "© OpenStreetMap contributors" }).addTo(map);
      osm.getContainer().style.filter = "invert(1) hue-rotate(180deg) brightness(0.85) contrast(0.9)";
    });
    L.circleMarker(here, { radius: 6, color: "#58a6ff", weight: 2, fillColor: "#58a6ff", fillOpacity: 0.9 }).addTo(map).bindTooltip("You are here");
    makeSat(); if ($("cm-sat").checked) sat.addTo(map);
    satTimer = setInterval(refreshSat, 5 * 60000);
    $("cm-sat").onchange = () => { if ($("cm-sat").checked) { sat.addTo(map); refreshSat(); } else map.removeLayer(sat); };
    $("cm-fc").onchange = () => { rects.forEach((r) => ($("cm-fc").checked ? r.addTo(map) : map.removeLayer(r))); $("cm-fc-row").style.opacity = $("cm-fc").checked ? 1 : 0.4; };
    $("cm-slider").oninput = () => showHour(+$("cm-slider").value);
    $("cm-center").onclick = () => map.setView(here, 6);
    $("cm-play").onclick = () => {
      if (playTimer) { clearInterval(playTimer); playTimer = null; $("cm-play").textContent = "▶ Play"; return; }
      $("cm-play").textContent = "⏸ Pause";
      playTimer = setInterval(() => { const s = $("cm-slider"); s.value = +s.value >= +s.max ? 0 : +s.value + 1; showHour(+s.value); }, 700);
    };
    fcTimer = setInterval(loadForecast, 30 * 60000);
    loadForecast(); setTimeout(() => map.invalidateSize(), 100);
  }
  function setHome(lat, lon) {   // called once the real site coordinates are known
    here = [lat, lon];
    if (map) { map.setView(here, map.getZoom()); fcLoaded = 0; loadForecast(); }
  }
  return { init, setHome };
})();

// ── Live stack controls (Observe tab) ──
const Stack = { view: "single", frames: 0, opts: { grad: 0, dn: 0, sr: 0, st: 0, sat: 0, bp: 0, mp: 128, wp: 255, cc: 0, hl: 0, sh: 0 } };
try { Object.assign(Stack.opts, JSON.parse(localStorage.getItem("seestar_stack_opts_v2") || "{}")); } catch (e) {}
// Query-string with the current stack display options, sent to the server when asking for the stack picture.
const stackQ = () => `grad=${Stack.opts.grad}&dn=${Stack.opts.dn}&sr=${Stack.opts.sr || 0}&st=${Stack.opts.st}&sat=${Stack.opts.sat}&bp=${Stack.opts.bp}&mp=${Stack.opts.mp}&wp=${Stack.opts.wp}&cc=${Stack.opts.cc || 0}&hl=${Stack.opts.hl || 0}&sh=${Stack.opts.sh || 0}`;
(function initStack() {
  // Switch between the single frame and the live stack view and reload the picture.
  const setView = (v) => {
    Stack.view = v;
    $("stk-single").classList.toggle("on", v === "single"); $("stk-stack").classList.toggle("on", v === "stack");
    $("stack-opts").hidden = !(lastStatus && lastStatus.connected);
    if (lastStatus && lastStatus.connected) $("preview").src = (v === "stack" && Stack.frames > 0) ? "/api/stack.png?n=" + Stack.frames + "&" + stackQ() : "/api/preview.png?" + colorQ();
  };
  $("stk-single").onclick = () => setView("single");
  $("stk-stack").onclick = () => setView("stack");
  // enhancement controls: remembered, applied to the displayed stack and the saved PNG
  const applyOpts = () => {
    $("stk-grad").value = Stack.opts.grad || 0; $("stk-dn").value = Stack.opts.dn; $("stk-sr").value = Stack.opts.sr || 0; $("stk-st").value = Stack.opts.st; $("stk-sat").value = Stack.opts.sat;
    $("stk-bp").value = Stack.opts.bp; $("stk-mp").value = Stack.opts.mp; $("stk-wp").value = Stack.opts.wp;
    $("stk-bp-v").textContent = Stack.opts.bp; $("stk-mp-v").textContent = Stack.opts.mp; $("stk-wp-v").textContent = Stack.opts.wp;
    $("stk-cc").checked = !!Stack.opts.cc; $("stk-hl").checked = !!Stack.opts.hl; $("stk-sh").checked = !!Stack.opts.sh;
  };
  // Read the stack sliders, keep black < mid < white point in order, and redraw the stack.
  const optChanged = () => {
    const bp = Math.min(+$("stk-bp").value, +$("stk-wp").value - 2);
    const wp = Math.max(+$("stk-wp").value, bp + 2);
    const mp = Math.min(Math.max(+$("stk-mp").value, bp + 1), wp - 1);
    Stack.opts = {
      grad: +$("stk-grad").value, dn: +$("stk-dn").value, sr: +$("stk-sr").value, st: +$("stk-st").value, sat: +$("stk-sat").value, bp, mp, wp,
      cc: $("stk-cc").checked ? 1 : 0, hl: $("stk-hl").checked ? 1 : 0, sh: $("stk-sh").checked ? 1 : 0,
    };
    try { localStorage.setItem("seestar_stack_opts_v2", JSON.stringify(Stack.opts)); } catch (e) {}
    if (Stack.view === "stack" && Stack.frames > 0) $("preview").src = "/api/stack.png?n=" + Stack.frames + "&" + stackQ() + "&t=" + Date.now();
  };
  applyOpts();
  ["stk-grad", "stk-dn", "stk-sr", "stk-st", "stk-sat", "stk-cc", "stk-hl", "stk-sh"].forEach((id) => ($(id).onchange = optChanged));
  // levels sliders: live preview while dragging, and keep their numeric readouts in sync
  ["stk-bp", "stk-mp", "stk-wp"].forEach((id) => {
    $(id).oninput = () => { $(id + "-v").textContent = $(id).value; optChanged(); };
  });
  let histLoaded = false;
  // Fetch and draw the stack histogram with the black, mid and white point markers.
  const loadHist = async () => {
    try {
      const j = await (await fetch("/api/stack/hist?" + stackQ())).json();
      if (!j.ok) return;
      const cv = $("stk-hist-canvas"), ctx = cv.getContext("2d");
      ctx.clearRect(0, 0, cv.width, cv.height);
      const m = Math.max(...j.counts, 1);
      ctx.fillStyle = "#6cf";
      j.counts.forEach((c, i) => {
        const h = Math.round((Math.log1p(c) / Math.log1p(m)) * (cv.height - 2));
        ctx.fillRect(i * (cv.width / 256), cv.height - h, Math.ceil(cv.width / 256), h);
      });
      histLoaded = true;
    } catch (e) { /* no stack yet */ }
  };
  $("stk-hist-toggle").onclick = () => {
    const show = $("stack-hist").hidden;
    $("stack-hist").hidden = !show;
    if (show && !histLoaded) loadHist();
  };
  $("stk-hist-auto").onclick = async () => {
    try {
      const j = await (await fetch("/api/stack/auto-levels?" + stackQ())).json();
      if (!j.ok) return;
      $("stk-bp").value = j.bp; $("stk-mp").value = j.mp; $("stk-wp").value = j.wp;
      $("stk-bp-v").textContent = j.bp; $("stk-mp-v").textContent = j.mp; $("stk-wp-v").textContent = j.wp;
      optChanged();
    } catch (e) {}
  };
  $("stk-hist-reset").onclick = () => {
    $("stk-bp").value = 0; $("stk-mp").value = 128; $("stk-wp").value = 255;
    $("stk-bp-v").textContent = "0"; $("stk-mp-v").textContent = "128"; $("stk-wp-v").textContent = "255";
    optChanged();
  };
  $("stk-rej").onchange = () => post("/api/stack/reject", { enabled: $("stk-rej").checked });
  $("stk-on").onchange = () => post("/api/stack/enable", { enabled: $("stk-on").checked });
  $("stk-reset").onclick = async () => { await post("/api/stack/reset"); Stack.frames = 0; histLoaded = false; pollStack(); };
  $("stk-save").onclick = async () => {
    const j = await (await post("/api/stack/save", Stack.opts)).json().catch(() => ({}));
    alert(j.ok ? "Saved:\n" + j.fits + "\n" + j.png : (j.error || "Couldn't save the stack"));
  };
  window.pollStack = async function () {
    let s; try { s = await api("/api/stack/status"); } catch (e) { return; }
    if (!s || s.frames === undefined) return;
    const was = Stack.frames; Stack.frames = s.frames;
    const t = s.total_exposure_s >= 60 ? (s.total_exposure_s / 60).toFixed(1) + " min" : Math.round(s.total_exposure_s) + " s";
    $("stk-info").textContent = s.frames ? `${s.frames} frame${s.frames > 1 ? "s" : ""} · ${t} total` + (s.rejected ? ` · ${s.rejected} rejected` : "") + (s.busy ? " · working…" : "") + (s.fail_streak >= 2 ? " · " + s.msg : "")
      : (s.rejected ? s.msg : "no frames yet");
    if (s.frames !== was && Stack.view === "stack" && s.frames > 0) $("preview").src = "/api/stack.png?n=" + s.frames + "&" + stackQ();
    if (s.frames !== was && !$("stack-hist").hidden) loadHist();
    $("stk-rej").checked = s.reject !== false;
  };
  setInterval(pollStack, 2000);
})();


// ── Sky atlas: your own stacks stitched into one browsable sky map (Leaflet with a flat RA/Dec projection) ──
window.AtlasView = (function () {
  let map = null, layer = null, outlines = null, info = null, pollT = null, lastRev = -1, tileFails = 0;
  // Show a note under the Atlas map.
  const note = (t) => { $("at-note").textContent = t; };
  // Atlas brightness from the slider (a power of 1.35, so each step is a fixed ratio).
  const gainVal = () => Math.pow(1.35, +$("at-gain").value);
  // URL pattern of the Atlas tiles, with the atlas revision and brightness so changed tiles are fetched again.
  const tileUrl = () => `/api/atlas/tile/{z}/{x}/{y}.png?v=${info ? info.rev : 0}&gain=${gainVal().toFixed(3)}`;
  // atlas pixel <-> sky. X grows west (east is left, like a sky chart); Y grows south. Map: lng = X, lat = -Y.
  const ll = (ra, dec) => [-(90 - dec) * info.ppd, (360 - ra) * info.ppd];
  // RA in degrees as hours, minutes and seconds.
  const hms = (ra) => { const h = ra / 15, hh = Math.floor(h), m = (h - hh) * 60, mm = Math.floor(m); return `${String(hh).padStart(2, "0")}h ${String(mm).padStart(2, "0")}m ${((m - mm) * 60).toFixed(0).padStart(2, "0")}s`; };
  // Dec in degrees as sign, degrees and arcminutes.
  const dms = (d) => { const a = Math.abs(d), dd = Math.floor(a), m = (a - dd) * 60; return `${d < 0 ? "−" : "+"}${String(dd).padStart(2, "0")}° ${String(Math.floor(m)).padStart(2, "0")}′`; };

  // Draw (or remove) the outline of every stack in the atlas.
  function drawOutlines() {
    if (outlines) { map.removeLayer(outlines); outlines = null; }
    if (!info || !$("at-outline").checked) return;
    outlines = L.layerGroup();
    info.stacks.forEach((s) => {
      const ra0 = s.ra;
      const pts = s.corners.map(([ra, dec]) => ll(ra0 + (((ra - ra0 + 540) % 360) - 180), dec));
      L.polygon(pts, { color: "#58a6ff", weight: 1, fill: false, dashArray: "4 3" })
        .bindTooltip(`${s.target || s.name} · ${s.frames || "?"} frames`, { sticky: true }).addTo(outlines);
    });
    outlines.addTo(map);
  }
  // Show the stack count and the list of stacks (newest first) with frames, scale, date added and how much overlap was used to match them.
  function showList() {
    $("at-count").textContent = info.stacks.length ? `${info.stacks.length} stack${info.stacks.length > 1 ? "s" : ""} · ${info.tile_count} tiles` : "";
    $("at-list").innerHTML = info.stacks.length
      ? info.stacks.slice().sort((a, b) => (b.added || "").localeCompare(a.added || "")).map((s) =>
          `<div><b>${s.target || s.name}</b> · ${s.frames || "?"} frames · ${s.scale_arcsec}″/px · added ${(s.added || "").replace("T", " ")}${s.overlap_px ? ` · matched on ${s.overlap_px.toLocaleString()} px of overlap` : ""}</div>`).join("")
      : "Nothing here yet. Save a stack on the Observe tab (Save stack), then press Add new stacks.";
  }
  // Zoom the map to fit the stacks (and the playlist panels if they are shown).
  function fit() {
    const qOn = $("at-queue").checked && Array.isArray(queue) && queue.some((q) => Number.isFinite(q.ra) && Number.isFinite(q.dec));
    if (!info || (!info.bounds && !qOn)) { map.setView([-45 * info.ppd, 180 * info.ppd], -7); return; }
    let bb = L.latLngBounds([]);
    if (info.stacks.length) info.stacks.forEach((s) => s.corners.forEach(([ra, dec]) => bb.extend(ll(s.ra + (((ra - s.ra + 540) % 360) - 180), dec))));
    else if (info.bounds) { const b = info.bounds; bb = L.latLngBounds([[-b.y1, b.x0], [-b.y0, b.x1]]); }
    if ($("at-queue").checked && Array.isArray(queue)) queue.forEach((q) => {   // include the playlist panels
      if (!Number.isFinite(q.ra) || !Number.isFinite(q.dec)) return;
      const dra = 0.675 / Math.max(0.05, Math.cos((q.dec * Math.PI) / 180));
      [[q.dec + 1.2, q.ra + dra], [q.dec - 1.2, q.ra - dra]].forEach(([d, r]) => bb.extend(ll(r, d)));
    });
    map.fitBounds(bb, { padding: [30, 30], maxZoom: 0 });
  }
  // Re-read the atlas info from the server and reload the tile layer; first=true also fits the view.
  async function refresh(first) {
    info = await api("/api/atlas/info");
    if (!info || info.ppd === undefined) { note("atlas unavailable"); return; }
    if (!map) return;
    if (layer) layer.setUrl(tileUrl()); else buildLayer();
    lastRev = info.rev; showList(); drawOutlines();
    note(info.tile_count ? "your own stacks, stitched into one sky map" : "empty — add a stack to begin");
    if (first) fit();
  }
  // Create the Atlas tile layer from the atlas geometry.
  function buildLayer() {
    layer = L.tileLayer(tileUrl(), {
      tileSize: info.tile, zoomOffset: info.zoff, minZoom: -7, maxZoom: 3, minNativeZoom: -7, maxNativeZoom: 0,
      noWrap: true, bounds: [[-info.nty * info.tile, 0], [0, info.ntx * info.tile]], updateWhenIdle: true, keepBuffer: 2,
    }).addTo(map);
    // A map piece that fails (server busy, app just restarted) is asked for again up to 3 times, a little later each time,
    // instead of staying blank until the next zoom or pan.
    layer.on("tileerror", (e) => {
      const t = e.tile; t._tries = (t._tries || 0) + 1; tileFails++;
      if (t._tries > 3) { note("some map pieces did not load - press Reload"); return; }
      const base = t.src.replace(/&r=\d+$/, "");
      setTimeout(() => { if (t.isConnected) t.src = base + "&r=" + t._tries; }, 700 * t._tries);
    });
    layer.on("load", () => { if (tileFails) { tileFails = 0; note(info && info.tile_count ? "your own stacks, stitched into one sky map" : ""); } });
  }
  // Throw away the map pieces on screen and ask for them all again.
  function reloadTiles() { if (!map || !layer) return; tileFails = 0; layer.setUrl(tileUrl() + "&r=" + Date.now()); }
  // Poll the atlas build job and show its progress; reload the tiles when it finishes.
  async function poll() {
    const s = await api("/api/atlas/state");
    const box = $("at-job");
    const setJob = (t) => { box.textContent = t; box.title = t; };
    if (s && s.running) {
      box.hidden = false; setJob(`Adding stacks: ${s.done} of ${s.total} done` + (s.current ? ` — solving and blending ${s.current}…` : ""));
      $("at-add").disabled = true;
    } else {
      $("at-add").disabled = false;
      if (s && s.results && s.results.length) {
        const bad = s.results.filter((r) => !r.ok);
        box.hidden = false;
        setJob(bad.length ? "Could not add: " + bad.map((r) => `${r.file} (${r.msg})`).join("; ") : `Done: ${s.results.map((r) => r.msg).join(", ")}.`);
      } else box.hidden = true;
      if (pollT) { clearInterval(pollT); pollT = null; }
      if (s && s.rev !== lastRev) refresh(false);
    }
  }
  // Start polling the atlas build job (once).
  function startPolling() { if (!pollT) pollT = setInterval(poll, 1500); poll(); }

  // Create the Atlas map (once): tile layer, outlines, mosaic and export tools, and the mouse handlers.
  async function init() {
    if (map) { setTimeout(() => { map.invalidateSize(); if (tileFails) reloadTiles(); }, 50); return; }
    if (!window.L) { note("map library didn't load — check the internet connection, then open this tab again"); return; }
    info = await api("/api/atlas/info");
    if (!info || info.ppd === undefined) { note("atlas unavailable"); return; }
    map = L.map("at-map", { crs: L.CRS.Simple, minZoom: -7, maxZoom: 3, zoomSnap: 0.5, attributionControl: false, worldCopyJump: false });
    buildLayer();
    map.on("mousemove", (e) => {
      const ra = (((360 - e.latlng.lng / info.ppd) % 360) + 360) % 360, dec = 90 + e.latlng.lat / info.ppd;
      $("at-pos").textContent = dec >= -90 && dec <= 90 ? `RA ${hms(ra)}  Dec ${dms(dec)}` : "";
    });
    $("at-fit").onclick = fit;
    $("at-reload").onclick = reloadTiles;
    $("at-sel").onclick = () => AtlasView.startExport();
    $("at-exp-go").onclick = () => AtlasView.exportGo();
    $("at-exp-cancel").onclick = () => AtlasView.exportClose();
    $("at-outline").onchange = drawOutlines;
    let gt = null; $("at-gain").oninput = () => { clearTimeout(gt); gt = setTimeout(() => layer && layer.setUrl(tileUrl()), 150); };
    $("at-add").onclick = async () => {
      const r = await post("/api/atlas/add", { all: true }); const j = await r.json().catch(() => ({}));
      if (!j.ok) { $("at-job").hidden = false; $("at-job").textContent = j.error || "Could not start."; return; }
      startPolling();
    };
    initMosaic(); $("at-queue").onchange = drawQueue;
    $("at-undo").onclick = qUndo; qUndoRefresh();
    showList(); drawOutlines(); drawQueue(); fit(); lastRev = info.rev;
    note(info.tile_count ? "your own stacks, stitched into one sky map" : "empty — add a stack to begin");
    setTimeout(() => map.invalidateSize(), 100);
    api("/api/atlas/state").then((s) => { if (s && s.running) startPolling(); });
  }
  // The Observe tab playlist, drawn as numbered panel boxes (cyan), so a plan made anywhere shows up here.
  let qLayer = null;
  // Draw the playlist panels as numbered boxes on the Atlas map. Each panel (other than the one currently
  // being shot) can be dragged on its own to nudge just that panel's RA/Dec, independent of the others.
  function drawQueue() {
    if (qLayer) { map.removeLayer(qLayer); qLayer = null; }
    if (!map || !info || !$("at-queue").checked || !Array.isArray(queue) || !queue.length) return;
    qLayer = L.layerGroup();
    queue.forEach((q, i) => {
      if (!Number.isFinite(q.ra) || !Number.isFinite(q.dec)) return;
      const dra = 0.675 / Math.max(0.05, Math.cos((q.dec * Math.PI) / 180)), d2 = 1.2;
      const pts = [[q.dec + d2, q.ra + dra], [q.dec + d2, q.ra - dra], [q.dec - d2, q.ra - dra], [q.dec - d2, q.ra + dra]].map(([d, r]) => ll(r, d));
      const locked = runnerState.running && runnerState.index === i;   // don't let the active panel move mid-capture
      const poly = L.polygon(pts, { color: "#39c5cf", weight: 1.5, dashArray: "6 4", fillColor: "#39c5cf", fillOpacity: 0.05, className: locked ? "" : "mo-poly" })
        .bindTooltip(`${i + 1}. ${q.name} · ${q.frames || "?"} × ${q.exposure_s || "?"} s` + (locked ? "" : " · drag to move this panel"), { sticky: true }).addTo(qLayer);
      const marker = L.marker(ll(q.ra, q.dec), { interactive: false, icon: L.divIcon({ className: "mo-lbl mo-lbl-q", html: String(i + 1), iconSize: [26, 16] }) }).addTo(qLayer);
      if (!locked) poly.on("mousedown", (e) => qStartDrag(e, i, poly, marker));
    });
    qLayer.addTo(map);
  }
  // Dragging one already-queued panel (not the whole mosaic): grab it, follow the mouse, and on release write
  // the new RA/Dec straight back into that one queue entry and save it, leaving every other panel untouched.
  let qDrag = null;
  // Undo history for panel drags: each entry is the queue object that was moved plus its RA/Dec before that
  // move, so "Undo move" can put it back even if other panels were reordered or edited since.
  let qUndoStack = [];
  function qUndoRefresh() {
    const b = $("at-undo"); if (!b) return;
    // Stays in place and just enables/disables, rather than hidden/shown, so it never reflows the header row
    // (an appearing button there used to wrap the row and push the map down, forcing a scroll to see it).
    b.disabled = !qUndoStack.length;
    b.textContent = qUndoStack.length > 1 ? `Undo move (${qUndoStack.length})` : "Undo move";
  }
  function qUndo() {
    const u = qUndoStack.pop(); qUndoRefresh();
    if (!u || !queue.includes(u.obj)) return;   // the panel was removed since; nothing to put back
    u.obj.ra = u.ra; u.obj.dec = u.dec;
    saveQueue(false); drawQueue();
  }
  function qStartDrag(e, i, poly, marker) {
    L.DomEvent.stop(e);
    const q = queue[i]; if (!q) return;
    qDrag = { i, start: e.latlng, pts0: poly.getLatLngs()[0].map((p) => L.latLng(p.lat, p.lng)), ll0: marker.getLatLng(), poly, marker, ra0: q.ra, dec0: q.dec, moved: false };
    map.dragging.disable(); map.getContainer().classList.add("mo-dragging");
    map.on("mousemove", qMove); map.on("mouseup", qEnd); document.addEventListener("mouseup", qEnd, { once: true });
  }
  function qMove(e) {
    if (!qDrag) return;
    const dLat = e.latlng.lat - qDrag.start.lat, dLng = e.latlng.lng - qDrag.start.lng;
    qDrag.moved = true; qDrag.dLat = dLat; qDrag.dLng = dLng;
    qDrag.poly.setLatLngs(qDrag.pts0.map((p) => L.latLng(p.lat + dLat, p.lng + dLng)));
    qDrag.marker.setLatLng(L.latLng(qDrag.ll0.lat + dLat, qDrag.ll0.lng + dLng));
    const ra = (((qDrag.ra0 - dLng / info.ppd) % 360) + 360) % 360, dec = Math.max(-89, Math.min(89, qDrag.dec0 + dLat / info.ppd));
    $("at-pos").textContent = `Moving panel ${qDrag.i + 1} (${queue[qDrag.i].name}) to RA ${hms(ra)}  Dec ${dms(dec)}`;
  }
  async function qEnd() {
    if (!qDrag) return;
    map.off("mousemove", qMove); map.off("mouseup", qEnd);
    map.dragging.enable(); map.getContainer().classList.remove("mo-dragging");
    const d = qDrag; qDrag = null;
    if (!d.moved) return;
    const ra = (((d.ra0 - d.dLng / info.ppd) % 360) + 360) % 360, dec = Math.max(-89, Math.min(89, d.dec0 + d.dLat / info.ppd));
    const q = queue[d.i]; if (!q) return;      // the queue could have changed while dragging; just drop the move
    qUndoStack.push({ obj: q, ra: d.ra0, dec: d.dec0 }); qUndoRefresh();
    q.ra = +ra.toFixed(4); q.dec = +dec.toFixed(4);
    await saveQueue(false);   // writes the refreshed position back to the server's playlist
    drawQueue();
  }
  // ── Mosaic planner: panels drawn on the map, optionally queued on the Observe playlist ──
  let moLayer = null, moPicking = false, moCat = null;
  // Number typed in a Mosaic planner box.
  const moNum = (id) => parseFloat($(id).value);
  // Sky position (RA, Dec in degrees) of a map point.
  const skyAt = (latlng) => ({ ra: (((360 - latlng.lng / info.ppd) % 360) + 360) % 360, dec: 90 + latlng.lat / info.ppd });
  // Put a position into the Mosaic planner's RA and Dec boxes.
  function moSetCentre(ra, dec) { $("mo-ra").value = ra.toFixed(3); $("mo-dec").value = dec.toFixed(3); }
  // Remove the mosaic preview from the map.
  function moClear() { if (moLayer) { map.removeLayer(moLayer); moLayer = null; } moShapes = []; $("mo-msg").textContent = ""; }
  // The orange preview can be dragged as one piece: grab any panel and move the whole template. On release the
  // centre fields are updated and the plan is recalculated there (same width, height and overlap).
  let moShapes = [], moDrag = null;
  // Start dragging the whole mosaic preview to move it.
  function moStartDrag(e) {
    if (!moShapes.length || moPicking) return;
    L.DomEvent.stop(e);
    const c0 = { ra: moNum("mo-ra"), dec: moNum("mo-dec") };
    if (![c0.ra, c0.dec].every(Number.isFinite)) return;
    moDrag = { start: e.latlng, c0, moved: false };
    moShapes.forEach((m) => { m.pts0 = m.poly.getLatLngs()[0].map((p) => L.latLng(p.lat, p.lng)); m.ll0 = m.marker.getLatLng(); });
    map.dragging.disable();
    map.getContainer().classList.add("mo-dragging");
    map.on("mousemove", moMove); map.on("mouseup", moEnd); document.addEventListener("mouseup", moEnd, { once: true });
  }
  // Follow the mouse while dragging the mosaic preview.
  function moMove(e) {
    if (!moDrag) return;
    const dLat = e.latlng.lat - moDrag.start.lat, dLng = e.latlng.lng - moDrag.start.lng;
    moDrag.moved = true; moDrag.dLat = dLat; moDrag.dLng = dLng;
    moShapes.forEach((m) => { m.poly.setLatLngs(m.pts0.map((p) => L.latLng(p.lat + dLat, p.lng + dLng))); m.marker.setLatLng(L.latLng(m.ll0.lat + dLat, m.ll0.lng + dLng)); });
    const ra = (((moDrag.c0.ra - dLng / info.ppd) % 360) + 360) % 360, dec = Math.max(-89, Math.min(89, moDrag.c0.dec + dLat / info.ppd));
    $("mo-msg").textContent = `Moving the mosaic to RA ${ra.toFixed(3)}° Dec ${dec.toFixed(3)}° …`;
  }
  // Finish a drag: work out how far the preview moved on the sky and move the planner's centre (or strip end points) by that much.
  async function moEnd() {
    if (!moDrag) return;
    map.off("mousemove", moMove); map.off("mouseup", moEnd);
    map.dragging.enable(); map.getContainer().classList.remove("mo-dragging");
    const d = moDrag; moDrag = null;
    if (!d.moved) return;
    const ra = (((d.c0.ra - d.dLng / info.ppd) % 360) + 360) % 360, dec = Math.max(-89, Math.min(89, d.c0.dec + d.dLat / info.ppd));
    if ($("mo-strip").checked) {              // a strip moves as a whole: shift both ends by what the middle moved
      const dRa = ra - d.c0.ra, dDec = dec - d.c0.dec;
      // Shift an RA/Dec pair of boxes by the drag distance (RA wraps at 360, Dec stays within +/-89).
      const sh = (r, dc) => [(((moNum(r) + dRa) % 360) + 360) % 360, Math.max(-89, Math.min(89, moNum(dc) + dDec))];
      const a = sh("mo-ra1", "mo-dec1"), b2 = sh("mo-ra2", "mo-dec2");
      $("mo-ra1").value = a[0].toFixed(3); $("mo-dec1").value = a[1].toFixed(3); $("mo-ra2").value = b2[0].toFixed(3); $("mo-dec2").value = b2[1].toFixed(3);
    }
    moSetCentre(ra, dec);
    await moRun(false, false, true);          // re-plan at the new spot, without moving the map view
    $("mo-msg").textContent += " Drag the panels to move it again, or press Add to playlist.";
  }
  // Draw the mosaic panels (outlines and numbers) on the map; noFit keeps the current view.
  function moDraw(panels, noFit) {
    if (moLayer) map.removeLayer(moLayer);
    moLayer = L.layerGroup(); moShapes = [];
    const all = [];
    panels.forEach((p) => {
      const dra = (p.w / 2) / Math.max(0.05, Math.cos((p.dec * Math.PI) / 180)), d2 = p.h / 2;
      const pts = [[p.dec + d2, p.ra + dra], [p.dec + d2, p.ra - dra], [p.dec - d2, p.ra - dra], [p.dec - d2, p.ra + dra]].map(([d, r]) => ll(r, d));
      all.push(...pts);
      const poly = L.polygon(pts, { color: "#f0883e", weight: 1.5, fillColor: "#f0883e", fillOpacity: 0.07, className: "mo-poly" })
        .bindTooltip(`${p.name} · RA ${p.ra.toFixed(3)}° Dec ${p.dec.toFixed(3)}° · drag to move the whole mosaic`, { sticky: true }).addTo(moLayer);
      poly.on("mousedown", moStartDrag);
      const marker = L.marker(ll(p.ra, p.dec), { interactive: false, icon: L.divIcon({ className: "mo-lbl", html: String(p.n), iconSize: [26, 16] }) }).addTo(moLayer);
      moShapes.push({ poly, marker });
    });
    moLayer.addTo(map);
    if (all.length && !noFit) map.fitBounds(L.latLngBounds(all), { padding: [40, 40], maxZoom: 0 });
  }
  // Send the planner settings to the server to preview the mosaic (add=true also queues the panels, replace=true replaces the playlist); draws the result.
  async function moRun(add, replace, noFit) {
    const body = {
      name: $("mo-name").value.trim() || "Mosaic", ra: moNum("mo-ra"), dec: moNum("mo-dec"), width: moNum("mo-w"), height: moNum("mo-h"),
      overlap: moNum("mo-ov") / 100, frames: moNum("mo-fr") || 30, exposure_s: moNum("mo-exp") || 10, gain: moNum("mo-gain") || 80,
      filter: $("mo-filt").value, add: !!add, replace: !!replace,
    };
    const msg = $("mo-msg"), auto = $("mo-auto").checked, strip = $("mo-strip").checked;
    if (strip) {
      const sb = { name: $("mo-name").value.trim() || "Strip", ra1: moNum("mo-ra1"), dec1: moNum("mo-dec1"), ra2: moNum("mo-ra2"), dec2: moNum("mo-dec2"),
        width: +$("mo-sw").value || 1, overlap: body.overlap, frames: body.frames, exposure_s: body.exposure_s, gain: body.gain, filter: body.filter, add: !!add, replace: !!replace };
      if (!sb.name || sb.name === "Mosaic") sb.name = "Strip";
      if (![sb.ra1, sb.dec1, sb.ra2, sb.dec2].every(Number.isFinite)) { msg.textContent = "Set both ends of the line first: use Pick start and Pick end, then click the map."; return; }
      const r2 = await post("/api/mosaic/strip", sb); const j2 = await r2.json().catch(() => ({}));
      if (!j2.ok) { msg.textContent = j2.error || "Could not plan that."; return; }
      moSetCentre(j2.mid.ra, j2.mid.dec);          // the middle of the line: dragging moves both ends by the same amount
      moDraw(j2.panels, noFit);
      const h2 = j2.total_s / 3600, t2 = h2 >= 1 ? h2.toFixed(1) + " h" : Math.round(j2.total_s / 60) + " min";
      msg.textContent = `Strip: ${j2.panels.length} panels along a ${j2.length_deg}° line${sb.width > 1 ? ", " + sb.width + " across" : ""}, about ${t2} in all including slews` +
        (add ? ` — ${j2.added} panel${j2.added === 1 ? "" : "s"} added to the playlist on the Observe tab.` : ". Drag the panels to move the whole strip.");
      if (add) { queue = await api("/api/queue"); renderQueue(); }
      return;
    }
    if (auto) {
      body.panels = moNum("mo-np") || null; body.hours = body.panels ? null : moNum("mo-hrs");
      if (![body.ra, body.dec].every(Number.isFinite)) { msg.textContent = "Pick the spot first: type an RA and Dec, choose a target, use Map centre, or Pick on map."; return; }
      if (!body.panels && !body.hours) { msg.textContent = "Give a number of hours or a number of panels."; return; }
      if (!body.name || body.name === "Mosaic") body.name = "Auto Mosaic";
    } else if (![body.ra, body.dec, body.width, body.height].every(Number.isFinite)) { msg.textContent = "Fill in the RA, Dec, width and height first (or pick a target, or use the map centre)."; return; }
    const r = await post(auto ? "/api/mosaic/auto" : "/api/mosaic/plan", body); const j = await r.json().catch(() => ({}));
    if (!j.ok) { msg.textContent = j.error || "Could not plan that."; return; }
    moDraw(j.panels, noFit);
    const hrs = j.total_s / 3600, tm = hrs >= 1 ? hrs.toFixed(1) + " h" : Math.round(j.total_s / 60) + " min";
    msg.textContent = (auto
        ? `Auto mosaic: ${j.panels.length} panels in ${j.rings} ring${j.rings === 1 ? "" : "s"} around the centre (${j.nx} across × ${j.ny} down, ${j.cover_w}° × ${j.cover_h}°), about ${tm} in all including slews`
        : `${j.panels.length} panels (${j.nx} across × ${j.ny} down), covering ${j.cover_w}° × ${j.cover_h}°, about ${tm} of exposure`) +
      (add ? ` — ${j.added} panel${j.added === 1 ? "" : "s"} added to the playlist on the Observe tab. Stop the playlist whenever you like.` : ". Orange boxes show the panels, numbered in shooting order. Drag them to move the whole mosaic.");
    if (add) { queue = await api("/api/queue"); renderQueue(); }
  }
  // Drag a box on the map to set the Mosaic planner's centre, width and height in one go, instead of typing
  // them. Armed by the "Drag area" button; a drag anywhere on empty sky (not on an existing panel) defines
  // the box, and releasing the mouse fills mo-ra/mo-dec/mo-w/mo-h from it and previews the plan.
  let moAreaSel = false, moAreaStart = null, moAreaRect = null;
  function moAreaArm() {
    if (moAreaSel) { moAreaCancel(); return; }   // pressing the button again cancels
    moAreaSel = true; moPicking = false;
    $("mo-msg").textContent = "Drag a box on the map around the area to cover.";
    map.getContainer().style.cursor = "crosshair";
    map.dragging.disable();
    map.on("mousedown", moAreaDown);
  }
  function moAreaCancel() {
    moAreaSel = false; moAreaStart = null;
    map.dragging.enable(); map.getContainer().style.cursor = "";
    map.off("mousedown", moAreaDown); map.off("mousemove", moAreaMove); map.off("mouseup", moAreaUp);
    if (moAreaRect) { map.removeLayer(moAreaRect); moAreaRect = null; }
  }
  function moAreaDown(e) {
    if (!moAreaSel) return;
    L.DomEvent.stop(e);
    moAreaStart = e.latlng;
    if (moAreaRect) { map.removeLayer(moAreaRect); moAreaRect = null; }
    map.on("mousemove", moAreaMove); map.on("mouseup", moAreaUp);
  }
  function moAreaMove(e) {
    if (!moAreaStart) return;
    const bounds = L.latLngBounds(moAreaStart, e.latlng);
    if (!moAreaRect) moAreaRect = L.rectangle(bounds, { color: "#f0883e", weight: 1.5, dashArray: "5 4", fillOpacity: 0.08, interactive: false }).addTo(map);
    else moAreaRect.setBounds(bounds);
    const s0 = skyAt(moAreaStart), s1 = skyAt(e.latlng), decMid = (s0.dec + s1.dec) / 2;
    const w = Math.abs(s1.ra - s0.ra) * Math.cos((decMid * Math.PI) / 180), h = Math.abs(s1.dec - s0.dec);
    $("mo-msg").textContent = `Dragging: ${w.toFixed(2)}° × ${h.toFixed(2)}° — release to plan panels over this area.`;
  }
  function moAreaUp(e) {
    if (!moAreaStart) return;
    const start = moAreaStart;
    map.off("mousemove", moAreaMove); map.off("mouseup", moAreaUp);
    moAreaCancel();
    const s0 = skyAt(start), s1 = skyAt(e.latlng), decMid = (s0.dec + s1.dec) / 2;
    const w = Math.abs(s1.ra - s0.ra) * Math.cos((decMid * Math.PI) / 180), h = Math.abs(s1.dec - s0.dec);
    if (w < 0.05 || h < 0.05) { $("mo-msg").textContent = "That box is too small — drag a bigger one over the area to mosaic."; return; }
    $("mo-strip").checked = false; $("mo-auto").checked = false;
    moSetCentre(((s0.ra + s1.ra) / 2 + (Math.abs(s1.ra - s0.ra) > 180 ? 180 : 0)) % 360, decMid);
    $("mo-w").value = w.toFixed(2); $("mo-h").value = h.toFixed(2);
    moRun(false);
  }
  // Set up the Mosaic planner: filter list, object lookup (fills the centre and a suitable size), the pick-on-map buttons and Preview / Add / Replace / Clear.
  async function initMosaic() {
    $("mo-filt").innerHTML = FILTERS.map((f) => `<option>${f}</option>`).join(""); $("mo-filt").value = FILTERS[1];
    api("/api/catalog").then((c) => {
      moCat = (c && c.dso) || [];
      $("mo-objs").innerHTML = moCat.map((o) => `<option value="${o.id}">${o.name !== o.id ? o.name : ""}</option>`).join("");
    });
    $("mo-name").onchange = () => {
      const q = $("mo-name").value.trim().toLowerCase(), o = (moCat || []).find((x) => x.id.toLowerCase() === q || (x.name || "").toLowerCase() === q);
      if (!o) return;
      moSetCentre(o.ra, o.dec);
      const deg = Math.max(1.35, ((o.size || 60) / 60) * 1.25);   // catalogue size is in arcminutes
      $("mo-w").value = deg.toFixed(1); $("mo-h").value = Math.max(2.4, deg).toFixed(1);
    };
    $("mo-centre").onclick = () => { const s = skyAt(map.getCenter()); moSetCentre(s.ra, s.dec); };
    $("mo-pick").onclick = () => { moAreaCancel(); moPicking = true; $("mo-msg").textContent = "Click the map where the mosaic should be centred."; };
    $("mo-pick-area").onclick = moAreaArm;
    map.on("click", (e) => {
      if (!moPicking) return; const what = moPicking; moPicking = false; const s = skyAt(e.latlng);
      if (what === 1 || what === 2) {
        $("mo-ra" + what).value = s.ra.toFixed(3); $("mo-dec" + what).value = s.dec.toFixed(3); $("mo-strip").checked = true;
        $("mo-msg").textContent = what === 1 ? "Start set. Now press Pick end." : "End set. Press Preview.";
        return;
      }
      moSetCentre(s.ra, s.dec); $("mo-msg").textContent = "Centre set. Press Preview.";
    });
    $("mo-pick1").onclick = () => { moPicking = 1; $("mo-msg").textContent = "Click the map for the start of the line."; };
    $("mo-pick2").onclick = () => { moPicking = 2; $("mo-msg").textContent = "Click the map for the end of the line."; };
    $("mo-preview").onclick = () => moRun(false);
    $("mo-add").onclick = () => moRun(true, false);
    $("mo-replace").onclick = () => moRun(true, true);
    $("mo-clear").onclick = moClear;
  }
  // ── Export: drag a box on the map, save that part of the sky as JPEG / PNG / FITS at full resolution ──
  // Server-side pixel ceilings from server.py (MAX_IMAGE_PX, MAX_FITS_PX): a selection is clamped to these
  // live, while dragging, so it's never possible to drop a box the server would just reject.
  const EXPORT_CAP = { png: 120_000_000, jpeg: 120_000_000, fits: 40_000_000 };
  let exSel = false, exRect = null, exStart = null, exBox = null, exLive = null;
  // Show a message in the export bar.
  const exMsg = (t) => { $("at-exp-msg").textContent = t; };
  // Shrink a box (atlas pixel coords) toward the anchor corner (ax,ay) just enough to fit under cap, if it's over.
  function exClamp(x0, y0, x1, y1, ax, ay, cap) {
    const over = (x1 - x0) * (y1 - y0) > cap;
    if (over) {
      const k = Math.sqrt(cap / ((x1 - x0) * (y1 - y0)));
      x0 = ax + (x0 - ax) * k; x1 = ax + (x1 - ax) * k; y0 = ay + (y0 - ay) * k; y1 = ay + (y1 - ay) * k;
    }
    return { x0, y0, x1, y1, over };
  }
  // Report a box's size (and whether it's pinned at the cap) in the export bar and on the drawn rectangle.
  function exReport(x0, y0, x1, y1, over, cap) {
    const w = Math.round(x1 - x0), h = Math.round(y1 - y0), deg = (v) => (v / info.ppd).toFixed(2);
    const style = { color: over ? "#f85149" : "#f0883e", weight: 1.5, dashArray: "5 4", fillOpacity: over ? 0.16 : 0.08, interactive: false };
    const bounds = L.latLngBounds([-y0, x0], [-y1, x1]);
    if (!exRect) exRect = L.rectangle(bounds, style).addTo(map); else { exRect.setBounds(bounds); exRect.setStyle(style); }
    $("at-exp-info").textContent = `${w.toLocaleString()} × ${h.toLocaleString()} px (${deg(w)}° × ${deg(h)}°)` +
      (over ? ` — locked at the ${(cap / 1e6).toFixed(0)}M-pixel limit for ${$("at-exp-fmt").value.toUpperCase()}, can't grow further` : ", the atlas's full resolution");
    return { x0: Math.round(x0), y0: Math.round(y0), x1: Math.round(x1), y1: Math.round(y1) };
  }
  // Leave box-selection mode (restore map dragging and the cursor).
  function exFinish() {
    exSel = false; exStart = null; map.dragging.enable(); map.getContainer().style.cursor = "";
    map.off("mousedown", exDown); map.off("mousemove", exMove); map.off("mouseup", exUp);
  }
  // Close the export bar and remove the selection box.
  function exClose() { exFinish(); if (exRect) { map.removeLayer(exRect); exRect = null; } exBox = exLive = null; $("at-exp").hidden = true; }
  // Mouse down on the map while selecting: start a new box.
  function exDown(e) { exStart = e.latlng; if (exRect) { map.removeLayer(exRect); exRect = null; } exBox = exLive = null; $("at-exp-go").disabled = true; }
  // Mouse move while selecting: stretch the box, live, clamped to the current format's pixel cap.
  function exMove(e) {
    if (!exStart) return;
    const cap = EXPORT_CAP[$("at-exp-fmt").value] || EXPORT_CAP.png;
    const x0 = Math.min(exStart.lng, e.latlng.lng), x1 = Math.max(exStart.lng, e.latlng.lng);
    const y0 = -Math.max(exStart.lat, e.latlng.lat), y1 = -Math.min(exStart.lat, e.latlng.lat);
    const c = exClamp(x0, y0, x1, y1, exStart.lng, -exStart.lat, cap);
    exLive = exReport(c.x0, c.y0, c.x1, c.y1, c.over, cap);
  }
  // Mouse up: fix the box (already clamped and sized live by exMove) as the export selection.
  function exUp() {
    if (!exStart) return;
    exStart = null;
    if (!exLive || exLive.x1 - exLive.x0 < 8 || exLive.y1 - exLive.y0 < 8) { $("at-exp-info").textContent = "That box is too small. Drag a bigger one."; exBox = null; $("at-exp-go").disabled = true; return; }
    exBox = exLive;
    exFinish();
    $("at-exp-go").disabled = false; exMsg("");
  }
  // Start selecting a region of the Atlas to export (drag a box on the map).
  function exStartSelect() {
    if (!map || !info) return;
    exClose(); exSel = true; $("at-exp").hidden = false; $("at-exp-info").textContent = "Drag a box on the map.";
    exMsg(""); $("at-exp-go").disabled = true;
    map.dragging.disable(); map.getContainer().style.cursor = "crosshair";
    map.on("mousedown", exDown); map.on("mousemove", exMove); map.on("mouseup", exUp);
  }
  // Changing the format (PNG/JPEG vs. the smaller FITS cap) re-clamps an already-dragged box to match.
  $("at-exp-fmt").onchange = () => {
    if (!exBox) return;
    const cap = EXPORT_CAP[$("at-exp-fmt").value] || EXPORT_CAP.png;
    const c = exClamp(exBox.x0, exBox.y0, exBox.x1, exBox.y1, exBox.x0, exBox.y0, cap);
    exBox = exReport(c.x0, c.y0, c.x1, c.y1, c.over, cap);
  };
  // Export the selected box as JPEG, PNG or FITS. JPEG is drawn by the browser and saved by the server; PNG and FITS are made by the server. Reports the saved file.
  async function exGo() {
    if (!exBox) return;
    const fmt = $("at-exp-fmt").value, q = `x0=${exBox.x0}&y0=${exBox.y0}&x1=${exBox.x1}&y1=${exBox.y1}`;
    $("at-exp-go").disabled = true; exMsg("Working…");
    try {
      let j;
      if (fmt === "jpeg") {                    // the page makes the JPEG, the app saves it
        const r = await fetch(`/api/atlas/region.png?${q}&gain=${gainVal().toFixed(3)}`);
        if (!r.ok) { const e = await r.json().catch(() => ({})); throw new Error(e.error || "Could not render that area"); }
        const bmp = await createImageBitmap(await r.blob());
        const cv = document.createElement("canvas"); cv.width = bmp.width; cv.height = bmp.height;
        cv.getContext("2d").drawImage(bmp, 0, 0);
        const blob = await new Promise((res) => cv.toBlob(res, "image/jpeg", 0.95));
        if (!blob) throw new Error("The browser could not make a JPEG that large. Select a smaller area.");
        const s = await fetch(`/api/atlas/save-image?${q}`, { method: "POST", body: blob });
        j = await s.json();
      } else {
        const s = await fetch("/api/atlas/export", { method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ ...exBox, format: fmt, gain: gainVal() }) });
        j = await s.json();
      }
      if (!j.ok) throw new Error(j.error || "Export failed");
      exMsg(`Saved ${(j.bytes / 1048576).toFixed(1)} MB to ${j.path}`);
    } catch (e) { exMsg("Failed: " + (e.message || e)); }
    $("at-exp-go").disabled = false;
  }
  return { init, reload: () => { if (map) { refresh(false); drawQueue(); } }, drawQueue, startExport: exStartSelect, exportGo: exGo, exportClose: exClose };
})();

// ── Tab switching ──
(function initTabs() {
  const tabs = ['observe', 'sky', 'horizon', 'library', 'atlas', 'weather'];
  let _activeTab = localStorage.getItem('seestar-tab') || 'observe';

  // Show one of the page's tabs and remember the choice for next time.
  function showTab(name) {
    _activeTab = name;
    localStorage.setItem('seestar-tab', name);
    tabs.forEach(t => {
      const panel = $('tab-' + t);
      const btn = document.querySelector('.tab-btn[data-tab="' + t + '"]');
      if (panel) panel.hidden = (t !== name);
      if (btn) btn.classList.toggle('active', t === name);
    });
    if (name === 'weather') setTimeout(() => CloudMap.init(), 30);
    if (name === 'atlas' && window.AtlasView) setTimeout(() => AtlasView.init(), 30);
    if (name !== 'horizon' && window._stopHorizonLiveFeed) window._stopHorizonLiveFeed();
    // Let Aladin and sky-view canvas know they may have new dimensions
    if (name === 'sky') {
      setTimeout(() => {
        if (window.A) { try { window.A.view.redraw(); } catch(e){} }
        // Trigger ResizeObserver on sv-canvas by bouncing size
        const sv = $('sv-canvas');
        if (sv) { sv.width = sv.offsetWidth || sv.width; }
      }, 60);
    }
  }

  document.querySelectorAll('.tab-btn').forEach(btn => {
    btn.onclick = () => showTab(btn.dataset.tab);
  });

  showTab(_activeTab);
})();

// ── Resizable panels (drag handles, remembered) ──
(function initSplitters() {
  let saved = {};
  try { saved = JSON.parse(localStorage.getItem('seestar-split') || '{}'); } catch (e) {}
  // Remember the divider positions (localStorage).
  const save = () => { try { localStorage.setItem('seestar-split', JSON.stringify(saved)); } catch (e) {} };
  document.querySelectorAll('.split').forEach((sp, i) => {
    const prev = sp.previousElementSibling, next = sp.nextElementSibling;
    const vertical = sp.classList.contains('split-v');   // vertical bar = resizes widths
    const key = (sp.closest('.tab-panel') || {}).id + (vertical ? ':w' : ':h') + i;
    // vertical bar resizes the right column's width; horizontal bar resizes the upper card's height
    const target = vertical ? next : prev;
    // Set a divider's panel size in pixels.
    const apply = (px) => { target.style[vertical ? 'width' : 'flex'] = vertical ? px + 'px' : '0 0 ' + px + 'px'; };
    if (saved[key]) apply(saved[key]);
    sp.addEventListener('pointerdown', (e) => {
      e.preventDefault(); sp.setPointerCapture(e.pointerId); sp.classList.add('drag');
      const x0 = e.clientX, y0 = e.clientY;
      const start = vertical ? target.getBoundingClientRect().width : target.getBoundingClientRect().height;
      const parent = sp.parentElement.getBoundingClientRect();
      const total = vertical ? parent.width : parent.height;
      // Drag a divider: clamp the new size so neither side gets too small.
      const move = (ev) => {
        let px = vertical ? start - (ev.clientX - x0) : start + (ev.clientY - y0);
        px = Math.max(vertical ? 220 : 120, Math.min(px, total - (vertical ? 320 : 160)));
        apply(Math.round(px)); saved[key] = Math.round(px);
      };
      // End of a divider drag: stop listening and save.
      const up = () => { sp.classList.remove('drag'); sp.removeEventListener('pointermove', move); sp.removeEventListener('pointerup', up); save(); };
      sp.addEventListener('pointermove', move); sp.addEventListener('pointerup', up);
    });
    sp.addEventListener('dblclick', () => {
      target.style[vertical ? 'width' : 'flex'] = ''; delete saved[key]; save();
    });
  });
})();

$("btn-err-log").onclick = showErrLog;
$("btn-err-close").onclick = hideErrLog;
$("err-log-modal").onclick = (e) => { if (e.target === $("err-log-modal")) hideErrLog(); };
$("btn-err-clear").onclick = () => { _errLog.length = 0; _renderErrLog(); };

// ---------- guide and location ----------
// Turn the small set of Markdown used in docs/GUIDE.md (headings, lists, bold, code, links) into HTML.
function guideHtml(md) {
  const inline = (t) => t.replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]))
    .replace(/`([^`]+)`/g, "<code>$1</code>").replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>")
    .replace(/\[([^\]]+)\]\((https:[^)]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>');
  return md.replace(/\r/g, "").split(/\n{2,}/).map((block) => {
    const h = block.match(/^(#{1,3}) (.*)$/);
    if (h) return `<h${h[1].length + 1}>${inline(h[2])}</h${h[1].length + 1}>`;
    const list = /^(- |\d+\. )/.exec(block);
    if (!list) return `<p>${inline(block.replace(/\n/g, " "))}</p>`;
    const tag = list[1] === "- " ? "ul" : "ol";
    const items = block.replace(/\n {2,}/g, " ").split("\n").map((l) => `<li>${inline(l.replace(/^(- |\d+\. )/, ""))}</li>`);
    return `<${tag}>${items.join("")}</${tag}>`;
  }).join("");
}
// Open the guide. It opens by itself the first time the app runs.
async function openGuide() {
  $("guide-modal").hidden = false;
  try { $("guide-body").innerHTML = guideHtml(await (await fetch("/api/guide")).text()); }
  catch (e) { $("guide-body").textContent = "The guide could not be loaded. It is also in docs/GUIDE.md."; }
}
// Close the guide and remember that it was seen.
function closeGuide() {
  $("guide-modal").hidden = true;
  if (!UI.guide_seen) { UI.guide_seen = true; saveState(["guide_seen"]); }
}
$("btn-guide").onclick = openGuide;
$("btn-guide-close").onclick = closeGuide;
$("guide-modal").onclick = (e) => { if (e.target === $("guide-modal")) closeGuide(); };

// Fill in the location boxes in Settings, and show the banner while no location is set.
function initSite() {
  $("site-banner").hidden = cfg.location_set !== false;
  if (cfg.location_set) { $("site-lat").value = cfg.latitude; $("site-lon").value = cfg.longitude; }
}
$("site-banner-go").onclick = () => { $("settings-modal").hidden = false; $("site-lat").focus(); };
$("site-save").onclick = async () => {
  const lat = $("site-lat").value, lon = $("site-lon").value;
  const r = await (await post("/api/site", { latitude: lat, longitude: lon })).json();
  if (!r.ok) { $("site-status").textContent = r.error; return; }
  location.reload();   // everything on the page depends on the location
};

$("btn-settings").onclick = () => { $("settings-modal").hidden = false; };
$("btn-settings-close").onclick = () => { $("settings-modal").hidden = true; };
$("settings-modal").onclick = (e) => { if (e.target === $("settings-modal")) $("settings-modal").hidden = true; };
$("btn-devices").onclick = () => { $("devices-modal").hidden = false; refreshDevices(); };
$("btn-devices-close").onclick = () => { $("devices-modal").hidden = true; };
$("devices-modal").onclick = (e) => { if (e.target === $("devices-modal")) $("devices-modal").hidden = true; };
$("btn-devices-reconnect-all").onclick = async () => {
  const btn = $("btn-devices-reconnect-all");
  btn.textContent = "…"; btn.disabled = true;
  const list = $("devices-list");
  const ids = [...list.querySelectorAll(".dev-reconnect")].map(b => b.dataset.id);
  for (const id of ids) {
    const r2 = await post("/api/devices/reconnect", { id });
    if (r2.camera_info) _applyCameraInfo(r2.camera_info);
  }
  btn.textContent = "↺ Reconnect all"; btn.disabled = false;
  await refreshDevices();
};

// ---------- sky map (Aladin Lite v3) ----------
function drawFov(s) {
  fovOverlay.removeAll();
  const [w, h] = s.fov, c = Math.cos((s.dec * Math.PI) / 180) || 1e-6;
  const dx = w / 2 / c, dy = h / 2;
  fovOverlay.add(A.polygon([[s.ra - dx, s.dec - dy], [s.ra + dx, s.dec - dy], [s.ra + dx, s.dec + dy], [s.ra - dx, s.dec + dy]], { color: "#f85149", lineWidth: 2 }));
}

const SYMBOLS = { Sun: "☉", Moon: "☽", Mercury: "☿", Venus: "♀", Mars: "♂", Jupiter: "♃", Saturn: "♄", Uranus: "⛢", Neptune: "♆" };
let CAT = { dso: [], stars: [] }, solarNow = [], mapCats = {};
// Make an Aladin catalog layer with the given colour, shape and size, optionally with name labels.
const lbl = (name, color, shape, size, labels) => A.catalog({ name, shape, sourceSize: size, color, onClick: "showPopup",
  ...(labels ? { labelColumn: "name", displayLabel: true, labelColor: color, labelFont: "12px sans-serif" } : {}) });

// ---------- sky map right-click menu ----------
const SkyMenu = (() => {
  let el = null;
  // Sign character for a number.
  const sgnTxt = (d) => (d < 0 ? "-" : "+");
  // RA in degrees as hh mm ss.s.
  const hmsOf = (ra) => { const h = ((ra % 360) + 360) % 360 / 15, hh = Math.floor(h), m = (h - hh) * 60, mm = Math.floor(m), ss = (m - mm) * 60; return `${String(hh).padStart(2, "0")}h ${String(mm).padStart(2, "0")}m ${ss.toFixed(1).padStart(4, "0")}s`; };
  // Dec in degrees as sign, degrees, arcminutes and arcseconds.
  const dmsOf = (d) => { const a = Math.abs(d), dd = Math.floor(a), m = (a - dd) * 60, mm = Math.floor(m), ss = (m - mm) * 60; return `${sgnTxt(d)}${String(dd).padStart(2, "0")}° ${String(mm).padStart(2, "0")}′ ${ss.toFixed(0).padStart(2, "0")}″`; };
  // Angle in degrees between two sky positions.
  const sep = (r1, d1, r2, d2) => { const R = Math.PI / 180, c = Math.sin(d1 * R) * Math.sin(d2 * R) + Math.cos(d1 * R) * Math.cos(d2 * R) * Math.cos((r1 - r2) * R); return Math.acos(Math.max(-1, Math.min(1, c))) / R; };
  // Closest known object (catalog or solar system) to a clicked sky position, within about 3% of the map width, or null.
  function nearest(ra, dec) {
    let fov = 20; try { fov = aladin.getFov()[0] || 20; } catch (e) { /* keep default */ }
    const lim = Math.max(0.05, fov * 0.03);   // within about 3% of the view width
    let best = null, bd = lim;
    for (const o of [...(CAT.dso || []), ...(CAT.stars || []), ...solarNow]) { const d = sep(ra, dec, o.ra, o.dec); if (d < bd) { bd = d; best = o; } }
    return best;
  }
  // Copy text to the clipboard (with a fallback for windows that block the clipboard API) and say so under the map.
  async function copy(text, what) {
    try { await navigator.clipboard.writeText(text); }
    catch (e) { const t = document.createElement("textarea"); t.value = text; document.body.append(t); t.select(); try { document.execCommand("copy"); } catch (e2) { /* ignore */ } t.remove(); }
    const m = $("sky-msg"); if (m) { m.textContent = `Copied ${what}: ${text}`; setTimeout(() => { if (m.textContent.startsWith("Copied")) m.textContent = ""; }, 4000); }
  }
  // Close the right-click menu.
  function close() { if (el) { el.remove(); el = null; } }
  // Open the right-click menu on the sky map at screen position (cx, cy) for sky position (ra, dec): copy coordinates, slew, add to the playlist and so on.
  function open(cx, cy, ra, dec) {
    close();
    const near = nearest(ra, dec), connected = !!(lastStatus && lastStatus.connected);
    const here = { ra, dec, name: `RA ${(ra / 15).toFixed(3)}h Dec ${dec.toFixed(2)}` };
    const items = [
      { head: `RA ${hmsOf(ra)}   Dec ${dmsOf(dec)}` },
      { label: "Slew here", run: () => slew(here), off: !connected, tip: connected ? "" : "Connect to the telescope first" },
      near && { label: `Slew to ${near.name}`, run: () => slew(near), off: !connected },
      { label: "Add here to playlist", run: () => addToQueue(here) },
      near && { label: `Add ${near.name} to playlist`, run: () => addToQueue(near) },
      near && { label: `Show ${near.name} details`, run: () => showObject(near) },
      { line: true },
      { label: "Center map here", run: () => aladin.gotoRaDec(ra, dec) },
      { label: "Copy RA / Dec", run: () => copy(`${hmsOf(ra)} ${dmsOf(dec)}`, "RA/Dec") },
      { label: "Copy degrees", run: () => copy(`${ra.toFixed(5)}, ${dec.toFixed(5)}`, "degrees") },
    ].filter(Boolean);
    el = document.createElement("div"); el.id = "sky-menu";
    for (const it of items) {
      const d = document.createElement("div");
      if (it.line) d.className = "sm-line";
      else if (it.head) { d.className = "sm-head"; d.textContent = it.head; }
      else { d.className = "sm-item" + (it.off ? " off" : ""); d.textContent = it.label; if (it.tip) d.title = it.tip; if (!it.off) d.onclick = () => { close(); it.run(); }; }
      el.append(d);
    }
    document.body.append(el);
    const r = el.getBoundingClientRect();
    el.style.left = Math.max(4, Math.min(cx, innerWidth - r.width - 4)) + "px";
    el.style.top = Math.max(4, Math.min(cy, innerHeight - r.height - 4)) + "px";
  }
  // Hook the right-click menu up to the sky map (once).
  function attach() {
    const host = $("aladin"); if (!host || host._skyMenu) return; host._skyMenu = true;
    host.addEventListener("contextmenu", (e) => {
      e.preventDefault(); e.stopPropagation();
      const b = host.getBoundingClientRect();
      let w = null; try { w = aladin.pix2world(e.clientX - b.left, e.clientY - b.top); } catch (err) { /* off the sky */ }
      if (!w || !isFinite(w[0]) || !isFinite(w[1])) { close(); return; }
      open(e.clientX, e.clientY, ((w[0] % 360) + 360) % 360, w[1]);
    }, true);
    for (const ev of ["mousedown", "wheel", "keydown", "blur", "resize"]) window.addEventListener(ev, (e) => { if (el && !(e.target && el.contains(e.target))) close(); }, true);
    document.addEventListener("keydown", (e) => { if (e.key === "Escape") close(); });
  }
  return { attach, close };
})();

// Create the Sky tab's Aladin map and its target layers, start where the scope points, and hook up the filters. Shows a message if Aladin did not load.
async function initSky(ts) {
  if (typeof A === "undefined") { $("sky-msg").textContent = "Aladin Lite did not load (offline?). The rest of the app still works."; return; }
  await A.init;
  let start = "0 +40";
  const s = await api("/api/status");
  if (s.connected) start = `${s.ra} ${s.dec}`;  // already connected: open where the telescope points
  aladin = A.aladin("#aladin", { survey: surveyUrl($("survey").value), fov: 20, target: start, showReticle: false, showCooGrid: !!UI.show_grid });
  applyGrid(); SkyMenu.attach();
  fovOverlay = A.graphicOverlay({ color: "#f85149", name: "Seestar FOV" }); aladin.addOverlay(fovOverlay);

  CAT = await api("/api/catalog"); if (typeof syncTypeBoxes === "function") syncTypeBoxes();
  solarNow = (await api("/api/solar-system")).filter((b) => b.alt > 0);
  // Layers: plain markers for everything that passes the filters (no names), then named layers for
  // favorites, the best targets tonight, and solar-system bodies (planet symbols).
  mapCats = {
    dso: lbl("Deep sky", "#8b949e", "circle", 8, false),
    stars: lbl("Bright stars", "#d2a8ff", "cross", 9, false),
    best: lbl("Best tonight", "#58a6ff", "circle", 14, true),
    fav: lbl("Favorites", "#e3b341", "rhomb", 14, true),
    solar: lbl("Solar system", "#3fb950", "circle", 12, true),
  };
  Object.values(mapCats).forEach((c) => aladin.addCatalog(c));
  aladin.on("objectClicked", (src) => {
    if (!src || !src.data) return;
    const id = src.data.id;
    const o = CAT.dso.find((x) => x.id === id) || CAT.stars.find((x) => x.id === id) || solarNow.find((x) => x.name === id);
    if (o) showObject(o);
  });
  refreshMap();
}

// Rebuild the marker layers from the current filters. Names only on favorites, the best 5 tonight and solar-system bodies.
function refreshMap() {
  if (!aladin) return;
  // Make an Aladin source (a clickable point) for an object.
  const src = (o, name) => A.source(o.ra, o.dec, { name: name || o.name, id: o.id || o.name });
  // True if an object passes the current filters (magnitude, size, type) or is a favourite.
  const pass = (o) => favs.has(o.id) || (o.mag <= UI.max_mag && o.size >= UI.min_size && typeOn(o.dtype));
  const dso = UI.show_dso ? CAT.dso.filter(pass) : [];
  const best = lastTargets.filter((t) => !t.favorite && t.visible).slice(0, 5);
  const favObjs = CAT.dso.filter((o) => favs.has(o.id));
  const shownIds = new Set([...favs, ...best.map((t) => t.id)]);
  for (const c of Object.values(mapCats)) c.clear();
  mapCats.dso.addSources(dso.filter((o) => !shownIds.has(o.id)).map((o) => src(o)));
  mapCats.stars.addSources(UI.show_stars ? CAT.stars.map((o) => src(o)) : []);
  mapCats.best.addSources(best.map((t) => src(t)));
  mapCats.fav.addSources(favObjs.map((o) => src(o)));
  mapCats.solar.addSources(solarNow.map((b) => A.source(b.ra, b.dec, { name: `${SYMBOLS[b.name] || ""} ${b.name}`.trim(), id: b.name })));
  $("f-count").textContent = `${dso.length} objects`;
}
function applyGrid() {  // RA/Dec coordinate lines on the Aladin map (v3 API: setCooGrid({enabled}))
  if (!aladin) return;
  const on = !!UI.show_grid;
  try {
    if (typeof aladin.setCooGrid === "function") aladin.setCooGrid({ enabled: on });
    else if (typeof aladin.showCooGrid === "function") aladin.showCooGrid(on);
    else $("sky-msg").textContent = "This Aladin version has no grid option.";
  } catch (e) { $("sky-msg").textContent = "Grid not available: " + e.message; }
}
// Object categories: UI.types is the list of enabled dtype codes, or null for "all".
const typeOn = (t) => !UI.types || UI.types.includes(t);
// The object-type check boxes of the sky map.
function typeBoxes() { return [...document.querySelectorAll("#map-types input[data-types]")]; }
// Update each type check box with how many objects of that kind pass the filters.
function syncTypeBoxes() {
  const counts = {};
  for (const o of CAT.dso || []) if (o.mag <= UI.max_mag && o.size >= UI.min_size) counts[o.dtype] = (counts[o.dtype] || 0) + 1;
  for (const b of typeBoxes()) {
    const codes = b.dataset.types.split(",");
    b.checked = codes.some(typeOn);
    b.parentElement.querySelector(".tcount").textContent = "(" + codes.reduce((n, c) => n + (counts[c] || 0), 0) + ")";
  }
}
// Set up the object-type check boxes of the sky map.
function initTypes() {
  syncTypeBoxes();
  // Apply the type selection: save it, redraw and reload the target list.
  const apply = async () => {
    const on = []; for (const b of typeBoxes()) if (b.checked) on.push(...b.dataset.types.split(","));
    UI.types = on.length === typeBoxes().reduce((n, b) => n + b.dataset.types.split(",").length, 0) ? null : on;
    syncTypeBoxes(); refreshMap(); svDraw(); saveState(["types"]);
    await new Promise((r) => setTimeout(r, 450)); await loadTargets(); refreshMap();
  };
  for (const b of typeBoxes()) b.onchange = apply;
  $("f-types-all").onclick = () => { for (const b of typeBoxes()) b.checked = true; apply(); };
  $("f-types-none").onclick = () => { for (const b of typeBoxes()) b.checked = false; apply(); };
}
// Set up the sky map filter controls from the saved settings.
function initFilters() {
  $("f-mag").value = UI.max_mag; $("f-mag-v").textContent = UI.max_mag;
  $("f-size").value = UI.min_size; $("f-size-v").textContent = UI.min_size;
  $("f-dso").checked = UI.show_dso; $("f-stars").checked = UI.show_stars; $("f-grid").checked = UI.show_grid;
  // A filter changed: store it, redraw the map and sky view, and save.
  const changed = async () => {
    UI.max_mag = +$("f-mag").value; UI.min_size = +$("f-size").value;
    UI.show_dso = $("f-dso").checked; UI.show_stars = $("f-stars").checked; UI.show_grid = $("f-grid").checked; $("sv-grid").checked = UI.show_grid;
    $("f-mag-v").textContent = UI.max_mag; $("f-size-v").textContent = UI.min_size;
    syncTypeBoxes(); refreshMap(); applyGrid(); svDraw(); saveState(["max_mag", "min_size", "show_dso", "show_stars", "show_grid"]);
  };
  for (const id of ["f-mag", "f-size", "f-dso", "f-stars", "f-grid"]) $(id).oninput = changed;
  // the target list depends on the same filters on the server, so refresh it once the slider settles
  for (const id of ["f-mag", "f-size"]) $(id).onchange = async () => { await new Promise((r) => setTimeout(r, 450)); await loadTargets(); refreshMap(); };
}
// Backgrounds come from the app's own tile cache (hips_cache folder): first look downloads and saves, later looks read the disk.
function surveyUrl(v) { return location.origin + "/hips/" + v.replace(/\//g, "~"); }
$("survey").onchange = () => aladin && aladin.setBaseImageLayer(surveyUrl($("survey").value));
$("btn-tiles").onclick = async () => {
  const m = $("sky-msg");
  const regions = [];
  if (aladin) { const c = aladin.getRaDec(); regions.push({ ra: c[0], dec: c[1], radius: 20 }); }
  if (lastStatus && lastStatus.connected) regions.push({ ra: lastStatus.ra, dec: lastStatus.dec, radius: 15 });
  const r = await api("/api/hips/prefetch", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ survey: $("survey").value, max_order: 5, regions, region_orders: [6, 7, 8] }) });
  m.textContent = r.message || "";
  const t = setInterval(async () => {
    const s = await api("/api/hips/status"); const j = s.job;
    m.textContent = `${j.msg}: ${j.done}/${j.total} tiles, ${(s.bytes / 1048576).toFixed(0)} MB on disk`;
    if (!j.running) clearInterval(t);
  }, 2000);
};
$("btn-center").onclick = () => { if (aladin && lastStatus && lastStatus.connected) aladin.gotoRaDec(lastStatus.ra, lastStatus.dec); };

// ---------- focuser ----------
async function moveFocus(body) {
  const j = await (await post("/api/focus/move", body)).json().catch(() => ({}));
  if (j.ok === false) alert(j.error);
  pollFocus();
}
[-100, -10, -1, 1, 10, 100].forEach((d) => {
  const b = document.createElement("button"); b.textContent = (d > 0 ? "+" : "") + d; b.onclick = () => moveFocus({ delta: d });
  $("focus-nudge").append(b);
});
$("btn-focus-goto").onclick = () => { const v = $("focus-goto").value; if (v !== "") moveFocus({ position: +v }); };
$("btn-af").onclick = async () => {
  const j = await (await post("/api/autofocus/start", { step: +$("af-step").value, count: +$("af-count").value, exposure_s: +$("af-exp").value, wide: $("af-wide").checked })).json().catch(() => ({}));
  if (j.ok === false) alert(j.error);
  pollFocus();
};
$("btn-af-stop").onclick = () => post("/api/autofocus/stop");

// Draw the autofocus curve (star size against focuser position) with the best point marked.
function drawAfPlot(results, best) {
  const cv = $("af-plot"), g = cv.getContext("2d"), pts = results.filter((r) => r.hfr != null).sort((a, b) => a.position - b.position); // later rounds add points out of order
  cv.hidden = results.length === 0; g.clearRect(0, 0, cv.width, cv.height);
  if (!pts.length) return;
  const xs = results.map((r) => r.position), x0 = Math.min(...xs), x1 = Math.max(...xs) || x0 + 1;
  const hs = pts.map((r) => r.hfr), y0 = Math.min(...hs) * 0.9, y1 = Math.max(...hs) * 1.05;
  // Map a focuser position to a canvas x coordinate.
  const X = (p) => 10 + ((p - x0) / (x1 - x0 || 1)) * (cv.width - 20), Y = (h) => cv.height - 12 - ((h - y0) / (y1 - y0 || 1)) * (cv.height - 24);
  g.strokeStyle = "#58a6ff"; g.fillStyle = "#58a6ff"; g.beginPath();
  pts.forEach((r, i) => { i ? g.lineTo(X(r.position), Y(r.hfr)) : g.moveTo(X(r.position), Y(r.hfr)); }); g.stroke();
  pts.forEach((r) => { g.beginPath(); g.arc(X(r.position), Y(r.hfr), 3, 0, 7); g.fill(); });
  if (best != null) { g.strokeStyle = "#3fb950"; g.beginPath(); g.moveTo(X(best), 4); g.lineTo(X(best), cv.height - 4); g.stroke(); }
}

// Poll the focuser and autofocus state and update the Focus panel.
async function pollFocus() {
  const f = await api("/api/focus"), connected = lastStatus && lastStatus.connected;
  $("focus-controls").hidden = !(connected && f.available);
  if (!connected || !f.available) {
    $("focus-body").textContent = connected ? (f.error || "Focuser unavailable") : "Connect to use the focuser."; return;
  }
  $("focus-body").textContent = `Position ${f.position} of ${f.max}` + (f.temp_c != null ? ` · ${(+f.temp_c).toFixed(1)}°C` : "") + (f.moving ? " · moving" : "");
  const a = f.autofocus;
  $("btn-af").hidden = a.running; $("btn-af-stop").hidden = !a.running;
  let msg = "";
  if (a.running) msg = `${a.phase} (${a.index}/${a.total})`;
  else if (a.error) msg = `<span class="warn">${a.error}</span>`;
  else if (a.phase === "done") msg = `done: best ${a.best}, HFR ${a.final_hfr != null ? a.final_hfr.toFixed(2) : "?"} px`;
  else if (a.phase) msg = a.phase;
  $("af-state").innerHTML = msg;
  drawAfPlot(a.results || [], a.best);
  const rb = $("btn-focus-return");
  if (a.start_position != null && a.start_position !== f.position && !a.running) {
    rb.hidden = false; rb.textContent = `Return to ${a.start_position}`; rb.onclick = () => moveFocus({ position: a.start_position });
  } else rb.hidden = true;
}

// ---------- enlarged viewer (wheel to zoom, drag to pan) ----------
const V = { z: 1, tx: 0, ty: 0, drag: null, list: null, i: 0 };
const vImg = $("viewer-img"), vStage = $("viewer-stage");
// Apply the viewer's pan and zoom to the picture and update the size and zoom text.
function vApply() {
  vImg.style.transform = `translate(${V.tx}px, ${V.ty}px) scale(${V.z})`;
  vImg.classList.toggle("px", V.z >= 3);
  $("v-info").textContent = vImg.naturalWidth ? `${vImg.naturalWidth} × ${vImg.naturalHeight}  ·  ${Math.round(V.z * 100)}%` : "";
}
// Fit the picture to the viewer window.
function vFit() {
  const w = vImg.naturalWidth, h = vImg.naturalHeight, sw = vStage.clientWidth, sh = vStage.clientHeight;
  if (!w) return;
  V.z = Math.min(sw / w, sh / h); V.tx = (sw - w * V.z) / 2; V.ty = (sh - h * V.z) / 2; vApply();
}
// Zoom the viewer by a factor around a point (the middle by default).
function vZoom(factor, cx, cy) {
  const nz = Math.max(0.05, Math.min(40, V.z * factor)), k = nz / V.z;
  cx = cx ?? vStage.clientWidth / 2; cy = cy ?? vStage.clientHeight / 2;
  V.tx = cx - (cx - V.tx) * k; V.ty = cy - (cy - V.ty) * k; V.z = nz; vApply();
}
// Load the picture into the viewer (the latest frame, or the chosen item of a list).
function vLoad() {
  $("viewer-msg").textContent = "Loading...";
  vImg.onload = () => { $("viewer-msg").textContent = ""; vFit(); };
  vImg.onerror = () => { $("viewer-msg").textContent = "No frame yet. Take an exposure first."; vImg.removeAttribute("src"); };
  if (V.list) { const it = V.list[V.i]; vImg.src = it.url; $("v-cap").textContent = it.cap; $("v-prev").hidden = $("v-next").hidden = V.list.length < 2; return; }
  $("v-cap").textContent = ""; $("v-prev").hidden = $("v-next").hidden = true;
  vImg.src = (Stack.view === "stack" && Stack.frames > 0) ? "/api/stack.png?full=1&n=" + Stack.frames + "&" + stackQ() + "&t=" + Date.now() : "/api/frame.png?" + colorQ();
}
// Open the full-size viewer on the latest frame.
function openViewer() { V.list = null; $("viewer").hidden = false; vLoad(); }
// Open the viewer on a list of pictures, starting at item i.
function openViewerList(list, i) { V.list = list; V.i = i; $("viewer").hidden = false; vLoad(); }
// Step to the next or previous picture of the viewer's list (wraps around).
function vStep(d) { if (!V.list) return; V.i = (V.i + d + V.list.length) % V.list.length; vLoad(); }
$("v-prev").onclick = () => vStep(-1); $("v-next").onclick = () => vStep(1);
document.addEventListener("keydown", (e) => { if ($("viewer").hidden || !V.list) return; if (e.key === "ArrowLeft") vStep(-1); else if (e.key === "ArrowRight") vStep(1); });
// Close the viewer.
function closeViewer() { $("viewer").hidden = true; }
$("btn-enlarge").onclick = openViewer;
$("v-close").onclick = closeViewer;
$("v-refresh").onclick = vLoad;
$("v-fit").onclick = vFit;
$("v-100").onclick = () => { const c = [vStage.clientWidth / 2, vStage.clientHeight / 2]; vZoom(1 / V.z, ...c); };
$("v-in").onclick = () => vZoom(1.5);
$("v-out").onclick = () => vZoom(1 / 1.5);
vStage.addEventListener("wheel", (e) => { e.preventDefault(); const r = vStage.getBoundingClientRect(); vZoom(Math.pow(1.0015, -e.deltaY), e.clientX - r.left, e.clientY - r.top); }, { passive: false });
vStage.addEventListener("mousedown", (e) => { V.drag = { x: e.clientX - V.tx, y: e.clientY - V.ty }; vStage.classList.add("drag"); });
window.addEventListener("mousemove", (e) => { if (V.drag) { V.tx = e.clientX - V.drag.x; V.ty = e.clientY - V.drag.y; vApply(); } });
window.addEventListener("mouseup", () => { V.drag = null; vStage.classList.remove("drag"); });
vStage.addEventListener("dblclick", vFit);
window.addEventListener("keydown", (e) => { if (e.key === "Escape" && !$("viewer").hidden) closeViewer(); });
window.addEventListener("resize", () => { if (!$("viewer").hidden) vFit(); });

// ---------- wiring ----------
$("preview").onload = () => { $("preview").hidden = false; $("preview-note").hidden = true; };
$("preview").onerror = () => { $("preview").hidden = true; $("preview-note").hidden = !(lastStatus && lastStatus.connected); };
$("btn-connect").onclick = async () => {
  const btn = $("btn-connect");
  btn.disabled = true;
  btn.textContent = "Connecting…";
  // Poll progress while connect is in flight
  const _pollProgress = setInterval(async () => {
    try {
      const p = await api("/api/connect/progress");
      if (p && p.running) {
        const remaining = Math.max(0, p.timeout - p.elapsed);
        btn.textContent = `${p.phase} (${remaining.toFixed(0)}s)`;
      }
    } catch (e) { /* ignore */ }
  }, 300);
  try {
    const r = await (await post("/api/connect")).json();
    if (!r.ok) alert(r.error);
  } finally {
    clearInterval(_pollProgress);
    btn.disabled = false;
    btn.textContent = "Connect";
    pollStatus();
  }
};
$("btn-restart").onclick = async () => {
  if (!confirm("Restart the app?\n\nThis stops whatever the scope is doing right now (taking pictures, the playlist, focusing), releases it, and opens the app again. You will need to press Connect afterwards.")) return;
  const r = await fetch("/api/restart", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({force: true})});
  const j = await r.json().catch(() => ({}));
  if (!j.ok) alert(j.error || "Could not restart");
};

$("btn-disconnect").onclick = async () => {
  $("btn-disconnect").disabled = true; $("btn-disconnect").textContent = "Disconnecting...";
  await post("/api/disconnect");
  $("btn-disconnect").disabled = false; $("btn-disconnect").textContent = "Disconnect";
  pollStatus();
};
$("btn-abort").onclick = async () => {
  let j;
  try { j = await (await post("/api/abort")).json(); } catch { j = { ok: false, error: "The app did not answer" }; }
  if (!j.ok) alert(j.error);      // a stop that did not get through must never look like it worked
};
$("btn-live").onclick = () => {
  if (window.pywebview && window.pywebview.api) window.pywebview.api.open_live();
  else window.open("/live.html", "seestar-live", "width=960,height=600");
};
let filtTouched = false;
$("filt").onchange = () => { filtTouched = true; };
$("btn-cap").onclick = async () => {
  const btn = $("btn-cap");
  try {
    btn.disabled = true;
    const s = await api("/api/status");
    const capturing = s && s.connected !== undefined ? s.capturing : !!(lastStatus && lastStatus.capturing);
    if (!capturing && $("tname").value.trim()) await post("/api/target-name", { name: $("tname").value.trim() });
    const r = await post("/api/capture", capturing ? { action: "stop" } : { exposure_s: +$("exp").value, gain: +$("gain").value, frames: +$("frames").value || 0, filter: $("filt").value });
    const j = await r.json().catch(() => ({})); if (j.ok === false) alert(j.error || "Capture failed");
    else if (!r.ok) alert("Capture request failed (HTTP " + r.status + "). Check the Errors log.");
  } catch (e) {
    alert("Couldn't reach the app server: " + e);
  } finally {
    btn.disabled = false;
    pollStatus();
  }
};

// ---------- calibration ----------
const secs = (n) => (n >= 3600 ? (n / 3600).toFixed(1) + " h" : n >= 60 ? Math.round(n / 60) + " min" : Math.round(n) + " s");
// Load the calibration library and show which darks, bias and flats exist and whether your lights have matches.
async function loadCalLibrary() {
  const L = await api("/api/calibration/library"); if (!L.darks) return;
  // Temperature range as text.
  const rng = (a, b) => (a == null ? "" : a === b ? `${a.toFixed(0)}°C` : `${a.toFixed(0)} to ${b.toFixed(0)}°C`);
  let h = "<b>Darks</b>" + (L.darks.length ? "<table><tr><th>exposure</th><th>gain</th><th>frames</th><th>temp</th></tr>" + L.darks.map((d) => `<tr><td>${d.exposure_s} s</td><td>${d.gain}</td><td>${d.frames}</td><td>${rng(d.temp_min, d.temp_max)}</td></tr>`).join("") + "</table>" : `<div class="muted">none yet</div>`);
  h += "<b>Bias</b>" + (L.bias.length ? "<table><tr><th>gain</th><th>frames</th></tr>" + L.bias.map((d) => `<tr><td>${d.gain}</td><td>${d.frames}</td></tr>`).join("") + "</table>" : `<div class="muted">none yet</div>`);
  h += "<b>Flats</b>" + (L.flats.length ? "<table><tr><th>filter</th><th>gain</th><th>frames</th></tr>" + L.flats.map((d) => `<tr><td>${d.filter}</td><td>${d.gain}</td><td>${d.frames}</td></tr>`).join("") + "</table>" : `<div class="muted">none yet</div>`);
  h += "<b>Your lights vs the library</b>" + (L.lights.length ? "<table><tr><th>lights</th><th>darks</th><th>flats</th><th>bias</th></tr>" + L.lights.map((l) => {
    // Small tick or cross marker with text.
    const c = (x) => `<span class="${x.ok ? "ok" : "bad"}">${x.ok ? "✓" : "✗"} ${x.text}</span>`;
    return `<tr><td>${l.exposure_s} s, g${l.gain}, ${l.filter}<br><span class="muted">${l.frames} frames, ${l.targets.join(", ")}</span></td><td>${c(l.darks)}</td><td>${c(l.flats)}</td><td>${c(l.bias)}</td></tr>`;
  }).join("") + "</table>" : `<div class="muted">no light frames found yet</div>`);
  $("cal-lib").innerHTML = h; $("c-libnote").textContent = `(darks match within ±${L.temp_tolerance_c}°C)`;
}
// Poll the calibration run and update the Calibration panel.
async function pollCal() {
  const st = await api("/api/calibration/state");
  const connected = !!(lastStatus && lastStatus.connected);
  $("calib-off").hidden = connected; $("calib-body").hidden = !connected;
  if (!$("c-ffilter").options.length) FILTERS.filter((f) => !f.startsWith("Dark")).forEach((f) => $("c-ffilter").add(new Option(f, f)));
  $("c-stop").hidden = !st.running;
  for (const id of ["c-dgo", "c-bgo", "c-fgo"]) $(id).disabled = !!st.running;
  if (st.running) $("c-state").textContent = `${st.kind}: ${st.phase} (${st.done}/${st.total})`;
  else if (st.error) $("c-state").innerHTML = `<span class="warn">${st.kind} failed: ${st.error}</span>`;
  else if (st.phase === "done") $("c-state").textContent = `${st.kind} done: ${st.done} frames${st.exposure_s ? " at " + (+st.exposure_s).toPrecision(3) + " s" : ""}`;
  else $("c-state").textContent = "";
  if (calWasRunning && !st.running) loadCalLibrary();
  calWasRunning = !!st.running;
}
let calWasRunning = false;
// Start a calibration run (darks, bias or flats) and report any error.
async function calStart(body) {
  const j = await (await post("/api/calibration/start", body)).json().catch(() => ({}));
  if (j.ok === false) alert(j.error);
  pollCal();
}
$("c-dcopy").onclick = () => { $("c-dexp").value = $("exp").value; $("c-dgain").value = $("gain").value; $("c-bgain").value = $("gain").value; $("c-fgain").value = $("gain").value; };
$("c-dgo").onclick = () => calStart({ kind: "dark", exposure_s: +$("c-dexp").value, gain: +$("c-dgain").value, frames: +$("c-dn").value });
$("c-bgo").onclick = () => calStart({ kind: "bias", gain: +$("c-bgain").value, frames: +$("c-bn").value });
$("c-fgo").onclick = () => calStart({ kind: "flat", gain: +$("c-fgain").value, frames: +$("c-fn").value, filter: $("c-ffilter").value, light_source_ready: $("c-fready").checked });
$("c-stop").onclick = () => post("/api/calibration/stop");

// ---------- session log ----------
let LOG = { nights: [], totals: [] };
// Draw the session log of the selected night.
function renderLog() {
  const sel = $("log-night"), keep = sel.value;
  sel.innerHTML = ""; LOG.nights.forEach((n) => sel.add(new Option(`${n.night} (${n.frames} frames)`, n.night)));
  if (keep && [...sel.options].some((o) => o.value === keep)) sel.value = keep;
  const n = LOG.nights.find((x) => x.night === sel.value);
  if (!n) { $("log-body").innerHTML = `<span class="muted">No frames saved yet.</span>`; }
  else {
    let h = `<div>${n.frames} light frames, ${secs(n.seconds)} of exposure${n.frames ? `, ${n.first} to ${n.last}` : ""} <button id="log-browse" title="Open this night's frames in the Browse panel">Browse this night</button></div>`;
    if (n.targets.length) h += "<table><tr><th>target</th><th>frames</th><th>time</th><th>settings</th></tr>" + n.targets.map((t) => `<tr><td>${t.target}</td><td>${t.frames}</td><td>${secs(t.seconds)}</td><td>${t.settings.join("; ")} · ${t.filters.join(", ")}</td></tr>`).join("") + "</table>";
    const cal = Object.entries(n.calibration || {}); if (cal.length) h += `<div>Calibration: ${cal.map(([k, v]) => `${v.frames} ${k.toLowerCase()}`).join(", ")}</div>`;
    const evs = (n.events || []).map((e) => {
      const w = e.weather ? ` (clouds ${e.weather.cloud_pct ?? "?"}%, wind ${Math.round(e.weather.wind_kmh ?? 0)} km/h, ${e.weather.temp_c ?? "?"}°C)` : "";
      const text = { capture_start: `Capture started${e.target ? " on " + e.target : ""}: ${e.exposure_s} s, gain ${e.gain}, ${e.frames || "until stopped"} frames`, queue_start: `Queue started: ${(e.targets || []).join(", ")}`,
        queue_end: `Queue ended${e.error ? " with an error: " + e.error : ""}`, autofocus: e.error ? `Autofocus failed: ${e.error}` : `Autofocus: best ${e.best}, HFR ${e.hfr ?? "?"}`,
        queue_solve_ok: `${e.target}: plate solve centred it (attempt ${e.attempt ?? "?"}, ${e.offset_deg != null ? e.offset_deg + "° off" : "offset unknown"})`, queue_solve_warning: `${e.target}: PLATE SOLVE PROBLEM, ${e.error}`, queue_panel_done: `${e.target}: finished, ${e.frames} of ${e.frames_wanted} frames`, queue_panel_short: `${e.target}: SHORT, only ${e.frames} of ${e.frames_wanted} frames`, queue_panel_skipped: `${e.target}: SKIPPED, ${e.reason}`, calibration_start: `Calibration (${e.kind}) started`, calibration_done: `Calibration (${e.kind}) done: ${e.frames} frames`, calibration_failed: `Calibration (${e.kind}) failed: ${e.error}` }[e.type] || e.type;
      return `<div class="ev">${e.local} ${text}${w}</div>`;
    });
    h += evs.length ? evs.join("") : `<div class="ev">No other events recorded this night.</div>`;
    $("log-body").innerHTML = h;
    $("log-browse").onclick = () => Browse.openNight(n.night);
  }
  $("log-totals").innerHTML = LOG.totals.length ? "<table><tr><th>target</th><th>frames</th><th>integration</th><th>nights</th></tr>" + LOG.totals.map((t) => `<tr><td>${t.target}</td><td>${t.frames}</td><td>${secs(t.seconds)}</td><td>${t.nights}</td></tr>`).join("") + "</table>" : `<span class="muted">Nothing yet.</span>`;
}
// Load the session log from the server and draw it.
async function loadLog() { LOG = await api("/api/log"); if (LOG.nights) renderLog(); }
$("log-night").onchange = renderLog; $("log-refresh").onclick = loadLog;

// ---------- library browser ----------
const Browse = (() => {
  const PAGE = 48;
  let items = [], shown = 0, groups = [], loaded = false;
  const enc = encodeURIComponent;
  // Escape text for safe use in HTML.
  const esc = (t) => String(t).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  // Caption text for a library item (name, time, exposure, gain, filter, temperature, frames, rating and so on).
  const cap = (it) => [it.name, it.local, it.kind ? it.kind : null, it.exp != null ? `${+it.exp} s` : null, it.gain != null ? `gain ${it.gain}` : null, it.filter, it.temp != null ? `${(+it.temp).toFixed(1)} C` : null,
    it.frames ? `${it.frames} frames stacked` : null, it.calibration ? `calibrated: ${it.calibration}` : null, it.rating != null ? `${it.rating} stars` : null, it.hfr != null ? `HFR ${it.hfr}` : null].filter(Boolean).join("  ·  ");
  // Build one thumbnail card of the library grid.
  function card(it, idx) {
    const d = document.createElement("div");
    d.className = "br-item" + (it.group.endsWith("/rejected") ? " rej" : "");
    const sub = [it.local.slice(5, 16), it.exp != null ? `${+it.exp}s` : "", it.frames ? `${it.frames}f` : "", it.rating != null ? "★".repeat(it.rating) : ""].filter(Boolean).join(" ");
    d.innerHTML = `<img loading="lazy" alt="" src="/api/browse/image?path=${enc(it.path)}"><div class="nm" title="${esc(cap(it))}">${esc(it.name)}</div><div class="muted">${esc(sub)}</div>`;
    d.onclick = () => openViewerList(items.map((x) => ({ url: `/api/browse/image?full=1&path=${enc(x.path)}`, cap: cap(x) })), idx);
    return d;
  }
  // Show the next page of thumbnails.
  function more() {
    const g = $("br-grid");
    items.slice(shown, shown + PAGE).forEach((it, k) => g.append(card(it, shown + k)));
    shown = Math.min(items.length, shown + PAGE);
    $("br-more").hidden = shown >= items.length;
  }
  // Which library folders belong to the chosen kind (calibration by default; lights only one target at a time).
  const kindGroups = () => {
    const k = $("br-kind").value;
    return groups.filter((g) => k === "all" ? true : k === "cal" ? g.cal : k === "stacks" ? /\/stacks$/.test(g.id) : (!g.cal && /\/(lights|rejected)$/.test(g.id)));
  };
  // Load the library items of the chosen group (and night) and show the first page. "@..." means every folder of the chosen kind.
  async function load(keepNight) {
    const night = keepNight === undefined ? $("br-night").value : keepNight;
    const v = $("br-group").value || "*", q = (g) => `/api/browse/list?group=${enc(g)}${night ? "&night=" + enc(night) : ""}`;
    let r;
    if (v === "@all") {
      const rs = await Promise.all(kindGroups().map((g) => api(q(g.id))));
      const all = rs.flatMap((x) => x.items || []).sort((a, b) => b.t.localeCompare(a.t));
      r = { items: all.slice(0, 600), truncated: all.length > 600, nights: [...new Set(rs.flatMap((x) => x.nights || []))].sort().reverse() };
    } else r = await api(q(v));
    items = r.items || []; shown = 0; $("br-grid").innerHTML = "";
    const sel = $("br-night"); sel.innerHTML = `<option value="">all nights</option>` + (r.nights || []).map((n) => `<option>${n}</option>`).join(""); sel.value = night || "";
    $("br-sum").textContent = items.length ? `${items.length} files${r.truncated ? " (newest " + items.length + " shown, narrow by night or folder)" : ""}` : "Nothing here yet.";
    more();
  }
  // Load the library folders of the chosen kind into the group menu, keeping the current choice if it still exists.
  async function loadGroups() {
    const r = await api("/api/browse/groups"); groups = r.groups || [];
    const sel = $("br-group"), keep = sel.value, k = $("br-kind").value, gs = kindGroups();
    const total = gs.reduce((a, g) => a + g.count, 0), word = { cal: "calibration frames", stacks: "stacks", all: "everything" }[k];
    sel.innerHTML = (k === "lights" ? "" : `<option value="${k === "all" ? "*" : "@all"}">All ${word} (${total})</option>`) + gs.map((g) => `<option value="${esc(g.id)}">${esc(g.label)} (${g.count})</option>`).join("");
    sel.value = [...sel.options].some((o) => o.value === keep) ? keep : (sel.options[0] ? sel.options[0].value : "");
  }
  // Reload the library folders and items.
  async function refresh() { await loadGroups(); await load(); syncRestack(); loadFolders(); }
  // Re-stack: shown when one target's lights folder is selected.
  let rsTimer = null;
  // Target name if the chosen group is a target's lights folder, else null (only then can it be re-stacked).
  const lightsTarget = () => { const m = /^([^/]+)\/lights$/.exec($("br-group").value || ""); return m ? m[1] : null; };
  // Show the Re-stack button only when a target's lights are chosen.
  async function syncRestack() {
    $("br-restack").hidden = !lightsTarget();
    const t = lightsTarget(); $("br-pl").hidden = true;
    if (!t) return;
    try { const c = await api("/api/planetary/check?target=" + encodeURIComponent(t)); if (c.ok && lightsTarget() === t) $("br-pl").hidden = false; } catch (e) {}
  }
  let plTimer = null;
  async function plPoll() {
    const s = await api("/api/planetary/state");
    if (s.running) { $("br-sum").textContent = `Stacking ${s.target}: ${s.msg}`; return; }
    clearInterval(plTimer); plTimer = null; $("br-pl-go").disabled = false;
    if (s.error) { $("br-sum").textContent = "Stack failed: " + s.error; return; }
    const r = s.result; if (!r) return;
    await refresh();
    $("br-sum").textContent = `Done: best ${r.stacked} of ${r.of} frames stacked in ${r.seconds} s. Saved in the stacks folder as ${r.png_rel.split("/").pop()}.`;
  }
  async function plGo() {
    const t = lightsTarget(); if (!t) return;
    const r = await post("/api/planetary/stack", { target: t, keep: +$("br-pl-keep").value, sharpen: +$("br-pl-sharp").value });
    const j = await r.json().catch(() => ({}));
    if (!j.ok) { $("br-sum").textContent = j.error || "Could not start."; return; }
    $("br-pl-go").disabled = true; $("br-sum").textContent = `Stacking ${j.frames} frames…`;
    plTimer = setInterval(plPoll, 1500);
  }
  // Poll the re-stack job and show its progress; when done, reload the library.
  async function restackPoll() {
    const s = await api("/api/stack/restack/state");
    if (s.running) { $("br-sum").textContent = `Re-stacking ${s.target}: ${s.msg}`; return; }
    clearInterval(rsTimer); rsTimer = null; $("br-restack").disabled = false;
    if (s.error) { $("br-sum").textContent = "Re-stack failed: " + s.error; return; }
    const r = s.result; if (!r) return;
    await refresh();   // reload the list first, then say what happened (the reload rewrites this line)
    $("br-sum").textContent = `Re-stack done: ${r.stacked} of ${r.of} frames (${r.exposure_s} s each, ${r.total_s} s total, ${r.calibration || "no calibration"}). New stack saved in the stacks folder.`;
  }
  // Ask for confirmation, then start re-stacking the chosen target's lights with the current stacker (a new stack is saved; old ones are kept).
  async function restackGo() {
    const t = lightsTarget(); if (!t) return;
    if (!confirm(`Stack all saved ${t.replace(/_/g, " ")} lights again with the current stacker (darks, flats, banding fix)? A new stack is saved; the old ones are kept.`)) return;
    const r = await post("/api/stack/restack", { target: t }); const j = await r.json().catch(() => ({}));
    if (!j.ok) { $("br-sum").textContent = j.error || "Could not start."; return; }
    $("br-restack").disabled = true; $("br-sum").textContent = `Re-stacking ${j.frames} frames of ${j.exposure_s} s…` + (j.left_out ? ` (${j.left_out} frames of other exposures left out)` : "");
    rsTimer = setInterval(restackPoll, 1500);
  }
  // Build missing stacks: goes through every target folder. Has its own status line, because reloading the list rewrites br-sum.
  let raTimer = null;
  // The summary of a finished run as HTML: one line of counts, then the names behind them.
  function restackAllSummary(r) {
    const nice = (t) => esc(t.replace(/_/g, " "));
    const parts = [`${r.stacked.length} new stack${r.stacked.length === 1 ? "" : "s"}`, `${r.had_stack} already had one`];
    if (r.solar.length) parts.push(`${r.solar.length} Sun, Moon, planet or very short exposure (use Moon/planet stack)`);
    if (r.busy.length) parts.push(`${r.busy.length} being captured now`);
    if (r.failed.length) parts.push(`${r.failed.length} could not be stacked`);
    if (r.not_checked) parts.push(`${r.not_checked} not checked`);
    const rows = [...r.stacked.map((x) => `${nice(x.target)}: stacked ${x.stacked} of ${x.of} frames, ${x.exposure_s} s each`),
      ...r.failed.map((x) => `${nice(x.target)}: failed. ${esc(x.error)}`), ...r.solar.map((t) => `${nice(t)}: left for Moon/planet stack`), ...r.busy.map((t) => `${nice(t)}: skipped, being captured now`)];
    return `${r.stopped ? "Stopped" : "Done"}, ${r.targets} targets: ${parts.join(", ")}.` + (rows.length ? `<details><summary style="cursor:pointer">Details</summary>${rows.map((x) => `<div>${x}</div>`).join("")}</details>` : "");
  }
  // Read the state of the run and show it. Also called when the page opens, so a run that is under way (or just ended) shows up again after a reload.
  async function restackAllPoll() {
    let s; try { s = await api("/api/stack/restack_missing/state"); } catch (e) { return; }
    const was = !!raTimer;
    $("br-all").disabled = !!s.running; $("br-all-stop").hidden = !s.running; $("br-all-stop").disabled = !!s.stop;
    if (s.running) {
      if (!raTimer) raTimer = setInterval(restackAllPoll, 1500);
      const f = s.frames || {};
      $("br-all-sum").textContent = s.target ? `Target ${s.done + 1} of ${s.total}, ${s.target.replace(/_/g, " ")}: ` + (s.phase === "stacking" ? `stacking, frame ${f.done} of ${f.total}` : "checking") + (s.stop ? ". Stopping after this target." : "") : "Looking for targets…";
      return;
    }
    clearInterval(raTimer); raTimer = null;
    if (s.error) $("br-all-sum").textContent = "Stacking failed: " + s.error;
    else if (s.result) $("br-all-sum").innerHTML = restackAllSummary(s.result);
    if (was) refresh();
  }
  // Ask for confirmation, then start stacking every target that has no stack yet.
  async function restackAllGo() {
    if (!confirm("Look through every target and stack the ones that have no stack of their main exposure yet? This can take a long time; you can stop it between targets. Nothing is deleted.")) return;
    const r = await post("/api/stack/restack_missing"); const j = await r.json().catch(() => ({}));
    if (!j.ok) { $("br-all-sum").textContent = j.error || "Restart the app first, then try again."; return; }
    restackAllPoll();
  }
  // Target folders with a Delete button each. Read only while the list is open, because it looks at every file.
  const count = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
  const size = (b) => b >= 1e9 ? `${(b / 1e9).toFixed(1)} GB` : `${Math.max(b ? 1 : 0, Math.round(b / 1e6))} MB`;
  async function loadFolders() {
    if (!$("br-folders").open) return;
    const r = await api("/api/library/targets");
    if (!r.targets) { $("br-del-msg").textContent = "Restart the app first, then try again."; return; }
    const box = $("br-folder-list"); box.innerHTML = r.targets.length ? "" : "No target folders yet.";
    r.targets.forEach((t) => {
      const d = document.createElement("div"); d.className = "row"; d.style.marginTop = "4px";
      const b = document.createElement("button"); b.textContent = "Delete…"; b.title = `Permanently delete the folder ${t.name}`; b.onclick = () => deleteFolder(t.name, b);
      const s = document.createElement("span"); s.innerHTML = `${esc(t.name)} <span class="muted">${count(t.frames, "frame")}, ${count(t.stacks, "stack")}, ${size(t.bytes)}</span>`;
      d.append(b, s); box.append(d);
    });
  }
  // Count the folder again, show exactly what will go, and delete it only after a yes. The server refuses if the count no longer matches.
  async function deleteFolder(name, btn) {
    const msg = $("br-del-msg"), t = ((await api("/api/library/targets?target=" + enc(name))).targets || [])[0];
    if (!t) { msg.textContent = `${name} is no longer there.`; loadFolders(); return; }
    if (!confirm(`Permanently delete ${t.name}?\n\n${count(t.frames, "frame")}: ${t.lights} lights, ${t.rejected} rejected lights, ${t.darks} darks\n${count(t.stacks, "saved stack")}\n${size(t.bytes)} in total\n\nThis cannot be undone. The files do not go to the Recycle Bin.`)) return;
    btn.disabled = true; msg.textContent = `Deleting ${t.name}…`;
    const r = await post("/api/library/delete_target", { target: t.name, files: t.files }); const j = await r.json().catch(() => ({}));
    msg.textContent = j.ok ? `Deleted ${t.name}: ${count(j.deleted.frames, "frame")}, ${count(j.deleted.stacks, "stack")}, ${size(j.deleted.bytes)}.` : (j.error || "Could not delete it.");
    btn.disabled = false; await refresh();
  }
  // Set up the library browser (once): menus, buttons and the first load.
  function init() {
    if (loaded) return; loaded = true;
    $("br-group").onchange = () => { syncRestack(); load(""); }; $("br-kind").onchange = async () => { await loadGroups(); syncRestack(); load(""); }; $("br-night").onchange = () => load(); $("br-restack").onclick = restackGo; $("br-pl-go").onclick = plGo;
    $("br-all").onclick = restackAllGo; $("br-all-stop").onclick = async () => { await post("/api/stack/restack_missing/stop"); restackAllPoll(); }; restackAllPoll();
    $("br-folders").ontoggle = loadFolders;
    $("br-refresh").onclick = refresh; $("br-more").onclick = more;
    refresh();
  }
  // Open the library on one night's frames.
  async function openNight(night) { init(); $("br-kind").value = "all"; await loadGroups(); $("br-group").value = "*"; showPanel("browse-card"); await load(night); }
  return { init, refresh, openNight };
})();

// ---------- frame rating ----------
const starsTxt = (n) => (n == null ? "-" : "★".repeat(n) + `<span style="opacity:.25">${"★".repeat(5 - n)}</span>`);
let frTarget = "";
// Load a target's frame ratings from the server and show them in the Frames table.
async function loadFrames() {
  let r; try { r = await api("/api/frames" + (frTarget ? "?target=" + encodeURIComponent(frTarget) : "")); } catch (e) { return; }
  const sel = $("fr-target");
  if (document.activeElement !== sel) { sel.innerHTML = r.targets.map((t) => `<option ${t === r.target ? "selected" : ""}>${t}</option>`).join(""); }
  if (document.activeElement !== $("fr-auto")) $("fr-auto").value = String(r.auto_reject);
  $("fr-alarm").hidden = !r.alarm; $("fr-alarm").textContent = r.alarm ? "Last frames look poor: " + r.alarm + ". Check for clouds, dew or wind." : "";
  $("act-alarm").textContent = r.alarm ? "Frames look poor: " + r.alarm : "";
  const fr = r.frames, kept = fr.filter((f) => !f.rejected), rated = kept.filter((f) => f.rating != null);
  $("fr-sum").textContent = r.target ? `${kept.length} kept, ${fr.length - kept.length} rejected` + (rated.length ? `, average ${(rated.reduce((a, f) => a + f.rating, 0) / rated.length).toFixed(1)} stars` : ", rated once 3+ frames exist") : "No rated frames yet. Frames are rated as they are saved (real telescope).";
  $("fr-body").innerHTML = fr.length ? "<table><tr><th>time</th><th>stars</th><th>HFR</th><th>rating</th><th></th></tr>" + fr.slice().reverse().map((f) =>
    `<tr class="${f.rejected ? "rej" : ""}" title="${(f.reason || "").replace(/"/g, "'")}"><td>${new Date(f.t).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" })}</td><td title="${f.stars_all != null ? "all stars counted" : "old measurement, capped at 60"}">${f.stars_all ?? f.stars}</td><td>${f.hfr ?? "-"}</td><td class="stars">${starsTxt(f.rating)}</td><td><button data-f="${f.file}" data-r="${f.rejected ? 0 : 1}">${f.rejected ? "Restore" : "Reject"}</button>${(f.reason || f.reject_reason) ? `<div class="muted">${f.reason || f.reject_reason}</div>` : ""}</td></tr>`).join("") + "</table>" : "";
  $("fr-body").querySelectorAll("button").forEach((b) => (b.onclick = async () => {
    await fetch("/api/frames/reject", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ target: r.target, file: b.dataset.f, reject: b.dataset.r === "1" }) });
    loadFrames();
  }));
}
// Set up the Frames panel: target menu, auto-reject setting, the 'Measure existing' button (rates frames saved before rating existed) and an 8-second refresh.
function initFrames() {
  $("fr-target").onchange = () => { frTarget = $("fr-target").value; loadFrames(); };
  $("fr-refresh").onclick = loadFrames;
  $("fr-auto").onchange = () => { UI.auto_reject = +$("fr-auto").value; saveState(["auto_reject"]); };
  $("fr-measure").onclick = async () => {
    const target = $("fr-target").value;
    if (!target) return;
    $("fr-measure").disabled = true; $("fr-measure").textContent = "Measuring...";
    try {
      const r = await (await fetch("/api/frames/measure", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ target }) })).json();
      $("fr-measure").textContent = r.ok ? `Done: ${r.measured} rated` : (r.error || "failed");
      loadFrames();
    } catch (e) { $("fr-measure").textContent = "Error"; }
    setTimeout(() => { $("fr-measure").disabled = false; $("fr-measure").textContent = "Measure existing"; }, 3000);
  };
  loadFrames(); setInterval(loadFrames, 8000);
}

// ---------- sky view: tonight's sky from your location, drawn offline ----------
// Dome = looking up (zenith in the middle, horizon at the edge, north at the top, east on the LEFT like a printed star chart).
// Panorama = compass direction across, height up. Everything is placed by real altitude and azimuth.
const SV = { hits: [], solar: [], lastSolar: 0, off: 0, zoom: 1, panX: 0, panY: 0 };
// Altitude and azimuth of an RA/Dec position at time `when` for the site, in degrees.
function svAltAz(ra, dec, when) {
  const jd = when.getTime() / 86400000 + 2440587.5, gmst = (280.46061837 + 360.98564736629 * (jd - 2451545.0)) % 360;
  const ha = ((gmst + cfg.longitude - ra) % 360) * Math.PI / 180, d = dec * Math.PI / 180, la = cfg.latitude * Math.PI / 180;
  const alt = Math.asin(Math.max(-1, Math.min(1, Math.sin(d) * Math.sin(la) + Math.cos(d) * Math.cos(la) * Math.cos(ha))));
  const az = Math.atan2(-Math.sin(ha) * Math.cos(d), Math.sin(d) * Math.cos(la) - Math.cos(d) * Math.sin(la) * Math.cos(ha));
  return [alt * 180 / Math.PI, ((az * 180 / Math.PI) + 360) % 360];
}
const SV_COLORS = { G: "#d29922", EN: "#f778ba", RN: "#f778ba", SNR: "#f778ba", PN: "#56d4dd", OC: "#79c0ff", GC: "#79c0ff", AST: "#8b949e", star: "#e6edf3" };
function horizonAlt(az) {  // your traced horizon (list of {az, alt}), interpolated around the circle; 0 if none yet
  const h = (UI.horizon || []).filter((p) => !p.superseded).slice().sort((a, b) => a.az - b.az); if (h.length < 2) return 0;
  const n = h.length;
  for (let i = 0; i < n; i++) {
    const a = h[i], b = h[(i + 1) % n], bz = i === n - 1 ? b.az + 360 : b.az, z = az < a.az && i === n - 1 ? az + 360 : az;
    if (z >= a.az && z <= bz) return a.alt + (b.alt - a.alt) * ((z - a.az) / Math.max(bz - a.az, 1e-6));
  }
  return h[0].alt;
}
// Load the catalog and the solar system positions for the sky view (solar system at most once a minute).
async function svLoadData() {
  if (!CAT.dso.length) CAT = await api("/api/catalog");
  if (Date.now() - SV.lastSolar > 60000) { SV.lastSolar = Date.now(); SV.solar = await api("/api/solar-system"); }
}
// Draw the sky view (dome or panorama): horizon, stars and objects, the telescope position, and the horizon line.
function svDraw() {
  const cv = $("sv-canvas"), box = cv.parentElement, W = box.clientWidth, H = box.clientHeight;
  if (W < 60 || H < 60 || !cfg.latitude) return;
  const dpr = window.devicePixelRatio || 1;
  cv.width = W * dpr; cv.height = H * dpr;
  const g = cv.getContext("2d");
  // Scroll to zoom, drag to pan: the whole scene is drawn in the same W x H logical space as always, then this
  // one transform scales and shifts it on screen, so every shape, grid line and label scales together.
  const zoom = Math.max(1, SV.zoom || 1);
  g.setTransform(dpr * zoom, 0, 0, dpr * zoom, dpr * (SV.panX || 0), dpr * (SV.panY || 0));
  // Positions scale with zoom (that's the point: finer spatial detail), but marker sizes, line widths and text
  // shouldn't grow along with it — zf (1/zoom) counters the transform's scale wherever a size is set in pixels,
  // so icons and labels stay the same apparent size on screen at any zoom level.
  const zf = 1 / zoom;
  const now = new Date(Date.now() + SV.off * 3600000), pano = UI.sv_mode === "pano";
  const pad = 28, R = Math.min(W, H) / 2 - pad, cx = W / 2, cy = H / 2, L = 38, T = 12, pw = W - L - 12, ph = H - T - 28;
  // Project a position (altitude, azimuth) to canvas coordinates for the dome or panorama view.
  const P = (alt, az) => pano ? [L + (az / 360) * pw, T + ph * (1 - alt / 90)]
    : [cx - ((90 - alt) / 90) * R * Math.sin(az * Math.PI / 180), cy - ((90 - alt) / 90) * R * Math.cos(az * Math.PI / 180)];
  g.fillStyle = "#0b0f14"; g.fillRect(0, 0, W, H);
  g.font = `${11 * zf}px system-ui`; g.textBaseline = "middle";
  // sky area
  g.fillStyle = "#0f1620"; g.beginPath();
  if (pano) g.rect(L, T, pw, ph); else g.arc(cx, cy, R, 0, 2 * Math.PI);
  g.fill();
  // your horizon (traced obstructions), shaded
  if ((UI.horizon || []).length > 1) {
    g.fillStyle = "rgba(248,81,73,.28)"; g.beginPath();
    if (pano) { g.moveTo(L, T + ph); for (let a = 0; a <= 360; a += 2) g.lineTo(...P(horizonAlt(a), a)); g.lineTo(L + pw, T + ph); g.closePath(); g.fill(); }
    else { g.arc(cx, cy, R, 0, 2 * Math.PI); g.moveTo(...P(horizonAlt(0), 0)); for (let a = 360; a >= 0; a -= 2) g.lineTo(...P(horizonAlt(a), a)); g.fill("evenodd"); }
  }
  if (UI.sv_trace && pano) {  // editing handles
    const h = (UI.horizon || []).slice().sort((a, b) => a.az - b.az);
    g.strokeStyle = "#f85149"; g.fillStyle = "#f85149"; g.lineWidth = 1.5 * zf; g.beginPath();
    h.forEach((p, i) => { const [x, y] = P(p.alt, p.az); i ? g.lineTo(x, y) : g.moveTo(x, y); }); g.stroke(); g.lineWidth = zf;
    h.forEach((p) => { const [x, y] = P(p.alt, p.az); g.beginPath(); g.arc(x, y, 4 * zf, 0, 2 * Math.PI); g.fill(); });
    g.fillStyle = "#f85149"; g.textAlign = "left"; g.fillText("Tracing: click to add a point, drag to move, right-click to delete", L + 6, T + 10);
  }
  // grid: altitude and azimuth lines
  g.strokeStyle = "#232d3a"; g.fillStyle = "#6e7b8b"; g.lineWidth = zf;
  const card8 = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"];
  if (pano) {
    // Compass markings: a line every 15 degrees (brighter at the 8 compass points) and, every 45 degrees, the compass name
    // and the azimuth in degrees under the plot, repeated faintly along the top so it is readable wherever you look.
    for (let a = 0; a <= 360; a += 15) {
      const x = P(0, a)[0], major = a % 45 === 0, card = a % 90 === 0;
      g.strokeStyle = card ? "#4a5a70" : major ? "#35445a" : "#232d3a";
      g.beginPath(); g.moveTo(x, T); g.lineTo(x, T + ph); g.stroke();
      if (!major) continue;
      const name = card8[(a / 45) % 8], align = a === 0 ? "left" : a === 360 ? "right" : "center";
      g.textAlign = align; g.font = `${(card ? "bold " + 13 * zf : "bold " + 11 * zf)}px system-ui`; g.fillStyle = card ? "#e6edf3" : "#9fb3c8";
      g.fillText(name, x, T + ph + 11);
      g.font = `${10 * zf}px system-ui`; g.fillStyle = "#6e7b8b"; g.fillText(a + "°", x, T + ph + 23);
      g.font = `${(card ? "bold " + 12 * zf : 11 * zf)}px system-ui`; g.fillStyle = card ? "rgba(230,237,243,.55)" : "rgba(159,179,200,.45)";
      g.fillText(name, x, T + 9);
    }
    g.font = `${11 * zf}px system-ui`; g.strokeStyle = "#232d3a";
    g.fillStyle = "#6e7b8b"; g.textAlign = "right";
    for (let al = 0; al <= 90; al += 15) { const y = P(al, 0)[1]; g.beginPath(); g.moveTo(L, y); g.lineTo(L + pw, y); g.stroke(); g.fillText(al + "°", L - 4, y); }
  } else {
    for (const al of [0, 30, 60]) { g.beginPath(); g.arc(cx, cy, ((90 - al) / 90) * R, 0, 2 * Math.PI); g.stroke(); if (al) { g.textAlign = "left"; g.fillText(al + "°", cx + 3, cy - ((90 - al) / 90) * R + 8); } }
    // Azimuth lines from the centre every 15 degrees, brighter at the 8 compass points, with the degrees written
    // just inside the rim at every 45 degrees (same scheme as the panorama).
    for (let a = 0; a < 360; a += 15) {
      const [x, y] = P(0, a), major = a % 45 === 0, card = a % 90 === 0;
      g.strokeStyle = card ? "#4a5a70" : major ? "#35445a" : "#232d3a";
      g.beginPath(); g.moveTo(cx, cy); g.lineTo(x, y); g.stroke();
    }
    g.font = `bold ${13 * zf}px system-ui`; g.textAlign = "center";
    for (let a = 0; a < 360; a += 45) {
      const s = Math.sin(a * Math.PI / 180), c = Math.cos(a * Math.PI / 180);
      const [x, y] = [cx - (R + 15) * s, cy - (R + 15) * c];
      g.fillStyle = a % 90 === 0 ? "#e6edf3" : "#9fb3c8"; g.font = `${(a % 90 === 0 ? "bold " + 13 * zf : 11 * zf)}px system-ui`; g.fillText(card8[a / 45], x, y);
      g.font = `${10 * zf}px system-ui`; g.fillStyle = "#6e7b8b"; g.fillText(a + "\u00b0", cx - (R - 11) * s, cy - (R - 11) * c);
    }
    g.font = `${11 * zf}px system-ui`; g.fillStyle = "#6e7b8b"; g.fillText("zenith", cx, cy + 10);
  }
  g.font = `${11 * zf}px system-ui`;
  // the app's own minimum altitude (targets below this are flagged)
  const minAlt = cfg.min_altitude_deg || 20;
  g.strokeStyle = "rgba(210,153,34,.7)"; g.setLineDash([4 * zf, 4 * zf]); g.beginPath();
  if (pano) { const y = P(minAlt, 0)[1]; g.moveTo(L, y); g.lineTo(L + pw, y); } else g.arc(cx, cy, ((90 - minAlt) / 90) * R, 0, 2 * Math.PI);
  g.stroke(); g.setLineDash([]);
  // celestial equator + north celestial pole
  if (UI.sv_eq) {
    g.strokeStyle = "rgba(121,192,255,.45)"; g.setLineDash([2 * zf, 4 * zf]); g.beginPath(); let pen = false, prevAz = 0;
    for (let ra = 0; ra <= 360; ra += 2) {
      const [al, az] = svAltAz(ra, 0, now);
      if (al < 0 || (pano && pen && Math.abs(az - prevAz) > 180)) { pen = false; if (al < 0) continue; }
      const [x, y] = P(al, az); pen ? g.lineTo(x, y) : g.moveTo(x, y); pen = true; prevAz = az;
    }
    g.stroke(); g.setLineDash([]);
    const [pa, paz] = svAltAz(0, 90, now); const [px, py] = P(pa, paz);
    g.fillStyle = "#79c0ff"; g.beginPath(); g.arc(px, py, 3 * zf, 0, 2 * Math.PI); g.fill(); g.textAlign = "left"; g.fillText("NCP", px + 6, py);
  }
  // RA / Dec grid (optional): a line every 2 hours of right ascension and every 30 degrees of declination, labelled where
  // each line climbs highest. Parts below the horizon are not drawn, and the panorama breaks a line where it wraps around.
  if (UI.show_grid) {
    g.lineWidth = zf; g.strokeStyle = "rgba(121,192,255,.28)"; g.fillStyle = "rgba(160,205,255,.8)"; g.font = `${10 * zf}px system-ui`;
    const gridLine = (pts, label) => {
      let pen = false, prevAz = 0, top = null; g.beginPath();
      for (const [ra, dec] of pts) {
        const [al, az] = svAltAz(ra, dec, now);
        if (al < 0) { pen = false; continue; }
        if (pano && pen && Math.abs(az - prevAz) > 180) pen = false;
        const [x, y] = P(al, az); pen ? g.lineTo(x, y) : g.moveTo(x, y); pen = true; prevAz = az;
        if (!top || al > top.al) top = { al, x, y };
      }
      g.stroke();
      if (label && top) { g.textAlign = pano && top.x > L + pw - 36 ? "right" : "left"; g.fillText(label, top.x + (g.textAlign === "left" ? 3 : -3), top.y - 7); }
    };
    for (const dec of [-60, -30, 0, 30, 60]) {
      const pts = []; for (let ra = 0; ra <= 360; ra += 2) pts.push([ra, dec]);
      gridLine(pts, (dec > 0 ? "+" : "") + dec + "°");
    }
    for (let ra = 0; ra < 360; ra += 30) {
      const pts = []; for (let dec = -85; dec <= 85; dec += 3) pts.push([ra, dec]);
      gridLine(pts, (ra / 15) + "h");
    }
    g.textAlign = "left";
  }
  // objects
  SV.hits = [];
  const best = new Set(lastTargets.filter((t) => !t.favorite && t.visible).slice(0, 5).map((t) => t.id));
  // Draw one object on the sky view: a different shape for galaxies, nebulae and clusters, with an optional label.
  const dot = (o, kind, col, r, label, lcol) => {
    r *= zf;   // keep the drawn size constant on screen regardless of zoom; r still means "apparent pixels"
    const [x, y] = P(o.alt, o.az); g.fillStyle = col; g.strokeStyle = col; g.beginPath();
    if (kind === "gal") g.ellipse(x, y, r * 1.4, r * 0.8, 0.5, 0, 2 * Math.PI);
    else if (kind === "neb") g.rect(x - r, y - r, 2 * r, 2 * r);
    else if (kind === "clu") { g.arc(x, y, r, 0, 2 * Math.PI); g.fillStyle = "rgba(0,0,0,0)"; }
    else g.arc(x, y, r, 0, 2 * Math.PI);
    g.fill(); g.lineWidth = 1.5 * zf; if (kind === "clu") g.stroke(); g.lineWidth = zf;
    if (label) { g.fillStyle = lcol || col; g.textAlign = "left"; g.fillText(label, x + r + 4 * zf, y); }
    SV.hits.push({ x, y, o });
  };
  // Drawing kind for an object type code (galaxy, nebula, cluster or plain dot).
  const kindOf = (t) => ({ G: "gal", EN: "neb", RN: "neb", SNR: "neb", PN: "neb", OC: "clu", GC: "clu" }[t] || "dot");
  // Fainter/smaller objects earn a label as you zoom in, same idea as "All names" but graduated instead of all-or-nothing;
  // "All names" still wins outright, and zoomed all the way out behaves exactly as before (nothing extra named).
  const nameMagCut = UI.sv_names ? 99 : 4 + (zoom - 1) * 2.5;
  if (UI.show_stars) for (const o of CAT.stars) {
    const [al, az] = svAltAz(o.ra, o.dec, now); if (al < 0) continue;
    dot({ ...o, alt: al, az }, "dot", SV_COLORS.star, Math.max(1.5, 4.2 - o.mag * 0.9), o.mag <= nameMagCut ? o.name : "", "#9aa7b4");
  }
  if (UI.show_dso || favs.size) for (const o of CAT.dso) {
    const fav = favs.has(o.id), isBest = best.has(o.id);
    if (!fav && !(UI.show_dso && o.mag <= UI.max_mag && o.size >= UI.min_size && typeOn(o.dtype))) continue;
    const [al, az] = svAltAz(o.ra, o.dec, now); if (al < 0) continue;
    const oo = { ...o, alt: al, az };
    if (fav) dot(oo, kindOf(o.dtype), "#e3b341", 5, o.name);
    else if (isBest) dot(oo, kindOf(o.dtype), "#58a6ff", 5, o.name);
    else dot(oo, kindOf(o.dtype), SV_COLORS[o.dtype] || "#8b949e", 3, o.mag <= nameMagCut ? o.name : "", "#8b949e");
  }
  // Sun, Moon, planets
  for (const b of SV.solar) {
    const [al, az] = svAltAz(b.ra, b.dec, now); if (al < -1) continue;
    const [x, y] = P(al, az), r = (b.name === "Moon" || b.name === "Sun" ? 8 : 5) * zf;
    g.fillStyle = b.name === "Sun" ? "#f2cc60" : b.name === "Moon" ? "#e6edf3" : "#3fb950"; g.beginPath(); g.arc(x, y, r, 0, 2 * Math.PI); g.fill();
    g.fillStyle = g.fillStyle; g.textAlign = "left"; g.fillText(`${SYMBOLS[b.name] || ""} ${b.name}`, x + r + 4 * zf, y);
    SV.hits.push({ x, y, o: { ...b, alt: al, az } });
  }
  // playlist panels (the Observe tab queue), numbered to match the Atlas map and the Playlist list, so you can
  // see where each one sits over the horizon and scrub the time slider to watch it rise or set.
  if (Array.isArray(queue)) queue.forEach((q, i) => {
    if (!Number.isFinite(q.ra) || !Number.isFinite(q.dec)) return;
    const [al, az] = svAltAz(q.ra, q.dec, now); if (al < 0) return;
    const [x, y] = P(al, az), active = runnerState.running && runnerState.index === i, col = active ? "#f0883e" : "#39c5cf", s = 5 * zf;
    g.strokeStyle = col; g.fillStyle = col; g.lineWidth = 1.5 * zf; g.beginPath(); g.rect(x - s, y - s, 2 * s, 2 * s);
    active ? g.fill() : g.stroke(); g.lineWidth = zf;
    g.textAlign = "left"; g.fillText(`${i + 1}${active ? " ▶" : ""}`, x + s + 2 * zf, y);
    SV.hits.push({ x, y, o: { name: q.name, id: `panel ${i + 1}`, ra: q.ra, dec: q.dec, alt: al, az, type: "queue" } });
  });
  // the telescope
  if (lastStatus && lastStatus.connected && lastStatus.ra != null) {
    const [al, az] = svAltAz(lastStatus.ra, lastStatus.dec, now), [x, y] = P(al, az);
    g.strokeStyle = "#f85149"; g.lineWidth = 2 * zf; g.beginPath(); g.arc(x, y, 9 * zf, 0, 2 * Math.PI); g.moveTo(x - 14 * zf, y); g.lineTo(x + 14 * zf, y); g.moveTo(x, y - 14 * zf); g.lineTo(x, y + 14 * zf); g.stroke(); g.lineWidth = zf;
    g.fillStyle = "#f85149"; g.textAlign = "left"; g.fillText(`Seestar ${al.toFixed(0)}°`, x + 14 * zf, y - 10 * zf);
  }
  // legend + sun/moon summary. Drawn with the plain (un-zoomed, un-panned) transform, so it always stays
  // put in the corner at a constant size instead of growing huge or scrolling off when you zoom or pan.
  const sun = SV.solar.find((b) => b.name === "Sun"), moon = SV.solar.find((b) => b.name === "Moon");
  const sa = sun ? svAltAz(sun.ra, sun.dec, now)[0] : null, ma = moon ? svAltAz(moon.ra, moon.dec, now)[0] : null;
  $("sv-time").textContent = `${now.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}${SV.off ? " (scrubbed)" : ""}` + (sa != null ? ` · Sun ${sa.toFixed(0)}°${sa < -18 ? " (dark)" : sa < 0 ? " (twilight)" : ""}` : "") + (ma != null ? ` · Moon ${ma.toFixed(0)}°` : "");
  g.save(); g.setTransform(dpr, 0, 0, dpr, 0, 0);
  g.textAlign = "left"; g.font = "10px system-ui";
  [["#d29922", "galaxy"], ["#f778ba", "nebula"], ["#79c0ff", "cluster"], ["#e3b341", "favorite"], ["#58a6ff", "best tonight"], ["#39c5cf", "playlist panel"], ["#f85149", "telescope"]].forEach(([c, t], i) => { g.fillStyle = c; g.fillRect(8, 10 + i * 13 - 4, 8, 8); g.fillStyle = "#8b949e"; g.fillText(t, 20, 10 + i * 13); });
  g.restore();
}
// ---------- horizon panel: hand tracing and the photograph-the-horizon scan ----------
let hzScan = null;
// Show how many horizon points are saved.
function hzCount() {
  const n = (UI.horizon || []).length;
  $("hz-count").textContent = n ? `${n} point${n === 1 ? "" : "s"} saved` : "none yet";
}
// Sort and save the horizon points, update the count, redraw and reload the targets.
function hzSave() { UI.horizon.sort((a, b) => a.az - b.az); saveState(["horizon"]); hzCount(); svDraw(); loadTargetsSoon(); }
let _tt = null;
// Reload the target list shortly after (waits for further changes first).
function loadTargetsSoon() { clearTimeout(_tt); _tt = setTimeout(loadTargets, 400); }
let hzAllScans = [];  // all scans, newest first
let hzWhich = "";     // the chosen session: its id, "one:" plus a scan id for a single scan, or "" for the newest session
// The scans of the chosen session, newest first.
function hzChosen() {
  const id = hzWhich || (hzAllScans[0] || {}).session;
  return hzAllScans.filter((s) => (hzWhich.startsWith("one:") ? "one:" + s.scan === id : s.session === id));
}
// "Dec 13, 11:40 AM" from a scan's start time.
const hzWhen = (s) => new Date(s.start * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
// Fill the session list: each session, and under it its separate scans if it has more than one.
function hzFillSessions() {
  const sel = $("hz-session"), ids = [...new Set(hzAllScans.map((s) => s.session))], n = (a) => a.reduce((t, s) => t + s.stops.length, 0);
  const pics = (k) => `${k} picture${k === 1 ? "" : "s"}`, add = (box, v, t) => box.append(new Option(t, v));
  sel.innerHTML = ""; sel.disabled = !ids.length;
  if (!ids.length) add(sel, "", "no scans yet");
  ids.forEach((id, i) => {
    const mine = hzAllScans.filter((s) => s.session === id), first = mine[mine.length - 1];
    if (mine.length === 1) return add(sel, i ? id : "", `${hzWhen(first)} (${pics(n(mine))})`);
    const g = document.createElement("optgroup"); g.label = hzWhen(first); sel.append(g);
    add(g, i ? id : "", `${hzWhen(first)}, all ${mine.length} scans (${pics(n(mine))})`);
    mine.forEach((s) => add(g, "one:" + s.scan, `Only ${hzWhen(s)} (${pics(s.stops.length)})`));
  });
  if (![...sel.options].some((o) => o.value === hzWhich)) hzWhich = "";
  sel.value = hzWhich;
}
async function hzPoll() {
  let r; try { r = await api("/api/horizon/state"); } catch (e) { return; }
  const st = r.state;
  hzAllScans = r.scans || [];
  if (st.error && st.error !== _hzLastError) { logError("horizon scan", st.error); _hzLastError = st.error; }
  const skippedAz = (st.skipped || []).map(s => typeof s === "object" ? `${s.az}° (${s.reason})` : `${s}°`).join(", ");
  $("hz-status").textContent = st.running ? `Scan: ${st.phase} (${st.index + 1} of ${st.total})` : (st.error ? "⚠ Scan stopped: " + st.error : (skippedAz ? `Skipped: ${skippedAz}` : ""));
  $("hz-scan").disabled = st.running; $("hz-stopscan").disabled = !st.running;
  // Build a key from all scans (not just the latest) so thumbnails update when any scan changes
  const list = hzAllScans.map((s) => s.scan + ":" + s.stops.length).join(",");
  if (list !== $("hz-session").dataset.key) { hzFillSessions(); $("hz-session").dataset.key = list; }
  const key = hzWhich + "|" + list, shown = hzChosen();
  if (key !== $("hz-thumbs").dataset.key) {
    $("hz-thumbs").dataset.key = key; $("hz-thumbs").innerHTML = "";
    shown.forEach((sc) => {
      if (shown.length > 1) {
        const lbl = document.createElement("div"); lbl.className = "hz-scan-label"; lbl.textContent = hzWhen(sc);
        $("hz-thumbs").append(lbl);
      }
      hzScan = sc;  // needed by hzOpen
      sc.stops.forEach((p) => {
        const d = document.createElement("div"), marked = (UI.horizon || []).some((q) => Math.abs(q.az - p.az) < 0.6 && (q.src === hzSrc(sc, p) || q.src === p.file));
        const climbed = p.climbed ? ` ↑${p.alt.toFixed(0)}°` : "";
        d.className = marked ? "done" : ""; d.innerHTML = `<img src="/api/horizon/image/${sc.scan}/${p.file}"><span>${p.az.toFixed(0)}°${climbed}</span>`;
        const scanRef = sc;  // capture for closure
        d.onclick = () => { hzScan = scanRef; hzOpen(p); }; $("hz-thumbs").append(d);
      });
    });
  }
}
// The mark that ties a horizon point to the picture it was clicked in.
const hzSrc = (sc, p) => `${sc.scan}/${p.file}`;
// Before the first click in a session: offer to drop the points that were clicked in another session's pictures.
const hzKept = new Set();
function hzDropOthers(sc) {
  const mine = new Set(hzAllScans.filter((s) => s.session === sc.session).map((s) => s.scan));
  const other = (q) => /^\d{8}-\d{6}\//.test(q.src || "") && !mine.has(q.src.split("/")[0]);
  const n = (UI.horizon || []).filter(other).length;
  if (!n || hzKept.has(sc.session)) return;
  if (confirm(`Your horizon has ${n} point${n === 1 ? "" : "s"} from another scan session. Remove them, so the two do not mix?`)) UI.horizon = UI.horizon.filter((q) => !other(q));
  else hzKept.add(sc.session);
}
// Open a horizon scan picture in the viewer; clicking it sets the horizon height at that direction.
function hzOpen(p) {
  const v = $("hz-viewer"), img = $("hz-vimg"), line = $("hz-vline");
  $("hz-vt").textContent = `Facing ${p.az.toFixed(0)}° (camera aimed ${p.alt.toFixed(1)}° above the horizon)`;
  img.src = `/api/horizon/image/${hzScan.scan}/${p.file}`; line.style.display = "none"; v.hidden = false;
  const src = hzSrc(hzScan, p), sc = hzScan;
  img.parentElement.onclick = (e) => {
    hzDropOthers(sc);
    const r = img.getBoundingClientRect(), fy = (e.clientY - r.top) / r.height;
    const alt = Math.max(0, p.alt + (0.5 - fy) * p.fov_h);   // assumes the top of the frame is up
    // Remove any prior mark from THIS frame, then merge: if another picture already has a point
    // at nearly the same azimuth, keep whichever is higher (more blocked)
    UI.horizon = (UI.horizon || []).filter((q) => q.src !== src);
    const nearby = UI.horizon.findIndex((q) => Math.abs(q.az - p.az) < 1.5 && q.src !== src);
    if (nearby >= 0 && UI.horizon[nearby].alt >= alt) {
      // existing point from another scan is already higher (more blocked); keep it, still mark this frame
      UI.horizon.push({ az: p.az, alt: +alt.toFixed(1), src, superseded: true });
    } else {
      if (nearby >= 0) UI.horizon.splice(nearby, 1);  // replace the lower point from the other scan
      UI.horizon.push({ az: p.az, alt: +alt.toFixed(1), src });
    }
    line.style.top = (e.clientY - r.top) + "px"; line.style.display = "block";
    hzSave(); $("hz-vh").textContent = `Saved: ${alt.toFixed(1)}° at ${p.az.toFixed(0)}°. Click again to change it, or close.`; $("hz-thumbs").dataset.key = "";
  };
}
// ---------- paint tool: mark obstructions on the stitched horizon picture, then save them as the horizon ----------
// The stitched picture is flat: left edge = north (azimuth 0), full width = 360 degrees, top = 90 degrees up, same degrees per pixel both ways.
function initHzPaint() {
  const box = $("hz-painter"); document.body.append(box);
  const img = $("hzp-img"), mask = $("hzp-mask"), grid = $("hzp-grid"), stage = $("hzp-stage"), msg = $("hzp-msg");
  const mg = mask.getContext("2d", { willReadFrequently: true });
  let erase = false, down = false, last = null, saveT = null, width = 1800, ready = false, session = "", help = msg.textContent;
  const dpp = () => 360 / img.naturalWidth;  // degrees per pixel
  // Draw the compass and altitude lines over the picture.
  function drawGrid() {
    const W = grid.width, H = grid.height, g = grid.getContext("2d"), d = dpp();
    g.clearRect(0, 0, W, H); g.font = `${Math.round(W / 130)}px sans-serif`; g.lineWidth = Math.max(1, W / 2400);
    for (let az = 0; az < 360; az += 30) {
      const x = az / d; g.strokeStyle = "rgba(255,255,255,.35)"; g.beginPath(); g.moveTo(x, 0); g.lineTo(x, H); g.stroke();
      const nm = { 0: "N", 90: "E", 180: "S", 270: "W" }[az]; g.fillStyle = "#ffe08a"; g.fillText((nm ? nm + " " : "") + az + "°", x + 6, H * 0.97);
    }
    for (let alt = 0; alt <= 90; alt += 10) {
      const y = (90 - alt) / d; g.strokeStyle = alt === 0 ? "rgba(120,200,255,.8)" : "rgba(255,255,255,.3)"; g.beginPath(); g.moveTo(0, y); g.lineTo(W, y); g.stroke();
      g.fillStyle = "#9fd3ff"; g.fillText(alt + "°", 6, y - 6);
    }
  }
  const pos = (e) => { const r = mask.getBoundingClientRect(); return [(e.clientX - r.left) * mask.width / r.width, (e.clientY - r.top) * mask.height / r.height]; };
  // Draw a round-ended stroke between two points (or erase along it).
  function stroke(a, b) {
    mg.globalCompositeOperation = erase ? "destination-out" : "source-over"; mg.strokeStyle = "#ff3030"; mg.fillStyle = "#ff3030";
    mg.lineCap = mg.lineJoin = "round"; mg.lineWidth = +$("hzp-size").value * mask.width / 3600;
    mg.beginPath(); mg.moveTo(a[0], a[1]); mg.lineTo(b[0], b[1]); mg.stroke();
  }
  // Send the painting to the server a moment after the last stroke so it survives a restart.
  function keep() { clearTimeout(saveT); saveT = setTimeout(send, 600); }
  function send() { clearTimeout(saveT); saveT = null; const to = maskUrl(); mask.toBlob((b) => b && fetch(to, { method: "PUT", body: b })); }
  const maskUrl = () => "/api/horizon/mask?session=" + encodeURIComponent(session);
  mask.onpointerdown = (e) => { if (!ready) return; down = true; mask.setPointerCapture(e.pointerId); last = pos(e); stroke(last, last); e.preventDefault(); };
  mask.onpointermove = (e) => { if (!down) return; const p = pos(e); stroke(last, p); last = p; };
  mask.onpointerup = mask.onpointercancel = () => { if (down) { down = false; keep(); } };
  const setZoom = (w) => { width = Math.max(900, Math.min(7200, w)); stage.style.width = width + "px"; };
  const setTool = (er) => { erase = er; $("hzp-paint").classList.toggle("on", !er); $("hzp-erase").classList.toggle("on", er); };
  $("hzp-paint").onclick = () => setTool(false); $("hzp-erase").onclick = () => setTool(true);
  $("hzp-in").onclick = () => setZoom(width * 1.4); $("hzp-out").onclick = () => setZoom(width / 1.4);
  $("hzp-close").onclick = () => { box.hidden = true; };
  $("hzp-clear").onclick = () => { if (confirm("Clear everything you painted?")) { mg.clearRect(0, 0, mask.width, mask.height); keep(); } };
  // Turn the painting into horizon points: in each 2 degree slice of compass, the highest painted point.
  $("hzp-save").onclick = () => {
    if (!ready) return;
    const W = mask.width, H = mask.height, d = dpp(), data = mg.getImageData(0, 0, W, H).data, bin = 2, step = Math.round(bin / d), pts = [];
    for (let az = 0; az < 360; az += bin) {
      const x0 = Math.round(az / d), x1 = Math.min(W, x0 + step); let top = -1;
      for (let y = 0; y < H && top < 0; y++) for (let x = x0; x < x1; x++) if (data[(y * W + x) * 4 + 3] > 40) { top = y; break; }
      pts.push({ az: az + bin / 2, alt: top < 0 ? 0 : Math.max(0, Math.round((90 - top * d) * 10) / 10), src: "paint" });
    }
    const old = (UI.horizon || []).length;
    if (old && !confirm(`This replaces your ${old} saved horizon points with the painted outline. Continue?`)) return;
    UI.horizon = pts; hzSave(); msg.textContent = `Saved ${pts.length} points. The Sky view now shades your painted horizon.`;
  };
  img.onload = () => {
    mask.width = grid.width = img.naturalWidth; mask.height = grid.height = img.naturalHeight; drawGrid(); ready = true;
    stage.style.visibility = ""; msg.textContent = help;
    const mine = session, m = new Image(); m.onload = () => { if (mine !== session) return; mg.clearRect(0, 0, mask.width, mask.height); mg.drawImage(m, 0, 0, mask.width, mask.height); };
    m.src = maskUrl() + "&t=" + Date.now();  // a 404 just leaves it empty
  };
  // Open the painter on the session chosen in the list. Its stitched picture and its painting are its own.
  $("hz-paint").onclick = async () => {
    if (saveT) send();                                   // a last stroke still belongs to the session it was painted on
    const scans = hzChosen(), first = scans[scans.length - 1], mount = ($("mount-mode") || {}).value || "";
    session = hzWhich || (first || {}).session || ""; ready = false; stage.style.visibility = "hidden"; box.hidden = false;
    $("hzp-title").textContent = "Paint the obstructions" + (first ? `: scan of ${hzWhen(first)}` : "");
    setZoom(Math.min(window.innerWidth * 0.9, 2400)); msg.textContent = "Stitching the pictures of this scan. The first time takes some seconds…";
    const mine = session;
    try {
      const r = await fetch(`/api/horizon/pano?session=${encodeURIComponent(session)}&mount=${mount}`, { cache: "no-store" });
      if (!r.ok) throw new Error((await r.json()).error);
      const url = URL.createObjectURL(await r.blob());
      if (mine !== session) return;
      if (img.src.startsWith("blob:")) URL.revokeObjectURL(img.src);
      img.src = url;
    } catch (e) { if (mine === session) msg.textContent = e.message; }
  };
  window.addEventListener("keydown", (e) => { if (e.key === "Escape" && !box.hidden) box.hidden = true; });
}
// ---------- dew heater: On and Off buttons in the Telescope panel ----------
function initDew() {
  const on = $("dew-on"), off = $("dew-off"), msg = $("dew-msg");
  if (!on) return;
  // Show the heater's state (the active button is outlined), or say why it can't be used.
  function show(r) {
    if (!r || !r.ok) { msg.textContent = (r && r.error) ? r.error : "not reachable"; on.disabled = off.disabled = false; msg.title = (r && r.error) || ""; return; }
    if (!r.supported) { msg.textContent = "this scope has no dew heater"; on.disabled = off.disabled = true; return; }
    on.disabled = off.disabled = false;
    on.classList.toggle("active-cam", r.on === true); off.classList.toggle("active-cam", r.on === false);
    msg.textContent = (r.on === true ? "heater is ON" : r.on === false ? "heater is off" : "state unclear") + (r.scope_says_supported === false ? " (scope says it has no heater; try On)" : ""); msg.title = "";
  }
  async function load() { try { show(await api("/api/dew")); } catch (e) { show(null); } }
  async function set(v) {
    msg.textContent = "switching…"; on.disabled = off.disabled = true;
    try { const r = await fetch("/api/dew", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ on: v }) }); show(await r.json()); }
    catch (e) { show(null); }
  }
  on.onclick = () => set(true); off.onclick = () => set(false);
  load(); setInterval(load, 60000);
}
// Set up the Horizon panel: point count, hand tracing, the picture viewer and the scan controls.
function initHorizon() {
  initHzPaint(); initDew(); hzCount(); document.body.append($("hz-viewer"));  // lives outside the panel columns so it can cover the window
  $("hz-vclose").onclick = () => { $("hz-viewer").hidden = true; hzPoll(); };
  $("hz-trace").onclick = () => { if (UI.sv_trace) { UI.sv_trace = false; $("hz-trace").textContent = "Trace by hand on the panorama"; svDraw(); return; } UI.sv_trace = true; $("hz-trace").textContent = "Done tracing"; UI.sv_mode = "pano"; $("sv-dome").classList.remove("on"); $("sv-pano").classList.add("on"); showPanel("skyview-card"); svDraw(); };
  $("hz-undo").onclick = () => { (UI.horizon || []).pop(); hzSave(); };
  $("hz-clear").onclick = () => { if (!(UI.horizon || []).length || confirm("Clear the whole horizon?")) { UI.horizon = []; hzSave(); $("hz-thumbs").dataset.key = ""; } };
  $("hz-session").onchange = () => { hzWhich = $("hz-session").value; hzPoll(); };
  $("hz-scan").onclick = async () => {
    const camEl = $("hz-camera");
    const r = await fetch("/api/horizon/scan", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ step_deg: +$("hz-step").value, alt_deg: +$("hz-alt").value, exposure_s: +$("hz-exp").value, camera: camEl ? camEl.value : "telephoto", new_session: $("hz-new").checked }) });
    const j = await r.json(); if (!j.ok) $("hz-status").textContent = j.error; else { hzWhich = ""; $("hz-new").checked = false; $("hz-thumbs").dataset.key = "x"; hzPoll(); }
  };
  $("hz-stopscan").onclick = () => fetch("/api/horizon/stop", { method: "POST" });
  hzPoll(); setInterval(hzPoll, 2500);

  // ---- Manual aim mode ----
  initManualHorizon();
}

// Apply rotation to the rotate-box so the image fits without clipping.
// For 0°/180° the box is W×H; for 90°/270° the natural image is rotated so
// displayed size is H×W — we translate the box to compensate.
function _applyFrameRotation(deg, natW, natH) {
  const box  = $("hz-manual-rotate-box");
  const wrap = $("hz-manual-frame-wrap");
  if (!box || !wrap) return;
  // Displayed (after rotation) width and height
  const dispW = (deg % 180 === 0) ? natW : natH;
  const dispH = (deg % 180 === 0) ? natH : natW;
  // Scale to fit the card (max 100% of card width)
  const maxW = wrap.parentElement ? wrap.parentElement.clientWidth : 600;
  const scale = Math.min(1, maxW / dispW);
  const showW = dispW * scale, showH = dispH * scale;
  wrap.style.width  = showW + "px";
  wrap.style.height = showH + "px";
  // Transform: rotate then translate so top-left of rotated image lands at (0,0)
  let tx = 0, ty = 0;
  if (deg === 90)  { tx = natH * scale; ty = 0; }
  if (deg === 180) { tx = natW * scale; ty = natH * scale; }
  if (deg === 270) { tx = 0;            ty = natW * scale; }
  box.style.transform = `translate(${tx}px,${ty}px) rotate(${deg}deg) scale(${scale})`;
  box.style.transformOrigin = "0 0";
  // Size the image inside the box to its natural pixel size (scale is on the box)
  const imgEl = $("hz-manual-img");
  if (imgEl) { imgEl.style.width = natW + "px"; imgEl.style.height = natH + "px"; }
  // Size the canvas to match the image
  const cv = $("hz-manual-dots");
  if (cv) { cv.width = natW; cv.height = natH; cv.style.width = natW + "px"; cv.style.height = natH + "px"; }
}

// Draw horizon dots on the manual canvas.
// Uses scope az/alt projection when available (dots follow the picture after a nudge),
// falls back to stored _dispX/_dispY click coords.
// Returns array of resolved {x, y, idx} in canvas coords (used for hit-testing).
function _drawManualDots(natW, natH, rotation) {
  const cv  = $("hz-manual-dots");
  if (!cv || !natW) return [];
  const ctx = cv.getContext("2d");
  ctx.clearRect(0, 0, cv.width, cv.height);
  const pts = UI.horizon || [];
  if (!pts.length) return [];

  // Use frozen frame az/alt (captured at grab time) for projection.
  // Never use live lastStatus — the scope may have moved since the grab.
  const scopeAz  = (_frameAz  != null) ? +_frameAz  : null;
  const scopeAlt = (_frameAlt != null) ? +_frameAlt : null;
  const canProject = (scopeAz != null && scopeAlt != null);

  const cam = ($("hz-manual-camera") || {}).value || "telephoto";
  // Wide FOV: use the user-adjustable input if visible, else placeholder
  const wideFovW = +($("hz-wide-fov") || {value: "58.5"}).value || 58.5;
  const wideFovH = wideFovW * (33.0 / 58.5);  // maintain aspect ratio (measured 58.51°×32.94°)
  const [fovW, fovH] = cam === "wide" ? [wideFovW, wideFovH] : [2.4, 1.35];   // telephoto: user-measured 2.4°×1.35°

  // Un-rotate: displayed (0..1) → canvas (0..1 unrotated)
  function dispToUnrot(dx, dy) {
    switch (rotation) {
      case 0:   return [dx,       dy      ];
      case 90:  return [1 - dy,   dx      ];
      case 180: return [1 - dx,   1 - dy  ];
      case 270: return [dy,       1 - dx  ];
      default:  return [dx,       dy      ];
    }
  }

  // Project a sky direction (az, alt) to a position in the manual horizon camera view, allowing for the camera's rotation.
  function projectAzAlt(az, alt) {
    const cosAlt = Math.cos(scopeAlt * Math.PI / 180) || 0.001;
    const dAz  = ((az - scopeAz + 540) % 360) - 180;
    const dAlt = alt - scopeAlt;
    // On an equatorial mount the camera rotates with the parallactic angle.
    // Rotate the az/alt offset back by -pa to get pixel offsets in the camera frame.
    const mode = ($("mount-mode") || {}).value || "equatorial";
    let screenDx = -(dAz * cosAlt);  // altaz: east=left in camera (inverted)
    let screenDy =  dAlt;            // altaz: up=up in camera
    if (mode === "equatorial" && _frameRa != null) {
      const pa = parallacticAngle(_frameRa, _frameDec, new Date()) * Math.PI / 180;
      const cos_pa = Math.cos(pa), sin_pa = Math.sin(pa);
      // Rotate (screenDx, screenDy) by -pa
      const rx =  screenDx * cos_pa + screenDy * sin_pa;
      const ry = -screenDx * sin_pa + screenDy * cos_pa;
      screenDx = rx; screenDy = ry;
    }
    const fx = 0.5 + screenDx / fovW;
    const fy = 0.5 - screenDy / fovH;
    return [fx * natW, fy * natH];
  }

  // Resolve pixel coords for each point
  const resolved = pts.map((p, idx) => {
    let x, y;
    if (canProject) {
      // Project from real az/alt — dots follow the frame
      [x, y] = projectAzAlt(p.az, p.alt);
    } else if (p._dispX != null) {
      // Fallback: use click coords
      const [ux, uy] = dispToUnrot(p._dispX, p._dispY);
      x = ux * natW; y = uy * natH;
    } else {
      return null;
    }
    const inView = x >= -20 && x <= natW + 20 && y >= -20 && y <= natH + 20;
    return { x, y, idx, inView };
  }).filter(Boolean);

  // Shaded blocked area + line
  if (resolved.length >= 2) {
    const byX = [...resolved].sort((a, b) => a.x - b.x);
    ctx.save();
    ctx.beginPath();
    ctx.moveTo(byX[0].x, natH);
    for (const p of byX) ctx.lineTo(p.x, p.y);
    ctx.lineTo(byX[byX.length - 1].x, natH);
    ctx.closePath();
    ctx.fillStyle = "rgba(248,81,73,0.22)";
    ctx.fill();
    ctx.beginPath();
    ctx.moveTo(byX[0].x, byX[0].y);
    for (const p of byX.slice(1)) ctx.lineTo(p.x, p.y);
    ctx.strokeStyle = "#f85149"; ctx.lineWidth = 2.5; ctx.stroke();
    ctx.restore();
  }

  // Dots
  resolved.forEach(({ x, y, inView }) => {
    if (!inView) return;
    ctx.beginPath(); ctx.arc(x, y, 6, 0, 2 * Math.PI);
    ctx.fillStyle = "#f85149"; ctx.fill();
    ctx.strokeStyle = "#fff"; ctx.lineWidth = 2; ctx.stroke();
  });

  return resolved;  // caller uses for hit-testing
}

// Shared nudge handler — used by both standalone d-pad and overlay d-pad
function _makeNudgeHandler(stepInpId, statusEl, grabFn) {
  return async function(btn) {
    const stepInp = $(stepInpId);
    const step = +(stepInp ? stepInp.value : 3);
    const daz  = parseFloat(btn.dataset.daz)  * step;
    const dalt = parseFloat(btn.dataset.dalt) * step;
    if (statusEl) statusEl.textContent = `Moving ${daz !== 0 ? (daz > 0 ? "east" : "west") : (dalt > 0 ? "up" : "down")} ${step}°…`;
    const r = await post("/api/nudge", { daz, dalt });
    const j = await r.json().catch(() => ({}));
    if (!r.ok || j.ok === false) {
      logError("nudge", j.error || "Move failed");
      if (statusEl) statusEl.textContent = "⚠ " + (j.error || "Move failed");
      return false;
    }
    if (statusEl) statusEl.textContent = "Settling…";
    await new Promise(res => setTimeout(res, 1500));
    await grabFn();
    return true;
  };
}

let _manualRotation = 0;  // hoisted so effectiveRotation() can read it

// Set up manual horizon mode: aim the scope in small steps, take a picture, and mark the skyline in it to add horizon points.
function initManualHorizon() {
  _manualRotation = 0;
  let _nudging = false;

  const camSel  = $("hz-manual-camera");
  const rotSel  = $("hz-rotation");
  const stepInp = $("hz-nudge-step");
  const img     = $("hz-manual-img");
  const wrap    = $("hz-manual-frame-wrap");
  const status  = $("hz-manual-status");

  // Az/alt of the scope at the moment of the last grab — used for dot projection.
  // This must be frozen at grab time, not live, because the scope moves between grabs.
  let _frameAz = null, _frameAlt = null, _frameRa = null, _frameDec = null;

  // ---- continuous live feed (pulls short exposures in a loop instead of one grab per nudge) ----
  let _liveFeedTimer = null, _liveFeedOn = false, _liveSeq = -1;
  // Stop the live feed used by the manual horizon view.
  async function stopLiveFeed(silent) {
    if (!_liveFeedOn) return;
    _liveFeedOn = false;
    if (_liveFeedTimer) { clearInterval(_liveFeedTimer); _liveFeedTimer = null; }
    try { await post("/api/live/stop"); } catch (e) {}
    const b = $("hz-manual-live"); if (b) b.textContent = "▶ Live feed";
    if (!silent) status.textContent = "Live feed stopped";
  }
  // Start live view for the manual horizon picture and refresh it on a timer.
  async function startLiveFeed() {
    const cam = camSel ? camSel.value : "telephoto";
    status.textContent = "Starting live feed…";
    try {
      await post("/api/camera/select", { camera: cam });   // harmless if already that camera
      const r = await post("/api/live/start", { exposure_s: 0.3 });
      const j = await r.json().catch(() => ({}));
      if (!r.ok || j.ok === false) throw new Error(j.error || "Could not start");
    } catch (e) {
      status.textContent = "⚠ " + (e.message || "Live feed failed to start");
      return;
    }
    _liveFeedOn = true; _liveSeq = -1;
    const b = $("hz-manual-live"); if (b) b.textContent = "■ Stop live";
    wrap.hidden = false;
    status.textContent = "Live — pan with the arrows, click the skyline";
    _liveFeedTimer = setInterval(async () => {
      if (!_liveFeedOn) return;
      let st; try { st = await api("/api/live/state"); } catch (e) { return; }
      if (!st || st.error) { status.textContent = "⚠ " + (st && st.error ? st.error : "live feed error"); return; }
      if (st.seq === _liveSeq) return;
      _liveSeq = st.seq;
      const tmpImg = new Image();
      tmpImg.onload = () => {
        img.src = tmpImg.src;
        img.onload = () => {
          _applyFrameRotation(_manualRotation, img.naturalWidth, img.naturalHeight);
          _drawManualDots(img.naturalWidth, img.naturalHeight, _manualRotation);
        };
      };
      tmpImg.src = "/api/live.png?t=" + Date.now();
    }, 400);
  }
  if ($("hz-manual-live")) $("hz-manual-live").onclick = () => (_liveFeedOn ? stopLiveFeed() : startLiveFeed());
  window._stopHorizonLiveFeed = () => stopLiveFeed(true);

  // Take one picture for the manual horizon view (does nothing when the live feed is already running).
  async function grabFrame() {
    if (_liveFeedOn) return true;   // the live feed already keeps the picture current
    status.textContent = "Exposing…";
    const cam = camSel ? camSel.value : "telephoto";
    // Snapshot the scope pointing NOW (before the exposure, close enough)
    if (lastStatus && lastStatus.az != null) {
      _frameAz  = lastStatus.az;
      _frameAlt = lastStatus.alt;
      _frameRa  = lastStatus.ra;
      _frameDec = lastStatus.dec;
    }
    // Try a fresh single exposure via /api/grab; fall back to cached preview
    let url;
    try {
      const gr = await post("/api/grab", { cam, exposure_s: 0.05 });
      if (gr.ok) {
        // Server returned PNG bytes — use blob URL
        const blob = await gr.blob();
        url = URL.createObjectURL(blob);
      } else {
        url = `/api/preview.png?r=${Date.now()}&cam=${cam}`;
      }
    } catch (_) {
      url = `/api/preview.png?r=${Date.now()}&cam=${cam}`;
    }
    return new Promise((resolve) => {
      const tmpImg = new Image();
      tmpImg.onload = () => {
        // Revoke old blob URL if any
        if (img._blobUrl) { URL.revokeObjectURL(img._blobUrl); img._blobUrl = null; }
        if (url.startsWith("blob:")) img._blobUrl = url;
        img.src = tmpImg.src;
        img.onload = () => {
          wrap.hidden = false;
          _applyFrameRotation(_manualRotation, img.naturalWidth, img.naturalHeight);
          _drawManualDots(img.naturalWidth, img.naturalHeight, _manualRotation);
          status.textContent = "Click the skyline — or use the arrows";
          resolve(true);
        };
      };
      tmpImg.onerror = () => {
        // /api/grab returned JSON error — try preview fallback
        if (!url.startsWith("blob:")) {
          status.textContent = "No frame yet — take a capture first or try again";
        } else {
          status.textContent = "Grab failed — scope busy?";
        }
        resolve(false);
      };
      tmpImg.src = url;
    });
  }

  if (rotSel) rotSel.onchange = () => {
    _manualRotation = +rotSel.value;
    if (img.naturalWidth) {
      _applyFrameRotation(_manualRotation, img.naturalWidth, img.naturalHeight);
      _drawManualDots(img.naturalWidth, img.naturalHeight, _manualRotation);
    }
  };

  // Auto-set rotation to 270 when wide camera is selected (confirmed correct on this mount)
  if (camSel) camSel.onchange = () => {
    if (camSel.value === "wide" && rotSel) {
      rotSel.value = "270";
      _manualRotation = 270;
    } else if (camSel.value === "telephoto" && rotSel && +rotSel.value === 270) {
      rotSel.value = "0";
      _manualRotation = 0;
    }
  };

  if ($("hz-manual-grab")) $("hz-manual-grab").onclick = grabFrame;

  // D-pad — both standalone buttons and overlay buttons share the same handler.
  // btn.dataset.daz / btn.dataset.dalt are the SCREEN directions (+1 = right/up on screen).
  // Camera is physically inverted at rotation 0: screen-up = scope-down, screen-right = scope-west.
  // At other rotations we also need to rotate the screen vector back to sky axes.
  // Combined mapping: (screenDaz, screenDalt) → (skyDaz, skyDalt)
  //   rot 0:   camera inverted        → negate both
  //   rot 90:  90° CW on top of invert → screen-right=sky-up, screen-up=sky-east
  //   rot 180: 180° on top of invert  → no extra flip (double-negates)
  //   rot 270: 270° CW on top of invert → screen-right=sky-down, screen-up=sky-west
  function _screenToSkyNudge(screenDaz, screenDalt, rot) {
    const mode = ($("mount-mode") || {}).value || "equatorial";
    if (mode === "equatorial" && lastStatus && lastStatus.ra != null) {
      // In equatorial mode the camera is rotated by the parallactic angle.
      // Screen axes → camera axes (undo inversion) → rotate by pa → sky az/alt.
      // Undo physical camera inversion first (rot=0 → both axes negated)
      let cx, cy;
      switch (rot) {
        case 0:   cx = -screenDaz; cy = -screenDalt; break;
        case 90:  cx =  screenDalt; cy =  screenDaz;  break;
        case 180: cx =  screenDaz; cy =  screenDalt;  break;
        case 270: cx = -screenDalt; cy = -screenDaz;  break;
        default:  cx = -screenDaz; cy = -screenDalt;
      }
      // Rotate camera offset by parallactic angle to get altaz offset
      const pa  = parallacticAngle(lastStatus.ra, lastStatus.dec, new Date()) * Math.PI / 180;
      const cos_pa = Math.cos(pa), sin_pa = Math.sin(pa);
      const daz  = cx * cos_pa - cy * sin_pa;
      const dalt = cx * sin_pa + cy * cos_pa;
      return { daz, dalt };
    }
    // Alt-az mode: original mapping
    switch (rot) {
      case 0:   return { daz: -screenDaz, dalt: -screenDalt };
      case 90:  return { daz:  screenDalt, dalt:  screenDaz  };
      case 180: return { daz:  screenDaz, dalt:  screenDalt  };
      case 270: return { daz: -screenDalt, dalt: -screenDaz  };
      default:  return { daz: -screenDaz, dalt: -screenDalt };
    }
  }

  document.querySelectorAll(".hz-dpad").forEach(btn => {
    btn.onclick = async () => {
      if (_nudging) return;
      _nudging = true;
      const step = +(stepInp ? stepInp.value : 3);
      const screenDaz  = parseFloat(btn.dataset.daz)  * step;
      const screenDalt = parseFloat(btn.dataset.dalt) * step;
      const { daz, dalt } = _screenToSkyNudge(screenDaz, screenDalt, _manualRotation);
      const dir = screenDalt > 0 ? "up" : screenDalt < 0 ? "down" : screenDaz > 0 ? "right" : "left";
      status.textContent = `Moving ${dir} ${step}°…`;
      const r = await post("/api/nudge", { daz, dalt });
      const j = await r.json().catch(() => ({}));
      if (!r.ok || j.ok === false) {
        logError("nudge", j.error || "Move failed");
        status.textContent = "⚠ " + (j.error || "Move failed");
      } else {
        if (_liveFeedOn) { status.textContent = "Settling…"; setTimeout(() => { status.textContent = "Live — pan with the arrows, click the skyline"; }, 1200); _nudging = false; return; }
        status.textContent = "Settling…";
        setTimeout(async () => { await grabFrame(); _nudging = false; }, 1500);
        return;
      }
      _nudging = false;
    };
  });

  // Click on frame → record horizon point.
  // The canvas sits in the unrotated image coordinate space (rotation is on the box, not the canvas).
  // So we need to map the click (relative to the displayed wrap) back to unrotated image pixels.
  if (wrap) wrap.onclick = async (e) => {
    // Ignore clicks on the overlay d-pad buttons
    if (e.target.classList.contains("hz-dpad")) return;
    if (!img.naturalWidth) return;

    const wrapRect = wrap.getBoundingClientRect();
    // Click position relative to wrap (displayed, post-rotation)
    const dispX = e.clientX - wrapRect.left;
    const dispY = e.clientY - wrapRect.top;
    const dispW = wrapRect.width;
    const dispH = wrapRect.height;

    // Store normalised display coords (0..1) for dot rendering
    const _dispX = dispX / dispW;
    const _dispY = dispY / dispH;
    const natW = img.naturalWidth, natH = img.naturalHeight;

    // Compute az/alt client-side from the frozen frame pointing.
    // This avoids a server round-trip (which could stall if the solver is busy)
    // and ensures the click uses the same frame reference as the dot projection.
    if (_liveFeedOn && lastStatus && lastStatus.az != null) {   // live frame: use the scope's current pointing, not a frozen one
      _frameAz = lastStatus.az; _frameAlt = lastStatus.alt; _frameRa = lastStatus.ra; _frameDec = lastStatus.dec;
    }
    if (_frameAz == null || _frameAlt == null) {
      status.textContent = "⚠ Grab a frame first — scope pointing unknown";
      return;
    }

    // Displayed (rotated) click → sky offsets.
    // _dispX/Y are 0..1 in displayed space; centre = 0.5.
    // Camera is physically inverted (mount upside-down at rot=0), so we flip.
    const cam = (camSel || {}).value || "telephoto";
    const wideFovW = +($("hz-wide-fov") || {value: "58.5"}).value || 58.5;
    const wideFovH = wideFovW * (33.0 / 58.5);
    const [fovW, fovH] = cam === "wide" ? [wideFovW, wideFovH] : [2.4, 1.35];   // telephoto: user-measured 2.4°×1.35°

    // Map display coords → unrotated canvas-space offset from centre (-0.5..0.5)
    let ux, uy;   // unrotated, in image space (right=+x, up=+y)
    switch (_manualRotation) {
      case 0:   ux = _dispX - 0.5;   uy = 0.5 - _dispY;  break;
      case 90:  ux = 0.5 - _dispY;   uy = 0.5 - _dispX;  break;
      case 180: ux = 0.5 - _dispX;   uy = _dispY - 0.5;  break;
      case 270: ux = _dispY - 0.5;   uy = _dispX - 0.5;  break;
      default:  ux = _dispX - 0.5;   uy = 0.5 - _dispY;
    }
    // Camera inversion: physical mount has camera upside-down at rot=0
    ux = -ux;  uy = -uy;

    // ux/uy are in fraction-of-FOV units; convert to az/alt offsets.
    // On equatorial mount, rotate by parallactic angle first.
    let screenDx = ux, screenDy = uy;
    const mode = ($("mount-mode") || {}).value || "equatorial";
    if (mode === "equatorial" && _frameRa != null) {
      const pa = parallacticAngle(_frameRa, _frameDec, new Date()) * Math.PI / 180;
      const cos_pa = Math.cos(pa), sin_pa = Math.sin(pa);
      // Rotate camera offsets by +pa to get alt-az offsets
      screenDx = ux * cos_pa - uy * sin_pa;
      screenDy = ux * sin_pa + uy * cos_pa;
    }
    const cosAlt = Math.cos(_frameAlt * Math.PI / 180) || 0.001;
    const pointAz  = ((_frameAz - screenDx * fovW / cosAlt) + 360) % 360;
    const pointAlt = _frameAlt + screenDy * fovH;

    if (!UI.horizon) UI.horizon = [];
    UI.horizon.push({ az: +pointAz.toFixed(2), alt: +pointAlt.toFixed(2), _dispX, _dispY });
    hzSave();
    _drawManualDots(natW, natH, _manualRotation);
    status.textContent = `✓ az ${pointAz.toFixed(1)}°  alt ${pointAlt.toFixed(1)}°`;
    hzCount();
  };

  // Right-click on frame → remove nearest dot
  if (wrap) wrap.oncontextmenu = (e) => {
    if (e.target.classList.contains("hz-dpad")) return;
    if (!img.naturalWidth || !(UI.horizon && UI.horizon.length)) return;
    e.preventDefault();

    const natW = img.naturalWidth, natH = img.naturalHeight;
    // Resolve current canvas coords for all dots
    const resolved = _drawManualDots(natW, natH, _manualRotation);

    // Click in wrap (displayed) space → scale to canvas (natW × natH) space
    const wrapRect = wrap.getBoundingClientRect();
    const dispX = e.clientX - wrapRect.left;
    const dispY = e.clientY - wrapRect.top;
    const dispW = wrapRect.width;
    const dispH = wrapRect.height;

    // Map to canvas pixels (un-rotate same way _drawManualDots does)
    function dispToCanvas(dx, dy, rot) {
      switch (rot) {
        case 0:   return [dx / dispW * natW,         dy / dispH * natH        ];
        case 90:  return [(1 - dy / dispH) * natW,   dx / dispW * natH        ];
        case 180: return [(1 - dx / dispW) * natW,   (1 - dy / dispH) * natH  ];
        case 270: return [dy / dispH * natW,          (1 - dx / dispW) * natH  ];
        default:  return [dx / dispW * natW,         dy / dispH * natH        ];
      }
    }
    const [cx, cy] = dispToCanvas(dispX, dispY, _manualRotation);

    // Find nearest dot within 24px
    let best = -1, bestDist = 24 * 24;
    resolved.forEach(({ x, y, idx }) => {
      const d2 = (x - cx) ** 2 + (y - cy) ** 2;
      if (d2 < bestDist) { bestDist = d2; best = idx; }
    });
    if (best >= 0) {
      UI.horizon.splice(best, 1);
      hzSave();
      _drawManualDots(natW, natH, _manualRotation);
      hzCount();
      status.textContent = "Dot removed.";
    }
  };
} // end initManualHorizon

// Reload the sky view data and redraw.
function svLoop() { svLoadData().then(svDraw).catch(() => {}); }
// Redraw the sky view every second, unless the window is hidden.
const svTick = () => { if (!document.hidden) svDraw(); };
// Set up the Sky View tab: dome/panorama switch, name and equator options, time slider, mouse hover, tracing the horizon and moving horizon points.
function initSkyView() {
  const cv = $("sv-canvas");
  // Update the sky view buttons and check boxes from the saved settings.
  const sync = () => { $("sv-dome").classList.toggle("on", UI.sv_mode !== "pano"); $("sv-pano").classList.toggle("on", UI.sv_mode === "pano"); $("sv-eq").checked = UI.sv_eq; $("sv-grid").checked = UI.show_grid; $("sv-names").checked = UI.sv_names; };
  sync();
  $("sv-dome").onclick = () => { UI.sv_mode = "dome"; UI.sv_trace = false; $("hz-trace").textContent = "Trace by hand on the panorama"; sync(); svDraw(); saveState(["sv_mode"]); };
  $("sv-pano").onclick = () => { UI.sv_mode = "pano"; sync(); svDraw(); saveState(["sv_mode"]); };
  $("sv-eq").onchange = () => { UI.sv_eq = $("sv-eq").checked; svDraw(); saveState(["sv_eq"]); };
  // The sky view grid box and the map "Grid" box are one setting, so they always match.
  $("sv-grid").onchange = () => { UI.show_grid = $("sv-grid").checked; $("f-grid").checked = UI.show_grid; applyGrid(); svDraw(); saveState(["show_grid"]); };
  $("sv-names").onchange = () => { UI.sv_names = $("sv-names").checked; svDraw(); saveState(["sv_names"]); };
  // Mouse position in the same logical (pre-zoom) coordinate space that everything is drawn in, undoing the
  // current scroll-zoom and drag-pan so hit-testing and horizon tracing still land on the right spot.
  const toLogical = (e) => { const r = cv.getBoundingClientRect(); return { x: (e.clientX - r.left - (SV.panX || 0)) / (SV.zoom || 1), y: (e.clientY - r.top - (SV.panY || 0)) / (SV.zoom || 1) }; };
  // Closest drawn object to the mouse (within 12 logical px), or null.
  const near = (e) => { const { x, y } = toLogical(e); let b = null, d = 12; for (const h of SV.hits) { const k = Math.hypot(h.x - x, h.y - y); if (k < d) { d = k; b = h; } } return b; };
  cv.onmousemove = (e) => {
    const h = near(e); cv.style.cursor = h ? "pointer" : "default";
    $("sv-tip").textContent = h ? `${h.o.name}${h.o.id && h.o.id !== h.o.name ? " (" + h.o.id + ")" : ""}: altitude ${h.o.alt.toFixed(0)}°, azimuth ${h.o.az.toFixed(0)}°${h.o.mag != null ? ", mag " + h.o.mag : ""}` : "Hover an object for its name, click it to select, scroll to zoom, drag to pan. Tonight's sky from your location, no internet needed.";
  };
  // ---- tracing the horizon by hand (panorama only) ----
  let drag = null;
  // Panorama drawing area: margins and the width and height of the plot.
  const geo = () => { const W = cv.parentElement.clientWidth, H = cv.parentElement.clientHeight, L = 38, T = 12, pw = W - L - 12, ph = H - T - 28; return { L, T, pw, ph }; };
  // Mouse position to azimuth and altitude on the panorama.
  const toAzAlt = (e) => { const { x, y } = toLogical(e), q = geo(); return { az: Math.max(0, Math.min(359.9, ((x - q.L) / q.pw) * 360)), alt: Math.max(0, Math.min(89, (1 - (y - q.T) / q.ph) * 90)) }; };
  // Index of the horizon point nearest the mouse (within 10 logical px), or -1.
  const nearPoint = (e) => { const { x, y } = toLogical(e), q = geo(); let b = -1, d = 10; (UI.horizon || []).forEach((p, i) => { const k = Math.hypot(q.L + (p.az / 360) * q.pw - x, q.T + q.ph * (1 - p.alt / 90) - y); if (k < d) { d = k; b = i; } }); return b; };
  // True while hand-tracing the horizon on the panorama.
  const tracing = () => UI.sv_trace && UI.sv_mode === "pano";
  // ---- scroll to zoom, drag to pan (off while tracing, which already uses the drag gesture) ----
  let viewDrag = null, suppressClick = false;
  cv.onwheel = (e) => {
    e.preventDefault();
    const r = cv.getBoundingClientRect(), mx = e.clientX - r.left, my = e.clientY - r.top;
    const z0 = SV.zoom || 1, lx = (mx - (SV.panX || 0)) / z0, ly = (my - (SV.panY || 0)) / z0;   // scene point under the cursor
    const z1 = Math.max(1, Math.min(8, z0 * (e.deltaY < 0 ? 1.2 : 1 / 1.2)));
    SV.panX = (SV.panX || 0) + lx * (z0 - z1); SV.panY = (SV.panY || 0) + ly * (z0 - z1); SV.zoom = z1;
    if (z1 === 1) { SV.panX = 0; SV.panY = 0; }   // back at 1x, snap fully to the plain view
    svDraw();
  };
  cv.onmousedown = (e) => {
    if (tracing()) {
      if (e.button !== 0) return;
      let i = nearPoint(e);
      if (i < 0) { const p = toAzAlt(e); UI.horizon = [...(UI.horizon || []), { az: +p.az.toFixed(1), alt: +p.alt.toFixed(1) }]; i = UI.horizon.length - 1; }
      drag = i; svDraw(); return;
    }
    if (e.button !== 0 || (SV.zoom || 1) <= 1) return;   // nothing to pan around at the default zoom
    viewDrag = { x: e.clientX, y: e.clientY, panX0: SV.panX || 0, panY0: SV.panY || 0, moved: false };
    cv.style.cursor = "grabbing";
  };
  cv.onmouseup = () => {
    if (drag != null) { drag = null; UI.horizon.sort((a, b) => a.az - b.az); saveState(["horizon"]); hzCount(); svDraw(); loadTargetsSoon(); }
    if (viewDrag) { suppressClick = viewDrag.moved; viewDrag = null; cv.style.cursor = "default"; }
  };
  cv.oncontextmenu = (e) => { if (!tracing()) return; e.preventDefault(); const i = nearPoint(e); if (i >= 0) { UI.horizon.splice(i, 1); saveState(["horizon"]); hzCount(); svDraw(); loadTargetsSoon(); } };
  const baseMove = cv.onmousemove;
  cv.onmousemove = (e) => {
    if (drag != null && tracing()) { const p = toAzAlt(e); UI.horizon[drag] = { az: +p.az.toFixed(1), alt: +p.alt.toFixed(1) }; svDraw(); return; }
    if (viewDrag) {
      const dx = e.clientX - viewDrag.x, dy = e.clientY - viewDrag.y;
      if (Math.abs(dx) > 2 || Math.abs(dy) > 2) viewDrag.moved = true;
      SV.panX = viewDrag.panX0 + dx; SV.panY = viewDrag.panY0 + dy; svDraw(); return;
    }
    baseMove(e); if (tracing()) cv.style.cursor = "crosshair"; else if ((SV.zoom || 1) > 1) cv.style.cursor = "grab";
  };
  cv.onclick = (e) => { if (tracing() || suppressClick) { suppressClick = false; return; } const h = near(e); if (h) showObject(h.o); };
  $("sv-zoom-reset").onclick = () => { SV.zoom = 1; SV.panX = 0; SV.panY = 0; svDraw(); };
  new ResizeObserver(svDraw).observe(cv.parentElement);
  // Set the sky view's time offset in hours and redraw.
  const setOff = (h) => {
    SV.off = h; $("sv-slider").value = h;
    $("sv-off").textContent = h ? `${h > 0 ? "+" : "-"}${Math.floor(Math.abs(h))} h ${Math.round((Math.abs(h) % 1) * 60)} min` : "now";
    svDraw();
  };
  $("sv-slider").oninput = () => setOff(+$("sv-slider").value);
  $("sv-now").onclick = () => setOff(0);
  svLoop(); setInterval(svLoop, 30000); setInterval(svTick, 1000);  // data every 30 s, redraw every second so it drifts smoothly
}

// ---------- panel layout: grid snapping, no overlap, tabs, locked groups, scales with the window ----------
// The window is divided into COLS x ROWS grid cells whose pixel size follows the window, so the whole layout
// scales when you resize. Every panel lives in a "slot" of whole cells and always stays inside the window.
// A slot can hold several panels as tabs. Locked slots (a group) move as one block.
const COLS = 60, ROWS = 40, MIN_W = 8, MIN_H = 4, MIN_PX_W = 1100, MIN_PX_H = 620;  // below MIN_PX the window scrolls
const PANELS = ["preview-card", "focus-card", "status-card", "weather-card", "sky-card", "obj-card", "targets-card", "queue-card", "calib-card", "log-card", "skyview-card", "horizon-card", "frames-card", "browse-card"];
const TITLES = { "preview-card": "Exposure", "focus-card": "Focus", "status-card": "Telescope", "weather-card": "Weather", "sky-card": "Sky map", "obj-card": "Object", "targets-card": "Targets", "queue-card": "Playlist", "calib-card": "Calibration", "log-card": "Log", "skyview-card": "Sky view", "horizon-card": "Horizon", "frames-card": "Frames", "browse-card": "Browse" };
const mainEl = document.querySelector("main");
const CARDS = Object.fromEntries(PANELS.map((id) => [id, document.getElementById(id)]));  // panels stay reachable while detached
const card = (id) => CARDS[id];
let SL = [], groupSeq = 1, layoutTimer = null, stageW = 0, stageH = 0;
// Pixel width of one layout column and height of one layout row.
const cw = () => stageW / COLS, chh = () => stageH / ROWS;
// Find a panel slot by id.
const byId = (id) => SL.find((s) => s.id === id);
// All slots locked together with this one (or just this one).
const groupOf = (s) => (s.group ? SL.filter((o) => o.group === s.group) : [s]);
// True if two slots overlap.
const overlap = (a, b) => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;
// True if a slot lies fully inside the layout grid.
const inside = (s) => s.x >= 0 && s.y >= 0 && s.x + s.w <= COLS && s.y + s.h <= ROWS;
// True if two slots touch along an edge.
const touching = (a, b) => {
  const ox = Math.min(a.x + a.w, b.x + b.w) - Math.max(a.x, b.x), oy = Math.min(a.y + a.h, b.y + b.h) - Math.max(a.y, b.y);
  return ((a.x + a.w === b.x || b.x + b.w === a.x) && oy > 0) || ((a.y + a.h === b.y || b.y + b.h === a.y) && ox > 0);
};
// Remember every slot's position and size, to put them back after a failed move.
const snapshot = () => SL.map((s) => ({ s, x: s.x, y: s.y, w: s.w, h: s.h }));
// Put slots back to a saved snapshot.
const restore = (snap) => snap.forEach((r) => Object.assign(r.s, { x: r.x, y: r.y, w: r.w, h: r.h }));
// True if the visible slots all fit in the grid and none overlap.
const valid = () => { const v = SL.filter((s) => s.visible); return v.every(inside) && v.every((a, i) => v.every((b, j) => j <= i || !overlap(a, b))); };

// The built-in panel layout: which cards share a tabbed slot and where each slot sits on the grid.
function defaultLayout() {
  const L = 14, R = 13, M = COLS - L - R, top = 23, obj = 6;
  // Focus, Telescope and Weather share one tabbed slot under the exposure; Targets and Playlist stack on the right.
  return [
    { tabs: ["preview-card"], active: "preview-card", x: 0, y: 0, w: L, h: top, group: 0 },
    { tabs: ["focus-card", "status-card", "weather-card"], active: "focus-card", x: 0, y: top, w: L, h: ROWS - top, group: 0 },
    { tabs: ["sky-card", "skyview-card", "horizon-card", "browse-card"], active: "sky-card", x: L, y: 0, w: M, h: ROWS - obj, group: 0 },
    { tabs: ["obj-card"], active: "obj-card", x: L, y: ROWS - obj, w: M, h: obj, group: 0 },
    { tabs: ["targets-card"], active: "targets-card", x: L + M, y: 0, w: R, h: 23, group: 0 },
    { tabs: ["queue-card", "calib-card", "frames-card", "log-card"], active: "queue-card", x: L + M, y: 23, w: R, h: ROWS - 23, group: 0 },
  ];
}

// Push everything overlapping the fixed slots out of the way: dir +1 = down, -1 = up. Cascades. Checked with valid() afterwards.
function push(fixedIds, dir) {
  const fixed = new Set(fixedIds), queue = [...fixedIds];
  for (let guard = 0; queue.length && guard < 3000; guard++) {
    const m = byId(queue.shift()); if (!m || !m.visible) continue;
    for (const o of SL) {
      if (o === m || !o.visible || fixed.has(o.id) || !overlap(m, o)) continue;
      const mates = groupOf(o), safe = mates.every((x) => !fixed.has(x.id)), dy = (dir > 0 ? m.y + m.h : m.y - o.h) - o.y;
      if (mates.length === 1) {  // a lone panel that would leave the window gets squeezed instead (down to the minimum size)
        const ny = dir > 0 ? m.y + m.h : m.y - o.h;
        if (dir > 0 && ny + o.h > ROWS && ROWS - ny >= MIN_H) { o.y = ny; o.h = ROWS - ny; queue.push(o.id); continue; }
        if (dir < 0 && ny < 0 && o.y < m.y && m.y - o.y >= MIN_H) { o.h = m.y - o.y; queue.push(o.id); continue; }
      }
      for (const x of safe ? mates : [o]) { x.y += dy; queue.push(x.id); }
    }
  }
}
// Make the layout legal after `mv` slots were placed. Tries: push the others in the preferred direction (from where
// you dropped), the other direction, then swapping places with the one you landed on. Reverts if nothing fits.
function settle(mv, base, pref) {
  const ids = mv.map((m) => m.id), placed = snapshot();
  if (valid()) return true;
  for (const dir of [pref, -pref]) { restore(placed); push(ids, dir); if (valid()) return true; }
  if (mv.length === 1 && !mv[0].group) {
    restore(placed);
    const m = mv[0], hit = SL.filter((o) => o !== m && o.visible && overlap(m, o)).sort((a, b) => ov(m, b) - ov(m, a))[0], b0 = base.find((r) => r.s === m);
    if (hit && !hit.group) {
      const mx = hit.x, my = hit.y; hit.x = Math.min(b0.x, COLS - hit.w); hit.y = Math.min(b0.y, ROWS - hit.h);
      m.x = Math.min(mx, COLS - m.w); m.y = Math.min(my, ROWS - m.h);
      if (valid()) return true; push([m.id], 1); if (valid()) return true;
    }
  }
  restore(base); return false;  // no room: snap back to where it was
}
// Overlap area of two slots in grid cells.
const ov = (a, b) => Math.max(0, Math.min(a.x + a.w, b.x + b.w) - Math.max(a.x, b.x)) * Math.max(0, Math.min(a.y + a.h, b.y + b.h) - Math.max(a.y, b.y));
function prefDir(m) {  // you dropped on the upper part of something: it goes down; on the lower part: it goes up
  const hit = SL.filter((o) => o !== m && o.visible && overlap(m, o)).sort((a, b) => ov(m, b) - ov(m, a))[0];
  return !hit || m.y + m.h / 2 <= hit.y + hit.h / 2 ? 1 : -1;
}
function findSpot(s) {  // nearest free place for s (shrinks it if the window is crowded)
  for (let k = 0; k < 4; k++) {
    const best = [];
    for (let y = 0; y <= ROWS - s.h; y++) for (let x = 0; x <= COLS - s.w; x++) {
      const t = { x, y, w: s.w, h: s.h };
      if (!SL.some((o) => o !== s && o.visible && overlap(t, o))) best.push([Math.abs(x - s.x) + Math.abs(y - s.y), x, y]);
    }
    if (best.length) { best.sort((a, b) => a[0] - b[0]); s.x = best[0][1]; s.y = best[0][2]; return true; }
    s.w = Math.max(MIN_W, Math.floor(s.w * 0.7)); s.h = Math.max(MIN_H, Math.floor(s.h * 0.7));
  }
  return false;
}

// Measure the stage (the panel area) in pixels.
function measure() {
  stageW = Math.max(mainEl.clientWidth, MIN_PX_W); stageH = Math.max(mainEl.clientHeight, MIN_PX_H);
}
// Place every panel slot on the page from its grid position and size.
function render(notify = true) {
  measure();
  for (const s of SL) {
    s.el.hidden = !s.visible;
    Object.assign(s.el.style, { left: s.x * cw() + "px", top: s.y * chh() + "px", width: s.w * cw() + "px", height: s.h * chh() + "px" });
    s.el.style.setProperty("--grp", s.group ? `hsl(${(s.group * 67) % 360} 70% 55%)` : "transparent");
    s.el.classList.toggle("grouped", !!s.group);
    renderBar(s);
  }
  if (notify) setTimeout(() => window.dispatchEvent(new Event("resize")), 60);  // let the sky map refit
}
// Show or hide slots depending on whether any of their cards is visible, and keep each slot's active tab valid.
function updateVisibility() {
  for (const s of SL) {
    const vis = s.tabs.filter((id) => !card(id).hidden);
    const was = s.visible; s.visible = vis.length > 0;
    if (s.visible && !vis.includes(s.active)) s.active = vis[0];
    s.tabs.forEach((id) => card(id).classList.toggle("tab-off", id !== s.active));
    if (s.visible && !was && SL.some((o) => o !== s && o.visible && overlap(s, o))) findSpot(s);
  }
  render();
}
// Bring a card to the front by making its tab active (works from anywhere in the app).
function showPanel(id) {
  const s = SL.find((o) => o.tabs.includes(id)); if (!s) return;
  s.active = id; updateVisibility(); saveLayout();
}
// Draw a slot's tab bar: drag handle, one tab per visible card and the lock button.
function renderBar(s) {
  const bar = s.bar; bar.innerHTML = "";
  const grip = document.createElement("span"); grip.className = "drag"; grip.textContent = "⠿"; bar.append(grip);
  s.tabs.filter((id) => !card(id).hidden).forEach((id) => {
    const b = document.createElement("button"); b.className = "tab" + (id === s.active ? " on" : ""); b.textContent = TITLES[id];
    b.onclick = () => { s.active = id; updateVisibility(); saveLayout(); };
    bar.append(b);
  });
  const sp = document.createElement("span"); sp.className = "sp"; bar.append(sp);
  if (s.tabs.length > 1) { const d = document.createElement("button"); d.textContent = "⇱"; d.title = "Move the open tab out into its own panel"; d.onclick = () => detach(s); bar.append(d); }
  const l = document.createElement("button"); l.textContent = s.group ? "🔒" : "🔓";
  l.title = s.group ? "Unlock: stop moving with the panels it is locked to" : "Lock to the panels it touches edge to edge, so they move together";
  l.onclick = () => toggleLock(s); bar.append(l);
}
// Lock a slot to its neighbours so they move together, or unlock it.
function toggleLock(s) {
  if (s.group) {
    const g = s.group; s.group = 0;
    const rest = SL.filter((o) => o.group === g); if (rest.length === 1) rest[0].group = 0;
  } else {
    const nb = SL.filter((o) => o !== s && o.visible && touching(s, o));
    if (!nb.length) { alert("Put this panel edge to edge against another panel first, then lock."); return; }
    const g = nb.find((o) => o.group)?.group || groupSeq++;
    [s, ...nb].forEach((o) => { if (o.group && o.group !== g) SL.filter((x) => x.group === o.group).forEach((x) => (x.group = g)); o.group = g; });
  }
  render(false); saveLayout();
}
function mergeInto(t, s) {  // s becomes extra tabs of t
  if (s.group) { const g = s.group; s.group = 0; const rest = SL.filter((o) => o.group === g); if (rest.length === 1) rest[0].group = 0; }
  s.tabs.forEach((id) => t.inn.append(card(id)));
  t.tabs.push(...s.tabs); t.active = s.active;
  SL.splice(SL.indexOf(s), 1); s.el.remove();
  updateVisibility(); saveLayout();
}
function detach(s) {  // pop the open tab out: the panel it came from gives up half its room
  const id = s.active; if (s.tabs.length < 2) return;
  s.tabs.splice(s.tabs.indexOf(id), 1); s.active = s.tabs[0];
  const wide = s.w * cw() >= s.h * chh();   // split along the longer side
  let n;
  if (wide && s.w >= 2 * MIN_W) {
    const w2 = Math.floor(s.w / 2); n = makeSlot([id], { x: s.x + s.w - w2, y: s.y, w: w2, h: s.h, group: 0 }); s.w -= w2;
  } else if (s.h >= 2 * MIN_H) {
    const h2 = Math.floor(s.h / 2); n = makeSlot([id], { x: s.x, y: s.y + s.h - h2, w: s.w, h: h2, group: 0 }); s.h -= h2;
  } else if (s.w >= 2 * MIN_W) {
    const w2 = Math.floor(s.w / 2); n = makeSlot([id], { x: s.x + s.w - w2, y: s.y, w: w2, h: s.h, group: 0 }); s.w -= w2;
  } else {
    n = makeSlot([id], { x: s.x, y: s.y, w: s.w, h: s.h, group: 0 });
    if (!findSpot(n)) { n.el.remove(); s.tabs.push(id); s.active = id; card(id) && s.inn.append(card(id)); updateVisibility(); return; }
  }
  SL.push(n); n.el.style.zIndex = 5; updateVisibility(); saveLayout();
}
// Create the page elements of one panel slot with the given cards as tabs.
function makeSlot(tabs, g) {
  const el = document.createElement("div"); el.className = "slot";
  const inn = document.createElement("div"); inn.className = "slot-in";
  const bar = document.createElement("div"); bar.className = "bar";
  const rz = document.createElement("div"); rz.className = "rz"; rz.title = "Drag to resize";
  inn.append(bar); tabs.forEach((id) => inn.append(card(id))); el.append(inn, rz); mainEl.append(el);
  const s = { id: "s" + Math.random().toString(36).slice(2), tabs: [...tabs], active: g.active || tabs[0], x: g.x, y: g.y, w: g.w, h: g.h, group: g.group || 0, el, inn, bar, visible: true };
  bar.onpointerdown = (e) => { if (e.target === bar || e.target.classList.contains("drag") || e.target.classList.contains("sp")) startDrag(s, e); };
  rz.onpointerdown = (e) => startResize(s, e);
  el.addEventListener("pointerdown", () => { SL.forEach((o) => (o.el.style.zIndex = 1)); el.style.zIndex = 5; });
  return s;
}
// Drag a panel slot (and the slots locked to it) with a ghost outline; dropping on another slot merges it as a tab, otherwise it moves and the others make room.
function startDrag(s, e) {
  e.preventDefault(); measure();
  const mv = groupOf(s), base = snapshot(), b0 = new Map(mv.map((m) => [m.id, { x: m.x, y: m.y }])), sx = e.clientX, sy = e.clientY;
  const ghosts = mv.map(() => { const g = document.createElement("div"); g.className = "ghost"; mainEl.append(g); return g; });
  mv.forEach((m) => (m.el.style.zIndex = 20));
  let target = null, last = { dx: 0, dy: 0 }, prevDx = 0, prevDy = 0, fits = true;
  // Mouse move during a panel drag.
  const move = (ev) => {
    let dx = Math.round((ev.clientX - sx) / cw()), dy = Math.round((ev.clientY - sy) / chh());
    dx = Math.min(Math.max(dx, ...mv.map((m) => -b0.get(m.id).x)), ...mv.map((m) => COLS - m.w - b0.get(m.id).x));
    dy = Math.min(Math.max(dy, ...mv.map((m) => -b0.get(m.id).y)), ...mv.map((m) => ROWS - m.h - b0.get(m.id).y)); last = { dx, dy };
    mv.forEach((m, i) => {
      const b = b0.get(m.id);
      m.el.style.left = b.x * cw() + (ev.clientX - sx) + "px"; m.el.style.top = b.y * chh() + (ev.clientY - sy) + "px";
      Object.assign(ghosts[i].style, { left: (b.x + dx) * cw() + "px", top: (b.y + dy) * chh() + "px", width: m.w * cw() + "px", height: m.h * chh() + "px" });
    });
    target?.el.classList.remove("drop-tab"); target = null;
    if (!(last.dx === prevDx && last.dy === prevDy)) {  // would this drop fit? (simulate, then put everything back)
      prevDx = last.dx; prevDy = last.dy;
      mv.forEach((m) => { const b = b0.get(m.id); m.x = b.x + last.dx; m.y = b.y + last.dy; });
      fits = settle(mv, base, prefDir(mv[0])); restore(base);
      ghosts.forEach((g) => g.classList.toggle("bad", !fits));
    }
    if (mv.length === 1) {  // hovering another panel's title strip means "make it a tab there"
      const el = document.elementsFromPoint(ev.clientX, ev.clientY).find((n) => n.classList?.contains("bar") && n !== s.bar);
      target = el ? SL.find((o) => o.bar === el) : null; target?.el.classList.add("drop-tab");
      if (target) ghosts.forEach((g) => g.classList.remove("bad"));
    }
  };
  // End of a panel drag: merge as a tab or settle in the new position, then save the layout.
  const up = () => {
    window.removeEventListener("pointermove", move); window.removeEventListener("pointerup", up);
    ghosts.forEach((g) => g.remove()); target?.el.classList.remove("drop-tab");
    if (target) { mergeInto(target, s); return; }
    mv.forEach((m) => { const b = b0.get(m.id); m.x = b.x + last.dx; m.y = b.y + last.dy; });
    settle(mv, base, prefDir(mv[0])); render(); saveLayout();
  };
  window.addEventListener("pointermove", move); window.addEventListener("pointerup", up);
}
// Resize a panel slot by its corner handle, with a ghost outline.
function startResize(s, e) {
  e.preventDefault(); e.stopPropagation(); measure();
  const sx = e.clientX, sy = e.clientY, w0 = s.w * cw(), h0 = s.h * chh(), base = snapshot(), g = document.createElement("div"); g.className = "ghost"; mainEl.append(g);
  let w = s.w, h = s.h;
  // Mouse move during a resize.
  const move = (ev) => {
    w = Math.min(COLS - s.x, Math.max(MIN_W, Math.round((w0 + ev.clientX - sx) / cw()))); h = Math.min(ROWS - s.y, Math.max(MIN_H, Math.round((h0 + ev.clientY - sy) / chh())));
    Object.assign(s.el.style, { width: Math.max(MIN_W * cw(), w0 + ev.clientX - sx) + "px", height: Math.max(MIN_H * chh(), h0 + ev.clientY - sy) + "px" });
    Object.assign(g.style, { left: s.x * cw() + "px", top: s.y * chh() + "px", width: w * cw() + "px", height: h * chh() + "px" });
  };
  // End of a resize: apply the new size, make room and save.
  const up = () => {
    window.removeEventListener("pointermove", move); window.removeEventListener("pointerup", up); g.remove();
    s.w = w; s.h = h; settle([s], base, 1); render(); saveLayout();
  };
  window.addEventListener("pointermove", move); window.addEventListener("pointerup", up);
}
// Save the panel layout to the server a moment later.
function saveLayout() {
  clearTimeout(layoutTimer);
  layoutTimer = setTimeout(() => {
    UI.layout = { v: 3, slots: SL.map((s) => ({ tabs: s.tabs, active: s.active, x: s.x, y: s.y, w: s.w, h: s.h, group: s.group })) };
    saveState(["layout"]);
  }, 300);
}
const stash = document.createElement("div");  // panels wait here (detached) while slots are rebuilt
function buildLayout(layout) {
  PANELS.forEach((id) => stash.append(card(id)));
  SL.forEach((s) => s.el.remove()); SL = [];
  if (layout && layout.v === 3 && Array.isArray(layout.slots)) {  // panels added in newer versions join the Playlist slot as tabs
    const have = new Set(layout.slots.flatMap((x) => x.tabs)), home = { "skyview-card": "sky-card", "horizon-card": "sky-card", "browse-card": "sky-card" };
    PANELS.filter((id) => !have.has(id)).forEach((id) => {
      const host = layout.slots.find((x) => x.tabs.includes(home[id] || "queue-card")) || layout.slots[0]; host.tabs.push(id);
    });
  }
  const okShape = layout && layout.v === 3 && Array.isArray(layout.slots) && layout.slots.flatMap((x) => x.tabs).sort().join() === [...PANELS].sort().join();
  const ok = okShape && layout.slots.every((g) => g.x >= 0 && g.y >= 0 && g.x + g.w <= COLS && g.y + g.h <= ROWS);
  (ok ? layout.slots : defaultLayout()).forEach((g) => SL.push(makeSlot(g.tabs, g)));
  updateVisibility();
}
// Go back to the built-in panel layout.
function resetLayout() { buildLayout(null); UI.layout = null; saveState(["layout"]); }
// Set up the draggable panel system and watch for cards being shown or hidden.
function initPanels() {
  mainEl.classList.add("dock"); measure();
  buildLayout(UI.layout);
  const mo = new MutationObserver(updateVisibility);
  PANELS.forEach((id) => mo.observe(card(id), { attributes: true, attributeFilter: ["hidden"] }));
  new ResizeObserver(() => render()).observe(mainEl);  // window resized: every panel rescales with it
  $("btn-reset-layout").onclick = resetLayout;
}

// ---------- parallactic angle ----------
// Returns the angle (degrees) from north through east to the zenith direction in the sky,
// as seen from the camera. On an equatorial mount the frame is rotated by this angle relative
// to the horizon, so dots and arrows must account for it.
function parallacticAngle(ra, dec, now) {
  const jd = now.getTime() / 86400000 + 2440587.5;
  const gmst = (280.46061837 + 360.98564736629 * (jd - 2451545.0)) % 360;
  const H  = ((gmst + cfg.longitude - ra) % 360) * Math.PI / 180;
  const d  = dec       * Math.PI / 180;
  const la = cfg.latitude * Math.PI / 180;
  return Math.atan2(Math.sin(H), Math.tan(la) * Math.cos(d) - Math.sin(d) * Math.cos(H)) * 180 / Math.PI;
}

// Returns the effective camera rotation in degrees for the current scope pointing.
// For altaz, uses the user-chosen rotation from the UI.
// For equatorial, computes it from the parallactic angle + physical camera offset.
function effectiveRotation() {
  const mode = ($("mount-mode") || {}).value || "equatorial";
  if (mode !== "equatorial") return _manualRotation;
  const st = lastStatus || {};
  if (st.ra == null || st.dec == null) return _manualRotation;
  // Parallactic angle: angle from zenith to north in the frame, in degrees.
  const pa = parallacticAngle(st.ra, st.dec, new Date());
  // Camera on an equatorial mount at rotation 0° has north up when pa=0.
  // The user-chosen rotation is the camera's physical offset from that.
  // Effective rotation for the dot-projection math (altaz convention, 0=north up):
  return (_manualRotation - pa + 360) % 360;
}

(async () => {
  cfg = await api("/api/config");
  if (cfg && cfg.latitude != null) CloudMap.setHome(cfg.latitude, cfg.longitude);
  UI = { ...UI, ...(await api("/api/state")) }; UI.favorites.forEach((f) => favs.add(f));
  $("mode-sel").value = cfg.mode;
  initSite(); if (!UI.guide_seen) openGuide();

  // Mount mode selector — persisted in localStorage (not on server)
  const _mountModeSel = $("mount-mode");
  const _storedMountMode = localStorage.getItem("seestar_mount_mode_v2") || cfg.mount_mode || "equatorial";
  if (_mountModeSel) {
    _mountModeSel.value = _storedMountMode;
    _mountModeSel.onchange = () => {
      localStorage.setItem("seestar_mount_mode_v2", _mountModeSel.value);
    };
  }

  // Tracking rate selector
  const _trackRateSel = $("tracking-rate");
  const _trackRateStatus = $("tracking-rate-status");
  if (_trackRateSel) {
    _trackRateSel.onchange = async () => {
      const rate = +_trackRateSel.value;
      if (_trackRateStatus) _trackRateStatus.textContent = "Setting…";
      const r = await post("/api/tracking_rate", { rate });
      const j = await r.json().catch(() => ({}));
      if (_trackRateStatus) {
        if (j.ok) _trackRateStatus.textContent = `✓ ${j.name}`;
        else { _trackRateStatus.textContent = "⚠ " + (j.error || "Failed"); logError("tracking rate", j.error || "Failed"); }
        setTimeout(() => { if (_trackRateStatus) _trackRateStatus.textContent = ""; }, 3000);
      }
    };
  }

  $("mode-sel").onchange = async () => {
    const want = $("mode-sel").value;
    if (lastStatus && lastStatus.connected && !confirm("Switching mode disconnects the current telescope. Continue?")) { $("mode-sel").value = cfg.mode; return; }
    const r = await fetch("/api/mode", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ mode: want }) });
    const j = await r.json();
    if (!j.ok) { alert(j.error); $("mode-sel").value = cfg.mode; } else location.reload();
  };
  $("activity").onclick = () => { $("act-hist").hidden = !$("act-hist").hidden; };
  initFilters(); initTypes(); initSkyView(); initHorizon(); initFrames(); Browse.init(); initSolveSettings(); pollActivity(); setInterval(pollActivity, 1000);
  queue = await api("/api/queue"); renderQueue();
  const ts = await loadTargets(); loadWeather();
  initSky(ts);
  pollStatus();
  setInterval(pollStatus, 1500); setInterval(pollRunner, 1000); pollRev(); setInterval(pollRev, 1200); setInterval(pollFocus, 1500);
  loadLog(); loadCalLibrary(); pollCal(); setInterval(pollCal, 2000); setInterval(loadLog, 60000); setInterval(loadCalLibrary, 60000);
  setInterval(loadWeather, 600000); setInterval(loadTargets, 300000);
})();

// ── Observing mode: Deep sky / Moon / Planet / Sun. Switches exposure, gain, frames, filter and tracking speed together. ──
// Starting points, not rules: the Moon and planets are bright, so frames are very short and many; the Sun (behind its filter)
// is shorter still. Your own changes to the boxes are remembered for each mode, and deep-sky settings come back when you leave.
window.ObsMode = (function () {
  const PRESETS = {
    dso:    { exp: 10,     gain: 80,  frames: 1,   rate: 0, note: "" },
    moon:   { exp: 0.01,   gain: 0,   frames: 200, rate: 1, note: "Moon: short frames, tracking at the lunar rate. 0.01 s gave a good picture of a half Moon; use less for a full Moon and more for a thin crescent. If the picture is flat white, shorten the exposure; if it is dark, lengthen it." },
    planet: { exp: 0.05,   gain: 120, frames: 500, rate: 0, note: "Planet: short frames, many of them. Jupiter is brighter than Saturn; raise the gain or the exposure for Saturn, Mars or the outer planets." },
    sun:    { exp: 0.0002, gain: 0,   frames: 100, rate: 2, note: "Sun: needs the solar filter on. Exposures this short are all the sensor can do, so use gain 0. Tracking is set to the solar rate." },
  };
  const NAMES = { Sun: "sun", Moon: "moon", Mercury: "planet", Venus: "planet", Mars: "planet", Jupiter: "planet", Saturn: "planet", Uranus: "planet", Neptune: "planet", Pluto: "planet" };
  const KEY = "seestar_obsmode_v1";
  let st = { mode: "dso", saved: {} }, lastTarget, ready = false, lastSlewing = false;
  try { st = { ...st, ...JSON.parse(localStorage.getItem(KEY) || "{}") }; } catch (e) {}
  const save = () => { try { localStorage.setItem(KEY, JSON.stringify(st)); } catch (e) {} };
  const cur = () => ({ exp: +$("exp").value, gain: +$("gain").value, frames: +$("frames").value || 0 });
  // Remember what is in the boxes for the mode we are in.
  const remember = () => { if (ready) { st.saved[st.mode] = cur(); save(); } };
  // Centre the disc: start the backend job and show its progress in the note line; shown only in Moon, Planet and Sun modes.
  let ctrBusy = false, lastCentreEnd = 0;
  async function centre(auto) {
    if (ctrBusy || (auto && Date.now() - lastCentreEnd < 90000)) return; ctrBusy = true; const b = $("obs-center"), a = $("act-text");
    try {
      const r = await post("/api/center_disc", { exposure_s: Math.min(Math.max(+$("exp").value || 0.01, 0.0002), 0.05) });
      const j = await r.json().catch(() => ({}));
      if (!j.ok) { if (!auto && a) a.textContent = j.error || "Could not start centring."; return; }
      b.disabled = true;
      for (let i = 0; i < 120; i++) {
        await new Promise((ok) => setTimeout(ok, 1000));
        const s = await api("/api/center_disc/state");
        if (a) a.textContent = "Centring: " + (s.error ? s.error : s.msg);
        if (!s.running) break;
      }
    } catch (e) {} finally { b.disabled = false; ctrBusy = false; lastCentreEnd = Date.now(); }
  }
  function setNote(m) { const c = $("obs-center"); if (c) c.hidden = m === "dso"; const n = $("obs-mode-note"); n.textContent = PRESETS[m].note; n.hidden = !PRESETS[m].note; }
  // Switch to a mode: store the old mode's boxes, load this mode's remembered (or starting) values, set the tracking speed.
  function setMode(m, why) {
    if (!PRESETS[m]) return;
    remember();
    st.mode = m; $("obs-mode").value = m;
    const v = { ...PRESETS[m], ...(st.saved[m] || {}) };
    $("exp").value = v.exp; $("gain").value = v.gain; $("frames").value = v.frames;
    const fs = $("filt"), ir = [...fs.options].find((o) => o.value.split(" ")[0].toLowerCase() === "ir");
    if (m !== "dso" && ir) { fs.value = ir.value; filtTouched = true; }
    const ts = $("tracking-rate");
    if (ts && (lastStatus && lastStatus.connected) && +ts.value !== PRESETS[m].rate) { ts.value = String(PRESETS[m].rate); if (ts.onchange) ts.onchange(); }
    setNote(m); save();
    if (why) { const a = $("act-text"); if (a && !a.textContent) { a.textContent = `${$("obs-mode").selectedOptions[0].textContent} mode: ${why}`; setTimeout(() => { if (a.textContent.endsWith(why)) a.textContent = ""; }, 6000); } }
  }
  // Follow the target: pointing at the Sun, Moon or a planet switches the mode; pointing at anything else switches back to deep sky.
  function onStatus(s) {
    if (!s || !s.connected) return;
    if (!ready) {
      ready = true; $("obs-mode").value = st.mode; setNote(st.mode);
      ["exp", "gain", "frames"].forEach((id) => $(id).addEventListener("input", remember));
      $("obs-mode").onchange = () => setMode($("obs-mode").value);
      $("obs-center").onclick = () => centre(false);
      if (st.saved[st.mode]) { const v = st.saved[st.mode]; $("exp").value = v.exp; $("gain").value = v.gain; $("frames").value = v.frames; }
    }
    if (lastSlewing && !s.slewing && !s.capturing && NAMES[s.target || ""] && st.mode !== "dso") setTimeout(() => centre(true), 2500);
    lastSlewing = !!s.slewing;
    const t = s.target || "";
    if (t === lastTarget) return;
    const first = lastTarget === undefined; lastTarget = t;
    if (s.capturing) return;
    const m = NAMES[t];
    if (m && m !== st.mode) setMode(m, `set up for ${t}`);
    else if (!m && !first && st.mode !== "dso" && t) setMode("dso", "back to deep sky settings");
  }
  return { onStatus, setMode };
})();
