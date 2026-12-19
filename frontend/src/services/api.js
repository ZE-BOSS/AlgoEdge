import axios from 'axios';
import { useLoadingStore } from '../store';
import {
  activeServerId, clearServerAuth, getServer, getServerRefresh, getServerToken,
  getServerUser, listServers, saveServers, storeServerAuth,
} from './servers';

const DEFAULT_URL = import.meta.env.VITE_DEFAULT_BACKEND_URL || 'http://localhost:8000';

// ONE instance, but the server is resolved PER REQUEST rather than stored on
// it. The alternative — mutating `baseURL` when you switch servers — breaks
// the moment two requests are in flight at once, which is the normal state of
// this app: the dashboard polls live while a backtest streams from demo, and
// whichever switch happened last decides where both of them go.
//
// Resolving at request time also gives a caller an escape hatch: pass
// `{ serverId }` on any call to aim it somewhere other than the active server.
// The Backtester uses that to run against demo without moving the whole UI.
const api = axios.create({
  timeout: 60000,
  headers: { 'Content-Type': 'application/json' },
});

// ── JWT Token Management ────────────────────────────────────────────────────

const TOKEN_KEY = 'algoedge_token';
const REFRESH_KEY = 'algoedge_refresh';
const USER_KEY = 'algoedge_user';

export const getToken = () => localStorage.getItem(TOKEN_KEY);
export const getRefreshToken = () => localStorage.getItem(REFRESH_KEY);
export const getStoredUser = () => {
  try { return JSON.parse(localStorage.getItem(USER_KEY)); } catch { return null; }
};

export const storeAuth = (accessToken, refreshToken, user) => {
  localStorage.setItem(TOKEN_KEY, accessToken);
  localStorage.setItem(REFRESH_KEY, refreshToken);
  localStorage.setItem(USER_KEY, JSON.stringify(user));
};

export const clearAuth = () => {
  localStorage.removeItem(TOKEN_KEY);
  localStorage.removeItem(REFRESH_KEY);
  localStorage.removeItem(USER_KEY);
};

// ── Request Interceptor: Attach JWT ─────────────────────────────────────────

// Background fetches that must not flash the global loading indicator — result
// pages and trade charts arrive in many small requests by design.
const isSilentUrl = (url) => url && (url.includes('/latest_result') || url.includes('/status') || url.includes('/logs')
  || url.includes('/chart') || (url.includes('/backtests/') && url.includes('/trades')));

api.interceptors.request.use((config) => {
  // Which backend, and whose token. A token is signed with that backend's own
  // secret, so sending live's token to demo is not merely useless — it is the
  // kind of cross-wiring that makes a demo breach a live one if the secrets
  // are ever shared to "fix" it. They are not shared; you sign in per server.
  const serverId = config.serverId || activeServerId();
  const server = getServer(serverId);
  if (server) {
    config.baseURL = `${server.baseUrl.replace(/\/$/, '')}/api`;
    config.serverId = serverId;
  } else {
    config.baseURL = `${DEFAULT_URL}/api`;
  }
  const token = getServerToken(serverId) || getToken();
  if (token) {
    config.headers.Authorization = `Bearer ${token}`;
  }
  
  if (!isSilentUrl(config.url)) {
    if (useLoadingStore) useLoadingStore.getState().startLoading();
  }
  
  return config;
});

// ── Response Interceptor: Auto-refresh on 401 ───────────────────────────────

let isRefreshing = false;
let failedQueue = [];

const processQueue = (error, token = null) => {
  failedQueue.forEach(({ resolve, reject }) => {
    if (error) reject(error);
    else resolve(token);
  });
  failedQueue = [];
};

// Standalone refresh call, reused by the 401 response interceptor below and
// by useAuthStore's `refreshToken` action (called from the WebSocket
// auth-failure handler in hooks/useBackendConnection.js). Stores the new
// tokens on success; clears auth and rethrows on failure so callers can
// decide how to react (e.g. force logout).
export const performTokenRefresh = async (serverId = null) => {
  // Refresh against the server that issued the token, not against whichever
  // one happens to be active now. Refreshing live's session because a demo
  // request 401'd would be both wrong and confusing.
  const id = serverId || activeServerId();
  const server = getServer(id);
  const refreshToken = getServerRefresh(id) || getRefreshToken();
  if (!refreshToken) {
    clearServerAuth(id);
    clearAuth();
    throw new Error('No refresh token available');
  }
  const base = `${(server?.baseUrl || DEFAULT_URL).replace(/\/$/, '')}/api`;
  try {
    const { data } = await axios.post(`${base}/auth/refresh`, {
      refresh_token: refreshToken,
    });
    storeServerAuth(id, data.access_token, data.refresh_token,
                    getServerUser(id) || getStoredUser());
    storeAuth(data.access_token, data.refresh_token, getStoredUser());
    return data.access_token;
  } catch (err) {
    clearServerAuth(id);
    clearAuth();
    throw err;
  }
};

