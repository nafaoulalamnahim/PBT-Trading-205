// UI test - opens the site in jsdom and checks every page works
// run: node ui_test.mjs http://localhost:8000  (start the server first)

import { JSDOM, VirtualConsole } from "jsdom";
import { buildSync } from "esbuild";
import { webcrypto } from "node:crypto";
import { fileURLToPath } from "node:url";

// server address (default is localhost:8000)
const BASE = process.argv[2] || "http://localhost:8000";

// test account
const TEST_USER = { username: "uitester", password: "ui-test-password-1" };

// check the server is actually running first
try {
    await fetch(BASE + "/", { redirect: "manual" });
} catch {
    console.log(`Cannot reach ${BASE}`);
    console.log("Start the website first with:  python3 start.py");
    process.exit(1);
}

// ---------- helper functions ----------

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

// keeps checking until true or timeout
// needed for trading because the market is random
async function waitFor(check, ms = 15000) {
    const giveUpAt = Date.now() + ms;
    while (!check() && Date.now() < giveUpAt) {
        await sleep(250);
    }
}

let failures = 0;

// prints the result of each check
function report(label, ok, detail = "") {
    if (!ok) failures++;
    const status = ok ? "PASS" : "FAIL";
    const extra = detail !== "" ? "  -> " + detail : "";
    console.log(`${status}  ${label}${extra}`);
}

function postJson(path, data) {
    return fetch(BASE + path, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(data),
    });
}

// ---------- login ----------

// if not logged in it should redirect to /login
const anonPage = await fetch(BASE + "/", { redirect: "manual" });
const sentToLogin =
    anonPage.status === 302 &&
    (anonPage.headers.get("location") || "").includes("/login");

const registerPage = await (await fetch(BASE + "/register")).text();

// register the test user, if it already exists (409) just login
let authReply = await postJson("/api/v1/auth/register", TEST_USER);
if (authReply.status === 409) {
    authReply = await postJson("/api/v1/auth/login", TEST_USER);
}

// keep the cookie so we stay logged in
const cookie = (authReply.headers.get("set-cookie") || "").split(";")[0];

function withCookie(options = {}) {
    return { ...options, headers: { ...(options.headers || {}), Cookie: cookie } };
}

const html = await (await fetch(BASE + "/", withCookie())).text();

// ---------- setting up the fake browser ----------

// save any js errors from the page
const errors = [];
const virtualConsole = new VirtualConsole();
virtualConsole.on("error", (e) => errors.push(String((e && e.stack) || e)));
virtualConsole.on("jsdomError", (e) => {
    // jsdom can't load css files, ignore those errors
    if (!/Could not load (link|script)|stylesheet/.test(e.message)) {
        errors.push("jsdom: " + e.message);
    }
});

const dom = new JSDOM(html, {
    url: BASE + "/",
    runScripts: "outside-only",
    pretendToBeVisual: true,
    virtualConsole,
});
const w = dom.window;

// jsdom doesn't have these so I added fake ones
w.fetch = (url, options) => fetch(new URL(url, BASE), withCookie(options));
w.crypto.randomUUID = () => webcrypto.randomUUID();
w.matchMedia = () => ({ matches: false, addEventListener() {} });
w.navigator.sendBeacon = () => true;
w.HTMLDialogElement.prototype.showModal = function () { this.open = true; };
w.HTMLDialogElement.prototype.close = function () { this.open = false; };

// no real layout in jsdom so just set a size
Object.defineProperty(w.HTMLElement.prototype, "clientWidth", { get() { return 600; } });
Object.defineProperty(w.HTMLElement.prototype, "clientHeight", { get() { return 400; } });

// fake canvas - doesn't draw anything, just counts the draw calls
// so I can check the chart and board are drawing
const drawCount = { fillRect: 0, arc: 0, fillText: 0 };
w.HTMLCanvasElement.prototype.getContext = function () {
    return new Proxy({}, {
        get(target, name) {
            if (name in drawCount) return () => { drawCount[name]++; };
            const isDrawFunction = typeof name === "string" &&
                /^(set|move|line|begin|stroke|fill|clear|arc|save|restore|translate|scale|close)/.test(name);
            return isDrawFunction ? () => {} : target[name];
        },
        set(target, name, value) { target[name] = value; return true; },
    });
};

w.addEventListener("error", (e) => errors.push("window error: " + e.message));
w.addEventListener("unhandledrejection", (e) =>
    errors.push("unhandled: " + ((e.reason && e.reason.stack) || e.reason)));

// shortcuts
const $ = (id) => w.document.getElementById(id);
const click = (selector) => w.document.querySelector(selector).click();
const submit = (form) =>
    form.dispatchEvent(new w.Event("submit", { bubbles: true, cancelable: true }));
async function goTo(page, waitMs) {
    w.location.hash = "#/" + page;
    await sleep(waitMs);
}

