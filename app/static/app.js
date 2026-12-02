"use strict";
const TOKEN = new URLSearchParams(location.search).get("token") || "";
const $ = (id) => document.getElementById(id);
const S = { running: false, startedAt: 0, accounts: [], providers: {}, settings: {}, active: null, lines: 0, meeting: null };

async function api(path, opts = {}) {
  const res = await fetch(path, {
    method: opts.method || (opts.body ? "POST" : "GET"),
    headers: { "Content-Type": "application/json", "X-Token": TOKEN },
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || res.statusText);
  return data;
}

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function inline(s) {
  return s.replace(/\*\*(.+?)\*\*/g, "<b>$1</b>").replace(/`([^`]+)`/g, "<code>$1</code>");
}
function md(text) {
  const out = []; let inList = false;
  for (const raw of esc(text).split("\n")) {
    const line = raw.trimEnd();
    const li = line.match(/^\s*(?:[-*•]|\d+\.)\s+(.*)$/);
    if (li) { if (!inList) { out.push("<ul>"); inList = true; } out.push(`<li>${inline(li[1])}</li>`); continue; }
    if (inList) { out.push("</ul>"); inList = false; }
    const h = line.match(/^#{1,4}\s+(.*)$/);
    if (h) out.push(`<h3>${inline(h[1])}</h3>`);
    else if (line.trim()) out.push(`<p>${inline(line)}</p>`);
  }
  if (inList) out.push("</ul>");
  return out.join("");
}
const fmtTime = (t) => new Date(t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
const fmtDate = (t) => new Date(t * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
const icon = (name, cls = "") => `<svg class="ic ${cls}" aria-hidden="true"><use href="#i-${name}"/></svg>`;
const announce = (msg) => { const a = $("announcer"); a.textContent = ""; setTimeout(() => (a.textContent = msg), 50); };

/* ---------------- in-app dialogs ----------------
   Native alert()/confirm() boxes open as separate windows, which aren't covered by the
   hide-from-screen-sharing protection. These render inside the (hidden) app window instead. */
function uiDialog(message, { ask = false, okText = "OK", danger = false } = {}) {
  return new Promise((resolve) => {
    const d = $("appDialog"), ok = $("appDialogOk"), cancel = $("appDialogCancel");
    if (d.open) d.close();
    $("appDialogMsg").textContent = message;
    ok.textContent = okText;
    ok.className = `btn ${danger ? "btn-stop" : "btn-primary"}`;
    cancel.hidden = !ask;
    const prev = document.activeElement;
    const done = (v) => { d.close(); prev?.focus?.(); resolve(v); };
    ok.onclick = () => done(true);
    cancel.onclick = () => done(false);
    d.oncancel = (e) => { e.preventDefault(); done(false); };  // Esc
    d.showModal();
    (ask ? cancel : ok).focus();  // safe default: Enter on a delete question = Cancel
  });
}
const uiAlert = (message) => uiDialog(message);
const uiConfirm = (message, okText = "Delete") => uiDialog(message, { ask: true, okText, danger: true });

/* ---------------- tabs (WAI-ARIA tabs: arrow keys move between tabs) ---------------- */
const tabs = [...document.querySelectorAll(".tab")];
function selectTab(b, focus = false) {
  tabs.forEach((x) => {
    const on = x === b;
    x.classList.toggle("active", on);
    x.setAttribute("aria-selected", String(on));
    x.tabIndex = on ? 0 : -1;
    $(`tab-${x.dataset.tab}`).hidden = !on;
  });
  if (focus) b.focus();
  if (b.dataset.tab === "memory") loadMemory();
  if (b.dataset.tab === "settings") loadDevices();
}
tabs.forEach((b, i) => {
  b.addEventListener("click", () => selectTab(b));
  b.addEventListener("keydown", (e) => {
    const k = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
    if (k) { e.preventDefault(); selectTab(tabs[(i + k + tabs.length) % tabs.length], true); }
    if (e.key === "Home") { e.preventDefault(); selectTab(tabs[0], true); }
    if (e.key === "End") { e.preventDefault(); selectTab(tabs[tabs.length - 1], true); }
  });
});

/* ---------------- live: meeting ---------------- */
function setPill(state, label) {
  $("livePill").dataset.state = state;
  $("liveLabel").textContent = label;
}
function setRunning(running, startedAt) {
  S.running = running;
  if (startedAt) S.startedAt = startedAt;
  const b = $("startBtn");
  b.disabled = false;
  b.innerHTML = running ? `${icon("stop")}<span>Stop &amp; save</span>` : `${icon("mic")}<span>Start listening</span>`;
  b.className = `btn ${running ? "btn-stop" : "btn-primary"}`;
  $("meetingTitle").disabled = running;
  setPill(running ? "live" : "idle", running ? "Listening" : "Idle");
  if (!running) { $("lvlThem").style.width = "0"; $("lvlMe").style.width = "0"; $("timer").textContent = "00:00"; }
}
$("startBtn").addEventListener("click", async () => {
  const b = $("startBtn");
  try {
    if (S.running) {
      b.disabled = true; b.innerHTML = `${icon("stop")}<span>Saving…</span>`;
      await api("/api/meeting/stop", { body: {} });
    } else {
      b.disabled = true; b.innerHTML = `${icon("mic")}<span>Starting…</span>`;
      setPill("starting", "Starting");
      $("status").textContent = "Starting… (loading speech model)";
      await api("/api/meeting/start", { body: { title: $("meetingTitle").value } });
    }
  } catch (e) { $("status").textContent = e.message; setRunning(S.running); }
});
setInterval(() => {
  if (!S.running) return;
  const s = Math.max(0, Math.floor(Date.now() / 1000 - S.startedAt));
  $("timer").textContent = `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
}, 1000);

