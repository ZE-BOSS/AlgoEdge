"""
scripts/ct_deep_check.py - a thorough look at ONE copy-trading channel: is it the channel, our parsing, or our settings?

    scripts/r.sh live ct_deep_check.py --match "PROFIT TRADER" [--days 365] [--nogrid]

  1. messages     every message we have (copier DB + the app backtester's Telegram download), what the live
                  parser made of each, and the ones that look like a trade but did not become a signal
  2. signals      each signal with the CURRENT rules: fill, how it ended, R, best/worst excursion - plus how
                  often price reached TP1 at all before the provider's stop (the channel's raw edge)
  3. live         what the copier actually did with the same messages on this account, and the money made
  4. grid         a wide grid: breakeven TP1-4 / never / ladder x legs 1-4,all x split x stop 0.5-1.25 x which
                  follow-ups we obey (all / not breakeven / not breakeven+close / none) x late-entry rule
                  (+ zone modes when the channel posts zones); share of settings that make money, the best,
                  and a walk-forward: the best on the first half of the signals, scored on the second half
                  (the honest number - the best of ~3000 settings on 30 signals always looks good)
  5. inverse      the opposite trade at market (stop at their TP1 or TP2, target their stop)
  6. months       net R per month with the current rules and with the walk-forward pick
Read-only.
"""
from __future__ import annotations

import argparse
import asyncio
import bisect
import json
import re
import statistics
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
UTC = timezone.utc

EXITS = [("BE1", {"be_after_tp": 1, "trail_ladder": False}), ("BE2", {"be_after_tp": 2, "trail_ladder": False}),
         ("BE3", {"be_after_tp": 3, "trail_ladder": False}), ("BE4", {"be_after_tp": 4, "trail_ladder": False}),
         ("noBE", {"be_after_tp": 0, "trail_ladder": False}), ("ladder", {"be_after_tp": 0, "trail_ladder": True})]
LEGS = (1, 2, 3, 4, 0)
SPLITS = {"equal": None, "front": [50, 30, 20], "back": [20, 30, 50]}
STOPS = (0.5, 0.75, 1.0, 1.25)
FOLLOWS = {"follow-all": (), "ignore-BE": ("BREAKEVEN",), "ignore-BE+close": ("BREAKEVEN", "CLOSE"),
           "ignore-all": ("BREAKEVEN", "MOVE_SL", "CLOSE", "CANCEL")}
CHASES = {"late-limit": {"chase_rule": "limit", "tol_pct": 0.15}, "late-market": {"chase_rule": "market", "tol_pct": 0.15}}
ZONES = {"zone-layer": {"zone_entry": "layer", "on_first_fill": "keep"},
         "zone-1stfill-mkt": {"zone_entry": "layer", "on_first_fill": "market"},
         "zone-market": {"zone_entry": "market", "on_first_fill": "keep"}}
TRADE_RX = re.compile(r"\b(buy|sell)\b", re.I)
NUM_RX = re.compile(r"\d{3,5}(?:\.\d+)?")


