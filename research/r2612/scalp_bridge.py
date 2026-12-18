"""Inside each bar, a realistic tick path: a random walk from the open to the close (Brownian bridge with n_sub steps),
stretched so its high and low are exactly the bar's high and low. Checked against a true tick replay (scalp_calib)."""
import numpy as np, math
from numba import njit

@njit(cache=True)
def bridge_path(t, o, h, l, c, nsub, seed):
    np.random.seed(seed)
    n = len(t)
    pt = np.empty(n * nsub, np.float64); px = np.empty(n * nsub, np.float64)
    w = np.empty(nsub + 1)
    k = 0
    prev_c = o[0]
    for i in range(n):
        # random walk with nsub steps, bridged from 0 to (c - o)
        w[0] = 0.0
        for j in range(1, nsub + 1):
            w[j] = w[j - 1] + np.random.standard_normal()
        for j in range(nsub + 1):
            w[j] = w[j] - w[nsub] * j / nsub
        for j in range(nsub + 1):
            w[j] = o[i] + w[j] + (c[i] - o[i]) * j / nsub
        hi0 = max(o[i], c[i]); lo0 = min(o[i], c[i])
        mx = w.max(); mn = w.min()
        # make sure the path reaches high and low: if no excursion, place one at a random point
        if mx <= hi0 + 1e-12 and h[i] > hi0:
            jj = 1 + int(np.random.random() * (nsub - 1)); w[jj] = hi0 + 1e-9; mx = w.max()
        if mn >= lo0 - 1e-12 and l[i] < lo0:
            jj = 1 + int(np.random.random() * (nsub - 1)); w[jj] = lo0 - 1e-9; mn = w.min()
        for j in range(1, nsub + 1):
            v = w[j]
            if v > hi0 and mx > hi0:
                v = hi0 + (v - hi0) * (h[i] - hi0) / (mx - hi0)
            elif v < lo0 and mn < lo0:
                v = lo0 - (lo0 - v) * (lo0 - l[i]) / (lo0 - mn)
            px[k] = v; pt[k] = t[i] + 300.0 * j / nsub; k += 1
    return pt[:k], px[:k]
