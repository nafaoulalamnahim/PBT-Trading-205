// tracing.js - the contact tracing page (task 3)
// board with people moving, heatmap, contact list, network graph
// add/remove people and ask "who did X meet?" (goes to tracker.py through RabbitMQ)

import { api, poll, $, el, time, int, avatar, colourFor, toast, setupCanvas, css } from "./lib.js";

let layer = "trails";
let stops = [];
let wired = false;
let lastBoard = null;
let heat = { max: 0, cells: [] };
let highlight = null;
let highlightContacts = new Set();
let lastEventId = 0;
const nodes = new Map(); // graph layout state survives refreshes

// ----------------------------------------------------------------- board
function geometry(board) {
    const canvas = $("board");
    const { ctx, w, h } = setupCanvas(canvas);
    const cell = Math.min(w / board.width, h / board.height);
    const ox = (w - cell * board.width) / 2, oy = (h - cell * board.height) / 2;
    return { ctx, w, h, cell, ox, oy };
}

// draw the board: grid, people and their trails (or the heatmap)
function drawBoard() {
    const board = lastBoard;
    if (!board) return;
    const { ctx, w, h, cell, ox, oy } = geometry(board);
    ctx.clearRect(0, 0, w, h);
    const rule = css("--rule-soft"), amber = css("--tracing");

    if (layer === "heat" && heat.max > 0) {
        for (const c of heat.cells) {
            if (c.x >= board.width || c.y >= board.height) continue;
            ctx.fillStyle = `rgba(183,121,31,${0.08 + 0.75 * (c.visits / heat.max)})`;
            ctx.fillRect(ox + c.x * cell, oy + c.y * cell, cell, cell);
        }
    }
    if (cell >= 7) {
        ctx.strokeStyle = rule; ctx.lineWidth = 1; ctx.beginPath();
        for (let i = 0; i <= board.width; i++) { const x = Math.round(ox + i * cell) + 0.5; ctx.moveTo(x, oy); ctx.lineTo(x, oy + board.height * cell); }
        for (let j = 0; j <= board.height; j++) { const y = Math.round(oy + j * cell) + 0.5; ctx.moveTo(ox, y); ctx.lineTo(ox + board.width * cell, y); }
        ctx.stroke();
    }
    ctx.strokeStyle = css("--rule"); ctx.strokeRect(ox + 0.5, oy + 0.5, board.width * cell - 1, board.height * cell - 1);

    for (const s of board.shared_cells) {
        ctx.fillStyle = "rgba(183,121,31,.18)";
        ctx.fillRect(ox + s.x * cell, oy + s.y * cell, cell, cell);
        ctx.strokeStyle = amber; ctx.lineWidth = 2;
        ctx.strokeRect(ox + s.x * cell + 1, oy + s.y * cell + 1, cell - 2, cell - 2);
    }
    const centre = (x, y) => [ox + x * cell + cell / 2, oy + y * cell + cell / 2];
    if (layer === "trails") {
        for (const p of board.people) {
            if (p.trail.length < 2) continue;
            ctx.strokeStyle = colourFor(p.person); ctx.lineWidth = Math.max(1.5, cell * 0.08);
            for (let i = 1; i < p.trail.length; i++) {
                ctx.globalAlpha = 0.12 + 0.5 * (i / p.trail.length);
                const [x1, y1] = centre(...p.trail[i - 1]), [x2, y2] = centre(...p.trail[i]);
                ctx.beginPath(); ctx.moveTo(x1, y1); ctx.lineTo(x2, y2); ctx.stroke();
            }
            ctx.globalAlpha = 1;
        }
    }
    const perCell = new Map();
    const r = Math.max(3.5, Math.min(cell * 0.32, 15));
    for (const p of board.people) {
        const key = `${p.x},${p.y}`;
        const k = perCell.get(key) || 0;
        perCell.set(key, k + 1);
        let [cx, cy] = centre(p.x, p.y);
        cx += k * Math.min(cell * 0.18, 7); cy += k * Math.min(cell * 0.18, 7);
        const dim = highlight && p.person !== highlight && !highlightContacts.has(p.person);
        ctx.globalAlpha = dim ? 0.25 : 1;
        ctx.beginPath(); ctx.arc(cx, cy, r, 0, Math.PI * 2);
        ctx.fillStyle = colourFor(p.person); ctx.fill();
        if (p.person === highlight) { ctx.lineWidth = 3; ctx.strokeStyle = css("--ink"); ctx.stroke(); }
        if (r >= 9) {
            ctx.fillStyle = "#fff"; ctx.font = `600 ${Math.round(r)}px ${css("--sans")}`;
            ctx.textAlign = "center"; ctx.textBaseline = "middle";
            ctx.fillText(p.person[0].toUpperCase(), cx, cy + 1);
        }
        ctx.globalAlpha = 1;
    }
}

