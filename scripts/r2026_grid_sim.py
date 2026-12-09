"""Always-on stop grid ("the news grid without the news"), tick by tick - research simulator.

Same mechanics as backend/news/sim.py (the news engine): buy stops above and sell stops below the price, every fill
gets `isl` as its stop, the stop trails `trd` behind the best price once the position is `trs` in profit and only moves
when it improves by `tst`; stop orders fill at the tick that reaches them plus slippage, stops fill at the tick that
crosses them minus slippage. What is new:

  * the grid re-arms by itself (no release time), around the mid price of the tick that re-arms it
  * mode 0 ONE-WAY   the first fill cancels the other side; once every position is closed, any orders left are
                     cancelled and a fresh grid goes in on both sides
         1 BOTH      both sides stay; each side is re-laid on its own as soon as it has had fills and has no open
                     position left (buy and sell can be open at once - the "keep both / reopen the buy" variant);
                     when a side is re-laid, the other side's unfilled grid moves to the same price too
         2 FLIP      like BOTH, but a fill on one side closes every open position of the other side
                     ("take the sell out when the buy reopens")
         3 REOPEN    like BOTH, but only the side that was taken out is re-laid at the new price; the other side's
                     orders stay where they were (so after a move the far side waits for a real reversal)
  * `allow[i]` = 0 forbids laying a NEW grid at that tick (zone-only / session tests); open orders keep working
  * money lives in a POT of size P carved out of a fund. Every `harvest` seconds the realised profit above P goes back
    to the fund (skim). If the pot's equity falls to `blow` x P it is blown: everything is closed and the fund tops it
    back up to P ("anyone that gets blown gets blown, we put a new one"). The fund pays the whole loss, also what a gap
    took below zero (no negative-balance protection assumed). If the fund goes negative it is ruined and trading stops.

Prices in the instrument's own units; `pv` = account money per 1.0 price move per 1 lot.
"""
from __future__ import annotations

import numpy as np
from numba import njit

MAXP = 400


