"""Instagram — OPT-IN, uses the user's own logged-in Firefox cookies (keys/instagram.env).

Unofficial web endpoints; against Instagram ToS (user accepted the risk). Kept small and slow:
few requests, `pause_s` between them, at most every `min_interval_h`, stop the round on the first 429,
and stop + alert on any auth problem instead of retrying (InstagramAuthError → caller pauses the module).

keys/instagram.env:
  IG_SESSIONID=...            required
  IG_COOKIES=a=1; b=2; ...    optional: full instagram.com cookie set from Firefox (preferred)
  IG_UA=Mozilla/5.0 ...       optional: the same browser's User-Agent (fingerprint should match the cookie)

Two modes (config.toml [instagram]):
  accounts = [...]  newest posts of these profiles (feed/user → fallback web_profile_info)
  tags = [...]      hashtag search via the web GraphQL query `tag_doc_id` (doc ids rotate; empty = off)
"""
from __future__ import annotations

import json
import sys
import time

import requests

from .common import Item, utc

APP_ID = "936619743392459"   # instagram.com web app id (public, sent by every browser)
BASE = "https://www.instagram.com"
DEFAULT_UA = "Mozilla/5.0 (X11; Linux x86_64; rv:140.0) Gecko/20100101 Firefox/140.0"


class InstagramAuthError(Exception):
    pass


class RateLimited(Exception):
    pass


def _client(env: dict) -> requests.Session:
    s = requests.Session()
    cookies = env.get("IG_COOKIES") or f"sessionid={env['IG_SESSIONID']}"
    csrf = ""
    for part in cookies.split(";"):
        k, _, v = part.strip().partition("=")
        if k == "csrftoken":
            csrf = v
    s.headers.update({
        "User-Agent": env.get("IG_UA") or DEFAULT_UA,
        "Accept": "*/*",
        "Accept-Language": "de-DE,de;q=0.9,en;q=0.5",
        "x-ig-app-id": APP_ID,
        "x-requested-with": "XMLHttpRequest",
        "x-csrftoken": csrf,
        "Referer": BASE + "/",
        "Sec-Fetch-Dest": "empty", "Sec-Fetch-Mode": "cors", "Sec-Fetch-Site": "same-origin",
        "Cookie": cookies,
    })
    return s


def _call(s: requests.Session, method: str, url: str, what: str, **kw) -> dict | None:
    """JSON reply, None for 404/other soft errors; raises on auth problems and 429."""
    r = s.request(method, url, timeout=25, allow_redirects=False, **kw)
    head = r.text[:3000]
    if r.status_code in (401, 403) or r.is_redirect or "challenge_required" in head \
            or '"require_login":true' in head or "checkpoint_required" in head:
        raise InstagramAuthError(f"{what}: HTTP {r.status_code} — session expired or challenged")
    if r.status_code == 429:
        raise RateLimited(what)
    if r.status_code != 200:
        print(f"instagram {what}: HTTP {r.status_code}", file=sys.stderr)
        return None
    try:
        return r.json()
    except ValueError:
        raise InstagramAuthError(f"{what}: non-JSON reply (login page?)")


# ---------------------------------------------------------------- parsing
def _best(cands: list) -> str | None:
    return cands[0]["url"] if cands else None


def _item_v1(m: dict, source: str) -> Item | None:
    """Private-API media object (image_versions2 / carousel_media)."""
    imgs = []
    for c in (m.get("carousel_media") or [m]):
        if c.get("media_type", 1) == 1 or c.get("image_versions2"):
            u = _best((c.get("image_versions2") or {}).get("candidates", []))
            if u:
                imgs.append(u)
    if not imgs:
        return None
    user = (m.get("user") or m.get("owner") or {}).get("username", "")
    cap = ((m.get("caption") or {}).get("text") or "")
    loc = (m.get("location") or {}).get("name", "")
    code = m.get("code") or m.get("shortcode")
    return Item(source=source, uid="ig:" + str(code or m.get("pk")),
                title=f"@{user}" + (f" · {loc}" if loc else ""),
                url=f"{BASE}/p/{code}/", text=cap[:600],
                date=utc(m["taken_at"]) if m.get("taken_at") else None,
                images=imgs[:10], author=user, kind="photo")


