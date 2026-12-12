/* Telegram Mini App front-end for the Football Betting Bot. */
const tg = window.Telegram?.WebApp;
if (tg) {
  tg.ready();
  tg.expand();
}

const state = {
  tab: "sports",
  section: "sports",
  date: "today",
  feed: "popular",
  marketMode: "three-way",
  country: "all",
  league: "all",
  detailMatchId: null,
  detailBetId: null,
  topMatches: false,
  search: "",
  matches: [],
  matchTotal: 0,
  matchPage: 0,
  matchPageSize: 20,
  leagues: [],
  gameCountry: "all",
};

const $ = (id) => document.getElementById(id);
const view = $("view");
const pageHistory = [];
let fixtureSearchOpen = false;
let betsHistoryItems = [];
let betHistoryStatus = "OPEN";
let betHistoryDate = "today";
let betHistoryQuery = "";

function capturePage() {
  return {
    tab: state.tab,
    section: state.section,
    date: state.date,
    feed: state.feed,
    marketMode: state.marketMode,
    country: state.country,
    league: state.league,
    detailMatchId: state.detailMatchId,
    detailBetId: state.detailBetId,
    leaguePage: state.leaguePage,
    topMatches: state.topMatches,
    search: state.search,
  };
}

function samePage(a, b) {
  return Object.keys(a).every((key) => a[key] === b[key]);
}

function updateBackButton() {
  const visible = pageHistory.length > 0 || state.tab !== "sports" || state.section !== "sports" || state.leaguePage;
  $("back-button")?.classList.toggle("hidden", !visible);
  document.querySelector(".topbar")?.classList.toggle("has-back", visible);
  if (visible) tg?.BackButton?.show?.();
  else tg?.BackButton?.hide?.();
}

/* ---------------- Theme (light / dark / classic) ---------------- */
const THEME_KEY = "fb_theme";
const THEME_ORDER = ["light", "dark", "classic"];

function currentTheme() {
  const attr = document.documentElement.getAttribute("data-theme");
  return THEME_ORDER.includes(attr) ? attr : "light";
}

function applyTheme(theme) {
  document.documentElement.setAttribute("data-theme", theme);
  document.documentElement.style.colorScheme = theme === "dark" ? "dark" : "light";
  const btn = $("theme-toggle");
  if (btn) {
    const icon = theme === "dark" ? "☀️" : theme === "classic" ? "🏛️" : "🌙";
    const next = THEME_ORDER[(THEME_ORDER.indexOf(theme) + 1) % THEME_ORDER.length];
    btn.textContent = icon;
    btn.title = `Theme: ${theme} (click for ${next})`;
    btn.setAttribute("aria-label", `Switch to ${next} theme`);
  }
  tg?.setHeaderColor?.(theme === "dark" ? "#101B2D" : "#1677FF");
  tg?.setBackgroundColor?.(theme === "dark" ? "#101B2D" : "#F4F7FB");
}

(function initTheme() {
  applyTheme(currentTheme()); // resolved by the <head> bootstrap script
  $("theme-toggle")?.addEventListener("click", () => {
    const cur = currentTheme();
    const next = THEME_ORDER[(THEME_ORDER.indexOf(cur) + 1) % THEME_ORDER.length];
    try { localStorage.setItem(THEME_KEY, next); } catch (e) { /* ignore */ }
    applyTheme(next);
  });
  // Follow Telegram's theme when the user has not chosen one explicitly.
  tg?.onEvent?.("themeChanged", () => {
    let saved = null;
    try { saved = localStorage.getItem(THEME_KEY); } catch (e) { /* ignore */ }
    if (!saved) applyTheme(tg.colorScheme === "dark" ? "dark" : "light");
  });
})();

async function api(path, options = {}) {
  const res = await fetch(path, {
    ...options,
    headers: {
      "Content-Type": "application/json",
      "X-Telegram-Init-Data": tg ? tg.initData : "",
      ...(options.headers || {}),
    },
  });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) {
    const detail = body.detail || {};
    throw new Error(
      typeof detail === "string"
        ? detail
        : detail.message || detail.code || "Request failed"
    );
  }
  return body;
}

function setBalance(text, currency) {
  $("balance").textContent = text;
  if (currency) $("currency").textContent = currency;
}

