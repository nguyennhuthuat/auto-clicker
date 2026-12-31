"use strict";

const $ = (id) => document.getElementById(id);
const all = (selector, root = document) => [...root.querySelectorAll(selector)];
const TOKEN = document.querySelector('meta[name="ac-token"]').content;

let state = null;
let telemetry = null;
let connected = false;
const seen = { state: 0, telemetry: 0, log: 0 }; // newest server sequence applied, per kind

/* ================= API ================= */
async function request(method, path, body) {
  let response;
  try {
    response = await fetch(path, {
      method,
      headers: { "X-AC-Token": TOKEN, "Content-Type": "application/json" },
      body: body === undefined || typeof body === "string" ? body : JSON.stringify(body),
    });
  } catch {
    toast("Mất kết nối với Auto-Clicker. Hãy mở lại ứng dụng.", "error");
    return null;
  }
  const data = await response.json().catch(() => null);
  // Failures the controller knows about carry the state and arrive as toasts already.
  if (!response.ok && !data?.config) toast(data?.error || "Có lỗi xảy ra. Hãy thử lại.", "error");
  return data;
}

async function api(method, path, body) {
  const data = await request(method, path, body);
  if (data?.config) applyState(data);
  return data;
}
const post = (path, body = {}) => api("POST", path, body);

/* ================= Config editing =================
   Edits show instantly, are batched briefly, and are re-applied over any server
   state that arrives before they have been saved, so controls never jump back. */
let pending = {};
const inFlight = []; // patches queued or sent but not yet answered
let patchTimer = 0;
let patchQueue = Promise.resolve();

const isObject = (value) => value !== null && typeof value === "object" && !Array.isArray(value);
const isEmpty = (object) => Object.keys(object).length === 0;

function merge(target, patch) {
  for (const [key, value] of Object.entries(patch)) {
    if (isObject(value)) target[key] = merge(isObject(target[key]) ? target[key] : {}, value);
    else target[key] = value;
  }
  return target;
}

const getPath = (object, path) => path.split(".").reduce((value, key) => value?.[key], object);
const toPatch = (path, value) => path.split(".").reduceRight((inner, key) => ({ [key]: inner }), value);

function edit(patch, delay = 120) {
  if (!state) return;
  merge(pending, patch);
  merge(state.config, patch);
  render();
  clearTimeout(patchTimer);
  patchTimer = setTimeout(flushEdits, delay);
}

function flushEdits() {
  clearTimeout(patchTimer);
  if (!isEmpty(pending)) {
    const patch = pending;
    pending = {};
    inFlight.push(patch);
    patchQueue = patchQueue.then(async () => {
      const data = await request("POST", "/api/config", patch);
      // Dropped before the reply is applied, so the server's validated values win.
      inFlight.splice(inFlight.indexOf(patch), 1);
      if (data?.config) applyState(data);
    });
  }
  return patchQueue;
}

/* Commits a half-typed field and waits for saves, so actions use what is on screen. */
async function commitEdits() {
  const active = document.activeElement;
  if (active?.matches?.("input:not([type=checkbox]):not([type=range])")) active.blur();
  await flushEdits();
}

async function act(path, body) {
  await commitEdits();
  return post(path, body);
}

/* ================= State ================= */
function applyState(next) {
  if (next.seq <= seen.state) return;
  seen.state = next.seq;
  state = next;
  for (const patch of inFlight) merge(state.config, patch);
  merge(state.config, pending);
  if (next.seq > seen.telemetry) {
    seen.telemetry = next.seq;
    telemetry = next.telemetry;
  }
  if (next.seq > seen.log) {
    seen.log = next.seq;
    renderLogs(next.logs);
  }
  map.setTelemetry(telemetry);
  render();
}

function applyTelemetry(next) {
  if (next.seq <= seen.telemetry || !state) return;
  seen.telemetry = next.seq;
  const wasRunning = telemetry.running;
  const wasPaused = telemetry.paused;
  const lastActive = telemetry.active_point_index;
  telemetry = next;
  map.setTelemetry(next);
  if (wasRunning !== next.running || wasPaused !== next.paused) render();
  else {
    renderTelemetry();
    if (lastActive !== next.active_point_index) highlightActivePoint();
  }
}

