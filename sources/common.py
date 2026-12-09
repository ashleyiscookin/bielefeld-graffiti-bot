"""Shared item type and HTTP helpers."""
from __future__ import annotations

import html
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

import requests


@dataclass
class Item:
    source: str                 # e.g. "Polizei Bielefeld", "Mastodon", "Instagram"
    uid: str                    # stable unique id (url / uri)
    title: str
    url: str
    text: str = ""
    date: datetime | None = None
    images: list[str] = field(default_factory=list)   # image URLs (or local bytes later)
    author: str = ""
    kind: str = "news"          # "news" (keyword-filtered articles) or "photo" (social pictures)
    region_required: bool = False
    presseportal: bool = False

    @property
    def haystack(self) -> str:
        return f"{self.title}\n{self.text}"


_session: requests.Session | None = None


def session(ua: str | None = None) -> requests.Session:
    global _session
    if _session is None:
        _session = requests.Session()
        _session.headers["User-Agent"] = ua or "Mozilla/5.0 (X11; Linux x86_64; rv:140.0) Gecko/20100101 Firefox/140.0"
        _session.headers["Accept-Language"] = "de-DE,de;q=0.9,en;q=0.5"
    return _session


def get(url: str, *, tries: int = 2, timeout: int = 20, **kw) -> requests.Response:
    last: Exception | None = None
    for i in range(tries):
        try:
            r = session().get(url, timeout=timeout, **kw)
            if r.status_code >= 500:
                raise requests.HTTPError(f"{r.status_code} for {url}")
            return r
        except requests.RequestException as e:
            last = e
            time.sleep(2 * (i + 1))
    raise last  # type: ignore[misc]


_TAG = re.compile(r"<[^>]+>")


def strip_html(s: str) -> str:
    s = re.sub(r"<br\s*/?>|</p>", "\n", s or "", flags=re.I)
    return html.unescape(_TAG.sub("", s)).strip()


def utc(ts: float | int) -> datetime:
    return datetime.fromtimestamp(ts, tz=timezone.utc)