api.interceptors.response.use(
  (res) => {
    if (!isSilentUrl(res.config?.url) && useLoadingStore) useLoadingStore.getState().stopLoading();
    return res;
  },
  async (err) => {
    if (!isSilentUrl(err.config?.url) && useLoadingStore) useLoadingStore.getState().stopLoading();
    const originalRequest = err.config;

    // If 401 and not already retrying
    if (err.response?.status === 401 && !originalRequest._retry) {
      const failedOn = originalRequest?.serverId || activeServerId();
      const refreshToken = getServerRefresh(failedOn) || getRefreshToken();

      if (!refreshToken) {
        clearAuth();
        window.location.href = '/login';
        return Promise.reject(err);
      }

      if (isRefreshing) {
        return new Promise((resolve, reject) => {
          failedQueue.push({ resolve, reject });
        }).then((token) => {
          originalRequest.headers['Authorization'] = `Bearer ${token}`;
          return api(originalRequest);
        }).catch(err => Promise.reject(err));
      }

      originalRequest._retry = true;
      isRefreshing = true;

      try {
        const accessToken = await performTokenRefresh(failedOn);
        processQueue(null, accessToken);
        originalRequest.headers['Authorization'] = `Bearer ${accessToken}`;
        return api(originalRequest);
      } catch (refreshErr) {
        processQueue(refreshErr, null);
        clearAuth();
        window.location.href = '/login';
        return Promise.reject(refreshErr);
      } finally {
        isRefreshing = false;
      }
    }

    console.error('API Error:', err.message);
    return Promise.reject(err);
  }
);

// ── Backend URL ─────────────────────────────────────────────────────────────

export const setBackendUrl = (url) => {
  // Kept for the Connection screen and for anyone running a single server.
  // It now edits the ACTIVE registry entry rather than a global baseURL —
  // there is no global baseURL any more, because a request resolves its own.
  localStorage.setItem('backend_url', url);
  const id = activeServerId();
  saveServers(listServers().map((s) => (s.id === id ? { ...s, baseUrl: url } : s)));
};

export const getBackendUrl = () => localStorage.getItem('backend_url') || DEFAULT_URL;

// ── Auth ────────────────────────────────────────────────────────────────────

export const register = (data) => api.post('/auth/register', data);
export const login = (data) => api.post('/auth/login', data);
export const refreshTokenApi = (data) => api.post('/auth/refresh', data);
export const getMe = () => api.get('/auth/me');

// ── Dashboard ───────────────────────────────────────────────────────────────

export const getDashboardData = () => api.get('/dashboard');

// ── Health ──────────────────────────────────────────────────────────────────

export const checkHealth = () => api.get('/health');

// ── Trades (JWT-authed, no user_id) ─────────────────────────────────────────

export const getTrades = (params) => api.get('/trades', { params });
export const getTradesSummary = (params) => api.get('/trades/summary', { params });
export const getPositions = () => api.get('/positions');
export const forceCloseAll = () => api.get('/force-close-all');

// ── Stats ───────────────────────────────────────────────────────────────────

export const getStats = () => api.get('/stats');

// ── Config ──────────────────────────────────────────────────────────────────

export const getConfig = () => api.get('/config');
export const updateConfig = (config) => api.put('/config', config);
// The same, on a named server (Settings -> copy slots to live). The request
// carries that server's own token; see the interceptor above.
export const getConfigOn = (serverId) => api.get('/config', { serverId });
export const getMarketDataStatus = () => api.get('/marketdata/status');
export const updateConfigOn = (serverId, config) => api.put('/config', config, { serverId });

// ── Charts ──────────────────────────────────────────────────────────────────