function esc(s) {
  return String(s).replace(/[&<>"]/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c])
  );
}

/* ---------------- Bet slip (single + accumulator) ---------------- */
let slipPicks = [];
const slipTabs = [slipPicks, [], []];
const slipStakes = [20, 20, 20];
const slipAcceptOddsChanges = [false, false, false];
let activeSlipIndex = 0;

function slipCombinedOdds() {
  return slipPicks.reduce((acc, pick) => acc * Number(pick.odds), 1);
}

function slipEstimatedReturn() {
  const stake = Number($("slip-stake")?.value || slipStakes[activeSlipIndex] || 0);
  if (!slipPicks.length || !Number.isFinite(stake) || stake <= 0) return 0;
  const base = stake * slipCombinedOdds();
  const bonus = slipPicks.length > 1 ? huluBonusPct(slipPicks.length) : 0;
  return base + Math.max(0, base - stake) * bonus / 100;
}

function isInSlip(marketId) {
  return slipPicks.some((pick) => String(pick.id) === String(marketId));
}

function isSlipPickClosed(pick) {
  if (pick.closed === true || pick.is_open === false) return true;
  const status = String(pick.match?.status || "").toUpperCase();
  return Boolean(status && !["UPCOMING", "LIVE"].includes(status));
}

function renderSlipTabs() {
  const tabs = $("slip-tabs");
  if (!tabs) return;
  tabs.innerHTML = slipTabs.map((picks, index) => `
    <button type="button" class="slip-tab${index === activeSlipIndex ? " active" : ""}"
      role="tab" aria-selected="${index === activeSlipIndex}" data-slip-index="${index}">
      <span>Slip ${index + 1}</span><span class="slip-tab-count">${picks.length}</span>
    </button>`).join("");
}

function updateSlipTotals() {
  const odds = slipPicks.length ? slipCombinedOdds() : 0;
  if ($("slip-total-odds")) $("slip-total-odds").textContent = odds.toFixed(2);
  if ($("slip-potential-return")) $("slip-potential-return").textContent = `${slipEstimatedReturn().toFixed(2)} ETB`;
  document.querySelectorAll("#quick-stakes button").forEach((button) => {
    button.classList.toggle("active", Number(button.dataset.stake) === Number($("slip-stake")?.value));
  });
  const closed = slipPicks.filter(isSlipPickClosed).length;
  $("slip-remove-closed")?.classList.toggle("hidden", !closed);
  const stake = Number($("slip-stake")?.value || 0);
  if ($("slip-confirm")) {
    $("slip-confirm").disabled = !slipPicks.length || closed > 0 || stake < 10 || stake > 5000;
  }
}

function syncSelectedOdds() {
  document.querySelectorAll(".odds-button[data-market-id], .odds-btn[data-market-id]").forEach((button) => {
    button.classList.toggle("selected", isInSlip(button.dataset.marketId));
  });
}

function setActiveSlip(index) {
  if (index < 0 || index >= slipTabs.length || index === activeSlipIndex) return;
  activeSlipIndex = index;
  slipPicks = slipTabs[index];
  $("slip-stake").value = String(slipStakes[index]);
  $("slip-accept-odds").checked = slipAcceptOddsChanges[index];
  $("slip-error").classList.add("hidden");
  $("slip-tax-info")?.removeAttribute("open");
  renderSlipBody();
  updateSlipBar();
  refreshSlipStatuses();
}

function addToSlip(pick) {
  const existing = slipPicks.findIndex((item) => item.id === pick.id);
  if (existing >= 0) {
    slipPicks.splice(existing, 1); // tapping the same price again removes it
    updateSlipBar();
    if (!$("slip").classList.contains("hidden")) {
      renderSlipBody();
    }
    return;
  }
  const sameMatch = slipPicks.findIndex((item) => item.match.id === pick.match.id);
  if (sameMatch >= 0) {
    slipPicks[sameMatch] = pick;
    updateSlipBar();
    if (!$("slip").classList.contains("hidden")) renderSlipBody();
    return;
  }
  slipPicks.push(pick);
  updateSlipBar();
  if (!$("slip").classList.contains("hidden")) renderSlipBody();
}

function removeSlipPick(index) {
  slipPicks.splice(index, 1);
  updateSlipBar();
  renderSlipBody();
}

function huluBonusPct(n) {
  if (n >= 15) return 60;
  if (n >= 10) return 35;
  if (n >= 7) return 20;
  if (n >= 5) return 10;
  if (n >= 3) return 5;
  return 0;
}

function renderSlipBody() {
  $("slip-title").textContent = slipPicks.length > 1 ? tr("accTitle") : tr("slipTitle");
  const body = $("slip-body");
  body.replaceChildren();
  renderSlipTabs();
  if (!slipPicks.length) {
    body.innerHTML = `<div class="slip-empty">${esc(tr("emptySlip"))}</div>`;
    updateSlipTotals();
    return;
  }
  slipPicks.forEach((pick, index) => {
    const closed = isSlipPickClosed(pick);
    const gameType = ({
      "1X2": "3 way",
      DOUBLE_CHANCE: "Double Chance",
      OVER_UNDER: "Over/Under",
      BTTS: "Both Teams to Score",
      CORRECT_SCORE: "Correct Score",
    })[pick.market_type] || "3 way";
    const teams = `${pick.match?.home_team || "Home"} vs ${pick.match?.away_team || "Away"}`;
    const row = document.createElement("div");
    row.className = `slip-pick${closed ? " closed" : ""}`;
    row.innerHTML = `<div class="slip-pick-head">
        <span class="slip-pick-ball" aria-hidden="true">⚽</span>
        <strong class="slip-pick-match">${esc(teams)}</strong>
        <button class="slip-pick-remove" type="button" aria-label="Remove ${esc(teams)}">×</button>
      </div>
      <div class="slip-pick-detail"><span>${esc(tr("gameType"))}</span><i>•</i><strong>${esc(gameType)}</strong></div>
      <div class="slip-pick-result">
        <span class="slip-pick-detail"><span>${esc(tr("yourPick"))}</span><i>•</i><strong>${esc(pick.label)}</strong></span>
        ${closed
          ? `<strong class="slip-pick-status">${esc(tr("closed"))}</strong>`
          : `<strong>${esc(pick.odds)}</strong>`}
      </div>`;
    row.querySelector(".slip-pick-remove").addEventListener("click", () => removeSlipPick(index));
    body.appendChild(row);
  });
  updateSlipTotals();
}

async function refreshSlipStatuses() {
  const selected = slipPicks.slice();
  const matchIds = [...new Set(selected.map((pick) => pick.match?.id).filter(Boolean))];
  await Promise.all(matchIds.map(async (matchId) => {
    try {
      const data = await api(`/api/matches/${encodeURIComponent(matchId)}/markets`);
      const openIds = new Set(
        Object.values(data.markets || {}).flat().map((market) => String(market.id))
      );
      selected.filter((pick) => String(pick.match?.id) === String(matchId))
        .forEach((pick) => { pick.closed = !openIds.has(String(pick.id)); });
    } catch (_) {
      // Keep the last known status when the market service is unavailable.
    }
  }));
  if (slipPicks === slipTabs[activeSlipIndex] && !$("slip").classList.contains("hidden")) {
    renderSlipBody();
    updateSlipBar();
  }
}

function openSlip() {
  $("slip-stake").value = String(slipStakes[activeSlipIndex]);
  $("slip-accept-odds").checked = slipAcceptOddsChanges[activeSlipIndex];
  $("slip-error").classList.add("hidden");
  $("slip").classList.remove("hidden");
  renderSlipBody();
  updateSlipTotals();
  refreshSlipStatuses();
}

function closeSlip() {
  $("slip").classList.add("hidden");
}

function clearSlip() {
  slipPicks.splice(0);
  updateSlipBar();
  renderSlipBody();
}

$("slip-tabs").addEventListener("click", (event) => {
  const tab = event.target.closest("[data-slip-index]");
  if (tab) setActiveSlip(Number(tab.dataset.slipIndex));
});
$("slip-close").addEventListener("click", goBack);
$("slip-clear").addEventListener("click", clearSlip);
$("slip-remove-closed").addEventListener("click", () => {
  const openPicks = slipPicks.filter((pick) => !isSlipPickClosed(pick));
  slipPicks.splice(0, slipPicks.length, ...openPicks);
  updateSlipBar();
  renderSlipBody();
});
$("slip-stake").addEventListener("input", () => {
  slipStakes[activeSlipIndex] = Number($("slip-stake").value || 0);
  updateSlipTotals();
  updateSlipBar();
});
$("slip-accept-odds").addEventListener("change", () => {
  slipAcceptOddsChanges[activeSlipIndex] = $("slip-accept-odds").checked;
});

$("slip-confirm").addEventListener("click", async () => {
  if (!slipPicks.length) return;
  if (slipPicks.some(isSlipPickClosed)) {
    $("slip-error").textContent = tr("removeClosedFirst");
    $("slip-error").classList.remove("hidden");
    return;
  }
  const stake = $("slip-stake").value;
  const acceptOddsChanges = $("slip-accept-odds").checked;
  const errEl = $("slip-error");
  const btn = $("slip-confirm");
  errEl.classList.add("hidden");
  btn.disabled = true;
  try {
    let res;
    if (slipPicks.length === 1) {
      const pick = slipPicks[0];
      res = await api("/api/bets", {
        method: "POST",
        body: JSON.stringify({
          market_id: pick.id,
          stake: stake,
          displayed_odds: acceptOddsChanges ? null : pick.odds,
        }),
      });
    } else {
      res = await api("/api/bets/accumulator", {
        method: "POST",
        body: JSON.stringify({
          stake: stake,
          legs: slipPicks.map((pick) => ({
            market_id: pick.id,
            displayed_odds: acceptOddsChanges ? null : pick.odds,
          })),
        }),
      });
    }
    setBalance(res.balance);
    clearSlip();
    closeSlip();
    showToast(`Bet placed. Potential return ${res.potential_payout}.`);
  } catch (err) {
    errEl.textContent = err.message;
    errEl.classList.remove("hidden");
  } finally {
    btn.disabled = false;
  }
});

/* ---------------- Sportsbook lobby and navigation ---------------- */
const marketCache = new Map();
const expandedLeagues = new Set();
/* Curated "football type" competitions for the quick picker in the filters row.
   Lists the top soccer leagues, then every league the live feed actually offers. */
const TOP_FOOTBALL_LEAGUES = [
  "England - Premier League",
  "Spain - La Liga",
  "Italy - Serie A",
  "Germany - Bundesliga",
  "France - Ligue 1",
  "Portugal - Primeira Liga",
  "Netherlands - Eredivisie",
  "Belgium - Pro League",
  "Turkey - Süper Lig",
  "Scotland - Premiership",
  "England - Championship",
  "UEFA Champions League",
  "CAF Champions League",
  "Brazil - Serie A",
  "Saudi Arabia - Pro League",
  "Japan - J1 League",
  "Ethiopian Premier League",
];
const favorites = new Set(JSON.parse(localStorage.getItem("fb_favorites") || "[]").map(String));
let balanceHidden = localStorage.getItem("fb_balance_hidden") === "1";
let language = localStorage.getItem("fb_language") || "en";

const popularLeagueRank = (name = "") => {
  const country = countryForLeague(name).name;
  return POPULAR_COUNTRY_RANK.get(country) ?? POPULAR_COUNTRIES.length;
};

/* Loose competition matching so curated picker labels still resolve to a feed
   league even when the provider words it differently ("X - Y" vs "Y (X)"). */
const leagueKey = (name = "") =>
  String(name).toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();

function leagueMatches(matchLeague, selected) {
  if (matchLeague === selected) return true;
  const a = leagueKey(matchLeague);
  const b = leagueKey(selected);
  if (!a || !b) return false;
  return a === b || a.includes(b) || b.includes(a);
}

const countryForLeague = (league = "") => {
  const name = league.toLowerCase();
  // Longest country-name match first so "Roma(oman)ia"/"Niger(ia)" resolve right.
  for (const country of COUNTRY_NAME_LOOKUP) {
    if (name.includes(country.toLowerCase())) {
      return { name: country, flag: COUNTRY_FLAG_MAP[country] };
    }
  }
  if (name.includes("caf")) return { name: "Africa (CAF)", flag: "🌍" };
  if (name.includes("uefa") || name.includes("champions league")) {
    return { name: "Europe (UEFA)", flag: "🏆" };
  }
  const known = [
    ["ethiopia", "Ethiopia", "🇪🇹"],
    ["england", "England", "🇬🇧"],
    ["premier league", "England", "🇬🇧"],
    ["championship", "England", "🇬🇧"],
    ["spain", "Spain", "🇪🇸"],
    ["la liga", "Spain", "🇪🇸"],
    ["italy", "Italy", "🇮🇹"],
    ["serie a", "Italy", "🇮🇹"],
    ["germany", "Germany", "🇩🇪"],
    ["bundesliga", "Germany", "🇩🇪"],
    ["france", "France", "🇫🇷"],
    ["ligue 1", "France", "🇫🇷"],
    ["portugal", "Portugal", "🇵🇹"],
    ["primeira liga", "Portugal", "🇵🇹"],
    ["netherlands", "Netherlands", "🇳🇱"],
    ["eredivisie", "Netherlands", "🇳🇱"],
    ["turkey", "Turkey", "🇹🇷"],
    ["super lig", "Turkey", "🇹🇷"],
    ["brazil", "Brazil", "🇧🇷"],
    ["argentina", "Argentina", "🇦🇷"],
    ["saudi", "Saudi Arabia", "🇸🇦"],
    ["usa", "United States", "🇺🇸"],
    ["mls", "United States", "🇺🇸"],
    ["belgium", "Belgium", "🇧🇪"],
    ["scotland", "Scotland", "🏴󠁧󠁢󠁳󠁣󠁴󠁿"],
    ["greece", "Greece", "🇬🇷"],
    ["egypt", "Egypt", "🇪🇬"],
    ["south africa", "South Africa", "🇿🇦"],
    ["morocco", "Morocco", "🇲🇦"],
    ["nigeria", "Nigeria", "🇳🇬"],
    ["kenya", "Kenya", "🇰🇪"],
    ["japan", "Japan", "🇯🇵"],
    ["mexico", "Mexico", "🇲🇽"],
    ["uefa", "Europe (UEFA)", "🏆"],
    ["champions league", "Europe (UEFA)", "🏆"],
    ["caf", "Africa (CAF)", "🌍"],
  ];
  const match = known.find(([needle]) => name.includes(needle));
  return match ? { name: match[1], flag: match[2] } : { name: "International", flag: "🌍" };
};

function dateKey(date) {
  const d = new Date(date);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

function selectedDateKey() {
  if (state.date.startsWith("custom:")) return state.date.slice(7);
  const d = new Date();
  if (state.date === "tomorrow") d.setDate(d.getDate() + 1);
  if (state.date === "dat2") d.setDate(d.getDate() + 2);
  if (state.date === "sunday") d.setDate(d.getDate() + ((7 - d.getDay()) % 7));
  return dateKey(d);
}

function setDayAfterTomorrowLabel() {
  const btn = $("day-after-tomorrow");
  if (!btn) return;
  const d = new Date();
  d.setDate(d.getDate() + 2);
  const label = d.toLocaleDateString([], { weekday: "long" });
  btn.textContent = label;
}

/* Comprehensive country list: popular/known leagues first, then alphabetical. */
const POPULAR_COUNTRIES = [
  ["Ethiopia", "🇪🇹"],
  ["England", "🇬🇧"],
  ["Spain", "🇪🇸"],
  ["Italy", "🇮🇹"],
  ["Germany", "🇩🇪"],
  ["France", "🇫🇷"],
  ["Portugal", "🇵🇹"],
  ["Netherlands", "🇳🇱"],
  ["Brazil", "🇧🇷"],
  ["Argentina", "🇦🇷"],
  ["Belgium", "🇧🇪"],
  ["Turkey", "🇹🇷"],
  ["Saudi Arabia", "🇸🇦"],
  ["United States", "🇺🇸"],
  ["Mexico", "🇲🇽"],
  ["Japan", "🇯🇵"],
  ["Europe (UEFA)", "🏆"],
  ["Africa (CAF)", "🌍"],
];
const POPULAR_COUNTRY_RANK = new Map(
  POPULAR_COUNTRIES.map(([name], index) => [name, index])
);

const ALL_COUNTRIES = [
  ...POPULAR_COUNTRIES,
  ["Afghanistan", "🇦🇫"],
  ["Albania", "🇦🇱"],
  ["Algeria", "🇩🇿"],
  ["Andorra", "🇦🇩"],
  ["Angola", "🇦🇴"],
  ["Antigua and Barbuda", "🇦🇬"],
  ["Armenia", "🇦🇲"],
  ["Australia", "🇦🇺"],
  ["Austria", "🇦🇹"],
  ["Azerbaijan", "🇦🇿"],
  ["Bahamas", "🇧🇸"],
  ["Bahrain", "🇧🇭"],
  ["Bangladesh", "🇧🇩"],
  ["Barbados", "🇧🇧"],
  ["Belarus", "🇧🇾"],
  ["Belize", "🇧🇿"],
  ["Benin", "🇧🇯"],
  ["Bhutan", "🇧🇹"],
  ["Bolivia", "🇧🇴"],
  ["Bosnia and Herzegovina", "🇧🇦"],
  ["Botswana", "🇧🇼"],
  ["Brunei", "🇧🇳"],
  ["Bulgaria", "🇧🇬"],
  ["Burkina Faso", "🇧🇫"],
  ["Burundi", "🇧🇮"],
  ["Cambodia", "🇰🇭"],
  ["Cameroon", "🇨🇲"],
  ["Canada", "🇨🇦"],
  ["Cape Verde", "🇨🇻"],
  ["Central African Republic", "🇨🇫"],
  ["Chad", "🇹🇩"],
  ["Chile", "🇨🇱"],
  ["China", "🇨🇳"],
  ["Colombia", "🇨🇴"],
  ["Comoros", "🇰🇲"],
  ["Congo", "🇨🇬"],
  ["Costa Rica", "🇨🇷"],
  ["Croatia", "🇭🇷"],
  ["Cuba", "🇨🇺"],
  ["Cyprus", "🇨🇾"],
  ["Czech Republic", "🇨🇿"],
  ["Denmark", "🇩🇰"],
  ["Djibouti", "🇩🇯"],
  ["Dominican Republic", "🇩🇴"],
  ["Ecuador", "🇪🇨"],
  ["Egypt", "🇪🇬"],
  ["El Salvador", "🇸🇻"],
  ["Equatorial Guinea", "🇬🇶"],
  ["Eritrea", "🇪🇷"],
  ["Estonia", "🇪🇪"],
  ["Eswatini", "🇸🇿"],
  ["Fiji", "🇫🇯"],
  ["Finland", "🇫🇮"],
  ["Gabon", "🇬🇦"],
  ["Gambia", "🇬🇲"],
  ["Georgia", "🇬🇪"],
  ["Ghana", "🇬🇭"],
  ["Greece", "🇬🇷"],
  ["Grenada", "🇬🇩"],
  ["Guatemala", "🇬🇹"],
  ["Guinea", "🇬🇳"],
  ["Guinea-Bissau", "🇬🇼"],
  ["Guyana", "🇬🇾"],
  ["Haiti", "🇭🇹"],
  ["Honduras", "🇭🇳"],
  ["Hungary", "🇭🇺"],
  ["Iceland", "🇮🇸"],
  ["India", "🇮🇳"],
  ["Indonesia", "🇮🇩"],
  ["Iran", "🇮🇷"],
  ["Iraq", "🇮🇶"],
  ["Ireland", "🇮🇪"],
  ["Israel", "🇮🇱"],
  ["Ivory Coast", "🇨🇮"],
  ["Jamaica", "🇯🇲"],
  ["Jordan", "🇯🇴"],
  ["Kazakhstan", "🇰🇿"],
  ["Kenya", "🇰🇪"],
  ["Kuwait", "🇰🇼"],
  ["Kyrgyzstan", "🇰🇬"],
  ["Laos", "🇱🇦"],
  ["Latvia", "🇱🇻"],
  ["Lebanon", "🇱🇧"],
  ["Lesotho", "🇱🇸"],
  ["Liberia", "🇱🇷"],
  ["Libya", "🇱🇾"],
  ["Liechtenstein", "🇱🇮"],
  ["Lithuania", "🇱🇹"],
  ["Luxembourg", "🇱🇺"],
  ["Madagascar", "🇲🇬"],
  ["Malawi", "🇲🇼"],
  ["Malaysia", "🇲🇾"],
  ["Maldives", "🇲🇻"],
  ["Mali", "🇲🇱"],
  ["Malta", "🇲🇹"],
  ["Mauritania", "🇲🇷"],
  ["Mauritius", "🇲🇺"],
  ["Moldova", "🇲🇩"],
  ["Monaco", "🇲🇨"],
  ["Mongolia", "🇲🇳"],
  ["Montenegro", "🇲🇪"],
  ["Morocco", "🇲🇦"],
  ["Mozambique", "🇲🇿"],
  ["Myanmar", "🇲🇲"],
  ["Namibia", "🇳🇦"],
  ["Nepal", "🇳🇵"],
  ["New Zealand", "🇳🇿"],
  ["Nicaragua", "🇳🇮"],
  ["Niger", "🇳🇪"],
  ["Nigeria", "🇳🇬"],
  ["North Macedonia", "🇲🇰"],
  ["Norway", "🇳🇴"],
  ["Oman", "🇴🇲"],
  ["Pakistan", "🇵🇰"],
  ["Palestine", "🇵🇸"],
  ["Panama", "🇵🇦"],
  ["Papua New Guinea", "🇵🇬"],
  ["Paraguay", "🇵🇾"],
  ["Peru", "🇵🇪"],
  ["Philippines", "🇵🇭"],
  ["Poland", "🇵🇱"],
  ["Qatar", "🇶🇦"],
  ["Romania", "🇷🇴"],
  ["Russia", "🇷🇺"],
  ["Rwanda", "🇷🇼"],
  ["Saint Kitts and Nevis", "🇰🇳"],
  ["Saint Lucia", "🇱🇨"],
  ["Saint Vincent and the Grenadines", "🇻🇨"],
  ["Samoa", "🇼🇸"],
  ["San Marino", "🇸🇲"],
  ["Sao Tome and Principe", "🇸🇹"],
  ["Senegal", "🇸🇳"],
  ["Serbia", "🇷🇸"],
  ["Seychelles", "🇸🇨"],
  ["Sierra Leone", "🇸🇱"],
  ["Singapore", "🇸🇬"],
  ["Slovakia", "🇸🇰"],
  ["Slovenia", "🇸🇮"],
  ["Solomon Islands", "🇸🇧"],
  ["Somalia", "🇸🇴"],
  ["South Africa", "🇿🇦"],
  ["South Korea", "🇰🇷"],
  ["South Sudan", "🇸🇸"],
  ["Sri Lanka", "🇱🇰"],
  ["Sudan", "🇸🇩"],
  ["Suriname", "🇸🇷"],
  ["Sweden", "🇸🇪"],
  ["Switzerland", "🇨🇭"],
  ["Syria", "🇸🇾"],
  ["Taiwan", "🇹🇼"],
  ["Tajikistan", "🇹🇯"],
  ["Tanzania", "🇹🇿"],
  ["Thailand", "🇹🇭"],
  ["Timor-Leste", "🇹🇱"],
  ["Togo", "🇹🇬"],
  ["Tonga", "🇹🇴"],
  ["Trinidad and Tobago", "🇹🇹"],
  ["Tunisia", "🇹🇳"],
  ["Turkmenistan", "🇹🇲"],
  ["Uganda", "🇺🇬"],
  ["Ukraine", "🇺🇦"],
  ["United Arab Emirates", "🇦🇪"],
  ["Uruguay", "🇺🇾"],
  ["Uzbekistan", "🇺🇿"],
  ["Vanuatu", "🇻🇺"],
  ["Vatican City", "🇻🇦"],
  ["Venezuela", "🇻🇪"],
  ["Vietnam", "🇻🇳"],
  ["Yemen", "🇾🇪"],
  ["Zambia", "🇿🇲"],
  ["Zimbabwe", "🇿🇼"],
];

const COUNTRY_FLAG_MAP = Object.fromEntries(ALL_COUNTRIES);
// Longest-first so country names nested in others (Nigeria/Niger) resolve correctly.
const COUNTRY_NAME_LOOKUP = Object.keys(COUNTRY_FLAG_MAP).sort((a, b) => b.length - a.length);

/* Full country picker: every country we know about is listed (popular ones
   first), so the filter is complete even before fixtures finish loading. */
function populateCountries() {
  const select = $("country-filter");
  if (!select) return;
  const previous = state.country;
  const options = ALL_COUNTRIES
    .map(([name, flag]) => `<option value="${esc(name)}">${flag} ${esc(name)}</option>`)
    .join("");
  select.innerHTML = '<option value="all">🌍 All Countries</option>' + options;
  if (previous && [...select.options].some((o) => o.value === previous)) {
    select.value = previous;
  } else {
    select.value = "all";
    state.country = "all";
  }
}

/* Builds the quick "football type" picker: the curated top competitions first,
   then every league the loaded feed offers, so each option opens real games. */
function populateSportFilter() {
  const select = $("sport-filter");
  if (!select) return;
  const seen = new Set();
  const names = [];
  const push = (name) => {
    if (!name || seen.has(name)) return;
    seen.add(name);
    names.push(name);
  };
  TOP_FOOTBALL_LEAGUES.forEach(push);
  [...state.leagues].sort((a, b) => a.localeCompare(b)).forEach(push);
  const options = names
    .map((name) => `<option value="${esc(name)}">${countryForLeague(name).flag} ${esc(name)}</option>`)
    .join("");
  select.innerHTML = '<option value="all">⚽ All Football</option>' + options;
  select.value = names.includes(state.league) ? state.league : "all";
}

function filteredMatches() {
  let rows = [...state.matches];
  if (state.section === "favorites") rows = rows.filter((m) => favorites.has(String(m.id)));
  if (state.section === "live") return [];
  if (state.league !== "all") rows = rows.filter((m) => leagueMatches(m.league, state.league));
  if (state.country !== "all") rows = rows.filter((m) => countryForLeague(m.league).name === state.country);
  if (state.date !== "all") rows = rows.filter((m) => dateKey(m.kickoff_at) === selectedDateKey());
  if (state.search.trim()) {
    const term = state.search.trim().toLowerCase();
    rows = rows.filter((m) => `${m.home_team} ${m.away_team} ${m.league}`.toLowerCase().includes(term));
  }
  rows.sort((a, b) => {
    if (state.feed === "popular") {
      const rank = popularLeagueRank(a.league) - popularLeagueRank(b.league);
      if (rank) return rank;
    }
    return new Date(a.kickoff_at) - new Date(b.kickoff_at);
  });
  if (state.topMatches) rows = rows.slice(0, 10);
  return rows;
}

function marketTypeForMode() {
  if (state.marketMode === "double-chance") return ["DOUBLE_CHANCE"];
  if (state.marketMode === "over-under") return ["OVER_UNDER"];
  if (state.marketMode === "btts") return ["BTTS"];
  return ["1X2"];
}

function marketLabel(key) {
  const known = ({
    HOME: "Home", DRAW: "Draw", AWAY: "Away",
    "1": "1", X: "X", "2": "2",
    "1X": "1X", "12": "12", "X2": "X2",
    YES: "GG (Yes)", NO: "NG (No)",
    "OVER_2.5": "O 2.5", "UNDER_2.5": "U 2.5",
  })[key];
  if (known) return known;
  const line = String(key).match(/^(OVER|UNDER)_(.+)$/);
  if (line) return `${line[1] === "OVER" ? "Over" : "Under"} ${line[2]}`;
  return String(key).replaceAll("_", " ");
}

/* Market group names shown on the match page. Anything not listed falls back
   to a title-cased type ("CORRECT_SCORE" -> "Correct Score"). */
const MARKET_GROUP_LABELS = {
  "1X2": "1X2",
  BTTS: "BTTS",
  OVER_UNDER: "Over/Under",
  DOUBLE_CHANCE: "Double Chance",
  CORRECT_SCORE: "Correct Score",
  HANDICAP: "Handicap",
  ODD_EVEN: "Odd/Even",
};

function marketGroupLabel(type) {
  return MARKET_GROUP_LABELS[type] || String(type)
    .replaceAll("_", " ")
    .toLowerCase()
    .replace(/\b\w/g, (char) => char.toUpperCase());
}

function selectedMarkets(match) {
  const data = marketCache.get(String(match.id));
  if (!data) return [];
  for (const type of marketTypeForMode()) {
    if (data.markets[type]) {
      if (type === "OVER_UNDER") {
        return data.markets[type].filter((m) => m.selection_key.endsWith("_2.5"));
      }
      return data.markets[type];
    }
  }
  return [];
}

function makeOddsButton(match, market) {
  const button = document.createElement("button");
  button.className = "odds-button";
  button.type = "button";
  button.dataset.marketId = market.id;
  button.textContent = market.odds;
  button.setAttribute("aria-label", `${marketLabel(market.selection_key)} odds ${market.odds}`);
  if (isInSlip(market.id)) button.classList.add("selected");
  button.addEventListener("click", (event) => {
    event.stopPropagation();
    addToSlip({
      ...market,
      match,
      label: marketLabel(market.selection_key),
    });
  });
  return button;
}

function makeMatchRow(match) {
  const row = document.createElement("div");
  row.className = "match-row";
  row.dataset.matchId = match.id;
  const d = new Date(match.kickoff_at);
  const time = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  const odds = selectedMarkets(match);
  const info = document.createElement("div");
  info.className = "match-info match-open";
  info.setAttribute("role", "button");
  info.setAttribute("tabindex", "0");
  info.setAttribute("aria-label", `View markets for ${match.home_team} versus ${match.away_team}`);
  info.innerHTML = `<div class="match-time">${esc(time)} &nbsp; ${esc(d.toLocaleDateString([], { day: "2-digit", month: "2-digit" }))}</div>
    <div class="match-teams">${esc(match.home_team)}<br>${esc(match.away_team)}</div>`;
  const openMatch = () => navigate("match", { detailMatchId: String(match.id) });
  row.addEventListener("click", openMatch);
  info.addEventListener("click", (event) => {
    event.stopPropagation();
    openMatch();
  });
  info.addEventListener("keydown", (event) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      openMatch();
    }
  });
  row.appendChild(info);

  const keys = state.marketMode === "double-chance" ? ["1X", "12", "X2"] : ["HOME", "DRAW", "AWAY"];
  for (const key of keys) {
    const market = odds.find((o) => o.selection_key === key);
    if (market) row.appendChild(makeOddsButton(match, market));
    else {
      const unavailable = document.createElement("button");
      unavailable.className = "odds-button";
      unavailable.type = "button";
      unavailable.textContent = marketCache.has(String(match.id)) ? "—" : "…";
      unavailable.disabled = true;
      row.appendChild(unavailable);
    }
  }

  const extra = document.createElement("button");
  extra.className = "more-odds";
  extra.type = "button";
  const allMarkets = marketCache.get(String(match.id))?.markets || {};
  const count = Object.values(allMarkets).reduce((sum, items) => sum + items.length, 0);
  extra.textContent = `+${count}`;
  extra.setAttribute("aria-label", `View all ${count} markets for ${match.home_team} versus ${match.away_team}`);
  extra.addEventListener("click", (event) => {
    event.stopPropagation();
    navigate("match", { detailMatchId: String(match.id) });
  });
  row.appendChild(extra);
  return row;
}

