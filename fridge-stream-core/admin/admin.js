/*
 * Stream Core admin dashboard: the page at /admin/ (layout in index.html, look in admin.css).
 * Plain browser JavaScript with no build step; everything lives inside this one IIFE.
 * Every call to Core goes through api() below with the admin token in X-Admin-Token; the routes
 * are /api/admin/... in api/admin_routes.py. Plugin pages shown in a frame use plugin-page.js.
 *
 * Pages are <section id="tab-<id>" class="panel"> in index.html. Sidebar buttons carry data-tab
 * (and data-sub to open one sub-page). activateTab() runs each page's loader when it is opened.
 *
 * Map, in file order (search for the section title):
 *   Helpers                  token, api(), error text, undo toast, high contrast, status lines
 *   Navigation               sidebar, sub-page pills, #page/sub addresses, phone drawer
 *   Menu modes + page sets   Live / Setup switch, PAGE_SETS (one menu entry, tabs across pages)
 *   Search                   the sidebar search over pages and settings
 *   Live controls  (live)    /api/admin/status, /credits; buttons press the real ones elsewhere
 *   Top-bar lights + Stream events (live)  /api/admin/status, /api/admin/activity (core/activity.py)
 *   Status page    (status)  /api/admin/status, /platforms/<name>/reconnect, /restart
 *   Sources & overlays (sources)  "sources" from /api/admin/status, Customise panels
 *   Alerts page    (alerts)  /api/admin/alerts/kinds, /alerts/test, /alerts/style, /overlay-css/...
 *   Chat overlay   (chatlook) /api/admin/chat/style
 *   Pictures and sounds (alerts + chat)  /api/admin/overlays/<name>/assets
 *   Stored files   (files)   /api/admin/media
 *   Chat widgets   (widgets) /api/admin/widgets
 *   Audience looks (looks)   in admin/audience-looks.js: /api/admin/audience-looks (Stream Rooms' bubbles + silhouettes)
 *   Read aloud (tts)         in admin/tts.js: /api/admin/tts... (also the Live controls "Read aloud" card)
 *   Merch & sponsors (promos) in admin/promos.js: /api/admin/promos... (also the Live controls "Merch & sponsors" card)
 *   Integrations   (integrations)  /api/admin/integrations, /commands/test, /games/<id>/...
 *   Users & points (users)   /api/admin/users, /users/<id>/points|link|merge|notes
 *   Chat history   (chat)    /api/admin/chat, /chat/export, /chat/clear
 *   Red flags + custom flags (redflags)  /api/admin/red-flags/...
 *   Plugins                  Settings → Plugins cards and plugin pages: /api/admin/plugins
 *   Config form    (config)  Settings pages for config.yaml: /api/admin/config, /avatars, /twitch/auth, /kick/auth
 *   Command groups (config/groups)     /api/admin/command-groups
 *   Reactions      (config/reactions)  /api/admin/reactions, /reactions/images, /reactions/test
 *   Commands editor (config/commands)  /api/admin/commands
 *   Paid           (paid)    /api/admin/paid/...
 *   Credits list   (creditslist)  /api/admin/credits/checklist...
 *   Credits        (credits) /api/admin/credits/..., live updates over /ws?credits=1
 *   Chat games     (fun)     /api/admin/chat_games/..., /api/admin/stage
 *   Page save bar            "Save changes" bar, unsaved marks, leave / reload warnings
 *   Start-up                 the last lines of the file
 *
 * Adding a page: its panel and sidebar button in index.html, its loader in activateTab(), and, if
 * it has settings, a section in setupPageSaver() so the save bar and unsaved warnings know it.
 * Build HTML from data with escapeHtml() / esc(): chat text and names must never reach innerHTML raw.
 */
(() => {
  // ------------------------------------------------------------------
  // Helpers: token, api(), error text, undo toast, high contrast, status lines
  // ------------------------------------------------------------------
  const $ = (id) => document.getElementById(id);
  const tokenKey = "stream_core_admin_token";
  // Plugin pages (#plg-...) are added after the page loads: remember where the address pointed
  // (without the sign-in link's #signin / #token= part, which tokenFromLink below takes out)
  const bootHash = /^#(?:signin|token=[^&]*)$/.test(location.hash || "") ? "" : location.hash;
  let bootLastTab = "";
  try { bootLastTab = (JSON.parse(localStorage.getItem("stream_core_admin_nav") || "{}") || {}).lastTab || ""; } catch (_) { /* none */ }

  /** The admin token: the one saved in this browser, else what is typed in the box. Sent as X-Admin-Token. */
  function token() {
    return localStorage.getItem(tokenKey) || $("token").value.trim();
  }

  /** Headers for every Core call (JSON body + admin token). */
  function headers() {
    return {
      "Content-Type": "application/json",
      "X-Admin-Token": token(),
    };
  }

  /** FastAPI answers errors as {"detail": ...}; show the detail, not the JSON around it. */
  function readableError(text, status, statusText) {
    let msg = text || statusText || ("HTTP " + status);
    try {
      const j = JSON.parse(text);
      const d = j && j.detail !== undefined ? j.detail : j && j.error;
      if (typeof d === "string") msg = d;
      else if (Array.isArray(d)) msg = d.map((x) => (x.loc ? x.loc.slice(1).join(".") + ": " : "") + (x.msg || JSON.stringify(x))).join("; ");
      else if (d && typeof d === "object") msg = JSON.stringify(d);
    } catch (_) {}
    if (status === 401 && !/token/i.test(msg)) msg = "Admin token missing or wrong. " + msg;
    return msg;
  }

  // A 401 anywhere: bring the token box back (it hides once a token is saved) and point at it.
  let tokenNag = 0;
  function needToken() {
    const row = $("token-row");
    if (!row) return;
    row.classList.remove("has-token");
    row.classList.add("needs-token");
    if ($("token-change")) $("token-change").hidden = true;
    if (!tokenNag) {
      tokenNag = 1;
      setStatus("Not signed in. Press \"Sign in on this PC\", or double-click \"Open Stream Core dashboard\" next to START Stream Core.bat.", false);
      ($("sign-in-here") || $("token")).focus();
    }
  }

  /**
   * "Deleted X · Undo" at the bottom of the page for edits that only change the form (nothing is
   * written until Save), instead of an "Are you sure?" box. Announced to screen readers.
   */
  let undoTimer = 0;
  function undoToast(message, undo) {
    let box = $("undo-toast");
    if (!box) {
      box = document.createElement("div");
      box.id = "undo-toast";
      box.className = "undo-toast";
      box.setAttribute("role", "status");
      box.setAttribute("aria-live", "polite");
      document.body.appendChild(box);
    }
    box.innerHTML = "";
    const msg = document.createElement("span");
    msg.textContent = message;
    const btn = document.createElement("button");
    btn.type = "button";
    btn.textContent = "Undo";
    btn.onclick = () => {
      box.hidden = true;
      clearTimeout(undoTimer);
      undo();
    };
    const close = document.createElement("button");
    close.type = "button";
    close.className = "link-btn";
    close.setAttribute("aria-label", "Dismiss");
    close.textContent = "×";
    close.onclick = () => { box.hidden = true; };
    box.append(msg, btn, close);
    box.hidden = false;
    clearTimeout(undoTimer);
    undoTimer = setTimeout(() => { box.hidden = true; }, 10000);
  }
  // Ctrl/Cmd+Z right after a delete undoes it too (not while typing in a box)
  document.addEventListener("keydown", (ev) => {
    if (!(ev.ctrlKey || ev.metaKey) || String(ev.key).toLowerCase() !== "z") return;
    const box = $("undo-toast");
    const t = ev.target;
    if (!box || box.hidden || (t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.isContentEditable))) return;
    ev.preventDefault();
    box.querySelector("button").click();
  });

  // High contrast: brighter text, solid borders, stronger focus outline. Follows the system
  // "more contrast" setting until you pick; the choice is remembered in this browser.
  const hcKey = "stream_core_high_contrast";
  function applyContrast() {
    let pref = null;
    try { pref = localStorage.getItem(hcKey); } catch (_) {}
    const on = pref === null ? window.matchMedia("(prefers-contrast: more)").matches : pref === "1";
    document.documentElement.classList.toggle("hc", on);
    const b = $("hc-toggle");
    if (b) b.setAttribute("aria-pressed", on ? "true" : "false");
  }
  if ($("hc-toggle")) {
    $("hc-toggle").onclick = () => {
      const on = !document.documentElement.classList.contains("hc");
      try { localStorage.setItem(hcKey, on ? "1" : "0"); } catch (_) {}
      applyContrast();
    };
  }
  applyContrast();

  // Write calls that worked / calls that failed. The page save bar compares these around a
  // section's own save handler (those catch their errors) to tell whether the save went through.
  var apiWrites = 0;
  var apiFails = 0;

  /**
   * Every call to Core goes through here. Adds the admin token; on an error status it throws an Error
   * with a readable message (and brings the token box back on 401). Returns parsed JSON, or the raw
   * Response for anything else (CSV, files) so the caller can read it as a blob.
   * Counts writes / failures in apiWrites / apiFails for the page save bar.
   */
  async function api(path, opts = {}) {
    const write = String(opts.method || "GET").toUpperCase() !== "GET";
    let res;
    try {
      res = await fetch(path, {
        ...opts,
        headers: { ...headers(), ...(opts.headers || {}) },
      });
    } catch (e) {
      apiFails += 1;
      throw e;
    }
    if (!res.ok) {
      apiFails += 1;
      const t = await res.text();
      if (res.status === 401) needToken();
      throw new Error(readableError(t, res.status, res.statusText));
    }
    if (write) apiWrites += 1;
    const ct = res.headers.get("content-type") || "";
    if (ct.includes("application/json")) return res.json();
    return res;
  }

  /** The status line in the top bar (#status): green when ok, red on errors. The two below do the same for the Config and Commands pages. */
  function setStatus(msg, ok = true) {
    const el = $("status");
    el.textContent = msg;
    el.style.color = ok ? "#53fc18" : "#ff5c5c";
  }

  function setCfgStatus(msg, ok = true) {
    const el = $("cfg-status");
    if (!el) return;
    el.textContent = msg;
    el.style.color = ok ? "#53fc18" : "#ff5c5c";
  }

  function setCmdStatus(msg, ok = true) {
    const el = $("cmd-status");
    if (!el) return;
    el.textContent = msg;
    el.style.color = ok ? "#53fc18" : "#ff5c5c";
  }

  // Token: the sign-in link and the token box in the top bar.
  // "change-me" is never accepted any more — paste the real token.
  // Core's sign-in link is …/admin/#signin (main.dashboard_link: the shortcuts, the page Core opens
  // at start, Settings › Points "Copy sign-in link"). It holds no token: the page asks Core for it
  // with signInHere() below, so the token never sits in the address bar or the browser history.
  // Older links (…/admin/#token=…) still work: the token is stored and dropped from the address.
  // Either way the marker is taken out of the address before the page routes on it.
  let signInFromLink = false;
  (function tokenFromLink() {
    let hash = location.hash || "";
    const m = /(?:^#|&)token=([^&]+)/.exec(hash);
    if (m) {
      try {
        localStorage.setItem(tokenKey, decodeURIComponent(m[1]).trim());
      } catch (e) { /* storage blocked: the box below still works */ }
      hash = hash.replace(/(^#|&)token=[^&]+/, "$1");
    }
    if (/(?:^#|&)signin(?=&|$)/.test(hash)) {
      signInFromLink = true;
      hash = hash.replace(/(^#|&)signin(?=&|$)/, "$1");
    }
    if (hash === location.hash) return;
    hash = hash.replace(/^#&/, "#").replace(/&$/, "").replace(/^#$/, "");
    history.replaceState(null, "", location.pathname + location.search + hash);
  })();
  $("token").value = localStorage.getItem(tokenKey) || "";

  // "Sign in on this PC": Core hands its token to its own dashboard page on its own PC
  // (POST /api/admin/sign-in-here, checks in core/dashboard_signin.py), then the page carries on
  // as if the token had been pasted and saved. Elsewhere Core says why it can't, in the status line.
  // Also run once at load when the address said #signin (tokenFromLink above).
  async function signInHere() {
    try {
      const res = await fetch("/api/admin/sign-in-here", { method: "POST" });
      const text = await res.text();
      if (!res.ok) throw new Error(readableError(text, res.status, res.statusText));
      const got = String((JSON.parse(text) || {}).token || "").trim();
      if (!got) throw new Error("Stream Core sent no token.");
      $("token").value = got;
      $("save-token").click();
      setStatus("Signed in", true);
    } catch (e) {
      setStatus(String(e.message || e) + " You can also paste the token from data\\admin_token.txt.", false);
    }
  }
  if ($("sign-in-here")) $("sign-in-here").onclick = signInHere;

  $("save-token").onclick = () => {
    localStorage.setItem(tokenKey, $("token").value.trim());
    tokenNag = 0;
    $("token-row").classList.remove("needs-token");
    setStatus("Token saved");
    refreshStats();
    loadStatus();
    loadUsers();
    addPluginPages();
    if ($("tab-alerts") && $("tab-alerts").classList.contains("active")) {
      initAlertsTab(true);
    }
    if ($("tab-integrations") && $("tab-integrations").classList.contains("active")) {
      initIntegrationsTab(true);
    }
  };
  // the #signin link: sign in now that "Save token" (which signInHere presses) has its handler
  if (signInFromLink) signInHere();

  // ------------------------------------------------------------------
  // Navigation: flat sidebar -> page -> (optional) sub-page pills.
  // One sub-page is shown at a time; there are no accordions to open.
  // Address is #page or #page/sub so Back works and links can deep-link.
  // ------------------------------------------------------------------
  const navStateKey = "stream_core_admin_nav";
  // Config sub-pages that the "Save config.yaml" bar applies to.
  const YAML_SUBS = new Set(["core", "games", "points", "advanced"]);

  /** localStorage JSON helpers: a broken value or blocked storage falls back quietly. */
  function loadJson(key, fallback) {
    try {
      return JSON.parse(localStorage.getItem(key) || "") || fallback;
    } catch {
      return fallback;
    }
  }

  function saveJson(key, value) {
    try {
      localStorage.setItem(key, JSON.stringify(value));
    } catch (_) { /* ignore quota */ }
  }

  /**
   * A page's sub-page stack (.acc-stack[data-acc] in index.html) and its sub-page ids (data-sub on
   * each .acc). An .acc with data-aside is not a sub-page: it stays visible beside every one.
   */
  function stackFor(tabId) {
    const panel = $("tab-" + tabId);
    return panel ? panel.querySelector(".acc-stack[data-acc]") : null;
  }

  function subsFor(tabId) {
    const stack = stackFor(tabId);
    if (!stack) return [];
    return [...stack.querySelectorAll(":scope > .acc[data-sub]:not([data-aside])")].map((el) => el.dataset.sub);
  }

  // Every paged stack: sub-pages always open, summaries hidden by CSS.
  document.querySelectorAll(".acc-stack[data-acc]").forEach((stack) => {
    stack.classList.add("paged");
    if (stack.querySelector(":scope > .acc[data-aside]")) stack.classList.add("has-aside");
    stack.querySelectorAll(":scope > .acc[data-sub]").forEach((el) => {
      el.open = true;
      const sum = el.querySelector(":scope > summary");
      if (sum) sum.addEventListener("click", (ev) => ev.preventDefault());
    });
  });

  /**
   * Show one sub-page of a page: the one asked for, else the last one used (remembered in
   * localStorage under navStateKey), else the first. Returns the id shown, or null when the page
   * has no sub-pages.
   */
  function showSub(tabId, sub) {
    const stack = stackFor(tabId);
    if (!stack) return null;
    const subs = subsFor(tabId);
    if (!subs.length) return null;
    const nav = loadJson(navStateKey, {});
    const remembered = (nav.subs || {})[tabId];
    const pick = subs.includes(sub) ? sub : subs.includes(remembered) ? remembered : subs[0];
    stack.querySelectorAll(":scope > .acc[data-sub]").forEach((el) => {
      const on = el.hasAttribute("data-aside") || el.dataset.sub === pick;
      el.hidden = !on;
      el.open = true;
    });
    const bar = document.querySelector('.subtabs[data-subtabs="' + stack.dataset.acc + '"]');
    if (bar) {
      bar.querySelectorAll(".subtab[data-sub]").forEach((b) => {
        const on = b.dataset.sub === pick;
        b.classList.toggle("active", on);
        b.setAttribute("aria-selected", on ? "true" : "false");
        b.tabIndex = on ? 0 : -1;
      });
    }
    const panel = $("tab-" + tabId);
    if (panel) panel.dataset.sub = pick;
    if (tabId === "config" && panel) panel.classList.toggle("yaml-sub", YAML_SUBS.has(pick));
    nav.subs = { ...(nav.subs || {}), [tabId]: pick };
    saveJson(navStateKey, nav);
    return pick;
  }

  // ------------------------------------------------------------------
  // Menu modes + page sets (index.html .admin-nav). Live = what you touch mid-stream, Setup =
  // what you set once; each .nav-group carries data-mode. A "page set" is one menu entry
  // (data-set) covering several pages or sub-pages: those pages show a row of tabs across the
  // set (.set-tabs, drawn by renderSetTabs) instead of having menu entries of their own.
  // Keep PAGE_SETS in step with the data-set names in index.html; each item is
  // [page id, sub-page id or null for "any sub-page", tab label].
  // ------------------------------------------------------------------
  const PAGE_SETS = {
    thanks: [["paid", null, "Paid messages"], ["creditslist", null, "Credits checklist"]],
    chatflags: [["chat", null, "Chat history"], ["redflags", null, "Red flags"]],
    links: [["sources", null, "Overlay links"], ["integrations", "overlays", "More overlays"]],
    chatbox: [["chatlook", null, "Your style"], ["widgets", null, "Ready-made widgets"]],
    cmds: [["config", "commands", "Chat commands"], ["config", "reactions", "Reactions"],
           ["config", "groups", "Command groups"], ["integrations", "tester", "Try a command"]],
    connect: [["config", "core", "Platforms"], ["status", null, "Connection check"]],
    // Setup > Stream Rooms settings (admin/rooms-setup.js PAGES; tab-rooms sub-pages in index.html)
    roomset: [["rooms", "room", "Room & sound"], ["rooms", "screen", "Big screen"], ["rooms", "chat", "Chat windows"],
              ["rooms", "audience", "Audience"], ["rooms", "reactions", "Reactions & games"], ["rooms", "people", "Presenters & Co-stream"]],
  };
  const MODES = ["live", "setup"];
  const modeKey = "stream_core_admin_mode";

  /** The [page, sub] pairs one menu entry covers: its set, else just its own data-tab / data-sub. */
  function navCovers(btn) {
    const set = btn.dataset.set && PAGE_SETS[btn.dataset.set];
    if (set) return set.map(([t, sb]) => [t, sb]);
    return [[btn.dataset.tab, btn.dataset.sub || null]];
  }

  /** "live" or "setup": the mode of the menu group a sidebar entry sits in. */
  function navModeOf(btn) {
    const g = btn.closest(".nav-group[data-mode]");
    return g ? g.dataset.mode : "live";
  }

  function currentMode() {
    const on = document.querySelector(".nav-mode-btn[aria-pressed=\"true\"]");
    return on ? on.dataset.mode : "live";
  }

  /**
   * The menu entry that owns a page (and sub-page). An entry naming that exact sub-page beats
   * one covering the whole page; on a tie the entry in the mode showing now wins. null for none.
   * Used by markNav (highlight), setPageTitle and the search's "where" names.
   */
  function navButtonFor(tabId, sub) {
    let best = null;
    let bestScore = 0;
    const mode = currentMode();
    document.querySelectorAll(".admin-nav .tab").forEach((b) => {
      let score = 0;
      navCovers(b).forEach(([t, sb]) => {
        if (t !== tabId) return;
        if (sb && sb === sub) score = Math.max(score, 3);
        else if (!sb) score = Math.max(score, 2);
      });
      if (!score) return;
      if (navModeOf(b) === mode) score += 0.5;
      if (score > bestScore) {
        best = b;
        bestScore = score;
      }
    });
    return best;
  }

  /**
   * "live" or "setup": which menu mode a page (and sub-page) belongs to, whatever mode is showing
   * now. The best-matching entry wins (exact sub-page over whole page); on a tie Live wins, so a
   * page used mid-stream is never treated as set-once. For admin/fold-cards.js, which starts cards
   * folded on Setup pages and open on Live pages.
   */
  function pageMode(tabId, sub) {
    let bestScore = 0;
    let mode = "setup";
    document.querySelectorAll(".admin-nav .tab").forEach((b) => {
      let score = 0;
      navCovers(b).forEach(([t, sb]) => {
        if (t !== tabId) return;
        if (sb && sb === sub) score = Math.max(score, 3);
        else if (!sb) score = Math.max(score, 2);
      });
      if (!score || score < bestScore) return;
      const m = navModeOf(b);
      if (score > bestScore || m === "live") mode = m;
      bestScore = score;
    });
    return mode;
  }
  window.AdminNav = { modeOf: pageMode };

  /** Show one mode's menu groups (the switch at the top of the sidebar). Remembered in this browser. */
  function setMode(mode) {
    if (!MODES.includes(mode)) mode = "live";
    document.querySelectorAll(".nav-mode-btn").forEach((b) => b.setAttribute("aria-pressed", b.dataset.mode === mode ? "true" : "false"));
    document.querySelectorAll(".admin-nav .nav-group[data-mode]").forEach((g) => {
      g.hidden = g.dataset.mode !== mode;
    });
    document.body.dataset.menuMode = mode;
    try { localStorage.setItem(modeKey, mode); } catch (_) { /* private window */ }
  }
  document.querySelectorAll(".nav-mode-btn").forEach((b) => {
    b.onclick = () => setMode(b.dataset.mode);
  });
  try { setMode(localStorage.getItem(modeKey) || "live"); } catch (_) { setMode("live"); }

  /**
   * The row of tabs across a page set, at the top of the page (under the title). Only drawn when
   * the open page belongs to a set; clicking a tab opens that page through go().
   */
  function renderSetTabs(tabId, sub, btn) {
    const panel = $("tab-" + tabId);
    if (!panel) return;
    const head = panel.querySelector(":scope > .page-head");
    let bar = panel.querySelector(":scope > .page-head > .set-tabs");
    const set = btn && btn.dataset.set && PAGE_SETS[btn.dataset.set];
    if (!set || !head) {
      if (bar) bar.hidden = true;
      return;
    }
    if (!bar) {
      bar = document.createElement("div");
      bar.className = "set-tabs";
      bar.setAttribute("role", "tablist");
      const title = head.querySelector(".page-title");
      if (title) title.after(bar);
      else head.prepend(bar);
      bar.addEventListener("click", (ev) => {
        const b = ev.target.closest(".set-tab");
        if (b) go(b.dataset.tab, b.dataset.sub || undefined);
      });
    }
    bar.hidden = false;
    bar.innerHTML = set.map(([t, sb, label]) => {
      const on = t === tabId && (!sb || sb === sub);
      return `<button type="button" role="tab" class="set-tab${on ? " active" : ""}" aria-selected="${on}" ` +
        `data-tab="${escapeHtml(t)}" data-sub="${escapeHtml(sb || "")}">${escapeHtml(label)}</button>`;
    }).join("");
  }

  /** Highlight the sidebar entry for this page and flip the menu to that entry's mode. Returns the entry. */
  function markNav(tabId, sub) {
    const hit = navButtonFor(tabId, sub);
    document.querySelectorAll(".admin-nav .tab").forEach((b) => {
      const on = b === hit;
      b.classList.toggle("active", on);
      if (on) b.setAttribute("aria-current", "page");
      else b.removeAttribute("aria-current");
    });
    if (hit) {
      if (navModeOf(hit) !== currentMode()) setMode(navModeOf(hit));
      if ($("nav-toggle-label")) $("nav-toggle-label").textContent = hit.dataset.title || hit.textContent.trim();
    }
    return hit;
  }

  // Page title at the top of every page (the sidebar name; Settings pages use the sub name).
  document.querySelectorAll(".panel").forEach((panel) => {
    if (panel.querySelector(":scope > .page-head")) return;
    const head = document.createElement("div");
    head.className = "page-head";
    head.innerHTML = '<h2 class="page-title"></h2>';
    panel.prepend(head);
    const intro = panel.querySelector(":scope > .tab-intro");
    if (intro) head.appendChild(intro);
  });

  /** The page's heading: its menu entry's name (data-title when the entry has a badge in it). */
  function setPageTitle(tabId, sub, btn) {
    const panel = $("tab-" + tabId);
    const h = panel && panel.querySelector(":scope > .page-head .page-title");
    if (!h) return;
    const el = btn || navButtonFor(tabId, sub);
    h.textContent = el ? (el.dataset.title || el.textContent.trim()) : tabId;
  }

  /**
   * Show a page and load its data. tabId is the panel id without "tab-" (index.html). The loaders
   * below run each time the page is switched to (not when only the sub-page changes); a new page in
   * index.html that needs data gets its loader added here. Uses replaceState: go() is the one that
   * adds a Back/Forward history entry.
   */
  function activateTab(tabId, sub) {
    const panel = $("tab-" + tabId);
    if (!panel) return;
    // index.html marks Live controls active before anything has loaded, so the first visit still loads.
    const wasActive = panel.classList.contains("active") && panel.dataset.opened === "1";
    panel.dataset.opened = "1";
    document.querySelectorAll(".panel").forEach((p) => p.classList.toggle("active", p === panel));
    const pick = showSub(tabId, sub);
    const navBtn = markNav(tabId, pick);
    setPageTitle(tabId, pick, navBtn);
    renderSetTabs(tabId, pick, navBtn);
    const nav = loadJson(navStateKey, {});
    nav.lastTab = tabId;
    saveJson(navStateKey, nav);
    const hash = "#" + tabId + (pick ? "/" + pick : "");
    if (location.hash !== hash) history.replaceState(null, "", hash);
    if (!wasActive) window.scrollTo(0, 0);
    if (liveTimer && tabId !== "live") {
      clearInterval(liveTimer);
      liveTimer = 0;
    }
    // #live/sender (what Stream Rooms opens for its "Open sender page" while linked to Core,
    // stream-rooms core/rooms_remote.gd CORE_SENDER_PATH): the "Share to Stream Rooms" card.
    // Checked on every visit, also when Live is already showing.
    if (tabId === "live" && sub === "sender" && window.RoomsSender) window.RoomsSender.open();
    if (wasActive) return;
    if (tabId === "config") {
      loadConfigForm();
      loadGroups();
      loadCommands();
      loadReactions();
    }
    if (tabId === "live") {
      loadLive();
      loadFun();
      // the "Read aloud" card (admin/tts.js), shown only while text-to-speech is on
      if (window.TtsPage) window.TtsPage.openLive();
      // the "Merch & sponsors" card (admin/promos.js), shown only while it is on and a promo runs today
      if (window.PromoPage) window.PromoPage.openLive();
      // the "Video requests" card (admin/discord.js), shown only while video requests are on
      if (window.DiscordPage) window.DiscordPage.openLive();
      // Arrange, the Pinned and Scenes cards (admin/live-extras.js)
      if (window.LiveExtras) window.LiveExtras.openLive();
    }
    if (tabId === "fun") loadFun();
    if (tabId === "status") loadStatus();
    if (tabId === "sources") loadSources();
    if (tabId === "alerts") initAlertsTab();
    if (tabId === "chatlook") {
      loadChatStyle();
      loadOverlayAssets("chat");
    }
    if (tabId === "files") loadFiles();
    if (tabId === "phone") loadPhoneRemote();
    if (tabId === "widgets") loadWidgets();
    // Audience looks lives in its own file (admin/audience-looks.js, loaded before this one)
    if (tabId === "looks" && window.AudienceLooksPage) window.AudienceLooksPage.open();
    // Stream Rooms settings live in their own file (admin/rooms-setup.js, loaded before this one)
    if (tabId === "rooms" && window.RoomsSetup) window.RoomsSetup.open(pick);
    // Read aloud (TTS) lives in its own file (admin/tts.js, loaded before this one)
    if (tabId === "tts" && window.TtsPage) window.TtsPage.open();
    // Merch & sponsors lives in its own file (admin/promos.js, loaded before this one)
    if (tabId === "promos" && window.PromoPage) window.PromoPage.open();
    // Discord & video requests lives in its own file (admin/discord.js, loaded before this one)
    if (tabId === "discord" && window.DiscordPage) window.DiscordPage.open();
    if (tabId === "integrations") initIntegrationsTab();
    if (tabId === "credits") initCreditsTab();
    if (tabId === "chat") {
      loadChat();
      refreshChatLogBanner();
    }
    if (tabId === "paid") initPaidTab();
    if (tabId === "creditslist") initCreditsListTab();
    if (tabId === "redflags") {
      if (!(PAGE_SAVER && (PAGE_SAVER.isDirty("rf") || PAGE_SAVER.isDirty("cf")))) loadRedFlags();
      refreshChatLogBanner();
    }
  }

  /** Navigate on a click: asks about unsaved edits first (pageCanLeave), adds a history entry, closes the phone drawer. */
  function go(tabId, sub) {
    if (!pageCanLeave(tabId)) return;
    if (typeof setNavOpen === "function" && narrow) setNavOpen(false);
    const hash = "#" + tabId + (sub ? "/" + sub : "");
    if (location.hash !== hash) history.pushState(null, "", hash);
    activateTab(tabId, sub);
  }

  // Pages that moved into a plugin: old links and bookmarks land on the plugin's page
  const MOVED_TABS = { market: "plg-stonks-main" };
  function movedTab(tabId) {
    return MOVED_TABS[tabId] || tabId;
  }

  /** Open the page named in the address (#page or #page/sub) on Back / Forward. False when it names no page. */
  function routeFromHash() {
    const raw = decodeURIComponent((location.hash || "").replace(/^#/, ""));
    if (!raw) return false;
    const [asked, sub] = raw.split("/");
    const tabId = movedTab(asked);
    if (!$("tab-" + tabId)) return false;
    if (!pageCanLeave(tabId)) {
      // Back / Forward away from unsaved edits: stay, and put the address back
      const cur = document.querySelector(".panel.active");
      const here = cur ? cur.id.replace(/^tab-/, "") : "";
      if (here) history.pushState(null, "", "#" + here + (cur.dataset.sub ? "/" + cur.dataset.sub : ""));
      return true;
    }
    activateTab(tabId, sub);
    return true;
  }

  document.querySelectorAll(".admin-nav .tab").forEach((btn) => {
    btn.onclick = () => {
      go(btn.dataset.tab, btn.dataset.sub);
      setNavOpen(false);
    };
  });

  // Narrow screens (phone / tablet beside the stream): the sidebar becomes a drawer behind "☰ Menu".
  var narrow = window.matchMedia("(max-width: 900px)");
  function setNavOpen(open) {
    const on = !!open && narrow.matches;
    document.body.classList.toggle("nav-open", on);
    if ($("nav-toggle")) $("nav-toggle").setAttribute("aria-expanded", on ? "true" : "false");
    if (on && $("nav-search")) $("nav-search").focus();
  }
  if ($("nav-toggle")) $("nav-toggle").onclick = () => setNavOpen(!document.body.classList.contains("nav-open"));
  document.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape" && document.body.classList.contains("nav-open")) {
      setNavOpen(false);
      $("nav-toggle").focus();
    }
  });
  document.addEventListener("click", (ev) => {
    if (!document.body.classList.contains("nav-open")) return;
    if (ev.target.closest("#admin-nav") || ev.target.closest("#nav-toggle")) return;
    setNavOpen(false);
  });
  narrow.addEventListener("change", () => setNavOpen(false));
  document.querySelectorAll(".subtabs").forEach((bar) => {
    const panel = bar.closest(".panel");
    bar.setAttribute("role", "tablist");
    bar.querySelectorAll(".subtab[data-sub]").forEach((b) => {
      b.setAttribute("role", "tab");
      b.setAttribute("aria-selected", b.classList.contains("active") ? "true" : "false");
    });
    bar.addEventListener("click", (ev) => {
      const btn = ev.target.closest(".subtab[data-sub]");
      if (btn && panel) go(panel.id.replace(/^tab-/, ""), btn.dataset.sub);
    });
    // Left / Right / Home / End move between the pills, like any tab list
    bar.addEventListener("keydown", (ev) => {
      const tabs = [...bar.querySelectorAll(".subtab[data-sub]")].filter((b) => !b.hidden);
      const i = tabs.indexOf(document.activeElement);
      if (i < 0) return;
      const next = { ArrowRight: i + 1, ArrowLeft: i - 1, Home: 0, End: tabs.length - 1 }[ev.key];
      if (next == null) return;
      ev.preventDefault();
      const t = tabs[(next + tabs.length) % tabs.length];
      t.focus();
      t.click();
    });
  });
  window.addEventListener("popstate", routeFromHash);
  window.addEventListener("hashchange", routeFromHash);

  // ------------------------------------------------------------------
  // Search: pages, sub-pages and every labelled setting.
  // ------------------------------------------------------------------
  let searchIndex = [];
  let searchHits = [];
  let searchSel = 0;

  /** A label's own text without its inputs, help text and options (for the search index). */
  function cleanText(el) {
    const c = el.cloneNode(true);
    // (.rs-*: Stream Rooms settings' badge, slider readout and the panel tab name in a legend)
    // a folding card's title is a button (admin/fold-cards.js .fc-fold): keep its words, drop the button
    c.querySelectorAll(".fc-fold").forEach((b) => b.replaceWith(...b.childNodes));
    c.querySelectorAll(".fc-sum").forEach((n) => n.remove());
    c.querySelectorAll("input, select, textarea, button, .field-help, option, output, .rs-badge, .rs-slot, .rs-tab").forEach((n) => n.remove());
    return c.textContent.replace(/\s+/g, " ").trim();
  }

  /** "Page › Tab" name shown under a search hit (the menu entry, then the set tab or sub-page pill). */
  function pageTitle(tabId, sub) {
    const btn = navButtonFor(tabId, sub);
    let title = btn ? (btn.dataset.title || btn.textContent.trim()) : tabId;
    const set = btn && btn.dataset.set && PAGE_SETS[btn.dataset.set];
    const item = set && set.find(([t, sb]) => t === tabId && (!sb || sb === sub));
    if (item && set.length > 1) title += " › " + item[2];
    if (sub && !(item && item[1]) && !(btn && btn.dataset.sub === sub)) {
      const pill = document.querySelector('#tab-' + tabId + ' .subtab[data-sub="' + sub + '"]');
      if (pill) title += " › " + pill.textContent.trim();
    }
    return title;
  }

  /**
   * Rebuilt every time the search box gets focus, so plugin pages and settings drawn after load are
   * found. Indexes sidebar entries, sub-page pills, and every label / legend / heading on every page
   * except Live controls.
   */
  function buildSearchIndex() {
    const out = [];
    const seen = new Set();
    const add = (text, tabId, sub, el, kind, group, keywords) => {
      if (!text || text.length < 2) return;
      const key = tabId + "|" + (sub || "") + "|" + (group || "") + "|" + text.toLowerCase();
      if (seen.has(key)) return;
      seen.add(key);
      const where = pageTitle(tabId, sub) + (group && group.toLowerCase() !== text.toLowerCase() ? " › " + group : "");
      out.push({ text, tabId, sub: sub || "", el, kind, where, lc: text.toLowerCase(), kw: (keywords || "").toLowerCase() });
    };
    document.querySelectorAll(".admin-nav .tab").forEach((b) => add(b.dataset.title || b.textContent.trim(), b.dataset.tab, b.dataset.sub, null, "page", "", b.dataset.keywords));
    // every tab of a page set is a page hit of its own ("Red flags" finds Chat & flags › Red flags)
    Object.values(PAGE_SETS).forEach((set) => set.forEach(([t, sb, label]) => add(label, t, sb || "", null, "page")));
    document.querySelectorAll(".subtab[data-sub]").forEach((b) => {
      const panel = b.closest(".panel");
      if (panel && panel.hasAttribute("data-menu-subs")) return;
      if (panel) add(b.textContent.trim(), panel.id.replace(/^tab-/, ""), b.dataset.sub, null, "page");
    });
    document.querySelectorAll(".panel label, .panel legend, .panel h3, .panel .acc > summary, .panel .cs-motion, .panel .cs-preset").forEach((el) => {
      const panel = el.closest(".panel");
      if (!panel) return;
      const tabId = panel.id.replace(/^tab-/, "");
      if (tabId === "live") return;
      const acc = el.closest(".acc-stack.paged > .acc[data-sub]");
      const sub = acc && !acc.hasAttribute("data-aside") ? acc.dataset.sub : "";
      const isChip = el.classList.contains("cs-motion") || el.classList.contains("cs-preset");
      const text = isChip ? (el.querySelector("b") || el).textContent.trim() : cleanText(el);
      if (text.length > 70) return;
      const fs = el.closest("fieldset");
      const legend = fs && fs.querySelector(":scope > legend");
      let group = legend && legend !== el ? cleanText(legend) : "";
      if (isChip) group = el.classList.contains("cs-motion") ? "Motion" : "Preset";
      add(text, tabId, sub, el, el.tagName === "LABEL" || isChip ? "setting" : "section", group);
    });
    searchIndex = out;
  }

  /** Every typed word must appear; pages and prefix matches rank first. Shows the best 12. */
  function renderSearch(q) {
    const box = $("nav-results");
    q = q.trim().toLowerCase();
    if (!q) {
      box.hidden = true;
      searchHits = [];
      return;
    }
    const words = q.split(/\s+/);
    const score = (it) => {
      const hay = it.lc + " " + it.where.toLowerCase() + " " + it.kw;
      if (!words.every((w) => hay.includes(w))) return -1;
      let s = 0;
      if (it.lc.startsWith(q)) s += 4;
      if (it.lc.includes(q)) s += 2;
      if (it.kind === "page") s += 3;
      if (it.kind === "section") s += 1;
      return s;
    };
    searchHits = searchIndex
      .map((it) => ({ it, s: score(it) }))
      .filter((x) => x.s >= 0)
      .sort((a, b) => b.s - a.s || a.it.text.length - b.it.text.length)
      .slice(0, 12)
      .map((x) => x.it);
    searchSel = 0;
    box.innerHTML = searchHits.length
      ? searchHits.map((it, i) =>
          `<button type="button" class="nav-hit${i === 0 ? " sel" : ""}" data-i="${i}">` +
          `<span>${escapeHtml(it.text)}</span><small>${escapeHtml(it.kind === "page" && !it.sub ? "Page" : it.where)}</small></button>`
        ).join("")
      : `<div class="nav-none">Nothing matches “${escapeHtml(q)}”</div>`;
    box.hidden = false;
  }

  /** Go to a search hit's page, scroll to the setting, flash it and focus its input. */
  function openHit(it) {
    if (!it) return;
    const input = $("nav-search");
    input.value = "";
    renderSearch("");
    input.blur();
    go(it.tabId, it.sub || undefined);
    if (!it.el) return;
    // a hit inside a folded card (admin/fold-cards.js) opens that card first, so there is something to scroll to
    if (window.FoldCards) window.FoldCards.reveal(it.el);
    const target = it.el.closest(".acc > summary") ? it.el.closest(".acc") : it.el;
    setTimeout(() => {
      target.scrollIntoView({ behavior: "smooth", block: "center" });
      target.classList.remove("flash");
      void target.offsetWidth;
      target.classList.add("flash");
      const field = it.el.tagName === "LABEL" ? it.el.querySelector("input, select, textarea") : null;
      if (field) setTimeout(() => field.focus({ preventScroll: true }), 350);
    }, 60);
  }

  // For admin/live-extras.js (Ctrl+K and the help panel): the same index and "open this hit" as
  // the sidebar search, and go() to open a page.
  window.AdminSearch = {
    build: () => { buildSearchIndex(); return searchIndex; },
    open: openHit,
    go: (tabId, sub) => go(tabId, sub),
    pageTitle,
  };

  if ($("nav-search")) {
    const input = $("nav-search");
    input.addEventListener("focus", () => {
      buildSearchIndex();
      renderSearch(input.value);
    });
    input.addEventListener("input", () => renderSearch(input.value));
    input.addEventListener("keydown", (ev) => {
      const box = $("nav-results");
      const items = [...box.querySelectorAll(".nav-hit")];
      if (ev.key === "ArrowDown" || ev.key === "ArrowUp") {
        ev.preventDefault();
        if (!items.length) return;
        searchSel = (searchSel + (ev.key === "ArrowDown" ? 1 : -1) + items.length) % items.length;
        items.forEach((b, i) => b.classList.toggle("sel", i === searchSel));
        items[searchSel].scrollIntoView({ block: "nearest" });
      } else if (ev.key === "Enter") {
        ev.preventDefault();
        openHit(searchHits[searchSel]);
      } else if (ev.key === "Escape") {
        input.value = "";
        renderSearch("");
        input.blur();
      }
    });
    input.addEventListener("blur", () => setTimeout(() => { $("nav-results").hidden = true; }, 150));
    $("nav-results").addEventListener("mousedown", (ev) => {
      const b = ev.target.closest(".nav-hit");
      if (!b) return;
      ev.preventDefault();
      openHit(searchHits[Number(b.dataset.i)]);
    });
    document.addEventListener("keydown", (ev) => {
      if (ev.key !== "/" || ev.ctrlKey || ev.metaKey || ev.altKey) return;
      const t = ev.target;
      if (t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName))) return;
      ev.preventDefault();
      input.focus();
    });
  }

  // ------------------------------------------------------------------
  // Token: collapse the field once a token is saved.
  // ------------------------------------------------------------------
  function syncTokenRow() {
    const row = $("token-row");
    if (!row) return;
    const has = !!localStorage.getItem(tokenKey);
    row.classList.toggle("has-token", has);
    if ($("token-change")) $("token-change").hidden = !has;
  }
  if ($("token-change")) {
    $("token-change").onclick = () => {
      $("token-row").classList.remove("has-token");
      $("token-change").hidden = true;
      $("token").focus();
    };
  }
  if ($("save-token")) $("save-token").addEventListener("click", syncTokenRow);
  syncTokenRow();

  // ------------------------------------------------------------------
  // Live controls page (tab live): status chips, quick buttons, the command box
  // ------------------------------------------------------------------
  let liveTimer = 0;

  // Live buttons press the real button on the feature page, so each action
  // has one implementation.
  document.addEventListener("click", (ev) => {
    const btn = ev.target.closest("[data-proxy]");
    if (!btn) return;
    const real = $(btn.dataset.proxy);
    if (real) real.click();
  });

  /**
   * Live controls: platform / game chips, a list of problems, viewers, chat per minute and credits.
   * GET /api/admin/status. Also refreshes the restart banner and the YouTube box. Re-run every 15 s
   * by loadLive() while the page is open.
   */
  async function loadLiveStatus() {
    const box = $("live-status");
    if (!box) return;
    try {
      const s = await api("/api/admin/status");
      const chips = [];
      const problems = [];
      for (const [name, p] of Object.entries(s.platforms || {})) {
        if (!p.configured_enabled && !p.running) continue;
        const word = p.running ? "" : p.state === "retrying" ? " retrying" : " stopped";
        const line = platformLine(name, p, s.server_time);
        chips.push(`<span title="${escapeHtml(line.text)}">${pill(!!p.running, escapeHtml(name) + word)}</span>`);
        if (!p.running || line.quiet) problems.push(`<li>${line.html}</li>`);
      }
      for (const [name, g] of Object.entries(s.games || {})) {
        if (!g.configured_enabled && !g.running) continue;
        chips.push(pill(!!g.running, escapeHtml(name) + (g.running ? "" : " stopped")));
      }
      if (!chips.length) chips.push(firstRunHint());
      renderRestartBanner(s);
      renderYouTubeBox(s);
      const m = s.metrics || {};
      const cr = s.credits || {};
      const rx = s.reactions || {};
      if ($("live-stage-state")) {
        const cur = (rx.stage || {}).curtain;
        $("live-stage-state").textContent = !rx.game_connected ? "Stream Rooms not connected" : cur ? "curtain " + cur : "";
      }
      // The curtain card is only there while Stream Rooms is connected (its buttons do nothing otherwise)
      if ($("live-stage-card")) $("live-stage-card").hidden = !rx.game_connected;
      renderTopLights(s);
      box.innerHTML =
        `<div class="live-chips">${chips.join("")}</div>` +
        (problems.length ? `<ul class="status-list live-problems">${problems.join("")}</ul>` : "") +
        `<div class="live-metrics">` +
        `<span>Viewers <strong>${m.viewers ?? 0}</strong></span>` +
        `<span>Chat / min <strong>${Number(m.cpm ?? 0).toFixed(1)}</strong></span>` +
        `<span>Credits <strong>${cr.running ? (cr.count || 0) + " names" : "off"}</strong></span>` +
        `<span class="muted">${new Date().toLocaleTimeString()}</span></div>`;
    } catch (e) {
      box.innerHTML = `<span class="muted">Can't reach Core: ${escapeHtml(String(e.message || e))}</span>`;
    }
  }

  // ------------------------------------------------------------------
  // Live controls: the Stream Rooms card (work list item 13). GET /api/admin/rooms gives
  // {connected, state}; state is Stream Rooms' rooms_state packet (stream-rooms core/rooms_remote.gd
  // build_state: room, rooms, paused, focus, clean, curtain, views, screen, sender, volume, ambience,
  // presenters, costream, sources). Buttons with data-rooms POST {action, value} to /api/admin/rooms
  // (core/reactions.py ROOMS_ACTIONS). Polled every ROOMS_POLL_MS while the Live page shows.
  // ------------------------------------------------------------------
  const ROOMS_POLL_MS = 2000;
  let roomsTimer = 0;
  let roomsDragging = false;   // a sound slider is held: don't move it under the mouse

  /** One status line on the card: a coloured dot and text (ok = green, else amber). */
  function roomsLine(ok, text) {
    return `<div class="rooms-line"><span class="dot ${ok ? "ok" : "warn"}"></span>${escapeHtml(text)}</div>`;
  }

  async function loadRoomsCard() {
    const card = $("live-stage-card");
    if (!card) return;
    let r;
    try {
      r = await api("/api/admin/rooms");
    } catch (_) {
      return;   // Core unreachable: the status card already says so
    }
    card.hidden = !r.connected;
    // the "Share to Stream Rooms" card shows (and starts its sender) from the same answer
    if (window.RoomsSender) window.RoomsSender.update(r);
    const st = r.state;
    if (!r.connected || !st) return;
    $("live-stage-state").textContent = "curtain " + (st.curtain || "?");
    const scr = st.screen || {};
    const snd = st.sender || {};
    const lines = [roomsLine(!!scr.ok, "Big screen: " + (scr.text || "?"))];
    if (scr.mode === "capture" || snd.connected) {
      lines.push(roomsLine(!!snd.connected && !!snd.sharing,
        !snd.connected ? "Sender page not open" : !snd.sharing ? "Sender open, not sharing yet"
          : "Sender: " + (snd.label || "tab") + " (" + (snd.fps || 0) + " fps)" + (snd.audio ? "" : ", no sound")));
    }
    $("rooms-lines").innerHTML = lines.join("");
    renderRoomsSources(st);
    for (const [id, on] of [["rooms-pause", st.paused], ["rooms-focus", st.focus], ["rooms-clean", st.clean]]) {
      if ($(id)) $(id).setAttribute("aria-pressed", on ? "true" : "false");
    }
    $("rooms-playpause").hidden = scr.mode !== "file";
    // room list: rebuilt only when it changed, so an open dropdown isn't closed under the mouse
    const sel = $("rooms-room");
    const sig = JSON.stringify(st.rooms || []);
    if (sel.dataset.sig !== sig) {
      sel.dataset.sig = sig;
      sel.innerHTML = (st.rooms || []).map(([id, name]) => `<option value="${escapeHtml(id)}">${escapeHtml(name)}</option>`).join("");
    }
    if (document.activeElement !== sel) sel.value = st.room || "";
    const views = st.views || [];
    $("rooms-views").innerHTML = views.length
      ? views.map((v) => `<button data-rooms="view" data-value="${escapeHtml(v.id)}" title="${v.key ? "Number key " + v.key + " in the game" : ""}">` +
          `${v.key ? "<small>" + v.key + "</small> " : ""}${escapeHtml(v.name || v.id)}</button>`).join("")
      : '<span class="muted">This room has no camera views.</span>';
    if (!roomsDragging) {
      $("rooms-volume").value = st.volume ?? 0.8;
      $("rooms-ambience").value = st.ambience ?? 0.5;
    }
    const pres = st.presenters || [];
    $("rooms-presenters-box").hidden = !pres.length;
    $("rooms-presenters").innerHTML = pres.map((p) =>
      `<button data-rooms="presenter" data-value="${p.n}:${p.on ? "off" : "on"}" aria-pressed="${p.on}" ` +
      `title="${escapeHtml(p.source || "")}">Presenter ${p.n}</button>`).join("");
    // Podiums on set that show a tab or window but have none yet (p.feed: that podium's row on the
    // sender page, stream-rooms rooms_remote.gd build_state): a Pick button each, which opens the
    // browser's share box through the "Share to Stream Rooms" card (admin/rooms-sender.js
    // pickPresenter). The podium's full feed line is on Setup > Stream Rooms > Presenters & Co-stream.
    const waiting = pres.filter((p) => p.on && p.source === "tab" && !(p.feed && p.feed.active));
    $("rooms-presenters-feed").hidden = !waiting.length;
    $("rooms-presenters-feed").innerHTML = waiting.map((p) =>
      `<span>Presenter ${p.n} has no tab or window yet.</span> ` +
      `<button type="button" data-pick-presenter="${p.n}">Pick it</button>`).join("<br>");
    const co = st.costream || {};
    $("rooms-costream-box").hidden = !co.role || co.role === "off";
    $("rooms-costream").textContent = (co.text || "") + (co.remote ? " · remote: " + co.remote : "");
    $("rooms-remote-take").hidden = co.role !== "host" || !!co.has_remote;
    $("rooms-remote-ask").hidden = co.role !== "guest" || !!co.has_remote;
  }

  // ── Big screen picker (the card's "Big screen" row) ──
  // The dropdown's values: "tab" (open the sender page), "ndi:<name>", "spout:<name>", "video"
  // (the link box shows). The lists come from the game's state "sources" (stream-rooms
  // core/rooms_remote.gd _sources_line); Show sends ndi / spout / video (core/reactions.py ROOMS_ACTIONS).
  let roomsSenderUrl = "";
  let roomsSourceSig = "";
  let roomsSourceTouched = false;   // picked in the dropdown, Show not pressed yet: don't move it
  // This dashboard runs in a browser on the same PC as Core (and so, normally, as Stream Rooms):
  // only then can it open the game's 127.0.0.1 sender page itself.
  const ROOMS_SAME_PC = ["127.0.0.1", "localhost", "::1", "[::1]"].includes(location.hostname);

  /** Fill the Big screen dropdown when the game's lists or the source showing change (not while it's open). */
  function renderRoomsSources(st) {
    const sel = $("rooms-source");
    if (!sel) return;
    const src = st.sources || {};
    const mode = (st.screen || {}).mode || "";
    roomsSenderUrl = src.sender_url || "";
    const now = mode === "capture" ? "tab" : mode === "ndi" && src.ndi_on ? "ndi:" + src.ndi_on
      : mode === "spout" && src.spout_on ? "spout:" + src.spout_on : mode === "file" ? "video" : "";
    const sig = JSON.stringify([src.ndi, src.ndi_ok, src.spout, src.spout_ok, now]);
    if (sig === roomsSourceSig || document.activeElement === sel) return;
    roomsSourceSig = sig;
    const keep = sel.value;
    // one group per kind; a kind with nothing to pick says why (add-on missing / nothing found)
    const group = (label, kind, names, ok, none) =>
      `<optgroup label="${escapeHtml(label)}">` +
      (!ok ? `<option disabled>(the ${escapeHtml(label.split(" ")[0])} add-on isn't loaded)</option>`
        : !(names || []).length ? `<option disabled>(${escapeHtml(none)})</option>`
          : names.map((n) => `<option value="${escapeHtml(kind + ":" + n)}">${escapeHtml(n)}</option>`).join("")) +
      "</optgroup>";
    sel.innerHTML =
      '<option value="tab">Browser tab or window (sender page)</option>' +
      '<option value="video">Video link or file</option>' +
      group("NDI (OBS, NDI Tools)", "ndi", src.ndi, src.ndi_ok !== false, "no NDI sources found") +
      group("Spout (programs on this PC)", "spout", src.spout, src.spout_ok !== false, "no Spout senders running");
    // follow what the screen shows now, unless the person has picked something and not pressed Show yet
    const want = (roomsSourceTouched ? keep : now || keep) || "tab";
    sel.value = [...sel.options].some((o) => o.value === want && !o.disabled) ? want : "tab";
    roomsSourceHint();
  }

  /** The link box and the line under the picker follow the dropdown. */
  function roomsSourceHint() {
    const v = ($("rooms-source") || {}).value || "";
    if ($("rooms-video")) $("rooms-video").hidden = v !== "video";
    const hint = $("rooms-source-hint");
    if (!hint) return;
    hint.textContent = v === "tab"
      ? (ROOMS_SAME_PC ? "Show opens the sender in the \"Share to Stream Rooms\" card below." : "Show opens the sender in the default browser on the game's PC.") +
        " Click Share there and pick the tab or window; it goes on the big screen by itself."
      : v === "video" ? "A YouTube (or similar) link is downloaded and converted first; a file path plays straight away."
        : v.startsWith("spout:") ? "A program on this PC (VTube Studio, VSeeFace, OBS with Spout2...). Picture only, no sound."
          : v.startsWith("ndi:") ? "From OBS (DistroAV) or NDI Tools, with its sound." : "";
  }

  if ($("rooms-source")) {
    $("rooms-source").addEventListener("change", () => {
      roomsSourceTouched = true;
      roomsSourceHint();
    });
  }
  if ($("rooms-source-show")) {
    $("rooms-source-show").addEventListener("click", () => {
      roomsSourceTouched = false;
      roomsSourceSig = "";   // redraw on the next poll, following what the screen shows then
      const v = $("rooms-source").value || "";
      if (v === "tab") {
        // The sender page only answers on the game's PC (127.0.0.1). This dashboard open on that PC
        // runs it right here, in the "Share to Stream Rooms" card (admin/rooms-sender.js). On a
        // phone or another PC that would share from the wrong device, so the game opens a sender
        // in its own PC's default browser instead (rooms action "sender", stream-rooms
        // rooms_remote.gd open_sender_page: Core's #live/sender there). The tab is then picked there.
        if (roomsSenderUrl && ROOMS_SAME_PC && window.RoomsSender) window.RoomsSender.open();
        else if (roomsSenderUrl && ROOMS_SAME_PC) window.open(roomsSenderUrl, "_blank", "noopener");
        else if (roomsSenderUrl) roomsSend("sender", "open", "sender page (opened on the game's PC)");
        else if ($("live-stage-msg")) $("live-stage-msg").textContent = "Stream Rooms hasn't said where its sender page is yet.";
      } else if (v === "video") {
        const link = ($("rooms-video").value || "").trim();
        if (link) roomsSend("video", link, "video");
        else $("rooms-video").focus();
      } else if (v.includes(":")) {
        const i = v.indexOf(":");
        roomsSend(v.slice(0, i), v.slice(i + 1), v.slice(i + 1));
      }
    });
  }
  if ($("rooms-video")) {
    $("rooms-video").addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") $("rooms-source-show").click();
    });
  }

  /** Send one card button / control to Stream Rooms, then refresh the card. */
  async function roomsSend(action, value, label) {
    try {
      await api("/api/admin/rooms", { method: "POST", body: JSON.stringify({ action, value }) });
      if ($("live-stage-msg")) $("live-stage-msg").textContent = label ? "Sent: " + label : "";
    } catch (e) {
      if ($("live-stage-msg")) $("live-stage-msg").textContent = String(e.message || e);
    }
    setTimeout(loadRoomsCard, 400);
  }

  // "Pick it" next to a podium waiting for a tab (loadRoomsCard above): straight from the click, so
  // the browser lets the sender open its share box (admin/rooms-sender.js pickPresenter).
  document.addEventListener("click", (ev) => {
    const b = ev.target.closest("[data-pick-presenter]");
    if (!b || !window.RoomsSender) return;
    const msg = window.RoomsSender.pickPresenter(Number(b.dataset.pickPresenter), true);
    if ($("live-stage-msg")) $("live-stage-msg").textContent = msg;
  });

  document.addEventListener("click", (ev) => {
    const b = ev.target.closest("[data-rooms]");
    if (!b) return;
    roomsSend(b.dataset.rooms, b.dataset.value || "", b.textContent.trim());
  });
  if ($("rooms-room")) $("rooms-room").addEventListener("change", (ev) => roomsSend("room", ev.target.value, "room"));
  for (const [id, action] of [["rooms-volume", "volume"], ["rooms-ambience", "ambience"]]) {
    const el = $(id);
    if (!el) continue;
    el.addEventListener("pointerdown", () => { roomsDragging = true; });
    el.addEventListener("pointerup", () => { roomsDragging = false; });
    el.addEventListener("change", () => { roomsDragging = false; roomsSend(action, Number(el.value), ""); });
  }

  /** Live controls credits card: GET /api/admin/credits, drawn by the Credits page's own render functions. */
  async function loadLiveCredits() {
    try {
      const data = await api("/api/admin/credits");
      creditsEnabled = !!data.enabled;
      renderCreditsOnOff();
      renderCreditsPlay(data.play);
      renderCreditsRoster(data.roster);
      connectCreditsWs();
    } catch (e) {
      if ($("live-crd-state")) $("live-crd-state").textContent = String(e.message || e);
    }
  }

  /** Live controls alert buttons: one per alert kind; each presses the matching preset on the Alerts page. */
  async function loadLiveAlerts() {
    const host = $("live-alerts");
    if (!host) return;
    await initAlertsTab();
    const kinds = alertKinds || [];
    if (!kinds.length) {
      host.innerHTML = '<span class="muted">No alert kinds (is the token saved?)</span>';
      return;
    }
    host.innerHTML = "";
    kinds.forEach((k) => {
      const b = document.createElement("button");
      b.type = "button";
      b.textContent = k.label;
      b.onclick = () => {
        const real = document.querySelector('#alert-presets button[data-kind="' + k.kind + '"]');
        if (real) real.click();
      };
      host.appendChild(b);
    });
    if ($("live-alert-user") && $("alert-username")) {
      $("live-alert-user").textContent = $("alert-username").value || "TestViewer";
    }
  }

  // ------------------------------------------------------------------
  // Top-bar platform lights: a dot per chat platform that is switched on (green = chat arriving,
  // red = stopped / retrying). Drawn from /api/admin/status by loadLiveStatus, and every 30 s by
  // the start-up timer below on other pages. Replaces the old Status page in the menu (still
  // reachable as Connect platforms › Connection check).
  // ------------------------------------------------------------------
  function renderTopLights(s) {
    const box = $("top-lights");
    if (!box || !s) return;
    const rows = Object.entries(s.platforms || {}).filter(([, p]) => p.configured_enabled || p.running);
    box.innerHTML = rows.map(([name, p]) => {
      const state = p.running ? "on" : "off";
      const word = p.running ? "connected" : p.state === "retrying" ? "retrying" : "not connected";
      return `<a class="top-light ${state}" href="#status" title="${escapeHtml(name)}: ${word}">` +
        `<i aria-hidden="true"></i>${escapeHtml(name.charAt(0).toUpperCase() + name.slice(1))}` +
        `<span class="visually-hidden"> ${word}</span></a>`;
    }).join("");
  }
  async function refreshTopLights() {
    if (!token()) return;
    try {
      renderTopLights(await api("/api/admin/status"));
    } catch (_) { /* the status line already says when Core can't be reached */ }
  }

  // ------------------------------------------------------------------
  // Live controls "Stream events" window: polls GET /api/admin/activity?after=<last id> every
  // 3 s while the Live page is open (core/activity.py keeps the list). Newest line on top; the box
  // has a fixed height (admin.css .live-feed) so it scrolls inside instead of moving the page.
  // Kinds and labels match core/activity.py KINDS and the filter buttons in index.html.
  // ------------------------------------------------------------------
  const LIVE_FEED_KINDS = { alert: "Alert", redeem: "Redeem", command: "Command", game: "Game", flag: "Flag", stream: "Stream", error: "Error" };
  const FEED_MAX = 200;           // lines kept in the window
  const FEED_POLL_MS = 3000;
  let feedLast = 0;               // highest activity id seen (sent back as ?after=)
  let feedRows = [];              // newest first
  let feedKind = "";              // filter: "" = all
  let feedPaused = false;
  let feedTimer = 0;

  function feedTime(ts) {
    const d = new Date(ts * 1000);
    return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  }

  function renderFeed() {
    const box = $("live-feed");
    if (!box) return;
    const rows = feedRows.filter((r) => !feedKind || r.kind === feedKind);
    if (!rows.length) {
      box.innerHTML = `<p class="muted">${feedRows.length ? "Nothing of this kind yet." :
        "Nothing yet. Alerts, redeems, commands and errors show up here as they happen."}</p>`;
      return;
    }
    box.innerHTML = rows.slice(0, FEED_MAX).map((r) =>
      `<div class="feed-row feed-${escapeHtml(r.kind)}"><time>${feedTime(r.ts)}</time>` +
      `<span class="feed-kind">${escapeHtml(LIVE_FEED_KINDS[r.kind] || r.kind)}</span>` +
      `<span class="feed-text">${escapeHtml(r.text)}${r.count > 1 ? ` <span class="muted">×${r.count}</span>` : ""}</span></div>`
    ).join("");
  }

  async function pollFeed() {
    if (feedPaused || !token() || !$("tab-live") || !$("tab-live").classList.contains("active")) return;
    try {
      const data = await api("/api/admin/activity?after=" + feedLast);
      if ((data.last || 0) < feedLast) {
        // Core restarted: its list starts again from 1
        feedLast = 0;
        feedRows = [];
      }
      (data.items || []).forEach((it) => {
        // a repeated error comes back with a new id: replace the older copy of that line
        feedRows = feedRows.filter((r) => !(r.kind === "error" && it.kind === "error" && r.text === it.text));
        feedRows.unshift(it);
      });
      feedRows = feedRows.slice(0, FEED_MAX);
      feedLast = Math.max(feedLast, data.last || 0);
      if ($("live-feed-state")) $("live-feed-state").textContent = "";
      if ((data.items || []).length) renderFeed();
    } catch (e) {
      if ($("live-feed-state")) $("live-feed-state").textContent = "paused: " + String(e.message || e);
    }
  }

  if ($("live-feed-filters")) {
    $("live-feed-filters").addEventListener("click", (ev) => {
      const b = ev.target.closest("button[data-kind]");
      if (!b) return;
      feedKind = b.dataset.kind;
      $("live-feed-filters").querySelectorAll("button[data-kind]").forEach((x) => x.setAttribute("aria-pressed", x === b ? "true" : "false"));
      renderFeed();
    });
  }
  if ($("live-feed-pause")) {
    $("live-feed-pause").onclick = () => {
      feedPaused = !feedPaused;
      $("live-feed-pause").textContent = feedPaused ? "Resume" : "Pause";
      $("live-feed-pause").setAttribute("aria-pressed", feedPaused ? "true" : "false");
      $("live-feed-state").textContent = feedPaused ? "paused" : "";
      if (!feedPaused) pollFeed();
    };
  }
  if ($("live-feed-clear")) {
    $("live-feed-clear").onclick = () => {
      feedRows = [];
      renderFeed();
    };
  }

  // ------------------------------------------------------------------
  // Live controls "Highlighted message" card (core/highlights.py, api/highlight_routes.py).
  // Polls GET /api/admin/highlight/recent?after=<seq> and GET /api/admin/highlight every 2 s
  // while the Live page is open. ★ on a line = POST /api/admin/highlight {platform, message_id};
  // Next / Clear / × on a queue row change what /overlay/highlight.html shows.
  // highlightLine() is also used by the ★ on Chat & flags rows (loadChat).
  // ------------------------------------------------------------------
  const HL_POLL_MS = 2000;
  const HL_LINES = 80;            // lines kept in the Recent chat box
  let hlLast = 0;                 // highest seq seen (sent back as ?after=)
  let hlLines = [];               // newest first
  let hlTimer = 0;

  // Kick sends emotes as [emote:ID:NAME] in the text: show just the name here
  function hlText(text) {
    return String(text || "").replace(/\[emote:\d+:([^\]]+)\]/g, "$1");
  }

  function hlWho(row) {
    const u = row.user || {};
    return u.display_name || u.username || "?";
  }

  function renderHighlightState(st) {
    if (!st) return;
    const now = $("live-hl-now");
    if (now) {
      const c = st.current;
      now.innerHTML = c
        ? `<span class="hl-who">${escapeHtml(hlWho(c))}</span>${escapeHtml(hlText(c.message))}`
        : '<span class="muted">Nothing on screen.</span>';
    }
    if ($("live-hl-state")) {
      $("live-hl-state").textContent = st.current ? "on screen" + (st.queue_len ? `, ${st.queue_len} waiting` : "") : "";
    }
    const q = $("live-hl-queue");
    if (q) {
      const rows = st.queue || [];
      q.hidden = !rows.length;
      q.innerHTML = rows.map((r) =>
        `<li><strong>${escapeHtml(r.name)}</strong> ${escapeHtml(hlText(r.message))}` +
        `<button type="button" class="link-btn" data-hl-remove="${Number(r.id)}" title="Take it out of the queue">×</button></li>`
      ).join("");
    }
    const set = st.settings;
    if (set && $("live-hl-hold") && document.activeElement !== $("live-hl-hold")) {
      $("live-hl-hold").value = set.hold_sec;
      $("live-hl-avatar").checked = !!set.show_avatar;
    }
  }

  function renderHighlightPick() {
    const box = $("live-hl-pick");
    if (!box) return;
    if (!hlLines.length) {
      box.innerHTML = '<p class="muted">Chat shows up here as it comes in.</p>';
      return;
    }
    box.innerHTML = hlLines.map((r) =>
      `<div class="hl-line${r.flagged ? " flagged" : ""}">` +
      (r.flagged
        ? '<span title="Red-flagged: stays off stream">🚩</span>'
        : `<button type="button" class="hl-star" data-hl-seq="${Number(r.seq)}" title="Highlight this on stream">★</button>`) +
      `<span><span class="hl-who">${escapeHtml(hlWho(r))}</span>${escapeHtml(hlText(r.message))}</span></div>`
    ).join("");
  }

  /** Put a chat line on the highlight overlay. ``row`` needs platform + message_id; message / user
   *  go along so an older saved line (Chat & flags) still works after it left Core's recent list. */
  async function highlightLine(row) {
    try {
      const res = await api("/api/admin/highlight", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ platform: row.platform, message_id: row.message_id || "",
                               message: row.message || "", user: row.user || {} }),
      });
      renderHighlightState(res);
      setStatus(res.on_screen ? "Highlighted on stream" : `Highlight queued (${res.queue_len} waiting)`);
    } catch (e) {
      setStatus(String(e.message || e), false);
    }
  }

  async function pollHighlight() {
    if (!token() || !$("tab-live") || !$("tab-live").classList.contains("active")) return;
    try {
      const [recent, st] = await Promise.all([
        api(`/api/admin/highlight/recent?after=${hlLast}&limit=${HL_LINES}`),
        api("/api/admin/highlight"),
      ]);
      if (recent.reset) hlLines = [];
      (recent.items || []).forEach((r) => hlLines.unshift(r));
      hlLines = hlLines.slice(0, HL_LINES);
      hlLast = recent.last || 0;
      if (recent.reset || (recent.items || []).length) renderHighlightPick();
      renderHighlightState(st);
      if ($("live-hl-pick-state")) $("live-hl-pick-state").textContent = "";
    } catch (e) {
      if ($("live-hl-pick-state")) $("live-hl-pick-state").textContent = "paused: " + String(e.message || e);
    }
  }

  if ($("live-hl-pick")) {
    $("live-hl-pick").addEventListener("click", (ev) => {
      const b = ev.target.closest("button[data-hl-seq]");
      if (!b) return;
      const row = hlLines.find((r) => r.seq === Number(b.dataset.hlSeq));
      if (row) highlightLine(row);
    });
  }
  if ($("live-hl-queue")) {
    $("live-hl-queue").addEventListener("click", async (ev) => {
      const b = ev.target.closest("button[data-hl-remove]");
      if (!b) return;
      try {
        renderHighlightState(await api("/api/admin/highlight/remove", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ id: Number(b.dataset.hlRemove) }),
        }));
      } catch (e) { setStatus(String(e.message || e), false); }
    });
  }
  for (const [id, path] of [["live-hl-next", "next"], ["live-hl-clear", "clear"]]) {
    if (!$(id)) continue;
    $(id).onclick = async () => {
      try {
        renderHighlightState(await api("/api/admin/highlight/" + path, { method: "POST" }));
      } catch (e) { setStatus(String(e.message || e), false); }
    };
  }
  if ($("live-hl-save")) {
    $("live-hl-save").onclick = async () => {
      try {
        const res = await api("/api/admin/highlight/settings", {
          method: "PUT", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ hold_sec: Number($("live-hl-hold").value) || 0, show_avatar: $("live-hl-avatar").checked }),
        });
        $("live-hl-msg").textContent = "Saved.";
        $("live-hl-hold").value = res.settings.hold_sec;
      } catch (e) { $("live-hl-msg").textContent = String(e.message || e); }
    };
  }

  // ------------------------------------------------------------------
  // Setup → Phone remote (api/phone_admin_routes.py; the door itself is api/phone_server.py).
  // On/off switch, the PC's home address, paired phones with Remove, and Add a phone: a QR code
  // (vendor/qrcode-generator, window.qrcode) of http://<PC>:3860/phone/#pair=<one-time token>
  // plus the 6-digit code, both valid PAIR seconds. While the box is open the list refreshes
  // every 2 s, so the new phone shows up as soon as it pairs.
  // ------------------------------------------------------------------
  let phoneTimer = 0;
  let phoneLeftTimer = 0;
  let phoneInfo = null;

  function phoneTime(ts) {
    if (!ts) return "never";
    const d = new Date(ts * 1000);
    return d.toLocaleDateString() + " " + d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  }

  function renderPhoneRemote(info) {
    phoneInfo = info;
    const st = info.status || {};
    if (document.activeElement !== $("phone-on")) $("phone-on").checked = !!st.running;
    $("phone-stop-on-exit").checked = !!(info.settings || {}).stop_on_exit;
    if (document.activeElement !== $("phone-host")) $("phone-host").value = (info.settings || {}).host || "";
    $("phone-state").innerHTML = st.running
      ? `On. Phones open <code>${escapeHtml(st.url)}</code>`
      : st.error ? `<span class="bad">Off: ${escapeHtml(st.error)}</span>`
        : `Off. When on, phones reach it at <code>http://${escapeHtml(info.address_guess || "this PC")}:${info.port}/phone/</code>`;
    const net = $("phone-net");
    net.hidden = info.network !== "Public";
    if (info.network === "Public") {
      net.innerHTML = '<span class="bad">Windows has this Wi-Fi marked <strong>Public</strong>, so the firewall will keep the phone out.</span> ' +
        "Open Windows Settings → Network &amp; internet → Wi-Fi (or Ethernet) → your network, and pick <strong>Private network</strong>.";
    }
    $("phone-add").disabled = !st.running;
    $("phone-add").title = st.running ? "" : "Switch the phone remote on first";
    const phones = info.phones || [];
    $("phone-list").innerHTML = phones.length ? `<table class="data-table"><thead><tr><th>Phone</th><th>Paired</th><th>Last used</th><th></th></tr></thead><tbody>` +
      phones.map((p) => `<tr><td>${escapeHtml(p.name)}</td><td>${phoneTime(p.created)}</td><td>${phoneTime(p.last_used)}</td>` +
        `<td><button type="button" data-phone-remove="${escapeHtml(p.id)}">Remove</button></td></tr>`).join("") + "</tbody></table>"
      : '<span class="muted">No phones paired yet.</span>';
    if ($("phone-pair").hidden === false && !info.pairing_open) closePhonePair(phones.length ? "Paired." : "");
  }

  async function loadPhoneRemote() {
    try {
      renderPhoneRemote(await api("/api/admin/phone-remote"));
    } catch (e) {
      $("phone-state").textContent = String(e.message || e);
    }
  }

  function closePhonePair(msg) {
    $("phone-pair").hidden = true;
    clearInterval(phoneTimer);
    clearInterval(phoneLeftTimer);
    phoneTimer = phoneLeftTimer = 0;
    if (msg) $("phone-msg").textContent = msg;
  }

  if ($("phone-on")) {
    $("phone-on").onchange = async () => {
      const on = $("phone-on").checked;
      $("phone-msg").textContent = on ? "Switching on…" : "Switching off…";
      try {
        await api("/api/admin/phone-remote/enabled", { method: "PUT", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ enabled: on }) });
        $("phone-msg").textContent = on ? "On." : "Off.";
        if (!on) closePhonePair();
      } catch (e) {
        $("phone-msg").textContent = String(e.message || e);
      }
      loadPhoneRemote();
    };
    $("phone-save").onclick = async () => {
      try {
        await api("/api/admin/phone-remote/settings", { method: "PUT", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ stop_on_exit: $("phone-stop-on-exit").checked, host: $("phone-host").value.trim() }) });
        $("phone-msg").textContent = "Saved." + (phoneInfo && phoneInfo.status && phoneInfo.status.running && $("phone-host").value.trim()
          ? " Switch it off and on again to use the new address." : "");
        loadPhoneRemote();
      } catch (e) { $("phone-msg").textContent = String(e.message || e); }
    };
    $("phone-add").onclick = async () => {
      try {
        const p = await api("/api/admin/phone-remote/pair", { method: "POST" });
        const qr = window.qrcode ? window.qrcode(0, "M") : null;
        if (qr) {
          qr.addData(p.qr_url);
          qr.make();
          $("phone-qr").innerHTML = qr.createSvgTag({ cellSize: 6, margin: 2, scalable: true });
        } else {
          $("phone-qr").textContent = "(QR code library missing: type the code instead)";
        }
        $("phone-url").textContent = p.url;
        $("phone-code").textContent = p.code.slice(0, 3) + " " + p.code.slice(3);
        $("phone-pair").hidden = false;
        $("phone-msg").textContent = "";
        const until = Date.now() + p.expires_in * 1000;
        const tick = () => {
          const left = Math.max(0, Math.round((until - Date.now()) / 1000));
          $("phone-left").textContent = left ? `Works for ${left} more seconds, for one phone.` : "Expired.";
          if (!left) closePhonePair("The code ran out. Press Add a phone again.");
        };
        tick();
        clearInterval(phoneLeftTimer);
        phoneLeftTimer = setInterval(tick, 1000);
        clearInterval(phoneTimer);
        phoneTimer = setInterval(loadPhoneRemote, 2000);
      } catch (e) { $("phone-msg").textContent = String(e.message || e); }
    };
    $("phone-pair-cancel").onclick = async () => {
      closePhonePair();
      try { await api("/api/admin/phone-remote/pair/cancel", { method: "POST" }); } catch (_) {}
    };
    $("phone-list").addEventListener("click", async (ev) => {
      const b = ev.target.closest("button[data-phone-remove]");
      if (!b || !confirm("Remove this phone? It stops working at once; pair it again to use it.")) return;
      try {
        await api("/api/admin/phone-remote/phones/" + encodeURIComponent(b.dataset.phoneRemove), { method: "DELETE" });
        loadPhoneRemote();
      } catch (e) { $("phone-msg").textContent = String(e.message || e); }
    });
  }

  /** Live controls page opened: load everything, then refresh the status every 15 s (activateTab clears the timer on leaving). */
  function loadLive() {
    loadLiveStatus();
    loadLiveCredits();
    loadLiveAlerts();
    pollFeed();
    // the feed timer checks for itself whether the Live page is showing, so it can stay running
    if (!feedTimer) feedTimer = setInterval(pollFeed, FEED_POLL_MS);
    // Highlighted message card: same idea, its own timer
    pollHighlight();
    if (!hlTimer) hlTimer = setInterval(pollHighlight, HL_POLL_MS);
    // Stream Rooms card: its own quicker timer, only while the Live page shows
    loadRoomsCard();
    if (!roomsTimer) roomsTimer = setInterval(() => {
      if ($("tab-live") && $("tab-live").classList.contains("active")) loadRoomsCard();
    }, ROOMS_POLL_MS);
    if (liveTimer) clearInterval(liveTimer);
    liveTimer = setInterval(() => {
      if ($("tab-live") && $("tab-live").classList.contains("active")) loadLiveStatus();
    }, 15000);
  }

  // Mirror the alert status line onto the Live page.
  if ($("alert-status") && $("live-alert-status")) {
    new MutationObserver(() => {
      $("live-alert-status").textContent = $("alert-status").textContent;
      $("live-alert-status").style.color = $("alert-status").style.color;
    }).observe($("alert-status"), { childList: true, characterData: true, subtree: true, attributes: true });
  }

  /** Live controls "try a command" box: a dry run through the Integrations command tester (runCommandTest), result copied here. */
  async function liveCommand() {
    const text = ($("live-cmd-input").value || "").trim();
    if (!text || !$("integ-message")) return;
    $("integ-message").value = text;
    await runCommandTest(true);
    const src = $("integ-cmd-result");
    const out = $("live-cmd-result");
    if (src && out) {
      out.hidden = src.hidden;
      out.className = src.className;
      out.textContent = src.textContent;
    }
  }
  if ($("live-cmd-run")) $("live-cmd-run").onclick = liveCommand;
  if ($("live-cmd-input")) {
    $("live-cmd-input").addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") liveCommand();
    });
  }

  /** "14 s ago" / "3 min ago" from two epoch-second stamps. */
  function agoText(then, now) {
    const sec = Math.max(0, Math.round((now || Date.now() / 1000) - then));
    if (sec < 60) return sec + " s ago";
    if (sec < 3600) return Math.round(sec / 60) + " min ago";
    return Math.round(sec / 3600) + " h ago";
  }

  /**
   * One plain line on how a chat platform is doing:
   * "Connected · last message 14 s ago", or why it isn't connected with a link to fix it.
   * quiet = connected, but nothing has arrived for a while (worth a look, not an error).
   */
  function platformLine(name, p, now) {
    const label = name.charAt(0).toUpperCase() + name.slice(1);
    const fixAt = /Advanced/i.test(p.last_error || "") ? "#config/advanced" : "#config/core";
    const go = ` <a href="${fixAt}">Fix in Settings →</a>`;
    if (!p.configured_enabled) return { text: label + ": off", html: `${label}: off`, quiet: false };
    if (p.running && p.connected) {
      let text = "Connected";
      let quiet = false;
      if (p.last_message_at) {
        text += " · last message " + agoText(p.last_message_at, now);
        quiet = (now || Date.now() / 1000) - p.last_message_at > 600;
      } else {
        text += " · no chat yet";
      }
      // why the last reply couldn't go into this chat (adapter last_send_error, main.py _post_reply)
      if (p.send_error) text += " · last reply shown on the overlay: " + p.send_error;
      return { text: label + ": " + text, html: `<strong>${label}</strong> <span class="platform-ok">${escapeHtml(text)}</span>`, quiet };
    }
    if (p.running) {
      return { text: label + ": connecting…", html: `<strong>${label}</strong> <span class="platform-ok">connecting…</span>`, quiet: false };
    }
    const why = p.last_error || (p.state === "retrying"
      ? "Not connected yet; Core keeps trying."
      : "Switched on but not connected. Check the channel name, then Reconnect.");
    const cls = p.state === "retrying" ? "platform-why warn" : "platform-why";
    return {
      text: label + ": " + why,
      html: `<strong>${label}</strong> <span class="${cls}">${escapeHtml(why)}${go}</span>`,
      quiet: false,
    };
  }

  /** Nothing switched on yet (first run): say what to do next instead of an empty page. */
  function firstRunHint() {
    return '<span class="muted">No chat platforms on yet. <a href="#config/core">Connect Kick, Twitch or YouTube →</a> ' +
      'Then add the chat overlay to OBS from <a href="#sources">Sources &amp; overlays</a>.</span>';
  }

  /** "Restart Core to apply: …" with a Restart button, only while a saved setting needs it. */
  function renderRestartBanner(s) {
    const box = $("restart-banner");
    if (!box) return;
    const pending = (s && s.restart_needed) || [];
    box.hidden = !pending.length;
    if (!pending.length) return;
    $("restart-why").textContent = "Restart Stream Core to apply: " + pending.join("; ") + ".";
    $("restart-now").hidden = !s.can_restart;
    $("restart-how").textContent = s.can_restart
      ? ""
      : "Close the Stream Core window and double-click START Stream Core.bat again.";
  }

  /**
   * POST /api/admin/restart, then wait 2.5 s and poll /api/admin/status (up to 40 tries, 1 s apart)
   * until Core answers again. The button only shows when Core says it can restart itself (can_restart).
   */
  async function restartCore() {
    const btn = $("restart-now");
    if (!confirm("Restart Stream Core now? Overlays and Stream Rooms reconnect by themselves in a few seconds.")) return;
    btn.disabled = true;
    $("restart-how").textContent = "Restarting…";
    try {
      const res = await api("/api/admin/restart", { method: "POST", body: "{}" });
      $("restart-how").textContent = res.message || "Restarting…";
      // wait for Core to go away and come back, then reload what's on screen
      let back = false;
      await new Promise((r) => setTimeout(r, 2500));
      for (let i = 0; i < 40 && !back; i++) {
        try {
          await api("/api/admin/status");
          back = true;
        } catch (_) {
          await new Promise((r) => setTimeout(r, 1000));
        }
      }
      $("restart-how").textContent = back ? "Stream Core restarted." : "Core hasn't come back yet. Check its window.";
      if (back) {
        loadStatus();
        loadLiveStatus();
      }
    } catch (e) {
      $("restart-how").textContent = readableActionError(e);
    } finally {
      btn.disabled = false;
    }
  }
  if ($("restart-now")) $("restart-now").onclick = restartCore;

  /** Live controls: the YouTube live video box (only while YouTube is switched on). */
  function renderYouTubeBox(s) {
    const card = $("live-yt-card");
    if (!card) return;
    const yt = (s.platforms || {}).youtube || {};
    card.hidden = !yt.configured_enabled;
    if (!yt.configured_enabled) return;
    const cur = $("live-yt-current");
    if (cur) {
      const line = platformLine("youtube", yt, s.server_time);
      cur.innerHTML = (yt.detail ? `Video <code>${escapeHtml(yt.detail)}</code> · ` : "No video set · ") + line.html.replace(/^<strong>Youtube<\/strong> /, "");
    }
  }
  /** POST /api/admin/platforms/youtube/video with the pasted link. cleanYouTube() only checks it looks like one; Core reads it. */
  async function connectYouTubeVideo() {
    const input = $("live-yt-video");
    const msg = $("live-yt-msg");
    const raw = (input.value || "").trim();
    const say = (t, ok = true) => {
      msg.textContent = t;
      msg.classList.toggle("bad", !ok);
    };
    const id = cleanYouTube(raw);
    if (!id) return say("Paste the link of your live stream (youtube.com/watch?v=…, youtu.be/…, /live/… or a Studio link).", false);
    $("live-yt-connect").disabled = true;
    say("Connecting…");
    try {
      const res = await api("/api/admin/platforms/youtube/video", { method: "POST", body: JSON.stringify({ video: raw }) });
      say(res.message || "Saved.");
      input.value = "";
      loadLiveStatus();
    } catch (e) {
      say(readableActionError(e), false);
    } finally {
      $("live-yt-connect").disabled = false;
    }
  }
  if ($("live-yt-connect")) $("live-yt-connect").onclick = connectYouTubeVideo;
  // Settings boxes tidy a pasted link as soon as you leave them (kick.com/name → name)
  [["cfg-kick-slug", (v) => cleanKick(v)], ["cfg-tw-channel", (v) => cleanTwitch(v)], ["cfg-yt-video", (v) => cleanYouTube(v)]]
    .forEach(([id, fn]) => {
      const el = $(id);
      if (!el) return;
      el.addEventListener("change", () => {
        const clean = fn(el.value);
        if (clean && clean !== el.value.trim()) el.value = clean;
      });
    });
  if ($("live-yt-video")) {
    $("live-yt-video").addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") connectYouTubeVideo();
    });
  }

  // Pasted links → what each platform needs (same rules as core/platform_links.py).
  /** The 11-character video id from a pasted YouTube link (or a bare id), or "" when it isn't one. */
  function cleanYouTube(raw) {
    const text = String(raw || "").trim();
    if (/^[A-Za-z0-9_-]{11}$/.test(text)) return text;
    let url;
    try {
      url = new URL(/^[a-z]+:\/\//i.test(text) ? text : "https://" + text);
    } catch (_) {
      return "";
    }
    const host = url.hostname.toLowerCase();
    if (!/(youtube\.com|youtu\.be|youtube-nocookie\.com)$/.test(host)) return "";
    const v = url.searchParams.get("v") || "";
    if (/^[A-Za-z0-9_-]{11}$/.test(v)) return v;
    if (host.endsWith("youtu.be")) {
      const first = url.pathname.split("/").filter(Boolean)[0] || "";
      return /^[A-Za-z0-9_-]{11}$/.test(first) ? first : "";
    }
    const m = /\/(?:live|shorts|embed|v|video)\/([A-Za-z0-9_-]{11})(?:[/?#]|$)/.exec(url.pathname);
    return m ? m[1] : "";
  }
  /** The channel name from a pasted kick.com / twitch.tv link (popout links too), without a leading @ or #. */
  function cleanChannel(raw, host) {
    let text = String(raw || "").trim();
    if (text.toLowerCase().includes(host)) {
      try {
        const parts = new URL(/^[a-z]+:\/\//i.test(text) ? text : "https://" + text).pathname.split("/").filter(Boolean);
        if (parts[0] && parts[0].toLowerCase() === "popout" && parts.length > 1) parts.shift();
        text = parts[0] || "";
      } catch (_) {
        return text;
      }
    }
    return text.replace(/^[@#]+/, "").trim();
  }
  const cleanKick = (raw) => cleanChannel(raw, "kick.com");
  const cleanTwitch = (raw) => cleanChannel(raw, "twitch.tv").toLowerCase();

  // An error thrown by api() already reads well; network failures get plain words.
  function readableActionError(e) {
    const msg = String((e && e.message) || e || "");
    if (/Failed to fetch|NetworkError|Load failed/i.test(msg)) return "Can't reach Stream Core. Is it running?";
    return msg || "Something went wrong.";
  }

  // ------------------------------------------------------------------
  // Status page (tab status): what Core is running, refreshed every 10 s while open
  // ------------------------------------------------------------------
  /** Small green / grey status badge. label goes in as HTML: escape any data first. */
  function pill(ok, label) {
    const cls = ok ? "pill ok" : "pill off";
    return `<span class="${cls}">${label}</span>`;
  }

  /**
   * Status page: GET /api/admin/status drawn as Core / chat platforms / plugins / live metrics cards,
   * with a Reconnect button per platform (POST /api/admin/platforms/<name>/reconnect).
   * Re-run every 10 s while the page is open and the browser tab is visible.
   */
  async function loadStatus() {
    const body = $("status-body");
    if (!body) return;
    try {
      const s = await api("/api/admin/status");
      renderRestartBanner(s);
      const m = s.metrics || {};
      let html = "";
      html += `<section class="cfg-card"><h3 class="card-legend">Core</h3>
        <p>Listening on <code>${s.core.host}:${s.core.port}</code> · prefix <code>${s.core.command_prefix}</code></p>
        <p>Active command groups: <strong>${(s.command_groups_active || []).join(", ") || "—"}</strong>
        · ${s.commands_loaded || 0} command defs loaded</p>
        <p>Points system: ${s.points_enabled ? pill(true, "on") : pill(false, "off")}
        · Chat log: ${s.chat_log_enabled ? pill(true, "on") : pill(false, "off")}
        · Credits: ${s.credits && s.credits.running ? pill(true, "on") : pill(false, "off")}
          ${s.credits ? `<span class="muted">${s.credits.count || 0} unique</span>` : ""}</p>
      </section>`;

      html += `<section class="cfg-card"><h3 class="card-legend">Chat platforms</h3><ul class="status-list">`;
      for (const [name, p] of Object.entries(s.platforms || {})) {
        const run = p.running;
        const want = p.configured_enabled;
        const state = run ? pill(true, p.connected ? "connected" : "connecting") : p.state === "retrying" ? pill(false, "retrying") : pill(false, want ? "not connected" : "off");
        const line = platformLine(name, p, s.server_time);
        html += `<li><strong>${name}</strong> ${state}
          ${want ? pill(true, "config on") : pill(false, "config off")}
          ${p.detail ? `<span class="muted">${escapeHtml(p.detail)}</span>` : ""}
          ${want ? `<button class="platform-reconnect" data-platform="${name}">Reconnect</button>` : ""}
          ${want ? `<span class="platform-line">${line.html.replace(/^<strong>[^<]*<\/strong> /, "")}</span>` : ""}</li>`;
      }
      html += `</ul></section>`;

      html += `<section class="cfg-card"><h3 class="card-legend">Plugins</h3><ul class="status-list">`;
      const gameRows = Object.entries(s.games || {});
      for (const [name, g] of gameRows) {
        html += `<li><strong>${escapeHtml(g.name || name)}</strong> ${g.running ? pill(true, "running") : pill(false, "stopped")}
          ${g.configured_enabled ? pill(true, "config on") : pill(false, "config off")}
          ${g.detail ? `<span class="muted">${escapeHtml(g.detail)}</span>` : g.player_name ? `<span class="muted">player ${escapeHtml(g.player_name)}</span>` : ""}
          ${g.error ? `<span class="muted" style="color:var(--danger)">${escapeHtml(g.error)}</span>` : ""}</li>`;
      }
      if (!gameRows.length) html += `<li class="muted">No game plugins installed (get them from flavr-game-plugins, folders go in plugins\\)</li>`;
      html += `</ul>
        <p class="hint">Commands are grouped by game. Stopped games hide their command group. Factorio and Granvir start as stats/overlay only; Granvir chat commands stay host-only in the BepInEx plugin.</p>
      </section>`;

      html += `<section class="cfg-card"><h3 class="card-legend">Live metrics</h3>
        <p>Viewers <strong>${m.viewers ?? 0}</strong>
        · CPM <strong>${(m.cpm ?? 0).toFixed ? m.cpm.toFixed(1) : m.cpm}</strong>
        · Power <strong>${m.power_level ?? 0}</strong>/15
        · Cmd rate <strong>${m.command_rate ?? 0}</strong></p>
      </section>`;

      body.innerHTML = html;
      body.querySelectorAll(".platform-reconnect").forEach((btn) => {
        btn.onclick = async () => {
          btn.disabled = true;
          try {
            const res = await api(`/api/admin/platforms/${btn.dataset.platform}/reconnect`, { method: "POST" });
            setStatus(res.message || "Reconnected", res.ok !== false);
          } catch (e) {
            setStatus(String(e.message || e), false);
          }
          loadStatus();
        };
      });
      if ($("status-updated")) {
        $("status-updated").textContent = "Updated " + new Date().toLocaleTimeString();
      }
      setStatus("Status loaded");
    } catch (e) {
      body.innerHTML = `<p class="muted">Could not load status: ${e.message || e}</p>`;
      setStatus(String(e.message || e), false);
    }
  }

  // ------------------------------------------------------------------
  // Sources & overlays page (tab sources): the list, and a Customise panel per overlay
  // ------------------------------------------------------------------
  // Each row's switches come from Core (core/overlay_catalog.py, or a plugin's manifest). The
  // panel draws one control per switch and rewrites the address as you change them; nothing is
  // saved in Core, the address is the setting, so two OBS sources can differ.
  const esc = (s) => String(s == null ? "" : s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  // The Customise panels remember what you picked (and which were open) for this browser tab,
  // so following a "More for this overlay" link or pressing Refresh list doesn't reset them.
  const SRC_STATE_KEY = "fridge-admin-src-panels";
  function srcState() {
    try {
      return JSON.parse(sessionStorage.getItem(SRC_STATE_KEY) || "{}") || {};
    } catch {
      return {};
    }
  }
  function saveSrcState(st) {
    try {
      sessionStorage.setItem(SRC_STATE_KEY, JSON.stringify(st));
    } catch {}
  }
  const openSourcePanels = new Set(srcState().open || []);
  function rememberOpenPanels() {
    saveSrcState({ ...srcState(), open: [...openSourcePanels] });
  }

  /** "Copied ✓" on the button itself for a moment (the top-bar status is often off-screen). */
  async function copyWithFeedback(btn, text) {
    const label = btn.dataset.label || btn.textContent;
    btn.dataset.label = label;
    let ok = true;
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      ok = false;
    }
    btn.textContent = ok ? "Copied ✓" : "Copy failed: select the address by hand";
    btn.classList.toggle("copied", ok);
    clearTimeout(btn._copyTimer);
    btn._copyTimer = setTimeout(() => {
      btn.textContent = label;
      btn.classList.remove("copied");
    }, ok ? 1500 : 4000);
    return ok;
  }

  /**
   * Put values into a Customise panel's controls. params is a source's "params" list from
   * /api/admin/status; each has key, type (bool / multi / tri / select / number / text), default,
   * and for bool the on / off words written to the address.
   */
  function applyParamValues(panel, params, values) {
    for (const p of params) {
      if (!(p.key in values)) continue;
      const box = panel.querySelector(`.src-param[data-key="${CSS.escape(p.key)}"]`);
      if (!box) continue;
      const v = values[p.key];
      if (p.type === "bool") box.querySelector("input").checked = !!v;
      else if (p.type === "multi") {
        const list = Array.isArray(v) ? v.map(String) : [];
        box.querySelectorAll("input").forEach((i) => { i.checked = list.includes(i.value); });
      } else {
        const el = box.querySelector("select, input");
        if (el) el.value = v == null ? "" : String(v);
      }
    }
  }

  /** The overlay address with only the switches that differ from their defaults (short URL; commas left unescaped). */
  function buildOverlayUrl(page, params, values) {
    const q = new URLSearchParams();
    for (const p of params) {
      const v = values[p.key];
      if (p.type === "bool") {
        if (!!v !== !!p.default) q.set(p.key, v ? (p.on || "1") : (p.off || "0"));
      } else if (p.type === "multi") {
        const list = Array.isArray(v) ? v : [];
        if (list.length) q.set(p.key, list.join(","));
      } else {
        const s = v == null ? "" : String(v).trim();
        if (s !== "" && s !== String(p.default == null ? "" : p.default)) q.set(p.key, s);
        else if (s !== "" && p.type === "text" && p.default) q.set(p.key, s);   // a chart's ticker is always written
      }
    }
    const qs = q.toString().replace(/%2C/g, ",");
    return page + (qs ? "?" + qs : "");
  }

  /** One Customise control, as HTML, for a source param. */
  function paramControl(id, p) {
    const name = `${id}-${p.key}`;
    const help = p.help ? `<span class="field-help">${esc(p.help)}</span>` : "";
    if (p.type === "bool") {
      return `<label class="check src-param" data-key="${esc(p.key)}"><input type="checkbox" ${p.default ? "checked" : ""} /> ${esc(p.label)}${help}</label>`;
    }
    if (p.type === "tri" || p.type === "select") {
      const opts = (p.options || []).map(([v, l]) => `<option value="${esc(v)}" ${String(v) === String(p.default ?? "") ? "selected" : ""}>${esc(l)}</option>`).join("");
      return `<label class="src-param" data-key="${esc(p.key)}">${esc(p.label)}${help}<select>${opts}</select></label>`;
    }
    if (p.type === "multi") {
      const boxes = (p.options || []).map(([v, l]) => `<label class="check"><input type="checkbox" value="${esc(v)}" /> ${esc(l)}</label>`).join("");
      return `<div class="src-param src-multi" data-key="${esc(p.key)}"><div class="src-param-title">${esc(p.label)}${help}</div><div class="src-multi-boxes">${boxes}</div></div>`;
    }
    if (p.type === "number") {
      const attrs = ["min", "max", "step"].filter((k) => p[k] != null).map((k) => `${k}="${esc(p[k])}"`).join(" ");
      return `<label class="src-param" data-key="${esc(p.key)}">${esc(p.label)}${help}<input type="number" ${attrs} value="${esc(p.default ?? "")}" /></label>`;
    }
    return `<label class="src-param" data-key="${esc(p.key)}">${esc(p.label)}${help}<input type="text" value="${esc(p.default ?? "")}" placeholder="${esc(p.placeholder || "")}" /></label>`;
  }

  /** A Customise panel's controls back to {key: value}. */
  function readParamValues(panel, params) {
    const values = {};
    for (const p of params) {
      const box = panel.querySelector(`.src-param[data-key="${CSS.escape(p.key)}"]`);
      if (!box) continue;
      if (p.type === "bool") values[p.key] = box.querySelector("input").checked;
      else if (p.type === "multi") values[p.key] = [...box.querySelectorAll("input:checked")].map((i) => i.value);
      else values[p.key] = box.querySelector("select, input").value;
    }
    return values;
  }

  /** A "Saved settings" control: c.key is a dotted config.yaml key, c.type bool or a number. */
  function configControl(c) {
    if (c.type === "bool") return `<label class="check src-config" data-key="${esc(c.key)}"><input type="checkbox" /> ${esc(c.label)}</label>`;
    const attrs = ["min", "max", "step"].filter((k) => c[k] != null).map((k) => `${k}="${esc(c[k])}"`).join(" ");
    return `<label class="src-config" data-key="${esc(c.key)}">${esc(c.label)}<input type="number" ${attrs} /></label>`;
  }

  /** Read / write a dotted key ("a.b.c") in nested objects; setPath makes missing levels. */
  function getPath(obj, key) {
    return key.split(".").reduce((o, k) => (o && typeof o === "object" ? o[k] : undefined), obj);
  }

  function setPath(obj, key, value) {
    const parts = key.split(".");
    let o = obj;
    for (const k of parts.slice(0, -1)) {
      if (!o[k] || typeof o[k] !== "object") o[k] = {};
      o = o[k];
    }
    o[parts[parts.length - 1]] = value;
  }

  /** Fill a panel's Saved settings boxes from GET /api/admin/config. */
  async function fillConfigControls(panel, fields) {
    if (!fields.length) return;
    try {
      const data = await api("/api/admin/config");
      const cfg = data.config || {};
      for (const c of fields) {
        const box = panel.querySelector(`.src-config[data-key="${CSS.escape(c.key)}"] input`);
        if (!box) continue;
        const v = getPath(cfg, c.key);
        if (c.type === "bool") box.checked = !!v;
        else box.value = v ?? "";
      }
    } catch (_) {}
  }

  /**
   * Save a panel's Saved settings: read GET /api/admin/config fresh, change only these keys, PUT it
   * back (Core merges the save into config.yaml).
   */
  async function saveConfigControls(panel, fields, statusEl) {
    try {
      const data = await api("/api/admin/config");
      const cfg = data.config || {};
      for (const c of fields) {
        const box = panel.querySelector(`.src-config[data-key="${CSS.escape(c.key)}"] input`);
        if (!box) continue;
        setPath(cfg, c.key, c.type === "bool" ? box.checked : num(box.value, getPath(cfg, c.key)));
      }
      const res = await api("/api/admin/config", { method: "PUT", body: JSON.stringify({ config: cfg }) });
      statusEl.textContent = res.message || "Saved";
    } catch (e) {
      statusEl.textContent = String(e.message || e);
    }
  }

  /**
   * HTML of one overlay's Customise panel: its switches, the address with Copy / Preview / Reset, the
   * optional Saved settings box (src.config) and links to related settings pages (src.settings).
   */
  function sourcePanel(src, idx) {
    const id = `src${idx}`;
    const params = src.params || [];
    const settings = src.settings || [];
    const config = src.config || [];
    const page = src.page || src.url.split("?")[0];
    let html = `<div class="src-panel" data-page="${esc(page)}">`;
    if (params.length) html += `<div class="src-params">${params.map((p) => paramControl(id, p)).join("")}</div>`;
    else html += `<p class="hint">This overlay has no switches on its address.</p>`;
    html += `<div class="src-url-row"><code class="src-url">${esc(src.url)}</code><button type="button" class="src-copy">Copy</button><button type="button" class="src-preview-btn">Preview</button>` +
      (params.length ? `<button type="button" class="src-reset link-btn" title="Back to the overlay's defaults">Reset switches</button>` : "") + `</div>`;
    html += `<div class="src-preview" hidden></div>`;
    if (config.length) {
      html += `<div class="src-config-box"><div class="src-param-title">Saved settings (config.yaml)</div>${config.map(configControl).join("")}<div class="form-row"><button type="button" class="src-config-save">Save settings</button><span class="muted src-config-status"></span></div></div>`;
    }
    if (settings.length) {
      html += `<p class="hint">More for this overlay: ${settings.map((s) => `<a href="${esc(s.hash)}">${esc(s.label)}</a>`).join(" · ")}</p>`;
    }
    html += `</div>`;
    return html;
  }

  /**
   * Hook up a Customise panel once drawn: every change rewrites the address (and the preview, if open)
   * and remembers the values in sessionStorage per overlay page.
   */
  function wireSourcePanel(tr, src) {
    const panel = tr.querySelector(".src-panel");
    const params = src.params || [];
    const page = panel.dataset.page;
    const urlEl = panel.querySelector(".src-url");
    const previewBox = panel.querySelector(".src-preview");
    const refresh = (remember = true) => {
      const values = readParamValues(panel, params);
      urlEl.textContent = buildOverlayUrl(page, params, values);
      if (remember && params.length) {
        const st = srcState();
        saveSrcState({ ...st, values: { ...(st.values || {}), [page]: values } });
      }
      if (!previewBox.hidden) showPreview();
    };
    const showPreview = () => {
      previewBox.hidden = false;
      previewBox.innerHTML = `<iframe title="Overlay preview" src="${esc(urlEl.textContent)}"></iframe><p class="hint">Transparent parts show the checkerboard. The source in OBS has your scene behind it instead.</p>`;
    };
    panel.querySelectorAll(".src-param input, .src-param select").forEach((el) => { el.oninput = refresh; el.onchange = refresh; });
    const copyBtn = panel.querySelector(".src-copy");
    copyBtn.onclick = () => copyWithFeedback(copyBtn, urlEl.textContent);
    const resetBtn = panel.querySelector(".src-reset");
    if (resetBtn) {
      resetBtn.onclick = () => {
        const defaults = {};
        for (const p of params) defaults[p.key] = p.type === "multi" ? [] : p.default ?? (p.type === "bool" ? false : "");
        applyParamValues(panel, params, defaults);
        const st = srcState();
        const values = { ...(st.values || {}) };
        delete values[page];
        saveSrcState({ ...st, values });
        refresh(false);
      };
    }
    panel.querySelector(".src-preview-btn").onclick = () => {
      if (previewBox.hidden) showPreview();
      else { previewBox.hidden = true; previewBox.innerHTML = ""; }
    };
    const save = panel.querySelector(".src-config-save");
    if (save) {
      fillConfigControls(panel, src.config || []);
      save.onclick = () => saveConfigControls(panel, src.config || [], panel.querySelector(".src-config-status"));
    }
    const kept = (srcState().values || {})[page];
    if (kept && params.length) applyParamValues(panel, params, kept);
    refresh(false);
  }

  /** Sources & overlays page: the OBS source list ("sources" in GET /api/admin/status), each with a hidden Customise row. */
  async function loadSources() {
    const tb = $("sources-table") && $("sources-table").querySelector("tbody");
    if (!tb) return;
    try {
      const s = await api("/api/admin/status");
      tb.innerHTML = "";
      (s.sources || []).forEach((src, idx) => {
        const canCustomise = Array.isArray(src.params) || (src.settings && src.settings.length) || (src.config && src.config.length);
        const tr = document.createElement("tr");
        tr.innerHTML =
          `<td><strong>${esc(src.name)}</strong></td>` +
          `<td><code class="url-cell">${esc(src.url)}</code></td>` +
          `<td class="muted">${esc(src.notes || "")}</td>` +
          `<td class="src-actions"><button type="button" class="copy-url" data-url="${esc(src.url)}">Copy</button>` +
          (canCustomise ? `<button type="button" class="src-customise" data-idx="${idx}">Customise</button>` : "") + `</td>`;
        tb.appendChild(tr);
        if (canCustomise) {
          const ptr = document.createElement("tr");
          ptr.className = "src-panel-row";
          ptr.hidden = !openSourcePanels.has(src.name);
          ptr.innerHTML = `<td colspan="4">${sourcePanel(src, idx)}</td>`;
          tb.appendChild(ptr);
          wireSourcePanel(ptr, src);
          tr.querySelector(".src-customise").onclick = () => {
            ptr.hidden = !ptr.hidden;
            if (ptr.hidden) openSourcePanels.delete(src.name); else openSourcePanels.add(src.name);
            rememberOpenPanels();
            tr.querySelector(".src-customise").setAttribute("aria-expanded", ptr.hidden ? "false" : "true");
          };
          tr.querySelector(".src-customise").setAttribute("aria-expanded", ptr.hidden ? "false" : "true");
        }
      });
      tb.querySelectorAll(".copy-url").forEach((btn) => {
        btn.onclick = () => copyWithFeedback(btn, btn.dataset.url);
      });
    } catch (e) {
      setStatus(String(e.message || e), false);
    }
  }

  if ($("status-refresh")) $("status-refresh").onclick = () => loadStatus();
  // Status keeps itself current while it's open (platforms reconnect on their own after a save).
  setInterval(() => {
    if ($("tab-status") && $("tab-status").classList.contains("active") && document.visibilityState === "visible") loadStatus();
  }, 10000);
  if ($("sources-refresh")) $("sources-refresh").onclick = () => loadSources();

  // ------------------------------------------------------------------
  // Alerts page (tab alerts): test alerts, skin and CSS, pictures and sounds
  // ------------------------------------------------------------------

  let alertKinds = [];
  let alertsReady = false;

  function setAlertStatus(msg, ok = true) {
    const el = $("alert-status");
    if (!el) return;
    el.textContent = msg;
    el.style.color = ok ? "#53fc18" : "#ff5c5c";
  }

  /** Fill the test form with the sample values Core gives for an alert kind (amount, months ...) and pick its platform. */
  function applyKindDefaults(kind) {
    const meta = alertKinds.find((k) => k.kind === kind);
    if (!meta) return;
    const d = meta.defaults || {};
    if (d.amount != null && $("alert-amount")) $("alert-amount").value = d.amount;
    if (d.currency && $("alert-currency")) $("alert-currency").value = d.currency;
    if (d.months != null && $("alert-months")) $("alert-months").value = d.months;
    if (d.qty != null && $("alert-qty")) $("alert-qty").value = d.qty;
    if (d.viewers != null && $("alert-viewers")) $("alert-viewers").value = d.viewers;
    if ($("alert-item")) $("alert-item").value = d.item || "";
    if (meta.accent && $("alert-platform")) {
      const sel = $("alert-platform");
      const ok = [...sel.options].some((o) => o.value === meta.accent);
      if (ok) sel.value = meta.accent;
    }
  }

  /**
   * Alerts page: GET /api/admin/alerts/kinds builds the kind list and one preset button per kind
   * (each fires a test straight away), then loads the look and the pictures. Runs once unless force
   * (e.g. after a new token is saved).
   */
  async function initAlertsTab(force) {
    if (alertsReady && !force) return;
    const kindSel = $("alert-kind");
    const presets = $("alert-presets");
    if (!kindSel || !presets) return;
    try {
      const data = await api("/api/admin/alerts/kinds");
      alertKinds = data.kinds || [];
      kindSel.innerHTML = "";
      presets.innerHTML = "";
      for (const k of alertKinds) {
        const opt = document.createElement("option");
        opt.value = k.kind;
        opt.textContent = k.label;
        kindSel.appendChild(opt);

        const btn = document.createElement("button");
        btn.type = "button";
        btn.textContent = k.label;
        btn.dataset.kind = k.kind;
        btn.onclick = () => {
          kindSel.value = k.kind;
          applyKindDefaults(k.kind);
          fireTestAlert();
        };
        presets.appendChild(btn);
      }
      if (data.default_duration_ms && $("alert-duration")) {
        $("alert-duration").value = data.default_duration_ms;
      }
      kindSel.onchange = () => applyKindDefaults(kindSel.value);
      if (alertKinds.length) applyKindDefaults(kindSel.value);
      alertsReady = true;
      setAlertStatus("Ready — click a preset or Fire test alert");
      loadAlertStyle();
      loadAlertAssets();
    } catch (e) {
      alertsReady = false;
      setAlertStatus(String(e.message || e), false);
      setStatus(String(e.message || e), false);
    }
  }

  /** A number box's value, or null when it is empty or not a number. */
  function optNum(id) {
    const el = $(id);
    if (!el) return null;
    const v = String(el.value || "").trim();
    if (v === "") return null;
    const n = Number(v);
    return Number.isFinite(n) ? n : null;
  }

  /** POST /api/admin/alerts/test with the form: a made-up alert, sent to the alerts overlay like a real one. */
  async function fireTestAlert() {
    const kind = ($("alert-kind") && $("alert-kind").value) || "follow";
    const body = {
      kind,
      username: ($("alert-username") && $("alert-username").value.trim()) || "TestViewer",
      platform: ($("alert-platform") && $("alert-platform").value) || "kick",
      currency: ($("alert-currency") && $("alert-currency").value.trim()) || "USD",
      message: ($("alert-message") && $("alert-message").value) || "",
      amount: optNum("alert-amount"),
      months: optNum("alert-months"),
      qty: optNum("alert-qty"),
      viewers: optNum("alert-viewers"),
      duration_ms: optNum("alert-duration"),
      item: ($("alert-item") && $("alert-item").value.trim()) || "",
      // the "Read aloud too" tick: core/tts.py reads this test alert even if its trigger is off
      read_aloud: !!($("alert-read-aloud") && $("alert-read-aloud").checked),
    };
    const btn = $("alert-fire");
    if (btn) btn.disabled = true;
    setAlertStatus("Firing…");
    try {
      const res = await api("/api/admin/alerts/test", {
        method: "POST",
        body: JSON.stringify(body),
      });
      const h = (res.alert && res.alert.headline) || kind;
      setAlertStatus("Fired: " + h);
      setStatus("Test alert: " + h);
    } catch (e) {
      setAlertStatus(String(e.message || e), false);
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  if ($("alert-fire")) $("alert-fire").onclick = fireTestAlert;

  function setCssStatus(msg, ok = true) {
    const el = $("alert-css-status");
    if (!el) return;
    el.textContent = msg;
    el.style.color = ok ? "#53fc18" : "#ff5c5c";
  }

  /** The skin picked on the Alerts page ("classic" when none is). */
  function selectedSkin() {
    const el = document.querySelector('input[name="alert-skin"]:checked');
    return (el && el.value) || "classic";
  }

  // Saved extra stylesheets (alerts and chat): a picker above the CSS box. "" = the main one;
  // a named one is what ?css=<name> loads on an OBS source.
  function cssSlotPicker(prefix, overlay, onSwitch, setMsg) {
    const sel = $(prefix + "-css-slot");
    const del = $(prefix + "-css-del");
    const nameBox = $(prefix + "-css-newname");
    if (!sel) return { get: () => "", fill() {} };
    const cleanName = (raw) => String(raw || "").trim().toLowerCase()
      .replace(/[^a-z0-9_-]+/g, "-").replace(/^[-_]+|[-_]+$/g, "").slice(0, 40);
    function fill(slots, current) {
      const names = Object.keys(slots || {}).sort();
      if (current && !names.includes(current)) names.push(current);
      sel.innerHTML = '<option value="">Main (every source)</option>' +
        names.map((n) => `<option value="${esc(n)}">${esc(n)}</option>`).join("");
      sel.value = current || "";
      if (del) del.disabled = !sel.value;
    }
    sel.onchange = () => {
      if (del) del.disabled = !sel.value;
      onSwitch(sel.value);
    };
    if ($(prefix + "-css-new")) {
      $(prefix + "-css-new").onclick = () => {
        const name = cleanName(nameBox && nameBox.value);
        if (!name || name === "default") {
          setMsg("Type a name first (letters, numbers, - or _)", false);
          return;
        }
        if (![...sel.options].some((o) => o.value === name)) sel.add(new Option(name, name));
        sel.value = name;
        if (del) del.disabled = false;
        if (nameBox) nameBox.value = "";
        $(prefix + "-css").value = "";
        setMsg(`New stylesheet "${name}": paste CSS and Save. Use css=${name} on the source's address.`);
        onSwitch(name, true);
      };
    }
    if (del) {
      del.onclick = async () => {
        const name = sel.value;
        if (!name || !confirm(`Delete the stylesheet "${name}"? Sources using css=${name} go back to the main one.`)) return;
        try {
          const res = await api(`/api/admin/overlay-css/${overlay}/${encodeURIComponent(name)}`, { method: "DELETE" });
          fill(res.css_slots, "");
          await onSwitch("");
          setMsg("Deleted " + name);
        } catch (e) {
          // never saved: just drop it from the list
          fill({}, "");
          onSwitch("");
          setMsg(String(e.message || e), false);
        }
      };
    }
    return { get: () => sel.value, fill };
  }

  const alertSlots = cssSlotPicker("alert", "alerts", (slot, fresh) => {
    if (!fresh) return loadAlertStyle(slot);
    applyPreviewSkin(selectedSkin());
  }, setCssStatus);

  /** Reload the Alerts preview frame (/overlay/alerts.html?preview=1) with this skin and the picked stylesheet. */
  function applyPreviewSkin(skin) {
    const iframe = $("alert-preview");
    if (!iframe) return;
    const slot = alertSlots.get();
    iframe.src = "/overlay/alerts.html?preview=1&skin=" + encodeURIComponent(skin || "classic") +
      (slot ? "&css=" + encodeURIComponent(slot) : "");
  }

  /** GET /api/admin/alerts/style?slot=<name>: skin, that stylesheet's CSS ("" = main), the saved stylesheet names and tier amounts. */
  async function loadAlertStyle(slot) {
    if (!$("alert-css")) return;
    const want = slot == null ? alertSlots.get() : slot;
    try {
      const data = await api("/api/admin/alerts/style?slot=" + encodeURIComponent(want || ""));
      const skin = data.skin || "classic";
      const radio = $("alert-skin-" + skin);
      if (radio) radio.checked = true;
      $("alert-css").value = data.css || "";
      alertSlots.fill(data.css_slots, want || "");
      if ($("alert-opt-tiers")) $("alert-opt-tiers").value = (data.options && data.options.tiers) || "";
      applyPreviewSkin(skin);
      setCssStatus("Loaded" + (want ? " " + want : ""));
    } catch (e) {
      setCssStatus(String(e.message || e), false);
    }
  }

  /**
   * PUT /api/admin/alerts/style. opts.skinOnly sends just the skin (radio change), opts.cssOnly just
   * the CSS of the picked stylesheet; no opts sends both.
   */
  async function saveAlertStyle(opts) {
    const cssOnly = opts && opts.cssOnly;
    const skinOnly = opts && opts.skinOnly;
    const body = {};
    if (!cssOnly) body.skin = selectedSkin();
    if (!skinOnly) {
      body.css = $("alert-css") ? $("alert-css").value : undefined;
      body.slot = alertSlots.get();
    }
    try {
      const res = await api("/api/admin/alerts/style", {
        method: "PUT",
        body: JSON.stringify(body),
      });
      if (!skinOnly) alertSlots.fill(res.css_slots, alertSlots.get());
      applyPreviewSkin(res.skin || selectedSkin());
      setCssStatus(res.message || "Saved");
    } catch (e) {
      setCssStatus(String(e.message || e), false);
    }
  }

  if ($("alert-opt-tiers")) {
    $("alert-opt-tiers").onchange = async () => {
      const raw = $("alert-opt-tiers").value.split(",").map((x) => Number(x.trim())).filter((n) => n > 0);
      try {
        await api("/api/admin/alerts/style", {
          method: "PUT",
          body: JSON.stringify({ options: { tiers: raw.slice(0, 3).join(",") || "5,20,100" } }),
        });
        setCssStatus("Tier amounts saved");
      } catch (e) {
        setCssStatus(String(e.message || e), false);
      }
    };
  }

  document.querySelectorAll('input[name="alert-skin"]').forEach((el) => {
    el.onchange = () => saveAlertStyle({ skinOnly: true });
  });
  if ($("alert-css-save")) {
    $("alert-css-save").onclick = () => saveAlertStyle();
  }
  if ($("alert-css-reload")) {
    $("alert-css-reload").onclick = () => applyPreviewSkin(selectedSkin());
  }

  // ------------------------------------------------------------------
  // Chat overlay page (tab chatlook): skin, behaviour, custom CSS (/api/admin/chat/style)
  // ------------------------------------------------------------------
  function setChatStatus(id, msg, ok = true) {
    const el = $(id);
    if (!el) return;
    el.textContent = msg;
    el.style.color = ok ? "#53fc18" : "#ff5c5c";
  }

  function selectedChatSkin() {
    const el = document.querySelector('input[name="chat-skin"]:checked');
    return (el && el.value) || "classic";
  }

  const chatSlots = cssSlotPicker("chat", "chat", (slot, fresh) => {
    if (!fresh) return loadChatStyle(slot);
    applyChatPreviewSkin(selectedChatSkin());
  }, (msg, ok) => setChatStatus("chat-css-status", msg, ok));

  function applyChatPreviewSkin(skin) {
    const iframe = $("chat-preview");
    if (!iframe) return;
    const slot = chatSlots.get();
    iframe.src = "/overlay/chat.html?preview=1&skin=" + encodeURIComponent(skin || "classic") +
      (slot ? "&css=" + encodeURIComponent(slot) : "") + "&t=" + Date.now();
  }

  /** Chat overlay behaviour as Core stores it: seconds, a message count, volume 0..1 (the slider shows 0..100). */
  function chatOptionsFromForm() {
    return {
      hide_after_sec: num($("chat-opt-hide").value, 0),
      max_messages: num($("chat-opt-max").value, 30),
      newest_on_top: $("chat-opt-top").checked,
      show_avatars: $("chat-opt-avatars").checked,
      sound_volume: num($("chat-opt-volume").value, 60) / 100,
      sound_min_gap_sec: num($("chat-opt-gap").value, 2),
    };
  }

  function fillChatOptions(o) {
    if (!o || !$("chat-opt-hide")) return;
    $("chat-opt-hide").value = o.hide_after_sec ?? 0;
    $("chat-opt-max").value = o.max_messages ?? 30;
    $("chat-opt-top").checked = !!o.newest_on_top;
    $("chat-opt-avatars").checked = !!o.show_avatars;
    $("chat-opt-volume").value = Math.round((o.sound_volume ?? 0.6) * 100);
    $("chat-opt-volume-val").textContent = $("chat-opt-volume").value;
    $("chat-opt-gap").value = o.sound_min_gap_sec ?? 2;
  }

  /** GET /api/admin/chat/style?slot=<name>: skin, that stylesheet's CSS, stylesheet names and behaviour options. */
  async function loadChatStyle(slot) {
    if (!$("chat-css")) return;
    const want = slot == null ? chatSlots.get() : slot;
    try {
      const data = await api("/api/admin/chat/style?slot=" + encodeURIComponent(want || ""));
      const skin = data.skin || "classic";
      const radio = $("chat-skin-" + skin);
      if (radio) radio.checked = true;
      $("chat-css").value = data.css || "";
      chatSlots.fill(data.css_slots, want || "");
      fillChatOptions(data.options);
      applyChatPreviewSkin(skin);
      setChatStatus("chat-css-status", "Loaded");
    } catch (e) {
      setChatStatus("chat-css-status", String(e.message || e), false);
    }
  }

  /** PUT /api/admin/chat/style with one part: "skin", "css" (the picked stylesheet) or "options". */
  async function saveChatStyle(part) {
    const body = {};
    if (part === "skin") body.skin = selectedChatSkin();
    if (part === "css") {
      body.css = $("chat-css").value;
      body.slot = chatSlots.get();
    }
    if (part === "options") body.options = chatOptionsFromForm();
    const statusId = part === "options" ? "chat-opt-status" : "chat-css-status";
    try {
      const res = await api("/api/admin/chat/style", { method: "PUT", body: JSON.stringify(body) });
      if (part === "css") chatSlots.fill(res.css_slots, chatSlots.get());
      applyChatPreviewSkin(res.skin || selectedChatSkin());
      setChatStatus(statusId, res.message || "Saved");
    } catch (e) {
      setChatStatus(statusId, String(e.message || e), false);
    }
  }

  document.querySelectorAll('input[name="chat-skin"]').forEach((el) => {
    el.onchange = () => saveChatStyle("skin");
  });
  if ($("chat-css-save")) $("chat-css-save").onclick = () => saveChatStyle("css");
  if ($("chat-css-reload")) $("chat-css-reload").onclick = () => applyChatPreviewSkin(selectedChatSkin());
  if ($("chat-opt-save")) $("chat-opt-save").onclick = () => saveChatStyle("options");
  if ($("chat-opt-volume")) {
    $("chat-opt-volume").oninput = () => { $("chat-opt-volume-val").textContent = $("chat-opt-volume").value; };
  }
  if ($("alert-opt-volume")) {
    $("alert-opt-volume").oninput = () => { $("alert-opt-volume-val").textContent = $("alert-opt-volume").value; };
    $("alert-opt-volume").onchange = async () => {
      try {
        await api("/api/admin/alerts/style", {
          method: "PUT",
          body: JSON.stringify({ options: { sound_volume: num($("alert-opt-volume").value, 80) / 100 } }),
        });
        const st = $("alerts-assets-status");
        if (st) st.textContent = "Volume saved";
      } catch (e) {
        const st = $("alerts-assets-status");
        if (st) st.textContent = String(e.message || e);
      }
    };
  }

  // ── Overlay pictures and sounds (alerts + chat), uploaded as base64 JSON ──
  const ASSET_LABELS = {
    alerts: {
      follow: "Follow", subscribe: "Subscribe", resub: "Resub", gift: "Gifted sub", raid: "Raid", host: "Host",
      bits: "Bits / cheer", superchat: "Super Chat", donation: "Donation",
      supersticker: "Super Sticker (else Super Chat's)", jewels: "YouTube gift (else the gift's own picture)",
      kicks: "KICKs (else Donation's)",
      member: "YouTube new member (else Subscribe's)", member_milestone: "YouTube member milestone (else Resub's)",
      member_gift: "YouTube gifted memberships (else Gifted sub's)",
      powerup: "Bits power-up (else Bits')", celebration: "On-screen celebration (else Bits')",
      charity: "Charity donation (else Donation's)", hypetrain: "Hype Train summary (else Raid's)",
      flag: "Chat flag",
    },
    chat: {
      background: "Background picture", "badge-broadcaster": "Host badge", "badge-mod": "Mod badge",
      "badge-vip": "VIP badge", "badge-sub": "Sub badge", "badge-og": "OG badge", "badge-founder": "Founder badge",
      message: "New message sound", paid: "Paid message sound (Super Chat, Kicks)",
    },
  };

  // A slot's picture or sound is a file from Stored files (one copy, used in many places).
  // Upload new adds the file there and uses it here in one step.
  const mediaSrc = (url) => (/^\//.test(url) ? url : "/overlay/" + url + "?t=" + Date.now());
  const isVideoUrl = (url) => /\.(webm|mp4)(\?|$)/i.test(url || "");

  /** Thumbnail HTML for a stored picture, video, sound or font. */
  function mediaPreview(url, kind, cls) {
    if (!url) return '<span class="muted">none</span>';
    const src = esc(mediaSrc(url));
    if (kind === "sound") return `<audio controls preload="none" src="${src}"></audio>`;
    if (kind === "font") return '<span class="font-sample">Aa</span>';
    if (kind === "video" || isVideoUrl(url)) return `<video class="${cls}" muted loop autoplay playsinline src="${src}"></video>`;
    return `<img class="${cls}" src="${src}" alt="" />`;
  }

  /**
   * One slot row under Pictures and sounds: the current file, a Stored files picker, Upload new and
   * Clear. picked = the stored file in use; a url without picked is a file dropped into the folder by hand.
   */
  function assetRow(name, slot, kind, url, files, picked, allowVideo) {
    const label = (ASSET_LABELS[name] || {})[slot] || slot;
    const accept = kind === "sound" ? "audio/*" : "image/png,image/jpeg,image/gif,image/webp" + (allowVideo ? ",video/webm,video/mp4" : "");
    const fits = files.filter((f) => (kind === "sound" ? f.kind === "sound" : f.kind === "image" || (allowVideo && f.kind === "video")));
    let options = `<option value="">${picked ? "Stored file…" : url ? "Dropped-in file" : "Stored file…"}</option>`;
    for (const f of fits) options += `<option value="${esc(f.name)}"${f.name === picked ? " selected" : ""}>${esc(f.name)} (${f.kind === "video" ? "video" : f.ext})</option>`;
    return `<div class="asset-row" data-slot="${esc(slot)}" data-kind="${kind}">
      <div class="asset-label"><strong>${esc(label)}</strong><span class="muted">${kind === "sound" ? "sound" : "picture"} · <code>${esc(slot)}</code></span></div>
      <div class="asset-current">${mediaPreview(url, kind, "asset-thumb")}</div>
      <div class="asset-actions">
        <select class="asset-pick" aria-label="${esc(label)} ${kind === "sound" ? "sound" : "picture"} from Stored files"${fits.length ? "" : " disabled"}>${options}</select>
        <input type="file" accept="${accept}" aria-label="Upload a new file for ${esc(label)}" />
        <button type="button" class="asset-upload">Upload new</button>
        ${url ? '<button type="button" class="asset-remove">Clear</button>' : ""}
      </div>
    </div>`;
  }

  /** A picked file as a data: URL (uploads go to Core as base64 inside JSON). */
  function readAsDataUrl(f) {
    return new Promise((resolve, reject) => {
      const rd = new FileReader();
      rd.onload = () => resolve(rd.result);
      rd.onerror = () => reject(new Error("Couldn't read the file"));
      rd.readAsDataURL(f);
    });
  }

  /**
   * Pictures and sounds of an overlay (name "alerts" or "chat"): GET /api/admin/overlays/<name>/assets
   * and GET /api/admin/media. Picking or uploading POSTs to .../assets/<slot>; Clear DELETEs it
   * (the file stays in Stored files).
   */
  async function loadOverlayAssets(name) {
    const box = $(name + "-assets");
    if (!box) return;
    try {
      const [data, lib] = await Promise.all([api(`/api/admin/overlays/${name}/assets`), api("/api/admin/media")]);
      const files = lib.files || [];
      const picks = data.picks || { image: {}, sound: {} };
      let html = "";
      for (const slot of data.image_slots || [])
        html += assetRow(name, slot, "image", (data.media || {})[slot], files, (picks.image || {})[slot], data.allow_video);
      for (const slot of data.sound_slots || [])
        html += assetRow(name, slot, "sound", (data.sounds || {})[slot], files, (picks.sound || {})[slot], false);
      box.innerHTML = html;
      box.querySelectorAll(".asset-row").forEach((row) => {
        const slot = row.dataset.slot;
        const kind = row.dataset.kind;
        const st = $(name + "-assets-status");
        const post = (body) => api(`/api/admin/overlays/${name}/assets/${encodeURIComponent(slot)}`, { method: "POST", body: JSON.stringify(body) });
        row.querySelector(".asset-pick").onchange = async (ev) => {
          const file = ev.target.value;
          if (!file) return;
          try {
            await post({ file, kind });
            if (st) st.textContent = `${slot} now uses ${file}. Open overlays pick it up within a few seconds.`;
            loadOverlayAssets(name);
          } catch (e) {
            if (st) st.textContent = String(e.message || e);
          }
        };
        row.querySelector(".asset-upload").onclick = async () => {
          const f = row.querySelector('input[type="file"]').files[0];
          if (!f) { if (st) st.textContent = "Pick a file first."; return; }
          if (st) st.textContent = "Uploading…";
          try {
            const res = await post({ data: await readAsDataUrl(f), filename: f.name });
            const used = ((res.picks || {})[kind] || {})[slot];
            if (st) st.textContent = `Saved ${slot}${used ? ` (stored as ${used})` : ""}. Open overlays pick it up within a few seconds.`;
            loadOverlayAssets(name);
          } catch (e) {
            if (st) st.textContent = String(e.message || e);
          }
        };
        const rm = row.querySelector(".asset-remove");
        if (rm) {
          rm.onclick = async () => {
            if (!confirm(`Clear the ${slot} ${kind === "sound" ? "sound" : "picture"}? The file stays in Stored files.`)) return;
            try {
              await api(`/api/admin/overlays/${name}/assets/${encodeURIComponent(slot)}?kind=${kind}`, { method: "DELETE" });
              if (st) st.textContent = `Cleared ${slot}.`;
              loadOverlayAssets(name);
            } catch (e) {
              if (st) st.textContent = String(e.message || e);
            }
          };
        }
      });
    } catch (e) {
      box.innerHTML = `<span class="muted">${esc(e.message || e)}</span>`;
    }
  }

  // ------------------------------------------------------------------
  // Stored files page (tab files): every upload once, used by alerts, chat and custom CSS
  // ------------------------------------------------------------------
  /** "Alerts: Follow picture" style text for one entry of a stored file's used_by list. */
  function fileUseLabel(u) {
    if (u.overlay === "reactions") return `Reaction: ${u.slot}`;
    const page = u.overlay === "alerts" ? "Alerts" : u.overlay === "chat" ? "Chat overlay" : u.overlay;
    const slot = (ASSET_LABELS[u.overlay] || {})[u.slot] || u.slot;
    return `${page}: ${slot.replace(/ \(else .*\)$/, "")}${u.overlay === "alerts" ? (u.kind === "sound" ? " sound" : " picture") : ""}`;
  }

  function fileSize(n) {
    return n >= 1048576 ? (n / 1048576).toFixed(1) + " MB" : Math.max(1, Math.round(n / 1024)) + " KB";
  }

  let filesCache = [];

  /**
   * Stored files page list (from filesCache): Copy CSS, Rename and Replace (PUT /api/admin/media/<name>)
   * and Delete (DELETE /api/admin/media/<name>). Every call answers with the new file list.
   */
  function renderFiles() {
    const box = $("files-list");
    if (!box) return;
    const want = $("files-filter") ? $("files-filter").value : "";
    const list = filesCache.filter((f) => !want || f.kind === want);
    if (!filesCache.length) {
      box.innerHTML = '<p class="muted">Nothing stored yet. Upload a file above, or from Alerts / Chat overlay → Pictures and sounds.</p>';
      return;
    }
    if (!list.length) {
      box.innerHTML = '<p class="muted">No files of that type.</p>';
      return;
    }
    const kindName = { image: "picture", video: "video", sound: "sound", font: "font" };
    box.innerHTML = list
      .map((f) => {
        const used = (f.used_by || []).map(fileUseLabel);
        return `<div class="asset-row file-row" data-name="${esc(f.name)}">
        <div class="asset-label"><strong>${esc(f.name)}</strong>
          <span class="muted">${kindName[f.kind] || f.kind} · ${esc(f.ext.toUpperCase())} · ${fileSize(f.size)}</span>
          <span class="muted">${used.length ? "Used by: " + esc(used.join(", ")) : "Not used anywhere yet"}</span></div>
        <div class="asset-current">${mediaPreview(f.url, f.kind, "asset-thumb")}</div>
        <div class="asset-actions">
          ${f.kind === "sound" ? "" : `<button type="button" class="file-css" title="Copies url(${esc(f.css_url)}) for custom CSS">Copy CSS</button>`}
          <button type="button" class="file-rename">Rename</button>
          <input type="file" class="file-replace-input" hidden />
          <button type="button" class="file-replace" title="Swap in a new file; every place using it shows the new one">Replace…</button>
          <button type="button" class="file-delete">Delete</button>
        </div>
      </div>`;
      })
      .join("");
    box.querySelectorAll(".file-row").forEach((row) => {
      const name = row.dataset.name;
      const f = filesCache.find((x) => x.name === name) || {};
      const st = $("files-status");
      const say = (t) => { if (st) st.textContent = t; };
      const css = row.querySelector(".file-css");
      if (css) {
        const snippet = f.kind === "font"
          ? `@font-face { font-family: "${name}"; src: url(${f.css_url}); }`
          : `url(${f.css_url})`;
        css.onclick = () => copyWithFeedback(css, snippet);
      }
      row.querySelector(".file-rename").onclick = async () => {
        const next = prompt("New name (letters, numbers, - or _). Alerts, chat and reactions using it follow.", name);
        if (next == null || next.trim() === "" || next.trim() === name) return;
        try {
          const res = await api(`/api/admin/media/${encodeURIComponent(name)}`, { method: "PUT", body: JSON.stringify({ name: next }) });
          filesCache = res.files || [];
          say(`Renamed to ${res.file.name}. Custom CSS that used url(/media/${name}) needs the new name.`);
          renderFiles();
        } catch (e) {
          say(String(e.message || e));
        }
      };
      const input = row.querySelector(".file-replace-input");
      row.querySelector(".file-replace").onclick = () => input.click();
      input.onchange = async () => {
        const nf = input.files[0];
        if (!nf) return;
        say("Uploading…");
        try {
          const res = await api(`/api/admin/media/${encodeURIComponent(name)}`, { method: "PUT", body: JSON.stringify({ data: await readAsDataUrl(nf) }) });
          filesCache = res.files || [];
          say(`Replaced ${name}. Everything using it shows the new file within a few seconds.`);
          renderFiles();
        } catch (e) {
          say(String(e.message || e));
        }
      };
      row.querySelector(".file-delete").onclick = async () => {
        const used = (f.used_by || []).map(fileUseLabel);
        const msg = used.length
          ? `Delete ${name}? It's used by ${used.join(", ")}; those will be empty afterwards.`
          : `Delete ${name}?`;
        if (!confirm(msg)) return;
        try {
          const res = await api(`/api/admin/media/${encodeURIComponent(name)}`, { method: "DELETE" });
          filesCache = res.files || [];
          say(`Deleted ${name}.`);
          renderFiles();
        } catch (e) {
          say(String(e.message || e));
        }
      };
    });
  }

  /** Stored files page: GET /api/admin/media. */
  async function loadFiles() {
    try {
      const res = await api("/api/admin/media");
      filesCache = res.files || [];
      renderFiles();
    } catch (e) {
      if ($("files-list")) $("files-list").innerHTML = `<span class="muted">${esc(e.message || e)}</span>`;
    }
  }

  if ($("files-filter")) $("files-filter").onchange = renderFiles;
  if ($("files-refresh")) $("files-refresh").onclick = loadFiles;
  if ($("files-upload")) {
    $("files-upload").onclick = async () => {
      const input = $("files-upload-input");
      const st = $("files-status");
      const picked = [...(input.files || [])];
      if (!picked.length) { st.textContent = "Pick one or more files first."; return; }
      const done = [];
      const failed = [];
      for (const f of picked) {
        st.textContent = `Uploading ${f.name}…`;
        try {
          const res = await api("/api/admin/media", { method: "POST", body: JSON.stringify({ data: await readAsDataUrl(f), filename: f.name }) });
          filesCache = res.files || [];
          done.push(res.reused ? `${f.name} (already stored as ${res.file.name})` : res.file.name);
        } catch (e) {
          failed.push(`${f.name}: ${e.message || e}`);
        }
      }
      input.value = "";
      st.textContent = [done.length ? "Stored " + done.join(", ") + "." : "", failed.join(" ")].filter(Boolean).join(" ");
      renderFiles();
    };
  }

  // ------------------------------------------------------------------
  // Chat widgets page (tab widgets): StreamElements / Streamlabs code widgets (core/widget_store.py)
  // Each widget is shown in OBS at /overlay/widget.html?name=<name>.
  // ------------------------------------------------------------------
  let widgetsCache = [];
  let widgetOpen = "";          // the widget whose settings / code are open below the list

  const PLATFORM_NAME = { streamelements: "StreamElements", streamlabs: "Streamlabs" };
  const widgetUrl = (w) => `${location.origin}/overlay/widget.html?name=${encodeURIComponent(w.name)}`;

  function widgetsSay(t) {
    const st = $("widgets-status");
    if (st) st.textContent = t;
  }

  /** Widgets list (from widgetsCache): Copy OBS address, Rename (PUT /api/admin/widgets/<name>), Delete. */
  function renderWidgets() {
    const box = $("widgets-list");
    if (!box) return;
    if (!widgetsCache.length) {
      box.innerHTML = '<p class="muted">No widgets yet. Import a widget\'s zip above.</p>';
      return;
    }
    box.innerHTML = widgetsCache
      .map((w) => `<div class="asset-row widget-row" data-name="${esc(w.name)}">
        <div class="asset-label"><strong>${esc(w.name)}</strong>
          <span class="muted">${esc(PLATFORM_NAME[w.platform] || w.platform)} widget${w.title ? " · " + esc(w.title) : ""}</span>
          <code class="src-url">${esc(widgetUrl(w))}</code></div>
        <div class="asset-actions">
          <button type="button" class="w-copy" title="Paste into OBS: Browser source → URL">Copy OBS address</button>
          <button type="button" class="w-open">${widgetOpen === w.name ? "Close" : "Settings &amp; preview"}</button>
          <button type="button" class="w-rename">Rename</button>
          <button type="button" class="w-delete">Delete</button>
        </div>
      </div>`)
      .join("");
    box.querySelectorAll(".widget-row").forEach((row) => {
      const name = row.dataset.name;
      const w = widgetsCache.find((x) => x.name === name);
      row.querySelector(".w-copy").onclick = (ev) => copyWithFeedback(ev.currentTarget, widgetUrl(w));
      row.querySelector(".w-open").onclick = () => {
        widgetOpen = widgetOpen === name ? "" : name;
        renderWidgets();
        openWidgetEditor();
      };
      row.querySelector(".w-rename").onclick = async () => {
        const next = prompt("New name (letters, numbers, - or _). The OBS address changes with it.", name);
        if (next == null || !next.trim() || next.trim() === name) return;
        try {
          const res = await api(`/api/admin/widgets/${encodeURIComponent(name)}`, { method: "PUT", body: JSON.stringify({ name: next }) });
          widgetsCache = res.widgets || [];
          if (widgetOpen === name) widgetOpen = res.widget.name;
          widgetsSay(`Renamed to ${res.widget.name}. Update the address in OBS: ${widgetUrl(res.widget)}`);
          renderWidgets();
          openWidgetEditor();
        } catch (e) { widgetsSay(String(e.message || e)); }
      };
      row.querySelector(".w-delete").onclick = async () => {
        if (!confirm(`Delete the widget ${name}? OBS sources using it will be empty.`)) return;
        try {
          const res = await api(`/api/admin/widgets/${encodeURIComponent(name)}`, { method: "DELETE" });
          widgetsCache = res.widgets || [];
          if (widgetOpen === name) widgetOpen = "";
          widgetsSay(`Deleted ${name}.`);
          renderWidgets();
          openWidgetEditor();
        } catch (e) { widgetsSay(String(e.message || e)); }
      };
    });
  }

  // One control per field. StreamElements and Streamlabs share most field types.
  function widgetFieldHtml(key, f, value) {
    const id = "wf-" + key.replace(/[^\w-]/g, "_");
    const label = esc(f.label || key);
    const v = value == null ? "" : value;
    const t = String(f.type || "text").toLowerCase();
    if (t === "hidden") return "";
    if (t === "button") {
      return `<div class="src-param"><button type="button" class="wf-button" data-key="${esc(key)}">${label}</button></div>`;
    }
    if (t === "checkbox") {
      return `<label class="src-param check"><input type="checkbox" data-key="${esc(key)}" data-type="checkbox"${v === true || v === "true" ? " checked" : ""} /> ${label}</label>`;
    }
    if (t === "dropdown" || t === "select") {
      const opts = f.options || {};
      const pairs = Array.isArray(opts) ? opts.map((o) => (typeof o === "object" ? [o.value, o.label || o.value] : [o, o])) : Object.entries(opts);
      return `<label class="src-param">${label}<select data-key="${esc(key)}" data-type="text">${pairs
        .map(([ov, ol]) => `<option value="${esc(ov)}"${String(ov) === String(v) ? " selected" : ""}>${esc(ol)}</option>`).join("")}</select></label>`;
    }
    if (t === "number" || t === "slider") {
      const rng = ["min", "max", "step"].filter((k) => f[k] != null).map((k) => ` ${k}="${esc(f[k])}"`).join("");
      return `<label class="src-param">${label}<input type="number" data-key="${esc(key)}" data-type="number" value="${esc(v)}"${rng} /></label>`;
    }
    if (t === "colorpicker" || t === "color") {
      const hex = /^#[0-9a-f]{6}$/i.test(String(v)) ? String(v) : "#000000";
      return `<label class="src-param">${label}<span class="wf-color"><input type="color" value="${esc(hex)}" data-for="${id}" />
        <input type="text" id="${id}" data-key="${esc(key)}" data-type="text" value="${esc(v)}" /></span></label>`;
    }
    if (t === "textarea") {
      return `<label class="src-param">${label}<textarea data-key="${esc(key)}" data-type="text" rows="3">${esc(v)}</textarea></label>`;
    }
    if (/^(image|video|sound|audio)-input$/.test(t)) {
      const kinds = t.startsWith("image") ? ["image"] : t.startsWith("video") ? ["video", "image"] : ["sound"];
      const opts = filesCache.filter((m) => kinds.includes(m.kind))
        .map((m) => `<option value="${esc(m.css_url)}">${esc(m.name)}</option>`).join("");
      return `<label class="src-param">${label}<input type="text" id="${id}" data-key="${esc(key)}" data-type="text" value="${esc(v)}" placeholder="https://… or /media/name" />
        ${opts ? `<select class="wf-media" data-for="${id}"><option value="">Pick from Stored files…</option>${opts}</select>` : ""}</label>`;
    }
    return `<label class="src-param">${label}<input type="text" data-key="${esc(key)}" data-type="text" value="${esc(v)}" /></label>`;
  }

  /**
   * The editor under the list for widgetOpen: GET /api/admin/widgets/<name>. Draws the settings by
   * field group, a preview frame, the widget's test buttons (POST .../<name>/button) and its code;
   * Save settings / Save code PUT /api/admin/widgets/<name>. Closed when widgetOpen is "".
   */
  async function openWidgetEditor() {
    const box = $("widget-editor");
    if (!box) return;
    if (!widgetOpen) { box.hidden = true; box.innerHTML = ""; return; }
    let w;
    try {
      w = await api(`/api/admin/widgets/${encodeURIComponent(widgetOpen)}`);
      if (!filesCache.length) {
        try { filesCache = (await api("/api/admin/media")).files || []; } catch (_) {}
      }
    } catch (e) {
      box.hidden = false;
      box.innerHTML = `<p class="muted">${esc(e.message || e)}</p>`;
      return;
    }
    const groups = {};
    Object.entries(w.fields || {}).forEach(([key, f]) => {
      if (!f || typeof f !== "object") return;
      const g = f.group || "Settings";
      (groups[g] = groups[g] || []).push(widgetFieldHtml(key, f, w.values[key]));
    });
    const settings = Object.keys(groups).length
      ? Object.entries(groups).map(([g, items]) => `<div class="src-param-title"><strong>${esc(g)}</strong></div><div class="src-params">${items.join("")}</div>`).join("")
      : '<p class="hint">This widget has no settings list (fields). Change its code below instead.</p>';
    const code = w.code || {};
    box.hidden = false;
    box.innerHTML = `<fieldset class="cfg-card widget-editor">
      <legend>${esc(w.name)} · ${esc(PLATFORM_NAME[w.platform] || w.platform)}</legend>
      <div class="src-preview"><iframe id="widget-preview" title="Widget preview" src="/overlay/widget.html?name=${encodeURIComponent(w.name)}&preview=1&hint=0"></iframe>
        <p class="hint">The widget with made-up chatters while chat is quiet, then real chat. Buttons below (the widget's own test messages) show up here and in OBS.
          Kick and YouTube chat arrive dressed as Twitch messages; badges are Twitch's pictures, or yours from Chat overlay → Pictures.</p></div>
      ${settings}
      <div class="asset-actions"><button type="button" id="widget-save">Save settings</button>
        <button type="button" id="widget-reset" title="Back to the widget's own defaults">Reset to the widget's defaults</button></div>
      <details class="widgets-paste"><summary>Code (HTML, CSS, JS, fields)</summary>
        <label>Made for
          <select id="widget-code-platform">
            <option value="streamelements"${w.platform === "streamelements" ? " selected" : ""}>StreamElements</option>
            <option value="streamlabs"${w.platform === "streamlabs" ? " selected" : ""}>Streamlabs</option>
          </select></label>
        <label>HTML <textarea id="widget-code-html" rows="6" spellcheck="false">${esc(code.html)}</textarea></label>
        <label>CSS <textarea id="widget-code-css" rows="8" spellcheck="false">${esc(code.css)}</textarea></label>
        <label>JS <textarea id="widget-code-js" rows="8" spellcheck="false">${esc(code.js)}</textarea></label>
        <label>Fields (JSON) <textarea id="widget-code-fields" rows="6" spellcheck="false">${esc(code.fields)}</textarea></label>
        <button type="button" id="widget-code-save">Save code</button>
      </details>
    </fieldset>`;
    const say = widgetsSay;
    box.querySelectorAll(".wf-color input[type=color]").forEach((c) => {
      c.oninput = () => { const t = $(c.dataset.for); if (t) t.value = c.value; };
    });
    box.querySelectorAll("select.wf-media").forEach((sel) => {
      sel.onchange = () => { const t = $(sel.dataset.for); if (t && sel.value) t.value = location.origin + sel.value; };
    });
    box.querySelectorAll(".wf-button").forEach((b) => {
      b.onclick = async () => {
        try {
          await api(`/api/admin/widgets/${encodeURIComponent(w.name)}/button`, { method: "POST", body: JSON.stringify({ field: b.dataset.key }) });
        } catch (e) { say(String(e.message || e)); }
      };
    });
    const saveValues = async (values, done) => {
      try {
        const res = await api(`/api/admin/widgets/${encodeURIComponent(w.name)}`, { method: "PUT", body: JSON.stringify({ values }) });
        widgetsCache = res.widgets || widgetsCache;
        say(done);
        openWidgetEditor();
      } catch (e) { say(String(e.message || e)); }
    };
    $("widget-save").onclick = () => {
      const values = Object.assign({}, w.values);
      box.querySelectorAll("[data-key][data-type]").forEach((el) => {
        const key = el.dataset.key;
        if (el.dataset.type === "checkbox") values[key] = el.checked;
        else if (el.dataset.type === "number") values[key] = el.value === "" ? "" : Number(el.value);
        else values[key] = el.value;
      });
      saveValues(values, `Saved ${w.name}. Open copies in OBS reload with the new settings within a few seconds.`);
    };
    $("widget-reset").onclick = () => {
      if (!confirm("Put every setting back to the widget's own defaults?")) return;
      const values = {};
      Object.entries(w.fields || {}).forEach(([k, f]) => { if (f && typeof f === "object" && "value" in f) values[k] = f.value; });
      saveValues(values, `${w.name} is back to its defaults.`);
    };
    $("widget-code-save").onclick = async () => {
      try {
        const res = await api(`/api/admin/widgets/${encodeURIComponent(w.name)}`, {
          method: "PUT",
          body: JSON.stringify({
            platform: $("widget-code-platform").value,
            code: { html: $("widget-code-html").value, css: $("widget-code-css").value, js: $("widget-code-js").value, fields: $("widget-code-fields").value },
          }),
        });
        widgetsCache = res.widgets || widgetsCache;
        say(`Saved the code of ${w.name}.`);
        renderWidgets();
        openWidgetEditor();
      } catch (e) { say(String(e.message || e)); }
    };
  }

  /** Widgets page: GET /api/admin/widgets. */
  async function loadWidgets() {
    try {
      const res = await api("/api/admin/widgets");
      widgetsCache = res.widgets || [];
      if (widgetOpen && !widgetsCache.some((w) => w.name === widgetOpen)) widgetOpen = "";
      renderWidgets();
    } catch (e) {
      if ($("widgets-list")) $("widgets-list").innerHTML = `<span class="muted">${esc(e.message || e)}</span>`;
    }
  }

  if ($("widgets-refresh")) $("widgets-refresh").onclick = loadWidgets;
  if ($("widgets-upload")) {
    $("widgets-upload").onclick = async () => {
      const input = $("widgets-upload-input");
      const f = (input.files || [])[0];
      if (!f) { widgetsSay("Pick the widget's zip first."); return; }
      widgetsSay(`Importing ${f.name}…`);
      try {
        const res = await api("/api/admin/widgets", { method: "POST", body: JSON.stringify({ zip: await readAsDataUrl(f), filename: f.name }) });
        widgetsCache = res.widgets || [];
        widgetOpen = res.widget.name;
        input.value = "";
        widgetsSay(`Imported ${res.widget.name} (${PLATFORM_NAME[res.widget.platform] || res.widget.platform}). Its settings and a preview are below; Copy OBS address gives the Browser source URL.`);
        renderWidgets();
        openWidgetEditor();
      } catch (e) { widgetsSay(String(e.message || e)); }
    };
  }
  if ($("widgets-paste-add")) {
    $("widgets-paste-add").onclick = async () => {
      const body = { name: $("widgets-paste-name").value, platform: $("widgets-paste-platform").value };
      ["html", "css", "js", "fields", "data"].forEach((p) => { body[p] = $("widgets-paste-" + p).value; });
      try {
        const res = await api("/api/admin/widgets", { method: "POST", body: JSON.stringify(body) });
        widgetsCache = res.widgets || [];
        widgetOpen = res.widget.name;
        ["name", "html", "css", "js", "fields", "data"].forEach((p) => { $("widgets-paste-" + p).value = ""; });
        widgetsSay(`Added ${res.widget.name} (${PLATFORM_NAME[res.widget.platform] || res.widget.platform}).`);
        renderWidgets();
        openWidgetEditor();
      } catch (e) { widgetsSay(String(e.message || e)); }
    };
  }

  /** Alerts page Pictures and sounds, plus the alert sound volume (stored 0..1, slider 0..100). */
  async function loadAlertAssets() {
    await loadOverlayAssets("alerts");
    try {
      const data = await api("/api/admin/alerts/style");
      if ($("alert-opt-volume") && data.options && data.options.sound_volume != null) {
        $("alert-opt-volume").value = Math.round(Number(data.options.sound_volume) * 100);
        $("alert-opt-volume-val").textContent = $("alert-opt-volume").value;
      }
    } catch (_) {}
  }

  // Top-bar stats
  async function refreshStats() {
    try {
      const s = await api("/api/admin/stats");
      $("stats").innerHTML =
        `<span>Users <strong>${s.users}</strong></span>` +
        `<span>Messages <strong>${s.messages}</strong></span>` +
        `<span>Points in circulation <strong>${s.total_points}</strong></span>`;
      setStatus("Connected");
    } catch (e) {
      setStatus(String(e.message || e), false);
    }
  }

  // ------------------------------------------------------------------
  // Integrations page (tab integrations): per-game panels + the command tester
  // ------------------------------------------------------------------
  let integReady = false;
  let integData = null;

  function setIntegCmdStatus(msg, ok = true) {
    const el = $("integ-cmd-status");
    if (!el) return;
    el.textContent = msg;
    el.style.color = ok ? "#53fc18" : "#ff5c5c";
  }

  /** Show a tester result (JSON or text) in the box under the command tester. */
  function showIntegResult(data, ok) {
    const pre = $("integ-cmd-result");
    if (!pre) return;
    pre.hidden = false;
    pre.classList.toggle("ok", !!ok);
    pre.classList.toggle("err", !ok);
    pre.textContent = typeof data === "string" ? data : JSON.stringify(data, null, 2);
  }

  /**
   * Command tester: POST /api/admin/commands/test with the message and a pretend chatter (name,
   * platform, admin / mod / sub). dryRun only renders the reply; false really runs the command,
   * game calls included.
   */
  async function runCommandTest(dryRun) {
    const message = ($("integ-message") && $("integ-message").value.trim()) || "";
    if (!message) {
      setIntegCmdStatus("Enter a message (e.g. !spawn creeper)", false);
      return;
    }
    setIntegCmdStatus(dryRun ? "Dry run…" : "Live execute…");
    try {
      const res = await api("/api/admin/commands/test", {
        method: "POST",
        body: JSON.stringify({
          message,
          username: ($("integ-username") && $("integ-username").value.trim()) || "TestAdmin",
          platform: ($("integ-platform") && $("integ-platform").value) || "kick",
          is_admin: !!( $("integ-admin") && $("integ-admin").checked ),
          is_mod: !!( $("integ-mod") && $("integ-mod").checked ),
          is_subscriber: !!( $("integ-sub") && $("integ-sub").checked ),
          dry_run: !!dryRun,
        }),
      });
      const ok = !!res.ok;
      setIntegCmdStatus(
        ok
          ? (dryRun ? "Dry run OK — template rendered" : "Executed")
          : (res.error || "Failed"),
        ok
      );
      showIntegResult(res, ok);
    } catch (e) {
      setIntegCmdStatus(String(e.message || e), false);
      showIntegResult(String(e.message || e), false);
    }
  }

  /** A sample chat line for a command: its first example, else its name plus sample values guessed from the arg names. */
  function exampleForCommand(cmd, prefix) {
    if (cmd.examples && cmd.examples.length) return cmd.examples[0];
    const p = prefix || "!";
    if (cmd.args && cmd.args.length) {
      const sample = cmd.args
        .map((a) => {
          const low = String(a).toLowerCase();
          if (low.includes("qty")) return "1";
          if (low.includes("sec")) return "30";
          if (low.includes("entity")) return "creeper";
          if (low.includes("item")) return "diamond";
          if (low.includes("effect")) return "speed";
          return "arg";
        })
        .join(" ");
      return `${p}${cmd.name} ${sample}`.trim();
    }
    return `${p}${cmd.name}`;
  }

  function fillCommandTester(message) {
    if ($("integ-message")) $("integ-message").value = message;
    setIntegCmdStatus("Filled — Dry run or Live execute");
  }

  /**
   * HTML of one game's panel on Integrations (game = an entry of "games" in /api/admin/integrations):
   * its commands with Fill / Dry, a metrics test, its overlays and a preview of the first one.
   */
  function renderGamePanel(game, prefix) {
    const cmds = game.commands || [];
    const cmdList =
      cmds.length === 0
        ? `<p class="integ-empty">No commands in group <code>${escapeHtml(game.command_group)}</code>. Add them under Settings → Chat commands (group: ${escapeHtml(game.id)}).</p>`
        : `<ul class="integ-cmd-list">${cmds
            .map((c) => {
              const ex = exampleForCommand(c, prefix);
              return (
                `<li>` +
                `<code>!${escapeHtml(c.name)}</code>` +
                `<span class="cmd-desc">${escapeHtml(c.description || c.permission || "")}</span>` +
                `<button type="button" data-ex="${escapeHtml(ex)}" class="integ-fill">Fill</button>` +
                `<button type="button" data-ex="${escapeHtml(ex)}" class="integ-dry-one">Dry</button>` +
                `</li>`
              );
            })
            .join("")}</ul>`;

    const overlays =
      (game.overlays || [])
        .map(
          (o) =>
            `<div class="integ-overlay-row">` +
            `<strong>${escapeHtml(o.name)}</strong>` +
            `<a href="${escapeHtml(o.url)}" target="_blank" rel="noopener">${escapeHtml(o.url)}</a>` +
            `<button type="button" data-url="${escapeHtml(o.url)}" class="integ-copy">Copy</button>` +
            (o.notes ? `<span class="muted">${escapeHtml(o.notes)}</span>` : "") +
            `</div>`
        )
        .join("") || `<p class="integ-empty">No dedicated overlay for this integration.</p>`;

    const previewUrl =
      game.overlays && game.overlays[0] ? game.overlays[0].url + "?preview=1" : "";

    return (
      `<details class="integ-game-panel acc" open data-game="${escapeHtml(game.id)}">` +
      `<summary class="integ-game-head">` +
      `<h3>${escapeHtml(game.label)}</h3>` +
      pill(game.configured_enabled, game.configured_enabled ? "enabled in config" : "disabled in config") +
      pill(game.running, game.running ? "running" : "not running") +
      pill(game.health, game.health ? "healthy" : game.running ? "unreachable" : "offline") +
      `<button type="button" class="integ-health-btn" data-game="${escapeHtml(game.id)}">Recheck health</button>` +
      `</summary>` +
      `<div class="integ-game-body">` +
      `<div>` +
      `<p class="hint" style="margin-top:0">Commands in group <code>${escapeHtml(game.command_group)}</code>${game.player_name ? ` · player <code>${escapeHtml(game.player_name)}</code>` : ""}</p>` +
      cmdList +
      `</div>` +
      `<div>` +
      `<fieldset class="cfg-card" style="margin:0">` +
      `<legend>Metrics test</legend>` +
      `<p class="hint">Pushes synthetic viewers / CPM / power level (0–15) to this integration and overlays.</p>` +
      `<div class="integ-metrics-grid">` +
      `<label>Viewers <input type="number" class="integ-m-viewers" value="42" min="0" /></label>` +
      `<label>CPM <input type="number" class="integ-m-cpm" value="5" min="0" step="0.1" /></label>` +
      `<label>Cmd rate <input type="number" class="integ-m-cmd" value="1" min="0" step="0.1" /></label>` +
      `<label>Power 0–15 <input type="number" class="integ-m-power" value="8" min="0" max="15" /></label>` +
      `</div>` +
      `<div class="form-row" style="margin-top:10px">` +
      `<button type="button" class="primary integ-metrics-btn" data-game="${escapeHtml(game.id)}">Push metrics</button>` +
      `<span class="muted integ-metrics-status"></span>` +
      `</div>` +
      `</fieldset>` +
      `<div style="margin-top:12px">` +
      `<p class="hint" style="margin:0 0 6px">Overlays</p>` +
      overlays +
      (previewUrl
        ? `<div class="integ-preview-wrap"><div class="alert-preview-label">Preview</div>` +
          `<iframe src="${escapeHtml(previewUrl)}" title="${escapeHtml(game.label)} overlay"></iframe></div>`
        : "") +
      `</div>` +
      `</div>` +
      `</div>` +
      `</details>`
    );
  }

  /**
   * Integrations page: GET /api/admin/integrations, then wires Recheck health
   * (GET /api/admin/games/<id>/health) and Push metrics (POST /api/admin/games/<id>/metrics-test).
   * Loads once unless force.
   */
  async function initIntegrationsTab(force) {
    if (integReady && !force) return;
    const host = $("integ-games");
    if (!host) return;
    host.innerHTML = `<p class="muted">Loading integrations…</p>`;
    try {
      integData = await api("/api/admin/integrations");
      const prefix = integData.prefix || "!";
      const games = integData.games || [];
      if (!games.length) {
        host.innerHTML = `<p class="integ-empty">No game plugins installed. Copy a game's folder from the game plugins download into the plugins folder, switch a game on under Settings → Plugins and restart Core.</p>`;
      } else {
        host.innerHTML = games.map((g) => renderGamePanel(g, prefix)).join("");
      }

      const shared = $("integ-shared-overlays");
      if (shared) {
        const rows = integData.shared_overlays || [];
        shared.innerHTML = rows
          .map(
            (o) =>
              `<div class="integ-overlay-row">` +
              `<strong>${escapeHtml(o.name)}</strong>` +
              `<a href="${escapeHtml(o.url)}" target="_blank" rel="noopener">${escapeHtml(o.url)}</a>` +
              `<button type="button" data-url="${escapeHtml(o.url)}" class="integ-copy">Copy</button>` +
              (o.notes ? `<span class="muted">${escapeHtml(o.notes)}</span>` : "") +
              `</div>`
          )
          .join("");
      }

      // Wire dynamic buttons inside game panels
      host.querySelectorAll(".integ-fill").forEach((btn) => {
        btn.onclick = () => fillCommandTester(btn.dataset.ex || "");
      });
      host.querySelectorAll(".integ-dry-one").forEach((btn) => {
        btn.onclick = () => {
          fillCommandTester(btn.dataset.ex || "");
          runCommandTest(true);
        };
      });
      host.querySelectorAll(".integ-health-btn").forEach((btn) => {
        btn.onclick = async (ev) => {
          ev.preventDefault();
          ev.stopPropagation();
          const gid = btn.dataset.game;
          btn.disabled = true;
          try {
            const h = await api("/api/admin/games/" + encodeURIComponent(gid) + "/health");
            setIntegCmdStatus(
              `${gid}: ${h.health ? "healthy" : "unreachable"} (${h.detail || ""})`,
              !!h.health
            );
          } catch (e) {
            setIntegCmdStatus(String(e.message || e), false);
          }
          btn.disabled = false;
          initIntegrationsTab(true);
        };
      });
      host.querySelectorAll(".integ-metrics-btn").forEach((btn) => {
        btn.onclick = async () => {
          const panel = btn.closest(".integ-game-panel");
          const status = panel && panel.querySelector(".integ-metrics-status");
          const viewers = Number((panel.querySelector(".integ-m-viewers") || {}).value) || 0;
          const cpm = Number((panel.querySelector(".integ-m-cpm") || {}).value) || 0;
          const command_rate = Number((panel.querySelector(".integ-m-cmd") || {}).value) || 0;
          const power_level = Number((panel.querySelector(".integ-m-power") || {}).value) || 0;
          if (status) status.textContent = "Pushing…";
          try {
            const res = await api(
              "/api/admin/games/" + encodeURIComponent(btn.dataset.game) + "/metrics-test",
              {
                method: "POST",
                body: JSON.stringify({ viewers, cpm, command_rate, power_level }),
              }
            );
            if (status) {
              status.textContent = res.ok
                ? `OK → ${ (res.games_notified || []).join(", ") || "no games" }`
                : "Failed";
              status.style.color = res.ok ? "#53fc18" : "#ff5c5c";
            }
            showIntegResult(res, !!res.ok);
          } catch (e) {
            if (status) {
              status.textContent = String(e.message || e);
              status.style.color = "#ff5c5c";
            }
          }
        };
      });

      document.querySelectorAll(".integ-copy").forEach((btn) => {
        btn.onclick = () => copyWithFeedback(btn, btn.dataset.url || "");
      });

      integReady = true;
      setIntegCmdStatus("Ready — fill a command or use Dry run");
    } catch (e) {
      host.innerHTML = `<p class="integ-empty">${escapeHtml(String(e.message || e))}</p>`;
      integReady = false;
      setIntegCmdStatus(String(e.message || e), false);
    }
  }

  if ($("integ-dry")) $("integ-dry").onclick = () => runCommandTest(true);
  if ($("integ-live")) {
    $("integ-live").onclick = () => {
      if (!confirm("Live execute will call the game integration (e.g. Minecraft server mod). Continue?")) {
        return;
      }
      runCommandTest(false);
    };
  }
  if ($("integ-message")) {
    $("integ-message").addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        runCommandTest(true);
      }
    });
  }

  // ------------------------------------------------------------------
  // Users & points page (tab users): find a person, points, link / merge accounts, notes
  // ------------------------------------------------------------------
  let selectedId = null;

  /** The people list: GET /api/admin/users?q=<search>. Clicking a row opens selectUser(). */
  async function loadUsers() {
    try {
      const q = $("user-q").value.trim();
      const users = await api("/api/admin/users?q=" + encodeURIComponent(q));
      const tb = $("users-table").querySelector("tbody");
      tb.innerHTML = "";
      for (const u of users) {
        const tr = document.createElement("tr");
        if (u.id === selectedId) tr.classList.add("selected");
        tr.innerHTML =
          `<td>${u.id}</td>` +
          `<td>${escapeHtml(u.display_name || "")}</td>` +
          `<td>${u.points}</td>` +
          `<td class="muted">${escapeHtml(u.accounts || "")}</td>`;
        tr.onclick = () => selectUser(u.id);
        tb.appendChild(tr);
      }
    } catch (e) {
      setStatus(String(e.message || e), false);
    }
  }

  /**
   * A person's panel: GET /api/admin/users/<id> (accounts, points, ledger, notes). Its buttons POST to
   * /api/admin/users/<id>/points, /link, /merge (people found with /api/admin/users?q=) and /notes;
   * Red-flag POSTs each account to /api/admin/red-flags/flag. Every action answers on the line under
   * the name, also after the panel redraws.
   */
  async function selectUser(id) {
    selectedId = id;
    loadUsers();
    try {
      const u = await api("/api/admin/users/" + id);
      const idents = (u.identities || [])
        .map(
          (i) =>
            `<li><strong>${escapeHtml(i.platform)}</strong> ` +
            `${escapeHtml(i.username || i.display_name)} ` +
            `<span class="muted">(${escapeHtml(i.platform_user_id)})</span></li>`
        )
        .join("");
      const ledger = (u.ledger || [])
        .map((l) => {
          const cls = l.delta >= 0 ? "pos" : "neg";
          const sign = l.delta >= 0 ? "+" : "";
          return `<div class="${cls}">${sign}${l.delta} → ${l.balance_after} · ${escapeHtml(
            l.reason
          )} · ${escapeHtml(l.source)} · ${fmtTime(l.created_at)}</div>`;
        })
        .join("");

      $("user-detail").innerHTML = `
        <h2>${escapeHtml(u.display_name || "User #" + u.id)}</h2>
        <div class="points">${u.points} pts</div>
        <p id="user-action-msg" class="action-msg" role="status" aria-live="polite"></p>
        <h3>Linked accounts</h3>
        <ul class="identities">${idents || "<li class='muted'>None</li>"}</ul>

        <h3>Adjust points</h3>
        <div class="form-row">
          <input type="number" id="pts-delta" placeholder="e.g. 50 or -20" />
          <input id="pts-reason" placeholder="Reason" value="admin adjust" />
          <button class="primary" id="pts-apply">Apply</button>
        </div>

        <h3>Chat</h3>
        <div class="form-row">
          <button type="button" id="user-chatlog" title="Chat history, only this person">Chat log</button>
          <button type="button" id="user-csv" title="Everything this person wrote, as a CSV file">Download CSV</button>
          <button type="button" class="danger" id="user-flag" title="Hide them from every overlay and Stream Rooms (Red flags page)">Red-flag</button>
        </div>

        <h3>Link another platform account</h3>
        <div class="form-row">
          <label for="link-platform" class="visually-hidden">Platform</label>
          <select id="link-platform">
            <option value="kick">kick</option>
            <option value="twitch">twitch</option>
            <option value="youtube">youtube</option>
          </select>
          <label for="link-user" class="visually-hidden">Their name on that platform</label>
          <input id="link-user" placeholder="Their name on that platform" autocomplete="off" />
          <button type="button" id="link-btn">Link</button>
        </div>
        <p class="muted">If Core already knows that name on that platform, the two become one person and their points add up. If not, their first chat line there joins this person.</p>

        <h3>Merge another person into this one</h3>
        <div class="form-row">
          <label for="merge-q" class="visually-hidden">Find the person to merge in</label>
          <input id="merge-q" type="search" placeholder="Find them by name…" autocomplete="off" />
          <button type="button" id="merge-find">Find</button>
        </div>
        <div id="merge-results" class="merge-results"></div>

        <h3>Notes</h3>
        <div class="form-row">
          <textarea id="user-notes" rows="2" style="width:100%">${escapeHtml(
            u.notes || ""
          )}</textarea>
          <button id="notes-btn">Save notes</button>
        </div>

        <h3>Recent ledger</h3>
        <div class="ledger">${ledger || "<span class='muted'>Empty</span>"}</div>
      `;

      const who = u.display_name || "user #" + u.id;
      // every button answers on the line under the name, also after the panel redraws
      const userMsg = (text, ok = true) => {
        const el = $("user-action-msg");
        if (!el) return;
        el.textContent = text;
        el.classList.toggle("bad", !ok);
      };
      const act = async (btn, work) => {
        btn.disabled = true;
        userMsg("Working…");
        try {
          const done = await work();
          if (!done || !done.msg) userMsg("");
          if (done && done.redraw) await selectUser(id);
          if (done && done.msg) userMsg(done.msg, true);
        } catch (e) {
          userMsg(readableActionError(e), false);
        } finally {
          const live = btn.id ? $(btn.id) : btn;
          if (live) live.disabled = false;
        }
      };
      $("pts-apply").onclick = () => act($("pts-apply"), async () => {
        const delta = parseInt($("pts-delta").value, 10);
        if (Number.isNaN(delta) || !delta) throw new Error("Type how many points, like 50 or -20.");
        const res = await api("/api/admin/users/" + id + "/points", {
          method: "POST",
          body: JSON.stringify({
            delta,
            reason: $("pts-reason").value || "admin adjust",
          }),
        });
        refreshStats();
        const bal = res && res.balance != null ? Number(res.balance).toLocaleString() : "?";
        return {
          redraw: true,
          msg: (delta > 0 ? `Gave ${delta} points to ${who}` : `Took ${-delta} points from ${who}`) + ` (now ${bal}).`,
        };
      });
      const pts = (n) => Number(n || 0).toLocaleString() + " pts";
      $("user-chatlog").onclick = () => {
        setChatPerson({ id: u.id, name: who });
        $("chat-q").value = "";
        $("chat-platform").value = "";
        $("chat-flagged").checked = false;
        go("chat");
        loadChat();
      };
      $("user-csv").onclick = () => {
        downloadCsv(new URLSearchParams({ user_id: String(u.id) }), $("user-action-msg"));
      };
      $("user-flag").onclick = () => act($("user-flag"), async () => {
        const accounts = (u.identities || []).filter((i) => i.username || i.display_name);
        if (!accounts.length) throw new Error("No chat account to flag yet.");
        if (!confirm(`Red-flag ${who}? Core hides them from every overlay and Stream Rooms. Unflag them on the Red flags page.`)) return null;
        for (const i of accounts) {
          await api("/api/admin/red-flags/flag", {
            method: "POST",
            body: JSON.stringify({
              name: i.username || i.display_name,
              display_name: i.display_name || i.username,
              platform: i.platform,
              platform_user_id: i.platform_user_id || "",
            }),
          });
        }
        return { msg: `${who} red-flagged. The Red flags page lists them.` };
      });
      $("link-user").addEventListener("keydown", (e) => {
        if (e.key === "Enter") $("link-btn").click();
      });
      $("link-btn").onclick = () => act($("link-btn"), async () => {
        const name = $("link-user").value.trim().replace(/^@/, "");
        const plat = $("link-platform").value;
        if (!name) throw new Error(`Type their name on ${plat}.`);
        const res = await api("/api/admin/users/" + id + "/link", {
          method: "POST",
          body: JSON.stringify({ platform: plat, username: name }),
        });
        loadUsers();
        refreshStats();
        return {
          redraw: true,
          msg: res && res.merged
            ? `${name} on ${plat} is now part of ${who}; their points were added.`
            : res && res.waiting_for_chat
              ? `Linked. Core hasn't seen ${name} on ${plat} yet; their first chat line there joins ${who}.`
              : `Linked ${name} on ${plat} to ${who}.`,
        };
      });
      const findToMerge = () => act($("merge-find"), async () => {
        const q = $("merge-q").value.trim();
        const box = $("merge-results");
        box.innerHTML = "";
        if (!q) throw new Error("Type part of their name.");
        const found = (await api("/api/admin/users?q=" + encodeURIComponent(q))).filter((x) => x.id !== u.id);
        if (!found.length) return { msg: `Nobody else called "${q}".` };
        for (const other of found.slice(0, 10)) {
          const b = document.createElement("button");
          b.type = "button";
          b.className = "merge-pick";
          const name = other.display_name || "someone";
          b.innerHTML = `<strong>${escapeHtml(name)}</strong> <span class="muted">${escapeHtml(other.accounts || "")} · ${pts(other.points)}</span>`;
          b.onclick = () => act(b, async () => {
            if (!confirm(`Merge ${name} (${pts(other.points)}${other.accounts ? "; " + other.accounts : ""}) into ${who} (${pts(u.points)})?\n\nTheir points, accounts and chat move to ${who}. This can't be undone.`)) return null;
            const res = await api("/api/admin/users/" + id + "/merge", {
              method: "POST",
              body: JSON.stringify({ absorb_user_id: other.id }),
            });
            loadUsers();
            refreshStats();
            const bal = res && res.balance != null ? Number(res.balance).toLocaleString() : "?";
            return { redraw: true, msg: `Merged ${name} into ${who} (now ${bal} points).` };
          });
          box.appendChild(b);
        }
        return { msg: found.length > 10 ? "Showing 10; type more of the name to narrow it down." : "" };
      });
      $("merge-find").onclick = findToMerge;
      $("merge-q").addEventListener("keydown", (e) => {
        if (e.key === "Enter") findToMerge();
      });
      $("notes-btn").onclick = () => act($("notes-btn"), async () => {
        await api("/api/admin/users/" + id + "/notes", {
          method: "POST",
          body: JSON.stringify({ notes: $("user-notes").value }),
        });
        return { msg: "Notes saved." };
      });
    } catch (e) {
      setStatus(String(e.message || e), false);
    }
  }

  /** Open a person's page (from a name in Chat history). */
  function openPerson(userId) {
    if (!userId) return;
    go("users");
    selectUser(Number(userId));
  }

  $("user-search").onclick = loadUsers;
  $("user-refresh").onclick = () => {
    loadUsers();
    refreshStats();
  };
  $("user-q").addEventListener("keydown", (e) => {
    if (e.key === "Enter") loadUsers();
  });

  // ------------------------------------------------------------------
  // Chat history page (tab chat): the saved chat log, filters, CSV export, Clear history.
  // Lines are only saved while chat_log.enabled is on (Settings → Points, permissions + chat).
  // ------------------------------------------------------------------
  /** The "chat history is off" banner and the "only red-flagged chatters are saved" note, from GET /api/admin/status. */
  async function refreshChatLogBanner() {
    const banner = $("chat-log-banner");
    if (!banner) return;
    try {
      const s = await api("/api/admin/status");
      banner.hidden = !!s.chat_log_enabled;
      if ($("chat-log-only-flagged")) $("chat-log-only-flagged").hidden = !(s.chat_log_enabled && s.chat_log_only_flagged);
    } catch {
      banner.hidden = true;
    }
  }

  // Chat history for one person: set from their page (Chat log) or cleared with ×
  function setChatPerson(person) {
    $("chat-user-id").value = person ? String(person.id) : "";
    const chip = $("chat-person");
    if (!chip) return;
    chip.hidden = !person;
    chip.innerHTML = "";
    if (!person) return;
    const label = document.createElement("span");
    label.textContent = "Only " + (person.name || "this person");
    const clear = document.createElement("button");
    clear.type = "button";
    clear.className = "link-btn";
    clear.setAttribute("aria-label", "Show everyone");
    clear.title = "Show everyone";
    clear.textContent = "×";
    clear.onclick = () => {
      setChatPerson(null);
      loadChat();
    };
    chip.append(label, clear);
  }

  /** The Chat history filters as query values (also used by Download CSV and Clear history). */
  function chatFilters() {
    const params = new URLSearchParams();
    const uid = $("chat-user-id").value.trim();
    if (uid) params.set("user_id", uid);
    const plat = $("chat-platform").value;
    if (plat) params.set("platform", plat);
    const q = $("chat-q").value.trim();
    if (q) params.set("q", q);
    if ($("chat-flagged") && $("chat-flagged").checked) params.set("flagged", "1");
    if ($("chat-flag") && $("chat-flag").value) params.set("flag", $("chat-flag").value);
    return params;
  }

  const CHAT_ROWS = 200;
  /** Chat history table: GET /api/admin/chat?<filters>&limit=200. A name opens that person's page. */
  async function loadChat() {
    try {
      const params = chatFilters();
      const filtered = [...params.keys()].length > 0;
      params.set("limit", String(CHAT_ROWS));
      const rows = await api("/api/admin/chat?" + params.toString());
      const tb = $("chat-table").querySelector("tbody");
      tb.innerHTML = "";
      if ($("chat-count")) {
        $("chat-count").textContent = !rows.length
          ? (filtered ? "No saved lines match these filters." : "No chat saved yet.")
          : rows.length >= CHAT_ROWS
            ? `Showing the newest ${CHAT_ROWS} lines. Search or filter to find older ones, or Download CSV for all of them.`
            : `${rows.length} line${rows.length === 1 ? "" : "s"}.`;
      }
      countChatClear();
      for (const r of rows) {
        const tr = document.createElement("tr");
        if (r.flagged) {
          tr.className = "rf-row";
          tr.title = "Red-flagged: hidden from the overlays and Stream Rooms";
        }
        tr.innerHTML =
          `<td>${fmtTime(r.timestamp)}</td>` +
          `<td>${r.flagged ? '<span class="rf-mark" aria-label="red-flagged">🚩</span> ' : ""}` +
          customFlagBadges(r.flags) +
          (r.user_id
            ? `<button type="button" class="link-btn chat-who" title="Open their page (points, accounts, notes)">${escapeHtml(r.display_name || r.username)}</button>`
            : escapeHtml(r.display_name || r.username)) +
          `</td>` +
          `<td>${escapeHtml(r.platform)}</td>` +
          `<td>${r.flagged ? "" : '<button type="button" class="chat-star" title="Highlight this on stream (Highlighted message overlay)">★</button>'}${escapeHtml(r.message)}</td>`;
        const who = tr.querySelector(".chat-who");
        const star = tr.querySelector(".chat-star");
        // Highlighted message (Live controls card): Core finds the line by message_id when it is
        // recent (emotes kept); older lines go as plain text
        if (star) star.onclick = () => highlightLine({
          platform: r.platform, message_id: r.message_id || "", message: r.message,
          user: { id: r.platform_user_id, username: r.username, display_name: r.display_name },
        });
        if (who) who.onclick = () => openPerson(r.user_id);
        tb.appendChild(tr);
      }
    } catch (e) {
      setStatus(String(e.message || e), false);
    }
  }

  $("chat-search").onclick = loadChat;
  if ($("chat-flagged")) $("chat-flagged").onchange = loadChat;
  if ($("chat-flag")) $("chat-flag").onchange = loadChat;

  // custom flags' names by id (Red flags page), for Chat history's badges and filter
  let cfNames = {};
  function customFlagBadges(ids) {
    return String(ids || "").split(",").filter((id) => id && cfNames[id])
      .map((id) => `<span class="cf-badge" title="On your custom flag ${escapeHtml(cfNames[id])}">🏷️ ${escapeHtml(cfNames[id])}</span> `)
      .join("");
  }
  /** The custom flag pickers: Chat history's flag filter and the Red flags page's "which flag" list. Hidden while there are none. */
  function fillFlagPickers(custom) {
    cfNames = {};
    for (const f of custom || []) cfNames[f.id] = f.name;
    const pick = $("chat-flag");
    if (pick) {
      const keep = pick.value;
      pick.innerHTML = '<option value="">No flag filter</option>' +
        (custom || []).map((f) => `<option value="${escapeHtml(f.id)}">🏷️ ${escapeHtml(f.name)}</option>`).join("");
      pick.value = cfNames[keep] ? keep : "";
      pick.hidden = !(custom || []).length;
    }
    const which = $("rf-which");
    if (which) {
      const keep = which.value;
      which.innerHTML = '<option value="red">🚩 Red flag</option>' +
        (custom || []).map((f) => `<option value="${escapeHtml(f.id)}">🏷️ ${escapeHtml(f.name)}</option>`).join("");
      which.value = cfNames[keep] ? keep : "red";
      which.hidden = !(custom || []).length;
    }
  }

  // ------------------------------------------------------------------
  // Red flags page (tab redflags): phrases + flagged chatters. Own endpoint (/api/admin/red-flags),
  // its own Save button + the page save bar. Custom flags further down share the same endpoint.
  // ------------------------------------------------------------------
  let rfLoaded = false;
  /**
   * Draw the Red flags page from a /api/admin/red-flags answer (every red flag call answers with the
   * same shape): switches, phrases, the flagged list with Messages and Unflag
   * (DELETE /api/admin/red-flags/<id>, Undo = POST /api/admin/red-flags/restore), and the custom flags.
   * Custom flags with unsaved edits are not redrawn, only their chatter lists.
   */
  function fillRedFlags(d) {
    if (!$("rf-card") || !d) return;
    fillFlagPickers(d.custom);
    if ($("cf-card") && d.custom) {
      cfReactions = d.reactions || [];
      cfPeople = d.custom_flagged || [];
      if (!(PAGE_SAVER && PAGE_SAVER.isDirty("cf"))) fillCustomFlags(d.custom);
      else drawCustomPeople();
    }
    $("rf-enabled").checked = d.enabled !== false;
    $("rf-skip-mods").checked = d.skip_mods !== false;
    $("rf-phrases").value = (d.phrases || []).join("\n");
    const list = d.flagged || [];
    $("rf-count").textContent = list.length ? `(${list.length})` : "(nobody yet)";
    const tb = $("rf-table").querySelector("tbody");
    tb.innerHTML = "";
    for (const f of list) {
      const tr = document.createElement("tr");
      const via = String(f.source || "").startsWith("flag:") ? f.source.slice(5) : "";
      const viaName = via ? (cfNames[via] || via) : "";
      const why = f.source === "manual" || (via && !f.phrase)
        ? `<span class="muted">flagged by hand${viaName ? " (custom flag " + escapeHtml(viaName) + ")" : ""}</span>`
        : `said <strong>${escapeHtml(f.phrase)}</strong>${f.source === "past" ? " (found in past chat)" : ""}${viaName ? " (custom flag " + escapeHtml(viaName) + ")" : ""}: <span class="muted">${escapeHtml(f.message)}</span>`;
      const name = f.display_name || f.username;
      tr.innerHTML =
        `<td>${escapeHtml(name)}</td>` +
        `<td>${escapeHtml(f.platform || "every")}</td>` +
        `<td class="rf-msg">${why}</td>` +
        `<td>${fmtTime(f.flagged_at)}</td>` +
        `<td class="rf-actions">` +
        `<button type="button" class="rf-show" title="Show what they wrote in the chat log below">Messages${f.messages ? " (" + f.messages + ")" : ""}</button> ` +
        `<button type="button" class="rf-unflag" title="Take them off the list: their new chat shows again">Unflag</button></td>`;
      tr.querySelector(".rf-show").onclick = () => {
        setChatPerson(null);
        $("chat-q").value = "";
        $("chat-platform").value = f.platform || "";
        $("chat-flagged").checked = true;
        go("chat");
        loadChat();
      };
      tr.querySelector(".rf-unflag").onclick = async () => {
        try {
          const d = await api(`/api/admin/red-flags/${f.id}`, { method: "DELETE" });
          fillRedFlags(d);
          $("rf-status").textContent = `${name} unflagged: their new chat shows again.`;
          // a misclick mid-stream must not let a troll back in for good
          undoToast(`${name} unflagged.`, async () => {
            try {
              fillRedFlags(await api("/api/admin/red-flags/restore", {
                method: "POST",
                body: JSON.stringify({ removed: d.removed || f }),
              }));
              $("rf-status").textContent = `${name} is red-flagged again.`;
            } catch (e) {
              $("rf-status").textContent = String(e.message || e);
            }
          });
        } catch (e) {
          $("rf-status").textContent = String(e.message || e);
        }
      };
      tb.appendChild(tr);
    }
    rfLoaded = true;
  }

  /** Red flags page: GET /api/admin/red-flags. */
  async function loadRedFlags() {
    if (!$("rf-card")) return;
    try {
      fillRedFlags(await api("/api/admin/red-flags"));
    } catch (e) {
      $("rf-status").textContent = String(e.message || e);
    }
  }

  /**
   * PUT /api/admin/red-flags with the switches and phrases. Does nothing before the page has loaded,
   * so an empty form never wipes the phrases. Re-throws so the page save bar knows it failed.
   */
  async function saveRedFlags() {
    if (!rfLoaded || !$("rf-card")) return;
    try {
      fillRedFlags(await api("/api/admin/red-flags", {
        method: "PUT",
        body: JSON.stringify({
          enabled: $("rf-enabled").checked,
          skip_mods: $("rf-skip-mods").checked,
          phrases: $("rf-phrases").value,
        }),
      }));
      $("rf-status").textContent = "Saved. New chat is checked against these phrases.";
    } catch (e) {
      $("rf-status").textContent = String(e.message || e);
      throw e;
    }
  }

  // "Check past chat": the saved phrases over the saved chat log; nobody is flagged until confirmed
  let rfPast = [];
  function fillPastChat(d) {
    rfPast = fillPastTable("rf", d, "", $("rf-skip-mods").checked);
  }

  /** The "Found in past chat" list (prefix "rf" = red flag, "cf" = a custom flag named `flagName`). */
  function fillPastTable(prefix, d, flagName, skipMods) {
    const found = d.people || [];
    const tb = $(prefix + "-past-table").querySelector("tbody");
    tb.innerHTML = "";
    const lines = Number(d.scanned || 0).toLocaleString();
    $(prefix + "-past-count").textContent = (flagName ? `for ${flagName} ` : "") + (found.length ? `(${found.length}${d.more ? "+" : ""})` : "");
    const onlyFlagged = $("chat-log-only-flagged") && !$("chat-log-only-flagged").hidden;
    $(prefix + "-past-hint").textContent = (found.length
      ? `Read ${lines} saved chat lines. Untick anyone who should not be flagged (a mod quoting a phrase, say), then press ${prefix === "rf" ? "Red-flag" : "Flag"} ticked chatters.` +
        (prefix === "rf" ? "" : " Only the list changes: alerts, answers, points, reactions and commands are for live chat.")
      : `Read ${lines} saved chat lines: nobody new said one of these phrases.`) +
      (d.more ? " The list stops here; flag these, then check again for the rest." : "") +
      (onlyFlagged ? " Chat history is saved only for red-flagged chatters, so other people's old lines are not there to check." : "") +
      (skipMods ? " Mods and the streamer are left out when Core knows them (your mod list, your channel, or seen with a mod badge since Core started)." : "");
    found.forEach((p, i) => {
      const tr = document.createElement("tr");
      const more = (p.examples || []).slice(1)
        .map((x) => `<span class="muted">${escapeHtml(x.message)}</span>`).join("");
      tr.innerHTML =
        `<td><input type="checkbox" class="${prefix}-past-pick" data-i="${i}" checked /></td>` +
        `<td>${escapeHtml(p.display_name || p.username)}</td>` +
        `<td>${escapeHtml(p.platform)}</td>` +
        `<td class="rf-msg"><strong>${escapeHtml(p.phrase)}</strong>: ${escapeHtml(p.message)}${more}</td>` +
        `<td>${p.count}</td>` +
        `<td>${fmtTime(p.timestamp)}</td>`;
      tb.appendChild(tr);
    });
    $(prefix + "-past-all").checked = true;
    $(prefix + "-past-apply").disabled = !found.length;
    $(prefix + "-past-table").hidden = !found.length;
    $(prefix + "-past-box").hidden = false;
    return found;
  }

  if ($("rf-card")) {
    $("rf-save").onclick = () => saveRedFlags().catch(() => {});
    $("rf-past").onclick = async () => {
      $("rf-past").disabled = true;
      try {
        await saveRedFlags();
        $("rf-status").textContent = "Checking past chat…";
        fillPastChat(await api("/api/admin/red-flags/check-past", { method: "POST" }));
        $("rf-status").textContent = "";
        $("rf-past-box").scrollIntoView({ behavior: "smooth", block: "nearest" });
      } catch (e) {
        $("rf-status").textContent = String(e.message || e);
      } finally {
        $("rf-past").disabled = false;
      }
    };
    $("rf-past-all").onchange = () => {
      for (const box of document.querySelectorAll(".rf-past-pick")) box.checked = $("rf-past-all").checked;
    };
    $("rf-past-close").onclick = () => {
      $("rf-past-box").hidden = true;
      rfPast = [];
    };
    $("rf-past-apply").onclick = async () => {
      const people = [...document.querySelectorAll(".rf-past-pick")]
        .filter((box) => box.checked)
        .map((box) => rfPast[Number(box.dataset.i)]);
      if (!people.length) {
        $("rf-status").textContent = "Nobody ticked.";
        return;
      }
      try {
        const d = await api("/api/admin/red-flags/apply-past", { method: "POST", body: JSON.stringify({ people }) });
        fillRedFlags(d);
        $("rf-past-box").hidden = true;
        rfPast = [];
        $("rf-status").textContent = `${d.flagged_now} red-flagged from past chat.`;
        loadChat();
      } catch (e) {
        $("rf-status").textContent = String(e.message || e);
      }
    };
    $("rf-flag").onclick = async () => {
      const name = $("rf-name").value.trim();
      if (!name) return;
      try {
        const flag = $("rf-which") ? $("rf-which").value : "red";
        fillRedFlags(await api("/api/admin/red-flags/flag", {
          method: "POST",
          body: JSON.stringify({ name, platform: $("rf-platform").value, flag }),
        }));
        $("rf-name").value = "";
        $("rf-status").textContent = flag === "red" ? `${name} red-flagged.` : `${name} flagged: ${cfNames[flag] || flag}.`;
        loadChat();
      } catch (e) {
        $("rf-status").textContent = String(e.message || e);
      }
    };
    $("rf-name").addEventListener("keydown", (e) => {
      if (e.key === "Enter") $("rf-flag").click();
    });
  }

  // ── Custom flags: your own flags, each with phrases + actions (core/chat_flags.py) ──
  let cfReactions = [];
  let cfPeople = [];
  let cfNew = 0;
  const cfOpen = new Set();

  /**
   * Inner HTML of one custom flag's box. f is a flag from "custom" in /api/admin/red-flags; each
   * control's class cf-<key> matches the key readCustomFlags() sends back.
   */
  function cfFlagHtml(f) {
    const rx = ['<option value="">(none)</option>'].concat(cfReactions.map((r) =>
      `<option value="${escapeHtml(r.id)}"${r.id === f.reaction ? " selected" : ""}>${escapeHtml(r.label)}</option>`));
    if (f.reaction && !cfReactions.some((r) => r.id === f.reaction)) {
      rx.push(`<option value="${escapeHtml(f.reaction)}" selected>${escapeHtml(f.reaction)} (not on the Reactions page)</option>`);
    }
    const ck = (key, label, title) =>
      `<label class="check" title="${escapeHtml(title)}"><input type="checkbox" class="cf-${key}"${f[key] ? " checked" : ""} /> ${label}</label>`;
    return (
      `<summary><strong class="cf-title">${escapeHtml(f.name || "New flag")}</strong> <span class="muted cf-sum"></span></summary>` +
      `<div class="cf-body">` +
      `<label>Name <input type="text" class="cf-name" maxlength="40" value="${escapeHtml(f.name || "")}" placeholder="Giveaway entry" /></label>` +
      ck("enabled", "On", "Off = this flag checks nobody (its list is kept)") +
      ck("skip_mods", "Never flag moderators or the streamer", "A moderator or you saying a phrase doesn't get this flag") +
      `<label>Phrases <span class="field-help">One per line, like red flag phrases: case doesn't matter, whole words only, <code>*</code> stands for any letters.</span>` +
      `<textarea class="cf-phrases" rows="3" spellcheck="false" placeholder="enter me&#10;giveaway*">${escapeHtml((f.phrases || []).join("\n"))}</textarea></label>` +
      `<h4>When a chatter says one</h4>` +
      ck("log", "Save their chat in Chat history", "Every line they write from now on is saved, even with Save chat history off") +
      ck("hide", "Red-flag them too", "They go on the red flag list: kept off every overlay and out of Stream Rooms") +
      `<div class="cf-row">` + ck("alert", "Show an alert", "A Chat flag alert on the alerts overlay (pick its picture and sound on the Alerts page)") +
      `<input type="text" class="cf-alert_text" maxlength="300" value="${escapeHtml(f.alert_text || "")}" placeholder="{name} said {phrase}!" title="The alert's words" /></div>` +
      `<label>Answer them <span class="field-help">A Stream Core line on the chat and replies overlays, like command answers. Empty = no answer. {name}, {phrase}, {flag}, {message} are filled in.</span>` +
      `<input type="text" class="cf-reply" maxlength="300" value="${escapeHtml(f.reply || "")}" placeholder="@{name} you're in!" /></label>` +
      `<div class="cf-row"><label>Points <input type="number" class="cf-points" step="1" value="${Number(f.points || 0)}" title="Give this many points (below 0 takes them away; 0 = none)" /></label>` +
      `<label>Play a reaction <select class="cf-reaction" title="Free for them; the reaction's cooldown still applies">${rx.join("")}</select></label></div>` +
      `<label>Run a command <span class="field-help">A chat command run as if you typed it, for example <code>!spawn zombie {user}</code>. Game commands work too. Empty = none.</span>` +
      `<input type="text" class="cf-command" maxlength="200" value="${escapeHtml(f.command || "")}" placeholder="!command {user}" /></label>` +
      ck("notify", "Tell game plugins and overlays", "Game plugins get on_flag, overlays and Stream Rooms get a chat_flag message") +
      `<div class="cf-row">` + ck("every_time", "Every time they say one", "Off = only the first time a chatter gets this flag") +
      `<label>at most every <input type="number" class="cf-cooldown_sec" min="0" max="86400" step="1" value="${Number(f.cooldown_sec ?? 30)}" /> s</label></div>` +
      `<h4>Chatters with this flag <span class="muted cf-count"></span></h4>` +
      `<table class="cf-people"><thead><tr><th>Name</th><th>Platform</th><th>Why</th><th>Times</th><th>When</th><th></th></tr></thead><tbody></tbody></table>` +
      `<div class="config-actions">` +
      `<button type="button" class="cf-past" title="Save the flags, then look through the saved chat history for chatters who already said one of this flag's phrases. Nobody is flagged until you say so.">Check past chat</button>` +
      `<button type="button" class="danger cf-del" title="Delete this flag and its list (Save to make it stick)">Delete flag</button>` +
      `</div></div>`
    );
  }

  /** The one-line summary beside a flag's name: phrase count, what it does, how many chatters have it. */
  function cfSummary(box) {
    const name = box.querySelector(".cf-name").value.trim() || "New flag";
    box.querySelector(".cf-title").textContent = name;
    const n = box.querySelector(".cf-phrases").value.split("\n").filter((x) => x.trim()).length;
    const does = [];
    if (box.querySelector(".cf-log").checked) does.push("saves chat");
    if (box.querySelector(".cf-hide").checked) does.push("red-flags");
    if (box.querySelector(".cf-alert").checked) does.push("alert");
    if (box.querySelector(".cf-reply").value.trim()) does.push("answer");
    if (Number(box.querySelector(".cf-points").value || 0)) does.push("points");
    if (box.querySelector(".cf-reaction").value) does.push("reaction");
    if (box.querySelector(".cf-command").value.trim()) does.push("command");
    const people = cfPeople.filter((p) => p.flag === box.dataset.id).length;
    box.querySelector(".cf-sum").textContent =
      `${box.querySelector(".cf-enabled").checked ? "" : "(off) "}${n} phrase${n === 1 ? "" : "s"}` +
      (does.length ? " · " + does.join(", ") : "") + (people ? ` · ${people} chatter${people === 1 ? "" : "s"}` : "");
  }

  /** Add one flag's box to the list. Delete only removes the box; the flag is gone from Core on Save. */
  function cfAddBox(f, open) {
    const box = document.createElement("details");
    box.className = "cf-flag";
    box.dataset.id = f.id || "";
    box.innerHTML = cfFlagHtml(f);
    box.open = !!open;
    box.addEventListener("toggle", () => {
      if (box.dataset.id) box.open ? cfOpen.add(box.dataset.id) : cfOpen.delete(box.dataset.id);
    });
    box.addEventListener("input", () => cfSummary(box));
    box.addEventListener("change", () => cfSummary(box));
    box.querySelector(".cf-del").onclick = () => {
      const people = cfPeople.filter((p) => p.flag === box.dataset.id).length;
      const name = box.querySelector(".cf-name").value.trim() || "this flag";
      if (people && !confirm(`Delete ${name}? Its list of ${people} chatter${people === 1 ? "" : "s"} goes too once you save. Red flags it gave stay.`)) return;
      box.remove();
      $("cf-empty").hidden = !!$("cf-list").children.length;
    };
    box.querySelector(".cf-past").onclick = () => cfCheckPast(box);
    $("cf-list").appendChild(box);
    $("cf-empty").hidden = true;
    cfSummary(box);
    return box;
  }

  /** Redraw every custom flag box (the ones that were open stay open, by id). */
  function fillCustomFlags(custom) {
    if (!$("cf-list")) return;
    $("cf-list").innerHTML = "";
    for (const f of custom || []) cfAddBox(f, cfOpen.has(f.id));
    $("cf-empty").hidden = !!(custom || []).length;
    drawCustomPeople();
  }

  /**
   * Each flag's chatter table from cfPeople. Unflag = DELETE /api/admin/red-flags/custom/<id>,
   * Undo = POST /api/admin/red-flags/custom/restore.
   */
  function drawCustomPeople() {
    for (const box of document.querySelectorAll("#cf-list .cf-flag")) {
      const id = box.dataset.id;
      const list = id ? cfPeople.filter((p) => p.flag === id) : [];
      box.querySelector(".cf-count").textContent = id ? (list.length ? `(${list.length})` : "(nobody yet)") : "(save first)";
      box.querySelector(".cf-past").disabled = false;
      const tb = box.querySelector(".cf-people tbody");
      tb.innerHTML = "";
      for (const p of list) {
        const name = p.display_name || p.username;
        const why = p.source === "manual"
          ? '<span class="muted">flagged by hand</span>'
          : `said <strong>${escapeHtml(p.phrase)}</strong>${p.source === "past" ? " (found in past chat)" : ""}: <span class="muted">${escapeHtml(p.message)}</span>`;
        const tr = document.createElement("tr");
        tr.innerHTML =
          `<td>${escapeHtml(name)}</td>` +
          `<td>${escapeHtml(p.platform || "every")}</td>` +
          `<td class="rf-msg">${why}</td>` +
          `<td>${Number(p.hits || 1)}</td>` +
          `<td>${fmtTime(p.flagged_at)}</td>` +
          `<td class="rf-actions">` +
          `<button type="button" class="cf-show" title="Show what they wrote in Chat history">Messages${p.messages ? " (" + p.messages + ")" : ""}</button> ` +
          `<button type="button" class="cf-unflag" title="Take them off this flag's list">Unflag</button></td>`;
        tr.querySelector(".cf-show").onclick = () => {
          setChatPerson(null);
          $("chat-q").value = "";
          $("chat-platform").value = p.platform || "";
          $("chat-flagged").checked = false;
          if ($("chat-flag")) $("chat-flag").value = id;
          go("chat");
          loadChat();
        };
        tr.querySelector(".cf-unflag").onclick = async () => {
          try {
            const d = await api(`/api/admin/red-flags/custom/${p.id}`, { method: "DELETE" });
            fillRedFlags(d);
            $("cf-status").textContent = `${name} is off ${cfNames[id] || id}.`;
            undoToast(`${name} unflagged.`, async () => {
              try {
                fillRedFlags(await api("/api/admin/red-flags/custom/restore", {
                  method: "POST", body: JSON.stringify({ removed: d.removed || p }),
                }));
                $("cf-status").textContent = `${name} is back on ${cfNames[id] || id}.`;
              } catch (e) {
                $("cf-status").textContent = String(e.message || e);
              }
            });
          } catch (e) {
            $("cf-status").textContent = String(e.message || e);
          }
        };
        tb.appendChild(tr);
      }
      box.querySelector(".cf-people").hidden = !list.length;
      cfSummary(box);
    }
  }

  /** The flag boxes back to the list sent as {custom}. Same order as the boxes: saveCustomFlags() relies on it. */
  function readCustomFlags() {
    return [...document.querySelectorAll("#cf-list .cf-flag")].map((box) => {
      const v = (cls) => box.querySelector(".cf-" + cls);
      return {
        id: box.dataset.id || "",
        name: v("name").value.trim(),
        enabled: v("enabled").checked,
        skip_mods: v("skip_mods").checked,
        phrases: v("phrases").value.split("\n"),
        log: v("log").checked,
        hide: v("hide").checked,
        alert: v("alert").checked,
        alert_text: v("alert_text").value,
        reply: v("reply").value,
        points: Number(v("points").value || 0),
        reaction: v("reaction").value,
        command: v("command").value,
        notify: v("notify").checked,
        every_time: v("every_time").checked,
        cooldown_sec: Number(v("cooldown_sec").value || 0),
      };
    });
  }

  /**
   * PUT /api/admin/red-flags {custom}. Throws Error("unnamed flag") when a flag has no name.
   * Returns Core's answer, where new flags now have their ids.
   */
  async function saveCustomFlags() {
    if (!rfLoaded || !$("cf-card")) return;
    const custom = readCustomFlags();
    const unnamed = custom.findIndex((f) => !f.name);
    if (unnamed >= 0) {
      $("cf-status").textContent = "Give every flag a name first.";
      const box = document.querySelectorAll("#cf-list .cf-flag")[unnamed];
      box.open = true;
      box.querySelector(".cf-name").focus();
      throw new Error("unnamed flag");
    }
    try {
      const d = await api("/api/admin/red-flags", { method: "PUT", body: JSON.stringify({ custom }) });
      if (PAGE_SAVER) PAGE_SAVER.sections.forEach((s) => { if (s.key === "cf") s.dirty = false; });
      // new flags got their ids: keep the ones that were open, open
      [...document.querySelectorAll("#cf-list .cf-flag")].forEach((box, i) => {
        if (box.open && d.custom && d.custom[i]) cfOpen.add(d.custom[i].id);
      });
      fillRedFlags(d);
      fillCustomFlags(d.custom);
      $("cf-status").textContent = "Saved. New chat is checked against these flags.";
      return d;
    } catch (e) {
      $("cf-status").textContent = String(e.message || e);
      throw e;
    }
  }

  // Check past chat for one custom flag (same list + tick boxes as the red flag's)
  let cfPast = [];
  let cfPastFlag = "";
  /** Saves first (a new flag needs its id), then POST /api/admin/red-flags/check-past {flag}. */
  async function cfCheckPast(box) {
    const btn = box.querySelector(".cf-past");
    btn.disabled = true;
    try {
      const idx = [...document.querySelectorAll("#cf-list .cf-flag")].indexOf(box);
      const d = await saveCustomFlags();
      const flag = d && d.custom && d.custom[idx];
      if (!flag) return;
      $("cf-status").textContent = `Checking past chat for ${flag.name}…`;
      const res = await api("/api/admin/red-flags/check-past", { method: "POST", body: JSON.stringify({ flag: flag.id }) });
      cfPastFlag = flag.id;
      cfPast = fillPastTable("cf", res, flag.name, flag.skip_mods);
      $("cf-status").textContent = "";
      $("cf-past-box").scrollIntoView({ behavior: "smooth", block: "nearest" });
    } catch (e) {
      if (String(e.message) !== "unnamed flag") $("cf-status").textContent = String(e.message || e);
    } finally {
      btn.disabled = false;
    }
  }

  if ($("cf-card")) {
    $("cf-add").onclick = () => {
      cfNew += 1;
      const box = cfAddBox({ name: "", enabled: true, skip_mods: true, log: true, notify: true,
        alert_text: "{name} said {phrase}!", cooldown_sec: 30 }, true);
      drawCustomPeople();
      box.querySelector(".cf-name").focus();
    };
    $("cf-save").onclick = () => saveCustomFlags().catch(() => {});
    $("cf-past-all").onchange = () => {
      for (const b of document.querySelectorAll(".cf-past-pick")) b.checked = $("cf-past-all").checked;
    };
    $("cf-past-close").onclick = () => {
      $("cf-past-box").hidden = true;
      cfPast = [];
    };
    $("cf-past-apply").onclick = async () => {
      const people = [...document.querySelectorAll(".cf-past-pick")]
        .filter((b) => b.checked).map((b) => cfPast[Number(b.dataset.i)]);
      if (!people.length) {
        $("cf-status").textContent = "Nobody ticked.";
        return;
      }
      try {
        const d = await api("/api/admin/red-flags/apply-past", {
          method: "POST", body: JSON.stringify({ people, flag: cfPastFlag }),
        });
        fillRedFlags(d);
        $("cf-past-box").hidden = true;
        cfPast = [];
        $("cf-status").textContent = `${d.flagged_now} flagged from past chat: ${cfNames[cfPastFlag] || cfPastFlag}.`;
      } catch (e) {
        $("cf-status").textContent = String(e.message || e);
      }
    };
  }
  $("chat-export").onclick = () => downloadCsv(chatFilters(), $("chat-export-msg"));

  // Clear history…: delete saved lines (all, or what the filters show; older than N days)
  function chatClearParams() {
    const filtered = document.querySelector('input[name="chat-clear-scope"]:checked')?.value === "filtered";
    const days = Math.max(0, num($("chat-clear-days").value, 0));
    const keep = $("chat-clear-keep-flagged").checked;
    const f = filtered ? chatFilters() : new URLSearchParams();
    return { filtered, days, keep, f };
  }

  /** Body for POST /api/admin/chat/clear. dryRun true only counts the lines that would go. */
  function chatClearBody(dryRun) {
    const { filtered, days, keep, f } = chatClearParams();
    return {
      filtered,
      older_than_days: days,
      keep_flagged: keep,
      user_id: f.get("user_id") ? Number(f.get("user_id")) : null,
      platform: f.get("platform") || "",
      q: f.get("q") || "",
      flagged: f.get("flagged") === "1",
      flag: f.get("flag") || "",
      dry_run: dryRun,
    };
  }

  /** The filters above in words, for "Only lines matching the filters above". */
  function chatFiltersInWords() {
    const f = chatFilters();
    const bits = [];
    const person = $("chat-person");
    if (f.get("user_id")) bits.push((person?.querySelector("span")?.textContent || "").replace(/^Only /, "") || "one person");
    if (f.get("platform")) bits.push(f.get("platform"));
    if (f.get("q")) bits.push(`text "${f.get("q")}"`);
    if (f.get("flagged")) bits.push("🚩 only");
    if (f.get("flag")) bits.push("flag: " + ($("chat-flag").selectedOptions[0]?.textContent || f.get("flag")));
    return bits.length ? "(" + bits.join(", ") + ")" : "(no filters set, so every line)";
  }

  let chatClearSeq = 0;
  /**
   * Live count of what Clear history would delete (a dry run), redone as the choices change.
   * chatClearSeq drops an answer when a newer count has started.
   */
  async function countChatClear() {
    const panel = $("chat-clear");
    if (!panel || panel.hidden) return;
    $("chat-clear-filters").textContent = chatFiltersInWords();
    const out = $("chat-clear-count");
    const go = $("chat-clear-go");
    const seq = ++chatClearSeq;
    out.textContent = "Counting…";
    try {
      const res = await api("/api/admin/chat/clear", { method: "POST", body: JSON.stringify(chatClearBody(true)) });
      if (seq !== chatClearSeq) return;
      const n = res.count || 0;
      const { filtered, keep, f } = chatClearParams();
      out.textContent = n
        ? `${n.toLocaleString()} saved line${n === 1 ? "" : "s"} would be deleted.`
        : (filtered && keep && f.get("flagged")
          ? "Nothing to delete: 🚩 only shows red-flagged chatters' lines, and they are kept. Untick Keep red-flagged chatters' lines to clear them."
          : "Nothing to delete with these choices.");
      go.disabled = !n;
      go.dataset.count = String(n);
      go.textContent = n ? `Delete ${n.toLocaleString()} line${n === 1 ? "" : "s"}` : "Delete";
    } catch (e) {
      if (seq !== chatClearSeq) return;
      out.textContent = readableActionError(e);
      go.disabled = true;
    }
  }

  if ($("chat-clear-open")) {
    const panel = $("chat-clear");
    const openBtn = $("chat-clear-open");
    const show = (on) => {
      panel.hidden = !on;
      openBtn.setAttribute("aria-expanded", on ? "true" : "false");
      $("chat-clear-msg").textContent = "";
      if (on) countChatClear();
    };
    openBtn.onclick = () => show(panel.hidden);
    $("chat-clear-cancel").onclick = () => show(false);
    for (const el of panel.querySelectorAll('input[name="chat-clear-scope"], #chat-clear-keep-flagged')) {
      el.onchange = countChatClear;
    }
    $("chat-clear-days").oninput = countChatClear;
    $("chat-clear-csv").onclick = () => {
      const { days, keep, f } = chatClearParams();
      if (days) f.set("older_than_days", String(days));
      if (keep) f.set("keep_flagged", "1");
      downloadCsv(f, $("chat-clear-msg"));
    };
    $("chat-clear-go").onclick = async () => {
      const n = Number($("chat-clear-go").dataset.count || 0);
      if (!n) return;
      if (!confirm(`Delete ${n.toLocaleString()} saved chat line${n === 1 ? "" : "s"}? This can't be undone. Download CSV first if you want a copy.`)) return;
      const msg = $("chat-clear-msg");
      msg.classList.remove("bad");
      msg.textContent = "Deleting…";
      try {
        const res = await api("/api/admin/chat/clear", { method: "POST", body: JSON.stringify(chatClearBody(false)) });
        msg.textContent = `Deleted ${(res.deleted || 0).toLocaleString()} line${res.deleted === 1 ? "" : "s"}.`;
        await loadChat();
      } catch (e) {
        msg.textContent = "Delete failed: " + readableActionError(e);
        msg.classList.add("bad");
      }
    };
  }

  /** The chat log as CSV: the Chat history filters, or user_id alone from a person's page. */
  async function downloadCsv(params, msg) {
    const userId = params.get("user_id");
    const url = "/api/admin/chat/export?" + params.toString();
    const say = (text, ok = true) => {
      if (!msg) return;
      msg.textContent = text;
      msg.classList.toggle("bad", !ok);
    };
    say("Preparing the file…");
    try {
      await downloadFile(url, userId ? `chat_user_${userId}.csv` : "chat_all.csv");
      say("Downloaded.");
    } catch (e) {
      say("Download failed: " + readableActionError(e), false);
    }
  }

  /** GET a file from Core and save it; errors come back in plain words (like api()). */
  async function downloadFile(url, fallbackName) {
    const res = await fetch(url, { headers: { "X-Admin-Token": token() } });
    if (!res.ok) {
      if (res.status === 401) needToken();
      throw new Error(readableError(await res.text(), res.status, res.statusText));
    }
    const blob = await res.blob();
    const cd = res.headers.get("content-disposition") || "";
    const m = cd.match(/filename="?([^";]+)"?/);
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = m ? m[1] : fallbackName;
    document.body.appendChild(a);
    a.click();
    setTimeout(() => {
      URL.revokeObjectURL(a.href);
      a.remove();
    }, 1000);
  }

  // ------------------------------------------------------------------
  // Plugins (plugins/<id>/plugin.json): Settings cards drawn from each manifest's "settings".
  // Card fields save with config.yaml. A "market" block is shown and saved on the Gamer Stonks
  // plugin's own page (PUT /api/admin/plugins/<id>/settings).
  // ------------------------------------------------------------------
  let pluginsInfo = [];

  /** GET /api/admin/plugins: installed plugins (manifest settings, pages, links, running, error). Kept in pluginsInfo; [] on error. */
  async function loadPlugins() {
    try {
      const data = await api("/api/admin/plugins");
      pluginsInfo = data.plugins || [];
      if ($("plugin-folder") && data.folder) $("plugin-folder").textContent = data.folder;
    } catch (e) {
      pluginsInfo = [];
    }
    return pluginsInfo;
  }

  /** Dotted-key read / write ("a.b.c") for plugin settings, like getPath / setPath above. */
  function pathGet(obj, key) {
    return String(key).split(".").reduce((cur, part) => (cur && typeof cur === "object" ? cur[part] : undefined), obj);
  }

  function pathSet(obj, key, value) {
    const parts = String(key).split(".");
    let cur = obj;
    parts.slice(0, -1).forEach((part) => {
      if (!cur[part] || typeof cur[part] !== "object") cur[part] = {};
      cur = cur[part];
    });
    cur[parts[parts.length - 1]] = value;
  }

  /** Text safe for an element id: anything but letters, digits and _ becomes "-". */
  function slug(text) {
    return String(text).replace(/[^a-z0-9_]+/gi, "-");
  }

  /** One manifest field as a form control (prefix "cfg": Settings card). */
  function pluginFieldHtml(prefix, pid, f, value) {
    const type = f.type || "text";
    const id = `${prefix}-plg-${slug(pid)}-${slug(f.key)}`;
    const attrs = `id="${id}" class="plg-field" data-key="${escapeHtml(f.key)}" data-type="${escapeHtml(type)}"` +
      (f.upper ? ' data-upper="1"' : "");
    const label = escapeHtml(f.label || f.key);
    const help = f.help ? ` <span class="field-help">${escapeHtml(f.help)}</span>` : "";
    // a saved secret never comes back from GET /config (core/config_secrets.py): say it is saved;
    // leaving the box empty keeps it
    const savedSecret = type === "password" && prefix === "cfg" && lastSecretsSet.includes(`${pid}.${f.key}`);
    const ph = savedSecret ? ` placeholder="${escapeHtml(SAVED_SECRET_HINT)}"`
      : f.placeholder != null ? ` placeholder="${escapeHtml(String(f.placeholder))}"` : "";
    if (type === "checkbox") {
      return `<label class="check"><input type="checkbox" ${attrs} ${value ? "checked" : ""} /> ${label}${help}</label>`;
    }
    if (type === "map") {
      const text = Object.entries(value || {}).map(([k, v]) => k + ":" + v).join("\n");
      return `<label>${label}${help}<textarea ${attrs} rows="6"${ph}>${escapeHtml(text)}</textarea></label>`;
    }
    if (type === "lines") {
      return `<label>${label}${help}<textarea ${attrs} rows="4"${ph}>${escapeHtml((value || []).join("\n"))}</textarea></label>`;
    }
    if (type === "select") {
      const opts = (f.options || []).map((o) =>
        `<option value="${escapeHtml(String(o))}" ${String(o) === String(value ?? "") ? "selected" : ""}>${escapeHtml(String(o))}</option>`).join("");
      return `<label>${label}${help}<select ${attrs}>${opts}</select></label>`;
    }
    let shown = value ?? "";
    if (type === "list") shown = Array.isArray(value) ? value.join(", ") : String(value ?? "");
    const inputType = type === "number" ? "number" : type === "password" ? "password" : "text";
    const extra = (type === "number" ? ["min", "max", "step"].filter((k) => f[k] != null).map((k) => ` ${k}="${escapeHtml(String(f[k]))}"`).join("") : "") +
      (type === "password" ? ' autocomplete="off"' : "");
    return `<label>${label}${help}<input type="${inputType}" ${attrs} value="${escapeHtml(String(shown))}"${ph}${extra} /></label>`;
  }

  /** A form control back to a config value (Settings cards). */
  function readPluginField(el, prev) {
    const type = el.dataset.type || "text";
    const upper = (t) => (el.dataset.upper ? t.toUpperCase() : t);
    if (type === "checkbox") return el.checked;
    if (type === "number") {
      if (String(el.value).trim() === "") return prev;
      const n = Number(el.value);
      return Number.isFinite(n) ? n : prev;
    }
    if (type === "list") return el.value.split(/[,\n]/).map((x) => upper(x.trim())).filter(Boolean);
    if (type === "lines") return el.value.split(/\n/).map((x) => upper(x.trim())).filter(Boolean);
    if (type === "map") {
      const out = {};
      el.value.split(/[\n,]/).forEach((line) => {
        line = line.trim();
        const sep = line.includes("=") ? "=" : ":";
        const at = line.lastIndexOf(sep);
        if (at <= 0) return;
        const v = Number(line.slice(at + 1).trim());
        if (Number.isFinite(v)) out[line.slice(0, at).trim()] = v;
      });
      return out;
    }
    return type === "password" ? el.value : upper(el.value.trim());
  }

  /** A plugin manifest's "links" as a "Needs: ..." line. */
  function pluginLinks(p) {
    const links = (p.links || []).filter((l) => l && l.url);
    if (!links.length) return "";
    return `<p class="hint">Needs: ${links.map((l) =>
      `<a href="${escapeHtml(l.url)}" target="_blank" rel="noopener">${escapeHtml(l.name || l.url)}</a>`).join(" · ")}</p>`;
  }

  /**
   * Settings → Plugins: one card per installed plugin, with an Enabled box plus its manifest settings
   * (values from cfg[<plugin id>]). Features first, then games. collectPluginSections() reads them
   * back for the config.yaml save.
   */
  function renderPluginCards(cfg) {
    const host = $("plugin-cards");
    if (!host) return;
    if (!pluginsInfo.length) {
      host.innerHTML = `<p class="integ-empty">No plugins installed. Stream Core works without them.
        To add Minecraft, Factorio, Granvir or OpenTTD, get them from
        <a href="https://github.com/sensokasucks/flavr-game-plugins" target="_blank" rel="noopener">flavr-game-plugins</a>: copy the game's folder into
        <code>fridge-stream-core\\plugins\\</code> and restart Core.</p>`;
      return;
    }
    const card = (p) => {
      const section = (cfg || {})[p.id] || {};
      const state = p.error
        ? pill(false, "error")
        : p.running ? pill(true, "running") : pill(false, section.enabled ? "restart to start" : "off");
      const err = p.error ? `<p class="hint" style="color:var(--danger)">${escapeHtml(p.error)}</p>` : "";
      if (p.error && !(p.settings || []).length) {
        return `<fieldset class="cfg-card plugin-card" data-plugin="${escapeHtml(p.id)}"><legend>${escapeHtml(p.name)} ${state}</legend>${err}</fieldset>`;
      }
      // Fields marked "page": true are edited on the plugin's own page (it saves them with
      // PUT /api/admin/plugins/<id>/settings); the card keeps the rest and points there.
      const onPage = (p.settings || []).filter((f) => f.page);
      const fields = [{ key: "enabled", label: "Enabled (opt-in)", type: "checkbox" }]
        .concat((p.settings || []).filter((f) => !f.page));
      return `<fieldset class="cfg-card plugin-card" data-plugin="${escapeHtml(p.id)}">
        <legend>${escapeHtml(p.name)} ${state}</legend>
        ${p.description ? `<p class="hint">${escapeHtml(p.description)}</p>` : ""}
        ${err}
        ${fields.map((f) => pluginFieldHtml("cfg", p.id, f, pathGet(section, f.key))).join("")}
        ${onPage.length ? `<p class="hint">More settings (${onPage.length}) are on its own page${(p.pages || []).length ? `: <strong>${escapeHtml(p.pages[0].title)}</strong>` : ""}.</p>` : ""}
        ${p.market && p.id !== "stonks" ? `<p class="hint">Stock / vault rates live on the <strong>Gamer Stonks</strong> page (the Gamer Stonks plugin).</p>` : ""}
        ${(p.pages || []).length && p.running ? `<p class="hint">Its own page${p.pages.length > 1 ? "s" : ""} in the menu: ${p.pages.map((pg) => `<strong>${escapeHtml(pg.title)}</strong>`).join(", ")}.</p>` : ""}
        ${pluginLinks(p)}
      </fieldset>`;
    };
    // Features (a market, ...) first, then games; headings only when both kinds are installed
    const features = pluginsInfo.filter((p) => p.category === "feature");
    const games = pluginsInfo.filter((p) => p.category !== "feature");
    if (!features.length || !games.length) {
      host.innerHTML = pluginsInfo.map(card).join("");
      return;
    }
    host.innerHTML = `<h3 class="plugin-group-heading">Features</h3>${features.map(card).join("")}` +
      `<h3 class="plugin-group-heading">Games</h3>${games.map(card).join("")}`;
  }

  // ------------------------------------------------------------------
  // Plugin pages (plugin.json "pages"): a menu entry + a page showing the plugin's own HTML
  // (/plugin-pages/<id>/...) in a frame. Only for running plugins. The frame uses
  // /admin/plugin-page.js to call the API with this browser's admin token.
  // ------------------------------------------------------------------
  /**
   * A menu entry and a framed page (tab id plg-<plugin>-<page>) for each page of each running plugin,
   * under the sidebar heading named by the page's "nav". Runs at start and after a token is saved.
   * These pages did not exist when the address was first read, so this opens one if the address
   * (bootHash) or the last visit (bootLastTab) pointed at it.
   */
  // Old plugin.json "nav" group names -> the group that took their place (index.html data-heading)
  const NAV_GROUP_ALIASES = { Overlays: "Stream look", People: "On stream", Settings: "Core" };

  async function addPluginPages() {
    if (!token()) return;
    let list = [];
    try {
      list = await loadPlugins();
    } catch (_) {
      return;
    }
    const main = document.querySelector(".admin-main");
    let added = 0;
    let cardsAdded = 0;
    list.filter((p) => p.running).forEach((p) => {
      (p.pages || []).forEach((pg) => {
        const tabId = "plg-" + slug(p.id) + "-" + slug(pg.id);
        if ($("tab-" + tabId)) return;
        // plugin.json "nav" names a menu group (data-heading in index.html). Old names from before
        // the Live / Setup menu still land somewhere sensible; anything else goes under Live › Games.
        const want = NAV_GROUP_ALIASES[pg.nav] || pg.nav;
        const group = Array.from(document.querySelectorAll(".admin-nav .nav-group[data-heading]"))
          .find((g) => g.dataset.heading === want && (want !== "Games" || g.dataset.mode === "live"))
          || $("nav-games-live");
        const btn = document.createElement("button");
        btn.className = "tab";
        btn.dataset.tab = tabId;
        btn.dataset.keywords = (pg.keywords || "") + " plugin " + p.name;
        btn.textContent = pg.title;
        btn.onclick = () => {
          go(tabId);
          setNavOpen(false);
        };
        group.appendChild(btn);
        const panel = document.createElement("section");
        panel.id = "tab-" + tabId;
        panel.className = "panel plugin-page-panel";
        panel.innerHTML = `<div class="page-head"><h2 class="page-title"></h2></div>
          <iframe class="plugin-page-frame" title="${escapeHtml(pg.title)}" src="${escapeHtml(pg.url)}"></iframe>`;
        main.appendChild(panel);
        added += 1;
      });
      // plugin.json "live_cards": a card on the Live controls page showing the plugin's own small page.
      // It starts hidden and appears only when that page says so (StreamCore.showCard(true) in
      // plugin-page.js -> "plugin-card-show" below), e.g. only while VTube Studio is connected, so the
      // Live page never shows a card for something that's off. Id live-plg-<plugin>-<card> lets
      // Arrange (live-extras.js) keep its place; new cards go before Stream events.
      (p.live_cards || []).forEach((c) => {
        const cardId = "live-plg-" + slug(p.id) + "-" + slug(c.id);
        const liveGrid = document.querySelector("#tab-live > .live-grid");
        if (!liveGrid || $(cardId)) return;
        const card = document.createElement("section");
        card.className = "live-card plugin-live-card";
        card.id = cardId;
        card.hidden = true;
        card.innerHTML = `<div class="live-card-head"><h3>${escapeHtml(c.title)}</h3></div>
          <iframe class="plugin-card-frame" title="${escapeHtml(c.title)}" src="${escapeHtml(c.url)}"></iframe>`;
        liveGrid.insertBefore(card, $("live-feed-card") && $("live-feed-card").parentElement === liveGrid ? $("live-feed-card") : null);
        cardsAdded += 1;
      });
    });
    // put new Live cards where the saved Arrange layout wants them
    if (cardsAdded && window.LiveExtras && window.LiveExtras.applyLayout) {
      try { window.LiveExtras.applyLayout(); } catch (_) { /* layout is optional */ }
    }
    if (!added) return;
    try { buildSearchIndex(); } catch (_) { /* search index is optional */ }
    const want = movedTab(decodeURIComponent((bootHash || "").replace(/^#/, "")).split("/")[0]);
    if (want.startsWith("plg-") && $("tab-" + want)) activateTab(want);
    else if (!bootHash && movedTab(bootLastTab).startsWith("plg-") && $("tab-" + movedTab(bootLastTab))) activateTab(movedTab(bootLastTab));
  }

  // Messages from plugin page frames (plugin-page.js): the page's height, "open another
  // dashboard page", and (Live page cards only) "show / hide my card". Only from this origin and
  // from one of our own frames.
  window.addEventListener("message", (ev) => {
    if (ev.origin !== location.origin || !ev.data || typeof ev.data !== "object") return;
    const frame = Array.from(document.querySelectorAll(".plugin-page-frame, .plugin-card-frame")).find((f) => f.contentWindow === ev.source);
    if (!frame) return;
    if (ev.data.type === "plugin-card-show") {
      const card = frame.closest(".plugin-live-card");
      if (card) card.hidden = !ev.data.show;
    } else if (ev.data.type === "plugin-page-height") {
      const h = Number(ev.data.height);
      if (Number.isFinite(h) && h > 0) frame.style.height = Math.min(h + 4, 20000) + "px";
    } else if (ev.data.type === "plugin-page-go" && $("tab-" + String(ev.data.tab || ""))) {
      go(String(ev.data.tab), ev.data.sub ? String(ev.data.sub) : undefined);
    }
  });

  /** {plugin id: section} for the config.yaml save (sections merged over the loaded ones). */
  function collectPluginSections() {
    const out = {};
    document.querySelectorAll("#plugin-cards .plugin-card[data-plugin]").forEach((card) => {
      const pid = card.dataset.plugin;
      const fields = card.querySelectorAll(".plg-field");
      if (!fields.length) return;
      const section = JSON.parse(JSON.stringify(((lastLoadedConfig || {})[pid]) || {}));
      fields.forEach((el) => pathSet(section, el.dataset.key, readPluginField(el, pathGet(section, el.dataset.key))));
      out[pid] = section;
    });
    return out;
  }

  // ------------------------------------------------------------------
  // Config form: the Settings pages (tab config) backed by config.yaml.
  // GET /api/admin/config fills the form; Save sends the WHOLE config back with PUT. Core writes what
  // it gets (plus defaults), only keeping blocks other pages own (reactions, chat games, red flags,
  // avatars, credits on/off, plugin market fields), so the form starts from the loaded config.
  // ------------------------------------------------------------------

  let lastDefaults = null;
  let lastLoadedConfig = null;
  // Dotted paths of the secrets config.yaml holds (GET /config "secrets_set"). Their values never
  // reach this page (core/config_secrets.py); an empty box on Save keeps them.
  let lastSecretsSet = [];
  const SAVED_SECRET_HINT = "Saved (hidden). Type a new one to replace it.";
  // The Settings form's secret boxes: input id -> config path. Each has a "<id>-clear-row" tick box
  // ("<id>-clear") in index.html that removes the saved one on Save (PUT body clear_secrets).
  const SECRET_BOXES = {
    "cfg-kick-client-secret": "kick.client_secret",
    "cfg-tw-client-secret": "twitch.client_secret",
    "cfg-yt-apikey": "youtube.api_key",
    "cfg-yt-client-secret": "youtube.client_secret",
  };

  /** Show which secret boxes hold a saved value (placeholder + the Remove tick box), from lastSecretsSet. */
  function markSavedSecrets() {
    for (const [id, path] of Object.entries(SECRET_BOXES)) {
      const box = $(id);
      if (!box) continue;
      if (box.dataset.ph === undefined) box.dataset.ph = box.getAttribute("placeholder") || "";
      const saved = lastSecretsSet.includes(path);
      box.placeholder = saved ? SAVED_SECRET_HINT : box.dataset.ph;
      const row = $(id + "-clear-row");
      if (row) row.hidden = !saved;
      if ($(id + "-clear")) $(id + "-clear").checked = false;
    }
  }

  /** The ticked "Remove the saved one" boxes, as config paths for PUT /config clear_secrets. */
  function secretsToClear() {
    return Object.entries(SECRET_BOXES)
      .filter(([id]) => $(id + "-clear") && $(id + "-clear").checked)
      .map(([, path]) => path);
  }
  let commandsState = {}; // name -> def
  let selectedCmd = null;
  let groupsState = []; // catalog rows from API
  let groupConflicts = [];

  /** Textarea with one entry per line <-> list. */
  function linesToList(text) {
    return String(text || "")
      .split(/\r?\n/)
      .map((s) => s.trim())
      .filter(Boolean);
  }

  function listToLines(arr) {
    return (arr || []).join("\n");
  }

  /**
   * Put a config (and the defaults from /api/admin/config) into the Settings form. The value after ??
   * is what shows when the key is missing. Field ids are in index.html; collectConfigFromForm()
   * reads the same ids back, so keep the two in step.
   */
  function fillConfigForm(cfg, defaults) {
    lastDefaults = defaults || lastDefaults;
    lastLoadedConfig = cfg || lastLoadedConfig;
    const c = cfg.core || {};
    const k = cfg.kick || {};
    const tw = cfg.twitch || {};
    const p = cfg.permissions || {};
    const pts = cfg.points || {};
    const yt = cfg.youtube || {};
    const met = cfg.metrics || {};
    const ov = cfg.overlay || {};

    $("cfg-core-host").value = c.host ?? "";
    $("cfg-core-port").value = c.port ?? 3850;
    $("cfg-core-prefix").value = c.command_prefix ?? "!";
    $("cfg-core-log").value = (c.log_level || "INFO").toUpperCase();
    $("cfg-core-logfiles").checked = c.log_files !== false;

    $("cfg-kick-enabled").checked = !!k.enabled;
    $("cfg-kick-slug").value = k.channel_slug ?? "";
    $("cfg-kick-poll").value = k.poll_viewer_interval_sec ?? 15;
    $("cfg-kick-avatars").checked = k.avatars !== false;
    $("cfg-kick-chatroom").value =
      k.chatroom_id != null && k.chatroom_id !== "" ? String(k.chatroom_id) : "";
    $("cfg-kick-client-id").value = k.client_id ?? "";
    $("cfg-kick-client-secret").value = k.client_secret ?? "";
    loadKickAuth();

    $("cfg-tw-enabled").checked = !!tw.enabled;
    $("cfg-tw-channel").value = tw.channel ?? "";
    $("cfg-tw-3p").checked = tw.third_party_emotes !== false;
    $("cfg-tw-avatars").checked = tw.avatars !== false;
    $("cfg-tw-paid").checked = tw.paid_events !== false;
    $("cfg-tw-client-id").value = tw.client_id ?? "";
    $("cfg-tw-client-secret").value = tw.client_secret ?? "";
    if (tw.client_id || tw.client_secret || lastSecretsSet.includes("twitch.client_secret")) document.querySelector(".tw-advanced").open = true;
    loadTwitchAuth();
    loadAvatarSettings();

    renderPluginCards(cfg);

    $("cfg-perm-admin").value = listToLines(p.admin);
    $("cfg-perm-mod").value = listToLines(p.mod);

    $("cfg-pts-enabled").checked = !!pts.enabled;
    $("cfg-pts-per").value = pts.per_message ?? 1;
    $("cfg-pts-cd").value = pts.cooldown_sec ?? 30;
    $("cfg-pts-sub").value = pts.sub_points ?? 500;
    $("cfg-pts-follow").value = pts.follow_points ?? 250;
    $("cfg-pts-gift").value = pts.gift_points ?? 1000;
    $("cfg-pts-jewels").value = pts.jewels_points ?? 0;
    $("cfg-pts-token").value = pts.admin_token ?? "";
    syncTokenHint();

    const clog = cfg.chat_log || {};
    if ($("cfg-chatlog-enabled")) {
      $("cfg-chatlog-enabled").checked = !!clog.enabled;
    }
    if ($("cfg-chatlog-only-flagged")) {
      $("cfg-chatlog-only-flagged").checked = !!clog.only_flagged;
    }
    if ($("cfg-chatlog-keep-days")) {
      $("cfg-chatlog-keep-days").value = clog.keep_days ?? 0;
    }
    const crd = cfg.credits || {};
    if ($("cfg-credits-onoff")) $("cfg-credits-onoff").textContent = crd.enabled ? "on" : "off";
    if ($("cfg-credits-ignore")) $("cfg-credits-ignore").value = listToLines(crd.ignore_usernames || []);
    if ($("cfg-credits-minlen")) $("cfg-credits-minlen").value = crd.min_message_length ?? 1;
    if ($("cfg-credits-own")) $("cfg-credits-own").checked = crd.ignore_own_channel !== false;

    $("cfg-yt-enabled").checked = !!yt.enabled;
    $("cfg-yt-mode").value = yt.mode || "innertube";
    $("cfg-yt-channel").value = yt.channel_id ?? "";
    $("cfg-yt-video").value = yt.video_id ?? "";
    $("cfg-yt-apikey").value = yt.api_key ?? "";
    $("cfg-yt-livechat").value = yt.live_chat_id ?? "";
    $("cfg-yt-poll").value = Number(yt.poll_interval_sec) > 0 ? yt.poll_interval_sec : "";
    $("cfg-yt-client-id").value = yt.client_id ?? "";
    $("cfg-yt-client-secret").value = yt.client_secret ?? "";
    markSavedSecrets();
    loadYouTubeAuth();

    // Where Core's replies go (replies.<platform>: auto / chat / overlay / both, main.py _reply_mode)
    const rep = cfg.replies || {};
    for (const plat of ["kick", "twitch", "youtube"]) {
      const sel = $(`cfg-replies-${plat}`);
      if (sel) sel.value = ["auto", "chat", "overlay", "both"].includes(rep[plat]) ? rep[plat] : "auto";
    }
    const sm = cfg.chat_smoothing || {};
    $("cfg-smooth-youtube").checked = sm.youtube === true;
    $("cfg-smooth-twitch").checked = sm.twitch === true;
    $("cfg-smooth-kick").checked = sm.kick === true;
    $("cfg-smooth-max").value = sm.max_delay_sec ?? 5;

    $("cfg-met-msgwin").value = met.messageWindowSec ?? 60;
    $("cfg-met-cmdwin").value = met.commandWindowSec ?? 120;
    $("cfg-met-vw").value = met.viewerWeight ?? 0.4;
    $("cfg-met-cw").value = met.cpmWeight ?? 0.3;
    $("cfg-met-cmdw").value = met.commandWeight ?? 0.3;
    $("cfg-met-maxv").value = met.maxViewersForFull ?? 500;
    $("cfg-met-maxc").value = met.maxCpmForFull ?? 30;
    $("cfg-met-maxcmd").value = met.maxCommandsForFull ?? 10;

    $("cfg-ov-inv").value = ov.show_inventory_seconds ?? 12;
    if ($("cfg-ov-alert-ms")) {
      $("cfg-ov-alert-ms").value = ov.alert_duration_ms ?? 6000;
    }
    const mods = ov.modules || {};
    document.querySelectorAll("[data-ov-mod]").forEach((el) => {
      const key = el.getAttribute("data-ov-mod");
      el.checked = mods[key] !== false;
    });
  }

  // ── Twitch account (device code sign-in) ──────────────────
  // Core does the talking to Twitch; this only shows the code and the state. While a code is
  // waiting, the state is re-read every few seconds so the page flips to "Connected" by itself.
  let twAuthTimer = null;

  /** Draw the Twitch sign-in state. s.pending holds the code to type at twitch.tv/activate; re-read every 3 s while it waits. */
  function showTwitchAuth(s) {
    const state = $("tw-auth-state");
    const codeBox = $("tw-auth-code");
    if (!state || !codeBox) return;
    const pending = s.pending;
    codeBox.hidden = !pending;
    $("tw-auth-connect").hidden = !!pending;
    $("tw-auth-cancel").hidden = !pending;
    $("tw-auth-disconnect").hidden = !s.connected || !!pending;
    $("tw-auth-test").hidden = !s.connected || !!pending;
    if (pending) {
      $("tw-auth-digits").textContent = pending.user_code || "";
      $("tw-auth-link").href = pending.verification_uri || "https://www.twitch.tv/activate";
      state.textContent = "Twitch account: waiting for you to enter the code…";
    } else if (s.connected) {
      state.textContent = `Twitch account: connected as ${s.login || "(name pending)"}` +
        (s.builtin_app ? "" : " (your own app)");
      $("tw-auth-connect").textContent = "Reconnect";
    } else {
      state.textContent = s.has_secret
        ? "Twitch account: not connected (pictures use your app's secret)"
        : "Twitch account: not connected";
      $("tw-auth-connect").textContent = "Connect Twitch";
    }
    if (s.error) state.textContent += ` — ${s.error}`;
    if (s.connected && !pending && (s.missing_scopes || []).length) {
      state.textContent += (s.missing_scopes || []).includes("user:write:chat")
        ? " — press Reconnect once so Core may post its replies into your chat"
        : " — press Reconnect once so Twitch also sends bits power-ups, celebrations, charity and Hype Trains";
    }
    const paid = $("tw-paid-state");
    if (paid) paid.textContent = (s.paid_events && s.paid_events.message) || "";
    clearTimeout(twAuthTimer);
    if (pending) twAuthTimer = setTimeout(loadTwitchAuth, 3000);
  }

  // ── Chatter profile pictures (save in Core + hide list): own endpoint, saved with this page ──
  let avLoaded = false;
  function fillAvatarSettings(d) {
    if (!$("cfg-av-save-local") || !d) return;
    $("cfg-av-save-local").checked = d.save_local !== false;
    $("cfg-av-hide").value = (d.hide || []).join("\n");
    const n = Number(d.saved) || 0;
    $("av-info").textContent = n + (n === 1 ? " picture" : " pictures") + " saved." +
      (d.png ? "" : " Pictures are kept as the platform sends them; run install.bat once so Core can turn them into tidy PNGs.");
    avLoaded = true;
  }

  /** GET /api/admin/avatars, and whether the chat overlay shows pictures (GET /api/admin/chat/style). */
  async function loadAvatarSettings() {
    if (!$("cfg-av-save-local")) return;
    try {
      fillAvatarSettings(await api("/api/admin/avatars"));
    } catch (e) {
      $("av-info").textContent = String(e.message || e);
    }
    // the chat overlay's own switch lives on its page; say here whether it is on
    if ($("av-chat-state")) {
      try {
        const st = await api("/api/admin/chat/style");
        $("av-chat-state").textContent = (st.options || {}).show_avatars ? "on" : "off";
      } catch {
        $("av-chat-state").textContent = "?";
      }
    }
  }

  /** PUT /api/admin/avatars; run by the Settings Save after config.yaml. Skipped until loaded so an empty form never wipes the hide list. */
  async function saveAvatarSettings() {
    if (!avLoaded || !$("cfg-av-save-local")) return;
    fillAvatarSettings(await api("/api/admin/avatars", {
      method: "PUT",
      body: JSON.stringify({ save_local: $("cfg-av-save-local").checked, hide: $("cfg-av-hide").value }),
    }));
  }

  /** GET /api/admin/twitch/auth. */
  async function loadTwitchAuth() {
    if (!$("tw-auth-state")) return;
    try {
      showTwitchAuth(await api("/api/admin/twitch/auth"));
    } catch (e) {
      $("tw-auth-state").textContent = `Twitch account: ${e.message || e}`;
    }
  }

  /** POST /api/admin/twitch/auth/<start | cancel | disconnect | test>. */
  async function twitchAuthAction(action) {
    try {
      const s = await api(`/api/admin/twitch/auth/${action}`, { method: "POST" });
      if (action === "test") $("tw-test-state").textContent = s.test_message || "";
      showTwitchAuth(s);
    } catch (e) {
      setStatus(String(e.message || e), false);
    }
  }

  if ($("tw-auth-connect")) {
    $("tw-auth-connect").onclick = () => twitchAuthAction("start");
    $("tw-auth-cancel").onclick = () => twitchAuthAction("cancel");
    $("tw-auth-test").onclick = () => twitchAuthAction("test");
    $("tw-auth-disconnect").onclick = () => {
      if (confirm("Disconnect your Twitch account from Stream Core? Chatter pictures stop until you connect again.")) {
        twitchAuthAction("disconnect");
      }
    };
  }

  // ── Kick account (the streamer's own Kick app, sign-in in a new tab) ──────────────
  // Core does the talking to Kick (adapters/kick_auth.py). Connect Kick asks Core for Kick's
  // sign-in address and opens it in a new tab; Kick sends that tab back to Core's
  // /kick/callback. While Core waits, the state is re-read every 3 s so the card flips to
  // "Connected" by itself.
  let kickAuthTimer = null;

  /** Draw the Kick sign-in state (GET /api/admin/kick/auth answer). */
  function showKickAuth(s) {
    const state = $("kick-auth-state");
    if (!state) return;
    const pending = s.pending;
    $("kick-auth-wait").hidden = !pending;
    $("kick-auth-connect").hidden = !!pending;
    $("kick-auth-cancel").hidden = !pending;
    $("kick-auth-disconnect").hidden = !s.connected || !!pending;
    $("kick-auth-test").hidden = !s.connected || !!pending;
    // The Redirect URL follows core.port; the steps show the one this Core needs
    if (s.redirect_uri) $("kick-redirect-uri").textContent = s.redirect_uri;
    if (pending) {
      $("kick-auth-link").href = pending.authorize_url || "#";
      state.textContent = "Kick account: waiting for you to press Allow in the Kick tab…";
    } else if (s.connected) {
      state.textContent = `Kick account: connected as ${s.login || "(name pending)"}`;
      $("kick-auth-connect").textContent = "Reconnect";
    } else {
      state.textContent = s.has_app
        ? "Kick account: not connected"
        : "Kick account: not connected (make your Kick app first, steps below)";
      $("kick-auth-connect").textContent = "Connect Kick";
    }
    if (s.error) state.textContent += ` — ${s.error}`;
    if (s.connected && !pending && (s.missing_scopes || []).length) {
      state.textContent += " — press Reconnect once so Kick allows everything Core now uses";
    }
    // Open the steps for someone who hasn't made their app yet
    if (!s.has_app && !s.connected) $("kick-app-help").open = true;
    clearTimeout(kickAuthTimer);
    if (pending) kickAuthTimer = setTimeout(loadKickAuth, 3000);
  }

  /** GET /api/admin/kick/auth. */
  async function loadKickAuth() {
    if (!$("kick-auth-state")) return;
    try {
      showKickAuth(await api("/api/admin/kick/auth"));
    } catch (e) {
      $("kick-auth-state").textContent = `Kick account: ${e.message || e}`;
    }
  }

  /** POST /api/admin/kick/auth/<start | cancel | disconnect | test>. Start opens Kick's page in a new tab. */
  async function kickAuthAction(action) {
    // Open the tab now, inside the click, so the browser doesn't block it as a pop-up;
    // it gets Kick's address once Core answers
    const tab = action === "start" ? window.open("about:blank", "_blank") : null;
    try {
      const s = await api(`/api/admin/kick/auth/${action}`, { method: "POST" });
      if (tab) {
        if (s.pending && s.pending.authorize_url) tab.location.href = s.pending.authorize_url;
        else tab.close();
      }
      if (action === "test") $("kick-test-state").textContent = s.test_message || "";
      showKickAuth(s);
    } catch (e) {
      if (tab) tab.close();
      setStatus(String(e.message || e), false);
    }
  }

  if ($("kick-auth-connect")) {
    $("kick-auth-connect").onclick = () => {
      // The Client ID / Secret boxes are read by Core from config.yaml, so unsaved edits don't count yet
      const cfgKick = (lastLoadedConfig || {}).kick || {};
      if ($("cfg-kick-client-id").value.trim() !== (cfgKick.client_id || "") ||
          $("cfg-kick-client-secret").value.trim() !== (cfgKick.client_secret || "")) {
        setStatus("Press Save first so Core knows your Kick app's Client ID and Secret, then Connect Kick.", false);
        return;
      }
      kickAuthAction("start");
    };
    $("kick-auth-cancel").onclick = () => kickAuthAction("cancel");
    $("kick-auth-test").onclick = () => kickAuthAction("test");
    $("kick-auth-disconnect").onclick = () => {
      if (confirm("Disconnect your Kick account from Stream Core? Core stops posting into Kick chat until you connect again. Reading chat is not affected.")) {
        kickAuthAction("disconnect");
      }
    };
    $("kick-copy-redirect").onclick = (ev) => copyWithFeedback(ev.currentTarget, $("kick-redirect-uri").textContent);
  }

  // ── YouTube account (the streamer's own Google client, device code like Twitch) ──────
  // Core does the talking to Google (adapters/youtube_auth.py). Connect YouTube shows a code
  // to type at google.com/device; while Core waits, the state is re-read every 3 s.
  let ytAuthTimer = null;

  /** Draw the YouTube sign-in state (GET /api/admin/youtube/auth answer). */
  function showYouTubeAuth(s) {
    const state = $("yt-auth-state");
    if (!state) return;
    const pending = s.pending;
    $("yt-auth-code").hidden = !pending;
    $("yt-auth-connect").hidden = !!pending;
    $("yt-auth-cancel").hidden = !pending;
    $("yt-auth-disconnect").hidden = !s.connected || !!pending;
    $("yt-auth-test").hidden = !s.connected || !!pending;
    if (pending) {
      $("yt-auth-digits").textContent = pending.user_code || "";
      $("yt-auth-link").href = pending.verification_url || "https://www.google.com/device";
      state.textContent = "YouTube account: waiting for you to enter the code…";
    } else if (s.connected) {
      state.textContent = `YouTube account: connected as ${s.channel_title || "(channel pending)"}`;
      $("yt-auth-connect").textContent = "Reconnect";
    } else {
      state.textContent = s.has_app
        ? "YouTube account: not connected"
        : "YouTube account: not connected (make your Google client first, steps below)";
      $("yt-auth-connect").textContent = "Connect YouTube";
    }
    if (s.error) state.textContent += ` — ${s.error}`;
    if (!s.has_app && !s.connected) $("yt-app-help").open = true;
    clearTimeout(ytAuthTimer);
    if (pending) ytAuthTimer = setTimeout(loadYouTubeAuth, 3000);
  }

  /** GET /api/admin/youtube/auth. */
  async function loadYouTubeAuth() {
    if (!$("yt-auth-state")) return;
    try {
      showYouTubeAuth(await api("/api/admin/youtube/auth"));
    } catch (e) {
      $("yt-auth-state").textContent = `YouTube account: ${e.message || e}`;
    }
  }

  /** POST /api/admin/youtube/auth/<start | cancel | disconnect | test>. */
  async function youtubeAuthAction(action) {
    try {
      const s = await api(`/api/admin/youtube/auth/${action}`, { method: "POST" });
      if (action === "test") $("yt-test-state").textContent = s.test_message || "";
      showYouTubeAuth(s);
    } catch (e) {
      setStatus(String(e.message || e), false);
    }
  }

  if ($("yt-auth-connect")) {
    $("yt-auth-connect").onclick = () => {
      // Core reads the Client ID / Secret from config.yaml, so unsaved edits don't count yet
      const cfgYt = (lastLoadedConfig || {}).youtube || {};
      if ($("cfg-yt-client-id").value.trim() !== (cfgYt.client_id || "") ||
          $("cfg-yt-client-secret").value.trim() !== (cfgYt.client_secret || "")) {
        setStatus("Press Save first so Core knows your Google client's Client ID and Secret, then Connect YouTube.", false);
        return;
      }
      youtubeAuthAction("start");
    };
    $("yt-auth-cancel").onclick = () => youtubeAuthAction("cancel");
    $("yt-auth-test").onclick = () => youtubeAuthAction("test");
    $("yt-auth-disconnect").onclick = () => {
      if (confirm("Disconnect your YouTube account from Stream Core? Core stops posting into YouTube chat until you connect again. Reading chat is not affected.")) {
        youtubeAuthAction("disconnect");
      }
    };
  }

  /**
   * The Settings form back to a whole config for PUT /api/admin/config. Starts from the last loaded
   * config so sections the form doesn't show (command_groups, plugin blocks ...) travel along; Core
   * writes what it is sent. Field ids: keep in step with fillConfigForm().
   */
  function collectConfigFromForm() {
    const chatroomRaw = $("cfg-kick-chatroom").value.trim();
    const kick = {
      enabled: $("cfg-kick-enabled").checked,
      channel_slug: cleanKick($("cfg-kick-slug").value),
      poll_viewer_interval_sec: num($("cfg-kick-poll").value, 15),
      avatars: $("cfg-kick-avatars").checked,
      // the streamer's own Kick app for Connect Kick (adapters/kick_auth.py)
      client_id: $("cfg-kick-client-id").value.trim(),
      client_secret: $("cfg-kick-client-secret").value.trim(),
    };
    if (chatroomRaw !== "") {
      const n = Number(chatroomRaw);
      kick.chatroom_id = Number.isFinite(n) ? n : chatroomRaw;
    }

    const next = {
      ...(lastLoadedConfig || {}),
      core: {
        ...((lastLoadedConfig || {}).core || {}),
        host: $("cfg-core-host").value.trim() || "127.0.0.1",
        port: num($("cfg-core-port").value, 3850),
        command_prefix: $("cfg-core-prefix").value || "!",
        log_level: $("cfg-core-log").value || "INFO",
        log_files: $("cfg-core-logfiles").checked,
      },
      kick,
      twitch: {
        enabled: $("cfg-tw-enabled").checked,
        channel: cleanTwitch($("cfg-tw-channel").value),
        third_party_emotes: $("cfg-tw-3p").checked,
        avatars: $("cfg-tw-avatars").checked,
        paid_events: $("cfg-tw-paid").checked,
        client_id: $("cfg-tw-client-id").value.trim(),
        client_secret: $("cfg-tw-client-secret").value.trim(),
      },
      youtube: {
        enabled: $("cfg-yt-enabled").checked,
        mode: $("cfg-yt-mode").value || "innertube",
        api_key: $("cfg-yt-apikey").value.trim(),
        channel_id: $("cfg-yt-channel").value.trim(),
        video_id: cleanYouTube($("cfg-yt-video").value) || $("cfg-yt-video").value.trim(),
        live_chat_id: $("cfg-yt-livechat").value.trim(),
        poll_interval_sec: num($("cfg-yt-poll").value, 0),
        // the streamer's own Google client for Connect YouTube (adapters/youtube_auth.py)
        client_id: $("cfg-yt-client-id").value.trim(),
        client_secret: $("cfg-yt-client-secret").value.trim(),
      },
      replies: {
        ...((lastLoadedConfig || {}).replies || {}),
        kick: $("cfg-replies-kick").value || "auto",
        twitch: $("cfg-replies-twitch").value || "auto",
        youtube: $("cfg-replies-youtube").value || "auto",
      },
      chat_smoothing: {
        ...((lastLoadedConfig || {}).chat_smoothing || {}),
        youtube: $("cfg-smooth-youtube").checked,
        twitch: $("cfg-smooth-twitch").checked,
        kick: $("cfg-smooth-kick").checked,
        max_delay_sec: num($("cfg-smooth-max").value, 5),
      },
      ...collectPluginSections(),
      permissions: {
        admin: linesToList($("cfg-perm-admin").value),
        mod: linesToList($("cfg-perm-mod").value),
      },
      metrics: {
        messageWindowSec: num($("cfg-met-msgwin").value, 60),
        commandWindowSec: num($("cfg-met-cmdwin").value, 120),
        viewerWeight: num($("cfg-met-vw").value, 0.4),
        cpmWeight: num($("cfg-met-cw").value, 0.3),
        commandWeight: num($("cfg-met-cmdw").value, 0.3),
        maxViewersForFull: num($("cfg-met-maxv").value, 500),
        maxCpmForFull: num($("cfg-met-maxc").value, 30),
        maxCommandsForFull: num($("cfg-met-maxcmd").value, 10),
      },
      overlay: {
        ...((lastLoadedConfig || {}).overlay || {}),
        show_inventory_seconds: num($("cfg-ov-inv").value, 12),
        alert_duration_ms: num(
          $("cfg-ov-alert-ms") ? $("cfg-ov-alert-ms").value : 6000,
          6000
        ),
        modules: Object.fromEntries(
          [...document.querySelectorAll("[data-ov-mod]")].map((el) => [
            el.getAttribute("data-ov-mod"),
            !!el.checked,
          ])
        ),
      },
      points: {
        enabled: $("cfg-pts-enabled").checked,
        per_message: num($("cfg-pts-per").value, 1),
        cooldown_sec: num($("cfg-pts-cd").value, 30),
        sub_points: num($("cfg-pts-sub").value, 500),
        follow_points: num($("cfg-pts-follow").value, 250),
        gift_points: num($("cfg-pts-gift").value, 1000),
        jewels_points: num($("cfg-pts-jewels").value, 0),
        // empty = keep the token in use (Core never blanks or resets it from this form)
        admin_token: $("cfg-pts-token").value.trim(),
      },
      chat_log: {
        enabled: $("cfg-chatlog-enabled") ? $("cfg-chatlog-enabled").checked : false,
        only_flagged: $("cfg-chatlog-only-flagged") ? $("cfg-chatlog-only-flagged").checked : false,
        keep_days: $("cfg-chatlog-keep-days") ? Math.max(0, num($("cfg-chatlog-keep-days").value, 0)) : 0,
      },
      credits: creditsConfigBlock(),
    };
    return next;
  }

  // Merge onto what was loaded so the look keys (Admin → Credits → Style) are kept.
  function creditsConfigBlock() {
    const block = { ...((lastLoadedConfig || {}).credits || {}) };
    // on/off is the Credits page's switch (Core keeps the live value on save)
    if ($("cfg-credits-ignore")) block.ignore_usernames = linesToList($("cfg-credits-ignore").value);
    if ($("cfg-credits-minlen")) block.min_message_length = Math.max(0, Math.round(num($("cfg-credits-minlen").value, 1)));
    if ($("cfg-credits-own")) block.ignore_own_channel = $("cfg-credits-own").checked;
    return block;
  }

  /** A number from a box, or fallback when it isn't one. Note: an empty box gives 0 (Number("") is 0), not fallback. */
  function num(v, fallback) {
    const n = Number(v);
    return Number.isFinite(n) ? n : fallback;
  }

  /** Settings pages: the plugin list (for the cards), then GET /api/admin/config → {config, defaults, config_path, commands_path}. */
  async function loadConfigForm() {
    try {
      await loadPlugins();
      const data = await api("/api/admin/config");
      lastSecretsSet = Array.isArray(data.secrets_set) ? data.secrets_set : [];
      fillConfigForm(data.config, data.defaults);
      const paths = $("config-paths");
      if (paths) {
        paths.textContent =
          "Files: " + (data.config_path || "") + " · " + (data.commands_path || "");
      }
      setCfgStatus("Loaded");
      setCfgDirty(false);
    } catch (e) {
      setCfgStatus(String(e.message || e), false);
    }
    renderLogFiles();
  }

  // ------------------------------------------------------------------
  // Log files for troubleshooting (Setup → Advanced card #cfg-logs-card): Core's and Stream
  // Rooms' cleaned log files, newest first, with Download and Open log folder.
  // API: api/log_routes.py (/api/admin/logs, /logs/file, /logs/open). Files: core/debug_log.py.
  // ------------------------------------------------------------------
  /** Fills both lists. Called when the config form loads, and after an Open / Download error. */
  async function renderLogFiles() {
    const coreList = $("logs-core");
    const roomsList = $("logs-rooms");
    if (!coreList || !roomsList) return;
    let data;
    try {
      data = await api("/api/admin/logs");
    } catch (e) {
      coreList.innerHTML = `<li class="bad">${esc(readableActionError(e))}</li>`;
      roomsList.innerHTML = "";
      return;
    }
    const size = (b) => (b >= 1048576 ? (b / 1048576).toFixed(1) + " MB" : Math.max(1, Math.round(b / 1024)) + " KB");
    const when = (t) => new Date(t * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
    const fill = (list, app, files, empty) => {
      list.innerHTML = files.length
        ? files.slice(0, 15).map((f) => `<li><span class="logs-when">${esc(when(f.modified))}</span>`
            + ` <span class="muted">${esc(size(f.size))}${f.name === data.current ? " · this run" : ""}</span>`
            + ` <button type="button" data-logs-get="${esc(app)}" data-name="${esc(f.name)}">Download</button></li>`).join("")
        : `<li class="muted">${esc(empty)}</li>`;
    };
    fill(coreList, "core", data.core || [], data.enabled ? "No log files yet." : "Saving log files is off.");
    fill(roomsList, "rooms", data.rooms || [], data.rooms_found
      ? "No Stream Rooms log files yet."
      : "Stream Rooms hasn't saved a log on this PC yet (its tick is in the panel footer, under Messages).");
  }

  $("cfg-logs-card")?.addEventListener("click", async (ev) => {
    const msg = $("logs-msg");
    const get = ev.target.closest("[data-logs-get]");
    const open = ev.target.closest("[data-logs-open]");
    if (!get && !open) return;
    try {
      if (get) {
        const q = new URLSearchParams({ app: get.dataset.logsGet, name: get.dataset.name });
        await downloadFile("/api/admin/logs/file?" + q.toString(), get.dataset.name);
        msg.textContent = "Downloaded " + get.dataset.name + ".";
      } else {
        await api("/api/admin/logs/open", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ app: open.dataset.logsOpen }),
        });
        msg.textContent = "Opened the folder on this PC.";
      }
      msg.classList.remove("bad");
    } catch (e) {
      msg.textContent = readableActionError(e);
      msg.classList.add("bad");
      renderLogFiles();
    }
  });

  $("cfg-reload").onclick = () => loadConfigForm();
  $("cfg-reset-defaults").onclick = () => {
    if (!lastDefaults) {
      setCfgStatus("Load config first", false);
      return;
    }
    // nothing is written until Save, so: do it, and offer Undo instead of asking first
    const before = collectConfigFromForm();
    const wasDirty = $("cfg-savebar") && $("cfg-savebar").classList.contains("dirty");
    // the admin token is not a setting to reset: resetting it would lock every page out
    const keepToken = $("cfg-pts-token").value;
    fillConfigForm(lastDefaults, lastDefaults);
    $("cfg-pts-token").value = keepToken;
    syncTokenHint();
    setCfgDirty(true);
    setCfgStatus("Form reset to defaults — click Save & apply to write disk");
    undoToast("Form reset to built-in defaults (not saved).", () => {
      fillConfigForm(before, lastDefaults);
      setCfgDirty(wasDirty);
      setCfgStatus("Reset undone");
    });
  };

  // Save: PUT /api/admin/config {config}, then the avatar settings (their own endpoint). Core answers
  // restart_needed for settings that only apply after a restart (the port, a game on or off).
  $("cfg-save").onclick = async () => {
    try {
      const config = collectConfigFromForm();
      const oldPort = Number(((lastLoadedConfig || {}).core || {}).port || 3850);
      const newPort = Number((config.core || {}).port || 3850);
      if (newPort !== oldPort && !confirm(
        `Change Core's port from ${oldPort} to ${newPort}?\n\nAfter the restart every OBS browser source, ` +
        `Stream Rooms and this dashboard must use http://127.0.0.1:${newPort}/ instead.`)) return;
      const newToken = String(((config.points || {}).admin_token) || "").trim();
      const res = await api("/api/admin/config", {
        method: "PUT",
        body: JSON.stringify({ config, clear_secrets: secretsToClear() }),
      });
      await saveAvatarSettings();     // its own endpoint; the config.yaml save leaves it alone
      // secrets just typed or removed: empty their boxes again and show what is saved now
      try {
        const fresh = await api("/api/admin/config");
        lastSecretsSet = Array.isArray(fresh.secrets_set) ? fresh.secrets_set : [];
        Object.keys(SECRET_BOXES).forEach((id) => { if ($(id)) $(id).value = ""; });
        markSavedSecrets();
      } catch (_) { /* the save itself went through; Reload shows it */ }
      // points.admin_token applies as soon as it's saved: switch this page to it too, or every
      // call from here on would be refused with the old one
      if (newToken && newToken !== "change-me" && newToken !== token()) {
        localStorage.setItem(tokenKey, newToken);
        $("token").value = newToken;
        syncTokenRow();
        setStatus("Admin token changed — this page now uses the new one", true);
      }
      setCfgStatus(res.message || "Saved", true);
      setStatus(res.message || "Config saved — chat platforms applied", true);
      renderRestartBanner(res);
      setCfgDirty(false);
    } catch (e) {
      setCfgStatus(String(e.message || e), false);
    }
  };

  // "change-me" / empty in the token field means the generated token in data/admin_token.txt is in use.
  function syncTokenHint() {
    const el = $("cfg-pts-token-hint");
    if (!el || !$("cfg-pts-token")) return;
    const v = $("cfg-pts-token").value.trim();
    el.textContent = (!v || v === "change-me")
      ? "Not set: Stream Core uses the random token it made for you (in data/admin_token.txt). Type your own here to replace it; saving switches this page to it. Leaving it empty keeps the current one."
      : "Your own token. Saving applies it at once and switches this page to it. Clearing the box keeps it (the token can't be removed from here).";
  }
  if ($("cfg-pts-token")) $("cfg-pts-token").addEventListener("input", syncTokenHint);
  // "Copy sign-in link": the same link as the "Open Stream Core dashboard" shortcut, for another
  // browser on this PC (an OBS custom dock). Holds no token (see tokenFromLink).
  if ($("cfg-pts-signin-copy")) {
    $("cfg-pts-signin-copy").onclick = async () => {
      // #signin, not the token (main.dashboard_link): it only signs in on this PC
      const link = location.origin + "/admin/#signin";
      try {
        await navigator.clipboard.writeText(link);
        setCfgStatus("Sign-in link copied. It holds no token and only signs in on this PC.", true);
      } catch (_) {
        window.prompt("Copy this sign-in link (it holds no token and only signs in on this PC):", link);
      }
    };
  }
  // hidden by default: streamers often share the dashboard on screen
  if ($("cfg-pts-token-show")) {
    $("cfg-pts-token-show").onclick = () => {
      const f = $("cfg-pts-token");
      const show = f.type === "password";
      f.type = show ? "text" : "password";
      $("cfg-pts-token-show").textContent = show ? "Hide" : "Show";
      $("cfg-pts-token-show").setAttribute("aria-pressed", show ? "true" : "false");
    };
  }

  // Save bar: flag unsaved edits, Ctrl/Cmd+S saves while Config is open.
  function setCfgDirty(dirty) {
    const bar = $("cfg-savebar");
    if (bar) bar.classList.toggle("dirty", !!dirty);
    const flag = $("cfg-dirty");
    if (flag) flag.hidden = !dirty;
  }
  ["input", "change"].forEach((type) => {
    $("tab-config").addEventListener(type, (ev) => {
      const id = (ev.target && ev.target.id) || "";
      if (id.startsWith("cfg-")) setCfgDirty(true);
    });
  });
  document.addEventListener("keydown", (ev) => {
    if (!(ev.ctrlKey || ev.metaKey) || ev.altKey || String(ev.key).toLowerCase() !== "s") return;
    const panel = $("tab-config");
    if (!panel || !panel.classList.contains("active") || !panel.classList.contains("yaml-sub")) return;
    ev.preventDefault();
    $("cfg-save").click();
  });

  // ------------------------------------------------------------------
  // Command groups (Settings → Command groups): GET / PUT /api/admin/command-groups.
  // A group switches a set of commands on or off; "bind" ties it to a game plugin or a config
  // section (points, credits ...) so it is only active while that is on (core/command_groups.py).
  // "core" is always on.
  // ------------------------------------------------------------------

  function setGrpStatus(msg, ok) {
    const el = $("grp-status");
    if (!el) return;
    el.textContent = msg || "";
    el.style.color = ok === false ? "var(--danger)" : "";
  }

  /** Command name / alias clashes: [{token, winner, loser, reason}] from Core or localConflicts(). */
  function showConflicts(list) {
    const box = $("grp-conflicts");
    if (!box) return;
    groupConflicts = list || [];
    if (!groupConflicts.length) {
      box.hidden = true;
      box.innerHTML = "";
      return;
    }
    box.hidden = false;
    box.innerHTML =
      `<strong>Command name / alias conflicts</strong>` +
      `<ul>${groupConflicts
        .map(
          (c) =>
            `<li><code>!${escapeHtml(c.token)}</code> — ` +
            `<code>${escapeHtml(c.winner)}</code> wins over ` +
            `<code>${escapeHtml(c.loser)}</code> ` +
            `(${escapeHtml(c.reason || "")})</li>`
        )
        .join("")}</ul>` +
      `<p style="margin:6px 0 0">Raise <code>priority</code> on the command you want, or rename the alias.</p>`;
  }

  /** The groups table back to {group id: {enabled, always, bind, description}} for PUT. */
  function collectGroupsFromTable() {
    const out = {};
    document.querySelectorAll("#grp-table tbody tr").forEach((tr) => {
      const id = (tr.querySelector(".grp-id") || {}).value;
      const name = String(id || "").trim().toLowerCase();
      if (!name) return;
      out[name] = {
        enabled: !!(tr.querySelector(".grp-enabled") || {}).checked,
        always: !!(tr.querySelector(".grp-always") || {}).checked || name === "core",
        bind: String((tr.querySelector(".grp-bind") || {}).value || "").trim() || null,
        description: String((tr.querySelector(".grp-desc") || {}).value || "").trim(),
      };
    });
    return out;
  }

  /** Draw groupsState (rows from /api/admin/command-groups). "core" and always-on groups are locked. */
  function renderGroupsTable() {
    const tb = $("grp-table") && $("grp-table").querySelector("tbody");
    if (!tb) return;
    tb.innerHTML = "";
    (groupsState || []).forEach((g) => {
      const tr = document.createElement("tr");
      const locked = !!g.always || g.id === "core";
      const live = g.active
        ? `<span class="pill ok">active</span>`
        : `<span class="pill off">off</span>`;
      tr.innerHTML =
        `<td><input class="grp-id" type="text" value="${escapeHtml(g.id)}" ${locked ? "readonly" : ""} /></td>` +
        `<td><input class="grp-enabled" type="checkbox" ${g.enabled || locked ? "checked" : ""} ${locked ? "disabled" : ""} /></td>` +
        `<td><input class="grp-always" type="checkbox" ${locked ? "checked disabled" : ""} /></td>` +
        `<td><input class="grp-bind" type="text" value="${escapeHtml(g.bind || "")}" placeholder="minecraft / points" ${locked ? "disabled" : ""} /></td>` +
        `<td>${live}<div class="muted">${escapeHtml(g.reason || "")}</div></td>` +
        `<td><input class="grp-desc" type="text" value="${escapeHtml(g.description || "")}" /></td>` +
        `<td>${locked ? "" : `<button type="button" class="danger grp-del">×</button>`}</td>`;
      const del = tr.querySelector(".grp-del");
      if (del) {
        del.onclick = () => {
          const at = groupsState.indexOf(g);
          groupsState = groupsState.filter((x) => x.id !== g.id);
          renderGroupsTable();
          undoToast(`Removed group "${g.id}" (Save groups to make it stick).`, () => {
            groupsState.splice(Math.max(0, Math.min(at, groupsState.length)), 0, g);
            renderGroupsTable();
          });
        };
      }
      tb.appendChild(tr);
    });
  }

  /** GET /api/admin/command-groups → {groups, conflicts, active}. */
  async function loadGroups() {
    try {
      const data = await api("/api/admin/command-groups");
      groupsState = data.groups || [];
      showConflicts(data.conflicts || []);
      renderGroupsTable();
      setGrpStatus("Loaded · active: " + (data.active || []).join(", "));
    } catch (e) {
      setGrpStatus(String(e.message || e), false);
    }
  }

  if ($("grp-reload")) {
    $("grp-reload").onclick = async () => {
      try {
        const data = await api("/api/admin/command-groups/reload", { method: "POST", body: "{}" });
        showConflicts(data.conflicts || []);
        await loadGroups();
        setGrpStatus("Reloaded from disk · groups: " + (data.groups_active || []).join(", "), true);
      } catch (e) {
        setGrpStatus(String(e.message || e), false);
      }
    };
  }
  if ($("grp-add")) {
    $("grp-add").onclick = () => {
      let n = 1;
      const ids = new Set((groupsState || []).map((g) => g.id));
      while (ids.has("group" + n)) n++;
      groupsState.push({
        id: "group" + n,
        enabled: true,
        always: false,
        bind: "",
        description: "",
        active: true,
        reason: "unbound",
      });
      renderGroupsTable();
    };
  }
  if ($("grp-save")) {
    $("grp-save").onclick = async () => {
      try {
        const groups = collectGroupsFromTable();
        const res = await api("/api/admin/command-groups", {
          method: "PUT",
          body: JSON.stringify({ groups }),
        });
        groupsState = res.groups || groupsState;
        renderGroupsTable();
        showConflicts(res.conflicts || groupConflicts);
        setGrpStatus(res.message || "Saved", true);
        setStatus("Command groups hot-applied", true);
      } catch (e) {
        setGrpStatus(String(e.message || e), false);
      }
    };
  }

  // ------------------------------------------------------------------
  // Config → Reactions (chat emoji / commands → Stream Rooms effects)
  // GET / PUT /api/admin/reactions answer {reactions, effects, status, prefix, conflicts}. rxCfg is the
  // reactions block being edited (entries changed in place), rxEffects the effect list, rxStatus the
  // live state; nothing is written until Save.
  // ------------------------------------------------------------------

  let rxCfg = null;
  let rxEffects = [];
  let rxStatus = null;
  let rxSel = -1;
  let rxPrefix = "!";

  // Chat reply texts the streamer can change (reactions.messages keys) and their form labels.
  const RX_MSG_LABELS = {
    cooldown: "On cooldown",
    no_points: "Not enough points",
    no_permission: "Not allowed (mods / subs only)",
    opted_out: "Target opted out",
    bad_target: "Unknown target",
    target_not_allowed: "Target type not allowed",
    stage_closed: "Nothing to play it on",
    opt_out_ok: "Opted out",
    opt_in_ok: "Opted in",
    targets: "Target list",
    targets_none: "Target list (no room open)",
  };

  function setRxStatus(msg, ok) {
    const el = $("rx-status");
    if (!el) return;
    el.textContent = msg || "";
    el.style.color = ok === false ? "var(--danger)" : "";
  }

  function rxEffect(id) {
    return rxEffects.find((e) => e.id === id) || null;
  }

  /** A trigger box as a list without repeats: emoji split on spaces or commas, the rest on commas or lines. */
  function rxSplitList(text, emoji) {
    const parts = String(text || "").split(emoji ? /[\s,]+/ : /[,\n]+/);
    const out = [];
    parts.forEach((p) => {
      const v = p.trim();
      if (v && !out.includes(v)) out.push(v);
    });
    return out;
  }

  /** The live line: reactions on / off, Stream Rooms connection and room, counters (from rxStatus). */
  function rxRenderLive() {
    const el = $("rx-live");
    if (!el || !rxStatus) return;
    const st = rxStatus;
    const bits = [];
    bits.push(st.active ? `<span class="pill ok">reactions live</span>` : `<span class="pill off">reactions off</span>`);
    if (st.game_connected) {
      const names = (st.game_clients || []).map((c) => c.client).join(", ");
      bits.push(`<span class="pill ok">Stream Rooms connected</span>${escapeHtml(names)}`);
      const room = st.room_state;
      if (room) {
        const t = (room.targets || []).map((x) => x.id).concat((room.guests || []).map((g) => g.name || g.id));
        bits.push(` · room <strong>${escapeHtml(room.room || "?")}</strong>` +
          (t.length ? ` · targets: ${escapeHtml(t.join(", "))}` : "") +
          (room.seated ? ` · ${room.seated.length} seated` : ""));
      }
    } else {
      bits.push(`<span class="pill off">Stream Rooms not connected</span>the reactions overlay plays what it can`);
    }
    if (!st.points_enabled) bits.push(` · <span class="rx-warn">points are off — reactions with a cost won't run</span>`);
    const s = st.stats || {};
    bits.push(` · fired ${s.fired || 0}, rejected ${s.rejected || 0}, refunded ${s.refunded || 0}, points spent ${s.points_spent || 0}`);
    el.innerHTML = bits.join(" ");
  }

  function rxRenderConflicts(list) {
    const box = $("rx-conflicts");
    if (!box) return;
    if (!list || !list.length) {
      box.hidden = true;
      box.innerHTML = "";
      return;
    }
    box.hidden = false;
    box.innerHTML = `<strong>Command name clashes</strong><ul>${list
      .map((c) => `<li><code>${escapeHtml(rxPrefix + c.token)}</code> — ${escapeHtml(c.winner)} wins over ${escapeHtml(c.loser)} (${escapeHtml(c.reason)})</li>`)
      .join("")}</ul>`;
  }

  /** The recent reactions table (rxStatus.recent). */
  function rxRenderRecent() {
    const tb = $("rx-recent") && $("rx-recent").querySelector("tbody");
    if (!tb || !rxStatus) return;
    const rows = rxStatus.recent || [];
    tb.innerHTML = rows.length
      ? rows
          .map((r) => {
            const t = r.target ? `${r.target.type}${r.target.name ? ": " + r.target.name : ""}` : "—";
            return `<tr><td>${escapeHtml(fmtTime(r.ts))}</td><td>${escapeHtml(r.reaction)}${r.count > 1 ? " ×" + r.count : ""}</td>` +
              `<td>${escapeHtml(r.platform + ":" + r.from)}</td><td>${escapeHtml(t)}</td><td>${escapeHtml(r.route)}</td>` +
              `<td>${r.cost || 0}</td><td>${escapeHtml(r.outcome || "")}</td></tr>`;
          })
          .join("")
      : `<tr><td colspan="7" class="muted">Nothing yet</td></tr>`;
  }

  /** General reaction settings <-> form. rxCollectSettings() writes into rxCfg itself and returns it. */
  function rxFillSettings() {
    const c = rxCfg;
    $("rx-enabled").checked = !!c.enabled;
    $("rx-send-to").value = c.send_to || "auto";
    $("rx-targeting").value = c.targeting || "opt_out";
    $("rx-admins-free").checked = !!c.admins_free;
    $("rx-refund").checked = !!c.refund_if_dropped;
    $("rx-replies").checked = !!c.chat_replies;
    $("rx-cmd-out").value = c.opt_out_command || "";
    $("rx-cmd-in").value = c.opt_in_command || "";
    $("rx-cmd-targets").value = c.targets_command || "";
    $("rx-say").value = c.say_per_minute != null ? c.say_per_minute : 6;
    const box = $("rx-messages");
    box.innerHTML = Object.keys(RX_MSG_LABELS)
      .map((k) => `<label>${escapeHtml(RX_MSG_LABELS[k])}<input type="text" data-rx-msg="${k}" value="${escapeHtml((c.messages || {})[k] || "")}" /></label>`)
      .join("");
  }

  function rxCollectSettings() {
    const c = rxCfg;
    c.enabled = $("rx-enabled").checked;
    c.send_to = $("rx-send-to").value;
    c.targeting = $("rx-targeting").value;
    c.admins_free = $("rx-admins-free").checked;
    c.refund_if_dropped = $("rx-refund").checked;
    c.chat_replies = $("rx-replies").checked;
    c.opt_out_command = $("rx-cmd-out").value.trim().replace(/^!/, "");
    c.opt_in_command = $("rx-cmd-in").value.trim().replace(/^!/, "");
    c.targets_command = $("rx-cmd-targets").value.trim().replace(/^!/, "");
    c.say_per_minute = num($("rx-say").value, 6);
    c.messages = c.messages || {};
    document.querySelectorAll("[data-rx-msg]").forEach((inp) => {
      c.messages[inp.dataset.rxMsg] = inp.value;
    });
    return c;
  }

  function rxWho(e) {
    let w = e.permission || "public";
    if ((e.require || []).length) w += " + " + e.require.join("/");
    return w;
  }

  /**
   * The reactions list from rxCfg.entries. A warning under a name comes from rxStatus.entries (why
   * it can't run right now). Clicking a row selects it for the detail pane.
   */
  function rxRenderTable() {
    const tb = $("rx-table") && $("rx-table").querySelector("tbody");
    if (!tb) return;
    const usable = {};
    ((rxStatus && rxStatus.entries) || []).forEach((s) => (usable[s.id] = s));
    tb.innerHTML = "";
    (rxCfg.entries || []).forEach((e, i) => {
      const tr = document.createElement("tr");
      if (i === rxSel) tr.classList.add("selected");
      const trig = []
        .concat((e.emoji || []).map((x) => `<span class="rx-emo">${escapeHtml(x)}</span>`))
        .concat((e.emotes || []).map((x) => escapeHtml(x)))
        .concat((e.commands || []).map((x) => escapeHtml(rxPrefix + x)));
      const eff = rxEffect(e.effect);
      const u = usable[e.id];
      const warn = u && !u.usable && u.why !== "disabled" ? `<div class="rx-warn">${escapeHtml(u.why)}</div>` : "";
      tr.innerHTML =
        `<td><input type="checkbox" class="rx-on" ${e.enabled ? "checked" : ""} /></td>` +
        `<td>${escapeHtml(e.label || e.id)}<div class="muted">${escapeHtml(e.id)}</div>${warn}</td>` +
        `<td class="rx-trig">${trig.join(" ") || "—"}</td>` +
        `<td>${escapeHtml(eff ? eff.label : e.effect)}</td>` +
        `<td>${e.cost || 0}</td>` +
        `<td>${escapeHtml(rxWho(e))}</td>`;
      tr.querySelector(".rx-on").onclick = (ev) => {
        ev.stopPropagation();
        e.enabled = ev.target.checked;
        if (i === rxSel) rxRenderDetail();
      };
      tr.onclick = () => {
        rxSel = i;
        rxRenderTable();
        rxRenderDetail();
      };
      tb.appendChild(tr);
    });
  }

  // ── Reaction pictures ("img:name" objects) ──
  let rxImages = [];

  function rxImgByName(name) {
    return rxImages.find((im) => im.name === String(name || "").toLowerCase());
  }

  /**
   * Reaction pictures (GET /api/admin/reactions/images). An effect's object "img:<name>" shows that
   * picture. Only older uploads (source "custom") can be deleted here; stored files live on Stored files.
   */
  function rxRenderImages() {
    const grid = $("rx-img-grid");
    const list = $("rx-img-list");
    if (list) {
      list.innerHTML = rxImages.map((im) => `<option value="img:${escapeHtml(im.name)}"></option>`).join("");
    }
    if (!grid) return;
    grid.innerHTML = rxImages.length
      ? rxImages.map((im) =>
          `<div class="rx-img-card" title="${escapeHtml(im.file)} · ${Math.round(im.bytes / 1024)} KB">` +
          `<img src="${escapeHtml(im.url)}" alt="" />` +
          `<code>img:${escapeHtml(im.name)}</code>` +
          `<span class="muted">${im.source === "stored" ? "stored file" : im.source === "custom" ? "older upload" : escapeHtml(im.source)}${im.animated ? " · animated" : ""}</span>` +
          (im.source === "custom"
            ? `<button type="button" class="danger" data-rx-img-del="${escapeHtml(im.name)}">Delete</button>`
            : "") +
          `</div>`).join("")
      : `<span class="muted">No pictures yet.</span>`;
    grid.querySelectorAll("[data-rx-img-del]").forEach((b) => {
      b.onclick = async () => {
        const name = b.dataset.rxImgDel;
        if (!confirm(`Delete the picture "${name}"? Reactions using img:${name} fall back to their text.`)) return;
        try {
          const res = await api("/api/admin/reactions/images/" + encodeURIComponent(name), { method: "DELETE" });
          rxImages = res.images || [];
          rxRenderImages();
          if (rxSel >= 0) rxRenderDetail();
        } catch (e) {
          if ($("rx-img-status")) $("rx-img-status").textContent = String(e.message || e);
        }
      };
    });
  }

  async function rxLoadImages() {
    try {
      const res = await api("/api/admin/reactions/images");
      rxImages = res.images || [];
    } catch (e) {
      rxImages = [];
    }
    rxRenderImages();
  }

  if ($("rx-img-file")) {
    $("rx-img-file").onchange = () => {
      const f = $("rx-img-file").files[0];
      if (f && $("rx-img-name") && !$("rx-img-name").value.trim()) {
        $("rx-img-name").value = f.name.replace(/\.[^.]+$/, "").toLowerCase().replace(/[^a-z0-9_-]+/g, "-").slice(0, 40);
      }
    };
  }
  if ($("rx-img-upload")) {
    $("rx-img-upload").onclick = async () => {
      const st = $("rx-img-status");
      const f = $("rx-img-file").files[0];
      const name = $("rx-img-name").value.trim();
      if (!f) { st.textContent = "Pick a file first."; return; }
      if (!name) { st.textContent = "Give it a name."; return; }
      st.textContent = "Uploading…";
      try {
        const data = await new Promise((resolve, reject) => {
          const rd = new FileReader();
          rd.onload = () => resolve(rd.result);
          rd.onerror = () => reject(new Error("Couldn't read the file"));
          rd.readAsDataURL(f);
        });
        const res = await api("/api/admin/reactions/images", {
          method: "POST",
          body: JSON.stringify({ name, data }),
        });
        rxImages = res.images || [];
        rxRenderImages();
        st.textContent = `Saved as img:${res.image.name}`;
        $("rx-img-file").value = "";
        $("rx-img-name").value = "";
        if (rxSel >= 0) rxRenderDetail();
      } catch (e) {
        st.textContent = String(e.message || e);
      }
    };
  }

  /** One control for an effect setting; the "object" setting also gets the picture picker. */
  function rxParamInput(p, value) {
    const v = value != null ? value : p.default;
    const name = escapeHtml(p.name);
    const lab = escapeHtml(p.label || p.name);
    if (p.name === "object") {
      const cur = String(v || "");
      const pic = cur.toLowerCase().startsWith("img:") ? rxImgByName(cur.slice(4)) : null;
      const picks = rxImages.map((im) =>
        `<button type="button" class="rx-img-pick${pic && pic.name === im.name ? " is-on" : ""}" data-rx-pick="img:${escapeHtml(im.name)}" title="img:${escapeHtml(im.name)}">` +
        `<img src="${escapeHtml(im.url)}" alt="" /></button>`).join("");
      const warn = cur.toLowerCase().startsWith("img:") && !pic
        ? `<span class="field-help" style="color:var(--danger)">no picture called "${escapeHtml(cur.slice(4))}"</span>` : "";
      return `<label>${lab} ${warn}<input type="text" list="rx-img-list" data-rx-p="${name}" value="${escapeHtml(cur)}" /></label>` +
        (picks ? `<div class="rx-img-picks">${picks}</div>` : "");
    }
    if (p.type === "select") {
      const opts = (p.options || [])
        .map((o) => `<option value="${escapeHtml(o)}" ${String(o) === String(v) ? "selected" : ""}>${escapeHtml(o)}</option>`)
        .join("");
      return `<label>${lab}<select data-rx-p="${name}">${opts}</select></label>`;
    }
    if (p.type === "bool") {
      return `<label class="check"><input type="checkbox" data-rx-p="${name}" ${v ? "checked" : ""} /> ${lab}</label>`;
    }
    const type = p.type === "number" ? "number" : p.type === "color" ? "color" : "text";
    const extra = p.type === "number"
      ? ` step="any"${p.min != null ? ` min="${p.min}"` : ""}${p.max != null ? ` max="${p.max}"` : ""}`
      : "";
    return `<label>${lab}<input type="${type}" data-rx-p="${name}" value="${escapeHtml(v != null ? v : "")}"${extra} /></label>`;
  }

  /** The Effect settings box of a reaction; edits go straight into e.params. */
  function rxRenderParams(e) {
    const box = $("rx-params");
    if (!box) return;
    const eff = rxEffect(e.effect);
    $("rx-effect-desc").textContent = eff
      ? (eff.description || "") +
        (eff.in_game === false ? " (Stream Rooms doesn't list this effect)" : "") +
        (eff.overlay ? " Reactions overlay: yes." : " Reactions overlay: no.")
      : "Unknown effect id: Stream Rooms decides what to do.";
    const params = (eff && eff.params) || [];
    box.innerHTML = params.length
      ? `<legend>Effect settings</legend>` + params.map((p) => rxParamInput(p, (e.params || {})[p.name])).join("")
      : `<legend>Effect settings</legend><p class="muted">No settings.</p>`;
    box.querySelectorAll("[data-rx-pick]").forEach((b) => {
      b.onclick = () => {
        e.params = e.params || {};
        e.params.object = b.dataset.rxPick;
        rxRenderParams(e);
      };
    });
    box.querySelectorAll("[data-rx-p]").forEach((inp) => {
      const pdef = params.find((p) => p.name === inp.dataset.rxP) || {};
      const handler = () => {
        e.params = e.params || {};
        let val = inp.type === "checkbox" ? inp.checked : inp.value;
        if (pdef.type === "number") val = num(val, pdef.default);
        e.params[inp.dataset.rxP] = val;
      };
      inp.oninput = handler;
      inp.onchange = handler;
    });
  }

  /**
   * Detail pane of the selected reaction (rxCfg.entries[rxSel]); edits go straight into the entry and
   * nothing is sent until Save. Test (free) = POST /api/admin/reactions/test {id, target}: a new
   * reaction has to be saved first.
   */
  function rxRenderDetail() {
    const pane = $("rx-detail");
    const e = (rxCfg.entries || [])[rxSel];
    if (!e) {
      pane.innerHTML = `<p class="muted">Select a reaction or click Add</p>`;
      return;
    }
    const effOpts = rxEffects
      .map((f) => {
        const where = [f.in_game !== false ? "game" : null, f.overlay ? "overlay" : null].filter(Boolean).join(" + ") || "game (not reported)";
        return `<option value="${escapeHtml(f.id)}" ${f.id === e.effect ? "selected" : ""}>${escapeHtml(f.label)} — ${where}</option>`;
      })
      .join("");
    const known = rxEffect(e.effect) ? "" : `<option value="${escapeHtml(e.effect)}" selected>${escapeHtml(e.effect)} (unknown)</option>`;
    const tchk = (t, label) =>
      `<label><input type="checkbox" data-rx-target="${t}" ${(e.targets || []).includes(t) ? "checked" : ""} /> ${label}</label>`;
    const rchk = (r, label) =>
      `<label><input type="checkbox" data-rx-req="${r}" ${(e.require || []).includes(r) ? "checked" : ""} /> ${label}</label>`;
    pane.innerHTML = `
      <div class="cmd-form">
        <div class="rx-row">
          <label>Name <input data-rx-f="label" type="text" value="${escapeHtml(e.label || "")}" /></label>
          <label>Id <span class="field-help">letters, numbers, _ -</span><input data-rx-f="id" type="text" value="${escapeHtml(e.id)}" /></label>
        </div>
        <div class="rx-checks"><label><input data-rx-f="enabled" type="checkbox" ${e.enabled ? "checked" : ""} /> Enabled</label></div>

        <label>Emoji <span class="field-help">space-separated, e.g. 🍅 🥚</span>
          <input data-rx-f="emoji" type="text" value="${escapeHtml((e.emoji || []).join(" "))}" /></label>
        <label>Emote names <span class="field-help">Twitch / 7TV / BTTV / FFZ / Kick, comma-separated</span>
          <input data-rx-f="emotes" type="text" value="${escapeHtml((e.emotes || []).join(", "))}" /></label>
        <label>Commands <span class="field-help">without ${escapeHtml(rxPrefix)}, comma-separated</span>
          <input data-rx-f="commands" type="text" value="${escapeHtml((e.commands || []).join(", "))}" /></label>

        <label>Effect <select data-rx-f="effect">${known}${effOpts}</select></label>
        <p class="hint rx-effect-desc" id="rx-effect-desc"></p>
        <fieldset class="rx-params" id="rx-params"></fieldset>

        <div class="muted">Can be aimed at</div>
        <div class="rx-checks">${tchk("stage", "Stage spots")}${tchk("user", "Audience (@name)")}${tchk("guest", "Guests")}</div>
        <label>When no target is given
          <select data-rx-f="default_target">
            <option value="" ${e.default_target === "" ? "selected" : ""}>nothing (untargeted)</option>
            <option value="stage" ${e.default_target === "stage" ? "selected" : ""}>the stage</option>
            <option value="sender" ${e.default_target === "sender" ? "selected" : ""}>the sender</option>
          </select></label>

        <div class="rx-row">
          <label>Who can use it
            <select data-rx-f="permission">
              <option value="public" ${e.permission === "public" ? "selected" : ""}>everyone</option>
              <option value="mod" ${e.permission === "mod" ? "selected" : ""}>mods</option>
              <option value="admin" ${e.permission === "admin" ? "selected" : ""}>admins</option>
            </select></label>
          <label>Cost (Core points) <input data-rx-f="cost" type="number" min="0" value="${e.cost || 0}" /></label>
        </div>
        <div class="rx-checks"><span class="muted">Also require:</span>${rchk("sub", "Sub")}${rchk("vip", "VIP")}<span class="muted">(either one; mods always pass)</span></div>

        <div class="rx-row3">
          <label>Cooldown per user (s) <input data-rx-f="cooldown_user_sec" type="number" min="0" step="any" value="${e.cooldown_user_sec || 0}" /></label>
          <label>Cooldown for everyone (s) <input data-rx-f="cooldown_global_sec" type="number" min="0" step="any" value="${e.cooldown_global_sec || 0}" /></label>
          <label>Cooldown per target (s) <input data-rx-f="cooldown_target_sec" type="number" min="0" step="any" value="${e.cooldown_target_sec || 0}" /></label>
        </div>
        <label>Max per message <span class="field-help">🍅🍅🍅🍅 or !tomato x4 counts as this many at most (each one costs)</span>
          <input data-rx-f="max_per_message" type="number" min="1" max="50" value="${e.max_per_message || 1}" /></label>
        <label>Per command <span class="field-help">how many one !command fires when no number is typed (e.g. 10 for a !barrage)</span>
          <input data-rx-f="command_count" type="number" min="1" max="50" value="${e.command_count || 1}" /></label>
        <label>Reply when it works <span class="field-help">optional, e.g. @{user} 🎉 ({cost} pts)</span>
          <input data-rx-f="reply_ok" type="text" value="${escapeHtml(e.reply_ok || "")}" /></label>

        <div class="rx-test">
          <input id="rx-test-target" type="text" placeholder="target: screen / @bob / blank" />
          <button type="button" id="rx-test-btn">Test (free)</button>
          <button type="button" class="danger" id="rx-del-btn">Delete</button>
        </div>
        <p class="muted" id="rx-test-out"></p>
      </div>`;

    pane.querySelectorAll("[data-rx-f]").forEach((inp) => {
      const f = inp.dataset.rxF;
      const handler = () => {
        if (f === "enabled") e.enabled = inp.checked;
        else if (f === "emoji") e.emoji = rxSplitList(inp.value, true);
        else if (f === "emotes" || f === "commands")
          e[f] = rxSplitList(inp.value).map((x) => (f === "commands" ? x.replace(/^!/, "").toLowerCase() : x));
        else if (["cost", "cooldown_user_sec", "cooldown_global_sec", "cooldown_target_sec", "max_per_message", "command_count"].includes(f))
          e[f] = num(inp.value, 0);
        else if (f === "id") e.id = inp.value.trim().toLowerCase().replace(/[^a-z0-9_-]+/g, "");
        else e[f] = inp.value;
        if (f === "effect") {
          // drop settings the new effect doesn't have (keep the thrown object)
          const eff = rxEffect(e.effect);
          const keep = new Set(((eff && eff.params) || []).map((p) => p.name));
          const next = {};
          Object.keys(e.params || {}).forEach((k) => {
            if (keep.has(k)) next[k] = e.params[k];
          });
          e.params = next;
          rxRenderParams(e);
        }
        rxRenderTable();
      };
      inp.oninput = handler;
      inp.onchange = handler;
    });
    pane.querySelectorAll("[data-rx-target]").forEach((inp) => {
      inp.onchange = () => {
        const set = new Set(e.targets || []);
        if (inp.checked) set.add(inp.dataset.rxTarget);
        else set.delete(inp.dataset.rxTarget);
        e.targets = ["stage", "user", "guest"].filter((t) => set.has(t));
      };
    });
    pane.querySelectorAll("[data-rx-req]").forEach((inp) => {
      inp.onchange = () => {
        const set = new Set(e.require || []);
        if (inp.checked) set.add(inp.dataset.rxReq);
        else set.delete(inp.dataset.rxReq);
        e.require = ["sub", "vip"].filter((t) => set.has(t));
        rxRenderTable();
      };
    });
    $("rx-del-btn").onclick = () => {
      const at = rxSel;
      const gone = rxCfg.entries.splice(at, 1)[0];
      rxSel = -1;
      rxRenderTable();
      rxRenderDetail();
      undoToast(`Deleted reaction "${gone.label || gone.id}" (Save to make it stick).`, () => {
        rxCfg.entries.splice(Math.min(at, rxCfg.entries.length), 0, gone);
        rxSel = rxCfg.entries.indexOf(gone);
        rxRenderTable();
        rxRenderDetail();
      });
    };
    $("rx-test-btn").onclick = async () => {
      const out = $("rx-test-out");
      try {
        const r = await api("/api/admin/reactions/test", {
          method: "POST",
          body: JSON.stringify({ id: e.id, target: $("rx-test-target").value.trim() }),
        });
        rxStatus = r.status || rxStatus;
        rxRenderLive();
        rxRenderRecent();
        out.textContent = r.ok
          ? `Sent to ${r.route}${r.target ? " → " + r.target.type + (r.target.name ? " " + r.target.name : "") : ""}`
          : `Not sent: ${r.reason}${r.target ? " (" + r.target + ")" : ""}`;
      } catch (err) {
        out.textContent = String(err.message || err) + " — save the reaction first if it's new";
      }
    };
    rxRenderParams(e);
  }

  /**
   * Take a /api/admin/reactions answer (load or save) and redraw everything. Also updates
   * lastLoadedConfig.reactions so the config.yaml form carries the new block, not a stale one.
   */
  function rxApply(data) {
    rxCfg = data.reactions || rxCfg;
    rxEffects = data.effects || rxEffects;
    rxStatus = data.status || rxStatus;
    rxPrefix = data.prefix || rxPrefix;
    if (lastLoadedConfig) lastLoadedConfig.reactions = rxCfg;
    rxFillSettings();
    rxRenderLive();
    rxRenderConflicts(data.conflicts || []);
    if (rxSel >= (rxCfg.entries || []).length) rxSel = -1;
    rxRenderTable();
    rxRenderDetail();
    rxRenderRecent();
  }

  /** GET /api/admin/reactions, plus the picture list. */
  async function loadReactions() {
    if (!$("rx-table")) return;
    try {
      const data = await api("/api/admin/reactions");
      await rxLoadImages();
      rxApply(data);
      setRxStatus("Loaded");
    } catch (e) {
      setRxStatus(String(e.message || e), false);
    }
  }

  if ($("rx-reload")) $("rx-reload").onclick = () => loadReactions();
  if ($("rx-add")) {
    $("rx-add").onclick = () => {
      if (!rxCfg) return;
      let n = 1;
      const ids = new Set(rxCfg.entries.map((e) => e.id));
      while (ids.has("reaction" + n)) n++;
      rxCfg.entries.push({
        id: "reaction" + n,
        label: "New reaction",
        enabled: true,
        emoji: [],
        emotes: [],
        commands: [],
        effect: "throw",
        params: {},
        targets: ["stage"],
        default_target: "stage",
        permission: "public",
        require: [],
        cost: 0,
        cooldown_user_sec: 5,
        cooldown_global_sec: 0,
        cooldown_target_sec: 0,
        max_per_message: 1,
        command_count: 1,
        reply_ok: "",
      });
      rxSel = rxCfg.entries.length - 1;
      rxRenderTable();
      rxRenderDetail();
    };
  }
  if ($("rx-save")) {
    $("rx-save").onclick = async () => {
      if (!rxCfg) return;
      const ids = rxCfg.entries.map((e) => e.id);
      const dup = ids.find((id, i) => !id || ids.indexOf(id) !== i);
      if (dup !== undefined) {
        setRxStatus(dup ? `Two reactions use the id "${dup}"` : "A reaction has an empty id", false);
        return;
      }
      try {
        const res = await api("/api/admin/reactions", {
          method: "PUT",
          body: JSON.stringify({ reactions: rxCollectSettings() }),
        });
        rxApply(res);
        setRxStatus(res.message || "Saved", true);
        setStatus("Reactions saved and live", true);
      } catch (e) {
        setRxStatus(String(e.message || e), false);
      }
    };
  }

  /** Name / alias clashes among the commands being edited (before saving), same shape as Core's list. */
  function localConflicts(map) {
    const owners = {};
    const hits = [];
    Object.keys(map || {}).forEach((name) => {
      const d = map[name] || {};
      const tokens = [name, ...((d.aliases || []).map((a) => String(a)))];
      tokens.forEach((raw) => {
        const t = String(raw || "").toLowerCase().trim();
        if (!t) return;
        if (owners[t] && owners[t] !== name) {
          hits.push({
            token: t,
            winner: owners[t],
            loser: name,
            reason: "duplicate name or alias (save uses priority / first-wins)",
          });
        } else {
          owners[t] = name;
        }
      });
    });
    return hits;
  }

  // ------------------------------------------------------------------
  // Commands editor (Settings → Chat commands): GET / PUT /api/admin/commands.
  // commandsState is {name: def} as in the commands file; Apply only changes it here, Save writes
  // the file and Core hot-reloads it.
  // ------------------------------------------------------------------

  /** Group picker options for a command: every known group plus core and points. */
  function groupOptions(selected) {
    const ids = new Set((groupsState || []).map((g) => g.id));
    ids.add("core");
    ids.add("points");
    if (selected) ids.add(selected);
    return [...ids]
      .sort()
      .map((id) => `<option value="${escapeHtml(id)}"${id === selected ? " selected" : ""}>${escapeHtml(id)}</option>`)
      .join("");
  }

  /** The commands list from commandsState; clashing names / aliases are marked. */
  function renderCmdTable() {
    const tb = $("cmd-table").querySelector("tbody");
    tb.innerHTML = "";
    const names = Object.keys(commandsState).sort();
    const clash = new Set(localConflicts(commandsState).map((c) => c.token));
    for (const name of names) {
      const d = commandsState[name] || {};
      const aliases = Array.isArray(d.aliases) ? d.aliases : [];
      const flagged = clash.has(String(name).toLowerCase()) || aliases.some((a) => clash.has(String(a).toLowerCase()));
      const tr = document.createElement("tr");
      if (name === selectedCmd) tr.classList.add("selected");
      tr.innerHTML =
        `<td><strong>${escapeHtml(name)}</strong>${flagged ? ' <span class="cmd-conflict">conflict</span>' : ""}</td>` +
        `<td>${escapeHtml(d.group || "core")}</td>` +
        `<td>${escapeHtml(d.permission || "public")}</td>` +
        `<td>${d.priority != null ? d.priority : 0}</td>` +
        `<td class="muted">${escapeHtml(d.description || "")}</td>`;
      tr.onclick = () => selectCommand(name);
      tb.appendChild(tr);
    }
  }

  /**
   * The detail form of one command. Apply writes it into commandsState only (a new name replaces the
   * old one); Save commands sends the whole list.
   */
  function selectCommand(name) {
    selectedCmd = name;
    renderCmdTable();
    const d = commandsState[name] || {};
    const aliases = Array.isArray(d.aliases) ? d.aliases.join(", ") : "";
    const args = Array.isArray(d.args) ? d.args.join(", ") : "";
    const examples = Array.isArray(d.examples) ? d.examples.join("\n") : "";
    const allowed = Array.isArray(d.allowedValues) ? d.allowedValues.join(", ") : "";

    $("cmd-detail").innerHTML = `
      <div class="cmd-form">
        <label>Command name (no ! prefix)
          <input id="cmd-name" type="text" value="${escapeHtml(name)}" />
        </label>
        <label>Description
          <input id="cmd-desc" type="text" value="${escapeHtml(d.description || "")}" />
        </label>
        <div class="row2">
          <label>Permission
            <select id="cmd-perm">
              <option value="public">public</option>
              <option value="mod">mod</option>
              <option value="admin">admin</option>
            </select>
          </label>
          <label>Cost (points)
            <input id="cmd-cost" type="number" min="0" value="${d.cost != null ? d.cost : 0}" />
          </label>
        </div>
        <div class="row2">
          <label>Group
            <select id="cmd-group">${groupOptions(d.group || "core")}</select>
          </label>
          <label>Handler
            <select id="cmd-handler">
              <option value="game">game</option>
              <option value="core">core</option>
            </select>
          </label>
        </div>
        <div class="row2">
          <label>Priority (conflicts)
            <input id="cmd-priority" type="number" value="${d.priority != null ? d.priority : 0}" />
          </label>
          <label class="check" style="display:flex;align-items:flex-end;gap:8px;color:var(--text)">
            <input id="cmd-enabled" type="checkbox" ${d.enabled === false ? "" : "checked"} /> Enabled
          </label>
        </div>
        <label>Aliases (comma-separated)
          <input id="cmd-aliases" type="text" value="${escapeHtml(aliases)}" />
        </label>
        <label>Args (comma-separated, optional ones end with ?)
          <input id="cmd-args" type="text" value="${escapeHtml(args)}" placeholder="entity, qty?" />
        </label>
        <label>Game template (Minecraft: console command)
          <textarea id="cmd-template" rows="2">${escapeHtml(d.template || "")}</textarea>
        </label>
        <label>Qty template (optional)
          <textarea id="cmd-qty-template" rows="2">${escapeHtml(d.qtyTemplate || "")}</textarea>
        </label>
        <div class="row2">
          <label>Default qty
            <input id="cmd-def-qty" type="number" value="${d.defaultQty != null ? d.defaultQty : ""}" />
          </label>
          <label>Max qty
            <input id="cmd-max-qty" type="number" value="${d.maxQty != null ? d.maxQty : ""}" />
          </label>
        </div>
        <label>Allowed values (comma-separated, optional)
          <input id="cmd-allowed" type="text" value="${escapeHtml(allowed)}" />
        </label>
        <label>Special (e.g. show_inventory)
          <input id="cmd-special" type="text" value="${escapeHtml(d.special || "")}" />
        </label>
        <label>Examples (one per line)
          <textarea id="cmd-examples" rows="2">${escapeHtml(examples)}</textarea>
        </label>
        <div class="form-row" style="margin-top:12px">
          <button class="primary" id="cmd-apply">Apply to list</button>
          <button class="danger" id="cmd-delete">Delete</button>
        </div>
        <p class="muted">Apply updates the in-memory list. Click <strong>Save commands.json</strong> to write disk.</p>
      </div>
    `;
    $("cmd-perm").value = d.permission || "public";
    if ($("cmd-handler")) $("cmd-handler").value = d.handler || (d.template ? "game" : "core");

    $("cmd-apply").onclick = () => {
      const newName = $("cmd-name").value.trim().replace(/^!/, "");
      if (!newName) return alert("Name required");
      const def = {
        permission: $("cmd-perm").value,
        description: $("cmd-desc").value.trim(),
        cost: num($("cmd-cost").value, 0),
        group: ($("cmd-group") && $("cmd-group").value) || "core",
        handler: ($("cmd-handler") && $("cmd-handler").value) || "game",
        priority: num($("cmd-priority") ? $("cmd-priority").value : 0, 0),
        enabled: $("cmd-enabled") ? $("cmd-enabled").checked : true,
      };
      const al = $("cmd-aliases").value
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);
      if (al.length) def.aliases = al;
      const ar = $("cmd-args").value
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);
      if (ar.length) def.args = ar;
      const tmpl = $("cmd-template").value.trim();
      if (tmpl) def.template = tmpl;
      const qt = $("cmd-qty-template").value.trim();
      if (qt) def.qtyTemplate = qt;
      const dq = $("cmd-def-qty").value;
      if (dq !== "") def.defaultQty = num(dq, 1);
      const mq = $("cmd-max-qty").value;
      if (mq !== "") def.maxQty = num(mq, 1);
      const av = $("cmd-allowed").value
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);
      if (av.length) def.allowedValues = av;
      const sp = $("cmd-special").value.trim();
      if (sp) def.special = sp;
      const ex = $("cmd-examples").value
        .split(/\r?\n/)
        .map((s) => s.trim())
        .filter(Boolean);
      if (ex.length) def.examples = ex;

      if (selectedCmd && selectedCmd !== newName) {
        delete commandsState[selectedCmd];
      }
      commandsState[newName] = def;
      selectedCmd = newName;
      renderCmdTable();
      const clashes = localConflicts(commandsState);
      showConflicts(clashes);
      setCmdStatus(
        clashes.length
          ? `Updated — ${clashes.length} conflict(s) to resolve before or after save`
          : "Updated in list — save to hot-reload"
      );
    };

    $("cmd-delete").onclick = () => {
      const def = commandsState[name];
      delete commandsState[name];
      selectedCmd = null;
      $("cmd-detail").innerHTML = `<p class="muted">Select a command or click Add</p>`;
      renderCmdTable();
      setCmdStatus("Removed from list — save to write disk");
      undoToast("Deleted !" + name + " (Save to make it stick).", () => {
        commandsState[name] = def;
        selectCommand(name);
        setCmdStatus("Delete undone");
      });
    };
  }

  /** GET /api/admin/commands → {commands, conflicts}. */
  async function loadCommands() {
    try {
      const data = await api("/api/admin/commands");
      commandsState = data.commands || {};
      selectedCmd = null;
      $("cmd-detail").innerHTML = `<p class="muted">Select a command or click Add</p>`;
      renderCmdTable();
      showConflicts(data.conflicts || localConflicts(commandsState));
      setCmdStatus("Loaded");
    } catch (e) {
      setCmdStatus(String(e.message || e), false);
    }
  }

  $("cmd-reload").onclick = () => loadCommands();
  $("cmd-add").onclick = () => {
    let base = "newcmd";
    let n = 1;
    while (commandsState[base + (n > 1 ? n : "")]) n++;
    const name = base + (n > 1 ? n : "");
    commandsState[name] = {
      permission: "public",
      description: "",
      args: [],
      template: "",
      cost: 0,
      group: "core",
      handler: "game",
      priority: 0,
      enabled: true,
    };
    selectCommand(name);
    setCmdStatus("New command — edit then Apply, then Save");
  };

  $("cmd-save").onclick = async () => {
    try {
      const res = await api("/api/admin/commands", {
        method: "PUT",
        body: JSON.stringify({ commands: commandsState }),
      });
      showConflicts(res.conflicts || []);
      setCmdStatus(res.message || "Saved + hot-reloaded", true);
      setStatus("Commands hot-reloaded", true);
      loadGroups();
    } catch (e) {
      setCmdStatus(String(e.message || e), false);
    }
  };

  /**
   * HTML-escape text for innerHTML and double-quoted attributes (single quotes are not escaped, so
   * only use it inside "..."). A function declaration, so the code above can use it too.
   */
  function escapeHtml(s) {
    return String(s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  /** Epoch seconds → local date and time. */
  function fmtTime(ts) {
    if (!ts) return "";
    try {
      return new Date(ts * 1000).toLocaleString();
    } catch {
      return String(ts);
    }
  }

  // ------------------------------------------------------------------
  // Paid page (tab paid, core/paid.py): paid messages, tips and subs with a tick box.
  // GET /api/admin/paid?<filters>; ticks are saved in Core so every browser sees them.
  // ------------------------------------------------------------------

  const PAID_FILTERS_KEY = "fridge_paid_filters";
  let paidReady = false;
  let paidKinds = [];
  let paidBusyUntil = 0;     // a tick was just clicked: skip the refresh that would redraw under the mouse

  /** The Paid filters remembered in this browser (localStorage). */
  function paidSaved() {
    return loadJson(PAID_FILTERS_KEY, {});
  }

  /** Local midnight of a date, in epoch seconds. */
  function dayStart(d) {
    const x = new Date(d);
    x.setHours(0, 0, 0, 0);
    return x.getTime() / 1000;
  }

  /** The filters on the page → query values for /api/admin/paid. */
  function paidFilters() {
    const f = {
      status: $("paid-status").value,
      group: $("paid-group").value,
      platforms: [...document.querySelectorAll(".paid-plat:checked")].map((b) => b.value).join(","),
      kinds: [...document.querySelectorAll(".paid-kind:checked")].map((b) => b.value).join(","),
      min: $("paid-min").value,
      has_message: $("paid-has-msg").value,
      q: $("paid-q").value.trim(),
      sort: $("paid-sort").value,
    };
    const when = $("paid-when").value;
    if (when === "stream") f.when = "stream";
    else if (when === "today") f.since = dayStart(Date.now());
    else if (when === "week") f.since = dayStart(Date.now() - 6 * 86400000);
    else if (when === "dates") {
      if ($("paid-from").value) f.since = dayStart($("paid-from").value + "T00:00");
      if ($("paid-to").value) f.until = dayStart($("paid-to").value + "T00:00") + 86400;
    }
    // all platforms ticked = no platform filter; none ticked shows nothing, said in the empty line
    if (document.querySelectorAll(".paid-plat").length === document.querySelectorAll(".paid-plat:checked").length) {
      f.platforms = "";
    }
    return f;
  }

  /** A filter object as URLSearchParams, empty values left out. */
  function paidQuery(f) {
    const p = new URLSearchParams();
    for (const [k, v] of Object.entries(f)) {
      if (v !== "" && v != null) p.set(k, String(v));
    }
    return p;
  }

  function savePaidFilters() {
    saveJson(PAID_FILTERS_KEY, {
      status: $("paid-status").value, when: $("paid-when").value, group: $("paid-group").value,
      from: $("paid-from").value, to: $("paid-to").value,
      plats: [...document.querySelectorAll(".paid-plat")].filter((b) => !b.checked).map((b) => b.value),
      kinds: [...document.querySelectorAll(".paid-kind:checked")].map((b) => b.value),
      min: $("paid-min").value, has_message: $("paid-has-msg").value, sort: $("paid-sort").value,
    });
  }

  function restorePaidFilters() {
    const f = paidSaved();
    const set = (id, v) => { if (v != null && $(id)) $(id).value = v; };
    set("paid-status", f.status);
    set("paid-when", f.when);
    set("paid-group", f.group);
    set("paid-from", f.from);
    set("paid-to", f.to);
    set("paid-min", f.min);
    set("paid-has-msg", f.has_message);
    set("paid-sort", f.sort);
    const off = new Set(f.plats || []);
    document.querySelectorAll(".paid-plat").forEach((b) => { b.checked = !off.has(b.value); });
    $("paid-dates").hidden = $("paid-when").value !== "dates";
  }

  /** The kind tick boxes, built once from the first answer's kinds list. */
  function fillPaidKinds(kinds) {
    if (paidKinds.length || !kinds || !kinds.length) return;
    paidKinds = kinds;
    const want = new Set(paidSaved().kinds || []);
    const box = $("paid-kinds");
    box.innerHTML = "";
    for (const k of kinds) {
      const lab = document.createElement("label");
      lab.className = "check";
      const where = k.platform ? ` (${k.platform === "youtube" ? "YouTube" : k.platform === "twitch" ? "Twitch" : "Kick"})` : "";
      lab.innerHTML = `<input type="checkbox" class="paid-kind" value="${escapeHtml(k.kind)}" ${want.has(k.kind) ? "checked" : ""} /> ${escapeHtml(k.label)}${escapeHtml(where)}`;
      box.appendChild(lab);
    }
    box.querySelectorAll(".paid-kind").forEach((b) => { b.onchange = () => { savePaidFilters(); loadPaid(); }; });
    paidKindsSummary();
  }

  function paidKindsSummary() {
    const on = [...document.querySelectorAll(".paid-kind:checked")];
    $("paid-kinds-summary").textContent = on.length ? `(${on.length} picked)` : "(all)";
  }

  /**
   * A row's amount as text: bits and KICKs as counts, real money in the browser's number format;
   * gifts and resubs without an amount show their count or months.
   */
  function fmtPaidAmount(r) {
    if (r.amount == null) {
      if (r.qty) return `${r.qty} ${(r.kind === "gift" || r.kind === "member_gift") ? "gifted" : ""}`.trim();
      if (r.months) return `${r.months} months`;
      return "";
    }
    const cur = (r.currency || "").toLowerCase();
    if (cur === "bits") return `${Math.round(r.amount).toLocaleString()} bits`;
    if (cur === "kicks") return `${Math.round(r.amount).toLocaleString()} KICKs`;
    if (r.amount_text) return r.amount_text;
    try {
      if (r.currency) return r.amount.toLocaleString(undefined, { style: "currency", currency: r.currency });
    } catch (_) { /* not an ISO code */ }
    return `${r.amount.toFixed(2)} ${r.currency || ""}`.trim();
  }

  /** The totals line: one entry per currency, or a count for kinds without money. */
  function fmtPaidTotals(totals) {
    const parts = [];
    for (const t of totals || []) {
      if (t.currency != null) parts.push(fmtPaidAmount({ amount: t.amount, currency: t.currency }) + (t.count > 1 ? ` (${t.count})` : ""));
      else parts.push(`${t.count} × ${t.label}`);
    }
    return parts;
  }

  const PLAT_NAMES = { youtube: "YouTube", twitch: "Twitch", kick: "Kick" };

  /**
   * Paid table: GET /api/admin/paid?<filters> → {rows, total, totals, kinds, unticked}.
   * A tick POSTs /api/admin/paid/tick {ids, done}; when that fails the box is put back.
   */
  async function loadPaid() {
    if (!$("paid-table")) return;
    const f = paidFilters();
    let data;
    try {
      data = await api("/api/admin/paid?" + paidQuery(f).toString());
    } catch (e) {
      $("paid-msg").textContent = String(e.message || e);
      return;
    }
    fillPaidKinds(data.kinds);
    setPaidBadge(data.unticked);
    const parts = fmtPaidTotals(data.totals);
    $("paid-totals").innerHTML = data.total
      ? `<b>${data.total}</b> shown: ` + parts.map((p) => `<b>${escapeHtml(p)}</b>`).join(" · ")
      : "";
    const tb = $("paid-table").querySelector("tbody");
    tb.innerHTML = "";
    for (const r of data.rows) {
      const tr = document.createElement("tr");
      tr.dataset.id = r.id;
      if (r.done) tr.classList.add("paid-done");
      if (r.flagged) {
        tr.classList.add("rf-row");
        tr.title = "Red-flagged: hidden from the overlays";
      }
      const pic = r.image_url ? `<img class="paid-pic" src="${escapeHtml(r.image_url)}" alt="" loading="lazy" referrerpolicy="no-referrer" />` : "";
      const item = r.item ? `<span class="paid-item">${escapeHtml(r.item)}</span>` : "";
      const avatar = r.avatar_url ? `<img src="${escapeHtml(r.avatar_url)}" alt="" loading="lazy" referrerpolicy="no-referrer" />` : "";
      tr.innerHTML =
        `<td><input type="checkbox" class="paid-tick" ${r.done ? "checked" : ""} aria-label="Ticked" /></td>` +
        `<td>${fmtTime(r.created_at)}</td>` +
        `<td><span class="plat-chip ${escapeHtml(r.platform)}">${escapeHtml(PLAT_NAMES[r.platform] || r.platform)}</span></td>` +
        `<td>${escapeHtml(r.label)}</td>` +
        `<td><span class="paid-who">${avatar}${r.flagged ? '<span class="rf-mark" aria-label="red-flagged">🚩</span>' : ""}${escapeHtml(r.display_name || r.username)}</span></td>` +
        `<td class="paid-amount">${escapeHtml(fmtPaidAmount(r))}</td>` +
        `<td>${pic}${item}${item && r.message ? " · " : ""}${escapeHtml(r.message || "")}</td>`;
      tb.appendChild(tr);
    }
    tb.querySelectorAll(".paid-tick").forEach((box) => {
      box.onchange = async () => {
        paidBusyUntil = Date.now() + 2500;
        const tr = box.closest("tr");
        tr.classList.toggle("paid-done", box.checked);
        try {
          const res = await api("/api/admin/paid/tick", { method: "POST", body: JSON.stringify({ ids: [Number(tr.dataset.id)], done: box.checked }) });
          setPaidBadge(res.unticked);
        } catch (e) {
          box.checked = !box.checked;
          tr.classList.toggle("paid-done", box.checked);
          $("paid-msg").textContent = String(e.message || e);
        }
      };
    });
    const empty = $("paid-empty");
    empty.hidden = data.rows.length > 0;
    if (!data.rows.length) {
      empty.textContent = !document.querySelectorAll(".paid-plat:checked").length
        ? "No platform is ticked."
        : $("paid-status").value === "open"
          ? "Nothing waiting. Everything that matches these filters is ticked."
          : "Nothing matches these filters.";
    }
    if (data.total > data.rows.length) {
      empty.hidden = false;
      empty.textContent = `Showing ${data.rows.length} of ${data.total}. Narrow the filters, or Download CSV for all of them.`;
    }
  }

  /** The unticked count on the Paid menu entry (99+ above 99). */
  function setPaidBadge(n) {
    const b = $("paid-badge");
    if (!b) return;
    b.hidden = !n;
    b.textContent = n > 99 ? "99+" : String(n || "");
  }

  /** GET /api/admin/paid/count; every 5 s while another page is open and the browser tab is visible. */
  async function refreshPaidBadge() {
    if (!token() || document.visibilityState !== "visible") return;
    try {
      setPaidBadge((await api("/api/admin/paid/count")).unticked);
    } catch (_) { /* Core restarting: try again next time */ }
  }

  /**
   * Paid page: wires the filters once (remembered in this browser), Tick all shown
   * (POST /api/admin/paid/tick {filters}), Download CSV (/api/admin/paid/export) and Delete ticked
   * (POST /api/admin/paid/delete-ticked {days}); then loads the table.
   */
  function initPaidTab() {
    if (!paidReady) {
      paidReady = true;
      restorePaidFilters();
      const again = () => { savePaidFilters(); loadPaid(); };
      ["paid-status", "paid-group", "paid-has-msg", "paid-sort", "paid-from", "paid-to"].forEach((id) => { $(id).onchange = again; });
      $("paid-when").onchange = () => { $("paid-dates").hidden = $("paid-when").value !== "dates"; again(); };
      document.querySelectorAll(".paid-plat").forEach((b) => { b.onchange = again; });
      let typing = 0;
      const later = () => { clearTimeout(typing); typing = setTimeout(again, 350); };
      $("paid-q").oninput = later;
      $("paid-min").oninput = later;
      $("paid-kinds").addEventListener("change", paidKindsSummary);
      $("paid-tick-all").onclick = async () => {
        const f = paidFilters();
        if (f.status === "done") return;
        try {
          const res = await api("/api/admin/paid/tick", { method: "POST", body: JSON.stringify({ filters: f, done: true }) });
          $("paid-msg").textContent = `Ticked ${res.changed}.`;
          loadPaid();
        } catch (e) {
          $("paid-msg").textContent = String(e.message || e);
        }
      };
      $("paid-export").onclick = async () => {
        const f = paidFilters();
        $("paid-msg").textContent = "Preparing the file…";
        try {
          await downloadFile("/api/admin/paid/export?" + paidQuery(f).toString(), "paid.csv");
          $("paid-msg").textContent = "Downloaded.";
        } catch (e) {
          $("paid-msg").textContent = "Download failed: " + readableActionError(e);
        }
      };
      $("paid-del").onclick = async () => {
        const days = num($("paid-del-days").value, 30);
        if (!confirm(`Delete ticked rows older than ${days} days? Unticked rows stay.`)) return;
        try {
          const res = await api("/api/admin/paid/delete-ticked", { method: "POST", body: JSON.stringify({ days }) });
          $("paid-msg").textContent = `Deleted ${res.deleted}.`;
          loadPaid();
        } catch (e) {
          $("paid-msg").textContent = String(e.message || e);
        }
      };
    }
    loadPaid();
  }

  // New paid messages show up while the tab is open; the badge counts them everywhere else.
  setInterval(() => {
    if ($("tab-paid") && $("tab-paid").classList.contains("active") && document.visibilityState === "visible") {
      if (Date.now() > paidBusyUntil && !document.activeElement?.closest?.("#paid-table")) loadPaid();
    } else {
      refreshPaidBadge();
    }
  }, 5000);
  setTimeout(refreshPaidBadge, 1500);

  // ------------------------------------------------------------------
  // Credits list page (tab creditslist, core/credits.py): everyone in the end credits with a tick box.
  // GET /api/admin/credits/checklist?<filters> (same filter style as Paid, so paidQuery() is reused).
  // ------------------------------------------------------------------

  const CL_FILTERS_KEY = "fridge_credits_list_filters";
  const CL_ROLES = {
    mod: "Mod", vip: "VIP", sub: "Sub", paid: "Paid", raider: "Raider",
    follower: "Follower", gifted: "Subbed / gifted", donor: "Tipped",
  };
  let clReady = false;
  let clBusyUntil = 0;     // a tick was just clicked: skip the refresh that would redraw under the mouse

  /** The Credits list filters (all platforms ticked = no platform filter). */
  function clFilters() {
    const f = {
      status: $("cl-status").value,
      role: $("cl-role").value,
      platforms: [...document.querySelectorAll(".cl-plat:checked")].map((b) => b.value).join(","),
      q: $("cl-q").value.trim(),
      sort: $("cl-sort").value,
    };
    if (document.querySelectorAll(".cl-plat").length === document.querySelectorAll(".cl-plat:checked").length) {
      f.platforms = "";
    }
    return f;
  }

  function saveClFilters() {
    saveJson(CL_FILTERS_KEY, {
      status: $("cl-status").value, role: $("cl-role").value, sort: $("cl-sort").value,
      plats: [...document.querySelectorAll(".cl-plat")].filter((b) => !b.checked).map((b) => b.value),
    });
  }

  function restoreClFilters() {
    const f = loadJson(CL_FILTERS_KEY, {});
    const set = (id, v) => { if (v != null && $(id)) $(id).value = v; };
    set("cl-status", f.status);
    set("cl-role", f.role);
    set("cl-sort", f.sort);
    const off = new Set(f.plats || []);
    document.querySelectorAll(".cl-plat").forEach((b) => { b.checked = !off.has(b.value); });
  }

  /**
   * Credits list table: GET /api/admin/credits/checklist?<filters> → {rows, count, unticked, total,
   * enabled}. A tick POSTs /api/admin/credits/checklist/tick {keys, done}; rows are keyed by r.key.
   */
  async function loadCreditsList() {
    if (!$("cl-table")) return;
    const f = clFilters();
    let data;
    try {
      data = await api("/api/admin/credits/checklist?" + paidQuery(f).toString());
    } catch (e) {
      $("cl-msg").textContent = String(e.message || e);
      return;
    }
    renderCreditsOnOff(!!data.enabled);
    const ticked = data.count - data.unticked;
    $("cl-totals").innerHTML = data.count
      ? `<b>${data.count}</b> in the credits · <b>${ticked}</b> ticked · <b>${data.unticked}</b> to go` +
        (data.total !== data.count ? ` · ${data.total} match these filters` : "")
      : "";
    const tb = $("cl-table").querySelector("tbody");
    tb.innerHTML = "";
    for (const r of data.rows) {
      const tr = document.createElement("tr");
      tr.dataset.key = r.key;
      if (r.ticked) tr.classList.add("paid-done");
      const avatar = r.avatar_url ? `<img src="${escapeHtml(r.avatar_url)}" alt="" loading="lazy" referrerpolicy="no-referrer" />` : "";
      const roles = (r.roles || []).map((x) => `<span class="cl-role">${escapeHtml(CL_ROLES[x] || x)}</span>`).join("");
      const job = r.job ? `<span class="cl-job">${escapeHtml(r.job)}</span>` : "";
      const name = r.display_name || r.username;
      const login = r.username && r.username.toLowerCase() !== name.toLowerCase()
        ? ` <span class="muted">@${escapeHtml(r.username)}</span>` : "";
      tr.innerHTML =
        `<td><input type="checkbox" class="cl-tick" ${r.ticked ? "checked" : ""} aria-label="Ticked" /></td>` +
        `<td><span class="paid-who">${avatar}<span${/^#[0-9a-f]{3,8}$/i.test(r.color || "") ? ` style="color:${r.color}"` : ""}>${escapeHtml(name)}</span>${login}</span></td>` +
        `<td><span class="plat-chip ${escapeHtml(r.platform)}">${escapeHtml(PLAT_NAMES[r.platform] || r.platform)}</span></td>` +
        `<td>${job}${roles}</td>` +
        `<td class="cl-num">${r.messages || 1}</td>` +
        `<td>${fmtTime(r.first_seen)}</td>` +
        `<td>${fmtTime(r.last_seen)}</td>`;
      tb.appendChild(tr);
    }
    tb.querySelectorAll(".cl-tick").forEach((box) => {
      box.onchange = async () => {
        clBusyUntil = Date.now() + 2500;
        const tr = box.closest("tr");
        tr.classList.toggle("paid-done", box.checked);
        try {
          await api("/api/admin/credits/checklist/tick", { method: "POST", body: JSON.stringify({ keys: [tr.dataset.key], done: box.checked }) });
        } catch (e) {
          box.checked = !box.checked;
          tr.classList.toggle("paid-done", box.checked);
          $("cl-msg").textContent = String(e.message || e);
        }
      };
    });
    const empty = $("cl-empty");
    empty.hidden = data.rows.length > 0;
    if (!data.rows.length) {
      empty.textContent = !data.count
        ? "Nobody in the credits yet. Names show up here as people chat while credits are on."
        : !document.querySelectorAll(".cl-plat:checked").length
          ? "No platform is ticked."
          : $("cl-status").value === "open" && !f.q && !f.role && !f.platforms
            ? "Everyone is ticked. Nice."
            : "Nobody matches these filters.";
    }
    if (data.total > data.rows.length) {
      empty.hidden = false;
      empty.textContent = `Showing ${data.rows.length} of ${data.total}. Narrow the filters, or Download CSV for all of them.`;
    }
  }

  /** Credits list page: wires the filters once, Tick / Untick all shown (.../checklist/tick {filters}) and CSV (.../checklist.csv). */
  function initCreditsListTab() {
    if (!clReady) {
      clReady = true;
      restoreClFilters();
      const again = () => { saveClFilters(); loadCreditsList(); };
      ["cl-status", "cl-role", "cl-sort"].forEach((id) => { $(id).onchange = again; });
      document.querySelectorAll(".cl-plat").forEach((b) => { b.onchange = again; });
      let typing = 0;
      $("cl-q").oninput = () => { clearTimeout(typing); typing = setTimeout(again, 350); };
      const tickAll = async (done) => {
        const f = clFilters();
        try {
          const res = await api("/api/admin/credits/checklist/tick", { method: "POST", body: JSON.stringify({ filters: f, done }) });
          $("cl-msg").textContent = `${done ? "Ticked" : "Unticked"} ${res.changed}.`;
          loadCreditsList();
        } catch (e) {
          $("cl-msg").textContent = String(e.message || e);
        }
      };
      $("cl-tick-all").onclick = () => tickAll(true);
      $("cl-untick-all").onclick = () => tickAll(false);
      $("cl-export").onclick = async () => {
        $("cl-msg").textContent = "Preparing the file…";
        try {
          await downloadFile("/api/admin/credits/checklist.csv?" + paidQuery(clFilters()).toString(), "credits-list.csv");
          $("cl-msg").textContent = "Downloaded.";
        } catch (e) {
          $("cl-msg").textContent = "Download failed: " + readableActionError(e);
        }
      };
    }
    loadCreditsList();
  }

  // New chatters show up while the tab is open
  setInterval(() => {
    if ($("tab-creditslist") && $("tab-creditslist").classList.contains("active") && document.visibilityState === "visible") {
      if (Date.now() > clBusyUntil && !document.activeElement?.closest?.("#cl-table")) loadCreditsList();
    }
  }, 5000);

  // ------------------------------------------------------------------
  // Credits page (tab credits): on/off, play controls, look (CreditsStyleEditor from
  // /overlay/credits-editor.js), cast pins. /api/admin/credits/..., live roster over /ws?credits=1.
  // ------------------------------------------------------------------

  let creditsPlay = { playing: true, mode: "loop" };
  let creditsEditorReady = false;

  /** PUT /api/admin/credits/theme. persist false while editing (shows on the overlays), true on Save. */
  async function pushCreditsTheme(theme, persist) {
    await api("/api/admin/credits/theme", {
      method: "PUT",
      body: JSON.stringify({ ...theme, persist: !!persist }),
    });
  }

  // The preview renders at 1920x1080 and is scaled down, so it (and the run time estimate) match the stream.
  function fitCreditsPreview() {
    const iframe = $("crd-preview");
    const box = iframe && iframe.parentElement;
    if (!box || box.dataset.fitted) return;
    box.dataset.fitted = "1";
    const fit = () => {
      if (box.clientWidth) box.style.setProperty("--crd-scale", String(box.clientWidth / 1920));
    };
    if (window.ResizeObserver) new ResizeObserver(fit).observe(box);
    fit();
  }

  /**
   * Mount the credits look editor (CreditsStyleEditor, /overlay/credits-editor.js) once. It calls back
   * here: every change, Save, a cast style pick (PUT /api/admin/credits/cast/style), Restart, and
   * estimate() reads the run time from the preview frame.
   */
  function mountCreditsEditor() {
    fitCreditsPreview();
    if (creditsEditorReady || !window.CreditsStyleEditor || !$("crd-style-editor")) return;
    CreditsStyleEditor.mount($("crd-style-editor"), {
      onChange: (theme) => {
        pushCreditsTheme(theme, false).catch((e) => {
          const st = document.querySelector("#cs-status");
          if (st) st.textContent = String(e.message || e);
        });
      },
      onSave: async (theme) => {
        await pushCreditsTheme(theme, true);
      },
      onStyleChange: async (styleId) => {
        try {
          await api("/api/admin/credits/cast/style", {
            method: "PUT",
            body: JSON.stringify({ style_id: styleId }),
          });
        } catch (e) {
          const st = document.querySelector("#cs-status");
          if (st) st.textContent = String(e.message || e);
        }
      },
      onRestart: () => crdPlay({ playing: true, restart: true }),
      estimate: () => {
        const win = $("crd-preview") && $("crd-preview").contentWindow;
        return win && win.__credits && win.__credits.estimate ? win.__credits.estimate() : null;
      },
    });
    creditsEditorReady = true;
  }

  function fillCreditsTheme(t) {
    mountCreditsEditor();
    if (window.CreditsStyleEditor) CreditsStyleEditor.fill(t || {});
  }

  /** The names collected so far (roster from /api/admin/credits or the credits_roster socket message). */
  function renderCreditsRoster(r) {
    r = r || {};
    if ($("live-crd-count")) $("live-crd-count").textContent = (r.count || 0) + " names";
    if ($("crd-count-line")) {
      $("crd-count-line").textContent =
        "Unique chatters: " + (r.count || 0) +
        (r.by_platform
          ? " · " + Object.entries(r.by_platform).map(([k, v]) => k + " " + v).join(" · ")
          : "");
    }
    const list = $("crd-list");
    if (!list) return;
    const rows = r.chatters || [];
    list.innerHTML = rows.length
      ? rows
          .map((c) => {
            const tags = [
              c.is_mod ? "mod" : "",
              c.is_vip ? "vip" : "",
              c.is_subscriber ? "sub" : "",
              c.is_paid ? "paid" : "",
            ].filter(Boolean).join(" · ");
            const msgs = (c.messages || 1) + " msg" + ((c.messages || 1) === 1 ? "" : "s");
            return `<div class="crd-row${c.is_mod ? " is-mod" : ""}">` +
              `${c.is_mod ? "★ " : ""}${escapeHtml(c.display_name)} ` +
              `<span class="muted">${escapeHtml(c.platform)} · ${msgs}${tags ? " · " + escapeHtml(tags) : ""}` +
              `${c.job ? " · " + escapeHtml(c.job) : ""}</span></div>`;
          })
          .join("")
      : "<div>No chatters yet — enable credits and chat, or add a test name.</div>";
  }

  // Credits on/off as Core last said (null = not known yet)
  let creditsEnabled = null;
  function renderCreditsOnOff(enabled) {
    if (typeof enabled === "boolean") creditsEnabled = enabled;
    for (const id of ["crd-off", "live-crd-off", "cl-off"]) {
      if ($(id)) $(id).hidden = creditsEnabled !== false;
    }
    // Live controls only shows the credits buttons while credits are on (turn them on on End credits)
    if ($("live-crd-card")) $("live-crd-card").hidden = creditsEnabled === false;
    renderCreditsPlay();
  }
  document.addEventListener("click", async (ev) => {
    const btn = ev.target.closest(".crd-turn-on");
    if (!btn) return;
    btn.disabled = true;
    try {
      const res = await api("/api/admin/credits/enabled", { method: "PUT", body: JSON.stringify({ enabled: true }) });
      if ($("crd-enabled")) $("crd-enabled").checked = !!res.enabled;
      renderCreditsOnOff(!!res.enabled);
    } catch (e) {
      setStatus("Credits: " + readableActionError(e), false);
    } finally {
      btn.disabled = false;
    }
  });

  /** Play state text and Play / Pause labels on the Credits and Live pages; p is merged into creditsPlay. */
  function renderCreditsPlay(p) {
    creditsPlay = { ...creditsPlay, ...(p || {}) };
    if (p && typeof p.credits_enabled === "boolean" && p.credits_enabled !== creditsEnabled) {
      renderCreditsOnOff(p.credits_enabled);
      return;
    }
    const mode = { loop: "Looping", once: "Play once", hold: "Holding still", clear: "Play once, then clear" }[creditsPlay.mode] || creditsPlay.mode;
    // while off, say so instead of "Looping": the roll only has the names it already had
    const text = creditsEnabled === false
      ? "Off: no names are being collected."
      : (creditsPlay.playing === false ? "Paused · " : "") + mode +
        (creditsPlay.freeze ? " · list frozen" : " · live list");
    if ($("crd-play-state")) $("crd-play-state").textContent = text;
    if ($("live-crd-state")) $("live-crd-state").textContent = text;
    const label = creditsPlay.playing === false ? "Play" : "Pause";
    if ($("crd-pause")) $("crd-pause").textContent = label;
    if ($("live-crd-pause")) $("live-crd-pause").textContent = label;
  }

  // Live roster / play state while the Credits tab is open (same socket the overlay uses).
  let creditsWs = null;
  function connectCreditsWs() {
    if (creditsWs) return;
    const proto = location.protocol === "https:" ? "wss" : "ws";
    try {
      creditsWs = new WebSocket(`${proto}://${location.host}/ws?credits=1`);
    } catch (e) {
      creditsWs = null;
      return;
    }
    creditsWs.onmessage = (ev) => {
      let msg;
      try {
        msg = JSON.parse(ev.data);
      } catch (e) {
        return;
      }
      if (msg.type === "credits_roster") renderCreditsRoster(msg.data);
      else if (msg.type === "credits_play") renderCreditsPlay(msg.data);
    };
    creditsWs.onclose = () => {
      creditsWs = null;
      setTimeout(connectCreditsWs, 3000);
    };
  }

  /** Credits page: GET /api/admin/credits → {enabled, theme, play, roster, cast}. Loads once unless force. */
  async function initCreditsTab(force) {
    if (!$("tab-credits")) return;
    if ($("tab-credits").dataset.ready && !force) return;
    try {
      const data = await api("/api/admin/credits");
      $("tab-credits").dataset.ready = "1";
      if ($("crd-enabled")) $("crd-enabled").checked = !!data.enabled;
      fillCreditsTheme(data.theme);
      creditsEnabled = !!data.enabled;
      renderCreditsOnOff();
      renderCreditsPlay(data.play);
      renderCreditsRoster(data.roster);
      connectCreditsWs();
      const cast = data.cast || {};
      if (window.CreditsStyleEditor) {
        CreditsStyleEditor.setStyles(cast.styles || [], cast.style_id);
      }
      if ($("crd-cmd-perm")) $("crd-cmd-perm").value = cast.command_permission || "mod";
      const pins = $("crd-pins");
      if (pins) {
        pins.innerHTML = (cast.overrides || []).map((p) =>
          `${escapeHtml(p.platform)}:${escapeHtml(p.username)} — ${escapeHtml(p.job)}`
        ).join("<br>") || "No pins";
      }
      const iframe = $("crd-preview");
      if (iframe) iframe.src = "/overlay/credits.html?t=" + Date.now();
    } catch (e) {
      if ($("crd-enable-status")) $("crd-enable-status").textContent = String(e.message || e);
    }
  }

  if ($("crd-enable-save")) {
    $("crd-enable-save").onclick = async () => {
      try {
        const res = await api("/api/admin/credits/enabled", {
          method: "PUT",
          body: JSON.stringify({ enabled: $("crd-enabled").checked }),
        });
        $("crd-enable-status").textContent = res.enabled ? "On" : "Off";
        renderCreditsOnOff(!!res.enabled);
      } catch (e) {
        $("crd-enable-status").textContent = String(e.message || e);
      }
    };
  }
  if ($("crd-copy")) {
    $("crd-copy").onclick = () => copyWithFeedback($("crd-copy"), location.origin + "/overlay/credits.html");
  }
  /** POST /api/admin/credits/play with {playing, mode (loop | once | hold | clear), freeze, restart}. */
  async function crdPlay(body) {
    // also pressed from Live controls mid-stream: never fail silently
    try {
      const res = await api("/api/admin/credits/play", { method: "POST", body: JSON.stringify(body) });
      renderCreditsPlay(res);
      return res;
    } catch (e) {
      const text = "Credits: " + readableActionError(e);
      for (const id of ["crd-play-state", "live-crd-state"]) {
        if ($(id)) $(id).textContent = text;
      }
      setStatus(text, false);
      return null;
    }
  }
  if ($("crd-roll")) $("crd-roll").onclick = () => crdPlay({ playing: true, mode: "loop", freeze: true, restart: true });
  if ($("crd-live")) $("crd-live").onclick = () => crdPlay({ freeze: false, playing: true });
  if ($("crd-loop")) $("crd-loop").onclick = () => crdPlay({ mode: "loop", playing: true, restart: true });
  if ($("crd-once")) $("crd-once").onclick = () => crdPlay({ mode: "once", playing: true, freeze: true, restart: true });
  if ($("crd-hold")) $("crd-hold").onclick = () => crdPlay({ mode: "hold", playing: true });
  if ($("crd-once-clear")) {
    $("crd-once-clear").onclick = () => crdPlay({ mode: "clear", playing: true, freeze: true, restart: true });
  }
  if ($("crd-restart")) $("crd-restart").onclick = () => crdPlay({ playing: true, restart: true });
  if ($("crd-csv")) {
    $("crd-csv").onclick = async () => {
      try {
        await downloadFile("/api/admin/credits/roster.csv", "chatters.csv");
      } catch (e) {
        if ($("crd-play-state")) $("crd-play-state").textContent = "Download failed: " + readableActionError(e);
      }
    };
  }
  if ($("crd-pause")) $("crd-pause").onclick = () => crdPlay({ playing: creditsPlay.playing === false });
  if ($("crd-reset")) {
    $("crd-reset").onclick = async () => {
      if (!confirm("Clear unique chatters for this session?")) return;
      try {
        await api("/api/admin/credits/reset", { method: "POST", body: "{}" });
        initCreditsTab(true);
      } catch (e) {
        if ($("crd-play-state")) $("crd-play-state").textContent = "Clear failed: " + readableActionError(e);
      }
    };
  }
  if ($("crd-seed")) {
    $("crd-seed").onclick = async () => {
      await api("/api/admin/credits/seed", {
        method: "POST",
        body: JSON.stringify({
          username: $("crd-seed-name").value,
          platform: $("crd-seed-plat").value,
        }),
      });
      initCreditsTab(true);
    };
  }
  if ($("crd-style-save")) {
    $("crd-style-save").onclick = async () => {
      try {
        await api("/api/admin/credits/command-permission", {
          method: "PUT",
          body: JSON.stringify({ command_permission: $("crd-cmd-perm").value }),
        });
        $("crd-style-status").textContent = "Saved";
        initCreditsTab(true);
      } catch (e) {
        $("crd-style-status").textContent = String(e.message || e);
      }
    };
  }
  if ($("crd-pin")) {
    $("crd-pin").onclick = async () => {
      await api("/api/admin/credits/cast/pin", {
        method: "POST",
        body: JSON.stringify({
          username: $("crd-pin-name").value,
          platform: $("crd-pin-plat").value,
          job: $("crd-pin-job").value,
        }),
      });
      initCreditsTab(true);
    };
  }
  if ($("crd-unpin")) {
    $("crd-unpin").onclick = async () => {
      await api("/api/admin/credits/cast/pin", {
        method: "POST",
        body: JSON.stringify({
          username: $("crd-pin-name").value,
          platform: $("crd-pin-plat").value,
          clear: true,
        }),
      });
      initCreditsTab(true);
    };
  }



  // ------------------------------------------------------------------
  // Chat games (page "Chat games", tab fun): run the live ones, settings, moods.
  // GET /api/admin/chat_games answers {chat_games (the config block), form (sections + fields to draw),
  // status, prefix, conflicts}; Save = PUT. Buttons with data-fun="feature/action" in index.html
  // POST /api/admin/chat_games/action; the test chat box POSTs .../simulate.
  // ------------------------------------------------------------------
  let funData = null;
  let funTimer = 0;
  let funPrefix = "!";

  /** Status text beside a control; red on errors. */
  function funSay(id, msg, ok = true) {
    const el = $(id);
    if (!el) return;
    el.textContent = msg;
    el.style.color = ok ? "" : "#ff5c5c";
  }

  /** Options typed one per line or split with |. */
  function funLines(text) {
    return String(text || "").split(/\n|\|/).map((x) => x.trim()).filter(Boolean);
  }

  /** Result bars for a poll / prediction board (pct is 0..1). */
  function funBars(lines) {
    return (lines || []).map((l) =>
      `<div class="fun-bar${l.win ? " win" : ""}"><span class="lab">${escapeHtml(l.label)}</span>` +
      `<span class="track"><i style="width:${Math.round((Number(l.pct) || 0) * 100)}%"></i></span>` +
      `<span class="val">${escapeHtml(l.note || String(l.value ?? ""))}</span></div>`
    ).join("");
  }

  /** Seconds → m:ss or h:mm:ss (moment times from the stream start). */
  function funClock(sec) {
    sec = Math.max(0, Math.floor(sec || 0));
    const h = Math.floor(sec / 3600);
    const m = Math.floor((sec % 3600) / 60);
    const s2 = String(sec % 60).padStart(2, "0");
    return h ? `${h}:${String(m).padStart(2, "0")}:${s2}` : `${m}:${s2}`;
  }

  /**
   * Draw the live state (status from /api/admin/chat_games): banner, poll, prediction, trivia, rating,
   * request queue, moments, and the line on Live controls.
   */
  function renderFunStatus(st) {
    if (!st) return;
    const banner = $("fun-banner");
    const chips = [
      pill(!!st.active, st.active ? "Chat games on" : (st.enabled ? "on, but the command group is off" : "Chat games off")),
      pill(!!st.points_enabled, st.points_enabled ? "points on" : "points off"),
      pill(!!st.game_connected, st.game_connected ? "Stream Rooms connected" : "Stream Rooms not connected"),
    ];
    const boards = (st.boards || []).map((b) => escapeHtml(b.title || b.id)).join(" · ");
    if (banner) {
      banner.innerHTML = `<div class="live-chips">${chips.join("")}</div>` +
        `<div class="live-metrics"><span>Commands <strong>${(st.stats || {}).commands || 0}</strong></span>` +
        `<span>Combos <strong>${(st.stats || {}).combos || 0}</strong></span>` +
        `<span>Hype <strong>${(st.hype || {}).people || 0} chatting · level ${(st.hype || {}).level || 0}</strong></span>` +
        `<span class="muted">${boards ? "On screen: " + boards : "Nothing on screen"}</span></div>`;
    }
    const live = $("live-fun-state");
    if (live) live.textContent = !st.active ? "Off" : (boards ? "On screen: " + (st.boards || []).map((b) => b.title || b.id).join(" · ") : "Nothing on screen");
    // poll
    const poll = st.poll || {};
    funSay("fun-poll-state", poll.open ? "running" : "");
    const pollBoard = (st.boards || []).find((b) => b.id === "poll");
    if ($("fun-poll-view")) $("fun-poll-view").innerHTML = pollBoard ? funBars(pollBoard.lines) : "";
    // prediction
    const pr = st.predict || {};
    funSay("fun-pred-state", pr.open ? pr.state : "");
    const sel = $("fun-pred-win");
    if (sel) {
      const want = (pr.options || []).map((o, i) => `<option value="${i + 1}">${escapeHtml(o)}</option>`).join("");
      if (sel.dataset.sig !== want) {
        sel.innerHTML = want || '<option value="">winner…</option>';
        sel.dataset.sig = want;
      }
    }
    const prBoard = (st.boards || []).find((b) => b.id === "predict");
    if ($("fun-pred-view")) $("fun-pred-view").innerHTML = prBoard ? funBars(prBoard.lines) : "";
    // trivia / rating
    const tr = st.trivia || {};
    funSay("fun-trivia-state", (tr.open ? "asked: " + tr.question : "") + ` (${tr.bank || 0} questions)`);
    const rt = st.rate || {};
    funSay("fun-rate-state", rt.open ? `open · ${rt.average}/10 from ${rt.votes}` : "");
    if ($("fun-rate-history")) {
      $("fun-rate-history").innerHTML = (rt.history || []).map((r) =>
        `<li>${escapeHtml(r.title || "(untitled)")} — <strong>${Number(r.avg).toFixed(1)}</strong>/10 · ${r.votes} votes</li>`).join("");
    }
    // requests
    const q = (st.request || {}).queue || [];
    funSay("fun-req-count", q.length ? `${q.length} waiting` : "empty");
    const rb = $("fun-req-table") && $("fun-req-table").querySelector("tbody");
    if (rb) {
      rb.innerHTML = q.map((r, i) => {
        const link = r.url ? `<a href="${escapeHtml(r.url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(r.text)}</a>` : escapeHtml(r.text);
        return `<tr><td>${i + 1}${r.bumped ? " ⬆" : ""}</td><td>${link}</td><td>${escapeHtml((r.by || {}).display_name || "")}</td>` +
          `<td><button data-fun-req="played" data-id="${escapeHtml(r.id)}">Played</button> ` +
          `<button data-fun-req="remove" data-id="${escapeHtml(r.id)}">Remove</button></td></tr>`;
      }).join("") || '<tr><td colspan="4" class="muted">No requests</td></tr>';
    }
    // moments
    const moms = (st.moment || {}).moments || [];
    funSay("fun-mom-count", moms.length ? `${moms.length} shown` : "");
    const mb = $("fun-mom-table") && $("fun-mom-table").querySelector("tbody");
    if (mb) {
      mb.innerHTML = moms.map((m) =>
        `<tr><td><strong>${funClock(m.offset)}</strong></td><td>${new Date(m.ts * 1000).toLocaleString()}</td>` +
        `<td>${m.count} (${escapeHtml((m.users || []).join(", "))})</td><td>${escapeHtml(m.note || "")}</td></tr>`
      ).join("") || '<tr><td colspan="4" class="muted">No moments yet — chat types !clip</td></tr>';
    }
    if ($("fun-stream")) {
      const s2 = st.stream;
      $("fun-stream").textContent = s2 ? `Stream #${s2.id}, started ${new Date(s2.started * 1000).toLocaleString()}` : "No stream yet (starts with the first chat line).";
    }
  }

  /**
   * One settings control from the form description Core sends (f.kind bool / select / list / number /
   * command / text). The id fun-f-<section>-<key> is what readFunForm() reads back.
   */
  function funFieldHtml(sec, f, val) {
    const id = `fun-f-${sec.id}-${f.key}`;
    const help = f.hint ? ` <span class="field-help">${escapeHtml(f.hint)}</span>` : "";
    if (f.kind === "bool") {
      return `<label class="check"><input type="checkbox" id="${id}" ${val ? "checked" : ""} /> ${escapeHtml(f.label)}</label>`;
    }
    if (f.kind === "select") {
      const opts = (f.options || []).map((o) => `<option ${o === val ? "selected" : ""}>${escapeHtml(o)}</option>`).join("");
      return `<label>${escapeHtml(f.label)}${help}<select id="${id}">${opts}</select></label>`;
    }
    if (f.kind === "list") {
      return `<label>${escapeHtml(f.label)}${help}<input id="${id}" type="text" value="${escapeHtml((val || []).join(", "))}" /></label>`;
    }
    const type = f.kind === "number" ? "number" : "text";
    const shown = f.kind === "command" ? funPrefix + (val || "") : (val ?? "");
    return `<label>${escapeHtml(f.label)}${help}<input id="${id}" type="${type}" step="any" value="${escapeHtml(String(shown))}" /></label>`;
  }

  /** Draw the settings: one card per section of funData.form, values from funData.chat_games. */
  function renderFunForm() {
    const cfg = funData.chat_games;
    $("fun-enabled").checked = !!cfg.enabled;
    $("fun-replies").checked = !!cfg.replies;
    $("fun-hold").value = cfg.board_hold_sec;
    $("fun-form").innerHTML = (funData.form || []).map((sec) => {
      const block = cfg[sec.id] || {};
      const pts = sec.needs_points ? ' <span class="pill-tag">points</span>' : "";
      return `<fieldset class="cfg-card"><legend>${escapeHtml(sec.title)}${pts}</legend>` +
        `<label class="check"><input type="checkbox" id="fun-f-${sec.id}-enabled" ${block.enabled ? "checked" : ""} /> On</label>` +
        `<p class="hint">${escapeHtml(sec.about || "")}</p>` +
        (sec.fields || []).map((f) => funFieldHtml(sec, f, block[f.key])).join("") + "</fieldset>";
    }).join("");
    const conf = funData.conflicts || [];
    const cb = $("fun-conflicts");
    if (cb) {
      cb.hidden = !conf.length;
      cb.innerHTML = conf.map((c) => `<div><code>${escapeHtml(funPrefix + c.token)}</code> (${escapeHtml(c.feature)}) is taken by the ${escapeHtml(c.winner)} — rename one of them.</div>`).join("");
    }
    renderFunMoods();
    try { buildSearchIndex(); } catch (_) { /* search index is optional */ }
  }

  /** The form back to a chat_games block (a copy of the loaded one, so keys not on the form stay). Commands are kept without the prefix. */
  function readFunForm() {
    const cfg = JSON.parse(JSON.stringify(funData.chat_games));
    cfg.enabled = $("fun-enabled").checked;
    cfg.replies = $("fun-replies").checked;
    cfg.board_hold_sec = Number($("fun-hold").value) || 12;
    (funData.form || []).forEach((sec) => {
      const block = cfg[sec.id] || (cfg[sec.id] = {});
      const on = $(`fun-f-${sec.id}-enabled`);
      if (on) block.enabled = on.checked;
      (sec.fields || []).forEach((f) => {
        const el = $(`fun-f-${sec.id}-${f.key}`);
        if (!el) return;
        if (f.kind === "bool") block[f.key] = el.checked;
        // an emptied number box keeps the saved value (block is a copy of the loaded one) instead of saving 0
        // (BUGS_NOTICED 2026-10-19 "clearing a number box saves 0"); a typed 0 still saves 0
        else if (f.kind === "number") { if (String(el.value).trim() !== "" && Number.isFinite(Number(el.value))) block[f.key] = Number(el.value); }
        else if (f.kind === "list") block[f.key] = el.value.split(",").map((x) => x.trim()).filter(Boolean);
        else if (f.kind === "command") block[f.key] = el.value.trim().replace(/^!+/, "").replace(new RegExp("^" + funPrefix.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")), "");
        else block[f.key] = el.value;
      });
    });
    cfg.combos.moods = readFunMoods();
    return cfg;
  }

  /** Emote combo moods (chat_games.combos.moods): emotes / emoji that set off effects. readFunMoods() throws on bad effects JSON. */
  function renderFunMoods() {
    const host = $("fun-moods");
    if (!host) return;
    const moods = funData.chat_games.combos.moods || [];
    host.innerHTML = moods.map((m, i) =>
      `<fieldset class="cfg-card fun-mood" data-i="${i}"><legend>` +
      `<input type="text" class="fm-label" value="${escapeHtml(m.label)}" /></legend>` +
      `<label class="check"><input type="checkbox" class="fm-on" ${m.enabled ? "checked" : ""} /> On</label>` +
      `<input type="hidden" class="fm-id" value="${escapeHtml(m.id)}" />` +
      `<label>Emotes <span class="field-help">comma separated</span><textarea class="fm-emotes" rows="3">${escapeHtml((m.emotes || []).join(", "))}</textarea></label>` +
      `<label>Emoji <input type="text" class="fm-emoji" value="${escapeHtml((m.emoji || []).join(" "))}" /></label>` +
      `<label>Effects <span class="field-help">[{"effect": "...", "params": {...}}]</span>` +
      `<textarea class="fm-effects" rows="4" spellcheck="false">${escapeHtml(JSON.stringify(m.effects || []))}</textarea></label>` +
      `<button type="button" class="danger fm-del">Remove mood</button></fieldset>`
    ).join("");
    host.querySelectorAll(".fm-del").forEach((b) => {
      b.onclick = () => {
        const i = Number(b.closest(".fun-mood").dataset.i);
        funData.chat_games.combos.moods = readFunMoods().filter((_, j) => j !== i);
        renderFunMoods();
      };
    });
  }

  function readFunMoods() {
    const out = [];
    document.querySelectorAll("#fun-moods .fun-mood").forEach((fs) => {
      let effects = [];
      try {
        effects = JSON.parse(fs.querySelector(".fm-effects").value || "[]");
      } catch (e) {
        throw new Error(`Effects for "${fs.querySelector(".fm-label").value}" aren't valid JSON`);
      }
      out.push({
        id: fs.querySelector(".fm-id").value || fs.querySelector(".fm-label").value,
        label: fs.querySelector(".fm-label").value,
        enabled: fs.querySelector(".fm-on").checked,
        emotes: fs.querySelector(".fm-emotes").value.split(",").map((x) => x.trim()).filter(Boolean),
        emoji: fs.querySelector(".fm-emoji").value.split(/[\s,]+/).map((x) => x.trim()).filter(Boolean),
        effects,
      });
    });
    return out;
  }

  /** GET /api/admin/chat_games, then the status again every 3 s while Chat games or Live controls is open. */
  async function loadFun() {
    try {
      funData = await api("/api/admin/chat_games");
      funPrefix = funData.prefix || "!";
      renderFunForm();
      renderFunStatus(funData.status);
      funSay("fun-status", "");
    } catch (e) {
      funSay("fun-status", String(e.message || e), false);
      if ($("fun-banner")) $("fun-banner").innerHTML = `<span class="muted">${escapeHtml(String(e.message || e))}</span>`;
    }
    if (funTimer) clearInterval(funTimer);
    funTimer = setInterval(async () => {
      const onFun = $("tab-fun") && $("tab-fun").classList.contains("active");
      const onLive = $("tab-live") && $("tab-live").classList.contains("active");
      if (!onFun && !onLive) {
        clearInterval(funTimer);
        funTimer = 0;
        return;
      }
      try {
        const d = await api("/api/admin/chat_games");
        funData.status = d.status;
        renderFunStatus(d.status);
      } catch (_) { /* keep the last view */ }
    }, 3000);
  }

  /** PUT /api/admin/chat_games {chat_games}. */
  async function saveFun(statusId) {
    try {
      const cfg = readFunForm();
      const r = await api("/api/admin/chat_games", { method: "PUT", body: JSON.stringify({ chat_games: cfg }) });
      funData.chat_games = r.chat_games;
      funData.conflicts = r.conflicts;
      renderFunForm();
      renderFunStatus(r.status);
      funSay(statusId, r.message || "Saved");
    } catch (e) {
      funSay(statusId, String(e.message || e), false);
    }
  }

  /** POST /api/admin/chat_games/action {feature, action, ...extra}. */
  async function funAction(feature, action, extra = {}) {
    try {
      const r = await api("/api/admin/chat_games/action", {
        method: "POST",
        body: JSON.stringify({ feature, action, ...extra }),
      });
      if (r.status) renderFunStatus(r.status);
      if (r.ok === false) funSay("fun-test-status", r.message || r.error || "Didn't work", false);
      return r;
    } catch (e) {
      funSay("fun-test-status", String(e.message || e), false);
      return null;
    }
  }

  /** The extra fields an action needs, from the inputs beside its button (key = the data-fun value). */
  function funExtra(key) {
    if (key === "poll/open") {
      const sec = $("fun-poll-sec").value;
      return { question: $("fun-poll-q").value, options: funLines($("fun-poll-opts").value), seconds: sec === "" ? null : Number(sec) };
    }
    if (key === "predict/open") return { question: $("fun-pred-q").value, options: funLines($("fun-pred-opts").value) };
    if (key === "predict/win") return { option: $("fun-pred-win").value };
    if (key === "rate/open") return { title: $("fun-rate-title").value };
    return {};
  }

  // One click handler for the Live / Chat games buttons: data-stage = the Stream Rooms curtain
  // (POST /api/admin/stage), data-fun = a chat game action, data-fun-req = the request queue,
  // data-fun-crowd = a few test chatters send the same line.
  document.addEventListener("click", async (ev) => {
    const stageBtn = ev.target.closest("[data-stage]");
    if (stageBtn) {
      try {
        await api("/api/admin/stage", { method: "POST", body: JSON.stringify({ action: "curtain", value: stageBtn.dataset.stage }) });
        if ($("live-stage-msg")) $("live-stage-msg").textContent = "Sent: " + stageBtn.textContent.trim();
        setTimeout(loadLiveStatus, 800);
        setTimeout(loadRoomsCard, 800);
      } catch (e) {
        if ($("live-stage-msg")) $("live-stage-msg").textContent = String(e.message || e);
      }
      return;
    }
    const btn = ev.target.closest("[data-fun]");
    if (btn) {
      const key = btn.dataset.fun;
      if (key === "stream/new" &&
          !confirm("Start a new stream now?\n\nStreaks, !claim and moment times start counting again from now. Only do this if you went live again before chat had been quiet for the streak gap.")) return;
      if ((key.endsWith("/clear") || key === "predict/cancel") && !confirm("Sure? " + btn.textContent.trim())) return;
      const [feature, action] = key.split("/");
      await funAction(feature, action, funExtra(key));
      return;
    }
    const req = ev.target.closest("[data-fun-req]");
    if (req) {
      await funAction("request", req.dataset.funReq, { id: req.dataset.id });
      return;
    }
    const crowd = ev.target.closest("[data-fun-crowd]");
    if (crowd) {
      const names = ["TestAva", "TestBen", "TestCleo", "TestDev", "TestEmi"];
      const n = crowd.dataset.funCrowd === "!launch" ? 5 : 3;
      for (let i = 0; i < n; i++) await funSimulate(names[i], crowd.dataset.funCrowd, false);
    }
  });

  /** POST /api/admin/chat_games/simulate: a pretend chat line, handled like a real one. */
  async function funSimulate(user, message, mod) {
    try {
      const r = await api("/api/admin/chat_games/simulate", {
        method: "POST",
        body: JSON.stringify({ username: user, message, platform: $("fun-test-plat").value, is_mod: mod }),
      });
      renderFunStatus(r.status);
      funSay("fun-test-status", `Sent as ${user}: ${message}`);
    } catch (e) {
      funSay("fun-test-status", String(e.message || e), false);
    }
  }

  if ($("fun-test-send")) {
    const send = () => {
      const msg = $("fun-test-msg").value.trim();
      if (msg) funSimulate($("fun-test-user").value.trim() || "TestViewer", msg, $("fun-test-mod").checked);
    };
    $("fun-test-send").onclick = send;
    $("fun-test-msg").addEventListener("keydown", (e) => { if (e.key === "Enter") send(); });
  }
  if ($("fun-save")) $("fun-save").onclick = () => saveFun("fun-status");
  if ($("fun-save-moods")) $("fun-save-moods").onclick = () => saveFun("fun-moods-status");
  if ($("fun-reload")) $("fun-reload").onclick = loadFun;
  if ($("fun-add-mood")) {
    $("fun-add-mood").onclick = () => {
      try {
        const moods = readFunMoods();
        moods.push({ id: "mood" + (moods.length + 1), label: "New mood", enabled: true, emotes: [], emoji: [],
          effects: [{ effect: "confetti", params: { count: 80 } }] });
        funData.chat_games.combos.moods = moods;
        renderFunMoods();
      } catch (e) {
        funSay("fun-moods-status", String(e.message || e), false);
      }
    };
  }
  if ($("fun-mom-csv")) {
    $("fun-mom-csv").onclick = async () => {
      try {
        const res = await fetch("/api/admin/chat_games/moments.csv", { headers: headers() });
        if (!res.ok) throw new Error((await res.text()) || res.statusText);
        const blob = await res.blob();
        const a = document.createElement("a");
        a.href = URL.createObjectURL(blob);
        a.download = "moments.csv";
        document.body.appendChild(a);
        a.click();
        setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
      } catch (e) {
        funSay("fun-mom-count", String(e.message || e), false);
      }
    };
  }

  // ------------------------------------------------------------------
  // Page save bar: one "Save changes" bar on every page that has settings.
  // Each section below is a block of settings with its own existing Save button (or save function);
  // the bar tracks which sections have unsaved edits and saves them all, Ctrl/Cmd+S included.
  // The sections' own buttons keep working and clear the "unsaved" mark too. Run / test / action
  // fields (poll question, test chat, alert test, tester, grant shares ...) are not sections.
  // ------------------------------------------------------------------
  var PAGE_SAVER = null;

  // "Reload from disk" buttons throw away what you typed: ask first when something is unsaved.
  // (Capture phase, so a Cancel stops the button's own handler.)
  const RELOAD_BUTTONS = {
    "cfg-reload": () => !!($("cfg-savebar") && $("cfg-savebar").classList.contains("dirty")),
    "rx-reload": () => sectionDirty((s) => s.reload === "rx-reload"),
    "grp-reload": () => sectionDirty((s) => s.reload === "grp-reload"),
    "cmd-reload": () => sectionDirty((s) => s.reload === "cmd-reload") || !!(PAGE_SAVER && PAGE_SAVER.cmdFormEdited),
    "fun-reload": () => sectionDirty((s) => s.page === "fun"),
  };
  function sectionDirty(match) {
    return !!(PAGE_SAVER && PAGE_SAVER.sections.some((s) => s.dirty && match(s)));
  }
  document.addEventListener("click", (ev) => {
    const btn = ev.target && ev.target.closest && ev.target.closest("button");
    const check = btn && RELOAD_BUTTONS[btn.id];
    if (!check || !check()) return;
    if (confirm("You have unsaved changes here. Reload from disk and throw them away?")) return;
    ev.stopImmediatePropagation();
    ev.preventDefault();
  }, true);

  /** Leaving `tabId`'s page for another one: ask first if the current page has unsaved edits. */
  function pageCanLeave(nextTab) {
    const cur = document.querySelector(".panel.active");
    const here = cur ? cur.id.replace(/^tab-/, "") : "";
    if (!here || here === nextTab) return true;
    const names = pageUnsavedNames(here);
    if (!names.length) return true;
    const ok = confirm(
      "Unsaved changes on this page: " + names.join(", ") + ".\n\n" +
      "OK = leave without saving (they'll be lost).\nCancel = stay here and save first."
    );
    if (ok) pageDiscard(here);
    return ok;
  }

  /** Names of the blocks with unsaved edits on a page (for the leave warning). */
  function pageUnsavedNames(page) {
    const out = [];
    if (page === "config" && $("cfg-savebar") && $("cfg-savebar").classList.contains("dirty")) out.push("config.yaml settings");
    if (!PAGE_SAVER) return out;
    PAGE_SAVER.sections.forEach((s) => {
      if (s.page === page && s.dirty && !out.includes(s.name)) out.push(s.name);
    });
    return out;
  }

  /** Drop a page's unsaved marks once the person chose to leave without saving. */
  function pageDiscard(page) {
    if (!PAGE_SAVER) return;
    PAGE_SAVER.sections.forEach((s) => {
      if (s.page === page) s.dirty = false;
    });
    PAGE_SAVER.render();
  }

  (function setupPageSaver() {
    // Each section: key, page (tab id) + sub (sub-page), name (shown in "Unsaved: ..."); what counts
    // as an edit: fields (input ids) or scope (a container, minus ignore), plus clicks (buttons that
    // change it); button = its own Save button, or save = a function to call instead; reload = its
    // Reload button; group = sections one save covers. A section whose page or button is missing is dropped.
    const sections = [
      { key: "fun-settings", page: "fun", sub: "settings", name: "Chat games settings", group: "fun",
        scope: '#tab-fun .acc[data-sub="settings"]', button: "fun-save" },
      { key: "fun-moods", page: "fun", sub: "moods", name: "Emote combos", group: "fun",
        scope: '#tab-fun .acc[data-sub="moods"]', button: "fun-save-moods" },
      { key: "crd-enable", page: "credits", sub: "run", name: "Credits on/off",
        fields: ["crd-enabled"], button: "crd-enable-save" },
      { key: "crd-look", page: "credits", sub: "style", name: "Credits look",
        scope: "#crd-style-editor", clicks: ".cs-motion, .cs-preset", button: "cs-save",
        save: async () => {
          if (!window.CreditsStyleEditor || !$("cs-save")) return;
          const st = document.querySelector("#cs-status");
          try {
            await pushCreditsTheme(CreditsStyleEditor.collect(), true);
            if (st) st.textContent = "Saved";
          } catch (e) {
            if (st) st.textContent = String(e.message || e);
          }
        } },
      { key: "crd-perm", page: "credits", sub: "movie", name: "!credit permission",
        fields: ["crd-cmd-perm"], button: "crd-style-save" },
      { key: "alert-css", page: "alerts", sub: "look", name: "Alert CSS",
        fields: ["alert-css"], button: "alert-css-save" },
      { key: "chat-css", page: "chatlook", sub: "look", name: "Chat overlay CSS",
        fields: ["chat-css"], button: "chat-css-save" },
      { key: "chat-opts", page: "chatlook", sub: "look", name: "Chat overlay behaviour",
        fields: ["chat-opt-hide", "chat-opt-max", "chat-opt-top", "chat-opt-avatars", "chat-opt-volume", "chat-opt-gap"],
        button: "chat-opt-save" },
      { key: "rf", page: "redflags", sub: "", name: "Red flags",
        fields: ["rf-enabled", "rf-skip-mods", "rf-phrases"], button: "rf-save", save: saveRedFlags },
      { key: "cf", page: "redflags", sub: "", name: "Custom flags", scope: "#cf-list",
        clicks: "#cf-add, .cf-del", button: "cf-save", save: saveCustomFlags },
      { key: "rx", page: "config", sub: "reactions", name: "Reactions",
        scope: "#rx-wrap", ignore: '[id^="rx-test"], #rx-img-name, #rx-img-file',
        clicks: "#rx-add, #rx-del-btn", button: "rx-save", reload: "rx-reload" },
      { key: "grp", page: "config", sub: "groups", name: "Command groups",
        scope: "#cfg-groups-wrap", clicks: "#grp-add, .grp-del", button: "grp-save", reload: "grp-reload" },
      { key: "cmd", page: "config", sub: "commands", name: "Chat commands",
        scope: '#tab-config .acc[data-sub="commands"]', inputMarks: false,
        clicks: "#cmd-add, #cmd-apply, #cmd-delete", button: "cmd-save", reload: "cmd-reload",
        // edits in the command form only count once applied to the list: apply them first
        before: () => {
          if (PAGE_SAVER.cmdFormEdited && $("cmd-apply")) $("cmd-apply").click();
        } },
    ].filter((s) => $("tab-" + s.page) && (s.save || $(s.button)));

    const bars = {};
    PAGE_SAVER = { sections, cmdFormEdited: false, render };

    const inScope = (s, el) => {
      if (!el || !el.closest) return false;
      if (s.fields) return s.fields.includes(el.id);
      const root = document.querySelector(s.scope);
      if (!root || !root.contains(el)) return false;
      if (s.ignore && el.closest(s.ignore)) return false;
      return true;
    };

    function markDirty(s) {
      if (s.dirty) return;
      s.dirty = true;
      render();
    }

    function markClean(sec) {
      sections.forEach((s) => {
        if (s === sec || (sec.group && s.group === sec.group) || s.button === sec.button) s.dirty = false;
      });
      if (sec.key === "cmd") PAGE_SAVER.cmdFormEdited = false;
      const st = bars[sec.page] && bars[sec.page].querySelector(".ps-status");
      if (st) {
        st.textContent = "Saved " + sec.name;
        st.style.color = "";
      }
      render();
    }

    // Only the person's own edits count (form fills from the server don't fire trusted events).
    ["input", "change"].forEach((type) => {
      document.addEventListener(type, (ev) => {
        if (!ev.isTrusted) return;
        const el = ev.target;
        if (el && el.type === "file") return;
        sections.forEach((s) => {
          if (!inScope(s, el)) return;
          if (s.key === "cmd") {
            if ($("cmd-detail") && $("cmd-detail").contains(el)) PAGE_SAVER.cmdFormEdited = true;
            return;
          }
          if (s.inputMarks !== false) markDirty(s);
        });
      }, true);
    });
    document.addEventListener("click", (ev) => {
      if (!ev.isTrusted) return;
      sections.forEach((s) => {
        if (!s.clicks) return;
        const hit = ev.target.closest && ev.target.closest(s.clicks);
        if (hit && inScope(s, hit)) markDirty(s);
      });
    }, true);

    // Runs one section's save. Its own handler shows its status; the call counters say whether it worked.
    async function runSave(s) {
      if (s.before) s.before();
      const writes = apiWrites;
      const fails = apiFails;
      try {
        if (s.save) await s.save();
        else {
          const btn = $(s.button);
          if (btn && typeof btn.onclick === "function") await btn.onclick();
          else if (btn) btn.click();
        }
      } catch (e) {
        return false;
      }
      const ok = apiFails === fails && apiWrites > writes;
      if (ok) markClean(s);
      return ok;
    }

    // A section's own Save button: clear its "unsaved" mark once that save went through.
    function wire(s) {
      [s.button].concat(s.also || []).forEach((id) => {
        const btn = $(id);
        if (!btn) {
          // drawn later (the credits style editor mounts when Credits opens): watch clicks on it
          document.addEventListener("click", (ev) => {
            if (!ev.target.closest || !ev.target.closest("#" + id)) return;
            const writes = apiWrites;
            const fails = apiFails;
            setTimeout(() => {
              if (apiFails === fails && apiWrites > writes) markClean(s);
            }, 1500);
          });
          return;
        }
        if (btn.dataset.psWired) return;
        btn.dataset.psWired = "1";
        if (id !== s.button) {
          btn.onclick = () => runSave(s);     // extra button (e.g. Investors) runs the section's save
          return;
        }
        if (typeof btn.onclick === "function" && !s.save) {
          const orig = btn.onclick;
          btn.onclick = async (ev) => {
            const writes = apiWrites;
            const fails = apiFails;
            await orig.call(btn, ev);
            if (apiFails === fails && apiWrites > writes) markClean(s);
          };
        } else {
          // handler added with addEventListener (credits look): watch the call counters briefly
          btn.addEventListener("click", () => {
            const writes = apiWrites;
            const fails = apiFails;
            setTimeout(() => {
              if (apiFails === fails && apiWrites > writes) markClean(s);
            }, 1500);
          });
        }
      });
      if (s.reload && $(s.reload)) {
        $(s.reload).addEventListener("click", () => {
          s.dirty = false;
          if (s.key === "cmd") PAGE_SAVER.cmdFormEdited = false;
          render();
        });
      }
    }
    sections.forEach(wire);

    // Sections drawn later: added, or re-wired after a redraw.
    PAGE_SAVER.add = (sec) => {
      if (!$("tab-" + sec.page)) return;
      const i = sections.findIndex((s) => s.key === sec.key);
      if (i >= 0) sections.splice(i, 1);
      sections.push(sec);
      wire(sec);
      render();
    };
    PAGE_SAVER.isDirty = (key) => sections.some((s) => s.key === key && s.dirty);

    // The bar's Save changes: runs each unsaved section of the page once (sections sharing a group or
    // button only once). With nothing unsaved it saves the sub-page on screen.
    async function savePage(page) {
      const panel = $("tab-" + page);
      const sub = panel ? panel.dataset.sub || "" : "";
      let todo = sections.filter((s) => s.page === page && s.dirty);
      if (!todo.length) todo = sections.filter((s) => s.page === page && s.sub === sub);   // save what's on screen
      const bar = bars[page];
      const status = bar && bar.querySelector(".ps-status");
      if (!todo.length) {
        if (status) status.textContent = "Nothing to save on this page";
        return;
      }
      const seen = new Set();
      const failed = [];
      if (status) status.textContent = "Saving…";
      for (const s of todo) {
        const id = s.group || s.button || s.key;
        if (seen.has(id)) continue;
        seen.add(id);
        if (!(await runSave(s))) failed.push(s.name);
      }
      if (status) {
        status.textContent = failed.length
          ? "Not saved: " + failed.join(", ") + " (see the message by its own Save button)"
          : "Saved " + todo.map((s) => s.name).filter((n, i, a) => a.indexOf(n) === i).join(", ");
        status.style.color = failed.length ? "var(--danger)" : "";
      }
    }

    // One bar per page, under the title (and under the config.yaml bar on Config).
    [...new Set(sections.map((s) => s.page))].forEach((page) => {
      const panel = $("tab-" + page);
      const bar = document.createElement("div");
      bar.className = "config-actions page-savebar";
      bar.dataset.page = page;
      bar.innerHTML =
        '<button type="button" class="primary ps-save" title="Save every unsaved setting on this page (Ctrl+S)">Save changes</button>' +
        '<span class="cfg-dirty ps-dirty" hidden></span>' +
        '<span class="muted ps-status"></span>';
      bar.querySelector(".ps-save").onclick = () => savePage(page);
      const after = page === "config" ? $("cfg-savebar") : panel.querySelector(":scope > .page-head");
      if (after && after.nextSibling) panel.insertBefore(bar, after.nextSibling);
      else panel.prepend(bar);
      bars[page] = bar;
    });

    // "Unsaved: ..." on each bar, and dots on the sidebar entries and sub-page pills.
    function render() {
      Object.entries(bars).forEach(([page, bar]) => {
        const names = sections.filter((s) => s.page === page && s.dirty).map((s) => s.name);
        const uniq = names.filter((n, i) => names.indexOf(n) === i);
        bar.classList.toggle("dirty", uniq.length > 0);
        const flag = bar.querySelector(".ps-dirty");
        flag.hidden = !uniq.length;
        flag.textContent = "Unsaved: " + uniq.join(", ");
        if (uniq.length) bar.querySelector(".ps-status").textContent = "";
      });
      // dots on the sidebar items and the sub-page pills
      // (an entry covering a page set gets the dot when any page in the set has unsaved edits)
      document.querySelectorAll(".admin-nav .tab").forEach((b) => {
        const on = navCovers(b).some(([t, sb]) => sections.some((s) => s.page === t && s.dirty && (!sb || s.sub === sb)));
        b.classList.toggle("unsaved", on);
      });
      document.querySelectorAll(".subtabs").forEach((sb) => {
        const panel = sb.closest(".panel");
        const page = panel ? panel.id.replace(/^tab-/, "") : "";
        sb.querySelectorAll(".subtab[data-sub]").forEach((b) => {
          b.classList.toggle("unsaved", sections.some((s) => s.page === page && s.sub === b.dataset.sub && s.dirty));
        });
      });
    }

    // Ctrl/Cmd+S on any page with a save bar (the config.yaml sub-pages keep their own handler).
    document.addEventListener("keydown", (ev) => {
      if (!(ev.ctrlKey || ev.metaKey) || ev.altKey || String(ev.key).toLowerCase() !== "s") return;
      const panel = document.querySelector(".panel.active");
      if (!panel) return;
      const page = panel.id.replace(/^tab-/, "");
      if (!bars[page] || (page === "config" && panel.classList.contains("yaml-sub"))) return;
      ev.preventDefault();
      savePage(page);
    });

    // Closing / reloading the tab with unsaved edits anywhere: the browser asks first.
    window.addEventListener("beforeunload", (ev) => {
      const cfgDirty = $("cfg-savebar") && $("cfg-savebar").classList.contains("dirty");
      if (!cfgDirty && !sections.some((s) => s.dirty)) return;
      ev.preventDefault();
      ev.returnValue = "";
    });

    render();
  })();

  // ------------------------------------------------------------------
  // Start-up: top-bar stats, the people list, the first page, then the plugin pages (they come
  // later and may open themselves; see addPluginPages).
  // ------------------------------------------------------------------
  refreshStats();
  loadUsers();
  // Platform lights in the top bar: now, then every 30 s (the Live page also redraws them)
  refreshTopLights();
  setInterval(() => {
    if (!($("tab-live") && $("tab-live").classList.contains("active"))) refreshTopLights();
  }, 30000);
  // First page: the address (#page/sub), else the last page used, else Live.
  if (!routeFromHash()) {
    const last = loadJson(navStateKey, {}).lastTab;
    activateTab(last && $("tab-" + last) ? last : "live");
  }
  addPluginPages();
})();
