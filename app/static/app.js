"use strict";

const $ = (id) => document.getElementById(id);
const grid = $("deviceGrid");
const eventList = $("eventList");
const scenesBox = $("scenes");
const roomFilter = $("roomFilter");
const typeFilter = $("typeFilter");
const searchBox = $("search");
const statusPill = $("statusPill");
const toggleSim = $("toggleSim");
const speedSelect = $("speedSelect");

const ICONS = {
  light: "&#128161;",
  thermostat: "&#127777;",
  lock: "&#128274;",
  blind: "&#9647;",
  plug: "&#128268;",
  camera: "&#128247;",
  motion_sensor: "&#128099;",
  temperature_sensor: "&#127777;",
  contact_sensor: "&#128680;",
};

let devices = [];
let activeScene = null;
let refreshTimer = null;
let filtersReady = false;

function escapeHtml(value) {
  return String(value).replace(/[&<>"']/g, (char) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[char]);
}

function timeOf(iso) {
  const date = new Date(iso);
  return Number.isNaN(date.getTime())
    ? "--:--:--"
    : date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    ...options,
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
  });
  if (!response.ok) {
    let detail = `Request failed (${response.status})`;
    try {
      const body = await response.json();
      if (body.detail) detail = body.detail;
    } catch (_) { /* keep generic message */ }
    throw new Error(detail);
  }
  return response.status === 204 ? null : response.json();
}

function toast(message, isError = false) {
  let box = $("toast");
  if (!box) {
    box = document.createElement("div");
    box.id = "toast";
    document.body.appendChild(box);
  }
  box.textContent = message;
  box.className = isError ? "toast error show" : "toast show";
  clearTimeout(box._timer);
  box._timer = setTimeout(() => { box.className = "toast"; }, 3000);
}

function badge(device) {
  const state = device.state || {};
  const label = (text, kind = "") => `<span class="state-badge ${kind}">${escapeHtml(text)}</span>`;
  switch (device.type) {
    case "light": return label(state.on ? `ON · ${state.brightness}%` : "OFF", state.on ? "on" : "");
    case "plug": return label(state.on ? `ON · ${Number(state.power_w).toFixed(0)} W` : "OFF", state.on ? "on" : "");
    case "thermostat": return label(`${state.mode} → ${Number(state.target).toFixed(1)}°`, "on");
    case "lock": return label(state.locked ? "LOCKED" : "UNLOCKED", state.locked ? "on" : "warn");
    case "blind": return label(`${state.position}% OPEN`, state.position > 0 ? "on" : "");
    case "camera": return label(state.privacy_mode ? "PRIVACY" : state.recording ? "RECORDING" : "STANDBY", state.recording ? "warn" : "");
    case "motion_sensor": return label(state.motion ? "MOTION" : "CLEAR", state.motion ? "warn" : "");
    case "temperature_sensor": return label(`${Number(state.temperature).toFixed(1)}°C`);
    case "contact_sensor": return label(state.open ? "OPEN" : "CLOSED", state.open ? "warn" : "on");
    default: return label("READY");
  }
}

function button(deviceId, label, action, params = {}, kind = "") {
  return `<button class="control ${kind}" data-action="${escapeHtml(action)}"
    data-params="${escapeHtml(JSON.stringify(params))}">${escapeHtml(label)}</button>`;
}

function slider(deviceId, label, value, action, min = 0, max = 100, suffix = "%") {
  return `<div class="slider-row">
    <label><span>${escapeHtml(label)}</span><b>${value}${suffix}</b></label>
    <input type="range" min="${min}" max="${max}" step="${suffix === "%" ? 1 : 0.1}"
      value="${value}" data-slider="${escapeHtml(action)}" />
  </div>`;
}

