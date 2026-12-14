// Notifications outside the page (the phone's notification shade, the desktop corner). Android Chrome only allows
// them through a service worker, so this registers /sw.js and uses it; desktop browsers fall back to new Notification().
// iPhone: only when the site is added to the Home Screen (Safari's rule).
let reg = null;

export function notifySupported() {
  return typeof window !== 'undefined' && 'Notification' in window;
}

export async function registerWorker() {
  if (reg || typeof navigator === 'undefined' || !('serviceWorker' in navigator)) return reg;
  try { reg = await navigator.serviceWorker.register('/sw.js'); } catch { reg = null; }
  return reg;
}

// Ask once, from a tap (browsers ignore requests that do not come from one).
export async function askPermission() {
  if (!notifySupported()) return 'unsupported';
  await registerWorker();
  try { return await Notification.requestPermission(); } catch { return Notification.permission; }
}

export async function showSystemNotification(title, body, { tag, url } = {}) {
  if (!notifySupported() || Notification.permission !== 'granted') return false;
  try {
    const r = reg || (await registerWorker()) || (navigator.serviceWorker && (await navigator.serviceWorker.getRegistration()));
    if (r && r.showNotification) {
      await r.showNotification(title, { body, tag, icon: '/icon-192.png', badge: '/icon-192.png', data: { url: url || '/manual-trading' } });
      return true;
    }
  } catch { /* fall through to the page API */ }
  try { new Notification(title, { body, tag, icon: '/icon-192.png' }); return true; } catch { return false; }
}