// bundle app.js and run it in the fake browser
const appFile = fileURLToPath(new URL("../../web/static/js/app.js", import.meta.url));
const bundle = buildSync({ entryPoints: [appFile], bundle: true, format: "iife", write: false })
    .outputFiles[0].text;
w.eval(bundle);

// ---------- overview page ----------
console.log("\n--- Overview ---");
await sleep(1000);
await goTo("overview", 2500);

report("signed-out visitors are sent to the login page", sentToLogin);
report("registration page has the form",
    registerPage.includes('id="confirm"') && registerPage.includes('name="csrf"'));
report("signed in as the account",
    w.document.body.dataset.user === "uitester" && $("accountName").textContent === "uitester",
    String(authReply.status));
report("overview visible", !$("view-overview").hidden);

const circles = $("topology").querySelectorAll("circle").length;
report("system map drawn", circles >= 4, `${circles} circles`);

report("overview KPI cards filled",
    /\d/.test($("kpiMessages").textContent) && /\d/.test($("kpiStored").textContent),
    `${$("kpiMessages").textContent} msgs, ${$("kpiStored").textContent} stored`);
report("database pill shows record count",
    /records/.test($("dbPill").textContent), $("dbPill").textContent.trim());

// test dark/light mode button, then switch it back
const themeBefore = w.document.documentElement.dataset.theme;
$("themeToggle").click();
const themeAfter = w.document.documentElement.dataset.theme;
report("theme toggle switches theme", themeAfter !== themeBefore, `${themeBefore} -> ${themeAfter}`);
$("themeToggle").click();

report("broker status shows connected",
    $("brokerStatus").className.includes("ok"), $("brokerStatus").textContent.trim());

// ---------- chat ----------
console.log("\n--- Chat ---");
await goTo("chat", 300);
report("chat asks for a name", $("loginDialog").open);
await sleep(500);
report("login offers a room choice",
    $("loginRoom").options.length >= 1, `${$("loginRoom").options.length} rooms`);

// join the general room
$("loginName").value = "uitester";
$("loginRoom").value = "general";
submit($("loginForm"));
$("loginDialog").close();
await sleep(1500);
report("joined the room chosen at login",
    $("roomTitle").textContent === "#general", $("roomTitle").textContent);

// send a test message
$("composerInput").value = "hello from the UI test";
submit($("composer"));
await sleep(1800);
const chatText = $("messageList").textContent;
report("message appears in conversation",
    chatText.includes("hello from the UI test"), chatText.slice(-80));
report("member list shows me", $("memberList").textContent.includes("uitester"));
report("room list rendered",
    $("roomList").children.length >= 1, `${$("roomList").children.length} rooms`);

// ---------- trading ----------
console.log("\n--- Trading ---");
await goTo("trading", 800);

// start the simulation and wait for trades
$("simToggle").click();
await sleep(3000);
await waitFor(() =>
    $("tradeRows").children.length > 0 &&
    !$("tradeRows").textContent.includes("No ") &&
    /\d/.test($("quotePrice").textContent));

report("simulation running", $("simToggle").textContent.includes("Stop"), $("simStatus").textContent);
report("watchlist has symbols", $("watchlist").children.length >= 1);
report("quote price shown", /\d/.test($("quotePrice").textContent), $("quotePrice").textContent);
report("stats grid filled", $("quoteStats").children.length === 8);
report("overview cards filled", /\d/.test($("tkTrades").textContent), $("tkTrades").textContent);
report("trades by market drawn", $("mixDonut").children.length >= 1, `${$("mixDonut").children.length} slices`);
report("profit and loss bars drawn", $("pnlBars").querySelectorAll(".hbar").length >= 1);
report("order book levels",
    $("bookBids").children.length + $("bookAsks").children.length > 0, $("bookSpread").textContent);
report("trades table",
    $("tradeRows").children.length > 0 && !$("tradeRows").textContent.includes("No "),
    `${$("tradeRows").children.length} rows`);

// normal order
$("tTrader").value = "uitester";
$("tPrice").value = "10.00";
submit($("ticket"));
await sleep(800);
report("ticket submits order as the account",
    $("tMsg").className.includes("ok") && $("tTrader").readOnly && $("tTrader").value === "uitester",
    $("tMsg").textContent);

// negative price should give an error
$("tPrice").value = "-5";
submit($("ticket"));
await sleep(500);
report("ticket shows validation error", $("tMsg").className.includes("err"), $("tMsg").textContent);

click('.tab[data-tab="portfolios"]');
await sleep(1200);
const firstRow = $("portfolioRows").firstElementChild;
report("portfolios tab", $("portfolioRows").children.length > 0,
    firstRow ? firstRow.textContent.slice(0, 70) : "");

await sleep(2500);
report("chart drew candles", drawCount.fillRect > 0,
    `${drawCount.fillRect} rects, ${drawCount.fillText} labels`);

// stop simulation
$("simToggle").click();
await sleep(500);

// ---------- contact tracing ----------
console.log("\n--- Contact tracing ---");
await goTo("tracing", 500);

