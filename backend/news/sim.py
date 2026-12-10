"""
backend/news/sim.py - one news release, tick by tick, under the news trading rules.

Used by the backtester (backend/news/backtest.py) and the research scripts, so the page and the research measure
the same thing. Deliberately mirrors what engine.py does live:

  * the grid is laid `lead_seconds` before the release around the mid price; every order carries `initial_sl`
  * a stop order fills when the bid (sell) / ask (buy) reaches it, at that tick's price plus slippage
    (more slippage in the release minute)
  * each position's stop trails `trail_distance` behind the best price once it is `trail_start` in profit, and only
    moves when it improves by `trail_step` and at most once every `lag` seconds (the time a modify takes live)
  * a stop fills at the tick that crosses it, minus slippage
  * `opposite == cancel_first`: the first fill cancels the other side; `rearm_after_reversal` then lays one fresh
    grid the other way once the first side is fully stopped out at a loss (never after a profitable exit)
  * `end_on_trail_exit`: the first position closed in profit by its trailed stop (from 5 s before the release on) ends
    the release - everything else is closed at that tick, no order is left
  * `max_loss_pct` (with `balance`): once realised + open loss reaches that share of the balance, everything is closed
  * unfilled orders are removed `cancel_unfilled_after_min` after the release, everything is closed `flat_after_min`
    after it

Money: price move x lots x contract size (100 oz per lot on gold), so results are in the account currency.
"""
from __future__ import annotations

import random
from typing import Iterable

from backend.news.rules import lots as ladder_lots