function showPartial(ev) {
  const box = $("transcript");
  const nearBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 60;
  let p = $("partialLine");
  if (!p) { p = document.createElement("p"); p.id = "partialLine"; p.className = "line them partial"; box.appendChild(p); }
  p.innerHTML = `<b>Them</b>${esc(ev.text)} …`;
  if (nearBottom) box.scrollTop = box.scrollHeight;
}
function lineHtml(l) {
  return `<b>${l.speaker === "me" ? "Me" : "Them"}</b><time>${fmtTime(l.t)}</time>${esc(l.text)}`;
}
function addLine(l, scroll = true) {
  if (l.speaker === "them") $("partialLine")?.remove();
  const box = $("transcript");
  const nearBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 60;
  const div = document.createElement("p");
  div.className = `line ${l.speaker}`;
  div.innerHTML = lineHtml(l);
  box.appendChild(div);
  S.lines++;
  $("lineCount").textContent = `· ${S.lines}`;
  if (scroll && nearBottom) box.scrollTop = box.scrollHeight;
}

/* ---------------- live: answers ---------------- */
const cards = new Map();
function startAnswer(ev) {
  $("answersEmpty")?.remove();
  document.querySelectorAll(".answer.latest").forEach((c) => c.classList.remove("latest"));
  const el = document.createElement("article");
  el.className = "answer latest";
  el.setAttribute("aria-busy", "true");
  el.setAttribute("aria-label", `Answer to: ${ev.question}`);
  const auto = ev.auto ? `${icon("zap")}<span class="sr-only">Detected automatically:</span>` : "";
  el.innerHTML = `<div class="q">${auto}<span class="qt">${esc(ev.question)}</span></div>
    <div class="a md cursor"><span class="thinking" aria-label="Thinking"><i></i><i></i><i></i></span></div>
    <div class="meta"><span class="src"></span>
      <button class="btn btn-ghost btn-sm copy" aria-label="Copy answer">${icon("copy")}<span>Copy</span></button></div>`;
  $("answers").scrollTop = 0;
  el.querySelector(".copy").addEventListener("click", async (e) => {
    const b = e.currentTarget;
    try { await navigator.clipboard.writeText(cards.get(ev.id)?.text || ""); } catch { return; }
    b.innerHTML = `${icon("check")}<span>Copied</span>`;
    announce("Answer copied");
    setTimeout(() => (b.innerHTML = `${icon("copy")}<span>Copy</span>`), 1500);
  });
  $("answers").prepend(el);
  cards.set(ev.id, { el, text: "", question: ev.question });
  const prev = ev.refines != null && cards.get(ev.refines);
  if (prev && !prev.el.classList.contains("preview")) {
    prev.el.classList.add("preview");
    prev.el.querySelector(".q").insertAdjacentHTML("afterbegin", `<span class="tag">early guess</span>`);
  }
  const all = $("answers").querySelectorAll(".answer");
  if (all.length > 30) all[all.length - 1].remove();
}
function deltaAnswer(ev) {
  const c = cards.get(ev.id); if (!c) return;
  c.text += ev.delta;
  c.el.querySelector(".a").innerHTML = md(c.text);
}
function endAnswer(ev) {
  const c = cards.get(ev.id); if (!c) return;
  const a = c.el.querySelector(".a");
  a.classList.remove("cursor");
  c.el.setAttribute("aria-busy", "false");
  if (ev.error) { c.el.classList.add("error"); a.innerHTML = `<p>${esc(ev.error)}</p>`; announce(`Answer failed: ${ev.error}`); }
  if (ev.superseded) { c.el.classList.add("superseded"); c.el.querySelector(".src").textContent = "Skipped — newer question"; }
  if (ev.model) {
    const src = ev.sources?.length ? ` · memory: ${ev.sources.slice(0, 3).join(", ")}` : "";
    const fb = ev.fallback ? " · backup model" : "";
    const s = c.el.querySelector(".src");
    s.textContent = `${ev.account} · ${ev.model}${fb}${src}`;
    s.title = s.textContent;
    // one concise announcement per finished answer (streamed tokens are not announced)
    if (c.el.classList.contains("latest")) announce(`Answer ready: ${c.question}`);
  }
}
$("transcriptToggle").addEventListener("click", () => {
  const box = $("transcriptBox");
  const collapsed = box.classList.toggle("collapsed");
  $("transcriptToggle").setAttribute("aria-expanded", String(!collapsed));
  if (!collapsed) $("transcript").scrollTop = 1e9;
});
$("askForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const q = $("askInput").value.trim();
  if (!q) return;
  $("askInput").value = "";
  try { await api("/api/ask", { body: { question: q } }); } catch (err) { $("status").textContent = err.message; }
});
$("answerNowBtn").addEventListener("click", () => api("/api/answer-now", { body: {} }));
$("autoAnswer").addEventListener("change", (e) => api("/api/settings", { body: { auto_answer: e.target.checked } }));

