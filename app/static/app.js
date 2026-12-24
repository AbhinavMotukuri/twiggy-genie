// Twiggy Genie web app: plain JS, no build step.
const CITIES = ["Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune"];
const LIFECYCLE = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"];
const $ = (id) => document.getElementById(id);
const state = {
  token: localStorage.getItem("twiggy_token"),
  conversationId: localStorage.getItem("twiggy_conv"),
  profile: null, busy: false, speak: false, streams: {},
};

// ---------------------------------------------------------------- API
async function api(path, opts = {}) {
  const res = await fetch(path, {
    ...opts,
    headers: { "Content-Type": "application/json", ...(state.token ? { Authorization: `Bearer ${state.token}` } : {}), ...(opts.headers || {}) },
  });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body.message || body.detail || `HTTP ${res.status}`);
  return body;
}
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const rupees = (n) => `₹${Number(n || 0).toLocaleString("en-IN")}`;

// ---------------------------------------------------------------- auth
let mode = "login";
function setMode(m) {
  mode = m;
  $("tab-login").classList.toggle("active", m === "login");
  $("tab-signup").classList.toggle("active", m === "signup");
  $("signup-fields").classList.toggle("hidden", m === "login");
  $("auth-submit").textContent = m === "login" ? "Log in" : "Create account";
}
$("tab-login").onclick = () => setMode("login");
$("tab-signup").onclick = () => setMode("signup");
for (const sel of ["su-city", "p-city"]) $(sel).innerHTML = CITIES.map((c) => `<option>${c}</option>`).join("");

$("auth-form").onsubmit = async (e) => {
  e.preventDefault();
  $("auth-error").textContent = "";
  try {
    const payload = { email: $("email").value, password: $("password").value };
    if (mode === "signup") Object.assign(payload, {
      name: $("su-name").value, address: $("su-address").value, city: $("su-city").value, diet: $("su-diet").value,
      allergens: $("su-allergens").value.split(",").map((s) => s.trim()).filter(Boolean), budget: Number($("su-budget").value || 500),
    });
    const out = await api(`/api/auth/${mode}`, { method: "POST", body: JSON.stringify(payload) });
    state.token = out.token; localStorage.setItem("twiggy_token", out.token);
    await boot();
  } catch (err) { $("auth-error").textContent = err.message; }
};
$("btn-logout").onclick = () => { localStorage.clear(); location.reload(); };
$("btn-new").onclick = () => {
  state.conversationId = null; localStorage.removeItem("twiggy_conv");
  $("messages").innerHTML = ""; addMsg("assistant", "New chat. What are you craving?");
};

// ---------------------------------------------------------------- profile
function renderProfileSummary() {
  const p = state.profile;
  $("profile-summary").innerHTML = `${esc(p.name || p.email)} · ${esc(p.city)} · <b>${esc(p.diet)}</b> · allergens: ${esc(p.allergens.join(", ") || "none")} · budget ${rupees(p.budget)}`;
}
$("btn-profile").onclick = () => {
  const p = state.profile;
  $("p-name").value = p.name; $("p-address").value = p.address; $("p-city").value = p.city; $("p-diet").value = p.diet;
  $("p-allergens").value = p.allergens.join(", "); $("p-budget").value = p.budget; $("p-token").textContent = state.token;
  $("profile-dialog").showModal();
};
$("p-save").onclick = async (e) => {
  e.preventDefault();
  state.profile = await api("/api/me", { method: "PUT", body: JSON.stringify({
    name: $("p-name").value, address: $("p-address").value, city: $("p-city").value, diet: $("p-diet").value,
    allergens: $("p-allergens").value.split(",").map((s) => s.trim()).filter(Boolean), budget: Number($("p-budget").value),
  }) });
  renderProfileSummary(); $("profile-dialog").close();
};

// ---------------------------------------------------------------- cart & orders panels
function renderCart(cart) {
  const el = $("cart");
  if (!cart || !cart.items.length) { el.innerHTML = '<p class="muted">Empty</p>'; return; }
  el.innerHTML = `<div class="muted small">${esc(cart.restaurant_name)} · ETA ~${cart.eta_minutes} min</div>` +
    cart.items.map((l) => `<div class="cart-line"><span>${l.quantity} × ${esc(l.name)}${l.added_by ? `<br><small class="muted">added by ${esc(l.added_by)}</small>` : ""}</span><span>${rupees(l.line_total)}</span></div>`).join("") +
    (cart.delivery_fee ? `<div class="cart-line small muted"><span>Delivery</span><span>${rupees(cart.delivery_fee)}</span></div>` : "") +
    `<div class="cart-line cart-total"><span>Total</span><span>${rupees(cart.total)}</span></div>` +
    (cart.over_budget ? `<span class="badge warn">Over your ${rupees(cart.budget)} budget</span>` : "") +
    `<div style="margin-top:8px"><button class="ghost small" id="btn-group">👥 Invite friends to add</button><div id="group-link" class="small"></div></div>`;
  $("btn-group").onclick = createGroup;
  el.classList.remove("flash"); void el.offsetWidth; el.classList.add("flash");
}
async function refreshCart() { try { renderCart(await api("/api/cart")); } catch {} }
// Bonus: group order link. Friends add dishes from the same restaurant; the cart panel refreshes.
async function createGroup() {
  try {
    const g = await api("/api/group", { method: "POST" });
    const url = `${location.origin}${g.path}`;
    try { await navigator.clipboard.writeText(url); } catch {}
    addMsg("assistant", `👥 Group order link for ${g.restaurant_name} (copied): ${url}\nFriends can add dishes there; you'll see them here and you place the order.`);
    if (!state.groupPoll) state.groupPoll = setInterval(() => { if (!state.busy) refreshCart(); }, 5000);
  } catch (e) { alert(e.message); }
}

