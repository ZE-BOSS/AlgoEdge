"""
backend/marketdata/macro_daily.py

Daily US macro series for the gold macro-bias strategy (MB_GoldMacro_v1):

    real10   10-year TIPS par real yield     U.S. Treasury, Daily Treasury Par Real Yield Curve Rates
    nom10    10-year par nominal yield       U.S. Treasury, Daily Treasury Par Yield Curve Rates
    be10     breakeven inflation = nom10 - real10
    vix      CBOE VIX close                  CBOE VIX_History.csv
    eurusd   EURUSD close at 16:00 New York  this app's own bars (Databento futures / MT5)

Treasury posts each business day's curves the same afternoon and CBOE the VIX close the same evening. The strategy
only ever reads values dated before the trading day (side_for(day) filters `index < day`). Treasury refuses the VPS
(404 to every request from its address), so there the yields come from FRED's copies (DFII10, DGS10), which FRED
posts a day late: at 03:00 New York on day D the latest yield is D-2's. The strategy therefore reads yields with a
2-business-day lag (QLGoldMacroParams.yields_lag_days) in backtests as well, so both see the same numbers.

Downloads are cached in <app>/data/macro/*.csv and refreshed at most every REFRESH_S seconds, and only when the
cache does not yet hold the last business day before the day being asked about.
"""
from __future__ import annotations

import asyncio
import csv
import io
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from backend.utils.logger import get_logger

logger = get_logger(__name__)

ET = ZoneInfo("America/New_York")
CACHE_DIR = Path(__file__).resolve().parents[2] / "data" / "macro"
REFRESH_S = 1800
TIMEOUT_S = 30

TREASURY = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/"
            "{year}/all?type={kind}&field_tdr_date_value={year}&page&_format=csv")
CBOE_VIX = "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv"
FRED = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}&cosd={start}"

# How each series bears on gold, as the evidence used it: +1 = the series rising is bullish gold.
GOLD_SIGN = {"real10": -1, "nom10": -1, "be10": +1, "vix": +1, "eurusd": +1}

_last_try: dict[str, float] = {}
_mem: dict[str, pd.Series] = {}


# ------------------------------------------------------------------------------------------ download
def _get(url: str) -> str:
    """GET as text. curl over IPv4 first: on the VPS Python's HTTPS stalls on IPv6 (FRED read-timed out every
    time), curl -4 does not. requests is the fallback where curl is missing. No custom user agent: FRED refuses
    browser-looking agents from the VPS (checked 2 Dec 2026)."""
    import shutil
    import subprocess
    if shutil.which("curl"):
        # curl's own user agent: FRED drops any browser-looking agent from the VPS (timeout / HTTP/2 reset)
        r = subprocess.run(["curl", "-4", "-sSL", "--fail", "--retry", "1", "--max-time", str(TIMEOUT_S), url],
                           capture_output=True, text=True, timeout=2 * TIMEOUT_S + 10)
        if r.returncode == 0 and r.stdout:
            return r.stdout
        raise RuntimeError(f"curl exit {r.returncode}: {r.stderr.strip()[:160]}")
    import requests
    resp = requests.get(url, timeout=TIMEOUT_S)
    resp.raise_for_status()
    return resp.text


def parse_treasury(text: str, column: str) -> pd.Series:
    """Treasury CSV ("Date","1 Mo",...,"10 Yr" / "5 YR",..,"10 YR") -> Series of the column, by date."""
    rows = list(csv.reader(io.StringIO(text)))
    if not rows:
        return pd.Series(dtype=float)
    head = [h.strip().upper() for h in rows[0]]
    want = column.strip().upper()
    if want not in head or "DATE" not in head:
        raise ValueError(f"treasury csv: no '{column}' column in {rows[0]}")
    di, vi = head.index("DATE"), head.index(want)
    out = {}
    for r in rows[1:]:
        if len(r) <= max(di, vi) or not r[vi].strip():
            continue
        try:
            out[datetime.strptime(r[di].strip(), "%m/%d/%Y").date()] = float(r[vi])
        except ValueError:
            continue
    return pd.Series(out, dtype=float).sort_index()


def parse_cboe(text: str) -> pd.Series:
    df = pd.read_csv(io.StringIO(text))
    df.columns = [c.strip().upper() for c in df.columns]
    d = pd.to_datetime(df["DATE"], format="%m/%d/%Y").dt.date
    return pd.Series(df["CLOSE"].astype(float).to_numpy(), index=d).sort_index()


