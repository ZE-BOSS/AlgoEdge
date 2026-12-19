"""
backend/scalper/sim.py - the Scalping Bot, tick by tick, on past prices.

Mirrors backend/scalper/engine.py so a backtest measures what the live bot does:

  * each side holds `levels` stop orders `step` apart, the first `first_offset` from the mid price; a stop order
    fills when the ask (buy) / bid (sell) reaches it, at that price or worse, plus `slip`
  * every fill carries `initial_sl`; the stop then trails `trail_distance` behind the price once `trail_start` in
    profit, moving only by at least `trail_step`; a stop fills at the tick that crosses it, minus `slip`
  * reopen: a side that has had fills and holds no position is laid again around the new price (the other side
    stays); both: the other side's unfilled orders move with it when it holds nothing
  * new grids only in session hours and with the spread at most `max_spread`; outside the session the orders already
    working stay and fill as usual, only nothing new is laid (the research's session mask - removing the orders at
    the session end instead turned the +$1,900 NY-hours result into a loss)
  * `pauses` [(from, to) epoch]: news. At `from` everything is closed and removed; nothing is laid until `to`
  * `daily_loss_pct`: the day's result, open positions included, reaches that share of the day's start balance ->
    everything closed, nothing more that UTC day
  * the balance hits zero (equity, open positions included) -> blown: everything closed, the test stops there
  * `relay_hours`: at each new period of the UTC clock a side holding no position has its unfilled grid laid again at
    the price (as the engine does)

Money = price move x lots x `contract` (100 per lot on gold).
"""
from __future__ import annotations