export const getChartData = (symbol, timeframe, count = 500) =>
  api.get(`/charts/${symbol}/${timeframe}`, { params: { count } });

// ── Signals ─────────────────────────────────────────────────────────────────

export const getSignals = (params) => api.get('/signals', { params });

// -- learning data: what happened after, and what the gates cost -----------
// Long timeouts on the measuring calls: each fetches bars from the terminal
// per trade or signal, and the first read of a symbol can take tens of seconds.
export const getAftermath = (params) => api.get('/trades/aftermath', { params });
export const runAftermath = (params) => api.post('/trades/aftermath/run', null, { params, timeout: 600000 });
export const exportJournal = (params) => api.get('/trades/journal-export', { params, timeout: 300000 });
export const exportSignals = (params) => api.get('/signals/export', { params, timeout: 300000 });
export const runSignalOutcomes = (params) => api.post('/signals/outcomes/run', null, { params, timeout: 600000 });
export const getGateCost = (params) => api.get('/signals/gate-cost', { params });
export const getSignalDetail = (id) => api.get(`/signals/${id}`);

// ── Backtest ────────────────────────────────────────────────────────────────

// `serverId` aims this one request at a named server without moving the
// rest of the UI — the request interceptor resolves it per call. This is
// how a long run goes to demo while you keep watching live.
export const runBacktest = (data, serverId = null) =>
  api.post('/backtest', data, { timeout: 300000, ...(serverId ? { serverId } : {}) });
export const runPortfolioBacktest = (data) => api.post('/portfolio_backtest', data, { timeout: 300000 });
// `serverId` as for runBacktest: Compare polls the server the run went to.
export const getBacktestStatus = (serverId = null) =>
  api.get('/backtest_status', serverId ? { serverId } : {});
export const getLatestBacktestResult = () => api.get('/latest_result');
// Paged delivery of a finished run — see utils/progressiveResult.js.
export const getLatestResultSummary = (serverId = null) =>
  api.get('/latest_result/summary', serverId ? { serverId } : {});
export const getLatestResultTrades = (offset, limit) => api.get('/latest_result/trades', { params: { offset, limit }, timeout: 30000 });
// `tf` asks for one timeframe, trimmed around the trade; omitted = legacy all-timeframes shape.
export const getUnsavedTradeChart = (groupId, tf) => api.get(`/backtest_result/trade/${groupId}/chart`, { params: tf ? { tf } : {} });
export const getSavedTradeChart = (backtestId, groupId, tf) => api.get(`/backtests/${backtestId}/trade/${groupId}/chart`, { params: tf ? { tf } : {} });
export const getBacktestSummary = (id) => api.get(`/backtests/${id}`, { params: { include_trades: false } });
export const getBacktestTrades = (id, offset, limit) => api.get(`/backtests/${id}/trades`, { params: { offset, limit }, timeout: 30000 });
export const stopBacktest = () => api.post('/stop');
export const saveBacktest = (id, data) => api.post(`/backtests/${id}/save`, data);
export const getBacktests = () => api.get('/backtests');
export const getBulkBacktests = (ids) => api.post('/backtests/bulk', { ids });
export const getBacktest = (id) => api.get(`/backtests/${id}`);
export const deleteBacktest = (id) => api.delete(`/backtests/${id}`);

// ── LLM ─────────────────────────────────────────────────────────────────────

export const analyzeTrade = (data) => api.post('/llm/analyze-trade', data);
export const askQuestion = (data) => api.post('/llm/custom', data);

// ── Admin ───────────────────────────────────────────────────────────────────

export const getUsers = () => api.get('/admin/users');

// ── Push ────────────────────────────────────────────────────────────────────

export const subscribePush = (data) => api.post('/push/subscribe', data);

// ── Bot Control ─────────────────────────────────────────────────────────────

export const startBot = (data) => api.post('/bot/start', data || {});
export const stopBot = () => api.post('/bot/stop');
export const syncHistoricalTrades = () => api.post('/bot/sync_history');

// ── MT5 Diagnostics ─────────────────────────────────────────────────────────

