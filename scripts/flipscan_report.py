"""scripts/flipscan_report.py [/tmp/flipscan.jsonl] [--min-n 30] - flip_synth_scan results, best net expectancy first."""
import json
import sys

path = next((a for a in sys.argv[1:] if not a.startswith("--") and not a.isdigit()), "/tmp/flipscan.jsonl")
min_n = int(sys.argv[sys.argv.index("--min-n") + 1]) if "--min-n" in sys.argv else 30
rows = [json.loads(x) for x in open(path) if x.strip()]
done = [r for r in rows if r.get("n")]
print(f"{len(rows)} runs, {len(done)} with trades, {len(rows) - len(done)} without")
good = sorted((r for r in done if r["n"] >= min_n), key=lambda r: -r["e_net"])
print(f"{'strategy':22s} {'symbol':26s} {'n':>4s} {'WR':>4s} {'PF':>5s} {'netR':>6s} {'grsR':>6s} {'Lstk':>4s} "
      f"{'ret':>8s} {'DD':>6s} {'E70':>6s} {'E30':>6s} {'bank':>4s} {'bust':>4s}")
for r in good:
    print(f"{r['strategy'][:22]:22s} {r['symbol'][:26]:26s} {r['n']:4d} {r['wr']:4.0%} {r['pf']:5.2f} {r['e_net']:+6.2f} "
          f"{r['e_gross']:+6.2f} {r['lstk']:4d} {r['ret_pct']:+7.1f}% {r['dd_pct']:5.1f}% {r['e70']:+6.2f} {r['e30']:+6.2f} "
          f"{r['bank']:4d} {r['bust']:4d}")
few = [r for r in done if r["n"] < min_n]
print(f"\n{len(few)} runs with fewer than {min_n} trades:", ", ".join(f"{r['strategy']}@{r['symbol']}({r['n']}, {r['e_net']:+.2f})" for r in few))
