// trading.js - the trading page (task 2)
// price chart, order book, trades, portfolios, order ticket and the market simulator
// orders go: this page -> api -> RabbitMQ -> exchange.py matches them

import { api, poll, $, el, time, money, signed, int, trend, sparkline, toast, setupCanvas, css } from "./lib.js";

let symbol = sessionStorage.getItem("trade.symbol") || "XYZ";
let interval = 5;
let side = "BUY";
let stops = [];
let wired = false;
let tab = "trades";

// switch to another stock
function setSymbol(s) {
    symbol = s;
    sessionStorage.setItem("trade.symbol", s);
    $("tSymbol").value = s;
    $("tPrice").value = "";
    refreshAll();
}

// ------------------------------------------------------------- watchlist
async function refreshWatchlist() {
    const { symbols } = await api("/trading/symbols");
    $("watchlist").replaceChildren(...symbols.map((s) => el("li", {},
        el("button", { class: s.symbol === symbol ? "on" : "", onclick: () => setSymbol(s.symbol),
            "aria-current": s.symbol === symbol ? "true" : null },
            el("span", { class: "sym", text: s.symbol }),
            el("span", { class: "last", text: money(s.last) }),
            sparkline(s.spark),
            el("span", { class: `pct ${trend(s.change_pct)}`, text: s.change_pct === null ? "" : `${signed(s.change_pct)}%` })))));
    if (!symbols.find((s) => s.symbol === symbol) && symbols.length) setSymbol(symbols[0].symbol);
}

// ----------------------------------------------------------------- quote
async function refreshQuote() {
    let s;
    try { s = await api(`/trading/symbols/${symbol}`); }
    catch (e) { if (e.status === 404) { renderEmptyQuote(); return; } throw e; }
    $("quoteSymbol").textContent = symbol === "XYZ" ? "XYZ Corp" : symbol;
    $("quotePrice").textContent = money(s.last);
    const chg = $("quoteChange");
    chg.className = `chg ${trend(s.change)}`;
    chg.textContent = s.change === null ? "No trades yet" : `${signed(s.change)} (${signed(s.change_pct)}%)`;
    const stats = [["Open", money(s.open)], ["High", money(s.high)], ["Low", money(s.low)], ["VWAP", money(s.vwap)],
        ["Best bid", money(s.best_bid)], ["Best ask", money(s.best_ask)], ["Volume", int(s.volume)], ["Trades", int(s.trades)]];
    $("quoteStats").replaceChildren(...stats.map(([k, v]) => el("div", {}, el("dt", { text: k }), el("dd", { text: v }))));
    if (!$("tPrice").value && s.last) $("tPrice").value = s.last.toFixed(2);
}

// quote box when a stock has no orders yet
function renderEmptyQuote() {
    $("quoteSymbol").textContent = symbol;
    $("quotePrice").textContent = "–";
    $("quoteChange").textContent = "No orders yet";
    $("quoteStats").replaceChildren();
}

// ----------------------------------------------------------------- chart
async function refreshChart() {
    let candles = [];
    try { ({ candles } = await api(`/trading/symbols/${symbol}/candles?interval=${interval}&limit=60`)); }
    catch (e) { if (e.status !== 404) throw e; }
    drawChart(candles);
}

