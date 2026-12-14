// True on a phone-sized screen (and narrow windows): the Manual Trading page stacks its columns then.
import { useSyncExternalStore } from 'react';

const Q = '(max-width: 820px)';
function subscribe(f) {
  const m = window.matchMedia(Q);
  m.addEventListener('change', f);
  return () => m.removeEventListener('change', f);
}
export default function useNarrow() {
  return useSyncExternalStore(subscribe, () => window.matchMedia(Q).matches, () => false);
}
