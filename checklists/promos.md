# Checklist — Merch & sponsors

Home: `fridge-stream-core/core/promos.py` (PromoBoard), `api/promo_routes.py`, `overlay/promo.{html,js,css}`,
`admin/promos.js` (Setup → Chat & viewers → **Merch & sponsors**, `#promos`, and the Live controls card
`#live-promo-card`). Credits side: [credits-core.md](credits-core.md) (`roster.promos`, `credits.js promoBlock`).
Companion side: [stream-state.md](stream-state.md) (`promos` message). Plan: Sen 2026-12-02, thread "Plan merch and sponsor promos".

## Must keep

- [ ] Off by default (`promos.enabled` false). Off = overlay blank, no `!merch` / `!sponsor` answers (the words fall through to other features), nothing in credits, the companion gets `enabled: false` and no items, the Live card hides.
- [ ] A **sponsor always has an ad label**: `clean_item` forces one of `AD_LABELS` ("Ad" default); merch never has one. The overlay always shows the tag, chat lines start with `[label]`, the credits put sponsors under "Sponsored by" with the label, the companion gets `label`. No setting, URL option or CSS class in Core hides it.
- [ ] A sponsor's line is pasted as given: Core never rewrites it (only clips it to `LINE_MAX` / `CHAT_MAX`).
- [ ] Limits count every way a promo shows. Defaults Sen approved 2026-12-02: rotation every 20 min, on screen 12 s, none in the first 10 min, 5 min hold after a big alert (`is_big_alert`), 8 min between promos, sponsors 3 an hour in total (plus each sponsor's own `per_hour`), chat posts 4 an hour (command answers included), a timed chat post only after 15 new chat lines, commands once per 60 s.
- [ ] `chat_with_rotation` (Sen 2026-12-02) defaults **on**: each rotation showing also posts its line in chat, inside the chat limits.
- [ ] The Live card's Show / Post in chat get a 409 with the reason over a limit; the card asks "Do it anyway?" and resends with `force`. Preview (Setup page) is never counted and never posted.
- [ ] The rotation runs only while `core/stream_state.py` says **live** (not dropped), and waits while `main.py _promo_busy` says an alert is playing, a highlight is on, or the credits roll is frozen (Roll credits).
- [ ] Chat lines stay at most `CHAT_MAX` (200, YouTube's limit) and keep the link at the end.
- [ ] `!merch` / `!sponsor` are handled in `main.py _on_chat` only when the router doesn't own the word (a commands.json command with the same word wins), before `!tts`, reactions and chat games.
- [ ] Every change broadcasts `{"type": "promo", "data": {enabled, current}}` on `/ws`; new sockets get it on connect (api/server.py). `current` has `show_id` (new per showing) and no settings.
- [ ] Pictures are Stored files names: reported for "Used by" (`api/admin_routes.py _PromoPictures`), followed on rename / delete. `image_url` (web) is for Discord only.
- [ ] Save (`PUT /api/admin/promos`) cleans with `read_settings`, merges into the live config (other blocks kept) and sends the companion a fresh `promos` message.
- [ ] Companion `promos` message is in `REPLACED` (only the newest waits) and sent every `SNAPSHOT_SEC`; flavr-bot's `docs/CORE_LINK.md` is the other half.
- [ ] Live card shows only while enabled and a promo runs today (dashboard rule: optional cards hide). Menu: one entry in Setup → Chat & viewers.

## After-change verify

- [ ] `python -m pytest tests/test_promos.py -q`
- [ ] Overlay links for OBS lists "Merch & sponsors (lower third)"; `?preview=1` shows a sponsor with its AD tag and a QR code.
- [ ] Turn it on, add one merch and one sponsor, press Show on the Live card: the overlay shows it, a second Show inside 8 minutes asks first.