async function loadMatchMarkets(match, refresh = true) {
  const id = String(match.id);
  if (marketCache.has(id)) return;
  try {
    marketCache.set(id, await api(`/api/matches/${match.id}/markets`));
    if (refresh && (state.tab === "sports" || state.tab === "search")) renderMatchList();
  } catch (err) {
    marketCache.set(id, { markets: {}, error: err.message });
  }
}

function syncChromeVisibility() {
  document.body.classList.toggle("fixture-first", state.tab === "sports" || state.tab === "match");
  $("winner-ticker")?.classList.add("hidden");
  $("hero-banner")?.classList.add("hidden");
  $("top-games-section")?.classList.add("hidden");
  $("booking-code-input")?.closest(".booking-bar")?.classList.add("hidden");
  document.querySelector(".filters")?.classList.toggle("hidden", state.tab !== "sports" && state.tab !== "search");
}

function renderMatchList() {
  syncChromeVisibility();
  if (state.section === "live") {
    renderLive();
    return;
  }
  const matches = filteredMatches();
  view.replaceChildren();

  if (state.leaguePage && state.league !== "all") {
    const c = countryForLeague(state.league);
    const bar = document.createElement("div");
    bar.className = "league-page-header";
    bar.innerHTML = `<button type="button" class="league-back-btn" aria-label="Back">←</button>
      <div class="league-page-title"><span>⚽</span><span>${c.flag}</span><span>${esc(state.league)}</span></div>
      <span class="league-page-count">${matches.length} matches</span>`;
    bar.querySelector(".league-back-btn").addEventListener("click", goBack);
    view.appendChild(bar);
  }

  if (!matches.length) {
    const message = state.section === "favorites"
      ? "No favorite matches yet. Tap the star beside a match to save it."
      : state.search ? "No matches found. Try another team or league." : "No matches for these filters.";
    const empty = document.createElement("div");
    empty.className = "empty-state";
    empty.textContent = message;
    view.appendChild(empty);
    return;
  }
  const grouped = new Map();
  for (const match of matches) {
    const league = match.league || "Football";
    if (!grouped.has(league)) grouped.set(league, []);
    grouped.get(league).push(match);
  }
  const orderedGroups = [...grouped.entries()];
  if (state.feed === "popular") {
    orderedGroups.sort(([a], [b]) =>
      popularLeagueRank(a) - popularLeagueRank(b) || a.localeCompare(b)
    );
  }
  for (const [league, leagueMatches] of orderedGroups) {
    const section = document.createElement("section");
    section.className = "league-section";
    const open = expandedLeagues.has(league);
    const country = countryForLeague(league);
    const heading = document.createElement("button");
    heading.className = "league-heading";
    heading.type = "button";
    heading.innerHTML = `<span class="league-icon">⚽</span><span class="league-country">${country.flag}</span>
      <span class="league-name">${esc(league)}<small class="league-country-name">${esc(country.name)}</small></span>
      <span class="league-count">${leagueMatches.length}</span>
      <span class="league-chevron">${open ? "⌃" : "⌄"}</span>`;
    const star = document.createElement("span");
    star.className = `league-star ${leagueMatches.every((m) => favorites.has(String(m.id))) ? "favorite" : ""}`;
    star.textContent = "☆";
    star.setAttribute("role", "button");
    star.setAttribute("aria-label", "Favorite all matches in this league");
    star.addEventListener("click", (event) => {
      event.stopPropagation();
      const allSaved = leagueMatches.every((m) => favorites.has(String(m.id)));
      leagueMatches.forEach((m) => allSaved ? favorites.delete(String(m.id)) : favorites.add(String(m.id)));
      localStorage.setItem("fb_favorites", JSON.stringify([...favorites]));
      renderMatchList();
    });
    heading.appendChild(star);
    heading.addEventListener("click", async () => {
      if (open) expandedLeagues.delete(league);
      else {
        expandedLeagues.add(league);
        renderMatchList();
        await Promise.all(leagueMatches.map(loadMatchMarkets));
      }
      renderMatchList();
    });
    section.appendChild(heading);
    if (open) {
      const body = document.createElement("div");
      body.className = "league-matches";
      const header = document.createElement("div");
      header.className = "market-head";
      const cols = state.marketMode === "double-chance"
        ? "<span>1X</span><span>12</span><span>X2</span>"
        : state.marketMode === "over-under"
          ? "<span>O2.5</span><span>U2.5</span><span></span>"
          : state.marketMode === "btts"
            ? "<span>GG</span><span>NG</span><span></span>"
            : "<span>1</span><span>X</span><span>2</span>";
      header.innerHTML = `<span></span>${cols}<span></span>`;
      body.appendChild(header);
      leagueMatches.forEach((match) => body.appendChild(makeMatchRow(match)));
      section.appendChild(body);
    }
    view.appendChild(section);
  }
  if (state.matchTotal > state.matches.length && !state.topMatches) {
    const more = document.createElement("button");
    more.type = "button";
    more.className = "load-more-matches";
    more.textContent = `Load more matches (${state.matches.length} of ${state.matchTotal})`;
    more.addEventListener("click", loadMoreMatches);
    view.appendChild(more);
  }
}

async function renderMatches() {
  view.innerHTML = '<div class="loading">Loading matches…</div>';
  const [data, leaguesData] = await Promise.all([
    api("/api/matches"),
    api("/api/leagues").catch(() => ({ items: [] })),
  ]);
  state.matches = data.items || [];
  state.matchTotal = Number(data.total || state.matches.length);
  state.matchPage = Number(data.page || 0);
  state.matchPageSize = Number(data.page_size || 20);
  state.leagues = (leaguesData.items || []).map((item) => item.name);
  populateCountries();
  populateSportFilter();
  [...new Set(state.matches.map((match) => match.league || "Football"))]
    .forEach((league) => expandedLeagues.add(league));
  renderMatchList();
  await Promise.all(state.matches.map((match) => loadMatchMarkets(match, false)));
  renderMatchList();
}

async function loadMoreMatches() {
  if (state.matches.length >= state.matchTotal) return;
  const button = view.querySelector(".load-more-matches");
  if (button) {
    button.disabled = true;
    button.textContent = "Loading matches…";
  }
  try {
    const nextPage = state.matchPage + 1;
    const data = await api(`/api/matches?page=${nextPage}`);
    const newMatches = data.items || [];
    state.matches.push(...newMatches);
    state.matchPage = Number(data.page || nextPage);
    state.matchTotal = Number(data.total || state.matchTotal);
    [...new Set(newMatches.map((match) => match.league || "Football"))]
      .forEach((league) => expandedLeagues.add(league));
    populateCountries();
    populateSportFilter();
    renderMatchList();
    await Promise.all(newMatches.map((match) => loadMatchMarkets(match, false)));
    renderMatchList();
  } catch (err) {
    if (button) {
      button.disabled = false;
      button.textContent = err.message || "Could not load more matches";
    }
  }
}

