// trading.js - the trading page (task 2)
// price chart, order book, trades, portfolios, order ticket and the market simulator
// orders go: this page -> api -> RabbitMQ -> exchange.py matches them

import { api, poll, $, el, time, money, signed, int, trend, sparkline, toast, setupCanvas, css, colourFor } from "./lib.js";

let symbol = sessionStorage.getItem("trade.symbol") || "XYZ";
let interval = 5;
let side = "BUY";
let stops = [];
let wired = false;
let tab = "trades";
let quote = null;
let pro = null;
let fitted = "";
let acct = null;
let seenTrades = { sym: "", ids: new Set() };
let roundLength = 0;
let roundState = "";
let armedUntil = 0;

// full name and badge for each market; anything else gets its first letter
// the Bitcoin symbol: a B with two strokes, tilted, on an orange circle
const BTC_LOGO = `<svg viewBox="0 0 32 32"><circle cx="16" cy="16" r="16" style="fill:#f7931a"/>
<g transform="rotate(14 16 16)" style="fill:#fff"><text x="16.4" y="22.9" text-anchor="middle"
font-family="Arial, Helvetica, sans-serif" font-weight="700" font-size="19.5">B</text>
<rect x="12.9" y="5.6" width="2" height="4.2"/><rect x="16.7" y="5.6" width="2" height="4.2"/>
<rect x="12.9" y="22.2" width="2" height="4.2"/><rect x="16.7" y="22.2" width="2" height="4.2"/></g></svg>`;

// our own mark for the made-up XYZ Corp
const XYZ_LOGO = `<svg viewBox="0 0 32 32"><circle cx="16" cy="16" r="16" style="fill:#7c4dff"/>
<path d="M10.5 10.5l11 11M21.5 10.5l-11 11" style="fill:none;stroke:#fff;stroke-width:3.4;stroke-linecap:round"/>
<circle cx="16" cy="16" r="2.6" style="fill:#7c4dff"/></svg>`;

// a logo file dropped into web/static/img/markets/, e.g. ETHUSDT.svg or ETHUSDT.png
const logoFiles = {};
function findLogoFile(s) {
    if (s in logoFiles || !window.Image) return;
    logoFiles[s] = null;
    const look = (types) => {
        if (!types.length) return;
        const img = new Image();
        img.onload = () => { logoFiles[s] = img.src; };
        img.onerror = () => look(types.slice(1));
        img.src = `/static/img/markets/${s}.${types[0]}`;
    };
    look(["svg", "png"]);
}

const MARKETS = {
    BTCUSDT: { name: "Bitcoin", mark: "B", colour: "#f7931a", logo: BTC_LOGO },
    ETHUSDT: { name: "Ethereum", mark: "E", colour: "#627eea" },
    SOLUSDT: { name: "Solana", mark: "S", colour: "#12a48b" },
    XYZ: { name: "XYZ Corp", mark: "X", colour: "#7c4dff", logo: XYZ_LOGO },
};
const market = (s) => MARKETS[s] || { name: s, mark: s[0], colour: colourFor(s) };
function badge(s, size = "") {
    const m = market(s);
    if (!m.logo) findLogoFile(s);
    if (logoFiles[s]) return el("img", { class: `coin logo ${size}`, src: logoFiles[s], alt: "" });
    if (!m.logo) return el("span", { class: `coin ${size}`, style: `background:${m.colour}`, text: m.mark, "aria-hidden": "true" });
    const node = el("span", { class: `coin logo ${size}`, "aria-hidden": "true" });
    node.innerHTML = m.logo;
    return node;
}
const title = (s) => [badge(s, "big"), el("strong", { text: market(s).name }), el("span", { class: "code", text: s })];

const SVG = "http://www.w3.org/2000/svg";
const SLICES = ["var(--trading)", "var(--tracing)", "var(--chat)", "#d46bb5", "var(--muted)"];

