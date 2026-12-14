// The journal: one row per order (its 1-3 trades together), with your reasons in the table itself: why you took it,
// why you exited, the confirmation that mattered most and least, and on a loss what went wrong. Click a reason to
// write or change it; it is saved on every trade of the order. Open a row for the rule checks and each trade.
import { Fragment, useMemo, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { ChevronDown, ChevronUp, Loader2 } from 'lucide-react';
import { wickwall } from '../../services/api';
import { qk } from '../../services/servers';
import { AMBER, GREEN, RED, errText, input, money, muted, signed, when } from './common';
import { Check1 } from './ui';
import { groupOrders } from './journalLogic';

function Reason({ value, onSave, placeholder, warn, width = 180 }) {
  const [edit, setEdit] = useState(null);
  const [busy, setBusy] = useState(false);
  if (edit != null) {
    const save = async () => {
      setBusy(true);
      try { await onSave(edit); setEdit(null); } catch (e) { window.alert(errText(e)); }
      setBusy(false);
    };
    return (
      <textarea autoFocus rows={2} value={edit} disabled={busy} onChange={(e) => setEdit(e.target.value)} onBlur={save}
                onKeyDown={(e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); save(); } if (e.key === 'Escape') setEdit(null); }}
                onClick={(e) => e.stopPropagation()} style={{ ...input, width, fontSize: 12.5, resize: 'vertical' }} />
    );
  }
  return (
    <div onClick={(e) => { e.stopPropagation(); setEdit(value || ''); }} title="Click to write"
         style={{ width, fontSize: 12.5, lineHeight: 1.35, cursor: 'text', color: value ? undefined : warn ? AMBER : '#64748b',
                  fontWeight: !value && warn ? 700 : 400, whiteSpace: 'pre-wrap' }}>
      {value || placeholder}
    </div>
  );
}