@njit(cache=True)
def run(t, bid, ask, allow, lots, step, off, isl, trd, trs, tst, slip, mode, cooldown, pv,
        pot, fund0, harvest, blow, lock, day0, ndays, curve_dt):
    n = lots.shape[0]
    # pending orders: [side][level] price, lot; head index = nearest not yet filled
    ppx = np.zeros((2, n))
    plot = np.zeros((2, n))
    phead = np.zeros(2, np.int64)
    pcnt = np.zeros(2, np.int64)         # 0 = no grid on that side
    used = np.zeros(2, np.int64)         # the side's current grid has had a fill
    # positions
    ps = np.zeros(MAXP, np.int64)        # 0 buy, 1 sell
    pe = np.zeros(MAXP)
    pl = np.zeros(MAXP)
    psl = np.zeros(MAXP)
    pa = np.zeros(MAXP, np.int64)        # active
    npos = 0
    nopen = np.zeros(2, np.int64)
    bal = pot
    fund = fund0 - pot
    injected = pot
    blows = 0
    harvests = 0
    harvested = 0.0
    next_h = t[0] + harvest if harvest > 0 else 1e30
    last_flat = -1e30
    side_free = np.full(2, -1e30)
    daily = np.zeros(ndays)
    ncurve = int((t[-1] - t[0]) / curve_dt) + 2
    curve = np.zeros(ncurve)
    ci = 0
    next_c = t[0]
    wins = 0
    losses = 0
    gw = 0.0
    gl = 0.0
    nclose = 0
    max_lots = 0.0
    worst_eq = pot
    fills = 0
    grids = 0
    blow_times = np.zeros(4000)
    ruin_t = 0.0
    for i in range(t.shape[0]):
        ti = t[i]
        b = bid[i]
        a = ask[i]
        mid = 0.5 * (a + b)
        d = int(ti // 86400) - day0
        if d < 0:
            d = 0
        if d >= ndays:
            d = ndays - 1
        # ---- harvest
        if ti >= next_h:
            while next_h <= ti:
                next_h += harvest
            if lock == 1:
                flo = 0.0
                for k in range(npos):
                    if pa[k] == 1:
                        flo += ((b - pe[k]) if ps[k] == 0 else (pe[k] - a)) * pl[k] * pv
                if bal + flo > pot:
                    for k in range(npos):
                        if pa[k] == 1:
                            x = (b - slip) if ps[k] == 0 else (a + slip)
                            pnl = ((x - pe[k]) if ps[k] == 0 else (pe[k] - x)) * pl[k] * pv
                            bal += pnl
                            daily[d] += pnl
                            nclose += 1
                            if pnl > 0:
                                wins += 1
                                gw += pnl
                            else:
                                losses += 1
                                gl -= pnl
                            pa[k] = 0
                    npos = 0
                    nopen[0] = 0
                    nopen[1] = 0
                    pcnt[0] = 0
                    pcnt[1] = 0
                    used[0] = 0
                    used[1] = 0
            if bal > pot:
                harvested += bal - pot
                fund += bal - pot
                bal = pot
                harvests += 1
        # ---- lay new grids
        if allow[i] == 1:
            if mode == 0:
                if nopen[0] + nopen[1] == 0 and (pcnt[0] == 0 and pcnt[1] == 0 or used[0] + used[1] > 0):
                    if ti - last_flat >= cooldown:
                        for s in range(2):
                            for j in range(n):
                                ppx[s, j] = (mid + off + j * step) if s == 0 else (mid - off - j * step)
                                plot[s, j] = lots[j]
                            phead[s] = 0
                            pcnt[s] = n
                            used[s] = 0
                        grids += 1
            else:
                for s in range(2):
                    if nopen[s] == 0 and (pcnt[s] == 0 or used[s] > 0) and ti - side_free[s] >= cooldown:
                        # re-lay this side - and move the other side's grid to the same price if that side is not
                        # holding anything (otherwise an unfilled side is stranded where the market was hours ago)
                        for q in range(2):
                            if q != s and (nopen[q] > 0 or mode == 3):
                                continue
                            for j in range(n):
                                ppx[q, j] = (mid + off + j * step) if q == 0 else (mid - off - j * step)
                                plot[q, j] = lots[j]
                            phead[q] = 0
                            pcnt[q] = n
                            used[q] = 0
                        grids += 1
        # ---- fills
        for s in range(2):
            while pcnt[s] > 0 and phead[s] < pcnt[s]:
                px = ppx[s, phead[s]]
                if (s == 0 and a >= px) or (s == 1 and b <= px):
                    if npos >= MAXP:
                        # compact
                        m = 0
                        for k in range(npos):
                            if pa[k] == 1:
                                ps[m] = ps[k]; pe[m] = pe[k]; pl[m] = pl[k]; psl[m] = psl[k]; pa[m] = 1
                                m += 1
                        npos = m
                        if npos >= MAXP:
                            break
                    e = (max(px, a) + slip) if s == 0 else (min(px, b) - slip)
                    ps[npos] = s
                    pe[npos] = e
                    pl[npos] = plot[s, phead[s]]
                    psl[npos] = (e - isl) if s == 0 else (e + isl)
                    pa[npos] = 1
                    npos += 1
                    nopen[s] += 1
                    used[s] = 1
                    phead[s] += 1
                    fills += 1
                    o = 1 - s
                    if mode == 0:
                        pcnt[o] = 0                      # first fill cancels the other side
                    elif mode == 2 and nopen[o] > 0:     # flip: close the other side
                        for k in range(npos):
                            if pa[k] == 1 and ps[k] == o:
                                x = (b - slip) if o == 0 else (a + slip)
                                pnl = ((x - pe[k]) if o == 0 else (pe[k] - x)) * pl[k] * pv
                                bal += pnl
                                daily[d] += pnl
                                nclose += 1
                                if pnl > 0:
                                    wins += 1
                                    gw += pnl
                                else:
                                    losses += 1
                                    gl -= pnl
                                pa[k] = 0
                        nopen[o] = 0
                        side_free[o] = ti
                else:
                    break
        # ---- trail, stops, floating
        flo = 0.0
        lots_open = 0.0
        for k in range(npos):
            if pa[k] == 0:
                continue
            if ps[k] == 0:
                gain = b - pe[k]
                if gain >= trs:
                    ns = b - trd
                    if ns >= psl[k] + tst:
                        psl[k] = ns
                if b <= psl[k]:
                    x = min(psl[k], b) - slip
                    pnl = (x - pe[k]) * pl[k] * pv
                    bal += pnl
                    daily[d] += pnl
                    nclose += 1
                    if pnl > 0:
                        wins += 1
                        gw += pnl
                    else:
                        losses += 1
                        gl -= pnl
                    pa[k] = 0
                    nopen[0] -= 1
                    if nopen[0] == 0:
                        side_free[0] = ti
                    continue
                flo += (b - pe[k]) * pl[k] * pv
            else:
                gain = pe[k] - a
                if gain >= trs:
                    ns = a + trd
                    if ns <= psl[k] - tst:
                        psl[k] = ns
                if a >= psl[k]:
                    x = max(psl[k], a) + slip
                    pnl = (pe[k] - x) * pl[k] * pv
                    bal += pnl
                    daily[d] += pnl
                    nclose += 1
                    if pnl > 0:
                        wins += 1
                        gw += pnl
                    else:
                        losses += 1
                        gl -= pnl
                    pa[k] = 0
                    nopen[1] -= 1
                    if nopen[1] == 0:
                        side_free[1] = ti
                    continue
                flo += (pe[k] - a) * pl[k] * pv
            lots_open += pl[k]
        if lots_open > max_lots:
            max_lots = lots_open
        if mode == 0 and nopen[0] + nopen[1] == 0 and used[0] + used[1] > 0 and last_flat < side_free.max():
            last_flat = side_free.max()
        eq = bal + flo
        if eq < worst_eq:
            worst_eq = eq
        # ---- blown pot
        if eq <= blow * pot:
            for k in range(npos):
                if pa[k] == 1:
                    x = (b - slip) if ps[k] == 0 else (a + slip)
                    pnl = ((x - pe[k]) if ps[k] == 0 else (pe[k] - x)) * pl[k] * pv
                    bal += pnl
                    daily[d] += pnl
                    nclose += 1
                    losses += 1 if pnl <= 0 else 0
                    gl += -pnl if pnl <= 0 else 0.0
                    wins += 1 if pnl > 0 else 0
                    gw += pnl if pnl > 0 else 0.0
                    pa[k] = 0
            npos = 0
            nopen[0] = 0
            nopen[1] = 0
            pcnt[0] = 0
            pcnt[1] = 0
            used[0] = 0
            used[1] = 0
            if blows < 4000:
                blow_times[blows] = ti
            blows += 1
            # the fund pays the WHOLE loss: a gap that takes the pot below zero is not forgiven
            top = pot - bal
            fund -= top
            injected += top
            bal = pot
            last_flat = ti
            side_free[0] = ti
            side_free[1] = ti
            eq = pot
            if fund < 0.0:                         # the fund cannot pay for a new pot: ruined, trading stops
                ruin_t = ti
                if ci < ncurve:
                    curve[ci] = fund + eq
                    ci += 1
                break
        if ti >= next_c and ci < ncurve:
            curve[ci] = fund + eq
            ci += 1
            next_c += curve_dt
    # close what is open at the last tick traded
    b = bid[i]
    a = ask[i]
    for k in range(npos):
        if pa[k] == 1:
            pnl = ((b - pe[k]) if ps[k] == 0 else (pe[k] - a)) * pl[k] * pv
            bal += pnl
            daily[ndays - 1] += pnl
    final = fund + bal
    stats = np.array([final, blows, harvests, harvested, injected, nclose, wins, losses, gw, gl, max_lots,
                      worst_eq, fills, grids, ruin_t])
    return stats, daily, curve[:ci], blow_times[:min(blows, 4000)]


STAT_NAMES = ["final", "blows", "harvests", "harvested", "injected", "closes", "wins", "losses", "gross_win",
              "gross_loss", "max_lots", "worst_pot_equity", "fills", "grids", "ruin_t"]


def ladder(levels: int, kind: str) -> np.ndarray:
    if kind == "flat":
        m = [1.0] * levels
    elif kind == "linear":
        m = [float(i + 1) for i in range(levels)]
    else:                                   # double pairs 1,1,2,2,4,4 ...
        m = [float(2 ** (i // 2)) for i in range(levels)]
    return np.array(m)


def lots_for(levels: int, kind: str, pot: float, risk: float, isl: float, slip: float, pv: float,
             vmin: float, vstep: float, vmax: float = 100.0) -> tuple[np.ndarray, float]:
    """Base lot so that a whole side filled and stopped at `isl` loses `risk` x pot (never under the broker minimum).
    Returns (lots per level, the money one full side would lose)."""
    mult = ladder(levels, kind)
    per_base = float(mult.sum()) * (isl + 2 * slip) * pv
    base = risk * pot / per_base if per_base > 0 else vmin
    base = max(vmin, np.floor(base / vstep + 1e-9) * vstep)
    L = np.minimum(vmax, np.maximum(vmin, np.round(mult * base / vstep) * vstep))
    return L, float(L.sum() * (isl + 2 * slip) * pv)