// add 3 fast people so they meet each other
const testPeople = ["uiann", "uiben", "uicat"];
for (const name of testPeople) {
    $("pName").value = name;
    $("pSize").value = "5";
    $("pSpeed").value = "fast";
    submit($("addPerson"));
    await sleep(300);
}
await sleep(5000);

report("people list", $("peopleList").children.length >= 3, `${$("peopleList").children.length} people`);
report("stats strip", $("tracingStats").children.length === 4, $("tracingStats").textContent.slice(0, 90));
report("board drew people", drawCount.arc > 0, `${drawCount.arc} arcs`);
report("contact events listed", $("eventList").children.length > 0, `${$("eventList").children.length} events`);
report("network graph nodes", $("graph").querySelectorAll("circle").length >= 3);

// who did uiann meet
$("qName").value = "uiann";
submit($("queryForm"));
await sleep(1500);
report("tracker query answered",
    /met|hasn't met/.test($("queryResult").textContent), $("queryResult").textContent.slice(0, 80));

// person that doesn't exist
$("qName").value = "ghost";
submit($("queryForm"));
await sleep(1500);
report("unknown person error",
    $("queryResult").textContent.includes("never been"), $("queryResult").textContent);

// heatmap - just making sure it doesn't crash
click('#layerPick button[data-layer="heat"]');
await sleep(800);
report("heatmap layer (no crash)", true);

// delete the test people after
for (const name of testPeople) {
    await fetch(`${BASE}/api/v1/tracing/people/${name}`, withCookie({ method: "DELETE" }));
}

// ---------- message inspector ----------
console.log("\n--- Message inspector ---");
await goTo("overview", 2500);
report("inspector shows messages",
    $("inspectorRows").children.length > 10, `${$("inspectorRows").children.length / 2} messages`);

// only chat messages
click('#inspectorFilter button[data-ex="chat"]');
await sleep(1500);
const keys = [...$("inspectorRows").querySelectorAll("td.key")].map((cell) => cell.textContent);
report("inspector filter (chat only)",
    keys.length > 0 && keys.every((k) => k.startsWith("room.") || k.startsWith("typing.")),
    keys.slice(0, 3).join(", "));

// ---------- records (database) ----------
console.log("\n--- Records ---");
await goTo("records", 2000);
report("records view visible", !$("view-records").hidden && $("viewTitle").textContent === "Records");
report("records KPI counts", /\d/.test(w.document.querySelector('[data-count="messages"]').textContent));
report("stored chat message listed",
    $("recordRows").textContent.includes("hello from the UI test"), $("recordRange").textContent);

// search
$("recordSearch").value = "uitester";
$("recordSearch").dispatchEvent(new w.Event("input"));
await sleep(1200);
const rows = [...$("recordRows").children];
report("record search filters",
    rows.length > 0 && rows.every((row) => row.textContent.includes("uitester")), $("recordRange").textContent);

const exportLink = $("recordExport").getAttribute("href");
report("CSV export link", exportLink.startsWith("/api/v1/records/messages/export.csv"), exportLink);

$("recordSearch").value = "";
$("recordSearch").dispatchEvent(new w.Event("input"));

click('#recordTabs button[data-kind="trades"]');
await sleep(1500);
report("stored trades listed",
    $("recordRows").children.length > 0 && $("recordHead").textContent.includes("Buyer"), $("recordRange").textContent);

click('#recordKpis [data-kind="contacts"]');
await sleep(1500);
report("stored contacts listed", $("recordRows").children.length > 0, $("recordRange").textContent);

// orders - 25 per page, check next button
click('#recordTabs button[data-kind="orders"]');
await sleep(1500);
const match = $("recordRange").textContent.match(/of ([\d,]+)/);
const orderTotal = match ? Number(match[1].replace(/,/g, "")) : 0;
report("orders paginate",
    orderTotal > 0 &&
    $("recordRows").children.length === Math.min(25, orderTotal) &&
    $("recordNext").disabled === (orderTotal <= 25),
    $("recordRange").textContent);

if (orderTotal > 25) {
    $("recordNext").click();
    await sleep(1200);
    report("next page", $("recordRange").textContent.startsWith("Showing 26"), $("recordRange").textContent);
}

// clear button should ask first, I press cancel so nothing gets deleted
$("recordClear").click();
report("clear asks for confirmation", $("confirmDialog").open, $("confirmTitle").textContent);
$("confirmDialog").returnValue = "cancel";
$("confirmDialog").close();
$("confirmDialog").dispatchEvent(new w.Event("close"));
await sleep(800);
report("cancel keeps the records", $("recordRows").children.length > 0);

// ---------- results ----------
console.log("\n=================================");
if (errors.length) {
    console.log(`JS ERRORS (${errors.length}):`);
    console.log(errors.join("\n"));
} else {
    console.log("No JavaScript errors.");
}
console.log(failures === 0 ? "ALL CHECKS PASSED" : `${failures} CHECK(S) FAILED`);
console.log("=================================");

dom.window.close();
process.exit(errors.length || failures ? 1 : 0);