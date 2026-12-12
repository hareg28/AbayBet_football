/* AbayBet operator console.
 *
 * Talks to the /api/admin/* endpoints using either the ADMIN_API_TOKEN shared
 * secret (browser) or a verified Telegram Mini App session (inside Telegram).
 */
(function () {
  "use strict";

  var TOKEN_KEY = "fb_admin_token";
  var tg = window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp : null;
  var tgInitData = tg && tg.initData ? tg.initData : "";
  var token = "";
  var currentView = "overview";
  var lastWithdrawals = { items: [] };

  try { token = localStorage.getItem(TOKEN_KEY) || ""; } catch (e) { token = ""; }

  var el = function (id) { return document.getElementById(id); };

  function esc(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }

  function money(value, currency) {
    var n = Number(value);
    if (isNaN(n)) { return esc(value); }
    return n.toFixed(2) + " " + (currency || "ETB");
  }

  function toast(message, kind) {
    var node = el("toast");
    node.textContent = message;
    node.className = kind || "";
    node.classList.remove("hidden");
    clearTimeout(toast._t);
    toast._t = setTimeout(function () { node.classList.add("hidden"); }, 3200);
  }

  function authHeaders() {
    var headers = { "Content-Type": "application/json" };
    if (token) { headers["X-Admin-Token"] = token; }
    if (tgInitData) { headers["X-Telegram-Init-Data"] = tgInitData; }
    return headers;
  }

  async function api(path, options) {
    options = options || {};
    var response = await fetch("/api" + path, {
      method: options.method || "GET",
      headers: authHeaders(),
      body: options.body ? JSON.stringify(options.body) : undefined,
    });
    if (response.status === 401 || response.status === 403 || response.status === 503) {
      var detail = "";
      try { detail = (await response.json()).detail || ""; } catch (e) { /* ignore */ }
      var error = new Error(detail || "Not authorised");
      error.auth = true;
      throw error;
    }
    if (!response.ok) {
      var message = "Request failed (" + response.status + ")";
      try { message = (await response.json()).detail || message; } catch (e) { /* ignore */ }
      throw new Error(message);
    }
    return response.json();
  }

  // ---------------------------------------------------------------- auth ---
  function showLogin(message) {
    el("login").classList.remove("hidden");
    if (message) {
      var error = el("login-error");
      error.textContent = message;
      error.classList.remove("hidden");
    }
  }

  function showApp() {
    el("login").classList.add("hidden");
    render();
  }

  async function signIn(candidate) {
    token = candidate || "";
    try {
      await api("/admin/overview");
      if (token) { try { localStorage.setItem(TOKEN_KEY, token); } catch (e) { /* ignore */ } }
      el("login-error").classList.add("hidden");
      showApp();
    } catch (error) {
      token = "";
      showLogin(error.auth ? "Invalid or missing admin token." : error.message);
    }
  }

  // -------------------------------------------------------------- render ---
  function render() {
    var view = el("view");
    view.innerHTML = '<div class="card"><div class="empty">Loading…</div></div>';
    var loaders = {
      overview: renderOverview,
      withdrawals: renderRequests.bind(null, "WITHDRAWAL"),
      deposits: renderRequests.bind(null, "DEPOSIT"),
      matches: renderMatches,
      users: renderUsers,
      system: renderSystem,
    };
    (loaders[currentView] || renderOverview)().catch(function (error) {
      if (error.auth) { showLogin("Session expired. Please sign in again."); return; }
      view.innerHTML = '<div class="card"><div class="empty">' + esc(error.message) + "</div></div>";
    });
  }

  function stat(label, value, klass) {
    return '<div class="stat"><div class="label">' + esc(label) + '</div>' +
      '<div class="value ' + (klass || "") + '">' + esc(value) + "</div></div>";
  }

  async function renderOverview() {
    var data = await api("/admin/overview");
    var cur = data.currency || "ETB";
    el("view").innerHTML =
      '<div class="card"><h2>Snapshot</h2><div class="grid">' +
      stat("Players", data.users_total) +
      stat("Banned", data.users_banned) +
      stat("Player balances", money(data.player_balance, cur), "gold") +
      stat("Pending withdrawals", data.pending_withdrawals) +
      stat("Withdrawal payout", money(data.pending_withdrawal_amount, cur), "gold") +
      stat("Pending deposits", data.pending_deposits) +
      '</div></div>' +
      '<div class="card"><h2>Betting book</h2><div class="grid">' +
      stat("Bets placed", data.bets_total) +
      stat("Open bets", data.bets_pending) +
      stat("Total staked", money(data.total_staked, cur)) +
      stat("Open liability", money(data.open_liability, cur), "gold") +
      stat("Live matches", data.matches_live) +
      stat("Upcoming matches", data.matches_upcoming) +
      "</div></div>";
  }

  async function renderRequests(type) {
    var query = "/admin/wallet-requests?pending_only=true&request_type=" + type;
    var data = await api(query);
    if (type === "WITHDRAWAL") { lastWithdrawals = data; }
    var rows = data.items || [];
    var heading = type === "WITHDRAWAL" ? "Pending withdrawals" : "Pending deposits";
    var body = rows.length
      ? '<table><thead><tr><th>#</th><th>Player</th><th>Amount</th><th>Method</th>' +
        '<th>Account / Ref</th><th>Requested</th><th></th></tr></thead><tbody>' +
        rows.map(function (r) {
          var target = r.account_ref || r.payment_ref || "—";
          return "<tr><td>" + r.id + "</td>" +
            "<td>" + esc(r.first_name || r.username || "") +
            '<div class="muted nowrap">' + esc(r.phone_number || r.telegram_id) + "</div></td>" +
            '<td class="amount">' + esc(money(r.amount)) + "</td>" +
            "<td>" + esc(r.payment_method || "—") + "</td>" +
            '<td class="nowrap">' + esc(target) + "</td>" +
            '<td class="nowrap muted">' + esc(new Date(r.created_at).toLocaleString()) + "</td>" +
            '<td class="actions">' +
            '<button class="btn sm green" data-approve="' + r.id + '">Approve</button>' +
            '<button class="btn sm danger" data-reject="' + r.id + '">Reject</button>' +
            "</td></tr>";
        }).join("") + "</tbody></table>"
      : '<div class="empty">Nothing pending. 🎉</div>';
    el("view").innerHTML = '<div class="card"><h2>' + heading + "</h2>" + body + "</div>";
  }

  async function renderMatches() {
    var filter = el("match-filter") ? el("match-filter").value : "";
    var data = await api("/admin/matches" + (filter ? "?status_filter=" + filter : ""));
    var rows = data.items || [];
    var body = rows.length
      ? '<table><thead><tr><th>#</th><th>Match</th><th>League</th><th>Kickoff</th>' +
        "<th>Status</th><th>Score</th><th></th></tr></thead><tbody>" +
        rows.map(function (m) {
          var score = (m.home_goals == null ? "-" : m.home_goals) + " : " +
            (m.away_goals == null ? "-" : m.away_goals);
          var disabled = m.status === "FINISHED" || m.status === "VOID" ? " disabled" : "";
          return "<tr><td>" + m.id + "</td>" +
            "<td>" + esc(m.home_team) + " vs " + esc(m.away_team) + "</td>" +
            '<td class="muted">' + esc(m.league || "—") + "</td>" +
            '<td class="nowrap muted">' + esc(new Date(m.kickoff_at).toLocaleString()) + "</td>" +
            '<td><span class="pill ' + esc(m.status) + '">' + esc(m.status) + "</span></td>" +
            '<td class="nowrap">' + esc(score) + "</td>" +
            '<td class="actions">' +
            '<button class="btn sm gold" data-settle="' + m.id + '"' + disabled + ">Settle</button>" +
            '<button class="btn sm" data-freeze="' + m.id + '"' + disabled + ">Freeze</button>" +
            '<button class="btn sm danger" data-void="' + m.id + '"' + disabled + ">Void</button>" +
            "</td></tr>";
        }).join("") + "</tbody></table>"
      : '<div class="empty">No matches.</div>';
    el("view").innerHTML =
      '<div class="card"><div class="row"><h2 style="margin:0">Fixtures</h2>' +
      '<select id="match-filter">' +
      ["", "LIVE", "UPCOMING", "FINISHED", "VOID"].map(function (s) {
        return '<option value="' + s + '"' + (s === filter ? " selected" : "") + ">" +
          (s || "All") + "</option>";
      }).join("") + "</select></div>" + body + "</div>";
  }

  async function renderUsers() {
    var box = el("user-query");
    var query = box ? box.value.trim() : "";
    var data = await api("/admin/users" + (query ? "?query=" + encodeURIComponent(query) : ""));
    var rows = data.items || [];
    var body = rows.length
      ? '<table><thead><tr><th>Telegram ID</th><th>Name</th><th>Balance</th>' +
        "<th>Status</th><th>Role</th><th></th></tr></thead><tbody>" +
        rows.map(function (u) {
          var name = [u.first_name, u.username ? "@" + u.username : ""].filter(Boolean).join(" ");
          var rolePill = u.is_super
            ? '<span class="pill APPROVED">Super admin</span>'
            : (u.role === "admin"
              ? '<span class="pill APPROVED">Admin</span>'
              : '<span class="pill">Player</span>');
          var roleButton = u.is_super
            ? ""
            : '<button class="btn sm" data-role="' + esc(u.telegram_id) +
              '" data-next-role="' + (u.role === "admin" ? "player" : "admin") + '">' +
              (u.role === "admin" ? "Revoke admin" : "Make admin") + "</button>";
          return '<tr><td class="nowrap">' + esc(u.telegram_id) + "</td>" +
            "<td>" + esc(name || "—") + "</td>" +
            '<td class="amount">' + esc(money(u.balance)) + "</td>" +
            "<td>" + (u.is_banned
              ? '<span class="pill REJECTED">Banned</span>'
              : '<span class="pill APPROVED">Active</span>') + "</td>" +
            "<td>" + rolePill + "</td>" +
            '<td class="actions">' +
            '<button class="btn sm" data-adjust="' + esc(u.telegram_id) + '">Adjust</button>' +
            roleButton +
            '<button class="btn sm ' + (u.is_banned ? "green" : "danger") + '" data-ban="' +
            esc(u.telegram_id) + '" data-banned="' + (u.is_banned ? "0" : "1") + '">' +
            (u.is_banned ? "Unban" : "Ban") + "</button>" +
            "</td></tr>";
        }).join("") + "</tbody></table>"
      : '<div class="empty">No players found.</div>';
    el("view").innerHTML =
      '<div class="card"><div class="row">' +
      '<input id="user-query" type="text" placeholder="Search by ID, name or username" value="' +
      esc(query) + '" style="flex:1;min-width:220px" />' +
      '<button class="btn primary" id="user-search">Search</button></div>' + body + "</div>";
  }

  async function renderSystem() {
    var results = await Promise.all([
      api("/admin/provider").catch(function (e) { return { error: e.message }; }),
      api("/admin/payment").catch(function (e) { return { error: e.message }; }),
      api("/admin/ledger-reconcile").catch(function (e) { return { error: e.message }; }),
    ]);
    var provider = results[0];
    var payment = results[1];
    var reconcile = results[2];
    var providerBody = provider.error
      ? '<div class="empty">' + esc(provider.error) + "</div>"
      : '<div class="grid">' +
        stat("Provider", provider.provider) +
        stat("Status", provider.status,
          provider.status === "ok" || provider.status === "fallback_ok" ? "green" : "gold") +
        stat("Odds source", provider.odds_source || "not configured") +
        stat("Fixtures", provider.fixtures) +
        stat("Odds quotes checked", provider.odds_quotes) +
        stat("Fixtures checked", provider.fixtures_checked_for_odds || 0) +
        '</div><p class="muted" style="margin:12px 0 0">' + esc(provider.message || "") + "</p>";
    var receivers = (payment && payment.receivers) || {};
    function receiverLine(method, label) {
      var r = receivers[method];
      if (!r) { return ""; }
      var detail = r.checked
        ? esc(r.account || "—") + (r.name ? " · " + esc(r.name) : "")
        : "not checked";
      return "<div>" + label + ": " + detail + "</div>";
    }
    var receiverLines = receiverLine("TELEBIRR", "Telebirr") + receiverLine("CBE_BIRR", "CBE Birr");
    var paymentBody = payment.error
      ? '<div class="empty">' + esc(payment.error) + "</div>"
      : '<div class="grid">' +
        stat("Configured", payment.configured ? "yes" : "no", payment.configured ? "green" : "gold") +
        stat("Reachable", payment.reachable === null ? "—" : (payment.reachable ? "yes" : "no"),
          payment.reachable === false ? "gold" : "green") +
        stat("Receiver match", payment.receiver_check ? "on" : "off") +
        '</div>' +
        (receiverLines ? '<p class="muted" style="margin:12px 0 0">' + receiverLines + "</p>" : "") +
        '<p class="muted" style="margin:12px 0 0">' + esc(payment.message || "") + "</p>";
    var reconcileBody = reconcile.error
      ? '<div class="empty">' + esc(reconcile.error) + "</div>"
      : reconcile.ok
        ? '<div class="empty">✅ Ledger balances match every player wallet.</div>'
        : '<table><thead><tr><th>User</th><th>Balance</th><th>Ledger sum</th></tr></thead><tbody>' +
          reconcile.discrepancies.map(function (d) {
            return '<tr><td class="nowrap">' + esc(d.telegram_id) + "</td>" +
              '<td class="amount">' + esc(d.balance) + "</td>" +
              '<td class="amount">' + esc(d.ledger_sum) + "</td></tr>";
          }).join("") + "</tbody></table>";
    el("view").innerHTML =
      '<div class="card"><h2>Sports feed</h2>' + providerBody + "</div>" +
      '<div class="card"><h2>Deposit verification (links.et)</h2>' + paymentBody + "</div>" +
      '<div class="card"><h2>Ledger reconciliation</h2>' + reconcileBody + "</div>";
  }

  // ------------------------------------------------------------- actions ---
  async function reviewRequest(id, approve) {
    var note = null;
    if (!approve) {
      note = window.prompt("Reason for rejection (optional):") || null;
    } else if (!window.confirm("Approve request #" + id + "?")) {
      return;
    }
    try {
      var result = await api("/admin/wallet-requests/" + id, {
        method: "PATCH",
        body: { approve: approve, note: note },
      });
      toast("Request #" + id + " " + result.status.toLowerCase() + ".", "ok");
      render();
    } catch (error) { toast(error.message, "error"); }
  }

  async function settleMatch(id) {
    var raw = window.prompt("Final score for match " + id + " (home-away, e.g. 2-1):");
    if (!raw) { return; }
    var parts = raw.split("-");
    var home = parseInt(parts[0], 10);
    var away = parseInt(parts[1], 10);
    if (isNaN(home) || isNaN(away)) { toast("Enter a score like 2-1.", "error"); return; }
    try {
      var result = await api("/admin/matches/" + id + "/settle", {
        method: "POST",
        body: { home_goals: home, away_goals: away },
      });
      toast("Match " + id + " settled " + result.score + " — " + result.bets_graded + " bet(s) graded.", "ok");
      render();
    } catch (error) { toast(error.message, "error"); }
  }

  async function freezeMatch(id) {
    if (!window.confirm("Freeze all markets on match " + id + "?")) { return; }
    try {
      var result = await api("/admin/matches/" + id + "/freeze", { method: "POST" });
      toast("Froze " + result.markets_closed + " market(s).", "ok");
      render();
    } catch (error) { toast(error.message, "error"); }
  }

  async function voidMatch(id) {
    if (!window.confirm("Void match " + id + " and refund all bets?")) { return; }
    try {
      var result = await api("/admin/matches/" + id + "/void", { method: "POST" });
      toast("Voided match " + id + " — " + result.bets_refunded + " bet(s) refunded.", "ok");
      render();
    } catch (error) { toast(error.message, "error"); }
  }

  async function adjustBalance(telegramId) {
    var raw = window.prompt("Adjustment amount for " + telegramId + " (use a negative value to debit):");
    if (!raw) { return; }
    var reason = window.prompt("Reason for this adjustment:");
    if (!reason) { return; }
    try {
      var result = await api("/admin/users/" + telegramId + "/adjust-balance", {
        method: "POST",
        body: { amount: Number(raw), reason: reason },
      });
      toast("New balance: " + result.balance, "ok");
      render();
    } catch (error) { toast(error.message, "error"); }
  }

  async function toggleBan(telegramId, banned) {
    var verb = banned ? "Ban" : "Unban";
    if (!window.confirm(verb + " player " + telegramId + "?")) { return; }
    try {
      await api("/admin/users/" + telegramId + "/ban", {
        method: "POST",
        body: { banned: banned },
      });
      toast(verb + "ned player " + telegramId + ".", "ok");
      render();
    } catch (error) { toast(error.message, "error"); }
  }

  async function setRole(telegramId, role) {
    var verb = role === "admin" ? "Grant the admin role to" : "Revoke the admin role from";
    if (!window.confirm(verb + " player " + telegramId + "?")) { return; }
    try {
      await api("/admin/users/" + telegramId + "/role", {
        method: "POST",
        body: { role: role },
      });
      toast("Role updated to " + role + ".", "ok");
      render();
    } catch (error) { toast(error.message, "error"); }
  }

  // -------------------------------------------------------------- events ---
  function bind() {
    el("login-button").addEventListener("click", function () {
      signIn(el("token-input").value.trim());
    });
    el("token-input").addEventListener("keydown", function (event) {
      if (event.key === "Enter") { signIn(el("token-input").value.trim()); }
    });
    el("logout-button").addEventListener("click", function () {
      token = "";
      try { localStorage.removeItem(TOKEN_KEY); } catch (e) { /* ignore */ }
      el("token-input").value = "";
      showLogin("");
    });
    el("refresh-button").addEventListener("click", render);
    el("tabs").addEventListener("click", function (event) {
      var button = event.target.closest("button[data-view]");
      if (!button) { return; }
      currentView = button.dataset.view;
      Array.prototype.forEach.call(el("tabs").children, function (node) {
        node.classList.toggle("active", node === button);
      });
      render();
    });
    el("view").addEventListener("click", function (event) {
      var target = event.target.closest("button");
      if (!target) { return; }
      if (target.dataset.approve) { reviewRequest(target.dataset.approve, true); }
      else if (target.dataset.reject) { reviewRequest(target.dataset.reject, false); }
      else if (target.dataset.settle) { settleMatch(target.dataset.settle); }
      else if (target.dataset.freeze) { freezeMatch(target.dataset.freeze); }
      else if (target.dataset.void) { voidMatch(target.dataset.void); }
      else if (target.dataset.adjust) { adjustBalance(target.dataset.adjust); }
      else if (target.dataset.role) { setRole(target.dataset.role, target.dataset.nextRole); }
      else if (target.dataset.ban) { toggleBan(target.dataset.ban, target.dataset.banned === "1"); }
      else if (target.id === "user-search") { render(); }
    });
    el("view").addEventListener("change", function (event) {
      if (event.target.id === "match-filter") { render(); }
    });
    el("view").addEventListener("keydown", function (event) {
      if (event.key === "Enter" && event.target.id === "user-query") { render(); }
    });
  }

  async function boot() {
    bind();
    if (tgInitData) { await signIn(""); return; }   // Telegram provides the identity
    if (token) { await signIn(token); return; }
    showLogin("");
  }

  boot();
})();