function connect() {
  const events = new EventSource(`/api/events?token=${encodeURIComponent(TOKEN)}`);
  const on = (kind, handler) => events.addEventListener(kind, (e) => handler(JSON.parse(e.data)));
  events.onopen = () => { connected = true; renderStatus(); };
  events.onerror = () => { connected = false; renderStatus(); };
  on("state", applyState);
  on("telemetry", applyTelemetry);
  on("log", (entry) => {
    if (entry.seq <= seen.log) return;
    seen.log = entry.seq;
    appendLog(entry);
  });
  on("toast", ({ message, level }) => toast(message, level));
  on("capture_countdown", ({ left }) => {
    if (!state) return;
    state.delayed_capture_left = left;
    renderCapture();
  });
}

/* ================= Rendering ================= */
const pad = (number, width = 2) => String(number).padStart(width, "0");

function formatCountdown(seconds) {
  const tenths = Math.round(Math.max(0, seconds) * 10);
  return `${pad(Math.floor(tenths / 600))}:${pad(((tenths % 600) / 10).toFixed(1), 4)}`;
}

function formatElapsed(seconds) {
  const total = Math.max(0, Math.floor(seconds));
  return `${pad(Math.floor(total / 3600))}:${pad(Math.floor(total / 60) % 60)}:${pad(total % 60)}`;
}

function setText(element, text) {
  if (element.textContent !== text) element.textContent = text;
}

function render() {
  if (!state) return;
  const { config, screen, backend, hotkeys } = state;
  const { running } = telemetry;

  $("lockset").disabled = running;
  $("lock-note").hidden = !running;
  for (const element of all("[data-lock]")) element.disabled = running;

  renderBackendChoices(state.available_backends, config.backend);
  renderControls(config);
  renderPoints(config.saved_points);
  renderCapture();
  renderStatus();
  renderTelemetry();

  $("sim-banner").hidden = !backend.is_simulation;
  setText($("screen-badge"), `${screen.width}×${screen.height}`);
  setText($("footer-backend"), `${backend.description}, màn hình ${screen.width}×${screen.height}`);
  $("shortcuts").title = hotkeys.status_message;
  setText($("help-hotkeys"), hotkeys.available
    ? "Phím tắt hoạt động cả khi bạn đang ở cửa sổ khác."
    : "Phím tắt chỉ hoạt động khi cửa sổ Auto-Clicker đang được chọn.");
  $("backend-warning").hidden = !backend.warning;
  setText($("backend-warning"), backend.warning || "");
  for (const { id, active, description } of state.presets) {
    const card = document.querySelector(`[data-preset="${id}"]`);
    card.setAttribute("aria-pressed", String(active));
    card.title = description;
  }
  map.setState(screen, config, running);
}

/* Offers only what this OS supports. A config imported from another OS may name a
   backend that is missing here, so keep that one visible but not selectable. */
function renderBackendChoices(choices, current) {
  const select = $("backend");
  const foreign = !choices.some(({ value }) => value === current);
  const wanted = foreign ? [...choices, { value: current, label: `${current} (không hỗ trợ trên máy này)` }] : choices;
  if (wanted.map(({ value }) => value).join() === [...select.options].map(({ value }) => value).join()) return;
  select.replaceChildren(...wanted.map(({ value, label }) => new Option(label, value)));
  if (foreign) select.options[select.options.length - 1].disabled = true;
}

function renderControls(config) {
  const focused = document.activeElement;
  for (const input of all("[data-cfg]")) {
    const value = getPath(config, input.dataset.cfg);
    if (input.type === "checkbox") input.checked = value;
    else if (input !== focused || input.type === "range" || input.tagName === "SELECT") {
      input.value = typeof value === "number" ? Number(value.toFixed(3)) : value;
    }
  }
  for (const output of all("[data-out]")) {
    setText(output, `${getPath(config, output.dataset.out)}${output.dataset.unit || ""}`);
  }
  for (const group of all("[data-choice]")) {
    const value = getPath(config, group.dataset.choice);
    for (const button of all("[data-value]", group)) {
      button.setAttribute("aria-pressed", String(button.dataset.value === value));
    }
  }
  for (const section of all("[data-show]")) {
    const [path, values] = section.dataset.show.split("=");
    section.hidden = !values.split(",").includes(String(getPath(config, path)));
  }

  const simSwitch = document.querySelector(".sim-switch");
  simSwitch.classList.toggle("on", config.simulation_mode);
  simSwitch.classList.toggle("locked", telemetry.running);

  const { x1, y1, x2, y2 } = config.movement.region;
  setText($("region-text"), `${x1}, ${y1} đến ${x2}, ${y2}`);

  const { duration_min: low, duration_max: high } = config.movement;
  for (const button of all("#speed-seg button")) {
    const match = Number(button.dataset.min) === low && Number(button.dataset.max) === high;
    button.setAttribute("aria-pressed", String(match));
  }

  const total = config.timer.max_duration_sec;
  if (focused !== $("dur-min")) $("dur-min").value = Math.floor(total / 60);
  if (focused !== $("dur-sec")) $("dur-sec").value = total % 60;
}

