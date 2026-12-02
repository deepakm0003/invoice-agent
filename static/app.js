/* LedgerLens front end - plain JS, no build step. */
const $ = (s, el = document) => el.querySelector(s);
const app = $("#app");

const STAGES = [
  ["intake", "Receive invoice"], ["read", "Read document"], ["extract", "Extract fields"],
  ["validate", "Validate invoice"], ["vendor", "Verify vendor"], ["duplicates", "Duplicate check"],
  ["po_match", "Match purchase order"], ["reconcile", "3-way match"], ["decision", "Decision"],
];
const STATUS = {
  APPROVED: { label: "Approved", icon: "✓", color: "var(--good)" },
  NEEDS_REVIEW: { label: "Needs review", icon: "!", color: "var(--warn)" },
  ON_HOLD: { label: "On hold", icon: "❚❚", color: "var(--serious)" },
  REJECTED: { label: "Rejected", icon: "✕", color: "var(--crit)" },
  PAID: { label: "Paid", icon: "$", color: "#5b8bd6" },
};
const SEV_ICON = { pass: "✓", info: "i", review: "!", hold: "❚❚", reject: "✕" };
const STAGE_ICON = { ok: "✓", review: "!", hold: "❚❚", fail: "✕", skipped: "–" };
const EXCEPTION_LABEL = {
  MISSING_REQUIRED_FIELDS: "Missing required fields", NO_LINE_ITEMS: "No line items", LINE_MATH: "Line arithmetic",
  SUBTOTAL_MISMATCH: "Subtotal mismatch", TOTAL_MISMATCH: "Total mismatch", FUTURE_DATED: "Future-dated",
  STALE_INVOICE: "Stale invoice", FOREIGN_CURRENCY: "Foreign currency", TAX_ID_MISMATCH: "Tax ID mismatch",
  UNKNOWN_VENDOR: "Unknown vendor", VENDOR_BLOCKED: "Blocked vendor", BANK_DETAILS_CHANGED: "Bank details changed",
  BANK_CHANGE_NOTICE: "Bank change notice", DUPLICATE_FILE: "Duplicate (same file)", DUPLICATE_INVOICE: "Duplicate invoice",
  POSSIBLE_DUPLICATE: "Possible duplicate", PO_NOT_OPEN: "PO closed", PO_VENDOR_MISMATCH: "PO / vendor mismatch",
  NO_OPEN_PO: "No open PO", PO_AMBIGUOUS: "PO ambiguous", LINE_NOT_ON_PO: "Item not on PO", PRICE_VARIANCE: "Price above tolerance",
  OVER_BILLED: "Billed beyond PO", NOT_RECEIVED: "Goods not received", TAX_MISMATCH: "Tax mismatch",
  TOTAL_VARIANCE: "Total variance", ABOVE_APPROVAL_LIMIT: "Above approval limit", INFERRED_PO_LIMIT: "Inferred PO over limit",
  LOW_OCR_CONFIDENCE: "Low OCR confidence", EXTRACTION_DISAGREEMENT: "Extractors disagree",
};

/* Where the backend lives. Empty = same server (local dev). On Vercel, config.js points it at Render. */
const API = (window.API_BASE || "").replace(/\/+$/, "");
let health = null, samplesCache = null, activeStream = null, timerHandle = null;

/* ---------------------------------------------------------------- utils */
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const usd = (x) => (x == null ? "–" : "$" + Number(x).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 }));
const usdShort = (x) => (x == null ? "–" : x >= 1e6 ? "$" + (x / 1e6).toFixed(2) + "M" : x >= 1e4 ? "$" + (x / 1e3).toFixed(1) + "k" : usd(x));
const ago = (iso) => {
  const s = (Date.now() - new Date(iso).getTime()) / 1000;
  if (s < 60) return "just now"; if (s < 3600) return Math.floor(s / 60) + " min ago";
  if (s < 86400) return Math.floor(s / 3600) + " h ago"; return new Date(iso).toLocaleDateString();
};
const cap = (t) => t.charAt(0).toUpperCase() + t.slice(1);
const pill = (st, text) => st ? `<span class="pill ${st}"><span class="ic">${STATUS[st]?.icon ?? ""}</span>${esc(text ?? STATUS[st]?.label ?? st)}</span>` : "";
async function api(path, opts = {}) {
  const r = await fetch(API + path, opts);
  if (!r.ok) { let m = r.statusText; try { m = (await r.json()).detail || m; } catch {} throw new Error(m); }
  return r.json();
}
function toast(msg) {
  const t = document.createElement("div"); t.className = "toast"; t.textContent = msg;
  document.body.appendChild(t); setTimeout(() => t.remove(), 2600);
}
function stopLive() { if (activeStream) { activeStream.close(); activeStream = null; } clearInterval(timerHandle); }

/* ---------------------------------------------------------------- router */
async function route() {
  stopLive();
  const [, page, id] = location.hash.split("/");
  document.querySelectorAll("[data-nav]").forEach((a) => a.classList.toggle("active", a.dataset.nav === (page === "run" ? "process" : page || "process")));
  window.scrollTo(0, 0);
  try {
    if (page === "run" && id) return await viewRun(id);
    if (page === "dashboard") return await viewDashboard();
    if (page === "pos") return await viewPOs();
    if (page === "rules") return await viewRules();
    if (page === "redteam") return await viewRedTeam();
    if (page === "review") return await viewReview();
    return await viewProcess();
  } catch (e) { app.innerHTML = `<div class="card card-b">Something went wrong: ${esc(e.message)}</div>`; }
}
window.addEventListener("hashchange", route);

async function loadHealth() {
  // Render's free tier sleeps when idle; the first request can take ~1 minute to wake it.
  const slow = setTimeout(() => toast("Waking up the server (free hosting), this can take up to a minute…"), 3000);
  try { health = await api("/api/health"); } finally { clearTimeout(slow); }
  const el = $("#engine");
  el.classList.toggle("ai", health.ai_extraction);
  $(".txt", el).textContent = health.ai_extraction ? `Extraction: Claude (${health.model})` : "Extraction: local parser + OCR";
  el.title = health.ai_extraction
    ? "Claude reads each PDF; a local parser cross-checks money-critical fields. Decisions are rule-based."
    : "No ANTHROPIC_API_KEY set - using the local rule-based parser (text layer + OCR). Decisions are identical either way.";
}
$("#resetBtn").onclick = async () => {
  if (!confirm("Reset the demo? This clears all runs and restores the AP ledger to its starting state.")) return;
  await api("/api/reset", { method: "POST" }); toast("Demo reset - ledger restored"); queueSeen = null; await checkQueue(); route();
};