// 6512345 -> "6.5M"
const compact = (v) => new Intl.NumberFormat("en", { notation: "compact", maximumFractionDigits: 1 }).format(v);
// no animation in the test browser or when the system asks for less motion
const still = !window.requestAnimationFrame
    || Boolean(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);

// counts a number up or down to its new value
function countTo(node, value, format) {
    const from = node.shown;
    node.shown = value;
    if (still || from === undefined || from === value) {
        node.textContent = format(value);
        return;
    }
    const started = performance.now();
    const step = (now) => {
        const t = Math.min(1, (now - started) / 500);
        if (node.shown !== value) return;
        node.textContent = format(from + (value - from) * (1 - (1 - t) ** 3));
        if (t < 1) requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
}

// a short green or red flash when a price moves
function flash(node, change) {
    if (still || !change) return;
    node.classList.remove("flash-up", "flash-down");
    void node.offsetWidth;
    node.classList.add(change > 0 ? "flash-up" : "flash-down");
}

const cash = (v) => Number(v).toLocaleString("en", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const pnl = (v) => Math.abs(v) >= 10000 ? (v > 0 ? "+" : "") + compact(v) : signed(v);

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
            badge(s.symbol),
            el("span", { class: "sym", text: market(s.symbol).name }),
            el("span", { class: "last", text: money(s.last ?? s.reference) }),
            el("span", { class: "sub" }, s.symbol, sparkline(s.spark)),
            el("span", { class: `pct ${trend(s.change_pct)}`, text: s.change_pct === null ? "" : `${signed(s.change_pct)}%` })))));
    if (!symbols.find((s) => s.symbol === symbol) && symbols.length) setSymbol(symbols[0].symbol);
    renderCards(symbols);
    renderMix(symbols);
}

// ----------------------------------------------------------------- cards
function renderCards(symbols) {
    const trades = symbols.reduce((n, s) => n + s.trades, 0);
    const volume = symbols.reduce((n, s) => n + s.volume, 0);
    const value = symbols.reduce((n, s) => n + (s.vwap || 0) * s.volume, 0);
    const markets = symbols.filter((s) => s.trades).length;
    if (trades) countTo($("tkValue"), value, compact);
    else $("tkValue").textContent = "–";
    if ($("tkTrades").shown === undefined) $("tkTrades").shown = 0;
    countTo($("tkTrades"), trades, (v) => int(Math.round(v)));
    $("tkTradesFoot").textContent = trades ? `${int(volume)} shares on ${markets} ${markets === 1 ? "market" : "markets"}` : "no trades yet";

    const live = symbols.filter((s) => s.feed_live).map((s) => s.symbol);
    const known = symbols.some((s) => s.reference !== null && s.reference !== undefined);
    $("tkFeed").textContent = live.length ? "Feed live" : known ? "Feed offline" : "Waiting for prices";
    $("tkFeed").className = `chip feed-pill ${live.length ? "up" : known ? "down" : ""}`;
    $("tkFeed").title = live.length ? `${live.join(", ")} from Binance`
        : known ? "the bots use simulated prices" : "waiting for prices";
    const hour = new Date().getHours();
    const who = $("tTrader").readOnly ? `, ${$("tTrader").value}` : "";
    $("hGreeting").textContent = `Good ${hour < 12 ? "morning" : hour < 18 ? "afternoon" : "evening"}${who}`;
}

