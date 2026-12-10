"""Delivery backends with the same two calls as the Telegram class in bot.py:
   text(html_msg, preview=True)  and  photos(list_of_image_bytes, html_caption)

Ntfy: push to the ntfy app (no account). The topic name is the only secret on the public ntfy.sh server,
so it is long and random and lives in keys/ntfy.env (NTFY_TOPIC=..., optional NTFY_SERVER, NTFY_TOKEN).
"""
from __future__ import annotations

import html
import re
import sys
import time

from sources.common import session

_HREF = re.compile(r'<a href="([^"]+)">[^<]*</a>')


def html_to_ntfy(msg: str) -> tuple[str, str, str]:
    """caption HTML -> (title, plain message, click url)."""
    m = _HREF.search(msg)
    click = html.unescape(m.group(1)) if m else ""
    msg = _HREF.sub("", msg)
    plain = html.unescape(re.sub(r"<[^>]+>", "", msg)).strip()
    lines = [l for l in plain.splitlines() if l.strip()]
    title = lines[0] if lines else "Graffiti-Bot"
    body = "\n".join(lines[1:]) or title
    return title[:200], body[:1500], click


class Ntfy:
    def __init__(self, topic: str, server: str = "https://ntfy.sh", token: str = "", pause: float = 3.2):
        self.url = server.rstrip("/") + "/" + topic
        self.pause = pause
        self.headers = {"Authorization": f"Bearer {token}"} if token else {}

    def _post(self, params: dict, data: bytes | None = None, method: str = "POST") -> None:
        # query params (not headers) so umlauts/emoji in title and message survive
        for _ in range(4):
            r = session().request(method, self.url, params=params, data=data or b"", headers=self.headers, timeout=60)
            if r.status_code == 429:
                time.sleep(30)
                continue
            if r.status_code >= 400:
                raise RuntimeError(f"ntfy {r.status_code}: {r.text[:200]}")
            time.sleep(self.pause)
            return
        raise RuntimeError("ntfy: still rate limited")

    def text(self, msg: str, preview: bool = True) -> None:
        title, body, click = html_to_ntfy(msg)
        p = {"title": title, "message": body}
        if click:
            p["click"] = click
            p["actions"] = f"view, Öffnen, {click}"
        self._post(p)

    MAX_FILE = 2_000_000      # ntfy.sh free tier: 2 MiB per attachment, 20 MiB stored per IP for 3 h
    MAX_IMAGES = 4

    def photos(self, imgs: list[bytes], caption: str) -> None:
        title, body, click = html_to_ntfy(caption)
        imgs = [b for b in imgs if len(b) <= self.MAX_FILE][: self.MAX_IMAGES]
        if not imgs:
            raise RuntimeError("ntfy: all pictures over the 2 MB attachment limit")
        for i, b in enumerate(imgs):           # ntfy has no albums: one notification per picture
            p = {"title": title if i == 0 else f"{title} ({i + 1}/{len(imgs)})",
                 "message": body if i == 0 else " ", "filename": f"bild{i + 1}.jpg"}
            if click:
                p["click"] = click
            try:
                self._post(p, data=b, method="PUT")
            except RuntimeError as e:
                if i == 0:
                    raise                      # caller falls back to a text-only push
                print(f"ntfy: picture {i + 1} not sent ({e}); text already delivered", file=sys.stderr)
                return


class Fanout:
    """Send through every configured backend; succeed if at least one worked."""

    def __init__(self, backends: list):
        self.backends = backends

    def _each(self, fn: str, *a) -> None:
        errs = []
        for b in self.backends:
            try:
                getattr(b, fn)(*a)
            except RuntimeError as e:
                print(f"{type(b).__name__}: {e}", file=sys.stderr)
                errs.append(str(e))
        if len(errs) == len(self.backends):
            raise RuntimeError("; ".join(errs))

    def text(self, msg: str, preview: bool = True) -> None:
        self._each("text", msg, preview)

    def photos(self, imgs: list[bytes], caption: str) -> None:
        self._each("photos", imgs, caption)
