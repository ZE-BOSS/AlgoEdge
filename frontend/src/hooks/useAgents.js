/**
 * frontend/src/hooks/useAgents.js
 *
 * RL agents were removed from AlgoEdge (Dec 2026): no agent page, no /api/rl
 * routes. These hooks keep their old shape so the Backtester, the slot editor
 * and Settings need no special cases: there are simply never any agents, so
 * every agent-only control renders nothing.
 */

import { STRATEGY_OPTIONS } from '../components/slotSpec';

export const AGENT_GROUP = 'rl';

/** Every strategy that can be run: the rule-based list. */
export function useStrategyOptions() {
  return STRATEGY_OPTIONS;
}

/** `RL::name@3` was an agent's strategy id; none remain. */
export const isAgentStrategy = (id) => String(id || '').startsWith('RL::');

const NONE = { data: [] };
/** No agents. */
export function useApprovedAgents() {
  return NONE;
}

/** No agent, so no training-window overlap to report. */
export function useOverlap() {
  return null;
}

/** No agents to look up. */
export function useAgentIdLookup() {
  return () => null;
}
