// Today's rules, in view while you trade: trades and losses per market and for the day, R so far, what is locked and
// why, cooling-off countdowns, and the hours each market trades in. The rules can be changed here: tighter values
// apply at once, looser ones from tomorrow, so a bad day cannot talk you into loosening them.
import { useEffect, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { ChevronDown, ChevronUp, Loader2, ShieldCheck, ShieldAlert } from 'lucide-react';
import { wickwall } from '../../services/api';
import { qk } from '../../services/servers';
import { AMBER, GREEN, RED, errText, input, muted, signed } from './common';
import { Card } from './ui';
import { usePref } from './prefs';
import { useDiscipline } from './queries';


// The day at a glance, for the top bar: "Day 2/5 · 1/3 losses · +0.4R", red when stopped. Click opens the rules.
export function RulesChip({ symbol, onClick }) {
  const { data: d } = useDiscipline();
  if (!d) return null;
  const t = d.totals;
  const r = d.rules;
  const m = d.markets?.[symbol];
  const blocked = d.stopped || (m && (m.locks.length || m.cooldown_until || !m.session_open));
  const color = d.stopped ? RED : blocked || t.losses ? AMBER : GREEN;
  return (
    <button className="btn btn-sm" onClick={onClick} title="Today's rules"
            style={{ background: 'transparent', border: `1px solid ${color}`, color, fontWeight: 700, display: 'flex', gap: 6, alignItems: 'center' }}>
      {d.stopped ? <ShieldAlert size={14} /> : <ShieldCheck size={14} />}
      {d.stopped ? 'Stopped for today' : `${t.trades}/${r.max_trades_day} trades · ${t.losses}/${r.max_losses_day} losses · ${signed(t.r, 1)}R`}
      {!d.stopped && m && blocked ? <span style={{ fontWeight: 600 }}>· {LABEL[symbol] || symbol} {m.locks.length ? 'done' : m.cooldown_until ? 'cooling off' : 'closed now'}</span> : null}
    </button>
  );
}

const FIELDS = [
  ['max_trades_market', 'Trades per market a day'], ['max_trades_day', 'Trades a day (all markets)'],
  ['max_losses_market', 'Losses before a market is done'], ['max_losses_day', 'Losses before the day is done'],
  ['max_loss_r_day', 'Day done after losing (R)'], ['protect_after_r', 'Protect the day once up (R)'],
  ['protect_giveback', '…then stop after giving back (share)'], ['cooldown_min', 'Minutes off after a loss'],
  ['no_flip_min', 'Minutes before trading the other way after a loss'],
];
const SWITCHES = [
  ['sessions', 'Only in the tested hours'], ['require_reason', 'A written reason for every platform order'],
  ['enforce_mt5', 'Close MT5 trades opened while stopped (hard stop)'],
];
const LABEL = { XAUUSD: 'Gold', 'US Tech 100': 'US Tech' };

const mins = (iso, now) => Math.max(0, Math.ceil((new Date(iso).getTime() - now) / 60000));
const localTime = (iso) => new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });

function Bar({ n, max }) {
  const full = n >= max;
  return (
    <span style={{ display: 'inline-flex', gap: 2, verticalAlign: 'middle' }}>
      {Array.from({ length: Math.max(max, n) }, (_, i) => (
        <span key={i} style={{ width: 9, height: 9, borderRadius: 2, background: i < n ? (full ? RED : i >= max - 1 ? AMBER : GREEN) : 'var(--bg-tertiary)',
                               border: '1px solid var(--border)' }} />
      ))}
    </span>
  );
}