export const testMt5Entry = (data) => api.post('/mt5_test/entry', data);
export const testMt5Close = (data) => api.post('/mt5_test/close', data);
export const testMt5Breakeven = (data) => api.post('/mt5_test/breakeven', data);
export const testMt5Trail = (data) => api.post('/mt5_test/trail', data);
export const getBotStatus = () => api.get('/bot/status');
export const getBotLogs = (limit = 50) => api.get('/bot/logs', { params: { limit } });
export const getSymbolCosts = (symbol) => api.get(`/mt5_test/symbol-costs/${symbol}`);

// ── Broker Configuration ────────────────────────────────────────────────────

export const saveBrokerStandard = (data) => api.post('/broker/standard', data);
export const getBrokerStatus = () => api.get('/broker/status');

// ── Live account, Telegram diagnostics, and account-state reset ──────────────
// getBrokerStatus only ever returned the masked login + server name, so nothing
// in the UI could show the balance the risk percentage is actually applied to.
export const getLiveAccount = () => api.get('/account/live');
export const getAccountState = () => api.get('/account/state');
export const resetAccountState = (data) => api.post('/account/reset', data);
export const getTelegramStatus = () => api.get('/telegram/status');
export const sendTelegramTest = (message) => api.post('/telegram/test', { message: message || null });
export const testBrokerConnection = (data) => api.post('/broker/test', data);
export const removeBrokerStandard = () => api.delete('/broker/standard');
// Canonical instrument -> this broker's symbol (task 14.9). `refresh` re-runs
// discovery against the terminal instead of reading the cached map.
export const getInstrumentResolution = (refresh = false) =>
  api.get('/broker/instruments', { params: { refresh } });

// ── Analysis (Claude-powered) ───────────────────────────────────────────────

export const getAnalysisProviders = () => api.get('/analysis/providers');
// The model catalogue: id, label, context window, real output ceiling, price.
// Drives the model picker so the choice is made with the tradeoff visible.
export const getAnalysisModels = () => api.get('/analysis/models');
// Analysis can take minutes at a 128K ceiling with adaptive thinking on, so it
// gets its own timeout rather than the client default.
export const runAnalysis = (data) => api.post('/analysis/run', data, { timeout: 600000 });
export const getAnalysisHistory = (params) => api.get('/analysis/history', { params });
export const deleteAnalysis = (id) => api.delete(`/analysis/${id}`);

// ── Logs ────────────────────────────────────────────────────────────────────

export const getLogs = (params) => api.get('/logs', { params });
export const getLogSessions = () => api.get('/logs/sessions');
export const getLogFiles = () => api.get('/logs/files');
// On-disk history is the same endpoint with source=file — there is no separate
// /logs/file route (this previously pointed at one that does not exist).
export const getLogFile = (params) => api.get('/logs', { params: { ...params, source: 'file' } });
export const getLogStats = () => api.get('/logs/stats');

// ── Backtest replay ─────────────────────────────────────────────────────────

export const getReplaySeries = () => api.get('/backtest_result/replay');
export const getSavedReplaySeries = (backtestId) => api.get(`/backtests/${backtestId}/replay`);

// ── Schema introspection (drives the schema-driven parameter forms) ─────────

export const getParameterSchema = () => api.get('/config/parameter_schema');

// ── Fundamentals (provider-backed: free now, paid later, no code change) ────

export const getFundProviders = () => api.get('/fundamentals/providers');
export const selectFundProvider = (data) => api.post('/fundamentals/providers/select', data);
export const getOrderBook = (params) => api.get('/fundamentals/orderbook', { params });
export const getCorrelation = (params) => api.get('/fundamentals/correlation', { params });
export const getOptionsChain = (params) => api.get('/fundamentals/options', { params });
export const getGex = (params) => api.get('/fundamentals/gex', { params });
export const getEconCalendar = (params) => api.get('/fundamentals/calendar', { params });
export const getFundHealth = () => api.get('/fundamentals/health');

// ── Strategy Factory [Phase 14 Stream 3] ──────────────────────────────────

/** List all registered + generated strategies with status metadata. */

// [L1] Per-strategy exit/session defaults, derived from the Phase 3 measurements.
// Trailing and session gating are NOT account-level settings: the trailing sweep
// improved 10 of 15 cells and made 5 worse, and session-gate contribution ranged
// from -0.170 to +0.126 by strategy. The Backtester reads this so the panel shows
// the measured-best values for whichever strategy is selected.
export const getStrategyDefaults = () => api.get('/strategy-factory/strategy-defaults');
/** Scaffold a new strategy from a spec object. */
/** Activate a generated strategy: commit to dev branch, open GitHub PR. */
/** Delete a generated (non-live) strategy scaffold. */

