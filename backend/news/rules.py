"""News trading settings: defaults, validation and the lot ladder."""
from __future__ import annotations

import math
from typing import Any

# Per-instrument keys: each instrument in `instruments` may set any of these; what it leaves out comes from the
# top level. Distances are in the instrument's own price units ($ on gold, index points on Nasdaq, price on FX).
INSTRUMENT_KEYS = ("symbol", "enabled", "levels", "step", "first_offset", "ladder", "custom_lots", "base_lot",
                   "initial_sl", "trail_distance", "trail_start", "trail_step", "max_spread", "slippage",
                   "gap_slippage_x")

DEFAULT_RULES: dict[str, Any] = {
    "symbol": "XAUUSD",
    # the grid
    "levels": 5,                    # stop orders on EACH side
    "step": 0.3,                    # price distance between levels ($ on gold)
    "first_offset": 0.36,           # distance from the price to the first level on each side
    "ladder": "double_pairs",       # double_pairs 1,1,2,2,4,4.. | double 1,2,4.. | linear 1,2,3.. | flat | custom
    "custom_lots": [],              # multiples of the base lot when ladder == custom
    # size
    "sizing": "fixed",              # fixed: base_lot as set | risk: the largest base lot whose worst case fits risk_pct
    "base_lot": 0.01,
    "risk_pct": 100.0,              # share of the news account the worst cases of all instruments together may take
    "gap_slippage_x": 4.0,          # risk sizing assumes a stop can fill this many initial stops beyond itself: on CPI,
                                    # 10 Dec 2026, gold jumped $13 in 2 s and $2.40 stops filled $10-13 away. With
                                    # opposite = keep both sides can lose, so the worst case is counted twice
    # timing
    "lead_seconds": 60,             # orders go in this long before the release
    "cancel_unfilled_after_min": 10,  # unfilled stops are removed this long after the release
    "flat_after_min": 30,           # everything still open is closed this long after the release
    # exits
    "initial_sl": 2.4,              # every order carries this stop from the moment it fills
    "trail_distance": 2.4,          # the trailing stop sits this far behind the best price
    "trail_start": 0.3,             # start trailing once a position is this far in profit (0 = at once)
    "trail_step": 0.03,             # move the stop only when it improves by at least this much
    # the other side
    "opposite": "cancel_first",     # keep: both sides stay until cancel_unfilled | cancel_first: first fill cancels the other side
    "rearm_after_reversal": True,   # cancel_first only: once the first side is stopped out AT A LOSS, lay ONE fresh grid
                                    # the other way (never after a profitable exit, never after you close positions by hand)
    # the end of a release
    "end_on_trail_exit": True,      # follow the spike only: the first position closed by its TRAILED stop in profit (from
                                    # 5 s before the release on) ends the release - every other position is closed, every
                                    # order removed, nothing new is laid. Off = the old behaviour (keep going to flat time)
    "max_loss_pct": 40.0,           # close everything on the release once the news account's equity is this % below its
                                    # balance when the release started (0 = off)
    # which releases are left alone
    "skip_titles": ["Press Conference"],  # releases whose title contains any of these are not traded (the Fed chair's
                                    # press conference 30 min after the statement is a second, choppier release)
    "cluster_minutes": 90,          # a release this soon after one already traded is not traded (0 = off)
    # guards
    "max_spread": 3.0,              # do not place the grid while the spread is wider than this
    "slippage": 0.25,               # backtests: stop orders fill this much worse in the release minute (a fifth of it after)
    # which releases: ALL = every high-impact USD release; or kinds: NFP CPI FOMC PPI GDP RETAIL PCE ISM JOLTS
    # CLAIMS OTHER, CUSTOM (added by hand)
    "events": ["ALL"],
    "dry_run": True,                # log what would be done, send nothing
    # what is traded on each release; distances in each instrument's own price units. Defaults = the best
    # settings on Deriv's ticks for NFP, CPI, PPI and FOMC Dec 2025 - Nov 2026 (scripts/r2026_news_research.py)
    "instruments": [
        {"symbol": "XAUUSD", "enabled": True},
        {"symbol": "US Tech 100", "enabled": False, "levels": 10, "step": 3.0, "first_offset": 3.6, "initial_sl": 15.0,
         "trail_distance": 15.0, "trail_start": 0.0, "trail_step": 0.3, "max_spread": 15.0, "base_lot": 0.1,
         "slippage": 1.5},
        {"symbol": "EURUSD", "enabled": False, "levels": 20, "step": 0.0002, "first_offset": 0.00024, "initial_sl": 0.0016,
         "trail_distance": 0.0016, "trail_start": 0.0, "trail_step": 0.00002, "max_spread": 0.0005, "slippage": 0.00005},
    ],
}

LADDERS = ("double_pairs", "double", "linear", "flat", "custom")
OPPOSITE = ("keep", "cancel_first")


def merge(saved: dict | None) -> dict:
    out = dict(DEFAULT_RULES)
    for k, v in (saved or {}).items():
        if k in DEFAULT_RULES and v is not None:
            out[k] = v
    out["instruments"] = [{k: v for k, v in dict(i).items() if k in INSTRUMENT_KEYS and v is not None}
                          for i in out.get("instruments") or [] if isinstance(i, dict) and i.get("symbol")]
    return out


