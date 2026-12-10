#!/usr/bin/env python3
"""Bielefeld / OWL graffiti news → Telegram channel.

One-shot run (systemd user timer): fetch sources, filter for graffiti + region, dedupe, push to Telegram.
Reads only; delivers only to the configured chat. No forwarding/reporting to anyone else.

  bot.py                 normal run
  bot.py --dry-run       print what would be sent, change nothing
  bot.py --find-chat     list chats the bot has seen (to get the channel id)
  bot.py --test          send a test message to the chat
  bot.py --resend N      force-send the newest N matches even if already seen (photo test)
  bot.py --backtest      check the keyword filter against known releases
  bot.py --only NAME     only sources whose name contains NAME (e.g. mastodon, polizei, google)
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import html
import re
import sqlite3
import sys
import time
import tomllib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from sources import feeds, instagram, mastodon, reddit  # noqa: E402
from sources.common import Item, get, session  # noqa: E402

TZ = ZoneInfo("Europe/Berlin")
MAX_IMG = 10 * 1024 * 1024


# ---------------------------------------------------------------- config / state
def load_env() -> dict[str, str]:
    env: dict[str, str] = {}
    for f in sorted((HERE / "keys").glob("*.env")):
        for line in f.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
    return env


class State:
    def __init__(self, path: Path):
        self.db = sqlite3.connect(path)
        self.db.execute("create table if not exists seen(key text primary key, ts integer)")
        self.db.execute("create table if not exists meta(k text primary key, v text)")

    def has(self, *keys: str) -> bool:
        return any(self.db.execute("select 1 from seen where key=?", (k,)).fetchone() for k in keys if k)

    def add(self, *keys: str) -> None:
        now = int(time.time())
        self.db.executemany("insert or ignore into seen values(?,?)", [(k, now) for k in keys if k])
        self.db.commit()

    def get(self, k: str, default: str = "") -> str:
        r = self.db.execute("select v from meta where k=?", (k,)).fetchone()
        return r[0] if r else default

    def set(self, k: str, v: str) -> None:
        self.db.execute("insert or replace into meta values(?,?)", (k, v))
        self.db.commit()

    def prune(self, days: int = 120) -> None:
        self.db.execute("delete from seen where ts < ?", (int(time.time()) - days * 86400,))
        self.db.commit()


# ---------------------------------------------------------------- filter
class Filter:
    def __init__(self, f: dict):
        c = lambda xs: re.compile("|".join(f"(?:{x})" for x in xs), re.I)  # noqa: E731
        self.strong, self.weak, self.paint, self.region = c(f["strong"]), c(f["weak"]), c(f["paint"]), c(f["region"])

    def graffiti(self, s: str) -> bool:
        return bool(self.strong.search(s) or (self.weak.search(s) and self.paint.search(s)))

    def in_region(self, s: str) -> bool:
        return bool(self.region.search(s))

    def accept(self, it: Item) -> bool:
        s = it.haystack
        if it.source.startswith("Instagram"):
            return True                                   # tags are already local graffiti tags
        if it.source == "Mastodon":
            s = it.text                                   # not the handle (e.g. @streetartguetersloh posts kebab signs)
            modes = getattr(it, "mastodon_modes", set())
            return ("local" in modes and self.graffiti(s)) or ("graffiti" in modes and self.in_region(s))
        if it.source.startswith("Reddit"):
            return getattr(it, "reddit_mode", "") == "search" or self.graffiti(s)
        return self.graffiti(s) and (not it.region_required or self.in_region(s))


def norm_title(t: str) -> str:
    # "POL-BI: X", "BPOL NRW: X", "Polizei-News Bielefeld, 03.12.26: X" -> "X" so mirrors dedupe
    t = re.sub(r"^.{0,15}?(polizei|pol-|bpol)[^:]{0,45}:\s*", "", t, flags=re.I).lower()
    t = re.sub(r"[^a-z0-9äöüß]+", "", t)
    return "t:" + t[:80] if len(t) >= 20 else ""


# ---------------------------------------------------------------- telegram
class Telegram:
    def __init__(self, token: str, chat: str, pause: float):
        self.base = f"https://api.telegram.org/bot{token}/"
        self.chat, self.pause = chat, pause

    def call(self, method: str, data: dict | None = None, files: dict | None = None) -> dict:
        for _ in range(4):
            r = session().post(self.base + method, data=data, files=files, timeout=60)
            j = r.json() if r.headers.get("content-type", "").startswith("application/json") else {"ok": False}
            if r.status_code == 429:
                time.sleep(int(j.get("parameters", {}).get("retry_after", 5)) + 1)
                continue
            if not j.get("ok"):
                raise RuntimeError(f"telegram {method}: {r.status_code} {j.get('description', r.text[:200])}")
            return j["result"]
        raise RuntimeError(f"telegram {method}: still rate limited")

    def text(self, msg: str, preview: bool = True) -> None:
        self.call("sendMessage", {"chat_id": self.chat, "text": msg[:4096], "parse_mode": "HTML",
                                  "link_preview_options": '{"is_disabled": %s}' % ("false" if preview else "true")})
        time.sleep(self.pause)

    def photos(self, imgs: list[bytes], caption: str) -> None:
        caption = caption[:1024]
        if len(imgs) == 1:
            self.call("sendPhoto", {"chat_id": self.chat, "caption": caption, "parse_mode": "HTML"},
                      files={"photo": ("p.jpg", imgs[0])})
        else:
            import json
            media = [{"type": "photo", "media": f"attach://p{i}"} for i in range(len(imgs))]
            media[0].update(caption=caption, parse_mode="HTML")
            self.call("sendMediaGroup", {"chat_id": self.chat, "media": json.dumps(media)},
                      files={f"p{i}": (f"p{i}.jpg", b) for i, b in enumerate(imgs)})
        time.sleep(self.pause)


def esc(s: str) -> str:
    return html.escape(s or "", quote=False)


def caption(it: Item, limit: int) -> str:
    when = it.date.astimezone(TZ).strftime("%d.%m. %H:%M") if it.date else ""
    head = f"🎨 <b>{esc(it.title)}</b>" if it.kind == "news" else f"📷 <b>{esc(it.source)}</b> · {esc(it.title)}"
    meta = " · ".join(x for x in (esc(it.source) if it.kind == "news" else "", when) if x)
    link = f'<a href="{esc(it.url)}">Link</a>'
    room = limit - len(head) - len(meta) - len(link) - 80
    body = re.sub(r"\s+", " ", it.text).strip()
    if body == it.source:               # Google News items carry only the publisher name as text
        body = ""
    body = esc(body[: max(room, 0)] + ("…" if len(body) > room else "")) if room > 40 else ""
    return "\n".join(x for x in (head, meta, body, link) if x)


def download(url: str) -> bytes | None:
    try:
        r = get(url, timeout=30, stream=True)
        if r.status_code != 200 or not r.headers.get("content-type", "image").startswith("image"):
            return None
        data = r.raw.read(MAX_IMG + 1, decode_content=True)
        return data if 1000 < len(data) <= MAX_IMG else None
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------- collect
def collect(cfg: dict, env: dict, st: State | None, only: str, tg: Telegram | None, dry: bool) -> list[Item]:
    items: list[Item] = []

    def want(name: str) -> bool:
        return not only or only.lower() in name.lower()

    for f in cfg.get("feed", []):
        if want(f["name"]):
            try:
                items += feeds.fetch_feed(f)
            except Exception as e:  # noqa: BLE001
                print(f"feed {f['name']}: {e}", file=sys.stderr)
    if want("mastodon"):
        items += mastodon.fetch(cfg.get("mastodon", {}))
    if want("reddit"):
        try:
            items += reddit.fetch(cfg.get("reddit", {}), env)
        except Exception as e:  # noqa: BLE001
            print(f"reddit: {e}", file=sys.stderr)
    # dry runs touch Instagram only when asked for explicitly (--only instagram); its interval guard always applies
    if want("instagram") and env.get("IG_SESSIONID") and (not dry or only):
        items += run_instagram(cfg.get("instagram", {}), env, st, tg, dry)
    return items


def run_instagram(cfg: dict, env: dict, st: State | None, tg: Telegram | None, dry: bool) -> list[Item]:
    envfile = HERE / "keys" / "instagram.env"
    mtime = str(int(envfile.stat().st_mtime)) if envfile.exists() else ""
    if st:
        if st.get("ig_paused_mtime") == mtime:
            return []          # paused after an auth problem until the cookie file is updated
        if time.time() - float(st.get("ig_last", "0")) < cfg.get("min_interval_h", 2) * 3600:
            return []
    try:
        if st:
            st.set("ig_last", str(time.time()))   # also on dry runs, so tests can't hammer Instagram
        res = instagram.fetch(cfg, env)
        return res
    except instagram.InstagramAuthError as e:
        print(f"instagram: {e}", file=sys.stderr)
        if st and not dry:
            st.set("ig_paused_mtime", mtime)
            if tg:
                tg.text(f"⚠️ Instagram-Modul pausiert: {esc(str(e))}\n"
                        "Neues <code>sessionid</code>-Cookie in keys/instagram.env eintragen, dann läuft es weiter.",
                        preview=False)
        return []


# ---------------------------------------------------------------- main
def run(args: argparse.Namespace) -> int:
    cfg = tomllib.loads((HERE / "config.toml").read_text())
    gen = cfg.get("general", {})
    session(gen.get("user_agent"))
    env = load_env()
    flt = Filter(cfg["filter"])
    dry = args.dry_run
    st = State(HERE / "state.sqlite")
    tg = None
    if not dry:
        tg = make_sender(env, gen.get("send_pause_s", 3.2))
        if tg is None:
            print("no delivery configured: keys/ntfy.env (NTFY_TOPIC) and/or keys/telegram.env "
                  "(BOT_TOKEN, CHAT_ID); use --dry-run to test without", file=sys.stderr)
            return 2

    cutoff = datetime.now(timezone.utc) - timedelta(days=args.max_age or gen.get("max_age_days", 4))
    items = collect(cfg, env, st, args.only or "", tg, dry)
    items.sort(key=lambda i: i.date or datetime.now(timezone.utc))
    force = args.resend or 0
    candidates = []
    this_run: set[str] = set()          # same story from several feeds/mirrors within one run
    for it in items:
        keys = [k for k in (it.uid, "u:" + it.url, norm_title(it.title) if it.kind == "news" else "") if k]
        if this_run.intersection(keys) or (not force and st.has(*keys)):
            continue
        this_run.update(keys)
        if not force and it.date and it.date < cutoff:
            if not dry:
                st.add(*keys)
            continue
        if it.presseportal:
            feeds.enrich(it)            # RSS text is truncated; full text + press photos
        if not flt.accept(it):
            if not dry:
                st.add(*keys)
            continue
        if it.kind == "news" and not it.presseportal and "news.google.com" not in it.url:
            feeds.enrich(it)            # og:image
        candidates.append((it, keys))
    if force:
        candidates = candidates[-force:]

    sent = 0
    for it, keys in candidates:
        if dry:
            print(f"[{it.kind}] {it.source} | {it.date and it.date.astimezone(TZ):%Y-%m-%d %H:%M} | {it.title}\n"
                  f"    {it.url}\n    images: {len(it.images)} {it.images[:2]}")
            continue
        imgs, hashes = [], []
        for u in it.images[:10]:
            b = download(u)
            if b:
                h = "img:" + hashlib.sha256(b).hexdigest()
                if force or not st.has(h):
                    imgs.append(b)
                    hashes.append(h)
        if it.kind == "photo" and it.images and not imgs:
            st.add(*keys)              # all pictures already posted (cross-post) or unreachable
            continue
        try:
            if imgs:
                try:
                    tg.photos(imgs, caption(it, 1024))
                except RuntimeError as e:
                    print(f"photo send failed, falling back to text: {e}", file=sys.stderr)
                    tg.text(caption(it, 4096))
            else:
                tg.text(caption(it, 4096))
            sent += 1
        except RuntimeError as e:
            print(f"send failed for {it.url}: {e}", file=sys.stderr)
            if "400" in str(e):
                st.add(*keys)          # permanent problem, don't retry forever
            continue
        st.add(*keys, *hashes)
    st.prune()
    print(f"{len(items)} fetched, {len(candidates)} matched, {sent} sent" + (" (dry run)" if dry else ""))
    return 0


def find_chat() -> int:
    env = load_env()
    tok = env.get("BOT_TOKEN")
    if not tok:
        print("put BOT_TOKEN=... into keys/telegram.env first", file=sys.stderr)
        return 2
    r = session().get(f"https://api.telegram.org/bot{tok}/getUpdates",
                      params={"allowed_updates": '["message","channel_post","my_chat_member"]'}, timeout=30).json()
    chats = {}
    for u in r.get("result", []):
        for k in ("message", "channel_post", "my_chat_member"):
            c = (u.get(k) or {}).get("chat")
            if c:
                chats[c["id"]] = f"{c.get('type')}: {c.get('title') or c.get('username') or c.get('first_name')}"
    for cid, desc in chats.items():
        print(cid, desc)
    if not chats:
        print("no chats yet — add the bot as admin to the channel and post one message there, then retry")
    return 0


def make_sender(env: dict, pause: float):
    """ntfy and/or Telegram, whichever has keys. None if neither."""
    from notify import Fanout, Ntfy
    backends = []
    if env.get("NTFY_TOPIC"):
        backends.append(Ntfy(env["NTFY_TOPIC"], env.get("NTFY_SERVER", "https://ntfy.sh"), env.get("NTFY_TOKEN", ""), pause))
    if env.get("BOT_TOKEN") and env.get("CHAT_ID"):
        backends.append(Telegram(env["BOT_TOKEN"], env["CHAT_ID"], pause))
    return Fanout(backends) if backends else None


def _test_png() -> bytes:
    """64x64 orange square, so the test shows that pictures arrive."""
    import struct
    import zlib
    raw = b"".join(b"\x00" + b"\xff\x66\x00" * 64 for _ in range(64))
    chunk = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))  # noqa: E731
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 64, 64, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def test() -> int:
    env = load_env()
    tg = make_sender(env, 1)
    if tg is None:
        print("no delivery configured (keys/ntfy.env or keys/telegram.env)", file=sys.stderr)
        return 2
    tg.text("✅ <b>Graffiti-Bot verbunden</b>\nNeue Meldungen und Bilder aus Bielefeld/OWL kommen hier rein.")
    tg.photos([_test_png()], "🖼 <b>Bildtest</b>\nWenn du ein orangenes Quadrat siehst, kommen Bilder an.")
    print("sent")
    return 0


BACKTEST = {
    # must match
    "https://www.presseportal.de/blaulicht/pm/12522/6351565": True,   # Sprayer in Tatortnähe gefasst
    "https://www.presseportal.de/blaulicht/pm/12522/6349534": True,
    "https://www.presseportal.de/blaulicht/pm/12522/6241685": True,   # Wittekindstraße U-Bahn
    # must not match
    "https://www.presseportal.de/blaulicht/pm/12522/6373545": False,  # Einbruchsradar
    "https://www.presseportal.de/blaulicht/pm/12522/6373020": False,  # A2 Unfall
    "https://www.presseportal.de/blaulicht/pm/12522/6372493": False,  # Jugendliche zünden Böller
}


def backtest() -> int:
    cfg = tomllib.loads((HERE / "config.toml").read_text())
    session(cfg["general"].get("user_agent"))
    flt = Filter(cfg["filter"])
    bad = 0
    for url, want in BACKTEST.items():
        it = Item(source="Polizei Bielefeld", uid=url, title="", url=url, presseportal=True)
        page = get(url).text
        m = re.search(r"<title>([^<|]*)", page)
        it.title = m.group(1).strip() if m else ""
        feeds.enrich(it)
        got = flt.accept(it)
        hit = flt.strong.search(it.haystack) or flt.weak.search(it.haystack)
        ok = got == want
        bad += not ok
        print(f"{'OK ' if ok else 'BAD'} want={want!s:5} got={got!s:5} imgs={len(it.images)} "
              f"[{hit.group(0) if hit else '-'}] {it.title[:70]}")
    return 1 if bad else 0


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--find-chat", action="store_true")
    p.add_argument("--test", action="store_true")
    p.add_argument("--backtest", action="store_true")
    p.add_argument("--resend", type=int, metavar="N")
    p.add_argument("--only", metavar="NAME")
    p.add_argument("--max-age", type=float, metavar="DAYS", help="override max_age_days")
    a = p.parse_args()
    if a.find_chat:
        return find_chat()
    if a.test:
        return test()
    if a.backtest:
        return backtest()
    lock = open(HERE / ".lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("another run is active", file=sys.stderr)
        return 0
    return run(a)


if __name__ == "__main__":
    sys.exit(main())
