import { $, action, api, busy, el, say } from "./common.js";

const EMAIL = ["email", "Email", { type: "email", autocomplete: "email", maxLength: 254 }];
const PASSWORD = ["password", "Password", { type: "password", autocomplete: "current-password" }];
const NEW_PASSWORD = ["password", "New password (12 characters or more)", { type: "password", autocomplete: "new-password", minLength: 12 }];
const NAME = ["name", "Your name", { autocomplete: "name", maxLength: 100 }];

// Links from emails carry a token after "#". It is read once and removed from the address bar.
const [purpose, token] = location.hash.slice(1).split("=");
if (token) history.replaceState(null, "", "/login");
const enter = () => location.assign("/");

const VIEWS = {
  login: { title: "Sign in", button: "Sign in", fields: [EMAIL, PASSWORD], links: ["register", "forgot"],
    send: async (data) => { await api("/auth/login", "POST", data); enter(); } },
  register: { title: "Create an account", button: "Create account", links: ["login"],
    fields: [NAME, ["organization", "Company or team", { autocomplete: "organization", maxLength: 100 }], EMAIL, NEW_PASSWORD],
    send: async (data) => (await api("/auth/register", "POST", data)).message },
  forgot: { title: "Reset your password", button: "Email me a link", fields: [EMAIL], links: ["login"],
    send: async (data) => (await api("/auth/request-reset", "POST", data)).message },
  reset: { title: "Choose a new password", button: "Save password", fields: [NEW_PASSWORD], links: ["login"],
    send: async (data) => { await api("/auth/reset", "POST", { ...data, token }); show("login"); return "Password saved. Sign in with it."; } },
  invite: { title: "Join the team", button: "Join", links: ["login"],
    fields: [{ ...NAME, 1: "Your name (new accounts)", 2: { ...NAME[2], required: false } }, ["password", "Password: choose one, or enter your current one if you have an account", { type: "password", autocomplete: "current-password" }]],
    send: async (data) => { await api("/auth/accept-invitation", "POST", { ...data, token }); enter(); } },
  verify: { title: "Confirm your email address", button: "Confirm", fields: [], links: ["login"],
    send: async () => { await api("/auth/verify", "POST", { token }); show("login"); return "Address confirmed. You can sign in."; } },
};
const LINKS = { login: "Sign in", register: "Create an account", forgot: "Forgot your password?" };

function show(name) {
  const view = VIEWS[name];
  document.title = $("title").textContent = view.title;
  $("form").replaceChildren(
    ...view.fields.map((f) => el("label", {}, f[1], el("input", { name: f[0], required: true, ...f[2] }))),
    el("button", { className: "main", textContent: view.button }),
  );
  $("form").onsubmit = (e) => {
    e.preventDefault();
    const data = Object.fromEntries(new FormData(e.target));
    busy(e.submitter, "Please wait…", () => view.send(data));
  };
  $("links").replaceChildren(...view.links.map((to) => action(LINKS[to], () => { say(""); show(to); $("title").focus(); }, "link")));
}

show(token && VIEWS[purpose] ? purpose : "login");
// A link opened in a tab that already shows this page changes only the part after "#".
addEventListener("hashchange", () => location.reload());
