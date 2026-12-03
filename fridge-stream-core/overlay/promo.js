/*
 * Merch & sponsors overlay: /overlay/promo.html (see the comment at the top of that file).
 *
 * Listens on /ws for {"type": "promo", "data": {enabled, current}} (core/promos.py PromoBoard.state,
 * sent on connect and whenever a promo goes on or off) and draws ``current`` as the lower third,
 * or slides it away when it is null. ``current`` has the fields of PromoBoard.public: id, kind
 * ("merch" | "sponsor"), name, line, link, code, qr, label (the sponsor's ad label: "Ad",
 * "Sponsored" or "Paid partnership"), picture_url, plus show_id (new for every showing).
 * Core times everything (promos.rotation.show_sec); this page keeps no timers of its own.
 *
 * A sponsor ALWAYS shows its label tag: there is no option here to hide it.
 */
(() => {
  const box = document.getElementById("pr");
  const root = document.getElementById("pr-root");
  const params = new URLSearchParams(location.search);
  const hint = window.FridgeHint || { set() {}, count() {} };
  const preview = params.get("preview") === "1" || params.get("preview") === "true";
  const qrAllowed = params.get("qr") !== "0";
  const pos = (params.get("pos") || "bottom-left").toLowerCase();
  if (pos === "bottom" || pos === "top-left") root.classList.add("pos-" + pos);

  // Every value from Core goes through this before it is put into HTML (same origin as /admin).
  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }

  // A QR code of ``link`` as a data: picture, or "" (no generator loaded / no link).
  function qrPicture(link) {
    if (!link || typeof window.qrcode !== "function") return "";
    try {
      const qr = window.qrcode(0, "M");
      qr.addData(link);
      qr.make();
      return qr.createDataURL(6, 2);
    } catch (_) {
      return "";
    }
  }

  // Link text without "https://" so it reads well on stream.
  function shortLink(link) {
    return String(link || "").replace(/^https?:\/\//, "").replace(/\/$/, "");
  }

  let shownId = null;
  let outTimer = null;

  // Draw one promo, or slide the bar away (null).
  function show(item) {
    if (!item) {
      if (shownId === null) return;
      shownId = null;
      box.classList.remove("in");
      box.classList.add("out");
      clearTimeout(outTimer);
      outTimer = setTimeout(() => { if (shownId === null) box.hidden = true; }, 400);
      return;
    }
    if (item.show_id === shownId) return;
    shownId = item.show_id;
    clearTimeout(outTimer);
    const sponsor = item.kind === "sponsor";
    // the tag: a sponsor's ad label (never blank), or MERCH
    const tag = sponsor ? String(item.label || "Ad").toUpperCase() : "MERCH";
    const chipBits = [];
    if (item.code) chipBits.push((sponsor ? "Code " : "") + item.code);
    if (item.link) chipBits.push(shortLink(item.link));
    const qr = qrAllowed && item.qr ? qrPicture(item.link) : "";
    box.className = "pr kind-" + (sponsor ? "sponsor" : "merch");
    box.innerHTML =
      (item.picture_url ? `<div class="pic"><img alt="" src="${esc(item.picture_url)}" /></div>` : "") +
      `<div class="txt"><div class="head"><span class="tag">${esc(tag)}</span>` +
      `<span class="name">${esc(item.name)}</span></div>` +
      (item.line ? `<div class="line">${esc(item.line)}</div>` : "") +
      (chipBits.length ? `<div class="chip">${esc(chipBits.join(" · "))}</div>` : "") +
      `</div>` +
      (qr ? `<div class="qr"><img alt="" src="${esc(qr)}" /><span>${sponsor ? "Scan for the offer" : "Scan to shop"}</span></div>` : "");
    box.hidden = false;
    void box.offsetWidth;          // restart the slide-in animation
    box.classList.add("in");
  }

  function apply(state) {
    if (!state || typeof state !== "object") return;
    show(state.current || null);
    hint.set("note", state.current ? "showing " + (state.current.name || "a promo")
      : state.enabled ? "waiting for the next promo" : "Merch & sponsors is off (Setup → Chat & viewers)");
  }

  if (preview) {
    apply({ enabled: true, current: { show_id: -1, kind: "sponsor", label: "Ad", name: "Example Energy",
      line: "Zero sugar, all the fizz. 15% off your first order.", code: "FRIDGE15",
      link: "https://example.com/fridge", qr: true } });
    return;
  }

  let ws;
  let retryMs = 1000;
  function connect() {
    const proto = location.protocol === "https:" ? "wss" : "ws";
    ws = new WebSocket(`${proto}://${location.host}/ws`);
    ws.onopen = () => { retryMs = 1000; hint.set("core", "Connected to Core"); };
    ws.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data);
        if (msg.type === "promo") apply(msg.data);
      } catch (_) {}
    };
    ws.onclose = () => {
      hint.set("core", "Can't reach Core at " + location.host + " (is it running?), retrying");
      setTimeout(connect, retryMs);
      retryMs = Math.min(retryMs * 1.5, 10000);
    };
    ws.onerror = () => { try { ws.close(); } catch (_) {} };
  }
  connect();
  setInterval(() => { if (ws && ws.readyState === WebSocket.OPEN) ws.send("ping"); }, 25000);
})();