function renderCapture() {
  const left = state.delayed_capture_left;
  $("delayed-btn").classList.toggle("armed", left > 0);
  $("delayed-btn").title = left > 0 ? "Nhấn lần nữa để hủy" : "Tự lưu vị trí chuột sau 3 giây";
  setText($("delayed-text"), left > 0 ? `${left}s... (nhấn để hủy)` : "Hẹn 3s tự lưu");
}

function renderStatus() {
  let status = "connecting";
  let text = "Đang kết nối";
  let live = false;
  if (state && !connected) [status, text] = ["offline", "Mất kết nối"];
  else if (state) {
    const simulated = state.backend.is_simulation;
    if (telemetry.paused) [status, text] = ["paused", "Tạm dừng"];
    else if (telemetry.running) {
      [status, text, live] = simulated ? ["sim", "Đang chạy thử", true] : ["running", "Đang chạy", true];
    } else [status, text] = simulated ? ["sim", "Chạy thử"] : ["ready", "Sẵn sàng"];
  }
  const pill = $("status-pill");
  pill.dataset.status = status;
  pill.classList.toggle("pulsing", live);
  setText($("status-text"), text);
}

let lastProgress = 0;
function renderTelemetry() {
  const { running, paused, progress } = telemetry;
  setText($("kpi-countdown"), formatCountdown(telemetry.countdown_sec));
  setText($("kpi-elapsed"), formatElapsed(telemetry.elapsed_sec));
  setText($("kpi-counts"), `${telemetry.cycles_completed} / ${telemetry.clicks_performed}`);
  setText($("live-text"), telemetry.status_text);

  const bar = $("progress-bar");
  bar.classList.toggle("smooth", progress > lastProgress); // snap back at each new countdown
  bar.style.transform = `scaleX(${progress})`;
  lastProgress = progress;
  document.body.classList.toggle("paused", paused);

  const start = $("start-btn");
  start.disabled = false;
  start.classList.toggle("running", running);
  $("start-icon").setAttribute("href", running ? "#i-stop" : "#i-play");
  setText($("start-text"), running ? "Dừng ngay (F6)" : "Bắt đầu lặp (F6)");
  $("pause-btn").disabled = !running;
  $("pause-icon").setAttribute("href", paused ? "#i-play" : "#i-pause");
  setText($("pause-text"), paused ? "Tiếp tục (F8)" : "Tạm dừng (F8)");
}

/* ================= Points ================= */
let pointsSignature = "";

function iconButton(icon, label, onClick, className = "") {
  const button = document.createElement("button");
  button.type = "button";
  button.className = `icon-btn ${className}`;
  button.title = label;
  button.setAttribute("aria-label", label);
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("class", "icon");
  const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
  use.setAttribute("href", `#i-${icon}`);
  svg.append(use);
  button.append(svg);
  button.addEventListener("click", onClick);
  return button;
}

