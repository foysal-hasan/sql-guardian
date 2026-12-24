import { $, action, api as call, busy, el, say, showUser } from "/static/common.js";

const api = (path, ...rest) => call("/sql-guardian" + path, ...rest);
const POLL_MS = 1500, PAGE = 50, MAX_LINES = 5000;
const DECISIONS = { open: "Open", approved: "Approved", "changes requested": "Changes requested" };
let review = null, timer = 0;

// New review
function tableSizes(text) {
  const sizes = {};
  for (const line of text.split("\n").filter((l) => l.trim())) {
    const match = line.match(/^\s*([^=:]+?)\s*[=:]\s*([\d_,]+)\s*$/);
    if (!match) throw new Error(`Table size not understood: “${line.trim()}”. Write it as orders = 50000000.`);
    sizes[match[1]] = Number(match[2].replace(/[_,]/g, ""));
  }
  return sizes;
}
$("new-form").onsubmit = (e) => {
  e.preventDefault();
  const form = e.target.elements;
  busy(e.submitter, "Checking…", async () => {
    const body = { name: form.name.value, script: form.script.value, version: Number(form.version.value), rows: tableSizes(form.rows.value), implicit_transaction: form.implicit.checked };
    location.hash = `#review/${(await api("/reviews", "POST", body)).id}`;
  });
};
$("example").onclick = (e) => busy(e.target, "Loading…", async () => {
  const form = $("new-form").elements;
  form.script.value = await api("/example"); form.name.value = "Example migration"; form.rows.value = "orders = 80000000";
});

// Reviews
function reviewRow(r) {
  const risk = r.status === "ready" ? el("span", { className: `risk ${r.level}`, textContent: `${r.score} ${r.level}` }) : r.status === "checking" ? "Checking" : "Not checked";
  return el("tr", {}, el("td", {}, el("a", { href: `#review/${r.id}`, textContent: r.name })), el("td", {}, risk), el("td", { textContent: DECISIONS[r.decision] }), el("td", { textContent: new Date(r.created_at).toLocaleString() }));
}
let oldest = null;
async function loadReviews(older = false) {
  const list = await api(`/reviews?limit=${PAGE}` + (older && oldest ? `&before=${oldest}` : ""));
  oldest = list.at(-1)?.id ?? oldest;
  $("older").hidden = list.length < PAGE;
  if (!older) $("review-list").replaceChildren();
  $("review-list").append(...list.map(reviewRow));
  if (!older && !list.length) $("review-list").append(el("tr", {}, el("td", { colSpan: 4 }, "No reviews yet. ", el("a", { href: "#new", textContent: "Check your first migration." }))));
}
$("older").onclick = (e) => busy(e.target, "Loading…", () => loadReviews(true));

