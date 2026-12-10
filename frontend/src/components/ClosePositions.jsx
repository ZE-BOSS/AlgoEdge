/**
 * Close buttons for the news MT5 account (News Trading and Scalping Bot pages).
 *
 * One click closes on the server in a single trip to the news terminal, most profitable first. The bots treat these
 * closes like closes by hand on MT5: News Trading removes the release's pending orders and never re-arms it; the
 * Scalping Bot lays that side again (or pauses, if set to).
 */
import { useState } from 'react';
import { XCircle, Loader2 } from 'lucide-react';

const input = { padding: '5px 8px', background: 'var(--bg-tertiary)', border: '1px solid var(--border)', borderRadius: 6, color: 'var(--text-primary)', fontSize: 13 };
const BUTTONS = [
  ['all', 'Close all', 'btn-danger'], ['profit', 'Close profitable', 'btn-primary'], ['loss', 'Close losing', 'btn-secondary'],
  ['buy', 'Close buys', 'btn-secondary'], ['sell', 'Close sells', 'btn-secondary'],
];

export default function ClosePositions({ scopes, call, onDone, counts }) {
  const [scope, setScope] = useState(scopes[0][0]);
  const [cancel, setCancel] = useState(false);
  const [busy, setBusy] = useState(null);
  const [msg, setMsg] = useState('');
  const go = async (which) => {
    setBusy(which); setMsg('');
    try {
      const r = (await call({ scope, which, cancel_orders: cancel })).data;
      const pnl = r.pnl != null ? ` (${r.pnl >= 0 ? '+' : ''}${Number(r.pnl).toFixed(2)})` : '';
      setMsg(r.error ? r.error : `${r.closed}/${r.matched ?? r.closed} closed${pnl}${r.orders_removed ? `, ${r.orders_removed} orders removed` : ''}`
        + `${r.seconds != null ? ` in ${r.seconds}s` : ''}${r.failed?.length ? ` · ${r.failed.length} failed: ${r.failed[0].error}` : ''}`);
      onDone?.();
    } catch (e) { setMsg(e?.response?.data?.detail || e.message); }
    setBusy(null);
  };
  return (
    <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
      <select value={scope} style={input} onChange={(e) => setScope(e.target.value)} title="which positions the buttons act on">
        {scopes.map(([k, label]) => <option key={k} value={k}>{label}</option>)}
      </select>
      {BUTTONS.map(([w, label, cls]) => (
        <button key={w} className={`btn btn-sm ${cls}`} disabled={!!busy} onClick={() => go(w)}
                title={counts?.[w] != null ? `${counts[w]} position(s)` : undefined}>
          {busy === w ? <Loader2 size={14} className="spin" /> : <XCircle size={14} />} {label}{counts?.[w] != null ? ` (${counts[w]})` : ''}
        </button>
      ))}
      <label style={{ fontSize: 12.5, display: 'flex', gap: 4, alignItems: 'center', color: 'var(--text-secondary)' }}>
        <input type="checkbox" checked={cancel} onChange={(e) => setCancel(e.target.checked)} /> also remove pending orders
      </label>
      {msg && <span style={{ fontSize: 13, color: 'var(--text-secondary)' }}>{msg}</span>}
    </div>
  );
}