/* ---------------- mode: Interview / Casual ---------------- */
const MODES = {
  interview: { hint: "You're the candidate · polished answers", title: "Interview name (e.g. Acme – Frontend role)" },
  casual: { hint: "Everyday chats · short, natural replies", title: "Meeting name (optional)" },
};
function showMode(mode) {
  mode = MODES[mode] ? mode : "casual";
  S.mode = mode;
  document.querySelectorAll('input[name="mode"]').forEach((r) => (r.checked = r.value === mode));
  $("modeHint").textContent = MODES[mode].hint;
  $("meetingTitle").placeholder = MODES[mode].title;
  document.body.dataset.mode = mode;
}
document.querySelectorAll('input[name="mode"]').forEach((r) => r.addEventListener("change", async () => {
  const prev = S.mode;
  showMode(r.value);
  try {
    await api("/api/mode", { body: { mode: r.value } });
    announce(`${r.value === "interview" ? "Interview" : "Casual"} mode${S.running ? ", applies to the next answer" : ""}`);
  } catch (err) { showMode(prev); uiAlert(err.message); }
}));

/* ---------------- websocket ---------------- */
function connect() {
  const ws = new WebSocket(`ws://${location.host}/ws?token=${encodeURIComponent(TOKEN)}`);
  ws.onmessage = (m) => {
    const ev = JSON.parse(m.data);
    switch (ev.type) {
      case "snapshot":
        setRunning(ev.running, ev.started_at);
        $("transcript").innerHTML = ""; S.lines = 0;
        ev.lines.forEach((l) => addLine(l, false));
        $("transcript").scrollTop = 1e9;
        $("status").textContent = (!S.accounts.length && ev.status === "Idle")
          ? "Welcome! Add an AI account in Settings to get answers." : ev.status;
        break;
      case "status":
        $("status").textContent = ev.message; $("status").title = ev.message;
        if (!ev.running && /Could not start/.test(ev.message)) setRunning(false);
        break;
      case "meeting_started":
        setRunning(true, ev.started_at);
        $("transcript").innerHTML = ""; S.lines = 0; $("lineCount").textContent = "";
        break;
      case "meeting_stopped": setRunning(false); break;
      case "reset": location.hash = ""; location.reload(); break;
      case "mode_changed": showMode(ev.mode); break;
      case "meeting_saved": if ($("tab-memory").classList.contains("active")) loadMemory(); break;
      case "line": addLine(ev.line); break;
      case "partial": showPartial(ev); break;
      case "levels": {
        const w = (v) => `${Math.min(100, Math.sqrt(v || 0) * 350)}%`;
        $("lvlThem").style.width = w(ev.levels.them); $("lvlMe").style.width = w(ev.levels.me);
        if (ev.backlog > 2) $("status").textContent = `Transcribing… (${ev.backlog} queued — try a smaller speech model if this keeps growing)`;
        break;
      }
      case "answer_start": startAnswer(ev); break;
      case "answer_delta": deltaAnswer(ev); break;
      case "answer_end": endAnswer(ev); break;
      case "account_changed": S.active = ev.active_account; renderAccountSelect(); break;
      case "accounts_changed": refreshAccounts(); break;
    }
  };
  ws.onclose = () => setTimeout(connect, 1000);
}

