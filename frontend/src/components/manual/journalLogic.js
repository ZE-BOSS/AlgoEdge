// One row per order: the 1-3 trades of a page order together.
export function groupOrders(trades) {
  const m = new Map();
  for (const t of trades || []) {
    const k = t.group_id || `row:${t.id}`;
    if (!m.has(k)) m.set(k, []);
    m.get(k).push(t);
  }
  const rank = { tp1: 0, tp2: 1, runner: 2 };
  return [...m.values()].map((legs) => {
    legs.sort((a, b) => (rank[a.leg] ?? 1) - (rank[b.leg] ?? 1));
    const f = legs[0];
    const done = legs.every((x) => x.status === 'CLOSED');
    const lots = legs.reduce((a, x) => a + (x.lots || 0), 0);
    const r = done && lots > 0 && legs.every((x) => x.r != null) ? Math.round(legs.reduce((a, x) => a + x.lots * x.r, 0) / lots * 100) / 100 : null;
    const pick = (k) => legs.map((x) => x[k]).find(Boolean) || '';
    return {
      key: f.group_id || f.id, id: f.id, legs, symbol: f.symbol, side: f.side, source: f.source, open_time: f.open_time,
      done, r, pnl: done ? legs.reduce((a, x) => a + (x.pnl || 0), 0) : null, grade: f.grade, rules_followed: f.rules_followed,
      n_tps: f.n_tps || legs.length, confirmations: f.confirmations || [], checks: f.checks || [],
      outcome: legs.map((x) => (x.status === 'OPEN' ? 'open' : x.outcome || '?')).join(' + '),
      entry_reason: pick('entry_reason'), exit_reason: pick('exit_reason'), loss_reason: pick('loss_reason'),
      key_confirmation: pick('key_confirmation'), weak_confirmation: pick('weak_confirmation'), notes: pick('notes'),
      needs_reason: legs.some((x) => x.needs_reason), needs_loss: done && r != null && r < 0 && !pick('loss_reason'),
    };
  });
}
