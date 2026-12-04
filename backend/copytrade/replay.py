"""Signal replay on M1 bars - the engine behind the copy-trading backtest.

Pure: no Telegram, no MT5, no database. Used by the backtester API
(backend/copytrade/backtest.py) and by scripts/channel_signal_backtest.py.

entry   market -> next bar's open after the message (+5 s); limit/zone -> first
        touch of the written entry within 12 h (else NO_FILL); stop -> first cross
exits   A "TP1 only" and B "split" (one leg per TP, weights by scheme, optional
        breakeven after TP1); provider follow-ups applied at their time
order   inside one bar the stop is assumed hit before any target (conservative)
horizon 5 days; still open then = closed at that bar's close
R       1R = the money lost at OUR stop (sl_frac x the provider's distance)
"""
from __future__ import annotations

import datetime as dt
import statistics as st
from dataclasses import dataclass, field

UTC = dt.timezone.utc
FILL_WINDOW_S = 12 * 3600
HORIZON_S = 5 * 86400
LATENCY_S = 5
RISK_USD = 100.0


# ── replay core (pure: no Telegram, no MT5) ─────────────────────────────────
@dataclass
class Sig:
    msg_id: int
    t: int                      # unix seconds, UTC
    side: str
    order_type: str
    entry: float | None
    sl: float
    tps: list[float]
    text: str = ""
    symbol: str = "XAUUSD"
    events: list = field(default_factory=list)   # (t, kind, new_price, close_fraction)
    zone_lo: float | None = None                 # an entry ZONE's bounds (None: a single entry price)
    zone_hi: float | None = None


@dataclass
class Result:
    status: str                 # FILLED / NO_FILL / NO_DATA
    entry: float | None = None
    fill_t: int | None = None
    r_tp1: float | None = None
    r_split: float | None = None
    tp1_hit: bool = False
    tps_hit: int = 0
    mfe_r: float = 0.0
    mae_r: float = 0.0
    exit_t: int | None = None
    how: str = ""
    exit_reason: str = ""       # how the last leg closed: SL / breakeven stop / moved stop / TPn / provider close / horizon
    exit_price: float | None = None
    leg_r: list = field(default_factory=list)      # each leg's result in R of our stop
    weights: list = field(default_factory=list)    # each leg's share of the position
    risk_px: float = 0.0                           # entry -> our stop, in price
    leg_filled: list = field(default_factory=list)  # layered zones: which legs filled (empty = all of them)


def _first_index(times, t):
    lo, hi = 0, len(times)
    while lo < hi:
        mid = (lo + hi) // 2
        if times[mid] < t:
            lo = mid + 1
        else:
            hi = mid
    return lo


SCHEMES = {"equal": None, "tp1": [1.0], "front": [0.5, 0.3, 0.2], "back": [0.2, 0.3, 0.5]}


def _weights(scheme, n):
    if isinstance(scheme, (list, tuple)) and scheme:
        # the user's own split_weights, as the live copier reads them (rules._weights_for):
        # fewer weights than legs -> the missing legs get the average of the given ones
        w = [float(x) for x in scheme][:n]
        w += [sum(w) / len(w)] * (n - len(w))
        tot = sum(w) or 1.0
        return [x / tot for x in w]
    w = SCHEMES.get(scheme) if isinstance(scheme, str) else scheme
    if not w:
        return [1.0 / n] * n
    w = (list(w) + [0.0] * n)[:n]
    tot = sum(w) or 1.0
    return [x / tot for x in w]