// ── Investors (admin) — investor platform Phase 2 ───────────────────────────
// Money and units arrive as STRINGS and are sent back as strings: a JSON number
// is a float in the browser, and a float is how a statement ends up a cent out.

// What the ACCOUNT did, as opposed to what the bot did: deposits, withdrawals,
// commission, swap, and whether the journal adds up to the broker's balance.
// Separate from `inv` because this side may read MT5 and the investor side
// must never — see backend/investor/__init__.py.
export const cash = {
  accounts: () => api.get('/cash/accounts'),
  updateAccount: (login, data) => api.patch(`/cash/accounts/${login}`, data),
  sync: (login) => api.post('/cash/sync', null, { params: login ? { login } : {} }),
  summary: (login) => api.get('/cash/summary', { params: { login } }),
  ledger: (login, params) => api.get('/cash/ledger', { params: { login, ...params } }),
  periods: (login, grain) => api.get('/cash/periods', { params: { login, grain } }),
  reconciliation: (login, balance) => api.get('/cash/reconciliation',
    { params: { login, ...(balance ? { balance } : {}) } }),
  review: (login) => api.get('/cash/review', { params: login ? { login } : {} }),
  reclassify: (id, data) => api.post(`/cash/review/${id}`, data),
  curves: (login) => api.get('/cash/curves', { params: login ? { login } : {} }),
};

const INV = '/admin/investors';
export const inv = {
  overview: () => api.get(`${INV}/overview`),
  list: (params) => api.get(INV, { params }),
  create: (data) => api.post(INV, data),
  get: (id) => api.get(`${INV}/${id}`),
  update: (id, data) => api.patch(`${INV}/${id}`, data),
  recordDeposit: (id, data) => api.post(`${INV}/${id}/deposits`, data),
  setTerms: (id, data) => api.put(`${INV}/${id}/terms`, data),
  correct: (id, data) => api.post(`${INV}/${id}/corrections`, data),
  closureQuote: (id) => api.get(`${INV}/${id}/closure`),
  loginLink: (id, purpose, send = false) => api.post(`${INV}/${id}/login-link`, { purpose, send }),
  // the referral tree
  referrals: (id) => api.get(`${INV}/${id}/referrals`),
  setReferrer: (id, data) => api.post(`${INV}/${id}/referrer`, data),
  referralEarnings: (params) => api.get(`${INV}/referral-earnings`, { params }),
  settleEarning: (id, payment_reference) =>
    api.post(`${INV}/referral-earnings/${id}/settle`, { payment_reference }),
  statementUrl: (id, year, month) => `${INV}/statements/${id}/${year}-${month}.pdf`,
  statementPdf: (id, year, month) => api.get(`${INV}/statements/${id}/${year}-${month}.pdf`, { responseType: 'blob' }),
  sendStatements: (data) => api.post(`${INV}/statements/send`, data),
  emails: (params) => api.get(`${INV}/audit/emails`, { params }),
  requestClosure: (id, data) => api.post(`${INV}/${id}/closure/request`, data || {}),
  cancelClosure: (id) => api.post(`${INV}/${id}/closure/cancel`),
  approveClosure: (id, data) => api.post(`${INV}/${id}/closure/approve`, data),
  depositQueue: (state) => api.get(`${INV}/queues/deposits`, { params: state ? { state } : {} }),
  confirmDeposit: (id, data) => api.post(`${INV}/deposits/${id}/confirm`, data),
  rejectDeposit: (id, data) => api.post(`${INV}/deposits/${id}/reject`, data),
  withdrawalQueue: (state) => api.get(`${INV}/queues/withdrawals`, { params: state ? { state } : {} }),
  approveWithdrawal: (id, data) => api.post(`${INV}/withdrawals/${id}/approve`, data || {}),
  payWithdrawal: (id, data) => api.post(`${INV}/withdrawals/${id}/pay`, data),
  declineWithdrawal: (id, data) => api.post(`${INV}/withdrawals/${id}/decline`, data),
  closureQueue: () => api.get(`${INV}/queues/closures`),
  navHistory: () => api.get(`${INV}/nav/history`),
  snapshot: (data) => api.post(`${INV}/nav/snapshot`, data),
  settings: () => api.get(`${INV}/settings/current`),
  changeSettings: (data) => api.post(`${INV}/settings`, data),
  // The legal identity every outward surface renders from: email footers, the
  // privacy policy, the terms. Versioned, so a save writes a new row.
  company: () => api.get(`${INV}/company`),
  saveCompany: (data) => api.post(`${INV}/company`, data),
  disclosures: (state) => api.get(`${INV}/disclosures`, { params: { state } }),
  publishTrade: (tradeId, data) => api.post(`${INV}/disclosures/${tradeId}/publish`, data || {}),
  hideTrade: (tradeId, data) => api.post(`${INV}/disclosures/${tradeId}/hide`, data || {}),
  disclosurePreview: () => api.get(`${INV}/disclosures/preview`),
  disclosureSplit: (id) => api.get(`${INV}/disclosures/${id}/split`),
  reconciliation: (poolEquity) => api.get(`${INV}/reconciliation`,
    { params: poolEquity ? { pool_equity: poolEquity } : {} }),
  auditLog: (params) => api.get(`${INV}/audit/log`, { params }),
  adjustments: (params) => api.get(`${INV}/audit/adjustments`, { params }),
  feePreview: (year, month) => api.get(`${INV}/fees/preview`, { params: { year, month } }),
  closeFees: (data) => api.post(`${INV}/fees/close`, data),
  feesPaid: (data) => api.post(`${INV}/fees/paid`, data),
  feePeriods: () => api.get(`${INV}/fees/periods`),
  applications: (status) => api.get(`${INV}/applications/list`, { params: status ? { status } : {} }),
  applicationStatus: (id, status) => api.post(`${INV}/applications/${id}/status`, { status }),
  acceptApplication: (id) => api.post(`${INV}/applications/${id}/accept`),
  releases: () => api.get(`${INV}/releases/list`),
  // an APK can be tens of MB: no JSON content type, a long timeout, progress reported
  uploadRelease: (form, onProgress) => api.post(`${INV}/releases`, form, {
    headers: { 'Content-Type': 'multipart/form-data' }, timeout: 15 * 60 * 1000,
    onUploadProgress: (e) => onProgress?.(e.total ? Math.round((e.loaded / e.total) * 100) : null),
  }),
  setCurrentRelease: (id) => api.post(`${INV}/releases/${id}/current`),
};