// donut: each market's share of all trades
function renderMix(symbols) {
    const rows = symbols.filter((s) => s.trades).sort((a, b) => b.trades - a.trades);
    const slices = rows.slice(0, 4).map((s) => ({ name: s.symbol, trades: s.trades }));
    const rest = rows.slice(4).reduce((n, s) => n + s.trades, 0);
    if (rest) slices.push({ name: "Other", trades: rest });
    const total = slices.reduce((n, s) => n + s.trades, 0);

    // keep the same circles so a change in share slides instead of jumping
    const donut = $("mixDonut");
    while (donut.children.length > slices.length) donut.lastElementChild.remove();
    let used = 0;
    slices.forEach((s, i) => {
        const share = s.trades / total * 100;
        let arc = donut.children[i];
        if (!arc) {
            arc = document.createElementNS(SVG, "circle");
            const attrs = { cx: 21, cy: 21, r: 15.915, fill: "none", stroke: SLICES[i], "stroke-width": 6,
                "stroke-dasharray": "0 100", "stroke-dashoffset": 25 };
            for (const [k, v] of Object.entries(attrs)) arc.setAttribute(k, v);
            donut.append(arc);
            if (!still) void arc.getBoundingClientRect();
        }
        arc.setAttribute("stroke-dasharray", `${share} ${100 - share}`);
        arc.setAttribute("stroke-dashoffset", 25 - used);
        used += share;
    });
    $("mixLegend").replaceChildren(...(total ? slices.map((s, i) => el("li", {},
        el("span", { class: "swatch", style: `background:${SLICES[i]}` }),
        el("span", { text: s.name }),
        el("span", { class: "num", text: `${(s.trades / total * 100).toFixed(1)}%` })))
        : [el("li", { class: "empty", text: "No trades yet." })]));
}

// profit and loss: the card for the signed-in trader and the bars for everyone
async function refreshTraders() {
    const { traders } = await api("/trading/portfolios");
    const me = $("tTrader").value.trim();
    const mine = traders.find((t) => t.trader === me);
    if (!acct) {
        $("tkEquity").textContent = mine ? pnl(mine.total_pnl) : "–";
        $("tkEquity").className = `kpi-value ${mine ? trend(mine.total_pnl) : ""}`;
        $("tkPnlFoot").textContent = mine ? `profit or loss · realised ${pnl(mine.realised)} · open ${pnl(mine.unrealised)}`
            : me ? `${me} has not traded yet` : "enter a trader name on the order ticket";
    }

    // best three and worst three
    const shown = traders.length > 6 ? [...traders.slice(0, 3), ...traders.slice(-3)] : traders;
    const max = Math.max(1, ...shown.map((t) => Math.abs(t.total_pnl)));
    const bars = $("pnlBars");
    if (!shown.length) {
        bars.replaceChildren(el("p", { class: "empty", text: "Traders appear here once they have traded." }));
        return;
    }
    // same rows as last time: only move the bars, so they slide
    const rows = [...bars.querySelectorAll(".hbar")];
    if (rows.length !== shown.length) {
        bars.replaceChildren(...shown.map(() => el("div", { class: "hbar" },
            el("span", { class: "hbar-name" }),
            el("span", { class: "hbar-track" }, el("span", { class: "hbar-fill", style: "width:0%" })),
            el("span", { class: "hbar-value" }))));
        if (!still) void bars.offsetWidth;
    }
    shown.forEach((t, i) => {
        const [name, track, value] = bars.children[i].children;
        name.textContent = t.trader;
        track.firstElementChild.className = `hbar-fill ${trend(t.total_pnl)}`;
        track.firstElementChild.style.width = `${Math.abs(t.total_pnl) / max * 100}%`;
        value.className = `hbar-value ${trend(t.total_pnl)}`;
        value.textContent = pnl(t.total_pnl);
    });
}

