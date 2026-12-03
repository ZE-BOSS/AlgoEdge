import { lazy, Suspense } from 'react';
import { BrowserRouter, Routes, Route, NavLink, Navigate, useLocation } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import {
  Activity,
  BarChart3,
  BookOpen,
  Bot,
  Copy,
  Telescope,
  ChevronLeft,
  ChevronRight,
  FlaskConical,
  LayoutDashboard,
  Loader2,
  LogOut,
  Megaphone,
  Menu,
  Settings,
  Sparkles,
  Terminal,
  Users,
  Wifi,
  WifiOff,
  X,
  Zap,
  PieChart,
} from 'lucide-react';
import { useState, useEffect } from 'react';
import { useBackendConnection, useWebSocket } from './hooks/useBackendConnection';
import ServerSwitcher from './components/ServerSwitcher';
import { useServerColour } from './hooks/useServerColour';
import { useConnectionStore, useAuthStore, useLoadingStore } from './store';
// after ./store: services/api and store import each other, and loading api first breaks that cycle
import { getMe } from './services/api';
import { ErrorBoundary } from './components/ErrorBoundary';
import { Mark } from './components/Brand';
import { NotificationContainer } from './components/NotificationToast';
import Login from './pages/Login';
import './index.css';

// Code-split heavy pages (PERF-4 fix)
import UpdateBanner from './components/UpdateBanner';
const Dashboard = lazy(() => import('./pages/Dashboard'));
const Journal = lazy(() => import('./pages/Journal'));
const Backtester = lazy(() => import('./pages/Backtester'));
const PortfolioReport = lazy(() => import('./pages/PortfolioReport'));
const Analytics = lazy(() => import('./pages/Analytics'));
const Signals = lazy(() => import('./pages/Signals'));
const Analysis = lazy(() => import('./pages/Analysis'));
const StrategyLab = lazy(() => import('./pages/StrategyLab'));
const Fundamentals = lazy(() => import('./pages/Fundamentals'));
const Logs = lazy(() => import('./pages/Logs'));
const SettingsPage = lazy(() => import('./pages/Settings/index'));
const Investors = lazy(() => import('./pages/Investors/index'));
const Agents = lazy(() => import('./pages/Agents'));
const Kronos = lazy(() => import('./pages/Kronos'));
const CopyTrading = lazy(() => import('./pages/CopyTrading'));
const Groups = lazy(() => import('./pages/Groups'));

const queryClient = new QueryClient({
  defaultOptions: { queries: { staleTime: 30000, retry: 1 } },
});

function PageLoader() {
  return (
    <div className="page-loader">
      <Loader2 className="spin" size={32} />
      <span>Loading...</span>
    </div>
  );
}

function AuthGuard({ children }) {
  const isAuthenticated = useAuthStore((s) => s.isAuthenticated);
  const location = useLocation();

  if (!isAuthenticated) {
    return <Navigate to="/login" state={{ from: location }} replace />;
  }
  return children;
}

