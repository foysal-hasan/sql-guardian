import { $, api, el, say, showUser } from "./common.js";

async function start() {
  await showUser();
  const products = await api("/products");
  if (products.length === 1) return location.replace(`/${products[0].slug}/`);
  $("products").replaceChildren(...products.map((p) => el("li", {}, el("a", { href: `/${p.slug}/`, textContent: p.name }), el("span", { textContent: p.summary }))));
}
start().catch((e) => say(e.message, true));