async function renderMatchDetails() {
  syncChromeVisibility();
  const id = String(state.detailMatchId || "");
  if (!id) {
    goBack();
    return;
  }
  view.innerHTML = '<div class="loading">Loading match markets…</div>';
  let data = marketCache.get(id);
  if (!data) {
    try {
      data = await api(`/api/matches/${encodeURIComponent(id)}/markets`);
      marketCache.set(id, data);
    } catch (err) {
      view.innerHTML = `<div class="empty-state">${esc(err.message)}</div>`;
      return;
    }
  }
  const match = data.match || state.matches.find((item) => String(item.id) === id);
  if (!match) {
    view.innerHTML = '<div class="empty-state">Match details are not available.</div>';
    return;
  }

  const kickoff = new Date(match.kickoff_at);
  const page = document.createElement("section");
  page.className = "match-details-page";
  page.innerHTML = `<header class="match-details-head">
      <button type="button" class="match-detail-back" aria-label="Go back">←</button>
      <div class="match-details-league">${esc(match.league || "Football")} <span>⌄</span></div>
      <div class="match-details-date">${esc(kickoff.toLocaleDateString([], { day: "2-digit", month: "2-digit", year: "2-digit" }))} · ${esc(kickoff.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }))}</div>
      <div class="match-details-teams"><strong>${esc(match.home_team)}</strong><span>vs</span><strong>${esc(match.away_team)}</strong></div>
    </header>
    <div class="detail-market-search"><input type="search" placeholder="Search market..." aria-label="Search markets" /><span>⌕</span></div>
    <div class="detail-market-categories" role="tablist" aria-label="Market categories"></div>
    <div class="detail-market-groups"></div>`;
  view.replaceChildren(page);
  page.querySelector(".match-detail-back").addEventListener("click", goBack);

  const searchInput = page.querySelector(".detail-market-search input");
  const categoryBar = page.querySelector(".detail-market-categories");
  const groupsContainer = page.querySelector(".detail-market-groups");
  const marketGroups = Object.entries(data.markets || {});

  // Fixed chip row: the headline buckets first, then the per-stat markets.
  // Each chip counts the selections it would show, so a category lights up as
  // soon as the odds feed starts carrying those markets.
  const MARKET_CATEGORIES = [
    { value: "All", label: "All", pattern: null },
    { value: "Popular", label: "Popular", pattern: /1X2|BTTS|DOUBLE_CHANCE/ },
    { value: "Result", label: "Result", pattern: /1X2|RESULT|DOUBLE_CHANCE/ },
    { value: "Goals", label: "Goals", pattern: /OVER_UNDER|GOAL|BTTS|CORRECT_SCORE|ODD_EVEN/ },
    { value: "Halves", label: "Halves", pattern: /HALF|HT/ },
    { value: "Combos", label: "Combos", pattern: /COMBO|MULTI/ },
    { value: "Corners", label: "Corners", pattern: /CORNER/ },
    { value: "Bookings", label: "Bookings", pattern: /BOOKING|CARD/ },
    { value: "Shots", label: "Shots", pattern: /SHOT/ },
    { value: "Players", label: "Players", pattern: /PLAYER|SCORER/ },
  ];
  const patternFor = (value) =>
    (MARKET_CATEGORIES.find((category) => category.value === value) || {}).pattern;
  const countIn = (value) => {
    const pattern = patternFor(value);
    const types = pattern
      ? marketGroups.filter(([type]) => pattern.test(type))
      : marketGroups;
    return types.reduce((total, [, items]) => total + items.length, 0);
  };
  const categories = MARKET_CATEGORIES.map(({ value, label }) => ({
    value,
    label,
    count: countIn(value),
  }));
  let activeCategory = "All";

  const drawGroups = () => {
    categoryBar.replaceChildren();
    categories.forEach(({ value, label, count }) => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = `detail-category${activeCategory === value ? " active" : ""}`;
      button.innerHTML = `${esc(label)}<span class="detail-category-count">${count}</span>`;
      button.addEventListener("click", () => {
        activeCategory = value;
        drawGroups();
      });
      categoryBar.appendChild(button);
    });

    const term = searchInput.value.trim().toLowerCase();
    const pattern = patternFor(activeCategory);
    groupsContainer.replaceChildren();
    const visibleGroups = marketGroups.filter(([type, items]) => {
      if (pattern && !pattern.test(type)) return false;
      const content = `${type} ${items.map((item) =>
        `${marketLabel(item.selection_key)} ${item.line_value || ""}`
      ).join(" ")}`.toLowerCase();
      return !term || content.includes(term);
    });
    if (!visibleGroups.length) {
      // Don't blame the search box when the category itself is empty.
      const message = term
        ? "No markets match your search."
        : "No markets in this category yet.";
      groupsContainer.innerHTML = `<div class="empty-state">${message}</div>`;
      return;
    }
    visibleGroups.forEach(([type, items]) => {
      const group = document.createElement("section");
      group.className = "detail-market-group";
      const heading = document.createElement("button");
      heading.type = "button";
      heading.className = "detail-market-heading";
      heading.innerHTML = `<span>☆</span><strong>${esc(marketGroupLabel(type))}</strong><span>⌃</span>`;
      const grid = document.createElement("div");
      grid.className = "detail-market-grid";
      items.forEach((market) => {
        const button = makeOddsButton(match, market);
        button.classList.add("detail-odds-button");
        button.innerHTML = `<span>${esc(marketLabel(market.selection_key))}</span><b>${esc(market.odds)}</b>`;
        grid.appendChild(button);
      });
      heading.addEventListener("click", () => {
        grid.classList.toggle("hidden");
        heading.lastElementChild.textContent = grid.classList.contains("hidden") ? "⌄" : "⌃";
      });
      group.append(heading, grid);
      groupsContainer.appendChild(group);
    });
  };
  searchInput.addEventListener("input", drawGroups);
  drawGroups();
}

async function renderLive() {
  view.innerHTML = '<div class="loading">Loading live scores &amp; odds…</div>';
  let data;
  try {
    data = await api("/api/live");
  } catch (err) {
    view.innerHTML = `<div class="empty-state">${esc(err.message)}</div>`;
    return;
  }
  if (!data.items.length) {
    view.innerHTML = `<div class="empty-state">${esc(tr("noLive"))}</div>`;
    return;
  }
  view.replaceChildren();
  const marketPayloads = await Promise.all(
    data.items.map((m) => api(`/api/matches/${m.id}/markets`).catch(() => ({ markets: {} })))
  );
  data.items.forEach((m, idx) => {
    const card = document.createElement("article");
    card.className = "live-card";
    const country = countryForLeague(m.league);
    const minText = m.minute ? `${m.minute}'` : "LIVE";
    card.innerHTML = `<div class="live-head"><span class="live-badge">● ${esc(minText)}</span>
        <span class="meta">${country.flag} ${esc(m.league || "")}</span></div>
      <div class="live-teams"><span>${esc(m.home_team)}</span>
        <strong>${m.home_goals ?? 0} - ${m.away_goals ?? 0}</strong>
        <span>${esc(m.away_team)}</span></div>`;
    const m1x2 = marketPayloads[idx]?.markets?.["1X2"] || [];
    if (m1x2.length) {
      const oddsRow = document.createElement("div");
      oddsRow.className = "live-odds-row";
      m1x2.forEach((opt) => {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.dataset.marketId = opt.id;
        btn.className = `odds-btn ${isInSlip(opt.id) ? "selected" : ""}`;
        const short = opt.selection_key === "HOME" ? "1" : opt.selection_key === "DRAW" ? "X" : "2";
        btn.innerHTML = `<span>${short}</span><b>${esc(opt.odds)}</b>`;
        btn.addEventListener("click", () => addToSlip({
          id: opt.id,
          label: `${short} (Live)`,
          odds: opt.odds,
          match: m,
        }));
        oddsRow.appendChild(btn);
      });
      card.appendChild(oddsRow);
    }
    view.appendChild(card);
  });
}

function renderBetHistoryResults() {
  const results = $("bet-history-results");
  if (!results) return;
  const now = new Date();
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const query = betHistoryQuery.trim().toLowerCase();
  const items = betsHistoryItems.filter((bet) => {
    const status = String(bet.status || "").toUpperCase();
    if (!query) {
      if (betHistoryStatus === "OPEN" && status !== "PENDING") return false;
      if (betHistoryStatus === "SETTLED" && status === "PENDING") return false;
      if (["WON", "LOST", "CASHOUT", "CASHBACK"].includes(betHistoryStatus) &&
          status !== betHistoryStatus && !(betHistoryStatus === "CASHBACK" && Number(bet.cashback_amount) > 0)) {
        return false;
      }
    }
    if (query && !String(bet.id).toLowerCase().includes(query)) return false;
    if (!query && betHistoryDate !== "all") {
      const createdAt = new Date(bet.created_at);
      if (Number.isNaN(createdAt.getTime())) return false;
      const createdDay = new Date(createdAt.getFullYear(), createdAt.getMonth(), createdAt.getDate());
      if (betHistoryDate === "today" && createdDay.getTime() !== today.getTime()) return false;
      if (betHistoryDate === "yesterday") {
        const yesterday = new Date(today);
        yesterday.setDate(yesterday.getDate() - 1);
        if (createdDay.getTime() !== yesterday.getTime()) return false;
      }
      if (betHistoryDate === "week") {
        const weekAgo = new Date(today);
        weekAgo.setDate(weekAgo.getDate() - 6);
        if (createdDay < weekAgo || createdDay > today) return false;
      }
      if (betHistoryDate === "month") {
        const monthAgo = new Date(today);
        monthAgo.setDate(monthAgo.getDate() - 29);
        if (createdDay < monthAgo || createdDay > today) return false;
      }
    }
    return true;
  });
  results.replaceChildren();
  if (!items.length) {
    const empty = document.createElement("div");
    empty.className = "bet-history-empty";
    empty.innerHTML = `<span aria-hidden="true">⌕</span><p>${query ? "No bets match this ticket ID." : "No bets found"}</p>`;
    results.appendChild(empty);
    return;
  }
  for (const bet of items) {
    const card = document.createElement("article");
    card.className = "bet-card clickable";
    card.setAttribute("role", "button");
    card.setAttribute("tabindex", "0");
    const openBetDetail = () => navigate("bet", { detailBetId: String(bet.id) });
    card.addEventListener("click", openBetDetail);
    card.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        openBetDetail();
      }
    });
    const statusText = bet.status === "CASHOUT" && bet.cashout_amount
      ? `CASHED OUT · ${bet.cashout_amount} ETB` : String(bet.status || "").replaceAll("_", " ");
    card.innerHTML = `<div class="bet-card-title"><span>${esc(bet.match)}</span><span class="badge ${esc(bet.status)}">${esc(statusText)}</span></div>
      <div class="bet-ticket-id">Ticket ID <b>#${esc(bet.id)}</b></div>
      <div class="meta">${esc(bet.selection_key)} @ ${esc(bet.locked_odds)} · Stake ${esc(bet.stake)} ETB</div>
      <div class="meta">Potential return ${esc(bet.potential_payout)}</div>`;
    if (bet.status === "PENDING" && bet.cashout_offer) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "cashout-btn";
      btn.textContent = `💰 ${tr("cashout")} ${bet.cashout_offer} ETB`;
      btn.addEventListener("click", async (event) => {
        event.stopPropagation();
        btn.disabled = true;
        try {
          const res = await api(`/api/bets/${bet.id}/cashout`, { method: "POST" });
          setBalance(res.balance);
          openNotice("Cashout Successful", `Credited ${res.cashout_amount} ETB to your wallet.`);
          await renderBets();
        } catch (err) {
          openNotice("Cashout failed", err.message);
          btn.disabled = false;
        }
      });
      card.appendChild(btn);
    }
    results.appendChild(card);
  }
}

async function renderBetDetails() {
  syncChromeVisibility();
  const id = String(state.detailBetId || "");
  if (!id) {
    goBack();
    return;
  }
  view.innerHTML = '<div class="loading">Loading ticket…</div>';
  let bet;
  try {
    bet = await api(`/api/bets/${encodeURIComponent(id)}`);
  } catch (err) {
    view.innerHTML = `<div class="empty-state">${esc(err.message)}</div>`;
    return;
  }
  const placed = new Date(bet.created_at);
  const statusText = bet.status === "CASHOUT" && bet.cashout_amount
    ? `CASHED OUT · ${bet.cashout_amount} ETB`
    : String(bet.status || "").replaceAll("_", " ");
  const selections = Array.isArray(bet.selections) ? bet.selections : [];
  const selectionsHtml = selections.map((leg) => `
    <div class="bet-detail-leg">
      <div class="bet-detail-leg-match">${esc(leg.match)}</div>
      <div class="bet-detail-leg-line">
        <span>${esc(marketLabel(leg.selection_key))}${leg.line_value ? ` · ${esc(leg.line_value)}` : ""}</span>
        <b>${esc(leg.odds)}</b>
      </div>
      <span class="badge ${esc(leg.status)}">${esc(String(leg.status || "").replaceAll("_", " "))}</span>
    </div>`).join("");

  const page = document.createElement("section");
  page.className = "bet-detail-page";
  page.innerHTML = `<header class="bet-detail-head">
      <button type="button" class="match-detail-back" aria-label="Go back">←</button>
      <div class="bet-detail-heading">Ticket <b>#${esc(bet.id)}</b></div>
      <span class="badge ${esc(bet.status)}">${esc(statusText)}</span>
    </header>
    <div class="bet-detail-card">
      <div class="bet-detail-match">${esc(bet.match)}</div>
      <div class="bet-detail-row"><span>Stake</span><b>${esc(bet.stake)} ETB</b></div>
      <div class="bet-detail-row"><span>Total odds</span><b>${esc(bet.locked_odds)}</b></div>
      <div class="bet-detail-row"><span>Potential return</span><b>${esc(bet.potential_payout)} ETB</b></div>
      <div class="bet-detail-row"><span>Placed</span><b>${esc(placed.toLocaleString([], { day: "2-digit", month: "2-digit", year: "2-digit", hour: "2-digit", minute: "2-digit" }))}</b></div>
    </div>
    ${selections.length ? `<h2 class="bet-detail-sub">Selections (${selections.length})</h2><div class="bet-detail-legs">${selectionsHtml}</div>` : ""}`;
  view.replaceChildren(page);
  page.querySelector(".match-detail-back").addEventListener("click", goBack);

  if (bet.status === "PENDING" && bet.cashout_offer) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "cashout-btn";
    btn.textContent = `💰 ${tr("cashout")} ${bet.cashout_offer} ETB`;
    btn.addEventListener("click", async () => {
      btn.disabled = true;
      try {
        const res = await api(`/api/bets/${bet.id}/cashout`, { method: "POST" });
        setBalance(res.balance);
        openNotice("Cashout Successful", `Credited ${res.cashout_amount} ETB to your wallet.`);
        await renderBetDetails();
      } catch (err) {
        openNotice("Cashout failed", err.message);
        btn.disabled = false;
      }
    });
    page.appendChild(btn);
  }
}

