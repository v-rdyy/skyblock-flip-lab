const state = {
  leaderboard: null,
  item: null,
  productId: null,
  performanceMode: "equity",
  drawdownStrategy: "ml_gated",
};

const strategyOrder = ["pure_market_making", "momentum_following", "ml_gated"];
const strategyLabels = {
  pure_market_making: "Pure market making",
  momentum_following: "Momentum following",
  ml_gated: "ML gated",
};
const strategyColors = {
  pure_market_making: "#4267b2",
  momentum_following: "#b98218",
  ml_gated: "#087f72",
};
const predictionColors = { up: "#17845c", flat: "#b98218", down: "#c94f44" };

const el = (id) => document.getElementById(id);
const setText = (id, value) => { el(id).textContent = value; };

function itemLabel(productId) {
  return productId.split("_").map((word) => word.charAt(0) + word.slice(1).toLowerCase()).join(" ");
}

function compactCoin(value) {
  const absolute = Math.abs(value);
  if (absolute >= 1_000_000) return `${value < 0 ? "-" : ""}${(absolute / 1_000_000).toFixed(2)}m`;
  if (absolute >= 1_000) return `${value < 0 ? "-" : ""}${(absolute / 1_000).toFixed(1)}k`;
  return value.toFixed(2);
}

function exactCoin(value) {
  return new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 }).format(value);
}

function percentage(value, digits = 1) { return `${(value * 100).toFixed(digits)}%`; }
function thresholdPercentage(value) {
  const percent = value * 100;
  const absolute = Math.abs(percent);
  if (absolute === 0) return "0%";
  if (absolute >= 0.1) return `${percent.toFixed(1)}%`;
  if (absolute >= 0.01) return `${percent.toFixed(2)}%`;
  if (absolute >= 0.001) return `${percent.toFixed(3)}%`;
  if (absolute >= 0.0001) return `${percent.toFixed(4)}%`;
  return `${percent.toExponential(2)}%`;
}
function shortDate(timestamp) {
  return new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }).format(new Date(timestamp));
}

async function fetchJson(url) {
  const response = await fetch(url, { cache: "no-store" });
  if (!response.ok) throw new Error(`${response.status} ${response.statusText}`);
  return response.json();
}

function renderLeaderboard() {
  const list = el("leaderboard-list");
  const select = el("mobile-item-select");
  list.replaceChildren();
  select.replaceChildren();
  setText("item-count", `${state.leaderboard.items.length} items`);

  state.leaderboard.items.forEach((item) => {
    const metrics = item.strategies.ml_gated;
    const button = document.createElement("button");
    button.type = "button";
    button.className = `item-row${item.product_id === state.productId ? " active" : ""}`;
    button.dataset.productId = item.product_id;
    button.innerHTML = `
      <span class="item-rank">${item.rank}</span>
      <span class="item-name">${itemLabel(item.product_id)}</span>
      <span class="item-score">${metrics.sharpe_like.toFixed(2)}</span>`;
    button.addEventListener("click", () => selectItem(item.product_id));
    list.appendChild(button);

    const option = document.createElement("option");
    option.value = item.product_id;
    option.textContent = `${item.rank}. ${itemLabel(item.product_id)}`;
    option.selected = item.product_id === state.productId;
    select.appendChild(option);
  });
}

function renderSummary() {
  const summary = state.leaderboard.items.find((item) => item.product_id === state.productId);
  const metrics = state.item.strategies.ml_gated.metrics;
  setText("item-rank", `Rank ${summary.rank} of ${state.leaderboard.items.length}`);
  setText("item-title", itemLabel(state.productId));
  setText("test-range", `${shortDate(state.item.test_start_timestamp)} – ${shortDate(state.item.test_end_timestamp)}`);
  setText("fact-horizon", `${state.item.horizon_ticks} tick horizon`);
  setText("fact-tax", `${percentage(state.item.sell_tax_pct, 2)} sell tax`);
  setText("metric-sharpe", metrics.sharpe_like.toFixed(3));
  setText("metric-profit", compactCoin(metrics.total_net_profit));
  setText("metric-drawdown", compactCoin(metrics.max_drawdown));
  setText("metric-fill", percentage(metrics.fill_rate));
  setText("metric-hit", percentage(metrics.hit_rate));
  setText("metric-trades", String(metrics.n_trades));
  el("metric-profit").style.color = metrics.total_net_profit >= 0 ? "#17845c" : "#c94f44";

  const model = state.item.model_diagnostics;
  setText("model-f1", model.macro_f1.toFixed(3));
  setText("model-accuracy", percentage(model.accuracy));
  setText("model-logloss", model.log_loss.toFixed(3));
  setText("model-band", thresholdPercentage(state.item.flat_band_pct));
  setText("run-id", state.item.model_run_id || "Untracked run");
  el("run-id").title = state.item.model_run_id || "";
}

