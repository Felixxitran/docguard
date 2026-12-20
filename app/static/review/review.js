"use strict";
// Écran de revue. Règles de sécurité : le texte des documents est toujours inséré comme TEXTE (textContent / nœuds
// texte), jamais comme HTML, et le jeton reste uniquement en mémoire : recharger la page = se reconnecter.

const DOC_TYPES = ["contract", "identity_document", "compliance_report", "invoice", "other"];
const CLAUSES = ["liability", "termination", "auto_renewal", "indemnification", "confidentiality",
  "payment_terms", "governing_law", "data_protection", "ip_assignment", "non_compete", "other"];
const SEVERITIES = ["low", "medium", "high"];

let token = null;
let current = null; // { docId, analysis, pages }
const $ = (id) => document.getElementById(id);

function el(tag, props, ...kids) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (k === "class") node.className = v;
    else if (k === "text") node.textContent = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else if (v === true) node.setAttribute(k, "");
    else if (v !== false && v != null) node.setAttribute(k, v);
  }
  for (const kid of kids) node.append(kid);
  return node;
}

async function api(path, options = {}) {
  const res = await fetch(path, {
    ...options,
    headers: { "Content-Type": "application/json", ...(token ? { Authorization: "Bearer " + token } : {}) },
  });
  if (res.status === 401 && token) { signOut(); throw new Error("Session expired, please sign in again."); }
  let data = null;
  try { data = await res.json(); } catch (_) { /* pas de corps JSON */ }
  if (!res.ok) {
    const d = data && data.detail;
    throw new Error(typeof d === "string" ? d : Array.isArray(d) ? d.map((x) => x.msg).join("; ") : "Request failed (" + res.status + ")");
  }
  return data;
}

function show(section) {
  for (const id of ["login", "queue", "detail"]) $(id).hidden = id !== section;
  $("logout").hidden = section === "login";
}

function signOut() {
  token = null; current = null;
  $("whoami").textContent = "";
  show("login");
}

// ---------- connexion ----------
$("login-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  $("login-error").textContent = "";
  try {
    const data = await api("/auth/login", { method: "POST", body: JSON.stringify({ email: $("email").value, password: $("password").value }) });
    token = data.access_token;
    $("password").value = "";
    $("whoami").textContent = $("email").value;
    await loadQueue();
  } catch (e) { $("login-error").textContent = e.message; }
});
$("logout").addEventListener("click", signOut);
$("back").addEventListener("click", loadQueue);

// ---------- file d'attente ----------
async function loadQueue() {
  show("queue");
  const list = $("queue-list");
  list.replaceChildren(el("p", { text: "Loading…" }));
  try {
    const items = await api("/review-queue");
    if (!items.length) { list.replaceChildren(el("p", { text: "Nothing to review. 🎉" })); return; }
    list.replaceChildren(...items.map((it) => {
      const badges = el("span");
      if (it.security_flag_count) badges.append(el("span", { class: "badge bad", text: it.security_flag_count + " security alert(s)" }));
      if (it.unverified_quotes) badges.append(el("span", { class: "badge warn", text: it.unverified_quotes + " unverified quote(s)" }));
      if (it.high_risk_count) badges.append(el("span", { class: "badge warn", text: it.high_risk_count + " high-risk clause(s)" }));
      if (!it.needs_human_review) badges.append(el("span", { class: "badge good", text: "no warnings" }));
      return el("div", { class: "card row" },
        el("div", {}, el("strong", { text: it.filename }), badges),
        el("button", { onclick: () => openDocument(it.document_id, it.filename) , text: "Review" }));
    }));
  } catch (e) { list.replaceChildren(el("p", { class: "error", text: e.message })); }
}

// ---------- détail ----------
async function openDocument(docId, filename) {
  show("detail");
  $("doc-title").textContent = filename;
  $("action-msg").textContent = "";
  $("comment").value = ""; $("ack").checked = false;
  try {
    const [analysis, text] = await Promise.all([api("/documents/" + docId + "/analysis"), api("/documents/" + docId + "/text")]);
    current = { docId, analysis, pages: text.pages };
    renderBanner(analysis);
    renderPages(null);
    renderEditor(analysis.result);
    $("ack-row").hidden = !analysis.needs_human_review;
  } catch (e) { $("action-msg").textContent = e.message; }
}

function renderBanner(a) {
  const banner = $("banner");
  banner.replaceChildren();
  if (a.security_flags.length) {
    banner.append(el("div", { class: "banner bad" }, el("strong", { text: "Security alerts — the document may contain instructions aimed at the AI:" }),
      el("ul", {}, ...a.security_flags.map((f) => el("li", { text: f.type + (f.page ? " (page " + f.page + ")" : "") + ": " + f.detail })))));
  }
  const unv = a.result.unverified_quotes || 0;
  if (unv || a.truncated) {
    banner.append(el("div", { class: "banner warn" },
      el("strong", { text: "Check carefully: " }),
      el("span", { text: [unv ? unv + " quoted clause(s) could not be found in the document" : "", a.truncated ? "the document was too long and was cut" : ""].filter(Boolean).join("; ") + "." })));
  }
}

function renderPages(selected) {
  const box = $("pages");
  box.replaceChildren(...current.pages.map((p) => {
    const pre = el("pre");
    const idx = selected && selected.page === p.page_number ? p.text.toLowerCase().indexOf(selected.quote.toLowerCase()) : -1;
    if (idx >= 0) {
      pre.append(p.text.slice(0, idx), el("mark", { text: p.text.slice(idx, idx + selected.quote.length) }), p.text.slice(idx + selected.quote.length));
    } else { pre.textContent = p.text; }
    return el("div", { class: "page", id: "page-" + p.page_number }, el("h4", { text: "Page " + p.page_number }), pre);
  }));
  if (selected) { const t = document.getElementById("page-" + selected.page); if (t) t.scrollIntoView({ block: "nearest" }); }
}

