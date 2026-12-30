"use strict";

let lang = "en";
let settings = {};
let libraries = [];

const $ = (sel) => document.querySelector(sel);
const t = (key) => (I18N[lang] && I18N[lang][key]) || I18N.en[key] || key;

function applyTexts() {
  document.documentElement.lang = lang;
  document.querySelectorAll("[data-t]").forEach((el) => { el.textContent = t(el.dataset.t); });
  document.querySelectorAll("[data-t-placeholder]").forEach((el) => { el.placeholder = t(el.dataset.tPlaceholder); });
  document.querySelectorAll("[data-t-label]").forEach((el) => { el.setAttribute("aria-label", t(el.dataset.tLabel)); });
  $("#lang").value = lang;
}

async function api(path, options = {}) {
  const res = await fetch(path, {
    // X-Rotatarr marks the request as coming from this UI (protection against other websites).
    headers: { "Content-Type": "application/json", "X-Rotatarr": "1" },
    ...options,
    body: options.body ? JSON.stringify(options.body) : undefined,
  });
  if (!res.ok) {
    let detail = res.statusText;
    try { detail = (await res.json()).detail || detail; } catch (_) { /* not json */ }
    // Validation errors come as a list; show their messages, not raw JSON.
    if (Array.isArray(detail)) detail = detail.map((d) => d.msg || JSON.stringify(d)).join("; ");
    throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
  }
  return res.json();
}

function notify(text, isError = false) {
  if (isError && text.startsWith("write_failed: ")) text = `${t("write_failed")} (${text.slice(14)})`;
  const el = $("#notice");
  el.textContent = isError ? `${t("error")}: ${text}` : text;
  el.className = isError ? "error" : "ok";
  clearTimeout(notify.timer);
  // Errors stay until the next message, so they are not missed.
  if (!isError) notify.timer = setTimeout(() => { el.textContent = ""; el.className = ""; }, 6000);
}

function format(template, values) {
  return template.replace(/\{(\w+)\}/g, (_, key) => values[key] ?? "");
}

// --- unsaved changes -------------------------------------------------------------

const dirty = new Set();

function confirmLeave() {
  if (!dirty.size) return true;
  if (!confirm(t("unsaved"))) return false;
  dirty.clear();
  return true;
}

function markSaved(form) {
  dirty.delete(form.id);
  const button = form.querySelector("button[type=submit]");
  button.textContent = t("saved_short");
  clearTimeout(button.resetTimer);
  button.resetTimer = setTimeout(() => { button.textContent = t("save"); }, 2500);
}

function lines(text) { return text.split("\n").map((s) => s.trim()).filter(Boolean); }

// Same rule as the server: a line written as /.../ is a regular expression.
function matchesWord(title, word) {
  if (word.length > 2 && word.startsWith("/") && word.endsWith("/")) {
    try { return new RegExp(word.slice(1, -1), "i").test(title); } catch (_) { return false; }
  }
  return title.toLowerCase().includes(word.toLowerCase());
}

// --- tabs ----------------------------------------------------------------------

function showTab(name) {
  const current = document.querySelector("main > section:not([hidden])");
  if (current && current.id !== `tab-${name}` && !confirmLeave()) return;
  document.querySelectorAll("main > section").forEach((s) => { s.hidden = s.id !== `tab-${name}`; });
  document.querySelectorAll("nav button").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
  location.hash = name;
  document.querySelectorAll(".not-connected").forEach((el) => { el.hidden = settings.connected; });
  $("#library-picker").hidden = !settings.connected;
  if (name === "status") refreshStatus();
  if (name === "preview") {
    $("#preview-body").hidden = !settings.connected;
    if (settings.connected) loadPreview();
  }
}

// --- status --------------------------------------------------------------------

const CHANNELS = [["recommended", "badge_rec"], ["home", "badge_home"], ["shared", "badge_shared"]];
let nextRun = { rotate: null, shuffle: null };
let rowsLibrary = "";
let lastHistory = [];
let lastRows = [];
// Long lists start short; "show all" is remembered until the page is reloaded.
const expanded = new Set();
const SHORT = { guide: 10, history: 5 };