// One review
async function openReview(id) { review = null; $("review-view").replaceChildren(); show(await api(`/reviews/${id}`)); }
function show(r) { review = r; render(); follow(); }
const waiting = (r) => r.status === "checking" || r.plan_status === "working";
// The check and the plan run in the background, so look again until they are done.
function follow() {
  clearTimeout(timer);
  if (!review || !waiting(review)) return;
  const id = review.id;
  timer = setTimeout(async () => {
    try {
      const fresh = await api(`/reviews/${id}`);
      if (review?.id !== id) return;
      if (waiting(fresh) && fresh.status === review.status) return follow();
      say("");
      if (review.status === "ready") showPlan(fresh); else show(fresh);
    } catch (e) { if (review?.id === id) { say(e.message, true); follow(); } }
  }, POLL_MS);
}
// Replaces only the plan, so a comment that is being written stays.
function showPlan(r) { review = { ...review, plan: r.plan, plan_status: r.plan_status, plan_error: r.plan_error }; $("plan").replaceWith(planSection(review)); follow(); }
function render() {
  const r = review, remove = action("Delete review", (e) => { if (confirm(`Delete the review “${r.name}”?`)) busy(e.target, "Deleting…", async () => { await api(`/reviews/${r.id}`, "DELETE"); location.hash = "#reviews"; }); });
  const parts = [el("h1", { textContent: r.name }), el("small", { textContent: `Added ${new Date(r.created_at).toLocaleString()} by ${r.created_by}` })];
  if (r.status === "checking") parts.push(el("p", { className: "note", textContent: "Checking the migration. This takes a few seconds." }));
  if (r.status === "failed") parts.push(el("p", { className: "note", textContent: `This migration was not checked. ${r.error}` }), sourceList(r, {}));
  if (r.status === "ready") parts.push(...results(r), planSection(r), decisionForm(r));
  $("review-view").replaceChildren(...parts, el("div", { className: "row" }, remove));
}
function results(r) {
  const a = r.analysis, worst = {};
  for (const f of a.findings) worst[f.line] ??= f.severity;
  const text = a.findings.length ? `Risk ${a.score} of 100, ${a.level}. ${a.findings.length} finding(s) in ${a.statements.length} statement(s), PostgreSQL ${a.version}. The points are a judgement and not a measurement.`
    : `No known risk found in ${a.statements.length} statement(s). This does not prove that the migration is safe.`;
  return [el("div", { className: `verdict ${a.level}` }, el("strong", { textContent: a.score }), el("p", { textContent: text })),
    a.unused_sizes.length > 0 && el("p", { className: "note", textContent: `Table sizes that were not used, because the migration does not name these tables: ${a.unused_sizes.join(", ")}. Check the spelling and the schema.` }),
    el("div", { className: "columns" }, el("section", {}, el("h2", { textContent: "Findings" }), ...a.findings.map(finding), !a.findings.length && el("p", { textContent: "Nothing to report." })),
      el("section", {}, el("h2", { textContent: "Migration" }), sourceList(r, worst)))].filter(Boolean);
}
function finding(f) {
  return el("article", { className: f.severity }, el("span", { className: "risk", textContent: `${f.severity} ${f.points}, ${f.kind}` }), el("h3", { textContent: f.title + (f.table ? ` (${f.table})` : "") }), el("p", { textContent: f.why }),
    f.lock && el("p", { textContent: `Lock: ${f.lock}` }), f.safer.length > 0 && el("p", { textContent: "Safer:" }), f.safer.length > 0 && el("pre", { textContent: f.safer.join("\n") }), f.advice && el("p", { textContent: f.advice }),
    action(`Show line ${f.line}`, () => showLine(f.line)));
}
function sourceList(r, worst) {
  const lines = r.script.split("\n"), hidden = lines.length - MAX_LINES;
  return el("ol", { id: "source", tabIndex: 0, ariaLabel: "Migration text" }, ...lines.slice(0, MAX_LINES).map((text, i) => el("li", { id: `line-${i + 1}`, className: worst[i + 1] ? `flag ${worst[i + 1]}` : "" }, el("span", { textContent: i + 1 }), text)),
    hidden > 0 && el("li", {}, el("span"), `${hidden} more lines are not shown.`));
}
function showLine(line) {
  document.querySelectorAll("#source .on").forEach((n) => n.classList.remove("on"));
  const node = $(`line-${line}`);
  node?.classList.add("on"); node?.scrollIntoView({ block: "center" });
}
function planSection(r) {
  const working = r.plan_status === "working", p = r.plan;
  const ask = action(p ? "Write the plan again" : "Write a staged plan", (e) => busy(e.target, "Starting…", async () => showPlan(await api(`/reviews/${r.id}/plan`, "POST"))), "main");
  ask.disabled = working;
  return el("section", { id: "plan", className: "block" }, el("h2", { textContent: "Staged plan" }), el("p", { textContent: "The AI can rewrite this as smaller steps. Your SQL is sent to Anthropic, without the passwords we recognize, and the SQL that comes back is checked with the same rules." }),
    working && el("p", { className: "note", textContent: "Writing the plan. This can take a minute." }), r.plan_error && el("p", { className: "note", textContent: `No new AI plan: ${r.plan_error}` }), el("div", { className: "row" }, ask), p && planSteps(p));
}
function planSteps(p) {
  return el("div", {}, el("h3", { textContent: "AI plan" }), el("p", { textContent: "The same rules looked at this SQL. They do not know whether it does what your migration does, so compare the two." }), el("p", { textContent: p.summary }), p.problem_count > 0 && el("p", { className: "problem", textContent: `${p.problem_count} problem(s) found in this plan. Fix them before you use it.` }),
    ...p.steps.map((s, i) => el("article", {}, el("h3", { textContent: `${i + 1}. ${s.title}` }), el("p", { textContent: s.explanation }),
      s.sql && el("p", { textContent: s.in_transaction ? "Run in a transaction:" : "Run outside a transaction:" }), s.sql && el("pre", { textContent: s.sql }),
      ...s.problems.map((textContent) => el("p", { className: "problem", textContent })), ...s.risks.map((x) => el("p", { className: x.severity }, el("span", { className: "risk", textContent: `Remaining risk, ${x.severity}: ` }), x.title)), el("p", { textContent: `Rollback: ${s.rollback}` }))),
    p.open_questions.length > 0 && el("h3", { textContent: "Questions to answer first" }), el("ul", {}, ...p.open_questions.map((textContent) => el("li", { textContent }))));
}
function decisionForm(r) {
  const select = el("select", { name: "decision" }, ...Object.entries(DECISIONS).map(([value, textContent]) => el("option", { value, textContent, selected: value === r.decision })));
  const form = el("form", { className: "stack block" }, el("h2", { textContent: "Decision" }), r.decided_by && el("small", { textContent: `Last changed by ${r.decided_by}` }), el("label", {}, "Outcome", select),
    el("label", {}, "Comment", el("textarea", { name: "comment", rows: 3, maxLength: 10000, value: r.comment })), el("div", { className: "row" }, el("button", { className: "main", textContent: "Save decision" })));
  form.onsubmit = (e) => {
    e.preventDefault();
    const body = { ...Object.fromEntries(new FormData(form)), revision: r.revision };
    busy(e.submitter, "Saving…", async () => { show(await api(`/reviews/${r.id}/decision`, "PUT", body)); return "Decision saved."; });
  };
  return form;
}

const VIEWS = { new: () => $("new-form").elements.script.focus(), reviews: () => loadReviews(), review: openReview };
async function route() {
  const [name, id] = location.hash.slice(1).split("/"), view = VIEWS[name] && (name !== "review" || id) ? name : "new";
  clearTimeout(timer); review = null;
  for (const v of Object.keys(VIEWS)) $(`${v}-view`).hidden = v !== view;
  document.querySelectorAll("nav a").forEach((a) => (a.hash === `#${view === "review" ? "reviews" : view}` ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current")));
  say("Loading…");
  try { await VIEWS[view](id); say(""); } catch (e) { say(e.message, true); }
}
addEventListener("hashchange", route);
showUser().then(route, (e) => say(e.message, true));