function orderHtml(o) {
  const idx = LIFECYCLE.indexOf(o.status);
  const steps = LIFECYCLE.map((_, i) => `<span class="${o.status !== "CANCELLED" && i <= idx ? "done" : ""}"></span>`).join("");
  return `<div class="order" id="order-${o.order_id}"><b>${esc(o.restaurant_name)}</b> · ${rupees(o.total)}
    <div class="steps">${steps}</div><span class="badge">${o.status.replaceAll("_", " ")}</span>
    ${o.can_cancel ? `<button class="ghost small" onclick="cancelOrder('${o.order_id}')">Cancel</button>` : ""}</div>`;
}
async function refreshOrders() {
  try {
    const { orders } = await api("/api/orders");
    $("orders").innerHTML = orders.length ? orders.map(orderHtml).join("") : '<p class="muted">No orders yet</p>';
    orders.filter((o) => !["DELIVERED", "CANCELLED"].includes(o.status)).forEach((o) => trackLive(o.order_id));
  } catch {}
}
window.cancelOrder = async (id) => {
  try { await api(`/api/orders/${id}/cancel`, { method: "POST" }); } catch (e) { alert(e.message); }
  refreshOrders();
};
// G3: live tracking via Server-Sent Events
function trackLive(orderId) {
  if (state.streams[orderId]) return;
  const es = new EventSource(`/api/orders/${orderId}/stream?token=${encodeURIComponent(state.token)}`);
  state.streams[orderId] = es;
  let last = null;
  es.onmessage = (ev) => {
    const o = JSON.parse(ev.data);
    const el = $(`order-${orderId}`);
    if (el) el.outerHTML = orderHtml(o); else refreshOrders();
    if (last && o.status !== last) addMsg("assistant", `📦 Order update: ${o.status.replaceAll("_", " ").toLowerCase()}`);
    last = o.status;
    if (["DELIVERED", "CANCELLED"].includes(o.status)) { es.close(); delete state.streams[orderId]; }
  };
  es.onerror = () => { es.close(); delete state.streams[orderId]; };
}

// ---------------------------------------------------------------- chat rendering
function addMsg(role, text) {
  const div = document.createElement("div");
  div.className = `msg ${role}`; div.textContent = text;
  $("messages").appendChild(div); scrollDown(); return div;
}
function scrollDown() { const m = $("messages"); m.scrollTop = m.scrollHeight; }
function toolSummary(name, args) {
  const a = Object.entries(args || {}).filter(([, v]) => v !== null && v !== "" && v !== false).map(([k, v]) => `${k}=${typeof v === "string" ? v : JSON.stringify(v)}`).join(", ");
  return `${name}(${a})`;
}
function addPreviewCard(p) {
  const div = document.createElement("div");
  div.className = "preview-card";
  div.innerHTML = `<h4>Confirm your order</h4>
    <div class="muted small">${esc(p.cart.restaurant_name)} · ETA ~${p.cart.eta_minutes} min</div>
    ${p.cart.items.map((l) => `<div class="cart-line"><span>${l.quantity} × ${esc(l.name)}</span><span>${rupees(l.line_total)}</span></div>`).join("")}
    <div class="cart-line cart-total"><span>Total</span><span>${rupees(p.cart.total)}</span></div>
    ${p.warnings.map((w) => `<div class="warn">⚠️ ${esc(w)}</div>`).join("")}
    <div class="row"><button class="primary">Yes, place order</button><button class="ghost">Change something</button></div>`;
  const [yes, change] = div.querySelectorAll("button");
  yes.onclick = () => send("yes");
  change.onclick = () => $("input").focus();
  $("messages").appendChild(div); scrollDown();
}