export default function RulesPanel() {
  const qc = useQueryClient();
  const { data: d } = useDiscipline();
  const [open, setOpen] = usePref('rulesOpen', true);
  const [now, setNow] = useState(() => Date.now());
  const [edit, setEdit] = useState(null);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState(null);
  useEffect(() => { const id = setInterval(() => setNow(Date.now()), 15000); return () => clearInterval(id); }, []);
  if (!d) return <Card title="Today's rules" icon={ShieldCheck}><Loader2 className="spin" size={16} /></Card>;
  const r = d.rules;
  const t = d.totals;
  const stopped = d.stopped;
  const save = async () => {
    setBusy(true); setMsg(null);
    try {
      const { data } = await wickwall.saveDiscipline(edit);
      const later = Object.keys(data.later || {});
      setMsg(later.length ? `Saved. Looser changes (${later.length}) start tomorrow, ${data.from}.` : 'Saved: in force now.');
      setEdit(null);
      qc.invalidateQueries({ queryKey: qk('ww-discipline') });
    } catch (e) { setMsg(errText(e)); }
    setBusy(false);
  };
  return (
    <Card title="Today's rules" icon={stopped ? ShieldAlert : ShieldCheck}
          style={{ borderLeft: `4px solid ${stopped ? RED : t.losses ? AMBER : GREEN}` }}
          right={<span style={{ display: 'flex', gap: 6 }}>
            {(open || stopped) && <button className="btn btn-sm btn-secondary" onClick={() => setEdit(edit ? null : { ...r })}>{edit ? 'Close' : 'Change'}</button>}
            <button className="btn btn-sm btn-secondary" aria-label={open ? 'Fold' : 'Open'} onClick={() => setOpen(!open)}>{open ? <ChevronUp size={14} /> : <ChevronDown size={14} />}</button>
          </span>}>
      {!open && !stopped ? (
        <div style={{ fontSize: 13 }}>{t.trades}/{r.max_trades_day} trades · {t.losses}/{r.max_losses_day} losses · <b style={{ color: t.r >= 0 ? GREEN : RED }}>{signed(t.r, 1)}R</b></div>
      ) : (<>
      {stopped && (
        <div style={{ background: 'rgba(239,68,68,0.12)', border: `1px solid ${RED}`, borderRadius: 8, padding: '8px 10px', marginBottom: 10 }}>
          <b style={{ color: RED }}>Stopped for today.</b> {d.day_locks.join('; ')}.
          <div style={{ fontSize: 12.5, marginTop: 4 }}>Close the platform, write your notes in the Daily debrief, come back tomorrow.</div>
        </div>
      )}
      <div style={{ display: 'grid', gridTemplateColumns: 'auto 1fr', gap: '4px 10px', fontSize: 13, alignItems: 'center' }}>
        <span style={muted}>Day</span>
        <span><Bar n={t.trades} max={r.max_trades_day} /> {t.trades}/{r.max_trades_day} trades · {t.losses}/{r.max_losses_day} losses ·{' '}
          <b style={{ color: t.r >= 0 ? GREEN : RED }}>{signed(t.r, 1)}R</b>{t.peak_r > 0 ? <span style={muted}> (best {signed(t.peak_r, 1)}R)</span> : null}</span>
        {Object.entries(d.markets).filter(([s]) => LABEL[s]).map(([s, m]) => (
          <div key={s} style={{ display: 'contents' }}>
            <span style={{ fontWeight: 700 }}>{LABEL[s]}</span>
            <span>
              <Bar n={m.trades} max={r.max_trades_market} /> {m.trades}/{r.max_trades_market} · {m.losses}/{r.max_losses_market} losses ·{' '}
              <span style={{ color: m.r >= 0 ? GREEN : RED }}>{signed(m.r, 1)}R</span>
              {!m.session_open && <span style={{ color: AMBER }}> · closed now ({m.session})</span>}
              {m.cooldown_until && <span style={{ color: AMBER }}> · cooling off {mins(m.cooldown_until, now)} min</span>}
              {m.no_flip && <span style={{ color: AMBER }}> · no {m.no_flip.blocked_side} until {localTime(m.no_flip.until)}</span>}
              {!!m.locks.length && <div style={{ color: RED, fontSize: 12 }}>done for today: {m.locks.join('; ')}</div>}
            </span>
          </div>
        ))}
      </div>
      {d.pending && <div style={{ ...muted, fontSize: 12, marginTop: 6 }}>From {d.pending_from}: {Object.entries(d.pending).map(([k, v]) => `${k.replaceAll('_', ' ')} ${v}`).join(', ')}</div>}
      {msg && <div style={{ fontSize: 12.5, marginTop: 6, color: msg.startsWith('Saved') ? GREEN : RED }}>{msg}</div>}
      {edit && (
        <div style={{ marginTop: 10, borderTop: '1px solid var(--border)', paddingTop: 10 }}>
          <div style={{ ...muted, fontSize: 12, marginBottom: 6 }}>Tighter values apply now; looser ones from tomorrow. Defaults come from the backtest.</div>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(170px, 1fr))', gap: 8 }}>
            {FIELDS.map(([k, label]) => (
              <label key={k} style={{ fontSize: 12 }}><span style={muted}>{label}</span>
                <input type="number" step={k.includes('_r') || k === 'protect_giveback' ? '0.1' : '1'} value={edit[k]}
                       onChange={(e) => setEdit({ ...edit, [k]: e.target.value === '' ? '' : +e.target.value })} style={{ ...input, width: '100%' }} />
              </label>
            ))}
          </div>
          {SWITCHES.map(([k, label]) => (
            <label key={k} style={{ display: 'flex', gap: 6, alignItems: 'center', fontSize: 13, marginTop: 6 }}>
              <input type="checkbox" style={{ width: 'auto' }} checked={!!edit[k]} onChange={(e) => setEdit({ ...edit, [k]: e.target.checked })} /> {label}
            </label>
          ))}
          <button className="btn btn-primary btn-sm" style={{ marginTop: 8 }} disabled={busy} onClick={save}>{busy ? <Loader2 size={13} className="spin" /> : 'Save rules'}</button>
        </div>
      )}
      </>)}
    </Card>
  );
}
