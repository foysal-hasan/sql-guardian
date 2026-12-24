// Helpers shared by every page. Text is always set with textContent, so data can never become markup.
export const $ = (id) => document.getElementById(id);

export function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children.filter((c) => c !== null && c !== undefined && c !== false));
  return node;
}

export const action = (textContent, onclick, className = "") => el("button", { type: "button", textContent, onclick, className });

export function say(text, error = false) {
  $("message").textContent = text;
  $("message").className = error ? "error" : "";
}

function explain(data) {
  if (data.message) return data.message;
  if (Array.isArray(data.detail)) return data.detail.map((d) => `${d.loc.at(-1)}: ${d.msg}`).join(". ");
  return "The request did not work. Try again.";
}

export async function api(path, method = "GET", body) {
  const options = { method };
  if (body instanceof FormData) options.body = body;
  else if (body) Object.assign(options, { body: JSON.stringify(body), headers: { "Content-Type": "application/json" } });
  let response;
  try { response = await fetch("/api/v1" + path, options); }
  catch { throw new Error("The service cannot be reached. Check your connection."); }
  if (response.status === 401 && location.pathname !== "/login") {
    location.assign("/login");
    return new Promise(() => {});
  }
  if (response.status === 204) return null;
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(explain(data));
  return data;
}

export async function busy(button, text, work) {
  const focused = document.activeElement === button;
  button.disabled = true;
  say(text);
  try { say((await work()) || ""); } catch (e) { say(e.message, true); } finally {
    button.disabled = false;
    if (focused && document.activeElement === document.body) button.focus(); // A disabled button loses the focus.
  }
}

export async function showUser() {
  const me = await api("/account/me");
  $("who").replaceChildren(
    el("a", { href: "/account", textContent: me.organization }),
    action("Sign out", async () => { await api("/auth/logout", "POST"); location.assign("/login"); }),
  );
  return me;
}