function setMore(name, total, limit) {
  const button = document.querySelector(`[data-expand="${name}"]`);
  button.hidden = total <= limit;
  button.textContent = expanded.has(name) ? t("show_less") : format(t("show_all"), { n: total });
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function posterImage(row, className) {
  const poster = el(row.thumb ? "img" : "span", className);
  if (row.thumb) {
    poster.src = `/api/thumb?path=${encodeURIComponent(row.thumb)}`;
    poster.loading = "lazy";
    poster.alt = "";
  } else {
    poster.textContent = row.title;
  }
  return poster;
}

function tickCountdown() {
  renderProgress();
  const box = $("#countdown");
  if (!nextRun.rotate) { box.textContent = t("manual_only"); box.classList.add("idle"); return; }
  box.classList.remove("idle");
  const left = Math.max(0, Math.round(nextRun.rotate - Date.now() / 1000));
  box.textContent = [Math.floor(left / 3600), Math.floor(left / 60) % 60, left % 60]
    .map((n) => String(n).padStart(2, "0")).join(":");
}

async function refreshStatus() {
  $("#dry-run-banner").hidden = !settings.dry_run;
  try {
    const state = await api("/api/state");
    nextRun = state.next_run;
    document.querySelectorAll("[data-run]").forEach((b) => {
      const busy = state.running.includes(b.dataset.run);
      b.disabled = busy || !settings.connected;
      b.textContent = busy ? t("running") : t(`run_${b.dataset.run}`);
    });
  } catch (e) { /* server restarting */ }
  const history = await api("/api/history").catch(() => []);
  lastHistory = history;
  tickCountdown();
  renderHistory(history);
  renderOverview(history);
  if (settings.connected) await renderRows();
}

// One bar per job: how far it is from the last run to the next one.
function renderProgress() {
  const clock = (ms) => new Date(ms).toLocaleTimeString(lang, { hour: "2-digit", minute: "2-digit" });
  const span = (mode, minutes) => (mode === "times" ? 24 * 60 : minutes);
  for (const [kind, minutes] of [["rotate", span(settings.rotation_schedule, settings.rotation_interval_minutes)],
    ["shuffle", span(settings.shuffle_schedule, settings.shuffle_interval_minutes)]]) {
    const box = $(`#progress-${kind}`);
    const next = nextRun[kind] ? nextRun[kind] * 1000 : 0;
    const fill = box.querySelector(".progress-fill");
    if (!next) {
      box.querySelector(".progress-times").textContent = t("manual_only");
      fill.style.width = "0";
      continue;
    }
    const ran = lastHistory.find((h) => h.kind === kind);
    let last = ran ? new Date(ran.started).getTime() : next - minutes * 60 * 1000;
    if (!(last < next)) last = next - minutes * 60 * 1000;
    const share = Math.min(1, Math.max(0, (Date.now() - last) / (next - last)));
    fill.style.width = `${share * 100}%`;
    box.querySelector(".progress-times").textContent = `${clock(last)} → ${clock(next)}`;
  }
}

// Runs the user opened stay open across the 15 s refresh, keyed by start time.
const openRuns = new Set();

function runSummary(h, warnings) {
  const results = h.results || [];
  const errors = results.filter((r) => r.error).length || (h.ok ? 0 : 1);
  const parts = [];
  const sum = (key) => results.reduce((n, r) => n + (Number(r[key]) || 0), 0);
  if (results.some((r) => !r.error)) {
    if (h.kind === "shuffle") parts.push(format(t("sum_shuffled"), { n: sum("shuffled") }));
    else parts.push(format(t("sum_changed"), { n: sum("changed") }));
  }
  const meta = el("div", "run-meta", parts.join(" · "));
  if (warnings.length) {
    meta.appendChild(el("span", "run-chip warn-chip",
      `⚠ ${format(t(warnings.length === 1 ? "sum_warning" : "sum_warnings"), { n: warnings.length })}`));
  }
  if (errors) {
    meta.appendChild(el("span", "run-chip err-chip",
      format(t(errors === 1 ? "sum_error" : "sum_errors"), { n: errors })));
  }
  return meta;
}

function renderHistory(history) {
  const box = $("#history");
  box.innerHTML = "";
  if (!history.length) { box.textContent = t("no_runs"); return; }
  const today = new Date().toDateString();
  const shown = Math.min(history.length, 15);
  setMore("history", shown, SHORT.history);
  history.slice(0, expanded.has("history") ? shown : SHORT.history).forEach((h) => {
    const started = new Date(h.started);
    const warnings = h.warnings || [];
    const run = el("details", `run ${h.ok ? "" : "failed"} ${h.ok && warnings.length ? "warned" : ""}`);
    run.open = openRuns.has(h.started);
    run.addEventListener("toggle", () => {
      if (run.open) openRuns.add(h.started); else openRuns.delete(h.started);
    });
    const time = started.toLocaleTimeString(lang, { hour: "2-digit", minute: "2-digit" });
    const when = el("span", "run-time", started.toDateString() === today ? time
      : `${started.toLocaleDateString(lang, { day: "2-digit", month: "2-digit" })} ${time}`);
    const head = el("div", "run-body");
    head.appendChild(el("div", "run-head", t(`kind_${h.kind}`)
      + (h.dry_run ? ` · ${t("test")}` : "") + (h.seconds !== undefined ? ` · ${h.seconds}s` : "")));
    head.appendChild(runSummary(h, warnings));
    const summary = el("summary");
    summary.append(when, head);

    const details = el("div", "run-details");
    const texts = h.results && h.results.length && h.lines.length === h.results.length
      ? h.results.map((r) => (r.error ? `${r.library}: ${r.error}` : format(t(`log_${h.kind}`), r)))
      : h.lines;
    texts.forEach((l) => details.appendChild(el("div", "run-line", l)));
    warnings.forEach((w) => details.appendChild(el("div", "run-line run-warn", `⚠ ${format(t(`warn_${w.code}`), w)}`)));
    run.append(summary, details);
    box.appendChild(run);
  });
}

function renderLibraryButtons() {
  const box = $("#rows-library");
  box.innerHTML = "";
  if (!libraries.some((l) => l.key === rowsLibrary)) rowsLibrary = libraries.length ? libraries[0].key : "";
  libraries.forEach((l) => {
    const b = el("button", "", l.title);
    b.type = "button";
    b.setAttribute("aria-pressed", String(l.key === rowsLibrary));
    b.onclick = () => { rowsLibrary = l.key; renderLibraryButtons(); renderRows(); };
    box.appendChild(b);
  });
}

async function renderRows() {
  if (!rowsLibrary) return;
  lastRows = await api(`/api/libraries/${rowsLibrary}/rows`).catch(() => []);
  drawRows();
}

function drawRows() {
  const visible = lastRows.filter((r) => r.recommended || r.home || r.shared);

  // One scrolling row like in Plex; "show all" wraps it into a grid.
  const wall = $("#on-air");
  wall.innerHTML = "";
  const collections = visible.filter((r) => r.collection);
  wall.classList.toggle("expanded", expanded.has("on-air"));
  const toggle = $("#on-air-toggle");
  toggle.hidden = collections.length < 8;
  toggle.textContent = expanded.has("on-air") ? t("show_row") : format(t("show_all"), { n: collections.length });
  if (!collections.length) wall.appendChild(el("p", "muted", t("nothing_on_air")));
  collections.forEach((r) => {
    const item = el("figure", "on-air-item");
    const caption = el("figcaption");
    caption.append(el("span", "on-air-title", r.title),
      el("span", "on-air-where", CHANNELS.filter(([flag]) => r[flag]).map(([, key]) => t(key)).join(", ")));
    item.append(posterImage(r, "poster big"), caption);
    wall.appendChild(item);
  });

  // Plex keeps one order per library; each channel shows the rows switched on for it.
  const guide = $("#guide");
  guide.innerHTML = "";
  const columns = CHANNELS.map(([flag]) => visible.filter((r) => r[flag]));
  guide.appendChild(el("span", "guide-head"));
  CHANNELS.forEach(([, key]) => guide.appendChild(el("span", "guide-head", t(key))));
  const slots = Math.max(0, ...columns.map((c) => c.length));
  setMore("guide", slots, SHORT.guide);
  for (let i = 0; i < (expanded.has("guide") ? slots : Math.min(slots, SHORT.guide)); i++) {
    guide.appendChild(el("span", "guide-slot", String(i + 1).padStart(2, "0")));
    columns.forEach((column) => {
      const r = column[i];
      const cell = el("div", `guide-cell${r && !r.collection ? " builtin" : ""}`);
      if (r) cell.append(posterImage(r, "poster"), el("span", "guide-title", r.title));
      guide.appendChild(cell);
    });
  }
}

async function renderOverview(history) {
  const box = $("#overview");
  const pill = $("#air-pill");
  if (!settings.connected) { box.innerHTML = ""; pill.hidden = true; return; }
  const libs = await api("/api/overview").catch(() => null);
  if (!libs) return;
  const onAir = libs.some((l) => l.enabled);
  pill.hidden = false;
  pill.className = `air-pill ${settings.dry_run ? "test" : onAir ? "on" : ""}`;
  pill.textContent = t(settings.dry_run ? "air_test" : onAir ? "air_on" : "air_off");
  box.innerHTML = "";
  libs.forEach((l) => {
    const tile = el("button", `tile ${l.enabled ? "" : "off"}`);
    tile.type = "button";
    const head = el("div", "tile-head");
    head.append(el("strong", "", l.title), el("span", `pill ${l.enabled ? "on" : ""}`, t(l.enabled ? "rotation_on" : "rotation_off")));
    const counts = el("div", "tile-counts");
    CHANNELS.forEach(([k, label]) => {
      const c = el("div");
      c.append(el("b", "", l[k]), el("small", "", t(label)));
      counts.appendChild(c);
    });
    const last = history.find((h) => h.kind === "rotate" && (h.results || []).some((r) => r.library === l.title));
    const foot = el("div", "tile-foot");
    if (last) {
      const r = last.results.find((x) => x.library === l.title);
      foot.textContent = `${t("last_run")}: ${new Date(last.started).toLocaleString(lang)}` + (r.error ? ` · ${t("failed")}` : "");
      if (r.error) foot.classList.add("error-text");
    } else {
      foot.textContent = `${t("last_run")}: –`;
    }
    tile.append(head, counts, foot);
    // The counts are Plex's current state. In test mode Plex keeps it, so show what is set as well.
    const target = l.target || {};
    if (settings.dry_run && l.enabled && CHANNELS.some(([k]) => target[k] !== l[k])) {
      tile.appendChild(el("div", "tile-foot", format(t("tile_dry_target"),
        { rec: target.recommended, home: target.home, shared: target.shared })));
    }
    tile.onclick = () => {
      showTab("libraries");
      if ($("#tab-libraries").hidden) return;
      $("#library-select").value = l.key;
      fillLibraryForm();
    };
    box.appendChild(tile);
  });
}

async function runNow(kind) {
  try {
    await api(`/api/run/${kind}`, { method: "POST" });
    notify(t("started"));
    setTimeout(refreshStatus, 500);
  } catch (e) { notify(e.message, true); }
}

// --- preview ---------------------------------------------------------------------

const isoDay = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
const newSeed = () => Math.floor(Math.random() * 1e9);
let previewDay = "";
let previewSeed = newSeed();
let previewLibrary = "";
let previewJump = "";
let lastPreview = null;
const KIND_BADGE = { seasonal: "kind_seasonal", always: "kind_always", boost: "kind_boost", random: "kind_random", untouched: "kind_untouched" };

// Day of the year (0..364) of an "MM-DD", on a year without 29 February.
function yearDay(mmdd) {
  const [m, d] = mmdd.split("-").map(Number);
  return Math.round((Date.UTC(2027, m - 1, Math.min(d, m === 2 ? 28 : d)) - Date.UTC(2027, 0, 1)) / 864e5);
}

function inSeason(mmdd, start, end) {
  return start <= end ? start <= mmdd && mmdd <= end : mmdd >= start || mmdd <= end;
}

// The next day, from today on, when a season shows in full: its last day.
function seasonJump(season) {
  const now = new Date();
  const [m, d] = season.end.split("-").map(Number);
  let at = new Date(now.getFullYear(), m - 1, d);
  if (at < new Date(now.getFullYear(), now.getMonth(), now.getDate())) at = new Date(now.getFullYear() + 1, m - 1, d);
  return isoDay(at);
}

function seasonDate(mmdd) {
  const [m, d] = mmdd.split("-").map(Number);
  return new Date(2027, m - 1, d).toLocaleDateString(lang, { day: "numeric", month: "numeric" });
}

function renderPreviewLibraries() {
  const box = $("#preview-library");
  box.innerHTML = "";
  if (!libraries.some((l) => l.key === previewLibrary)) {
    previewLibrary = (libraries.find((l) => l.settings.enabled) || libraries[0] || {}).key || "";
  }
  box.hidden = libraries.length < 2;
  libraries.forEach((l) => {
    const b = el("button", "", l.title);
    b.type = "button";
    b.setAttribute("aria-pressed", String(l.key === previewLibrary));
    b.onclick = () => { previewLibrary = l.key; loadPreview(); };
    box.appendChild(b);
  });
}

async function loadPreview() {
  if (!previewDay) previewDay = isoDay(new Date());
  renderPreviewLibraries();
  if (!previewLibrary) return;
  try {
    lastPreview = await api(`/api/libraries/${previewLibrary}/preview?day=${previewDay}&seed=${previewSeed}`);
  } catch (e) { notify(e.message, true); return; }
  drawPreview();
}

function drawPreview() {
  const p = lastPreview;
  if (!p) return;
  const day = new Date(`${p.date}T12:00:00`);
  const mmdd = p.date.slice(5);
  $("#preview-title").textContent = format(t("preview_for"), {
    date: day.toLocaleDateString(lang, { weekday: "long", day: "numeric", month: "long", year: "numeric" }),
  });
  $("#preview-date").value = p.date;
  $("#preview-off").hidden = p.enabled;

  // Quick jumps: today and every season.
  const jumps = $("#preview-jumps");
  jumps.innerHTML = "";
  const today = isoDay(new Date());
  const options = [{ label: t("today"), day: today }, ...p.seasons.map((s) => ({ label: s.title, day: seasonJump(s) }))];
  // Seasons can end on the same day; the one picked last stays marked.
  const pressed = options.find((j) => j.label === previewJump && j.day === p.date) || options.find((j) => j.day === p.date);
  options.forEach((j) => {
    const b = el("button", "", j.label);
    b.type = "button";
    b.setAttribute("aria-pressed", String(j === pressed));
    b.onclick = () => { previewDay = j.day; previewJump = j.label; loadPreview(); };
    jumps.appendChild(b);
  });

  // Year bar: one line per season, the chosen day as a line across.
  const bar = $("#year-bar");
  bar.hidden = !p.seasons.length;
  bar.innerHTML = "";
  if (p.seasons.length) {
    const grid = el("div", "year-grid");
    grid.appendChild(el("span"));
    const months = el("div", "year-months");
    for (let m = 0; m < 12; m++) months.appendChild(el("span", "", new Date(2027, m, 1).toLocaleDateString(lang, { month: "short" })));
    grid.appendChild(months);
    const pos = (n) => `${(n / 365) * 100}%`;
    p.seasons.forEach((s) => {
      grid.appendChild(el("span", "year-name", s.by === "label" ? `${t("label_short")} ${s.title}` : s.title));
      const track = el("div", "year-track");
      const active = inSeason(mmdd, s.start, s.end);
      const a = yearDay(s.start);
      const b = yearDay(s.end) + 1;
      const parts = a < b ? [[a, b]] : [[0, b], [a, 365]];
      parts.forEach(([from, to]) => {
        const seg = el("span", `year-seg${active ? " on" : ""}`);
        seg.style.left = pos(from);
        seg.style.width = `max(8px, ${pos(to - from)})`;
        seg.title = `${seasonDate(s.start)} – ${seasonDate(s.end)}`;
        track.appendChild(seg);
      });
      grid.appendChild(track);
    });
    const marker = el("span", "year-now");
    marker.style.left = pos(yearDay(mmdd) + 0.5);
    const markerLane = el("div", "year-marker");
    markerLane.appendChild(marker);
    grid.appendChild(markerLane);
    bar.appendChild(grid);
  }

  // The three columns, like the guide on the status page, with what is fixed and what is drawn.
  const guide = $("#preview-guide");
  guide.innerHTML = "";
  const visible = p.rows.filter((r) => r.recommended || r.home || r.shared);
  const columns = CHANNELS.map(([flag]) => visible.filter((r) => r[flag]));
  guide.appendChild(el("span", "guide-head"));
  CHANNELS.forEach(([, key]) => guide.appendChild(el("span", "guide-head", t(key))));
  const slots = Math.max(0, ...columns.map((c) => c.length));
  setMore("preview", slots, SHORT.guide);
  for (let i = 0; i < (expanded.has("preview") ? slots : Math.min(slots, SHORT.guide)); i++) {
    guide.appendChild(el("span", "guide-slot", String(i + 1).padStart(2, "0")));
    columns.forEach((column) => {
      const r = column[i];
      const cell = el("div", `guide-cell${r && !r.collection ? " builtin" : ""}${r && r.kind === "random" ? " drawn" : ""}`);
      if (r) {
        cell.append(posterImage(r, "poster"), el("span", "guide-title", r.title));
        if (KIND_BADGE[r.kind]) cell.appendChild(el("span", `kind kind-${r.kind}`, t(KIND_BADGE[r.kind])));
      }
      guide.appendChild(cell);
    });
  }

  // Different from today, and the drawn places.
  const diff = $("#preview-diff");
  diff.innerHTML = "";
  const until = (x) => (x.until ? new Date(`${x.until}T12:00:00`).toLocaleDateString(lang, { day: "numeric", month: "numeric" }) : x.end ? seasonDate(x.end) : "");
  p.added.forEach((x) => {
    const li = el("li", "plus");
    li.append(el("span", "sign", "+"), el("span", "diff-title", x.title));
    if (until(x)) li.appendChild(el("small", "", format(t("until_date"), { date: until(x) })));
    diff.appendChild(li);
  });
  p.removed.forEach((x) => {
    const li = el("li", "minus");
    li.append(el("span", "sign", "−"), el("span", "diff-title", x.title));
    if (x.start) li.appendChild(el("small", "", format(t("from_date"), { date: seasonDate(x.start) })));
    diff.appendChild(li);
  });
  if (!p.added.length && !p.removed.length) diff.appendChild(el("li", "muted", t(p.date === today ? "preview_is_today" : "preview_same")));
  $("#preview-random").textContent = format(t("preview_random_text"), { n: p.random.picked, pool: p.random.pool })
    + (p.selection === "fair" ? ` ${t(p.date === today ? "preview_fair_today" : "preview_fair_later")}` : "");
  $("#preview-redraw").disabled = !p.random.picked;
}

// --- libraries -----------------------------------------------------------------

async function loadLibraries() {
  if (!settings.connected) { libraries = []; fillLibraryForm(); return; }
  try { libraries = await api("/api/libraries"); } catch (e) { notify(e.message, true); return; }
  const select = $("#library-select");
  const current = select.value;
  select.innerHTML = "";
  libraries.forEach((l) => select.add(new Option(l.title, l.key)));
  if (current) select.value = current;
  renderLibraryButtons();
  fillLibraryForm();
}

let collections = [];
let statsSince = null;
let labelRules = []; // [{label, mode, start, end}], edited in "Advanced rules"
const collectionModes = new Map(); // lower-case title -> "random" | "always" | "never" | "seasonal" | "untouched"
const seasons = new Map(); // lower-case title -> { start: "MM-DD", end: "MM-DD" }
const boosts = new Map(); // lower-case title -> "YYYY-MM-DD", shown by hand up to and including that day
const MODES = ["random", "always", "seasonal", "never", "untouched"];
const BOOST_DAYS = [1, 3, 7, 14, 30];

async function fillLibraryForm() {
  const lib = libraries.find((l) => l.key === $("#library-select").value);
  const form = $("#library-form");
  form.hidden = !lib;
  if (!lib) return;
  dirty.delete("library-form");
  const s = lib.settings;
  for (const name of ["recommended", "home", "shared", "min_items"]) form.elements[name].value = s[name];
  for (const name of ["enabled", "shuffle_order", "shuffle_items"]) form.elements[name].checked = s[name];
  form.elements.exclude.value = s.exclude.join("\n");
  $("#quota-rows").innerHTML = "";
  s.quotas.forEach(addQuotaRow);

  collectionModes.clear();
  s.always_visible.forEach((title) => collectionModes.set(title.toLowerCase(), "always"));
  s.never.forEach((title) => collectionModes.set(title.toLowerCase(), "never"));
  s.untouched.forEach((title) => collectionModes.set(title.toLowerCase(), "untouched"));
  setBoosts(s.boosts);
  labelRules = s.label_rules.map((r) => ({ ...r }));
  seasons.clear();
  s.seasonal.forEach((x) => {
    collectionModes.set(x.title.toLowerCase(), "seasonal");
    seasons.set(x.title.toLowerCase(), { start: x.start, end: x.end });
  });
  form.elements.automatic_max.value = s.automatic_max ?? "";
  form.elements.automatic_max_home.value = s.automatic_max_home ?? "";
  const data = await api(`/api/libraries/${lib.key}/collections`).catch(() => ({ collections: [], since: null }));
  collections = data.collections;
  statsSince = data.since;
  renderLabelRules();
  renderCollections();
}

function today() {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

function setBoosts(list) {
  boosts.clear();
  list.filter((b) => b.until >= today()).forEach((b) => boosts.set(b.title.toLowerCase(), b.until));
}

const hasLabel = (c, label) => c.labels.some((l) => l.toLowerCase() === label.trim().toLowerCase());
const ruleFor = (c) => labelRules.find((r) => r.label.trim() && hasLabel(c, r.label));
const shortDate = (iso) => new Date(iso).toLocaleDateString(lang, { day: "numeric", month: "short" });

// Same order as the server: shown by hand, then the collection's own mode, then a label rule.
function effectiveMode(c) {
  if (boosts.has(c.title.toLowerCase())) return "boost";
  const own = collectionModes.get(c.title.toLowerCase());
  if (own) return own;
  const rule = ruleFor(c);
  return rule ? rule.mode : "random";
}

function collectionStatus(c, form) {
  const mode = effectiveMode(c);
  if (mode !== "random") return mode;
  if (c.items < (+form.elements.min_items.value || 0)) return "too_small";
  if (lines(form.elements.exclude.value).some((w) => matchesWord(c.title, w))) return "excluded";
  return "random";
}

function renderCollections() {
  const form = $("#library-form");
  const filter = $("#collection-filter").value.trim().toLowerCase();
  const body = $("#collections");
  body.innerHTML = "";
  const counts = { random: 0, always: 0, never: 0, seasonal: 0, too_small: 0, excluded: 0, untouched: 0, boost: 0 };
  const sort = $("#collection-sort").value;
  const sorted = sort === "title" ? collections
    : [...collections].sort((a, b) => (sort === "least" ? a.shown - b.shown : b.shown - a.shown) || a.title.localeCompare(b.title));
  sorted.forEach((c) => {
    const status = collectionStatus(c, form);
    counts[status] += 1;
    if (filter && !c.title.toLowerCase().includes(filter)) return;
    const tr = document.createElement("tr");
    if (status === "too_small" || status === "excluded" || status === "never") tr.className = "out";
    if (status === "always" || status === "seasonal" || status === "boost") tr.className = "always";
    if (status === "untouched") tr.className = "untouched";
    const name = document.createElement("td");
    const title = document.createElement("span");
    title.className = "coll-title";
    title.textContent = c.title;
    const info = document.createElement("small");
    info.className = "muted-cell";
    const rule = !collectionModes.has(c.title.toLowerCase()) && ruleFor(c);
    info.textContent = [c.items, c.smart ? t("smart") : "", c.automatic ? t("automatic") : "",
      ["too_small", "excluded"].includes(status) ? t(status) : "",
      rule ? format(t("by_label"), { label: rule.label, mode: t(`mode_${rule.mode}`) }) : "",
      c.shown ? format(t("shown_times"), { n: c.shown, date: shortDate(c.last) }) : t("never_shown")]
      .filter((x) => x !== "").join(" · ");
    name.append(title, " ", info);
    if (collectionModes.get(c.title.toLowerCase()) === "seasonal") name.appendChild(seasonEditor(seasons.get(c.title.toLowerCase())));
    const boostCell = document.createElement("td");
    boostCell.appendChild(boostSelect(c));
    const modeCell = document.createElement("td");
    const select = document.createElement("select");
    select.setAttribute("aria-label", t("mode"));
    MODES.forEach((m) => select.add(new Option(t(`mode_${m}`), m)));
    select.value = collectionModes.get(c.title.toLowerCase()) || "random";
    select.onchange = () => {
      const key = c.title.toLowerCase();
      if (select.value === "random") collectionModes.delete(key);
      else collectionModes.set(key, select.value);
      if (select.value === "seasonal" && !seasons.has(key)) seasons.set(key, { start: "12-01", end: "12-31" });
      renderCollections();
    };
    modeCell.appendChild(select);
    tr.append(name, boostCell, modeCell);
    body.appendChild(tr);
  });
  const automatic = collections.filter((c) => c.automatic).length;
  $("#automatic-field").hidden = automatic === 0;
  $("#automatic-hint").textContent = format(t("automatic_hint"), { count: automatic });
  const pool = counts.random + counts.always + counts.seasonal + counts.boost;
  const neverShown = collections.filter((c) => !c.shown && ["random", "always", "seasonal"].includes(collectionStatus(c, form))).length;
  $("#pool-summary").textContent = `${format(t("pool_summary"), { pool, total: collections.length })} `
    + format(t("pool_details"), { small: counts.too_small, excluded: counts.excluded, never: counts.never })
    + (counts.untouched ? ` ${format(t("pool_untouched"), { n: counts.untouched })}` : "")
    + (statsSince ? ` ${format(t("pool_never_shown"), { n: neverShown, date: shortDate(statsSince) })}` : "");
}

// "Show for X days": saved right away, independent of the form.
function boostSelect(c) {
  const select = document.createElement("select");
  select.className = "boost";
  select.setAttribute("aria-label", t("boost"));
  const until = boosts.get(c.title.toLowerCase());
  select.add(new Option(until ? format(t("boost_until"), { date: shortDate(until) }) : t("boost"), ""));
  BOOST_DAYS.forEach((d) => select.add(new Option(format(t(d === 1 ? "boost_day" : "boost_days"), { n: d }), d)));
  if (until) select.add(new Option(t("boost_stop"), 0));
  select.classList.toggle("active", Boolean(until));
  select.onchange = async () => {
    if (select.value === "") return;
    const key = $("#library-select").value;
    try {
      const list = await api(`/api/libraries/${key}/boost`, { method: "POST", body: { title: c.title, days: +select.value } });
      libraries.find((l) => l.key === key).settings.boosts = list;
      setBoosts(list);
      notify(+select.value ? format(t("boost_done"), { title: c.title }) : format(t("boost_stopped"), { title: c.title }));
    } catch (e) { notify(e.message, true); }
    renderCollections();
  };
  return select;
}

function renderLabelRules() {
  const box = $("#label-rules");
  box.innerHTML = "";
  const known = [...new Set(collections.flatMap((c) => c.labels))].sort((a, b) => a.localeCompare(b));
  $("#known-labels").innerHTML = "";
  known.forEach((l) => $("#known-labels").appendChild(new Option(l)));
  $("#labels-hint").textContent = known.length ? format(t("labels_known"), { labels: known.join(", ") }) : t("labels_none");
  labelRules.forEach((rule, i) => {
    const row = el("div", "label-rule");
    const input = el("input");
    input.value = rule.label;
    input.setAttribute("list", "known-labels");
    input.placeholder = t("label");
    input.setAttribute("aria-label", t("label"));
    input.oninput = () => { rule.label = input.value; renderCollections(); };
    const mode = el("select");
    mode.setAttribute("aria-label", t("mode"));
    MODES.filter((m) => m !== "random").forEach((m) => mode.add(new Option(t(`mode_${m}`), m)));
    mode.value = rule.mode;
    mode.onchange = () => { rule.mode = mode.value; renderLabelRules(); renderCollections(); };
    const remove = el("button", "quota-remove", "×");
    remove.type = "button";
    remove.title = t("quota_remove");
    remove.onclick = () => { labelRules.splice(i, 1); dirty.add("library-form"); renderLabelRules(); renderCollections(); };
    row.append(input, mode, remove);
    if (rule.mode === "seasonal") row.appendChild(seasonEditor(rule));
    box.appendChild(row);
  });
}

function seasonEditor(season) {
  const box = document.createElement("div");
  box.className = "season";
  const months = [...Array(12)].map((_, i) => new Date(2000, i, 1).toLocaleString(lang, { month: "short" }));
  const part = (field) => {
    const [month, day] = season[field].split("-").map(Number);
    const daySelect = document.createElement("select");
    for (let d = 1; d <= 31; d++) daySelect.add(new Option(d, d));
    daySelect.value = day;
    const monthSelect = document.createElement("select");
    months.forEach((name, i) => monthSelect.add(new Option(name, i + 1)));
    monthSelect.value = month;
    const update = () => {
      season[field] = `${String(monthSelect.value).padStart(2, "0")}-${String(daySelect.value).padStart(2, "0")}`;
    };
    daySelect.onchange = update;
    monthSelect.onchange = update;
    return [daySelect, monthSelect];
  };
  box.append(t("season_from"), " ", ...part("start"), " ", t("season_to"), " ", ...part("end"));
  return box;
}

function titlesWithMode(mode) {
  return collections.filter((c) => collectionModes.get(c.title.toLowerCase()) === mode).map((c) => c.title);
}

function addQuotaRow(quota = { match: "", max: 10, min: 0, by: "title" }) {
  const row = document.createElement("div");
  row.className = "quota-row";
  row.innerHTML = `<select class="quota-by"></select><input class="quota-match" type="text" list="known-labels">`
    + `<label class="quota-num"><small></small><input class="quota-min" type="number" min="0"></label>`
    + `<label class="quota-num"><small></small><input class="quota-max" type="number" min="0"></label>`
    + `<button type="button" class="quota-remove">×</button>`;
  const by = row.querySelector(".quota-by");
  [["title", "quota_by_title"], ["label", "quota_by_label"]].forEach(([v, k]) => by.add(new Option(t(k), v)));
  by.value = quota.by || "title";
  by.setAttribute("aria-label", t("quota_by"));
  row.querySelector(".quota-match").value = quota.match;
  row.querySelector(".quota-match").placeholder = t(by.value === "label" ? "label" : "quota_match");
  by.onchange = () => { row.querySelector(".quota-match").placeholder = t(by.value === "label" ? "label" : "quota_match"); };
  row.querySelector(".quota-match").setAttribute("aria-label", t("quota_match"));
  const [minLabel, maxLabel] = row.querySelectorAll(".quota-num small");
  minLabel.textContent = t("quota_min");
  maxLabel.textContent = t("quota_max");
  row.querySelector(".quota-min").value = quota.min || 0;
  row.querySelector(".quota-max").value = quota.max;
  row.querySelector(".quota-remove").title = t("quota_remove");
  row.querySelector(".quota-remove").onclick = () => { row.remove(); dirty.add("library-form"); };
  $("#quota-rows").appendChild(row);
}

async function saveLibrary(ev) {
  ev.preventDefault();
  const form = ev.target;
  const key = $("#library-select").value;
  const quotas = [...document.querySelectorAll(".quota-row")].map((row) => ({
    match: row.querySelector(".quota-match").value.trim(),
    by: row.querySelector(".quota-by").value,
    min: parseInt(row.querySelector(".quota-min").value, 10) || 0,
    max: parseInt(row.querySelector(".quota-max").value, 10),
  })).filter((q) => q.match && q.max >= 0);
  const body = {
    enabled: form.elements.enabled.checked,
    recommended: +form.elements.recommended.value,
    home: +form.elements.home.value,
    shared: +form.elements.shared.value,
    min_items: +form.elements.min_items.value,
    exclude: lines(form.elements.exclude.value),
    always_visible: titlesWithMode("always"),
    never: titlesWithMode("never"),
    untouched: titlesWithMode("untouched"),
    label_rules: labelRules.filter((r) => r.label.trim()).map((r) => ({ ...r, label: r.label.trim() })),
    seasonal: titlesWithMode("seasonal").map((title) => ({ title, ...seasons.get(title.toLowerCase()) })),
    quotas,
    automatic_max: form.elements.automatic_max.value === "" ? null : +form.elements.automatic_max.value,
    automatic_max_home: form.elements.automatic_max_home.value === "" ? null : +form.elements.automatic_max_home.value,
    shuffle_order: form.elements.shuffle_order.checked,
    shuffle_items: form.elements.shuffle_items.checked,
  };
  try {
    const saved = await api(`/api/libraries/${key}`, { method: "PUT", body });
    libraries.find((l) => l.key === key).settings = saved;
    markSaved(form);
  } catch (e) { notify(e.message, true); }
}

// --- settings ------------------------------------------------------------------

function fillSettingsForm() {
  const form = $("#settings-form");
  for (const name of ["rotation_interval_minutes", "shuffle_interval_minutes", "items_to_front", "repeat_block_runs",
    "rotation_schedule", "shuffle_schedule", "selection"]) {
    form.elements[name].value = settings[name];
  }
  scheduleTimes.rotation = (settings.rotation_times || []).map((x) => ({ ...x, days: [...x.days] }));
  scheduleTimes.shuffle = (settings.shuffle_times || []).map((x) => ({ ...x, days: [...x.days] }));
  renderSchedules();
  if (!pinnedRows.length) pinnedRows = settings.pinned_rows.map((key) => ({ key, checked: true }));
  renderPinned();
  form.elements.dry_run.checked = settings.dry_run;
  form.elements.pinned_home.checked = settings.pinned_home;
  form.elements.pinned_shared.checked = settings.pinned_shared;
  form.elements.discord_webhook.value = settings.discord_webhook;
  form.elements.notify_success.checked = settings.notify_success;
  form.elements.visible_label.value = settings.visible_label;
  $("#connected-card").hidden = !settings.connected;
  $("#connected-url").textContent = settings.plex_url;
}

let pinnedRows = []; // [{key, title, checked}] in display order
let builtinKnown = false; // true once Plex has told us which built-in rows it has

async function loadBuiltinRows() {
  const builtin = settings.connected ? await api("/api/builtin-rows").catch(() => []) : [];
  const titles = new Map(builtin.map((r) => [r.key, r.title]));
  builtinKnown = builtin.length > 0;
  // Saved rows first, in their order; then the other built-in rows Plex knows.
  pinnedRows = settings.pinned_rows.map((key) => ({ key, title: titles.get(key), checked: true }));
  builtin.forEach((r) => {
    if (!pinnedRows.some((p) => p.key === r.key)) pinnedRows.push({ key: r.key, title: r.title, checked: false });
  });
  renderPinned();
}

function renderPinned() {
  const list = $("#pinned-list");
  list.innerHTML = "";
  // Saved rows this server does not have (e.g. the defaults "inprogress" and "ondeck") stay saved
  // and take effect if Plex shows them later, but are not listed.
  const shown = pinnedRows.filter((row) => row.title || !builtinKnown);
  shown.forEach((row, i) => {
    const li = document.createElement("li");
    const label = document.createElement("label");
    label.className = "check";
    const box = document.createElement("input");
    box.type = "checkbox";
    box.checked = row.checked;
    box.onchange = () => { row.checked = box.checked; };
    const text = document.createElement("span");
    text.textContent = row.title || row.key;
    if (!row.title) {
      const hint = document.createElement("small");
      hint.className = "muted";
      hint.textContent = ` (${t("builtin_unknown")})`;
      text.appendChild(hint);
    }
    label.append(box, text);
    const buttons = document.createElement("span");
    buttons.className = "order-buttons";
    [["↑", -1, "move_up"], ["↓", 1, "move_down"]].forEach(([symbol, dir, key]) => {
      const b = document.createElement("button");
      b.type = "button";
      b.textContent = symbol;
      b.title = t(key);
      b.setAttribute("aria-label", t(key));
      b.disabled = i + dir < 0 || i + dir >= shown.length;
      b.onclick = () => {
        const a = pinnedRows.indexOf(row);
        const other = pinnedRows.indexOf(shown[i + dir]);
        [pinnedRows[a], pinnedRows[other]] = [pinnedRows[other], pinnedRows[a]];
        dirty.add("settings-form");
        renderPinned();
      };
      buttons.appendChild(b);
    });
    li.append(label, buttons);
    list.appendChild(li);
  });
}

// Fixed times per job: [{days: [0..6], time: "HH:MM"}], 0 = Monday.
const scheduleTimes = { rotation: [], shuffle: [] };
const WEEKDAYS = [0, 1, 2, 3, 4, 5, 6];

function weekdayName(day, style = "short") {
  // 2024-01-01 was a Monday.
  return new Date(2024, 0, 1 + day).toLocaleDateString(lang, { weekday: style });
}

function renderSchedules() {
  document.querySelectorAll(".schedule").forEach((box) => {
    const job = box.dataset.job;
    const mode = box.querySelector("select").value;
    box.querySelector(".when-interval").hidden = mode !== "interval";
    box.querySelector(".when-times").hidden = mode !== "times";
    const list = box.querySelector(".time-rows");
    list.innerHTML = "";
    scheduleTimes[job].forEach((entry, i) => {
      const row = el("div", "time-row");
      const days = el("div", "days");
      WEEKDAYS.forEach((d) => {
        const b = el("button", "day", weekdayName(d));
        b.type = "button";
        b.title = weekdayName(d, "long");
        b.setAttribute("aria-pressed", String(entry.days.includes(d)));
        b.onclick = () => {
          const on = entry.days.includes(d);
          if (on && entry.days.length === 1) return; // at least one day
          entry.days = on ? entry.days.filter((x) => x !== d) : [...entry.days, d].sort();
          dirty.add("settings-form");
          renderSchedules();
        };
        days.appendChild(b);
      });
      const time = el("input");
      time.type = "time";
      time.value = entry.time;
      time.required = true;
      time.setAttribute("aria-label", t("time"));
      time.onchange = () => { if (time.value) entry.time = time.value; };
      const remove = el("button", "remove", "×");
      remove.type = "button";
      remove.title = t("quota_remove");
      remove.setAttribute("aria-label", t("quota_remove"));
      remove.onclick = () => { scheduleTimes[job].splice(i, 1); dirty.add("settings-form"); renderSchedules(); };
      row.append(days, time, remove);
      list.appendChild(row);
    });
    if (!scheduleTimes[job].length) list.appendChild(el("p", "muted", t("times_none")));
  });
}

async function saveSettings(ev) {
  ev.preventDefault();
  const form = ev.target;
  try {
    settings = await api("/api/settings", { method: "PUT", body: {
      rotation_interval_minutes: +form.elements.rotation_interval_minutes.value,
      shuffle_interval_minutes: +form.elements.shuffle_interval_minutes.value,
      rotation_schedule: form.elements.rotation_schedule.value,
      shuffle_schedule: form.elements.shuffle_schedule.value,
      rotation_times: scheduleTimes.rotation,
      shuffle_times: scheduleTimes.shuffle,
      selection: form.elements.selection.value,
      items_to_front: +form.elements.items_to_front.value,
      repeat_block_runs: +form.elements.repeat_block_runs.value,
      pinned_rows: pinnedRows.filter((r) => r.checked).map((r) => r.key),
      pinned_home: form.elements.pinned_home.checked,
      pinned_shared: form.elements.pinned_shared.checked,
      dry_run: form.elements.dry_run.checked,
      discord_webhook: form.elements.discord_webhook.value.trim(),
      notify_success: form.elements.notify_success.checked,
      visible_label: form.elements.visible_label.value.trim(),
    } });
    markSaved(form);
  } catch (e) {
    const known = { invalid_webhook: "discord_invalid", invalid_label: "label_invalid" };
    notify(known[e.message] ? t(known[e.message]) : e.message, true);
  }
}

async function setLanguage(value) {
  lang = value;
  applyTexts();
  settings = await api("/api/settings", { method: "PUT", body: { language: lang } }).catch(() => settings);
  renderPinned();
  if (collections.length) renderCollections();
  refreshStatus();
}

async function testNotification() {
  if (dirty.has("settings-form")) { notify(t("notify_save_first"), true); return; }
  try {
    await api("/api/notify/test", { method: "POST" });
    notify(t("notify_sent"));
  } catch (e) { notify(e.message === "no_webhook" ? t("notify_save_first") : e.message, true); }
}

async function resetPlex() {
  if (!confirm(t("reset_confirm"))) return;
  const button = $("#reset");
  button.disabled = true;
  try {
    const result = await api("/api/reset", { method: "POST" });
    notify(result.results.length ? t("reset_done") : t("reset_none"), !result.ok);
    await loadLibraries();
  } catch (e) { notify(e.message, true); }
  button.disabled = false;
}

// --- connection ----------------------------------------------------------------

async function afterConnect(result) {
  notify(`${t("connected_to")} ${result.server}`);
  settings = await api("/api/settings");
  fillSettingsForm();
  await loadLibraries();
  loadBuiltinRows();
  showTab("libraries");
}

async function plexLogin() {
  // Open the window right away, browsers block pop-ups opened after an await.
  const popup = window.open("", "plexauth", "width=600,height=700");
  try {
    const pin = await api("/api/plex/pin", { method: "POST" });
    popup.location = pin.auth_url;
    $("#plex-wait").hidden = false;
    for (let i = 0; i < 150; i++) {
      await new Promise((r) => setTimeout(r, 2000));
      const res = await api(`/api/plex/pin/${pin.id}`);
      if (res.done) {
        popup.close();
        $("#plex-wait").hidden = true;
        showServers(pin.id, res.servers);
        return;
      }
    }
  } catch (e) {
    popup.close();
    notify(e.message, true);
  }
  $("#plex-wait").hidden = true;
}

function showServers(pinId, servers) {
  const list = $("#server-list");
  list.innerHTML = "";
  servers.forEach((srv, index) => {
    srv.connections.forEach((c) => {
      const li = document.createElement("li");
      const b = document.createElement("button");
      b.textContent = `${srv.name} · ${c.uri}${c.local ? " (LAN)" : ""}`;
      b.onclick = async () => {
        try {
          await afterConnect(await api("/api/plex/server", { method: "POST", body: { pin_id: pinId, server: index, uri: c.uri } }));
        } catch (e) { notify(e.message, true); }
      };
      li.appendChild(b);
      list.appendChild(li);
    });
  });
  $("#servers").hidden = false;
}

async function connectManual(ev) {
  ev.preventDefault();
  const form = ev.target;
  try {
    await afterConnect(await api("/api/plex/manual", { method: "POST", body: {
      url: form.elements.url.value.trim(), token: form.elements.token.value.trim(),
    } }));
    form.reset();
  } catch (e) { notify(e.message, true); }
}

async function disconnect() {
  await api("/api/plex/disconnect", { method: "POST" });
  settings = await api("/api/settings");
  fillSettingsForm();
  await loadLibraries();
  showTab("connection");
}

// --- start ---------------------------------------------------------------------

async function init() {
  settings = await api("/api/settings");
  lang = settings.language in I18N ? settings.language : "en";
  applyTexts();
  fillSettingsForm();

  document.querySelectorAll("nav button").forEach((b) => b.addEventListener("click", () => showTab(b.dataset.tab)));
  document.querySelectorAll("[data-goto]").forEach((b) => b.addEventListener("click", () => showTab(b.dataset.goto)));
  document.querySelectorAll("[data-run]").forEach((b) => b.addEventListener("click", () => runNow(b.dataset.run)));
  document.querySelectorAll("[data-expand]").forEach((b) => b.addEventListener("click", () => {
    const name = b.dataset.expand;
    if (!expanded.delete(name)) expanded.add(name);
    if (name === "history") renderHistory(lastHistory);
    else if (name === "preview") drawPreview();
    else drawRows();
  }));
  $("#lang").addEventListener("change", (e) => setLanguage(e.target.value));
  let shownLibrary = "";
  $("#library-select").addEventListener("focus", (e) => { shownLibrary = e.target.value; });
  $("#library-select").addEventListener("change", (e) => {
    if (!confirmLeave()) { e.target.value = shownLibrary; return; }
    shownLibrary = e.target.value;
    fillLibraryForm();
  });
  for (const id of ["library-form", "settings-form"]) {
    const form = document.getElementById(id);
    // Searching, sorting and "show for X days" (saved right away) are no unsaved changes.
    const track = (e) => {
      if (!["collection-filter", "collection-sort"].includes(e.target.id) && !e.target.classList.contains("boost")) dirty.add(id);
    };
    form.addEventListener("input", track);
    form.addEventListener("change", track);
  }
  $("#add-quota").addEventListener("click", () => dirty.add("library-form"));
  window.addEventListener("beforeunload", (e) => { if (dirty.size) e.preventDefault(); });
  $("#library-form").addEventListener("submit", saveLibrary);
  $("#add-quota").addEventListener("click", () => addQuotaRow());
  $("#collection-filter").addEventListener("input", renderCollections);
  $("#collection-sort").addEventListener("change", renderCollections);
  $("#add-label-rule").addEventListener("click", () => {
    labelRules.push({ label: "", mode: "always", start: "12-01", end: "12-31" });
    dirty.add("library-form");
    renderLabelRules();
  });
  for (const name of ["min_items", "exclude"]) {
    $("#library-form").elements[name].addEventListener("input", renderCollections);
  }
  $("#settings-form").addEventListener("submit", saveSettings);
  document.querySelectorAll(".schedule select").forEach((select) => select.addEventListener("change", renderSchedules));
  document.querySelectorAll(".add-time").forEach((b) => b.addEventListener("click", () => {
    scheduleTimes[b.closest(".schedule").dataset.job].push({ days: [...WEEKDAYS], time: "04:00" });
    dirty.add("settings-form");
    renderSchedules();
  }));
  $("#preview-date").addEventListener("change", (e) => { if (e.target.value) { previewDay = e.target.value; loadPreview(); } });
  $("#preview-redraw").addEventListener("click", () => { previewSeed = newSeed(); loadPreview(); });
  $("#notify-test").addEventListener("click", testNotification);
  $("#manual-form").addEventListener("submit", connectManual);
  $("#plex-login").addEventListener("click", plexLogin);
  $("#disconnect").addEventListener("click", disconnect);
  $("#reset").addEventListener("click", resetPlex);

  api("/api/state").then((state) => { $("#no-login-banner").hidden = state.login; }).catch(() => {});
  await loadLibraries();
  loadBuiltinRows();
  const start = location.hash.slice(1);
  // Until Plex is connected, every other tab is empty.
  showTab(!settings.connected ? "connection"
    : ["status", "preview", "libraries", "settings", "connection"].includes(start) ? start : "status");
  setInterval(() => { if (!$("#tab-status").hidden) refreshStatus(); }, 15000);
  setInterval(tickCountdown, 1000);
}

init();
