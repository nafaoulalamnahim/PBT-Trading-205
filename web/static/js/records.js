// records.js - the records page
// shows what is saved in the database (messages, orders, trades, contacts)
// with search, pages of 25, csv export and a clear button

import { api, poll, $, el, int, money, bytes, dateTime, avatar, toast } from "./lib.js";

const PAGE = 25;

// who started the trade: a "buyer" or "seller" chip
function initiatedBy(aggressor) {
    if (!aggressor) return "–";
    if (aggressor === "BUY") return el("span", { class: "chip buy", text: "buyer" });
    return el("span", { class: "chip sell", text: "seller" });
}

// column definitions per record type: [header, cell renderer, class]
const COLUMNS = {
    messages: [
        ["Time", (r) => dateTime(r.timestamp), "dim"],
        ["Room", (r) => el("span", { class: "chip chat", text: `#${r.room}` })],
        ["User", (r) => person(r.username)],
        ["Type", (r) => el("span", { class: "chip neutral", text: r.type })],
        ["Text", (r) => r.text || "–", "wrap"],
    ],
    orders: [
        ["Time", (r) => dateTime(r.timestamp), "dim"],
        ["Order id", (r) => r.order_id, "dim"],
        ["Trader", (r) => person(r.username)],
        ["Side", (r) => el("span", { class: `chip ${r.side === "BUY" ? "buy" : "sell"}`, text: r.side })],
        ["Symbol", (r) => el("strong", { text: r.symbol })],
        ["Qty", (r) => int(r.quantity), "num"],
        ["Limit price", (r) => money(r.price), "num"],
    ],
    trades: [
        ["Time", (r) => dateTime(r.timestamp), "dim"],
        ["Symbol", (r) => el("strong", { text: r.symbol })],
        ["Price", (r) => money(r.price), "num"],
        ["Qty", (r) => int(r.quantity), "num"],
        ["Value", (r) => money(r.price * r.quantity), "num"],
        ["Buyer", (r) => person(r.buyer)],
        ["Seller", (r) => person(r.seller)],
        ["Initiated by", (r) => initiatedBy(r.aggressor)],
        ["Trade id", (r) => r.trade_id, "dim"],
    ],
    contacts: [
        ["Time", (r) => dateTime(r.timestamp), "dim"],
        ["Arrived", (r) => person(r.person_a)],
        ["Already there", (r) => person(r.person_b)],
        ["Square", (r) => `(${r.x}, ${r.y})`, "num"],
    ],
};

const LABEL = { messages: "chat messages", orders: "orders", trades: "trades", contacts: "contacts" };

let kind = "messages";
let query = "";
let offset = 0;
let total = 0;
let stops = [];
let searchTimer = null;
let ready = false;

// avatar + name
function person(name) {
    return el("span", { style: "display:inline-flex;align-items:center;gap:8px" }, avatar(name, "avatar sm"), name);
}

// url parameters, with the search text if there is one
function params(extra = {}) {
    const p = new URLSearchParams(extra);
    if (query) p.set("q", query);
    return p;
}

// the table header row
function renderHead() {
    $("recordHead").replaceChildren(el("tr", {}, COLUMNS[kind].map(([h, , cls]) => el("th", { class: cls === "num" ? "num" : null, text: h }))));
}

// load the current page of records
async function refreshTable() {
    const page = await api(`/records/${kind}?${params({ limit: PAGE, offset })}`);
    total = page.total;
    if (offset > 0 && offset >= total) { // rows were deleted under us
        offset = Math.max(0, Math.floor((total - 1) / PAGE) * PAGE);
        return refreshTable();
    }
    const rows = page.items.map((r) => el("tr", {}, COLUMNS[kind].map(([, render, cls]) => el("td", { class: cls || null }, render(r)))));
    $("recordRows").replaceChildren(...rows);
    $("recordEmpty").hidden = rows.length > 0;
    $("recordEmpty").textContent = query
        ? `No ${LABEL[kind]} match “${query}”.`
        : `No ${LABEL[kind]} stored yet. Use the prototypes (or the command-line programs) and they will appear here.`;
    $("recordRange").textContent = total
        ? `Showing ${int(offset + 1)}–${int(offset + rows.length)} of ${int(total)} ${LABEL[kind]}${query ? " (filtered)" : ""}`
        : "";
    $("recordPrev").disabled = offset === 0;
    $("recordNext").disabled = offset + PAGE >= total;
    $("recordExport").href = `/api/v1/records/${kind}/export.csv?${params()}`;
    $("recordExport").setAttribute("download", `pbt205_${kind}.csv`);
}