export default api;

// ── RL agents (W4) ─────────────────────────────────────────────────────────
//
// Admin-only on the server, enforced by `require_admin` on the router — these
// bindings are a convenience, not the access control.
//
// `approveCharter` is the one that matters: it is the only way an agent ever
// reaches a live slot, and the server refuses it unless a validation report
// exists, so the button cannot sign off an intention.

// ── Kronos (forecast model) ────────────────────────────────────────────────
//
// Every model run is a job in its own low-priority server process; these
// calls only start, poll and cancel jobs and read results.

// ── Copy trading (Telegram signal channels) ────────────────────────────────
const CT = '/copytrade';
const GR = '/groups';
export const groupsApi = {
  status: () => api.get(`${GR}/status`),
  saveSettings: (patch) => api.put(`${GR}/settings`, { patch }),
  patchGroup: (id, data) => api.patch(`${GR}/groups/${id}`, data),
  createGroup: (data) => api.post(`${GR}/create`, data),
  sources: () => api.get(`${GR}/sources`),
  addRoute: (data) => api.post(`${GR}/routes`, data),
  patchRoute: (id, data) => api.patch(`${GR}/routes/${id}`, data),
  deleteRoute: (id) => api.delete(`${GR}/routes/${id}`),
  feed: () => api.get(`${GR}/feed`),
  drafts: () => api.get(`${GR}/drafts`),
  decideDraft: (id, act) => api.post(`${GR}/drafts/${id}/${act}`),
  post: (data) => api.post(`${GR}/post`, data),
  members: () => api.get(`${GR}/members`),
  patchMember: (id, data) => api.patch(`${GR}/members/${id}`, data),
  decideMember: (id, act) => api.post(`${GR}/members/${id}/${act}`),
  clients: () => api.get(`${GR}/clients`),
  patchClient: (id, data) => api.patch(`${GR}/clients/${id}`, data),
  closeRequest: (id, status) => api.post(`${GR}/backtest-requests/${id}/${status}`),
  orderflow: () => api.get('/orderflow/levels'),
};

