"""Shared synthetic bars for the RL package tests (the RL UI/API were removed Dec 2026; the package remains)."""


def _tiny_frame(n=6000, seed=4):
    import numpy as np
    import pandas as pd

    rng = np.random.default_rng(seed)
    start = 1735689600
    t = np.arange(start, start + n * 300, 300, dtype="int64")
    close = 1.08 + np.cumsum(rng.normal(0, 0.00025, n))
    return pd.DataFrame({"time": t, "open": close - 0.00001, "high": close + 0.00015,
                         "low": close - 0.00015, "close": close,
                         "volume": rng.integers(50, 500, n).astype(float)})