def fmt_t(t):
    return datetime.fromtimestamp(t, UTC).strftime("%m-%d %H:%M")


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--match", required=True)
    ap.add_argument("--days", type=int, default=365)
    ap.add_argument("--nogrid", action="store_true")
    a = ap.parse_args()

    import backend  # noqa: F401
    import MetaTrader5 as _mt5
    from sqlalchemy import select

    from backend.mt5.executor import run_mt5
    await run_mt5(_mt5.initialize)
    from backend.copytrade import backtest as bt
    from backend.copytrade import mt5ops
    from backend.copytrade.models import CopyTradeChannel, CopyTradeSettings, CopyTradeSignal
    from backend.copytrade.parser import parse_message
    from backend.copytrade.replay import Sig, _weights, replay
    from backend.copytrade.rules import floor_split, loss_per_lot, merge_rules, resolve_symbol, split_volume
    from backend.data.database import async_session

    async with async_session() as s:
        chans = [c for c in (await s.execute(select(CopyTradeChannel))).scalars()
                 if a.match.lower() in (c.title or "").lower()]
        users = (await s.execute(select(CopyTradeSettings))).scalars().all()
    if len(chans) != 1:
        print(f"{len(chans)} channels match {a.match!r}")
        return 1
    ch = chans[0]
    st_ = next((u for u in users if u.user_id == ch.user_id), None)
    rules = merge_rules(st_.rules if st_ else None, ch.rules)
    base = bt.settings_from_rules(rules)
    since = datetime.now(UTC) - timedelta(days=a.days)
    bal = float(((await mt5ops.account_summary()) or {}).get("balance") or 10000.0)
    print(f"######## {ch.title} | enabled {ch.enabled} | own rules {json.dumps(ch.rules or {})}")
    print(f"effective: BE@TP{rules.get('be_after_tp')} ladder {rules.get('trail_ladder')} legs {rules.get('max_legs')} "
          f"split {rules.get('split_weights')} stop x{rules.get('sl_fraction')} risk {rules.get('risk_pct')}% "
          f"zone {rules.get('zone_entry')}/{rules.get('on_first_fill')} late {rules.get('chase_rule')} "
          f"follow BE/SL/close/cancel {[rules.get(k, True) for k in ('follow_breakeven', 'follow_move_sl', 'follow_close', 'follow_cancel')]}")

    # ── 1. messages ────────────────────────────────────────────────────────
    msgs, src = {}, Counter()
    async with async_session() as s2:
        ms = (await s2.execute(select(CopyTradeSignal).where(CopyTradeSignal.channel_id == ch.id,
              CopyTradeSignal.created_at >= since.replace(tzinfo=None)).order_by(CopyTradeSignal.msg_id))).scalars().all()
    for m in ms:
        msgs[int(m.msg_id)] = {"id": int(m.msg_id), "date": m.created_at.replace(tzinfo=UTC).isoformat(),
                               "text": m.text or "", "reply_to": int(m.reply_to) if m.reply_to else None, "from_admin": True}
        src["db"] += 1
    p = bt._cache_path(ch.chat_id)
    if p.exists():
        try:
            cm = json.loads(p.read_text())
            for m in cm.get("messages") or []:
                if datetime.fromisoformat(m["date"]) >= since:
                    src["cache-new" if int(m["id"]) not in msgs else "cache-dup"] += 1
                    msgs[int(m["id"])] = m
            print(f"cache file {p.name}: fetched {cm.get('fetched_at') or cm.get('ts') or '?'}")
        except Exception as e:  # noqa: BLE001
            print(f"bad cache file ({e})")
    allm = sorted(msgs.values(), key=lambda m: m["id"])
    if not allm:
        print("no messages")
        return 1
    print(f"\n== 1. messages: {len(allm)} ({dict(src)}) from {allm[0]['date'][:10]} to {allm[-1]['date'][:10]}")
    kinds, missed, rejected = Counter(), [], []
    for m in allm:
        if not (m.get("text") or "").strip():
            kinds["(empty/media)"] += 1
            continue
        pm = parse_message(m["text"])
        kinds[pm.kind] += 1
        if pm.kind == "OPEN" and (pm.sl is None or not pm.side or getattr(pm, "add_on", False)):
            rejected.append((m, "no stop" if pm.sl is None else ("add-on" if getattr(pm, "add_on", False) else "no side")))
        elif pm.kind not in ("OPEN",) and TRADE_RX.search(m["text"]) and len(NUM_RX.findall(m["text"])) >= 2:
            missed.append((m, pm.kind))
    print("   parsed kinds: " + ", ".join(f"{k} {v}" for k, v in kinds.most_common()))
    print(f"   OPEN but not a usable signal: {len(rejected)}")
    for m, why in rejected[:8]:
        print(f"     [{why}] {m['date'][:16]} " + " / ".join(m['text'].split(chr(10)))[:140])
    print(f"   look like a trade (buy/sell + 2 prices) but NOT parsed as a signal: {len(missed)}")
    for m, k in missed[:12]:
        print(f"     [{k}] {m['date'][:16]} " + " / ".join(m['text'].split(chr(10)))[:140])

    # signals, per follow-up variant
    names = await mt5ops.available_symbols()
    bars, spreads, specs = {}, {}, {}

    async def items_for(ignore: tuple, src_sigs=None):
        fol = dict(base["follow"])
        for k in ignore:
            fol[k] = False
        sigs = src_sigs if src_sigs is not None else bt.messages_to_signals(allm, base["only_admins"], fol)
        out = []
        for x in sigs:
            sym = resolve_symbol(str(x.symbol).upper(), names, rules) or None
            if sym and sym not in bars:
                bars[sym] = await bt.load_m1(sym, since - timedelta(days=1))
                spreads[sym] = await bt.spread_price(sym) if bars[sym] else 0.0
                specs[sym] = await mt5ops.symbol_spec(sym) if bars[sym] else None
                b = bars[sym]
                print(f"   M1 {sym}: {len(b['time']) if b else 0} bars"
                      + (f" from {fmt_t(b['time'][0])}" if b and b['time'] else ""))
            if sym and bars.get(sym) and specs.get(sym):
                out.append((x, bars[sym], spreads[sym], specs[sym]))
        return out

    cur_ignore = tuple(k for k, v in base["follow"].items() if v is False)
    items_cur = await items_for(cur_ignore)
    if not items_cur:
        print("no signals with prices")
        return 1

    rcache: dict = {}

    def run_replays(items, cfg):
        # per-signal cache: a setting that cannot change this signal's replay reuses it (zone modes on a
        # non-zone signal, the split outside layered zones, follow-up variants the signal has none of)
        out = []
        for x, b, sp, spec in items:
            zoned = x.zone_lo is not None
            layer = zoned and cfg["zone_entry"] == "layer" and cfg["on_first_fill"] == "keep"
            k = (x.msg_id, x.side, x.order_type, x.sl, tuple(x.tps), tuple(x.events), cfg["sl_fraction"],
                 cfg["be_after_tp"], cfg["trail_ladder"], cfg["max_legs"], cfg["chase_rule"], cfg["tol_pct"],
                 cfg["skip_if_tp1_passed"], (cfg["zone_entry"], cfg["on_first_fill"]) if zoned else None,
                 json.dumps(cfg["scheme"]) if layer else None)
            if k not in rcache:
                rcache[k] = replay(x, b, cfg["sl_fraction"], cfg["scheme"], cfg["be_after_tp1"], sp, cfg["chase_rule"],
                                   cfg["tol_pct"], cfg["skip_if_tp1_passed"], **bt._exit_kw(cfg))
            out.append(rcache[k])
        return out

    def sim(items, res, cfg, rpct=5.0, idx=None):
        evs = []
        for i, (r, (x, b, sp, spec)) in enumerate(zip(res, items)):
            if idx is not None and i not in idx:
                continue
            if r.status != "FILLED" or not r.leg_r:
                continue
            evs.append((r.fill_t, 1, i, r, spec, sp))
            evs.append((max(r.exit_t or r.fill_t, r.fill_t), 0, i, r, spec, sp))
        evs.sort(key=lambda e: (e[0], e[1]))
        eq = peak = bal
        dd = 0.0
        openp, pnl_l, rr, when = {}, [], [], []
        for t, is_open, k, r, spec, sp in evs:
            if is_open:
                lpl = loss_per_lot(r.entry, r.entry - r.risk_px, spec)
                if lpl <= 0:
                    continue
                wts = r.weights if r.leg_filled else _weights(cfg["scheme"], len(r.leg_r))
                vols = split_volume(eq * rpct / 100.0 / lpl, wts, spec)
                if len(vols) < len(r.leg_r):
                    vols = floor_split(eq * rpct / 100.0 / lpl, wts, spec) if rules.get("min_lot_floor", True) else []
                if not vols or len(vols) < len(r.leg_r):
                    continue
                cost = sp / r.risk_px if r.risk_px else 0
                fill = r.leg_filled or [True] * len(vols)
                pnl = sum(v * lr for v, lr in zip(vols, r.leg_r)) * lpl - sum(v for v, f in zip(vols, fill) if f) * lpl * cost
                openp[k] = (pnl, sum(v * lr for v, lr in zip(vols, r.leg_r)) / sum(vols) - cost, t)
                continue
            if k not in openp:
                continue
            pnl, r_eff, t0 = openp.pop(k)
            eq += pnl
            pnl_l.append(pnl)
            rr.append(r_eff)
            when.append(t0)
            peak = max(peak, eq)
            dd = max(dd, (peak - eq) / peak * 100 if peak > 0 else 0)
        w, l = sum(x > 0 for x in pnl_l), sum(x < 0 for x in pnl_l)
        g, ls = sum(x for x in pnl_l if x > 0), -sum(x for x in pnl_l if x < 0)
        h = len(rr) // 2
        return {"ret": (eq / bal - 1) * 100, "dd": dd, "n": len(rr), "wr": w / max(1, w + l),
                "pf": g / ls if ls else (99.0 if g else 0.0), "net_r": sum(rr), "h1": sum(rr[:h]), "h2": sum(rr[h:]),
                "rr": rr, "when": when}

    def line(m):
        return (f"ret {m['ret']:+7.1f}% DD {m['dd']:5.1f}% WR {m['wr']:4.0%} PF {m['pf']:5.2f} netR {m['net_r']:+6.2f} "
                f"(halves {m['h1']:+.1f}/{m['h2']:+.1f}) n {m['n']}")

    # ── 2. signals with the current rules ─────────────────────────────────
    cfg_cur = bt.settings_from_rules(rules)
    res_cur = run_replays(items_cur, cfg_cur)
    print(f"\n== 2. signals: {len(items_cur)} with prices, current rules")
    print("   when        side  entry      SL        TPs  f-ups        status   exit             R     MFE   MAE  reachedTP1-before-SL")
    raw_tp1 = raw_sl = raw_none = raw_late = 0
    for (x, b, sp, spec), r in zip(items_cur, res_cur):
        # the provider's own edge: from the message, did price touch TP1 before their stop? (no fill rules)
        T, H, L = b["time"], b["high"], b["low"]
        i0 = bisect.bisect_left(T, x.t)
        i0 = i0 if i0 < len(T) else None
        verdict = "-"
        if i0 is not None and x.tps:
            tp1 = x.tps[0]
            o0 = b["open"][i0]
            if (o0 - tp1) * (1 if x.side == "BUY" else -1) >= 0:
                verdict = "past TP1 at post"
            for i in range(i0, min(len(T), i0 + 7 * 1440)) if verdict == "-" else ():
                hit_tp = H[i] >= tp1 if x.side == "BUY" else L[i] <= tp1
                hit_sl = L[i] <= x.sl if x.side == "BUY" else H[i] >= x.sl
                if hit_sl and hit_tp:
                    verdict = "same bar"
                    break
                if hit_sl:
                    verdict = "SL first"
                    break
                if hit_tp:
                    verdict = "TP1 first"
                    break
        raw_tp1 += verdict == "TP1 first"
        raw_sl += verdict == "SL first"
        raw_none += verdict in ("-", "same bar")
        raw_late += verdict == "past TP1 at post"
        ent = f"{x.zone_lo:.2f}-{x.zone_hi:.2f}" if x.zone_lo is not None else (f"{x.entry:.2f}" if x.entry else "mkt")
        rv = (sum(w * lr for w, lr in zip(r.weights or _weights(cfg_cur['scheme'], len(r.leg_r)), r.leg_r))
              / max(1e-9, sum(r.weights or _weights(cfg_cur['scheme'], len(r.leg_r))))) if r.leg_r else 0.0
        print(f"   {fmt_t(x.t)} {x.side:4s} {ent:17s} {x.sl:<9.2f} {len(x.tps):3d}  "
              f"{','.join(e[1][:5] for e in x.events)[:12]:12s} {r.status:8s} {(r.exit_reason or '')[:15]:15s} "
              f"{rv:+5.2f} {r.mfe_r:5.1f} {r.mae_r:5.1f}  {verdict}")
    print(f"   provider's raw edge: TP1 before SL {raw_tp1}, SL before TP1 {raw_sl}, price already past TP1 when posted "
          f"{raw_late}, neither/unclear {raw_none}")
    m_cur = sim(items_cur, res_cur, cfg_cur, float(rules.get("risk_pct") or 5.0))
    print(f"   CURRENT at {rules.get('risk_pct')}%: {line(m_cur)}")

    # ── 3. live ────────────────────────────────────────────────────────────
    # every OPEN row of each message (an edit adds a row with the same msg_id - keep the one that traded)
    from backend.copytrade.models import CopyTradeOrder
    want = {x.msg_id for x, *_ in items_cur}
    live = {}
    async with async_session() as s3:
        rows_ = (await s3.execute(select(CopyTradeSignal).where(CopyTradeSignal.chat_id == ch.chat_id,
                 CopyTradeSignal.kind == "OPEN", CopyTradeSignal.msg_id.in_(want)).order_by(CopyTradeSignal.id))).scalars().all()
        for sig in rows_:
            orders = (await s3.execute(select(CopyTradeOrder).where(CopyTradeOrder.signal_id == sig.id))).scalars().all()
            prev = live.get(sig.msg_id)
            if prev and prev["orders"] and not orders:
                prev["edits"] += 1
                continue
            live[sig.msg_id] = {"status": sig.status, "detail": sig.detail or "", "orders": orders,
                                "edits": (prev["edits"] + 1) if prev else 0, "t": sig.created_at}
    print(f"\n== 3. what the copier did on this account: {len(live)} of {len(items_cur)} signals")
    tot = 0.0
    for (x, b, sp, spec), r in zip(items_cur, res_cur):
        lv = live.get(x.msg_id)
        if not lv:
            print(f"   {fmt_t(x.t)} {x.side:4s} live: not seen")
            continue
        net, n = 0.0, 0
        for o in lv["orders"]:
            if o.status == "CLOSED" and o.ticket:
                c = await mt5ops.closed_deal(o.ticket)
                if c and c.get("net") is not None:
                    net += c["net"]
                    n += 1
        tot += net
        fills = [o.entry for o in lv["orders"] if o.status in ("OPEN", "CLOSED") and o.entry]
        # the bars' clock vs the live fill: the M1 open at the message time, and where the fill price sits
        T, O_ = b["time"], b["open"]
        i = bisect.bisect_left(T, x.t + 5)
        mk = O_[i] if i < len(T) else None
        shift = ""
        if fills and i < len(T):
            f0 = fills[0]
            near = min(range(max(0, i - 240), min(len(T), i + 240)), key=lambda k: abs(O_[k] - f0))
            shift = f" fill {f0:.2f} vs M1 at msg {mk:.2f} (closest M1 open {(T[near] - x.t) / 60:+.0f} min)"
        print(f"   {fmt_t(x.t)} {x.side:4s} live {lv['status']:9s} legs {len(lv['orders'])} closed {n} net "
              f"{(f'{net:+.2f}' if n else '-'):>8} | bt {r.status} {r.exit_reason[:12]} |{shift} | {lv['detail'][:60]}"
              + (f" (+{lv['edits']} edits)" if lv["edits"] else ""))
    print(f"   live net on this account from these signals: {tot:+.2f}")

    if a.nogrid:
        return 0

    # ── 4. grid ────────────────────────────────────────────────────────────
    has_zone = any(x.zone_lo is not None for x, *_ in items_cur)
    zones = ZONES if has_zone else {"no-zones": ZONES["zone-layer"]}
    items_by_f = {fn: await items_for(ign) for fn, ign in FOLLOWS.items()}
    rows = []
    for fn, items in items_by_f.items():
        for cn, co in CHASES.items():
            for zn, zo in zones.items():
                for en, eo in EXITS:
                    for legs in LEGS:
                        for slf in STOPS:
                            for sn, sw in SPLITS.items():
                                o = {**eo, **co, **zo, "max_legs": legs, "sl_fraction": slf, "scheme": sw or "equal"}
                                cfg = bt.settings_from_rules(rules, o)
                                rows.append((f"{en} legs {legs or 'all'} {sn} stop x{slf} {fn} {cn} {zn}", fn, cfg,
                                             run_replays(items, cfg)))
    print(f"\n== 4. grid: {len(rows)} settings")
    scored = [(nm, fn, cfg, res, sim(items_by_f[fn], res, cfg)) for nm, fn, cfg, res in rows]
    nets = [m["net_r"] for *_, m in scored]
    pos = sum(x > 0 for x in nets)
    both = [r for r in scored if r[4]["n"] >= 4 and r[4]["h1"] > 0 and r[4]["h2"] > 0]
    print(f"   settings that make money: {pos} of {len(nets)} ({pos / len(nets):.0%}); positive in both halves: {len(both)}; "
          f"median netR {statistics.median(nets):+.2f}, best {max(nets):+.2f}, worst {min(nets):+.2f}")
    for label, key in (("by net R", lambda r: r[4]["net_r"]), ("by return/DD", lambda r: r[4]["ret"] / max(r[4]["dd"], 1.0))):
        print(f"   top 5 {label}:")
        for nm, fn, cfg, res, m in sorted(scored, key=key, reverse=True)[:5]:
            print(f"     {nm:70s} {line(m)}")
    for dim, pos_ in (("exit", 0), ("legs", 2), ("split", 3), ("stop", 5), ("follow", 6), ("late", 7), ("zone", 8)):
        g = defaultdict(list)
        for nm, *_, m in scored:
            g[nm.split()[pos_]].append(m["net_r"])
        print(f"   median netR by {dim:6s}: " + ", ".join(f"{k} {statistics.median(v):+.2f}" for k, v in g.items()))

    # walk-forward: pick on the first half of the signals (by time), score on the second
    n = len(items_cur)
    cut_t = sorted(x.t for x, *_ in items_cur)[n // 2]
    wf = []
    for nm, fn, cfg, res, m in scored:
        items = items_by_f[fn]
        a_idx = {i for i, (x, *_r) in enumerate(items) if x.t < cut_t}
        b_idx = {i for i, (x, *_r) in enumerate(items) if x.t >= cut_t}
        ma, mb = sim(items, res, cfg, idx=a_idx), sim(items, res, cfg, idx=b_idx)
        wf.append((nm, fn, cfg, res, ma, mb))
    pick = max(wf, key=lambda r: (r[4]["ret"] / max(r[4]["dd"], 1.0), r[4]["net_r"]))
    print(f"\n   walk-forward (split {fmt_t(cut_t)}): best on the first half -> {pick[0]}")
    print(f"     first half : {line(pick[4])}")
    print(f"     second half: {line(pick[5])}")
    top10 = sorted(wf, key=lambda r: r[4]["net_r"], reverse=True)[:10]
    print(f"     the 10 best first-half settings, second half netR: "
          + ", ".join(f"{r[5]['net_r']:+.1f}" for r in top10))
    cur_a = sim(items_cur, res_cur, cfg_cur, idx={i for i, (x, *_r) in enumerate(items_cur) if x.t < cut_t})
    cur_b = sim(items_cur, res_cur, cfg_cur, idx={i for i, (x, *_r) in enumerate(items_cur) if x.t >= cut_t})
    print(f"     current rules: first half netR {cur_a['net_r']:+.2f}, second half {cur_b['net_r']:+.2f}")

    # ── 5. inverse ─────────────────────────────────────────────────────────
    print("\n== 5. the opposite trade, at market when the message arrives (follow-ups ignored)")
    for lab, k in (("stop at their TP1", 0), ("stop at their TP2", 1)):
        inv = []
        for (x, *_), r0 in zip(items_cur, res_cur):
            if len(x.tps) <= k or r0.status in ("PRICE_MISMATCH", "NO_DATA"):
                continue
            inv.append(Sig(x.msg_id, x.t, "SELL" if x.side == "BUY" else "BUY", "MARKET", None, float(x.tps[k]),
                           [float(x.sl)], x.text, x.symbol))
        it = await items_for((), inv)
        for slf in (1.0, 0.75):
            cfg = bt.settings_from_rules(rules, {"be_after_tp": 0, "trail_ladder": False, "max_legs": 1, "sl_fraction": slf,
                                                 "scheme": "equal", "chase_rule": "market", "skip_if_tp1_passed": True})
            res = run_replays(it, cfg)
            m = sim(it, res, cfg)
            print(f"   {lab}, stop x{slf}: {line(m)} | filled {sum(r.status == 'FILLED' for r in res)} of {len(it)}")

    # ── 6. months ──────────────────────────────────────────────────────────
    print("\n== 6. net R per month: current rules | walk-forward pick")
    mp = sim(items_by_f[pick[1]], pick[3], pick[2])
    mon = defaultdict(lambda: [0.0, 0, 0.0, 0])
    for r_, t in zip(m_cur["rr"], m_cur["when"]):
        k = datetime.fromtimestamp(t, UTC).strftime("%Y-%m")
        mon[k][0] += r_
        mon[k][1] += 1
    for r_, t in zip(mp["rr"], mp["when"]):
        k = datetime.fromtimestamp(t, UTC).strftime("%Y-%m")
        mon[k][2] += r_
        mon[k][3] += 1
    for k in sorted(mon):
        c = mon[k]
        print(f"   {k}: {c[0]:+6.2f}R ({c[1]} trades) | {c[2]:+6.2f}R ({c[3]} trades)")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