async function renderBets() {
  view.innerHTML = `<section class="bet-history-page" aria-label="My bets and bet history">
    <h1 class="bet-history-heading"><span aria-hidden="true">▤</span> My Bets</h1>
    <form class="ticket-lookup" id="ticket-lookup">
      <label class="ticket-search"><span aria-hidden="true">⌕</span>
        <input id="ticket-search-input" type="search" placeholder="Ticket or coupon ID" autocomplete="off" />
      </label>
      <button class="ticket-check-button" type="submit">Check</button>
    </form>
    <div class="bet-status-filters" role="group" aria-label="Filter bets by status">
      ${[["ALL", "All", "◉"], ["OPEN", "Open", "◷"], ["SETTLED", "Settled", "♜"], ["WON", "Won", "♜"], ["LOST", "Lost", "⊗"], ["CASHOUT", "Cashed Out", "↗"], ["CASHBACK", "Cashback", "%"]]
        .map(([value, label, icon]) => `<button type="button" class="bet-status-chip${betHistoryStatus === value ? " active" : ""}" data-bet-status="${value}" aria-pressed="${betHistoryStatus === value}"><span class="bet-chip-icon" aria-hidden="true">${icon}</span>${label}</button>`).join("")}
    </div>
    <label class="bet-history-date-label" for="bet-history-date"><span aria-hidden="true">▦</span>
      <select id="bet-history-date" aria-label="Filter bets by date">
        <option value="today">Today</option><option value="yesterday">Yesterday</option>
        <option value="week">Last 7 days</option><option value="month">Last 30 days</option><option value="all">All time</option>
      </select><span aria-hidden="true">⌄</span>
    </label>
    <div id="bet-history-results" class="bet-history-results"><div class="loading">Loading your bets…</div></div>
  </section>`;
  $("bet-history-date").value = betHistoryDate;
  $("ticket-search-input").value = betHistoryQuery;
  $("ticket-lookup").addEventListener("submit", async (event) => {
    event.preventDefault();
    betHistoryQuery = $("ticket-search-input").value.trim().replace(/^#/, "");
    const check = document.querySelector(".ticket-check-button");
    check.disabled = true;
    try {
      const path = betHistoryQuery
        ? `/api/bets?ticket_id=${encodeURIComponent(betHistoryQuery)}`
        : "/api/bets";
      const data = await api(path);
      betsHistoryItems = data.items || [];
      renderBetHistoryResults();
    } catch (err) {
      openNotice("Ticket lookup failed", err.message);
    } finally {
      check.disabled = false;
    }
  });
  document.querySelectorAll("[data-bet-status]").forEach((button) => {
    button.addEventListener("click", () => {
      betHistoryStatus = button.dataset.betStatus;
      document.querySelectorAll("[data-bet-status]").forEach((chip) => {
        const active = chip === button;
        chip.classList.toggle("active", active);
        chip.setAttribute("aria-pressed", String(active));
      });
      renderBetHistoryResults();
    });
  });
  $("bet-history-date").addEventListener("change", (event) => {
    betHistoryDate = event.target.value;
    renderBetHistoryResults();
  });
  try {
    const path = betHistoryQuery
      ? `/api/bets?ticket_id=${encodeURIComponent(betHistoryQuery)}`
      : "/api/bets";
    const data = await api(path);
    betsHistoryItems = data.items || [];
    renderBetHistoryResults();
  } catch (err) {
    view.innerHTML = `<div class="empty-state">${esc(err.message)}</div>`;
    throw err;
  }
}

async function renderLeaderboard() {
  view.innerHTML = '<div class="loading">Loading leaderboard…</div>';
  const data = await api("/api/leaderboard");
  if (!data.items.length) {
    view.innerHTML = '<div class="empty-state">No players ranked yet.</div>';
    return;
  }
  view.replaceChildren();
  for (const row of data.items) {
    const card = document.createElement("article");
    card.className = "bet-card leaderboard-row";
    card.innerHTML = `<div class="bet-card-title"><span><b class="rank">#${row.rank}</b> ${esc(row.name)}${row.username ? ` <small>@${esc(row.username)}</small>` : ""}</span>
        <span>${esc(row.winnings)}</span></div>
      <div class="meta">Total winnings · balance ${esc(row.balance)}</div>`;
    view.appendChild(card);
  }
}

async function renderProfile() {
  view.innerHTML = '<div class="loading">Loading profile…</div>';
  const [me, ledger, stats] = await Promise.all([
    api("/api/me"), api("/api/ledger"), api("/api/profile/stats"),
  ]);
  setBalance(me.balance, me.currency);
  const entries = ledger.items || [];
  const net = Number(stats.net);
  view.innerHTML = `<section class="profile-card"><h2 class="profile-overview-title">${language === "am" ? "የመለያ ማጠቃለያ" : "Account overview"}</h2>
    <p class="profile-overview-copy">${language === "am" ? "ቀሪ ሂሳብዎን፣ የውርርድ ውጤትዎን እና የቦርሳ እንቅስቃሴዎን ይመልከቱ።" : "Balance, betting results, and wallet activity."}</p>
    <div class="profile-avatar">♙</div>
    <h2>${esc(me.first_name || me.username || "Player")}</h2><p class="meta">${me.username ? `@${esc(me.username)}` : "Football Bets account"}</p>
    <div class="profile-balance">${esc(me.balance)} ${esc(me.currency)}</div>
    <div class="stat-grid">
      <div class="stat"><small>Bets</small><strong>${stats.total}</strong></div>
      <div class="stat"><small>Win rate</small><strong>${stats.win_rate}%</strong></div>
      <div class="stat"><small>Staked</small><strong>${esc(stats.staked)}</strong></div>
      <div class="stat"><small>Net</small><strong class="${net >= 0 ? "pos" : "neg"}">${net >= 0 ? "+" : ""}${esc(stats.net)}</strong></div>
    </div>
    <div class="profile-actions"><button class="btn primary" id="profile-bets">My Bets</button><button class="btn ghost" id="profile-wallet">Wallet activity</button><button class="btn ghost" id="profile-leaderboard">Leaderboard</button></div>
    <h3>Recent activity</h3><div id="profile-ledger"></div></section>`;
  $("profile-bets").addEventListener("click", () => navigate("mybets"));
  $("profile-wallet").addEventListener("click", openWallet);
  $("profile-leaderboard").addEventListener("click", () => navigate("leaderboard"));
  const list = $("profile-ledger");
  if (!entries.length) list.innerHTML = '<div class="meta">No wallet activity yet.</div>';
  else entries.slice(0, 8).forEach((entry) => {
    const line = document.createElement("div");
    line.className = "ledger-line";
    line.innerHTML = `<span>${esc(entry.entry_type.replaceAll("_", " "))}</span><b>${Number(entry.amount) > 0 ? "+" : ""}${esc(entry.amount)}</b>`;
    list.appendChild(line);
  });
}

async function renderTransactions() {
  view.innerHTML = '<div class="loading">Loading transactions…</div>';
  const data = await api("/api/ledger");
  if (!data.items.length) {
    view.innerHTML = '<div class="empty-state">No wallet transactions yet.</div>';
    return;
  }
  view.replaceChildren();
  for (const entry of data.items) {
    const card = document.createElement("article");
    card.className = "bet-card";
    card.innerHTML = `<div class="bet-card-title">${esc(entry.entry_type.replaceAll("_", " "))}<span>${Number(entry.amount) > 0 ? "+" : ""}${esc(entry.amount)}</span></div>
      <div class="meta">Balance after: ${esc(entry.balance_after)}</div>
      <div class="meta">${esc(new Date(entry.created_at).toLocaleString())}</div>`;
    view.appendChild(card);
  }
}

/* ---------------- In-app admin console (admins only) ---------------- */
let adminSection = "overview";
let adminUserQuery = "";

const ADMIN_SECTIONS = [
  ["overview", "Overview"],
  ["deposits", "Deposits"],
  ["withdrawals", "Withdrawals"],
  ["users", "Users"],
];

async function renderAdmin() {
  view.innerHTML = '<div class="loading">Loading admin console…</div>';
  const tabs = ADMIN_SECTIONS.map(([key, label]) =>
    `<button type="button" class="admin-tab${adminSection === key ? " active" : ""}" data-admin-view="${key}">${esc(label)}</button>`
  ).join("");
  view.innerHTML = `<section class="admin-card">
    <h2 class="profile-overview-title">🛡 Admin console</h2>
    <p class="profile-overview-copy">Manage deposits, withdrawals and players.</p>
    <div class="admin-tabs">${tabs}</div>
    <div id="admin-body"><div class="loading">Loading…</div></div>
  </section>`;
  view.querySelectorAll("[data-admin-view]").forEach((btn) =>
    btn.addEventListener("click", () => { adminSection = btn.dataset.adminView; renderAdmin(); }));
  await loadAdminSection($("admin-body"));
}

async function loadAdminSection(host) {
  if (adminSection === "deposits" || adminSection === "withdrawals") {
    const type = adminSection === "deposits" ? "DEPOSIT" : "WITHDRAWAL";
    const data = await api(`/api/admin/wallet-requests?pending_only=true&request_type=${type}`);
    const rows = data.items || [];
    if (!rows.length) { host.innerHTML = '<div class="meta">Nothing pending.</div>'; return; }
    host.replaceChildren();
    rows.forEach((r) => {
      const target = r.account_ref || r.payment_ref || "—";
      const card = document.createElement("article");
      card.className = "bet-card";
      card.innerHTML = `<div class="bet-card-title">#${esc(r.id)} · ${esc(r.first_name || r.username || r.phone_number || r.telegram_id)}<span>${esc(r.amount)} ETB</span></div>
        <div class="meta">${esc(r.payment_method || "—")} · ${esc(target)}${r.phone_number ? ` · ${esc(r.phone_number)}` : ""}</div>
        <div class="meta">${esc(new Date(r.created_at).toLocaleString())}</div>
        <div class="admin-actions">
          <button type="button" class="btn primary" data-approve="${esc(r.id)}">Approve</button>
          <button type="button" class="btn ghost" data-reject="${esc(r.id)}">Reject</button>
        </div>`;
      host.appendChild(card);
    });
    host.querySelectorAll("[data-approve]").forEach((b) =>
      b.addEventListener("click", () => reviewWalletRequest(Number(b.dataset.approve), true)));
    host.querySelectorAll("[data-reject]").forEach((b) =>
      b.addEventListener("click", () => reviewWalletRequest(Number(b.dataset.reject), false)));
    return;
  }

  if (adminSection === "users") {
    host.innerHTML = `<div class="admin-search">
        <input id="admin-user-query" type="search" placeholder="Search by ID, name or username" value="${esc(adminUserQuery)}" />
        <button type="button" class="btn primary" id="admin-user-search">Search</button>
      </div><div id="admin-user-list"><div class="loading">Loading…</div></div>`;
    const runSearch = () => {
      adminUserQuery = $("admin-user-query").value.trim();
      renderAdminUsers($("admin-user-list")).catch((err) => openNotice("Failed", err.message));
    };
    $("admin-user-search").addEventListener("click", runSearch);
    $("admin-user-query").addEventListener("keydown", (e) => { if (e.key === "Enter") runSearch(); });
    await renderAdminUsers($("admin-user-list"));
    return;
  }

  const d = await api("/api/admin/overview");
  const cur = d.currency || "ETB";
  host.innerHTML = `<div class="stat-grid">
    <div class="stat"><small>Players</small><strong>${esc(d.users_total)}</strong></div>
    <div class="stat"><small>Banned</small><strong>${esc(d.users_banned)}</strong></div>
    <div class="stat"><small>Pending deposits</small><strong>${esc(d.pending_deposits)}</strong></div>
    <div class="stat"><small>Pending withdrawals</small><strong>${esc(d.pending_withdrawals)}</strong></div>
    <div class="stat"><small>Player balances</small><strong>${esc(d.player_balance)} ${esc(cur)}</strong></div>
    <div class="stat"><small>Withdrawal payout</small><strong>${esc(d.pending_withdrawal_amount)} ${esc(cur)}</strong></div>
    <div class="stat"><small>Open bets</small><strong>${esc(d.bets_pending)}</strong></div>
    <div class="stat"><small>Open liability</small><strong>${esc(d.open_liability)} ${esc(cur)}</strong></div>
  </div>`;
}

async function renderAdminUsers(list) {
  const q = adminUserQuery ? `?query=${encodeURIComponent(adminUserQuery)}` : "";
  const data = await api(`/api/admin/users${q}`);
  const rows = data.items || [];
  if (!rows.length) { list.innerHTML = '<div class="meta">No players found.</div>'; return; }
  list.replaceChildren();
  rows.forEach((u) => {
    const name = [u.first_name, u.username ? `@${u.username}` : ""].filter(Boolean).join(" ") || "—";
    const roleLabel = u.is_super ? "Super admin" : (u.role === "admin" ? "Admin" : "Player");
    const roleButton = u.is_super
      ? ""
      : `<button type="button" class="btn ghost" data-role="${esc(u.telegram_id)}" data-next-role="${u.role === "admin" ? "player" : "admin"}">${u.role === "admin" ? "Revoke admin" : "Make admin"}</button>`;
    const card = document.createElement("article");
    card.className = "bet-card";
    card.innerHTML = `<div class="bet-card-title">${esc(name)}<span>${esc(u.balance)} ETB</span></div>
      <div class="meta">ID ${esc(u.telegram_id)} · ${u.is_banned ? "Banned" : "Active"} · ${esc(roleLabel)}</div>
      <div class="admin-actions">
        <button type="button" class="btn primary" data-adjust="${esc(u.telegram_id)}">Adjust</button>
        <button type="button" class="btn ghost" data-ban="${esc(u.telegram_id)}" data-banned="${u.is_banned ? "0" : "1"}">${u.is_banned ? "Unban" : "Ban"}</button>
        ${roleButton}
      </div>`;
    list.appendChild(card);
  });
  list.querySelectorAll("[data-adjust]").forEach((b) =>
    b.addEventListener("click", () => adminAdjustBalance(b.dataset.adjust)));
  list.querySelectorAll("[data-ban]").forEach((b) =>
    b.addEventListener("click", () => adminToggleBan(b.dataset.ban, b.dataset.banned === "1")));
  list.querySelectorAll("[data-role]").forEach((b) =>
    b.addEventListener("click", () => adminSetRole(b.dataset.role, b.dataset.nextRole)));
}

async function reviewWalletRequest(id, approve) {
  if (approve) {
    if (!window.confirm(`Approve request #${id}?`)) return;
  }
  const note = approve ? null : (window.prompt("Reason for rejection (optional):") || null);
  try {
    const res = await api(`/api/admin/wallet-requests/${id}`, {
      method: "PATCH", body: JSON.stringify({ approve, note }),
    });
    openNotice("Done", `Request #${id} ${String(res.status).toLowerCase()}.`);
    renderAdmin();
  } catch (err) { openNotice("Failed", err.message); }
}

async function adminAdjustBalance(telegramId) {
  const raw = window.prompt(`Adjustment amount for ${telegramId} (negative to debit):`);
  if (!raw) return;
  const reason = window.prompt("Reason for this adjustment:");
  if (!reason) return;
  try {
    const res = await api(`/api/admin/users/${telegramId}/adjust-balance`, {
      method: "POST", body: JSON.stringify({ amount: Number(raw), reason }),
    });
    openNotice("Balance updated", `New balance: ${res.balance} ETB`);
    renderAdmin();
  } catch (err) { openNotice("Failed", err.message); }
}

async function adminToggleBan(telegramId, banned) {
  if (!window.confirm(`${banned ? "Ban" : "Unban"} player ${telegramId}?`)) return;
  try {
    await api(`/api/admin/users/${telegramId}/ban`, {
      method: "POST", body: JSON.stringify({ banned }),
    });
    renderAdmin();
  } catch (err) { openNotice("Failed", err.message); }
}

async function adminSetRole(telegramId, role) {
  const verb = role === "admin" ? "Grant the admin role to" : "Revoke the admin role from";
  if (!window.confirm(`${verb} player ${telegramId}?`)) return;
  try {
    await api(`/api/admin/users/${telegramId}/role`, {
      method: "POST", body: JSON.stringify({ role }),
    });
    openNotice("Role updated", `${telegramId} is now ${role}.`);
    renderAdmin();
  } catch (err) { openNotice("Failed", err.message); }
}

function openNotice(title, message) {
  $("notice-title").textContent = title;
  $("notice-body").textContent = message;
  $("notice-modal").classList.remove("hidden");
}

/* Non-blocking confirmation that fades away on its own. */
let toastTimer = null;
function showToast(message) {
  let el = $("app-toast");
  if (!el) {
    el = document.createElement("div");
    el.id = "app-toast";
    el.className = "app-toast";
    document.body.appendChild(el);
  }
  el.textContent = message;
  el.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove("show"), 2600);
}

function closeDrawers() {
  $("profile-drawer").classList.add("hidden");
  $("sports-drawer").classList.add("hidden");
  $("drawer-backdrop").classList.add("hidden");
}

async function openProfileDrawer() {
  closeDrawers();
  $("drawer-backdrop").classList.remove("hidden");
  $("profile-drawer").classList.remove("hidden");
  try {
    const me = await api("/api/me");
    $("drawer-name").textContent = me.first_name || me.username || "Player";
    $("drawer-telegram").textContent = me.username ? `@${me.username}` : `Telegram ID ${me.telegram_id}`;
  } catch (err) {
    $("drawer-telegram").textContent = err.message;
  }
}

async function chooseLeague(league) {
  expandedLeagues.add(league);
  state.country = "all";
  setFilterValue("country-filter", "all");
  navigate("sports", { league, leaguePage: true, date: "all", topMatches: false });
  const leagueMatches = filteredMatches();
  await Promise.all(leagueMatches.map(loadMatchMarkets));
  renderMatchList();
  populateSportFilter();
}

/* Countries present in the drawer's league feed, popular first, with a match
   count so the Soccer section lists every country the bookmaker covers. */
