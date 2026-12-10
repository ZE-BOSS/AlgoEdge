/**
 * Portfolio Report — every strategy slot and copy-trading channel you choose, on ONE balance, over any period
 * (up to about a year): day by day, week by week and month by month, with drawdown, per-source results and
 * every trade, under five ways of sizing the same trades, and the same report as a PDF.
 *
 * Server: backend/api/routes/portfolio_report.py, backend/backtester/portfolio_report*.py.
 */
import React, { useEffect, useMemo, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { PieChart, Play, Download, Trash2, FileText, Loader2 } from 'lucide-react';
import {
  ResponsiveContainer, LineChart, Line, XAxis, YAxis, Tooltip, CartesianGrid, Legend, AreaChart, Area, BarChart, Bar, Cell,
  ReferenceLine,
} from 'recharts';
import { portfolioReport, copytrade, getBacktests } from '../services/api';
import PortfolioMoney from '../components/PortfolioMoney';

const VCOLOR = { N: '#8b949e', A: '#58a6ff', B: '#3fb68b', C: '#d29922', D: '#bc8cff' };
const VNAME = {
  N: 'N · as set, no compounding', A: 'A · as set, compounding', B: 'B · balanced',
  C: 'C · balanced, profitable only', D: 'D · walk-forward',
};
const money = (v) => {
  if (v == null || Number.isNaN(v)) return '—';
  const a = Math.abs(v); const s = v < 0 ? '−' : '';
  if (a >= 1e9) return `${s}$${(a / 1e9).toFixed(1)}B`;
  if (a >= 1e6) return `${s}$${(a / 1e6).toFixed(2)}M`;
  return `${s}$${a.toLocaleString('en-US', { maximumFractionDigits: 0 })}`;
};
const pct = (v, d = 1) => (v == null ? '—' : `${v > 0 ? '+' : ''}${Number(v).toLocaleString('en-US', { maximumFractionDigits: d, minimumFractionDigits: d })}%`);
const rr = (v, d = 2) => (v == null ? '—' : `${v > 0 ? '+' : ''}${Number(v).toFixed(d)}`);
const tone = (v) => (v == null ? undefined : v > 0 ? '#3fb68b' : v < 0 ? '#f85149' : undefined);
const monthName = (m) => new Date(`${m}-01T00:00:00Z`).toLocaleString('en-GB', { month: 'short', year: '2-digit', timeZone: 'UTC' });
const download = (blob, name) => {
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url; a.download = name; document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 5000);
};

const th = { padding: '6px 10px', textAlign: 'right', whiteSpace: 'nowrap', color: 'var(--text-secondary, #8b949e)', fontWeight: 500, borderBottom: '1px solid var(--border, #30363d)', position: 'sticky', top: 0, background: 'var(--bg-secondary, #161b22)' };
const td = { padding: '5px 10px', textAlign: 'right', whiteSpace: 'nowrap', borderBottom: '1px solid var(--border, #21262d)', fontVariantNumeric: 'tabular-nums' };
const first = { textAlign: 'left', position: 'sticky', left: 0, background: 'var(--bg-primary, #0d1117)' };

function Table({ head, rows, maxHeight = 420 }) {
  return (
    <div style={{ overflow: 'auto', maxHeight, border: '1px solid var(--border, #30363d)', borderRadius: 8 }}>
      <table style={{ borderCollapse: 'collapse', width: '100%', fontSize: 13 }}>
        <thead><tr>{head.map((h, i) => <th key={i} style={i === 0 ? { ...th, ...first, zIndex: 1 } : th}>{h}</th>)}</tr></thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i}>
              {r.map((c, j) => {
                const cell = c && typeof c === 'object' && !React.isValidElement(c) ? c : { v: c };
                return <td key={j} style={{ ...td, ...(j === 0 ? first : {}), color: cell.c }}>{cell.v}</td>;
              })}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Section({ title, note, children, right }) {
  return (
    <div className="card" style={{ marginBottom: 16 }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'baseline', gap: 12, flexWrap: 'wrap' }}>
        <h3 className="card-title" style={{ margin: 0 }}>{title}</h3>
        {right}
      </div>
      {note && <p style={{ color: 'var(--text-secondary, #8b949e)', fontSize: 14, lineHeight: 1.5, margin: '6px 0 12px', maxWidth: 1000 }}>{note}</p>}
      {children}
    </div>
  );
}