// get the board from the server and draw it
async function refreshBoard() {
    lastBoard = await api("/tracing/board");
    if (layer === "heat") heat = await api("/tracing/heatmap");
    drawBoard();
    renderPeople(lastBoard.people);
}

// the list of people on the board
function renderPeople(people) {
    $("peopleList").replaceChildren(...(people.length ? people.map((p) => el("li", {},
        avatar(p.person),
        el("span", { class: "grow" }, el("button", { class: "link", type: "button", text: p.person, onclick: () => query(p.person) })),
        el("span", { class: "pos", text: `(${p.x}, ${p.y})` }),
        el("span", { class: "pos", text: `${p.contacts} met`, title: "Contacts logged" }),
        p.simulated ? el("button", { class: "remove admin-only", type: "button", "aria-label": `Remove ${p.person}`, title: "Remove",
            text: "×", onclick: () => removePerson(p.person) }) : el("span", { class: "pos", title: "Started from the terminal", text: "CLI" })))
        : [el("li", { class: "hint", text: "Nobody on the board. Add someone above, or run person.py in a terminal." })]));
}

// take someone off the board
async function removePerson(name) {
    try { await api(`/tracing/people/${encodeURIComponent(name)}`, { method: "DELETE" }); toast(`${name} left the board`); }
    catch (e) { toast(e.message, true); }
}

// ----------------------------------------------------------------- query
async function query(name) {
    $("qName").value = name;
    const out = $("queryResult");
    out.replaceChildren(el("p", { class: "hint", text: "Asking the tracker…" }));
    try {
        const r = await api(`/tracing/people/${encodeURIComponent(name)}/contacts`);
        highlight = r.person;
        highlightContacts = new Set(r.names);
        out.replaceChildren(r.names.length
            ? el("div", {}, el("p", {}, `${r.person} met `, el("span", { class: "names", text: r.names.join(", ") }), " (most recent first)."),
                el("ol", {}, ...r.contacts.slice(0, 50).map((c) => el("li", {}, `${c.name} at (${c.x}, ${c.y}), ${time(c.timestamp)}`))))
            : el("p", { text: `${r.person} hasn't met anyone yet.` }));
    } catch (e) {
        highlight = null; highlightContacts = new Set();
        out.replaceChildren(el("p", { class: "field-error", text: e.message }));
    }
    drawBoard();
}

// ------------------------------------------------------------ stats strip
async function refreshStats() {
    const s = await api("/tracing/stats");
    const items = [["People on the board", int(s.people_on_board)], ["Contacts logged", int(s.contacts_logged)],
        ["Squares shared right now", int(s.squares_shared_now)],
        ["Most contacts", s.most_contacts ? `${s.most_contacts.person} (${s.most_contacts.contacts})` : "–"]];
    $("tracingStats").replaceChildren(...items.map(([k, v]) => el("div", {}, el("dt", { text: k }), el("dd", { text: v }))));
}

