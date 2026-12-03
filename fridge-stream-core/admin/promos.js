/*
 * Merch & sponsors page of the dashboard (#promos, <section id="tab-promos"> in index.html,
 * Setup → Chat & viewers) and the "Merch & sponsors" card on Live controls (#live-promo-card).
 * Core does the work (core/promos.py PromoBoard); this file edits the settings and runs the buttons.
 *
 * Routes (api/promo_routes.py, admin token in X-Admin-Token like admin.js):
 *   GET  /api/admin/promos          settings + stored pictures      PUT /api/admin/promos  Save
 *   GET  /api/admin/promos/live     the Live card
 *   POST /api/admin/promos/show | hide | chat | pause | skip | preview
 *
 * The page keeps the whole promos: block in ``data`` while it is open. Every Save (the editor's and
 * the page's) reads the form into ``data`` and PUTs the whole block; Core cleans it again
 * (core/promos.py read_settings) and answers with what it kept, which is drawn again.
 * Field ids are promo-<thing>; keep them in step with index.html and core/promos.py DEFAULTS.
 *
 * admin.js calls window.PromoPage.open() when the page opens and window.PromoPage.openLive() when
 * Live controls opens (activateTab). Both refresh every POLL_MS while their page is showing.
 */
(() => {
  const $ = (id) => document.getElementById(id);
  // Same localStorage key as admin.js: the admin token saved in this browser.
  const tokenKey = "stream_core_admin_token";
  const POLL_MS = 3000;
  // The ad labels a sponsor can carry: keep in step with core/promos.py AD_LABELS.
  const AD_LABELS = ["Ad", "Sponsored", "Paid partnership"];

  let data = null;          // the promos: block as Core last answered (GET / PUT)
  let pictures = [];        // stored pictures: [{name, url}]
  let selected = "";        // id of the promo in the editor ("" = none)
  let dirty = false;
  let liveTimer = 0;
  let wired = false;

  // ── Helpers ─────────────────────────────────────────────────────────────
  function token() {
    return localStorage.getItem(tokenKey) || ($("token") ? $("token").value.trim() : "");
  }
  function esc(s) {
    return String(s == null ? "" : s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }
  // fetch with the token; throws Error(detail) on a non-2xx (with .status for the 409 asks)
  async function call(path, opts = {}) {
    const res = await fetch(path, { ...opts, headers: { "Content-Type": "application/json", "X-Admin-Token": token(), ...(opts.headers || {}) } });
    if (!res.ok) {
      let msg = res.statusText || "HTTP " + res.status;
      try {
        const j = await res.json();
        if (j && typeof j.detail === "string") msg = j.detail;
      } catch (_) { /* not JSON */ }
      const err = new Error(msg);
      err.status = res.status;
      throw err;
    }
    return res.json();
  }
  const post = (path, body) => call(path, { method: "POST", body: JSON.stringify(body || {}) });
  function say(id, text, bad) {
    const el = $(id);
    if (!el) return;
    el.textContent = text || "";
    el.style.color = bad ? "var(--danger)" : "";
  }
  function showing(panelId) {
    const p = $(panelId);
    return !!(p && p.classList.contains("active"));
  }
  function num(id) {
    const v = parseInt(($(id) || {}).value, 10);
    return Number.isFinite(v) ? v : 0;
  }
  function pill(item) {
    return item.kind === "sponsor"
      ? `<span class="promo-pill ad">${esc((item.label || "Ad").toUpperCase())}</span>`
      : '<span class="promo-pill shop">MERCH</span>';
  }
  // "running" / "ended" / "starts Dec 10" / "off" for one promo, from Core's ``today``
  let today = "";
  function when(item) {
    if (!item.on) return "off";
    if (item.starts && today && today < item.starts) return "starts " + item.starts;
    if (item.ends && today && today > item.ends) return "ended " + item.ends;
    return item.ends ? "until " + item.ends : "running";
  }

  // ── Setup page ──────────────────────────────────────────────────────────
  function showTab(name) {
    document.querySelectorAll("#tab-promos [data-promo-show]").forEach((b) => {
      const on = b.dataset.promoShow === name;
      b.classList.toggle("active", on);
      b.setAttribute("aria-selected", on ? "true" : "false");
    });
    document.querySelectorAll("#tab-promos [data-promo-tab]").forEach((el) => { el.hidden = el.dataset.promoTab !== name; });
  }

  function drawList() {
    const box = $("promo-list");
    const items = (data && data.items) || [];
    if (!items.length) {
      box.innerHTML = '<p class="muted">No promos yet. Add your merch or a sponsor below.</p>';
      return;
    }
    box.innerHTML = items.map((i) => {
      const pic = i.picture && pictures.find((p) => p.name === i.picture);
      const st = when(i);
      return `<div class="promo-row${i.id === selected ? " sel" : ""}${st === "off" || st.startsWith("ended") ? " dim" : ""}" data-id="${esc(i.id)}">` +
        `<div class="promo-thumb">${pic ? `<img alt="" src="${esc(pic.url)}" />` : ""}</div>` +
        `<div class="promo-main"><div class="promo-title">${pill(i)} ${esc(i.name)}</div>` +
        `<div class="muted">${esc([i.link.replace(/^https?:\/\//, ""), i.code ? "code " + i.code : "", st].filter(Boolean).join(" · "))}</div></div>` +
        `<button type="button" data-edit="${esc(i.id)}">Edit</button></div>`;
    }).join("");
  }

  // Fill the editor with one promo (or hide it)
  function edit(id) {
    selected = id;
    const item = ((data && data.items) || []).find((i) => i.id === id);
    $("promo-editor").hidden = !item;
    drawList();
    if (!item) return;
    const sponsor = item.kind === "sponsor";
    $("promo-ed-title").innerHTML = pill(item) + " " + esc(item.name || (sponsor ? "New sponsor" : "New merch"));
    $("promo-name").value = item.name;
    $("promo-label").innerHTML = AD_LABELS.map((l) => `<option${l === item.label ? " selected" : ""}>${esc(l)}</option>`).join("");
    $("promo-label-row").hidden = !sponsor;
    $("promo-per-hour-row").hidden = !sponsor;
    $("promo-line").value = item.line;
    $("promo-line-hint").textContent = sponsor
      ? "Paste the wording your sponsor gave you. Core never rewrites it."
      : "One short sentence. Chat posts keep to 200 characters (YouTube's limit).";
    $("promo-link").value = item.link;
    $("promo-code").value = item.code;
    $("promo-picture").innerHTML = '<option value="">(none)</option>' +
      pictures.map((p) => `<option value="${esc(p.name)}"${p.name === item.picture ? " selected" : ""}>${esc(p.name)}</option>`).join("");
    $("promo-image-url").value = item.image_url || "";
    $("promo-starts").value = item.starts || "";
    $("promo-ends").value = item.ends || "";
    $("promo-per-hour").value = item.per_hour || 0;
    $("promo-on").checked = !!item.on;
    $("promo-rotation").checked = !!item.rotation;
    $("promo-qr").checked = !!item.qr;
    $("promo-credits").checked = !!item.credits;
    $("promo-discord").checked = !!item.discord;
    say("promo-ed-msg", "");
  }

  // The editor's fields as a promo (same fields as core/promos.py clean_item)
  function readEditor(base) {
    return {
      ...base,
      name: $("promo-name").value.trim(),
      label: base.kind === "sponsor" ? $("promo-label").value : "",
      line: $("promo-line").value.trim(),
      link: $("promo-link").value.trim(),
      code: $("promo-code").value.trim(),
      picture: $("promo-picture").value,
      image_url: $("promo-image-url").value.trim(),
      starts: $("promo-starts").value,
      ends: $("promo-ends").value,
      per_hour: num("promo-per-hour"),
      on: $("promo-on").checked,
      rotation: $("promo-rotation").checked,
      qr: $("promo-qr").checked,
      credits: $("promo-credits").checked,
      discord: $("promo-discord").checked,
    };
  }

  function fillSettings() {
    $("promo-enabled").checked = !!data.enabled;
    const r = data.rotation || {};
    const l = data.limits || {};
    $("promo-rot-on").checked = !!r.on;
    $("promo-every").value = r.every_min;
    $("promo-show-sec").value = r.show_sec;
    $("promo-skip-first").value = r.skip_first_min;
    $("promo-pause-big").value = r.pause_after_big_min;
    $("promo-gap").value = l.gap_min;
    $("promo-sponsor-hour").value = l.sponsor_per_hour;
    $("promo-chat-hour").value = l.chat_per_hour;
    $("promo-chat-lines").value = l.chat_min_lines;
    $("promo-cooldown").value = l.command_cooldown_sec;
    $("promo-chat-rot").checked = !!data.chat_with_rotation;
    $("promo-cmd-merch").value = (data.commands || {}).merch || "merch";
    $("promo-cmd-sponsor").value = (data.commands || {}).sponsor || "sponsor";
    const m = (data.commands || {}).merch || "merch";
    const sp = (data.commands || {}).sponsor || "sponsor";
    $("promo-chat-example").innerHTML =
      `<code>!${esc(m)}</code> → Fridge hoodie: Out now until Dec 24 → shop.example.com/fridge<br>` +
      `<code>!${esc(sp)}</code> → [Ad] Example Energy: 15% off your first order. Code FRIDGE15 → example.com/fridge`;
  }

  // Everything on the page into ``data`` (the editor's promo included)
  function readAll() {
    const items = (data.items || []).map((i) => (i.id === selected && !$("promo-editor").hidden ? readEditor(i) : i));
    return {
      enabled: $("promo-enabled").checked,
      chat_with_rotation: $("promo-chat-rot").checked,
      rotation: {
        on: $("promo-rot-on").checked, every_min: num("promo-every"), show_sec: num("promo-show-sec"),
        skip_first_min: num("promo-skip-first"), pause_after_big_min: num("promo-pause-big"),
      },
      limits: {
        gap_min: num("promo-gap"), sponsor_per_hour: num("promo-sponsor-hour"), chat_per_hour: num("promo-chat-hour"),
        chat_min_lines: num("promo-chat-lines"), command_cooldown_sec: num("promo-cooldown"),
      },
      commands: { merch: $("promo-cmd-merch").value.trim(), sponsor: $("promo-cmd-sponsor").value.trim() },
      items,
    };
  }

  async function saveAll(msgId) {
    const body = readAll();
    const bad = body.items.find((i) => !i.name);
    if (bad) {
      say(msgId, "Every promo needs a name.", true);
      return false;
    }
    try {
      const r = await call("/api/admin/promos", { method: "PUT", body: JSON.stringify(body) });
      data = r.settings;
      dirty = false;
      fillSettings();
      if (!data.items.some((i) => i.id === selected)) selected = "";
      edit(selected);
      say(msgId, "Saved ✓");
      return true;
    } catch (e) {
      say(msgId, "Not saved: " + e.message, true);
      return false;
    }
  }

  // + Merch / + Sponsor: a new promo in the editor (saved with the next Save)
  function add(kind) {
    if (!data) return;
    const ids = new Set((data.items || []).map((i) => i.id));
    let n = (data.items || []).length + 1;
    while (ids.has("p" + n)) n += 1;
    const item = { id: "p" + n, kind, name: "", line: "", link: "", code: "", picture: "", image_url: "", qr: true,
      starts: "", ends: "", label: kind === "sponsor" ? "Ad" : "", per_hour: kind === "sponsor" ? 2 : 0,
      rotation: true, credits: true, discord: true, on: true };
    data.items = (data.items || []).concat([item]);
    dirty = true;
    edit(item.id);
    $("promo-name").focus();
  }

  async function refresh() {
    try {
      const r = await call("/api/admin/promos");
      data = r.settings;
      pictures = r.pictures || [];
      today = r.today || "";
      fillSettings();
      edit(selected);
    } catch (e) {
      say("promo-save-msg", "Couldn't load: " + e.message, true);
    }
  }

  function wire() {
    if (wired) return;
    wired = true;
    document.querySelectorAll("#tab-promos [data-promo-show]").forEach((b) => b.addEventListener("click", () => showTab(b.dataset.promoShow)));
    $("promo-list").addEventListener("click", (ev) => {
      const row = ev.target.closest("[data-id]");
      if (row) edit(row.dataset.id);
    });
    $("promo-add-merch").addEventListener("click", () => add("merch"));
    $("promo-add-sponsor").addEventListener("click", () => add("sponsor"));
    $("promo-save").addEventListener("click", () => saveAll("promo-save-msg"));
    $("promo-save-item").addEventListener("click", () => saveAll("promo-ed-msg"));
    $("promo-delete").addEventListener("click", async () => {
      const item = (data.items || []).find((i) => i.id === selected);
      if (!item || !confirm(`Delete "${item.name || "this promo"}"? To keep it for later, untick On instead.`)) return;
      data.items = data.items.filter((i) => i.id !== selected);
      selected = "";
      $("promo-editor").hidden = true;
      await saveAll("promo-save-msg");
    });
    $("promo-preview").addEventListener("click", async () => {
      const item = (data.items || []).find((i) => i.id === selected);
      if (!item) return;
      try {
        await post("/api/admin/promos/preview", { item: readEditor(item) });
        say("promo-ed-msg", "On the overlay now (not counted toward the limits).");
      } catch (e) {
        say("promo-ed-msg", e.message, true);
      }
    });
    $("tab-promos").addEventListener("input", () => { dirty = true; });
  }

  function open() {
    wire();
    if (!dirty) refresh();
  }

  // ── Live card ───────────────────────────────────────────────────────────
  function mmss(sec) {
    sec = Math.max(0, Math.round(sec));
    return Math.floor(sec / 60) + ":" + String(sec % 60).padStart(2, "0");
  }

  function drawLive(d) {
    const card = $("live-promo-card");
    if (!card) return;
    // only while the feature is on and something runs today (dashboard rule: optional cards hide)
    card.hidden = !(d && d.enabled && (d.running || []).length);
    if (card.hidden) return;
    let state = d.rotation_on ? (d.paused ? "rotation paused" : "rotation on") : "rotation off";
    if (!d.live) state += " · not live";
    if (d.hold_sec) state += " · waiting " + mmss(d.hold_sec) + " after a big alert";
    if (d.busy) state += " · waiting for the " + d.busy;
    $("live-promo-state").textContent = state;
    const cur = d.current;
    $("live-promo-next").innerHTML = cur
      ? `<span class="muted">On screen:</span> ${pill(cur)} <strong>${esc(cur.name)}</strong>`
      : d.next ? `<span class="muted">Next:</span> ${pill(d.next)} <strong>${esc(d.next.name)}</strong>` +
        (d.next.in_sec != null && d.live && d.rotation_on && !d.paused ? ` <span class="promo-count">in ${mmss(d.next.in_sec)}</span>` : "") +
        ' <button type="button" data-promo-skip>Skip</button>' : '<span class="muted">Nothing in the rotation.</span>';
    $("live-promo-rows").innerHTML = (d.running || []).map((i) =>
      `<div class="promo-live-row">${pill(i)}<span class="promo-live-name">${esc(i.name)}` +
      (i.kind === "sponsor" ? ` <span class="muted">· ${i.shown_this_hour}${i.per_hour ? " of " + i.per_hour : ""} this hour</span>` : "") +
      `</span><button type="button" class="primary" data-promo-show-id="${esc(i.id)}">Show</button>` +
      `<button type="button" data-promo-chat-id="${esc(i.id)}">Post in chat</button></div>`).join("");
    $("live-promo-meter").textContent =
      `Sponsor showings this hour: ${d.sponsor_shows} of ${d.sponsor_limit} · promo chat posts: ${d.chat_posts} of ${d.chat_limit}`;
    $("live-promo-remind").hidden = !d.sponsor_today;
    const pause = $("live-promo-pause");
    pause.setAttribute("aria-pressed", d.paused ? "true" : "false");
    pause.textContent = d.paused ? "Resume rotation" : "Pause rotation";
  }

  async function refreshLive() {
    try {
      drawLive(await call("/api/admin/promos/live"));
    } catch (_) {
      /* Core restarting or no token yet: the card simply stays as it was */
    }
  }

  // Show / Post in chat: over a limit Core answers 409 with the reason; ask, then force
  async function liveAction(path, id) {
    try {
      drawLive(await post(path, { id }));
      say("live-promo-msg", "");
    } catch (e) {
      if (e.status === 409 && confirm(`That's over your limit: ${e.message}.\n\nDo it anyway?`)) {
        try {
          drawLive(await post(path, { id, force: true }));
          say("live-promo-msg", "");
        } catch (e2) {
          say("live-promo-msg", e2.message, true);
        }
      } else if (e.status !== 409) {
        say("live-promo-msg", e.message, true);
      }
    }
  }

  let liveWired = false;
  function wireLive() {
    if (liveWired || !$("live-promo-card")) return;
    liveWired = true;
    $("live-promo-card").addEventListener("click", async (ev) => {
      const b = ev.target.closest("button");
      if (!b) return;
      if (b.dataset.promoShowId) await liveAction("/api/admin/promos/show", b.dataset.promoShowId);
      else if (b.dataset.promoChatId) await liveAction("/api/admin/promos/chat", b.dataset.promoChatId);
      else if (b.hasAttribute("data-promo-skip")) drawLive(await post("/api/admin/promos/skip"));
      else if (b.id === "live-promo-hide") drawLive(await post("/api/admin/promos/hide"));
      else if (b.id === "live-promo-pause") {
        drawLive(await post("/api/admin/promos/pause", { paused: b.getAttribute("aria-pressed") !== "true" }));
      }
    });
  }

  function openLive() {
    wireLive();
    refreshLive();
    clearInterval(liveTimer);
    liveTimer = setInterval(() => {
      if (showing("tab-live")) refreshLive();
      else clearInterval(liveTimer);
    }, POLL_MS);
  }

  window.PromoPage = { open, openLive, isDirty: () => dirty };
})();
