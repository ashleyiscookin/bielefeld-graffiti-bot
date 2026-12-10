# bielefeld-graffiti-bot

Bot that pushes Bielefeld/OWL graffiti news and photos of new pieces to the user's phone via **ntfy** push (ntfy.sh, no account); Telegram optional later (DM).
Runs in the **cloud**: GitHub Actions, **public** repo ashleyiscookin/bielefeld-graffiti-bot, `.github/workflows/graffiti-bot.yml`
(every 20 min at :07/:27/:47, unlimited minutes because public; disabled by GitHub after 60 days without commits; secret NTFY_TOPIC; dedupe state via Actions cache).
The local systemd user timer (`systemd/`) is **disabled** (cloud runs again since 2026-12-10 10:01) — don't run both, or every push arrives twice.
Plan: ~/.claude/plans/create-a-telegram-bot-wobbly-fox.md (approved 2026-12-09).

Rule: read-only bot. It only delivers to the user's own chat. Never add any report/forward-to-police/moBiel
feature (see memory "Never report to third parties").

## Files
- `bot.py` — one-shot run; `--dry-run`, `--max-age DAYS`, `--only NAME`, `--find-chat`, `--test`, `--resend N`, `--backtest`
- `config.toml` — feeds, keyword/region regexes, Mastodon/Reddit/Instagram settings
- `sources/` — feeds.py (RSS/Atom + presseportal photos), mastodon.py, reddit.py, instagram.py (opt-in)
- `notify.py` — delivery: Ntfy + Fanout (Telegram class still in bot.py); both active if both keys exist
- `keys/` (700, gitignored): `ntfy.env` (NTFY_TOPIC=owl-graffiti-<random>; the topic name is the secret), `telegram.env` (BOT_TOKEN, CHAT_ID), `reddit.env` (REDDIT_CLIENT_ID, REDDIT_CLIENT_SECRET),
  `instagram.env` (IG_SESSIONID, IG_COOKIES, IG_UA). Each file mode 600.
- `state.sqlite` (gitignored) — seen ids/urls/normalized titles/image sha256, meta (instagram pause/last run)
- `systemd/` — copy to ~/.config/systemd/user/

## Sources (verified 2026-12-09)
- presseportal RSS `dienststelle_<id>.rss2`: Polizei Bielefeld 12522, Gütersloh 23127, Herford 65846, Lippe 12727,
  Bundespolizeidirektion Sankt Augustin 70116 (region-filtered). RSS text is truncated → bot fetches the release page.
- WDR OWL Atom feed; Google News RSS search (covers nw.de, westfalen-blatt.de, radiobielefeld.de, news.de …).
  nw.de returns 403 directly, westfalen-blatt/radiobielefeld have no RSS → Google News instead.
- Mastodon public tag timelines on mastodon.social, norden.social (chaos.social = 422, pixelfed.social = 401).
  Pixelfed posts (e.g. @streetartguetersloh@pixelfed.social) arrive federated via Mastodon.
- Reddit only with an OAuth script app (unauthenticated = 403).
- Instagram (laptop only, second account's Firefox cookies): follows `accounts` in config.toml via the web GraphQL
  query PolarisProfilePostsQuery (`profile_doc_id`; ids rotate — re-find them by grepping the static.cdninstagram.com
  JS bundles for `PolarisProfilePostsQuery_instagramRelayOperation`). Old REST endpoints (tags/web_info, feed/user,
  top_serp) are 404 since 2026-12; hashtag search (PolarisKeywordSearchExplorePageRelayQuery) answers 302 → off.
  Max every 2 h, 8 s between requests; on auth error one warning push, then pauses until `keys/instagram.env` changes.
  `keys/instagram.env`: IG_SESSIONID, IG_COOKIES (full cookie set), IG_UA (Firefox UA) — rewrite all three from Firefox.

## Filter
Strong words (graffiti, sprayer, besprüh-, beschmier-, schmiererei, tagger, street art, wandbild, mural …) or weak
(sachbeschädigung, schriftzug, parole, hakenkreuz) + paint word. Region list for wide feeds; "OWL" only uppercase
(#owl on Mastodon is the bird), never bare "Halle". `--backtest` must stay all OK.

## Setup (user steps)
1. Telegram: @BotFather → /newbot → token. Create a private channel, add the bot as admin (post messages),
   post one message in the channel.
2. `printf 'BOT_TOKEN=...\n' > keys/telegram.env; chmod 600 keys/telegram.env`
3. `python3 bot.py --find-chat` → append `CHAT_ID=-100...` to keys/telegram.env; `python3 bot.py --test`
4. Optional: reddit.com/prefs/apps → "script" app → keys/reddit.env; Instagram sessionid cookie → keys/instagram.env
5. `cp systemd/* ~/.config/systemd/user/ && systemctl --user daemon-reload && systemctl --user enable --now graffiti-bot.timer`
6. `sudo loginctl enable-linger ash` (runs without being logged in)
Logs: `journalctl --user -u graffiti-bot -n 50`

## Status
- 2026-12-09: built; backtest 6/6 OK; dry run over 60 days found 1 news + 3 Pixelfed photos. Waiting for bot token.
- 2026-12-10: user can't log in to Telegram → ntfy delivery added; `--test` push (text + picture) confirmed stored on ntfy.sh.
  Phone: ntfy app (F-Droid build) installed + subscribed (via "+" dialog, not deep link), live picture push verified 07:13.
  Deployed 07:15: master fast-forwarded, timer enabled (first run: 405 fetched, 0 matched). Linger enabled 2026-12-10.
- 2026-12-10 07:27: moved to GitHub Actions (user request); first cloud run OK (399 fetched, 0 matched; one Google News
  query got 429 from GitHub's IP). Local timer disabled. Push to master with `git -c 'credential.helper=!gh auth git-credential' push`.
- 2026-12-10 07:40: repo deleted + recreated public with scrubbed history (no device names); NTFY_TOPIC secret set again.
  If a new repo shows 0 workflows, push any commit to register the workflow (renaming the file also forces a rescan).
- 2026-12-10: Instagram runs on the laptop only (home IP): `graffiti-bot-instagram.timer` → `bot.py --only instagram` hourly,
  module fetches at most every 2 h. Cloud never sees IG_SESSIONID, so no source runs in both places. Needs keys/instagram.env.
- 2026-12-10: Instagram rebuilt on GraphQL (accounts work; hashtag search off). Timer `graffiti-bot-instagram.timer` enabled.