function drawerCountries(leagues) {
  const byCountry = new Map();
  for (const league of leagues) {
    const country = countryForLeague(league.name);
    if (!country?.name) continue;
    const entry = byCountry.get(country.name) || { name: country.name, flag: country.flag, count: 0 };
    entry.count += Number(league.match_count) || 0;
    byCountry.set(country.name, entry);
  }
  return [...byCountry.values()].sort((a, b) => {
    const ra = POPULAR_COUNTRY_RANK.has(a.name) ? POPULAR_COUNTRY_RANK.get(a.name) : 999;
    const rb = POPULAR_COUNTRY_RANK.has(b.name) ? POPULAR_COUNTRY_RANK.get(b.name) : 999;
    return ra - rb || a.name.localeCompare(b.name);
  });
}

async function chooseCountry(country) {
  closeDrawers();
  state.country = country;
  const countrySelect = $("country-filter");
  if (countrySelect && [...countrySelect.options].some((o) => o.value === country)) {
    setFilterValue("country-filter", country);
  }
  navigate("sports", { league: "all", country, leaguePage: false, date: "all", topMatches: false });
}

async function openSportsDrawer() {
  closeDrawers();
  $("drawer-backdrop").classList.remove("hidden");
  $("sports-drawer").classList.remove("hidden");
  const leagueList = $("drawer-leagues");
  const sportsList = $("drawer-sports");
  leagueList.innerHTML = '<div class="drawer-loading">Loading leagues…</div>';
  sportsList.innerHTML = '<div class="drawer-loading">Loading sports…</div>';
  try {
    const [leagues, sports] = await Promise.all([api("/api/leagues"), api("/api/sports")]);
    leagueList.replaceChildren();
    const sortedLeagues = [...leagues.items].sort((a, b) =>
      popularLeagueRank(a.name) - popularLeagueRank(b.name) || a.name.localeCompare(b.name)
    );
    const topCount = $("top-leagues-count");
    if (topCount) topCount.textContent = String(sortedLeagues.length);
    for (const league of sortedLeagues) {
      const row = document.createElement("div");
      row.className = "drawer-league-row";
      const choose = document.createElement("button");
      choose.className = "drawer-league";
      const flag = countryForLeague(league.name).flag;
      choose.innerHTML = `<span>${flag}</span><span>${esc(league.name)}</span><small>${league.match_count}</small>`;
      choose.addEventListener("click", async () => {
        closeDrawers();
        await chooseLeague(league.name);
      });
      const star = document.createElement("button");
      star.className = "drawer-league-star";
      star.type = "button";
      star.textContent = "☆";
      star.setAttribute("aria-label", `Favorite ${league.name}`);
      star.addEventListener("click", (event) => {
        event.stopPropagation();
        const leagueMatches = state.matches.filter((m) => m.league === league.name);
        const allSaved = leagueMatches.length && leagueMatches.every((m) => favorites.has(String(m.id)));
        leagueMatches.forEach((m) => allSaved ? favorites.delete(String(m.id)) : favorites.add(String(m.id)));
        localStorage.setItem("fb_favorites", JSON.stringify([...favorites]));
        star.classList.toggle("favorite", !allSaved);
      });
      row.append(choose, star);
      leagueList.appendChild(row);
    }
    if (!leagues.items.length) leagueList.innerHTML = '<div class="drawer-loading">No upcoming leagues.</div>';

    sportsList.replaceChildren();
    const countries = drawerCountries(sortedLeagues);
    for (const sport of sports.items) {
      const button = document.createElement("button");
      button.className = "drawer-sport";
      button.innerHTML = `<span>${sport.key === "soccer" ? "⚽" : sport.key === "basketball" ? "🏀" : sport.key === "baseball" ? "⚾" : sport.key === "boxing" ? "🥊" : "🏈"}</span>
        <span>${esc(sport.name)}</span><small>${sport.match_count}</small><span>⌄</span>`;
      if (sport.key === "soccer") {
        // Soccer expands in place to list every country offered by the feed.
        const countryList = document.createElement("div");
        countryList.className = "drawer-countries hidden";
        for (const country of countries) {
          const row = document.createElement("button");
          row.className = "drawer-country";
          row.type = "button";
          row.innerHTML = `<span>${country.flag}</span><span>${esc(country.name)}</span><small>${country.count}</small>`;
          row.addEventListener("click", () => chooseCountry(country.name));
          countryList.appendChild(row);
        }
        if (!countries.length) {
          countryList.innerHTML = '<div class="drawer-loading">No countries available.</div>';
        }
        button.setAttribute("aria-expanded", "false");
        button.addEventListener("click", () => {
          const open = countryList.classList.toggle("hidden") === false;
          button.classList.toggle("open", open);
          button.setAttribute("aria-expanded", open ? "true" : "false");
        });
        sportsList.append(button, countryList);
        continue;
      }
      if (sport.enabled) button.addEventListener("click", () => {
        closeDrawers();
        navigate("sports", { league: "all", date: "all", topMatches: false });
      });
      else {
        button.setAttribute("aria-disabled", "true");
        button.addEventListener("click", () => openNotice(
          `${sport.name} unavailable`,
          "The current sports provider and settlement engine are configured for soccer only."
        ));
      }
      sportsList.appendChild(button);
    }
  } catch (err) {
    leagueList.innerHTML = `<div class="drawer-loading">${esc(err.message)}</div>`;
    sportsList.replaceChildren();
  }
}

async function loadWallet() {
  $("wallet-balance").textContent = "…";
  const data = await api("/api/wallet");
  const currency = data.currency || "ETB";
  $("wallet-currency").textContent = currency;
  document.querySelectorAll(".balance-currency").forEach((node) => node.textContent = currency);
  window.walletLastBalance = data.balance;
  $("wallet-balance").textContent = balanceHidden ? "••••" : data.balance;
  if ($("wallet-deposits")) $("wallet-deposits").textContent = data.balances.deposits;
  if ($("wallet-winnings")) $("wallet-winnings").textContent = data.balances.winnings;
  if ($("wallet-bonuses")) $("wallet-bonuses").textContent = data.balances.bonuses;
  const requests = $("wallet-requests");
  if (requests) {
    requests.replaceChildren();
    for (const request of data.requests) {
      const row = document.createElement("div");
      row.className = "wallet-request-row";
      const kind = request.type === "WITHDRAWAL" ? "Withdraw" : "Deposit";
      row.innerHTML = `<span>${kind} #${request.id} ${request.note ? `(${esc(request.note)})` : ""}</span><span>${esc(request.amount)} ${esc(currency)} · <b>${esc(request.status)}</b></span>`;
      requests.appendChild(row);
    }
  }
}

function setWalletMode(mode) {
  $("tab-deposit")?.classList.toggle("active", mode === "deposit");
  $("tab-withdraw")?.classList.toggle("active", mode === "withdraw");
  $("tab-wallet-overview")?.classList.toggle("active", mode === "overview");
  $("deposit-form")?.classList.toggle("hidden", mode !== "deposit");
  $("withdraw-form")?.classList.toggle("hidden", mode !== "withdraw");
  $("wallet-overview-panel")?.classList.toggle("hidden", mode !== "overview");
}

function openWallet(mode = "deposit") {
  closeDrawers();
  $("wallet-modal").classList.remove("hidden");
  setWalletMode(typeof mode === "string" ? mode : "deposit");
  loadWallet().catch((err) => openNotice("Wallet unavailable", err.message));
  loadDepositInfo();
}

function showWithdrawalInfo() {
  openWallet("withdraw");
  $("withdraw-phone")?.focus();
}

function updateSlipBar() {
  const count = slipPicks.length;
  const hasPicks = count > 0;
  $("slip-count").textContent = String(count);
  $("slip-badge").textContent = String(count);
  $("slip-badge").classList.toggle("hidden", !hasPicks);
  const odds = hasPicks ? slipCombinedOdds() : 0;
  if ($("slip-odds-val")) $("slip-odds-val").textContent = odds.toFixed(2);
  $("slip-summary-text").textContent = hasPicks
    ? `${count} ${count > 1 ? "picks" : "pick"}`
    : "Select odds";
  renderSlipTabs();
  updateSlipTotals();
  syncSelectedOdds();
}

function syncNavigationChrome() {
  document.querySelectorAll(".bottom-link").forEach((button) => {
    button.classList.toggle("active", button.dataset.tab === state.tab);
  });
  document.querySelectorAll(".sport-link").forEach((button) => {
    button.classList.toggle("active",
      (state.tab === "sports" && button.dataset.section === state.section) ||
      (state.tab === "mybets" && button.dataset.section === "mybets"));
  });
  if (state.tab === "search") fixtureSearchOpen = true;
  $("search-box").classList.toggle(
    "hidden",
    (state.tab !== "sports" && state.tab !== "search") || !fixtureSearchOpen
  );
  $("match-search-toggle")?.setAttribute("aria-expanded", fixtureSearchOpen ? "true" : "false");
  $("match-search-toggle")?.classList.toggle("active", fixtureSearchOpen);
  $("match-search").value = state.search || "";
  document.querySelectorAll(".filter-chip[data-feed]").forEach((button) => {
    button.classList.toggle("active", button.dataset.feed === state.feed && state.date === "all");
  });
  document.querySelectorAll(".filter-chip[data-date]").forEach((button) => {
    button.classList.toggle("active", button.dataset.date === state.date);
  });
  updateBackButton();
}

function navigate(tab, options = {}) {
  const previous = capturePage();
  const next = { ...previous, tab, ...options };
  if (tab === "sports") {
    next.section = options.section || "sports";
    next.league = options.league || "all";
    next.leaguePage = Boolean(options.leaguePage);
    next.date = options.date || "today";
    next.topMatches = Boolean(options.topMatches);
    next.search = "";
  } else if (tab === "search") {
    next.section = "sports";
  } else {
    next.search = "";
  }
  if (tab !== "match") next.detailMatchId = null;
  if (tab !== "bet") next.detailBetId = null;
  if (!samePage(previous, next)) pageHistory.push(previous);
  Object.assign(state, next);
  syncNavigationChrome();
  if (tab === "search") setTimeout(() => $("match-search").focus(), 0);
  route();
}

function goHome() {
  pageHistory.length = 0;
  Object.assign(state, {
    tab: "sports", section: "sports", date: "today", feed: "popular", country: "all",
    league: "all", detailMatchId: null, leaguePage: false, topMatches: false, search: "",
  });
  syncNavigationChrome();
  route();
}

function goBack() {
  if (!$("profile-drawer").classList.contains("hidden") || !$("sports-drawer").classList.contains("hidden")) {
    closeDrawers();
    return;
  }
  if (!$("wallet-modal").classList.contains("hidden")) {
    $("wallet-modal").classList.add("hidden");
    return;
  }
  if (!$("notice-modal").classList.contains("hidden")) {
    $("notice-modal").classList.add("hidden");
    return;
  }
  if (!$("slip").classList.contains("hidden")) {
    closeSlip();
    if (state.tab === "slip" && pageHistory.length) {
      Object.assign(state, pageHistory.pop());
      syncNavigationChrome();
      route();
    }
    return;
  }
  if (pageHistory.length) {
    Object.assign(state, pageHistory.pop());
    syncNavigationChrome();
    route();
  } else {
    goHome();
  }
}

async function route() {
  syncChromeVisibility();
  try {
    if (state.tab === "match") await renderMatchDetails();
    else if (state.tab === "sports" || state.tab === "search") {
      if (state.section === "live") await renderLive();
      else if (state.section === "jackpot") await renderJackpots();
      else if (!state.matches.length) await renderMatches();
      else renderMatchList();
    } else if (state.tab === "jackpot") await renderJackpots();
    else if (state.tab === "promotions") await renderPromotions();
    else if (state.tab === "mybets") await renderBets();
    else if (state.tab === "bet") await renderBetDetails();
    else if (state.tab === "leaderboard") await renderLeaderboard();
    else if (state.tab === "profile") await renderProfile();
    else if (state.tab === "transactions") await renderTransactions();
    else if (state.tab === "admin") await renderAdmin();
    else if (state.tab === "wallet") {
      openWallet();
    } else if (state.tab === "slip") {
      openSlip();
    } else if (state.tab === "games") {
      await renderGames();
    }
  } catch (err) {
    view.innerHTML = `<div class="empty-state">${esc(err.message)}</div>`;
  }
}

const translations = {
  en: {
    deposit: "Deposit", withdraw: "Withdraw", leagues: "Leagues", sports: "Sports",
    live: "Live", jackpot: "Jackpot", favorites: "Favorites", mybets: "My Bets",
    search: "Search", slip: "Slip", games: "Games", profile: "Profile",
    open: "OPEN SLIP", countries: "🌍 All Countries",
    promoKicker: "🇪🇹 ABAYBET ETHIOPIA",
    promoTitle: "PLAY • BET<br />• WIN",
    promoDesc: "Live betting, Cashout &amp; Mega Jackpot in ETB.",
    bookingPh: "Load Booking Code (e.g. AB-48291)", loadBtn: "Load",
    today: "Today", tomorrow: "Tomorrow", sunday: "Sunday", topLeagues: "Top Leagues", searchPh: "Search teams or leagues",
    topMatches: "Top Matches", upcoming: "Upcoming",
    walletTitle: "Wallet", myBalance: "MY BALANCE", balances: "BALANCES",
    seeAll: "See all ›", txHistory: "Transaction History",
    txDesc: "View deposits, adjustments and bets",
    myProfile: "My Profile", transactions: "Transactions", betHistory: "Bet History",
    affiliate: "Affiliate", promotions: "Promotions", logout: "Log Out",
    slipTitle: "Bet slip", accTitle: "Accumulator slip",
    stakeLabel: "Stake · ETB", shareCode: "Share Code", cancel: "Cancel", confirmBet: "Confirm Bet",
    slipClose: "Close", clearAll: "CLEAR ALL", clearAllAria: "Clear all picks from this slip",
    gameType: "Game Type", yourPick: "Your Pick", closed: "Closed",
    totalOdd: "Total Odd", netPay: "Net Pay", taxInfo: "Tax info",
    taxCopy: "Potential return is an estimate based on the selected odds and stake. Final returns follow the applicable account rules.",
    acceptOdds: "Accept odds changes", removeClosed: "REMOVE CLOSED",
    removeClosedFirst: "Remove closed selections before confirming.",
    stakeLimits: "Min 10 · Max 5,000 ETB",
    cashout: "Cashout", ticketCost: "Ticket Cost", autoPick: "🎲 Auto Pick",
    placeTicket: "Place Ticket", noBets: "You have no bets yet.",
    noLive: "No matches are live right now.",
    emptySlip: "Your slip is empty. Choose odds from a match to add a pick.",
  },
  am: {
    deposit: "ተቀማጭ", withdraw: "ወጪ", leagues: "ሊጎች", sports: "ስፖርት",
    live: "ቀጥታ", jackpot: "ጃክፖት", favorites: "ተወዳጆች", mybets: "ውርርዶቼ",
    search: "ፈልግ", slip: "ቲኬት", games: "ጨዋታዎች", profile: "መገለጫ",
    open: "ቲኬት ክፈት", countries: "🌍 ሁሉም አገሮች",
    promoKicker: "🇪🇹 አባይቤት ኢትዮጵያ",
    promoTitle: "በኢትዮጵያውያን።<br />ለአሸናፊዎች።",
    promoDesc: "ቀጥታ ውርርድ፣ ካሽአውት፣ ሜጋ ጃክፖት፣ አቪዬተር በብር።",
    bookingPh: "የቲኬት ኮድ ያስገቡ (ለምሳሌ AB-48291)", loadBtn: "ጫን",
    today: "ዛሬ", tomorrow: "ነገ", sunday: "እሁድ", topLeagues: "ተወዳጅ ሊጎች", searchPh: "ቡድን ወይም ሊግ ይፈልጉ",
    topMatches: "ዋና ጨዋታዎች", upcoming: "የሚመጡ",
    walletTitle: "ቦርሳ", myBalance: "ቀሪ ሂሳቤ", balances: "ሂሳቦች",
    seeAll: "ሁሉንም ይመልከቱ ›", txHistory: "የግብይት ታሪክ",
    txDesc: "ተቀማጮችን፣ ጭማሪዎችን እና ውርርዶችን ይመልከቱ",
    myProfile: "መገለጫዬ", transactions: "ግብይቶች", betHistory: "የውርርድ ታሪክ",
    affiliate: "አጋርነት", promotions: "ማስተዋወቂያዎች", logout: "ውጣ",
    slipTitle: "የውርርድ ቲኬት", accTitle: "መልቲ ቲኬት",
    stakeLabel: "መጠን · ብር", shareCode: "ኮድ አጋራ", cancel: "ሰርዝ", confirmBet: "ውርርድ አረጋግጥ",
    slipClose: "ዝጋ", clearAll: "ሁሉንም አጥፋ", clearAllAria: "ከዚህ ቲኬት ሁሉንም ምርጫዎች አጥፋ",
    gameType: "የጨዋታ አይነት", yourPick: "ምርጫዎ", closed: "ተዘግቷል",
    totalOdd: "ጠቅላላ ኦድ", netPay: "ጠቅላላ ክፍያ", taxInfo: "የታክስ መረጃ",
    taxCopy: "የሚጠበቀው ተመላሽ በኦድ እና በመዋጮ ላይ የተመሰረተ ግምት ነው። የመጨረሻ ክፍያው በመለያ ደንቦች ይወሰናል።",
    acceptOdds: "የኦድ ለውጦችን ተቀበል", removeClosed: "የተዘጉትን አስወግድ",
    removeClosedFirst: "ከማረጋገጥዎ በፊት የተዘጉ ምርጫዎችን ያስወግዱ።",
    stakeLimits: "ዝቅተኛ 10 · ከፍተኛ 5,000 ብር",
    cashout: "ካሽአውት", ticketCost: "የቲኬት ዋጋ", autoPick: "🎲 በራስ ምረጥ",
    placeTicket: "ቲኬት አስገባ", noBets: "እስካሁን ምንም ውርርድ የለዎትም።",
    noLive: "በአሁኑ ጊዜ በቀጥታ የሚካሄድ ጨዋታ የለም።",
    emptySlip: "ቲኬትዎ ባዶ ነው። ለመጨመር ከጨዋታ ላይ ኦድስ ይምረጡ።",
  },
};

