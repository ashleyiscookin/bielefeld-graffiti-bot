"""Instagram hashtag pages — OPT-IN, uses the user's own sessionid cookie.

Unofficial web endpoint; against Instagram ToS (user accepted the risk). Kept small and slow:
few tags, at most every `min_interval_h`, and it stops on any auth problem instead of retrying.
Raises InstagramAuthError so the caller can alert once and pause the module.
"""
from __future__ import annotations

import sys

from .common import Item, session, utc

APP_ID = "936619743392459"   # instagram.com web app id (public, sent by every browser)


class InstagramAuthError(Exception):
    pass


def _medias(sections: list) -> list[dict]:
    out = []
    for sec in sections or []:
        for m in (sec.get("layout_content") or {}).get("medias", []) or []:
            if m.get("media"):
                out.append(m["media"])
    return out


def _best(cands: list) -> str | None:
    return cands[0]["url"] if cands else None


def fetch(cfg: dict, env: dict) -> list[Item]:
    sid = env.get("IG_SESSIONID")
    if not sid:
        return []
    h = {"x-ig-app-id": APP_ID, "x-requested-with": "XMLHttpRequest", "Referer": "https://www.instagram.com/",
         "Cookie": f"sessionid={sid}"}
    out = []
    for tag in cfg.get("tags", []):
        r = session().get("https://www.instagram.com/api/v1/tags/web_info/", params={"tag_name": tag},
                          headers=h, timeout=25, allow_redirects=False)
        if r.status_code in (401, 403) or r.is_redirect or "challenge" in r.text[:2000] \
                or '"require_login":true' in r.text[:2000]:
            raise InstagramAuthError(f"#{tag}: HTTP {r.status_code} — session expired or challenged")
        if r.status_code == 429:
            print("instagram: rate limited, stopping this round", file=sys.stderr)
            break
        if r.status_code != 200:
            print(f"instagram #{tag}: HTTP {r.status_code}", file=sys.stderr)
            continue
        try:
            data = r.json().get("data", {})
        except ValueError:
            raise InstagramAuthError(f"#{tag}: non-JSON reply (login page?)")
        medias = _medias((data.get("recent") or {}).get("sections")) or _medias((data.get("top") or {}).get("sections"))
        for m in medias[: cfg.get("per_tag", 9)]:
            imgs = []
            for c in (m.get("carousel_media") or [m]):
                if c.get("media_type", 1) == 1 or c.get("image_versions2"):
                    u = _best((c.get("image_versions2") or {}).get("candidates", []))
                    if u:
                        imgs.append(u)
            if not imgs:
                continue
            user = (m.get("user") or {}).get("username", "")
            cap = ((m.get("caption") or {}).get("text") or "")
            loc = (m.get("location") or {}).get("name", "")
            out.append(Item(source=f"Instagram #{tag}", uid="ig:" + str(m.get("code") or m.get("pk")),
                            title=f"@{user}" + (f" · {loc}" if loc else ""),
                            url=f"https://www.instagram.com/p/{m.get('code')}/", text=cap[:600],
                            date=utc(m["taken_at"]) if m.get("taken_at") else None,
                            images=imgs[:10], author=user, kind="photo"))
    return out