function renderStrategyTable() {
  const body = el("strategy-table");
  body.replaceChildren();
  strategyOrder.forEach((strategy) => {
    const metrics = state.item.strategies[strategy].metrics;
    const row = document.createElement("tr");
    row.innerHTML = `
      <td><span class="strategy-name"><i class="strategy-swatch" style="background:${strategyColors[strategy]}"></i>${strategyLabels[strategy]}</span></td>
      <td>${metrics.sharpe_like.toFixed(3)}</td>
      <td>${exactCoin(metrics.total_net_profit)}</td>
      <td>${exactCoin(metrics.max_drawdown)}</td>
      <td>${percentage(metrics.fill_rate)}</td>
      <td>${percentage(metrics.hit_rate)}</td>
      <td>${metrics.failed_exit_count}</td>
      <td>${metrics.n_trades}</td>`;
    body.appendChild(row);
  });
}

function setupCanvas(canvas) {
  const ratio = Math.max(1, window.devicePixelRatio || 1);
  const width = Math.max(320, canvas.clientWidth);
  const height = canvas.clientHeight || 310;
  canvas.width = Math.round(width * ratio);
  canvas.height = Math.round(height * ratio);
  const context = canvas.getContext("2d");
  context.setTransform(ratio, 0, 0, ratio, 0, 0);
  context.clearRect(0, 0, width, height);
  return { context, width, height };
}

function chartGeometry(width, height, yValues) {
  const padding = { left: 58, right: 18, top: 18, bottom: 32 };
  let minimum = Math.min(...yValues);
  let maximum = Math.max(...yValues);
  if (!Number.isFinite(minimum) || !Number.isFinite(maximum)) { minimum = 0; maximum = 1; }
  if (minimum === maximum) { minimum -= 1; maximum += 1; }
  const margin = (maximum - minimum) * 0.08;
  minimum -= margin;
  maximum += margin;
  return {
    padding,
    minimum,
    maximum,
    x: (index, count) => padding.left + (index / Math.max(1, count - 1)) * (width - padding.left - padding.right),
    y: (value) => padding.top + ((maximum - value) / (maximum - minimum)) * (height - padding.top - padding.bottom),
  };
}

function drawGrid(context, width, height, geometry, formatter = compactCoin) {
  context.font = "11px Inter, system-ui, sans-serif";
  context.textAlign = "right";
  context.textBaseline = "middle";
  for (let idx = 0; idx <= 4; idx += 1) {
    const value = geometry.maximum - ((geometry.maximum - geometry.minimum) * idx) / 4;
    const y = geometry.y(value);
    context.strokeStyle = "#e5e9e6";
    context.lineWidth = 1;
    context.beginPath();
    context.moveTo(geometry.padding.left, y);
    context.lineTo(width - geometry.padding.right, y);
    context.stroke();
    context.fillStyle = "#687276";
    context.fillText(formatter(value), geometry.padding.left - 8, y);
  }
  context.textAlign = "left";
  context.textBaseline = "alphabetic";
}

function drawPriceChart() {
  if (!state.item) return;
  const canvas = el("price-chart");
  const { context, width, height } = setupCanvas(canvas);
  const prices = state.item.prices;
  const mids = prices.map((point) => point.mid_price);
  const geometry = chartGeometry(width, height, mids);
  drawGrid(context, width, height, geometry);

  context.strokeStyle = "#27383b";
  context.lineWidth = 1.6;
  context.beginPath();
  mids.forEach((value, index) => {
    const x = geometry.x(index, mids.length);
    const y = geometry.y(value);
    if (index === 0) context.moveTo(x, y); else context.lineTo(x, y);
  });
  context.stroke();

  const indexByTimestamp = new Map(prices.map((point, index) => [point.timestamp, index]));
  state.item.predictions.forEach((prediction) => {
    const index = indexByTimestamp.get(prediction.timestamp);
    if (index === undefined) return;
    const x = geometry.x(index, mids.length);
    const y = geometry.y(mids[index]);
    context.fillStyle = predictionColors[prediction.prediction];
    context.beginPath();
    if (prediction.prediction === "up") {
      context.moveTo(x, y - 7); context.lineTo(x - 3.5, y - 1); context.lineTo(x + 3.5, y - 1);
    } else if (prediction.prediction === "down") {
      context.moveTo(x, y + 7); context.lineTo(x - 3.5, y + 1); context.lineTo(x + 3.5, y + 1);
    } else {
      context.arc(x, y, 2.2, 0, Math.PI * 2);
    }
    context.closePath();
    context.fill();
  });

  canvas._chartGeometry = geometry;
}

function drawSeries(context, points, xScale, yScale, color, lineWidth = 1.7) {
  if (!points.length) return;
  context.strokeStyle = color;
  context.lineWidth = lineWidth;
  context.beginPath();
  points.forEach((point, index) => {
    const x = xScale(point.timestamp);
    const y = yScale(point.value);
    if (index === 0) context.moveTo(x, y); else context.lineTo(x, y);
  });
  context.stroke();
}

