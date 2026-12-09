"""RSS 2.0 / Atom feeds (presseportal, WDR, Google News) + presseportal image extraction."""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from datetime import datetime

from .common import Item, get, strip_html

ATOM = "{http://www.w3.org/2005/Atom}"
CONTENT = "{http://purl.org/rss/1.0/modules/content/}encoded"


def _date(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        return parsedate_to_datetime(s)
    except (TypeError, ValueError):
        pass
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None


def fetch_feed(feed: dict) -> list[Item]:
    r = get(feed["url"])
    r.raise_for_status()
    root = ET.fromstring(r.content)
    items: list[Item] = []
    is_gnews = "news.google.com" in feed["url"]
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        link = (it.findtext("link") or "").strip()
        desc = strip_html(it.findtext(CONTENT) or it.findtext("description") or "")
        src = feed["name"]
        if is_gnews:
            s = it.find("source")
            if s is not None and s.text:
                src = f"{s.text.strip()} (via Google News)"
                title = re.sub(r"\s+-\s+" + re.escape(s.text.strip()) + r"$", "", title)
            desc = src  # gnews description is only the title again; publisher name feeds the region filter
        enc = [e.get("url") for e in it.findall("enclosure") if (e.get("type") or "").startswith("image")]
        items.append(Item(source=src, uid=(it.findtext("guid") or link).strip(), title=title, url=link,
                          text=desc, date=_date(it.findtext("pubDate")), images=[u for u in enc if u],
                          region_required=feed.get("region", False),
                          presseportal=feed.get("presseportal", False)))
    for e in root.iter(f"{ATOM}entry"):
        link_el = e.find(f"{ATOM}link[@rel='alternate']")
        if link_el is None:
            link_el = e.find(f"{ATOM}link")
        link = link_el.get("href", "") if link_el is not None else ""
        items.append(Item(source=feed["name"], uid=(e.findtext(f"{ATOM}id") or link).strip(),
                          title=(e.findtext(f"{ATOM}title") or "").strip(), url=link,
                          text=strip_html(e.findtext(f"{ATOM}summary") or e.findtext(f"{ATOM}content") or ""),
                          date=_date(e.findtext(f"{ATOM}updated") or e.findtext(f"{ATOM}published")),
                          region_required=feed.get("region", False)))
    return items


_PP_IMG = re.compile(r"https://cache\.pressmailing\.net/(?:thumbnail/[a-z_]+|content)/[0-9a-f-]{36}/[^\"'\s?)]+")
_OG = re.compile(r'<meta[^>]+property="og:image"[^>]+content="([^"]+)"', re.I)


def enrich(item: Item) -> None:
    """Fetch the article page: full text for presseportal, attached press photos, og:image."""
    try:
        r = get(item.url, timeout=20)
    except Exception:
        return
    if r.status_code != 200 or "html" not in r.headers.get("content-type", ""):
        return
    page = r.text
    if item.presseportal:
        m = re.search(r'<article[^>]*class="[^"]*story[^"]*"[^>]*>(.*?)</article>', page, re.S)
        body = m.group(1) if m else page
        if m:
            item.text = strip_html(body)[:3000]
        seen: dict[str, str] = {}
        for u in _PP_IMG.findall(body):
            if u.endswith("/logo") or "/thumbnail/liste/" in u or "/thumbnail/small/" in u:
                continue
            key = u.split("/")[-2]           # uuid — keep the biggest variant per image
            if key not in seen or "story_big" in u or "/content/" in u:
                seen[key] = u
        item.images.extend(v for v in seen.values() if v not in item.images)
    else:
        m = _OG.search(page)
        if m and "default" not in m.group(1) and "logo" not in m.group(1).lower():
            item.images.append(m.group(1))
