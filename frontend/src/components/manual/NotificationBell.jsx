// The bell on Manual Trading: every message the engine sent (setups, zones, trades, rule stops, briefs), unread count,
// mark as read, and a button to turn on notifications on this device (phone or computer).
import { useEffect, useRef, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Bell, BellRing, Check, Loader2 } from 'lucide-react';
import { wickwall } from '../../services/api';
import { qk } from '../../services/servers';
import { askPermission, notifySupported } from '../../services/systemNotify';
import { AMBER, GREEN, RED, muted } from './common';
import useNarrow from './useNarrow';
import TradeTicket from './TradeTicket';

const COLOR = { error: RED, warning: AMBER, success: GREEN, info: 'var(--text-secondary, #8b949e)' };
const ago = (iso) => {
  const m = Math.round((Date.now() - new Date(iso).getTime()) / 60000);
  return m < 1 ? 'now' : m < 60 ? `${m} min` : m < 1440 ? `${Math.round(m / 60)} h` : new Date(iso).toLocaleDateString([], { day: '2-digit', month: 'short' });
};

export default function NotificationBell() {
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const [ticket, setTicket] = useState(null);
  const narrow = useNarrow();
  const [perm, setPerm] = useState(() => (notifySupported() ? Notification.permission : 'unsupported'));
  const box = useRef(null);
  const { data, isFetching } = useQuery({ queryKey: qk('ww-notes'), queryFn: () => wickwall.notifications(undefined, 40).then((r) => r.data), refetchInterval: 60000 });
  useEffect(() => {
    const f = () => qc.invalidateQueries({ queryKey: qk('ww-notes') });
    window.addEventListener('ww-feed', f);
    return () => window.removeEventListener('ww-feed', f);
  }, [qc]);
  useEffect(() => {
    if (!open) return undefined;
    const close = (e) => { if (box.current && !box.current.contains(e.target)) setOpen(false); };
    document.addEventListener('pointerdown', close);
    return () => document.removeEventListener('pointerdown', close);
  }, [open]);
  const unread = data?.unread || 0;
  const readAll = async () => { await wickwall.readNotifications(null); qc.invalidateQueries({ queryKey: qk('ww-notes') }); };
  const iphone = typeof navigator !== 'undefined' && /iPhone|iPad/.test(navigator.userAgent);
  return (
    <div ref={box} style={{ position: 'relative' }}>
      {ticket && <TradeTicket token={ticket} onClose={() => setTicket(null)} />}
      <button className="btn btn-sm btn-secondary" onClick={() => setOpen(!open)} aria-label="Notifications" style={{ position: 'relative' }}>
        {unread ? <BellRing size={15} /> : <Bell size={15} />}
        {!!unread && <span style={{ position: 'absolute', top: -6, right: -6, background: RED, color: '#fff', borderRadius: 9, fontSize: 10.5, minWidth: 17, height: 17,
                                    display: 'flex', alignItems: 'center', justifyContent: 'center', padding: '0 4px', fontWeight: 700 }}>{unread > 99 ? '99+' : unread}</span>}
      </button>
      {open && (
        <div style={{ ...(narrow ? { position: 'fixed', left: 8, right: 8, top: 64 } : { position: 'absolute', right: 0, top: 'calc(100% + 6px)', width: 'min(380px, 92vw)' }),
                      maxHeight: '70vh', overflowY: 'auto', zIndex: 60,
                      background: 'var(--bg-secondary, #111827)', border: '1px solid var(--border)', borderRadius: 10, boxShadow: '0 12px 30px rgba(0,0,0,0.45)', padding: 10 }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
            <b>Notifications {isFetching && <Loader2 size={12} className="spin" />}</b>
            {!!unread && <button className="btn btn-sm btn-secondary" onClick={readAll}><Check size={12} /> Mark all read</button>}
          </div>
          {perm !== 'granted' && perm !== 'unsupported' && (
            <div style={{ fontSize: 12.5, background: 'var(--bg-tertiary)', borderRadius: 8, padding: 8, marginBottom: 8 }}>
              Get setups, zone hits and rule stops as notifications on this device while the site is open.
              <button className="btn btn-sm btn-primary" style={{ marginTop: 6, width: '100%' }} onClick={async () => setPerm(await askPermission())}>
                Turn on notifications here</button>
              {perm === 'denied' && <div style={{ color: AMBER, marginTop: 4 }}>Blocked in this browser: allow notifications for this site in the browser's settings.</div>}
              {iphone && <div style={{ ...muted, marginTop: 4 }}>iPhone: add the site to your Home Screen first (Share → Add to Home Screen), then turn them on from there.</div>}
            </div>
          )}
          {!(data?.items || []).length && <p style={{ ...muted, fontSize: 13 }}>Nothing yet. Setups, zone hits, trades and rule stops appear here and on Telegram.</p>}
          {(data?.items || []).map((n) => (
            <div key={n.id} style={{ borderTop: '1px solid var(--border)', padding: '7px 2px', opacity: n.read ? 0.7 : 1 }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', gap: 8, fontSize: 13 }}>
                <b style={{ color: n.level === 'info' ? undefined : COLOR[n.level] }}>{!n.read && <span style={{ color: RED }}>● </span>}{n.title}</b>
                <span style={{ ...muted, fontSize: 11.5, whiteSpace: 'nowrap' }}>{n.time ? ago(n.time) : ''}</span>
              </div>
              {n.body && <div style={{ fontSize: 12.5, whiteSpace: 'pre-line', marginTop: 2, ...muted }}>{n.body}</div>}
              {n.data?.ticket && (
                <button className="btn btn-sm btn-primary" style={{ marginTop: 6 }} onClick={() => { setTicket(n.data.ticket); setOpen(false); }}>
                  Trade it {n.data.side ? `(${n.data.side})` : ''}</button>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