function drawPerformanceChart() {
  if (!state.item) return;
  const canvas = el("performance-chart");
  const { context, width, height } = setupCanvas(canvas);
  let series;
  if (state.performanceMode === "equity") {
    series = strategyOrder.map((strategy) => ({
      strategy,
      points: state.item.strategies[strategy].equity_curve.map((point) => ({ timestamp: point.timestamp, value: point.equity })),
    }));
  } else {
    series = [{
      strategy: state.drawdownStrategy,
      points: state.item.strategies[state.drawdownStrategy].equity_curve.map((point) => ({ timestamp: point.timestamp, value: point.drawdown })),
    }];
  }
  const values = series.flatMap((entry) => entry.points.map((point) => point.value));
  const timestamps = series.flatMap((entry) => entry.points.map((point) => point.timestamp));
  const geometry = chartGeometry(width, height, values);
  drawGrid(context, width, height, geometry);
  const minTime = Math.min(...timestamps);
  const maxTime = Math.max(...timestamps);
  const xScale = (timestamp) => geometry.padding.left + ((timestamp - minTime) / Math.max(1, maxTime - minTime)) * (width - geometry.padding.left - geometry.padding.right);

  series.forEach((entry) => drawSeries(context, entry.points, xScale, geometry.y, strategyColors[entry.strategy], entry.strategy === "ml_gated" ? 2.2 : 1.5));
  if (state.performanceMode === "equity") {
    context.font = "11px Inter, system-ui, sans-serif";
    context.textAlign = "left";
    strategyOrder.forEach((strategy, index) => {
      const x = geometry.padding.left + index * 150;
      context.fillStyle = strategyColors[strategy];
      context.fillRect(x, height - 17, 12, 2);
      context.fillStyle = "#687276";
      context.fillText(strategyLabels[strategy], x + 17, height - 13);
    });
  }
}

function renderDrawdownSwitch() {
  const container = el("drawdown-strategies");
  container.replaceChildren();
  strategyOrder.forEach((strategy) => {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = strategyLabels[strategy];
    button.className = strategy === state.drawdownStrategy ? "active" : "";
    button.addEventListener("click", () => {
      state.drawdownStrategy = strategy;
      renderDrawdownSwitch();
      drawPerformanceChart();
    });
    container.appendChild(button);
  });
}

function setPerformanceMode(mode) {
  state.performanceMode = mode;
  const equity = mode === "equity";
  el("tab-equity").classList.toggle("active", equity);
  el("tab-equity").setAttribute("aria-selected", String(equity));
  el("tab-drawdown").classList.toggle("active", !equity);
  el("tab-drawdown").setAttribute("aria-selected", String(!equity));
  el("drawdown-strategies").hidden = equity;
  setText("performance-title", equity ? "Equity curve" : "Drawdown curve");
  drawPerformanceChart();
}

function renderItem() {
  renderLeaderboard();
  renderSummary();
  renderStrategyTable();
  renderDrawdownSwitch();
  drawPriceChart();
  drawPerformanceChart();
}

async function selectItem(productId) {
  if (productId === state.productId && state.item) return;
  state.productId = productId;
  renderLeaderboard();
  state.item = await fetchJson(`/api/items/${encodeURIComponent(productId)}`);
  renderItem();
}

function bindInteractions() {
  el("mobile-item-select").addEventListener("change", (event) => selectItem(event.target.value));
  el("tab-equity").addEventListener("click", () => setPerformanceMode("equity"));
  el("tab-drawdown").addEventListener("click", () => setPerformanceMode("drawdown"));
  el("price-chart").addEventListener("pointermove", (event) => {
    if (!state.item) return;
    const canvas = event.currentTarget;
    const rect = canvas.getBoundingClientRect();
    const geometry = canvas._chartGeometry;
    const usable = rect.width - geometry.padding.left - geometry.padding.right;
    const ratio = Math.min(1, Math.max(0, (event.clientX - rect.left - geometry.padding.left) / usable));
    const index = Math.round(ratio * (state.item.prices.length - 1));
    const point = state.item.prices[index];
    const prediction = state.item.predictions.find((entry) => entry.timestamp === point.timestamp);
    const tooltip = el("price-tooltip");
    tooltip.innerHTML = `<strong>${exactCoin(point.mid_price)}</strong><br>${shortDate(point.timestamp)}${prediction ? `<br>${itemLabel(prediction.prediction)} · ${percentage(prediction.confidence)}` : ""}`;
    tooltip.hidden = false;
    tooltip.style.left = `${Math.min(rect.width - 160, Math.max(8, event.clientX - rect.left + 12))}px`;
    tooltip.style.top = `${Math.max(8, event.clientY - rect.top - 48)}px`;
  });
  el("price-chart").addEventListener("pointerleave", () => { el("price-tooltip").hidden = true; });
  new ResizeObserver(() => {
    window.requestAnimationFrame(() => { drawPriceChart(); drawPerformanceChart(); });
  }).observe(document.querySelector(".workspace"));
}

async function init() {
  try {
    state.leaderboard = await fetchJson("/api/leaderboard");
    state.productId = state.leaderboard.items[0].product_id;
    bindInteractions();
    state.item = await fetchJson(`/api/items/${encodeURIComponent(state.productId)}`);
    renderItem();
    el("app").setAttribute("aria-busy", "false");
  } catch (error) {
    console.error(error);
    el("app").hidden = true;
    el("error-state").hidden = false;
  }
}

init();
