// Order panel: direction, lots, 1-3 take-profits (each its own trade, with your price and your lots, or the tested
// plan's), why you are taking it, and the trades you have open with their close buttons.
import { useEffect, useMemo, useState } from 'react';
import { Crosshair, Loader2, X } from 'lucide-react';
import { wickwall } from '../../services/api';
import { confirmOnLive } from '../../services/servers';
import { AMBER, GREEN, RED, dp, errText, fmt, input, money, muted } from './common';
import { Card } from './ui';
import { usePref } from './prefs';

const blank = (n) => Array.from({ length: n }, () => '');
const BLANKS = { 1: blank(1), 2: blank(2), 3: blank(3) };

export default function OrderPanel({ symbol, onLevels, onDone, confirmations = [], positions = [], live }) {
  const [side, setSide] = useState('BUY');
  // lots, the number of TPs and your lot split for each are kept across reloads (prefs.js); prices are not
  const [lots, setLots] = usePref('lots', 0.1);
  const [sl, setSl] = useState('');
  const [n, setN] = usePref('n_tps', 2);
  const [tps, setTps] = useState(() => blank(n));
  const [legLots, setLegLots] = usePref(`legLots:${n}`, BLANKS[n] || BLANKS[2]);
  const [why, setWhy] = useState({ entry_reason: '', key_confirmation: '', weak_confirmation: '' });
  const [lv, setLv] = useState(null);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState(null);
  const tpsKey = tps.join('|');
  const lotsKey = legLots.join('|');

  const changeN = (k) => { setN(k); setTps(blank(k)); };

  useEffect(() => {
    let alive = true;
    const body = { symbol, side, sl: sl === '' ? null : +sl, lots: +lots || null, n_tps: n,
      tps: tps.map((x) => (x === '' ? null : +x)), leg_lots: legLots.map((x) => (x === '' ? null : +x)) };
    const go = () => wickwall.preview(body)
      .then(({ data }) => { if (alive) { setLv(data); onLevels(data); } })
      .catch((e) => alive && setLv({ ok: false, error: errText(e) }));
    const first = setTimeout(go, 300);                    // typing a price does not fire a request per key
    const id = setInterval(go, 10000);
    return () => { alive = false; clearTimeout(first); clearInterval(id); };
    // onLevels is a setter from the parent; tps / legLots are tracked through their keys
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [symbol, side, sl, lots, n, tpsKey, lotsKey]);

  const plan = lv?.ok ? lv.plan : null;
  const d = dp(symbol);
  const bad = plan?.errors?.length ? plan.errors : null;
  const rules = lv?.discipline;
  const locked = rules && !rules.allowed;
  const needWhy = (rules?.rules?.require_reason ?? true) && !why.entry_reason.trim();

  const place = async () => {
    if (!plan || bad) return;
    const lines = plan.legs.map((x) => `${x.lots} lots to ${x.name} ${fmt(x.tp, d)}`).join(', ');
    if (!confirmOnLive(`${side} ${symbol} at market, stop ${fmt(lv.sl, d)}: ${plan.legs.length} trade(s): ${lines}`)) return;
    setBusy(true); setMsg(null);
    try {
      const { data } = await wickwall.order({ symbol, side, lots: +lots, sl: sl === '' ? null : +sl, n_tps: n,
        tps: plan.legs.map((x) => x.tp), leg_lots: plan.legs.map((x) => x.lots), ...why });
      const missed = (data.checks || []).filter((c) => c.ok === false).map((c) => c.rule);
      const warn = (data.warnings || []).length ? ` Note: ${data.warnings.join('; ')}.` : '';
      setMsg({ ok: true, text: `Placed #${(data.tickets || []).filter(Boolean).join(', #')}. ${missed.length ? `Rules missed: ${missed.join(', ')}.` : 'All checked rules met.'}${warn}` });
      setWhy({ entry_reason: '', key_confirmation: '', weak_confirmation: '' });
      onDone();
    } catch (e) { setMsg({ ok: false, text: errText(e) }); }
    setBusy(false);
  };

  return (
    <div>
      <Card title="Order" icon={Crosshair} right={live?.last ? (
        <span style={{ fontSize: 12.5 }}><span style={{ color: live.live ? GREEN : '#64748b' }}>●</span>{' '}
          <b style={{ color: RED }}>{fmt(live.last.bid, d)}</b> / <b style={{ color: GREEN }}>{fmt(live.last.ask, d)}</b></span>) : null}>
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8, marginBottom: 10 }}>
          {['BUY', 'SELL'].map((s) => (
            <button key={s} className="btn" onClick={() => setSide(s)}
                    style={{ background: side === s ? (s === 'BUY' ? GREEN : RED) : 'var(--bg-tertiary)', color: side === s ? '#fff' : 'var(--text-primary)', fontWeight: 700 }}>{s}</button>
          ))}
        </div>
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
          <label style={{ fontSize: 12 }}><span style={muted}>Total lots</span>
            <input type="number" step="0.01" min="0" value={lots} onChange={(e) => setLots(e.target.value)} style={{ ...input, width: '100%' }} /></label>
          <label style={{ fontSize: 12 }}><span style={muted}>Stop loss (blank = from the rejection)</span>
            <input type="number" step="any" value={sl} placeholder={lv?.ok ? fmt(lv.sl, d) : ''} onChange={(e) => setSl(e.target.value)} style={{ ...input, width: '100%' }} /></label>
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: 8, margin: '12px 0 6px' }}>
          <span style={{ fontSize: 12.5, fontWeight: 700 }}>Take-profits</span>
          {[1, 2, 3].map((k) => (
            <button key={k} className={`btn btn-sm ${n === k ? 'btn-primary' : 'btn-secondary'}`} style={{ minWidth: 34 }} onClick={() => changeN(k)}>{k}</button>
          ))}
          {(tps.some((x) => x !== '') || legLots.some((x) => x !== '')) && (
            <button className="btn btn-sm btn-secondary" title="Back to the tested plan" onClick={() => { setTps(blank(n)); setLegLots(undefined); }}>reset</button>
          )}
        </div>
        <div style={{ overflowX: 'auto' }}><table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12.5 }}>
          <thead><tr style={muted}><th style={{ textAlign: 'left' }}>Target</th><th style={{ textAlign: 'left' }}>Price</th><th style={{ textAlign: 'left' }}>Lots</th><th style={{ textAlign: 'right' }}>R</th><th style={{ textAlign: 'right' }}>Profit</th></tr></thead>
          <tbody>
            {Array.from({ length: n }, (_, i) => {
              const x = plan?.legs?.[i];
              return (
                <tr key={i}>
                  <td style={{ padding: '3px 0', fontWeight: 700, color: i === n - 1 ? GREEN : AMBER, whiteSpace: 'nowrap' }}>{x?.name || `TP${i + 1}`}</td>
                  <td><input type="number" step="any" value={tps[i]} placeholder={x ? fmt(x.tp, d) : ''} style={{ ...input, width: 84, minWidth: 0 }}
                             onChange={(e) => setTps(tps.map((v, j) => (j === i ? e.target.value : v)))} /></td>
                  <td><input type="number" step="0.01" min="0" value={legLots[i]} placeholder={x?.lots != null ? String(x.lots) : ''} style={{ ...input, width: 58, minWidth: 0 }}
                             onChange={(e) => setLegLots(legLots.map((v, j) => (j === i ? e.target.value : v)))} /></td>
                  <td style={{ textAlign: 'right' }}>{x?.r != null ? `${x.r}R` : '—'}</td>
                  <td style={{ textAlign: 'right' }}>{x?.money != null ? money(x.money) : '—'}</td>
                </tr>
              );
            })}
          </tbody>
        </table></div>
        {plan?.advice && <div style={{ ...muted, fontSize: 12, marginTop: 4 }}>{plan.advice} {n > 1 ? 'After the first target fills, the rest move to breakeven.' : ''}</div>}

        {lv && !lv.ok && <p style={{ color: RED, fontSize: 13 }}>{lv.error}</p>}
        {lv?.ok && (
          <div style={{ marginTop: 10, fontSize: 13.5, lineHeight: 1.65 }}>
            <div style={{ display: 'grid', gridTemplateColumns: 'auto 1fr', columnGap: 12 }}>
              <span style={muted}>Entry {lv.live_price ? '(live)' : '(last close)'}</span><b>{fmt(lv.entry, d)}</b>
              <span style={muted}>Stop loss</span><b style={{ color: RED }}>{fmt(lv.sl, d)} <span style={muted}>({fmt(lv.risk_price, d)} · {fmt(lv.risk_price / lv.atr15, 2)} ATR)</span></b>
              <span style={muted}>Risk</span><b>{lv.risk_money != null ? money(lv.risk_money) : lv.risk_money_per_lot != null ? `${money(lv.risk_money_per_lot)} per lot` : '—'}{plan?.total != null ? <span style={muted}> on {plan.total} lots</span> : null}</b>
              <span style={muted}>Zone</span><span>{lv.zone ? `${lv.zone.method_label} ${fmt(lv.zone.bottom, d)}–${fmt(lv.zone.top, d)}` : <span style={{ color: AMBER }}>not at a {side} zone</span>}</span>
            </div>
            {[...(lv.notes || []), ...(plan?.note ? [plan.note] : [])].map((t, i) => <div key={i} style={{ color: AMBER, fontSize: 12.5 }}>• {t}</div>)}
            {bad && bad.map((t, i) => <div key={i} style={{ color: RED, fontSize: 12.5 }}>• {t}</div>)}
          </div>
        )}

        <details style={{ marginTop: 10 }} open>
          <summary style={{ cursor: 'pointer', fontSize: 12.5, fontWeight: 700 }}>Why this trade?{needWhy ? <span style={{ color: AMBER }}> (required)</span> : null} <span style={muted}>(goes in the journal and the daily debrief)</span></summary>
          <textarea rows={2} value={why.entry_reason} onChange={(e) => setWhy({ ...why, entry_reason: e.target.value })}
                    placeholder="e.g. third rejection of the 4H zone, sellers absorbed on the order flow, dollar falling"
                    style={{ ...input, width: '100%', marginTop: 6, resize: 'vertical' }} />
          <datalist id="ww-confs">{confirmations.map((c) => <option key={c} value={c} />)}</datalist>
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 6, marginTop: 6 }}>
            <label style={{ fontSize: 12 }}><span style={muted}>Most important confirmation</span>
              <input list="ww-confs" value={why.key_confirmation} onChange={(e) => setWhy({ ...why, key_confirmation: e.target.value })} style={{ ...input, width: '100%' }} /></label>
            <label style={{ fontSize: 12 }}><span style={muted}>Least important / unsure</span>
              <input list="ww-confs" value={why.weak_confirmation} onChange={(e) => setWhy({ ...why, weak_confirmation: e.target.value })} style={{ ...input, width: '100%' }} /></label>
          </div>
        </details>

        {locked && (
          <div style={{ marginTop: 10, background: 'rgba(239,68,68,0.12)', border: `1px solid ${RED}`, borderRadius: 8, padding: '8px 10px', fontSize: 13 }}>
            <b style={{ color: RED }}>Your rules say no trade now.</b>
            {rules.why.map((w, i) => <div key={i}>• {w}</div>)}
          </div>
        )}
        <button className="btn btn-primary" style={{ width: '100%', marginTop: 12, fontWeight: 700 }}
                disabled={busy || !plan || !!bad || !(+lots > 0) || locked || needWhy} onClick={place}
                title={locked ? 'Your rules say no trade now' : needWhy ? 'Write why you are taking it first' : ''}>
          {busy ? <Loader2 className="spin" size={14} /> : locked ? 'Locked by your rules' : needWhy ? 'Write your reason first'
            : `${side} ${plan?.total ?? lots} ${symbol} (${n} ${n === 1 ? 'trade' : 'trades'})`}
        </button>
        {msg && <p style={{ fontSize: 13, color: msg.ok ? GREEN : RED, marginTop: 8 }}>{msg.text}</p>}
      </Card>
      <OpenTrades rows={positions} onDone={onDone} />
    </div>
  );
}

