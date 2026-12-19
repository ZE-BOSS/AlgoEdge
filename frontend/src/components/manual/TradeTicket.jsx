// Tap-to-trade: an alerted setup, taken with one tap at your own lots (backend/wickwall/tickets.py). Opens from the
// bell's "Trade" button, or from a phone / desktop notification (/manual-trading?ticket=...). The order goes through
// the same checks as the order panel: today's rules, the stop from the setup, targets from the zone map, the journal.
import { useEffect, useState } from 'react';
import { Loader2, X } from 'lucide-react';
import { wickwall } from '../../services/api';
import { getPref } from './prefs';
import { AMBER, EXITS, GREEN, RED, dp, errText, fmt, input, muted } from './common';

const LABEL = { XAUUSD: 'Gold', 'US Tech 100': 'US Tech 100' };


export default function TradeTicket({ token, onClose }) {
  const [t, setT] = useState(null);
  const [err, setErr] = useState(null);
  const [lots, setLots] = useState('');
  const [mode, setMode] = useState(null);
  const [n, setN] = useState(null);
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState(null);

  useEffect(() => {
    let alive = true;
    const load = () => wickwall.ticket(token).then(({ data }) => {
      if (!alive) return;
      setT(data);
      setMode((m) => m || data.default_exit);
      setN((k) => k ?? (data.default_tps || 1));
      setLots((l) => (l !== '' ? l : String(Math.max(+(getPref(`lots:${data.symbol}`) ?? (data.lot_min > 0.01 ? data.lot_min : getPref('lots')) ?? 0.1), data.lot_min || 0))));
    }).catch((e) => alive && setErr(errText(e)));
    load();
    const id = setInterval(load, 5000);           // the live price and whether it is still fresh
    return () => { alive = false; clearInterval(id); };
  }, [token]);

  const fire = async () => {
    setBusy(true); setErr(null);
    try {
      const { data } = await wickwall.fireTicket(token, { lots: +lots, n_tps: mode === 'plan' ? Math.max(n || 2, 2) : 1, exit_mode: mode });
      setDone(data);
    } catch (e) { setErr(errText(e)); }
    setBusy(false);
  };
  const skip = async () => { try { await wickwall.skipTicket(token); } catch { /* already gone */ } onClose(); };

  const d = t ? dp(t.symbol, t.entry) : 2;
  const col = t?.side === 'BUY' ? GREEN : RED;
  const lab = t ? (LABEL[t.symbol] || t.symbol) : '';
  const live = t && t.status === 'open' && t.fresh !== false;
  const pb = t?.default_exit === 'playbook';                   // a VOL PLAYBOOK setup: its own stop, target and exits
  return (
    <div role="dialog" aria-label="Trade this setup" style={{ position: 'fixed', inset: 0, background: 'rgba(0,0,0,0.55)', zIndex: 80, display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 12 }}
         onPointerDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div style={{ background: 'var(--bg-secondary, #111827)', border: '1px solid var(--border)', borderRadius: 12, width: 'min(420px, 100%)', padding: 16 }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
          <b style={{ fontSize: 16 }}>{t ? <>Trade this setup: <span style={{ color: col }}>{lab} {t.side}</span></> : 'Trade this setup'}</b>
          <button className="btn btn-sm btn-secondary" aria-label="Close" onClick={onClose}><X size={14} /></button>
        </div>
        {!t && !err && <p style={muted}><Loader2 size={14} className="spin" /> Loading…</p>}
        {t && (
          <>
            <div style={{ fontSize: 13, marginTop: 8, lineHeight: 1.6 }}>
              {pb ? 'VOL PLAYBOOK. ' : t.grade ? `WICKWALL ${t.grade}. ` : ''}Signal at {fmt(t.entry, d)}, stop {fmt(t.sl, d)}{t.tp2 ? `, ${pb ? 'target' : 'next zone'} ${fmt(t.tp2, d)}` : ''}.<br />
              Price now {t.price != null ? fmt(t.price, d) : '—'}{t.status === 'open' ? ` · ${Math.floor(t.seconds_left / 60)} min left` : ''}
            </div>
            {!live && !done && <div style={{ color: AMBER, fontSize: 13, marginTop: 8 }}>Can't take it now: {t.why || `already ${t.status}`}</div>}
            {live && !done && (
              <>
                <div style={{ marginTop: 12, display: 'flex', gap: 8, alignItems: 'center' }}>
                  <span style={{ ...muted, fontSize: 12.5, width: 44 }}>Lots</span>
                  <input type="number" step="0.01" min={t.lot_min || 0} value={lots} onChange={(e) => setLots(e.target.value)} style={{ ...input, width: 110 }} autoFocus />
                  {t.lot_min > 0.01 && <span style={{ ...muted, fontSize: 12 }}>minimum {t.lot_min}</span>}
                </div>
                {pb && <div style={{ ...muted, fontSize: 12, marginTop: 10 }}>Exit: the setup's stop and target; breakeven at +1R and the time exit (a day or a week) as the index's setup was tested.</div>}
                {!pb && <div style={{ marginTop: 10 }}>
                  <span style={{ ...muted, fontSize: 12.5 }}>Exit</span>
                  <div style={{ display: 'flex', gap: 6, marginTop: 4 }}>
                    {EXITS.map((x) => (
                      <button key={x.key} className={`btn btn-sm ${mode === x.key ? 'btn-primary' : 'btn-secondary'}`} onClick={() => setMode(x.key)}>
                        {x.name}{t.default_exit === x.key ? ' ★' : ''}</button>
                    ))}
                  </div>
                  <div style={{ ...muted, fontSize: 12, marginTop: 4 }}>{EXITS.find((x) => x.key === mode)?.text} {t.default_exit === mode ? '(★ tested best on this market)' : ''}</div>
                  {mode === 'plan' && (
                    <div style={{ display: 'flex', gap: 4, marginTop: 6, alignItems: 'center' }}>
                      <span style={{ ...muted, fontSize: 12 }}>Take-profits</span>
                      {[2, 3].map((k) => <button key={k} className={`btn btn-sm ${Math.max(n || 2, 2) === k ? 'btn-primary' : 'btn-secondary'}`} onClick={() => setN(k)}>{k}</button>)}
                    </div>
                  )}
                </div>}
                <button className="btn btn-primary" style={{ width: '100%', marginTop: 14, height: 44, background: col, borderColor: col, fontWeight: 700 }}
                        disabled={busy || !(+lots > 0) || +lots < (t.lot_min || 0)} onClick={fire}>
                  {busy ? <Loader2 size={16} className="spin" /> : `${t.side} ${+lots || ''} ${lab} now`}</button>
                <button className="btn btn-sm btn-secondary" style={{ width: '100%', marginTop: 6 }} onClick={skip}>Skip this setup</button>
              </>
            )}
            {done && (
              <div style={{ color: GREEN, fontSize: 13.5, marginTop: 10 }}>
                Placed: {(done.tickets || []).filter(Boolean).map((x) => `#${x}`).join(', ')} · exit {done.exit_mode === 'playbook' ? "the setup's stop and target" : EXITS.find((x) => x.key === done.exit_mode)?.name || done.exit_mode}.
                {(done.warnings || []).length > 0 && <div style={{ color: AMBER }}>{done.warnings.join('; ')}</div>}
              </div>
            )}
          </>
        )}
        {err && <div style={{ color: RED, fontSize: 13, marginTop: 8 }}>{err}</div>}
      </div>
    </div>
  );
}
