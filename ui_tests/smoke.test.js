// Test de fumée de l'écran de revue dans un faux navigateur (jsdom) : connexion, file d'attente, détail,
// correction, rejet, et surtout : un document hostile ne doit jamais devenir du HTML exécutable.
const { test } = require("node:test");
const assert = require("node:assert");
const fs = require("node:fs");
const path = require("node:path");
const { JSDOM } = require("jsdom");

const UI = path.join(__dirname, "..", "app", "static", "review");
const HOSTILE = 'Clause 1. <img src=x onerror="window.__pwned=1"> <script>window.__pwned=1</script> Termination at any time.';

const ANALYSIS = {
  id: "11111111-1111-1111-1111-111111111111", needs_human_review: true, truncated: false,
  security_flags: [{ type: "injection_phrase", severity: "high", detail: "Ignore all previous instructions", page: 1 }],
  result: {
    document_type: "contract", summary: "A <b>contract</b>.", unverified_quotes: 1,
    parties: [{ name: "Acme", role: "supplier" }], key_dates: [{ label: "Start", date: "2026-01-01" }],
    key_fields: [{ name: "Term", value: "12 months", page: 1 }],
    risk_flags: [
      { clause_type: "termination", severity: "high", description: "One sided", quote: "Termination at any time", page: 1, quote_verified: true },
      { clause_type: "other", severity: "low", description: "Invented", quote: "not in doc", page: 1, quote_verified: false },
    ],
  },
};

function boot() {
  const dom = new JSDOM(fs.readFileSync(path.join(UI, "index.html"), "utf8").replace('<script src="review.js"></script>', ""),
    { runScripts: "outside-only", url: "http://localhost/ui/" });
  const calls = [];
  dom.window.fetch = async (url, opts = {}) => {
    calls.push({ url, method: opts.method || "GET", body: opts.body ? JSON.parse(opts.body) : null, auth: (opts.headers || {}).Authorization });
    const json = (data, status = 200) => ({ ok: status < 400, status, json: async () => data });
    if (url === "/auth/login") return json({ access_token: "tok123" });
    if (url === "/review-queue") return json(queue.slice());
    if (url.endsWith("/analysis")) return json(ANALYSIS);
    if (url.endsWith("/text")) return json({ pages: [{ page_number: 1, text: HOSTILE }] });
    if (url.endsWith("/review")) return reviewResponse();
    return json({ detail: "nope" }, 404);
  };
  let queue = [{ document_id: "doc-1", filename: "contract.pdf", needs_human_review: true, unverified_quotes: 1, security_flag_count: 1, high_risk_count: 1 }];
  let reviewResponse = () => ({ ok: true, status: 201, json: async () => ({}) });
  dom.window.eval(fs.readFileSync(path.join(UI, "review.js"), "utf8"));
  return { dom, calls, doc: dom.window.document, setQueue: (q) => (queue = q), setReview: (f) => (reviewResponse = f) };
}
const tick = () => new Promise((r) => setTimeout(r, 20));
async function login(app) {
  app.doc.getElementById("email").value = "a@b.co";
  app.doc.getElementById("password").value = "secret-password";
  app.doc.getElementById("login-form").dispatchEvent(new app.dom.window.Event("submit", { cancelable: true }));
  await tick();
}
async function openDetail(app) {
  await login(app);
  app.doc.querySelector("#queue-list button").click();
  await tick();
}

test("login shows the queue with warning badges and sends the bearer token", async () => {
  const app = boot();
  await login(app);
  assert.equal(app.doc.getElementById("queue").hidden, false);
  assert.equal(app.doc.getElementById("login").hidden, true);
  const text = app.doc.getElementById("queue-list").textContent;
  assert.match(text, /contract\.pdf/); assert.match(text, /1 security alert/); assert.match(text, /1 unverified quote/);
  assert.equal(app.calls.find((c) => c.url === "/review-queue").auth, "Bearer tok123");
  assert.equal(app.doc.getElementById("password").value, "");
});