// --------------------------------------------------------------- account
// the signed-in trader's made-up money, shares and waiting orders
async function refreshAccount() {
    let a = { enabled: false };
    try { a = await api("/trading/account"); }
    catch (e) { if (e.status !== 404) throw e; }
    acct = a.enabled ? a : null;
    $("walletPanel").hidden = !acct;
    renderCost();
    if (!acct) return;

    $("tkEquity").textContent = cash(acct.equity);
    $("tkEquity").className = "kpi-value";
    $("tkPnlFoot").replaceChildren(el("span", { class: trend(acct.pnl), text: pnl(acct.pnl) }), ` since you started with ${cash(acct.starting_cash)}`);
    $("tkCash").textContent = cash(acct.available);
    $("tkCashFoot").textContent = acct.reserved ? `${cash(acct.reserved)} held by waiting orders` : "nothing held by waiting orders";
    $("tkHeld").textContent = cash(acct.holdings_value);
    $("tkHeldFoot").textContent = `${acct.positions.length} ${acct.positions.length === 1 ? "holding" : "holdings"}`;
    $("hCash").hidden = false;
    $("hCash").textContent = `Cash ${cash(acct.available)}`;

    const rows = [["Cash available", cash(acct.available)], ["Held by waiting orders", cash(acct.reserved)],
        ["Shares value", cash(acct.holdings_value)], ["Account value", cash(acct.equity)]];
    $("walletRows").replaceChildren(...rows.map(([k, v]) => el("div", {}, el("dt", { text: k }), el("dd", { text: v }))));

    $("walletHoldings").replaceChildren(...(acct.positions.length ? acct.positions.map((p) => el("div", { class: "wallet-line" },
        badge(p.symbol, "small"),
        el("button", { type: "button", class: "wallet-sym", text: market(p.symbol).name, title: `Open ${p.symbol}`, onclick: () => setSymbol(p.symbol) }),
        el("span", { class: "num", text: `${int(p.quantity)} sh` }),
        el("span", { class: "num", text: p.value === null ? "–" : cash(p.value) })))
        : [el("p", { class: "empty", text: "None yet. Buy something to start." })]));

    $("walletOrders").replaceChildren(...(acct.open_orders.length ? acct.open_orders.map((o) => el("div", { class: "wallet-line" },
        el("span", {}, el("span", { class: o.side === "BUY" ? "up" : "down", text: o.side === "BUY" ? "Buy" : "Sell" }),
            ` ${int(o.quantity)} ${o.symbol} @ ${money(o.price)}`),
        el("button", { type: "button", class: "btn small", text: "Cancel", onclick: (e) => cancelOrder(o, e.target) })))
        : [el("p", { class: "empty", text: "No orders are waiting." })]));
}