export const copytrade = {
  status: () => api.get(`${CT}/status`),
  saveSettings: (data) => api.put(`${CT}/settings`, data),
  loginStart: (data) => api.post(`${CT}/login/start`, data),
  loginCode: (data) => api.post(`${CT}/login/code`, data),
  logout: () => api.post(`${CT}/logout`),
  dialogs: () => api.get(`${CT}/dialogs`),
  channels: () => api.get(`${CT}/channels`),
  addChannel: (data) => api.post(`${CT}/channels`, data),
  patchChannel: (id, data) => api.patch(`${CT}/channels/${id}`, data),
  deleteChannel: (id) => api.delete(`${CT}/channels/${id}`),
  history: (id, limit = 100) => api.get(`${CT}/channels/${id}/history`, { params: { limit } }),
  parse: (text, channel_id) => api.post(`${CT}/parse`, { text, channel_id }),
  signals: (params) => api.get(`${CT}/signals`, { params }),
  orders: (sid) => api.get(`${CT}/signals/${sid}/orders`),
  backtestRange: (ids) => api.get(`${CT}/backtest/range`, { params: { channel_ids: ids.join(',') }, timeout: 180000 }),
  backtestStart: (data) => api.post(`${CT}/backtest`, data),
  backtestPoll: (jobId) => api.get(`${CT}/backtest/${jobId}`, { timeout: 60000 }),
  dailyReport: (send) => api.post(`${CT}/daily-report`, null, { params: { send }, timeout: 120000 }),
};

// ── Portfolio Report (strategies + copy channels on one balance) ───────────
const PFR = '/portfolio-report';
export const portfolioReport = {
  run: (data) => api.post(`${PFR}/run`, data),
  job: (id) => api.get(`${PFR}/jobs/${id}`),
  list: () => api.get(PFR),
  get: (id) => api.get(`${PFR}/${id}`, { timeout: 120000 }),
  pdf: (id, trades = true) => api.get(`${PFR}/${id}/pdf`, { params: { trades }, responseType: 'blob', timeout: 300000 }),
  csv: (id) => api.get(`${PFR}/${id}/trades.csv`, { responseType: 'blob', timeout: 120000 }),
  remove: (id) => api.delete(`${PFR}/${id}`),
  reprice: (id, data, save = false) => api.post(`${PFR}/${id}/reprice`, data, { params: { save }, timeout: 120000 }),
};

// ── News trading (its own MT5 account; grid around high-impact USD releases) ─
const NEWS = '/news';
export const news = {
  status: () => api.get(`${NEWS}/status`),
  login: (data) => api.post(`${NEWS}/account/login`, data, { timeout: 60000 }),
  settings: () => api.get(`${NEWS}/settings`),
  save: (data) => api.put(`${NEWS}/settings`, data),
  calendar: () => api.get(`${NEWS}/calendar`),
  addEvent: (data) => api.post(`${NEWS}/events`, data),
  removeEvent: (id) => api.delete(`${NEWS}/events/${id}`),
  journal: (limit = 100) => api.get(`${NEWS}/journal`, { params: { limit } }),
  run: (id) => api.get(`${NEWS}/journal/${id}`),
  stop: () => api.post(`${NEWS}/stop`),
  positions: (scope = 'account') => api.get(`${NEWS}/positions`, { params: { scope } }),
  close: (data) => api.post(`${NEWS}/close`, data, { timeout: 60000 }),
  test: () => api.post(`${NEWS}/test`),
  backtest: (data) => api.post(`${NEWS}/backtest`, data),
  backtestJob: (id) => api.get(`${NEWS}/backtest/jobs/${id}`),
  backtests: () => api.get(`${NEWS}/backtests`),
  backtestGet: (id) => api.get(`${NEWS}/backtests/${id}`, { timeout: 120000 }),
  backtestRemove: (id) => api.delete(`${NEWS}/backtests/${id}`),
};

