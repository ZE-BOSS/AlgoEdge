/**
 * Manual Trading — trade a strategy by hand with the platform doing the arithmetic.
 *
 * Pick a strategy (WICKWALL v2 on gold / US Tech; VOL PLAYBOOK v2 on the Deriv volatility indices, 4H), and its entry
 * confirmations stand in bold at the top. The chart shows the
 * zones the algorithm mapped (red = sell zones, green = buy zones) and yours (blue). Every zone can be accepted,
 * rejected, moved or resized, and discussed with Claude. The order panel takes only the direction and the lots: the
 * stop comes from the rejection and the targets from the zone map, both of which you can override. Positions can be
 * closed whole or in part and their SL/TP moved from here. The journal records every gold / US Tech trade on the
 * account — including the ones opened by hand in MT5 — with a rule check at entry and exit, and asks why you exited
 * when you closed by hand.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { keepPreviousData, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Crosshair, ShieldCheck, Layers, BookOpen, Zap, Sunrise, MessageSquare, Check, X, Pencil, Trash2, Plus, Send,
  Loader2, ChevronDown, ChevronUp, Bell, BellOff, RefreshCw, Square, Copy, Activity, Search, NotebookPen, Settings2,
} from 'lucide-react';
import { wickwall } from '../services/api';
import { qk, confirmOnLive } from '../services/servers';
import OrderFlowPanel from '../components/manual/OrderFlowPanel';
import ZoneChart from '../components/manual/ZoneChart';
import OrderPanel, { OpenTrades } from '../components/manual/OrderPanel';
import Journal from '../components/manual/Journal';
import Debrief from '../components/manual/Debrief';
import RulesPanel, { RulesChip } from '../components/manual/RulesPanel';
import NotificationBell from '../components/manual/NotificationBell';
import TradeTicket from '../components/manual/TradeTicket';
import PlaybookPanel, { PlaybookAlertsList } from '../components/manual/PlaybookPanel';
import SmcPanel, { SmcAlertsList } from '../components/manual/SmcPanel';
import useNarrow from '../components/manual/useNarrow';
import ZoneMethod from '../components/manual/ZoneMethod';
import { AMBER, BLUE, GREEN, RED, copyText, dp, errText, fmt, input, money, muted, when } from '../components/manual/common';
import { Card, Check1 } from '../components/manual/ui';
import { adoptServerPrefs, setPrefsPusher, usePref } from '../components/manual/prefs';

const NONE = [];

const QUICK = [{ symbol: 'XAUUSD', label: 'Gold' }, { symbol: 'US Tech 100', label: 'US Tech 100' }, { symbol: 'USDX', label: 'USDX' }];
const FIRST_COUNT = { M5: 2000, M15: 2000, H1: 1500, H4: 800, D1: 400 };

function zoneForClaude({ symbol, tf, z, source, price, digits, flow }) {
  const st = flow?.state;
  const at = flow?.zone;
  return [
    `Check this zone with me (AlgoEdge Manual Trading).`,
    `Market: ${symbol}, ${tf} chart, price now ${fmt(price, digits)}.`,
    `Zone: ${z.side} ${fmt(z.bottom, digits)}–${fmt(z.top, digits)} (${source}).`,
    z.note ? `My reasons: ${z.note}` : null,
    st ? `Order flow now: ${st.label} (buyers ${st.buy_pct != null ? Math.round(st.buy_pct * 100) : '?'}% of the last ${st.bars} bars).` : null,
    at ? `At the nearest zone: ${at.verdict}${at.for?.length ? ` — ${at.for.map((f) => f.text).join(', ')}` : ''}.` : null,
    `Is it a valid zone under my rules (any zone price retested and rejected), what would confirm it, and what would break it?`,
  ].filter(Boolean).join('\n');
}

// ── Market picker ────────────────────────────────────────────────────────
function SymbolPicker({ symbol, onChange, quick = QUICK }) {
  const [q, setQ] = useState('');
  const { data: list = [] } = useQuery({ queryKey: qk('ww-symbols', q), queryFn: () => wickwall.symbols(q).then((r) => r.data), staleTime: 600000 });
  const go = (v) => { const x = (v || '').trim(); if (x) { onChange(x); setQ(''); } };
  return (
    <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
      {quick.map((i) => (
        <button key={i.symbol} className={`btn btn-sm ${symbol === i.symbol ? 'btn-primary' : 'btn-secondary'}`} onClick={() => go(i.symbol)}>{i.label}</button>
      ))}
      <div style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
        <Search size={13} style={muted} />
        <input list="ww-symbol-list" value={q} placeholder={quick.some((x) => x.symbol === symbol) ? 'other market…' : symbol}
               onChange={(e) => setQ(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter') go(q); }}
               onBlur={() => { if (list.some((x) => x.symbol === q)) go(q); }} style={{ ...input, width: 150 }} />
        <datalist id="ww-symbol-list">{list.map((x) => <option key={x.symbol} value={x.symbol}>{x.label}{x.flow ? ' · order flow' : ''}</option>)}</datalist>
      </div>
    </div>
  );
}

// ── Bold confirmations ───────────────────────────────────────────────────
function Confirmations({ strategy, symbol }) {
  const [open, setOpen] = useState(true);
  if (!strategy) return null;
  const inst = strategy.instruments.find((i) => i.symbol === symbol);
  return (
    <div className="card" style={{ marginBottom: 16, borderLeft: `4px solid ${AMBER}` }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
        <h3 className="card-title" style={{ margin: 0, display: 'flex', gap: 8, alignItems: 'center' }}>
          <ShieldCheck size={18} color={AMBER} /> {strategy.name}: entry confirmations
        </h3>
        <button className="btn btn-sm btn-secondary" onClick={() => setOpen(!open)}>{open ? <ChevronUp size={14} /> : <ChevronDown size={14} />}</button>
      </div>
      {open && (
        <>
          <ol style={{ margin: '10px 0 6px 18px', padding: 0 }}>
            {strategy.confirmations.map((c, i) => (
              <li key={i} style={{ fontWeight: 700, fontSize: 15, lineHeight: 1.55, margin: '2px 0' }}>{c}</li>
            ))}
          </ol>
          {inst && (
            <div style={{ display: 'flex', gap: 18, flexWrap: 'wrap', marginTop: 8, fontSize: 13.5 }}>
              <div><span style={muted}>{inst.label} rules: </span><b>{inst.rules.join('  ·  ')}</b></div>
              {inst.tested ? <div style={muted}>Tested Dec 2025 – Dec 2026: {inst.tested.trades} trades, {Math.round(inst.tested.win * 100)}% won,
                {' '}+{inst.tested.avg_r}R avg, PF {inst.tested.pf}, max DD {inst.tested.max_dd_r}R</div>
                : inst.grade_note ? <div style={{ color: inst.grade === 2 ? GREEN : AMBER }}>{inst.grade_note}</div> : null}
            </div>
          )}
          {strategy.plan_differences?.length > 0 && (
            <div style={{ marginTop: 10, fontSize: 13 }}>
              <span style={{ color: AMBER, fontWeight: 700 }}>Where this differs from your plan</span>
              <ul style={{ margin: '4px 0 0 18px', padding: 0 }}>
                {strategy.plan_differences.map((d, i) => <li key={i} style={{ lineHeight: 1.5 }}>{d}</li>)}
              </ul>
            </div>
          )}
        </>
      )}
    </div>
  );
}

// ── Positions ────────────────────────────────────────────────────────────
function Positions({ rows, onDone }) {
  const [edit, setEdit] = useState({});
  const act = async (fn, label) => {
    if (!confirmOnLive(label)) return;
    try { await fn(); onDone(); } catch (e) { alert(errText(e)); }
  };
  if (!rows?.length) return <p style={muted}>No open gold or US Tech positions.</p>;
  return (
    <div style={{ overflow: 'auto' }}>
      <div style={{ overflowX: 'auto' }}><table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 13, minWidth: 640 }}>
        <thead><tr style={muted}>{['Ticket', 'Symbol', 'Side', 'Lots', 'Entry', 'Price', 'SL', 'TP', 'P/L', 'From', 'Grade', ''].map((h) => <th key={h} style={{ textAlign: 'left', padding: 6 }}>{h}</th>)}</tr></thead>
        <tbody>
          {rows.map((p) => {
            const e = edit[p.ticket] || {};
            const d = dp(p.symbol);
            return (
              <tr key={p.ticket} style={{ borderTop: '1px solid var(--border)' }}>
                <td style={{ padding: 6 }}>{p.ticket}</td><td>{p.symbol}</td>
                <td style={{ color: p.side === 'BUY' ? GREEN : RED, fontWeight: 700 }}>{p.side}</td><td>{p.lots}</td>
                <td>{fmt(p.entry, d)}</td><td>{fmt(p.price, d)}</td>
                <td><input style={{ ...input, width: 90 }} placeholder={fmt(p.sl, d)} value={e.sl ?? ''} onChange={(ev) => setEdit({ ...edit, [p.ticket]: { ...e, sl: ev.target.value } })} /></td>
                <td><input style={{ ...input, width: 90 }} placeholder={fmt(p.tp, d)} value={e.tp ?? ''} onChange={(ev) => setEdit({ ...edit, [p.ticket]: { ...e, tp: ev.target.value } })} /></td>
                <td style={{ color: p.profit >= 0 ? GREEN : RED, fontWeight: 600 }}>{money(p.profit)}</td>
                <td>{p.source === 'platform' ? 'page' : p.magic === 0 ? 'MT5 (hand)' : `bot ${p.magic}`}</td>
                <td>{p.journal?.grade || '—'}{p.journal?.leg === 'tp1' ? ' · TP1 trade' : p.journal?.leg === 'runner' ? ' · runner' : ''}{p.journal?.tp1_done ? ' · BE ✓' : ''}</td>
                <td style={{ whiteSpace: 'nowrap', display: 'flex', gap: 4, padding: 4 }}>
                  <button className="btn btn-sm btn-secondary" disabled={!e.sl && !e.tp}
                          onClick={() => act(() => wickwall.modify({ ticket: p.ticket, sl: e.sl ? +e.sl : null, tp: e.tp ? +e.tp : null }), `Move SL/TP on #${p.ticket}`)}>Set</button>
                  <button className="btn btn-sm btn-secondary" onClick={() => act(() => wickwall.modify({ ticket: p.ticket, sl: p.entry }), `Stop to breakeven on #${p.ticket}`)}>BE</button>
                  <button className="btn btn-sm btn-secondary" onClick={() => act(() => wickwall.close({ ticket: p.ticket, fraction: 0.5 }), `Close half of #${p.ticket}`)}>½</button>
                  <button className="btn btn-sm" style={{ background: RED, color: '#fff' }} onClick={() => act(() => wickwall.close({ ticket: p.ticket }), `Close #${p.ticket}`)}>Close</button>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table></div>
    </div>
  );
}

// ── Zone discussion ──────────────────────────────────────────────────────
function Thread({ symbol, zone, onClose, digits }) {
  const qc = useQueryClient();
  const key = zone.key;
  const { data: msgs = [] } = useQuery({ queryKey: qk('ww-thread', key), queryFn: () => wickwall.thread(key).then((r) => r.data) });
  const { data: checks } = useQuery({ queryKey: qk('ww-check', symbol, zone.top, zone.bottom),
    queryFn: () => wickwall.checkZone(symbol, zone.top, zone.bottom, zone.side).then((r) => r.data.checks) });
  const [text, setText] = useState('');
  const [ask, setAsk] = useState(true);
  const [busy, setBusy] = useState(false);
  const send = async () => {
    if (!text.trim()) return;
    setBusy(true);
    try {
      await wickwall.comment({ key, symbol, body: text, ask_claude: ask, zone: { side: zone.side, top: zone.top, bottom: zone.bottom, method_label: zone.method_label || 'your zone', note: zone.note } });
      setText('');
      qc.invalidateQueries({ queryKey: qk('ww-thread', key) });
    } catch (e) { alert(errText(e)); }
    setBusy(false);
  };
  const d = digits;
  return (
    <Card title={`Discuss: ${zone.side} ${fmt(zone.bottom, d)}–${fmt(zone.top, d)}`} icon={MessageSquare}
          right={<button className="btn btn-sm btn-secondary" onClick={onClose}><X size={14} /></button>} style={{ borderLeft: `3px solid ${BLUE}` }}>
      {checks && <div style={{ marginBottom: 10 }}>{checks.map((c, i) => <Check1 key={i} c={c} />)}</div>}
      <div style={{ maxHeight: 320, overflow: 'auto', display: 'flex', flexDirection: 'column', gap: 8, marginBottom: 10 }}>
        {msgs.length === 0 && <p style={muted}>No notes yet. Ask about this zone: is it valid, what would confirm it, what could break it.</p>}
        {msgs.map((m) => (
          <div key={m.id} style={{ alignSelf: m.author === 'trader' ? 'flex-end' : 'flex-start', maxWidth: '85%', background: m.author === 'trader' ? 'rgba(59,130,246,0.15)' : 'var(--bg-tertiary)', padding: '8px 10px', borderRadius: 8, fontSize: 13.5, whiteSpace: 'pre-wrap' }}>
            <div style={{ ...muted, fontSize: 11, marginBottom: 2 }}>{m.author === 'trader' ? 'You' : 'Claude'} · {when(m.time)}</div>{m.body}
          </div>
        ))}
      </div>
      <div style={{ display: 'flex', gap: 8 }}>
        <textarea value={text} onChange={(e) => setText(e.target.value)} rows={2} placeholder="Your note or question about this zone"
                  style={{ ...input, flex: 1, resize: 'vertical' }} />
        <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
          <button className="btn btn-primary btn-sm" disabled={busy || !text.trim()} onClick={send}>{busy ? <Loader2 size={14} className="spin" /> : <Send size={14} />}</button>
          <span style={{ fontSize: 11, ...muted, display: 'flex', gap: 4, alignItems: 'center', whiteSpace: 'nowrap' }}><input type="checkbox" style={{ width: 'auto' }} checked={ask} onChange={(e) => setAsk(e.target.checked)} />ask Claude</span>
        </div>
      </div>
    </Card>
  );
}

// ── Zones tab ────────────────────────────────────────────────────────────
function Zones({ symbol, tf, digits, data, flow, showRejected, setShowRejected, draft, setDraft, drafts, setDrafts, onDone, discuss, setDiscuss }) {
  const [edit, setEdit] = useState(null);       // { key, top, bottom, side, auto_id?, id? }
  const [copied, setCopied] = useState(null);
  const d = digits;
  const bars = data?.bars || [];
  const price = bars.length ? bars[bars.length - 1].close : null;
  const copyZone = async (z, source) => {
    await copyText(zoneForClaude({ symbol, tf, z, source, price, digits: d, flow }));
    setCopied(z.key || `${z.bottom}-${z.top}`);
    setTimeout(() => setCopied(null), 2500);
  };
  const copyAll = async () => {
    const mineAll = (data?.my_zones || []).filter((z) => z.status === 'active');
    const lines = mineAll.map((z) => `- ${z.side} ${fmt(z.bottom, d)}–${fmt(z.top, d)}${z.auto_id ? ' (algorithm zone I accepted/corrected)' : ' (mine)'}${z.note ? `: ${z.note}` : ''}`);
    await copyText([`My zones on ${symbol} (${tf}), price now ${fmt(price, d)}. Check them against my rules and today's news:`, ...lines,
      flow?.state ? `Order flow now: ${flow.state.label}.` : null].filter(Boolean).join('\n'));
    setCopied('all');
    setTimeout(() => setCopied(null), 2500);
  };
  const saveDraft = (z, i) => run(async () => {
    await wickwall.addZone({ symbol, side: z.side, top: +(+z.top).toFixed(d), bottom: +(+z.bottom).toFixed(d), valid_days: 10, note: z.note || null,
                             start_time: z.start_time, timeframe: tf });
    setDrafts((ds) => ds.filter((_, j) => j !== i));
  });
  const CopyBtn = ({ z, source }) => (
    <button className="btn btn-sm btn-secondary" title="Copy for Claude (paste it in your Claude chat)" onClick={() => copyZone(z, source)}>
      {copied === (z.key || `${z.bottom}-${z.top}`) ? <Check size={13} /> : <Copy size={13} />}</button>
  );
  const run = async (fn) => { try { await fn(); onDone(); } catch (e) { alert(errText(e)); } };
  const saveEdit = () => run(async () => {
    if (edit.id) await wickwall.editZone(edit.id, { top: +edit.top, bottom: +edit.bottom, side: edit.side, note: edit.note });
    else await wickwall.addZone({ symbol, side: edit.side, top: +edit.top, bottom: +edit.bottom, auto_id: edit.auto_id, note: edit.note, valid_days: 10, timeframe: tf });
    setEdit(null);
  });
  const addMine = () => run(async () => {
    await wickwall.addZone({ symbol, side: draft.side, top: Math.max(+draft.a, +draft.b), bottom: Math.min(+draft.a, +draft.b), valid_days: +draft.days || 10, note: draft.note || null });
    setDraft({ side: 'BOTH', a: '', b: '', days: 10, note: '', picking: false });
  });
  const auto = (data?.zones || []).filter((z) => showRejected || z.review !== 'rejected');
  const mine = (data?.my_zones || []).filter((z) => z.status === 'active' && !z.auto_id);
  const Row = ({ z, children, color }) => (
    <tr style={{ borderTop: '1px solid var(--border)' }}>
      <td style={{ padding: 6, color, fontWeight: 700 }}>{z.side}</td>
      <td>{fmt(z.bottom, d)} – {fmt(z.top, d)}</td>
      {children}
    </tr>
  );
  return (
    <>
      <Card title="Mark your own zone" icon={Plus}
            right={<span style={{ ...muted, fontSize: 12 }}>Fastest: press <b>Draw zone</b> above the chart and drag a box over the zone. Or type the prices, or “Pick on chart”.</span>}>
        <ZoneMethod />
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'flex-end' }}>
          <select value={draft.side} onChange={(e) => setDraft({ ...draft, side: e.target.value })} style={{ ...input, width: 130 }}>
            <option value="BOTH">Both ways</option><option value="SELL">Sell zone</option><option value="BUY">Buy zone</option>
          </select>
          <input style={{ ...input, width: 110 }} placeholder="price A" value={draft.a} onChange={(e) => setDraft({ ...draft, a: e.target.value })} />
          <input style={{ ...input, width: 110 }} placeholder="price B" value={draft.b} onChange={(e) => setDraft({ ...draft, b: e.target.value })} />
          <input style={{ ...input, width: 70 }} title="days valid" value={draft.days} onChange={(e) => setDraft({ ...draft, days: e.target.value })} />
          <input style={{ ...input, flex: 1, minWidth: 160 }} placeholder="why this zone (optional)" value={draft.note} onChange={(e) => setDraft({ ...draft, note: e.target.value })} />
          <button className={`btn btn-sm ${draft.picking ? 'btn-primary' : 'btn-secondary'}`} onClick={() => setDraft({ ...draft, picking: !draft.picking, a: draft.picking ? draft.a : '', b: draft.picking ? draft.b : '' })}>
            {draft.picking ? 'Picking…' : 'Pick on chart'}</button>
          <button className="btn btn-sm btn-primary" disabled={!draft.a || !draft.b} onClick={addMine}>Add zone</button>
        </div>
      </Card>
      {!!drafts.length && (
        <Card title="Drawn zones: save or discard" icon={Square} style={{ borderLeft: `3px solid ${AMBER}` }}>
          {drafts.map((z, i) => (
            <div key={i} style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap', padding: '4px 0', borderTop: i ? '1px solid var(--border)' : 'none' }}>
              <select value={z.side} onChange={(e) => setDrafts((ds) => ds.map((x, j) => (j === i ? { ...x, side: e.target.value } : x)))} style={{ ...input, width: 110 }}>
                <option value="SELL">Sell zone</option><option value="BUY">Buy zone</option><option value="BOTH">Both ways</option>
              </select>
              <input style={{ ...input, width: 100 }} value={z.bottom} onChange={(e) => setDrafts((ds) => ds.map((x, j) => (j === i ? { ...x, bottom: e.target.value } : x)))} />
              <span style={muted}>–</span>
              <input style={{ ...input, width: 100 }} value={z.top} onChange={(e) => setDrafts((ds) => ds.map((x, j) => (j === i ? { ...x, top: e.target.value } : x)))} />
              <input style={{ ...input, flex: 1, minWidth: 180 }} placeholder="why this zone (e.g. news rejected here 10th, OB on the 5th)" value={z.note || ''}
                     onChange={(e) => setDrafts((ds) => ds.map((x, j) => (j === i ? { ...x, note: e.target.value } : x)))} />
              <button className="btn btn-sm btn-primary" onClick={() => saveDraft(z, i)}><Check size={13} /> Save</button>
              <button className="btn btn-sm btn-secondary" onClick={() => setDrafts((ds) => ds.filter((_, j) => j !== i))}><X size={13} /></button>
            </div>
          ))}
        </Card>
      )}
      {discuss && <Thread symbol={symbol} zone={discuss} onClose={() => setDiscuss(null)} digits={d} />}
      <Card title="Zones" icon={Layers} right={<span style={{ fontSize: 12, ...muted, display: 'flex', gap: 10, alignItems: 'center' }}>
        <button className="btn btn-sm btn-secondary" onClick={copyAll} title="Copy all your zones to paste in your Claude chat">{copied === 'all' ? <Check size={13} /> : <Copy size={13} />} Copy my zones for Claude</button>
        <input type="checkbox" style={{ width: 'auto' }} checked={showRejected} onChange={(e) => setShowRejected(e.target.checked)} /> show rejected zones</span>}>
        <p style={{ ...muted, fontSize: 12, margin: '0 0 8px' }}>To discuss a zone in your Claude chat: press <Copy size={11} /> and paste it there, or just tell Claude “check my zones on {symbol}”: it reads them from here.
          {data && !data.wickwall && !data.playbook && <> · <b style={{ color: AMBER }}>WICKWALL is not tested on {symbol}</b>: the algorithm's zones here ({(data.zone_methods || []).join(', ')}) are a starting map only.</>}
          {data?.playbook && <> · These are VOL PLAYBOOK's zones on the 4H chart (the ones the setups use); the day/week levels are the lines on the chart.</>}
          {data?.smc && !data.smc.error && <> · These are SMC ZONES' fresh 1H zones (the order block + FVG of each 1H BOS / CHoCH, not yet tapped); the chart marks each BOS / CHoCH.</>}</p>
        {edit && (
          <div style={{ display: 'flex', gap: 8, marginBottom: 10, alignItems: 'center', flexWrap: 'wrap', background: 'var(--bg-tertiary)', padding: 8, borderRadius: 8 }}>
            <b>Correct zone:</b>
            <select value={edit.side} onChange={(e) => setEdit({ ...edit, side: e.target.value })} style={{ ...input, width: 90 }}><option>BUY</option><option>SELL</option><option>BOTH</option></select>
            <input style={{ ...input, width: 110 }} value={edit.bottom} onChange={(e) => setEdit({ ...edit, bottom: e.target.value })} />
            <input style={{ ...input, width: 110 }} value={edit.top} onChange={(e) => setEdit({ ...edit, top: e.target.value })} />
            <input style={{ ...input, flex: 1 }} placeholder="note" value={edit.note || ''} onChange={(e) => setEdit({ ...edit, note: e.target.value })} />
            <button className="btn btn-sm btn-primary" onClick={saveEdit}>Save</button>
            <button className="btn btn-sm btn-secondary" onClick={() => setEdit(null)}>Cancel</button>
          </div>
        )}
        <div style={{ overflowX: 'auto' }}><table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 13, minWidth: 640 }}>
          <thead><tr style={muted}>{['Side', 'Range', 'Source', 'Your review', ''].map((h) => <th key={h} style={{ textAlign: 'left', padding: 6 }}>{h}</th>)}</tr></thead>
          <tbody>
            {mine.map((z) => (
              <Row key={z.key} z={z} color={BLUE}>
                <td>your zone{z.note ? ` · ${z.note}` : ''}</td><td>—</td>
                <td style={{ display: 'flex', gap: 4, padding: 4 }}>
                  <CopyBtn z={z} source="my zone" />
                  <button className="btn btn-sm btn-secondary" title="Discuss" onClick={() => setDiscuss({ ...z, key: z.key })}><MessageSquare size={13} /></button>
                  <button className="btn btn-sm btn-secondary" title="Edit" onClick={() => setEdit({ id: z.id, side: z.side, top: z.top, bottom: z.bottom, note: z.note })}><Pencil size={13} /></button>
                  <button className="btn btn-sm btn-secondary" title="Delete" onClick={() => run(() => wickwall.deleteZone(z.id))}><Trash2 size={13} /></button>
                </td>
              </Row>
            ))}
            {auto.map((z) => (
              <Row key={z.key} z={z} color={z.side === 'SELL' ? RED : GREEN}>
                <td>{z.method_label}{z.flipped ? ' (flipped)' : ''}</td>
                <td style={{ color: z.review === 'rejected' ? RED : z.review ? BLUE : undefined }}>{z.method === 'smc_poi' ? 'SMC ZONES' : z.playbook ? 'VOL PLAYBOOK' : z.review || 'not reviewed'}</td>
                <td style={{ display: 'flex', gap: 4, padding: 4 }}>
                  <CopyBtn z={z} source={`algorithm: ${z.method_label}`} />
                  {!z.playbook && <button className="btn btn-sm btn-secondary" title="Discuss" onClick={() => setDiscuss(z)}><MessageSquare size={13} /></button>}
                  {!z.playbook && <button className="btn btn-sm btn-secondary" title="Accept" onClick={() => run(() => wickwall.reviewZone({ symbol, auto_id: z.auto_id, action: 'accept', layers: data?.layers?.join(',') }))}><Check size={13} /></button>}
                  {!z.playbook && <button className="btn btn-sm btn-secondary" title="Reject" onClick={() => run(() => wickwall.reviewZone({ symbol, auto_id: z.auto_id, action: 'reject', layers: data?.layers?.join(',') }))}><X size={13} /></button>}
                  {!z.playbook && <button className="btn btn-sm btn-secondary" title="Correct (move / resize)" onClick={() => setEdit({ auto_id: z.auto_id, side: z.side, top: z.top.toFixed(d), bottom: z.bottom.toFixed(d) })}><Pencil size={13} /></button>}
                  {z.review && <button className="btn btn-sm btn-secondary" title="Undo review" onClick={() => run(() => wickwall.reviewZone({ symbol, auto_id: z.auto_id, action: 'reset' }))}>↺</button>}
                </td>
              </Row>
            ))}
          </tbody>
        </table></div>
      </Card>
    </>
  );
}

// ── Signals, journal, brief ──────────────────────────────────────────────
function Signals({ symbol }) {
  const { data = [] } = useQuery({ queryKey: qk('ww-signals', symbol), queryFn: () => wickwall.signals(symbol, 30).then((r) => r.data), refetchInterval: 30000 });
  if (!data.length) return <p style={muted}>No setups yet. The engine checks every minute and alerts on Telegram.</p>;
  const d = dp(symbol);
  return data.map((s) => (
    <div key={s.id} style={{ borderTop: '1px solid var(--border)', padding: '8px 0', fontSize: 13.5 }}>
      <b style={{ color: s.side === 'SELL' ? RED : GREEN }}>{s.grade} {s.side}</b> at {fmt(s.entry, d)} · {when(new Date(s.time * 1000).toISOString())}
      {' '}· <span style={muted}>{s.zone?.method_label} {fmt(s.zone?.bottom, d)}–{fmt(s.zone?.top, d)}</span>
      <div style={muted}>{(s.confirmations || []).join(', ')}</div>
      <div>SL {fmt(s.sl, d)} · TP1 {fmt(s.tp1, d)} · TP2 {fmt(s.tp2, d)} ({s.tp2_r}R)
        {!s.valid && <span style={{ color: AMBER }}> · skip: {(s.skip_reasons || []).join(', ')}</span>}</div>
    </div>
  ));
}

function Brief() {
  const [fresh, setFresh] = useState(false);
  const { data, isFetching, refetch } = useQuery({ queryKey: qk('ww-brief', fresh), queryFn: () => wickwall.brief(fresh).then((r) => r.data) });
  if (!data) return <Loader2 className="spin" size={18} />;
  return (
    <>
      <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 8 }}>
        <span style={muted}>Built {when(data.time)}. Sent on Telegram on weekdays at the time set above.</span>
        <button className="btn btn-sm btn-secondary" onClick={() => { setFresh(true); refetch(); }}>{isFetching ? <Loader2 size={13} className="spin" /> : <RefreshCw size={13} />} Rebuild now</button>
      </div>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(300px, 1fr))', gap: 12 }}>
        {(data.symbols || []).map((s) => (
          <div key={s.symbol} className="card" style={{ margin: 0 }}>
            <h4 style={{ margin: '0 0 6px' }}>{s.label} <span style={{ color: s.trend === 'up' ? GREEN : RED, fontSize: 13 }}>{fmt(s.price, dp(s.symbol))} · daily trend {s.trend}</span></h4>
            {s.error ? <p style={{ color: RED }}>{s.error}</p> : (
              <div style={{ fontSize: 13.5, lineHeight: 1.6 }}>
                <div><b style={{ color: RED }}>Sell zones above:</b> {s.above.map((z) => `${fmt(z.bottom, dp(s.symbol))}–${fmt(z.top, dp(s.symbol))}`).join(', ') || 'none near'}</div>
                <div><b style={{ color: GREEN }}>Buy zones below:</b> {s.below.map((z) => `${fmt(z.bottom, dp(s.symbol))}–${fmt(z.top, dp(s.symbol))}`).join(', ') || 'none near'}</div>
                {!!s.inside.length && <div><b style={{ color: AMBER }}>Price is inside:</b> {s.inside.map((z) => `${z.side} ${fmt(z.bottom, dp(s.symbol))}–${fmt(z.top, dp(s.symbol))}`).join(', ')}</div>}
                <div style={muted}>Your zones: {s.your_zones} · rejected/corrected: {s.rejected}</div>
              </div>
            )}
          </div>
        ))}
      </div>
      <h4 style={{ margin: '14px 0 6px' }}>High-impact news today (UTC)</h4>
      {(data.news || []).length ? data.news.map((n, i) => <div key={i} style={{ fontSize: 13.5 }}><b>{n.time?.slice(11, 16)}</b> {n.title}</div>) : <p style={muted}>None.</p>}
    </>
  );
}

// ── Page ─────────────────────────────────────────────────────────────────
const TABS = [
  { id: 'flow', label: 'Order flow', icon: Activity }, { id: 'zones', label: 'Zones', icon: Layers },
  { id: 'positions', label: 'Positions', icon: Crosshair }, { id: 'signals', label: 'Setups', icon: Zap },
  { id: 'journal', label: 'Journal', icon: BookOpen }, { id: 'debrief', label: 'Daily debrief', icon: NotebookPen },
  { id: 'brief', label: 'Morning brief', icon: Sunrise }, { id: 'checklist', label: 'Entry checklist', icon: ShieldCheck },
];

// Strategy, the morning brief and debrief times, the engine: set once, so they live behind the gear.
function SettingsMenu({ strategies, strategyId, setStrategyId, status, qc }) {
  const [open, setOpen] = useState(false);
  const save = (k) => (e) => wickwall.saveSettings({ [k]: e.target.value })
    .then(() => qc.invalidateQueries({ queryKey: qk('ww-status') }))
    .catch((er) => window.alert(errText(er)));
  return (
    <div style={{ position: 'relative' }}>
      <button className="btn btn-sm btn-secondary" aria-label="Settings" onClick={() => setOpen(!open)}><Settings2 size={14} /></button>
      {open && (
        <div style={{ position: 'absolute', right: 0, top: 'calc(100% + 6px)', width: 'min(300px, 90vw)', zIndex: 60, background: 'var(--bg-secondary, #111827)',
                      border: '1px solid var(--border)', borderRadius: 10, boxShadow: '0 12px 30px rgba(0,0,0,0.45)', padding: 12, display: 'grid', gap: 10, fontSize: 13 }}>
          <label><span style={muted}>Strategy</span>
            <select value={strategyId} onChange={(e) => setStrategyId(e.target.value)} style={{ ...input, width: '100%', fontWeight: 700 }}>
              {(strategies || [{ id: 'wickwall', name: 'WICKWALL v2' }]).map((x) => <option key={x.id} value={x.id}>{x.name}</option>)}
            </select></label>
          {strategyId === 'playbook' && (
            <div><span style={muted}>VOL PLAYBOOK alerts (Telegram + site) on</span>
              <PlaybookAlertsList strategy={(strategies || []).find((x) => x.id === 'playbook')} /></div>
          )}
          {strategyId === 'smc' && (
            <div><span style={muted}>SMC ZONES alerts (Telegram + site) on</span>
              <SmcAlertsList strategy={(strategies || []).find((x) => x.id === 'smc')} /></div>
          )}
          <label><span style={muted}>Morning brief (UTC)</span>
            <input style={{ ...input, width: '100%' }} defaultValue={status?.settings?.brief_utc || '06:30'} key={status?.settings?.brief_utc} onBlur={save('brief_utc')} /></label>
          <label><span style={muted}>Daily debrief (UTC): Claude writes the day's review</span>
            <input style={{ ...input, width: '100%' }} defaultValue={status?.settings?.review_utc || '21:30'} key={`r${status?.settings?.review_utc}`} onBlur={save('review_utc')} /></label>
          <div style={{ color: status?.engine?.running ? GREEN : RED }}>● engine {status?.engine?.running ? 'running' : 'stopped'}</div>
          {status && status.market_alerts_here === false && <div style={muted}>Setups, zone alerts and the morning brief come from the other server.</div>}
        </div>
      )}
    </div>
  );
}

export default function ManualTrading() {
  const qc = useQueryClient();
  // kept across reloads and devices (components/manual/prefs.js)
  const [strategyId, setStrategyId] = usePref('strategy', 'wickwall');
  const [symbol, setSymbol] = usePref('symbol', 'XAUUSD');
  const [tf, setTf] = usePref('tf', 'M15');
  const [tab, setTab] = usePref('tab', 'zones');
  const [levels, setLevels] = useState(null);
  // a phone / desktop notification for a setup opens this page with ?ticket=...: show the one-tap trade dialog
  const [tapTicket, setTapTicket] = useState(() => {
    try { return new URLSearchParams(window.location.search).get('ticket'); } catch { return null; }
  });
  const closeTicket = () => {
    setTapTicket(null);
    try { const u = new URL(window.location.href); u.searchParams.delete('ticket'); window.history.replaceState(null, '', u.toString()); } catch { /* old browser */ }
  };
  const [showRejected, setShowRejected] = usePref('showRejected', false);
  const [discuss, setDiscuss] = useState(null);
  const [draft, setDraft] = useState({ side: 'BOTH', a: '', b: '', days: 10, note: '', picking: false });
  const [drawMode, setDrawMode] = useState(false);
  const [drafts, setDrafts] = usePref(`drafts:${symbol}`, NONE);     // drawn zones not saved yet, per market
  const [showFlow, setShowFlow] = usePref('showFlow', true);
  const [mainChart, setMainChart] = useState(null);
  const [counts, setCounts] = useState({});
  const [layer15, setLayer15] = usePref('layer15', false);
  const [liveTick, setLiveTick] = useState(null);
  const narrow = useNarrow();
  const layers = layer15 ? 'clu15' : '';
  const viewKey = `${symbol}|${tf}`;
  const count = counts[viewKey] || FIRST_COUNT[tf] || 2000;

  const { data: strategies } = useQuery({ queryKey: qk('ww-strategies'), queryFn: () => wickwall.strategies().then((r) => r.data), staleTime: 3600000 });
  const { data: status } = useQuery({ queryKey: qk('ww-status'), queryFn: () => wickwall.status().then((r) => r.data), refetchInterval: 60000 });
  // settings: take the server's copy when it is newer (saved on another device), and save every change back to it
  const serverUi = status?.settings?.ui;
  useEffect(() => { adoptServerPrefs(serverUi); }, [serverUi]);
  useEffect(() => {
    setPrefsPusher((ui) => wickwall.saveSettings({ ui }).catch(() => { /* kept in this browser; tried again on the next change */ }));
    return () => setPrefsPusher(null);
  }, []);
  // history (big, fetched once per depth) + the live tail (small, every 15 s): one merged chart
  const pbOn = strategyId === 'playbook';
  const smcOn = strategyId === 'smc';
  const chartStrategy = pbOn ? 'playbook' : smcOn ? 'smc' : 'wickwall';
  const { data: hist, isFetching: histBusy } = useQuery({ queryKey: qk('ww-chart-hist', symbol, tf, count, layers, chartStrategy), queryFn: () => wickwall.chart(symbol, tf, count, layers, chartStrategy).then((r) => r.data),
    staleTime: 300000, placeholderData: (prev) => (prev && prev.symbol && prev.tf === tf ? prev : undefined) });
  const { data: tail, isFetching } = useQuery({ queryKey: qk('ww-chart', symbol, tf, layers, chartStrategy), queryFn: () => wickwall.chart(symbol, tf, 300, layers, chartStrategy).then((r) => r.data), refetchInterval: 15000,
    placeholderData: keepPreviousData });
  const { data: flow } = useQuery({ queryKey: qk('ww-flow', symbol, tf), queryFn: () => wickwall.orderflow(symbol, tf, 300).then((r) => r.data), refetchInterval: 10000 });
  const { data: positions } = useQuery({ queryKey: qk('ww-positions'), queryFn: () => wickwall.positions().then((r) => r.data), refetchInterval: 5000 });
  const strategy = useMemo(() => (strategies || []).find((s) => s.id === strategyId), [strategies, strategyId]);
  const pbSymbols = useMemo(() => new Set((strategy?.id === 'playbook' ? strategy.instruments : []).map((i) => i.symbol)), [strategy]);
  const smcSymbols = useMemo(() => new Set((strategy?.id === 'smc' ? strategy.instruments : []).map((i) => i.symbol)), [strategy]);
  const quick = useMemo(() => (strategy?.id === 'playbook'
    ? strategy.instruments.filter((i) => i.grade === 2).slice(0, 7).map((i) => ({ symbol: i.symbol, label: i.label.replace('Volatility ', 'V') }))
    : strategy?.id === 'smc' ? strategy.instruments.map((i) => ({ symbol: i.symbol, label: i.label }))
      : QUICK), [strategy]);
  // VOL PLAYBOOK lives on the volatility indices and the 4H chart: picking it opens Volatility 90 (1s), 4H
  const pickStrategy = (id) => {
    setStrategyId(id);
    const pb = (strategies || []).find((x) => x.id === id && (id === 'playbook' || id === 'smc'));
    if (pb) {
      if (!pb.instruments.some((i) => i.symbol === symbol)) { setSymbol(pb.instruments[0].symbol); setLevels(null); }
      setTf(pb.chart_tf || 'H4');
    }
  };
  const chart = useMemo(() => {
    const live = tail && tail.symbol && (tail.symbol === hist?.symbol || !hist) && tail.tf === tf ? tail : null;
    if (!live) return hist && hist.tf === tf ? hist : null;
    const lb = live.bars || [];
    if (!hist || hist.symbol !== live.symbol || hist.tf !== tf || !lb.length) return live;
    const first = lb[0].time;
    return { ...live, bars: [...(hist.bars || []).filter((b) => b.time < first), ...lb], count: hist.count, cap: hist.cap };
  }, [hist, tail, tf]);
  const lastPrice = chart?.bars?.length ? chart.bars[chart.bars.length - 1].close : null;
  const digits = dp(chart?.symbol || symbol, lastPrice);
  const tradable = chart ? chart.wickwall : ['XAUUSD', 'US Tech 100'].includes(symbol);
  const pbHere = pbOn && pbSymbols.has(chart?.symbol || symbol);
  const smcHere = smcOn && smcSymbols.has(chart?.symbol || symbol);

  const loadOlder = useCallback(() => {
    if (histBusy || !hist?.cap) return;
    if ((hist.bars || []).length < count - 5) return;          // the broker has no older bars than this
    if (count >= hist.cap) return;
    setCounts((c) => ({ ...c, [viewKey]: Math.min(count * 2, hist.cap) }));
  }, [histBusy, hist, count, viewKey]);

  useEffect(() => {
    if (!drawMode) return undefined;
    const k = (e) => { if (e.key === 'Escape') setDrawMode(false); };
    window.addEventListener('keydown', k);
    return () => window.removeEventListener('keydown', k);
  }, [drawMode]);

  const changeSymbol = (x) => { setSymbol(x); setDiscuss(null); setLevels(null); setDrawMode(false); };
  const refresh = () => ['ww-chart', 'ww-chart-hist', 'ww-positions', 'ww-journal', 'ww-signals', 'ww-flow'].forEach((k) => qc.invalidateQueries({ queryKey: qk(k) }));
  const pick = draft.picking ? (price) => setDraft((d) => (d.a === '' ? { ...d, a: price.toFixed(digits) } : { ...d, b: price.toFixed(digits), picking: false })) : null;
  const onDrawn = ({ top, bottom, start_time, last }) => {
    const side = last == null ? 'BOTH' : bottom > last ? 'SELL' : top < last ? 'BUY' : 'BOTH';
    setDrafts((ds) => [...ds, { side, top: (+top).toFixed(digits), bottom: (+bottom).toFixed(digits), start_time, note: '' }]);
    setTab('zones');
  };
  const alertsOn = status?.settings?.alerts;
  const rulesRef = useRef(null);

  const ticket = smcHere ? (
    <div>
      <SmcPanel symbol={chart?.symbol || symbol} data={chart} strategy={strategy} />
      <OpenTrades rows={(positions || []).filter((p) => p.symbol === (chart?.symbol || symbol))} onDone={refresh} />
    </div>
  ) : pbHere ? (
    <div>
      <PlaybookPanel symbol={chart?.symbol || symbol} data={chart} strategy={strategy} onDone={refresh} />
      <OpenTrades rows={(positions || []).filter((p) => p.symbol === (chart?.symbol || symbol))} onDone={refresh} />
    </div>
  ) : tradable ? (
    <OrderPanel key={symbol} symbol={symbol} onLevels={setLevels} onDone={refresh} positions={positions} live={liveTick}
                confirmations={strategy?.confirmation_options || []} checklist={strategy?.confirmations} />
  ) : (
    <div>
      <Card title={`${chart?.symbol || symbol}: analysis only`} icon={Crosshair}>
        <p style={{ fontSize: 13.5, margin: 0 }}>WICKWALL trades <b>Gold</b> and <b>US Tech 100</b>. {chart?.symbol || symbol} is here to map zones and read order flow
          {chart?.symbol === 'USDX' ? ': the dollar index, built from CME FX futures with the DXY weights. A falling dollar usually lifts gold.' : '.'}</p>
        <div style={{ display: 'flex', gap: 6, marginTop: 10 }}>
          {QUICK.filter((q) => q.symbol !== 'USDX').map((q) => <button key={q.symbol} className="btn btn-sm btn-primary" onClick={() => changeSymbol(q.symbol)}>Trade {q.label}</button>)}
        </div>
      </Card>
      <OpenTrades rows={positions} onDone={refresh} />
    </div>
  );

  const chartCard = (
    <Card style={{ marginBottom: 12 }}>
      {/* chart toolbar: the tools you use while reading the chart, in one row */}
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', marginBottom: 8, fontSize: 12.5 }}>
        <b style={{ fontSize: 14 }}>{chart?.symbol || symbol} · {tf}</b>
        {chart?.symbol && chart.symbol !== 'USDX' && (
          <span style={{ fontWeight: 700, color: liveTick?.live ? GREEN : '#64748b' }} title={liveTick?.live ? 'Every price change streams in, like MT5' : 'Live prices reconnecting; candles still refresh every 15 s'}>
            ● {liveTick?.live ? fmt(liveTick.last?.bid, digits) : 'not live'}</span>)}
        {flow?.state?.label && <span style={{ color: flow.state.side === 'bull' ? GREEN : flow.state.side === 'bear' ? RED : AMBER, fontWeight: 600 }} title="Order flow now (see the Order flow tab)">
          <Activity size={12} style={{ verticalAlign: 'middle' }} /> {flow.state.label}</span>}
        {(isFetching || histBusy) && <Loader2 size={12} className="spin" />}
        <span style={{ flex: 1 }} />
        <button className={`btn btn-sm ${drawMode ? 'btn-primary' : 'btn-secondary'}`} onClick={() => setDrawMode(!drawMode)} title="Drag a box on the chart to mark a zone">
          <Square size={13} /> {drawMode ? 'Drawing…' : 'Draw zone'}</button>
        <label style={{ display: 'flex', gap: 4, alignItems: 'center', ...muted }}><input type="checkbox" style={{ width: 'auto' }} checked={showFlow} onChange={(e) => setShowFlow(e.target.checked)} /> flow marks</label>
        <label style={{ display: 'flex', gap: 4, alignItems: 'center', ...muted }} title="15m zones price came back to and was rejected from at least twice. Tested: adds profit on US Tech 100 (lower win rate), not on gold.">
          <input type="checkbox" style={{ width: 'auto' }} checked={layer15} onChange={(e) => setLayer15(e.target.checked)} /> 15m retest zones</label>
      </div>
      <ZoneChart data={chart} symbol={symbol} tf={tf} onLive={setLiveTick} height={narrow ? 380 : 540} digits={digits} showRejected={showRejected} onPick={pick} levels={levels} drawMode={drawMode} onDrawn={onDrawn}
                 drafts={drafts} flow={flow} showFlow={showFlow} session={flow?.session} onChartReady={setMainChart} onNearLeftEdge={loadOlder} viewKey={viewKey} />
      <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', marginTop: 6, fontSize: 11.5, ...muted }}>
        <span><span style={{ color: RED }}>■</span> sell zone <span style={{ color: GREEN }}>■</span> buy zone <span style={{ color: BLUE }}>■</span> yours <span style={{ color: AMBER }}>■</span> draft</span>
        {chart?.bars?.length ? <span title="Scroll left for older bars">{chart.bars.length.toLocaleString()} bars{chart.count >= chart.cap ? ' (max)' : ''} · scroll left for more</span> : null}
        {draft.picking && <b style={{ color: AMBER }}>click the chart: {draft.a === '' ? 'first edge' : 'second edge'}</b>}
      </div>
    </Card>
  );

  const analysis = (
    <div>
      <div style={{ display: 'flex', gap: 6, margin: '4px 0 12px', flexWrap: narrow ? 'nowrap' : 'wrap', overflowX: narrow ? 'auto' : undefined, paddingBottom: narrow ? 4 : 0 }}>
        {TABS.map(({ id, label, icon: Icon }) => (
          <button key={id} className={`btn btn-sm ${tab === id ? 'btn-primary' : 'btn-secondary'}`} onClick={() => setTab(id)} style={{ whiteSpace: 'nowrap' }}><Icon size={14} /> {label}
            {id === 'positions' && positions?.length ? ` (${positions.length})` : ''}{id === 'zones' && drafts.length ? ` (${drafts.length} to save)` : ''}</button>
        ))}
      </div>
      {tab === 'flow' && <Card title="Order flow: who is pushing price" icon={Activity}><OrderFlowPanel data={flow} mainChart={mainChart} digits={digits} /></Card>}
      {tab === 'zones' && <Zones symbol={chart?.symbol || symbol} tf={tf} digits={digits} data={chart} flow={flow} showRejected={showRejected} setShowRejected={setShowRejected}
                                 draft={draft} setDraft={setDraft} drafts={drafts} setDrafts={setDrafts} onDone={refresh} discuss={discuss} setDiscuss={setDiscuss} />}
      {tab === 'positions' && <Card title="Open positions" icon={Crosshair}><Positions rows={positions} onDone={refresh} /></Card>}
      {tab === 'signals' && <Card title={`Setups on ${symbol}`} icon={Zap}><Signals symbol={symbol} /></Card>}
      {tab === 'journal' && <Card title="Journal" icon={BookOpen}><Journal symbol={tradable ? symbol : undefined} confirmations={strategy?.confirmation_options || []} /></Card>}
      {tab === 'debrief' && <Card title="Daily debrief: your trades, your reasons, Claude's review" icon={NotebookPen}><Debrief /></Card>}
      {tab === 'brief' && <Card title="Morning brief" icon={Sunrise}><Brief /></Card>}
      {tab === 'checklist' && <Confirmations strategy={strategy} symbol={symbol} />}
    </div>
  );

  const rightCol = (
    <div style={narrow ? undefined : { position: 'sticky', top: 64, maxHeight: 'calc(100vh - 76px)', overflowY: 'auto', paddingRight: 2 }}>
      {ticket}
      <div ref={rulesRef}><RulesPanel /></div>
    </div>
  );

  return (
    <div className="page">
      {/* top bar: market, timeframe, the day's rules, alerts, settings */}
      <div className="card" style={{ position: narrow ? 'static' : 'sticky', top: 0, zIndex: 40, padding: '8px 12px', marginBottom: 12,
                                     display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
        <b style={{ display: 'flex', gap: 6, alignItems: 'center', fontSize: 15, marginRight: 4 }}><Crosshair size={17} /> Manual Trading</b>
        <SymbolPicker symbol={symbol} onChange={changeSymbol} quick={quick} />
        <div style={{ display: 'flex', gap: 2, background: 'var(--bg-tertiary)', borderRadius: 8, padding: 2 }}>
          {['M5', 'M15', 'H1', 'H4', 'D1'].map((t) => (
            <button key={t} className={`btn btn-sm ${tf === t ? 'btn-primary' : ''}`} onClick={() => setTf(t)}
                    style={{ padding: '3px 9px', background: tf === t ? undefined : 'transparent', color: tf === t ? undefined : 'var(--text-secondary)' }}>{t}</button>
          ))}
        </div>
        <span style={{ flex: 1 }} />
        <RulesChip symbol={symbol} onClick={() => rulesRef.current?.scrollIntoView({ behavior: 'smooth', block: 'center' })} />
        <NotificationBell />
        {tapTicket && <TradeTicket token={tapTicket} onClose={closeTicket} />}
        <button className="btn btn-sm btn-secondary" title={alertsOn ? 'Telegram alerts are on: click to turn off' : 'Telegram alerts are off: click to turn on'}
                onClick={() => wickwall.saveSettings({ alerts: !alertsOn }).then(() => qc.invalidateQueries({ queryKey: qk('ww-status') }))}>
          {alertsOn ? <Bell size={14} /> : <BellOff size={14} />}{narrow ? null : alertsOn ? ' Telegram on' : ' Telegram off'}</button>
        <SettingsMenu strategies={strategies} strategyId={strategyId} setStrategyId={pickStrategy} status={status} qc={qc} />
      </div>

      {narrow ? <>{chartCard}{rightCol}{analysis}</> : (
        <div style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1fr) 370px', gap: 14, alignItems: 'start' }}>
          <div style={{ minWidth: 0 }}>{chartCard}{analysis}</div>
          {rightCol}
        </div>
      )}
    </div>
  );
}