// The open trades, always in view, with their close buttons (the Positions tab has SL/TP editing too).
export function OpenTrades({ rows, onDone }) {
  const [busy, setBusy] = useState(null);
  const groups = useMemo(() => {
    const m = new Map();
    for (const p of rows || []) {
      const k = p.journal?.group_id || `t${p.ticket}`;
      if (!m.has(k)) m.set(k, []);
      m.get(k).push(p);
    }
    return [...m.values()];
  }, [rows]);
  const act = async (key, fn, label) => {
    if (!confirmOnLive(label)) return;
    setBusy(key);
    try { await fn(); } catch (e) { window.alert(errText(e)); }
    setBusy(null);
    onDone();
  };
  const closeAll = (ps) => Promise.all(ps.map((p) => wickwall.close({ ticket: p.ticket })));
  return (
    <Card title={`Open trades${rows?.length ? ` (${rows.length})` : ''}`} icon={X}>
      {!rows?.length ? <p style={{ ...muted, fontSize: 13, margin: 0 }}>None open.</p> : groups.map((ps) => {
        const pl = ps.reduce((a, p) => a + (p.profit || 0), 0);
        const d = dp(ps[0].symbol);
        return (
          <div key={ps[0].ticket} style={{ borderTop: '1px solid var(--border)', padding: '6px 0' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: 13 }}>
              <span><b style={{ color: ps[0].side === 'BUY' ? GREEN : RED }}>{ps[0].side}</b> {ps[0].symbol} <span style={muted}>@ {fmt(ps[0].entry, d)}</span></span>
              <b style={{ color: pl >= 0 ? GREEN : RED }}>{money(pl)}</b>
            </div>
            {ps.map((p) => (
              <div key={p.ticket} style={{ display: 'flex', gap: 6, alignItems: 'center', fontSize: 12.5, marginTop: 4 }}>
                <span style={{ flex: 1 }}>{p.journal?.leg === 'tp1' ? 'TP1' : p.journal?.leg === 'tp2' ? 'TP2' : p.journal?.leg === 'runner' ? 'runner' : '#' + p.ticket}
                  {' '}{p.lots} · SL {fmt(p.sl, d)}{p.tp ? ` · TP ${fmt(p.tp, d)}` : ''}{p.journal?.tp1_done ? ' · BE ✓' : ''}</span>
                <button className="btn btn-sm btn-secondary" disabled={busy === p.ticket} title="Stop to breakeven"
                        onClick={() => act(p.ticket, () => wickwall.modify({ ticket: p.ticket, sl: p.entry }), `Stop to breakeven on #${p.ticket}`)}>BE</button>
                <button className="btn btn-sm btn-secondary" disabled={busy === p.ticket} title="Close half"
                        onClick={() => act(p.ticket, () => wickwall.close({ ticket: p.ticket, fraction: 0.5 }), `Close half of #${p.ticket}`)}>½</button>
                <button className="btn btn-sm" style={{ background: RED, color: '#fff' }} disabled={busy === p.ticket}
                        onClick={() => act(p.ticket, () => wickwall.close({ ticket: p.ticket }), `Close #${p.ticket} (${p.lots} lots)`)}>
                  {busy === p.ticket ? <Loader2 size={12} className="spin" /> : 'Close'}</button>
              </div>
            ))}
            {ps.length > 1 && (
              <button className="btn btn-sm" style={{ background: 'transparent', color: RED, border: `1px solid ${RED}`, marginTop: 6, width: '100%' }} disabled={busy === 'all'}
                      onClick={() => act('all', () => closeAll(ps), `Close all ${ps.length} trades of this ${ps[0].side} ${ps[0].symbol}`)}>Close all {ps.length}</button>
            )}
          </div>
        );
      })}
    </Card>
  );
}
