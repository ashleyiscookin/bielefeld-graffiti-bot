"""Instagram — OPT-IN, uses the user's own logged-in Firefox cookies (keys/instagram.env).

Unofficial web endpoints; against Instagram ToS (user accepted the risk). Kept small and slow:
few requests, `pause_s` between them, at most every `min_interval_h`, stop the round on the first 429,
and stop + alert on any auth problem instead of retrying (InstagramAuthError → caller pauses the module).

keys/instagram.env:
  IG_SESSIONID=...            required
  IG_COOKIES=a=1; b=2; ...    optional: full instagram.com cookie set from Firefox (preferred)
  IG_UA=Mozilla/5.0 ...       optional: the same browser's User-Agent (fingerprint should match the cookie)

How (verified 2026-12-10): load one profile page like a browser → take LSD / DTSG / actorID tokens →
POST /graphql/query with the web app's query ids (they rotate; when posts stop arriving, look them up again:
grep the static.cdninstagram.com JS bundles for `<QueryName>_instagramRelayOperation`).
  accounts = [...]  newest posts via PolarisProfilePostsQuery (`profile_doc_id`)
  tags = [...]      hashtag search via PolarisKeywordSearchExplorePageRelayQuery (`tag_doc_id`; empty = off —
                    it answered 302 → / on 2026-12-10, so it is off)
The old REST endpoints (tags/web_info, feed/user/…/username, top_serp) return 404; web_profile_info is 429-throttled.
"""
from __future__ import annotations

import json
import re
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


# ---------------------------------------------------------------- parsing
def _best(cands: list) -> str | None:
    """Largest version up to 1080 px wide (full size is often > ntfy's 2 MB limit)."""
    if not cands:
        return None
    ok = [c for c in cands if 0 < (c.get("width") or 0) <= 1080]
    return max(ok, key=lambda c: c["width"])["url"] if ok else cands[-1]["url"]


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
# Relay "provided variables" the web app sends with PolarisProfilePostsQuery (2026-12).
_PV_ON = ["PolarisCannesGuardianExperienceEnabled", "PolarisCommunityNoteStoriesLabelEnabled", "PolarisLegalReportEnabled",
          "PolarisLinksInMediaEnabled", "PolarisMultiCaptionCarouselEnabled", "PolarisProductTagIndicatorEnabled",
          "PolarisProfileInformTreatmentBannerEnabled", "PolarisProfileRingsGradientEnabled",
          "PolarisRepostsConsumptionEnabled", "PolarisShortDramaEnabled", "PolarisThreadsStyleCommentsEnabled",
          "PolarisWebSchoolsEnabled"]
_PV_OFF = ["PolarisSEOIsCrawler", "PolarisReelsRecoDebugOverlayEnabled"]


def _tokens(s: requests.Session, user: str) -> dict:
    """Load one profile page like a browser and take the per-session form tokens from it."""
    r = s.get(f"{BASE}/{user}/", timeout=30, allow_redirects=False, headers={
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Sec-Fetch-Dest": "document", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Site": "none",
        "x-requested-with": None, "x-ig-app-id": None, "x-csrftoken": None})
    if r.status_code == 429:
        raise RateLimited("page")
    page = r.text

    def tok(name: str) -> str:
        m = re.search(r'"%s",\[\],\{"token":"([^"]+)"' % name, page)
        return m.group(1) if m else ""
    av = re.search(r'"actorID":"(\d+)"', page)
    t = {"lsd": tok("LSD"), "fb_dtsg": tok("DTSGInitialData"), "av": av.group(1) if av else ""}
    if r.is_redirect or not t["fb_dtsg"] or not t["av"] or t["av"] == "0":
        raise InstagramAuthError(f"profile page HTTP {r.status_code}: not logged in (cookie expired or challenged)")
    return t


def _gql(s: requests.Session, t: dict, name: str, doc_id: str, variables: dict, referer: str, what: str) -> dict | None:
    r = s.post(f"{BASE}/graphql/query", timeout=30, allow_redirects=False,
               data={"av": t["av"], "__d": "www", "__user": "0", "__a": "1", "__comet_req": "7",
                     "fb_dtsg": t["fb_dtsg"], "lsd": t["lsd"], "fb_api_caller_class": "RelayModern",
                     "fb_api_req_friendly_name": name, "server_timestamps": "true", "doc_id": doc_id,
                     "variables": json.dumps(variables, separators=(",", ":"))},
               headers={"Content-Type": "application/x-www-form-urlencoded", "X-FB-Friendly-Name": name,
                        "X-FB-LSD": t["lsd"], "X-ASBD-ID": "359341", "Origin": BASE, "Referer": referer,
                        "x-requested-with": None})
    head = r.text[:3000]
    if r.status_code in (401, 403) or "challenge_required" in head or "checkpoint_required" in head \
            or '"require_login":true' in head:
        raise InstagramAuthError(f"{what}: HTTP {r.status_code} — session expired or challenged")
    if r.status_code == 429:
        raise RateLimited(what)
    try:
        j = r.json() if r.status_code == 200 else None
    except ValueError:
        j = None
    if j is None or j.get("errors"):
        msg = (j or {}).get("errors", [{}])[0].get("message", "") if j else ""
        print(f"instagram {what}: HTTP {r.status_code} {r.headers.get('location', '')} {msg[:80]}".rstrip(),
              file=sys.stderr)
        return None
    return j.get("data") or {}


def _account(s: requests.Session, t: dict, user: str, n: int, doc_id: str) -> list[Item]:
    v = {"data": {"count": 12, "include_reel_media_seen_timestamp": True, "include_relationship_info": True,
                  "latest_besties_reel_media": True, "latest_reel_media": True}, "username": user}
    v.update({f"__relay_internal__pv__{p}relayprovider": True for p in _PV_ON})
    v.update({f"__relay_internal__pv__{p}relayprovider": False for p in _PV_OFF})
    d = _gql(s, t, "PolarisProfilePostsQuery", doc_id, v, f"{BASE}/{user}/", f"@{user}")
    edges = ((d or {}).get("xdt_api__v1__feed__user_timeline_graphql_connection") or {}).get("edges", [])
    src = f"Instagram @{user}"
    return [i for i in (_item_v1(e["node"], src) for e in edges[:n]) if i]


def _tag(s: requests.Session, t: dict, tag: str, n: int, doc_id: str) -> list[Item]:
    v = {"query": f"#{tag}", "search_session_id": "", "serp_session_id": ""}
    d = _gql(s, t, "PolarisKeywordSearchExplorePageRelayQuery", doc_id, v,
             f"{BASE}/explore/search/keyword/?q=%23{tag}", f"#{tag}")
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
    accounts = cfg.get("accounts", [])
    tags = cfg.get("tags", []) if cfg.get("tag_doc_id") else []
    if not accounts and not tags:
        return []
    s = _client(env)
    pause = cfg.get("pause_s", 8)
    n = cfg.get("per_source", 9)
    out: list[Item] = []
    try:
        t = _tokens(s, accounts[0] if accounts else "explore")
        jobs = [("acct", a) for a in accounts] + [("tag", g) for g in tags]
        for kind, name in jobs:
            time.sleep(pause)
            if kind == "acct":
                out += _account(s, t, name, n, cfg.get("profile_doc_id", "30256722173933552"))
            else:
                out += _tag(s, t, name, n, cfg["tag_doc_id"])
    except RateLimited as e:
        print(f"instagram: rate limited at {e}, stopping this round", file=sys.stderr)
    return out