// the record counts at the top
async function refreshSummary() {
    const r = await api("/records");
    for (const [k, n] of Object.entries(r.counts)) {
        const node = document.querySelector(`[data-count="${k}"]`);
        if (node) node.textContent = int(n);
    }
    const db = r.database;
    $("dbInfo").textContent = `${db.engine} · ${db.database}${db.size_bytes !== undefined ? ` · ${bytes(db.size_bytes)}` : ""}`
        + ` · ${int(r.recorder.written)} rows written this session`
        + (r.recorder.pending ? ` · ${int(r.recorder.pending)} waiting` : "")
        + (r.recorder.dropped ? ` · ${int(r.recorder.dropped)} dropped` : "");
}

// switch to another table (messages, orders, trades, contacts)
function select(next) {
    kind = next;
    offset = 0;
    document.querySelectorAll("#recordTabs button").forEach((b) => b.classList.toggle("on", b.dataset.kind === kind));
    document.querySelectorAll("#recordKpis .kpi-btn").forEach((b) => b.classList.toggle("on", b.dataset.kind === kind));
    renderHead();
    $("recordRows").replaceChildren();
    refreshTable().catch(() => {});
}

// ask "are you sure?" before deleting records
function confirmClear() {
    const dialog = $("confirmDialog");
    $("confirmTitle").textContent = `Delete all stored ${LABEL[kind]}?`;
    $("confirmText").textContent = `This permanently removes ${int(total)} ${LABEL[kind]} from the database and from the console's history. `
        + "Live programs keep running; new traffic will be recorded again.";
    dialog.returnValue = "";
    dialog.showModal();
    dialog.addEventListener("close", async () => {
        if (dialog.returnValue !== "ok") return;
        try {
            await api(`/records?kind=${kind}`, { method: "DELETE" });
            toast(`Deleted stored ${LABEL[kind]}`);
            offset = 0;
            await Promise.all([refreshTable(), refreshSummary()]);
        } catch (e) {
            toast(e.message, true);
        }
    }, { once: true });
}

// connect the buttons (only once)
function setup() {
    if (ready) return;
    ready = true;
    $("recordTabs").addEventListener("click", (e) => {
        const b = e.target.closest("button");
        if (b) select(b.dataset.kind);
    });
    $("recordKpis").addEventListener("click", (e) => {
        const b = e.target.closest(".kpi-btn");
        if (b) select(b.dataset.kind);
    });
    $("recordSearch").addEventListener("input", (e) => {
        clearTimeout(searchTimer);
        searchTimer = setTimeout(() => {
            query = e.target.value.trim();
            offset = 0;
            refreshTable().catch(() => {});
        }, 250);
    });
    $("recordPrev").addEventListener("click", () => { offset = Math.max(0, offset - PAGE); refreshTable().catch(() => {}); });
    $("recordNext").addEventListener("click", () => { if (offset + PAGE < total) { offset += PAGE; refreshTable().catch(() => {}); } });
    $("recordClear").addEventListener("click", confirmClear);
}

// called when you open the records page
export function mount() {
    setup();
    select(kind);
    stops = [poll(refreshTable, 3000), poll(refreshSummary, 3000)];
}

// called when you leave the page - stop updating
export function unmount() {
    stops.forEach((s) => s());
    stops = [];
}
