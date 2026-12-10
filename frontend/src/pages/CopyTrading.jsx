/**
 * Copy Trading: copy signals from Telegram channels into MT5.
 *
 * The server logs in to Telegram as the USER (a bot cannot read someone else's
 * channel), watches the channels added here, and for every message:
 *   a signal    -> places it (an entry zone becomes limit orders through the
 *                  zone), one position per TP, sized from the total risk
 *   a follow-up -> breakeven, move SL/TP, close all/part, cancel pending -
 *                  applied to the signal it replies to, or the latest one
 * Dry run (the default) reads, plans against live prices and logs, but sends
 * nothing to MT5.
 */
import { Fragment, useMemo, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  AlertTriangle, CheckCircle2, ChevronDown, ChevronUp, Copy, Eye, EyeOff, FlaskConical, History, Inbox, Info, Link2,
  LogOut, MessageSquare, Play, Plus, RefreshCw, Search, Send, Settings2, Trash2, Wand2, X,
} from 'lucide-react';

import { copytrade, getBacktests } from '../services/api';
import { CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts';
import { qk } from '../services/servers';
import './CopyTrading.css';

const KIND = {
  OPEN: ['Signal', 'green'], BREAKEVEN: ['Breakeven', 'blue'], MOVE_SL: ['Move SL', 'blue'], MOVE_TP: ['Move TP', 'blue'],
  CLOSE: ['Close', 'red'], CANCEL: ['Cancel', 'yellow'], INFO: ['Info', 'muted'], NONE: ['Chatter', 'muted'],
};
const STATUS = {
  EXECUTED: 'green', PARTIAL: 'yellow', DRY_RUN: 'blue', SKIPPED: 'yellow', ERROR: 'red',
  IGNORED: 'muted', CLOSED: 'muted', SEEN: 'muted', SUPERSEDED: 'muted',
};

function apiError(e) {
  const said = e?.response?.data?.detail;
  if (said) return typeof said === 'string' ? said : JSON.stringify(said);
  if (e?.response) return `The server returned ${e.response.status}.`;
  return 'The request never reached the server.';
}

const Pill = ({ tone = 'muted', plain, children, title }) => (
  <span className={`ct-pill ct-pill--${tone}${plain ? ' ct-pill--plain' : ''}`} title={title}>{children}</span>
);
const KindPill = ({ kind }) => { const [t, c] = KIND[kind] || [kind, 'muted']; return <Pill tone={c} plain>{t}</Pill>; };

function Switch({ checked, onChange, label, sub, danger, disabled }) {
  return (
    <label className={`ct-switch${danger ? ' ct-switch--danger' : ''}`}>
      <input type="checkbox" checked={!!checked} disabled={disabled} onChange={(e) => onChange(e.target.checked)} />
      <span className="ct-switch__track" />
      {(label || sub) && <span className="ct-switch__text">{label}{sub && <span className="ct-switch__sub">{sub}</span>}</span>}
    </label>
  );
}

function Card({ icon, title, sub, actions, children, foot, id, onHeadClick }) {
  return (
    <section className="ct-card" id={id}>
      <header className={`ct-card__head${onHeadClick ? ' is-click' : ''}`} onClick={onHeadClick}>
        <span className="ct-card__icon">{icon}</span>
        <div style={{ minWidth: 0 }}>
          <h3 className="ct-card__title">{title}</h3>
          {sub && <p className="ct-card__sub">{sub}</p>}
        </div>
        {actions && <div className="ct-card__actions" onClick={(e) => e.stopPropagation()}>{actions}</div>}
      </header>
      {children != null && children !== false && <div className="ct-card__body">{children}</div>}
      {foot && <footer className="ct-card__foot">{foot}</footer>}
    </section>
  );
}

const Field = ({ label, hint, children, htmlFor }) => (
  <div className="ct-field">
    {label && <label htmlFor={htmlFor}>{label}</label>}
    {children}
    {hint && <p className="ct-hint">{hint}</p>}
  </div>
);

const Note = ({ tone, children }) => {
  const Icon = tone === 'ok' ? CheckCircle2 : tone === 'err' || tone === 'warn' ? AlertTriangle : Info;
  return <div className={`ct-note${tone ? ` ct-note--${tone}` : ''}`}><Icon size={14} /><div>{children}</div></div>;
};

const isoUtc = (s) => (s && !/[zZ]|[+-]\d\d:\d\d$/.test(s) ? `${s}Z` : s);
const isNew = (c) => !!c.created_at && Date.now() - Date.parse(isoUtc(c.created_at)) < 3 * 86400e3;
const jump = (id) => document.getElementById(id)?.scrollIntoView({ behavior: 'smooth', block: 'start' });

const initials = (s) => (s || '?').replace(/[^\p{L}\p{N} ]/gu, '').trim().split(/\s+/).slice(0, 2).map((w) => w[0]).join('').toUpperCase() || '#';

// ── Telegram login ──────────────────────────────────────────────────────────
function TelegramLogin({ tg, onDone }) {
  const [f, setF] = useState({ api_id: tg?.api_id || '', api_hash: '', phone: tg?.phone || '' });
  const [showHash, setShowHash] = useState(false);
  const [code, setCode] = useState('');
  const [password, setPassword] = useState('');
  const [step, setStep] = useState(tg?.awaiting_code ? 2 : 1);
  const [needPw, setNeedPw] = useState(false);
  const [msg, setMsg] = useState(null);
  const [busy, setBusy] = useState(false);

  const credsOk = /^\d{4,12}$/.test(String(f.api_id).trim()) && f.api_hash.trim().length >= 16 && /^\+?\d{7,15}$/.test(f.phone.replace(/[\s-]/g, ''));

  const send = async (e) => {
    e?.preventDefault();
    setBusy(true); setMsg(null);
    try {
      const { data } = await copytrade.loginStart({ api_id: Number(f.api_id), api_hash: f.api_hash.trim(), phone: f.phone.replace(/[\s-]/g, '') });
      setStep(2);
      setMsg({ tone: 'ok', text: `Code sent${data.via ? ` via ${data.via}` : ''}. Check the Telegram app on your phone.` });
    } catch (err) { setMsg({ tone: 'err', text: apiError(err) }); }
    setBusy(false);
  };
  const login = async (e) => {
    e?.preventDefault();
    setBusy(true); setMsg(null);
    try {
      const { data } = await copytrade.loginCode({ code: needPw ? null : code.trim(), password: password || null });
      if (data.need_password) { setNeedPw(true); setMsg({ tone: 'warn', text: 'Two-step verification is on. Enter your Telegram cloud password.' }); }
      else if (data.ok) { setMsg({ tone: 'ok', text: `Logged in as ${data.user}.` }); onDone(); }
      else setMsg({ tone: 'err', text: data.error || 'Login failed.' });
    } catch (err) { setMsg({ tone: 'err', text: apiError(err) }); }
    setBusy(false);
  };

  return (
    <div>
      <div className="ct-steps">
        <div className={`ct-step ${step === 1 ? 'is-on' : 'is-done'}`}><span className="ct-step__n">{step > 1 ? '✓' : 1}</span>App keys & phone</div>
        <div className="ct-step__bar" style={{ alignSelf: 'center' }} />
        <div className={`ct-step ${step === 2 ? 'is-on' : ''}`}><span className="ct-step__n">2</span>Confirm code</div>
      </div>

      {step === 1 ? (
        <form className="ct-form" onSubmit={send}>
          <div className="ct-row" style={{ gridTemplateColumns: 'minmax(120px, 0.7fr) minmax(170px, 1fr)' }}>
            <Field label="API ID" htmlFor="ct-apiid">
              <input id="ct-apiid" className="ct-input ct-mono" inputMode="numeric" autoComplete="off" placeholder="12345678"
                value={f.api_id} onChange={(e) => setF({ ...f, api_id: e.target.value.replace(/\D/g, '') })} />
            </Field>
            <Field label="Phone number" htmlFor="ct-phone">
              <input id="ct-phone" className="ct-input ct-mono" type="tel" autoComplete="tel" placeholder="+234 801 234 5678"
                value={f.phone} onChange={(e) => setF({ ...f, phone: e.target.value })} />
            </Field>
          </div>
          <Field label="API hash" htmlFor="ct-apihash" hint="32 characters, from the same page as the API ID.">
            <div className="ct-affix">
              <input id="ct-apihash" className="ct-input ct-mono" type={showHash ? 'text' : 'password'} autoComplete="off" spellCheck={false}
                placeholder="0123456789abcdef0123456789abcdef" value={f.api_hash} onChange={(e) => setF({ ...f, api_hash: e.target.value })} />
              <button type="button" className="ct-affix__btn" onClick={() => setShowHash(!showHash)} title={showHash ? 'Hide' : 'Show'}>
                {showHash ? <EyeOff size={14} /> : <Eye size={14} />}
              </button>
            </div>
          </Field>
          <Note>
            Get the API ID and hash at <a href="https://my.telegram.org/apps" target="_blank" rel="noreferrer">my.telegram.org/apps</a> -
            log in with your phone, open <b>API development tools</b> and create an app (any name). They and the session are stored
            encrypted on this server and never shown again.
          </Note>
          <div style={{ display: 'flex', justifyContent: 'flex-end' }}>
            <button type="submit" className="btn btn-primary" disabled={busy || !credsOk}><Send size={14} /> {busy ? 'Sending…' : 'Send code'}</button>
          </div>
        </form>
      ) : (
        <form className="ct-form" onSubmit={login}>
          {!needPw ? (
            <Field label={`Code sent to ${f.phone || 'your Telegram'}`} htmlFor="ct-code" hint="Telegram sends it to your app (not SMS) - look for a message from Telegram.">
              <input id="ct-code" className="ct-input ct-code" inputMode="numeric" autoComplete="one-time-code" maxLength={6} autoFocus
                placeholder="·····" value={code} onChange={(e) => setCode(e.target.value.replace(/\D/g, ''))} />
            </Field>
          ) : (
            <Field label="Telegram cloud password" htmlFor="ct-pw" hint="The two-step verification password you set in Telegram → Privacy and Security.">
              <input id="ct-pw" className="ct-input" type="password" autoComplete="current-password" autoFocus value={password} onChange={(e) => setPassword(e.target.value)} />
            </Field>
          )}
          <div style={{ display: 'flex', justifyContent: 'space-between', gap: 8 }}>
            <button type="button" className="btn btn-secondary" onClick={() => { setStep(1); setNeedPw(false); setCode(''); setMsg(null); }}>Back</button>
            <button type="submit" className="btn btn-primary" disabled={busy || (needPw ? !password : code.length < 5)}>{busy ? 'Checking…' : 'Log in'}</button>
          </div>
        </form>
      )}
      {msg && <div style={{ marginTop: 12 }}><Note tone={msg.tone}>{msg.text}</Note></div>}
    </div>
  );
}

// ── Channels ────────────────────────────────────────────────────────────────
function parseMap(text) {
  const out = {};
  (text || '').split('\n').forEach((line) => {
    const [k, ...v] = line.split('=');
    if (k?.trim() && v.join('=').trim()) out[k.trim().toUpperCase()] = v.join('=').trim();
  });
  return out;
}
const mapText = (m) => Object.entries(m || {}).map(([k, v]) => `${k}=${v}`).join('\n');

function Channels({ loggedIn, onHistory, historyId, onBacktest, globalRules }) {
  const qc = useQueryClient();
  const { data: channels = [] } = useQuery({ queryKey: qk('ct-channels'), queryFn: () => copytrade.channels().then((r) => r.data) });
  const [adding, setAdding] = useState(false);
  const [tab, setTab] = useState('chats');
  const [search, setSearch] = useState('');
  const [link, setLink] = useState('');
  const [err, setErr] = useState(null);
  const dialogs = useQuery({ queryKey: qk('ct-dialogs'), queryFn: () => copytrade.dialogs().then((r) => r.data),
    enabled: adding && loggedIn && tab === 'chats', staleTime: 60000 });
  const refresh = () => qc.invalidateQueries({ queryKey: qk('ct-channels') });
  const add = useMutation({ mutationFn: (d) => copytrade.addChannel(d), onSuccess: () => { setErr(null); setLink(''); refresh(); },
    onError: (e) => setErr(apiError(e)) });
  const patch = useMutation({ mutationFn: ({ id, d }) => copytrade.patchChannel(id, d), onSuccess: refresh });
  const del = useMutation({ mutationFn: (id) => copytrade.deleteChannel(id), onSuccess: refresh });
  const watched = new Set(channels.map((c) => String(c.chat_id)));
  const shown = (dialogs.data || []).filter((d) => !watched.has(String(d.chat_id))
    && (!search || `${d.title} ${d.username || ''}`.toLowerCase().includes(search.toLowerCase())));

  return (
    <Card id="ct-channels" icon={<MessageSquare size={15} />} title="Channels"
      sub={channels.length ? `${channels.filter((c) => c.enabled).length} copying · ${channels.filter((c) => !c.enabled).length} watched only. New channels start switched off: backtest first, then switch on.`
        : 'New channels start switched off: backtest first, then switch on.'}
      actions={<button className="btn btn-sm btn-secondary" disabled={!loggedIn} onClick={() => setAdding(!adding)}
        title={loggedIn ? '' : 'Log in to Telegram first'}>{adding ? <><X size={13} /> Close</> : <><Plus size={13} /> Add channel</>}</button>}>
      {adding && (
        <div className="ct-adder">
          <div className="ct-tabs">
            <button className={tab === 'chats' ? 'is-on' : ''} onClick={() => setTab('chats')}>From my chats</button>
            <button className={tab === 'link' ? 'is-on' : ''} onClick={() => setTab('link')}>By link or @username</button>
          </div>
          {tab === 'link' ? (
            <form className="ct-form" onSubmit={(e) => { e.preventDefault(); if (link.trim()) add.mutate({ link: link.trim(), join: true }); }}>
              <Field hint="Public: @name or t.me/name. Private: the t.me/+invite link. Joins the channel on your account if you aren't in it yet.">
                <div className="ct-affix">
                  <input className="ct-input" placeholder="https://t.me/goldtradersunny" value={link} onChange={(e) => setLink(e.target.value)} />
                  <button type="submit" className="ct-affix__btn" disabled={!link.trim() || add.isPending}><Link2 size={14} />&nbsp;Add</button>
                </div>
              </Field>
            </form>
          ) : (
            <>
              <div className="ct-affix">
                <input className="ct-input" placeholder="Search your channels and groups" value={search} onChange={(e) => setSearch(e.target.value)} />
                <span className="ct-affix__unit"><Search size={14} /></span>
              </div>
              <div className="ct-picker">
                {dialogs.isLoading && <p className="ct-hint" style={{ padding: 8 }}>Loading your chats…</p>}
                {dialogs.error && <Note tone="err">{apiError(dialogs.error)}</Note>}
                {!dialogs.isLoading && !dialogs.error && !shown.length && <p className="ct-hint" style={{ padding: 8 }}>No matching chats.</p>}
                {shown.slice(0, 100).map((d) => (
                  <div key={d.chat_id} className="ct-picker__item">
                    <span className="ct-chan__avatar">{initials(d.title)}</span>
                    <div className="ct-chan__main">
                      <div className="ct-chan__name">{d.title}</div>
                      <div className="ct-chan__meta">{d.is_channel ? 'Channel' : 'Group'}{d.username ? ` · @${d.username}` : ''}</div>
                    </div>
                    <button className="btn btn-sm btn-primary" disabled={add.isPending}
                      onClick={() => add.mutate({ chat_id: d.chat_id, title: d.title, username: d.username })}>Watch</button>
                  </div>
                ))}
              </div>
            </>
          )}
          {err && <div style={{ marginTop: 10 }}><Note tone="err">{err}</Note></div>}
        </div>
      )}
      {!channels.length ? (
        <div className="ct-empty"><Inbox size={26} /><div>{loggedIn ? 'No channels yet - add one to start copying.' : 'Log in to Telegram, then add the channels to copy.'}</div></div>
      ) : (
        <div className="ct-list">
          {[...channels].sort((a, b) => (b.enabled - a.enabled) || String(b.created_at).localeCompare(String(a.created_at))).map((c) => (
            <ChannelRow key={c.id} c={c} g={globalRules || {}} active={historyId === c.id} onPatch={(d) => patch.mutate({ id: c.id, d })}
              onDelete={() => window.confirm(`Stop watching ${c.title}?`) && del.mutate(c.id)} onHistory={() => onHistory(c)}
              onBacktest={() => onBacktest(c)} />))}
        </div>
      )}
    </Card>
  );
}

// What a channel's trades are managed with: its own value when it has one, else the global rule.
const eff = (c, g, k) => (c.rules?.[k] != null && c.rules?.[k] !== '' ? c.rules[k] : g?.[k]);
const tri = (v) => (v === true ? 'on' : v === false ? 'off' : '');
function exitSummary(c, g) {
  const legs = Number(eff(c, g, 'max_legs') || 10);
  const be = Number(eff(c, g, 'be_after_tp') || 0);
  const ladder = !!eff(c, g, 'trail_ladder');
  const slf = Number(eff(c, g, 'sl_fraction') ?? 1);
  const ze = eff(c, g, 'zone_entry') || 'layer';
  const off = eff(c, g, 'on_first_fill') || 'keep';
  const zone = ze === 'market' ? 'zones: all at market' : off === 'market' ? 'zones: rest at market on first fill'
    : off === 'market_add' ? 'zones: also at market on first fill' : 'zones: layered limits';
  return [legs >= 10 ? 'all legs' : `${legs} leg${legs > 1 ? 's' : ''}`,
    ladder ? 'ladder trail' : legs === 1 ? 'no breakeven (one leg)' : be ? `breakeven at TP${be}` : 'no auto breakeven',
    slf !== 1 ? `stop ×${slf}` : null, zone].filter(Boolean).join(', ');
}

function ChannelRow({ c, g, active, onPatch, onDelete, onHistory, onBacktest }) {
  const [open, setOpen] = useState(false);
  const [r, setR] = useState({
    risk_pct: c.rules?.risk_pct ?? '', split_weights: (c.rules?.split_weights || []).join(', '), symbol_map: mapText(c.rules?.symbol_map),
    default_symbol: c.rules?.default_symbol ?? '', allowed_senders: (c.rules?.allowed_senders || []).join(', '),
    allowed_symbols: (c.rules?.allowed_symbols || []).join(', '),
    be_after_tp: c.rules?.be_after_tp ?? '', max_legs: c.rules?.max_legs ?? '', sl_fraction: c.rules?.sl_fraction ?? '',
    trail_ladder: tri(c.rules?.trail_ladder), follow_breakeven: tri(c.rules?.follow_breakeven),
    zone_entry: c.rules?.zone_entry ?? '', on_first_fill: c.rules?.on_first_fill ?? '',
  });
  const save = () => {
    const rules = { ...c.rules };
    if (r.risk_pct === '') delete rules.risk_pct; else rules.risk_pct = Number(r.risk_pct);
    for (const k of ['be_after_tp', 'max_legs', 'sl_fraction']) {
      if (r[k] === '' || r[k] == null) delete rules[k]; else rules[k] = Number(r[k]);
    }
    for (const k of ['trail_ladder', 'follow_breakeven']) {
      if (r[k] === '') delete rules[k]; else rules[k] = r[k] === 'on';
    }
    for (const k of ['zone_entry', 'on_first_fill']) {
      if (r[k] === '') delete rules[k]; else rules[k] = r[k];
    }
    const w = r.split_weights.split(',').map((x) => Number(x.trim())).filter((x) => x > 0);
    if (w.length) rules.split_weights = w; else delete rules.split_weights;
    const m = parseMap(r.symbol_map);
    if (Object.keys(m).length) rules.symbol_map = m; else delete rules.symbol_map;
    if (r.default_symbol.trim()) rules.default_symbol = r.default_symbol.trim(); else delete rules.default_symbol;
    const snd = r.allowed_senders.split(',').map((x) => x.trim()).filter(Boolean);
    if (snd.length) rules.allowed_senders = snd; else delete rules.allowed_senders;
    const syms = r.allowed_symbols.split(',').map((x) => x.trim()).filter(Boolean)
      .map((x) => (/^[a-z0-9/]+$/i.test(x) ? x.toUpperCase().replace('/', '') : x));
    if (syms.length) rules.allowed_symbols = syms; else delete rules.allowed_symbols;
    onPatch({ rules });
    setOpen(false);
  };
  const overrides = ['risk_pct', 'split_weights', 'symbol_map', 'default_symbol', 'allowed_senders', 'allowed_symbols',
    'be_after_tp', 'max_legs', 'sl_fraction', 'trail_ladder', 'follow_breakeven', 'zone_entry', 'on_first_fill'].filter((k) => c.rules?.[k] != null).length;
  return (
    <div className="ct-chan">
      <div className="ct-chan__row">
        <span className="ct-chan__avatar">{initials(c.title)}</span>
        <div className="ct-chan__main">
          <div className="ct-chan__name">{c.title || c.chat_id}{isNew(c) && <span className="ct-new">new</span>}</div>
          <div className="ct-chan__meta">
            {c.username ? `@${c.username}` : 'private'}
            {c.rules?.risk_pct != null && ` · ${c.rules.risk_pct}% risk`}
            {c.rules?.allowed_symbols?.length > 0 && ` · only ${c.rules.allowed_symbols.join(', ')}`}
            {` · ${exitSummary(c, g)}`}
            {overrides > 0 && ` · ${overrides} override${overrides > 1 ? 's' : ''}`}
          </div>
        </div>
        <span className={`ct-chan__state ${c.enabled ? 'is-live' : ''}`}
          title={c.enabled ? 'New signals from this channel are copied to the account' : 'Watched only: backtest and history, no orders'}>
          {c.enabled ? 'Copying' : 'Not copying'}
        </span>
        <Switch checked={c.enabled} onChange={(v) => {
          if (v && !window.confirm(`Start copying "${c.title || c.chat_id}"? New signals from it will place real orders on this account.`)) return;
          onPatch({ enabled: v });
        }} />
        <button className="ct-iconbtn" onClick={onBacktest} title="Backtest this channel"><FlaskConical size={15} /></button>
        <button className={`ct-iconbtn${active ? ' is-on' : ''}`} onClick={onHistory} title="Read recent messages"><History size={15} /></button>
        <button className={`ct-iconbtn${open ? ' is-on' : ''}`} onClick={() => setOpen(!open)} title="Channel overrides"><Settings2 size={15} /></button>
        <button className="ct-iconbtn ct-iconbtn--danger" onClick={onDelete} title="Stop watching"><Trash2 size={15} /></button>
      </div>
      {open && (
        <div className="ct-chan__body">
          <div className="ct-form">
            <div className="ct-row">
              <Field label="Risk per signal" hint="Blank = the default in Rules.">
                <div className="ct-affix">
                  <input className="ct-input" type="number" step="0.1" min="0" placeholder="default" value={r.risk_pct}
                    onChange={(e) => setR({ ...r, risk_pct: e.target.value })} />
                  <span className="ct-affix__unit">%</span>
                </div>
              </Field>
              <Field label="TP weights" hint="Volume split across TP1, TP2… e.g. 40, 30, 20, 10.">
                <input className="ct-input ct-mono" placeholder="equal" value={r.split_weights} onChange={(e) => setR({ ...r, split_weights: e.target.value })} />
              </Field>
            </div>
            <div className="ct-row">
              <Field label="Symbol when the signal names none" hint={'e.g. XAUUSD for "Take Entry SELL 4430 …"'}>
                <input className="ct-input ct-mono" placeholder="none" value={r.default_symbol}
                  onChange={(e) => setR({ ...r, default_symbol: e.target.value })} />
              </Field>
              <Field label="Only these senders" hint="Groups: @username or user id. Blank = the group's admins.">
                <input className="ct-input ct-mono" placeholder="admins" value={r.allowed_senders}
                  onChange={(e) => setR({ ...r, allowed_senders: e.target.value })} />
              </Field>
            </div>
            <div className="ct-group__title" style={{ marginTop: 4 }}>Exits for this channel (blank = the value in Rules)</div>
            <div className="ct-row">
              <Field label="Breakeven once TP n fills" hint={`0 = off. Rules: ${g?.be_after_tp || 0}. Needs 2+ legs: with one leg the trade simply runs to its target.`}>
                <div className="ct-affix">
                  <input className="ct-input" type="number" step="1" min="0" placeholder="default" value={r.be_after_tp}
                    onChange={(e) => setR({ ...r, be_after_tp: e.target.value })} />
                  <span className="ct-affix__unit">TP</span>
                </div>
              </Field>
              <Field label="Max TP legs" hint={`10 = every target. The last leg always takes the farthest TP. Rules: ${g?.max_legs ?? 10}.`}>
                <div className="ct-affix">
                  <input className="ct-input" type="number" step="1" min="1" placeholder="default" value={r.max_legs}
                    onChange={(e) => setR({ ...r, max_legs: e.target.value })} />
                  <span className="ct-affix__unit">legs</span>
                </div>
              </Field>
            </div>
            <div className="ct-row">
              <Field label="Stop as a fraction of the provider's" hint={`1 = his stop; 0.75 = tighter, bigger lot, same $ risk. Rules: ${g?.sl_fraction ?? 1}.`}>
                <div className="ct-affix">
                  <input className="ct-input" type="number" step="0.05" min="0.5" max="1" placeholder="default" value={r.sl_fraction}
                    onChange={(e) => setR({ ...r, sl_fraction: e.target.value })} />
                  <span className="ct-affix__unit">×</span>
                </div>
              </Field>
              <Field label="Trail up the TP ladder" hint={`TP1 → breakeven, TP2 → TP1 … Rules: ${g?.trail_ladder ? 'on' : 'off'}.`}>
                <select className="ct-select" value={r.trail_ladder} onChange={(e) => setR({ ...r, trail_ladder: e.target.value })}>
                  <option value="">default</option><option value="on">on</option><option value="off">off</option>
                </select>
              </Field>
              <Field label="Follow the channel's breakeven posts" hint={`Rules: ${g?.follow_breakeven === false ? 'off' : 'on'}.`}>
                <select className="ct-select" value={r.follow_breakeven} onChange={(e) => setR({ ...r, follow_breakeven: e.target.value })}>
                  <option value="">default</option><option value="on">on</option><option value="off">off</option>
                </select>
              </Field>
            </div>
            <div className="ct-group__title" style={{ marginTop: 4 }}>Entry zones for this channel (blank = the value in Rules)</div>
            <div className="ct-row">
              <Field label="Entry zones" hint={`Layer = one limit order per leg spread through the zone (TP1's at the near edge). Rules: ${g?.zone_entry || 'layer'}.`}>
                <select className="ct-select" value={r.zone_entry} onChange={(e) => setR({ ...r, zone_entry: e.target.value })}>
                  <option value="">default</option><option value="layer">Layer limit orders</option><option value="market">One entry now (all legs at market)</option>
                </select>
              </Field>
              <Field label="When the first zone order fills" hint={`Keep = deeper legs wait at their levels (often never fill). Market = take the rest at market then. Rules: ${g?.on_first_fill || 'keep'}.`}>
                <select className="ct-select" value={r.on_first_fill} onChange={(e) => setR({ ...r, on_first_fill: e.target.value })}>
                  <option value="">default</option><option value="keep">Keep the rest waiting</option>
                  <option value="market">Take the rest at market</option><option value="market_add">Also take the rest at market (limits stay)</option>
                </select>
              </Field>
            </div>
            <Field label="Only these symbols" hint="Copy just these from this channel, e.g. XAUUSD. Blank = every symbol (or the list in Rules).">
              <input className="ct-input ct-mono" placeholder="all" value={r.allowed_symbols}
                onChange={(e) => setR({ ...r, allowed_symbols: e.target.value })} />
            </Field>
            <Field label="Symbol map" hint="One per line: name in the channel = name at your broker.">
              <textarea className="ct-textarea ct-mono" rows={2} placeholder={'GOLD=XAUUSD\nNAS100=US Tech 100'} value={r.symbol_map}
                onChange={(e) => setR({ ...r, symbol_map: e.target.value })} />
            </Field>
            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
              <button className="btn btn-sm btn-secondary" onClick={() => setOpen(false)}>Cancel</button>
              <button className="btn btn-sm btn-primary" onClick={save}>Save overrides</button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

// ── Rules ───────────────────────────────────────────────────────────────────
// [key, name, type, help, extra]  type: bool | num(unit) | select(options) | list | list-str | map | text
const RULES = [
  ['Sizing', [
    ['risk_mode', 'Sizing method', 'select', 'Risk % sizes from the distance to the stop; fixed uses a set total volume.', [['percent', 'Risk % of balance'], ['fixed_lots', 'Fixed lots']]],
    ['risk_pct', 'Total risk per signal', 'num', 'Split across all TP legs.', '%'],
    ['fixed_lots', 'Fixed total volume', 'num', 'Used when sizing is fixed.', 'lots'],
    ['split_weights', 'TP weights', 'list', 'Volume share per leg, e.g. 40, 30, 20, 10. Empty = equal.'],
    ['sl_fraction', 'Stop as a fraction of the provider\'s', 'num', '1 = his stop. 0.75 = a quarter tighter, with a bigger lot so the $ risk stays the same. Below 0.6 tested badly.', 'x'],
    ['max_legs', 'Max TP legs', 'num', 'Use at most this many targets (the nearest).', 'legs'],
    ['min_lot_floor', 'Never skip for lot size: min lot on every leg', 'bool', 'A leg the risk % makes smaller than the broker minimum is traded at the minimum, whatever the balance. Risk can then exceed the risk %. Turn off to use the two rules below.'],
    ['allow_min_lot', 'Trade the min lot if the budget is smaller', 'bool'],
    ['min_lot_max_risk_pct', '…only if that risk is at most', 'num', null, '%'],
  ]],
  ['Entries', [
    ['zone_entry', 'Entry zones', 'select', 'Layer = limit orders spread through the zone; first fill takes TP1, deepest takes the last TP.', [['layer', 'Layer limit orders'], ['market', 'One entry now']]],
    ['market_tolerance_pct', 'Market entry tolerance', 'num', 'How far past the written entry a market signal is still taken.', '%'],
    ['outside_zone', 'Price not at the entry / zone', 'select', 'Wait with a limit: limit orders at the written entry or zone, however far price has run (a late post waits for the retest; a signal whose stop was already hit is still skipped). Enter anyway: take it now unless it is too late (rule below). Skip: do not take it.', [['limit', 'Wait with a limit'], ['market', 'Enter anyway'], ['skip', 'Skip']]],
    ['late_skip_frac', 'Too late after (Enter anyway only)', 'num', 'With "Enter anyway": skip a market call once price has covered this share of the way from the entry to TP1. 1.0 = only when price is already at or past TP1. 0 = off.'],
    ['late_skip_zones', 'Treat late zones as recaps too', 'bool', 'Turn on for a channel that re-posts its VIP trades (QAS VIP SIGNAL). Leave off for channels that post zones ahead of time on purpose (Gold Trader Sunny).'],
    ['skip_if_tp1_passed', 'Skip if price is beyond TP1', 'bool'],
    ['on_first_fill', 'When the first zone order fills', 'select', 'A quick tap of the zone often fills only the first order. Market: cancel the deeper orders and take their volume now. Also at market: take it now and keep the limits too (more size if they fill later; they are cancelled at TP1).', [['keep', 'Keep the rest waiting'], ['market', 'Take the rest at market (cancel the limits)'], ['market_add', 'Also take the rest at market (limits stay until TP1)']]],
    ['pending_expiry_hours', 'Cancel unfilled orders after', 'num', '0 = never.', 'h'],
    ['missing_sl', 'Signal without a stop', 'select', null, [['skip', 'Skip it'], ['default', 'Use default stop']]],
    ['default_sl_pct', 'Default stop distance', 'num', null, '%'],
    ['missing_tp_rr', 'Signal without a target', 'num', 'TP at this R multiple. 0 = no TP.', 'R'],
  ]],
  ['Follow-ups', [
    ['notify', 'Telegram alerts for this channel', 'bool', 'Placed / skipped (with the reason) / filled / stop moved / closed with P&L. The end-of-day report at 21:00 includes every channel either way.'],
    ['follow_breakeven', 'Follow breakeven / "risk free"', 'bool'],
    ['cancel_pending_on_be', '"Risk free" also cancels unfilled orders', 'bool', 'No risk left means no orders left either.'],
    ['be_offset_pct', 'Breakeven offset', 'num', 'Entry ± this % of price, for spread and commission. Gold: 0.01 ≈ $0.40. Max 0.1. If it would sit past the price, plain entry is used.', '%'],
    ['be_min_profit_usd', 'Breakeven locks at least', 'num', 'Every breakeven stop locks at least this much profit per leg. If that is past the price, the stop goes to the entry and is lifted as soon as it fits. 0 = plain entry.', '$'],
    ['follow_move_sl', 'Follow move SL', 'bool'],
    ['allow_widen_sl', 'Allow widening the stop', 'bool'],
    ['follow_move_tp', 'Follow move TP', 'bool'],
    ['follow_close', 'Follow close all', 'bool'],
    ['follow_partial_close', 'Follow partial close', 'bool'],
    ['follow_cancel', 'Follow cancel pending', 'bool'],
    ['edit_updates', 'Follow edits of a signal', 'bool', 'Entry, stop and targets corrected by editing the message; instructions written into it ("TP1 hit ✅ SL to entry", "close now").'],
    ['edit_replace', 'Edited direction replaces the trade', 'bool', 'SELL edited to BUY (or another symbol): the old trade is closed and the corrected one taken.'],
    ['edit_window_minutes', 'Edits count for', 'num', 'Replacing a trade, or taking a skipped signal once corrected, only within this long after the signal.', 'min'],
    ['cancel_pending_after_tp', 'Cancel unfilled orders once TP n fills', 'num', '0 = keep them.', 'TP'],
    ['be_after_tp', 'Auto breakeven once TP n fills', 'num', '0 = off.', 'TP'],
    ['trail_ladder', 'Trail the stop up the TP ladder', 'bool', 'TP1 → breakeven, TP2 → TP1, TP3 → TP2 … as price reaches each target. Never loosens.'],
    ['stack_at_tp1', 'Stack at TP1', 'num', 'When TP1 is reached, add this many times the open volume at market, stop at the entry (risks only the TP1 distance). 0 = off.', '×'],
  ]],
  ['Filters & broker', [
    ['max_open_signals', 'Max open signals per channel', 'num', null, 'signals'],
    ['duplicate_window_minutes', 'Ignore repeats for', 'num', 'A signal from the same channel, same symbol and direction, with the same stop or entry as one still open from the last N minutes, is the same trade posted twice and is skipped. 0 = off.', 'min'],
    ['duplicate_price_pct', 'Repeat tolerance', 'num', 'How close (in % of price) the stop or entry must be to count as the same trade.', '%'],
    ['min_confidence', 'Min parse confidence', 'num', '0 - 1. Lower reads looser formats.'],
    ['skip_signals_with_links', 'Skip signals that carry a link', 'bool', 'A new signal whose message has a Telegram or web link is treated as an advert and not taken (XAUUSD Profit Trader posts adverts shaped like signals and deletes them). Follow-ups with links still act.'],
    ['only_admins', 'In groups, follow only the admins', 'bool', 'Members chat in groups too ("closed all", "move SL…"). Channels are unaffected.'],
    ['allowed_symbols', 'Only these symbols', 'list-str', 'Comma separated. Empty = all.'],
    ['symbol_suffix', 'Broker symbol suffix', 'text', 'e.g. .m or .pro'],
    ['symbol_map', 'Symbol map', 'map', 'One per line: channel name = broker name.'],
    ['magic', 'Magic number', 'num', 'Kept outside the strategies\' range so their trade manager never touches copied trades.'],
  ]],
];

function RuleControl({ def, value, set }) {
  const [k, , type, , extra] = def;
  if (type === 'bool') return <Switch checked={!!value} onChange={(v) => set(k, v)} />;
  if (type === 'select') return (
    <select className="ct-select" value={value ?? ''} onChange={(e) => set(k, e.target.value)}>
      {extra.map(([v, t]) => <option key={v} value={v}>{t}</option>)}
    </select>
  );
  if (type === 'list') return <input className="ct-input ct-mono" placeholder="equal" value={(value || []).join(', ')}
    onChange={(e) => set(k, e.target.value.split(',').map((x) => x.trim()).filter(Boolean).map(Number).filter((x) => !Number.isNaN(x)))} />;
  if (type === 'list-str') return <input className="ct-input ct-mono" placeholder="all" value={(value || []).join(', ')}
    onChange={(e) => set(k, e.target.value.split(',').map((x) => x.trim().toUpperCase()).filter(Boolean))} />;
  if (type === 'map') return <textarea className="ct-textarea ct-mono" rows={3} placeholder={'GOLD=XAUUSD'} defaultValue={mapText(value)}
    onBlur={(e) => set(k, parseMap(e.target.value))} />;
  if (type === 'text') return <input className="ct-input ct-mono" value={value ?? ''} onChange={(e) => set(k, e.target.value)} />;
  const input = <input className="ct-input ct-mono" type="number" step="any" value={value ?? ''}
    onChange={(e) => set(k, e.target.value === '' ? '' : Number(e.target.value))} />;
  return extra ? <div className="ct-affix" style={{ width: '100%' }}>{input}<span className="ct-affix__unit">{extra}</span></div> : input;
}

function Rules({ rules, defaults, onSave }) {
  // draft is null while nothing is edited, so background refreshes show through;
  // once edited, the draft is kept until saved or discarded
  const [draft, setDraft] = useState(null);
  const [state, setState] = useState('clean');
  const [open, setOpen] = useState(false);
  const r = draft ?? rules;
  const shown = open || state === 'dirty';
  const summary = r ? [
    r.risk_mode === 'fixed_lots' ? `${r.fixed_lots} lots per signal` : `${r.risk_pct}% risk per signal`,
    r.zone_entry === 'market' ? 'zones: one entry' : 'zones: layered limits',
    `not at entry: ${({ limit: 'limit order', skip: 'skip', market: 'take anyway' })[r.outside_zone || r.chase_rule] || r.outside_zone || r.chase_rule}`,
    r.follow_breakeven ? 'follows breakeven' : null, r.trail_ladder ? 'ladder trail' : null,
    r.max_open_signals ? `max ${r.max_open_signals} open per channel` : null,
  ].filter(Boolean).join(' · ') : '';
  const set = (k, v) => { setDraft((d) => ({ ...(d ?? rules), [k]: v })); setState('dirty'); };
  const save = async () => {
    setState('saving');
    try { await onSave(r); setDraft(null); setState('saved'); } catch { setState('dirty'); }
  };
  return (
    <Card id="ct-rules" icon={<Settings2 size={15} />} title="Rules"
      sub={shown ? 'How every signal is sized and placed, and which follow-ups are obeyed. Channel overrides take precedence.' : summary}
      onHeadClick={() => setOpen(!shown)}
      actions={<button className="btn btn-sm btn-secondary" onClick={() => setOpen(!shown)} disabled={state === 'dirty'}>
        {shown ? <><ChevronUp size={13} /> Hide</> : <><ChevronDown size={13} /> Edit rules</>}</button>}
      foot={shown && <>
        {state === 'dirty' && <span className="ct-dirty"><AlertTriangle size={13} /> Unsaved changes</span>}
        {state === 'saved' && <span className="ct-dirty" style={{ color: 'var(--green)' }}><CheckCircle2 size={13} /> Saved</span>}
        <button className="btn btn-sm btn-secondary" disabled={state !== 'dirty'} onClick={() => { setDraft(null); setState('clean'); }}>Discard</button>
        <button className="btn btn-sm btn-secondary" onClick={() => { setDraft({ ...defaults }); setState('dirty'); }}>Reset to defaults</button>
        <button className="btn btn-sm btn-primary" disabled={state !== 'dirty'} onClick={save}>{state === 'saving' ? 'Saving…' : 'Save rules'}</button>
      </>}>
      {shown && <div className="ct-rules">
        {RULES.map(([group, defs]) => (
          <div key={group} className="ct-group">
            <div className="ct-group__title">{group}</div>
            {defs.map((d) => {
              const stack = d[2] === 'map';
              return (
                <div key={d[0]} className={`ct-rule${stack ? ' ct-rule--stack' : ''}`}>
                  <div className="ct-rule__text">
                    <div className="ct-rule__name">{d[1]}</div>
                    {d[3] && <div className="ct-rule__help">{d[3]}</div>}
                  </div>
                  <div className={`ct-rule__ctl${d[2] === 'select' ? ' ct-rule__ctl--wide' : ''}`}><RuleControl def={d} value={r[d[0]]} set={set} /></div>
                </div>
              );
            })}
          </div>
        ))}
      </div>}
    </Card>
  );
}

// ── Message tester ──────────────────────────────────────────────────────────
const SAMPLE = 'Buy Gold 4487 - 4495\nStop Loss 4483\nTP1 4497\nTP2 4499\nTP3 4501\nTP4 Open (4504/4507/4512/4518)';

function ParseTester({ text, setText, channels }) {
  const [channelId, setChannelId] = useState('');
  const [res, setRes] = useState(null);
  const [err, setErr] = useState(null);
  const [busy, setBusy] = useState(false);
  const run = async () => {
    setErr(null); setBusy(true);
    try { setRes((await copytrade.parse(text, channelId || null)).data); } catch (e) { setErr(apiError(e)); }
    setBusy(false);
  };
  const p = res?.parsed;
  const plan = res?.plan;
  return (
    <Card id="ct-tester" icon={<Wand2 size={15} />} title="Test a message" sub="See how a message is read and exactly what would be placed now at live prices. Places nothing.">
      <div className="ct-form">
        <textarea className="ct-textarea ct-mono" rows={6} value={text} onChange={(e) => setText(e.target.value)} placeholder={SAMPLE} />
        <div style={{ display: 'flex', gap: 8 }}>
          <select className="ct-select" value={channelId} onChange={(e) => setChannelId(e.target.value)} style={{ flex: 1 }}>
            <option value="">Default rules</option>
            {channels.map((c) => <option key={c.id} value={c.id}>{c.title} rules</option>)}
          </select>
          {!text && <button className="btn btn-secondary" onClick={() => setText(SAMPLE)}>Use example</button>}
          <button className="btn btn-primary" disabled={!text.trim() || busy} onClick={run}><Play size={14} /> {busy ? 'Reading…' : 'Test'}</button>
        </div>
      </div>
      {err && <div style={{ marginTop: 12 }}><Note tone="err">{err}</Note></div>}
      {p && (
        <div className="ct-result">
          <div className="ct-result__head">
            <KindPill kind={p.kind} />
            {p.symbol && <b style={{ fontSize: '0.85rem' }}>{p.symbol}</b>}
            {p.side && <Pill tone={p.side === 'BUY' ? 'green' : 'red'} plain>{p.side} {p.order_type !== 'MARKET' ? p.order_type : ''}</Pill>}
            <span className="ct-hint" style={{ marginLeft: 'auto' }}>confidence {Math.round((p.confidence || 0) * 100)}%</span>
          </div>
          {p.kind === 'OPEN' ? (
            <dl className="ct-kv" style={{ margin: 0 }}>
              <div><dt>Entry</dt><dd>{p.entry_low != null && p.entry_low !== p.entry_high ? `${p.entry_low} – ${p.entry_high}` : (p.entry ?? 'market')}</dd></div>
              <div><dt>Stop</dt><dd>{p.sl ?? '—'}</dd></div>
              <div><dt>Targets</dt><dd>{p.tps?.length ? `${p.tps.length}: ${p.tps[0]} … ${p.tps[p.tps.length - 1]}` : '—'}</dd></div>
            </dl>
          ) : (
            <div className="ct-result__section">
              {p.kind === 'BREAKEVEN' && 'Moves the stop of the signal it replies to (or the latest one) to its entry.'}
              {p.kind === 'MOVE_SL' && `Moves the stop to ${p.new_price}.`}
              {p.kind === 'MOVE_TP' && `Moves ${p.tp_index ? `TP${p.tp_index}` : 'the targets'} to ${p.new_price}.`}
              {p.kind === 'CLOSE' && `Closes ${p.close_fraction < 1 ? `${Math.round(p.close_fraction * 100)}% of` : 'all of'} ${p.applies_to === 'all' ? 'every open signal on the channel' : 'the signal it replies to'}.`}
              {p.kind === 'CANCEL' && 'Cancels the unfilled orders of the signal it replies to. Filled positions stay open.'}
              {p.kind === 'INFO' && 'Information only - nothing is done.'}
              {p.kind === 'NONE' && 'Not a signal - ignored.'}
            </div>
          )}
          {p.notes?.length > 0 && <div className="ct-result__section" style={{ color: 'var(--yellow)' }}>{p.notes.join('; ')}</div>}
          {res.plan_reason && <div className="ct-result__section"><Note tone="warn">Would be skipped: {res.plan_reason}</Note></div>}
          {plan?.ok && (
            <div className="ct-result__section">
              <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center', marginBottom: 8 }}>
                <b style={{ color: 'var(--text-primary)' }}>{plan.symbol}</b>
                <Pill tone="blue" plain>{plan.order_type === 'LAYER' ? 'Layered limits' : plan.order_type}</Pill>
                <span>stop <span className="ct-mono">{plan.sl}</span></span>
                <span style={{ marginLeft: 'auto' }}>risk <b className="ct-mono" style={{ color: 'var(--text-primary)' }}>${plan.risk_dollars}</b></span>
              </div>
              <table className="ct-table">
                <thead><tr><th>Leg</th><th>Order</th><th>Entry</th><th>Lots</th><th>Target</th></tr></thead>
                <tbody>{plan.legs.map((l) => (
                  <tr key={l.leg}><td>TP{l.leg}</td><td>{(l.kind || plan.order_type).toLowerCase()}</td><td className="num">{l.entry ?? plan.entry}</td>
                    <td className="num">{l.volume}</td><td className="num">{l.tp ?? 'open'}</td></tr>
                ))}</tbody>
              </table>
              {plan.notes?.length > 0 && <p className="ct-hint" style={{ marginTop: 8 }}>{plan.notes.join('; ')}</p>}
            </div>
          )}
        </div>
      )}
    </Card>
  );
}

// ── Channel history ─────────────────────────────────────────────────────────
function HistoryPanel({ channel, onClose, onTest }) {
  const [filter, setFilter] = useState('signals');
  const { data = [], isLoading, error, refetch, isFetching } = useQuery({
    queryKey: qk('ct-history', channel.id), queryFn: () => copytrade.history(channel.id, 300).then((r) => r.data) });
  const counts = useMemo(() => data.reduce((a, m) => { a[m.parsed.kind] = (a[m.parsed.kind] || 0) + 1; return a; }, {}), [data]);
  const shown = data.filter((m) => filter === 'all' || (filter === 'signals' ? m.parsed.kind === 'OPEN'
    : !['OPEN', 'NONE', 'INFO'].includes(m.parsed.kind)));
  return (
    <Card icon={<History size={15} />} title={`History · ${channel.title}`} sub="Recent messages and how each one is read."
      actions={<>
        <button className="ct-iconbtn" onClick={() => refetch()} title="Reload"><RefreshCw size={14} className={isFetching ? 'spin' : ''} /></button>
        <button className="ct-iconbtn" onClick={onClose} title="Close"><X size={15} /></button>
      </>}>
      {isLoading && <p className="ct-hint">Reading the channel…</p>}
      {error && <Note tone="err">{apiError(error)}</Note>}
      {!!data.length && (
        <div className="ct-chips" style={{ marginBottom: 6 }}>
          {[['signals', `Signals ${counts.OPEN || 0}`], ['follow', `Follow-ups ${data.filter((m) => !['OPEN', 'NONE', 'INFO'].includes(m.parsed.kind)).length}`], ['all', `All ${data.length}`]].map(([k, t]) => (
            <button key={k} className={`ct-chip${filter === k ? ' is-on' : ''}`} onClick={() => setFilter(k)}>{t}</button>
          ))}
        </div>
      )}
      <div className="ct-scroll">
        {shown.map((m) => (
          <div key={m.id} className="ct-msg">
            <div className="ct-msg__meta">
              <KindPill kind={m.parsed.kind} />
              <span>#{m.id}</span>{m.reply_to && <span>↩ #{m.reply_to}</span>}
              <span>{m.date?.replace('T', ' ').slice(0, 16)}</span>
              <button className="btn btn-sm btn-secondary" style={{ marginLeft: 'auto' }} onClick={() => onTest(m.text)}><Wand2 size={12} /> Test</button>
            </div>
            <pre>{m.text}</pre>
          </div>
        ))}
        {!isLoading && !error && !shown.length && <div className="ct-empty">Nothing here.</div>}
      </div>
    </Card>
  );
}

// ── Signal log ──────────────────────────────────────────────────────────────
function SignalLog({ channels }) {
  const [open, setOpen] = useState(null);
  const [filter, setFilter] = useState('all');
  const [chan, setChan] = useState('');
  const [q, setQ] = useState('');
  const [limit, setLimit] = useState(50);
  const names = Object.fromEntries(channels.map((c) => [c.id, c.title]));
  const { data = [], refetch, isFetching } = useQuery({ queryKey: qk('ct-signals'), queryFn: () => copytrade.signals({ limit: 300 }).then((r) => r.data),
    refetchInterval: 10000 });
  const orders = useQuery({ queryKey: qk('ct-orders', open), queryFn: () => copytrade.orders(open).then((r) => r.data), enabled: !!open });
  const base = data.filter((s) => s.kind !== 'NONE' && (!chan || String(s.channel_id) === chan)
    && (!q || `${s.text} ${s.detail}`.toLowerCase().includes(q.toLowerCase())));
  const count = (f) => base.filter(f).length;
  const F = { all: () => true, signals: (s) => s.kind === 'OPEN', follow: (s) => s.kind !== 'OPEN',
    problems: (s) => ['ERROR', 'SKIPPED', 'PARTIAL'].includes(s.status) };
  const rows = base.filter(F[filter]);
  return (
    <Card id="ct-log" icon={<Send size={15} />} title="Signal log" sub="Every signal and follow-up seen and what was done. Chatter is hidden. Click a row for the orders."
      actions={<button className="ct-iconbtn" onClick={() => refetch()} title="Reload"><RefreshCw size={14} className={isFetching ? 'spin' : ''} /></button>}>
      <div className="ct-toolbar">
        <div className="ct-chips">
          {[['all', 'All'], ['signals', 'Signals'], ['follow', 'Follow-ups'], ['problems', 'Skipped & errors']].map(([k, t]) => (
            <button key={k} className={`ct-chip${filter === k ? ' is-on' : ''}`} onClick={() => { setFilter(k); setLimit(50); }}>{t} <span className="ct-chip__n">{count(F[k])}</span></button>
          ))}
        </div>
        <div className="ct-toolbar__right">
          <select className="ct-select ct-select--sm" value={chan} onChange={(e) => { setChan(e.target.value); setLimit(50); }}>
            <option value="">All channels</option>
            {channels.map((c) => <option key={c.id} value={String(c.id)}>{c.title}</option>)}
          </select>
          <div className="ct-affix ct-affix--sm">
            <input className="ct-input" placeholder="Search messages" value={q} onChange={(e) => { setQ(e.target.value); setLimit(50); }} />
            <span className="ct-affix__unit"><Search size={13} /></span>
          </div>
        </div>
      </div>
      {!rows.length ? <div className="ct-empty"><Inbox size={26} /><div>Nothing here.</div></div> : (
        <div className="ct-logbox">
          <table className="ct-table">
            <thead><tr><th>Time</th><th>Channel</th><th>Type</th><th>Message</th><th>Result</th><th>Detail</th><th /></tr></thead>
            <tbody>
              {rows.slice(0, limit).map((s) => (
                <Fragment key={s.id}>
                  <tr className={`is-click${open === s.id ? ' is-open' : ''}`} onClick={() => setOpen(open === s.id ? null : s.id)}>
                    <td className="num" style={{ whiteSpace: 'nowrap' }}>{s.created_at?.replace('T', ' ').slice(5, 16)}</td>
                    <td style={{ whiteSpace: 'nowrap' }}>{names[s.channel_id] || '—'}</td>
                    <td><KindPill kind={s.kind} />{s.edited && <span className="ct-hint"> edited</span>}</td>
                    <td><div className="ct-trunc">{s.text}</div></td>
                    <td><Pill tone={STATUS[s.status] || 'muted'}>{s.status === 'DRY_RUN' ? 'Dry run' : s.status.toLowerCase()}</Pill></td>
                    <td><div className="ct-trunc" style={{ maxWidth: 280 }}>{s.detail}</div></td>
                    <td>{open === s.id ? <ChevronUp size={14} /> : <ChevronDown size={14} />}</td>
                  </tr>
                  {open === s.id && (
                    <tr className="is-open"><td colSpan={7}>
                      <div className="ct-detail">
                        <pre>{s.text}</pre>
                        {s.actions?.length > 0 && <ul>{s.actions.map((a, i) => <li key={i}>{a}</li>)}</ul>}
                        {orders.data?.length > 0 && (
                          <table className="ct-table">
                            <thead><tr><th>Leg</th><th>Ticket</th><th>Order</th><th>Lots</th><th>Entry</th><th>Stop</th><th>Target</th><th>Status</th></tr></thead>
                            <tbody>{orders.data.map((o) => (
                              <tr key={o.id}><td>TP{o.leg}</td><td className="num">{o.ticket ?? '—'}</td><td>{o.side} {o.kind.toLowerCase()}</td>
                                <td className="num">{o.volume}</td><td className="num">{o.entry}</td><td className="num">{o.sl}</td>
                                <td className="num">{o.tp ?? 'open'}</td><td title={o.detail}>{o.status.toLowerCase()}</td></tr>
                            ))}</tbody>
                          </table>
                        )}
                      </div>
                    </td></tr>
                  )}
                </Fragment>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {rows.length > limit && (
        <div className="ct-more">
          <span className="ct-hint">Showing {limit} of {rows.length}</span>
          <button className="btn btn-sm btn-secondary" onClick={() => setLimit(limit + 100)}>Show more</button>
        </div>
      )}
    </Card>
  );
}

// ── backtest ────────────────────────────────────────────────────────────────
const usd = (v) => (v == null ? '—' : `${v < 0 ? '-' : ''}$${Math.abs(v).toLocaleString(undefined, { maximumFractionDigits: 2 })}`);
const pct = (v) => (v == null ? '—' : `${(v * 100).toFixed(0)}%`);
const tone = (v) => (v == null ? undefined : v > 0 ? 'var(--success, #16a34a)' : v < 0 ? 'var(--danger, #dc2626)' : undefined);

function CopyBacktest({ channels, sel, setSel }) {
  const [f, setF] = useState({ days: 60, balance: 10000, risk_pct: 1, compound: true, own_rules: true,
    sl_fraction: 1, scheme: 'equal', be_after_tp1: true, max_open_total: 0, chase_rule: 'limit', tol_pct: 0.15,
    compare_chase: false, optimise_exits: false });
  const [strats, setStrats] = useState([]);
  const [job, setJob] = useState(null);
  const [res, setRes] = useState(null);
  const [err, setErr] = useState(null);
  const [range, setRange] = useState(null);
  const [srcFilter, setSrcFilter] = useState('all');
  const backtests = useQuery({ queryKey: qk('ct-bt-strats'), queryFn: () => getBacktests().then((r) => r.data), staleTime: 60000 });
  useQuery({ // polls the running job; results land in state
    queryKey: qk('ct-bt-job', job), enabled: !!job, refetchInterval: (q) => (q.state.data?.status === 'running' ? 2000 : false),
    queryFn: () => copytrade.backtestPoll(job).then((r) => {
      if (r.data.status === 'done') { setRes(r.data.result); setJob(null); }
      if (r.data.status === 'error') { setErr(r.data.error); setJob(null); }
      return r.data;
    }),
  });
  const set = (k) => (e) => setF({ ...f, [k]: e.target.type === 'checkbox' ? e.target.checked : e.target.value });
  const toggle = (arr, setArr, v) => setArr(arr.includes(v) ? arr.filter((x) => x !== v) : [...arr, v]);
  const run = async () => {
    setErr(null); setRes(null); setSrcFilter('all');
    const body = { channel_ids: sel, strategy_backtest_ids: strats, days: +f.days, balance: +f.balance, risk_pct: +f.risk_pct,
      compound: f.compound, max_open_total: +f.max_open_total || 0, compare_chase: f.compare_chase, optimise_exits: f.optimise_exits };
    if (!f.own_rules) Object.assign(body, { sl_fraction: +f.sl_fraction, scheme: f.scheme, be_after_tp1: f.be_after_tp1,
      chase_rule: f.chase_rule, tol_pct: +f.tol_pct });
    try { setJob((await copytrade.backtestStart(body)).data.job_id); } catch (e) { setErr(apiError(e)); }
  };
  const checkRange = async () => {
    setErr(null); setRange('loading');
    try { setRange((await copytrade.backtestRange(sel)).data); } catch (e) { setErr(apiError(e)); setRange(null); }
  };
  const pf = res?.portfolio;
  const trades = (res?.trades || []).filter((t) => srcFilter === 'all' || t.source === srcFilter);
  const curve = (pf?.curve || []).map((p) => ({ ...p, d: p.t?.slice(5, 16).replace('T', ' ') }));
  // signals that never became a trade, by reason, per source
  const notTaken = useMemo(() => {
    const out = {};
    (res?.trades || []).filter((t) => t.status !== 'FILLED').forEach((t) => {
      const why = t.note || t.status?.toLowerCase().replace(/_/g, ' ') || 'not taken';
      out[t.source] = out[t.source] || {};
      out[t.source][why] = (out[t.source][why] || 0) + 1;
    });
    return out;
  }, [res]);
  const pickedNames = channels.filter((c) => sel.includes(c.id)).map((c) => c.title || c.chat_id);
  return (
    <Card id="ct-backtest" icon={<FlaskConical size={15} />} title="Backtest channels"
      sub="Replays each channel's own Telegram messages on this account's MT5 prices with its copy rules, then runs them with money - alone, together, or alongside saved strategy backtests. Places nothing.">
      <div className="ct-bt-layout">
        <div className="ct-bt-panel">
          <div className="ct-bt-panel__title">1 · What to test</div>
          <div className="ct-chips">
            {channels.map((c) => (
              <button key={c.id} className={`ct-chip${sel.includes(c.id) ? ' is-on' : ''}`} onClick={() => toggle(sel, setSel, c.id)}
                title={c.enabled ? 'Copying' : 'Watched only'}>
                <span className={`ct-dot${c.enabled ? ' is-live' : ''}`} />{c.title || c.chat_id}{isNew(c) && <span className="ct-new">new</span>}
              </button>
            ))}
            {channels.length > 1 && <button className="ct-chip ct-chip--ghost" onClick={() => setSel(sel.length === channels.length ? [] : channels.map((c) => c.id))}>{sel.length === channels.length ? 'Clear' : 'All'}</button>}
          </div>
          <p className="ct-hint" style={{ marginTop: 6 }}><span className="ct-dot is-live" /> copying now · <span className="ct-dot" /> watched only</p>
          {backtests.data?.length > 0 && (
            <details className="ct-bt-strats">
              <summary className="ct-hint">Add saved strategy backtests to the portfolio ({strats.length} picked)</summary>
              <div className="ct-chips" style={{ marginTop: 8 }}>
                {backtests.data.slice(0, 40).map((b) => (
                  <button key={b.id} className={`ct-chip${strats.includes(b.id) ? ' is-on' : ''}`} onClick={() => toggle(strats, setStrats, b.id)}
                    title={`${b.total_trades ?? '?'} trades`}>{b.title || `${b.strategy_id} ${b.symbol}`}</button>
                ))}
              </div>
            </details>
          )}
        </div>
        <div className="ct-bt-panel">
          <div className="ct-bt-panel__title">2 · Money and settings</div>
          <div className="ct-bt-form">
            <Field label="Days back"><input className="ct-input" type="number" min="1" max="365" value={f.days} onChange={set('days')} /></Field>
            <Field label="Starting balance"><input className="ct-input" type="number" value={f.balance} onChange={set('balance')} /></Field>
            <Field label="Risk per signal %"><input className="ct-input" type="number" step="0.1" value={f.risk_pct} onChange={set('risk_pct')} /></Field>
            <Field label="Max open (all)" hint="0 = no limit"><input className="ct-input" type="number" min="0" value={f.max_open_total} onChange={set('max_open_total')} /></Field>
          </div>
          <div className="ct-bt-switches">
            <Switch checked={f.compound} onChange={(v) => setF({ ...f, compound: v })} label="Compound" sub={f.compound ? 'risk % of current equity' : 'risk % of the starting balance'} />
            <Switch checked={f.own_rules} onChange={(v) => setF({ ...f, own_rules: v })} label="Each channel's own rules" sub="stop, split, breakeven, late signals, follow-ups" />
            <Switch checked={f.compare_chase} onChange={(v) => setF({ ...f, compare_chase: v })} label="Compare late-signal settings" sub="take anyway / wait at entry / skip" />
            <Switch checked={f.optimise_exits} onChange={(v) => setF({ ...f, optimise_exits: v })} label="Tune exits" sub="judged on signals it never saw" />
          </div>
          {!f.own_rules && (
            <div className="ct-bt-form" style={{ marginTop: 10 }}>
              <Field label="Stop fraction" hint="1 = provider's stop"><input className="ct-input" type="number" step="0.05" min="0.3" max="1" value={f.sl_fraction} onChange={set('sl_fraction')} /></Field>
              <Field label="Split over targets">
                <select className="ct-select" value={f.scheme} onChange={set('scheme')}>
                  <option value="equal">Equal</option><option value="tp1">All at TP1</option>
                  <option value="front">Front 50/30/20</option><option value="back">Back 20/30/50</option>
                </select>
              </Field>
              <Field label="Late signal">
                <select className="ct-select" value={f.chase_rule} onChange={set('chase_rule')}>
                  <option value="limit">Wait at the entry</option><option value="skip">Skip it</option><option value="market">Take it at market</option>
                </select>
              </Field>
              <Field label="Late after %" hint="past the written entry"><input className="ct-input" type="number" step="0.05" min="0" value={f.tol_pct} onChange={set('tol_pct')} /></Field>
              <Field label=" "><Switch checked={f.be_after_tp1} onChange={(v) => setF({ ...f, be_after_tp1: v })} label="Breakeven after TP1" /></Field>
            </div>
          )}
        </div>
      </div>
      <div className="ct-bt-actions">
        <button className="btn btn-primary" disabled={!!job || (!sel.length && !strats.length)} onClick={run}>
          <Play size={14} /> {job ? 'Running…' : 'Run backtest'}</button>
        <button className="btn btn-secondary" disabled={!sel.length || range === 'loading'} onClick={checkRange}>
          <Search size={14} /> {range === 'loading' ? 'Checking…' : 'How far back can I go?'}</button>
        <span className="ct-hint ct-bt-actions__what">
          {sel.length || strats.length ? `${[...pickedNames, ...(strats.length ? [`${strats.length} strategy backtest${strats.length > 1 ? 's' : ''}`] : [])].join(', ')} · last ${f.days} days`
            : 'Pick a channel above, or press the flask on a channel.'}
        </span>
      </div>
      {job && <Note>Reading Telegram history and MT5 prices… the first run of a channel takes longest (cached for an hour).</Note>}
      {err && <Note tone="err">{err}</Note>}
      {range && range !== 'loading' && (
        <div style={{ overflowX: 'auto', margin: '12px 0' }}>
          <table className="ct-table">
            <thead><tr><th>Channel</th><th>First message</th><th>Signals, last 30 days</th><th>Symbols</th></tr></thead>
            <tbody>{range.channels.map((c) => (
              <tr key={c.channel_id}><td>{c.title}</td><td className="num">{c.first_message || '—'}</td><td className="num">{c.signals_last_30d}</td>
                <td>{Object.entries(c.symbols).map(([s, n]) => `${s} ×${n}`).join(', ') || '—'}</td></tr>
            ))}</tbody>
          </table>
          <p className="ct-hint">Prices: {Object.entries(range.prices).map(([s, p]) => `${s} → ${p.broker_symbol || 'not on this account'}${p.m1_from ? ` (M1 from ${p.m1_from})` : ''}`).join(' · ')}</p>
        </div>
      )}
      {pf && (
        <div className="ct-bt-results">
          <div className="ct-bt-panel__title">Results</div>
          <div className="ct-bt-tiles">
            {[['End balance', usd(pf.end_balance)], ['Net', usd(pf.net), pf.net], ['Return', pf.return_pct == null ? '—' : `${pf.return_pct}%`, pf.return_pct],
              ['Max drawdown', `${usd(pf.max_dd_usd)} (${pf.max_dd_pct}%)`], ['Trades', pf.trades], ['Max open at once', `${pf.max_concurrent_trades} (${pf.max_concurrent_risk_pct}% risk)`],
              ['Worst day', pf.worst_day ? `${pf.worst_day[0]} ${usd(pf.worst_day[1])}` : '—'], ['Losing days', `${pf.losing_days} of ${pf.trading_days}`]]
              .map(([k, v, c]) => <div key={k} className="ct-bt-tile"><span>{k}</span><b style={{ color: tone(c) }}>{v}</b></div>)}
          </div>
          {curve.length > 1 && (
            <div style={{ height: 220, margin: '8px 0 14px' }}>
              <ResponsiveContainer>
                <LineChart data={curve} margin={{ top: 6, right: 10, bottom: 0, left: 0 }}>
                  <CartesianGrid stroke="var(--border-subtle)" vertical={false} />
                  <XAxis dataKey="d" tick={{ fontSize: 10 }} minTickGap={40} />
                  <YAxis tick={{ fontSize: 10 }} domain={['auto', 'auto']} width={70} tickFormatter={(v) => v.toLocaleString()} />
                  <Tooltip formatter={(v) => usd(v)} labelFormatter={(l, p) => `${l} ${p?.[0]?.payload?.source || ''}`} />
                  <Line type="stepAfter" dataKey="equity" dot={false} strokeWidth={1.6} stroke="var(--accent, #6366f1)" isAnimationActive={false} />
                </LineChart>
              </ResponsiveContainer>
            </div>
          )}
          <div style={{ overflowX: 'auto' }}>
            <table className="ct-table">
              <thead><tr><th>Source</th><th>Signals</th><th>Filled</th><th>TP1 hit</th><th>Win rate</th><th>Net R</th><th>Portfolio P&L</th>
                <th>Best / worst R</th><th>Max DD R</th><th>Losing streak</th><th>Settings</th></tr></thead>
              <tbody>
                {res.channels.map((c) => (
                  <tr key={c.channel_id} className="is-click" onClick={() => setSrcFilter(srcFilter === c.title ? 'all' : c.title)}>
                    <td>{c.title}{c.history_capped && <span className="ct-hint"> (history capped)</span>}</td>
                    <td className="num">{c.signals}</td><td className="num">{c.filled}</td><td className="num">{pct(c.tp1_hit_rate)}</td>
                    <td className="num">{pct(c.split_win_rate)}</td><td className="num" style={{ color: tone(c.net_r_split) }}>{c.net_r_split ?? '—'}</td>
                    <td className="num" style={{ color: tone(pf.by_source[c.title]?.pnl) }}>{usd(pf.by_source[c.title]?.pnl)}</td>
                    <td className="num">{c.best_r ?? '—'} / {c.worst_r ?? '—'}</td><td className="num">{c.max_dd_r ?? '—'}</td>
                    <td className="num">{c.max_losing_streak ?? '—'}</td>
                    <td className="ct-hint">stop ×{c.settings.sl_fraction}, {Array.isArray(c.settings.scheme) ? c.settings.scheme.join('/') : c.settings.scheme}{c.settings.be_after_tp1 ? ', BE@TP1' : ''}{c.settings.max_open ? `, max ${c.settings.max_open}` : ''}</td>
                  </tr>
                ))}
                {res.strategies.map((s) => (
                  <tr key={s.backtest_id} className="is-click" onClick={() => setSrcFilter(srcFilter === s.title ? 'all' : s.title)}>
                    <td>{s.title} <span className="ct-hint">strategy</span></td><td className="num">{s.trades}</td><td colSpan={4} />
                    <td className="num" style={{ color: tone(pf.by_source[s.title]?.pnl) }}>{usd(pf.by_source[s.title]?.pnl)}</td><td colSpan={4} className="ct-hint">{s.from} → {s.to}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {Object.keys(notTaken).length > 0 && (
            <div className="ct-nottaken">
              {Object.entries(notTaken).map(([src, why]) => (
                <div key={src}><b>{src}</b> · not traded: {Object.entries(why).sort((x, y) => y[1] - x[1]).map(([w, n]) => `${w} ×${n}`).join(' · ')}</div>
              ))}
            </div>
          )}
          {res.channels.some((c) => c.chase_compare) && (
            <>
              <h4 className="ct-card__title" style={{ margin: '14px 0 6px' }}>Late signals <span className="ct-hint">what each setting would have made · ● = the channel's current rule</span></h4>
              <div style={{ overflowX: 'auto' }}>
                <table className="ct-table">
                  <thead><tr><th>Channel</th><th>Late signal</th><th>After</th><th>Filled</th><th>Skipped late</th><th>Never filled</th><th>Win rate</th><th>Avg R</th><th>Net R</th><th>Max DD R</th></tr></thead>
                  <tbody>{res.channels.filter((c) => c.chase_compare).flatMap((c) => {
                    const best = Math.max(...c.chase_compare.map((x) => x.net_r_split ?? -1e9));
                    return c.chase_compare.map((x, i) => (
                      <tr key={`${c.channel_id}-${i}`} style={x.net_r_split === best ? { fontWeight: 600 } : undefined}>
                        <td>{i === 0 ? c.title : ''}</td>
                        <td>{x.current ? '● ' : ''}{({ market: 'take anyway', limit: 'wait at entry', skip: 'skip' })[x.chase_rule]}</td>
                        <td className="num">{x.chase_rule === 'market' ? '—' : `${x.tol_pct}%`}</td>
                        <td className="num">{x.filled ?? 0}</td><td className="num">{x.skipped_late ?? 0}</td><td className="num">{x.no_fill ?? 0}</td>
                        <td className="num">{pct(x.split_win_rate)}</td><td className="num">{x.avg_r_split ?? '—'}</td>
                        <td className="num" style={{ color: tone(x.net_r_split) }}>{x.net_r_split ?? '—'}</td><td className="num">{x.max_dd_r ?? '—'}</td>
                      </tr>));
                  })}</tbody>
                </table>
              </div>
            </>
          )}
          {res.channels.some((c) => c.optimise !== undefined) && (
            <>
              <h4 className="ct-card__title" style={{ margin: '14px 0 6px' }}>Exit tuning <span className="ct-hint">tuned on the first 70% of signals, scored on the last 30% it never saw</span></h4>
              <div style={{ overflowX: 'auto' }}>
                <table className="ct-table">
                  <thead><tr><th>Channel</th><th>As posted (avg R, unseen)</th><th>Best found</th><th>Avg R tuned → unseen</th><th>Neighbours on unseen</th><th>Unseen from</th></tr></thead>
                  <tbody>{res.channels.filter((c) => c.optimise !== undefined).map((c) => {
                    const o = c.optimise;
                    if (!o) return <tr key={c.channel_id}><td>{c.title}</td><td colSpan={5} className="ct-hint">too few filled signals (needs 15+ in the tuning part)</td></tr>;
                    const b = o.best;
                    return (
                      <tr key={c.channel_id}>
                        <td>{c.title}</td><td className="num">{o.baseline?.test_R ?? '—'}</td>
                        <td>stop ×{b.sl}, {b.split}, {b.be === true || b.be === 1 ? 'BE after TP1' : b.be ? `BE after TP${b.be}` : 'no auto-BE'}</td>
                        <td className="num">{b.train_R} → <b style={{ color: tone(b.test_R - (o.baseline?.test_R ?? 0)) }}>{b.test_R}</b></td>
                        <td className="num">{o.neighbours_test_R}</td><td className="num">{o.first_test_day}</td>
                      </tr>);
                  })}</tbody>
                </table>
                <p className="ct-hint">Trust a tuned setting only when it beats "as posted" on the unseen signals AND its neighbours (one step either side) do too.</p>
              </div>
            </>
          )}
          <h4 className="ct-card__title" style={{ margin: '14px 0 6px' }}>Trades {srcFilter !== 'all' && `· ${srcFilter}`} <span className="ct-hint">signal vs market (click a source above to filter)</span></h4>
          <div style={{ overflowX: 'auto' }} className="ct-scroll">
            <table className="ct-table">
              <thead><tr><th>Time</th><th>Source</th><th>Signal</th><th>Market then</th><th>Written entry</th><th>Our fill</th><th>Slippage</th>
                <th>Wait</th><th>Ended</th><th>R</th><th>Portfolio $</th><th>Live copier</th></tr></thead>
              <tbody>{trades.slice(0, 500).map((t, i) => (
                <tr key={i} title={t.text}>
                  <td className="num" style={{ whiteSpace: 'nowrap' }}>{t.time?.slice(5, 16).replace('T', ' ')}</td>
                  <td style={{ whiteSpace: 'nowrap' }}>{t.source}</td>
                  <td style={{ whiteSpace: 'nowrap' }}>{t.side} {t.symbol} {t.order_type ? t.order_type.toLowerCase() : ''}</td>
                  <td className="num">{t.market_at_signal ?? '—'}</td><td className="num">{t.signal_entry ?? 'market'}</td>
                  <td className="num">{t.fill_price ?? '—'}</td>
                  <td className="num">{t.slippage == null ? '—' : `${t.slippage} (${t.slippage_r}R)`}</td>
                  <td className="num">{t.wait_min == null ? '—' : `${t.wait_min}m`}</td>
                  <td>{t.status === 'FILLED' ? (t.exit_reason || '—') : <span className="ct-hint">{t.note || t.status.toLowerCase()}</span>}</td>
                  <td className="num" style={{ color: tone(t.r) }}>{t.r ?? '—'}</td>
                  <td className="num" style={{ color: tone(t.portfolio_pnl) }}>{t.portfolio_skipped ? <span className="ct-hint">skipped (max open)</span> : usd(t.portfolio_pnl)}</td>
                  <td>{t.live ? <span title={t.live.detail}>{t.live.status.toLowerCase()}{t.live.net != null ? ` ${usd(t.live.net)}` : ''}</span> : <span className="ct-hint">—</span>}</td>
                </tr>
              ))}</tbody>
            </table>
            {trades.length > 500 && <p className="ct-hint">Showing the first 500 of {trades.length}.</p>}
          </div>
          <p className="ct-hint" style={{ marginTop: 8 }}>Method: {res.method}.</p>
        </div>
      )}
    </Card>
  );
}

// ── page ────────────────────────────────────────────────────────────────────
export default function CopyTrading() {
  const qc = useQueryClient();
  const { data: st, refetch, error, isFetching } = useQuery({ queryKey: qk('ct-status'), queryFn: () => copytrade.status().then((r) => r.data),
    refetchInterval: 15000 });
  const { data: channels = [] } = useQuery({ queryKey: qk('ct-channels'), queryFn: () => copytrade.channels().then((r) => r.data) });
  const [history, setHistory] = useState(null);
  const [testText, setTestText] = useState('');
  const [btSel, setBtSel] = useState([]);
  const backtestChannel = (c) => { setBtSel([c.id]); setTimeout(() => jump('ct-backtest'), 0); };
  const testMessage = (text) => { setTestText(text); setTimeout(() => jump('ct-tester'), 0); };
  const save = (d) => copytrade.saveSettings(d).then(() => qc.invalidateQueries({ queryKey: qk('ct-status') }));
  const tg = st?.telegram;
  const setLive = (live) => {
    if (live && !window.confirm('Send REAL orders to the MT5 account this server is connected to?')) return;
    save({ dry_run: !live });
  };

  return (
    <div className="ct-page">
      <div className="ct-header">
        <div>
          <h2><Copy size={22} /> Copy Trading</h2>
          <p>
            Copies signals from Telegram channels into the MT5 account this server trades. A signal opens one position per target,
            sized from your total risk; entry zones become limit orders through the zone. Replies like <i>"SL to entry"</i>,
            <i> "move SL to 2352"</i>, <i>"close half"</i> or <i>"cancelling limit orders"</i> are applied to the signal they answer.
          </p>
          <div className="ct-status">
            {tg && <Pill tone={tg.logged_in ? 'green' : 'yellow'}>{tg.logged_in ? `Telegram · ${tg.user}` : 'Telegram not connected'}</Pill>}
            {tg?.logged_in && <Pill tone={tg.watching ? 'green' : 'red'}>{tg.watching ? `Watching ${tg.watched_chats} chat${tg.watched_chats === 1 ? '' : 's'}` : 'Not watching'}</Pill>}
            {st && <Pill tone={!st.enabled ? 'muted' : st.dry_run ? 'blue' : 'red'}>{!st.enabled ? 'Copying off' : st.dry_run ? 'Dry run' : 'Live orders'}</Pill>}
            <button className="ct-iconbtn" onClick={() => refetch()} title="Refresh"><RefreshCw size={13} className={isFetching ? 'spin' : ''} /></button>
            <button className="btn btn-sm btn-secondary" title="The end-of-day report (sent automatically at 21:00 Lagos) for today so far"
              onClick={() => copytrade.dailyReport(true).then(() => window.alert('Sent to Telegram.')).catch((e) => window.alert(apiError(e)))}>
              <Send size={13} /> Send today&apos;s report</button>
          </div>
        </div>
        {st && (
          <div className="ct-controls">
            <Switch checked={st.enabled} onChange={(v) => save({ enabled: v })} label="Copying" sub={st.enabled ? 'Acting on new messages' : 'Paused'} />
            <span className="ct-controls__sep" />
            <div className="ct-field">
              <span className="ct-label">Mode</span>
              <div className="ct-seg">
                <button className={st.dry_run ? 'is-on is-dry' : ''} onClick={() => setLive(false)}>Dry run</button>
                <button className={!st.dry_run ? 'is-on is-live' : ''} onClick={() => !st.dry_run || setLive(true)}>Live</button>
              </div>
            </div>
          </div>
        )}
      </div>

      {tg && !tg.telethon && <Note tone="err">Telethon is not installed on this server - redeploy to install it.</Note>}
      {tg?.last_error && <Note tone="warn">Last error: {tg.last_error}</Note>}
      {error && <Note tone="err">{apiError(error)}</Note>}

      <nav className="ct-subnav">
        {[['ct-channels', 'Channels'], ['ct-tester', 'Test a message'], ['ct-backtest', 'Backtest'], ['ct-log', 'Signal log'], ['ct-rules', 'Rules']].map(([id, t]) => (
          <button key={id} onClick={() => jump(id)}>{t}</button>
        ))}
      </nav>

      <div className="ct-grid">
        <div className="ct-col">
          <Card icon={<Send size={15} />} title="Telegram account"
            sub={tg?.logged_in ? 'The server reads your channels as you - shown in Telegram → Settings → Devices.' : 'Log in once; the server then watches your channels even when your phone is off.'}
            actions={tg?.logged_in && <button className="btn btn-sm btn-secondary" onClick={() => window.confirm('Log out of Telegram on this server?') && copytrade.logout().then(() => refetch())}><LogOut size={13} /> Log out</button>}>
            {tg?.logged_in ? (
              <div className="ct-account">
                <span className="ct-avatar">{initials(tg.user)}</span>
                <div>
                  <div style={{ fontWeight: 600 }}>{tg.user}</div>
                  <div className="ct-hint">{tg.phone} · {tg.connected ? 'connected' : 'reconnecting…'}</div>
                </div>
              </div>
            ) : st && <TelegramLogin tg={tg} onDone={() => { refetch(); qc.invalidateQueries({ queryKey: qk('ct-dialogs') }); }} />}
          </Card>
          <Channels loggedIn={!!tg?.logged_in} onHistory={(c) => setHistory(history?.id === c.id ? null : c)} historyId={history?.id}
            onBacktest={backtestChannel} globalRules={st?.rules} />
        </div>
        <div className="ct-col">
          <ParseTester text={testText} setText={setTestText} channels={channels} />
          {history && <HistoryPanel channel={history} onClose={() => setHistory(null)} onTest={testMessage} />}
        </div>
      </div>

      <CopyBacktest channels={channels || []} sel={btSel} setSel={setBtSel} />
      <SignalLog channels={channels} />
      {st && <Rules rules={st.rules} defaults={st.defaults} onSave={(rules) => save({ rules })} />}
    </div>
  );
}