def replay(s: Sig, bars, sl_frac: float = 1.0, scheme="equal", be_after_tp1: bool = True,
           spread: float = 0.0, chase_rule: str = "market", tol_pct: float = 0.15,
           skip_if_tp1_passed: bool = False, be_after_tp: int | None = None,
           trail_ladder: bool = False, be_offset_pct: float = 0.0, max_legs: int = 0,
           zone_entry: str | None = None, on_first_fill: str = "market", cancel_after_tp: int = 1,
           expiry_h: float = 24.0, late_frac: float = 0.0) -> Result:
    """bars: dict of lists time/open/high/low/close, M1, time ascending (UTC seconds).

    zone_entry  how a signal with an entry ZONE is entered, as the live rule zone_entry:
              None = the old replay (every leg at the zone's near edge on first touch);
              "market" = every leg at market when the message arrives;
              "layer" = the live copier's limit orders spread through the zone, TP1's at
              the near edge, the last leg's at the far edge - with on_first_fill "keep"
              each fills only when price reaches it (unfilled ones cancelled once TP
              cancel_after_tp fills, after expiry_h, or when the signal ends); with
              on_first_fill "market" the rest is taken at market at the first fill, which
              is the old replay.

    sl_frac   our stop as a fraction of the provider's distance (1.0 = theirs). The
              result is in R of OUR stop, i.e. a fixed $ risk with the lot resized.
    scheme    how the position is split over the provider's targets (SCHEMES)
    be_after_tp1  move the rest to breakeven once TP1 fills (kept for old callers)
    be_after_tp   as the live rule: 0 = off, N = move the rest to breakeven once
              TPN fills (overrides be_after_tp1 when given)
    trail_ladder  as the live rule: TP1 -> breakeven, TP2 -> TP1, TP3 -> TP2 ...
    be_offset_pct the breakeven stop sits this % of the entry beyond it (in profit)
    max_legs  as the live rule: at most this many legs, the nearest targets, the last
              leg on the farthest target in the signal (0 = one leg per target)
    spread    one round-trip spread in price, charged to every filled trade
    chase_rule  a MARKET signal with a written entry, when price is already more
              than tol_pct % past it (a late signal) - as the live copier's rule:
              market = take it anyway, limit = wait at the written entry, skip
    skip_if_tp1_passed  a market entry with price already beyond TP1 is skipped
    late_frac  with chase_rule "market": price already this share of the way from the entry to TP1 = a late post,
              skipped (the live late_skip_frac); with "limit" a late post waits at the entry instead
    A limit order waits up to expiry_h hours (the live pending_expiry_hours; 0 = 30 days)."""
    if zone_entry and s.zone_lo is not None and s.zone_hi is not None and s.zone_hi > s.zone_lo:
        if zone_entry == "market":
            s = Sig(s.msg_id, s.t, s.side, "MARKET", None, s.sl, list(s.tps), s.text, s.symbol, list(s.events))
        elif zone_entry == "layer" and on_first_fill == "keep":
            return replay_layered(s, bars, sl_frac, scheme, spread, be_after_tp or 0, trail_ladder, be_offset_pct,
                                  max_legs, cancel_after_tp, expiry_h)
    T, O, H, L, C = bars["time"], bars["open"], bars["high"], bars["low"], bars["close"]
    i = _first_index(T, s.t + LATENCY_S)
    if i >= len(T) or T[i] - s.t > 3 * 3600:
        return Result("NO_DATA")
    buy = s.side == "BUY"
    # The signal's own numbers must be near the market it is replayed on. A
    # wrong symbol (message names none -> gold assumed) or a broker whose price
    # differs from the channel's feed would otherwise produce nonsense R.
    mkt = O[i]
    if (s.entry is not None and abs(s.entry - mkt) / mkt > 0.02) or abs(s.sl - mkt) / mkt > 0.05:
        return Result("PRICE_MISMATCH")
    # ---- entry
    fill_i, entry = None, None
    order_type = s.order_type
    if order_type == "MARKET" and s.entry is not None and chase_rule in ("market", "limit") and late_frac > 0 and s.tps:
        sg = 1 if buy else -1
        ahead = [tp for tp in s.tps if (tp - s.entry) * sg > 0]
        if ahead and (mkt - s.entry) * sg > 0:
            tp1 = min(ahead, key=lambda t: (t - s.entry) * sg)
            if (mkt - s.entry) / (tp1 - s.entry) >= late_frac:
                if chase_rule == "market":
                    return Result("SKIPPED_LATE", how=f"price {mkt:g} already {late_frac:.0%}+ of the way to TP1")
                order_type = "LIMIT"                     # live: a late post waits at the written entry
    if order_type == "MARKET" and s.entry is not None and chase_rule != "market":
        sg = 1 if buy else -1
        if (mkt - s.entry * (1 + sg * tol_pct / 100.0)) * sg > 0:      # price already past the entry: late
            if chase_rule == "skip":
                return Result("SKIPPED_LATE", how=f"price {mkt:g} already past the entry {s.entry:g}")
            order_type = "LIMIT"                                        # wait at the written entry
    if skip_if_tp1_passed and order_type == "MARKET" and s.tps:
        if (s.tps[0] - mkt) * (1 if buy else -1) <= 0:
            if chase_rule == "limit" and s.entry is not None and (mkt - s.entry) * (1 if buy else -1) > 0:
                order_type = "LIMIT"                     # live: not at the entry -> wait there
            else:
                return Result("SKIPPED_LATE", how=f"price {mkt:g} already beyond TP1 {s.tps[0]:g}")
    if order_type == "MARKET" or s.entry is None:
        fill_i, entry = i, O[i]
    else:
        e = s.entry
        for k in range(i, len(T)):
            if T[k] - s.t > (expiry_h * 3600 if expiry_h and expiry_h > 0 else 30 * 86400):
                break
            if any(ev[1] == "CANCEL" and ev[0] <= T[k] for ev in s.events):
                break
            if order_type == "LIMIT":
                if k == i and ((buy and O[k] <= e) or (not buy and O[k] >= e)):
                    fill_i, entry = k, O[k]          # already at/through the price: market fill
                    break
                if (buy and L[k] <= e) or (not buy and H[k] >= e):
                    fill_i, entry = k, e
                    break
            else:  # STOP
                if (buy and H[k] >= e) or (not buy and L[k] <= e):
                    fill_i, entry = k, max(e, O[k]) if buy else min(e, O[k])
                    break
        if fill_i is None:
            return Result("NO_FILL")
    if (buy and s.sl >= entry) or (not buy and s.sl <= entry):
        return Result("NO_FILL", how="stop on the wrong side of the fill")
    sgn = 1 if buy else -1
    be_level = int(be_after_tp) if be_after_tp is not None else (1 if be_after_tp1 else 0)
    be_px = entry + sgn * entry * float(be_offset_pct or 0.0) / 100.0
    our_sl = entry - sgn * sl_frac * abs(entry - s.sl)
    risk = abs(entry - our_sl)
    if risk <= 0:
        return Result("NO_FILL", how="zero risk")
    tighter = (lambda a, b: max(a, b)) if buy else (lambda a, b: min(a, b))
    tps = [tp for tp in s.tps if (tp - entry) * sgn > 0]
    if max_legs and len(tps) > max_legs:
        far = max(tps, key=lambda t: (t - entry) * sgn)
        tps = tps[:max_legs - 1] + [far]
    n_legs = max(1, len(tps))
    legs_open = [True] * n_legs
    leg_r = [0.0] * n_legs
    weights = _weights(scheme, n_legs)
    sl_split = our_sl
    sl_a, done_a, r_a = our_sl, False, None
    tp1_hit, hits, mfe, mae = False, 0, 0.0, 0.0
    evs = sorted(s.events)
    reason, exit_px = "", None
    ev_j = 0
    k = fill_i + 1 if order_type != "MARKET" else fill_i
    last = fill_i
    while k < len(T) and T[k] - T[fill_i] <= HORIZON_S and (any(legs_open) or not done_a):
        # provider follow-ups that happened before this bar
        while ev_j < len(evs) and evs[ev_j][0] <= T[k]:
            _, kind, newp, frac = evs[ev_j]
            ev_j += 1
            if kind == "BREAKEVEN":
                sl_split = tighter(sl_split, entry)
                if not done_a:
                    sl_a = tighter(sl_a, entry)
            elif kind == "MOVE_SL" and newp:
                # the provider's move, unless our own stop is already tighter
                sl_split = newp if sl_frac >= 1.0 else tighter(sl_split, newp)
                if not done_a:
                    sl_a = newp if sl_frac >= 1.0 else tighter(sl_a, newp)
            elif kind == "CLOSE":
                px = O[k]
                r_now = (px - entry) * sgn / risk
                frac = frac or 1.0
                open_ix = [x for x in range(n_legs) if legs_open[x]]
                n_close = len(open_ix) if frac >= 0.99 else max(1, round(len(open_ix) * frac))
                for x in open_ix[-n_close:] if frac < 0.99 else open_ix:
                    legs_open[x], leg_r[x] = False, r_now
                if open_ix:
                    reason, exit_px = "provider close", px
                if frac >= 0.99 and not done_a:
                    done_a, r_a = True, r_now
        hi, lo = H[k], L[k]
        fav = (hi - entry) / risk if buy else (entry - lo) / risk
        adv = (entry - lo) / risk if buy else (hi - entry) / risk
        # A: TP1 only
        if not done_a:
            if (lo <= sl_a) if buy else (hi >= sl_a):
                done_a, r_a = True, (sl_a - entry) * sgn / risk
            elif tps and ((hi >= tps[0]) if buy else (lo <= tps[0])):
                done_a, r_a = True, (tps[0] - entry) * sgn / risk
        # B: split
        if any(legs_open):
            if (lo <= sl_split) if buy else (hi >= sl_split):
                for x in range(n_legs):
                    if legs_open[x]:
                        legs_open[x], leg_r[x] = False, (sl_split - entry) * sgn / risk
                reason = ("SL" if abs(sl_split - our_sl) < 1e-9 else
                          "breakeven stop" if abs(sl_split - entry) < 1e-9 or abs(sl_split - be_px) < 1e-9
                          else "moved stop")
                exit_px = sl_split
            else:
                for x, tp in enumerate(tps):
                    if legs_open[x] and ((hi >= tp) if buy else (lo <= tp)):
                        legs_open[x], leg_r[x] = False, (tp - entry) * sgn / risk
                        hits += 1
                        reason, exit_px = f"TP{x + 1}", tp
                        if x == 0:
                            tp1_hit = True
                        if trail_ladder:                          # TP1 -> breakeven, TPn -> TP(n-1)
                            sl_split = tighter(sl_split, be_px if x == 0 else tps[x - 1])
                        elif be_level and x + 1 == be_level:
                            sl_split = tighter(sl_split, be_px)  # breakeven after TPn
        if any(legs_open) or not done_a:
            mfe, mae = max(mfe, fav), max(mae, adv)
        last = k
        k += 1
    # horizon: mark what is left at the last close
    px = C[last]
    for x in range(n_legs):
        if legs_open[x]:
            leg_r[x] = (px - entry) * sgn / risk
    if not done_a:
        r_a = (px - entry) * sgn / risk
    cost = spread / risk
    return Result("FILLED", entry=entry, fill_t=T[fill_i], r_tp1=r_a - cost,
                  r_split=sum(w * r for w, r in zip(weights, leg_r)) - cost,
                  tp1_hit=tp1_hit, tps_hit=hits, mfe_r=mfe, mae_r=mae, exit_t=T[last],
                  how="horizon" if any(legs_open) else "",
                  exit_reason="horizon" if any(legs_open) else reason,
                  exit_price=px if any(legs_open) else exit_px,
                  leg_r=list(leg_r), weights=list(weights), risk_px=risk)