/* ---------------- accounts ---------------- */
const KEY_HELP = {
  anthropic: "Get a key at console.anthropic.com → API Keys.",
  openai: "Get a key at platform.openai.com → API keys.",
  gemini: "Get a key at aistudio.google.com → Get API key.",
  openai_compatible: "Any OpenAI-compatible server. Ollama: http://localhost:11434/v1 (no key needed). OpenRouter: https://openrouter.ai/api/v1",
};
function renderAccountSelect() {
  const sel = $("accountSelect");
  sel.innerHTML = S.accounts.length
    ? S.accounts.map((a) => `<option value="${a.id}" ${a.id === S.active ? "selected" : ""}>${esc(a.label)}</option>`).join("")
    : `<option value="">No AI account — add one in Settings</option>`;
  $("accountList").innerHTML = S.accounts.map((a) => {
    const keyOk = a.has_key || a.provider === "openai_compatible";
    return `
    <li class="acct">
      <label class="radio">
        <input type="radio" name="activeAcc" value="${a.id}" ${a.id === S.active ? "checked" : ""}>
        <span class="grow"><span class="title">${esc(a.label)}</span>
          <span class="sub">${esc(S.providers[a.provider] || a.provider)} · ${esc(a.model || "no model")}</span></span>
      </label>
      <span class="badge ${keyOk ? "ok" : "warn"}">${a.has_key ? "Key saved" : keyOk ? "No key needed" : "Key missing"}</span>
      <button class="btn btn-sm" data-act="test" data-id="${a.id}">Test</button>
      <button class="btn btn-sm" data-act="edit" data-id="${a.id}">Edit</button>
      <button class="btn btn-sm btn-icon btn-danger" data-act="del" data-id="${a.id}" aria-label="Delete account ${esc(a.label)}">${icon("trash")}</button>
    </li>`;
  }).join("") || `<li class="empty-row">No accounts yet — add one to get answers.</li>`;
}
async function refreshAccounts() {
  const st = await api("/api/state");
  S.accounts = st.accounts; S.active = st.active_account; S.providers = st.providers;
  renderAccountSelect();
}
$("accountSelect").addEventListener("change", (e) => e.target.value && api(`/api/accounts/${e.target.value}/activate`, { body: {} }).then(() => { S.active = e.target.value; renderAccountSelect(); }));
$("accountList").addEventListener("change", (e) => {
  if (e.target.name === "activeAcc") api(`/api/accounts/${e.target.value}/activate`, { body: {} }).then(() => { S.active = e.target.value; renderAccountSelect(); });
});
$("accountList").addEventListener("click", async (e) => {
  const b = e.target.closest("button"); if (!b) return;
  const a = S.accounts.find((x) => x.id === b.dataset.id);
  if (b.dataset.act === "del") {
    if (!await uiConfirm(`Delete account "${a.label}"?`)) return;
    const r = await api(`/api/accounts/${a.id}`, { method: "DELETE" });
    S.accounts = r.accounts; await refreshAccounts();
  } else if (b.dataset.act === "edit") openAccountForm(a);
  else if (b.dataset.act === "test") {
    b.textContent = "Testing…"; b.disabled = true;
    const r = await api(`/api/accounts/${a.id}/test`, { body: {} });
    b.disabled = false;
    b.innerHTML = r.ok ? `${icon("check")}${r.secs}s` : `${icon("x")}Failed`;
    announce(r.ok ? `${a.label} works, answered in ${r.secs} seconds` : `${a.label} test failed`);
    if (r.ok && r.message.includes("switched")) { uiAlert(`Your model wasn't working, so I switched it: ${r.message}`); await refreshAccounts(); }
    if (!r.ok) uiAlert(r.error);
    setTimeout(() => (b.textContent = "Test"), 4000);
  }
});
function openAccountForm(a) {
  $("accountForm").classList.remove("hidden");
  $("accProvider").innerHTML = Object.entries(S.providers).map(([k, v]) => `<option value="${k}">${esc(v)}</option>`).join("");
  $("accId").value = a?.id || "";
  $("accProvider").value = a?.provider || "anthropic";
  $("accProvider").disabled = !!a;
  $("accLabel").value = a?.label || "";
  $("accKey").value = "";
  $("accBase").value = a?.base_url || "";
  $("accModel").value = a?.model || "";
  $("accWorking").value = "";
  $("modelOptions").innerHTML = "";
  onProviderChange();
  $("accLabel").focus();
}
function onProviderChange() {
  const p = $("accProvider").value;
  $("accBaseWrap").classList.toggle("hidden", p !== "openai_compatible");
  $("accHint").textContent = KEY_HELP[p] || "";
}
let findSeq = 0, lastTested = "";
async function findWorkingModel(ev) {
  const p = $("accProvider").value, key = $("accKey").value.trim(), id = $("accId").value;
  if (!key && !id && p !== "openai_compatible") { $("accHint").textContent = "Paste an API key first."; return; }
  const sig = `${p}|${key}|${id}|${$("accBase").value}`;
  if (ev === "auto" && sig === lastTested) return;  // paste + change fire for the same key
  lastTested = sig;
  const seq = ++findSeq;
  const b = $("loadModelsBtn"); b.textContent = "Testing models…"; b.disabled = true;
  $("accHint").textContent = "Testing which models work with this key (takes a few seconds)…";
  try {
    const r = await api("/api/models/auto", { body: { provider: p, api_key: key, id: id || null, base_url: $("accBase").value } });
    if (seq !== findSeq) return;
    const ok = new Map(r.results.filter((x) => x.ok).map((x) => [x.model, x.secs]));
    $("modelOptions").innerHTML = r.models.map((m) => `<option value="${esc(m)}" label="${ok.has(m) ? `✓ works · ${ok.get(m)}s` : ""}">`).join("");
    $("accModel").value = r.model;
    $("accWorking").value = JSON.stringify([r.model, ...r.working.filter((m) => m !== r.model)]);
    const failed = r.results.filter((x) => !x.ok).length;
    $("accHint").textContent = `✓ Picked ${r.model} — answered in ${r.secs}s. ${r.working.length - 1} backup model(s) work` +
      (failed ? `; ${failed} unavailable on this key (skipped).` : ".") + " Click Save account.";
  } catch (e) {
    if (seq === findSeq) $("accHint").textContent = `✕ ${e.message}`;
  } finally {
    if (seq === findSeq) { b.textContent = "Find working model"; b.disabled = false; }
  }
}
$("accProvider").addEventListener("change", () => { $("accModel").value = ""; $("accWorking").value = ""; onProviderChange(); if ($("accKey").value.trim()) findWorkingModel("auto"); });
$("accKey").addEventListener("change", () => { if ($("accKey").value.trim().length > 10) findWorkingModel("auto"); });
$("accKey").addEventListener("paste", () => setTimeout(() => { if ($("accKey").value.trim().length > 10) findWorkingModel("auto"); }, 50));
$("accBase").addEventListener("change", () => { if ($("accProvider").value === "openai_compatible") findWorkingModel("auto"); });
$("addAccountBtn").addEventListener("click", () => openAccountForm(null));
$("accCancel").addEventListener("click", () => $("accountForm").classList.add("hidden"));
$("loadModelsBtn").addEventListener("click", () => findWorkingModel("button"));
$("accountForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const btn = e.submitter; if (btn) { btn.disabled = true; btn.textContent = "Saving…"; }
  try {
    const body = {
      id: $("accId").value || null, provider: $("accProvider").value, label: $("accLabel").value,
      api_key: $("accKey").value, base_url: $("accBase").value, model: $("accModel").value,
    };
    if ($("accWorking").value) body.working = JSON.parse($("accWorking").value);
    if (!body.model) $("accHint").textContent = "Finding a working model…";
    const r = await api("/api/accounts", { body });
    await refreshAccounts();
    if (r.warning) { $("accHint").textContent = `Saved, but no model works yet: ${r.warning}`; return; }
    $("accountForm").classList.add("hidden");
    if (!S.active || S.accounts.length === 1) { S.active = r.account.id; renderAccountSelect(); }
  } catch (err) { $("accHint").textContent = err.message; }
  finally { if (btn) { btn.disabled = false; btn.textContent = "Save account"; } }
});