export default function Journal({ symbol, confirmations = [] }) {
  const qc = useQueryClient();
  const { data } = useQuery({ queryKey: qk('ww-journal', symbol), queryFn: () => wickwall.journal(symbol).then((r) => r.data), refetchInterval: 60000 });
  const [open, setOpen] = useState(null);
  const orders = useMemo(() => groupOrders(data?.trades), [data]);
  if (!data) return <Loader2 className="spin" size={18} />;
  const s = data.summary;
  const save = (o, field) => async (v) => {
    await wickwall.editJournal(o.id, { [field]: v });
    qc.invalidateQueries({ queryKey: qk('ww-journal', symbol) });
    qc.invalidateQueries({ queryKey: qk('ww-debrief') });
  };
  const needLoss = orders.filter((o) => o.needs_loss).length;
  const heads = ['Opened', 'Market', 'Side', 'TPs', 'Grade', 'Confirmations', 'Rules', 'Outcome', 'R', 'P/L', 'Why you exited', 'Why you took it', 'What went wrong (losses)', ''];
  return (
    <>
      <div className="metrics-grid" style={{ marginBottom: 12 }}>
        {[['Closed trades', s.closed], ['Win rate', s.win_rate == null ? '—' : `${Math.round(s.win_rate * 100)}%`], ['Total', `${signed(s.total_r)}R`],
          ['Rules followed', s.rules_followed_pct == null ? '—' : `${Math.round(s.rules_followed_pct * 100)}%`],
          ['Avg R when followed', s.avg_r_followed ?? '—'], ['Avg R when broken', s.avg_r_broken ?? '—'],
          ['Need your exit reason', s.needs_reason], ['Losses without a lesson', needLoss]]
          .map(([l, v]) => <div key={l} className="metric-card"><div className="metric-label">{l}</div>
            <div className="metric-value" style={{ fontSize: 20, color: (l.startsWith('Need') || l.startsWith('Losses')) && v ? AMBER : undefined }}>{v}</div></div>)}
      </div>
      <datalist id="ww-confs-j">{confirmations.map((c) => <option key={c} value={c} />)}</datalist>
      <div style={{ overflowX: 'auto' }}>
        <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 13, minWidth: 1250 }}>
          <thead><tr style={muted}>{heads.map((h) => <th key={h} style={{ textAlign: 'left', padding: 6, whiteSpace: 'nowrap' }}>{h}</th>)}</tr></thead>
          <tbody>
            {orders.map((o) => (
              <Fragment key={o.key}>
                <tr style={{ borderTop: '1px solid var(--border)', background: o.needs_reason || o.needs_loss ? 'rgba(245,158,11,0.06)' : undefined, cursor: 'pointer', verticalAlign: 'top' }}
                    onClick={() => setOpen(open === o.key ? null : o.key)}>
                  <td style={{ padding: 6, whiteSpace: 'nowrap' }}>{when(o.open_time)}</td>
                  <td style={{ whiteSpace: 'nowrap' }}>{o.symbol}</td>
                  <td style={{ color: o.side === 'BUY' ? GREEN : RED, fontWeight: 700 }}>{o.side}</td>
                  <td>{o.n_tps}{o.source === 'platform' ? '' : <span style={muted}> (MT5)</span>}</td>
                  <td>{o.grade || '—'}</td>
                  <td style={{ fontSize: 12.5, maxWidth: 170 }}>
                    <b>{o.confirmations.length}</b>{o.confirmations.length ? <span style={muted}> · {o.confirmations.join(', ')}</span> : null}
                    {o.key_confirmation && <div>★ {o.key_confirmation}</div>}
                    {o.weak_confirmation && <div style={muted}>◌ {o.weak_confirmation}</div>}
                  </td>
                  <td style={{ color: o.rules_followed ? GREEN : o.rules_followed === false ? RED : undefined }}>{o.rules_followed == null ? '—' : o.rules_followed ? 'followed' : 'broken'}</td>
                  <td style={{ whiteSpace: 'nowrap' }}>{o.outcome}</td>
                  <td style={{ color: (o.r ?? 0) >= 0 ? GREEN : RED, fontWeight: 700 }}>{o.r == null ? '—' : signed(o.r)}</td>
                  <td style={{ whiteSpace: 'nowrap' }}>{money(o.pnl)}</td>
                  <td><Reason value={o.exit_reason} onSave={save(o, 'exit_reason')} warn={o.needs_reason} placeholder={o.needs_reason ? 'why did you exit?' : o.done ? 'add' : '—'} /></td>
                  <td><Reason value={o.entry_reason} onSave={save(o, 'entry_reason')} placeholder="add" width={200} /></td>
                  <td><Reason value={o.loss_reason} onSave={save(o, 'loss_reason')} warn={o.needs_loss} placeholder={o.needs_loss ? 'what went wrong?' : o.done && o.r != null && o.r < 0 ? 'add' : '—'} /></td>
                  <td>{open === o.key ? <ChevronUp size={14} /> : <ChevronDown size={14} />}</td>
                </tr>
                {open === o.key && (
                  <tr><td colSpan={heads.length} style={{ padding: '6px 10px 14px', background: 'var(--bg-tertiary)' }}>
                    <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 16 }}>
                      <div><b>Entry check</b>{o.checks.map((c, i) => <Check1 key={i} c={c} />)}</div>
                      <div><b>Trades</b>
                        {o.legs.map((x) => (
                          <div key={x.id} style={{ fontSize: 12.5, padding: '3px 0' }}>
                            {x.leg === 'tp1' ? 'TP1' : x.leg === 'tp2' ? 'TP2' : x.leg === 'runner' ? 'Runner' : 'Trade'} · {x.lots} lots · {x.status === 'OPEN' ? 'open' : x.outcome}
                            {x.r != null ? ` · ${signed(x.r)}R` : ''} · {money(x.pnl)}
                            {(x.exit_review || []).filter((c) => c.ok === false).map((c, i) => <div key={i} style={{ color: RED }}>✗ {c.rule}: {c.detail}</div>)}
                          </div>
                        ))}
                      </div>
                      <div>
                        <b>Confirmations you rated</b>
                        <label style={{ display: 'block', fontSize: 12, marginTop: 4 }}><span style={muted}>Most important</span>
                          <ConfInput value={o.key_confirmation} onSave={save(o, 'key_confirmation')} /></label>
                        <label style={{ display: 'block', fontSize: 12, marginTop: 4 }}><span style={muted}>Least important / unsure</span>
                          <ConfInput value={o.weak_confirmation} onSave={save(o, 'weak_confirmation')} /></label>
                        <div style={{ marginTop: 6 }}><span style={{ ...muted, fontSize: 12 }}>Other notes</span>
                          <Reason value={o.notes} onSave={save(o, 'notes')} placeholder="add" width="100%" /></div>
                      </div>
                    </div>
                  </td></tr>
                )}
              </Fragment>
            ))}
          </tbody>
        </table>
      </div>
      {!orders.length && <p style={muted}>No trades yet. Every gold / US Tech trade on this account lands here, including ones you open in MT5.</p>}
    </>
  );
}

function ConfInput({ value, onSave }) {
  const [v, setV] = useState(value || '');
  return (
    <input list="ww-confs-j" value={v} onChange={(e) => setV(e.target.value)} onBlur={() => v !== (value || '') && onSave(v)}
           onKeyDown={(e) => e.key === 'Enter' && e.currentTarget.blur()} style={{ ...input, width: '100%' }} />
  );
}