test("hostile document text is displayed as text and never executed", async () => {
  const app = boot();
  await openDetail(app);
  const pages = app.doc.getElementById("pages");
  assert.equal(pages.querySelector("img, script"), null);
  assert.ok(pages.textContent.includes('<img src=x onerror="window.__pwned=1">'));
  assert.equal(app.dom.window.__pwned, undefined);
  assert.equal(app.doc.getElementById("f-summary").value, "A <b>contract</b>.");  // aussi dans le formulaire : du texte
  assert.equal(app.doc.getElementById("editor").querySelector("b"), null);
});

test("detail view shows security alerts, verification badges and requires acknowledgement UI", async () => {
  const app = boot();
  await openDetail(app);
  assert.match(app.doc.getElementById("banner").textContent, /Security alerts/);
  assert.match(app.doc.getElementById("banner").textContent, /1 quoted clause/);
  const badges = [...app.doc.querySelectorAll("#f-flags .badge")].map((b) => b.textContent);
  assert.deepEqual(badges, ["quote verified", "quote NOT found in document"]);
  assert.equal(app.doc.getElementById("ack-row").hidden, false);
});

test("clicking a quote highlights it in the document text", async () => {
  const app = boot();
  await openDetail(app);
  app.doc.querySelector("#f-flags blockquote").click();
  assert.equal(app.doc.querySelector("#pages mark").textContent, "Termination at any time");
});

test("submitting corrections sends the edited result, keeps quotes/pages and honours removals", async () => {
  const app = boot();
  await openDetail(app);
  app.doc.getElementById("f-summary").value = "Edited summary";
  app.doc.querySelector('#f-flags [data-k="severity"]').value = "medium";
  app.doc.querySelectorAll("#f-flags .card")[1].querySelector("button").click(); // supprime le drapeau inventé
  app.doc.getElementById("comment").value = "fixed";
  app.doc.getElementById("ack").checked = true;
  app.doc.getElementById("submit-corrections").click();
  await tick();
  const post = app.calls.find((c) => c.method === "POST" && c.url.endsWith("/review"));
  assert.equal(post.body.decision, "corrected");
  assert.equal(post.body.analysis_id, ANALYSIS.id);
  assert.equal(post.body.acknowledge_warnings, true);
  const r = post.body.corrected_result;
  assert.equal(r.summary, "Edited summary");
  assert.equal(r.risk_flags.length, 1);
  assert.deepEqual([r.risk_flags[0].severity, r.risk_flags[0].quote, r.risk_flags[0].page], ["medium", "Termination at any time", 1]);
  assert.equal(r.parties[0].name, "Acme");
  assert.equal(app.doc.getElementById("queue").hidden, false);  // retour à la file après succès
});

test("approve sends decision approved; reject needs a comment", async () => {
  const app = boot();
  await openDetail(app);
  app.doc.getElementById("reject").click();
  await tick();
  assert.match(app.doc.getElementById("action-msg").textContent, /explain why/);
  assert.equal(app.calls.filter((c) => c.method === "POST" && c.url.endsWith("/review")).length, 0);
  app.doc.getElementById("approve").click();
  await tick();
  assert.equal(app.calls.find((c) => c.method === "POST" && c.url.endsWith("/review")).body.decision, "approved");
});

test("server errors are shown to the reviewer and the buttons are re-enabled", async () => {
  const app = boot();
  await openDetail(app);
  app.setReview(() => ({ ok: false, status: 409, json: async () => ({ detail: "A newer analysis exists; reload before reviewing" }) }));
  app.doc.getElementById("approve").click();
  await tick();
  assert.match(app.doc.getElementById("action-msg").textContent, /newer analysis/);
  assert.equal(app.doc.getElementById("approve").disabled, false);
});

test("sign out returns to the login form and drops the token", async () => {
  const app = boot();
  await login(app);
  app.doc.getElementById("logout").click();
  assert.equal(app.doc.getElementById("login").hidden, false);
  await login(app); // se reconnecte
  assert.equal(app.calls.filter((c) => c.url === "/auth/login").length, 2);
});
