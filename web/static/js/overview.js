// overview.js - the system map page
// draws the 3 exchanges and the programs connected to them,
// live message counts and the message inspector (every message going through RabbitMQ)

import { api, poll, $, el, time, int, bytes, reducedMotion } from "./lib.js";

const SVG = "http://www.w3.org/2000/svg";
const HUB = { x: 380, y: 215 };
const EXCHANGES = {
    chat: { x: 185, y: 128, keys: ["room.*", "typing.*"], label: { x: 300, y: 140, anchor: "middle" }, clients: [
        { x: 66, y: 52, label: "chat.py (terminal)" }, { x: 66, y: 204, label: "Console chat" }] },
    trading: { x: 575, y: 128, keys: ["orders.*", "trades.*", "book.*"], label: { x: 462, y: 128, anchor: "middle" }, clients: [
        { x: 694, y: 44, label: "sendOrder" }, { x: 694, y: 128, label: "exchange" }, { x: 694, y: 212, label: "Console trading" }] },
    tracing: { x: 380, y: 340, keys: ["position", "query", "query-response"], label: { x: 424, y: 262, anchor: "start" }, clients: [
        { x: 214, y: 408, label: "person" }, { x: 380, y: 418, label: "tracker" }, { x: 546, y: 408, label: "query / console" }] },
};

let stopStats = null;
let stopInspector = null;
let stopKpis = null;
let lastTotals = null;
let lastId = 0;
let filter = "";
let pulses = [];
let raf = null;
const counters = {};

// make an svg shape
function svg(tag, attrs, text) {
    const n = document.createElementNS(SVG, tag);
    for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
    if (text !== undefined) n.textContent = text;
    return n;
}

// draw the system map (only once)
function drawMap() {
    const root = $("topology");
    if (root.dataset.drawn) return;
    root.dataset.drawn = "1";
    const edges = svg("g", {});
    const nodes = svg("g", {});
    for (const [name, ex] of Object.entries(EXCHANGES)) {
        edges.append(svg("line", { x1: HUB.x, y1: HUB.y, x2: ex.x, y2: ex.y, class: `topo-edge ${name}` }));
        // routing keys this exchange carries, one per line, clear of the circles
        const keys = svg("text", { x: ex.label.x, y: ex.label.y, class: "topo-key", "text-anchor": ex.label.anchor });
        ex.keys.forEach((k, i) => keys.append(svg("tspan", { x: ex.label.x, dy: i ? 12 : 0 }, k)));
        edges.append(keys);
        for (const c of ex.clients) {
            edges.append(svg("line", { x1: ex.x, y1: ex.y, x2: c.x, y2: c.y, class: `topo-edge ${name}` }));
            const w = Math.max(84, c.label.length * 6.6 + 18);
            nodes.append(svg("rect", { x: c.x - w / 2, y: c.y - 14, width: w, height: 28, rx: 14, class: "topo-client" }));
            nodes.append(svg("text", { x: c.x, y: c.y + 4, class: "topo-client-label" }, c.label));
        }
        nodes.append(svg("circle", { cx: ex.x, cy: ex.y, r: 46, class: `topo-ex ${name}` }));
        nodes.append(svg("text", { x: ex.x, y: ex.y - 8, class: "topo-ex-name" }, name));
        const count = svg("text", { x: ex.x, y: ex.y + 10, class: "topo-ex-count" }, "0");
        const rate = svg("text", { x: ex.x, y: ex.y + 25, class: "topo-ex-rate" }, "idle");
        nodes.append(count, rate);
        counters[name] = { count, rate };
    }
    nodes.append(svg("circle", { cx: HUB.x, cy: HUB.y, r: 58, class: "topo-hub" }));
    nodes.append(svg("text", { x: HUB.x, y: HUB.y + 2, class: "topo-hub-label" }, "RabbitMQ"));
    nodes.append(svg("text", { x: HUB.x, y: HUB.y + 19, class: "topo-hub-sub" }, "message broker"));
    root.append(edges, svg("g", { id: "pulseLayer" }), nodes);
}

// add moving dots for new messages on an exchange
function spawnPulses(exchange, n) {
    if (reducedMotion()) return;
    const ex = EXCHANGES[exchange];
    const layer = $("pulseLayer");
    for (let i = 0; i < Math.min(n, 6); i++) {
        if (pulses.length > 60) break;
        const from = ex.clients[Math.floor(Math.random() * ex.clients.length)];
        const dot = svg("circle", { r: 4.5, class: `pulse ${exchange}`, cx: from.x, cy: from.y });
        layer.append(dot);
        pulses.push({ dot, path: [from, ex, HUB], start: performance.now() + i * 140, dur: 1100 });
    }
    if (!raf) raf = requestAnimationFrame(animate);
}

// move the dots a little every frame
function animate(now) {
    pulses = pulses.filter((p) => {
        const t = (now - p.start) / p.dur;
        if (t < 0) return true;
        if (t >= 1) { p.dot.remove(); return false; }
        const seg = t < 0.5 ? 0 : 1;
        const lt = seg === 0 ? t * 2 : (t - 0.5) * 2;
        const a = p.path[seg], b = p.path[seg + 1];
        p.dot.setAttribute("cx", a.x + (b.x - a.x) * lt);
        p.dot.setAttribute("cy", a.y + (b.y - a.y) * lt);
        p.dot.setAttribute("opacity", t > 0.9 ? (1 - t) * 10 : 1);
        return true;
    });
    raf = pulses.length ? requestAnimationFrame(animate) : null;
}

