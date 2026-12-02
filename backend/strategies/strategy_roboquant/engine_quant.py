"""
backend/strategies/strategy_roboquant/engine_quant.py

Strategies from the 21 Nov 2026 quant-lab research (scripts/quant_lab.py), built
on the same stateless window framework as the roboquant ports.

    QL_IBS_v1     IBS mean reversion at the US cash close            M30 (US index CFDs)
    QL_DipBuy_v1  IBS / cumulative RSI(2) / 3-down union, SMA5 exit  M30 (US index CFDs)
    QL_GoldMacro_v1  yesterday's yields / VIX / dollar set the day's side, pullback entry  M5 (gold)
    VID_ZeroLoss_v1  "Zero Loss" LWMA / RSI(1) from the video report, single blue-line exit  H1 (EURUSD, BTCUSD)

Everything is recomputed from the window on every call (the US cash-session
daily bars are rebuilt from M30 bars), so the live feed and a backtest that
hand the engine the same windows cannot disagree.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from backend.strategies.core.trail import to_epoch
from backend.strategies.registry import register_strategy
from backend.strategies.strategy_roboquant import common as c
from backend.strategies.strategy_roboquant.engine import _RQBase
from backend.strategies.strategy_roboquant.params import QLDipBuyParams, QLGoldMacroParams, QLIBSParams, VIDZeroLossParams

CASH_OPEN, LAST_BAR = 930, 1530          # M30 bar OPEN times: 09:30 ... 15:30 (closes 16:00)


def session_ohlc(candles):
    """Completed US cash sessions (09:30-16:00 ET) in the window, oldest first:
    (days, highs, lows, closes). A session counts once its 15:30 bar is in."""
    t = c.epochs(candles)
    day, hhmm = c.et_parts(t)
    h = candles["high"].to_numpy(dtype=float)
    lo = candles["low"].to_numpy(dtype=float)
    cl = candles["close"].to_numpy(dtype=float)
    m = (hhmm >= CASH_OPEN) & (hhmm <= LAST_BAR)
    days, H, L, C = [], [], [], []
    if m.any():
        idx = np.flatnonzero(m)
        cut = np.flatnonzero(np.diff(day[idx])) + 1
        for grp in np.split(idx, cut):
            if hhmm[grp[-1]] != LAST_BAR or len(grp) < 12:      # session not finished / gappy
                continue
            days.append(int(day[grp[0]]))
            H.append(h[grp].max())
            L.append(lo[grp].min())
            C.append(cl[grp[-1]])
    return days, np.asarray(H, dtype=float), np.asarray(L, dtype=float), np.asarray(C, dtype=float)


def _sma_above(closes: np.ndarray, n: int) -> np.ndarray:
    """closes[k] > mean(closes[k-n+1 .. k]); False until n sessions exist."""
    out = np.zeros(len(closes), dtype=bool)
    if n <= 0:
        return np.ones(len(closes), dtype=bool)
    if len(closes) >= n:
        cs = np.concatenate([[0.0], np.cumsum(closes)])
        mean = (cs[n:] - cs[:-n]) / n
        out[n - 1:] = closes[n - 1:] > mean
    return out


def _ibs(H, L, C):
    rng = H - L
    return np.where(rng > 0, (C - L) / np.where(rng > 0, rng, 1.0), 0.5)


def wilder_rsi(closes: np.ndarray, n: int) -> np.ndarray:
    """RSI with Wilder smoothing (alpha 1/n, seeded with the first change), as
    pandas ewm(adjust=False) in the research lab. NaN for the first close."""
    out = np.full(len(closes), np.nan)
    if len(closes) < 2:
        return out
    d = np.diff(closes)
    up = dn = None
    a = 1.0 / n
    for k, x in enumerate(d, start=1):
        u, w = max(x, 0.0), max(-x, 0.0)
        up = u if up is None else up + a * (u - up)
        dn = w if dn is None else dn + a * (w - dn)
        out[k] = 100.0 if dn == 0 and up > 0 else (50.0 if dn == 0 else 100.0 - 100.0 / (1.0 + up / dn))
    return out


def cash_sessions(candles, ibs_below: float, sma_days: int):
    """Completed US cash sessions in the window, oldest first:
    (day, close, signal) where signal = IBS < ibs_below and close > SMA(sma_days)."""
    days, H, L, C = session_ohlc(candles)
    if not days:
        return days, np.array([]), np.array([], dtype=bool)
    sig = (_ibs(H, L, C) < ibs_below) & _sma_above(C, sma_days)
    return days, C, sig


def dipbuy_signals(H, L, C, p) -> np.ndarray:
    """Union of the enabled dip signals, each gated by close > SMA(sma_days)."""
    trend = _sma_above(C, p.sma_days)
    sig = np.zeros(len(C), dtype=bool)
    if p.ibs_below and p.ibs_below > 0:
        sig |= _ibs(H, L, C) < p.ibs_below
    if p.use_cum_rsi and len(C) >= 3:
        r2 = wilder_rsi(C, 2)
        cum = np.full(len(C), np.nan)
        cum[1:] = r2[1:] + r2[:-1]
        with np.errstate(invalid="ignore"):
            sig |= np.nan_to_num(cum, nan=1e9) < p.cum_rsi_below
    if p.use_down_days and p.down_days > 0 and len(C) > p.down_days:
        lower = np.zeros(len(C), dtype=bool)
        lower[1:] = C[1:] < C[:-1]
        run = np.zeros(len(C), dtype=int)
        for k in range(1, len(C)):
            run[k] = run[k - 1] + 1 if lower[k] else 0
        sig |= run >= p.down_days
    return sig & trend


def partial_today(candles):
    """Completed sessions plus TODAY so far, when the last closed bar is the
    15:00 ET bar (the half-hour before the decision bar): (H, L, C) arrays with
    today last. None at any other time. Used for pre-signal alerts only."""
    t = c.epochs(candles)
    if c.et_hhmm_one(t[-1]) != LAST_BAR - 30:
        return None
    days, H, L, C = session_ohlc(candles)
    day, hhmm = c.et_parts(t)
    today = int(day[-1])
    if days and days[-1] == today:
        return None
    m = (day == today) & (hhmm >= CASH_OPEN) & (hhmm <= LAST_BAR - 30)
    if m.sum() < 10:
        return None
    h = float(candles["high"].to_numpy(dtype=float)[m].max())
    lo = float(candles["low"].to_numpy(dtype=float)[m].min())
    cl = float(candles["close"].to_numpy(dtype=float)[-1])
    return np.append(H, h), np.append(L, lo), np.append(C, cl)


@register_strategy("QL_IBS_v1")
class QLIBSMeanReversion(_RQBase):
    strategy_id = "QL_IBS_v1"
    PARAMS_ATTR = "ql_ibs"
    PARAMS_CLS = QLIBSParams
    # 200 sessions of 23-hour M30 bars (~46/day) plus slack for holidays
    WINDOW = 10500
    POSITION_BAR_WINDOW = 10500

    def _today(self, candles):
        """(signal today, today's ET day) when the last bar is the 15:30 bar, else (None, None)."""
        t = c.epochs(candles)
        if c.et_hhmm_one(t[-1]) != LAST_BAR:
            return None, None
        p = self.params
        days, _, sig = cash_sessions(candles, p.ibs_below, p.sma_days)
        today = int(c.et_parts(t[-1:])[0][0])
        if not days or days[-1] != today:
            return None, None
        return bool(sig[-1]), today

    async def on_bar(self, symbol, timeframe, candles):
        p = self.params
        if not self._start(symbol, timeframe, candles, 20):
            return None
        sig, today = self._today(candles)
        if sig is None:
            return None
        if not self.gate("ibs_signal", sig, f"no IBS<{p.ibs_below} above SMA{p.sma_days} at the {today} close"):
            return None
        entry = float(candles["close"].iloc[-1])
        sl = entry * (1.0 - p.disaster_stop_pct / 100.0)
        meta = {"session": str(today)}
        if p.notional_x and p.notional_x > 0:
            meta["size_notional_x"] = float(p.notional_x)
        return self._signal(symbol, timeframe, candles, "BUY", entry, sl, entry + 40.0 * (entry - sl), **meta)

    def watch(self, symbol, timeframe, candles):
        """At 15:30 ET, half an hour before the decision: if the session so far
        already qualifies, the close is likely to (pre-signal alerts)."""
        p = self.params
        if timeframe != p.timeframe or candles is None or len(candles) < 40:
            return []
        part = partial_today(candles)
        if part is None:
            return []
        H, L, C = part
        if not (_ibs(H[-1:], L[-1:], C[-1:])[0] < p.ibs_below and _sma_above(C, p.sma_days)[-1]):
            return []
        level = float(L[-1] + p.ibs_below * (H[-1] - L[-1]))
        return [{"direction": "BUY", "level": level, "cross": "below",
                 "note": f"decided at the 16:00 New York close: IBS now {(_ibs(H[-1:], L[-1:], C[-1:])[0]):.2f}, "
                         f"needs under {p.ibs_below}; a close below {level:.2f} keeps it"}]

    def on_position_bar(self, symbol, timeframe, candles, position):
        """At each later cash close: hold while the signal repeats, else close."""
        held = self._bars_held(candles, position)
        if held is not None and held < 1:
            return None
        sig, _ = self._today(candles)
        if sig is None or sig:
            return None
        return self._close(position, "QL_IBS_EXIT")


@register_strategy("QL_DipBuy_v1")
class QLDipBuy(_RQBase):
    strategy_id = "QL_DipBuy_v1"
    PARAMS_ATTR = "ql_dipbuy"
    PARAMS_CLS = QLDipBuyParams
    WINDOW = 10500
    POSITION_BAR_WINDOW = 10500

    @staticmethod
    def _session_today(candles):
        t = c.epochs(candles)
        if c.et_hhmm_one(t[-1]) != LAST_BAR:
            return None, None
        days, H, L, C = session_ohlc(candles)
        today = int(c.et_parts(t[-1:])[0][0])
        if not days or days[-1] != today:
            return None, None
        return (days, H, L, C), today

    async def on_bar(self, symbol, timeframe, candles):
        p = self.params
        if not self._start(symbol, timeframe, candles, 20):
            return None
        sess, today = self._session_today(candles)
        if sess is None:
            return None
        _, H, L, C = sess
        sig = bool(dipbuy_signals(H, L, C, p)[-1])
        if not self.gate("dip_signal", sig, f"no IBS / cumRSI / {p.down_days}-down dip above SMA{p.sma_days} at the {today} close"):
            return None
        entry = float(candles["close"].iloc[-1])
        sl = entry * (1.0 - p.disaster_stop_pct / 100.0)
        meta = {"session": str(today)}
        if p.notional_x and p.notional_x > 0:
            meta["size_notional_x"] = float(p.notional_x)
        return self._signal(symbol, timeframe, candles, "BUY", entry, sl, entry + 40.0 * (entry - sl), **meta)

    def watch(self, symbol, timeframe, candles):
        """At 15:30 ET: would today's close give a dip signal if the market
        closed here? (pre-signal alerts)."""
        p = self.params
        if timeframe != p.timeframe or candles is None or len(candles) < 40:
            return []
        part = partial_today(candles)
        if part is None:
            return []
        H, L, C = part
        if not bool(dipbuy_signals(H, L, C, p)[-1]):
            return []
        trend = _sma_above(C, p.sma_days)[-1]
        why, level = [], None
        if p.ibs_below and _ibs(H[-1:], L[-1:], C[-1:])[0] < p.ibs_below:
            level = float(L[-1] + p.ibs_below * (H[-1] - L[-1]))
            why.append(f"IBS under {p.ibs_below}")
        if p.use_down_days and len(C) > p.down_days and all(C[-k] < C[-k - 1] for k in range(1, p.down_days + 1)):
            level = max(level or 0.0, float(C[-2]))
            why.append(f"{p.down_days} lower closes")
        if not why:
            why.append("cumulative RSI(2) low")
        if level is None:
            level = float(C[-1])
        return [{"direction": "BUY", "level": level, "cross": "below",
                 "note": f"decided at the 16:00 New York close: {', '.join(why)}" + ("" if trend else " (trend filter off)")}]

    def on_position_bar(self, symbol, timeframe, candles, position):
        """At each later cash close: exit above SMA(exit_sma_days) or after max_hold_days sessions."""
        p = self.params
        sess, today = self._session_today(candles)
        if sess is None:
            return None
        days, _, _, C = sess
        entry_day = self._entry_day(position)
        if entry_day is not None and today <= entry_day:
            return None
        held = sum(1 for d in days if d > entry_day) if entry_day is not None else None
        n = max(1, int(p.exit_sma_days))
        if len(C) >= n and C[-1] > C[-n:].mean():
            return self._close(position, "QL_DIP_SMA_EXIT")
        if held is not None and p.max_hold_days and held >= p.max_hold_days:
            return self._close(position, "QL_DIP_TIME_EXIT")
        return None

    @staticmethod
    def _entry_day(position):
        entry = position.get("entry_time")
        if entry is None:
            return None
        ts = to_epoch(entry)              # np.int64 from the portfolio backtester too
        if ts is None:
            return None
        return int(c.et_parts(np.array([ts]))[0][0])



# ── Gold macro bias ──────────────────────────────────────────────────────────


def _hhmm_add(hhmm: int, minutes: int) -> int:
    m = (hhmm // 100) * 60 + hhmm % 100 + minutes
    return (m // 60) * 100 + m % 60


def gold_window_state(t: np.ndarray, o: np.ndarray, h: np.ndarray, l: np.ndarray, p: QLGoldMacroParams,
                      tf_sec: int, atr_cache: dict | None = None) -> dict | None:
    """Where the LAST bar stands in the day's trading window, from the bars alone.

    Returns None when the last bar cannot start a trade, else a dict with
      day    the trading day (ET calendar date as YYYYMMDD) the decision belongs to,
      mode   "open"  - p.pullback_atr == 0 and this bar closes exactly at the window's start (enter at the open);
             "touch" - this bar is inside the window, before p.entry_until, and not the window's last bar,
      atrd   the average window range of the previous p.atr_days days that had a window (>= 12 bars), at least
             p.min_atr_days of them,
      first / bars  ("touch" only) absolute indices of today's first window bar / of today's window bars so far.
    `atr_cache` (keyed by trading day) may hold atrd from an earlier call: it depends only on earlier days' bars."""
    n = len(t)
    if n < 20:
        return None
    i = n - 1
    ws, we = p.window_start, p.window_end
    until = p.entry_until or we
    step = tf_sec // 60
    tail = min(n, 24 * 3600 // tf_sec + 2)          # today's bars are all inside the last 24 hours
    tday_, thh = c.et_parts(t[n - tail:])
    if p.pullback_atr <= 0:
        nd, nh = c.et_parts(np.array([t[i] + tf_sec]))
        if int(nh[0]) != ws:
            return None
        tday, mode = int(nd[0]), "open"
    else:
        if not (ws <= thh[-1] < we) or thh[-1] >= until:
            return None
        if _hhmm_add(int(thh[-1]), step) >= we:
            return None                       # the fill would be outside the window
        tday, mode = int(tday_[-1]), "touch"
    key = (tday, ws, we, p.atr_days, p.min_atr_days)
    atrd = atr_cache.get(key) if atr_cache is not None else None
    if atrd is None:
        day, hhmm = c.et_parts(t)
        in_win = (hhmm >= ws) & (hhmm < we)
        ranges = []
        for d in np.unique(day[in_win & (day < tday)])[::-1]:
            m = in_win & (day == d)
            if m.sum() >= 12:
                ranges.append(float(h[m].max() - l[m].min()))
            if len(ranges) == p.atr_days:
                break
        if len(ranges) < p.min_atr_days:
            return None
        atrd = float(np.mean(ranges))
        if atr_cache is not None:
            atr_cache[key] = atrd
    out = {"day": tday, "mode": mode, "atrd": atrd}
    if mode == "touch":
        today = np.where((thh >= ws) & (thh < we) & (tday_ == tday))[0] + (n - tail)
        out["first"] = int(today[0])
        out["bars"] = today
    return out


def gold_first_touch(state: dict, o: np.ndarray, h: np.ndarray, l: np.ndarray, side: int, pullback_atr: float) -> bool:
    """True when the last bar is the FIRST of today's window bars to reach the pullback level."""
    lvl = o[state["first"]] - side * pullback_atr * state["atrd"]
    for k in state["bars"]:
        if (side > 0 and l[k] <= lvl) or (side < 0 and h[k] >= lvl):
            return k == len(o) - 1
    return False


_TF_SEC = {"M1": 60, "M5": 300, "M15": 900, "M30": 1800, "H1": 3600, "H4": 14400}
_NEEDS_USD = {"ALL>=3", "ALL>=4", "YIELDS+USD", "eurusd"}


@register_strategy("QL_GoldMacro_v1")
class QLGoldMacro(_RQBase):
    """See QLGoldMacroParams."""
    strategy_id = "QL_GoldMacro_v1"
    PARAMS_ATTR = "ql_gold_macro"
    PARAMS_CLS = QLGoldMacroParams
    WINDOW = 5200                      # 16+ trading days of M5 bars for the average window range
    POSITION_BAR_WINDOW = 64

    async def macro_side(self, day: int) -> tuple[int, dict]:
        from datetime import date as _date
        from backend.marketdata import macro_daily as md
        p = self.params
        d = _date(day // 10000, day // 100 % 100, day % 100)
        data = await md.yields_vix(d)
        base = p.signal
        for pre in ("SHORT_IF_", "SHORT_UNLESS_", "LONG_IF_"):
            if base.startswith(pre):
                base = base[len(pre):]
        if base in _NEEDS_USD:
            data["eurusd"] = await md.eurusd(d)
        data = md.lagged(data, d, p.yields_lag_days)
        return md.side_for(data, d, p.signal, p.lookback_days), md.votes(data, d, p.lookback_days)

    async def on_bar(self, symbol, timeframe, candles):
        p = self.params
        if not self._start(symbol, timeframe, candles, 300):
            return None
        t = c.epochs(candles)
        tf_sec = _TF_SEC.get(timeframe, int(np.median(np.diff(t[-20:]))))
        hh = c.et_hhmm_one(int(t[-1]))
        # cheap clock test before converting the whole window
        if p.pullback_atr > 0:
            if not (p.window_start <= hh < p.window_end):
                return None
        elif c.et_hhmm_one(int(t[-1]) + tf_sec) != p.window_start:
            return None
        o, h, l, cl = (candles[k].to_numpy(dtype=float) for k in ("open", "high", "low", "close"))
        cache = self.__dict__.setdefault("_atr_cache", {})
        st = gold_window_state(t, o, h, l, p, tf_sec, cache.setdefault(symbol, {}))
        if not self.gate("window", st is not None, "not an entry bar of the window (or too few days for the range)"):
            return None
        side, votes = await self.macro_side(st["day"])
        if not self.gate("macro_side", side != 0, f"{p.signal} over {p.lookback_days}d gives no side {votes}"):
            return None
        if st["mode"] == "touch" and not self.gate(
                "pullback", gold_first_touch(st, o, h, l, side, p.pullback_atr),
                f"not the first bar at the {p.pullback_atr} x range pullback"):
            return None
        entry = float(cl[-1])
        risk = p.stop_atr * st["atrd"]
        reward = p.target_atr * st["atrd"] if p.target_atr > 0 else 40.0 * risk
        return self._signal(symbol, timeframe, candles, "BUY" if side > 0 else "SELL", entry, entry - side * risk,
                            entry + side * reward, macro_day=st["day"], window_range=float(st["atrd"]),
                            votes=votes)

    def on_position_bar(self, symbol, timeframe, candles, position):
        """Close at the end of the window the trade was opened in."""
        p = self.params
        if candles is None or len(candles) < 2:
            return None
        t = c.epochs(candles)
        tf_sec = _TF_SEC.get(timeframe, int(np.median(np.diff(t[-20:]))))
        entry = to_epoch(position.get("entry_time"))
        day, hhmm = c.et_parts(np.array([t[-1], t[-1] + tf_sec]))
        if entry is not None:
            eday, _ = c.et_parts(np.array([int(entry)]))
            if int(day[0]) > int(eday[0]):
                return self._close(position, "QL_GOLD_MACRO_DAY_END")
        if hhmm[0] >= p.window_end or hhmm[1] >= p.window_end or day[1] != day[0]:
            return self._close(position, "QL_GOLD_MACRO_WINDOW_END")
        return None



# ── Video port: "Zero Loss" LWMA / RSI(1) ────────────────────────────────────
# Same arithmetic as scripts/vs_common.py / scripts/vs_strats.s3_zeroloss (tests/test_vid_zero_loss.py checks it
# bar for bar). Everything except ATR depends only on the last ~140 bars; ATR(14) is Wilder-smoothed from the
# window's first bar and has converged to the full-history value long before a 600-bar window's end.


def _lwma(x: np.ndarray, n: int) -> np.ndarray:
    w = np.arange(1, n + 1, dtype=float)
    out = np.full(len(x), np.nan)
    if len(x) >= n:
        out[n - 1:] = np.lib.stride_tricks.sliding_window_view(x, n) @ w / w.sum()
    return out


def _sma(x: np.ndarray, n: int) -> np.ndarray:
    out = np.full(len(x), np.nan)
    if len(x) >= n:
        cs = np.cumsum(np.insert(x, 0, 0.0))
        out[n - 1:] = (cs[n:] - cs[:-n]) / n
    return out


def _wilder_atr(h: np.ndarray, l: np.ndarray, cl: np.ndarray, n: int = 14) -> np.ndarray:
    pc = np.roll(cl, 1)
    pc[0] = cl[0]
    tr = np.maximum(h - l, np.maximum(abs(h - pc), abs(l - pc)))
    out = np.empty(len(tr))
    out[0] = tr[0]
    for i in range(1, len(tr)):
        out[i] = (out[i - 1] * (n - 1) + tr[i]) / n
    return out


def zero_loss_lines(h: np.ndarray, l: np.ndarray, cl: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(black, blue, ao_pct): LWMA(10) of the close; LWMA(10) of RSI(1) shifted one bar (NaN where unknown);
    the Awesome Oscillator's position in its 100-bar range, 0-100 (50 where the range is flat)."""
    black = _lwma(cl, 10)
    d = np.diff(cl, prepend=cl[0])
    r1 = np.where(d > 0, 100.0, np.where(d < 0, 0.0, 50.0))        # Wilder RSI with n = 1
    lb = _lwma(r1, 10)
    blue = np.full(len(cl), np.nan)
    blue[1:] = lb[:-1]
    m = (h + l) / 2
    ao = _sma(m, 5) - _sma(m, 34)
    lo = pd.Series(ao).rolling(100).min().to_numpy()
    hi = pd.Series(ao).rolling(100).max().to_numpy()
    with np.errstate(divide="ignore", invalid="ignore"):
        aop = np.where(hi > lo, (ao - lo) / (hi - lo) * 100, 50.0)
    return black, blue, aop


def zero_loss_entry(h: np.ndarray, l: np.ndarray, cl: np.ndarray, p: VIDZeroLossParams) -> tuple[int, float, float] | None:
    """Signal on the LAST bar: (side, stop price or 0.0, ATR(14) at the bar), side +1 buy / -1 sell, else None.
    stop is 0.0 for an "atr<K>" stop (measured from the entry by the caller)."""
    i = len(cl) - 1
    if i < 120:
        return None
    black, blue, aop = zero_loss_lines(h, l, cl)
    w = max(1, int(p.lookback))
    b = np.nan_to_num(blue[i - w + 1:i + 1], nan=50.0)
    a = np.nan_to_num(aop[i - w + 1:i + 1], nan=50.0)
    if np.isnan(black[i]) or np.isnan(black[i - 1]):
        return None
    up = cl[i] > black[i] and cl[i - 1] <= black[i - 1]
    dn = cl[i] < black[i] and cl[i - 1] >= black[i - 1]
    q = p.ao_pct
    side = 0
    if up and b.min() <= p.blue_level and (q >= 100 or a.min() <= q):
        side = 1
    elif dn and b.max() >= 100 - p.blue_level and (q >= 100 or a.max() >= 100 - q):
        side = -1
    if side == 0:
        return None
    atr = float(_wilder_atr(h, l, cl)[i])
    if p.stop == "swing":
        stop = float(l[i - 9:i + 1].min() - 0.1 * atr) if side > 0 else float(h[i - 9:i + 1].max() + 0.1 * atr)
    else:
        stop = 0.0
    return side, stop, atr


@register_strategy("VID_ZeroLoss_v1")
class VIDZeroLoss(_RQBase):
    """See VIDZeroLossParams."""
    strategy_id = "VID_ZeroLoss_v1"
    PARAMS_ATTR = "vid_zero_loss"
    PARAMS_CLS = VIDZeroLossParams
    WINDOW = 600

    @property
    def POSITION_BAR_WINDOW(self) -> int:  # noqa: N802 - read by both backtesters and live
        # enough bars to count a hold up to max_hold_bars (bars held = window bars since the entry)
        return max(64, int(self.params.max_hold_bars or 0) + 10)

    def _stop_k(self) -> float | None:
        s = str(self.params.stop)
        if s == "swing":
            return None
        try:
            k = float(s[3:]) if s.startswith("atr") else float("nan")
        except ValueError:
            k = float("nan")
        if not np.isfinite(k) or k <= 0:
            raise ValueError(f"VID_ZeroLoss_v1: stop must be 'swing' or 'atr<K>' with K > 0, got {s!r}")
        return k

    async def on_bar(self, symbol, timeframe, candles):
        p = self.params
        if not self._start(symbol, timeframe, candles, 130):
            return None
        h, l, cl = (candles[k].to_numpy(dtype=float) for k in ("high", "low", "close"))
        got = zero_loss_entry(h, l, cl, p)
        if not self.gate("cross", got is not None, "no close back across the LWMA(10) after a blue extreme"):
            return None
        side, stop, atr = got
        entry = float(cl[-1])
        k = self._stop_k()
        if k is not None:
            stop = entry - side * k * atr
        risk = (entry - stop) * side
        if not self.gate("risk", risk > 0, f"stop {stop:.5f} not beyond the close {entry:.5f}"):
            return None
        return self._signal(symbol, timeframe, candles, "BUY" if side > 0 else "SELL", entry, stop,
                            entry + side * 40.0 * risk, atr=atr, stop_kind=str(p.stop))

    def on_position_bar(self, symbol, timeframe, candles, position):
        """Out at the close of the first bar after the fill bar where blue reaches exit_blue (100 - exit_blue for a
        sell), or after max_hold_bars."""
        p = self.params
        if candles is None or len(candles) < 20:
            return None
        entry = to_epoch(position.get("entry_time"))
        if entry is None:
            return None
        t = c.epochs(candles)
        tf_sec = _TF_SEC.get(timeframe, int(np.median(np.diff(t[-20:]))))
        # bars held = closed bars after the fill bar. Counted by bar END so a live fill a few seconds after the
        # bar opened (entry_time 10:00:03) and a backtest fill at the open (10:00:00) count the same.
        held = int((t + tf_sec > int(entry)).sum()) - 1
        if held < 1:
            return None
        h, l, cl = (candles[k].to_numpy(dtype=float) for k in ("high", "low", "close"))
        _, blue, _ = zero_loss_lines(h, l, cl)
        b = float(np.nan_to_num(blue[-1], nan=50.0))
        long_pos = str(position.get("direction", "BUY")).upper() == "BUY"
        if (long_pos and b >= p.exit_blue) or (not long_pos and b <= 100 - p.exit_blue):
            return self._close(position, "VID_ZL_BLUE_EXIT")
        if p.max_hold_bars and held >= p.max_hold_bars:
            return self._close(position, "VID_ZL_TIME_EXIT")
        return None