def parse_fred(text: str) -> pd.Series:
    df = pd.read_csv(io.StringIO(text))
    df.columns = ["date", "v"]
    df["v"] = pd.to_numeric(df["v"], errors="coerce")
    df = df.dropna()
    return pd.Series(df["v"].to_numpy(float), index=pd.to_datetime(df["date"]).dt.date).sort_index()


def _fetch_treasury(kind: str, column: str, years: list[int]) -> pd.Series:
    parts = [parse_treasury(_get(TREASURY.format(year=y, kind=kind)), column) for y in years]
    parts = [p for p in parts if len(p)]
    return pd.concat(parts).sort_index() if parts else pd.Series(dtype=float)


def _download(name: str, start: date) -> pd.Series:
    years = list(range(start.year, datetime.now(timezone.utc).year + 1))
    try:
        if name == "real10":
            return _fetch_treasury("daily_treasury_real_yield_curve", "10 YR", years)
        if name == "nom10":
            return _fetch_treasury("daily_treasury_yield_curve", "10 Yr", years)
        if name == "vix":
            return parse_cboe(_get(CBOE_VIX))
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[MACRO] {name}: primary source failed ({type(e).__name__}: {e}); trying FRED")
    sid = {"real10": "DFII10", "nom10": "DGS10", "vix": "VIXCLS"}[name]
    return parse_fred(_get(FRED.format(sid=sid, start=start.isoformat())))


def _cache_file(name: str) -> Path:
    return CACHE_DIR / f"{name}.csv"


def _read_cache(name: str) -> pd.Series:
    f = _cache_file(name)
    if not f.exists():
        return pd.Series(dtype=float)
    df = pd.read_csv(f)
    return pd.Series(df["v"].to_numpy(float), index=pd.to_datetime(df["date"]).dt.date).sort_index()


def _write_cache(name: str, s: pd.Series) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = _cache_file(name).with_suffix(".tmp")
    pd.DataFrame({"date": [d.isoformat() for d in s.index], "v": s.to_numpy()}).to_csv(tmp, index=False)
    tmp.replace(_cache_file(name))


def prev_business_day(d: date) -> date:
    d -= timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def _series_sync(name: str, need_through: date, start: date) -> pd.Series:
    s = _mem.get(name)
    if s is None:
        s = _read_cache(name)
        _mem[name] = s
    covered = len(s) and s.index.min() <= start and s.index.max() >= prev_business_day(need_through)
    if covered:
        return s
    now = time.time()
    if now - _last_try.get(name, 0.0) < REFRESH_S:
        return s                       # tried recently (whether it worked or not): never retry on every bar
    _last_try[name] = now
    try:
        got = _download(name, min(start, s.index.min()) if len(s) else start)
        if len(got):
            s = pd.concat([s, got])
            s = s[~s.index.duplicated(keep="last")].sort_index()
            _write_cache(name, s)
            _mem[name] = s
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[MACRO] {name}: download failed ({type(e).__name__}: {e}); using {len(s)} cached days")
    return s


async def yields_vix(need_through: date, lookback_days: int = 120) -> dict[str, pd.Series]:
    """real10, nom10, be10, vix with values up to at least the business day before `need_through` (when the
    sources have them). Network work runs in a thread."""
    start = need_through - timedelta(days=lookback_days)
    loop = asyncio.get_running_loop()
    out = {}
    for name in ("real10", "nom10", "vix"):
        out[name] = await loop.run_in_executor(None, _series_sync, name, need_through, start)
    r, n = out["real10"], out["nom10"]
    common = r.index.intersection(n.index)
    out["be10"] = (n.loc[common] - r.loc[common]).sort_index()
    return out


_eur: dict[str, object] = {"s": pd.Series(dtype=float), "t": 0.0}


def ny_closes(times: np.ndarray, closes: np.ndarray, hhmm: int = 1600) -> pd.Series:
    """Per New York calendar day, the last close of a bar that OPENED before hhmm ET."""
    idx = pd.to_datetime(times, unit="s", utc=True).tz_convert(ET)
    m = np.asarray(idx.hour * 100 + idx.minute) < hhmm
    s = pd.Series(np.asarray(closes, dtype=float)[m], index=idx[m])
    return s.groupby(s.index.date).last()