/* ---------------------------------------------------------------- process */
async function viewProcess() {
  samplesCache = samplesCache || await api("/api/samples");
  const groups = [["happy", "Happy path"], ["edge", "Edge cases"], ["extra", "More scenarios"]];
  app.innerHTML = `
    <div class="page-head"><div><h1>Process an invoice</h1>
      <p>Drop in a vendor invoice PDF, or run one of the prepared scenarios. Every stage runs live and every decision is explained.</p></div></div>
    <div class="launch">
      <div class="card">
        <div class="card-h"><h2>New invoice</h2></div>
        <label class="drop" id="drop">
          <svg class="big" width="34" height="34" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 16V4"/><path d="m7 9 5-5 5 5"/><path d="M4 15v3a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-3"/></svg><strong>Drop a PDF invoice here</strong><span class="small">or click to choose a file · text or scanned</span>
          <input type="file" accept="application/pdf" id="file" hidden>
        </label>
        <div class="inbox-note"><b>AP mailbox:</b> PDFs saved to <code>${esc(health?.inbox || "var/inbox")}</code> are picked up automatically and appear on the dashboard.</div>
      </div>
      <div class="card">
        <div class="card-h"><h2>Demo scenarios</h2><span class="muted small">Run in order - scenario 1b depends on 1a</span></div>
        <ul class="scenarios">${groups.map(([k, label]) => `
          <li class="group-label" style="display:block">${label}</li>
          ${samplesCache.filter((s) => s.kind === k).map((s) => `
          <li>
            <div>
              <div class="t"><span class="tag ${s.kind}">${s.kind === "happy" ? "Happy path" : s.kind === "edge" ? "Edge case" : "Extra"}</span>
                ${esc(cap(s.title.replace(/^(Edge \w+|Extra|Happy path) - /, "")))}${s.scanned ? ' <span class="tag">scanned</span>' : ""}</div>
              <div class="s">${esc(s.story)}</div>
            </div>
            <div class="act">
              <span class="muted small">expects</span> ${pill(s.expected)}
              <a class="small" href="${API}/api/samples/${encodeURIComponent(s.file)}" target="_blank" title="Open the PDF">PDF</a>
              <button class="btn primary sm" data-run="${esc(s.file)}">Run ▸</button>
            </div>
          </li>`).join("")}`).join("")}
        </ul>
      </div>
    </div>`;
  app.querySelectorAll("[data-run]").forEach((b) => b.onclick = async () => {
    b.disabled = true;
    const { run_id } = await api("/api/runs/sample", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ file: b.dataset.run }) });
    location.hash = `#/run/${run_id}`;
  });
  const drop = $("#drop"), input = $("#file");
  const upload = async (f) => {
    if (!f) return;
    const fd = new FormData(); fd.append("file", f);
    try { const { run_id } = await api("/api/runs", { method: "POST", body: fd }); location.hash = `#/run/${run_id}`; }
    catch (e) { toast(e.message); }
  };
  input.onchange = () => upload(input.files[0]);
  drop.ondragover = (e) => { e.preventDefault(); drop.classList.add("over"); };
  drop.ondragleave = () => drop.classList.remove("over");
  drop.ondrop = (e) => { e.preventDefault(); drop.classList.remove("over"); upload(e.dataTransfer.files[0]); };
}

/* ---------------------------------------------------------------- run view */
/* ------------------------------------------------- decision path graph
   A map of the pipeline: which checks feed which, and which ones decided the
   outcome. "Decisive" = a stage that raised review / hold / fail; its route
   from intake to the final decision is drawn as an animated dashed line. */
const FLOW_POS = { intake: [0, 1], read: [1, 1], extract: [2, 1], validate: [3, 0], vendor: [3, 1], duplicates: [3, 2],
  po_match: [4, 1], reconcile: [5, 1], decision: [6, 1] };
const FLOW_NEXT = { intake: "read", read: "extract", extract: "vendor", validate: "decision", vendor: "po_match",
  duplicates: "decision", po_match: "reconcile", reconcile: "decision" };
const FLOW_EDGES = [["intake", "read"], ["read", "extract"], ["extract", "validate"], ["extract", "vendor"], ["extract", "duplicates"],
  ["vendor", "po_match"], ["po_match", "reconcile"], ["validate", "decision"], ["duplicates", "decision"], ["reconcile", "decision"]];
const FLOW_PREV = Object.fromEntries(FLOW_EDGES.filter(([, b]) => b !== "decision").map(([a, b]) => [b, a]));
const FLOW_TITLE = { intake: "Receive", read: "Read", extract: "Extract", validate: "Validate", vendor: "Vendor",
  duplicates: "Duplicates", po_match: "PO match", reconcile: "3-way match", decision: "Decision" };
const SEV_RANK = { review: 1, hold: 2, fail: 3 };
let flow = {};
const flowResize = new ResizeObserver(() => drawFlow());

function drawFlow() {
  const host = $("#flow"); if (!host) return;
  const pad = 18, gap = 30, rowGap = 20, nodeH = 74, cols = 7;
  const nodeW = Math.max(132, Math.floor((host.clientWidth - 2 * pad - gap * (cols - 1) - 2) / cols));
  if (host.dataset.w == nodeW && host.dataset.sig === JSON.stringify(flow)) return;  // nothing changed
  host.dataset.w = nodeW; host.dataset.sig = JSON.stringify(flow);
  const W = 2 * pad + cols * nodeW + gap * (cols - 1), H = 2 * pad + 3 * nodeH + 2 * rowGap;
  const at = (k) => ({ x: pad + FLOW_POS[k][0] * (nodeW + gap), y: pad + FLOW_POS[k][1] * (nodeH + rowGap) });
  const st = (k) => flow[k]?.status || "pending";

  // decisive stages, and the route each one takes from intake to the decision
  const decisive = Object.keys(FLOW_POS).filter((k) => k !== "decision" && SEV_RANK[st(k)]);
  const hot = {};
  const mark = (a, b, sev) => { const id = a + ">" + b; if (!hot[id] || SEV_RANK[sev] > SEV_RANK[hot[id]]) hot[id] = sev; };
  for (const d of decisive) {
    for (let k = d; FLOW_PREV[k]; k = FLOW_PREV[k]) mark(FLOW_PREV[k], k, st(d));
    for (let k = d; FLOW_NEXT[k]; k = FLOW_NEXT[k]) mark(k, FLOW_NEXT[k], st(d));
  }

  const edges = FLOW_EDGES.map(([a, b]) => {
    const p = at(a), q = at(b), x1 = p.x + nodeW, y1 = p.y + nodeH / 2, x2 = q.x - 6, y2 = q.y + nodeH / 2;
    const mx = b === "decision" ? x2 - gap / 2 + 6 : x1 + gap / 2, r = 6, dy = Math.sign(y2 - y1);
    const d = y1 === y2 ? `M${x1} ${y1} H${x2}`
      : `M${x1} ${y1} H${mx - r} Q${mx} ${y1} ${mx} ${y1 + dy * r} V${y2 - dy * r} Q${mx} ${y2} ${mx + r} ${y2} H${x2}`;
    const sev = hot[a + ">" + b];
    const cls = sev ? `hot ${sev}` : st(a) === "ok" && st(b) !== "pending" && st(b) !== "running" ? "ok" : st(b) === "skipped" ? "skipped" : "idle";
    return `<path class="fedge ${cls}" d="${d}" marker-end="url(#arw-${sev || (cls === "ok" ? "ok" : "idle")})"/>`;
  }).join("");
  const arrow = (id) => `<marker id="arw-${id}" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0 0 L10 5 L0 10 z" class="farw ${id}"/></marker>`;

  const nodes = Object.keys(FLOW_POS).map((k, i) => {
    const s = flow[k] || {}, status = st(k), p = at(k), isDec = decisive.includes(k);
    const icon = status === "running" ? "●" : status === "pending" ? i + 1 : STAGE_ICON[status] ?? i + 1;
    const title = FLOW_TITLE[k];
    const summary = status === "pending" ? "Waiting" : status === "running" ? "Running…" : s.summary || "";
    return `<button class="fnode ${status}${isDec ? " decisive" : ""}${k === "decision" ? " final" : ""}" data-key="${k}"
        style="left:${p.x}px;top:${p.y}px;width:${nodeW}px;height:${nodeH}px" title="${esc(title)}: ${esc(summary)}">
      <span class="fn-h"><span class="fn-ic">${icon}</span><span class="fn-t">${esc(title)}</span>${isDec ? '<span class="fn-badge">Decisive</span>' : ""}</span>
      <span class="fn-s">${esc(summary)}</span></button>`;
  }).join("");

  host.innerHTML = `<div class="dflow-inner" style="width:${W}px;height:${H}px">
    <svg width="${W}" height="${H}" aria-hidden="true"><defs>${["ok", "idle", "review", "hold", "fail"].map(arrow).join("")}</defs>${edges}</svg>${nodes}</div>`;
}