function pointRow(point, index, total) {
  const row = document.createElement("li");
  row.className = "point";

  const number = document.createElement("span");
  number.className = "point-num";
  number.textContent = index + 1;

  const label = document.createElement("input");
  label.className = "point-label";
  label.value = point.label;
  label.maxLength = 60;
  label.spellcheck = false;
  label.title = "Nhấn để đổi tên";
  label.setAttribute("aria-label", `Tên vị trí ${index + 1}`);
  label.addEventListener("keydown", (e) => {
    if (e.key === "Enter") label.blur();
    if (e.key === "Escape") { label.value = point.label; label.blur(); }
  });
  label.addEventListener("blur", async () => {
    if (label.value.trim() !== point.label) {
      await api("PUT", `/api/points/${index}`, { label: label.value });
    }
    renderPoints(state.config.saved_points); // catch up on updates held back while typing
  });

  const coord = document.createElement("span");
  coord.className = "point-coord";
  coord.textContent = `(${point.x}, ${point.y})`;
  const main = document.createElement("div");
  main.className = "point-main";
  main.append(label, coord);

  const actions = document.createElement("div");
  actions.className = "point-actions";
  actions.append(iconButton("target", "Di chuyển thử tới đây", () => act(`/api/points/${index}/jump`)));
  if (total > 1) {
    const up = iconButton("up", "Đưa lên", () => post(`/api/points/${index}/move`, { delta: -1 }));
    const down = iconButton("down", "Đưa xuống", () => post(`/api/points/${index}/move`, { delta: 1 }));
    up.disabled = index === 0;
    down.disabled = index === total - 1;
    actions.append(up, down);
  }
  actions.append(iconButton("trash", "Xóa", () => api("DELETE", `/api/points/${index}`), "del"));

  row.append(number, main, actions);
  return row;
}

function renderPoints(points) {
  setText($("point-count"), String(points.length));
  $("quick-guide").hidden = points.length > 0;
  $("points-section").hidden = points.length === 0;

  const list = $("points-list");
  const signature = JSON.stringify(points);
  const typing = document.activeElement?.classList.contains("point-label");
  if (signature !== pointsSignature && !typing) {
    pointsSignature = signature;
    list.replaceChildren(...points.map((point, i) => pointRow(point, i, points.length)));
  }
  highlightActivePoint();
}

function highlightActivePoint() {
  const active = telemetry.running ? telemetry.active_point_index : -1;
  [...$("points-list").children].forEach((row, i) => row.classList.toggle("active", i === active));
}

/* ================= Logs ================= */
const LOG_LIMIT = 200;

function logLine({ time, message, level }) {
  const line = document.createElement("div");
  line.className = `log-line ${level}`;
  const stamp = document.createElement("time");
  stamp.textContent = time;
  const text = document.createElement("span");
  text.textContent = message;
  line.append(stamp, text);
  return line;
}

function renderLogs(logs) {
  const feed = $("log-feed");
  if (logs.length) feed.replaceChildren(...logs.map(logLine));
  else {
    const empty = document.createElement("div");
    empty.className = "log-empty";
    empty.textContent = "Chưa có hoạt động nào.";
    feed.replaceChildren(empty);
  }
  setText($("log-latest"), logs.at(-1)?.message ?? "");
  feed.scrollTop = feed.scrollHeight;
}

function appendLog(entry) {
  const feed = $("log-feed");
  const atBottom = feed.scrollHeight - feed.scrollTop - feed.clientHeight < 40;
  feed.querySelector(".log-empty")?.remove();
  feed.append(logLine(entry));
  while (feed.childElementCount > LOG_LIMIT) feed.firstElementChild.remove();
  setText($("log-latest"), entry.message);
  if (atBottom) feed.scrollTop = feed.scrollHeight;
}

/* ================= Toasts & dialogs ================= */
function toast(message, level = "info") {
  const box = $("toasts");
  const item = document.createElement("div");
  item.className = `toast ${level}`;
  item.textContent = message;
  box.append(item);
  while (box.childElementCount > 3) box.firstElementChild.remove();
  setTimeout(() => {
    item.classList.add("leaving");
    setTimeout(() => item.remove(), 220);
  }, level === "error" || level === "warning" ? 5000 : 2600);
}

function confirmAction(title, text, action) {
  const dialog = $("confirm-dialog");
  $("confirm-title").textContent = title;
  $("confirm-text").textContent = text;
  $("confirm-ok").textContent = action;
  dialog.returnValue = "";
  dialog.showModal();
  return new Promise((resolve) => {
    dialog.addEventListener("close", () => resolve(dialog.returnValue === "ok"), { once: true });
  });
}

/* ================= Wiring ================= */
const map = new ScreenMap($("map"), $("map-readout"), {
  onAdd: (x, y) => post("/api/points", { x, y, source: "bản đồ" }),
  onMove: async (index, x, y) => {
    await api("PUT", `/api/points/${index}`, { x, y });
    map.clearDropped();
  },
});