def skipped_title(title: str, r: dict) -> str | None:
    """The word in `skip_titles` that keeps this release out, or None."""
    t = (title or "").lower()
    for w in r.get("skip_titles") or []:
        if str(w).strip() and str(w).strip().lower() in t:
            return str(w).strip()
    return None


def for_instrument(r: dict, inst: dict) -> dict:
    """One instrument's flat rules: the top level, overridden by what the instrument sets."""
    out = {k: v for k, v in r.items() if k != "instruments"}
    out.update({k: v for k, v in inst.items() if k in INSTRUMENT_KEYS and v is not None})
    return out


def enabled_instruments(r: dict) -> list[dict]:
    """Flat rules for every enabled instrument (the top-level symbol alone when the list is empty)."""
    insts = [i for i in r.get("instruments") or [] if i.get("enabled", True)]
    if not r.get("instruments"):
        insts = [{"symbol": r["symbol"]}]
    return [for_instrument(r, i) for i in insts]


def validate(r: dict) -> list[str]:
    e = []
    if not 10 <= int(r["lead_seconds"]) <= 900:
        e.append("lead_seconds must be 10-900 (orders 10 s to 15 min before the release)")
    if not 0 < float(r["cancel_unfilled_after_min"]) <= float(r["flat_after_min"]) <= 240:
        e.append("cancel_unfilled_after_min must be above 0 and not after flat_after_min (max 240)")
    if r["opposite"] not in OPPOSITE:
        e.append(f"opposite must be one of {', '.join(OPPOSITE)}")
    if r["sizing"] not in ("fixed", "risk"):
        e.append("sizing must be fixed or risk")
    if not 1 <= float(r["risk_pct"]) <= 100:
        e.append("risk_pct must be 1-100")
    if not 0 <= float(r.get("gap_slippage_x") or 0) <= 20:
        e.append("gap_slippage_x must be 0-20")
    if not 0 <= float(r.get("max_loss_pct") or 0) <= 100:
        e.append("max_loss_pct must be 0-100 (0 = off)")
    if not 0 <= float(r.get("cluster_minutes") or 0) <= 720:
        e.append("cluster_minutes must be 0-720")
    if not isinstance(r.get("skip_titles") or [], list):
        e.append("skip_titles must be a list of words")
    for inst in enabled_instruments(r):
        e += [f"{inst['symbol']}: {x}" for x in validate_instrument(inst)]
    return e


def validate_instrument(r: dict) -> list[str]:
    e = []
    if not 1 <= int(r["levels"]) <= 30:
        e.append("levels must be 1-30 per side")
    for k in ("step", "first_offset", "initial_sl", "trail_distance"):
        if float(r[k]) <= 0:
            e.append(f"{k} must be above 0")
    if float(r["trail_start"]) < 0 or float(r["trail_step"]) < 0:
        e.append("trail_start and trail_step cannot be negative")
    if r["ladder"] not in LADDERS:
        e.append(f"ladder must be one of {', '.join(LADDERS)}")
    if r["ladder"] == "custom" and not [x for x in r.get("custom_lots") or [] if float(x) > 0]:
        e.append("a custom ladder needs at least one positive multiple")
    if float(r["base_lot"]) <= 0:
        e.append("base_lot must be above 0")
    return e


def multiples(r: dict) -> list[float]:
    n = int(r["levels"])
    kind = r["ladder"]
    if kind == "flat":
        return [1.0] * n
    if kind == "double":
        return [float(2 ** i) for i in range(n)]
    if kind == "linear":
        return [float(i + 1) for i in range(n)]
    if kind == "custom":
        c = [float(x) for x in r.get("custom_lots") or [] if float(x) > 0] or [1.0]
        return [c[i] if i < len(c) else c[-1] for i in range(n)]
    return [float(2 ** (i // 2)) for i in range(n)]       # double_pairs


def lots(r: dict, base_lot: float, vol_min: float = 0.01, vol_step: float = 0.01, vol_max: float = 100.0) -> list[float]:
    """Lot of each level on one side: base x multiple, rounded down to the broker's step, at least its minimum."""
    out = []
    for m in multiples(r):
        v = math.floor(base_lot * m / vol_step + 1e-9) * vol_step
        out.append(round(min(max(v, vol_min), vol_max), 8))
    return out


def worst_case_per_side(r: dict, lot_list: list[float], contract: float, slip: float | None = None) -> float:
    """Money lost if every level fills and the price then gaps straight back through all their stops: each position
    loses its initial stop plus the gap (`gap_slippage_x` initial stops unless `slip` is given). With opposite = keep
    both sides can fill and lose in a whipsaw (CPI, 10 Dec 2026), so the worst case is counted for both."""
    sl = float(r["initial_sl"])
    gap = sl * float(r.get("gap_slippage_x", 4.0) or 0.0) if slip is None else float(slip)
    sides = 2 if r.get("opposite") == "keep" else 1
    return sides * sum(v * contract * (sl + gap) for v in lot_list)


def auto_base_lot(r: dict, balance: float, contract: float, vol_min: float, vol_step: float, vol_max: float) -> float:
    """The largest base lot whose one-side worst case fits risk_pct of the balance (never below the broker minimum)."""
    unit = worst_case_per_side(r, lots(r, 1.0, 1e-9, 1e-9, 1e9), contract)   # per 1.0 base lot
    if unit <= 0:
        return vol_min
    b = balance * float(r["risk_pct"]) / 100.0 / unit
    return max(vol_min, math.floor(b / vol_step + 1e-9) * vol_step)
