// Daily debrief: each trading day (UTC) with its trades, your reasons, what moved the market, Claude's review, your
// own notes, and the discussion. Claude writes the review after the close on days with trades (Telegram says when);
// "Write now" / "Rewrite" asks for it at any time, for example after you add your notes.
import { Fragment, useMemo, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { CalendarDays, Copy, Loader2, MessageSquare, RefreshCw, Send, Sparkles } from 'lucide-react';
import { wickwall } from '../../services/api';
import { qk } from '../../services/servers';
import useNarrow from './useNarrow';
import { AMBER, GREEN, RED, copyText, errText, input, money, muted, signed, when } from './common';

const today = () => new Date().toISOString().slice(0, 10);
const dayName = (d) => new Date(`${d}T12:00:00Z`).toLocaleDateString('en-GB', { weekday: 'short', day: '2-digit', month: 'short' });

// A small, safe markdown renderer for Claude's review: ## headings, - bullets, **bold**, paragraphs. No HTML.
function inline(text) {
  return text.split(/(\*\*[^*]+\*\*)/g).map((p, i) => (p.startsWith('**') && p.endsWith('**') ? <b key={i}>{p.slice(2, -2)}</b> : <Fragment key={i}>{p.replace(/(^|\s)_([^_]+)_(?=\s|$)/g, '$1$2')}</Fragment>));
}
export function Markdown({ text }) {
  const blocks = [];
  let list = null;
  (text || '').split('\n').forEach((raw, i) => {
    const line = raw.trimEnd();
    const bullet = line.match(/^\s*[-*•]\s+(.*)$/) || line.match(/^\s*\d+[.)]\s+(.*)$/);
    if (bullet) {
      if (!list) { list = []; blocks.push({ list }); }
      list.push(bullet[1]);
      return;
    }
    list = null;
    const h = line.match(/^(#{1,4})\s+(.*)$/);
    if (h) blocks.push({ h: h[2], key: i });
    else if (line.trim()) blocks.push({ p: line, key: i });
  });
  return (
    <div style={{ fontSize: 14, lineHeight: 1.6 }}>
      {blocks.map((b, i) => (b.list ? (
        <ul key={i} style={{ margin: '4px 0 8px 18px', padding: 0 }}>{b.list.map((x, j) => <li key={j}>{inline(x)}</li>)}</ul>
      ) : b.h ? <h4 key={i} style={{ margin: '14px 0 4px', color: AMBER }}>{inline(b.h)}</h4> : <p key={i} style={{ margin: '4px 0' }}>{inline(b.p)}</p>))}
    </div>
  );
}

function dayForClaude(d) {
  const s = d.summary;
  const lines = [`My trading day ${d.day} (UTC): ${s.orders} trade(s), ${s.wins} won, ${s.losses} lost, ${s.breakeven} breakeven, ${signed(s.total_r)}R, ${money(s.pnl)}. Rules followed on ${s.rules_followed}, broken on ${s.rules_broken}.`];
  for (const o of d.orders) {
    lines.push(`- ${o.open_time?.slice(11, 16)} ${o.side} ${o.symbol} @ ${o.entry} SL ${o.sl}, ${o.n_tps} TP(s), grade ${o.grade || '-'}, confirmations: ${o.confirmations.join(', ') || 'none'}`
      + `${o.key_confirmation ? `, most important: ${o.key_confirmation}` : ''}${o.weak_confirmation ? `, least: ${o.weak_confirmation}` : ''}`
      + `; rules missed: ${o.rules_missed.join(', ') || 'none'}; result ${o.outcome} ${o.r == null ? 'open' : `${signed(o.r)}R`}`
      + `${o.entry_reason ? `; why I took it: ${o.entry_reason}` : ''}${o.exit_reason ? `; why I exited: ${o.exit_reason}` : ''}${o.loss_reason ? `; what went wrong: ${o.loss_reason}` : ''}`);
  }
  if (d.news?.length) lines.push(`News: ${d.news.map((n) => `${n.time} ${n.title}`).join('; ')}`);
  if (d.trader_notes) lines.push(`My notes: ${d.trader_notes}`);
  if (d.review) lines.push('', 'Your review on the page:', d.review);
  lines.push('', 'Let\'s go through this day: what I did right and wrong, and what to do better.');
  return lines.join('\n');
}

export default function Debrief() {
  const qc = useQueryClient();
  const [day, setDay] = useState(today());
  const [notes, setNotes] = useState(null);
  const [say, setSay] = useState('');
  const [busy, setBusy] = useState(null);
  const [err, setErr] = useState(null);
  const narrow = useNarrow();
  const { data: days = [] } = useQuery({ queryKey: qk('ww-debrief', 'days'), queryFn: () => wickwall.debriefDays().then((r) => r.data), refetchInterval: 120000 });
  const { data: d, isFetching } = useQuery({ queryKey: qk('ww-debrief', day), queryFn: () => wickwall.debrief(day).then((r) => r.data), refetchInterval: 60000 });
  const list = useMemo(() => (days.some((x) => x.day === today()) ? days : [{ day: today(), orders: 0, total_r: 0, reviewed: false }, ...days]), [days]);
  const refresh = () => { qc.invalidateQueries({ queryKey: qk('ww-debrief') }); };
  const run = async (what, fn) => {
    setBusy(what); setErr(null);
    try { await fn(); refresh(); } catch (e) { setErr(errText(e)); }
    setBusy(null);
  };
  const pick = (x) => { setDay(x); setNotes(null); setSay(''); };
  const s = d?.summary;
  const noteVal = notes ?? d?.trader_notes ?? '';

  return (
    <div style={{ display: 'grid', gridTemplateColumns: narrow ? 'minmax(0, 1fr)' : '190px minmax(0, 1fr)', gap: 16, alignItems: 'start' }}>
      {narrow ? (
        <div style={{ display: 'flex', gap: 6 }}>
          <select value={day} onChange={(e) => pick(e.target.value)} style={{ ...input, flex: 1, minWidth: 0 }}>
            {list.map((x) => <option key={x.day} value={x.day}>{dayName(x.day)}{x.orders ? ` · ${signed(x.total_r)}R · ${x.orders} trade(s)` : ''}{x.reviewed ? ' ✓' : ''}</option>)}
          </select>
          <input type="date" value={day} onChange={(e) => e.target.value && pick(e.target.value)} style={{ ...input, width: 128, flexShrink: 0 }} />
        </div>
      ) : (
      <div className="card" style={{ margin: 0, padding: 8, maxHeight: 900, overflowY: 'auto' }}>
        <div style={{ ...muted, fontSize: 12, padding: '4px 6px' }}>Trading days (UTC)</div>
        {list.map((x) => (
          <button key={x.day} onClick={() => pick(x.day)} className="btn btn-sm"
                  style={{ width: '100%', justifyContent: 'space-between', display: 'flex', marginBottom: 4, background: x.day === day ? 'var(--bg-tertiary)' : 'transparent',
                           border: x.day === day ? '1px solid var(--border)' : '1px solid transparent', color: 'var(--text-primary)' }}>
            <span>{dayName(x.day)}{x.reviewed ? ' ✓' : ''}</span>
            <span style={{ color: x.orders ? (x.total_r >= 0 ? GREEN : RED) : '#64748b', fontSize: 12 }}>{x.orders ? `${signed(x.total_r)}R · ${x.orders}` : '—'}</span>
          </button>
        ))}
        <input type="date" value={day} onChange={(e) => e.target.value && pick(e.target.value)} style={{ ...input, width: '100%', marginTop: 6 }} />
      </div>
      )}

      <div>
        {!d ? <Loader2 className="spin" size={18} /> : (
          <>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, flexWrap: 'wrap', marginBottom: 10 }}>
              <h3 style={{ margin: 0, display: 'flex', gap: 8, alignItems: 'center' }}><CalendarDays size={18} /> {dayName(d.day)} {d.day.slice(0, 4)}
                {isFetching && <Loader2 size={14} className="spin" />}</h3>
              <div style={{ display: 'flex', gap: 6 }}>
                <button className="btn btn-sm btn-secondary" onClick={() => copyText(dayForClaude(d))} title="Paste it to Claude in chat to go through the day together"><Copy size={13} /> Copy day for Claude</button>
                <button className="btn btn-sm btn-primary" disabled={busy === 'write'} onClick={() => run('write', () => wickwall.writeDebrief(d.day))}>
                  {busy === 'write' ? <Loader2 size={13} className="spin" /> : d.review ? <RefreshCw size={13} /> : <Sparkles size={13} />} {d.review ? 'Rewrite review' : 'Write review now'}</button>
              </div>
            </div>
            {err && <p style={{ color: RED }}>{err}</p>}

            <div className="metrics-grid" style={{ marginBottom: 12 }}>
              {[['Trades', s.orders], ['Won / lost / BE', `${s.wins} / ${s.losses} / ${s.breakeven}`], ['Total', `${signed(s.total_r)}R`], ['P/L', money(s.pnl)],
                ['Rules followed', s.closed ? `${s.rules_followed}/${s.closed}` : '—'], ['Closed by hand', s.hand_closes], ['Avg confirmations', s.avg_confirmations ?? '—']]
                .map(([l, v]) => <div key={l} className="metric-card"><div className="metric-label">{l}</div><div className="metric-value" style={{ fontSize: 19 }}>{v}</div></div>)}
            </div>

            {d.orders.length > 0 && (
              <div className="card" style={{ marginBottom: 12, overflowX: 'auto' }}>
                <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 13, minWidth: 900 }}>
                  <thead><tr style={muted}>{['Time', 'Trade', 'TPs', 'Confirmations', 'Rules', 'Result', 'Why you took it', 'Why you exited', 'What went wrong'].map((h) => <th key={h} style={{ textAlign: 'left', padding: 6 }}>{h}</th>)}</tr></thead>
                  <tbody>
                    {d.orders.map((o) => (
                      <tr key={o.id} style={{ borderTop: '1px solid var(--border)', verticalAlign: 'top' }}>
                        <td style={{ padding: 6 }}>{o.open_time?.slice(11, 16)}</td>
                        <td><b style={{ color: o.side === 'BUY' ? GREEN : RED }}>{o.side}</b> {o.symbol}<div style={muted}>{o.lots} lots{o.grade ? ` · ${o.grade}` : ''}</div></td>
                        <td>{o.n_tps}</td>
                        <td style={{ fontSize: 12.5 }}>{o.n_confirmations}{o.key_confirmation ? <div>★ {o.key_confirmation}</div> : null}{o.weak_confirmation ? <div style={muted}>◌ {o.weak_confirmation}</div> : null}</td>
                        <td style={{ color: o.rules_followed ? GREEN : o.rules_followed === false ? RED : undefined, fontSize: 12.5 }}>
                          {o.rules_followed == null ? '—' : o.rules_followed ? 'followed' : `broken: ${o.rules_missed.join(', ')}`}</td>
                        <td style={{ whiteSpace: 'nowrap' }}><b style={{ color: (o.r ?? 0) >= 0 ? GREEN : RED }}>{o.r == null ? 'open' : `${signed(o.r)}R`}</b><div style={muted}>{o.outcome} · {money(o.pnl)}</div></td>
                        <td style={{ fontSize: 12.5, maxWidth: 220 }}>{o.entry_reason || <span style={{ color: AMBER }}>add it in the Journal</span>}</td>
                        <td style={{ fontSize: 12.5, maxWidth: 200 }}>{o.exit_reason || (o.hand_close ? <span style={{ color: AMBER }}>closed by hand: why?</span> : '—')}</td>
                        <td style={{ fontSize: 12.5, maxWidth: 200 }}>{o.loss_reason || (o.r != null && o.r < 0 ? <span style={{ color: AMBER }}>add it in the Journal</span> : '—')}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}

            <div style={{ display: 'grid', gridTemplateColumns: narrow ? 'minmax(0, 1fr)' : 'minmax(0, 1.6fr) minmax(260px, 1fr)', gap: 12, alignItems: 'start' }}>
              <div className="card" style={{ margin: 0 }}>
                <h4 style={{ margin: '0 0 6px', display: 'flex', gap: 6, alignItems: 'center' }}><Sparkles size={15} /> Claude's review
                  {d.written_at && <span style={{ ...muted, fontWeight: 400, fontSize: 12 }}>· written {when(d.written_at)}</span>}</h4>
                {d.review ? <Markdown text={d.review} /> : (
                  <p style={muted}>{d.orders.length ? 'Not written yet. It is written after the close (the time is at the top of the page), or press “Write review now”. Add your notes first and Claude will take them into account.'
                    : 'No trades on this day. You can still write notes, or ask for a review of the market.'}</p>)}
              </div>
              <div>
                <div className="card" style={{ margin: '0 0 12px' }}>
                  <h4 style={{ margin: '0 0 6px' }}>What moved the market</h4>
                  {(d.market || []).map((m) => (
                    <div key={m.symbol} style={{ fontSize: 13, padding: '3px 0' }}>
                      <b>{m.label || m.symbol}</b>{' '}
                      {m.change_pct != null ? <span style={{ color: m.change_pct >= 0 ? GREEN : RED }}>{signed(m.change_pct)}%</span> : <span style={muted}>no candle</span>}
                      {m.high != null && <span style={muted}> · range {m.low}–{m.high}</span>}
                      {m.flow && <div style={{ ...muted, fontSize: 12 }}>order flow: {m.flow.delta > 0 ? 'net buying' : 'net selling'} ({signed(m.flow.delta, 0)}), buyers led {m.flow.buyers_hours}h, sellers {m.flow.sellers_hours}h{m.symbol === 'USDX' ? ' (dollars)' : ''}</div>}
                    </div>
                  ))}
                  <div style={{ marginTop: 6, fontSize: 13 }}><b>High-impact US news (UTC)</b>
                    {(d.news || []).length ? d.news.map((n, i) => <div key={i}>{n.time} {n.title}{n.forecast ? <span style={muted}> · f {n.forecast} p {n.previous}</span> : null}</div>) : <div style={muted}>none</div>}
                  </div>
                </div>
                <div className="card" style={{ margin: 0 }}>
                  <h4 style={{ margin: '0 0 6px' }}>Your notes on the day</h4>
                  <textarea rows={5} value={noteVal} onChange={(e) => setNotes(e.target.value)} style={{ ...input, width: '100%', resize: 'vertical' }}
                            placeholder="What you saw, how you felt, why you did what you did. Claude reads this when it writes the review." />
                  <button className="btn btn-sm btn-secondary" style={{ marginTop: 6 }} disabled={busy === 'notes' || notes == null}
                          onClick={() => run('notes', async () => { await wickwall.debriefNotes(d.day, noteVal); setNotes(null); })}>
                    {busy === 'notes' ? <Loader2 size={13} className="spin" /> : 'Save notes'}</button>
                </div>
              </div>
            </div>

            <div className="card" style={{ marginTop: 12 }}>
              <h4 style={{ margin: '0 0 8px', display: 'flex', gap: 6, alignItems: 'center' }}><MessageSquare size={15} /> Discuss the day with Claude</h4>
              {(d.thread || []).map((m) => (
                <div key={m.id} style={{ padding: '6px 10px', margin: '4px 0', borderRadius: 8, background: m.author === 'claude' ? 'var(--bg-tertiary)' : 'transparent',
                                         border: m.author === 'claude' ? 'none' : '1px solid var(--border)' }}>
                  <div style={{ ...muted, fontSize: 11.5 }}>{m.author === 'claude' ? 'Claude' : 'You'} · {when(m.time)}</div>
                  {m.author === 'claude' ? <Markdown text={m.body} /> : <div style={{ fontSize: 14, whiteSpace: 'pre-wrap' }}>{m.body}</div>}
                </div>
              ))}
              <div style={{ display: 'flex', gap: 6, marginTop: 6 }}>
                <textarea rows={2} value={say} onChange={(e) => setSay(e.target.value)} style={{ ...input, flex: 1, resize: 'vertical' }}
                          placeholder="e.g. Why do you say the second sell broke the rules? I saw sellers absorbing at the zone." />
                <button className="btn btn-primary" disabled={!say.trim() || busy === 'say'}
                        onClick={() => run('say', async () => { await wickwall.debriefThread(d.day, say.trim()); setSay(''); })}>
                  {busy === 'say' ? <Loader2 size={14} className="spin" /> : <Send size={14} />}</button>
              </div>
            </div>
          </>
        )}
      </div>
    </div>
  );
}