function wireTabs() {
  const tabs = all('[role="tab"]');
  const select = (tab) => {
    for (const other of tabs) {
      const selected = other === tab;
      other.setAttribute("aria-selected", String(selected));
      other.tabIndex = selected ? 0 : -1;
      $(other.getAttribute("aria-controls")).hidden = !selected;
    }
    $("lockset").scrollTop = 0;
  };
  tabs.forEach((tab, i) => {
    tab.addEventListener("click", () => select(tab));
    tab.addEventListener("keydown", (e) => {
      const delta = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
      if (!delta) return;
      const next = tabs[(i + delta + tabs.length) % tabs.length];
      select(next);
      next.focus();
    });
  });
}

/* Returns the field's number clamped to its limits, or null when it is not a number. */
function readNumber(input) {
  const value = input.valueAsNumber;
  if (!Number.isFinite(value)) return null;
  const clamped = Math.min(Number(input.max || Infinity), Math.max(Number(input.min || -Infinity), value));
  return input.step === "1" ? Math.round(clamped) : clamped;
}

function wireConfig() {
  for (const input of all("[data-cfg]")) {
    const path = input.dataset.cfg;
    if (input.type === "checkbox") {
      input.addEventListener("change", () => edit(toPatch(path, input.checked), 0));
    } else if (input.type === "range") {
      input.addEventListener("input", () => edit(toPatch(path, input.valueAsNumber)));
    } else if (input.tagName === "SELECT") {
      input.addEventListener("change", () => edit(toPatch(path, input.value), 0));
    } else {
      input.addEventListener("change", () => {
        const value = readNumber(input) ?? getPath(state.config, path);
        input.value = value;
        edit(toPatch(path, value), 0);
      });
      input.addEventListener("blur", render);
    }
  }

  for (const button of all("[data-step]")) {
    button.addEventListener("click", () => {
      const input = button.parentElement.querySelector("input");
      const path = input.dataset.cfg;
      const stepped = getPath(state.config, path) + Number(button.dataset.step);
      const value = Math.min(Number(input.max), Math.max(Number(input.min), stepped));
      edit(toPatch(path, Number(value.toFixed(3))), 200);
    });
  }

  for (const group of all("[data-choice]")) {
    group.addEventListener("click", (e) => {
      const button = e.target.closest("[data-value]");
      if (button) edit(toPatch(group.dataset.choice, button.dataset.value), 0);
    });
  }

  $("speed-seg").addEventListener("click", (e) => {
    const button = e.target.closest("button");
    if (button) {
      edit({ movement: { duration_min: Number(button.dataset.min), duration_max: Number(button.dataset.max) } }, 0);
    }
  });

  for (const id of ["dur-min", "dur-sec"]) {
    $(id).addEventListener("change", () => {
      const total = (readNumber($("dur-min")) ?? 0) * 60 + (readNumber($("dur-sec")) ?? 0);
      edit({ timer: { max_duration_sec: Math.max(1, total) } }, 0);
    });
    $(id).addEventListener("blur", render);
  }

  for (const card of all("[data-preset]")) {
    card.addEventListener("click", () => act("/api/preset/apply", { id: card.dataset.preset }));
  }
}

function wireActions() {
  $("pick-btn").addEventListener("click", () => act("/api/picker/open", { mode: "point" }));
  $("capture-btn").addEventListener("click", () => act("/api/picker/open", { mode: "quick_capture" }));
  $("region-btn").addEventListener("click", () => act("/api/picker/open", { mode: "region" }));
  $("delayed-btn").addEventListener("click", () => act("/api/picker/delayed", { seconds: 3 }));
  $("manual-form").addEventListener("submit", (e) => {
    e.preventDefault();
    post("/api/points", {
      x: $("manual-x").valueAsNumber,
      y: $("manual-y").valueAsNumber,
      source: "nhập tay",
    });
  });
  $("clear-points-btn").addEventListener("click", async () => {
    const count = state.config.saved_points.length;
    if (await confirmAction("Xóa hết vị trí?", `${count} vị trí đã lưu sẽ bị xóa.`, "Xóa hết")) {
      post("/api/points/clear");
    }
  });

  $("start-btn").addEventListener("click", toggleStart);
  $("pause-btn").addEventListener("click", () => post("/api/engine/pause"));
  $("test-move-btn").addEventListener("click", () => act("/api/engine/test-move"));
  $("test-click-btn").addEventListener("click", () => act("/api/engine/test-click"));

  $("log-clear").addEventListener("click", () => post("/api/logs/clear"));
  $("log-toggle").addEventListener("click", () => {
    const feed = $("log-feed");
    feed.hidden = !feed.hidden;
    $("log-toggle").setAttribute("aria-expanded", String(!feed.hidden));
    feed.scrollTop = feed.scrollHeight;
    if (!feed.hidden) $("log-card").scrollIntoView({ block: "nearest" }); // short windows
  });
}

