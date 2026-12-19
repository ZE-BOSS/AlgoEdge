// Which volatility indices alert you with VOL PLAYBOOK setups: kept as the page setting "pbAlerts" (the server's
// engine reads the same value); until you change it, the indices whose setup passed the test.
import { usePref } from './prefs';

export default function usePlaybookAlerts(strategy) {
  const tested = (strategy?.instruments || []).filter((i) => i.grade === 2).map((i) => i.symbol);
  const [list, setList] = usePref('pbAlerts', null);          // null: the tested indices (what the engine uses too)
  const on = list ?? tested;
  const toggle = (sym) => setList(on.includes(sym) ? on.filter((x) => x !== sym) : [...on, sym]);
  return [on, toggle];
}
