"""Reddit via OAuth app-only token (script app). Needs REDDIT_CLIENT_ID / REDDIT_CLIENT_SECRET."""
from __future__ import annotations

import html
import sys

from .common import Item, session, utc


def _token(cid: str, secret: str) -> str:
    r = session().post("https://www.reddit.com/api/v1/access_token", auth=(cid, secret),
                       data={"grant_type": "client_credentials"}, timeout=20)
    r.raise_for_status()
    return r.json()["access_token"]


def _images(d: dict) -> list[str]:
    if d.get("is_gallery") and d.get("media_metadata"):
        order = [g["media_id"] for g in (d.get("gallery_data") or {}).get("items", [])] or list(d["media_metadata"])
        urls = []
        for mid in order:
            m = d["media_metadata"].get(mid, {})
            u = (m.get("s") or {}).get("u")
            if u:
                urls.append(html.unescape(u))
        return urls[:10]
    u = d.get("url_overridden_by_dest") or d.get("url") or ""
    if any(u.lower().split("?")[0].endswith(x) for x in (".jpg", ".jpeg", ".png", ".webp")):
        return [u]
    try:
        return [html.unescape(d["preview"]["images"][0]["source"]["url"])]
    except (KeyError, IndexError):
        return []


def fetch(cfg: dict, env: dict) -> list[Item]:
    cid, secret = env.get("REDDIT_CLIENT_ID"), env.get("REDDIT_CLIENT_SECRET")
    if not (cid and secret):
        return []
    tok = _token(cid, secret)
    h = {"Authorization": f"bearer {tok}", "User-Agent": "linux:owl-graffiti-news:0.1 (personal use)"}
    reqs = [(f"https://oauth.reddit.com/r/{s}/new?limit=50", "local") for s in cfg.get("local_subs", [])]
    reqs += [(f"https://oauth.reddit.com/r/{q['sub']}/search?restrict_sr=1&sort=new&t=week&limit=50&q={q['q']}",
              "search") for q in cfg.get("search", [])]
    out = []
    for url, mode in reqs:
        try:
            r = session().get(url, headers=h, timeout=20)
            if r.status_code != 200:
                print(f"reddit {url}: HTTP {r.status_code}", file=sys.stderr)
                continue
            children = r.json()["data"]["children"]
        except Exception as e:  # noqa: BLE001
            print(f"reddit {url}: {e}", file=sys.stderr)
            continue
        for c in children:
            d = c["data"]
            imgs = _images(d)
            it = Item(source=f"Reddit r/{d['subreddit']}", uid="reddit:" + d["name"], title=d["title"],
                      url="https://www.reddit.com" + d["permalink"], text=d.get("selftext", "")[:1500],
                      date=utc(d["created_utc"]), images=imgs, author="u/" + d.get("author", ""),
                      kind="photo" if imgs else "news",
                      # search hits are already place-matched by reddit; local subs need graffiti words
                      region_required=False)
            it.reddit_mode = mode   # type: ignore[attr-defined]
            out.append(it)
    return out