def simulate(t, bid, ask, r: dict, balance: float, contract: float = 100.0, slip: float = 0.0,
             pauses: list[tuple[float, float]] | None = None, lot: float | None = None) -> dict:
    """t, bid, ask: equal-length sequences in time order (epoch seconds)."""
    n_lv = int(r["levels"])
    lot = float(lot if lot is not None else r["lot"])
    step, off = float(r["step"]), float(r["first_offset"])
    isl, trd = float(r["initial_sl"]), float(r["trail_distance"])
    trs, tst = float(r["trail_start"]), float(r["trail_step"])
    cool = float(r.get("cooldown_s") or 0)
    max_spread = float(r["max_spread"])
    both = r.get("mode") == "both"
    lim = float(r.get("daily_loss_pct") or 0) / 100.0
    s_a, s_b = int(r["session_start_utc"]) % 24, int(r["session_end_utc"]) % 24
    pv = lot * contract
    relay_s = float(r.get("relay_hours") or 0) * 3600.0
    rper = None

    def in_session(h: int) -> bool:
        if s_a == s_b:
            return True
        return s_a <= h < s_b if s_a < s_b else (h >= s_a or h < s_b)

    pauses = sorted(pauses or [])
    pi = 0
    orders = {0: [], 1: []}                  # side -> prices, nearest first (0 buy stops, 1 sell stops)
    laid = [0, 0]
    used = [False, False]
    side_free = [-1e18, -1e18]
    pos: list[list] = []                     # [side, entry, stop, t_in]
    bal = float(balance)
    peak_eq = bal
    max_dd = max_dd_pct = 0.0
    trades: list[tuple] = []                 # t_in, t_out, side, entry, exit, pnl, reason
    day = None
    day_start = bal
    day_pnl = 0.0
    halted_day = None
    blown_at = None
    paused = False
    grids = 0
    max_open = 0

    def close(p, px, tt, reason):
        nonlocal bal, day_pnl
        pnl = ((px - p[1]) if p[0] == 0 else (p[1] - px)) * pv
        bal += pnl
        day_pnl += pnl
        trades.append((p[3], tt, p[0], p[1], px, pnl, reason))
        side_free[p[0]] = tt

    nt = len(t)
    for i in range(nt):
        tt, b, a = float(t[i]), float(bid[i]), float(ask[i])
        # ── the day ──
        d = int(tt // 86400)
        if d != day:
            day, day_start, day_pnl = d, bal, 0.0
        # ── news pause ──
        while pi < len(pauses) and pauses[pi][1] <= tt:
            pi += 1
        now_paused = pi < len(pauses) and pauses[pi][0] <= tt < pauses[pi][1]
        if now_paused:
            if not paused:
                for p in pos:
                    close(p, (b - slip) if p[0] == 0 else (a + slip), tt, "news")
                pos = []
                orders = {0: [], 1: []}
                laid, used = [0, 0], [False, False]
                paused = True
            continue
        paused = False
        # ── re-lay the unfilled grid every relay_hours ──
        if relay_s > 0:
            per = int(tt // relay_s)
            if rper is None:
                rper = per
            elif per != rper:
                rper = per
                for s in (0, 1):
                    if orders[s] and not any(p[0] == s for p in pos):
                        used[s] = True
        # ── fills ──
        bo, so = orders[0], orders[1]
        while bo and a >= bo[0]:
            px = bo.pop(0)
            e = max(px, a) + slip
            pos.append([0, e, e - isl, tt])
        while so and b <= so[0]:
            px = so.pop(0)
            e = min(px, b) - slip
            pos.append([1, e, e + isl, tt])
        if len(pos) > max_open:
            max_open = len(pos)
        # ── stops ──
        if pos:
            keep = []
            for p in pos:
                if p[0] == 0 and b <= p[2]:
                    close(p, min(p[2], b) - slip, tt, "trail" if p[2] > p[1] else "stop")
                elif p[0] == 1 and a >= p[2]:
                    close(p, max(p[2], a) + slip, tt, "trail" if p[2] < p[1] else "stop")
                else:
                    keep.append(p)
            pos = keep
        # ── equity, drawdown, ruin ──
        flo = 0.0
        for p in pos:
            flo += ((b - p[1]) if p[0] == 0 else (p[1] - a)) * pv
        eq = bal + flo
        if eq > peak_eq:
            peak_eq = eq
        elif peak_eq - eq > max_dd:
            max_dd = peak_eq - eq
            max_dd_pct = max(max_dd_pct, max_dd / peak_eq * 100 if peak_eq > 0 else 100.0)
        if eq <= 0:
            for p in pos:
                close(p, (b - slip) if p[0] == 0 else (a + slip), tt, "blown")
            pos = []
            blown_at = tt
            break
        # ── the day's loss limit ──
        if halted_day == d:
            continue
        if lim > 0 and day_start > 0 and day_pnl + flo <= -lim * day_start:      # open losses count too
            for p in pos:
                close(p, (b - slip) if p[0] == 0 else (a + slip), tt, "daily limit")
            pos = []
            orders = {0: [], 1: []}
            laid, used = [0, 0], [False, False]
            halted_day = d
            continue
        # ── lay / re-lay ──
        h = int(tt // 3600) % 24
        if in_session(h) and a - b <= max_spread:
            for s in (0, 1):
                if laid[s] and len(orders[s]) < laid[s]:
                    used[s] = True
            mid = (a + b) / 2
            done = [False, False]
            for s in (0, 1):
                if done[s]:
                    continue
                nopen = 0
                for p in pos:
                    if p[0] == s:
                        nopen += 1
                if nopen or (orders[s] and not used[s]) or tt - side_free[s] < cool:
                    continue
                sides = [s]
                o = 1 - s
                if both and not any(p[0] == o for p in pos):
                    sides.append(o)
                for x in sides:
                    orders[x] = [mid + off + k * step if x == 0 else mid - off - k * step for k in range(n_lv)]
                    laid[x], used[x], done[x] = n_lv, False, True
                grids += 1
        # ── trail ──
        for p in pos:
            if p[0] == 0:
                if b - p[1] >= trs:
                    ns = b - trd
                    if ns >= p[2] + tst:
                        p[2] = ns
            else:
                if p[1] - a >= trs:
                    ns = a + trd
                    if ns <= p[2] - tst:
                        p[2] = ns
    # what is still open at the end is closed at the last price
    if pos and nt:
        b, a, tt = float(bid[nt - 1]), float(ask[nt - 1]), float(t[nt - 1])
        for p in pos:
            close(p, (b - slip) if p[0] == 0 else (a + slip), tt, "end")
    return {"trades": trades, "end_balance": bal, "max_dd": max_dd, "max_dd_pct": max_dd_pct, "blown_at": blown_at,
            "grids": grids, "max_open": max_open, "lot": lot}


def decimate(t, bid, ask, thr: float):
    """Keep a tick when the mid has moved at least `thr` since the last kept one, or the spread changed by that much.
    A grid $1.68 apart does not see moves of a few cents; this cuts gold's ~500k ticks a day to a tenth."""
    import numpy as np

    t, bid, ask = np.asarray(t, float), np.asarray(bid, float), np.asarray(ask, float)
    if len(t) == 0:
        return t, bid, ask
    keep = np.zeros(len(t), bool)
    keep[0] = keep[-1] = True
    lm, ls = (bid[0] + ask[0]) / 2, ask[0] - bid[0]
    mid = (bid + ask) / 2
    spr = ask - bid
    for i in range(1, len(t)):
        if abs(mid[i] - lm) >= thr or abs(spr[i] - ls) >= thr:
            keep[i] = True
            lm, ls = mid[i], spr[i]
    return t[keep], bid[keep], ask[keep]


def stats(events: list[tuple[float, float]], balance: float, intra: list[tuple[float, float]] | None = None) -> dict:
    """events: (time, P&L) in time order on one balance. intra: (time, worst open loss) to count in the drawdown."""
    from datetime import datetime, timezone

    UTC = timezone.utc
    eq = peak = float(balance)
    dd = dd_pct = 0.0
    wins = [p for _, p in events if p > 0]
    losses = [p for _, p in events if p < 0]
    months: dict[str, float] = {}
    days: dict[str, float] = {}
    curve = []
    blown = None
    intra = dict(intra or [])
    for tt, p in events:
        low = eq + min(0.0, intra.get(tt, 0.0))
        if peak - low > dd:
            dd = peak - low
            dd_pct = max(dd_pct, dd / peak * 100 if peak > 0 else 100.0)
        eq += p
        k = datetime.fromtimestamp(tt, UTC)
        months[k.strftime("%Y-%m")] = months.get(k.strftime("%Y-%m"), 0.0) + p
        days[k.strftime("%Y-%m-%d")] = days.get(k.strftime("%Y-%m-%d"), 0.0) + p
        if eq > peak:
            peak = eq
        elif peak - eq > dd:
            dd = peak - eq
            dd_pct = max(dd_pct, dd / peak * 100 if peak > 0 else 100.0)
        curve.append((tt, eq))
        if eq <= 0 and blown is None:
            blown = tt
            break
    # one point per day for the chart
    daily_curve, last = [], {}
    for tt, e in curve:
        last[datetime.fromtimestamp(tt, UTC).strftime("%Y-%m-%d")] = e
    daily_curve = [[d, round(e, 2)] for d, e in sorted(last.items())]
    net = eq - balance
    gl = -sum(losses)
    dvals = list(days.values())
    return {"start": balance, "end": round(eq, 2), "net": round(net, 2), "return_pct": round(net / balance * 100, 1),
            "max_dd": round(dd, 2), "max_dd_pct": round(dd_pct, 1), "trades": len(events), "wins": len(wins),
            "losses": len(losses), "win_rate": round(100 * len(wins) / len(events), 1) if events else None,
            "profit_factor": round(sum(wins) / gl, 2) if gl > 0 else None,
            "avg_win": round(sum(wins) / len(wins), 2) if wins else 0.0,
            "avg_loss": round(-gl / len(losses), 2) if losses else 0.0,
            "best_day": round(max(dvals), 2) if dvals else 0.0, "worst_day": round(min(dvals), 2) if dvals else 0.0,
            "days": len(dvals), "losing_days": sum(1 for x in dvals if x < 0),
            "months": {k: round(v, 2) for k, v in sorted(months.items())},
            "blown": blown is not None, "blown_at": datetime.fromtimestamp(blown, UTC).isoformat() if blown else None,
            "calmar": round((net / balance * 100) / dd_pct, 2) if dd_pct > 0 else None,
            "curve": daily_curve}


def per_day(trades) -> dict:
    out: dict[str, float] = {}
    from datetime import datetime, timezone

    for tr in trades:
        k = datetime.fromtimestamp(tr[1], timezone.utc).strftime("%Y-%m-%d")
        out[k] = out.get(k, 0.0) + tr[5]
    return out