function focusStage(key) {
  const el = $(`#st-${key}`); if (!el) return;
  el.classList.add("open"); el.scrollIntoView({ block: "center", behavior: "smooth" });
  el.classList.remove("flash"); void el.offsetWidth; el.classList.add("flash");
}

async function viewRun(id) {
  const run = await api(`/api/runs/${id}`);
  flow = {};
  app.innerHTML = `
    <div class="run-head">
      <a class="crumb" href="#/process">← Scenarios</a>
      <h1>${esc(run.filename)}</h1>
      <span id="runPill">${run.status === "running" ? '<span class="pill running">● Running</span>' : pill(run.final_status)}</span>
      <div class="meta"><span>Run <span class="mono">${esc(run.id)}</span></span><span>${esc(run.source)}</span>
        <span id="elapsed" class="num">${run.duration_ms ? (run.duration_ms / 1000).toFixed(1) + " s" : ""}</span></div>
    </div>
    <div class="card flow-card">
      <div class="card-h"><div class="row"><h2>Decision path</h2><span class="muted small">Click any stage to inspect its checks</span></div>
        <div class="flow-legend"><span class="lg ok"><i>✓</i>Pass</span><span class="lg review"><i>!</i>Review</span>
          <span class="lg hold"><i>❚❚</i>Hold</span><span class="lg fail"><i>✕</i>Fail</span><span class="lg dec"><i></i>Decisive</span></div></div>
      <div class="dflow" id="flow"></div>
    </div>
    <div class="run-grid">
      <div class="card">
        <div class="card-h"><h2>Pipeline</h2><span class="muted small" id="stageCount"></span></div>
        <div class="progress"><div id="prog"></div></div>
        <ol class="timeline" id="timeline">${STAGES.map(([k, t], i) => `
          <li class="stage pending" id="st-${k}"><div><div class="dot"><span class="n">${i + 1}</span></div></div>
            <div class="body"><div class="sh"><span class="title">${t}</span><span class="ms"></span><span class="chev">▶</span></div>
              <div class="summary">Waiting</div><div class="details"></div></div></li>`).join("")}
        </ol>
      </div>
      <div class="side">
        <div class="card decision pending" id="decision"><div class="banner"><div class="lbl">Decision pending…</div>
          <p class="muted">The decision appears once every check has run.</p></div></div>
        <div class="card doc-card" id="docCard"><div class="card-h"><h2>Document &amp; evidence</h2>
          <div class="row"><label class="switch small"><input type="checkbox" id="evToggle" checked> Evidence boxes</label>
          <button class="btn sm" id="zoomBtn" title="Show the document large">⤢ Enlarge</button>
          <a class="small" href="${API}/api/runs/${id}/file" target="_blank">PDF ↗</a></div></div>
          <div class="docview" id="docview"><div class="page" data-p="0"><img src="${API}/api/runs/${id}/page/0.png" alt="Invoice page 1"><div class="boxes"></div></div></div>
          <div class="ev-legend" id="evLegend"><span class="muted small">Boxes appear once fields are extracted - every value the process uses is traced to where it was printed.</span></div></div>
      </div>
    </div>`;
  if (run.redteam && !Object.keys(RT_LABEL).length)
    RT_LABEL = Object.fromEntries(Object.entries((await api("/api/redteam")).mutations).map(([k, v]) => [k, v.label]));
  if (run.redteam) $(".side").insertAdjacentHTML("afterbegin", `<div class="card redteam-card" id="rtCard">${redTeamCard(run.redteam)}</div>`);
  $("#timeline").addEventListener("click", (e) => {
    const sh = e.target.closest(".sh"); if (sh) sh.closest(".stage").classList.toggle("open");
  });
  $("#flow").addEventListener("click", (e) => { const n = e.target.closest(".fnode"); if (n) focusStage(n.dataset.key); });
  flowResize.disconnect(); flowResize.observe($("#flow"));
  drawFlow();
  $("#evToggle").onchange = (e) => $("#docview").classList.toggle("hide-ev", !e.target.checked);
  const zoom = (on) => { $("#docCard").classList.toggle("zoomed", on); document.body.classList.toggle("modal-open", on); $("#zoomBtn").textContent = on ? "✕ Close" : "⤢ Enlarge"; };
  $("#zoomBtn").onclick = () => zoom(!$("#docCard").classList.contains("zoomed"));
  document.onkeydown = (e) => { if (e.key === "Escape" && $("#docCard")?.classList.contains("zoomed")) zoom(false); };

  if (run.status === "running") return streamRun(id);
  (run.result?.stages || []).forEach(renderStage);
  ensurePages(run.result?.document?.pages || 1, id);
  drawEvidence(run.result?.evidence);
  setProgress(STAGES.length);
  if (run.status === "error") {
    $("#decision").innerHTML = `<div class="banner"><div class="lbl">Processing error</div><p>${esc(run.summary)}</p></div>`;
  } else renderDecision(run);
}

function ensurePages(n, id) {
  const dv = $("#docview"); if (!dv) return;
  for (let p = dv.children.length; p < n; p++)
    dv.insertAdjacentHTML("beforeend", `<div class="page" data-p="${p}"><img src="${API}/api/runs/${id}/page/${p}.png" alt="Invoice page ${p + 1}"><div class="boxes"></div></div>`);
}

const TONE_TXT = { ok: "verified", review: "needs review", hold: "on hold", reject: "rejected", neutral: "read" };
function drawEvidence(ev) {
  if (!ev || !$("#docview")) return;
  document.querySelectorAll("#docview .boxes").forEach((b) => (b.innerHTML = ""));
  for (const e of ev) {
    const host = $(`#docview .page[data-p="${e.page}"] .boxes`); if (!host) continue;
    const [x0, y0, x1, y1] = e.box, pad = 0.004;
    host.insertAdjacentHTML("beforeend", `<div class="ev ${e.tone}" data-field="${esc(e.field)}" title="${esc(e.label)}: ${esc(e.value)}${e.why ? " - " + esc(e.why) : ""}"
      style="left:${(x0 - pad) * 100}%;top:${(y0 - pad) * 100}%;width:${(x1 - x0 + 2 * pad) * 100}%;height:${(y1 - y0 + 2 * pad) * 100}%">
      <span class="tagl">${esc(e.label)}${["review", "hold", "reject"].includes(e.tone) ? " !" : ""}</span></div>`);
  }
  const flagged = ev.filter((e) => ["review", "hold", "reject"].includes(e.tone));
  $("#evLegend").innerHTML = `<div class="small"><b>${ev.length}</b> values traced to the page${flagged.length ? ` · <b>${flagged.length}</b> flagged` : ""}</div>
    <div class="ev-chips">${ev.map((e) => `<span class="ev-chip ${e.tone}" data-field="${esc(e.field)}" title="${esc(e.why || TONE_TXT[e.tone])}">${esc(e.label)}</span>`).join("")}</div>`;
}

