(() => {
  const tg = window.Telegram?.WebApp;
  const base = location.pathname.replace(/\/$/, "");
  const el = id => document.getElementById(id);
  let maximum = 0;
  const auth = { Authorization: `tma ${tg?.initData || ""}` };

  function format(value) {
    return new Intl.NumberFormat("en-US", { maximumFractionDigits: 6 }).format(Number(value));
  }
  const info = el("balance-info");
  const breakdown = el("breakdown");
  function showBreakdown(open) {
    breakdown.hidden = !open;
    info.setAttribute("aria-expanded", String(open));
  }
  info.addEventListener("pointerenter", event => {
    if (event.pointerType === "mouse") showBreakdown(true);
  });
  info.closest(".card").addEventListener("pointerleave", event => {
    if (event.pointerType === "mouse") showBreakdown(false);
  });
  info.addEventListener("click", () => showBreakdown(breakdown.hidden));
  document.addEventListener("pointerdown", event => {
    if (!info.contains(event.target) && !breakdown.contains(event.target)) showBreakdown(false);
  });
  document.addEventListener("keydown", event => {
    if (event.key === "Escape" || event.key === "Tab") showBreakdown(false);
  });

  function renderCard(data) {
    const tokens = Object.entries(data.token_balances);
    const combined = tokens.length > 1;
    const total = el("target-balance");
    total.dataset.unit = combined ? "" : " " + tokens[0][0];
    total.textContent = combined
      ? new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" }).format(data.target_balance)
      : format(data.target_balance);
    info.hidden = !combined;
    showBreakdown(false);
    breakdown.replaceChildren();
    for (const [symbol, amount] of tokens) {
      const row = document.createElement("div");
      const label = document.createElement("span");
      label.textContent = symbol;
      row.append(label, format(amount));
      breakdown.append(row);
    }
  }

  function selectedAmount() { return Number(el("amount").value.replace(",", ".")); }
  function validate() {
    const amount = selectedAmount();
    const valid = Number.isFinite(amount) && amount > 0 && amount <= maximum && /^\d+(?:[.,]\d{1,6})?$/.test(el("amount").value.trim());
    el("continue").disabled = !valid;
    el("error").textContent = amount > maximum ? "Amount exceeds the available maximum." : "";
    return valid;
  }
  function choose(value, button) {
    el("amount").value = value;
    document.querySelectorAll(".presets button").forEach(item => item.classList.toggle("selected", item === button));
    validate();
  }
  async function request(path, options = {}) {
    const response = await fetch(`${base}/api/${path}`, { ...options, headers: { ...auth, ...(options.headers || {}) } });
    const body = await response.json();
    if (!response.ok) {
      const error = new Error(body.error || "Request failed");
      error.code = body.code;
      throw error;
    }
    return body;
  }
  function showStatus(message, canCheckStatus) {
    el("form").hidden = true;
    el("loading").hidden = false;
    el("loading").textContent = message;
    el("check-status").hidden = !canCheckStatus;
  }
  async function load() {
    tg?.ready(); tg?.expand();
    el("loading").hidden = false;
    el("loading").textContent = "Refreshing balances…";
    try {
      const data = await request("context");
      maximum = Number(data.maximum_amount);
      renderCard(data);
      el("safe-balance").textContent = format(data.safe_balance);
      el("limit").textContent = `Maximum top up: ${format(data.maximum_amount)} USDC`;
      el("presets").replaceChildren();
      data.preset_amounts.forEach(value => {
        const button = document.createElement("button");
        button.type = "button"; button.textContent = `${format(value)} USDC`;
        button.disabled = Number(value) > maximum;
        button.addEventListener("click", () => choose(value, button));
        el("presets").appendChild(button);
      });
      validate();
      el("check-status").hidden = true;
      el("loading").hidden = true; el("form").hidden = false;
    } catch (error) {
      if (error.code === "safe_tx_pending") showStatus(error.message, true);
      else if (error.code === "telegram_auth_expired") showStatus(error.message, false);
      else el("loading").textContent = error.message;
    }
  }
  el("amount").addEventListener("input", () => { document.querySelectorAll(".presets button").forEach(item => item.classList.remove("selected")); validate(); });
  el("continue").addEventListener("click", async () => {
    if (!validate()) return;
    el("continue").disabled = true; el("error").textContent = "";
    try {
      await request("prepare", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ amount: el("amount").value.replace(",", ".") }) });
      tg?.HapticFeedback?.notificationOccurred("success"); tg?.close();
    } catch (error) {
      validate();
      if (error.code === "safe_tx_pending") showStatus(error.message, true);
      else el("error").textContent = error.message;
    }
  });
  el("check-status").addEventListener("click", async () => {
    const button = el("check-status");
    if (button.disabled) return;
    button.disabled = true;
    button.textContent = "Checking…";
    try {
      const data = await request("refresh-status", { method: "POST" });
      if (data.pending) showStatus("The Safe transaction is still pending.", true);
      else await load();
    } catch (error) {
      const message = error.code === "safe_status_unavailable"
        ? "Could not check the transaction status. Try again." : error.message;
      showStatus(message, error.code !== "telegram_auth_expired");
    } finally {
      button.disabled = false;
      button.textContent = "Check status";
    }
  });
  load();
})();
