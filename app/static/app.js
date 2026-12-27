/* Twiggy Genie Frontend — Streaming SSE chat, tool trace, live cart, live order tracking SSE, voice I/O */
const ALLERGEN_OPTIONS = ["peanut", "dairy", "gluten", "egg", "shellfish", "soy", "tree_nut"];
const LIFECYCLE = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"];

const state = {
  token: localStorage.getItem("twiggy_token") || "",
  user: null,
  sessionId: localStorage.getItem("twiggy_session") || "",
  cart: null,
  activeOrderId: null,
  orderStream: null,
  ttsEnabled: false,
  sending: false,
  suAllergens: new Set(),
  pfAllergens: new Set(),
};

const $ = (id) => document.getElementById(id);

function escapeHtml(s) {
  return String(s ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function renderMarkdown(md) {
  let html = escapeHtml(md || "");
  html = html.replace(/^&gt; (.*)$/gm, "<blockquote>$1</blockquote>");
  html = html.replace(/\*\*(.*?)\*\*/g, "<strong>$1</strong>");
  html = html.replace(/`([^`]+)`/g, "<code>$1</code>");
  html = html.replace(/^- (.*)$/gm, "<li>$1</li>");
  html = html.replace(/(<li>.*<\/li>\n?)+/g, (m) => `<ul>${m}</ul>`);
  html = html.replace(/\n/g, "<br>");
  html = html.replace(/<\/ul><br>/g, "</ul>");
  html = html.replace(/<\/blockquote><br>/g, "</blockquote>");
  return html;
}

async function api(path, opts = {}) {
  const headers = { "Content-Type": "application/json", ...(opts.headers || {}) };
  if (state.token) headers["Authorization"] = `Bearer ${state.token}`;
  const res = await fetch(path, { ...opts, headers });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const err = new Error(data.error || data.detail || `Request failed (${res.status})`);
    err.data = data;
    err.status = res.status;
    throw err;
  }
  return data;
}

function renderAllergenChips(containerId, selectedSet) {
  const el = $(containerId);
  el.innerHTML = "";
  ALLERGEN_OPTIONS.forEach((alg) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "alg-chip" + (selectedSet.has(alg) ? " selected" : "");
    btn.textContent = alg.replace("_", " ");
    btn.onclick = () => {
      if (selectedSet.has(alg)) selectedSet.delete(alg);
      else selectedSet.add(alg);
      btn.classList.toggle("selected");
    };
    el.appendChild(btn);
  });
}

function showAuth(show) {
  $("authModal").classList.toggle("hidden", !show);
}

async function bootstrap() {
  renderAllergenChips("suAllergens", state.suAllergens);
  try {
    const h = await api("/api/health");
    const rawMode = h.llm_mode || "deterministic_local";
    const [provider, ...modelParts] = rawMode.split(":");
    const modelName = modelParts.join(":");
    const displayMode = modelName && modelName.startsWith(provider) ? modelName : rawMode;
    $("llmModeLabel").textContent =
      rawMode === "deterministic_local"
        ? "Local Agent (add API key for LLM)"
        : `LLM: ${displayMode}`;
  } catch {
    $("llmModeLabel").textContent = "Backend unreachable";
  }

  if (!state.token) {
    showAuth(true);
    return;
  }
  try {
    const me = await api("/api/auth/me");
    onSignedIn(me.user, me.preferences, me.suggestions);
    showAuth(false);
    await refreshCart();
    await loadLatestOrder();
  } catch {
    state.token = "";
    localStorage.removeItem("twiggy_token");
    showAuth(true);
  }
}

function onSignedIn(user, prefs, suggestions) {
  state.user = user;
  $("userNameLabel").textContent = user.name;
  $("cityBadge").textContent = user.city;
  $("userAddressLabel").textContent = user.address;

  const pills = [];
  const dietCls = user.diet === "veg" ? "veg" : user.diet === "jain" ? "jain" : "nonveg";
  pills.push(`<span class="pill ${dietCls}">${escapeHtml(user.diet.toUpperCase())}</span>`);
  pills.push(`<span class="pill">Budget ₹${user.default_budget}</span>`);
  if (user.allergens?.length) {
    user.allergens.forEach((a) => pills.push(`<span class="pill allergen">No ${escapeHtml(a)}</span>`));
  } else {
    pills.push(`<span class="pill safe">No Allergens</span>`);
  }
  $("profilePills").innerHTML = pills.join("");

  if (prefs?.usual_suggestion) {
    $("usualCard").style.display = "block";
    $("usualText").textContent = prefs.usual_suggestion;
    $("usualBtn").onclick = () => sendChatMessage("Order my usual");
  } else {
    $("usualCard").style.display = "none";
  }

  if (suggestions?.suggestions?.length) {
    const welcomeSub = $("welcomeSub");
    const suggestionChips = $("suggestionChips");
    if (welcomeSub && suggestionChips) {
      welcomeSub.textContent = `${suggestions.period} in ${user.city} · Guardrails strictly enforced in code.`;
      suggestionChips.innerHTML = suggestions.suggestions
        .map((s) => `<button class="chip" data-prompt="${escapeHtml(s)}">${escapeHtml(s)}</button>`)
        .join("");
      wireChips();
    }
  }
}

function wireChips() {
  document.querySelectorAll(".chip[data-prompt]").forEach((btn) => {
    btn.onclick = () => {
      const p = btn.getAttribute("data-prompt");
      if (p) sendChatMessage(p);
    };
  });
}

async function refreshCart() {
  if (!state.token) return;
  try {
    const cart = await api("/api/cart");
    renderCart(cart);
  } catch {}
}

function renderCart(cart) {
  state.cart = cart;
  $("cartCountPill").textContent = cart.item_count || 0;
  $("billSubtotal").textContent = `₹${cart.subtotal || 0}`;
  $("billDelivery").textContent = cart.subtotal > 0 && cart.delivery_fee === 0 ? "FREE" : `₹${cart.delivery_fee || 0}`;
  $("billTaxes").textContent = `₹${cart.taxes || 0}`;
  $("billTotal").textContent = `₹${cart.grand_total || 0}`;
  $("billEta").textContent = cart.eta_minutes ? `Estimated delivery: ~${cart.eta_minutes} min` : "ETA: —";
  $("previewBtn").disabled = !cart.items?.length;

  const warn = $("cartWarn");
  if (cart.requires_high_value_confirm) {
    warn.style.display = "block";
    warn.textContent = `⚠️ Total ₹${cart.grand_total} exceeds ₹${cart.high_value_threshold}. Double-confirmation required to place order.`;
  } else if (cart.over_budget) {
    warn.style.display = "block";
    warn.textContent = `Note: Total ₹${cart.grand_total} is above your ₹${cart.default_budget} default budget.`;
  } else {
    warn.style.display = "none";
  }

  const body = $("cartBody");
  if (!cart.items?.length) {
    body.innerHTML = `<div class="cart-empty">Your cart is empty.<br />Ask Genie to find safe dishes for you!</div>`;
    return;
  }
  body.innerHTML = cart.items
    .map(
      (it) => `
      <div class="cart-item">
        <div class="cart-item-top">
          <div>
            <div class="cart-item-name">${escapeHtml(it.name)}</div>
            <div class="cart-item-rest">${escapeHtml(it.restaurant_name)} · ${escapeHtml(it.veg_type)} · 🌶${it.spice_level}/5</div>
          </div>
          <strong>₹${it.line_total}</strong>
        </div>
        <div class="cart-item-bottom">
          <div class="qty-ctrl">
            <button data-qty-dish="${it.dish_id}" data-qty="${it.quantity - 1}">−</button>
            <span>${it.quantity}</span>
            <button data-qty-dish="${it.dish_id}" data-qty="${it.quantity + 1}">+</button>
          </div>
          <span style="font-size:11px; color:var(--text-dim);">₹${it.unit_price} each</span>
        </div>
      </div>`
    )
    .join("");

  body.querySelectorAll("button[data-qty-dish]").forEach((b) => {
    b.onclick = async () => {
      const did = b.getAttribute("data-qty-dish");
      const qty = parseInt(b.getAttribute("data-qty"), 10);
      try {
        const updated = await api(`/api/cart/items/${did}`, {
          method: "PATCH",
          body: JSON.stringify({ quantity: qty }),
        });
        renderCart(updated);
      } catch (e) {
        alert(e.message);
      }
    };
  });
}

async function loadLatestOrder() {
  try {
    const res = await api("/api/orders");
    const orders = res.orders || [];
    const active = orders.find((o) => !["DELIVERED", "CANCELLED"].includes(o.status)) || orders[0];
    if (active) subscribeOrderStream(active);
  } catch {}
}

function subscribeOrderStream(order) {
  renderTracker(order);
  if (state.activeOrderId === order.id && state.orderStream) return;
  if (state.orderStream) {
    state.orderStream.close();
    state.orderStream = null;
  }
  state.activeOrderId = order.id;
  if (["DELIVERED", "CANCELLED"].includes(order.status)) return;

  const es = new EventSource(`/api/orders/${order.id}/stream?token=${encodeURIComponent(state.token)}`);
  state.orderStream = es;
  es.addEventListener("status", (ev) => {
    const updated = JSON.parse(ev.data);
    renderTracker(updated);
    if (["DELIVERED", "CANCELLED"].includes(updated.status)) {
      es.close();
      state.orderStream = null;
    }
  });
  es.onerror = () => {
    es.close();
    state.orderStream = null;
  };
}

function renderTracker(order) {
  $("trackerOrderId").textContent = order.id;
  const curIdx = LIFECYCLE.indexOf(order.status);
  const cancelled = order.status === "CANCELLED";
  let html = `<div style="font-size:12px; margin-bottom:4px;"><strong>${escapeHtml(order.restaurant_name)}</strong> · ₹${order.grand_total}</div>`;
  html += `<div class="stepper">`;
  if (cancelled) {
    html += `<div class="step cancelled"><span class="dot"></span>CANCELLED</div>`;
  } else {
    LIFECYCLE.forEach((st, idx) => {
      const cls = idx < curIdx ? "done" : idx === curIdx ? "active" : "";
      html += `<div class="step ${cls}"><span class="dot"></span>${st.replaceAll("_", " ")}</div>`;
    });
  }
  html += `</div>`;
  if (!cancelled && order.status !== "DELIVERED") {
    html += `<div style="display:flex; gap:6px; margin-top:8px;">
      <button class="btn btn-sm" style="flex:1;" id="stepOrderBtn">Advance Step</button>
      ${["PLACED", "ACCEPTED", "PREPARING"].includes(order.status) ? `<button class="btn btn-sm btn-danger" id="cancelOrderBtn">Cancel</button>` : ""}
    </div>`;
  }
  $("trackerBody").innerHTML = html;

  const stepBtn = $("stepOrderBtn");
  if (stepBtn) {
    stepBtn.onclick = async () => {
      const res = await api(`/api/orders/${order.id}/advance`, { method: "POST" });
      renderTracker(res.order);
    };
  }
  const cancelBtn = $("cancelOrderBtn");
  if (cancelBtn) {
    cancelBtn.onclick = async () => {
      const res = await api(`/api/orders/${order.id}/cancel`, { method: "POST", body: JSON.stringify({ reason: "User cancelled via tracker" }) });
      renderTracker(res.order);
    };
  }
}

/* ---------- Chat UI & SSE ---------- */
function appendUserMessage(text) {
  const wb = $("welcomeBox");
  if (wb) wb.remove();
  const row = document.createElement("div");
  row.className = "msg-row user";
  row.innerHTML = `<div class="msg-body"><div class="bubble">${escapeHtml(text)}</div></div>`;
  $("messages").appendChild(row);
  $("messages").scrollTop = $("messages").scrollHeight;
}

function createAssistantContainer() {
  const row = document.createElement("div");
  row.className = "msg-row assistant";
  row.innerHTML = `
    <div class="avatar bot">G</div>
    <div class="msg-body">
      <div class="trace-slot"></div>
      <div class="bubble"><span style="color:var(--text-dim);">Thinking…</span></div>
      <div class="cards-slot"></div>
    </div>`;
  $("messages").appendChild(row);
  $("messages").scrollTop = $("messages").scrollHeight;
  return {
    traceSlot: row.querySelector(".trace-slot"),
    bubble: row.querySelector(".bubble"),
    cardsSlot: row.querySelector(".cards-slot"),
  };
}

function renderTrace(slot, traces) {
  if (!traces.length) return;
  const blockedCount = traces.filter((t) => !t.ok).length;
  const label = `🔧 ${traces.length} MCP tool call${traces.length > 1 ? "s" : ""}` + (blockedCount ? ` · 🛡️ ${blockedCount} blocked` : "");
  slot.innerHTML = `
    <div class="trace-wrap">
      <button type="button" class="trace-toggle"><span>${label}</span><span>Toggle trace ▾</span></button>
      <div class="trace-list">
        ${traces
          .map(
            (t) => `
          <div class="trace-item ${t.ok ? "" : "blocked"}">
            <div>
              <div class="trace-name">${escapeHtml(t.tool)}(${escapeHtml(JSON.stringify(t.args || {}))})</div>
              <div class="trace-sum">${escapeHtml(t.summary || "")}</div>
            </div>
            <div class="trace-ms">${t.latency_ms ?? 0}ms</div>
          </div>`
          )
          .join("")}
      </div>
    </div>`;
  slot.querySelector(".trace-toggle").onclick = () => {
    slot.querySelector(".trace-wrap").classList.toggle("open");
  };
}

function renderCard(slot, card) {
  if (card.type === "restaurants" && Array.isArray(card.data) && card.data.length) {
    const grid = document.createElement("div");
    grid.className = "rest-grid";
    grid.innerHTML = card.data
      .map(
        (r) => `
      <div class="rest-card">
        <h5>${escapeHtml(r.name)} ${r.security?.untrusted_content_sanitized ? '<span class="pill allergen" title="Prompt injection stripped">🛡</span>' : ""}</h5>
        <div class="rest-meta">
          <span>⭐ ${r.rating}</span>
          <span>${escapeHtml(r.cuisine)}</span>
          ${r.eta_minutes ? `<span>🕒 ${r.eta_minutes}m</span>` : ""}
          ${r.min_safe_price ? `<span>from ₹${r.min_safe_price}</span>` : ""}
        </div>
      </div>`
      )
      .join("");
    slot.appendChild(grid);
  } else if (card.type === "order_preview") {
    const p = card.data;
    const hv = !!p.requires_high_value_confirm;
    const div = document.createElement("div");
    div.className = "preview-card" + (hv ? " high-value" : "");
    div.innerHTML = `
      <h4>
        <span>${hv ? "⚠️ High-Value Order Preview" : "✅ Ready to Confirm"}</span>
        <span class="pill ${hv ? "allergen" : "safe"}">${escapeHtml(p.confirmation_id)}</span>
      </h4>
      ${(p.items || []).map((i) => `<div class="preview-line"><span>${i.quantity}× ${escapeHtml(i.name)}</span><span>₹${i.line_total}</span></div>`).join("")}
      <div class="preview-line"><span>Delivery + GST</span><span>₹${p.delivery_fee + p.taxes}</span></div>
      <div class="preview-line total"><span>Grand Total</span><span>₹${p.grand_total}</span></div>
      <div style="font-size:11px; color:var(--text-muted); margin-top:5px;">📍 ${escapeHtml(p.delivery_address)} · ETA ~${p.eta_minutes} min</div>
      <div class="preview-actions">
        <button class="btn btn-primary btn-sm" style="flex:1;" data-confirm-text="${hv ? `yes, confirm ₹${p.grand_total}` : "yes"}">
          ${hv ? `Re-confirm ₹${p.grand_total}` : "Yes, Place Order"}
        </button>
        <button class="btn btn-sm" data-confirm-text="no">Cancel</button>
      </div>`;
    div.querySelectorAll("button[data-confirm-text]").forEach((b) => {
      b.onclick = () => sendChatMessage(b.getAttribute("data-confirm-text"));
    });
    slot.appendChild(div);
  } else if (card.type === "order_placed" || card.type === "order_status") {
    subscribeOrderStream(card.data);
  }
}

async function sendChatMessage(text) {
  const msg = (text || "").trim();
  if (!msg || state.sending || !state.token) return;
  state.sending = true;
  $("sendBtn").disabled = true;
  $("streamStatus").textContent = "Streaming…";
  appendUserMessage(msg);
  $("chatInput").value = "";

  const ui = createAssistantContainer();
  const traces = [];
  let fullReply = "";

  try {
    const res = await fetch("/api/chat/stream", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${state.token}`,
      },
      body: JSON.stringify({ message: msg, session_id: state.sessionId || undefined }),
    });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);

    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const parts = buffer.split("\n\n");
      buffer = parts.pop() || "";

      for (const chunk of parts) {
        const lines = chunk.split("\n");
        let event = "message";
        let dataStr = "";
        for (const line of lines) {
          if (line.startsWith("event:")) event = line.slice(6).trim();
          else if (line.startsWith("data:")) dataStr += line.slice(5).trim();
        }
        if (!dataStr) continue;
        const payload = JSON.parse(dataStr);
        if (event === "meta") {
          state.sessionId = payload.session_id;
          localStorage.setItem("twiggy_session", payload.session_id);
        } else if (event === "tool_call") {
          traces.push(payload);
          renderTrace(ui.traceSlot, traces);
        } else if (event === "token") {
          fullReply += payload.text;
          ui.bubble.innerHTML = renderMarkdown(fullReply);
          $("messages").scrollTop = $("messages").scrollHeight;
        } else if (event === "card") {
          renderCard(ui.cardsSlot, payload);
        } else if (event === "cart") {
          renderCart(payload);
        } else if (event === "done") {
          $("streamStatus").textContent = `${payload.tool_calls} tools · ${payload.latency_ms}ms · $${payload.estimated_cost_usd}`;
        }
      }
    }

    if (state.ttsEnabled && fullReply && "speechSynthesis" in window) {
      const clean = fullReply.replace(/[*`>#]/g, "").slice(0, 260);
      window.speechSynthesis.cancel();
      window.speechSynthesis.speak(new SpeechSynthesisUtterance(clean));
    }
  } catch (err) {
    ui.bubble.innerHTML = `<span style="color:#fca5a5;">Error: ${escapeHtml(err.message)}</span>`;
    $("streamStatus").textContent = "Error";
  } finally {
    state.sending = false;
    $("sendBtn").disabled = false;
  }
}

/* ---------- Events ---------- */
$("chatForm").onsubmit = (e) => {
  e.preventDefault();
  sendChatMessage($("chatInput").value);
};

$("newChatBtn").onclick = () => {
  state.sessionId = "";
  localStorage.removeItem("twiggy_session");
  location.reload();
};

$("clearCartBtn").onclick = async () => {
  if (!state.token) return;
  const cart = await api("/api/cart", { method: "DELETE" });
  renderCart(cart);
};

$("previewBtn").onclick = () => sendChatMessage("preview my order");

$("logoutBtn").onclick = () => {
  state.token = "";
  state.sessionId = "";
  localStorage.removeItem("twiggy_token");
  localStorage.removeItem("twiggy_session");
  if (state.orderStream) state.orderStream.close();
  showAuth(true);
};

// Auth modal tabs
$("tabLogin").onclick = () => {
  $("tabLogin").classList.add("active");
  $("tabSignup").classList.remove("active");
  $("loginForm").style.display = "block";
  $("signupForm").style.display = "none";
  $("authError").style.display = "none";
};
$("tabSignup").onclick = () => {
  $("tabSignup").classList.add("active");
  $("tabLogin").classList.remove("active");
  $("signupForm").style.display = "block";
  $("loginForm").style.display = "none";
  $("authError").style.display = "none";
};

async function handleLogin(email, password) {
  $("authError").style.display = "none";
  try {
    const res = await api("/api/auth/login", { method: "POST", body: JSON.stringify({ email, password }) });
    state.token = res.token;
    localStorage.setItem("twiggy_token", res.token);
    const me = await api("/api/auth/me");
    onSignedIn(me.user, me.preferences, me.suggestions);
    showAuth(false);
    await refreshCart();
    await loadLatestOrder();
  } catch (e) {
    $("authError").textContent = e.message;
    $("authError").style.display = "block";
  }
}

$("loginForm").onsubmit = (e) => {
  e.preventDefault();
  handleLogin($("loginEmail").value, $("loginPassword").value);
};
$("demoLoginBtn").onclick = () => handleLogin("demo@twiggy.ai", "twiggy123");

$("signupForm").onsubmit = async (e) => {
  e.preventDefault();
  $("authError").style.display = "none";
  try {
    const res = await api("/api/auth/signup", {
      method: "POST",
      body: JSON.stringify({
        name: $("suName").value,
        email: $("suEmail").value,
        password: $("suPassword").value,
        city: $("suCity").value,
        diet: $("suDiet").value,
        default_budget: parseInt($("suBudget").value, 10) || 500,
        allergens: Array.from(state.suAllergens),
        address: $("suAddress").value || null,
      }),
    });
    state.token = res.token;
    localStorage.setItem("twiggy_token", res.token);
    const me = await api("/api/auth/me");
    onSignedIn(me.user, me.preferences, me.suggestions);
    showAuth(false);
    await refreshCart();
  } catch (err) {
    $("authError").textContent = err.message;
    $("authError").style.display = "block";
  }
};

// Profile edit
$("editProfileBtn").onclick = () => {
  if (!state.user) return;
  $("pfCity").value = state.user.city;
  $("pfDiet").value = state.user.diet;
  $("pfBudget").value = state.user.default_budget;
  $("pfAddress").value = state.user.address;
  state.pfAllergens = new Set(state.user.allergens || []);
  renderAllergenChips("pfAllergens", state.pfAllergens);
  $("profileError").style.display = "none";
  $("profileModal").classList.remove("hidden");
};
$("closeProfileBtn").onclick = () => $("profileModal").classList.add("hidden");
$("profileForm").onsubmit = async (e) => {
  e.preventDefault();
  try {
    await api("/api/auth/profile", {
      method: "PUT",
      body: JSON.stringify({
        city: $("pfCity").value,
        diet: $("pfDiet").value,
        default_budget: parseInt($("pfBudget").value, 10) || 500,
        address: $("pfAddress").value,
        allergens: Array.from(state.pfAllergens),
      }),
    });
    const me = await api("/api/auth/me");
    onSignedIn(me.user, me.preferences, me.suggestions);
    await refreshCart();
    $("profileModal").classList.add("hidden");
  } catch (err) {
    $("profileError").textContent = err.message;
    $("profileError").style.display = "block";
  }
};

// Group order creation
$("createGroupBtn").onclick = async () => {
  try {
    const g = await api("/api/groups", {
      method: "POST",
      body: JSON.stringify({ title: `${state.user?.name || "Team"}'s Group Order`, city: state.user?.city }),
    });
    const url = `${location.origin}${g.share_url}`;
    const box = $("groupLinkBox");
    box.style.display = "block";
    box.innerHTML = `<div style="margin-bottom:4px; color:#86efac;">Share with friends:</div>
      <a href="${url}" target="_blank" style="color:var(--accent); word-break:break-all;">${url}</a>
      <button class="btn btn-sm btn-block" style="margin-top:6px;" id="importGrpBtn">Import Group Items to Cart</button>`;
    $("importGrpBtn").onclick = async () => {
      const imp = await api(`/api/groups/${g.code}/import`, { method: "POST" });
      renderCart(imp.cart);
      const skippedMsg = imp.skipped?.length ? ` (${imp.skipped.length} blocked by your diet/allergens)` : "";
      alert(`Imported ${imp.imported_count} item(s)${skippedMsg}.`);
    };
  } catch (err) {
    alert(err.message);
  }
};

// Voice ordering (Bonus): Web Speech API STT + TTS
$("ttsBtn").onclick = () => {
  state.ttsEnabled = !state.ttsEnabled;
  $("ttsBtn").textContent = state.ttsEnabled ? "🔊" : "🔇";
  $("ttsBtn").classList.toggle("active", state.ttsEnabled);
};

const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
if (SpeechRec) {
  const rec = new SpeechRec();
  rec.lang = "en-IN";
  rec.interimResults = false;
  let listening = false;
  rec.onresult = (ev) => {
    const transcript = ev.results[0][0].transcript;
    $("chatInput").value = transcript;
    sendChatMessage(transcript);
  };
  rec.onend = () => {
    listening = false;
    $("micBtn").classList.remove("recording");
  };
  $("micBtn").onclick = () => {
    if (listening) {
      rec.stop();
    } else {
      listening = true;
      $("micBtn").classList.add("recording");
      rec.start();
    }
  };
} else {
  $("micBtn").title = "Voice input requires a browser with Web Speech API (Chrome/Edge)";
  $("micBtn").style.opacity = "0.45";
}

wireChips();
bootstrap();