/* ---------------- settings ---------------- */
const FIELDS = {
  profile: ["setProfile", "value"], vocabulary: ["setVocab", "value"],
  style_interview: ["setStyleInterview", "value"], style_casual: ["setStyleCasual", "value"],
  capture_system: ["setSystem", "checked"], capture_mic: ["setMic", "checked"], echo_guard: ["setEcho", "checked"],
  whisper_model: ["setWhisper", "value"], language: ["setLang", "value"],
  hide_from_screen_share: ["setHide", "checked"], hide_taskbar_icon: ["setHideTaskbar", "checked"],
  always_on_top: ["setTop", "checked"],
  partial_while_talking: ["setEarly", "checked"],
  context_minutes: ["setCtx", "value"], memory_results: ["setMem", "value"],
  hotkey_answer: ["setHk1", "value"], hotkey_toggle_window: ["setHk2", "value"],
};
function fillSettings(s) {
  S.settings = s;
  for (const [k, [id, prop]] of Object.entries(FIELDS)) $(id)[prop] = s[k] ?? (prop === "checked" ? false : "");
  $("autoAnswer").checked = !!s.auto_answer;
  $("setHideTaskbar").disabled = !$("setHide").checked;
  showMode(s.mode);
}
$("setHide").addEventListener("change", () => { $("setHideTaskbar").disabled = !$("setHide").checked; });
async function loadDevices() {
  try {
    const devs = await api("/api/devices");
    const cur = S.settings.mic_device_index;
    $("setMicDevice").innerHTML = `<option value="">Windows default</option>` +
      devs.map((d) => `<option value="${d.index}" ${d.index === cur ? "selected" : ""}>${esc(d.name)}</option>`).join("");
  } catch { /* ignore */ }
}
$("saveSettings").addEventListener("click", async () => {
  const body = {};
  for (const [k, [id, prop]] of Object.entries(FIELDS)) body[k] = $(id)[prop];
  body.context_minutes = Number(body.context_minutes) || 6;
  body.memory_results = Number(body.memory_results) || 0;
  const mic = $("setMicDevice").value;
  body.mic_device_index = mic === "" ? null : Number(mic);
  await api("/api/settings", { body });
  S.settings = { ...S.settings, ...body };
  $("saveMsg").textContent = S.running ? "Saved. Audio/speech changes apply at the next meeting." : "Saved ✓";
  setTimeout(() => ($("saveMsg").textContent = ""), 3000);
});