def replay_layered(s: Sig, bars, sl_frac: float, scheme, spread: float, be_after_tp: int, trail_ladder: bool,
                   be_offset_pct: float, max_legs: int, cancel_after_tp: int = 1, expiry_h: float = 24.0) -> Result:
    """A zone signal as the live copier places it with zone_entry "layer" and on_first_fill "keep"
    (copytrade.rules.build_open_plan): one limit order per leg spread evenly through the zone - leg 1 (TP1)
    at the edge price reaches first, the last leg (farthest TP) at the far edge; a level price has already
    reached fills at market. Volume per leg by the weights; the total is sized so the summed risk of ALL
    legs to the stop is the budget, so a leg that never fills simply risks (and earns) nothing.

    Each leg is followed on its own: it fills when price touches its level, closes at its TP or at the
    stop. Breakeven after TPn / the ladder move every filled leg's stop to ITS OWN entry, and only count a
    TP when that leg was filled and closed there - as the live trail does. Unfilled legs are cancelled
    when TP cancel_after_tp fills, after expiry_h, on a provider breakeven/close/cancel, or when the stop
    is hit. Inside a bar: fills first, then the stop, then targets (conservative); a leg cannot reach its
    target on its fill bar. R is in units of the whole budget (1R = all legs filled and stopped)."""
    T, O, H, L, C = bars["time"], bars["open"], bars["high"], bars["low"], bars["close"]
    i = _first_index(T, s.t + LATENCY_S)
    if i >= len(T) or T[i] - s.t > 3 * 3600:
        return Result("NO_DATA")
    buy = s.side == "BUY"
    sg = 1 if buy else -1
    near, far = (s.zone_hi, s.zone_lo) if buy else (s.zone_lo, s.zone_hi)
    mkt = O[i]
    if abs(near - mkt) / mkt > 0.02 or abs(s.sl - mkt) / mkt > 0.05:
        return Result("PRICE_MISMATCH")
    if (s.sl - far) * sg >= 0:
        return Result("NO_FILL", how="stop not beyond the zone")
    sl = s.sl
    if 0.0 < sl_frac < 1.0:                       # live tighten_stop: measured from the near edge
        sl = near - sg * sl_frac * abs(near - s.sl)
        if (sl - far) * sg >= 0:                  # our stop inside the zone: the zone collapses to its near edge
            far = near
    if (sl - mkt) * sg >= 0:
        return Result("NO_FILL", how="price already beyond the stop")
    tps = [tp for tp in s.tps if (tp - near) * sg > 0]
    if not tps:
        return Result("NO_FILL", how="no target beyond the zone")
    if max_legs and len(tps) > max_legs:
        farthest = max(tps, key=lambda t: (t - near) * sg)
        tps = tps[:max_legs - 1] + [farthest]
    n = len(tps)
    levels = [near + (far - near) * (j / (n - 1) if n > 1 else 0.0) for j in range(n)]
    w = _weights(scheme, n)
    dist = sum(w[j] * abs(levels[j] - sl) for j in range(n))       # the budget = all legs to the stop
    if dist <= 0:
        return Result("NO_FILL", how="zero risk")
    entry = [None] * n            # fill price per leg
    stop = [sl] * n
    state = ["PENDING"] * n       # PENDING / OPEN / CLOSED / CANCELLED
    res = [0.0] * n               # leg result in price units (exit - entry) * sg
    closed_tp = [False] * n
    fill_bar = [None] * n
    first_fill_t = None
    tp1_hit, hits, reason, exit_px, last = False, 0, "", None, i
    evs = sorted(s.events)
    ev_j = 0
    tighter = max if buy else min
    # levels price already passed when the message arrived: market now (a market leg whose target is
    # already behind the price stays a limit, as live)
    for j in range(n):
        if (mkt - levels[j]) * sg <= 0 and (tps[j] - mkt) * sg > 0:
            entry[j], state[j], fill_bar[j] = mkt, "OPEN", i
            first_fill_t = first_fill_t or T[i]

    def be_px(e):
        return e * (1 + sg * be_offset_pct / 100.0)

    def level_reached():
        return max((j + 1 for j in range(n) if closed_tp[j]), default=0)

    def cancel_pending():
        for j in range(n):
            if state[j] == "PENDING":
                state[j] = "CANCELLED"

    k = i
    while k < len(T) and T[k] - T[i] <= HORIZON_S:
        if not any(x in ("PENDING", "OPEN") for x in state):
            break
        if expiry_h and T[k] - T[i] > expiry_h * 3600:
            cancel_pending()
        while ev_j < len(evs) and evs[ev_j][0] <= T[k]:
            _, kind, newp, frac = evs[ev_j]
            ev_j += 1
            if kind == "BREAKEVEN":
                for j in range(n):
                    if state[j] == "OPEN":
                        stop[j] = tighter(stop[j], entry[j])
                cancel_pending()
            elif kind == "MOVE_SL" and newp:
                for j in range(n):
                    if state[j] == "OPEN":
                        stop[j] = newp if sl_frac >= 1.0 else tighter(stop[j], newp)
            elif kind == "CLOSE":
                open_ix = [j for j in range(n) if state[j] == "OPEN"]
                frac = frac or 1.0
                pick = open_ix if frac >= 0.99 else open_ix[:max(1, round(len(open_ix) * frac))]
                for j in pick:
                    state[j], res[j] = "CLOSED", (O[k] - entry[j]) * sg
                    reason, exit_px = "provider close", O[k]
                cancel_pending()
            elif kind == "CANCEL":
                cancel_pending()
        hi_, lo_ = H[k], L[k]
        # fills
        for j in range(n):
            if state[j] == "PENDING" and ((lo_ <= levels[j]) if buy else (hi_ >= levels[j])):
                entry[j], state[j], fill_bar[j] = levels[j], "OPEN", k
                first_fill_t = first_fill_t or T[k]
        # stops
        for j in range(n):
            if state[j] == "OPEN" and ((lo_ <= stop[j]) if buy else (hi_ >= stop[j])):
                state[j], res[j] = "CLOSED", (stop[j] - entry[j]) * sg
                reason = "SL" if abs(stop[j] - sl) < 1e-9 else "breakeven stop" if abs(stop[j] - entry[j]) < 1e-9 \
                    or abs(stop[j] - be_px(entry[j])) < 1e-9 else "moved stop"
                exit_px = stop[j]
        if not any(x == "OPEN" for x in state) and any(x == "CLOSED" for x in state) and \
                ((lo_ <= sl) if buy else (hi_ >= sl)):
            cancel_pending()                      # the signal's stop traded: nothing left to wait for
        # targets
        for j in range(n):
            if state[j] == "OPEN" and fill_bar[j] != k and ((hi_ >= tps[j]) if buy else (lo_ <= tps[j])):
                state[j], res[j], closed_tp[j] = "CLOSED", (tps[j] - entry[j]) * sg, True
                hits += 1
                reason, exit_px = f"TP{j + 1}", tps[j]
                if j == 0:
                    tp1_hit = True
                lvl = level_reached()
                if trail_ladder:
                    for x in range(n):
                        if state[x] == "OPEN":
                            t_ = be_px(entry[x]) if lvl == 1 else tps[min(lvl - 2, n - 1)]
                            if (t_ - entry[x]) * sg <= 0:
                                t_ = be_px(entry[x])
                            stop[x] = tighter(stop[x], t_)
                elif be_after_tp and lvl >= be_after_tp:
                    for x in range(n):
                        if state[x] == "OPEN":
                            stop[x] = tighter(stop[x], be_px(entry[x]))
                if cancel_after_tp and lvl >= cancel_after_tp:
                    cancel_pending()
        last = k
        k += 1
    if first_fill_t is None:
        return Result("NO_FILL", how="zone never reached")
    px = C[last]
    for j in range(n):
        if state[j] == "OPEN":
            res[j] = (px - entry[j]) * sg
    filled = [entry[j] is not None for j in range(n)]
    leg_r = [res[j] / dist if filled[j] else 0.0 for j in range(n)]
    cost = spread / dist * sum(w[j] for j in range(n) if filled[j])
    r = sum(w[j] * leg_r[j] for j in range(n)) - cost
    still = any(x == "OPEN" for x in state)
    return Result("FILLED", entry=entry[next(j for j in range(n) if filled[j])], fill_t=first_fill_t, r_tp1=r,
                  r_split=r, tp1_hit=tp1_hit, tps_hit=hits, exit_t=T[last],
                  how="horizon" if still else "", exit_reason="horizon" if still else reason,
                  exit_price=px if still else exit_px, leg_r=leg_r, weights=list(w), risk_px=dist,
                  leg_filled=filled)


