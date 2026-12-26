"use strict";

const form = document.querySelector("#controls");
const statusNode = document.querySelector("#status");
const source = form.elements.namedItem("source");
const product = form.elements.namedItem("product");
const labels = {v1: "V1 · quick status", naive: "Naive", optimistic: "Optimistic", queue: "Queue estimate", quote_crossing: "Quote crossing"};
const formatter = new Intl.NumberFormat(undefined, { maximumFractionDigits: 3 });
let current = null;
let selected = "queue";

function span(tag, value, className) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  element.textContent = value;
  return element;
}

function formatCoins(mills) {
  return mills === null ? "Unresolved" : formatter.format(mills / 1000);
}

function rows(selector, values, columns, empty) {
  const body = document.querySelector(selector);
  if (!values.length) {
    const row = document.createElement("tr");
    const cell = span("td", empty);
    cell.colSpan = columns;
    row.append(cell);
    body.replaceChildren(row);
    return;
  }
  body.replaceChildren(...values.map((fields) => {
    const row = document.createElement("tr");
    row.append(...fields.map((field) => span("td", field)));
    return row;
  }));
}

function showTime(ms) {
  if (current.provenance === "synthetic_fixture") {
    return "+" + formatter.format((ms - current.policy.decision_at_ms) / 1000) + "s";
  }
  return new Date(ms).toISOString().slice(11, 19);
}

function showScenario() {
  const scenario = current.scenarios.find((entry) => entry.mode === selected);
  for (const button of document.querySelectorAll(".scenario")) {
    button.setAttribute("aria-pressed", String(button.dataset.mode === selected));
  }
  document.querySelector("#fill-title").textContent = labels[selected] + " fill log";
  document.querySelector("#fill-info").textContent =
    formatter.format(scenario.inventory) + " units still held · " + formatCoins(scenario.tax_millis) + " coins in fees"
    + (scenario.mode === "v1" ? " · Five ticks per leg. V1 scores timed-out sales at zero." : "");
  rows("#fills", scenario.fills.map((fill) => [
    showTime(fill.available_at_ms), fill.side, fill.mechanism.replaceAll("_", " "),
    formatCoins(fill.price_millis), formatter.format(fill.quantity), formatCoins(fill.fee_millis)
  ]), 6, "No simulated fills for this scenario.");
}

function showReport() {
  const fixture = current.provenance === "synthetic_fixture";
  document.querySelector("#report-info").textContent = formatter.format(current.input_books)
    + (fixture ? " synthetic books" : " observed books") + " · " + current.product_id;
  const comparison = document.querySelector("#scenarios");
  comparison.replaceChildren(...current.scenarios.map((scenario) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "scenario";
    button.dataset.mode = scenario.mode;
    const pnl = scenario.closed_pnl_millis;
    button.append(
      span("span", labels[scenario.mode], "scenario-name"),
      span("strong", scenario.status === "quick_status_unavailable" ? "No quick data" : pnl === null ? "Unresolved" : formatCoins(pnl) + " coins", pnl > 0 ? "positive" : pnl < 0 ? "negative" : ""),
      span("span", formatter.format(scenario.bought) + " bought · " + formatter.format(scenario.sold) + " sold", "scenario-meta"),
      span("span", scenario.status.replaceAll("_", " "), "scenario-meta")
    );
    button.addEventListener("click", () => { selected = scenario.mode; showScenario(); });
    return button;
  }));
  rows("#books", current.timeline.map((book) => [
    showTime(book.available_at_ms), formatCoins(book.bids[0].price_millis), formatter.format(book.bids[0].quantity),
    formatCoins(book.asks[0].price_millis), formatter.format(book.asks[0].quantity)
  ]), 5, "No usable books.");
  showScenario();
}

async function getJson(url) {
  const response = await fetch(url, { cache: "no-store" });
  const data = await response.json();
  if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Request could not be processed");
  return data;
}

async function run() {
  const submit = form.querySelector("button[type=submit]");
  submit.disabled = true;
  statusNode.className = "";
  statusNode.textContent = "Replaying...";
  const values = new FormData(form);
  const query = new URLSearchParams({
    source: values.get("source"),
    quantity: values.get("quantity"),
    delay_ms: Number(values.get("delay")) * 1000,
    horizon_ms: Number(values.get("horizon")) * 60000,
    fee_bps: values.get("fee"),
    flow_bps: Number(values.get("flow")) * 100,
  });
  if (source.value === "archive") query.set("product", product.value.trim().toUpperCase());
  try {
    current = await getJson("/api/replay?" + query);
    showReport();
    statusNode.textContent = current.provenance === "synthetic_fixture"
      ? "Synthetic example. Profits below are fixture results."
      : "Observed quotes. Fills and profits are simulated; incomplete windows remain unresolved.";
  } catch (error) {
    statusNode.className = "error";
    statusNode.textContent = error.message;
  } finally {
    submit.disabled = false;
  }
}

source.addEventListener("change", () => {
  const archive = source.value === "archive";
  product.disabled = !archive;
  product.required = archive;
  form.elements.namedItem("delay").value = archive ? "300" : "0";
  form.elements.namedItem("horizon").value = archive ? "60" : "5";
  form.elements.namedItem("flow").value = archive ? "50" : "100";
});
form.addEventListener("submit", (event) => { event.preventDefault(); run(); });
document.querySelector("#ledger-details").addEventListener("toggle", async (event) => {
  if (!event.target.open) return;
  const info = document.querySelector("#ledger-info");
  try {
    const data = await getJson("/api/ledger");
    info.textContent = data.events + " verified events. The ledger uses the local clock.";
    rows("#forecast-rows", data.recent.map((row) => [
      row.sequence, new Date(row.recorded_ms).toISOString(), row.trial_id,
      row.kind, row.data.provenance || row.data.state
    ]), 5, "No predictions recorded.");
  } catch (error) {
    info.textContent = error.message;
  }
});
getJson("/api/archive").then((data) => {
  document.querySelector("#archive-status").textContent = formatter.format(data.snapshots) + " captured snapshots";
  document.querySelector("#products").replaceChildren(...data.products.map((id) => {
    const option = document.createElement("option");
    option.value = id;
    return option;
  }));
}).catch(() => {
  document.querySelector("#archive-status").textContent = "Archive unavailable";
});
run();