/* ---------------- memory ---------------- */
async function loadMemory() {
  const [meetings, docs] = await Promise.all([api("/api/meetings"), api("/api/docs")]);
  $("meetingList").innerHTML = meetings.map((m) => `
    <li><button class="list-btn" data-id="${m.id}">
      ${icon("clock")}
      <span class="grow"><span class="title">${esc(m.title)}</span>
        <span class="sub">${m.mode === "interview" ? `<span class="mode-tag">${icon("briefcase")}Interview</span>` : ""}${fmtDate(m.started_at)} · ${m.n} lines${m.summary ? "" : m.ended_at ? " · no summary" : " · in progress"}</span></span>
    </button></li>`).join("") || `<li class="empty-row">No meetings yet. Start one on the Live tab.</li>`;
  $("docList").innerHTML = docs.map((d) => `
    <li>${icon(d.kind === "note" ? "note" : "file")}
      <span class="grow"><span class="title">${esc(d.name)}</span>
        <span class="sub">${d.kind === "note" ? "Note" : "Document"} · ${Math.max(1, Math.round(d.size / 1000))}k characters</span></span>
      <button class="btn btn-sm btn-icon btn-danger" data-doc="${d.id}" aria-label="Remove ${esc(d.name)} from memory">${icon("trash")}</button></li>`).join("");
}
/* ----- meeting detail: view + edit (title, summary, Q&A, transcript lines) ----- */
const editBtns = (kind, id, what) => `<span class="item-actions">
    <button class="btn btn-ghost btn-sm btn-icon" data-act="edit-${kind}" data-rid="${id}" aria-label="Edit ${what}" title="Edit">${icon("pencil")}</button>
    <button class="btn btn-ghost btn-sm btn-icon btn-danger" data-act="del-${kind}" data-rid="${id}" aria-label="Delete ${what}" title="Delete">${icon("trash")}</button>
  </span>`;
const qaHtml = (q) => `<article class="answer qa-item" data-rid="${q.id}">
    <div class="q"><span class="qt grow">${esc(q.question)}</span>${editBtns("qa", q.id, "this question and answer")}</div>
    <div class="a md">${md(q.answer)}</div></article>`;
const uttHtml = (l) => `<div class="edit-row" data-rid="${l.id}">
    <p class="line ${l.speaker}">${lineHtml(l)}</p>${editBtns("utt", l.id, "this transcript line")}</div>`;

function renderMeeting(m) {
  S.meeting = m;
  $("mdTitle").textContent = m.title;
  $("mdMeta").textContent = `${fmtDate(m.started_at)}${m.ended_at ? " – " + fmtTime(m.ended_at) : ""}${m.account_label ? " · " + m.account_label : ""}`;
  $("mdSummary").innerHTML = m.summary ? md(m.summary) : `<p class="muted">No summary yet. Click Re-summarize, or write one with the edit button.</p>`;
  $("mdQaCount").textContent = `(${m.qa.length})`;
  $("mdTxCount").textContent = `(${m.transcript.length} lines)`;
  $("mdQa").innerHTML = m.qa.map(qaHtml).join("") || `<p class="hint">None</p>`;
  $("mdTranscript").innerHTML = m.transcript.map(uttHtml).join("") || `<p class="hint">No transcript lines.</p>`;
}
async function openMeeting(id) {
  const m = await api(`/api/meetings/${id}`);
  closeMeetingEdit();
  renderMeeting(m);
  $("meetingDetail").classList.remove("hidden");
  const reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;
  $("meetingDetail").scrollIntoView({ behavior: reduce ? "auto" : "smooth" });
  $("mdTitle").focus({ preventScroll: true });
}
$("meetingList").addEventListener("click", async (e) => {
  const li = e.target.closest("[data-id]"); if (!li) return;
  S.lastMeetingBtn = li;
  try { await openMeeting(li.dataset.id); } catch (err) { uiAlert(err.message); }
});
$("mdClose").addEventListener("click", () => {
  closeMeetingEdit();
  $("meetingDetail").classList.add("hidden");
  S.lastMeetingBtn?.focus();  // return focus to the meeting that was opened
});

