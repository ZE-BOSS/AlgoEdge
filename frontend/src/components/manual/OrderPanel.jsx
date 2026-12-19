// Trade ticket: SELL / BUY tiles with the live prices, lots (kept for each market), 1-3 take-profits (each its own
// trade, at your price and lots or the tested plan's), the stop, one line on why, and one big button. The trades you
// have open sit underneath with their close buttons.
import { useEffect, useMemo, useState } from 'react';
import { ChevronDown, ChevronUp, Loader2, Minus, Plus, X } from 'lucide-react';
import { wickwall } from '../../services/api';
import { confirmOnLive } from '../../services/servers';
import { AMBER, EXITS, GREEN, RED, dp, errText, fmt, input, money, muted } from './common';
import { Card } from './ui';
import { getPref, usePref } from './prefs';

const blank = (n) => Array.from({ length: n }, () => '');
const BLANKS = { 1: blank(1), 2: blank(2), 3: blank(3) };
const LABEL = { XAUUSD: 'Gold', 'US Tech 100': 'US Tech' };
const roundTo = (v, step) => Math.round(Math.round(v / step) * step * 1e8) / 1e8;

function SideTile({ s, active, price, digits, onClick }) {
  const c = s === 'BUY' ? GREEN : RED;
  return (
    <button onClick={onClick} className="btn" aria-pressed={active}
            style={{ flex: 1, display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 2, padding: '8px 6px', borderRadius: 10,
                     background: active ? c : 'var(--bg-tertiary)', color: active ? '#fff' : c, border: `2px solid ${active ? c : 'var(--border)'}` }}>
      <span style={{ fontSize: 12, fontWeight: 800, letterSpacing: 1 }}>{s}</span>
      <span style={{ fontSize: 19, fontWeight: 800, fontVariantNumeric: 'tabular-nums' }}>{price != null ? fmt(price, digits) : '—'}</span>
    </button>
  );
}