async def eurusd(need_through: date, lookback_days: int = 60) -> pd.Series:
    """EURUSD's 16:00 New York close per day, from this app's bars (range-dated, so a backtest only sees bars
    up to the day it asks about)."""
    s = _eur["s"]
    want = prev_business_day(need_through)
    if len(s) and s.index.min() <= need_through - timedelta(days=lookback_days) and s.index.max() >= want:
        return s
    from backend.mt5.data_fetcher import DataFetcher
    start = datetime.combine(need_through - timedelta(days=lookback_days + 5), datetime.min.time(), tzinfo=timezone.utc)
    # fetch ahead as well (harmless: side_for only reads days before the one asked about) so a backtest walking
    # day by day does not refetch every day
    end = min(datetime.now(timezone.utc),
              datetime.combine(need_through + timedelta(days=60), datetime.min.time(), tzinfo=timezone.utc))
    try:
        df = await DataFetcher.get_data_range("EURUSD", "M30", start, end)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[MACRO] EURUSD bars unavailable ({type(e).__name__}: {e})")
        return s
    if df is None or not len(df):
        return s
    got = ny_closes(df["time"].to_numpy("int64"), df["close"].to_numpy(float))
    s = pd.concat([s, got])
    s = s[~s.index.duplicated(keep="last")].sort_index()
    _eur["s"] = s
    return s


# ------------------------------------------------------------------------------------------ the rule
def change_before(series: pd.Series, day: date, n: int) -> float | None:
    """Change of a daily series over its last n observations dated BEFORE `day` (what is known when day starts)."""
    if series is None or not len(series):
        return None
    s = series[series.index < day]
    if len(s) <= n:
        return None
    return float(s.iloc[-1] - s.iloc[-1 - n])


def business_days_back(d: date, k: int) -> date:
    """The date k business days before d (weekends skipped; k = 0 returns d)."""
    for _ in range(k):
        d = prev_business_day(d)
    return d


def lagged(data: dict[str, pd.Series], day: date, yields_lag_days: int) -> dict[str, pd.Series]:
    """`data` with the yield series cut so only values dated <= `yields_lag_days` business days before `day` remain
    (1 = everything before the day, as side_for already does; 2 = FRED's timing)."""
    if yields_lag_days <= 1:
        return data
    cut = business_days_back(day, yields_lag_days - 1)          # keep index < cut
    out = dict(data)
    for k in ("real10", "nom10", "be10"):
        if out.get(k) is not None and len(out[k]):
            out[k] = out[k][out[k].index < cut]
    return out


def votes(data: dict[str, pd.Series], day: date, n: int) -> dict[str, int]:
    """Each series' call on gold for `day`: +1 bullish, -1 bearish, 0 unchanged/unknown."""
    out = {}
    for name, sign in GOLD_SIGN.items():
        c = change_before(data.get(name), day, n)
        out[name] = int(np.sign(c)) * sign if c else 0
    return out


def side_for(data: dict[str, pd.Series], day: date, signal: str, n: int) -> int:
    """The day's side under `signal`:
        ALL>=3 / ALL>=4   at least 3 / 4 of the five series agree (net votes)
        FRED>=3           at least 3 of real10, nom10, be10, vix agree
        YIELDS+USD        real yields and the dollar agree
        real10 / nom10 / be10 / vix / eurusd   that series alone
        SHORT / LONG      every day (gold has tended to fall during US hours: the drift control)
        SHORT_IF_<s>      sell only on days <s> says sell;  SHORT_UNLESS_<s>  sell unless <s> says buy;
        LONG_IF_<s>       buy only on days <s> says buy"""
    if signal == "SHORT":
        return -1
    if signal == "LONG":
        return 1
    for pre, f in (("SHORT_IF_", lambda x: -1 if x == -1 else 0), ("SHORT_UNLESS_", lambda x: -1 if x != 1 else 0),
                   ("LONG_IF_", lambda x: 1 if x == 1 else 0)):
        if signal.startswith(pre):
            return f(side_for(data, day, signal[len(pre):], n))
    v = votes(data, day, n)
    if signal.startswith("ALL>="):
        k = int(signal[5:])
        s = sum(v.values())
        return int(np.sign(s)) if abs(s) >= k else 0
    if signal == "FRED>=3":
        s = v["real10"] + v["nom10"] + v["be10"] + v["vix"]
        return int(np.sign(s)) if abs(s) >= 3 else 0
    if signal == "YIELDS+USD":
        return v["real10"] if v["real10"] == v["eurusd"] else 0
    if signal in v:
        return v[signal]
    raise ValueError(f"unknown macro signal {signal!r}")