// draw the candlestick price chart
function drawChart(candles) {
    const canvas = $("priceChart");
    const { ctx, w, h } = setupCanvas(canvas, 260);
    ctx.clearRect(0, 0, w, h);
    const muted = css("--muted"), rule = css("--rule-soft"), up = css("--up"), down = css("--down");
    ctx.font = `11px ${css("--mono")}`;
    if (candles.length === 0) {
        ctx.fillStyle = muted;
        ctx.textAlign = "center";
        ctx.font = `13px ${css("--sans")}`;
        ctx.fillText("The chart appears after the first trade. Place two crossing orders, or start the market simulation.", w / 2, h / 2);
        return;
    }
    const axisW = 56, volH = 46, top = 10, plotH = h - volH - top - 18, plotW = w - axisW;
    const hi = Math.max(...candles.map((c) => c.high)), lo = Math.min(...candles.map((c) => c.low));
    const pad = (hi - lo) * 0.1 || hi * 0.01 || 1;
    const max = hi + pad, min = lo - pad;
    const y = (p) => top + (max - p) / (max - min) * plotH;
    const slots = Math.max(candles.length, 30);
    const cw = plotW / slots;
    const x0 = plotW - candles.length * cw;

    // grid + price axis
    ctx.strokeStyle = rule; ctx.fillStyle = muted; ctx.textAlign = "left"; ctx.lineWidth = 1;
    for (let i = 0; i <= 4; i++) {
        const p = min + (max - min) * i / 4, yy = Math.round(y(p)) + 0.5;
        ctx.beginPath(); ctx.moveTo(0, yy); ctx.lineTo(plotW, yy); ctx.stroke();
        ctx.fillText(p.toFixed(2), plotW + 8, yy + 4);
    }
    // volume
    const vmax = Math.max(...candles.map((c) => c.volume));
    candles.forEach((c, i) => {
        const bh = (c.volume / vmax) * (volH - 6);
        ctx.globalAlpha = 0.28;
        ctx.fillStyle = c.close >= c.open ? up : down;
        ctx.fillRect(x0 + i * cw + cw * 0.2, h - 18 - bh, cw * 0.6, bh);
        ctx.globalAlpha = 1;
    });
    // candles
    candles.forEach((c, i) => {
        const cx = x0 + i * cw + cw / 2, col = c.close >= c.open ? up : down;
        ctx.strokeStyle = col; ctx.fillStyle = col;
        ctx.beginPath(); ctx.moveTo(Math.round(cx) + 0.5, y(c.high)); ctx.lineTo(Math.round(cx) + 0.5, y(c.low)); ctx.stroke();
        const bodyTop = y(Math.max(c.open, c.close)), bodyH = Math.max(1.5, Math.abs(y(c.open) - y(c.close)));
        ctx.fillRect(cx - cw * 0.32, bodyTop, cw * 0.64, bodyH);
    });
    // last price marker
    const last = candles[candles.length - 1].close, ly = Math.round(y(last)) + 0.5;
    ctx.setLineDash([4, 4]); ctx.strokeStyle = css("--ink-2");
    ctx.beginPath(); ctx.moveTo(0, ly); ctx.lineTo(plotW, ly); ctx.stroke(); ctx.setLineDash([]);
    ctx.fillStyle = css("--trading"); ctx.fillRect(plotW + 2, ly - 9, axisW - 2, 18);
    ctx.fillStyle = "#fff"; ctx.fillText(last.toFixed(2), plotW + 8, ly + 4);
    // time labels: last, middle and first candle - but only where there is room.
    // With just a few candles they would sit on top of each other, so we draw
    // from right to left (the newest time always shows) and skip any label
    // closer than 70 px to the one already drawn.
    ctx.fillStyle = muted; ctx.textAlign = "center";
    let drawnX = Infinity;
    [...new Set([candles.length - 1, Math.floor(candles.length / 2), 0])].forEach((i) => {
        if (!candles[i]) return;
        const lx = Math.min(Math.max(x0 + i * cw + cw / 2, 30), plotW - 30); // keep inside the plot
        if (drawnX - lx < 70) return;
        ctx.fillText(time(candles[i].start).slice(0, 8), lx, h - 3);
        drawnX = lx;
    });
}

// ------------------------------------------------------------------ book
async function refreshBook() {
    let b = { bids: [], asks: [] };
    try { b = await api(`/trading/symbols/${symbol}/book`); }
    catch (e) { if (e.status !== 404) throw e; }
    const all = [...b.bids, ...b.asks];
    const max = Math.max(1, ...all.map((l) => l.quantity));
    const level = (l) => el("div", { class: "level" },
        el("span", { class: "bar", style: `width:${(l.quantity / max) * 100}%` }),
        el("span", { class: "p", text: money(l.price) }), el("span", { text: int(l.quantity) }));
    $("bookAsks").replaceChildren(...[...b.asks].reverse().map(level));
    $("bookBids").replaceChildren(...b.bids.map(level));
    const bid = b.bids[0], ask = b.asks[0];
    $("bookSpread").textContent = bid && ask ? `Spread ${money(ask.price - bid.price)}`
        : all.length ? "One side of the book is empty" : "No resting orders";
}

// ------------------------------------------------------- trades / P&L tabs
async function refreshTab() {
    if (tab === "trades") {
        let trades = [];
        try { ({ trades } = await api(`/trading/symbols/${symbol}/trades?limit=40`)); }
        catch (e) { if (e.status !== 404) throw e; }
        $("tradeRows").replaceChildren(...(trades.length ? trades.map((t) => el("tr", {},
            el("td", { text: time(t.timestamp) }), el("td", { class: "num", text: money(t.price) }),
            el("td", { class: "num", text: t.quantity }), el("td", { text: t.buyer }), el("td", { text: t.seller }),
            el("td", {}, el("span", { class: t.aggressor === "BUY" ? "up" : "down", text: t.aggressor === "BUY" ? "Buyer" : "Seller" }))))
            : [el("tr", {}, el("td", { colspan: 6, class: "empty", text: `No ${symbol} trades yet.` }))]));
    } else {
        const { traders } = await api("/trading/portfolios");
        $("portfolioRows").replaceChildren(...(traders.length ? traders.map((t) => el("tr", {},
            el("td", { text: t.trader }),
            el("td", { text: t.positions.filter((p) => p.position).map((p) => `${p.position > 0 ? "+" : ""}${p.position} ${p.symbol} @ ${money(p.avg_cost)}`).join(", ") || "Flat" }),
            el("td", { class: `num ${trend(t.realised)}`, text: signed(t.realised) }),
            el("td", { class: `num ${trend(t.unrealised)}`, text: signed(t.unrealised) }),
            el("td", { class: `num ${trend(t.total_pnl)}`, text: signed(t.total_pnl) })))
            : [el("tr", {}, el("td", { colspan: 5, class: "empty", text: "Portfolios appear once traders have traded." }))]));
    }
}

