// chat.js - the chat page (task 1)
// sending a message: this page -> api -> server publishes to RabbitMQ room.<room>
// -> everyone in the room gets it, terminal chat.py users too
// also: room list, who is online, "is typing..." and private rooms
// your chat name is kept per browser tab (sessionStorage)

import { api, poll, $, el, time, avatar, toast, account } from "./lib.js";

const NAME_RE = /^[A-Za-z0-9_-]{1,32}$/;
// Signed in: you always chat as your account. Accounts off: each tab picks a name.
let me = account() || sessionStorage.getItem("chat.name");
let ready = account() ? sessionStorage.getItem("chat.ready") === account() : Boolean(me);
const clientId = sessionStorage.getItem("chat.client") || crypto.randomUUID().replace(/-/g, "");
sessionStorage.setItem("chat.client", clientId);

let room = sessionStorage.getItem("chat.room") || "general";

// An invite link (/join/<room>) lands on #/chat/<room>: go straight into that room.
function invitedRoom() {
    const m = location.hash.match(/^#\/chat\/([A-Za-z0-9_-]{1,32})$/);
    return m ? m[1] : null;
}
let joined = null;
let lastId = 0;
let stops = [];
let lastTypingSent = 0;
let wired = false;

// tell the server I joined or left a room
async function presence(r, status) {
    try {
        await api(`/chat/rooms/${encodeURIComponent(r)}/presence`, {
            method: "POST", body: { username: me, client_id: clientId, status } });
        return null;
    } catch (e) {
        return e;   // broker problems are shown by the status light; 403 is handled by enterRoom
    }
}

// leave the old room and open a new one
async function enterRoom(next) {
    if (joined && joined !== next) await presence(joined, "leave");
    room = next;
    sessionStorage.setItem("chat.room", room);
    lastId = 0;
    older = [];
    prevMsg = null;
    unseen = 0;
    $("jumpLatest").hidden = true;
    $("memberMsg").textContent = "";
    $("messageList").replaceChildren();
    $("roomTitle").textContent = `#${room}`;
    $("inviteTitle").textContent = `Invite people to #${room}`;
    if (location.hash !== `#/chat/${room}`) history.replaceState(null, "", `#/chat/${room}`);
    if (joined !== room) {
        const err = await presence(room, "join");
        if (err && (err.status === 403 || err.status === 404)) {   // not a member, or no such room
            toast(err.message, true);
            if (room !== "general") enterRoom("general");
            return;
        }
        joined = room;
    }
    refreshRooms();
    refreshMessages();
    refreshMembers();
    $("composerInput").focus();
}

const FIRST_SHOWN = 30;   // when opening a room, show the newest 30; older ones on request
let older = [];           // messages not drawn yet (scroll up / "show earlier")
let prevMsg = null;       // last message drawn, used to group consecutive messages
let unseen = 0;           // new messages that arrived while scrolled up

// same person sent both messages within 3 minutes (so we group them)
function sameSender(a, b) {
    return a && b && a.type === "message" && b.type === "message" &&
        a.username === b.username && (account() || a.client_id === b.client_id) && b.timestamp - a.timestamp < 180;
}

// make the html for one message (or a joined/left line)
function renderMessage(m, prev) {
    if (m.type !== "message") {
        return el("div", { class: "sys" }, `${m.username} ${m.type === "join" ? "joined" : "left"} #${m.room} at ${time(m.timestamp)}`);
    }
    // signed in: everything sent by my account is "mine" (any tab); otherwise just this tab
    const mine = account() ? m.username === me && !String(m.client_id).startsWith("sim-") : m.client_id === clientId;
    const cont = sameSender(prev, m);
    return el("div", { class: `msg${mine ? " mine" : ""}${cont ? " cont" : ""}`, "data-id": m.id },
        avatar(m.username),
        el("div", { class: "bubble" },
            el("div", { class: "who" }, mine ? "You" : m.username, el("span", { class: "when", text: time(m.timestamp) })),
            el("div", { class: "text" }, m.text, el("span", { class: "meta-time", text: time(m.timestamp).slice(0, 5) }))));
}

// draws a run of messages, inserting the "restored from database" divider after history
function renderRun(msgs, prev) {
    const nodes = [];
    let sawHistory = false;
    for (const m of msgs) {
        if (sawHistory && !m.history) {
            nodes.push(el("div", { class: "history-divider", text: "Earlier messages restored from the database" }));
            sawHistory = false;
        }
        if (m.history) sawHistory = true;
        nodes.push(renderMessage(m, prev));
        prev = m;
    }
    return { nodes, last: prev, endsInHistory: sawHistory };
}

// is the message list scrolled near the bottom?
function nearBottom(list) {
    return list.scrollHeight - list.scrollTop - list.clientHeight < 80;
}

// scroll down to the newest message
function scrollToLatest() {
    const list = $("messageList");
    list.scrollTop = list.scrollHeight;
    unseen = 0;
    $("jumpLatest").hidden = true;
}

// show the next batch of older messages
function showEarlier() {
    const list = $("messageList");
    const batch = older.splice(Math.max(0, older.length - FIRST_SHOWN));
    const { nodes } = renderRun(batch, null);
    const before = list.scrollHeight;
    const button = list.querySelector(".load-earlier");
    if (button) button.remove();
    list.prepend(...nodes);
    addEarlierButton();
    list.scrollTop += list.scrollHeight - before;   // keep the view where it was
}

// the "show earlier messages" button at the top
function addEarlierButton() {
    if (!older.length) return;
    $("messageList").prepend(el("button", { type: "button", class: "btn load-earlier", onclick: showEarlier },
        `Show ${Math.min(older.length, FIRST_SHOWN)} earlier message${older.length === 1 ? "" : "s"}`));
}

// get new messages from the server and draw them
async function refreshMessages() {
    const current = room;
    const { messages: received } = await api(`/chat/rooms/${encodeURIComponent(room)}/messages?after=${lastId}`);
    // two refreshes can overlap (joining a room starts one, the timer another):
    // only show messages newer than what is already on screen
    let messages = received.filter((m) => m.id > lastId);
    if (current !== room || !messages.length) return;
    const list = $("messageList");
    const firstLoad = lastId === 0;
    const stick = firstLoad || nearBottom(list);
    lastId = messages[messages.length - 1].id;
    markSeen(room, lastId);
    if (firstLoad && messages.length > FIRST_SHOWN) {
        older = messages.slice(0, -FIRST_SHOWN);
        messages = messages.slice(-FIRST_SHOWN);
    }
    const { nodes, last, endsInHistory } = renderRun(messages, prevMsg);
    if (!firstLoad) nodes.forEach((n) => n.classList.add("new"));   // animate live messages only
    list.append(...nodes);
    if (endsInHistory) list.append(el("div", { class: "history-divider", text: "Earlier messages restored from the database" }));
    prevMsg = endsInHistory ? null : last;
    if (firstLoad) addEarlierButton();
    if (stick || messages.some((m) => m.client_id === clientId)) {
        scrollToLatest();
    } else {
        unseen += messages.filter((m) => m.type === "message").length;
        if (unseen) {
            $("jumpLatest").textContent = `${unseen} new message${unseen === 1 ? "" : "s"} ↓`;
            $("jumpLatest").hidden = false;
        }
    }
}

// last message id seen per room, so rooms with new messages can be highlighted
function seenIds() {
    try { return JSON.parse(localStorage.getItem("chat.seen") || "{}"); } catch { return {}; }
}
// remember the last message I saw in a room (for the unread dot)
function markSeen(r, id) {
    const seen = seenIds();
    if ((seen[r] || 0) >= id) return;
    seen[r] = id;
    try { localStorage.setItem("chat.seen", JSON.stringify(seen)); } catch { /* private mode */ }
}

// draw the room list (private groups and open rooms)
async function refreshRooms() {
    const { rooms } = await api("/chat/rooms");
    const seen = seenIds();
    const ul = $("roomList");
    const groups = rooms.filter((r) => r.private), open = rooms.filter((r) => !r.private);
    const item = (r) => {
        const last = r.last_message;
        const unread = last && r.name !== room && last.id > (seen[r.name] || 0) && last.username !== me;
        return el("li", {},
            el("button", { class: `${r.name === room ? "on" : ""}${unread ? " unread" : ""}`,
                "aria-current": r.name === room ? "true" : null, onclick: () => enterRoom(r.name) },
                el("span", { class: "room-name" },
                    el("span", {}, r.private ? "🔒 " : "#", r.name),
                    unread ? el("span", { class: "unread-dot", title: "New messages" }) : el("small", { text: `${r.members} online` })),
                el("span", { class: "room-last", text: last ? `${last.username}: ${last.text}` : "No messages yet" })));
    };
    ul.replaceChildren(
        ...(groups.length ? [el("li", { class: "room-group", text: "Your groups" }), ...groups.map(item)] : []),
        el("li", { class: "room-group", text: "Open rooms" }), ...open.map(item));
}

// draw who is online / who is in the group
async function refreshMembers() {
    const current = room;
    const data = await api(`/chat/rooms/${encodeURIComponent(room)}/members`);
    if (current !== room) return;
    const online = data.members.filter((m) => m.online).length;
    $("membersTitle").textContent = data.private ? "Group members" : "Online in this room";
    $("membersSub").textContent = data.private ? `${data.members.length} member${data.members.length === 1 ? "" : "s"} · ${online} online` : "";
    $("addMember").hidden = !data.private;
    $("publicNote").hidden = data.private;
    $("publicRoomName").textContent = room;
    $("memberList").replaceChildren(...(data.members.length ? data.members.map((m) => el("li", {
        class: `${m.online ? "" : "offline"} clickable`, title: `See ${m.username}'s details`,
        onclick: (e) => { if (!e.target.closest("button")) showProfile(m); } },
        el("span", { class: "avatar-wrap" }, avatar(m.username), el("span", { class: `presence ${m.online ? "on" : ""}`, title: m.online ? "Online" : "Offline" })),
        el("span", { class: "grow" }, m.username, m.username === me ? el("span", { class: "you", text: " (you)" }) : null,
            el("small", { class: "status", text: m.online ? "online" : "offline" })),
        m.simulated ? el("span", { class: "chip neutral", title: "Added from the console", text: "demo" }) : null,
        m.simulated ? el("button", { class: "remove", type: "button", title: `Remove ${m.username}`,
            "aria-label": `Remove ${m.username}`, onclick: () => removeChatUser(m.username) }, "×") : null,
        data.private && m.member && m.username !== me ? el("button", { class: "remove", type: "button",
            title: `Remove ${m.username} from the group`, "aria-label": `Remove ${m.username} from the group`,
            onclick: () => removeMember(m.username) }, "×") : null))
        : [el("li", { class: "hint", text: "Nobody here yet" })]));
    const typing = data.typing.filter((u) => u !== me);
    const line = $("typingLine");
    line.replaceChildren(...(typing.length === 0 ? [] : [
        typing.length === 1 ? `${typing[0]} is typing` : `${typing.join(", ")} are typing`,
        el("span", { class: "dots", "aria-hidden": "true" }, el("i"), el("i"), el("i"))]));
}

// open the profile popup for a user
async function showProfile(m) {
    const dlg = $("profileDialog");
    const av = avatar(m.username, "avatar profile-avatar");
    $("profileAvatar").replaceWith(av);
    av.id = "profileAvatar";
    $("profileName").textContent = m.username === me ? `${m.username} (you)` : m.username;
    $("profileStatus").className = `profile-status ${m.online ? "on" : ""}`;
    $("profileStatus").textContent = m.online
        ? `Online${m.online_since ? ` since ${time(m.online_since).slice(0, 5)}` : ""}` : "Offline";
    $("profileFacts").replaceChildren();
    $("profileTeam").replaceChildren(el("p", { class: "hint", text: "Loading…" }));
    dlg.showModal();
    let p = null;
    try { p = await api(`/users/${encodeURIComponent(m.username)}`); } catch { /* terminal user: no account */ }
    const day = (ts) => new Date(ts * 1000).toLocaleDateString([], { day: "numeric", month: "short", year: "numeric" });
    const facts = [];
    if (p) {
        facts.push(["Account since", day(p.created_at)]);
        if (p.last_login) facts.push(["Last sign-in", `${day(p.last_login)} ${time(p.last_login).slice(0, 5)}`]);
        if (p.groups.length) facts.push(["Groups", p.groups.join(", ")]);
    } else {
        facts.push(["Account", "none – chatting from a terminal (chat.py)"]);
    }
    if (m.added_by) facts.push(["Added to this group by", m.added_by]);
    $("profileFacts").replaceChildren(...facts.flatMap(([k, v]) => [el("dt", { text: k }), el("dd", { text: v })]));
    const t = p && p.team;
    $("profileTeam").replaceChildren(...(t ? [
        el("h3", { text: "Group member details" }),
        el("div", { class: "pt-name", text: t.name }),
        t.role ? el("div", { class: "pt-role", text: t.role }) : null,
        el("ul", {},
            el("li", {}, el("span", { text: "Student ID" }), el("b", { text: t.student_id || "–" })),
            el("li", {}, el("span", { text: "Email" }), t.email ? el("a", { href: `mailto:${t.email}`, text: t.email }) : el("b", { text: "–" })),
            el("li", {}, el("span", { text: "Phone" }), t.phone ? el("a", { href: `tel:${t.phone.replace(/[^0-9+]/g, "")}`, text: t.phone }) : el("b", { text: "–" }))),
    ] : [el("p", { class: "hint" }, "No Team details linked yet. Open ", el("a", { href: "#/team", onclick: () => dlg.close() }, "Team"),
        ", add or edit the member and set their chat username to ", el("b", { text: m.username }), ".")]));
}

// remove someone from a private room
async function removeMember(name) {
    try {
        await api(`/chat/rooms/${encodeURIComponent(room)}/members/${encodeURIComponent(name)}`, { method: "DELETE" });
        toast(`${name} removed from ${room}`);
        refreshMembers();
    } catch (err) { toast(err.message, true); }
}

// usernames for the "add member" box
async function loadUserSuggestions() {
    try {
        const { users } = await api("/users");
        $("userSuggestions").replaceChildren(...users.filter((u) => u !== me).map((u) => el("option", { value: u })));
    } catch { /* suggestions are optional */ }
}

// remove a demo (robot) chat user
async function removeChatUser(name) {
    try {
        await api(`/chat/simulated/${encodeURIComponent(name)}`, { method: "DELETE" });
        toast(`${name} left #${room}`);
        setTimeout(refreshMembers, 600);
    } catch (err) { toast(err.message, true); }
}

// connect all the buttons and forms (only once)
function wire() {
    if (wired) return;
    wired = true;
    $("jumpLatest").addEventListener("click", scrollToLatest);
    $("inviteBtn").addEventListener("click", openInvite);
    $("inviteCopy").addEventListener("click", async () => {
        const link = $("inviteLink");
        try {
            await navigator.clipboard.writeText(link.value);
        } catch {
            link.select();
            document.execCommand("copy");   // older browsers / plain http on a LAN address
        }
        toast("Invite link copied");
    });
    window.addEventListener("hashchange", () => {
        const invited = invitedRoom();
        if (invited && invited !== room && stops.length) enterRoom(invited);
    });
    $("messageList").addEventListener("scroll", () => {
        const list = $("messageList");
        if (nearBottom(list)) { unseen = 0; $("jumpLatest").hidden = true; }
        if (list.scrollTop < 40 && older.length) showEarlier();   // scrolled to the top: load more
    });
    $("composer").addEventListener("submit", async (e) => {
        e.preventDefault();
        const input = $("composerInput");
        const text = input.value;
        if (!text.trim()) return;
        try {
            await api(`/chat/rooms/${encodeURIComponent(room)}/messages`, {
                method: "POST", body: { username: me, client_id: clientId, text } });
            input.value = "";
            refreshMessages();
        } catch (err) { toast(err.message, true); }
    });
    $("composerInput").addEventListener("input", () => {
        const now = Date.now();
        if (now - lastTypingSent > 2000 && $("composerInput").value) {
            lastTypingSent = now;
            api(`/chat/rooms/${encodeURIComponent(room)}/typing`, {
                method: "POST", body: { username: me, client_id: clientId } }).catch(() => {});
        }
    });
    $("newRoomForm").addEventListener("submit", async (e) => {
        e.preventDefault();
        const name = $("newRoom").value.trim();
        try {
            await api("/chat/rooms", { method: "POST", body: { name, private: true } });
            $("newRoom").value = "";
            toast(`Group ${name} created – add your members on the right`);
            enterRoom(name);
        } catch (err) { toast(err.message, true); }
    });
    $("addMember").addEventListener("submit", async (e) => {
        e.preventDefault();
        const name = $("memberName").value.trim();
        const msg = $("memberMsg");
        if (!NAME_RE.test(name)) {
            msg.className = "form-msg err";
            msg.textContent = "Type their username (letters, digits, _ or -)";
            return;
        }
        try {
            const r = await api(`/chat/rooms/${encodeURIComponent(room)}/members`, { method: "POST", body: { username: name } });
            $("memberName").value = "";
            msg.className = "form-msg ok";
            msg.textContent = `${r.username} added. They'll see ${room} in their Rooms list.`;
            refreshMembers();
        } catch (err) {
            msg.className = "form-msg err";
            msg.textContent = err.message;
        }
    });
    $("loginForm").addEventListener("submit", (e) => {
        const name = $("loginName").value.trim();
        const chosen = $("loginNewRoom").value.trim() || $("loginRoom").value || room;
        if (!NAME_RE.test(name)) {
            e.preventDefault();
            $("loginError").textContent = "Names use 1–32 letters, digits, _ or -";
            return;
        }
        if (!NAME_RE.test(chosen)) {
            e.preventDefault();
            $("loginError").textContent = "Room names use 1–32 letters, digits, _ or -";
            return;
        }
        me = account() || name;
        room = chosen;
        ready = true;
        sessionStorage.setItem("chat.name", me);
        if (account()) sessionStorage.setItem("chat.ready", account());
        if ($("loginNewRoom").value.trim()) {
            api("/chat/rooms", { method: "POST", body: { name: chosen } }).catch(() => {});
        }
        start();
    });
    $("loginDialog").addEventListener("cancel", (e) => e.preventDefault()); // a name is required
    window.addEventListener("pagehide", () => {
        if (!joined || !me) return;
        const blob = new Blob([JSON.stringify({ username: me, client_id: clientId, status: "leave" })], { type: "application/json" });
        navigator.sendBeacon(`/api/v1/chat/rooms/${encodeURIComponent(joined)}/presence`, blob);
    });
}

// start chatting: join the room and start updating
function start() {
    loadUserSuggestions();
    $("meLabel").textContent = `Signed in as ${me}`;
    enterRoom(room);
    stops = [poll(refreshMessages, 800), poll(refreshMembers, 1500), poll(refreshRooms, 3000)];
}

// open the invite link popup
async function openInvite() {
    let info = { shared: false, base_urls: [location.origin] };
    try { info = await api("/share"); } catch { /* fall back to this address */ }
    // online: the link goes to "create account" with the invite code filled in, then into the room
    const urls = info.base_urls.map((b) => (info.invite_code
        ? `${b}/register?invite=${encodeURIComponent(info.invite_code)}&next=${encodeURIComponent(`/join/${room}`)}`
        : `${b}/join/${room}`));
    $("inviteLink").value = urls[0];
    $("inviteOther").replaceChildren(...(urls.length > 1
        ? [el("span", { text: "Other addresses: " }), ...urls.slice(1).map((u) => el("code", { text: `${u}  ` }))] : []));
    const note = $("inviteNote");
    const local = /localhost|127\.0\.0\.1/.test(urls[0]);
    if (info.public) {
        note.className = "invite-note";
        note.replaceChildren(
            "Anyone with this link can create an account and join – it contains your invite code ",
            el("code", { text: info.invite_code }),
            ". Only share it with your group. It works while start_online.command is running.");
    } else if (info.shared) {
        note.className = "invite-note";
        note.textContent = "Anyone on the same Wi-Fi can open this link, create an account and join. Keep the console running.";
    } else {
        note.className = "invite-note warn";
        note.replaceChildren(
            local ? "This link only works on this computer. " : "",
            "To let group members on the same Wi-Fi join, stop the console and start it with ",
            el("code", { text: "python3 start.py --share" }),
            " – the invite link will then use your network address.");
    }
    $("inviteDialog").showModal();
    $("inviteLink").select();
}

// called when you open the chat page
export function mount() {
    wire();
    const invited = invitedRoom();
    if (invited) {
        room = invited;
        sessionStorage.setItem("chat.room", room);
        if (account() && !ready) {   // invite link + signed in: no need to ask for the room
            ready = true;
            sessionStorage.setItem("chat.ready", account());
        }
    }
    if (!ready) {
        $("loginError").textContent = "";
        // the brief: the user picks the room to join when logging in
        api("/chat/rooms").then(({ rooms }) => {
            $("loginRoom").replaceChildren(...rooms.map((r) => el("option", { value: r.name,
                selected: r.name === room ? true : null }, `#${r.name} (${r.members} online)`)));
        }).catch(() => {});
        $("loginDialog").showModal();
        return;
    }
    start();
}

// called when you leave the chat page - stop updating
export function unmount() {
    stops.forEach((s) => s());
    stops = [];
    if ($("loginDialog").open) $("loginDialog").close();
}
