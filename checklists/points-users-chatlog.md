# Checklist — Points / users / chat log

Home: `core/store.py`. DB: `data/stream_core.db`.

## Must keep

- [ ] Points are opt-in (`points.enabled` default **false**).
- [ ] Awards: `per_message` + `cooldown_sec` anti-spam.
- [ ] Live sub / follow / gift alerts (adapter alerts, `source:"platform"`, never Alert-test ones) pay `points.sub_points` (sub + resub), `points.follow_points` (once per viewer, ledger `source=follow`), `points.gift_points` × qty to the gifter (YouTube `member` / `member_milestone` pay sub_points, `member_gift` pays gift_points × qty). YouTube Jewels gifts pay `points.jewels_points` (default 0 = off) per gift from their chat-made alert (`source:"chat"`, kind `jewels`) to the sender. `StreamCore._award_alert_points` → `Store.award_for_alert`; ledger `source` = alert kind. Name-only alerts (Kick) match the platform identity by username, else create a `name:<user>` identity that the viewer's first chat line claims. Hot-applied from Admin → Config.
- [ ] Ledger lives in SQLite with the chat log — not a second database.
- [ ] No lost or doubled points when two changes hit one viewer at once: `Store._award_in` writes (the `updated_at` "touch") BEFORE it reads the balance, so it holds the write lock like `_spend_points_sync`'s `BEGIN IMMEDIATE`. Tests: `tests/test_points_races.py`.
- [ ] Admin token (`points.admin_token` / `X-Admin-Token`) still gates `/admin`.
- [ ] Admin → Users & Points: search, adjust points, link cross-platform identities, export CSV.
- [ ] Chat History tab is separate from the live overlay. `chat_log.enabled` default **false**.
- [ ] Clearing chat history only touches `chat_messages`: Chat history → **Clear history…** (`POST /api/admin/chat/clear`, `dry_run` counts first) deletes every line or only the page's filters, optionally only lines older than N days, and by default keeps red-flagged chatters' lines. `chat_log.keep_days` (default **0** = forever) trims older lines a minute after start and every 6 hours (`StreamCore._chat_trim_loop`), always keeping red-flagged chatters' lines. Points, ledger, people, streaks, credits, Paid and the flag lists are never cleared with it. Clearing 2,000+ lines shrinks the file (VACUUM) under the chat writer's lock. "Download CSV first" uses the same choices (`/chat/export?older_than_days=&keep_flagged=`). Tests: `tests/test_chat_clear.py`.
- [ ] CSV export still works for users and for chat history. Every CSV export writes through `core/csv_safe.py` `SafeWriter` (cells starting with `= + - @` get a leading `'`). Tests: `tests/test_csv_safe.py`.
- [ ] Gamer Stonks trades and dividends (plugin, through `ctx.store`) use this same points ledger (`source=market` / `source=dividend`). Do not add a second cash book.
- [ ] OpenTTD `!invest` debits this ledger. Do not invent a parallel points file.
- [ ] Red flags (`core/red_flags.py`, list in table `red_flagged` in this same DB): a flagged chatter's chat is never broadcast, never in `recent_chat`, gets no reactions / commands / games / points / credits / alerts, but **is** still logged. Flagging sends `chat_user_hidden` once. `red_flags` is owned by its page, People → Red flags (admin config save keeps it). Unflag can be undone (`POST /red-flags/restore`); `POST /red-flags/flag` also takes `platform_user_id` (the person page's Red-flag button). `enabled: false` hides nobody but keeps the list. Mods/streamer skipped by default. **Check past chat** (`POST /red-flags/check-past`) only lists who would be flagged; nobody is flagged until the streamer confirms (`POST /red-flags/apply-past`, source `past`). It skips people already flagged and, with `skip_mods`, Core's own mods/admins, the streamer's channel and anyone seen with a mod badge since start (the log keeps no badges).
- [ ] Red-flag phrases are matched with one combined pattern per line (`RedFlags._any`); the phrase is looked up only on a hit.
- [ ] Custom flags (`core/chat_flags.py`, config `red_flags.custom`, lists in table `chat_flagged` in this same DB) are checked **before** the red flag on each line, so a flag with `hide` red-flags the sender (source `flag:<id>`) and that line is already hidden. Actions run in `StreamCore._flag_actions`: by default once per chatter (first time on the list), `every_time` = every matching line with a per-chatter `cooldown_sec`. `command` runs through `StreamCore.test_command(dry_run=False, is_admin=True)` with the chatter's name as one sanitised word (`_cmd_word`). A red-flagged sender gets no alert / chat answer / points / reaction / command / `chat_flag` WS message; game plugins (`on_flag`, `bus.on_flag`) still hear it. `log` saves every line of the chatter's even with the chat log off (`Store.submit_chat(keep=True)`). Flag ids stay the same when renamed; deleting a flag on save clears its list. Check past chat per flag (`{"flag": id}`) only adds to the list, no actions. Tests: `tests/test_chat_flags.py`.
- [ ] Chat reactions spend with `Store.spend_points()` (atomic check-and-debit) and refund with `adjust_points`, `source=reaction`.
- [ ] Chat lines reach the database through one writer (`Store.start_writer`, `submit_chat`): a queue, one transaction per batch (0.25 s / up to 500 lines), WAL + `synchronous=NORMAL`, chatter ids cached in memory. The chat read loop never waits for the disk; chat points land a moment after the line. Link / merge take the same write lock and clear the id cache; merge also moves `stream_attendance` and `chatter_stream_days` (streaks, titles, `!claim`) before the absorbed user is deleted. A full queue (50,000) drops database lines only, never overlay chat. `stop()` writes what is queued, the lines the writer already took off the queue, and lets a running batch finish first (never two batches at once). Tests: `tests/test_busy_chat.py`.

## Drop risks

- Config save wiping `points.*`.
- Identity-link UI that only stores one platform.
- Paying dividends by writing `users.points` without a ledger row.

## After-change verify

- [ ] Example config still has `points.enabled: false`, `chat_log.enabled: false`, `chat_log.only_flagged: false` and `chat_log.keep_days: 0`.
- [ ] Admin tabs **Users & Points** and **Chat History** still render.
- [ ] Status hub still shows points on/off.
