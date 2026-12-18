// The Manual Trading engine's messages, on every page of the site: polls /api/wickwall/notifications every 15 s and
// shows each new one as a pop-up (and a phone / desktop notification for setups, zones and rule stops). The bell on
// the Manual Trading page lists them. Messages that arrived while the site was closed pop up once (the last 3).
import { useEffect } from 'react';
import { useNotificationStore } from '../../store';
import { wickwall } from '../../services/api';
import { activeServerId } from '../../services/servers';

const TYPE = { error: 'error', warning: 'warning', success: 'success', info: 'info' };
const LOUD = new Set(['signal', 'zone', 'rules']);

export default function useWickwallFeed() {
  const add = useNotificationStore((s) => s.addNotification);
  useEffect(() => {
    let stop = false;
    let timer = null;
    let last = null;
    const key = () => `ww-feed-last:${activeServerId() || 'default'}`;
    const show = (n) => add({
      type: TYPE[n.level] || 'info', title: n.title, message: n.body || '', tag: `ww-${n.id}`,
      url: n.data?.ticket ? `/manual-trading?ticket=${encodeURIComponent(n.data.ticket)}` : '/manual-trading',
      duration: n.level === 'error' || n.level === 'warning' ? 20000 : 10000, system: LOUD.has(n.kind),
    });
    const run = async () => {
      try {
        const first = last == null;
        const { data } = await wickwall.notifications(first ? undefined : last, 20);
        const items = data.items || [];
        if (first) {
          const seen = +(localStorage.getItem(key()) || 0);
          if (seen) items.filter((n) => n.id > seen && !n.read).slice(0, 3).reverse().forEach(show);
        } else {
          [...items].reverse().forEach(show);
        }
        const top = items.reduce((m, n) => Math.max(m, n.id), last || 0);
        last = top;
        try { localStorage.setItem(key(), String(top)); } catch { /* private mode */ }
        window.dispatchEvent(new CustomEvent('ww-feed', { detail: { unread: data.unread, fresh: !first && items.length > 0 } }));
      } catch { /* not signed in, server switching, or Manual Trading not on this server: try again later */ }
      if (!stop) timer = setTimeout(run, 15000);
    };
    run();
    return () => { stop = true; clearTimeout(timer); };
  }, [add]);
}