// ---------------------------------------------------------- network graph
async function refreshGraph() {
    const g = await api("/tracing/graph");
    const W = 520, H = 300;
    for (const n of g.nodes) if (!nodes.has(n.id)) nodes.set(n.id, { x: W / 2 + (Math.random() - .5) * 200, y: H / 2 + (Math.random() - .5) * 120, vx: 0, vy: 0 });
    for (const id of [...nodes.keys()]) if (!g.nodes.find((n) => n.id === id)) nodes.delete(id);
    // simple force layout: repulsion, springs along edges, pull to centre
    for (let it = 0; it < 80; it++) {
        const list = [...nodes.entries()];
        for (const [, a] of list) { a.vx *= 0.6; a.vy *= 0.6; a.vx += (W / 2 - a.x) * 0.004; a.vy += (H / 2 - a.y) * 0.006; }
        for (let i = 0; i < list.length; i++) for (let j = i + 1; j < list.length; j++) {
            const a = list[i][1], b = list[j][1];
            let dx = a.x - b.x, dy = a.y - b.y; const d2 = dx * dx + dy * dy + 0.01, f = 900 / d2;
            const d = Math.sqrt(d2); dx /= d; dy /= d;
            a.vx += dx * f; a.vy += dy * f; b.vx -= dx * f; b.vy -= dy * f;
        }
        for (const e of g.edges) {
            const a = nodes.get(e.source), b = nodes.get(e.target);
            if (!a || !b) continue;
            const dx = b.x - a.x, dy = b.y - a.y, d = Math.sqrt(dx * dx + dy * dy) || 1, f = (d - 90) * 0.02;
            a.vx += dx / d * f; a.vy += dy / d * f; b.vx -= dx / d * f; b.vy -= dy / d * f;
        }
        for (const [, a] of list) { a.x = Math.min(W - 24, Math.max(24, a.x + a.vx)); a.y = Math.min(H - 24, Math.max(16, a.y + a.vy)); }
    }
    const NS = "http://www.w3.org/2000/svg";
    const mk = (tag, attrs, text) => { const n = document.createElementNS(NS, tag); for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v); if (text) n.textContent = text; return n; };
    const maxC = Math.max(1, ...g.edges.map((e) => e.contacts));
    const svg = $("graph");
    svg.replaceChildren(
        ...g.edges.map((e) => { const a = nodes.get(e.source), b = nodes.get(e.target);
            return mk("line", { x1: a.x, y1: a.y, x2: b.x, y2: b.y, class: "g-edge", "stroke-width": 1 + 5 * (e.contacts / maxC) }); }),
        ...g.nodes.map((n) => { const p = nodes.get(n.id);
            const grp = mk("g", { opacity: n.on_board ? 1 : 0.45, style: "cursor:pointer" });
            grp.append(mk("circle", { cx: p.x, cy: p.y, r: 7 + Math.min(n.connections, 8) * 1.5, fill: colourFor(n.id), class: "g-node" }),
                mk("text", { x: p.x, y: p.y + 24 + Math.min(n.connections, 8) * 1.5, class: "g-label" }, n.id));
            grp.addEventListener("click", () => query(n.id));
            return grp; }));
    if (!g.nodes.length) svg.append(mk("text", { x: W / 2, y: H / 2, class: "g-label", fill: css("--muted") }, "The network grows as people meet."));
}

// ------------------------------------------------------------- event feed
async function refreshEvents() {
    const { events } = await api(`/tracing/events?after=${lastEventId}`);
    if (!events.length) return;
    lastEventId = events[0].id;
    const list = $("eventList");
    for (const e of [...events].reverse()) {
        list.prepend(el("li", {}, el("span", {}, `${e.people[0]} met ${e.people[1]} at (${e.x}, ${e.y})`), el("time", { text: time(e.timestamp) })));
    }
    while (list.children.length > 120) list.lastElementChild.remove();
}

// connect the buttons and forms (only once)
function wire() {
    if (wired) return;
    wired = true;
    $("addPerson").addEventListener("submit", async (e) => {
        e.preventDefault();
        const msg = $("pMsg");
        try {
            const r = await api("/tracing/people", { method: "POST", body: {
                person: $("pName").value.trim(), board_size: Number($("pSize").value), speed: $("pSpeed").value } });
            msg.className = "form-msg ok";
            msg.textContent = `${r.person.person} joined a ${r.person.board_size} × ${r.person.board_size} board.`;
            $("pName").value = "";
            refreshBoard();
        } catch (err) { msg.className = "form-msg err"; msg.textContent = err.message; }
    });
    $("queryForm").addEventListener("submit", (e) => { e.preventDefault(); query($("qName").value.trim()); });
    $("layerPick").addEventListener("click", async (e) => {
        const b = e.target.closest("button");
        if (!b) return;
        layer = b.dataset.layer;
        $("layerPick").querySelectorAll("button").forEach((x) => x.classList.toggle("on", x === b));
        if (layer === "heat") heat = await api("/tracing/heatmap");
        drawBoard();
    });
    $("board").addEventListener("click", (e) => {
        if (!lastBoard) return;
        const { cell, ox, oy } = geometry(lastBoard);
        const rect = $("board").getBoundingClientRect();
        const x = Math.floor((e.clientX - rect.left - ox) / cell), y = Math.floor((e.clientY - rect.top - oy) / cell);
        const hit = lastBoard.people.find((p) => p.x === x && p.y === y);
        if (hit) query(hit.person);
        else { highlight = null; highlightContacts = new Set(); drawBoard(); }
    });
    window.addEventListener("resize", () => { if (!$("view-tracing").hidden) drawBoard(); });
}

// called when you open the tracing page
export function mount() {
    wire();
    stops = [poll(refreshBoard, 500), poll(refreshStats, 1500), poll(refreshGraph, 2500), poll(refreshEvents, 1000)];
}

// called when you leave the page - stop updating
export function unmount() {
    stops.forEach((s) => s());
    stops = [];
}
