// admin.js - the admin page
// who has joined, who is waiting for approval, what people are doing, and the chat rooms

import { api, poll, $, el, int, signed, trend, dateTime, avatar, toast } from "./lib.js";

let stops = [];
let wired = false;
let approval = false;

const cash = (v) => Number(v).toLocaleString("en", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

async function setStatus(name, status, done) {
    try {
        await api(`/admin/users/${encodeURIComponent(name)}`, { method: "PUT", body: { status } });
        toast(`${name} ${done}`);
        refresh();
    } catch (err) { toast(err.message, true); }
}

async function deleteRoom(name, button) {
    if (button.dataset.armed !== "1") {
        button.dataset.armed = "1";
        button.textContent = "Delete room and its messages?";
        setTimeout(() => { button.dataset.armed = ""; button.textContent = "Delete"; }, 4000);
        return;
    }
    try {
        await api(`/chat/rooms/${encodeURIComponent(name)}`, { method: "DELETE" });
        toast(`#${name} deleted`);
        refresh();
    } catch (err) { toast(err.message, true); }
}

function actions(u) {
    if (u.role === "admin") return "";
    if (u.status === "pending") return [
        el("button", { type: "button", class: "btn small primary", text: "Approve", onclick: () => setStatus(u.username, "active", "approved") }),
        el("button", { type: "button", class: "btn small danger", text: "Block", onclick: () => setStatus(u.username, "blocked", "blocked") })];
    if (u.status === "blocked") return el("button", { type: "button", class: "btn small", text: "Unblock", onclick: () => setStatus(u.username, "active", "unblocked") });
    return el("button", { type: "button", class: "btn small danger", text: "Block", onclick: () => setStatus(u.username, "blocked", "blocked") });
}

async function refresh() {
    const a = await api("/admin");
    if (!a.enabled) return;
    approval = a.approval;
    const pending = a.users.filter((u) => u.status === "pending");
    const blocked = a.users.filter((u) => u.status === "blocked").length;

    $("adAccounts").textContent = int(a.users.length);
    $("adAccountsFoot").textContent = `${int(a.users.filter((u) => u.role === "admin").length)} admin · ${int(blocked)} blocked`;
    $("adOnline").textContent = int(a.users.filter((u) => u.online).length);
    $("adPending").textContent = int(pending.length);
    $("adPending").className = `kpi-value ${pending.length ? "down" : ""}`;
    $("adPendingFoot").textContent = pending.length ? "approve or block them below" : "nobody is waiting";
    $("adApproval").textContent = approval ? "Need approval" : "Join freely";
    $("adApprovalToggle").textContent = approval ? "Let people join freely" : "Require my approval";
    if ($("navPending")) {
        $("navPending").hidden = !pending.length;
        $("navPending").textContent = String(pending.length);
    }

    $("adPendingPanel").hidden = !pending.length;
    $("adPendingList").replaceChildren(...pending.map((u) => el("div", { class: "admin-line" },
        avatar(u.username), el("strong", { text: u.username }),
        el("span", { class: "dim", text: `asked to join ${dateTime(u.created_at)}` }),
        el("span", { class: "admin-actions" }, actions(u)))));

    $("adUsers").replaceChildren(...a.users.map((u) => el("tr", {},
        el("td", {}, el("span", { class: `presence-dot ${u.online ? "on" : ""}`, title: u.online ? "Online" : "Offline" }),
            el("strong", { text: u.username }), u.username === a.me ? el("span", { class: "leader-you", text: "you" }) : ""),
        el("td", { text: u.role === "admin" ? "Admin" : "Member" }),
        el("td", {}, el("span", { class: `status-tag ${u.status}`, text: u.status === "active" ? "Active" : u.status === "pending" ? "Waiting" : "Blocked" })),
        el("td", { class: "dim", text: dateTime(u.created_at) }),
        el("td", { class: "dim", text: u.last_login ? dateTime(u.last_login) : "at sign-up" }),
        el("td", { class: "num", text: int(u.orders) }),
        el("td", { class: "num", text: int(u.trades) }),
        el("td", { class: "num", text: int(u.messages) }),
        el("td", { class: "num", text: cash(u.equity) }),
        el("td", { class: `num ${trend(u.pnl)}`, text: signed(u.pnl) }),
        el("td", { class: "admin-actions" }, actions(u)))));

    $("adRooms").replaceChildren(...a.rooms.map((r) => el("div", { class: "admin-line" },
        el("strong", { text: `#${r.name}` }),
        el("span", { class: "dim", text: `${r.private ? "private group" : "open"} · ${int(r.messages)} messages · ${int(r.members)} online` }),
        el("span", { class: "admin-actions" }, r.default ? el("span", { class: "dim", text: "main room" })
            : el("button", { type: "button", class: "btn small danger", text: "Delete", onclick: (e) => deleteRoom(r.name, e.target) })))));

    $("adFeed").replaceChildren(...(a.activity.length ? a.activity.map((x) => el("li", {},
        el("span", { class: "dim", text: dateTime(x.timestamp) }),
        el("span", {}, el("strong", { text: x.username }), ` ${x.text}`)))
        : [el("li", { class: "empty", text: "Nothing yet." })]));
}

function wire() {
    if (wired) return;
    wired = true;
    $("adApprovalToggle").addEventListener("click", async () => {
        try {
            await api("/admin/settings", { method: "PUT", body: { approval: !approval } });
            toast(approval ? "New people can now join without approval" : "New accounts now wait for your approval");
            refresh();
        } catch (err) { toast(err.message, true); }
    });
}

export function mount() {
    wire();
    stops = [poll(refresh, 3000)];
}

export function unmount() {
    stops.forEach((s) => s());
    stops = [];
}