export default function OrderPanel({ symbol, onLevels, onDone, confirmations = [], checklist, positions = [], live }) {
  const [side, setSide] = useState('BUY');
  // kept for each market (prefs.js): lots, how many TPs, your lots for each TP. Prices are per trade, not kept.
  const [lots, setLots] = usePref(`lots:${symbol}`, getPref('lots') ?? 0.1);
  const [n, setN] = usePref(`n_tps:${symbol}`, getPref('n_tps') ?? 2);
  const [legLots, setLegLots] = usePref(`legLots:${symbol}:${n}`, BLANKS[n] || BLANKS[2]);
  const [exitMode, setExitMode] = usePref(`exit:${symbol}`, 'plan');   // plan | smart | zone (TradeTicket.jsx)
  const [sl, setSl] = useState('');
  const [tps, setTps] = useState(() => blank(n));
  const [why, setWhy] = useState({ entry_reason: '', key_confirmation: '', weak_confirmation: '' });
  const [more, setMore] = useState(false);
  const [showList, setShowList] = useState(false);
  const [lv, setLv] = useState(null);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState(null);
  const tpsKey = tps.join('|');
  const lotsKey = legLots.join('|');

  // Smart and One TP are one trade to one target; 2-3 take-profits are the Plan exit
  const changeN = (k) => { setN(k); setTps(blank(k)); if (k > 1 && exitMode !== 'plan') setExitMode('plan'); };
  const pickExit = (m) => { setExitMode(m); if (m !== 'plan' && n !== 1) { setN(1); setTps(blank(1)); } };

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
  const step = lv?.lot_step || 0.01;
  const vmin = lv?.lot_min || 0.01;
  const bump = (k) => setLots((cur) => Math.max(vmin, roundTo((+cur || 0) + k * step, step)));
  const bid = live?.last?.bid ?? null;
  const ask = live?.last?.ask ?? null;
  const sc = side === 'BUY' ? GREEN : RED;

  const place = async () => {
    if (!plan || bad) return;
    const lines = plan.legs.map((x) => `${x.lots} lots to ${x.name} ${fmt(x.tp, d)}`).join(', ');
    if (!confirmOnLive(`${side} ${symbol} at market, stop ${fmt(lv.sl, d)}: ${plan.legs.length} trade(s): ${lines}`)) return;
    setBusy(true); setMsg(null);
    try {
      const { data } = await wickwall.order({ symbol, side, lots: +lots, sl: sl === '' ? null : +sl, n_tps: n, exit_mode: exitMode,
        tps: plan.legs.map((x) => x.tp), leg_lots: plan.legs.map((x) => x.lots), ...why });
      const missed = (data.checks || []).filter((c) => c.ok === false).map((c) => c.rule);
      const warn = (data.warnings || []).length ? ` Note: ${data.warnings.join('; ')}.` : '';
      setMsg({ ok: true, text: `Placed #${(data.tickets || []).filter(Boolean).join(', #')}. ${missed.length ? `Rules missed: ${missed.join(', ')}.` : 'All checked rules met.'}${warn}` });
      setWhy({ entry_reason: '', key_confirmation: '', weak_confirmation: '' });
      setSl(''); setTps(blank(n));
      onDone();
    } catch (e) { setMsg({ ok: false, text: errText(e) }); }
    setBusy(false);
  };

  const lab = (t) => <span style={{ ...muted, fontSize: 11.5, fontWeight: 700, letterSpacing: 0.4, textTransform: 'uppercase' }}>{t}</span>;
  return (
    <div>
      <Card title={`Trade ${LABEL[symbol] || symbol}`} right={live ? (
        <span style={{ fontSize: 12, color: live.live ? GREEN : '#64748b' }}>● {live.live ? 'live' : 'not live'}{bid != null && ask != null ? <span style={muted}> · spread {fmt(ask - bid, d)}</span> : null}</span>) : null}
            style={{ borderTop: `3px solid ${sc}` }}>
        <div style={{ display: 'flex', gap: 8, marginBottom: 12 }}>
          <SideTile s="SELL" active={side === 'SELL'} price={bid} digits={d} onClick={() => setSide('SELL')} />
          <SideTile s="BUY" active={side === 'BUY'} price={ask} digits={d} onClick={() => setSide('BUY')} />
        </div>

        <div style={{ display: 'grid', gridTemplateColumns: '1fr auto', gap: 10, alignItems: 'end' }}>
          <div>
            {lab(`Lots · kept for ${LABEL[symbol] || symbol}`)}
            <div style={{ display: 'flex', gap: 4, marginTop: 3 }}>
              <button className="btn btn-sm btn-secondary" aria-label="Fewer lots" onClick={() => bump(-1)} style={{ padding: '0 10px' }}><Minus size={14} /></button>
              <input type="number" step={step} min="0" value={lots} onChange={(e) => setLots(e.target.value)}
                     style={{ ...input, width: '100%', minWidth: 0, textAlign: 'center', fontSize: 16, fontWeight: 700 }} />
              <button className="btn btn-sm btn-secondary" aria-label="More lots" onClick={() => bump(1)} style={{ padding: '0 10px' }}><Plus size={14} /></button>
            </div>
          </div>
          <div>
            {lab('Take-profits')}
            <div style={{ display: 'flex', gap: 4, marginTop: 3 }}>
              {[1, 2, 3].map((k) => (
                <button key={k} className={`btn btn-sm ${n === k ? 'btn-primary' : 'btn-secondary'}`} style={{ minWidth: 36, height: 36 }} onClick={() => changeN(k)}>{k}</button>
              ))}
            </div>
          </div>
        </div>

        <div style={{ marginTop: 10 }}>
          {lab('Exit')}
          <div style={{ display: 'flex', gap: 4, marginTop: 3, flexWrap: 'wrap' }}>
            {EXITS.map((x) => (
              <button key={x.key} title={x.text} className={`btn btn-sm ${exitMode === x.key ? 'btn-primary' : 'btn-secondary'}`} onClick={() => pickExit(x.key)}>{x.name}</button>
            ))}
          </div>
          <div style={{ ...muted, fontSize: 11.5, marginTop: 3 }}>{EXITS.find((x) => x.key === exitMode)?.text}</div>
        </div>

        <div style={{ marginTop: 10 }}>
          {lab('Stop loss')}
          <input type="number" step="any" value={sl} placeholder={lv?.ok ? `${fmt(lv.sl, d)} (from the rejection)` : ''} onChange={(e) => setSl(e.target.value)}
                 style={{ ...input, width: '100%', marginTop: 3 }} />
        </div>

        <div style={{ overflowX: 'auto', marginTop: 8 }}><table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12.5 }}>
          <thead><tr style={muted}><th style={{ textAlign: 'left' }}>Target</th><th style={{ textAlign: 'left' }}>Price</th><th style={{ textAlign: 'left' }}>Lots</th><th style={{ textAlign: 'right' }}>Gets</th></tr></thead>
          <tbody>
            {Array.from({ length: n }, (_, i) => {
              const x = plan?.legs?.[i];
              return (
                <tr key={i}>
                  <td style={{ padding: '3px 0', fontWeight: 700, color: i === n - 1 ? GREEN : AMBER, whiteSpace: 'nowrap' }}>{x?.name || `TP${i + 1}`}</td>
                  <td><input type="number" step="any" value={tps[i]} placeholder={x ? fmt(x.tp, d) : ''} style={{ ...input, width: '100%', minWidth: 72 }}
                             onChange={(e) => setTps(tps.map((v, j) => (j === i ? e.target.value : v)))} /></td>
                  <td><input type="number" step="0.01" min="0" value={legLots[i]} placeholder={x?.lots != null ? String(x.lots) : ''} style={{ ...input, width: 62, minWidth: 0 }}
                             onChange={(e) => setLegLots(legLots.map((v, j) => (j === i ? e.target.value : v)))} /></td>
                  <td style={{ textAlign: 'right', whiteSpace: 'nowrap', lineHeight: 1.2 }}>{x?.r != null ? <b>{x.r}R</b> : '—'}
                    {x?.money != null ? <div style={{ ...muted, fontSize: 11 }}>{money(x.money)}</div> : null}</td>
                </tr>
              );
            })}
          </tbody>
        </table></div>
        {(tps.some((x) => x !== '') || legLots.some((x) => x !== '')) && (
          <button className="btn btn-sm btn-secondary" style={{ marginTop: 4 }} onClick={() => { setTps(blank(n)); setLegLots(undefined); }}>Back to the tested plan</button>
        )}

        {lv && !lv.ok && <p style={{ color: RED, fontSize: 13 }}>{lv.error}</p>}
        {lv?.ok && (
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: '4px 12px', marginTop: 8, fontSize: 12.5 }}>
            <span><span style={muted}>Entry </span><b>{fmt(lv.entry, d)}</b></span>
            <span><span style={muted}>Stop </span><b style={{ color: RED }}>{fmt(lv.sl, d)}</b><span style={muted}> ({fmt(lv.risk_price / lv.atr15, 2)} ATR)</span></span>
            <span><span style={muted}>Risk </span><b>{lv.risk_money != null ? money(lv.risk_money) : '—'}</b></span>
            <span style={{ color: lv.zone ? undefined : AMBER }}>{lv.zone ? `${lv.zone.method_label} ${fmt(lv.zone.bottom, d)}–${fmt(lv.zone.top, d)}` : `not at a ${side} zone`}</span>
          </div>
        )}
        {[...(lv?.notes || []), ...(plan?.note ? [plan.note] : [])].map((t, i) => <div key={i} style={{ color: AMBER, fontSize: 12 }}>• {t}</div>)}
        {bad && bad.map((t, i) => <div key={i} style={{ color: RED, fontSize: 12 }}>• {t}</div>)}

        <div style={{ marginTop: 10 }}>
          {lab(`Why this trade?${needWhy ? ' (required)' : ''}`)}
          <input value={why.entry_reason} onChange={(e) => setWhy({ ...why, entry_reason: e.target.value })} maxLength={400}
                 placeholder="one line: zone, rejection, flow…" style={{ ...input, width: '100%', marginTop: 3, borderColor: needWhy ? AMBER : undefined }} />
          <div style={{ display: 'flex', gap: 10, marginTop: 4, fontSize: 12 }}>
            <button className="btn btn-sm btn-secondary" style={{ padding: '2px 8px' }} onClick={() => setMore(!more)}>{more ? <ChevronUp size={12} /> : <ChevronDown size={12} />} confirmations</button>
            {checklist?.length ? <button className="btn btn-sm btn-secondary" style={{ padding: '2px 8px' }} onClick={() => setShowList(!showList)}>{showList ? <ChevronUp size={12} /> : <ChevronDown size={12} />} entry checklist</button> : null}
          </div>
          {more && (
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 6, marginTop: 6 }}>
              <datalist id="ww-confs">{confirmations.map((c) => <option key={c} value={c} />)}</datalist>
              <label style={{ fontSize: 12 }}><span style={muted}>Most important</span>
                <input list="ww-confs" value={why.key_confirmation} onChange={(e) => setWhy({ ...why, key_confirmation: e.target.value })} style={{ ...input, width: '100%' }} /></label>
              <label style={{ fontSize: 12 }}><span style={muted}>Least important / unsure</span>
                <input list="ww-confs" value={why.weak_confirmation} onChange={(e) => setWhy({ ...why, weak_confirmation: e.target.value })} style={{ ...input, width: '100%' }} /></label>
            </div>
          )}
          {showList && (
            <ol style={{ margin: '6px 0 0 18px', padding: 0, fontSize: 12.5, fontWeight: 700, lineHeight: 1.45 }}>{checklist.map((c, i) => <li key={i}>{c}</li>)}</ol>
          )}
        </div>

        {locked && (
          <div style={{ marginTop: 10, background: 'rgba(239,68,68,0.12)', border: `1px solid ${RED}`, borderRadius: 8, padding: '8px 10px', fontSize: 13 }}>
            <b style={{ color: RED }}>Your rules say no trade now.</b>
            {rules.why.map((w, i) => <div key={i}>• {w}</div>)}
          </div>
        )}
        <button className="btn" style={{ width: '100%', marginTop: 12, fontWeight: 800, fontSize: 15, padding: '12px 8px', borderRadius: 10,
                                          background: locked || needWhy ? 'var(--bg-tertiary)' : sc, color: locked || needWhy ? 'var(--text-secondary)' : '#fff' }}
                disabled={busy || !plan || !!bad || !(+lots > 0) || locked || needWhy} onClick={place}
                title={locked ? 'Your rules say no trade now' : needWhy ? 'Write why you are taking it first' : ''}>
          {busy ? <Loader2 className="spin" size={16} /> : locked ? 'Locked by your rules' : needWhy ? 'Write your reason to trade'
            : `${side} ${plan?.total ?? lots} ${LABEL[symbol] || symbol}${n > 1 ? ` · ${n} TPs` : ''}`}
        </button>
        {plan?.advice && <div style={{ ...muted, fontSize: 11.5, marginTop: 6 }}>{plan.advice}</div>}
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