function tr(key) {
  return (translations[language] && translations[language][key]) || translations.en[key] || key;
}

function setLanguage(next) {
  language = next;
  localStorage.setItem("fb_language", next);
  const t = translations[next];
  $("language-button").textContent = next === "en" ? "🇬🇧 ⌄" : "🇪🇹 ⌄";
  $("back-button").setAttribute("aria-label", next === "en" ? "Go back" : "ተመለስ");
  $("deposit-button").textContent = t.deposit;
  if ($("open-sports-menu")) $("open-sports-menu").textContent = t.leagues;
  document.querySelectorAll(".sport-link").forEach((button) => {
    const key = { home: "home", sports: "sports", live: "live", games: "games", jackpot: "jackpot", raffle: "raffle", affiliate: "affiliate", promo: "promotions", favorites: "favorites", mybets: "mybets" }[button.dataset.section];
    if (key && t[key]) button.lastChild.textContent = t[key];
  });
  document.querySelectorAll(".bottom-link").forEach((button) => {
    const key = button.dataset.tab;
    const label = t[key];
    if (label) button.lastChild.textContent = label;
  });
  $("slip-bar-open").textContent = t.open;
  const countrySelect = $("country-filter");
  if (countrySelect.options.length) countrySelect.options[0].textContent = t.countries;

  // Promo, booking bar, filters, search
  const kicker = document.querySelector(".promo-kicker");
  const promoH1 = document.querySelector(".promo h1");
  const promoP = document.querySelector(".promo p");
  if (kicker) kicker.textContent = t.promoKicker;
  if (promoH1) promoH1.innerHTML = t.promoTitle;
  if (promoP) promoP.innerHTML = t.promoDesc;
  if ($("booking-code-input")) $("booking-code-input").placeholder = t.bookingPh;
  if ($("booking-code-load")) $("booking-code-load").textContent = t.loadBtn;
  if ($("match-search")) $("match-search").placeholder = t.searchPh;
  document.querySelectorAll(".filter-chip[data-date]").forEach((b) => {
    if (t[b.dataset.date]) b.textContent = t[b.dataset.date];
  });
  document.querySelectorAll(".filter-chip[data-feed]").forEach((b) => {
    if (b.dataset.feed === "popular" && t.topLeagues) b.textContent = t.topLeagues;
  });

  // Drawers & Wallet & Slip static labels
  const topBtn = $("top-matches-button")?.querySelector("span");
  const upBtn = $("upcoming-button")?.querySelector("span");
  if (topBtn) topBtn.textContent = t.topMatches;
  if (upBtn) upBtn.textContent = t.upcoming;
  document.querySelectorAll(".drawer-deposit span, .wallet-deposit span").forEach((s) => { s.textContent = t.deposit; });
  document.querySelectorAll(".drawer-withdraw span, .wallet-withdraw span").forEach((s) => { s.textContent = t.withdraw; });
  const menuMap = {
    myprofile: "myProfile", wallet: "walletTitle", transactions: "transactions",
    bethistory: "betHistory", affiliate: "affiliate", promotions: "promotions", logout: "logout",
  };
  document.querySelectorAll(".drawer-menu [data-menu-action]").forEach((btn) => {
    const k = menuMap[btn.dataset.menuAction];
    if (k && btn.childNodes[1]) btn.childNodes[1].textContent = t[k];
  });
  if ($("wallet-title")) $("wallet-title").textContent = t.walletTitle;
  if ($("wallet-see-all")) $("wallet-see-all").textContent = t.seeAll;
  if ($("slip-share")) $("slip-share").textContent = t.shareCode;
  if ($("slip-confirm")) $("slip-confirm").textContent = t.confirmBet;
  if ($("slip-close-text")) $("slip-close-text").textContent = t.slipClose;
  if ($("slip-clear-text")) $("slip-clear-text").textContent = t.clearAll;
  if ($("slip-clear")) $("slip-clear").setAttribute("aria-label", t.clearAllAria);
  if ($("slip-stake-label")) $("slip-stake-label").textContent = t.stakeLabel;
  if ($("slip-stake-limits")) $("slip-stake-limits").textContent = t.stakeLimits;
  if ($("slip-total-label")) $("slip-total-label").textContent = t.totalOdd;
  if ($("slip-return-label")) $("slip-return-label").textContent = t.netPay;
  if ($("slip-tax-label")) $("slip-tax-label").textContent = t.taxInfo;
  if ($("slip-tax-copy")) $("slip-tax-copy").textContent = t.taxCopy;
  if ($("slip-accept-odds-label")) $("slip-accept-odds-label").textContent = t.acceptOdds;
  if ($("slip-remove-closed-label")) $("slip-remove-closed-label").textContent = t.removeClosed;

  // Re-render active view so dynamic cards/games/jackpot update immediately.
  if (window.lastBalance !== undefined) route();
}

document.querySelectorAll(".bottom-link").forEach((button) =>
  button.addEventListener("click", () => {
    if (button.dataset.tab === "profile") {
      openProfileDrawer();
      return;
    }
    navigate(button.dataset.tab);
  })
);
document.querySelectorAll(".sport-link").forEach((button) =>
  button.addEventListener("click", () => {
    const section = button.dataset.section;
    if (!section) return;
    document.querySelectorAll(".sport-link").forEach((item) => item.classList.toggle("active", item === button));
    if (section === "home") {
      openSportsDrawer();
    } else if (section === "games") {
      navigate("games");
    } else if (section === "jackpot" || section === "raffle") {
      navigate("jackpot");
    } else if (section === "promo") {
      navigate("promotions");
    } else if (section === "affiliate") {
      openNotice("AbayBet Affiliate", "Share your Telegram referral link and earn 5% bonus on every friend's first Telebirr deposit!");
    } else if (section === "live") {
      navigate("sports", { section: "live" });
    } else {
      navigate("sports");
    }
  })
);
document.querySelectorAll(".filter-chip[data-date]").forEach((button) =>
  button.addEventListener("click", () => {
    state.date = button.dataset.date;
    document.querySelectorAll(".filter-chip[data-date]").forEach((item) => item.classList.toggle("active", item === button));
    document.querySelectorAll(".filter-chip[data-feed]").forEach((item) => item.classList.remove("active"));
    renderMatchList();
  })
);
document.querySelectorAll(".filter-chip[data-feed]").forEach((button) =>
  button.addEventListener("click", () => {
    state.feed = button.dataset.feed;
    state.date = "all";
    document.querySelectorAll(".filter-chip[data-feed]").forEach((item) => item.classList.toggle("active", item === button));
    document.querySelectorAll(".filter-chip[data-date]").forEach((item) => item.classList.remove("active"));
    renderMatchList();
  })
);
document.querySelectorAll(".market-mode").forEach((button) =>
  button.addEventListener("click", () => {
    state.marketMode = button.dataset.marketMode;
    document.querySelectorAll(".market-mode").forEach((item) => item.classList.toggle("active", item === button));
    renderMatchList();
  })
);
/* ---------------- Filter dropdowns ----------------
   Android/iOS webviews draw the native <select> popup at the system text size
   and ignore the CSS set on <option>, which blew the league and country labels
   up. These two dropdowns keep their <select> as the value holder but list the
   options in the in-page picker sheet instead. */
const pickerSyncs = {};

function initFilterPicker(id) {
  const select = $(id);
  const wrap = select && select.closest(".select-wrap");
  if (!wrap) return;
  const value = document.createElement("span");
  value.className = "picker-value";
  wrap.insertBefore(value, wrap.querySelector(".select-chevron"));
  wrap.classList.add("picker");
  const sync = () => {
    const option = select.options[select.selectedIndex];
    value.textContent = option ? option.textContent.trim() : "";
  };
  pickerSyncs[id] = sync;
  select.addEventListener("change", sync);
  new MutationObserver(sync).observe(select, { childList: true, subtree: true });
  sync();
  wrap.addEventListener("click", (event) => {
    event.preventDefault();
    openFilterPicker(select);
  });
}

/* ``select.value = x`` fires no change event, so the picker label needs a nudge. */
function setFilterValue(id, value) {
  const select = $(id);
  if (!select) return;
  select.value = value;
  pickerSyncs[id]?.();
}

function openFilterPicker(select) {
  const sheet = $("picker-sheet");
  const list = $("picker-list");
  if (!sheet || !list) return;
  $("picker-title").textContent = select.getAttribute("aria-label") || "Choose";
  list.innerHTML = [...select.options]
    .map(
      (option, index) =>
        `<button type="button" class="picker-option${index === select.selectedIndex ? " active" : ""}" data-index="${index}">${esc(option.textContent.trim())}</button>`
    )
    .join("");
  [...list.children].forEach((button) =>
    button.addEventListener("click", () => {
      select.selectedIndex = Number(button.dataset.index);
      select.dispatchEvent(new Event("change", { bubbles: true }));
      closeFilterPicker();
    })
  );
  sheet.classList.remove("hidden");
  // Centre the current pick in the list (scrollIntoView would scroll the page too).
  const active = list.querySelector(".picker-option.active");
  if (active) list.scrollTop = active.offsetTop - list.offsetTop - list.clientHeight / 2 + active.offsetHeight / 2;
}

function closeFilterPicker() {
  $("picker-sheet")?.classList.add("hidden");
}

initFilterPicker("sport-filter");
initFilterPicker("country-filter");
$("picker-close")?.addEventListener("click", closeFilterPicker);
$("picker-sheet")?.addEventListener("click", (event) => {
  if (event.target === $("picker-sheet")) closeFilterPicker();
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") closeFilterPicker();
});

$("country-filter").addEventListener("change", (event) => {
  state.country = event.target.value;
  renderMatchList();
});
$("sport-filter").addEventListener("change", async (event) => {
  const value = event.target.value;
  if (value === "all") {
    state.country = "all";
    setFilterValue("country-filter", "all");
    navigate("sports", { league: "all", leaguePage: false, topMatches: false });
    populateSportFilter();
    return;
  }
  await chooseLeague(value);
});
$("match-search-toggle")?.addEventListener("click", () => {
  fixtureSearchOpen = !fixtureSearchOpen;
  $("search-box").classList.toggle("hidden", !fixtureSearchOpen);
  $("match-search-toggle").setAttribute("aria-expanded", fixtureSearchOpen ? "true" : "false");
  $("match-search-toggle").classList.toggle("active", fixtureSearchOpen);
  if (fixtureSearchOpen) $("match-search").focus();
});
$("match-search").addEventListener("input", (event) => {
  state.search = event.target.value;
  renderMatchList();
});
$("clear-search").addEventListener("click", () => {
  $("match-search").value = "";
  state.search = "";
  renderMatchList();
});
$("calendar-button").addEventListener("click", () => {
  const picker = $("date-picker");
  if (picker.showPicker) picker.showPicker();
  else picker.click();
});
$("date-picker").addEventListener("change", (event) => {
  if (!event.target.value) return;
  state.date = `custom:${event.target.value}`;
  document.querySelectorAll(".filter-chip[data-date]").forEach((button) => button.classList.remove("active"));
  document.querySelectorAll(".filter-chip[data-feed]").forEach((button) => button.classList.remove("active"));
  renderMatchList();
});
$("home-button")?.addEventListener("click", goHome);
$("open-sports-menu").addEventListener("click", openSportsDrawer);
$("drawer-backdrop").addEventListener("click", closeDrawers);
document.querySelectorAll("[data-close-drawer]").forEach((button) =>
  button.addEventListener("click", closeDrawers)
);
document.querySelectorAll("[data-open-wallet]").forEach((button) =>
  button.addEventListener("click", openWallet)
);
document.querySelectorAll("[data-withdraw]").forEach((button) =>
  button.addEventListener("click", showWithdrawalInfo)
);
document.querySelectorAll("[data-menu-action]").forEach((button) =>
  button.addEventListener("click", () => {
    const action = button.dataset.menuAction;
    if (action === "myprofile") {
      closeDrawers();
      navigate("profile");
    } else if (action === "wallet") openWallet();
    else if (action === "transactions") {
      closeDrawers();
      navigate("transactions");
    } else if (action === "bethistory") {
      closeDrawers();
      navigate("mybets");
    } else if (action === "promotions") {
      closeDrawers();
      navigate("promotions");
    } else if (action === "affiliate") {
      closeDrawers();
      openNotice(
        "AbayBet Affiliate",
        "Invite friends with your Telegram link and earn 5% referral bonus on their first Telebirr deposit!"
      );
    } else if (action === "logout") {
      closeDrawers();
      openNotice("Close Mini App", "Telegram controls account authentication. Close this Mini App to exit; there is no separate app password or cash account.");
    }
  })
);
$("top-matches-button").addEventListener("click", () => {
  closeDrawers();
  navigate("sports", { league: "all", date: "all", topMatches: true });
});
$("upcoming-button").addEventListener("click", () => {
  closeDrawers();
  navigate("sports", { league: "all", date: "all", topMatches: false });
});
$("balance-toggle").addEventListener("click", () => {
  balanceHidden = !balanceHidden;
  localStorage.setItem("fb_balance_hidden", balanceHidden ? "1" : "0");
  $("balance").textContent = balanceHidden ? "••••" : window.lastBalance || "—";
  $("balance-toggle").setAttribute("aria-label", balanceHidden ? "Show balance" : "Hide balance");
});
$("deposit-button")?.addEventListener("click", () => openWallet("deposit"));
$("wallet-close")?.addEventListener("click", () => $("wallet-modal").classList.add("hidden"));
$("wallet-modal")?.addEventListener("click", (event) => {
  if (event.target === $("wallet-modal")) $("wallet-modal").classList.add("hidden");
});
$("tab-deposit")?.addEventListener("click", () => setWalletMode("deposit"));
$("tab-withdraw")?.addEventListener("click", () => setWalletMode("withdraw"));
$("tab-wallet-overview")?.addEventListener("click", () => setWalletMode("overview"));
$("wallet-go-btn")?.addEventListener("click", () => setWalletMode("overview"));
$("wallet-deposit-button")?.addEventListener("click", () => setWalletMode("deposit"));
$("wallet-withdraw-button")?.addEventListener("click", () => setWalletMode("withdraw"));