const KIND_COLOR = { Strategy: '#58a6ff', 'Copy channel': '#bc8cff', News: '#d29922', Scalper: '#3fb68b' };

function SourceCard({ color, title, on, setOn, label, count, children }) {
  return (
    <div style={{ border: '1px solid var(--border, #30363d)', borderLeft: `4px solid ${color}`, borderRadius: 8, padding: 10, opacity: on ? 1 : 0.7 }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
        <b style={{ color }}>{title}</b>{count && <span style={{ fontSize: 12, color: 'var(--text-secondary, #8b949e)' }}>{count}</span>}
      </div>
      <label style={{ fontSize: 13, display: 'block', marginBottom: 6 }}><input type="checkbox" checked={on} onChange={(e) => setOn(e.target.checked)} /> {label}</label>
      <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>{children}</div>
    </div>
  );
}

function RunForm({ onStarted }) {
  const year = new Date().getUTCFullYear();
  const [start, setStart] = useState(`${year}-01-01`);
  const [end, setEnd] = useState('');
  const [balance, setBalance] = useState(10000);
  const [targetDd, setTargetDd] = useState(20);
  const [slots, setSlots] = useState(true);
  const [useChannels, setUseChannels] = useState(true);
  const [picked, setPicked] = useState(null);       // null = every enabled channel
  const [saved, setSaved] = useState([]);
  const [title, setTitle] = useState('');
  const [scale, setScale] = useState(0.1);
  const [useNews, setUseNews] = useState(false);
  const [newsRisk, setNewsRisk] = useState('');
  const [useScalper, setUseScalper] = useState(false);
  const [scalperLot, setScalperLot] = useState('');
  const [err, setErr] = useState('');
  const [busy, setBusy] = useState(false);
  const { data: chData } = useQuery({ queryKey: ['ct-channels'], queryFn: () => copytrade.channels().then((r) => r.data) });
  const { data: bts } = useQuery({ queryKey: ['backtests'], queryFn: () => getBacktests().then((r) => r.data) });
  const chans = chData?.channels || chData || [];
  const enabledIds = chans.filter((c) => c.enabled).map((c) => c.id);
  const chosen = picked ?? enabledIds;
  const toggle = (id) => setPicked((p) => { const cur = p ?? enabledIds; return cur.includes(id) ? cur.filter((x) => x !== id) : [...cur, id]; });
  const go = async () => {
    setErr(''); setBusy(true);
    try {
      const r = await portfolioReport.run({
        start, end: end || null, balance: +balance, target_dd: +targetDd, include_slots: slots,
        include_channels: useChannels && chosen.length > 0, channel_ids: chosen, strategy_backtest_ids: saved, title, scale: +scale,
        include_news: useNews, include_scalper: useScalper, news_risk_pct: newsRisk === '' ? null : +newsRisk,
        scalper_lot: scalperLot === '' ? null : +scalperLot,
      });
      onStarted(r.data.job_id);
    } catch (e) {
      setErr(e?.response?.data?.detail || e?.message || String(e));
    }
    setBusy(false);
  };
  const lbl = { display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12, color: 'var(--text-secondary, #8b949e)' };
  const inp = { padding: '6px 8px', background: 'var(--bg-primary, #0d1117)', color: 'inherit', border: '1px solid var(--border, #30363d)', borderRadius: 6 };
  return (
    <Section title="New portfolio report" note="Pick the sources (each type has its own colour on the report). Runs your enabled strategy slots through the Backtester with your saved Settings (the account's risk settings plus each slot's own overrides), replays your copy channels with the copy defaults plus each channel's overrides (legs, split, stops, entry rules), checks every fill and target against the market, and puts every trade on one balance sized with the broker's lot rules. Channels with a shorter history start from their first signal; prices before the last ~10 weeks use 5-minute bars.">
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: 12, marginBottom: 12 }}>
        <label style={lbl}>From<input type="date" value={start} onChange={(e) => setStart(e.target.value)} style={inp} /></label>
        <label style={lbl}>To (blank = now)<input type="date" value={end} onChange={(e) => setEnd(e.target.value)} style={inp} /></label>
        <label style={lbl}>Start balance ($)<input type="number" value={balance} onChange={(e) => setBalance(e.target.value)} style={inp} /></label>
        <label style={lbl}>Balanced versions: worst fall (%)<input type="number" value={targetDd} onChange={(e) => setTargetDd(e.target.value)} style={inp} /></label>
        <label style={lbl}>Scaled view: risk ×<input type="number" step="0.05" value={scale} onChange={(e) => setScale(e.target.value)} style={inp} /></label>
        <label style={lbl}>Title (optional)<input value={title} onChange={(e) => setTitle(e.target.value)} style={inp} /></label>
      </div>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(260px, 1fr))', gap: 12, marginBottom: 12 }}>
        <SourceCard color={KIND_COLOR.Strategy} title="Strategies" on={slots} setOn={setSlots}
                    label="My enabled strategy slots (run now)" count={saved.length ? `+ ${saved.length} saved` : ''}>
          <details>
            <summary style={{ cursor: 'pointer', fontSize: 12.5 }}>Add saved backtests ({saved.length} chosen)</summary>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 4, maxHeight: 180, overflow: 'auto', marginTop: 6, fontSize: 12 }}>
              {(bts || []).map((b) => (
                <label key={b.id}>
                  <input type="checkbox" checked={saved.includes(b.id)} onChange={() => setSaved((x) => (x.includes(b.id) ? x.filter((y) => y !== b.id) : [...x, b.id]))} />
                  {' '}{b.title || `${b.strategy_id} ${b.symbol}`} · {String(b.created_at || '').slice(0, 10)} · {b.total_trades} trades
                </label>
              ))}
              {!(bts || []).length && <span style={{ color: 'var(--text-secondary, #8b949e)' }}>No saved backtests.</span>}
            </div>
          </details>
        </SourceCard>
        <SourceCard color={KIND_COLOR['Copy channel']} title="Copy trading" on={useChannels} setOn={setUseChannels}
                    label="Copy-trading channels" count={`${chosen.length} of ${chans.length}`}>
          {useChannels && (
            <>
              <div style={{ display: 'flex', gap: 6, marginBottom: 6 }}>
                <button className="btn btn-sm btn-secondary" onClick={() => setPicked(chans.map((c) => c.id))}>All</button>
                <button className="btn btn-sm btn-secondary" onClick={() => setPicked([])}>None</button>
                <button className="btn btn-sm btn-secondary" onClick={() => setPicked(null)}>Enabled only</button>
              </div>
              <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', maxHeight: 150, overflow: 'auto' }}>
                {chans.map((c) => (
                  <label key={c.id} className={`badge ${chosen.includes(c.id) ? 'badge-blue' : ''}`} style={{ cursor: 'pointer', padding: '3px 7px', fontSize: 12 }}>
                    <input type="checkbox" checked={chosen.includes(c.id)} onChange={() => toggle(c.id)} style={{ marginRight: 5 }} />
                    {c.title}{c.enabled ? '' : ' (off)'}
                  </label>
                ))}
                {!chans.length && <span style={{ fontSize: 12, color: 'var(--text-secondary, #8b949e)' }}>No channels on this server.</span>}
              </div>
            </>
          )}
        </SourceCard>
        <SourceCard color={KIND_COLOR.News} title="News trading" on={useNews} setOn={setUseNews}
                    label="Every past release in the period, saved settings">
          {useNews && <label style={lbl}>Account share at risk (%, blank = saved)<input type="number" value={newsRisk} onChange={(e) => setNewsRisk(e.target.value)} style={inp} /></label>}
        </SourceCard>
        <SourceCard color={KIND_COLOR.Scalper} title="Scalping bot" on={useScalper} setOn={setUseScalper}
                    label="On this server's ticks, last 120 days of the period at most">
          {useScalper && <label style={lbl}>Lot per level (blank = saved)<input type="number" step="0.01" value={scalperLot} onChange={(e) => setScalperLot(e.target.value)} style={inp} /></label>}
          {useScalper && useNews && <span style={{ fontSize: 12, color: 'var(--text-secondary, #8b949e)' }}>Stands aside around each release, as it does live on the shared news account.</span>}
        </SourceCard>
      </div>
      <button className="btn btn-primary" onClick={go} disabled={busy}>
        {busy ? <Loader2 size={14} className="spin" /> : <Play size={14} />} Run portfolio report
      </button>
      {err && <p style={{ color: '#f85149', fontSize: 12, marginTop: 8 }}>{err}</p>}
    </Section>
  );
}

