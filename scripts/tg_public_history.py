"""
scripts/tg_public_history.py - a PUBLIC Telegram channel's history from its web preview (t.me/s/<name>),
written as the copy-trading backtester's cache so ct_group_grid.py can test months instead of the days
the copier has stored.

    cd /opt/algoedge/<inst>/app && PYTHONPATH=. ../venv/bin/python scripts/tg_public_history.py \
        --chat -1001314533292 --user innercitcleicttrader [--days 120]

Read-only, no login: the same page anyone sees in a browser. Every post in a channel is the admin's
(from_admin True); a post that replies to another keeps that link (reply_to), which is how "SL to entry"
finds its signal. The file is stamped fetched_at 0, so the app's own backtest never takes it for a fresh
download - only ct_group_grid (which reads the cache at any age) uses it.
"""
from __future__ import annotations

import argparse
import html
import json
import re
import sys
import time
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"


def page(user: str, before: int | None) -> str:
    """curl over IPv4: Python's resolver tried the server's dead IPv6 route first and waited 30 s a page."""
    url = f"https://t.me/s/{user}" + (f"?before={before}" if before else "")
    out = subprocess.run(["curl", "-4", "-s", "-m", "30", "-A", UA, "-H", "Accept-Language: en", url],
                         capture_output=True, timeout=40)
    return out.stdout.decode("utf-8", "replace")


def text_of(fragment: str) -> str:
    s = re.sub(r"<br\s*/?>", "\n", fragment)
    s = re.sub(r"<img[^>]*alt=\"([^\"]*)\"[^>]*>", r"\1", s)      # emoji images keep their character
    s = re.sub(r"<[^>]+>", "", s)
    return html.unescape(s).strip()


def parse(doc: str, user: str) -> list[dict]:
    out = []
    for chunk in doc.split('data-post="')[1:]:
        m = re.match(r"[^/\"]+/(\d+)\"", chunk)
        if not m:
            continue
        mid = int(m.group(1))
        t = re.search(r'<time[^>]*datetime="([^"]+)"', chunk)
        if not t:
            continue
        body = ""
        k = chunk.find("js-message_text")
        if k >= 0:
            start = chunk.find(">", k) + 1
            end = chunk.find("</div>", start)
            body = text_of(chunk[start:end])
        rep = re.search(r'class="tgme_widget_message_reply"[^>]*href="https://t\.me/[^/"]+/(\d+)', chunk)
        out.append({"id": mid, "date": datetime.fromisoformat(t.group(1)).astimezone(UTC).isoformat(),
                    "text": body, "reply_to": int(rep.group(1)) if rep else None, "from_admin": True})
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--chat", type=int, required=True, help="the channel's chat id as the copier stores it")
    ap.add_argument("--user", required=True, help="the channel's public @username (without @)")
    ap.add_argument("--days", type=int, default=120)
    ap.add_argument("--max-pages", type=int, default=400)
    a = ap.parse_args()
    since = datetime.now(UTC) - timedelta(days=a.days)
    msgs: dict[int, dict] = {}
    before = None
    for _ in range(a.max_pages):
        got = parse(page(a.user, before), a.user)
        if not got:
            break
        for m in got:
            msgs[m["id"]] = m
        oldest = min(got, key=lambda m: m["id"])
        if datetime.fromisoformat(oldest["date"]) < since or (before is not None and oldest["id"] >= before):
            break
        before = oldest["id"]
        time.sleep(0.6)
    keep = sorted((m for m in msgs.values() if datetime.fromisoformat(m["date"]) >= since), key=lambda m: m["id"])
    import os
    p = Path(os.getenv("COPYTRADE_BT_CACHE", "data/copytrade_bt_cache")) / f"{int(a.chat)}.json"   # backtest._cache_path
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"messages": keep, "fetched_at": 0, "since": since.timestamp(), "source": "t.me/s"}))
    first = keep[0]["date"][:10] if keep else "-"
    last = keep[-1]["date"][:10] if keep else "-"
    print(f"@{a.user}: {len(keep)} posts {first} .. {last} -> {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