// title + summary
function closeMeetingEdit() {
  $("mdEditForm").classList.add("hidden");
  $("mdSummary").classList.remove("hidden");
  $("mdEdit").setAttribute("aria-expanded", "false");
}
$("mdEdit").addEventListener("click", () => {
  if (!$("mdEditForm").classList.contains("hidden")) return closeMeetingEdit();
  $("mdEditTitle").value = S.meeting.title || "";
  $("mdEditSummary").value = S.meeting.summary || "";
  $("mdEditForm").classList.remove("hidden");
  $("mdSummary").classList.add("hidden");
  $("mdEdit").setAttribute("aria-expanded", "true");
  $("mdEditTitle").focus();
});
$("mdEditCancel").addEventListener("click", () => { closeMeetingEdit(); $("mdEdit").focus(); });
$("mdEditForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const title = $("mdEditTitle").value.trim(); if (!title) return $("mdEditTitle").focus();
  try {
    const m = await api(`/api/meetings/${S.meeting.id}`, { method: "PATCH", body: { title, summary: $("mdEditSummary").value } });
    closeMeetingEdit(); renderMeeting(m); loadMemory();
    announce("Meeting updated"); $("mdEdit").focus();
  } catch (err) { uiAlert(err.message); }
});

// Q&A and transcript lines: inline edit / delete
function editorFor(kind, item) {
  const box = document.createElement("form");
  box.className = "inline-edit stack";
  if (kind === "qa") {
    box.innerHTML = `<label>Question <input name="question" value="${esc(item.question)}"></label>
      <label>Answer <textarea name="answer" rows="5">${esc(item.answer)}</textarea></label>`;
  } else {
    box.innerHTML = `<label><span>${item.speaker === "me" ? "Me" : "Them"} · ${fmtTime(item.t)}</span>
      <textarea name="text" rows="${Math.min(6, Math.ceil(item.text.length / 48) + 1)}">${esc(item.text)}</textarea></label>`;
  }
  box.insertAdjacentHTML("beforeend", `<div class="row">
    <button type="submit" class="btn btn-primary btn-sm">${icon("check")}Save</button>
    <button type="button" class="btn btn-ghost btn-sm" data-act="cancel">Cancel</button>
    <span class="hint-inline">${kind === "utt" ? "Enter to save · Esc to cancel" : "Esc to cancel"}</span></div>`);
  return box;
}
function findItem(kind, id) {
  return (kind === "qa" ? S.meeting.qa : S.meeting.transcript).find((x) => String(x.id) === String(id));
}
async function onItemAction(e) {
  const b = e.target.closest("button[data-act]"); if (!b || !S.meeting) return;
  const [act, kind] = b.dataset.act.split("-");
  if (!["edit", "del"].includes(act)) return;
  const id = b.dataset.rid, item = findItem(kind, id); if (!item) return;
  const el = b.closest("[data-rid]:not(button)");
  const path = kind === "qa" ? `/api/qa/${id}` : `/api/utterances/${id}`;
  if (act === "del") {
    if (!await uiConfirm(kind === "qa" ? "Delete this question and answer?" : "Delete this transcript line?")) return;
    try { await api(path, { method: "DELETE" }); } catch (err) { return uiAlert(err.message); }
    const list = kind === "qa" ? S.meeting.qa : S.meeting.transcript;
    list.splice(list.indexOf(item), 1);
    renderMeeting(S.meeting); loadMemory(); announce("Deleted");
    return;
  }
  // edit: swap the item for a small form
  const form = editorFor(kind, item);
  el.replaceWith(form);
  const first = form.querySelector("input, textarea"); first.focus(); first.setSelectionRange?.(first.value.length, first.value.length);
  const restore = () => { renderMeeting(S.meeting); };
  form.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape") { ev.preventDefault(); restore(); }
    if (kind === "utt" && ev.key === "Enter" && !ev.shiftKey) { ev.preventDefault(); form.requestSubmit(); }
  });
  form.querySelector('[data-act="cancel"]').addEventListener("click", restore);
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const body = Object.fromEntries(new FormData(form));
    if (kind === "utt" && !body.text.trim()) return uiAlert("A line can't be empty. Use delete instead.");
    try { await api(path, { method: "PATCH", body }); } catch (err) { return uiAlert(err.message); }
    Object.assign(item, Object.fromEntries(Object.entries(body).map(([k, v]) => [k, v.trim()])));
    renderMeeting(S.meeting); announce("Saved");
  });
}
$("mdQa").addEventListener("click", onItemAction);
$("mdTranscript").addEventListener("click", onItemAction);
$("mdResummarize").addEventListener("click", async () => {
  await api(`/api/meetings/${S.meeting.id}/resummarize`, { body: {} });
  $("mdSummary").innerHTML = `<p class="muted">Summarizing… reopen this meeting in a moment.</p>`;
});
$("mdDelete").addEventListener("click", async () => {
  if (!await uiConfirm("Delete this meeting and forget it?")) return;
  try { await api(`/api/meetings/${S.meeting.id}`, { method: "DELETE" }); } catch (e) { return uiAlert(e.message); }
  $("meetingDetail").classList.add("hidden"); loadMemory();
});
$("docList").addEventListener("click", async (e) => {
  const b = e.target.closest("button[data-doc]"); if (!b) return;
  if (!await uiConfirm("Remove this from memory?")) return;
  await api(`/api/docs/${b.dataset.doc}`, { method: "DELETE" }); loadMemory();
});
$("docFile").addEventListener("change", async (e) => {
  for (const f of e.target.files) {
    const b64 = await new Promise((res) => { const r = new FileReader(); r.onload = () => res(String(r.result).split(",")[1]); r.readAsDataURL(f); });
    try { await api("/api/docs", { body: { name: f.name, data_b64: b64 } }); } catch (err) { uiAlert(`${f.name}: ${err.message}`); }
  }
  e.target.value = ""; loadMemory();
});
$("addNoteBtn").addEventListener("click", () => {
  const open = $("noteForm").classList.toggle("hidden") === false;
  $("addNoteBtn").setAttribute("aria-expanded", String(open));
  if (open) $("noteName").focus();
});
// the upload "button" is a <label>; make it keyboard-operable like a real button
$("uploadLabel").addEventListener("keydown", (e) => {
  if (e.key === "Enter" || e.key === " ") { e.preventDefault(); $("docFile").click(); }
});
$("saveNoteBtn").addEventListener("click", async () => {
  const content = $("noteText").value.trim(); if (!content) return;
  await api("/api/docs", { body: { name: $("noteName").value || "Note", content } });
  $("noteName").value = ""; $("noteText").value = ""; $("noteForm").classList.add("hidden");
  $("addNoteBtn").setAttribute("aria-expanded", "false");
  announce("Note saved to memory");
  loadMemory();
});

