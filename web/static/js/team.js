// team.js - the team page
// list of group members: add, edit and remove (POST, GET, PUT, DELETE /api/v1/team)

import { api, $, el, avatar, toast } from "./lib.js";

let editing = null;   // id of the member being edited, or null when adding
let ready = false;
let members = [];

// a small icon from the icon set in index.html
function svgIcon(id) {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("class", "ico");
    const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
    use.setAttribute("href", `#${id}`);
    svg.append(use);
    return svg;
}

// one line on a member card, e.g. their email (a link if href is given)
function detail(icon, value, href) {
    let content;
    if (!value) content = el("span", { class: "missing", text: "not added" });
    else if (href) content = el("a", { href, text: value });
    else content = el("span", { text: value });
    return el("li", {}, svgIcon(icon), content);
}

// the card for one team member
function card(m) {
    return el("article", { class: "member-card" },
        el("div", { class: "card-actions admin-only" },
            el("button", { type: "button", title: "Edit", onclick: () => startEdit(m) }, "Edit"),
            el("button", { type: "button", class: "del", title: "Remove", onclick: () => remove(m) }, "Remove")),
        el("div", { class: "head" }, avatar(m.name),
            el("div", {}, el("div", { class: "name", text: m.name }),
                el("div", { class: "role", text: m.role || "Group member" }))),
        el("ul", {},
            detail("i-id", m.student_id),
            detail("i-mail", m.email, m.email ? `mailto:${m.email}` : null),
            detail("i-phone", m.phone, m.phone ? `tel:${m.phone.replace(/[^0-9+]/g, "")}` : null),
            detail("i-chat", m.username ? `@${m.username}` : "", m.username ? `#/chat` : null)));
}

// load the team list and draw it
async function refresh() {
    ({ members } = await api("/team"));
    $("teamList").replaceChildren(...members.map(card));
    $("teamEmpty").hidden = members.length > 0;
    $("teamCount").textContent = members.length
        ? `${members.length} member${members.length === 1 ? "" : "s"} · names, student IDs and contact details`
        : "Names, student IDs and contact details of everyone in the group.";
}

// what is typed in the form
function formData() {
    return {
        name: $("tmName").value.trim(),
        student_id: $("tmId").value.trim(),
        email: $("tmEmail").value.trim(),
        phone: $("tmPhone").value.trim(),
        role: $("tmRole").value.trim(),
        username: $("tmUser").value.trim(),
    };
}

// empty the form and go back to "add a member"
function resetForm() {
    editing = null;
    $("teamForm").reset();
    $("teamFormTitle").textContent = "Add a member";
    $("tmSubmit").textContent = "Add member";
    $("tmCancel").hidden = true;
}

// fill the form with a member so you can edit them
function startEdit(m) {
    editing = m.id;
    $("tmName").value = m.name;
    $("tmId").value = m.student_id;
    $("tmEmail").value = m.email;
    $("tmPhone").value = m.phone;
    $("tmRole").value = m.role;
    $("tmUser").value = m.username || "";
    $("teamFormTitle").textContent = `Edit ${m.name}`;
    $("tmSubmit").textContent = "Save changes";
    $("tmCancel").hidden = false;
    $("tmMsg").textContent = "";
    $("tmName").focus();
}

// delete a member
async function remove(m) {
    try {
        await api(`/team/${m.id}`, { method: "DELETE" });
        toast(`${m.name} removed`);
        if (editing === m.id) resetForm();
        refresh();
    } catch (e) { toast(e.message, true); }
}

// connect the form (only once)
function setup() {
    if (ready) return;
    ready = true;
    $("teamForm").addEventListener("submit", async (e) => {
        e.preventDefault();
        const msg = $("tmMsg");
        const data = formData();
        try {
            if (editing) {
                await api(`/team/${editing}`, { method: "PUT", body: data });
                msg.textContent = `${data.name} updated.`;
            } else {
                await api("/team", { method: "POST", body: data });
                msg.textContent = `${data.name} added.`;
            }
            msg.className = "form-msg ok";
            resetForm();
            refresh();
        } catch (err) {
            msg.className = "form-msg err";
            msg.textContent = err.message;
        }
    });
    $("tmCancel").addEventListener("click", () => { resetForm(); $("tmMsg").textContent = ""; });
}

// usernames for the "chat account" box
async function loadUsers() {
    try {
        const { users } = await api("/users");
        $("teamUserSuggestions").replaceChildren(...users.map((u) => el("option", { value: u })));
    } catch { /* optional */ }
}

// called when you open the team page
export function mount() {
    setup();
    loadUsers();
    refresh().catch((e) => toast(e.message, true));
}

// nothing to stop on this page
export function unmount() {}