function controlsFor(device) {
  const s = device.state || {};
  const id = device.id;
  switch (device.type) {
    case "light":
      return `<div class="controls">
        ${button(id, s.on ? "Turn off" : "Turn on", "toggle", {}, s.on ? "on" : "")}
        ${button(id, s.auto ? "Auto: on" : "Auto: off", "set_auto", { enabled: !s.auto }, s.auto ? "on" : "")}
      </div>
      ${slider(id, "Brightness", s.brightness, "set_brightness")}
      <div class="readout"><span>Colour temperature</span><b>${s.color_temp} K</b></div>
      <input type="range" min="2200" max="6500" step="100" value="${s.color_temp}" data-slider="set_color_temp" />`;
    case "thermostat":
      return `<div class="readout"><span>Room temperature</span><b>${Number(s.target).toFixed(1)}&deg; target</b></div>
      <div class="controls">
        ${["off", "heat", "cool", "auto"].map((mode) => button(id, mode, "set_mode", { mode }, s.mode === mode ? "on" : "")).join("")}
      </div>
      ${slider(id, "Target", s.target, "set_target", 5, 35, "&deg;C")}`;
    case "lock":
      return `<div class="controls">
        ${button(id, "Lock", "lock", {}, s.locked ? "on" : "")}
        ${button(id, "Unlock", "unlock", {}, s.locked ? "" : "danger")}
      </div>`;
    case "blind":
      return `<div class="controls">
        ${button(id, "Open", "open")}${button(id, "Close", "close")}
      </div>
      ${slider(id, "Position", s.position, "set_position")}`;
    case "plug":
      return `<div class="controls">
        ${button(id, s.on ? "Turn off" : "Turn on", "toggle", {}, s.on ? "on" : "")}
      </div>
      <div class="readout"><span>Current draw</span><b>${Number(s.power_w).toFixed(1)} W</b></div>`;
    case "camera":
      return `<div class="controls">
        ${button(id, s.recording ? "Stop" : "Record", "toggle", {}, s.recording ? "on" : "")}
        ${button(id, s.privacy_mode ? "Privacy on" : "Privacy off", "set_privacy_mode", { enabled: !s.privacy_mode }, s.privacy_mode ? "warn" : "")}
      </div>`;
    case "motion_sensor":
      return `<div class="controls">
        ${button(id, "Trigger", "trigger")}${button(id, "Clear", "clear")}
      </div>
      ${slider(id, "Sensitivity", s.sensitivity, "set_sensitivity")}
      <div class="readout"><span>Last motion</span><b>${s.last_triggered ? timeOf(s.last_triggered) : "never"}</b></div>`;
    case "temperature_sensor":
      return `<div class="readout"><span>Temperature</span><b>${Number(s.temperature).toFixed(1)}&deg;C</b></div>
      <div class="readout"><span>Humidity</span><b>${Number(s.humidity).toFixed(0)}%</b></div>`;
    case "contact_sensor":
      return `<div class="controls">
        ${button(id, "Open", "open", {}, s.open ? "on" : "")}
        ${button(id, "Close", "close", {}, s.open ? "" : "on")}
      </div>`;
    default: return "";
  }
}

function deviceCard(device) {
  const battery = device.battery === null || device.battery === undefined
    ? ""
    : `<span>Battery ${Math.round(device.battery)}%</span>`;
  return `<article class="card ${device.online ? "" : "offline"}" data-id="${escapeHtml(device.id)}">
    <div class="card-head">
      <div class="icon">${ICONS[device.type] || "&#128202;"}</div>
      <div class="card-title"><strong>${escapeHtml(device.name)}</strong><span>${escapeHtml(device.room)} &middot; ${escapeHtml(device.type.replace("_", " "))}</span></div>
      ${badge(device)}
    </div>
    ${controlsFor(device)}
    <div class="card-footer">
      <span>${device.online ? "Online" : "Offline"} ${battery ? "&middot; " + battery : ""}</span>
      <span>
        ${button(device.id, device.online ? "Disconnect" : "Connect", "set_online", { online: !device.online })}
        <button class="link-btn" data-remove="${escapeHtml(device.id)}">remove</button>
      </span>
    </div>
  </article>`;
}

function renderDevices() {
  const query = searchBox.value.trim().toLowerCase();
  const room = roomFilter.value;
  const type = typeFilter.value;
  const visible = devices.filter((d) =>
    (!query || `${d.name} ${d.room} ${d.id}`.toLowerCase().includes(query)) &&
    (!room || d.room === room) &&
    (!type || d.type === type)
  );
  grid.innerHTML = visible.length
    ? visible.map(deviceCard).join("")
    : `<p class="empty">No devices match the current filters.</p>`;
  $("deviceCount").textContent = `${visible.length} of ${devices.length}`;
}

function renderEvents(events) {
  eventList.innerHTML = events.length
    ? events.map((event) => `<div class="event ${escapeHtml(event.level)}">
        <time>${timeOf(event.timestamp)}</time>
        <div>
          <div class="message">${escapeHtml(event.message)}</div>
          <div class="who">${escapeHtml(event.device_name || "System")} &middot; ${escapeHtml(event.action)}</div>
        </div>
      </div>`).join("")
    : `<p class="empty">No activity yet.</p>`;
}