function redTeamCard(rt) {
  const t = rt.truth, g = rt.grade;
  const planted = t.mutations.length ? t.mutations.map((m) => {
    const c = g?.checks.find((c) => c.mutation === m);
    return `<li><span class="rt-ic ${c ? (c.ok ? "ok" : "bad") : "wait"}">${c ? (c.ok ? "✓" : "✕") : "…"}</span><div><b>${esc(RT_LABEL[m] || m)}</b>
      <div class="muted small">${c ? esc(c.detail) : "grading after the run…"}</div></div></li>`;
  }).join("") : `<li><span class="rt-ic wait">·</span><div><b>Nothing planted</b><div class="muted small">A clean invoice - it must NOT raise a false alarm.</div></div></li>`;
  const dec = g?.checks.find((c) => c.kind === "decision");
  return `<div class="card-h"><h2>Red Team test</h2>${g ? (g.passed ? '<span class="pill ok">✓ PASSED</span>' : '<span class="pill fail">✕ FAILED</span>') : '<span class="pill running">grading…</span>'}</div>
    <div class="card-b"><div class="small muted" style="margin-bottom:8px">Generated on the fly - never seen before. The process only sees the PDF; the generator knows what it planted.</div>
    <ul class="rt-list">${planted}${dec ? `<li><span class="rt-ic ${dec.ok ? "ok" : "bad"}">${dec.ok ? "✓" : "✕"}</span><div><b>${esc(dec.label)}</b><div class="muted small">${esc(dec.detail)}</div></div></li>` : ""}</ul></div>`;
}
let RT_LABEL = {};

async function pollRedTeam(id) {
  for (let i = 0; i < 40; i++) {
    const run = await api(`/api/runs/${id}`);
    if (run.redteam?.grade) { const c = $("#rtCard"); if (c) c.innerHTML = redTeamCard(run.redteam); return; }
    await new Promise((r) => setTimeout(r, 400));
  }
}

function streamRun(id) {
  const t0 = Date.now(); let done = 0;
  timerHandle = setInterval(() => { const el = $("#elapsed"); if (el) el.textContent = ((Date.now() - t0) / 1000).toFixed(1) + " s"; }, 100);
  activeStream = new EventSource(`${API}/api/runs/${id}/events`);
  activeStream.onmessage = async (msg) => {
    const ev = JSON.parse(msg.data);
    if (ev.type === "stage_started") {
      const el = $(`#st-${ev.key}`); if (!el) return;
      el.className = "stage running"; $(".summary", el).textContent = "Running…";
      flow[ev.key] = { status: "running" }; drawFlow();
      el.scrollIntoView({ block: "nearest", behavior: "smooth" });
    } else if (ev.type === "stage_completed") {
      renderStage(ev.stage, true); setProgress(++done);
      if (ev.stage.key === "intake") ensurePages(+(ev.stage.kv.find((r) => r[0] === "Pages")?.[1] || 1), id);
      if (ev.stage.evidence) drawEvidence(ev.stage.evidence);
    } else if (ev.type === "run_completed" || ev.type === "run_error" || ev.type === "snapshot") {
      stopLive();
      const run = await api(`/api/runs/${id}`);
      if (ev.type === "snapshot") (run.result?.stages || []).forEach((s) => renderStage(s));
      drawEvidence(run.result?.evidence);
      if (run.redteam) pollRedTeam(id);
      setProgress(STAGES.length);
      $("#elapsed").textContent = run.duration_ms ? (run.duration_ms / 1000).toFixed(1) + " s" : "";
      $("#runPill").innerHTML = pill(run.final_status) || '<span class="pill fail">Error</span>';
      if (run.status === "error") $("#decision").innerHTML = `<div class="banner"><div class="lbl">Processing error</div><p>${esc(run.summary)}</p></div>`;
      else renderDecision(run, true);
    }
  };
  activeStream.onerror = () => { /* EventSource retries automatically; the server sends a snapshot if needed */ };
}

function setProgress(n) {
  const p = $("#prog"); if (p) p.style.width = (100 * n / STAGES.length) + "%";
  const c = $("#stageCount"); if (c) c.textContent = n >= STAGES.length ? `${STAGES.length} stages complete` : `${n} / ${STAGES.length} stages`;
}

function renderStage(s, live = false) {
  flow[s.key] = s; drawFlow();
  const el = $(`#st-${s.key}`); if (!el) return;
  const idx = STAGES.findIndex(([k]) => k === s.key) + 1;
  const autoOpen = ["review", "hold", "fail"].includes(s.status) || ["reconcile", "po_match"].includes(s.key) && s.status !== "skipped";
  el.className = `stage ${s.status}${autoOpen ? " open" : ""}`;
  $(".dot", el).innerHTML = STAGE_ICON[s.status] ?? `<span class="n">${idx}</span>`;
  $(".ms", el).textContent = s.status === "skipped" ? "skipped" : `${s.ms} ms`;
  $(".summary", el).textContent = s.summary || "";
  $(".details", el).innerHTML = stageDetails(s);
  if (live && autoOpen) el.scrollIntoView({ block: "nearest", behavior: "smooth" });
}