let depositMethod = "TELEBIRR";
let withdrawMethod = "TELEBIRR";
let depositInfo = null;

async function loadDepositInfo() {
  try {
    depositInfo = await api("/api/wallet/deposit-info");
  } catch (err) {
    depositInfo = null;
  }
  renderPayTo();
}

function renderPayTo() {
  const box = $("deposit-payto");
  if (!box) return;
  const entry = (depositInfo?.methods || []).find((m) => m.method === depositMethod);
  const account = (entry && entry.account) || "";
  $("deposit-merchant-id").textContent = account || "Not set up yet";
  $("deposit-merchant-name").textContent = account && entry.name ? entry.name : "";
  box.classList.toggle("unconfigured", !account);
  const copy = $("deposit-copy");
  if (copy) copy.disabled = !account;
  const hint = $("deposit-merchant-hint");
  if (hint) {
    hint.textContent = account
      ? `Send the amount to this ${entry.label} number, then paste the confirmation below.`
      : "This method is not accepting deposits right now — please use the other option.";
  }
}

document.querySelectorAll("#deposit-methods .provider-card").forEach((btn) =>
  btn.addEventListener("click", () => {
    depositMethod = btn.dataset.method;
    document.querySelectorAll("#deposit-methods .provider-card").forEach((b) => b.classList.toggle("active", b === btn));
    renderPayTo();
  })
);
document.querySelectorAll("#withdraw-methods .provider-card").forEach((btn) =>
  btn.addEventListener("click", () => {
    withdrawMethod = btn.dataset.method;
    document.querySelectorAll("#withdraw-methods .provider-card").forEach((b) => b.classList.toggle("active", b === btn));
  })
);

$("deposit-copy")?.addEventListener("click", async () => {
  const account = $("deposit-merchant-id")?.textContent?.trim();
  if (!account || account === "Not set up yet") return;
  try {
    await navigator.clipboard.writeText(account);
    openNotice("Merchant ID copied", account);
  } catch (err) {
    openNotice("Merchant ID", account);
  }
});

loadDepositInfo();

$("drawer-live-button")?.addEventListener("click", () => {
  closeDrawers();
  navigate("sports", { section: "live" });
});
$("hero-play-btn")?.addEventListener("click", () => navigate("games"));
$("see-all-games")?.addEventListener("click", () => navigate("games"));
document.querySelectorAll("[data-quick-game]").forEach((btn) =>
  btn.addEventListener("click", () => navigate("games"))
);
(function initWinnerTicker() {
  const winners = [
    ["2519*****69", "42,394.98"], ["2519*****12", "18,500.00"],
    ["2519*****84", "65,120.50"], ["2519*****33", "9,840.00"],
    ["2519*****07", "31,200.00"], ["2519*****51", "14,750.25"],
    ["2519*****92", "53,000.00"], ["2519*****18", "7,420.00"],
    ["2519*****45", "22,900.00"], ["2519*****76", "88,150.00"],
  ];
  let idx = 0;
  setInterval(() => {
    idx = (idx + 1) % winners.length;
    const [phone, amt] = winners[idx];
    if ($("winner-text")) $("winner-text").innerHTML = `${phone} won <b>ETB ${amt}</b>`;
    if ($("winner-page")) $("winner-page").textContent = `${idx + 1}/${winners.length}`;
  }, 4000);
})();
$("wallet-see-all").addEventListener("click", () => {
  $("wallet-modal").classList.add("hidden");
  navigate("transactions");
});
$("wallet-transactions").addEventListener("click", () => {
  $("wallet-modal").classList.add("hidden");
  navigate("transactions");
});
$("deposit-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const error = $("deposit-error");
  const submit = $("deposit-form").querySelector('button[type="submit"]');
  const submitLabel = submit.textContent;
  error.classList.add("hidden");
  submit.disabled = true;
  submit.textContent = "Verifying…";
  try {
    const reference = $("deposit-ref").value.trim();
    if (reference.length < 4) {
      throw new Error("Enter the transaction reference from your payment confirmation SMS.");
    }
    const res = await api("/api/wallet/deposit-requests", {
      method: "POST",
      body: JSON.stringify({
        amount: $("deposit-amount").value,
        payment_method: depositMethod,
        account_ref: $("deposit-phone").value.trim() || null,
        payment_ref: reference,
      }),
    });
    $("deposit-amount").value = "";
    $("deposit-ref").value = "";
    if (res.balance) setBalance(res.balance);
    await loadWallet();
    openNotice("Deposit", res.message || "Deposit request submitted.");
  } catch (err) {
    error.textContent = err.message;
    error.classList.remove("hidden");
  } finally {
    submit.disabled = false;
    submit.textContent = submitLabel;
  }
});

$("withdraw-form")?.addEventListener("submit", async (event) => {
  event.preventDefault();
  const error = $("withdraw-error");
  const submit = $("withdraw-form").querySelector('button[type="submit"]');
  error.classList.add("hidden");
  submit.disabled = true;
  try {
    const res = await api("/api/wallet/withdrawal-requests", {
      method: "POST",
      body: JSON.stringify({
        amount: $("withdraw-amount").value,
        payment_method: withdrawMethod,
        account_ref: $("withdraw-phone").value.trim(),
      }),
    });
    $("withdraw-amount").value = "";
    if (res.balance) setBalance(res.balance);
    await loadWallet();
    openNotice("Withdrawal", res.message || "Withdrawal request submitted.");
  } catch (err) {
    error.textContent = err.message;
    error.classList.remove("hidden");
  } finally {
    submit.disabled = false;
  }
});

document.querySelectorAll("#deposit-quick-amounts button").forEach((btn) =>
  btn.addEventListener("click", () => { $("deposit-amount").value = btn.dataset.amount; })
);
document.querySelectorAll("#withdraw-quick-amounts button").forEach((btn) =>
  btn.addEventListener("click", () => { $("withdraw-amount").value = btn.dataset.amount; })
);

document.querySelectorAll("#quick-stakes button").forEach((btn) =>
  btn.addEventListener("click", () => {
    $("slip-stake").value = btn.dataset.stake;
    slipStakes[activeSlipIndex] = Number(btn.dataset.stake);
    updateSlipTotals();
    updateSlipBar();
  })
);

$("slip-share")?.addEventListener("click", async () => {
  if (!slipPicks.length) return;
  try {
    const res = await api("/api/booking-codes", {
      method: "POST",
      body: JSON.stringify({ market_ids: slipPicks.map((p) => p.id) }),
    });
    openNotice("Booking Code Ready", `Share this AbayBet slip code with friends: ${res.code}`);
  } catch (err) {
    openNotice("Share failed", err.message);
  }
});

$("booking-code-load")?.addEventListener("click", async () => {
  const code = $("booking-code-input").value.trim();
  if (!code) return;
  try {
    const res = await api(`/api/booking-codes/${encodeURIComponent(code)}`);
    slipPicks = res.picks.map((p) => ({
      id: p.id,
      label: marketLabel(p.selection_key),
      odds: p.odds,
      market_type: p.market_type,
      match: p.match,
    }));
    slipTabs[activeSlipIndex] = slipPicks;
    updateSlipBar();
    if (slipPicks.length) openSlip();
    else openNotice("Empty code", "No open markets found for that booking code.");
  } catch (err) {
    openNotice("Invalid Booking Code", err.message);
  }
});
$("language-button").addEventListener("click", () => setLanguage(language === "en" ? "am" : "en"));
$("back-button").addEventListener("click", goBack);
tg?.BackButton?.onClick?.(goBack);
$("help-button").addEventListener("click", () => openNotice(
  "How to use the slip",
  "Choose a match, expand its league, then tap an available odds price. Enter a stake and confirm. Bets use virtual points and are accepted only while the market is open."
));
$("notice-close").addEventListener("click", () => $("notice-modal").classList.add("hidden"));
$("notice-ok").addEventListener("click", () => $("notice-modal").classList.add("hidden"));
$("notice-modal").addEventListener("click", (event) => {
  if (event.target === $("notice-modal")) $("notice-modal").classList.add("hidden");
});
$("slip").addEventListener("click", (event) => {
  if (event.target === $("slip")) closeSlip();
});
$("slip-open").addEventListener("click", () => openSlip());
$("slip-bar-open").addEventListener("click", () => openSlip());

const originalSetBalance = setBalance;
setBalance = function (text, currency) {
  window.lastBalance = text;
  originalSetBalance(balanceHidden ? "••••" : text, currency);
  $("balance-toggle").setAttribute("aria-label", balanceHidden ? "Show balance" : "Hide balance");
};

setLanguage(language);
setDayAfterTomorrowLabel();
syncNavigationChrome();
updateBackButton();
updateSlipBar();
(async function boot() {
  try {
    const me = await api("/api/me");
    setBalance(me.balance, me.currency);
    if (me.is_admin) $("admin-tab")?.classList.remove("hidden");
  } catch (err) {
    view.innerHTML = `<div class="empty-state">${esc(err.message)}<br><br>Open this app inside Telegram to authenticate.</div>`;
  }
  route();
  // Auto-refresh latest matches & live scores every 60 seconds.
  setInterval(async () => {
    if (state.tab !== "sports") return;
    try {
      if (state.section === "live") {
        await renderLive();
      } else {
        const data = await api("/api/matches");
        state.matches = data.items || [];
        populateCountries();
        populateSportFilter();
        renderMatchList();
      }
    } catch (e) { /* ignore background refresh errors */ }
  }, 60000);
})();

/* ---------------- HuluSport Jackpots, Promotions & Instant Games ---------------- */
async function renderJackpots() {
  view.innerHTML = '<div class="loading">Loading AbayBet Jackpots…</div>';
  const data = await api("/api/jackpots");
  if (!data.items.length) {
    view.innerHTML = '<div class="empty-state">No open jackpots right now.</div>';
    return;
  }
  view.replaceChildren();
  data.items.forEach((jp) => {
    const picks = new Array(jp.matches.length).fill(null);
    const card = document.createElement("section");
    card.className = "jackpot-card";
    card.innerHTML = `
      <div class="jackpot-hero">
        <div>
          <small>🏆 ${esc(jp.title)}</small>
          <strong>${Number(jp.prize_pool).toLocaleString()} ETB</strong>
        </div>
        <div style="text-align:right">
          <small>${esc(tr("ticketCost"))}</small>
          <strong>${esc(jp.ticket_cost)} ETB</strong>
        </div>
      </div>
      <div class="jp-matches"></div>
      <div class="jackpot-actions">
        <button type="button" class="btn ghost jp-auto">${esc(tr("autoPick"))}</button>
        <button type="button" class="btn primary jp-submit">${esc(tr("placeTicket"))} (${esc(jp.ticket_cost)} ETB)</button>
      </div>`;
    const list = card.querySelector(".jp-matches");
    const syncButtons = () => {
      list.querySelectorAll(".jackpot-match-row").forEach((row, idx) => {
        row.querySelectorAll(".jackpot-pick-btn").forEach((b) => {
          b.classList.toggle("active", picks[idx] === b.dataset.pick);
        });
      });
    };
    jp.matches.forEach((m, idx) => {
      const row = document.createElement("div");
      row.className = "jackpot-match-row";
      row.innerHTML = `
        <div class="jackpot-teams">${m.order}. ${esc(m.home_team)} vs ${esc(m.away_team)}
          <small>${esc(m.league || "Football")}</small>
        </div>
        <div class="jackpot-picks">
          <button type="button" class="jackpot-pick-btn" data-pick="1">1</button>
          <button type="button" class="jackpot-pick-btn" data-pick="X">X</button>
          <button type="button" class="jackpot-pick-btn" data-pick="2">2</button>
        </div>`;
      row.querySelectorAll(".jackpot-pick-btn").forEach((btn) =>
        btn.addEventListener("click", () => {
          picks[idx] = btn.dataset.pick;
          syncButtons();
        })
      );
      list.appendChild(row);
    });
    card.querySelector(".jp-auto").addEventListener("click", () => {
      const opts = ["1", "X", "2"];
      for (let i = 0; i < picks.length; i++) picks[i] = opts[Math.floor(Math.random() * 3)];
      syncButtons();
    });
    card.querySelector(".jp-submit").addEventListener("click", async () => {
      if (picks.some((p) => !p)) {
        openNotice("Incomplete Ticket", `Please pick 1, X, or 2 for all ${jp.matches.length} matches.`);
        return;
      }
      try {
        const res = await api(`/api/jackpots/${jp.id}/tickets`, {
          method: "POST",
          body: JSON.stringify({ picks }),
        });
        setBalance(res.balance);
        openNotice("Jackpot Ticket Placed", res.message);
      } catch (err) {
        openNotice("Jackpot Error", err.message);
      }
    });
    view.appendChild(card);
  });
}

async function renderPromotions() {
  view.innerHTML = '<div class="loading">Loading promotions…</div>';
  const data = await api("/api/promotions");
  const wrap = document.createElement("div");
  wrap.className = "promo-list";
  data.items.forEach((p) => {
    const card = document.createElement("article");
    card.className = "promo-card";
    card.innerHTML = `<span class="promo-badge">${esc(p.badge)}</span>
      <h3>${esc(p.title)}</h3>
      <p>${esc(p.description)}</p>`;
    wrap.appendChild(card);
  });
  view.replaceChildren(wrap);
}

async function renderGames() {
  view.innerHTML = `
    <section class="game-panel game-soon">
      <span class="game-soon-icon" aria-hidden="true">🎮</span>
      <strong>Games are coming soon</strong>
      <p>We're preparing new instant games. Check back shortly.</p>
    </section>`;
}
