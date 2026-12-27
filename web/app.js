// Twiggy Genie web client: auth, streaming chat with tool trace, live cart, live order
// tracking (SSE), profile, voice in/out (Web Speech API) and time-of-day suggestions.
const $ = (s) => document.querySelector(s);
const state = { token: localStorage.getItem("tg_token"), sessionId: null, cfg: null, tracking: new Set() };

const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const md = (s) => esc(s).replace(/\*\*(.+?)\*\*/g, "<b>$1</b>");

async function api(path, opts = {}) {
  const headers = { "Content-Type": "application/json", ...(opts.headers || {}) };
  if (state.token) headers.Authorization = `Bearer ${state.token}`;
  const res = await fetch(path, { ...opts, headers });
  const body = await res.json().catch(() => ({}));
  if (res.status === 401) { logout(); throw new Error("Please log in again"); }
  if (!res.ok) throw new Error(body.message || body.detail || res.statusText);
  return body;
}

// Reads an SSE response body (works with POST + Authorization header, unlike EventSource).
async function* sse(path, opts) {
  const res = await fetch(path, { ...opts, headers: { "Content-Type": "application/json", Authorization: `Bearer ${state.token}` } });
  if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || res.statusText);
  const reader = res.body.getReader(); const dec = new TextDecoder(); let buf = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += dec.decode(value, { stream: true });
    let i;
    while ((i = buf.indexOf("\n\n")) >= 0) {
      const chunk = buf.slice(0, i); buf = buf.slice(i + 2);
      const line = chunk.split("\n").find((l) => l.startsWith("data: "));
      if (line) yield JSON.parse(line.slice(6));
    }
  }
}

// ---------- auth ----------
function fillSelectors() {
  for (const id of ["#citySel", "#citySel2"]) $(id).innerHTML = state.cfg.cities.map((c) => `<option>${c}</option>`).join("");
  for (const id of ["#allergenBoxes", "#allergenBoxes2"]) {
    $(id).insertAdjacentHTML("beforeend", state.cfg.allergens.map((a) =>
      `<label><input type="checkbox" name="allergens" value="${a}"> ${a.replace("_", " ")}</label>`).join(""));
  }
}
function formProfile(form) {
  const fd = new FormData(form);
  return { city: fd.get("city"), diet: fd.get("diet"), budget: Number(fd.get("budget") || 500),
    address: fd.get("address") || "", allergens: fd.getAll("allergens") };
}
document.querySelectorAll(".tab").forEach((t) => t.onclick = () => {
  document.querySelectorAll(".tab").forEach((x) => x.classList.toggle("active", x === t));
  $("#signupForm").classList.toggle("hidden", t.dataset.tab !== "signup");
  $("#loginForm").classList.toggle("hidden", t.dataset.tab !== "login");
});
$("#signupForm").onsubmit = async (e) => {
  e.preventDefault(); $("#authError").textContent = "";
  const fd = new FormData(e.target);
  try {
    const r = await api("/api/auth/signup", { method: "POST", body: JSON.stringify({
      ...formProfile(e.target), email: fd.get("email"), password: fd.get("password"), name: fd.get("name") || "" }) });
    login(r.token);
  } catch (err) { $("#authError").textContent = err.message; }
};
$("#loginForm").onsubmit = async (e) => {
  e.preventDefault(); $("#authError").textContent = "";
  const fd = new FormData(e.target);
  try {
    const r = await api("/api/auth/login", { method: "POST", body: JSON.stringify({ email: fd.get("email"), password: fd.get("password") }) });
    login(r.token);
  } catch (err) { $("#authError").textContent = err.message; }
};
function login(token) { state.token = token; localStorage.setItem("tg_token", token); boot(); }
function logout() {
  if (state.token) fetch("/api/auth/logout", { method: "POST", headers: { Authorization: `Bearer ${state.token}` } });
  state.token = null; state.sessionId = null; localStorage.removeItem("tg_token");
  $("#app").classList.add("hidden"); $("#auth").classList.remove("hidden"); $("#who").textContent = "";
}
$("#logoutBtn").onclick = logout;

// ---------- profile ----------
async function loadProfile() {
  const p = await api("/api/me");
  const f = $("#profileForm");
  f.city.value = p.city; f.diet.value = p.diet; f.budget.value = p.budget; f.address.value = p.address;
  f.querySelectorAll("input[name=allergens]").forEach((c) => c.checked = p.allergens.includes(c.value));
  $("#who").textContent = `${p.city} · ${p.diet} · ₹${p.budget}` + (p.allergens.length ? ` · no ${p.allergens.join(", ")}` : "");
  return p;
}
$("#profileForm").onsubmit = async (e) => {
  e.preventDefault();
  await api("/api/me", { method: "PUT", body: JSON.stringify(formProfile(e.target)) });
  await loadProfile(); addMsg("notice", "Profile saved. Genie will use it from your next message.");
};