def summarise(rows: list[tuple[Sig, Result]]) -> dict:
    filled = [(s, r) for s, r in rows if r.status == "FILLED"]
    out = {"signals": len(rows), "filled": len(filled),
           "no_fill": sum(r.status == "NO_FILL" for _, r in rows),
           "no_price_data": sum(r.status == "NO_DATA" for _, r in rows),
           "price_mismatch": sum(r.status == "PRICE_MISMATCH" for _, r in rows),
           "skipped_late": sum(r.status == "SKIPPED_LATE" for _, r in rows)}
    if not filled:
        return out
    filled.sort(key=lambda x: x[1].exit_t or 0)
    a = [r.r_tp1 for _, r in filled]
    b = [r.r_split for _, r in filled]

    def dd(xs):
        peak = eq = m = 0.0
        for x in xs:
            eq += x
            peak = max(peak, eq)
            m = max(m, peak - eq)
        return m

    def streak(xs):
        best = cur = 0
        for x in xs:
            cur = cur + 1 if x < -0.05 else 0
            best = max(best, cur)
        return best

    wins = [x for x in b if x > 0.05]
    losses = [x for x in b if x < -0.05]
    bi = max(range(len(b)), key=lambda i: b[i])
    wi = min(range(len(b)), key=lambda i: b[i])
    winners_mae = [r.mae_r for _, r in filled if r.tp1_hit]
    days = max(1.0, (max(x.t for x, _ in rows) - min(x.t for x, _ in rows)) / 86400)
    fmt = lambda t: dt.datetime.fromtimestamp(t, UTC).strftime("%Y-%m-%d")
    out.update({
        "first": fmt(min(x.t for x, _ in rows)), "last": fmt(max(x.t for x, _ in rows)),
        "signals_per_day": round(len(rows) / days, 2),
        "tp1_hit_rate": round(sum(r.tp1_hit for _, r in filled) / len(filled), 3),
        "split_win_rate": round(len(wins) / max(1, len(wins) + len(losses)), 3),
        "split_wins": len(wins), "split_losses": len(losses), "split_be": len(b) - len(wins) - len(losses),
        "avg_r_tp1_only": round(st.mean(a), 3), "avg_r_split": round(st.mean(b), 3),
        "net_r_split": round(sum(b), 2), "net_usd_split": round(sum(b) * RISK_USD, 2),
        "net_r_tp1_only": round(sum(a), 2), "net_usd_tp1_only": round(sum(a) * RISK_USD, 2),
        "profit_factor_split": round(sum(wins) / -sum(losses), 2) if losses else None,
        "avg_win_r": round(st.mean(wins), 2) if wins else None,
        "avg_loss_r": round(st.mean(losses), 2) if losses else None,
        "best_r": round(b[bi], 2), "best_date": fmt(filled[bi][0].t),
        "worst_r": round(b[wi], 2), "worst_date": fmt(filled[wi][0].t),
        "max_dd_r": round(dd(b), 2), "max_dd_usd": round(dd(b) * RISK_USD, 2),
        "max_losing_streak": streak(b),
        "median_winner_mae_r": round(st.median(winners_mae), 2) if winners_mae else None,
        "p80_winner_mae_r": round(sorted(winners_mae)[int(0.8 * (len(winners_mae) - 1))], 2) if winners_mae else None,
        "median_stop_distance": round(st.median(abs(s.entry - s.sl) if s.entry else abs(r.entry - s.sl)
                                                for s, r in filled), 2),
        "still_open_at_horizon": sum(r.how == "horizon" for _, r in filled),
        # reached TP1, then the rest closed at the breakeven stop
        "tp1_then_breakeven": sum(r.tp1_hit and r.exit_reason == "breakeven stop" for _, r in filled),
        "max_winning_streak": streak([-x for x in b]),
    })
    return out


