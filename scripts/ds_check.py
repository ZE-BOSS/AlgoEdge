"""scripts/ds_check.py - drift_switch_study.simulate vs synth_rules_lab drift_switch on the same Drift Switch 20 bars."""
import math
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import backend  # noqa: F401,E402
import MetaTrader5 as mt5  # noqa: E402

import drift_switch_study as S  # noqa: E402
import synth_rules_lab as L  # noqa: E402

mt5.initialize()
sym = sys.argv[1] if len(sys.argv) > 1 else "Drift Switch Index 20"
df = L.fetch(mt5, sym, int(sys.argv[2]) if len(sys.argv) > 2 else 40)
c, h, lo, sp = (df[k].to_numpy() for k in ("close", "high", "low", "spread"))
lr = np.diff(np.log(c), prepend=np.log(c[0]))
sig = np.sqrt(np.convolve(lr ** 2, np.ones(1440) / 1440, mode="full")[:len(lr)])
a = S.simulate(c, h, lo, sig, 15, 1.5, 240, 2.0, sp)
b, _ = L.run_rule("drift_switch", df, sym)
print(sym, len(c), "bars")
for name, tr in (("study", [r for r, *_ in a]), ("lab", [r for r, _ in b])):
    print(f"{name:6s} n {len(tr)} E {np.mean(tr):+.3f} WR {np.mean([r > 0 for r in tr]):.0%}")
print("first study trades (R, i, j):", [(round(r, 3), i, j) for r, i, j in a[:8]])
print("first lab trades   (R, i):   ", [(round(r, 3), i) for r, i in b[:8]])
i0 = a[0][1]
print("bar", i0, "c", c[i0], "sig study", sig[i0], "spread", sp[i0])