function stageDetails(s) {
  let h = "";
  if (s.kv?.length) h += `<div class="kv">${s.kv.map(([k, v, f]) => `<div ${f ? `data-field="${esc(f)}" class="kv-ev"` : ""}><div class="k">${esc(k)}${f ? ' <span class="ev-dot">◎</span>' : ""}</div>
      <div class="v ${v == null || v === "–" ? "null" : ""}">${v == null || v === "–" ? "not found" : esc(v)}</div></div>`).join("")}</div>`;
  const t = s.table;
  if (t?.preview) h += `<div class="tbl-title">${esc(t.title)}</div><pre class="preview">${esc(t.preview)}</pre>`;
  else if (t?.rows?.length) {
    const numeric = (c) => /qty|price|amount|total|score|fit|^var|received|billed|ordered|value|similarity/i.test(c);
    h += `<div class="tbl-title">${esc(t.title)}</div><div class="tbl-wrap"><table><thead><tr>${t.columns.map((c) => `<th class="${numeric(c) ? "r" : ""}">${esc(c)}</th>`).join("")}</tr></thead>
      <tbody>${t.rows.map((r, i) => `<tr ${t.row_fields?.[i] ? `data-field="${t.row_fields[i]}"` : ""} class="${t.row_status?.[i] && t.row_status[i] !== "ok" ? "row-" + t.row_status[i] : ""}${t.highlight === i ? " row-hl" : ""}">${r.map((c, j) => `<td class="${numeric(t.columns[j]) ? "r" : ""}">${esc(c)}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
  }
  if (s.findings?.length) h += `<ul class="findings">${s.findings.map(findingHTML).join("")}</ul>`;
  return h || `<div class="muted small">No details.</div>`;
}

function findingHTML(f) {
  return `<li class="finding ${f.severity}"><span class="fi">${SEV_ICON[f.severity]}</span><div>
    <div class="ft">${esc(f.title)}</div>${f.detail ? `<div class="fd">${esc(f.detail)}</div>` : ""}
    ${f.action && f.severity !== "pass" && f.severity !== "info" ? `<div class="fa"><b>${esc(f.owner)}:</b> ${esc(f.action)}</div>` : ""}</div></li>`;
}

function renderDecision(run, animate = false) {
  const d = run.result?.decision; if (!d) return;
  const st = run.final_status, rv = run.review, meta = STATUS[d.decision];
  const reviewable = ["NEEDS_REVIEW", "ON_HOLD"].includes(st);
  const el = $("#decision");
  el.className = `card decision ${d.decision}`;
  el.innerHTML = `
    <div class="banner"><div class="lbl"><span class="ic">${meta.icon}</span>${esc(d.label)}</div><p>${esc(d.headline)}</p></div>
    ${rv ? `<div class="sec"><h3>Human review</h3>${pill(rv.status, rv.status === "APPROVED" ? "Approved by reviewer" : "Rejected by reviewer")}
       <div class="small" style="margin-top:6px"><b>${esc(rv.reviewer)}</b> · ${esc(ago(rv.at))}<br>${esc(rv.note)}</div></div>` : ""}
    <div class="sec"><h3>Why</h3><ul>${d.reasons.map((r) => `<li>${esc(r)}</li>`).join("")}</ul></div>
    ${d.assignee ? `<div class="sec"><h3>Assigned to</h3><b>${esc(d.assignee)}</b></div>` : ""}
    <div class="sec"><h3>Next actions</h3><ul class="actions-list">${d.next_actions.map((a) => `<li><span class="owner">${esc(a.owner)}</span><span>${esc(a.action)}</span></li>`).join("")}</ul></div>
    ${d.vendor_email ? (d.vendor_email.body ? `<div class="sec"><h3>Draft email to vendor</h3><div class="email">
        <div class="eh"><b>To:</b> ${esc(d.vendor_email.to)}<br><b>Subject:</b> ${esc(d.vendor_email.subject)}</div>
        <pre>${esc(d.vendor_email.body)}</pre></div>
        <div class="row" style="margin-top:8px"><button class="btn sm" id="copyEmail">Copy email</button><span class="muted small">${esc(d.vendor_email.note)}</span></div></div>`
      : `<div class="sec"><h3>Vendor contact</h3><div class="note">${esc(d.vendor_email.note)}</div></div>`) : ""}
    ${reviewable ? `<div class="sec"><h3>Reviewer action</h3>
        <textarea id="revNote" placeholder="Reason (required for the audit trail), e.g. 'Called vendor on master number - change confirmed'"></textarea>
        <div class="row" style="margin-top:8px"><button class="btn good sm" id="revApprove">Approve for payment</button>
          <button class="btn bad sm" id="revReject">Reject</button></div></div>` : ""}`;
  if (animate) el.animate([{ opacity: 0, transform: "translateY(4px)" }, { opacity: 1, transform: "none" }], { duration: 250 });
  $("#copyEmail")?.addEventListener("click", () => {
    navigator.clipboard.writeText(`To: ${d.vendor_email.to}\nSubject: ${d.vendor_email.subject}\n\n${d.vendor_email.body}`); toast("Email copied");
  });
  const act = async (action) => {
    const note = $("#revNote").value.trim(); if (!note) { toast("Add a note for the audit trail"); return; }
    const updated = await api(`/api/runs/${run.id}/review`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ action, note, reviewer: "AP reviewer" }) });
    $("#runPill").innerHTML = pill(updated.final_status); renderDecision(updated); toast(action === "approve" ? "Approved - posted to ledger" : "Rejected");
  };
  $("#revApprove")?.addEventListener("click", () => act("approve"));
  $("#revReject")?.addEventListener("click", () => act("reject"));
}

/* ---------------------------------------------------------------- review queue
   One inbox for everything a human must look at (Needs review + On hold), so a
   reviewer never has to open runs one by one. The menu badge shows the count and
   a pop-up announces each new arrival, wherever you are in the app. */
const NEEDS_HUMAN = ["NEEDS_REVIEW", "ON_HOLD"];
let queueSeen = null;  // run ids already announced (null = first check, announce nothing)

async function checkQueue() {
  let runs; try { runs = await api("/api/runs?limit=200"); } catch { return; }
  const open = runs.filter((r) => r.status === "completed" && NEEDS_HUMAN.includes(r.final_status));
  const b = $("#qBadge"); b.textContent = open.length; b.hidden = !open.length;
  b.classList.toggle("hold", open.some((r) => r.final_status === "ON_HOLD"));
  if (queueSeen) {
    const fresh = open.filter((r) => !queueSeen.has(r.id));
    if (fresh.length === 1) toast(`New in Review queue: ${fresh[0].vendor_name || fresh[0].filename} - ${STATUS[fresh[0].final_status].label}`);
    else if (fresh.length > 1) toast(`${fresh.length} new invoices in the Review queue`);
    if (fresh.length && location.hash.startsWith("#/review")) viewReview(open);
  }
  queueSeen = new Set(open.map((r) => r.id));
  return open;
}
setInterval(() => { if (!document.hidden) checkQueue(); }, 5000);

async function viewReview(open) {
  open = open || await checkQueue() || [];
  const held = open.filter((r) => r.final_status === "ON_HOLD"), review = open.filter((r) => r.final_status === "NEEDS_REVIEW");
  const value = open.reduce((s, r) => s + (+r.total || 0), 0);
  const card = (r) => `
    <div class="q-item ${r.final_status}" data-id="${r.id}">
      <div class="q-main">
        <div class="q-top">${pill(r.final_status)}<b>${esc(r.vendor_name || "Unknown vendor")}</b>
          <span class="mono muted small">${esc(r.invoice_number || r.filename)}</span><span class="q-amt num">${usd(r.total)}</span></div>
        <div class="q-why">${esc(r.summary || "")}</div>
        <div class="muted small">${r.assignee ? `Assigned to <b>${esc(r.assignee)}</b> · ` : ""}${r.po_number ? `${esc(r.po_number)} · ` : ""}arrived ${esc(ago(r.created_at))}</div>
      </div>
      <div class="q-act">
        <a class="btn sm" href="#/run/${r.id}">Open details</a>
        <input class="q-note" placeholder="Note for the audit trail (required)">
        <div class="row"><button class="btn good sm" data-act="approve">Approve</button><button class="btn bad sm" data-act="reject">Reject</button></div>
      </div>
    </div>`;
  app.innerHTML = `
    <div class="page-head"><div><h1>Review queue</h1><p>Every invoice that needs a person lands here automatically, with the reason it stopped. Decide here, or open the full details.</p></div></div>
    <div class="q-stats">
      <div class="card q-stat"><div class="k">Waiting</div><div class="v num">${open.length}</div></div>
      <div class="card q-stat hold"><div class="k">On hold (fraud / risk)</div><div class="v num">${held.length}</div></div>
      <div class="card q-stat review"><div class="k">Needs review</div><div class="v num">${review.length}</div></div>
      <div class="card q-stat"><div class="k">Value waiting</div><div class="v num">${usdShort(value)}</div></div>
    </div>
    ${open.length ? `
      ${held.length ? `<h2 class="q-h">On hold <span class="muted small">payment stopped until checked</span></h2><div class="q-list">${held.map(card).join("")}</div>` : ""}
      ${review.length ? `<h2 class="q-h">Needs review</h2><div class="q-list">${review.map(card).join("")}</div>` : ""}`
    : `<div class="card q-empty"><div class="q-empty-ic">✓</div><b>All clear</b><p class="muted">Nothing is waiting for a person. New exceptions appear here automatically.</p></div>`}`;
  app.querySelectorAll(".q-item [data-act]").forEach((btn) => btn.onclick = async () => {
    const item = btn.closest(".q-item"), note = $(".q-note", item).value.trim();
    if (!note) { $(".q-note", item).focus(); toast("Add a note for the audit trail"); return; }
    try {
      await api(`/api/runs/${item.dataset.id}/review`, { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action: btn.dataset.act, note, reviewer: "AP reviewer" }) });
      toast(btn.dataset.act === "approve" ? "Approved - posted to ledger" : "Rejected");
      viewReview();
    } catch (e) { toast(e.message); }
  });
}

/* ---------------------------------------------------------------- dashboard */
let dashFilter = "ALL", dashSearch = "";
async function viewDashboard() {
  const [stats, runs] = await Promise.all([api("/api/stats"), api("/api/runs")]);
  const n = stats.processed;
  const open = (stats.final.NEEDS_REVIEW || 0) + (stats.final.ON_HOLD || 0);
  const order = ["APPROVED", "NEEDS_REVIEW", "ON_HOLD", "REJECTED"];
  const maxExc = Math.max(1, ...stats.exceptions.map((e) => e.count));
  const maxQ = Math.max(1, ...stats.queue.map((e) => e.count));
  app.innerHTML = `
    <div class="page-head"><div><h1>Dashboard</h1><p>Every invoice the process has handled: outcome, value, exceptions and who owns what's left.</p></div>
      <button class="btn" id="runAll" ${runAllState ? "disabled" : ""}>${runAllState || "▸ Run all demo scenarios"}</button></div>
    <div class="kpis">
      ${kpi("Invoices processed", n, stats.errors ? `${stats.errors} error(s)` : "all completed")}
      ${kpi("Touchless rate", stats.touchless_rate == null ? "–" : Math.round(stats.touchless_rate * 100) + "%", "approved with no human touch")}
      ${kpi("Value approved", usdShort(stats.value.APPROVED), `${stats.final.APPROVED || 0} invoices`)}
      ${kpi("Open exceptions", open, usdShort((stats.value.NEEDS_REVIEW || 0) + (stats.value.ON_HOLD || 0)) + " waiting")}
      ${kpi("Payments stopped", usdShort(stats.prevented), "rejected or held by the process")}
      ${kpi("Avg. processing", stats.avg_ms == null ? "–" : (stats.avg_ms / 1000).toFixed(1) + " s", "per invoice, end to end")}
    </div>
    <div class="dash-grid">
      <div class="card"><div class="card-h"><h2>Outcomes</h2><span class="muted small">current status</span></div><div class="card-b">
        ${n ? `<div class="stackbar" role="img" aria-label="Outcome breakdown">${order.filter((k) => stats.final[k]).map((k) => `<div title="${STATUS[k].label}: ${stats.final[k]}" style="flex:${stats.final[k]};background:${STATUS[k].color}"></div>`).join("")}</div>
        <div class="legend">${order.map((k) => `<div class="li"><span class="sw" style="background:${STATUS[k].color}"></span><span>${STATUS[k].icon} ${STATUS[k].label}</span>
          <span class="num"><b>${stats.final[k] || 0}</b></span><span class="muted num small" style="min-width:70px;text-align:right">${usdShort(stats.value[k] || 0)}</span></div>`).join("")}</div>`
        : `<div class="empty">No invoices yet - run a scenario.</div>`}
      </div></div>
      <div class="card"><div class="card-h"><h2>Exception reasons</h2><span class="muted small">checks that stopped an invoice</span></div><div class="card-b">
        ${stats.exceptions.length ? `<div class="bars">${stats.exceptions.slice(0, 7).map((e) => `<div class="bar-row" title="${esc(EXCEPTION_LABEL[e.code] || e.code)}: ${e.count}">
          <div><div class="lab"><span class="pill ${e.severity}" style="height:18px;padding:0 6px">${SEV_ICON[e.severity]}</span>${esc(EXCEPTION_LABEL[e.code] || e.code)}</div>
          <div class="bar-track"><div class="bar-fill" style="width:${100 * e.count / maxExc}%"></div></div></div><span class="cnt">${e.count}</span></div>`).join("")}</div>`
        : `<div class="empty">No exceptions yet.</div>`}
      </div></div>
      <div class="card"><div class="card-h"><h2>Review queue</h2><span class="muted small">open items by owner</span></div><div class="card-b">
        ${stats.queue.length ? `<div class="bars">${stats.queue.map((q) => `<div class="bar-row" title="${esc(q.assignee)}: ${q.count}"><div><div class="lab">${esc(q.assignee)}</div>
          <div class="bar-track"><div class="bar-fill" style="width:${100 * q.count / maxQ}%;background:#64748b"></div></div></div><span class="cnt">${q.count}</span></div>`).join("")}</div>`
        : `<div class="empty">Queue is empty.</div>`}
      </div></div>
    </div>
    <div class="card">
      <div class="card-h"><h2>Run history</h2>
        <div class="filters">${["ALL", ...order].map((k) => `<button class="chip ${dashFilter === k ? "on" : ""}" data-f="${k}">${k === "ALL" ? "All" : STATUS[k].label}</button>`).join("")}
          <input class="search" id="search" placeholder="Search vendor, invoice, PO…" value="${esc(dashSearch)}"></div></div>
      <div class="tbl-wrap" style="margin:0;border:0;border-radius:0"><table class="runs-table"><thead><tr>
        <th>When</th><th>Document</th><th>Vendor</th><th>Invoice</th><th>PO</th><th class="r">Total</th><th>Status</th><th>Owner</th><th class="r">Time</th></tr></thead>
        <tbody id="runRows"></tbody></table></div>
    </div>`;
  const draw = () => {
    const q = dashSearch.toLowerCase();
    const rows = runs.filter((r) => (dashFilter === "ALL" || r.final_status === dashFilter) &&
      (!q || [r.vendor_name, r.invoice_number, r.po_number, r.filename].some((v) => (v || "").toLowerCase().includes(q))));
    $("#runRows").innerHTML = rows.length ? rows.map((r) => `<tr class="click" data-id="${r.id}">
      <td class="muted small" style="white-space:nowrap">${esc(ago(r.created_at))}</td>
      <td><div style="max-width:220px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(r.filename)}</div><div class="muted small">${esc(r.source)}${r.extraction_method ? " · " + esc(r.extraction_method === "claude" ? "Claude" : "parser") : ""}</div></td>
      <td>${esc(r.vendor_name || "–")}</td><td class="mono">${esc(r.invoice_number || "–")}</td>
      <td class="mono">${esc(r.po_number || "–")} ${r.po_method === "inferred" ? '<span class="tag inferred">inferred</span>' : ""}</td>
      <td class="r">${usd(r.total)}</td>
      <td>${r.status === "running" ? '<span class="pill running">● Running</span>' : r.status === "error" ? '<span class="pill fail">Error</span>' : pill(r.final_status)}
        ${r.final_status && r.decision !== r.final_status ? `<div class="muted small">was ${esc(STATUS[r.decision]?.label)}</div>` : ""}</td>
      <td class="small">${esc(["NEEDS_REVIEW", "ON_HOLD"].includes(r.final_status) ? r.assignee || "" : "")}</td>
      <td class="r muted small">${r.duration_ms ? (r.duration_ms / 1000).toFixed(1) + " s" : ""}</td></tr>`).join("")
      : `<tr><td colspan="9" class="empty">No runs match.</td></tr>`;
    app.querySelectorAll("tr[data-id]").forEach((tr) => tr.onclick = () => location.hash = `#/run/${tr.dataset.id}`);
  };
  draw();
  app.querySelectorAll("[data-f]").forEach((b) => b.onclick = () => { dashFilter = b.dataset.f; viewDashboard(); });
  $("#search").oninput = (e) => { dashSearch = e.target.value; draw(); };
  $("#runAll").onclick = runAll;
  if (runs.some((r) => r.status === "running")) setTimeout(() => location.hash.startsWith("#/dashboard") && viewDashboard(), 1500);
}
const kpi = (k, v, s) => `<div class="card kpi"><div class="k">${k}</div><div class="v">${v}</div><div class="s">${s}</div></div>`;

let runAllState = null;
async function runAll() {
  if (runAllState) return;
  samplesCache = samplesCache || await api("/api/samples");
  for (const [i, s] of samplesCache.entries()) {
    runAllState = `Running ${i + 1}/${samplesCache.length}…`;
    const btn = $("#runAll"); if (btn) { btn.disabled = true; btn.textContent = runAllState; }
    const { run_id } = await api("/api/runs/sample", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ file: s.file }) });
    for (;;) { // sequential on purpose: later invoices depend on earlier ones (split PO, duplicates)
      await new Promise((r) => setTimeout(r, 500));
      const r = await api(`/api/runs/${run_id}`); if (r.status !== "running") break;
    }
  }
  runAllState = null;
  if (location.hash.startsWith("#/dashboard")) viewDashboard();
  toast("All scenarios processed");
}