const clock = (s) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`;

async function refreshCompetition() {
    let c = { enabled: false };
    try { c = await api("/trading/competition"); }
    catch (e) { if (e.status !== 404) throw e; }
    $("competePanel").hidden = !c.enabled;
    if (c.enabled) renderCompetition(c);
}

function renderCompetition(c) {
    const running = c.state === "running";
    const board = c.leaderboard;
    if (!roundLength) roundLength = c.default_length;
    if (!$("cLengths").children.length) {
        $("cLengths").replaceChildren(...c.lengths.map((s) => el("button", { type: "button", "data-s": String(s), text: `${s / 60} min` })));
    }
    $("cLengths").querySelectorAll("button").forEach((b) => b.classList.toggle("on", Number(b.dataset.s) === roundLength));

    if (roundState === "running" && c.state === "ended") {
        toast(board.length ? `Round over. ${board[0].trader} won with ${pnl(board[0].pnl)}` : "Round over");
        refreshAccount();
    }
    if (roundState && roundState !== "running" && running) {
        toast(`${c.round.started_by} started a ${c.round.seconds / 60} minute round. Everyone is back to ${cash(c.starting_cash)}`);
        refreshAccount();
    }
    roundState = c.state;

    $("competePanel").classList.toggle("running", running);
    const mine = board.find((r) => r.trader === c.me);
    $("tkRank").textContent = mine ? `${mine.rank} of ${board.length}` : "–";
    const ahead = mine && mine.rank > 1 ? board.find((r) => r.rank === mine.rank - 1) : null;
    $("tkRankFoot").textContent = !mine ? "open the wallet to join the board"
        : ahead ? (ahead.equity > mine.equity ? `${cash(ahead.equity - mine.equity)} behind ${ahead.trader}` : `level with ${ahead.trader}`) : board.length > 1 ? "you are in front" : "nobody else yet";
    $("hRound").hidden = !running;
    if (running) $("hRound").textContent = `Round ${clock(c.round.remaining)}`;
    $("cStart").hidden = running;
    $("cClock").hidden = !running;
    if (running) {
        $("cClock").textContent = clock(c.round.remaining);
        $("cClock").classList.toggle("low", c.round.remaining <= 30);
        $("cStatus").textContent = `Round ${c.round.id}, started by ${c.round.started_by}. Highest account value when the clock stops wins.`;
    } else if (c.state === "ended") {
        $("cStatus").textContent = board.length
            ? `Round ${c.round.id} finished at ${time(c.round.ended_at)}. ${board[0].trader} won. Trading carries on as normal until the next round.`
            : `Round ${c.round.id} finished with no players.`;
    } else {
        $("cStatus").textContent = `Standings right now. Everyone starts a round with ${cash(c.starting_cash)}. The highest account value when the clock stops wins.${document.body.dataset.admin ? "" : " An admin starts the round."}`;
    }
    if (Date.now() > armedUntil) $("cStartBtn").textContent = c.state === "ended" ? "Start a new round" : "Start round";

    $("cLeaders").replaceChildren(...board.map((r) => el("li", { class: `leader${r.trader === c.me ? " me" : ""}${c.state === "ended" && r.rank === 1 ? " winner" : ""}` },
        el("span", { class: "leader-rank", text: String(r.rank) }),
        el("span", { class: "leader-name" }, r.trader, r.trader === c.me ? el("span", { class: "leader-you", text: "you" }) : ""),
        el("span", { class: "leader-trades", text: `${int(r.trades)} ${r.trades === 1 ? "trade" : "trades"}` }),
        el("span", { class: "num", text: cash(r.equity) }),
        el("span", { class: `num ${trend(r.pnl)}`, text: pnl(r.pnl) }))));

    $("cHold").hidden = !c.hold;
    if (c.hold) {
        $("cHold").replaceChildren("Buying Bitcoin at the start and holding it would have made ",
            el("span", { class: `num ${trend(c.hold.pnl)}`, text: pnl(c.hold.pnl) }), running ? " so far." : ".");
    }
}

async function startRound() {
    const b = $("cStartBtn");
    if (Date.now() > armedUntil) {
        armedUntil = Date.now() + 5000;
        b.textContent = "Reset everyone and start?";
        setTimeout(() => { if (Date.now() >= armedUntil) refreshCompetition(); }, 5100);
        return;
    }
    armedUntil = 0;
    b.disabled = true;
    try {
        renderCompetition(await api("/trading/competition", { method: "POST", body: { seconds: roundLength } }));
        refreshAccount();
    } catch (err) {
        toast(err.message, true);
        refreshCompetition();
    } finally {
        b.disabled = false;
    }
}

async function cancelOrder(o, button) {
    button.disabled = true;
    try {
        await api(`/trading/orders/${o.order_id}`, { method: "DELETE" });
        toast(`Cancel sent for ${o.side === "BUY" ? "buy" : "sell"} ${o.quantity} ${o.symbol}`);
        setTimeout(() => { refreshAccount(); refreshBook(); }, 500);
    } catch (err) {
        toast(err.message, true);
        button.disabled = false;
    }
}

// the line under the quantity: what the order costs and what the account can afford
function renderCost() {
    const qty = Number($("tQty").value), price = Number($("tPrice").value);
    const sym = $("tSymbol").value.trim().toUpperCase();
    const parts = [];
    if (qty > 0 && price > 0) parts.push(`Order value ${cash(qty * price)}`);
    if (acct && side === "BUY") parts.push(`${cash(acct.available)} cash available`);
    if (acct && side === "SELL") {
        const held = acct.positions.find((p) => p.symbol === sym);
        parts.push(`you can sell ${held ? int(held.sellable) : 0} ${sym}`);
    }
    $("tCost").textContent = parts.join(" · ");
    $("qtyMax").hidden = !acct;
}

// the most the account can buy at this price, or sell of this market
function maxQuantity() {
    const sym = $("tSymbol").value.trim().toUpperCase();
    if (side === "SELL") {
        const held = acct.positions.find((p) => p.symbol === sym);
        return held ? held.sellable : 0;
    }
    const price = Number($("tPrice").value);
    return price > 0 ? Math.floor(acct.available / price) : 0;
}

// ----------------------------------------------------------------- quote
async function refreshQuote() {
    let s;
    try { s = await api(`/trading/symbols/${symbol}`); }
    catch (e) { if (e.status === 404) { quote = null; renderEmptyQuote(); return; } throw e; }
    quote = s;
    $("quoteSymbol").replaceChildren(...title(symbol));
    const price = $("quotePrice");
    if (price.sym === symbol && price.last !== undefined && s.last !== null) flash(price, s.last - price.last);
    price.sym = symbol;
    price.last = s.last === null ? undefined : s.last;
    price.textContent = money(s.last);
    const chg = $("quoteChange");
    chg.className = `chg ${trend(s.change)}`;
    chg.textContent = s.change === null ? "No trades yet" : `${signed(s.change)} (${signed(s.change_pct)}%)`;
    const stats = [["Open", money(s.open)], ["High", money(s.high)], ["Low", money(s.low)], ["VWAP", money(s.vwap)],
        ["Best bid", money(s.best_bid)], ["Best ask", money(s.best_ask)], ["Volume", int(s.volume)], ["Trades", int(s.trades)]];
    if (hasLivePrice(s)) stats.push(["Live price", money(s.reference)],
        ["Gap to live", s.gap_pct === null ? "–" : `${signed(s.gap_pct, 3)}%`]);
    $("quoteStats").replaceChildren(...stats.map(([k, v]) => el("div", {}, el("dt", { text: k }), el("dd", { text: v }))));
    renderFeed(s);
    renderPressure(s);
    const fill = s.last || (s.feed_live ? s.reference : null);
    if (!$("tPrice").value && fill) $("tPrice").value = fill.toFixed(2);
    renderCost();
}

// three split bars: buyers' side in green, sellers' side in red
function renderPressure(s) {
    const total = (s.buys || 0) + (s.sells || 0);
    $("pressure").hidden = !total;
    if (!total) return;
    const split = (bar, a, b) => { $(bar).style.width = `${a + b ? a / (a + b) * 100 : 50}%`; };
    $("pBuys").textContent = int(s.buys);
    $("pSells").textContent = int(s.sells);
    split("pTradesBar", s.buys, s.sells);
    $("pBuyVol").textContent = compact(s.buy_volume);
    $("pSellVol").textContent = compact(s.sell_volume);
    split("pVolBar", s.buy_volume, s.sell_volume);
    $("pBuyers").textContent = int(s.buyers);
    $("pSellers").textContent = int(s.sellers);
    split("pTradersBar", s.buyers, s.sellers);
}

function hasLivePrice(s) {
    return Boolean(s) && s.reference !== null && s.reference !== undefined;
}

// the line under the price: is the real market feed working
function renderFeed(s) {
    const line = $("feedLine");
    line.hidden = !hasLivePrice(s);
    if (line.hidden) return;
    line.classList.toggle("live", s.feed_live);
    $("feedText").textContent = s.feed_live
        ? `Live market price ${money(s.reference)} (Binance)`
        : `Live feed offline. Last real price ${money(s.reference)}. The bots use simulated prices.`;
}

// quote box when a stock has no orders yet
function renderEmptyQuote() {
    $("quoteSymbol").replaceChildren(...title(symbol));
    $("quotePrice").textContent = "–";
    $("quoteChange").textContent = "No orders yet";
    $("quoteStats").replaceChildren();
    $("pressure").hidden = true;
    renderFeed(null);
}

// ----------------------------------------------------------------- chart
async function refreshChart() {
    let candles = [];
    try { ({ candles } = await api(`/trading/symbols/${symbol}/candles?interval=${interval}&limit=60`)); }
    catch (e) { if (e.status !== 404) throw e; }
    if (proChart()) drawProChart(candles);
    else drawChart(candles);
}

// sets up the chart library once; false means use the canvas chart below
function proChart() {
    if (pro !== null) return pro;
    const L = window.LightweightCharts;
    if (!L) return (pro = false);
    try {
        $("priceChartPro").hidden = false;
        $("priceChart").hidden = true;
        const chart = L.createChart($("priceChartPro"), {
            autoSize: true,
            timeScale: { timeVisible: true, secondsVisible: true, borderVisible: false, maxBarSpacing: 18 },
            rightPriceScale: { borderVisible: false },
            crosshair: { mode: L.CrosshairMode.Normal },
        });
        const candles = chart.addSeries(L.CandlestickSeries, { borderVisible: false });
        const volume = chart.addSeries(L.HistogramSeries, {
            priceFormat: { type: "volume" }, priceScaleId: "", lastValueVisible: false, priceLineVisible: false });
        candles.priceScale().applyOptions({ scaleMargins: { top: 0.08, bottom: 0.26 } });
        volume.priceScale().applyOptions({ scaleMargins: { top: 0.84, bottom: 0 } });
        pro = { L, chart, candles, volume, live: null };
    } catch (e) {
        console.error(e);
        $("priceChartPro").hidden = true;
        $("priceChart").hidden = false;
        pro = false;
    }
    return pro;
}

function drawProChart(candles) {
    const { L, chart, volume } = pro;
    const up = css("--up"), down = css("--down"), rule = css("--rule-soft");
    chart.applyOptions({
        layout: { background: { color: "transparent" }, textColor: css("--muted"), fontFamily: css("--mono") },
        grid: { vertLines: { color: rule }, horzLines: { color: rule } },
    });
    pro.candles.applyOptions({ upColor: up, downColor: down, wickUpColor: up, wickDownColor: down });

    // the library shows UTC, so shift to local time
    const shift = new Date().getTimezoneOffset() * 60;
    pro.candles.setData(candles.map((c) => ({ time: c.start - shift, open: c.open, high: c.high, low: c.low, close: c.close })));
    volume.setData(candles.map((c) => ({ time: c.start - shift, value: c.volume, color: (c.close >= c.open ? up : down) + "55" })));

    // dashed line at the real market price
    const real = quote && quote.symbol === symbol && quote.feed_live ? quote.reference : null;
    if (real === null && pro.live) {
        pro.candles.removePriceLine(pro.live);
        pro.live = null;
    } else if (real !== null) {
        const line = { price: real, color: css("--accent"), lineWidth: 1, lineStyle: L.LineStyle.Dashed, title: "Live" };
        if (pro.live) pro.live.applyOptions(line);
        else pro.live = pro.candles.createPriceLine(line);
    }

    const empty = $("chartEmpty");
    empty.hidden = candles.length > 0;
    empty.textContent = real !== null
        ? "No trades yet. Start the market simulation and the bots will trade around the live price."
        : "The chart appears after the first trade. Place two crossing orders, or start the market simulation.";

    const key = `${symbol}:${interval}:${candles.length > 0}`;
    if (key !== fitted) {
        chart.timeScale().fitContent();
        fitted = key;
    }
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
        const first = seenTrades.sym !== symbol;
        if (first) seenTrades = { sym: symbol, ids: new Set() };
        const fresh = (t) => !first && !still && !seenTrades.ids.has(t.trade_id);
        const classes = trades.map((t) => fresh(t) ? "fresh" : "");
        trades.forEach((t) => seenTrades.ids.add(t.trade_id));
        $("tradeRows").replaceChildren(...(trades.length ? trades.map((t, i) => {
            const buy = t.aggressor === "BUY", tone = buy ? "up" : "down";
            return el("tr", { class: classes[i] },
                el("td", { text: time(t.timestamp) }),
                el("td", {}, el("span", { class: `side-tag ${tone}`, text: buy ? "Buy" : "Sell" })),
                el("td", { class: `num ${tone}`, text: money(t.price) }),
                el("td", { class: "num", text: t.quantity }), el("td", { text: t.buyer }), el("td", { text: t.seller }));
        }) : [el("tr", {}, el("td", { colspan: 6, class: "empty", text: `No ${symbol} trades yet.` }))]));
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
    const live = Object.values(s.price_source || {}).includes("live");
    $("simStatus").textContent = s.running
        ? `${s.traders.length} automated traders have sent ${int(s.orders_sent)} orders on ${s.symbols.join(", ")}. `
            + (live ? "Prices follow the live market." : "Prices are simulated.")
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
    renderCost();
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
                username: $("tTrader").value.trim(), side, price: $("tPrice").value, quantity: $("tQty").value, symbol: sym } });
            sessionStorage.setItem("trade.trader", $("tTrader").value.trim());
            msg.className = "form-msg ok";
            msg.textContent = `Order sent: ${r.order.side === "BUY" ? "buy" : "sell"} ${r.order.quantity} ${r.order.symbol} at ${money(r.order.price)}. The exchange is matching it.`;
            refreshAccount();
            if (sym !== symbol) setSymbol(sym); else setTimeout(refreshAll, 400);
        } catch (err) {
            msg.className = "form-msg err";
            msg.textContent = err.message;
        } finally {
            btn.disabled = false;
        }
    });
    ["tQty", "tPrice", "tSymbol"].forEach((id) => $(id).addEventListener("input", renderCost));
    $("qtyQuick").addEventListener("click", (e) => {
        const b = e.target.closest("button");
        if (!b) return;
        const qty = b.dataset.q === "max" ? maxQuantity() : Number(b.dataset.q);
        if (qty < 1) { toast(side === "BUY" ? "Not enough cash for one share at this price" : "You have none to sell", true); return; }
        $("tQty").value = qty;
        renderCost();
    });
    $("simToggle").addEventListener("click", async () => {
        const running = $("simToggle").classList.contains("running");
        try {
            renderSim(await api("/trading/simulation", { method: "PUT", body: running
                ? { running: false } : { running: true, symbols: [symbol], interval_seconds: 0.7 } }));
            toast(running ? "Market simulation stopped" : `Market simulation started on ${symbol}`);
        } catch (err) { toast(err.message, true); }
    });
    $("hCash").addEventListener("click", (e) => { e.preventDefault(); $("walletPanel").scrollIntoView({ behavior: "smooth", block: "center" }); });
    $("cStartBtn").addEventListener("click", startRound);
    $("cLengths").addEventListener("click", (e) => {
        const b = e.target.closest("button");
        if (!b) return;
        roundLength = Number(b.dataset.s);
        $("cLengths").querySelectorAll("button").forEach((x) => x.classList.toggle("on", x === b));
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
    refreshWatchlist(); refreshQuote().then(refreshChart); refreshBook(); refreshTab();
}

// called when you open the trading page
export function mount() {
    wire();
    $("tSymbol").value = symbol;
    stops = [poll(refreshWatchlist, 2000), poll(refreshQuote, 1000), poll(refreshChart, 2000),
        poll(refreshBook, 1000), poll(refreshTab, 1500), poll(refreshSim, 2000), poll(refreshTraders, 3000), poll(refreshAccount, 1500), poll(refreshCompetition, 1000)];
}

// called when you leave the page - stop updating
export function unmount() {
    stops.forEach((s) => s());
    stops = [];
}
