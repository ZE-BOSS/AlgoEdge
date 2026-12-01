"""
backend/groups/review.py

Market reviews for the groups (morning / afternoon / night) and chart
screenshots for reviews and trade results.

A review is: the facts for each review symbol (price, today's move in pips,
today's range, yesterday's high and low, the nearest level above and below,
the hourly trend), an H1 chart PNG with those levels drawn on it, and a short
human note the writer composes from both. Without an LLM the note is built
from the numbers alone (writer.review_fallback).

Charts are rendered with mplfinance into data/group_charts/ and sent as photos.
Everything here fails soft: no data or no matplotlib -> no chart, the text
still goes out.
"""
from __future__ import annotations

import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.groups import templates as T
from backend.utils.logger import get_logger

logger = get_logger(__name__)

CHART_DIR = Path(os.getenv("GROUP_CHART_DIR", "data/group_charts"))
UTC = timezone.utc


async def bars(symbol: str, tf: str, count: int):
    from backend.mt5.data_fetcher import DataFetcher
    try:
        df = await DataFetcher.get_historical_data(symbol, tf, count)
        return df if df is not None and len(df) else None
    except Exception as e:  # noqa: BLE001
        logger.info(f"[GROUPS] no {tf} bars for {symbol}: {e}")
        return None


def _levels(h1, d1) -> dict[str, Any]:
    last = float(h1["close"].iloc[-1])
    day0 = datetime.fromtimestamp(int(h1["time"].iloc[-1]), UTC).replace(hour=0, minute=0, second=0).timestamp()
    today = h1[h1["time"] >= day0]
    prev = h1[(h1["time"] < day0) & (h1["time"] >= day0 - 86400)]
    out = {"price": last,
           "day_open": float(today["open"].iloc[0]) if len(today) else None,
           "day_high": float(today["high"].max()) if len(today) else None,
           "day_low": float(today["low"].min()) if len(today) else None,
           "prev_high": float(prev["high"].max()) if len(prev) else None,
           "prev_low": float(prev["low"].min()) if len(prev) else None}
    if d1 is not None and len(d1) >= 6:
        highs = [float(x) for x in d1["high"].iloc[-6:-1]]
        lows = [float(x) for x in d1["low"].iloc[-6:-1]]
        out["week_high"], out["week_low"] = max(highs), min(lows)
    above = [v for k, v in out.items() if k not in ("price", "day_open") and v and v > last]
    below = [v for k, v in out.items() if k not in ("price", "day_open") and v and v < last]
    out["resistance"] = min(above) if above else None
    out["support"] = max(below) if below else None
    ema = h1["close"].ewm(span=20).mean()
    out["trend_h1"] = ("up" if last > float(ema.iloc[-1]) and float(ema.iloc[-1]) > float(ema.iloc[-6]) else
                       "down" if last < float(ema.iloc[-1]) and float(ema.iloc[-1]) < float(ema.iloc[-6]) else "sideways")
    return out


def render(df, symbol: str, path: Path, title: str, hlines: list[tuple[float, str, str]],
           marks: list[tuple[int, float, str]] | None = None) -> str | None:
    """Candles plus labelled horizontal lines (price, label, colour). Returns the PNG path."""
    try:
        import matplotlib
        matplotlib.use("Agg")
        import mplfinance as mpf
        import pandas as pd
    except Exception:  # noqa: BLE001
        return None
    try:
        d = df.copy()
        d.index = pd.to_datetime(d["time"], unit="s")
        d = d[["open", "high", "low", "close"]].rename(columns=str.capitalize)
        mc = mpf.make_marketcolors(up="#16a34a", down="#dc2626", edge="inherit", wick="inherit")
        style = mpf.make_mpf_style(base_mpf_style="nightclouds", marketcolors=mc, gridstyle=":", facecolor="#0b1220",
                                   figcolor="#0b1220", rc={"font.size": 9})
        lines = [(float(v), lab, col) for v, lab, col in hlines if v]
        lo = min([float(d["Low"].min())] + [v for v, _, _ in lines])
        hi = max([float(d["High"].max())] + [v for v, _, _ in lines])
        pad = (hi - lo) * 0.06 or 1.0
        fig, axes = mpf.plot(d, type="candle", style=style, figsize=(10, 5.6), returnfig=True,
                             ylabel="", datetime_format="%d %b %H:%M", xrotation=0, ylim=(lo - pad, hi + pad))
        ax = axes[0]
        for v, lab, col in lines:
            ax.axhline(v, color=col, linestyle="--", linewidth=1.0, alpha=0.9)
            ax.text(1, v, f"{lab} {T.px(v)} ", color=col, fontsize=9, va="bottom", ha="right",
                    transform=ax.get_yaxis_transform(), fontweight="bold")
        for i, v, col in marks or []:
            ax.scatter([i], [v], s=40, color=col, zorder=5)
        fig.suptitle(title, color="#e5e7eb", fontsize=13, x=0.06, ha="left", y=0.97)
        fig.text(0.99, 0.01, "Alpha Vantiq Capital", color="#64748b", fontsize=8, ha="right")
        fig.subplots_adjust(left=0.08, right=0.97, top=0.9, bottom=0.1)
        path.parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(path, dpi=110)
        import matplotlib.pyplot as plt
        plt.close(fig)
        return str(path)
    except Exception as e:  # noqa: BLE001
        logger.info(f"[GROUPS] chart for {symbol} failed: {e}")
        return None