// message counts for each exchange
async function refreshStats() {
    const s = await api("/stats");
    for (const [name, e] of Object.entries(s.exchanges)) {
        if (!counters[name]) continue;
        counters[name].count.textContent = `${int(e.total)} messages`;
        counters[name].rate.textContent = e.rate_per_sec > 0 ? `${e.rate_per_sec} per second` : "idle";
        if (lastTotals && e.total > lastTotals[name]) spawnPulses(name, e.total - lastTotals[name]);
    }
    lastTotals = Object.fromEntries(Object.entries(s.exchanges).map(([k, v]) => [k, v.total]));
}

// counts a number up/down to its new value and flashes it, so changes are noticeable
const shown = {};
// count a number up smoothly to its new value
function countTo(id, value, format = (v) => int(Math.round(v))) {
    const node = $(id);
    const from = shown[id];
    shown[id] = value;
    if (from === undefined || from === value || reducedMotion()) { node.textContent = format(value); return; }
    const start = performance.now(), dur = 600;
    node.classList.remove("tick");
    void node.offsetWidth;   // restart the animation
    node.classList.add("tick");
    const step = (now) => {
        const t = Math.min(1, (now - start) / dur), e = 1 - Math.pow(1 - t, 3);
        node.textContent = format(from + (value - from) * e);
        if (t < 1 && shown[id] === value) requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
}

// the number cards at the top of the page
async function refreshKpis() {
    const [s, r] = await Promise.all([api("/stats"), api("/records")]);
    const ex = s.exchanges;
    const total = Object.values(ex).reduce((a, e) => a + e.total, 0);
    const rate = Object.values(ex).reduce((a, e) => a + e.rate_per_sec, 0);
    countTo("kpiMessages", total);
    $("kpiSplit").textContent = ["chat", "trading", "tracing"].map((n) => `${n} ${int(ex[n] ? ex[n].total : 0)}`).join(" · ");
    $("kpiRate").textContent = rate.toFixed(1);
    const c = r.counts;
    countTo("kpiStored", c.messages + c.orders + c.trades + c.contacts);
    $("kpiStoredSplit").textContent = `${int(c.messages)} msgs · ${int(c.orders)} orders · ${int(c.trades)} trades · ${int(c.contacts)} contacts`;
    $("kpiDb").textContent = r.database.size_bytes !== undefined ? bytes(r.database.size_bytes) : r.database.engine;
    $("kpiDbFile").textContent = `${r.database.engine} · ${r.database.database}`;
}

// add messages to the inspector table
function renderRows(messages) {
    const body = $("inspectorRows");
    for (const m of messages) {
        const payload = el("tr", { class: "payload", hidden: true },
            el("td", { colspan: 4 }, el("pre", { text: JSON.stringify(m.payload, null, 2) })));
        const row = el("tr", { class: "row", tabindex: 0, "aria-expanded": "false",
            onclick: () => toggle(row, payload), onkeydown: (e) => { if (e.key === "Enter") toggle(row, payload); } },
            el("td", { text: time(m.received_at) }),
            el("td", {}, el("span", { class: `chip ${m.exchange}`, text: m.exchange })),
            el("td", { class: "key", text: m.routing_key }),
            el("td", { text: m.summary }));
        body.prepend(payload);
        body.prepend(row);
    }
    while (body.children.length > 300) body.lastElementChild.remove();
    $("inspectorEmpty").hidden = body.children.length > 0;
}

// click a row to show / hide its json
function toggle(row, payload) {
    payload.hidden = !payload.hidden;
    row.setAttribute("aria-expanded", String(!payload.hidden));
}

// get new messages for the inspector
async function refreshInspector() {
    const q = new URLSearchParams({ after: lastId, limit: 100 });
    if (filter) q.set("exchange", filter);
    const { messages } = await api(`/messages?${q}`);
    if (messages.length) {
        lastId = messages[messages.length - 1].id;
        renderRows(messages);
    }
}

// the all / chat / trading / tracing filter buttons
function setupFilter() {
    const box = $("inspectorFilter");
    if (box.dataset.ready) return;
    box.dataset.ready = "1";
    box.addEventListener("click", (e) => {
        const b = e.target.closest("button");
        if (!b) return;
        box.querySelectorAll("button").forEach((x) => x.classList.toggle("on", x === b));
        filter = b.dataset.ex;
        lastId = 0;
        $("inspectorRows").replaceChildren();
    });
}

// called when you open the overview page
export function mount() {
    drawMap();
    setupFilter();
    lastTotals = null;
    stopStats = poll(refreshStats, 1000);
    stopInspector = poll(refreshInspector, 1000);
    stopKpis = poll(refreshKpis, 2000);
}

// called when you leave the page - stop updating
export function unmount() {
    stopStats && stopStats();
    stopInspector && stopInspector();
    stopKpis && stopKpis();
}