// Scalping Bot: always-on grid on the news account (backend/api/routes/scalper.py)
const SCALP = '/scalper';
export const scalper = {
  status: () => api.get(`${SCALP}/status`),
  settings: () => api.get(`${SCALP}/settings`),
  save: (data) => api.put(`${SCALP}/settings`, data),
  resume: () => api.post(`${SCALP}/resume`),
  close: (data) => api.post(`${SCALP}/close`, data, { timeout: 60000 }),
  backtest: (data) => api.post(`${SCALP}/backtest`, data),
  backtestJob: (id) => api.get(`${SCALP}/backtest/jobs/${id}`),
  backtests: () => api.get(`${SCALP}/backtests`),
  backtestGet: (id) => api.get(`${SCALP}/backtests/${id}`, { timeout: 120000 }),
  backtestRemove: (id) => api.delete(`${SCALP}/backtests/${id}`),
  trades: (mode, limit = 200) => api.get(`${SCALP}/trades`, { params: { mode, limit } }),
};

// Manual Trading (WICKWALL v2): zones, order panel, zone review and discussion, journal (backend/api/routes/wickwall.py)
const WW = '/wickwall';
export const wickwall = {
  strategies: () => api.get(`${WW}/strategies`),
  status: () => api.get(`${WW}/status`),
  saveSettings: (data) => api.put(`${WW}/settings`, data),
  chart: (symbol, tf = 'M15', count = 400, layers = '', strategy = 'wickwall') => api.get(`${WW}/chart`, { params: { symbol, tf, count, layers, strategy } }),
  playbook: (symbol) => api.get(`${WW}/playbook`, { params: { symbol } }),
  playbookOrder: (data) => api.post(`${WW}/playbook/order`, data, { timeout: 60000 }),
  symbols: (q = '') => api.get(`${WW}/symbols`, { params: { q } }),
  orderflow: (symbol, tf = 'M15', count = 300) => api.get(`${WW}/orderflow`, { params: { symbol, tf, count } }),
  zones: (symbol) => api.get(`${WW}/zones`, { params: { symbol } }),
  addZone: (data) => api.post(`${WW}/zones`, data),
  editZone: (id, data) => api.put(`${WW}/zones/${id}`, data),
  deleteZone: (id) => api.delete(`${WW}/zones/${id}`),
  reviewZone: (data) => api.post(`${WW}/zones/review`, data),
  checkZone: (symbol, top, bottom, side = 'BOTH') => api.get(`${WW}/zones/check`, { params: { symbol, top, bottom, side } }),
  thread: (key) => api.get(`${WW}/zones/thread`, { params: { key } }),
  comment: (data) => api.post(`${WW}/zones/thread`, data, { timeout: 120000 }),
  signals: (symbol, limit = 30) => api.get(`${WW}/signals`, { params: { symbol, limit } }),
  preview: (data) => api.post(`${WW}/preview`, data),
  order: (data) => api.post(`${WW}/order`, data, { timeout: 60000 }),
  close: (data) => api.post(`${WW}/close`, data, { timeout: 60000 }),
  modify: (data) => api.post(`${WW}/modify`, data),
  positions: () => api.get(`${WW}/positions`),
  journal: (symbol, limit = 200) => api.get(`${WW}/journal`, { params: { symbol, limit } }),
  editJournal: (id, data) => api.put(`${WW}/journal/${id}`, data),
  brief: (fresh = false) => api.get(`${WW}/brief`, { params: { fresh } }),
  debriefDays: () => api.get(`${WW}/debrief/days`),
  discipline: () => api.get(`${WW}/discipline`),
  saveDiscipline: (rules) => api.put(`${WW}/discipline`, { rules }),
  notifications: (after, limit = 50) => api.get(`${WW}/notifications`, { params: { after, limit } }),
  readNotifications: (ids) => api.post(`${WW}/notifications/read`, { ids }),
  ticket: (token) => api.get(`${WW}/tickets/${encodeURIComponent(token)}`),
  fireTicket: (token, data) => api.post(`${WW}/tickets/${encodeURIComponent(token)}/fire`, data, { timeout: 60000 }),
  skipTicket: (token) => api.post(`${WW}/tickets/${encodeURIComponent(token)}/skip`),
  debrief: (day) => api.get(`${WW}/debrief`, { params: { day } }),
  writeDebrief: (day) => api.post(`${WW}/debrief/write`, { day }, { timeout: 300000 }),
  debriefNotes: (day, notes) => api.put(`${WW}/debrief/notes`, { day, notes }),
  debriefThread: (day, body) => api.post(`${WW}/debrief/thread`, { day, body }, { timeout: 180000 }),
};
