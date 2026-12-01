"""scripts/sym_spec.py "Sym A" "Sym B" ... - MT5 contract spec of each symbol (point, tick value, lots, spread)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import backend  # noqa: F401,E402  (installs the MT5 bridge on Linux)
import MetaTrader5 as mt5  # noqa: E402

mt5.initialize()
for s in sys.argv[1:]:
    mt5.symbol_select(s, True)
    i = mt5.symbol_info(s)
    if i is None:
        print(s, "not found")
        continue
    print(f"{s}: point {i.point} digits {i.digits} tick_size {i.trade_tick_size} tick_value {i.trade_tick_value} "
          f"contract {i.trade_contract_size} vol_min {i.volume_min} vol_max {i.volume_max} vol_step {i.volume_step} "
          f"spread {i.spread} stops_level {i.trade_stops_level} swap {i.swap_long}/{i.swap_short} bid {i.bid}")