def _item_graph(n: dict, source: str, user: str) -> Item | None:
    """Graph node (web_profile_info edge_owner_to_timeline_media)."""
    kids = [e["node"] for e in (n.get("edge_sidecar_to_children") or {}).get("edges", [])] or [n]
    imgs = [k["display_url"] for k in kids if not k.get("is_video") and k.get("display_url")]
    if not imgs:
        return None
    caps = (n.get("edge_media_to_caption") or {}).get("edges", [])
    cap = caps[0]["node"].get("text", "") if caps else ""
    loc = (n.get("location") or {}).get("name", "")
    code = n.get("shortcode")
    ts = n.get("taken_at_timestamp")
    return Item(source=source, uid="ig:" + str(code or n.get("id")),
                title=f"@{user}" + (f" · {loc}" if loc else ""),
                url=f"{BASE}/p/{code}/", text=cap[:600], date=utc(ts) if ts else None,
                images=imgs[:10], author=user, kind="photo")


def _find_medias(obj, out: list, depth: int = 0) -> None:
    """Collect media dicts anywhere in a GraphQL reply (its shape changes between doc ids)."""
    if depth > 12:
        return
    if isinstance(obj, dict):
        if ("image_versions2" in obj or "carousel_media" in obj) and (obj.get("code") or obj.get("shortcode")):
            out.append(obj)
            return
        for v in obj.values():
            _find_medias(v, out, depth + 1)
    elif isinstance(obj, list):
        for v in obj:
            _find_medias(v, out, depth + 1)


# ---------------------------------------------------------------- fetchers
def _account(s: requests.Session, user: str, n: int) -> list[Item]:
    src = f"Instagram @{user}"
    d = _call(s, "GET", f"{BASE}/api/v1/feed/user/{user}/username/", f"@{user}", params={"count": n})
    if d and d.get("items"):
        return [i for i in (_item_v1(m, src) for m in d["items"][:n]) if i]
    d = _call(s, "GET", f"{BASE}/api/v1/users/web_profile_info/", f"@{user} profile", params={"username": user})
    u = ((d or {}).get("data") or {}).get("user") or {}
    if u.get("is_private"):
        print(f"instagram @{user}: private account, skipped", file=sys.stderr)
        return []
    edges = (u.get("edge_owner_to_timeline_media") or {}).get("edges", [])
    return [i for i in (_item_graph(e["node"], src, user) for e in edges[:n]) if i]


def _tag(s: requests.Session, tag: str, doc_id: str, n: int) -> list[Item]:
    variables = {"data": {"context": "blended", "include_reel": "true", "query": f"#{tag}",
                          "rank_token": "", "search_session_id": "", "search_surface": "web_top_serp"},
                 "hasQuery": True}
    d = _call(s, "POST", f"{BASE}/graphql/query", f"#{tag}",
              data={"doc_id": doc_id, "variables": json.dumps(variables, separators=(",", ":"))},
              headers={"Content-Type": "application/x-www-form-urlencoded",
                       "Referer": f"{BASE}/explore/search/keyword/?q=%23{tag}"})
    medias: list[dict] = []
    _find_medias(d or {}, medias)
    seen, out = set(), []
    for m in medias:
        it = _item_v1(m, f"Instagram #{tag}")
        if it and it.uid not in seen:
            seen.add(it.uid)
            out.append(it)
    return out[:n]


def fetch(cfg: dict, env: dict) -> list[Item]:
    if not env.get("IG_SESSIONID"):
        return []
    s = _client(env)
    pause = cfg.get("pause_s", 8)
    n = cfg.get("per_source", 9)
    jobs = [("acct", a) for a in cfg.get("accounts", [])]
    if cfg.get("tag_doc_id"):
        jobs += [("tag", t) for t in cfg.get("tags", [])]
    out: list[Item] = []
    for i, (kind, name) in enumerate(jobs):
        if i:
            time.sleep(pause)
        try:
            out += _account(s, name, n) if kind == "acct" else _tag(s, name, cfg["tag_doc_id"], n)
        except RateLimited as e:
            print(f"instagram: rate limited at {e}, stopping this round", file=sys.stderr)
            break
    return out
