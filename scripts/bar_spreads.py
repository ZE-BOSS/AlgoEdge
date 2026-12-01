"""scripts/bar_spreads.py "Sym" ... [--days 60] - the spread each M1 bar recorded (MT5 rates 'spread', points),
as price units: median / mean / p90 / p99, per symbol, against today's quote."""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import backend  # noqa: F401,E402
import MetaTrader5 as mt5  # noqa: E402

args = [a for a in sys.argv[1:] if not a.startswith("--")]
days = int(sys.argv[sys.argv.index("--days") + 1]) if "--days" in sys.argv else 60
args = [a for a in args if a != str(days)]
mt5.initialize()
end = datetime.now(timezone.utc)
for s in args:
    mt5.symbol_select(s, True)
    info = mt5.symbol_info(s)
    parts = []
    for back in range(0, days, 20):
        r = mt5.copy_rates_range(s, mt5.TIMEFRAME_M1, end - timedelta(days=back + 20), end - timedelta(days=back))
        if r is not None and len(r):
            parts.append(r)
    if not parts or info is None:
        print(s, "no data")
        continue
    r = np.concatenate(parts)
    sp = r["spread"].astype(float) * info.point
    rng = (r["high"] - r["low"]).astype(float)
    print(f"{s}: {len(r):,} bars | spread now {info.spread * info.point:g} | bars: median {np.median(sp):g} "
          f"mean {sp.mean():.3g} p90 {np.percentile(sp, 90):g} p99 {np.percentile(sp, 99):g} max {sp.max():g} "
          f"| median 1m range {np.median(rng):.3g} price {r['close'][-1]:g}")