// ---------- chat ----------
function addMsg(kind, text) {
  const el = document.createElement("div");
  el.className = `msg ${kind}`; el.innerHTML = kind === "genie" ? md(text) : esc(text);
  $("#messages").appendChild(el); el.scrollIntoView({ block: "end" }); return el;
}
function addTrace(ev) {
  const el = document.createElement("div");
  el.className = "trace" + ($("#traceToggle").checked ? "" : " hidden-trace");
  el.innerHTML = `<details><summary>🛠 <span class="name">${esc(ev.name)}</span> <span class="pending">…</span></summary>` +
    `<pre>${esc(JSON.stringify(ev.args, null, 1))}</pre></details>`;
  $("#messages").appendChild(el); el.scrollIntoView({ block: "end" }); return el;
}
$("#traceToggle").onchange = (e) => document.querySelectorAll(".trace").forEach((t) => t.classList.toggle("hidden-trace", !e.target.checked));

let busy = false;
async function send(text) {
  if (busy || !text.trim()) return;
  busy = true; $("#composer button[type=submit]").disabled = true;
  addMsg("user", text); $("#chips").innerHTML = "";
  let bubble = null, reply = "", lastTrace = null;
  try {
    for await (const ev of sse("/api/chat", { method: "POST", body: JSON.stringify({ message: text, session_id: state.sessionId }) })) {
      if (ev.type === "tool_call") lastTrace = addTrace(ev);
      else if (ev.type === "tool_result" && lastTrace) {
        const s = lastTrace.querySelector(".pending");
        s.className = ev.ok ? "ok" : "bad"; s.textContent = (ev.ok ? "✓ " : (ev.blocked ? "⛔ " : "✗ ")) + ev.summary;
      } else if (ev.type === "text") {
        if (!bubble) bubble = addMsg("genie", "");
        reply += ev.delta; bubble.innerHTML = md(reply); bubble.scrollIntoView({ block: "end" });
      } else if (ev.type === "cart") renderCart(ev.cart);
      else if (ev.type === "order") track(ev.order_id);
      else if (ev.type === "notice") addMsg("notice", ev.text);
      else if (ev.type === "done") { state.sessionId = ev.session_id; $("#modePill").textContent = ev.mode === "llm" ? `LLM · ${state.cfg.model}` : "offline planner"; }
    }
    if (reply && $("#speakToggle").checked) speak(reply);
    suggestAfter(reply);
  } catch (err) { addMsg("notice", `Error: ${err.message}`); }
  finally { busy = false; $("#composer button[type=submit]").disabled = false; }
}
$("#composer").onsubmit = (e) => { e.preventDefault(); const v = $("#input").value; $("#input").value = ""; send(v); };

// ---------- cart + orders ----------
function renderCart(c) {
  const el = $("#cart");
  if (!c || !c.items || !c.items.length) { el.className = "cart muted"; el.textContent = "Empty"; return; }
  el.className = "cart";
  el.innerHTML = `<div class="rest">${esc(c.restaurant.name)}</div>` + c.items.map((i) =>
    `<div class="line"><span><span class="${i.veg_type}">●</span> ${i.qty}× ${esc(i.name)}</span><span>₹${i.line_total}</span></div>`).join("") +
    `<div class="tot"><span>Total</span><span>₹${c.total}</span></div>` +
    (c.eta_minutes ? `<div class="muted">ETA ~${c.eta_minutes} min</div>` : "") +
    (c.warnings || []).map((w) => `<div class="warn">⚠️ ${esc(w)}</div>`).join("");
}
const STEPS = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"];
function renderOrder(o) {
  let el = document.getElementById(`o-${o.order_id}`);
  if (!el) {
    if ($("#orders").classList.contains("muted")) { $("#orders").classList.remove("muted"); $("#orders").innerHTML = ""; }
    el = document.createElement("div"); el.className = "order"; el.id = `o-${o.order_id}`;
    $("#orders").prepend(el);
  }
  const idx = STEPS.indexOf(o.status);
  el.innerHTML = `<div><b>${esc(o.order_id)}</b> · ${esc(o.restaurant.name)} · ₹${o.total}</div>` +
    `<div class="status">${o.status.replaceAll("_", " ")}</div>` +
    `<div class="steps">${STEPS.map((_, i) => `<div class="step ${i <= idx ? "done" : ""}"></div>`).join("")}</div>` +
    (o.can_cancel ? `<button class="ghost" data-cancel="${o.order_id}">Cancel</button>` : "");
  const b = el.querySelector("[data-cancel]");
  if (b) b.onclick = () => send(`cancel my order ${o.order_id}`);
}
async function track(orderId) {
  if (state.tracking.has(orderId)) return;
  state.tracking.add(orderId);
  try {
    for await (const ev of sse(`/api/orders/${orderId}/stream`, { method: "GET" })) {
      renderOrder(ev);
      if (ev.status !== "PLACED") addMsg("notice", `🛵 ${ev.order_id}: ${ev.status.replaceAll("_", " ").toLowerCase()}`);
    }
  } catch (e) { /* stream closed */ }
  state.tracking.delete(orderId);
}
async function loadOrders() {
  const h = await api("/api/orders");
  for (const o of h.orders.slice(0, 5).reverse()) {
    const full = await api(`/api/orders/${o.order_id}`); renderOrder(full);
    if (!["DELIVERED", "CANCELLED"].includes(full.status)) track(o.order_id);
  }
  return h;
}