GRID_SL = (0.3, 0.4, 0.5, 0.6, 0.75, 1.0)
GRID_SCHEME = ("equal", "tp1", "front", "back")
GRID_BE = (1, 2, 0)          # breakeven after TP1 / after TP2 / never


def optimise(sigs: list, bars_for, spread_for, **replay_kw) -> dict | None:
    """Tune on the first 70% of a channel's signals, judge on the last 30%."""
    sigs = sorted(sigs, key=lambda x: x.t)
    cut = int(len(sigs) * 0.7)
    train, test = sigs[:cut], sigs[cut:]

    def run(group, f, sc, be):
        rs = []
        for x in group:
            b = bars_for(x)
            if not b:
                continue
            r = replay(x, b, f, sc, bool(be), spread_for(x), be_after_tp=be, **replay_kw)
            if r.status == "FILLED":
                rs.append(r.r_split)
        return rs

    rows = []
    for f in GRID_SL:
        for sc in GRID_SCHEME:
            for be in GRID_BE:
                a, b = run(train, f, sc, be), run(test, f, sc, be)
                if len(a) < 15 or not b:
                    continue
                rows.append({"sl": f, "split": sc, "be": be, "n_train": len(a), "n_test": len(b),
                             "train_R": round(st.mean(a), 3), "test_R": round(st.mean(b), 3),
                             "test_net_R": round(sum(b), 2), "test_wr": round(sum(x > 0.05 for x in b) / len(b), 3),
                             "test_dd_R": round(_dd(b), 2)})
    if not rows:
        return None
    base = next((r for r in rows if r["sl"] == 1.0 and r["split"] == "equal" and r["be"] == 1), rows[0])
    best = max(rows, key=lambda r: r["train_R"])
    near = [r for r in rows if r["split"] == best["split"] and r["be"] == best["be"]
            and abs(GRID_SL.index(r["sl"]) - GRID_SL.index(best["sl"])) <= 1]
    top = sorted(rows, key=lambda r: -r["train_R"])[:5]
    return {"baseline": base, "best": best, "neighbours_test_R": round(st.mean(r["test_R"] for r in near), 3),
            "top5": top, "first_test_day": dt.datetime.fromtimestamp(test[0].t, UTC).strftime("%Y-%m-%d")}


def _dd(xs):
    peak = eq = m = 0.0
    for x in xs:
        eq += x
        peak = max(peak, eq)
        m = max(m, peak - eq)
    return m


