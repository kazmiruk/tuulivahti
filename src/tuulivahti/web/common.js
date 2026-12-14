/* Shared helpers of the demo UI: navigation, API access, charts, attribution footer.
   Vanilla JS; charts by uPlot (MIT, vendored). Values from the API are inserted with textContent. */
"use strict";

const API = "/api/v1";
const PAGES = [
  ["index.html", "Data"], ["chain.html", "Wind chain"], ["forecast.html", "Forecast vs actual"],
  ["horizon.html", "Horizon combination"], ["savings.html", "Savings"], ["method.html", "Method and limits"],
];

function el(tag, attrs, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (key === "class") node.className = value; else node.setAttribute(key, value);
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

function buildNav(active) {
  const bar = el("header", { class: "top" }, el("span", { class: "brand" }, "Tuulivahti"));
  for (const [href, label] of PAGES) {
    if (href === "method.html") continue;
    bar.append(el("a", { href, class: href === active ? "active" : "" }, label));
  }
  bar.append(el("a", { href: "method.html", class: "limits" + (active === "method.html" ? " active" : "") },
    "Method and limits"));
  document.body.prepend(bar);
}

async function getJson(path, params) {
  const url = new URL(API + path, window.location.origin);
  for (const [key, value] of Object.entries(params || {})) {
    if (value === null || value === undefined || value === "") continue;
    if (Array.isArray(value)) value.forEach((v) => url.searchParams.append(key, v));
    else url.searchParams.set(key, value);
  }
  const response = await fetch(url);
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error((body.error || response.statusText) + (body.request_id ? " (request " + body.request_id + ")" : ""));
  return body;
}

const pad = (n) => String(n).padStart(2, "0");
function fmtTime(ms) {
  if (ms === null || ms === undefined) return "-";
  const d = new Date(ms);
  return `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())} ${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}`;
}
function fmtIso(iso) { return iso ? fmtTime(Date.parse(iso)) : "-"; }
function fmtDay(ms) { return fmtTime(ms).slice(0, 10); }
function fmtNum(x, digits = 1) {
  if (x === null || x === undefined || Number.isNaN(x)) return "-";
  return Number(x).toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits });
}
function fmtAge(minutes) {
  if (minutes === null || minutes === undefined) return "-";
  const m = Math.abs(minutes), sign = minutes < 0 ? "in " : "";
  if (m < 90) return `${sign}${Math.round(m)} min`;
  if (m < 2880) return `${sign}${(m / 60).toFixed(1)} h`;
  return `${sign}${(m / 1440).toFixed(1)} days`;
}
const dayInput = (ms) => fmtDay(ms);
const inputToIso = (value, endOfDay) => value ? `${value}T${endOfDay ? "23:59:59" : "00:00:00"}Z` : null;

function showError(container, error) {
  container.replaceChildren(el("div", { class: "banner" }, "Could not load: " + error.message));
}

/* One uPlot chart (time axis in UTC; with spec.xLabel the x values are plain numbers). spec: {title, x: [ms], series: [{label, values, color, dash, width, band: {to: index}}], unit, height}
   `band`: fill between this series and series number `to` (1-based among spec.series). null values are gaps. */
function drawChart(container, spec) {
  container.replaceChildren();
  const box = el("div", { class: "chart" }, el("h3", {}, spec.title));
  const holder = el("div", {});
  box.append(holder);
  container.append(box);
  if (!spec.x || spec.x.length === 0) { holder.append(el("p", { class: "note" }, "No data in this period.")); return null; }
  const numeric = !!spec.xLabel;
  const data = [spec.x.map((t) => (numeric ? t : t / 1000)), ...spec.series.map((s) => s.values)];
  const series = [{ label: numeric ? spec.xLabel : "UTC" }, ...spec.series.map((s) => ({
    label: s.label, stroke: s.color, width: s.width || 1.5, dash: s.dash, points: { show: !!s.points, size: 3 },
    spanGaps: false,
  }))];
  const bands = [];
  spec.series.forEach((s, i) => { if (s.band) bands.push({ series: [i + 1, s.band.to], fill: s.band.fill || "rgba(31,111,235,.15)" }); });
  const width = Math.max(320, holder.clientWidth || container.clientWidth || 900);
  return new uPlot({
    width, height: spec.height || 280, series, bands, tzDate: (ts) => uPlot.tzDate(new Date(ts * 1000), "UTC"),
    scales: { x: { time: !numeric }, ...(spec.yRange ? { y: { range: spec.yRange } } : {}) },
    axes: [numeric ? { label: spec.xLabel } : {}, { label: spec.unit || "" }], cursor: { drag: { x: true, y: false } },
  }, data, holder);
}

async function loadAttribution(container) {
  try {
    const body = await getJson("/attribution");
    const list = el("ul", {});
    for (const a of body.attribution) {
      list.append(el("li", {}, `${a.source}: ${a.attribution} (${a.licence}) `, el("a", { href: a.url }, a.url)));
    }
    container.replaceChildren(el("div", {}, "Data sources and attribution"), list,
      el("div", {}, "Local prototype: no authentication, not for publication. API description: ",
        el("a", { href: "/api/v1/docs" }, "/api/v1/docs"), "."));
  } catch (error) { showError(container, error); }
}

function initPage(active) {
  buildNav(active);
  const footer = el("footer", { class: "attr" });
  document.querySelector("main").append(footer);
  loadAttribution(footer);
}

function replayBanner(node, contains) {
  node.classList.toggle("hidden", !contains);
  node.textContent = contains
    ? "Replay: these forecasts were recomputed over the archive with parameters fitted only on earlier data. They are not live results."
    : "";
}

function table(headers, rows) {
  return el("table", {}, el("thead", {}, el("tr", {}, headers.map((h, i) => el("th", { class: i > 0 ? "num" : "" }, h)))), el("tbody", {}, rows));
}
