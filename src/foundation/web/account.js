import { $, action, api, busy, el, say, showUser } from "./common.js";

const when = (value) => (value ? new Date(value).toLocaleString() : "Never");
const row = (...cells) => el("tr", {}, ...cells.map((c) => el("td", {}, c)));

async function loadMembers(me, admin) {
  const members = await api("/account/members");
  $("members").replaceChildren(...members.map((m) => row(m.name, m.email, m.role, admin && m.email !== me.email ? action("Remove", (e) => {
    if (confirm(`Remove ${m.email} from ${me.organization}? Work that only they can see, such as private notes, is deleted for good.`)) busy(e.target, "Removing…", async () => { await api(`/account/members/${m.user_id}`, "DELETE"); await loadMembers(me, admin); });
  }) : "")));
}
async function loadKeys() {
  const keys = await api("/account/api-keys");
  $("keys").replaceChildren(...keys.map((k) => row(k.name, el("code", { textContent: k.prefix }), when(k.last_used_at), action("Revoke", (e) => {
    if (confirm(`Revoke “${k.name}”? Programs that use it stop working at once.`)) busy(e.target, "Revoking…", async () => { await api(`/account/api-keys/${k.id}`, "DELETE"); await loadKeys(); });
  }))));
  if (!keys.length) $("keys").append(el("tr", {}, el("td", { colSpan: 4, textContent: "No API keys yet." })));
}
async function start() {
  const me = await showUser(), admin = me.role !== "member";
  $("organization").textContent = me.organization;
  $("plan").textContent = `Plan: ${me.plan}. You are signed in as ${me.email} (${me.role}).`;
  const [products, usage] = await Promise.all([api("/products"), api("/account/ai-usage"), loadMembers(me, admin)]);
  $("products").replaceChildren(...products.map((p) => el("a", { href: `/${p.slug}/`, textContent: p.name })));
  const label = `$${usage.spent_usd.toFixed(2)} of $${usage.limit_usd.toFixed(2)} used`;
  $("usage").replaceChildren(el("meter", { min: 0, max: usage.limit_usd, value: usage.spent_usd, title: label }), el("p", { textContent: label }));
  $("invite").hidden = $("keys-block").hidden = $("history-block").hidden = !admin;
  if (!admin) return;
  await loadKeys();
  $("history").replaceChildren(...(await api("/account/history")).map((h) => row(when(h.at), h.actor, h.action, h.detail)));
}
$("invite").onsubmit = (e) => { e.preventDefault(); const f = e.target; busy(e.submitter, "Sending…", async () => { const r = await api("/account/invitations", "POST", Object.fromEntries(new FormData(f))); f.reset(); return r.message; }); };
$("add-key").onsubmit = (e) => { e.preventDefault(); const f = e.target; busy(e.submitter, "Creating…", async () => {
  const { key } = await api("/account/api-keys", "POST", Object.fromEntries(new FormData(f)));
  f.reset();
  $("new-key").replaceChildren(el("p", { className: "note" }, "Copy this key now. It is not shown again.", el("code", { className: "key", textContent: key })));
  await loadKeys();
}); };
start().catch((e) => say(e.message, true));
