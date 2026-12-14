// The Manual Trading page's settings: market, timeframe, open tab, chart toggles and zoom, lots, take-profits, the
// zones you drew but have not saved yet. Kept in this browser (so a reload opens exactly as you left it, at once)
// and on the server (so the phone and the PC agree): the newer copy wins.
import { useCallback, useSyncExternalStore } from 'react';

const KEY = 'ww-prefs-v1';

function read() {
  try {
    const x = JSON.parse(localStorage.getItem(KEY));
    if (x && typeof x === 'object' && x.values && typeof x.values === 'object') return { values: x.values, ts: +x.ts || 0 };
  } catch { /* no storage, or a broken entry: start fresh */ }
  return { values: {}, ts: 0 };
}

let state = read();
const subs = new Set();
let pusher = null;
let timer = null;

function save() {
  try { localStorage.setItem(KEY, JSON.stringify(state)); } catch { /* storage full or blocked: the server copy remains */ }
}
function notify() { subs.forEach((f) => f()); }

export function getPref(name) { return state.values[name]; }

export function setPref(name, value) {
  const cur = state.values[name];
  const next = typeof value === 'function' ? value(cur) : value;
  if (Object.is(cur, next)) return;
  const values = { ...state.values };
  if (next === undefined) delete values[name]; else values[name] = next;
  state = { values, ts: Date.now() };
  save();
  notify();
  clearTimeout(timer);
  timer = setTimeout(() => pusher?.(state), 1500);       // one save to the server after you stop changing things
}

// The page hands in the function that saves to the server.
export function setPrefsPusher(fn) { pusher = fn; }

// Settings saved from another device (or before this browser's storage was cleared): take them if they are newer.
export function adoptServerPrefs(ui) {
  if (!ui || typeof ui !== 'object' || !ui.values || !((+ui.ts || 0) > state.ts)) return false;
  state = { values: { ...ui.values }, ts: +ui.ts };
  save();
  notify();
  return true;
}

export function prefsSnapshot() { return state; }

function subscribe(f) { subs.add(f); return () => subs.delete(f); }

// [value, setValue] like useState, but kept. `def` is used while nothing is stored.
export function usePref(name, def) {
  const v = useSyncExternalStore(subscribe, () => state.values[name]);
  const set = useCallback((x) => setPref(name, typeof x === 'function' ? (cur) => x(cur === undefined ? def : cur) : x), [name, def]);
  return [v === undefined ? def : v, set];
}
