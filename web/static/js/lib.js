// lib.js - helper functions every page uses
// api(path)          ask the server for data (or send it with {method, body})
// poll(fn, 2000)     run fn now and then every 2 seconds, returns stop()
// el("div", {...})   make an html element, $("id") finds one by id

export class ApiError extends Error {
    constructor(status, code, message) {
        super(message);
        this.status = status;
        this.code = code;
    }
}

// The signed-in account's username (rendered into <body data-user>), or null
// when accounts are switched off.
export const account = () => document.body.dataset.user || null;

// Calls the REST API (/api/v1/...). Throws ApiError with the server's
// {"error": {"code", "message"}} body when the status isn't 2xx.
export async function api(path, { method = "GET", body } = {}) {
    const res = await fetch(`/api/v1${path}`, {
        method,
        headers: body ? { "Content-Type": "application/json" } : {},
        body: body ? JSON.stringify(body) : undefined,
    });
    let data = null;
    if (res.status !== 204) {
        try { data = await res.json(); } catch { data = null; }
    }
    if (res.status === 401 && account()) { // session expired or signed out elsewhere
        location.href = `/login?next=${encodeURIComponent(location.pathname + location.hash)}`;
    }
    if (!res.ok) {
        const err = data && data.error ? data.error : {};
        throw new ApiError(res.status, err.code || "http_error", err.message || `Request failed (${res.status})`);
    }
    return data;
}

// Runs fn now and then every `ms`, never overlapping. Returns stop().
export function poll(fn, ms) {
    let stopped = false;
    let timer = null;
    const tick = async () => {
        if (stopped) return;
        try {
            await fn();
        } catch (e) {
            // API errors and network outages are expected (the status LED shows
            // them); anything else is a bug and should be visible in devtools.
            const expected = e instanceof ApiError || /fetch|network|load failed/i.test(e.message || "");
            if (!expected) console.error(e);
        }
        if (!stopped) timer = setTimeout(tick, ms);
    };
    tick();
    return () => { stopped = true; clearTimeout(timer); };
}

export const $ = (id) => document.getElementById(id);

// make an html element, e.g. el("div", {class: "x"}, "hi")
export function el(tag, attrs = {}, ...children) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
        if (v === undefined || v === null || v === false) continue;
        if (k === "class") node.className = v;
        else if (k === "text") node.textContent = v;
        else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
        else if (k === "style") node.style.cssText = v;
        else node.setAttribute(k, v === true ? "" : v);
    }
    for (const c of children.flat()) {
        if (c === null || c === undefined || c === false) continue;
        node.append(c instanceof Node ? c : document.createTextNode(String(c)));
    }
    return node;
}

// ---------- formatting numbers and times ----------

// true when there is no value
const empty = (v) => v === null || v === undefined;

// timestamp -> "14:05:09"
export function time(ts) {
    return new Date(ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

// timestamp -> "19 Oct, 14:05:09"
export function dateTime(ts) {
    const options = { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit", second: "2-digit" };
    return new Date(ts * 1000).toLocaleString([], options);
}

// 10.5 -> "10.50"
export function money(v) {
    if (empty(v)) return "–";
    return Number(v).toFixed(2);
}

// 1.5 -> "+1.50", -1.5 -> "-1.50"
export function signed(v, digits = 2) {
    if (empty(v)) return "";
    const plus = v > 0 ? "+" : "";
    return plus + Number(v).toFixed(digits);
}

// 12345 -> "12,345"
export function int(v) {
    if (empty(v)) return "–";
    return Number(v).toLocaleString();
}

// 2048 -> "2.0 KB"
export function bytes(n) {
    if (n < 1024) return `${n} B`;
    if (n < 1048576) return `${(n / 1024).toFixed(1)} KB`;
    return `${(n / 1048576).toFixed(1)} MB`;
}

// price went up, down or stayed the same (used for green / red colour)
export function trend(v) {
    if (v > 0) return "up";
    if (v < 0) return "down";
    return "";
}

// A stable colour per name (avatars, people on the board, graph nodes).
const PALETTE = ["#5b6ee8", "#0f8f99", "#c98a22", "#d0434b", "#7b5fd0", "#33913a", "#2a7fc9", "#b2528d", "#5f7590", "#d06a26"];
// the same colour every time for the same name
export function colourFor(name) {
    let h = 0;
    for (const c of name) h = (h * 31 + c.charCodeAt(0)) >>> 0;
    return PALETTE[h % PALETTE.length];
}

// a round coloured circle with the first letter of the name
export function avatar(name, cls = "avatar") {
    return el("span", { class: cls, style: `background:${colourFor(name)}`, "aria-hidden": "true" }, name.slice(0, 1).toUpperCase());
}

// Tiny SVG sparkline for the watchlist.
export function sparkline(values, width = 90, height = 22) {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
    svg.setAttribute("aria-hidden", "true");
    if (values.length < 2) return svg;
    const lo = Math.min(...values), hi = Math.max(...values), span = hi - lo || 1;
    const pts = values.map((v, i) => `${(i / (values.length - 1)) * width},${height - 2 - ((v - lo) / span) * (height - 4)}`).join(" ");
    const line = document.createElementNS("http://www.w3.org/2000/svg", "polyline");
    line.setAttribute("points", pts);
    line.setAttribute("fill", "none");
    line.setAttribute("stroke-width", "1.5");
    line.setAttribute("stroke", values[values.length - 1] >= values[0] ? "var(--up)" : "var(--down)");
    svg.append(line);
    return svg;
}

let toastTimer = null;
// small popup message at the bottom of the screen
export function toast(message, isError = false) {
    const t = $("toast");
    t.textContent = message;
    t.className = `toast show${isError ? " err" : ""}`;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { t.className = "toast"; }, 3200);
}

// Canvas sized for crisp drawing on retina screens.
export function setupCanvas(canvas, cssHeight) {
    const ratio = window.devicePixelRatio || 1;
    const w = canvas.clientWidth;
    const h = cssHeight || canvas.clientHeight;
    if (canvas.width !== Math.round(w * ratio) || canvas.height !== Math.round(h * ratio)) {
        canvas.width = Math.round(w * ratio);
        canvas.height = Math.round(h * ratio);
    }
    const ctx = canvas.getContext("2d");
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    return { ctx, w, h };
}

export const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

export const reducedMotion = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;