/* ---------------------------------------------------------------- purchase orders */
async function viewPOs() {
  const pos = await api("/api/pos");
  app.innerHTML = `
    <div class="page-head"><div><h1>Purchase orders</h1><p>The procurement system the process matches against. Billing progress updates as invoices are approved - this is how split invoices are tracked.</p></div></div>
    <div class="card"><div class="tbl-wrap" style="margin:0;border:0"><table><thead><tr>
      <th>PO</th><th>Vendor</th><th>Owner</th><th>Issued</th><th class="r">Value</th><th>Billed</th><th class="r">Invoices</th></tr></thead>
      <tbody>${pos.map((p, i) => `<tr class="click" data-i="${i}" style="cursor:pointer">
        <td class="mono"><b>${esc(p.po_number)}</b></td><td>${esc(p.vendor_name)}</td><td class="small">${esc(p.owner)}</td><td class="small">${esc(p.issue_date)}</td>
        <td class="r">${usd(p.total)}</td>
        <td><span class="progress-mini ${p.billed_pct >= 0.999 ? "full" : ""}"><div style="width:${Math.min(100, p.billed_pct * 100)}%"></div></span> <span class="small num">${Math.round(p.billed_pct * 100)}%</span></td>
        <td class="r">${p.invoices.length}</td></tr>
        <tr class="po-detail" id="pod-${i}" hidden><td colspan="7">
          <div class="tbl-wrap" style="margin:0 0 8px"><table><thead><tr><th>Line</th><th>SKU</th><th>Description</th><th class="r">Ordered</th><th class="r">Received</th><th class="r">Invoiced</th><th class="r">Unit price</th></tr></thead>
            <tbody>${p.lines.map((l) => `<tr><td>${l.line_no}</td><td class="mono">${esc(l.sku)}</td><td>${esc(l.description)}</td><td class="r">${l.qty}</td><td class="r">${l.qty_received}</td><td class="r">${l.qty_invoiced}</td><td class="r">${usd(l.unit_price)}</td></tr>`).join("")}</tbody></table></div>
          ${p.invoices.length ? `<div class="small"><b>Invoices against this PO:</b> ${p.invoices.map((v) => `<span class="mono">${esc(v.invoice_number || "(no number)")}</span> ${usd(v.total)} ${pill(v.status)} <span class="muted">${v.source === "history" ? "(pre-existing)" : ""}</span>`).join(" &nbsp; ")}</div>` : '<div class="small muted">No invoices yet.</div>'}
        </td></tr>`).join("")}</tbody></table></div></div>`;
  app.querySelectorAll("tr[data-i]").forEach((tr) => tr.onclick = () => { const d = $(`#pod-${tr.dataset.i}`); d.hidden = !d.hidden; });
}