function toggleStart() {
  // Stopping must never wait behind a pending save.
  return telemetry?.running ? post("/api/engine/stop") : act("/api/engine/start");
}

function wireHeader() {
  $("theme-btn").addEventListener("click", () => {
    const theme = document.documentElement.dataset.theme === "light" ? "dark" : "light";
    setTheme(theme);
    try { localStorage.setItem("ac-theme", theme); } catch { /* storage disabled */ }
    post("/api/ui", { theme }); // the port, hence localStorage, changes on every launch
  });
  $("help-btn").addEventListener("click", () => $("help-dialog").showModal());
  for (const dialog of all("dialog")) {
    dialog.addEventListener("click", (e) => { if (e.target === dialog) dialog.close(); });
  }

  const menu = $("menu");
  const showMenu = (visible) => {
    menu.hidden = !visible;
    $("menu-btn").setAttribute("aria-expanded", String(visible));
  };
  $("menu-btn").addEventListener("click", (e) => { e.stopPropagation(); showMenu(menu.hidden); });
  document.addEventListener("click", () => showMenu(false));
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !menu.hidden) { showMenu(false); $("menu-btn").focus(); }
  });

  $("export-btn").addEventListener("click", exportPreset);
  $("import-btn").addEventListener("click", () => $("import-file").click());
  $("import-file").addEventListener("change", async (e) => {
    const file = e.target.files[0];
    if (file) {
      const text = await file.text();
      e.target.value = ""; // allows picking the same file again
      await flushEdits();
      await api("POST", "/api/preset/import", text);
    }
  });
  $("reset-btn").addEventListener("click", async () => {
    if (await confirmAction("Đặt lại mặc định?", "Mọi cài đặt và vị trí đã lưu sẽ bị xóa.", "Đặt lại")) {
      act("/api/reset");
    }
  });
}

async function exportPreset() {
  await commitEdits();
  try {
    const response = await fetch("/api/preset/export", { headers: { "X-AC-Token": TOKEN } });
    if (!response.ok) throw new Error(response.statusText);
    const url = URL.createObjectURL(await response.blob());
    const link = document.createElement("a");
    link.href = url;
    link.download = "auto-clicker-preset.json";
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 60_000); // a save dialog may still be open
  } catch {
    toast("Không xuất được cấu hình. Hãy thử lại.", "error");
  }
}

function setTheme(theme) {
  document.documentElement.dataset.theme = theme;
  map.refreshColors();
}

function initTheme() {
  let theme = document.documentElement.dataset.theme;
  if (!theme) {
    try { theme = localStorage.getItem("ac-theme"); } catch { /* storage disabled */ }
  }
  setTheme(theme === "light" ? "light" : "dark");
}

function wireShortcuts() {
  const actions = {
    F6: toggleStart,
    F7: () => act("/api/picker/open", { mode: "quick_capture" }),
    F8: () => post("/api/engine/pause"),
  };
  document.addEventListener("keydown", (e) => {
    const action = actions[e.key];
    if (!action || e.ctrlKey || e.altKey || e.metaKey) return;
    e.preventDefault();
    // With global hotkeys active the backend already sees this key press.
    if (!e.repeat && state && !state.hotkeys.available) action();
  });
}

initTheme();
// WebKit may run deferred scripts before the stylesheet is ready; read the colors again.
addEventListener("load", () => map.refreshColors());
wireTabs();
wireConfig();
wireActions();
wireHeader();
wireShortcuts();
connect();