// ---------- suggestions (time of day + usual) ----------
function chips(list) { $("#chips").innerHTML = list.map((c) => `<button class="chip">${esc(c)}</button>`).join("");
  $("#chips").querySelectorAll(".chip").forEach((b) => b.onclick = () => send(b.textContent)); }
function timeSuggestions() {
  const h = new Date().getHours();
  if (h < 11) return ["idli sambar", "masala dosa under 200", "something light"];
  if (h < 16) return ["a light lunch under 300", "paneer biryani", "veg thali"];
  if (h < 19) return ["pav bhaji", "something spicy under 250", "a dessert under 150"];
  return ["dinner under 400", "butter chicken for two", "something quick in 30 minutes"];
}
function suggestAfter(reply) {
  if (/reply \*\*yes\*\*|\(yes\/no\)|once more/i.test(reply)) chips(["yes", "no", "make it two", "swap it for something less spicy"]);
  else chips(timeSuggestions());
}

// ---------- voice ----------
function speak(text) {
  if (!("speechSynthesis" in window)) return;
  const u = new SpeechSynthesisUtterance(text.replace(/\*\*/g, "").replace(/₹/g, "rupees "));
  u.lang = "en-IN"; speechSynthesis.cancel(); speechSynthesis.speak(u);
}
const Rec = window.SpeechRecognition || window.webkitSpeechRecognition;
if (!Rec) $("#micBtn").title = "Voice input needs Chrome or Edge";
$("#micBtn").onclick = () => {
  if (!Rec) { addMsg("notice", "Voice input needs Chrome or Edge."); return; }
  const r = new Rec(); r.lang = "en-IN"; r.interimResults = false;
  $("#micBtn").classList.add("mic-on");
  r.onresult = (e) => { const t = e.results[0][0].transcript; $("#speakToggle").checked = true; send(t); };
  r.onend = () => $("#micBtn").classList.remove("mic-on");
  r.start();
};

// ---------- boot ----------
async function boot() {
  if (!state.cfg) { state.cfg = await (await fetch("/api/config")).json(); fillSelectors(); }
  if (!state.token) return;
  try {
    $("#auth").classList.add("hidden"); $("#app").classList.remove("hidden");
    $("#modePill").textContent = state.cfg.llm_enabled ? `LLM · ${state.cfg.model}` : "offline planner";
    const p = await loadProfile();
    renderCart(await api("/api/cart"));
    const h = await loadOrders();
    const hour = new Date().getHours();
    const greet = hour < 12 ? "Good morning" : hour < 17 ? "Good afternoon" : "Good evening";
    let hello = `${greet}! I'm Genie. Tell me what you feel like eating in ${p.city} — I'll stick to your ${p.diet} diet` +
      (p.allergens.length ? `, avoid ${p.allergens.join(", ")}` : "") + ` and always ask before ordering.`;
    if (h.usual) hello += `\n\nYour usual is from **${h.usual.restaurant_name}** — say “my usual” to reorder.`;
    if (!$("#messages").children.length) addMsg("genie", hello);
    chips(h.usual ? ["my usual", ...timeSuggestions()] : timeSuggestions());
  } catch (e) { logout(); }
}
boot();