// ------------------------------------------------------------ simulation
async function refreshSim() {
    const s = await api("/trading/simulation");
    renderSim(s);
}

// the market simulator button and text
function renderSim(s) {
    const b = $("simToggle");
    b.classList.toggle("running", s.running);
    b.textContent = s.running ? "Stop market simulation" : "Start market simulation";
    $("simStatus").textContent = s.running
        ? `${s.traders.length} automated traders have sent ${int(s.orders_sent)} orders on ${s.symbols.join(", ")}.`
        : "Automated traders place orders so you can watch a live market.";
}

// pick BUY or SELL on the order ticket
function setSide(next) {
    side = next;
    document.querySelectorAll(".side-toggle button").forEach((b) => {
        const on = b.dataset.side === side;
        b.classList.toggle("on", on);
        b.setAttribute("aria-checked", String(on));
    });
    $("ticket").classList.toggle("buy-mode", side === "BUY");
    $("ticket").classList.toggle("sell-mode", side === "SELL");
    $("tSubmit").textContent = side === "BUY" ? "Place buy order" : "Place sell order";
}

// connect the buttons and forms (only once)
function wire() {
    if (wired) return;
    wired = true;
    setSide("BUY");
    if (!$("tTrader").readOnly) $("tTrader").value = sessionStorage.getItem("trade.trader") || "";
    document.querySelectorAll(".side-toggle button").forEach((b) => b.addEventListener("click", () => setSide(b.dataset.side)));
    $("ticket").addEventListener("submit", async (e) => {
        e.preventDefault();
        const msg = $("tMsg");
        const sym = $("tSymbol").value.trim().toUpperCase();
        const btn = $("tSubmit");
        if (btn.disabled) return;
        btn.disabled = true;
        try {
            const r = await api("/trading/orders", { method: "POST", body: {
                username: $("tTrader").value.trim(), side, price: $("tPrice").value, quantity: 100, symbol: sym } });
            sessionStorage.setItem("trade.trader", $("tTrader").value.trim());
            msg.className = "form-msg ok";
            msg.textContent = `Order sent: ${r.order.side === "BUY" ? "buy" : "sell"} 100 ${r.order.symbol} at ${money(r.order.price)}. The exchange is matching it.`;
            if (sym !== symbol) setSymbol(sym); else setTimeout(refreshAll, 400);
        } catch (err) {
            msg.className = "form-msg err";
            msg.textContent = err.message;
        } finally {
            btn.disabled = false;
        }
    });
    $("simToggle").addEventListener("click", async () => {
        const running = $("simToggle").classList.contains("running");
        try {
            renderSim(await api("/trading/simulation", { method: "PUT", body: running
                ? { running: false } : { running: true, symbols: [symbol], interval_seconds: 0.7 } }));
            toast(running ? "Market simulation stopped" : `Market simulation started on ${symbol}`);
        } catch (err) { toast(err.message, true); }
    });
    $("intervalPick").addEventListener("click", (e) => {
        const b = e.target.closest("button");
        if (!b) return;
        interval = Number(b.dataset.i);
        $("intervalPick").querySelectorAll("button").forEach((x) => x.classList.toggle("on", x === b));
        refreshChart();
    });
    document.querySelectorAll(".tabs .tab").forEach((t) => t.addEventListener("click", () => {
        tab = t.dataset.tab;
        document.querySelectorAll(".tabs .tab").forEach((x) => {
            x.classList.toggle("on", x === t);
            x.setAttribute("aria-selected", String(x === t));
        });
        $("tab-trades").hidden = tab !== "trades";
        $("tab-portfolios").hidden = tab !== "portfolios";
        refreshTab();
    }));
    window.addEventListener("resize", () => { if (!$("view-trading").hidden) refreshChart(); });
}

// update everything at once (after picking a stock)
function refreshAll() {
    refreshWatchlist(); refreshQuote(); refreshChart(); refreshBook(); refreshTab();
}

// called when you open the trading page
export function mount() {
    wire();
    $("tSymbol").value = symbol;
    stops = [poll(refreshWatchlist, 2000), poll(refreshQuote, 1000), poll(refreshChart, 2000),
        poll(refreshBook, 1000), poll(refreshTab, 1500), poll(refreshSim, 2000)];
}

// called when you leave the page - stop updating
export function unmount() {
    stops.forEach((s) => s());
    stops = [];
}