function Kpis({ m }) {
  const items = [
    ['End balance', money(m.end)], ['Return', pct(m.return_pct)], ['Worst fall', `${m.max_dd_pct}%`], ['Worst fall $', money(m.max_dd_usd)],
    ['Days under a high', m.longest_dd_days], ['Best day', pct(m.best_day_pct)], ['Worst day', pct(m.worst_day_pct)],
    ['Losing days', `${m.losing_days}/${m.trading_days}`], ['Calmar', m.calmar >= 1e5 ? 'n/m' : m.calmar], ['Sharpe', m.sharpe_daily_ann],
    ['Sortino', m.sortino_daily_ann], ['Most open at once', m.max_concurrent], ['Peak risk open', `${m.max_concurrent_risk_pct}%`], ['Trades', m.trades],
  ];
  return (
    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(130px, 1fr))', gap: 8 }}>
      {items.map(([k, v]) => (
        <div key={k} className="metric-card" style={{ padding: 10 }}>
          <div className="metric-label" style={{ fontSize: 11 }}>{k}</div>
          <div className="metric-value" style={{ fontSize: 18 }}>{v ?? '—'}</div>
        </div>
      ))}
    </div>
  );
}

function ReportView({ rep, onPdf, onCsv, pdfBusy }) {
  const V = rep.versions || {};
  const keys = Object.keys(V);
  const [vk, setVk] = useState(keys.includes('N') ? 'N' : keys[0]);
  const [logScale, setLogScale] = useState(true);
  const [dayPage, setDayPage] = useState(0);
  const [tradeSrc, setTradeSrc] = useState('');
  const [tradePage, setTradePage] = useState(0);
  const [sortKey, setSortKey] = useState('net_r');
  useEffect(() => { setVk(keys.includes('N') ? 'N' : keys[0]); }, [rep.id]); // eslint-disable-line react-hooks/exhaustive-deps
  const v = V[vk] || {};
  const m = v.metrics || {};
  const drawn = keys.filter((k) => (V[k].series?.days || []).length);
  const equity = useMemo(() => {
    const byDay = {};
    drawn.forEach((k) => (V[k].series.days || []).forEach(([d, e]) => { (byDay[d] = byDay[d] || { d })[k] = e; }));
    return Object.values(byDay).sort((a, b) => (a.d < b.d ? -1 : 1));
  }, [rep.id]); // eslint-disable-line react-hooks/exhaustive-deps
  const days = v.series?.days || [];
  const dpct = v.series?.daily_pct || [];
  const dd = days.map(([d, , x]) => ({ d, dd: -x }));
  const daily = days.map(([d, e], i) => ({ d, e, p: dpct[i] }));
  const months = [...new Set(keys.flatMap((k) => Object.keys(V[k].series?.months_pct || {})))].sort();
  const weeks = Object.entries(v.series?.weeks_pct || {}).map(([w, x]) => ({ w, x }));
  const dailyRows = rep.daily || [];
  const dusd = v.series?.daily_usd || [];
  const dmap = Object.fromEntries(days.map(([d, e, x], i) => [d, { e, x, p: dpct[i], u: dusd[i] }]));
  const srcs = [...(rep.sources || [])].sort((a, b) => (b[sortKey] ?? -1e9) - (a[sortKey] ?? -1e9));
  const trades = (rep.trades || []).filter((t) => !tradeSrc || t.source === tradeSrc);
  const PAGE = 100;
  const sortable = (k, label) => <span style={{ cursor: 'pointer', textDecoration: sortKey === k ? 'underline' : 'none' }} onClick={() => setSortKey(k)}>{label}</span>;

  return (
    <div>
      <Section
        title={rep.title}
        note={`${rep.start} → ${rep.end} UTC · start balance ${money(rep.balance)} · ${rep.sources?.length} sources · ${rep.all?.trades} trades · ${rr(rep.all?.net_r)}R · win ${rep.all?.win_rate}% · profit factor ${rep.all?.pf}`}
        right={(
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
            <button className="btn btn-secondary btn-sm" onClick={() => onPdf(true)} disabled={pdfBusy}><FileText size={13} /> PDF</button>
            <button className="btn btn-secondary btn-sm" onClick={() => onPdf(false)} disabled={pdfBusy}><FileText size={13} /> PDF without trade list</button>
            <button className="btn btn-secondary btn-sm" onClick={onCsv}><Download size={13} /> Trades CSV</button>
          </div>
        )}
      >
        <ul style={{ fontSize: 12, color: 'var(--text-secondary, #8b949e)', margin: '0 0 12px', paddingLeft: 18 }}>
          {(rep.notes || []).map((n, i) => <li key={i}>{n}</li>)}
        </ul>
        <div className="filter-tabs" style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 12 }}>
          {keys.map((k) => (
            <button key={k} className={`btn btn-sm ${k === vk ? 'btn-primary' : 'btn-secondary'}`} onClick={() => setVk(k)}>{VNAME[k] || k}</button>
          ))}
        </div>
        <p style={{ fontSize: 12, color: 'var(--text-secondary, #8b949e)', margin: '0 0 10px' }}>{v.label}{v.after_split ? ` · after ${rep.split} (sizing fixed before it): ${pct(v.after_split.return_pct)}, worst fall ${v.after_split.max_dd_pct}%, ${v.after_split.trades} trades` : ''}</p>
        <Kpis m={m} />
      </Section>

      <Section title="Balance, day by day" right={<label style={{ fontSize: 12 }}><input type="checkbox" checked={logScale} onChange={(e) => setLogScale(e.target.checked)} /> log scale</label>}>
        <div style={{ height: 320 }}>
          <ResponsiveContainer>
            <LineChart data={equity}>
              <CartesianGrid stroke="#21262d" />
              <XAxis dataKey="d" tick={{ fontSize: 11 }} minTickGap={40} />
              <YAxis scale={logScale ? 'log' : 'auto'} domain={['auto', 'auto']} tickFormatter={money} tick={{ fontSize: 11 }} width={70} allowDataOverflow />
              <Tooltip formatter={(x, k) => [money(x), VNAME[k] || k]} contentStyle={{ background: '#161b22', border: '1px solid #30363d' }} />
              <Legend formatter={(k) => VNAME[k] || k} />
              {drawn.map((k) => <Line key={k} dataKey={k} dot={false} stroke={VCOLOR[k]} strokeWidth={k === vk ? 2.5 : 1.2} isAnimationActive={false} />)}
            </LineChart>
          </ResponsiveContainer>
        </div>
      </Section>

      {days.length > 0 && (
        <Section title={`Drawdown from the running high · ${VNAME[vk]}`}>
          <div style={{ height: 200 }}>
            <ResponsiveContainer>
              <AreaChart data={dd}>
                <CartesianGrid stroke="#21262d" />
                <XAxis dataKey="d" tick={{ fontSize: 11 }} minTickGap={40} />
                <YAxis tickFormatter={(x) => `${x}%`} tick={{ fontSize: 11 }} width={50} />
                <Tooltip formatter={(x) => [`${x}%`, 'below the high']} contentStyle={{ background: '#161b22', border: '1px solid #30363d' }} />
                <Area dataKey="dd" stroke="#f85149" fill="#f8514933" isAnimationActive={false} />
              </AreaChart>
            </ResponsiveContainer>
          </div>
        </Section>
      )}

      <Section title="Monthly returns" note="Each month's change as a % of the balance at the start of that month.">
        <Table head={['Month', `Profit · ${vk}`, ...keys.map((k) => VNAME[k] || k)]}
          rows={months.map((mo) => { const u = V[vk].series?.months_usd?.[mo]; return [monthName(mo), { v: u == null ? '—' : money(u), c: tone(u) }, ...keys.map((k) => { const x = V[k].series?.months_pct?.[mo]; return { v: pct(x), c: tone(x) }; })]; })} />
        <div style={{ height: 220, marginTop: 12 }}>
          <ResponsiveContainer>
            <BarChart data={months.map((mo) => ({ mo: monthName(mo), x: V[vk].series?.months_pct?.[mo] ?? 0 }))}>
              <CartesianGrid stroke="#21262d" />
              <XAxis dataKey="mo" tick={{ fontSize: 11 }} />
              <YAxis tickFormatter={(x) => `${x}%`} tick={{ fontSize: 11 }} width={60} />
              <ReferenceLine y={0} stroke="#8b949e" />
              <Tooltip formatter={(x) => [pct(x), VNAME[vk]]} contentStyle={{ background: '#161b22', border: '1px solid #30363d' }} />
              <Bar dataKey="x" isAnimationActive={false}>{months.map((mo, i) => <Cell key={i} fill={(V[vk].series?.months_pct?.[mo] ?? 0) >= 0 ? '#3fb68b' : '#f85149'} />)}</Bar>
            </BarChart>
          </ResponsiveContainer>
        </div>
      </Section>

      <Section title={`Weekly returns · ${VNAME[vk]}`}>
        <div style={{ height: 220 }}>
          <ResponsiveContainer>
            <BarChart data={weeks}>
              <CartesianGrid stroke="#21262d" />
              <XAxis dataKey="w" tick={{ fontSize: 10 }} minTickGap={20} />
              <YAxis tickFormatter={(x) => `${x}%`} tick={{ fontSize: 11 }} width={60} />
              <ReferenceLine y={0} stroke="#8b949e" />
              <Tooltip formatter={(x) => [pct(x, 2), 'week']} contentStyle={{ background: '#161b22', border: '1px solid #30363d' }} />
              <Bar dataKey="x" isAnimationActive={false}>{weeks.map((w, i) => <Cell key={i} fill={w.x >= 0 ? '#3fb68b' : '#f85149'} />)}</Bar>
            </BarChart>
          </ResponsiveContainer>
        </div>
        <details><summary style={{ cursor: 'pointer', fontSize: 13, margin: '8px 0' }}>Weekly table, every version</summary>
          <Table head={['ISO week', ...keys.map((k) => VNAME[k] || k)]}
            rows={Object.keys(v.series?.weeks_pct || {}).map((w) => [w, ...keys.map((k) => { const x = V[k].series?.weeks_pct?.[w]; return { v: pct(x, 2), c: tone(x) }; })])} />
        </details>
      </Section>

      <Section title={`Day by day · ${VNAME[vk]}`} note="Trades are counted on the day they closed. R is the sum of their results in units of the risk each took.">
        {daily.length > 0 && (
          <div style={{ height: 200, marginBottom: 12 }}>
            <ResponsiveContainer>
              <BarChart data={daily}>
                <XAxis dataKey="d" tick={{ fontSize: 10 }} minTickGap={40} />
                <YAxis tickFormatter={(x) => `${x}%`} tick={{ fontSize: 11 }} width={50} />
                <ReferenceLine y={0} stroke="#8b949e" />
                <Tooltip formatter={(x) => [pct(x, 2), 'day']} contentStyle={{ background: '#161b22', border: '1px solid #30363d' }} />
                <Bar dataKey="p" isAnimationActive={false}>{daily.map((x, i) => <Cell key={i} fill={(x.p ?? 0) >= 0 ? '#3fb68b' : '#f85149'} />)}</Bar>
              </BarChart>
            </ResponsiveContainer>
          </div>
        )}
        <Table head={['Date', 'Trades', 'Wins', 'Losses', 'Net R', 'Profit', 'Day %', 'Balance', 'Below high']}
          rows={dailyRows.slice(dayPage * PAGE, dayPage * PAGE + PAGE).map((r) => {
            const x = dmap[r.date] || {};
            return [r.date, r.trades, r.wins, r.losses, { v: rr(r.r), c: tone(r.r) }, { v: x.u == null ? '—' : money(x.u), c: tone(x.u) }, { v: pct(x.p, 2), c: tone(x.p) }, money(x.e), x.x != null ? `${x.x}%` : '—'];
          })} />
        <Pager page={dayPage} setPage={setDayPage} total={dailyRows.length} size={PAGE} />
      </Section>

      <Section title="Every source" note="Click a column name to sort. Halves split each source's own trades at the middle of its dates.">
        <div style={{ height: Math.max(200, 26 * srcs.length + 40), marginBottom: 12 }}>
          <ResponsiveContainer>
            <BarChart data={[...(rep.sources || [])].sort((a, b) => (b.net_r ?? 0) - (a.net_r ?? 0))} layout="vertical" margin={{ left: 20 }}>
              <XAxis type="number" tick={{ fontSize: 11 }} />
              <YAxis type="category" dataKey="source" width={260} tick={{ fontSize: 11 }} />
              <ReferenceLine x={0} stroke="#8b949e" />
              <Tooltip formatter={(x) => [`${rr(x)}R`, 'net']} contentStyle={{ background: '#161b22', border: '1px solid #30363d' }} />
              <Bar dataKey="net_r" isAnimationActive={false}>{(rep.sources || []).slice().sort((a, b) => (b.net_r ?? 0) - (a.net_r ?? 0)).map((s, i) => <Cell key={i} fill={(s.net_r ?? 0) >= 0 ? '#3fb68b' : '#f85149'} />)}</Bar>
            </BarChart>
          </ResponsiveContainer>
        </div>
        <Table head={['Source', 'Type', sortable('trades', 'Trades'), sortable('win_rate', 'Win %'), sortable('net_r', 'Net R'), sortable('avg_r', 'R/trade'),
          sortable('pf', 'PF'), sortable('max_dd_r', 'Worst fall R'), 'Win streak', 'Loss streak', 'Best', 'Worst', sortable('first_half_r', '1st half'),
          sortable('second_half_r', '2nd half'), 'Trades/wk', 'Hold h', `${vk} risk`, `${vk} $`]}
          rows={srcs.map((s) => [s.source, s.kind, s.trades, s.win_rate, { v: rr(s.net_r), c: tone(s.net_r) }, { v: rr(s.avg_r, 3), c: tone(s.avg_r) },
            s.pf ?? (s.trades ? 'no loss' : '—'), s.max_dd_r, s.max_win_streak, s.max_loss_streak, rr(s.best_r), rr(s.worst_r),
            { v: rr(s.first_half_r), c: tone(s.first_half_r) }, { v: rr(s.second_half_r), c: tone(s.second_half_r) }, s.trades_per_week, s.avg_hold_h,
            s.risk?.[vk] != null ? `${s.risk[vk]}%` : 'out', { v: money(s.pnl?.[vk]), c: tone(s.pnl?.[vk]) }])} />
      </Section>

      <Section title="Net R per source, month by month">
        <Table head={['Source', ...months.map(monthName), 'Total']}
          rows={(rep.sources || []).map((s) => [s.source, ...months.map((mo) => { const x = s.month_r?.[mo]; return x == null ? '—' : { v: rr(x), c: tone(x) }; }), { v: rr(s.net_r), c: tone(s.net_r) }])} />
        <details><summary style={{ cursor: 'pointer', fontSize: 13, margin: '8px 0' }}>Wins / trades per month</summary>
          <Table head={['Source', ...months.map(monthName)]}
            rows={(rep.sources || []).map((s) => [s.source, ...months.map((mo) => (s.month_trades?.[mo] ? `${s.month_wins?.[mo] || 0}/${s.month_trades[mo]}` : '—'))])} />
        </details>
      </Section>

      <Section title={`Every trade (${trades.length})`} right={(
        <select value={tradeSrc} onChange={(e) => { setTradeSrc(e.target.value); setTradePage(0); }} style={{ padding: 4, background: '#0d1117', color: 'inherit', border: '1px solid #30363d', borderRadius: 6 }}>
          <option value="">All sources</option>
          {(rep.sources || []).map((s) => <option key={s.source} value={s.source}>{s.source}</option>)}
        </select>
      )}>
        <Table head={['Source', 'Symbol', 'Side', 'Entry (UTC)', 'Exit (UTC)', 'R', 'Risk (N)', 'Profit (N)', 'Exit']}
          rows={trades.slice(tradePage * PAGE, tradePage * PAGE + PAGE).map((t) => [t.source, t.symbol || '', t.side || '', t.entry, t.exit, { v: rr(t.r, 3), c: tone(t.r) }, money(t.risk_usd), { v: money(t.pnl_usd), c: tone(t.pnl_usd) }, t.how || ''])} />
        <Pager page={tradePage} setPage={setTradePage} total={trades.length} size={PAGE} />
      </Section>
    </div>
  );
}