async def review_facts(symbols: list[str], kind: str) -> tuple[dict[str, Any], str | None]:
    """Facts for every symbol, and one chart (of the first symbol that has data)."""
    markets, chart = [], None
    for sym in symbols:
        h1 = await bars(sym, "H1", 72)
        if h1 is None or len(h1) < 25:
            continue
        d1 = await bars(sym, "D1", 10)
        lv = _levels(h1, d1)
        move = T.pips(sym, "BUY", lv["day_open"], lv["price"]) if lv.get("day_open") else None
        markets.append({"name": T.name(sym), "symbol": sym, "price": round(lv["price"], 3),
                        "change_today": T.fmt_pips(sym, move) if move is not None else None,
                        "change_pips_label": T.fmt_pips(sym, move) if move is not None else None,
                        "today_range": [lv.get("day_low"), lv.get("day_high")],
                        "yesterday_high": lv.get("prev_high"), "yesterday_low": lv.get("prev_low"),
                        "week_high": lv.get("week_high"), "week_low": lv.get("week_low"),
                        "resistance": lv.get("resistance"), "support": lv.get("support"),
                        "hourly_trend": lv["trend_h1"]})
        if chart is None:
            lines = [(lv.get("prev_high"), "PDH", "#f59e0b"), (lv.get("prev_low"), "PDL", "#f59e0b"),
                     (lv.get("resistance"), "R", "#ef4444"), (lv.get("support"), "S", "#22c55e")]
            seen, uniq = set(), []
            for v, lab, col in lines:
                if v and round(v, 2) not in seen:
                    seen.add(round(v, 2))
                    uniq.append((v, lab, col))
            chart = render(h1.tail(60), sym, CHART_DIR / f"review_{kind}_{int(time.time())}.png",
                           f"{T.name(sym)} · H1", uniq)
    return {"session": kind, "markets": markets}, chart


async def trade_chart(symbol: str, side: str, entry: float | None, sl: float | None, tps: list[float],
                      tps_hit: list[int], key: str) -> str | None:
    """M15 chart of a signal with its entry, SL and targets - the screenshot for a result post."""
    df = await bars(symbol, "M15", 96)
    if df is None or len(df) < 10 or entry is None:
        return None
    lines = [(entry, "Entry", "#93c5fd")]
    if sl:
        lines.append((sl, "SL", "#ef4444"))
    for i, tp in enumerate(tps[:5], start=1):
        lines.append((tp, f"TP{i}{' ✓' if i in (tps_hit or []) else ''}", "#22c55e" if i in (tps_hit or []) else "#86efac"))
    safe = "".join(ch for ch in str(key) if ch.isalnum())[:24]
    return render(df, symbol, CHART_DIR / f"trade_{safe}_{int(time.time())}.png",
                  f"{T.name(symbol)} {side}", lines)


def prune(days: int = 7) -> None:
    """Old chart files go; the posts already carry the image."""
    try:
        cut = time.time() - days * 86400
        for p in CHART_DIR.glob("*.png"):
            if p.stat().st_mtime < cut:
                p.unlink(missing_ok=True)
    except OSError:
        pass
