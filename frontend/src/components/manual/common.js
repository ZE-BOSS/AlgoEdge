// Shared look and formatting for the Manual Trading page and its parts.
export const muted = { color: 'var(--text-secondary, #8b949e)' };
export const input = { width: 'auto', padding: '6px 8px', background: 'var(--bg-tertiary)', border: '1px solid var(--border)', borderRadius: 6, color: 'var(--text-primary)', fontSize: 13 };
export const GREEN = '#22c55e';
export const RED = '#ef4444';
export const BLUE = '#3b82f6';
export const AMBER = '#f59e0b';
export const fmt = (v, d = 2) => (v == null || Number.isNaN(+v) ? '—' : (+v).toLocaleString('en-US', { minimumFractionDigits: d, maximumFractionDigits: d }));
export const money = (v) => (v == null ? '—' : `${v < 0 ? '−' : ''}$${Math.abs(v).toFixed(2)}`);
export const when = (iso) => (iso ? new Date(iso).toLocaleString('en-GB', { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' }) : '—');
export const errText = (e) => e?.response?.data?.detail || e?.message || 'failed';
export const signed = (v, d = 2) => (v == null ? '—' : `${v > 0 ? '+' : ''}${(+v).toFixed(d)}`);
export const dp = (sym, price) => {
  if (sym === 'XAUUSD') return 2;
  if (sym === 'US Tech 100') return 1;
  const p = Math.abs(+price || 0);
  return p >= 1000 ? 2 : p >= 50 ? 3 : p >= 5 ? 4 : 5;
};

export async function copyText(text) {
  try { await navigator.clipboard.writeText(text); return true; } catch {
    window.prompt('Copy this and paste it to Claude:', text);
    return false;
  }
}

// Exit modes for an order (backend/wickwall/tickets.py EXIT_MODES)
export const EXITS = [
  { key: 'smart', name: 'Smart', text: 'One target at the next zone, breakeven at +1R, closed at market when the opposite setup confirms.' },
  { key: 'zone', name: 'One TP', text: 'One target at the next zone, nothing else (tested best on gold).' },
  { key: 'plan', name: 'Plan', text: 'Your take-profits; the rest goes to breakeven once TP1 fills.' },
];
