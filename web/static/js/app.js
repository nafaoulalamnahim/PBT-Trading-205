// app.js - main file for the browser side
// shows the page that matches the address after "#" (e.g. #trading), chat by default
// each page has mount() (start updating) and unmount() (stop updating)
// so only the page you can see asks the server for data
// also does the dark/light theme and the status lights at the top

import { api, poll, $, int, bytes, account, colourFor } from "./lib.js";
import * as overview from "./overview.js";
import * as chat from "./chat.js";
import * as trading from "./trading.js";
import * as tracing from "./tracing.js";
import * as records from "./records.js";
import * as team from "./team.js";
import * as admin from "./admin.js";

const VIEWS = {
    overview: { module: overview, title: "System map", sub: "Live traffic across all three exchanges" },
    chat: { module: chat, title: "Chat", sub: "Prototype 1" },
    trading: { module: trading, title: "Trading", sub: "Prototype 2" },
    tracing: { module: tracing, title: "Contact tracing", sub: "Prototype 3" },
    records: { module: records, title: "Records", sub: "History saved to the database" },
    team: { module: team, title: "Team", sub: "Group members and contact details" },
    admin: { module: admin, title: "Admin", sub: "Who has joined and what they are doing" },
};

let current = null;

// show the page that matches the address (and hide the old one)
function route() {
    // No "#..." in the address yet? Start on Prototype 1 (Chat).
    const name = (location.hash.replace(/^#\/?/, "") || "chat").split("/")[0];
    const target = VIEWS[name] && (name !== "admin" || $("navPending")) ? name : "chat";
    if (target === current) return;
    if (current) {
        VIEWS[current].module.unmount();
        $(`view-${current}`).hidden = true;
    }
    current = target;
    $(`view-${target}`).hidden = false;
    $("viewTitle").textContent = VIEWS[target].title;
    $("viewSub").textContent = VIEWS[target].sub;
    for (const id of ["viewTitle", "viewSub"]) {   // replay the title animation
        $(id).classList.remove("swap");
        void $(id).offsetWidth;   // makes the browser notice the class was removed
        $(id).classList.add("swap");
    }
    document.title = `${VIEWS[target].title} – PBT205 Prototypes`;
    document.querySelectorAll(".nav-link[data-view]").forEach((a) => {
        a.classList.toggle("active", a.dataset.view === target);
        if (a.dataset.view === target) a.setAttribute("aria-current", "page");
        else a.removeAttribute("aria-current");
    });
    VIEWS[target].module.mount();
}

// the RabbitMQ status light at the top
async function brokerStatus() {
    const box = $("brokerStatus");
    try {
        const s = await api("/stats");
        const rate = Object.values(s.exchanges).reduce((a, e) => a + e.rate_per_sec, 0);
        box.className = `broker ${s.broker.connected ? "ok" : "bad"}`;
        box.lastElementChild.textContent = s.broker.connected
            ? `RabbitMQ connected · ${s.broker.endpoint} · ${rate.toFixed(1)} msg/s`
            : `RabbitMQ ${s.broker.endpoint} unreachable`;
    } catch {
        box.className = "broker bad";
        box.lastElementChild.textContent = "Console server not responding";
    }
}

// the database status pill at the top
async function databaseStatus() {
    const pill = $("dbPill");
    try {
        const r = await api("/records");
        const total = Object.values(r.counts).reduce((a, b) => a + b, 0);
        let engine = r.database.engine;
        if (engine === "sqlite") engine = "SQLite";
        pill.lastElementChild.textContent = `${engine} · ${int(total)} records`;

        // hover text, e.g. "Database data/pbt205.db (2.0 MB)"
        let title = `Database ${r.database.database}`;
        if (r.database.size_bytes !== undefined) title += ` (${bytes(r.database.size_bytes)})`;
        pill.title = title;

        // 1500 records -> "1k" in the menu
        let count = String(total);
        if (total > 999) count = `${Math.floor(total / 1000)}k`;
        $("navRecordCount").textContent = count;
    } catch {
        pill.lastElementChild.textContent = "Database unavailable";
    }
}

// ------------------------------------------------------------------ theme
function applyTheme(theme) {
    document.documentElement.dataset.theme = theme;
    $("themeToggle").querySelector("use").setAttribute("href", theme === "dark" ? "#i-sun" : "#i-moon");
    $("themeToggle").title = theme === "dark" ? "Switch to light theme" : "Switch to dark theme";
    try { localStorage.setItem("pbt205-theme", theme); } catch { /* private mode */ }
    window.dispatchEvent(new Event("themechange"));
}

$("themeToggle").addEventListener("click", () => {
    const html = document.documentElement;
    html.classList.add("theme-anim");   // smooth colour change, only while switching
    applyTheme(html.dataset.theme === "dark" ? "light" : "dark");
    setTimeout(() => html.classList.remove("theme-anim"), 450);
});
applyTheme(document.documentElement.dataset.theme === "light" ? "light" : "dark");

if (account() && $("accountAvatar")) $("accountAvatar").style.background = colourFor(account());

window.addEventListener("hashchange", route);
route();
poll(brokerStatus, 2000);
poll(databaseStatus, 4000);
