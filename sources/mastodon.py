"""Public Mastodon hashtag timelines (no login). Only posts with image attachments."""
from __future__ import annotations

import sys
from datetime import datetime
from urllib.parse import quote

from .common import Item, get, strip_html


def fetch(cfg: dict) -> list[Item]:
    out: dict[str, Item] = {}
    jobs = [(t, "local") for t in cfg.get("local_tags", [])] + [(t, "graffiti") for t in cfg.get("graffiti_tags", [])]
    for inst in cfg.get("instances", []):
        for tag, mode in jobs:
            url = f"https://{inst}/api/v1/timelines/tag/{quote(tag)}?limit=40&only_media=true"
            try:
                r = get(url, timeout=20)
                if r.status_code != 200:
                    print(f"mastodon {inst} #{tag}: HTTP {r.status_code}", file=sys.stderr)
                    continue
                statuses = r.json()
            except Exception as e:  # noqa: BLE001
                print(f"mastodon {inst} #{tag}: {e}", file=sys.stderr)
                continue
            for s in statuses:
                s = s.get("reblog") or s
                imgs = [m.get("url") for m in s.get("media_attachments", []) if m.get("type") == "image" and m.get("url")]
                if not imgs:
                    continue
                uri = s.get("uri") or s.get("url")
                tags = " ".join("#" + t.get("name", "") for t in s.get("tags", []))
                text = strip_html(s.get("content", "")) + "\n" + tags
                it = out.get(uri)
                if it is None:
                    acct = s.get("account", {}).get("acct", "")
                    it = Item(source="Mastodon", uid=uri, title=f"@{acct}", url=s.get("url") or uri, text=text,
                              date=datetime.fromisoformat(s["created_at"].replace("Z", "+00:00")),
                              images=imgs[:10], author=acct, kind="photo")
                    it.mastodon_modes = set()   # type: ignore[attr-defined]
                    out[uri] = it
                it.mastodon_modes.add(mode)     # type: ignore[attr-defined]
    return list(out.values())