function Sidebar({ isCollapsed, setIsCollapsed, isNavOpen, closeNav }) {
  const { status } = useConnectionStore();
  const user = useAuthStore((s) => s.user);
  const setUser = useAuthStore((s) => s.setUser);
  const logout = useAuthStore((s) => s.logout);

  useEffect(() => {
    getMe().then(({ data }) => setUser({ ...user, ...data })).catch(() => {});
    // once per page load
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const links = [
    { to: '/', icon: LayoutDashboard, label: 'Dashboard' },
    { to: '/journal', icon: BookOpen, label: 'Journal' },
    { to: '/backtester', icon: FlaskConical, label: 'Backtester' },
    { to: '/portfolio-report', icon: PieChart, label: 'Portfolio Report' },
    { to: '/analytics', icon: BarChart3, label: 'Analytics' },
    { to: '/signals', icon: Zap, label: 'Signals' },
    { to: '/copy-trading', icon: Copy, label: 'Copy Trading' },
    ...(user?.is_admin === false ? [] : [{ to: '/groups', icon: Megaphone, label: 'Signal Groups' }]),
    { to: '/strategy-lab', icon: FlaskConical, label: 'Strategy Lab' },
    // Admin-only on the server (`require_admin` on the whole /api/rl router);
    // hidden here for operators who are not admins, the same way Investors is.
    ...(user?.is_admin === false ? [] : [{ to: '/agents', icon: Bot, label: 'Agents' }]),
    ...(user?.is_admin === false ? [] : [{ to: '/kronos', icon: Telescope, label: 'Kronos' }]),
    { to: '/fundamentals', icon: Activity, label: 'Fundamentals' },
    { to: '/analysis', icon: Sparkles, label: 'Analysis' },
    // admin-only on the server; hidden here for operators who are not admins.
    // The flag is refreshed from /auth/me on every page load.
    ...(user?.is_admin === false ? [] : [{ to: '/investors', icon: Users, label: 'Investors' }]),
    { to: '/logs', icon: Terminal, label: 'Logs' },
    { to: '/settings', icon: Settings, label: 'Settings' },
  ];

  return (
    <aside className={`sidebar ${isCollapsed ? 'collapsed' : ''} ${isNavOpen ? 'open' : ''}`}>
      <button className="sidebar-toggle" onClick={() => setIsCollapsed(!isCollapsed)}>
        {isCollapsed ? <ChevronRight size={16} /> : <ChevronLeft size={16} />}
      </button>
      <div className="sidebar-brand">
        <Mark size={26} />
        <h1>ALPHAVANTIQ<em>CAPITAL</em></h1>
      </div>
      <nav className="sidebar-nav">
        {links.map(({ to, icon: Icon, label }) => (
          <NavLink key={to} to={to} end={to === '/'} onClick={closeNav}
                   className={({ isActive }) => `nav-link${isActive ? ' active' : ''}`}>
            <Icon />
            <span>{label}</span>
          </NavLink>
        ))}
      </nav>
      <div className="sidebar-footer">
        {/* Which backend every screen above is talking to. In the sidebar
            rather than tucked into Settings, because the one real risk of
            running several servers is acting on the wrong one, and a control
            you have to go and find is one you forget to check. */}
        <div style={{ padding: '0 10px 8px' }}><ServerSwitcher /></div>
        {user && (
          <div className="sidebar-user">
            <span className="user-email">{user.email}</span>
            <button className="logout-btn" onClick={logout} title="Sign Out">
              <LogOut size={14} />
            </button>
          </div>
        )}
        <div className={`connection-status ${status === 'ONLINE' ? 'online' : 'offline'}`}>
          <span className={`status-dot ${status === 'ONLINE' ? 'pulse-green' : 'pulse-red'}`} />
          {status === 'ONLINE' ? <><Wifi size={14} /> Connected</> : <><WifiOff size={14} /> Offline</>}
        </div>
      </div>
    </aside>
  );
}

function GlobalLoader() {
  const activeRequests = useLoadingStore(s => s.activeRequests);
  if (activeRequests === 0) return null;
  return (
    <div style={{ position: 'fixed', top: 16, right: 16, zIndex: 99999, background: 'var(--bg-tertiary)', padding: 8, borderRadius: '50%', boxShadow: '0 4px 12px rgba(0,0,0,0.5)', display: 'flex', alignItems: 'center', justifyContent: 'center', border: '1px solid var(--border)' }}>
      <Loader2 size={20} className="spin" color="var(--blue)" />
    </div>
  );
}

function AppContent() {
  const [isCollapsed, setIsCollapsed] = useState(false);
  // Below 768px the sidebar is a drawer: it sits off-canvas until opened, so it
  // needs an opener that does NOT ride along with it (the collapse chevron is
  // pinned to the panel and goes off-screen with it).
  // Open only for the route it was opened on: any navigation closes it,
  // with no effect to run and no extra render pass.
  const [navOpenAt, setNavOpenAt] = useState(null);
  const { pathname } = useLocation();
  const isNavOpen = navOpenAt === pathname;
  const closeNav = () => setNavOpenAt(null);
  useBackendConnection();
  useWebSocket();
  // The active server's colour, as a hairline across the top of every screen.
  // Amber means live. It is deliberately impossible to miss and impossible to
  // navigate away from: the one failure this feature can cause is doing
  // something to the wrong account, and a label in a corner is not enough.
  const serverColour = useServerColour();

  return (
    <div className="app-layout">
      <div aria-hidden="true" style={{
        position: 'fixed', top: 0, left: 0, right: 0, height: 3,
        background: serverColour, zIndex: 100000, pointerEvents: 'none',
      }} />
      <GlobalLoader />
      <UpdateBanner />
      <button className="nav-open" aria-label={isNavOpen ? 'Close navigation' : 'Open navigation'}
              aria-expanded={isNavOpen} onClick={() => setNavOpenAt(v => (v === pathname ? null : pathname))}>
        {isNavOpen ? <X size={18} /> : <Menu size={18} />}
      </button>
      {isNavOpen && <div className="nav-scrim" onClick={closeNav} />}
      <Sidebar isCollapsed={isCollapsed} setIsCollapsed={setIsCollapsed}
               isNavOpen={isNavOpen} closeNav={closeNav} />
      <NotificationContainer />
      <main className={`main-content ${isCollapsed ? 'collapsed' : ''}`}>
        <ErrorBoundary>
          <Suspense fallback={<PageLoader />}>
            <Routes>
              <Route path="/" element={<Dashboard />} />
              <Route path="/journal" element={<Journal />} />
              <Route path="/backtester" element={<Backtester />} />
              <Route path="/portfolio-report" element={<PortfolioReport />} />
              <Route path="/analytics" element={<Analytics />} />
              <Route path="/signals" element={<Signals />} />
              <Route path="/copy-trading" element={<CopyTrading />} />
              <Route path="/groups" element={<Groups />} />
              <Route path="/strategy-lab" element={<StrategyLab />} />
              <Route path="/fundamentals" element={<Fundamentals />} />
              <Route path="/analysis" element={<Analysis />} />
              <Route path="/investors/*" element={<Investors />} />
              <Route path="/agents" element={<Agents />} />
              <Route path="/kronos" element={<Kronos />} />
              <Route path="/logs" element={<Logs />} />
              <Route path="/settings/*" element={<SettingsPage />} />
            </Routes>
          </Suspense>
        </ErrorBoundary>
      </main>
    </div>
  );
}

export default function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <Routes>
          <Route path="/login" element={<Login />} />
          <Route path="/*" element={
            <AuthGuard>
              <AppContent />
            </AuthGuard>
          } />
        </Routes>
      </BrowserRouter>
    </QueryClientProvider>
  );
}