/* ---------------------------------------------------------------- rules */
async function viewRules() {
  const [{ rules: R }, vendors] = await Promise.all([api("/api/rules"), api("/api/vendors")]);
  const steps = [
    ["Receive", "Upload, mailbox or sample. Fingerprint the file (SHA-256)."],
    ["Read", "Use the PDF text layer; if it's a scan, run OCR locally."],
    ["Extract", health?.ai_extraction ? "Claude reads the PDF into a fixed schema; a local parser cross-checks." : "Parser pulls fields + line items; tolerant of layouts and OCR."],
    ["Validate", "Required fields present; lines, subtotal, tax and total add up; date sane."],
    ["Vendor", "Match to vendor master by tax ID or name; status; bank account."],
    ["Duplicates", "Same file, same normalised number, or same amount within days."],
    ["Match PO", "Use the PO quoted, or infer it from the vendor's open POs."],
    ["3-way match", "Price vs PO, qty vs goods received, qty vs what's left on the PO."],
    ["Decide", "Worst finding wins. Route to an owner. Draft the vendor email."],
  ];
  const ruleRows = [
    ["Unit price may exceed the PO price by up to", `${R.price_tolerance_pct}%`],
    ["Rounding tolerance on arithmetic and tax", usd(R.rounding_tolerance_abs)],
    ["Invoice total vs PO-priced total tolerance", `${R.total_tolerance_pct}%`],
    ["Auto-approval limit (above needs Controller)", usd(R.auto_approve_limit)],
    ["Auto-approval limit when the PO was inferred", usd(R.inferred_po_auto_approve_limit)],
    ["PO inference: minimum confidence / margin over runner-up", `${R.po_inference_min_confidence * 100}% / ${R.po_inference_min_margin * 100}%`],
    ["Vendor name match threshold", `${R.vendor_match_min_score}%`],
    ["Possible-duplicate window (same vendor + amount)", `${R.possible_duplicate_window_days} days`],
    ["Maximum invoice age", `${R.max_invoice_age_days} days`],
  ];
  app.innerHTML = `
    <div class="page-head"><div><h1>How it decides</h1><p>AI turns a messy document into structured data. Everything after that is explicit rules - so every decision can be explained and audited.</p></div></div>
    <div class="flow">${steps.map(([t, d], i) => `<div class="step"><span class="n">${i + 1}</span><b>${t}</b>${d}</div>`).join("")}</div>
    <div class="rules-grid">
      <div class="card"><div class="card-h"><h2>Decision outcomes</h2></div><div class="card-b">
        <p class="small" style="margin-top:0">Each check produces findings. The most severe finding decides the outcome:</p>
        <div class="prec">${pill("REJECTED")} › ${pill("ON_HOLD")} › ${pill("NEEDS_REVIEW")} › ${pill("APPROVED")}</div>
        <ul class="small" style="padding-left:18px;margin-bottom:0">
          <li><b>Rejected</b> - cannot be paid as sent: duplicate, missing number/date/total, blocked vendor, closed PO. Goes back to the vendor.</li>
          <li><b>On hold</b> - must not be paid until something outside the invoice happens: bank details verified by phone, goods received.</li>
          <li><b>Needs review</b> - a person must decide: price above tolerance, billed beyond PO, unknown vendor, over the approval limit.</li>
          <li><b>Approved</b> - every check passed; posted to the ledger and scheduled for payment.</li></ul>
      </div></div>
      <div class="card"><div class="card-h"><h2>Thresholds</h2><span class="muted small">app/config.py</span></div><div class="card-b">
        ${ruleRows.map(([k, v]) => `<div class="rule"><span>${k}</span><span class="rv">${v}</span></div>`).join("")}</div></div>
    </div>
    <div class="card" style="margin-top:14px"><div class="card-h"><h2>Vendor master</h2></div>
      <div class="tbl-wrap" style="margin:0;border:0"><table><thead><tr><th>ID</th><th>Vendor</th><th>Tax ID</th><th>Status</th><th>Terms</th><th>Bank on file</th><th>Phone (for verification)</th></tr></thead>
      <tbody>${vendors.map((v) => `<tr><td class="mono">${v.vendor_id}</td><td>${esc(v.name)}</td><td class="mono">${v.tax_id}</td>
        <td>${v.status === "active" ? '<span class="pill ok">Active</span>' : '<span class="pill fail">Blocked</span>'}</td><td>${v.payment_terms}</td>
        <td>${esc(v.bank_name)} ****${v.bank_account_last4}</td><td>${v.phone}</td></tr>`).join("")}</tbody></table></div></div>`;
}