function renderStatus(status) {
  statusPill.textContent = `${status.running ? "Running" : "Paused"} · tick ${status.tick_seconds}s · ${status.ticks} steps`;
  statusPill.className = `pill ${status.running ? "running" : "stopped"}`;
  toggleSim.textContent = status.running ? "Pause" : "Resume";
  speedSelect.value = String(status.tick_seconds);
}

function renderScenes(scenes) {
  scenesBox.innerHTML = scenes.map((scene) =>
    `<button class="scene-btn ${activeScene === scene.name ? "active" : ""}"
      data-scene="${escapeHtml(scene.name)}" title="${escapeHtml(scene.description)}">${escapeHtml(scene.name)}</button>`
  ).join("");
}

function syncFilters() {
  if (filtersReady) return;
  const rooms = [...new Set(devices.map((d) => d.room))].sort();
  const types = [...new Set(devices.map((d) => d.type))].sort();
  roomFilter.innerHTML = `<option value="">All rooms</option>` + rooms.map((r) => `<option value="${escapeHtml(r)}">${escapeHtml(r)}</option>`).join("");
  typeFilter.innerHTML = `<option value="">All types</option>` + types.map((t) => `<option value="${escapeHtml(t)}">${escapeHtml(t.replace("_", " "))}</option>`).join("");
  filtersReady = true;
}

function render(snapshot) {
  devices = snapshot.devices;
  syncFilters();
  renderStatus(snapshot.status);
  renderScenes(snapshot.scenes);
  renderEvents(snapshot.events);
  renderDevices();
}

async function load() {
  try {
    render(await api("/api/snapshot"));
  } catch (error) {
    toast(error.message, true);
  }
}

function scheduleRefresh() {
  clearTimeout(refreshTimer);
  refreshTimer = setTimeout(load, 120);
}

async function command(deviceId, action, params = {}) {
  try {
    await api(`/api/devices/${encodeURIComponent(deviceId)}/commands`, {
      method: "POST",
      body: JSON.stringify({ action, params }),
    });
    await load();
  } catch (error) {
    toast(error.message, true);
  }
}

grid.addEventListener("click", (event) => {
  const remove = event.target.closest("[data-remove]");
  if (remove) {
    const id = remove.dataset.remove;
    if (confirm(`Remove device '${id}'?`)) {
      api(`/api/devices/${encodeURIComponent(id)}`, { method: "DELETE" })
        .then(load)
        .catch((error) => toast(error.message, true));
    }
    return;
  }
  const button = event.target.closest("[data-action]");
  if (!button) return;
  const card = button.closest(".card");
  let params = {};
  try { params = JSON.parse(button.dataset.params || "{}"); } catch (_) { /* ignore */ }
  command(card.dataset.id, button.dataset.action, params);
});

grid.addEventListener("change", (event) => {
  const slider = event.target.closest("[data-slider]");
  if (!slider) return;
  const card = slider.closest(".card");
  const action = slider.dataset.slider;
  const key = {
    set_brightness: "brightness",
    set_color_temp: "color_temp",
    set_position: "position",
    set_target: "target",
    set_sensitivity: "sensitivity",
  }[action];
  if (key) command(card.dataset.id, action, { [key]: Number(slider.value) });
});

scenesBox.addEventListener("click", (event) => {
  const button = event.target.closest("[data-scene]");
  if (!button) return;
  const name = button.dataset.scene;
  api(`/api/scenes/${encodeURIComponent(name)}/activate`, { method: "POST" })
    .then(() => { activeScene = name; return load(); })
    .catch((error) => toast(error.message, true));
});

toggleSim.addEventListener("click", () => {
  const running = statusPill.classList.contains("running");
  api(`/api/simulation/${running ? "stop" : "start"}`, { method: "POST" })
    .then(load)
    .catch((error) => toast(error.message, true));
});

speedSelect.addEventListener("change", () => {
  api(`/api/simulation/speed?seconds=${encodeURIComponent(speedSelect.value)}`, { method: "PUT" })
    .then(load)
    .catch((error) => toast(error.message, true));
});

[searchBox, roomFilter, typeFilter].forEach((element) => element.addEventListener("input", renderDevices));

const stream = new EventSource("/api/events/stream");
stream.onmessage = scheduleRefresh;
stream.addEventListener("connected", () => { /* connection established */ });

load();
setInterval(load, 10000);