/* ---------------- reset program (two confirmations: "yes" + random 4-digit code) ---------------- */
function resetStep(n) {
  [0, 1, 2].forEach((i) => $(`resetStep${i}`).classList.toggle("hidden", i !== n));
}
$("resetBtn").addEventListener("click", () => {
  if (S.running) return uiAlert("Stop the meeting first, then reset.");
  resetStep(1); $("resetYes1").focus();
});
$("resetYes1").addEventListener("click", async () => {
  try {
    const { code } = await api("/api/reset/code", { body: {} });
    $("resetCode").textContent = code;
    $("resetInput").value = ""; $("resetMsg").textContent = ""; $("resetYes2").disabled = true;
    resetStep(2); $("resetInput").focus();
  } catch (err) { uiAlert(err.message); resetStep(0); }
});
$("resetInput").addEventListener("input", () => {
  $("resetInput").value = $("resetInput").value.replace(/\D/g, "").slice(0, 4);
  $("resetYes2").disabled = $("resetInput").value !== $("resetCode").textContent;
});
document.querySelectorAll(".reset-cancel").forEach((b) => b.addEventListener("click", () => {
  resetStep(0); $("resetBtn").focus(); announce("Reset cancelled. Nothing was deleted.");
}));
$("resetStep2").addEventListener("submit", async (e) => {
  e.preventDefault();
  if ($("resetInput").value !== $("resetCode").textContent) return;
  $("resetYes2").disabled = true; $("resetYes2").textContent = "Resetting…";
  try {
    await api("/api/reset", { body: { code: $("resetInput").value } });
    location.hash = ""; location.reload();
  } catch (err) {
    $("resetMsg").textContent = err.message; $("resetYes2").textContent = "Yes, reset everything";
  }
});

/* ---------------- boot ---------------- */
(async () => {
  const st = await api("/api/state");
  S.accounts = st.accounts; S.active = st.active_account; S.providers = st.providers;
  renderAccountSelect(); fillSettings(st.settings);
  connect();
  const startTab = !st.accounts.length ? "settings" : location.hash.slice(1);
  const t = document.querySelector(`.tab[data-tab="${startTab}"]`);
  if (t) selectTab(t);
  if (location.hash === "#addaccount") openAccountForm(null);
})();