/* ---------------------------------------------------------------- red team */
let rtSelected = new Set(), rtPoll = null;
async function viewRedTeam() {
  clearTimeout(rtPoll);
  const data = await api("/api/redteam");
  const M = data.mutations, S = data.stats, B = data.batch;
  RT_LABEL = Object.fromEntries(Object.entries(M).map(([k, v]) => [k, v.label]));
  const pct = (a, b) => (b ? Math.round((100 * a) / b) + "%" : "–");
  const chip = (k) => `<button class="mchip ${M[k].kind} ${rtSelected.has(k) ? "on" : ""}" data-m="${k}" title="${esc(M[k].desc)}">${esc(M[k].label)}</button>`;
  app.innerHTML = `
    <div class="rt-hero card">
      <div><div class="rt-kicker">Red Team mode</div>
        <h1>Don't trust the demo files. Attack it.</h1>
        <p>Generate a brand-new invoice nobody has seen - random vendor, PO, layout and quantities - and plant fraud, errors or awkward-but-legitimate traps in it.
        The process only sees the PDF. The generator knows the truth, so every run is graded automatically.</p></div>
      <div class="rt-actions">
        <button class="btn primary" id="rtGo">${rtSelected.size ? "▸ Generate &amp; run with " + rtSelected.size + " planted" : "Surprise me"}</button>
        <button class="btn" id="rtBatch" ${B.running ? "disabled" : ""}>${B.running ? `Running batch ${B.done}/${B.total}…` : "Stress test: 10 random invoices"}</button>
      </div>
    </div>
    <div class="card" style="margin-bottom:14px"><div class="card-b">
      <div class="mrow"><span class="mlabel">Attacks &amp; errors <span class="muted">(must be caught)</span></span>${Object.keys(M).filter((k) => M[k].kind === "detect").map(chip).join("")}</div>
      <div class="mrow"><span class="mlabel">Traps <span class="muted">(legit - must NOT cause a false alarm)</span></span>${Object.keys(M).filter((k) => M[k].kind === "trap").map(chip).join("")}</div>
      <div class="small muted" style="margin-top:6px">Pick any combination, or none for a random mix. Hover a chip for what it plants.</div>
    </div></div>
    <div class="kpis">
      ${kpi("Unseen invoices tested", S.invoices, B.running ? "batch running…" : "generated on the fly")}
      ${kpi("Passed all checks", pct(S.passed, S.invoices), `${S.passed} of ${S.invoices}`)}
      ${kpi("Planted problems caught", pct(S.caught, S.planted), `${S.caught} of ${S.planted}`)}
      ${kpi("Traps handled", pct(S.traps_ok, S.traps), `${S.traps_ok} of ${S.traps} - scans, no PO, tax-incl.`)}
      ${kpi("False alarms", S.clean ? S.false_alarms : "–", `on ${S.clean} clean invoices`)}
      ${kpi("Payments wrongly released", data.runs.filter((r) => r.grade && !r.grade.checks.find((c) => c.kind === "decision")?.ok && r.grade.expected_min > 1).length, "attacks that got through")}
    </div>
    <div class="card"><div class="card-h"><h2>Red Team runs</h2><span class="muted small">click a run to replay it stage by stage</span></div>
      <div class="tbl-wrap" style="margin:0;border:0;border-radius:0"><table class="runs-table"><thead><tr>
        <th>When</th><th>Planted</th><th>Vendor</th><th>Invoice</th><th class="r">Total</th><th>Process decided</th><th>Grade</th></tr></thead>
        <tbody>${data.runs.length ? data.runs.map((r) => `<tr class="click" data-id="${r.id}">
          <td class="muted small" style="white-space:nowrap">${esc(ago(r.created_at))}</td>
          <td>${r.truth?.mutations.length ? r.truth.mutations.map((m) => {
            const c = r.grade?.checks.find((c) => c.mutation === m);
            return `<span class="mtag ${M[m]?.kind} ${c ? (c.ok ? "ok" : "bad") : ""}">${c ? (c.ok ? "✓ " : "✕ ") : ""}${esc(M[m]?.label || m)}</span>`;
          }).join(" ") : '<span class="mtag clean">clean invoice</span>'}</td>
          <td>${esc(r.vendor_name || "–")}</td><td class="mono">${esc(r.invoice_number || "–")}</td><td class="r">${usd(r.total)}</td>
          <td>${r.status === "running" ? '<span class="pill running">● Running</span>' : pill(r.decision)}</td>
          <td>${r.grade ? (r.grade.passed ? '<span class="pill ok">✓ Pass</span>' : '<span class="pill fail">✕ Fail</span>') : '<span class="pill running">…</span>'}</td></tr>`).join("")
          : `<tr><td colspan="7" class="empty">No Red Team runs yet - hit "Surprise me".</td></tr>`}</tbody></table></div></div>`;

  app.querySelectorAll("[data-m]").forEach((b) => b.onclick = () => {
    const k = b.dataset.m;
    if (rtSelected.has(k)) rtSelected.delete(k);
    else {
      const clash = [...rtSelected].find((o) => data.conflicts.some((c) => c.includes(o) && c.includes(k)));
      if (clash) { toast(`"${M[k].label}" can't be combined with "${M[clash].label}"`); return; }
      rtSelected.add(k);
    }
    viewRedTeam();
  });
  $("#rtGo").onclick = async () => {
    try {
      const { run_id } = await api("/api/redteam", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mutations: rtSelected.size ? [...rtSelected] : null }) });
      location.hash = `#/run/${run_id}`;
    } catch (e) { toast(e.message); }
  };
  $("#rtBatch").onclick = async () => {
    try { await api("/api/redteam/batch", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ count: 10 }) }); viewRedTeam(); }
    catch (e) { toast(e.message); }
  };
  app.querySelectorAll("tr[data-id]").forEach((tr) => tr.onclick = () => location.hash = `#/run/${tr.dataset.id}`);
  if (B.running || data.runs.some((r) => !r.grade)) rtPoll = setTimeout(() => location.hash.startsWith("#/redteam") && viewRedTeam(), 1500);
}

/* ---------------------------------------------------------------- boot */
// hovering a value in the pipeline (or a legend chip) lights up where it sits on the document
document.addEventListener("mouseover", (e) => {
  const f = e.target.closest?.("[data-field]");
  document.querySelectorAll(".ev.hl").forEach((b) => b.classList.remove("hl"));
  if (f) document.querySelectorAll(`.ev[data-field="${CSS.escape(f.dataset.field)}"]`).forEach((b) => b.classList.add("hl"));
});
loadHealth().catch(() => {}).finally(() => { route(); checkQueue(); });