function select(options, value) {
  const s = el("select");
  for (const o of options) s.append(el("option", { value: o, text: o.replace(/_/g, " ") }));
  s.value = value;
  return s;
}

function renderEditor(r) {
  const ed = $("editor");
  ed.replaceChildren();
  const type = select(DOC_TYPES, r.document_type); type.id = "f-type";
  const summary = el("textarea", { id: "f-summary", rows: "5", maxlength: "1500" }); summary.value = r.summary;
  ed.append(el("label", { text: "Document type" }, type), el("label", { text: "Summary" }, summary));

  ed.append(el("h4", { text: "Parties" }));
  const parties = el("div", { id: "f-parties" });
  const addParty = (p) => {
    const row = el("div", { class: "field-grid" });
    const name = el("input", { "data-k": "name", maxlength: "200", placeholder: "Name" }); name.value = p.name || "";
    const role = el("input", { "data-k": "role", maxlength: "100", placeholder: "Role" }); role.value = p.role || "";
    row.append(name, role, el("button", { class: "small", type: "button", text: "remove", onclick: () => row.remove() }));
    parties.append(row);
  };
  r.parties.forEach(addParty);
  ed.append(parties, el("button", { class: "link", type: "button", text: "+ add party", onclick: () => addParty({}) }));

  ed.append(el("h4", { text: "Key fields" }));
  const fields = el("div", { id: "f-fields" });
  r.key_fields.forEach((f) => {
    const row = el("div", { class: "field-grid", "data-page": f.page == null ? "" : String(f.page) });
    const name = el("input", { "data-k": "name", maxlength: "100" }); name.value = f.name;
    const value = el("input", { "data-k": "value", maxlength: "500" }); value.value = f.value;
    row.append(name, value, el("button", { class: "small", type: "button", text: "remove", onclick: () => row.remove() }));
    fields.append(row);
  });
  ed.append(fields);

  if (r.key_dates.length) {
    ed.append(el("h4", { text: "Key dates" }), el("ul", {}, ...r.key_dates.map((d) => el("li", { text: d.label + ": " + d.date }))));
  }

  ed.append(el("h4", { text: "Risk flags" }));
  const flags = el("div", { id: "f-flags" });
  r.risk_flags.forEach((f) => {
    const card = el("div", { class: "card flag " + f.severity, "data-quote": f.quote, "data-page": f.page == null ? "" : String(f.page) });
    const sev = select(SEVERITIES, f.severity); sev.dataset.k = "severity";
    const clause = select(CLAUSES, f.clause_type); clause.dataset.k = "clause_type";
    const desc = el("textarea", { "data-k": "description", rows: "2", maxlength: "500" }); desc.value = f.description;
    const verified = el("span", { class: "badge " + (f.quote_verified ? "good" : "bad"), text: f.quote_verified ? "quote verified" : "quote NOT found in document" });
    const quote = el("blockquote", { text: "“" + f.quote + "”" + (f.page ? " — page " + f.page : ""), title: "Click to highlight in the document",
      onclick: () => { if (f.page) renderPages({ page: f.page, quote: f.quote }); } });
    card.append(el("div", { class: "field-grid" }, clause, sev, el("button", { class: "small", type: "button", text: "remove flag", onclick: () => card.remove() })),
      verified, quote, desc);
    flags.append(card);
  });
  ed.append(flags);
}

// Reconstruit un résultat complet à partir de l'état de l'écran (le serveur le revalide entièrement).
function collect() {
  const r = current.analysis.result;
  const rows = (id) => [...$(id).children];
  const val = (row, k) => row.querySelector('[data-k="' + k + '"]').value.trim();
  return {
    document_type: $("f-type").value,
    summary: $("f-summary").value.trim(),
    parties: rows("f-parties").map((row) => ({ name: val(row, "name"), role: val(row, "role") || null })).filter((p) => p.name),
    key_dates: r.key_dates.map((d) => ({ label: d.label, date: d.date })),
    key_fields: rows("f-fields").map((row) => ({ name: val(row, "name"), value: val(row, "value"), page: row.dataset.page ? Number(row.dataset.page) : null })).filter((f) => f.name),
    risk_flags: rows("f-flags").map((card) => ({
      clause_type: card.querySelector('[data-k="clause_type"]').value,
      severity: card.querySelector('[data-k="severity"]').value,
      description: val(card, "description"),
      quote: card.dataset.quote,
      page: card.dataset.page ? Number(card.dataset.page) : null,
    })),
  };
}

async function submit(decision) {
  const msg = $("action-msg");
  msg.className = ""; msg.textContent = "";
  const body = { analysis_id: current.analysis.id, decision, comment: $("comment").value.trim() || null, acknowledge_warnings: $("ack").checked };
  if (decision === "corrected") body.corrected_result = collect();
  if (decision === "rejected" && !body.comment) { msg.className = "error"; msg.textContent = "Please explain why in the comment box."; return; }
  const buttons = ["approve", "submit-corrections", "reject"].map($);
  buttons.forEach((b) => (b.disabled = true));
  try {
    await api("/documents/" + current.docId + "/review", { method: "POST", body: JSON.stringify(body) });
    await loadQueue();
  } catch (e) { msg.className = "error"; msg.textContent = e.message; }
  finally { buttons.forEach((b) => (b.disabled = false)); }
}

$("approve").addEventListener("click", () => submit("approved"));
$("submit-corrections").addEventListener("click", () => submit("corrected"));
$("reject").addEventListener("click", () => submit("rejected"));
show("login");
