// Which volatility indices alert you with SMC ZONES taps and 5m confirmations: kept as the page setting "smcAlerts"
// (the server's engine reads the same value); until you change it, all of them.
import { usePref } from './prefs';

export default function useSmcAlerts(strategy) {
  const all = (strategy?.instruments || []).map((i) => i.symbol);
  const [list, setList] = usePref('smcAlerts', null);
  const on = list ?? all;
  const toggle = (sym) => setList(on.includes(sym) ? on.filter((x) => x !== sym) : [...on, sym]);
  return [on, toggle];
}