function Pager({ page, setPage, total, size }) {
  const pages = Math.ceil(total / size);
  if (pages <= 1) return null;
  return (
    <div style={{ display: 'flex', gap: 8, alignItems: 'center', marginTop: 8, fontSize: 12 }}>
      <button className="btn btn-secondary btn-sm" disabled={page === 0} onClick={() => setPage(page - 1)}>Previous</button>
      <span>Page {page + 1} of {pages}</span>
      <button className="btn btn-secondary btn-sm" disabled={page >= pages - 1} onClick={() => setPage(page + 1)}>Next</button>
    </div>
  );
}

export default function PortfolioReport() {
  const qc = useQueryClient();
  const [job, setJob] = useState(null);
  const [jobState, setJobState] = useState(null);
  const [rid, setRid] = useState(null);
  const [pdfBusy, setPdfBusy] = useState(false);
  const { data: list } = useQuery({ queryKey: ['pf-reports'], queryFn: () => portfolioReport.list().then((r) => r.data.reports) });
  const { data: rep, isFetching } = useQuery({
    queryKey: ['pf-report', rid], queryFn: () => portfolioReport.get(rid).then((r) => r.data), enabled: !!rid,
  });
  useEffect(() => { if (!rid && list?.length) setRid(list[0].id); }, [list]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!job) return undefined;
    const t = setInterval(async () => {
      try {
        const r = await portfolioReport.job(job);
        setJobState(r.data);
        if (r.data.status !== 'running') {
          clearInterval(t);
          setJob(null);
          qc.invalidateQueries({ queryKey: ['pf-reports'] });
          if (r.data.report_id) setRid(r.data.report_id);
        }
      } catch (e) { clearInterval(t); setJob(null); }
    }, 3000);
    return () => clearInterval(t);
  }, [job, qc]);
  const onPdf = async (withTrades) => {
    setPdfBusy(true);
    try { const r = await portfolioReport.pdf(rid, withTrades); download(r.data, `portfolio_report_${rid}.pdf`); } finally { setPdfBusy(false); }
  };
  const onCsv = async () => { const r = await portfolioReport.csv(rid); download(r.data, `portfolio_trades_${rid}.csv`); };
  const remove = async (id) => {
    await portfolioReport.remove(id);
    if (id === rid) setRid(null);
    qc.invalidateQueries({ queryKey: ['pf-reports'] });
  };
  return (
    <div className="page">
      <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 16 }}>
        <PieChart size={22} />
        <h1 style={{ margin: 0, fontSize: 22 }}>Portfolio Report</h1>
      </div>
      <RunForm onStarted={(id) => { setJob(id); setJobState({ status: 'running', stage: 'Starting', pct: 0 }); }} />
      {jobState && (
        <Section title={jobState.status === 'running' ? 'Running…' : jobState.status === 'done' ? 'Finished' : 'Failed'}>
          <div style={{ height: 8, background: '#21262d', borderRadius: 4, overflow: 'hidden' }}>
            <div style={{ width: `${jobState.pct || 0}%`, height: '100%', background: jobState.status === 'error' ? '#f85149' : '#3fb68b', transition: 'width .5s' }} />
          </div>
          <p style={{ fontSize: 12, marginTop: 6, color: jobState.error ? '#f85149' : undefined }}>{jobState.error || jobState.stage}</p>
        </Section>
      )}
      {list?.length > 0 && (
        <Section title="Saved reports">
          <Table head={['Report', 'Period', 'Sources', 'Trades', 'Net R', 'Return (N)', 'Worst fall (N)', '']}
            rows={list.map((r) => [
              { v: <span style={{ cursor: 'pointer', fontWeight: r.id === rid ? 600 : 400, textDecoration: 'underline' }} onClick={() => setRid(r.id)}>{r.title}</span> },
              `${r.start} – ${(r.end || '').slice(0, 10)}`, r.sources, r.trades, { v: rr(r.net_r), c: tone(r.net_r) }, pct(r.return_n), r.max_dd_n != null ? `${r.max_dd_n}%` : '—',
              { v: <button className="btn btn-danger btn-sm" onClick={() => remove(r.id)} title="Delete"><Trash2 size={12} /></button> },
            ])} maxHeight={260} />
        </Section>
      )}
      {isFetching && <p style={{ fontSize: 12 }}><Loader2 size={12} className="spin" /> Loading the report…</p>}
      {rep && !isFetching && (
        <>
          <PortfolioMoney key={rep.id} rep={rep} />
          <details className="card" style={{ marginBottom: 16 }}>
            <summary style={{ cursor: 'pointer', fontWeight: 600 }}>More: results in R, balanced sizings (B / C / D), day by day, every trade, PDF and CSV</summary>
            <div style={{ marginTop: 12 }}><ReportView rep={rep} onPdf={onPdf} onCsv={onCsv} pdfBusy={pdfBusy} /></div>
          </details>
        </>
      )}
    </div>
  );
}