def simulate(ticks: Iterable[tuple[float, float, float]], release_ts: float, r: dict, base_lot: float,
             contract: float = 100.0, vol_min: float = 0.01, vol_step: float = 0.01, vol_max: float = 100.0,
             slip_news: float | None = None, slip_norm: float | None = None, lag: float = 0.0, reject: float = 0.0,
             seed: int = 5, balance: float | None = None) -> dict | None:
    """ticks: (epoch seconds, bid, ask) in time order. Returns None when there are no ticks before the grid time.
    Slippage in price units; by default the instrument's `slippage` setting (a fifth of it after the release minute)."""
    if slip_news is None:
        slip_news = float(r.get("slippage", 0.25))
    if slip_norm is None:
        slip_norm = slip_news / 5
    rnd = random.Random(seed)
    ticks = list(ticks)
    t_place = release_ts - float(r["lead_seconds"])
    before = [x for x in ticks if x[0] <= t_place]
    if not before:
        return None
    t_cancel = release_ts + float(r["cancel_unfilled_after_min"]) * 60
    t_flat = release_ts + float(r["flat_after_min"]) * 60
    L = ladder_lots(r, base_lot, vol_min, vol_step, vol_max)
    step, off = float(r["step"]), float(r["first_offset"])
    isl, trd, trs, tst = float(r["initial_sl"]), float(r["trail_distance"]), float(r["trail_start"]), float(r["trail_step"])

    def grid(mid: float, side: str) -> list[list]:
        # nearest first: buys climb away from the price, sells fall away from it
        return [[mid + off + i * step if side == "B" else mid - off - i * step, v] for i, v in enumerate(L)]

    b0, a0 = before[-1][1], before[-1][2]
    buys, sells = grid((b0 + a0) / 2, "B"), grid((b0 + a0) / 2, "S")
    spread_at_place = a0 - b0
    pos: list[list] = []                    # side, entry, lot, stop, last stop move time, best price
    realised = 0.0
    worst_float = 0.0
    max_lots = 0.0
    fills = {"B": 0, "S": 0}
    first_side = None
    rearmed = False
    closes = {"stop": 0, "time": 0, "trail_end": 0, "loss_limit": 0}
    end_on_trail = bool(r.get("end_on_trail_exit", False))
    loss_cap = (float(r.get("max_loss_pct") or 0) / 100.0 * balance) if balance else 0.0
    profit_exit = False
    ended = None
    rel_spreads = []
    hi = lo = (b0 + a0) / 2
    last = before[-1]
    for t, bid, ask in ticks:
        if t <= t_place:
            continue
        last = (t, bid, ask)
        if t >= t_flat:
            break
        if release_ts <= t < release_ts + 60:
            rel_spreads.append(ask - bid)
        mid = (bid + ask) / 2
        hi, lo = max(hi, mid), min(lo, mid)
        slip = slip_news if 0 <= t - release_ts < 60 else slip_norm
        if t >= t_cancel and (buys or sells):
            buys, sells = [], []
        # fills: only the nearest order of each side can be reached first
        while buys and ask >= buys[0][0]:
            px, v = buys.pop(0)
            if reject and 0 <= t - release_ts < 60 and rnd.random() < reject:
                continue                                        # requote / off quotes: the order is gone
            e = max(px, ask) + slip
            pos.append(["B", e, v, e - isl, t, e])
            fills["B"] += 1
            first_side = first_side or "B"
        while sells and bid <= sells[0][0]:
            px, v = sells.pop(0)
            if reject and 0 <= t - release_ts < 60 and rnd.random() < reject:
                continue
            e = min(px, bid) - slip
            pos.append(["S", e, v, e + isl, t, e])
            fills["S"] += 1
            first_side = first_side or "S"
        if r["opposite"] == "cancel_first" and first_side and not rearmed:
            if first_side == "B":
                sells = []
            else:
                buys = []
        # stops: trail, then check
        still = []
        trail_exit = False
        for p in pos:
            s, e, v, stp, tm, best = p
            px = bid if s == "B" else ask
            best = max(best, px) if s == "B" else min(best, px)
            p[5] = best
            gain = (px - e) if s == "B" else (e - px)
            if gain >= trs and t - tm >= lag:
                ns = (px - trd) if s == "B" else (px + trd)
                if (s == "B" and ns >= stp + tst) or (s == "S" and ns <= stp - tst):
                    p[3] = stp = ns
                    p[4] = t
            if (s == "B" and bid <= stp) or (s == "S" and ask >= stp):
                x = (min(stp, bid) - slip) if s == "B" else (max(stp, ask) + slip)
                got = ((x - e) if s == "B" else (e - x)) * v * contract
                realised += got
                closes["stop"] += 1
                if got > 0:
                    profit_exit = True
                    trail_exit = trail_exit or t >= release_ts - 5
                continue
            still.append(p)
        pos = still
        if end_on_trail and trail_exit:
            # the spike is over for us: close the rest at this tick, remove every order
            for s, e, v, *_ in pos:
                x = (bid - slip) if s == "B" else (ask + slip)
                realised += ((x - e) if s == "B" else (e - x)) * v * contract
                closes["trail_end"] += 1
            pos, buys, sells = [], [], []
            ended = "trail_exit"
            break
        if loss_cap > 0:
            flo_now = sum(((bid - e) if s == "B" else (e - ask)) * v * contract for s, e, v, *_ in pos)
            if realised + flo_now <= -loss_cap:
                for s, e, v, *_ in pos:
                    x = (bid - slip) if s == "B" else (ask + slip)
                    realised += ((x - e) if s == "B" else (e - x)) * v * contract
                    closes["loss_limit"] += 1
                worst_float = min(worst_float, realised)
                pos, buys, sells = [], [], []
                ended = "loss_limit"
                break
        if (r["opposite"] == "cancel_first" and r.get("rearm_after_reversal") and first_side and not rearmed
                and not pos and fills[first_side] and t < t_cancel and not profit_exit):
            if first_side == "B":
                sells = grid(mid, "S")
            else:
                buys = grid(mid, "B")
            rearmed = True
        flo = sum(((bid - e) if s == "B" else (e - ask)) * v * contract for s, e, v, *_ in pos)
        worst_float = min(worst_float, realised + flo)
        max_lots = max(max_lots, sum(p[2] for p in pos))
    t, bid, ask = last
    t_end = t if ended else min(t_flat, t)               # when the release was over (the scalper may trade again)
    for s, e, v, *_ in pos:
        realised += ((bid - e) if s == "B" else (e - ask)) * v * contract
        closes["time"] += 1
    rel_spreads.sort()
    return {"pnl": round(realised, 2), "worst_float": round(worst_float, 2), "max_lots": round(max_lots, 2),
            "fills_buy": fills["B"], "fills_sell": fills["S"], "first_side": first_side, "rearmed": rearmed,
            "closed_by_stop": closes["stop"], "closed_at_time": closes["time"], "ended": ended, "t_end": t_end,
            "closed_at_trail_end": closes["trail_end"], "closed_at_loss_limit": closes["loss_limit"],
            "move_up": round(hi - (b0 + a0) / 2, 2), "move_down": round((b0 + a0) / 2 - lo, 2),
            "spread_at_place": round(spread_at_place, 3),
            "spread_release_max": round(rel_spreads[-1], 3) if rel_spreads else None,
            "spread_release_median": round(rel_spreads[len(rel_spreads) // 2], 3) if rel_spreads else None,
            "base_lot": base_lot, "lots_per_side": round(sum(ladder_lots(r, base_lot, vol_min, vol_step, vol_max)), 2)}


def summarise(results: list[dict | None], balance: float) -> dict:
    """Totals over a set of releases (None = no data for that release)."""
    ok = [x for x in results if x]
    pnl = [x["pnl"] for x in ok]
    eq = pk = 0.0
    dd = 0.0
    for p in pnl:
        eq += p
        pk = max(pk, eq)
        dd = max(dd, pk - eq)
    wins = [p for p in pnl if p > 0]
    losses = [p for p in pnl if p < 0]
    gl = -sum(losses)
    return {"events": len(ok), "net": round(sum(pnl), 2), "return_pct": round(100 * sum(pnl) / balance, 1) if balance else None,
            "in_profit": len(wins), "win_rate": round(100 * len(wins) / len(ok), 1) if ok else None,
            "profit_factor": round(sum(wins) / gl, 2) if gl else None,
            "avg_win": round(sum(wins) / len(wins), 2) if wins else 0, "avg_loss": round(sum(losses) / len(losses), 2) if losses else 0,
            "best": max(pnl) if pnl else 0, "worst": min(pnl) if pnl else 0, "max_drawdown": round(dd, 2),
            "max_drawdown_pct": round(100 * dd / balance, 1) if balance else None,
            "worst_open_loss": min((x["worst_float"] for x in ok), default=0),
            "worst_open_loss_pct": round(100 * -min((x["worst_float"] for x in ok), default=0) / balance, 1) if balance else None,
            "max_lots": max((x["max_lots"] for x in ok), default=0)}