// ---------------------------------------------------------------- send + stream
async function send(text) {
  if (state.busy || !text.trim()) return;
  state.busy = true; $("send").disabled = true; $("suggestions").classList.add("hidden");
  addMsg("user", text); $("input").value = "";
  let bubble = null, trace = null, replyText = "";
  const traceEls = {};
  try {
    const res = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${state.token}` },
      body: JSON.stringify({ message: text, conversation_id: state.conversationId }),
    });
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || `HTTP ${res.status}`);
    const reader = res.body.getReader(); const dec = new TextDecoder(); let buf = "";
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let i;
      while ((i = buf.indexOf("\n\n")) >= 0) {
        const line = buf.slice(0, i).trim(); buf = buf.slice(i + 2);
        if (!line.startsWith("data:")) continue;
        const ev = JSON.parse(line.slice(5));
        if (ev.type === "conversation") { state.conversationId = ev.id; localStorage.setItem("twiggy_conv", ev.id); }
        else if (ev.type === "token") {
          if (!bubble) { bubble = addMsg("assistant", ""); trace = null; }
          replyText += ev.text; bubble.textContent += ev.text; scrollDown();
        } else if (ev.type === "tool_call") {
          bubble = null;
          if (!trace) { trace = document.createElement("div"); trace.className = "trace"; $("messages").appendChild(trace); }
          const d = document.createElement("details"); d.className = "tool";
          d.innerHTML = `<summary>${esc(toolSummary(ev.name, ev.args))} <span class="muted">…</span></summary>`;
          trace.appendChild(d); traceEls[ev.id] = d; scrollDown();
        } else if (ev.type === "tool_result") {
          const d = traceEls[ev.id]; if (!d) continue;
          d.classList.toggle("fail", !ev.ok);
          d.querySelector("summary .muted").textContent = ev.ok ? "✓" : `✗ ${ev.result?.message || ev.result?.error || ""}`.slice(0, 120);
          d.insertAdjacentHTML("beforeend", `<pre>${esc(typeof ev.result === "string" ? ev.result : JSON.stringify(ev.result, null, 2))}</pre>`);
        } else if (ev.type === "cart") renderCart(ev.cart);
        else if (ev.type === "preview") { addPreviewCard(ev.preview); bubble = null; trace = null; }
        else if (ev.type === "order") { refreshCart(); refreshOrders(); if (ev.order?.order_id) trackLive(ev.order.order_id); }
        else if (ev.type === "discard") { if (bubble) { bubble.remove(); bubble = null; } replyText = ""; }
        else if (ev.type === "error") addMsg("error", `Error: ${ev.message}`);
      }
    }
  } catch (err) { addMsg("error", `Error: ${err.message}`); }
  renderMarkdown();
  if (state.speak && replyText && "speechSynthesis" in window) {
    const u = new SpeechSynthesisUtterance(replyText.replace(/[*_#`]/g, "")); u.lang = "en-IN"; speechSynthesis.speak(u);
  }
  state.busy = false; $("send").disabled = false; $("input").focus();
}
// Light, safe markdown for Genie's replies: text is escaped first, then **bold** and `code`.
function renderMarkdown() {
  document.querySelectorAll(".msg.assistant:not([data-md])").forEach((el) => {
    el.dataset.md = "1";
    if (el.classList.contains("intro")) return;
    el.innerHTML = esc(el.textContent)
      .replace(/\*\*(.+?)\*\*/g, "<b>$1</b>")
      .replace(/`([^`]+)`/g, "<code>$1</code>")
      .replace(/^\s*[-*] /gm, "• ");
  });
}
$("composer").onsubmit = (e) => { e.preventDefault(); send($("input").value); };
$("suggestions").onclick = (e) => { if (e.target.tagName === "BUTTON") send(e.target.textContent); };

// ---------------------------------------------------------------- voice (bonus)
const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
if (!SR) $("btn-mic").classList.add("hidden");
$("btn-mic").onclick = () => {
  const rec = new SR(); rec.lang = "en-IN"; rec.interimResults = false;
  $("btn-mic").classList.add("on");
  rec.onresult = (e) => send(e.results[0][0].transcript);
  rec.onend = () => $("btn-mic").classList.remove("on");
  rec.start();
};
$("btn-voice").onclick = () => { state.speak = !state.speak; $("btn-voice").classList.toggle("on", state.speak); $("btn-voice").textContent = state.speak ? "🔊" : "🔈"; };

// ---------------------------------------------------------------- time-of-day suggestions (bonus)
function setSuggestions() {
  const h = new Date().getHours();
  const ideas = h >= 6 && h < 11 ? ["A quick South Indian breakfast", "Idli or dosa under ₹200", "My usual"]
    : h >= 11 && h < 16 ? ["A light lunch under ₹300", "Something spicy under ₹300 in 30 minutes", "My usual"]
    : h >= 16 && h < 19 ? ["A street-food snack", "Something sweet under ₹150", "My usual"]
    : h >= 19 && h < 23 ? ["Dinner for two under ₹800", "Kuch spicy chahiye, 30 min mein", "My usual"]
    : ["Late-night biryani", "Dessert under ₹200", "My usual"];
  $("suggestions").innerHTML = ideas.map((t) => `<button>${t}</button>`).join("");
}

// ---------------------------------------------------------------- boot
async function boot() {
  if (!state.token) { $("auth").classList.remove("hidden"); return; }
  try { state.profile = await api("/api/me"); }
  catch { localStorage.removeItem("twiggy_token"); state.token = null; $("auth").classList.remove("hidden"); return; }
  $("auth").classList.add("hidden"); $("app").classList.remove("hidden");
  renderProfileSummary(); setSuggestions(); refreshCart(); refreshOrders(); $("input").focus();
}
boot();
