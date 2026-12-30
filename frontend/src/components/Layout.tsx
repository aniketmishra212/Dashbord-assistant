import React, { useState } from 'react';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import {
  BarChart3,
  Database,
  LayoutDashboard,
  LogOut,
  Menu,
  Moon,
  Settings,
  Sparkles,
  Sun,
  UploadCloud,
  X,
} from 'lucide-react';
import { useAuth } from '../context/AuthContext';

interface LayoutProps {
  children: React.ReactNode;
  isDark: boolean;
  onToggleTheme: () => void;
  onOpenAssistant?: () => void;
}

const NAV_ITEMS = [
  { label: 'Dashboards', to: '/', icon: LayoutDashboard },
  { label: 'Datasets', to: '/datasets', icon: Database },
  { label: 'Upload & Connect', to: '/upload', icon: UploadCloud },
  { label: 'Settings', to: '/settings', icon: Settings },
];

export const Layout: React.FC<LayoutProps> = ({ children, isDark, onToggleTheme, onOpenAssistant }) => {
  const { user, logout, switchOrg } = useAuth();
  const location = useLocation();
  const navigate = useNavigate();
  const [mobileOpen, setMobileOpen] = useState(false);

  const handleLogout = async () => {
    await logout();
    navigate('/login');
  };

  const sidebarContent = (
    <div className="flex flex-col h-full">
      {/* Brand */}
      <div className="flex items-center justify-between px-4 h-14 border-b border-line">
        <Link to="/" className="flex items-center gap-2.5">
          <div className="w-8 h-8 rounded-lg bg-brand-600 flex items-center justify-center text-white shadow-sm">
            <BarChart3 className="w-4 h-4" />
          </div>
          <div className="leading-tight">
            <div className="text-sm font-semibold text-ink tracking-tight">DataVision AI</div>
            <div className="text-[10px] text-ink-muted">Analytics Platform</div>
          </div>
        </Link>
        <button className="lg:hidden text-ink-muted hover:text-ink" onClick={() => setMobileOpen(false)}>
          <X className="w-5 h-5" />
        </button>
      </div>

      {/* Org switcher */}
      {user && user.organizations.length > 0 && (
        <div className="px-3 py-3 border-b border-line">
          <label className="text-[10px] font-medium uppercase tracking-wider text-ink-muted px-1">Organization</label>
          <select
            value={user.active_organization_id || ''}
            onChange={(e) => switchOrg(e.target.value)}
            className="mt-1 w-full rounded-lg border border-line bg-surface px-2.5 py-1.5 text-xs font-medium text-ink focus:outline-none focus:border-brand-500"
          >
            {user.organizations.map((org) => (
              <option key={org.id} value={org.id}>
                {org.name} ({org.role})
              </option>
            ))}
          </select>
        </div>
      )}

      {/* Nav */}
      <nav className="flex-1 p-3 space-y-1">
        {NAV_ITEMS.map(({ label, to, icon: Icon }) => {
          const active = to === '/' ? location.pathname === '/' || location.pathname.startsWith('/dashboards') : location.pathname.startsWith(to);
          return (
            <Link
              key={to}
              to={to}
              onClick={() => setMobileOpen(false)}
              className={`flex items-center gap-2.5 px-3 py-2 rounded-lg text-sm font-medium transition-colors ${
                active
                  ? 'bg-brand-600/12 text-brand-500 border border-brand-500/20'
                  : 'text-ink-secondary hover:bg-surface-muted hover:text-ink border border-transparent'
              }`}
            >
              <Icon className="w-4 h-4" />
              {label}
            </Link>
          );
        })}
        {onOpenAssistant && (
          <button
            onClick={() => {
              setMobileOpen(false);
              onOpenAssistant();
            }}
            className="w-full flex items-center gap-2.5 px-3 py-2 rounded-lg text-sm font-medium text-ink-secondary hover:bg-surface-muted hover:text-ink transition-colors border border-transparent"
          >
            <Sparkles className="w-4 h-4 text-emerald-500" />
            Ask AI Assistant
          </button>
        )}
      </nav>

      {/* Footer */}
      <div className="p-3 border-t border-line space-y-2">
        <button
          onClick={onToggleTheme}
          className="w-full flex items-center justify-between px-3 py-2 rounded-lg text-xs font-medium text-ink-secondary hover:bg-surface-muted transition-colors"
        >
          <span>{isDark ? 'Dark theme' : 'Light theme'}</span>
          {isDark ? <Moon className="w-3.5 h-3.5" /> : <Sun className="w-3.5 h-3.5" />}
        </button>
        {user && (
          <div className="flex items-center justify-between gap-2 px-2 py-1.5 rounded-lg bg-surface-muted/50">
            <div className="min-w-0">
              <p className="text-xs font-medium text-ink truncate">{user.full_name}</p>
              <p className="text-[10px] text-ink-muted truncate">{user.email}</p>
            </div>
            <button onClick={handleLogout} title="Sign out" className="p-1.5 rounded-md text-ink-muted hover:text-rose-500 hover:bg-surface-muted">
              <LogOut className="w-3.5 h-3.5" />
            </button>
          </div>
        )}
      </div>
    </div>
  );

  return (
    <div className="min-h-screen flex bg-surface">
      {/* Desktop Sidebar */}
      <aside className="hidden lg:flex lg:w-60 lg:flex-col border-r border-line bg-surface-elevated shrink-0 sticky top-0 h-screen">
        {sidebarContent}
      </aside>

      {/* Mobile Drawer */}
      {mobileOpen && (
        <div className="fixed inset-0 z-50 lg:hidden flex">
          <div className="fixed inset-0 bg-black/60" onClick={() => setMobileOpen(false)} />
          <aside className="relative w-64 max-w-[80vw] bg-surface-elevated border-r border-line h-full z-10">
            {sidebarContent}
          </aside>
        </div>
      )}

      {/* Main content */}
      <div className="flex-1 flex flex-col min-w-0">
        <header className="lg:hidden sticky top-0 z-30 h-14 flex items-center justify-between px-4 border-b border-line bg-surface-elevated/95 backdrop-blur">
          <button onClick={() => setMobileOpen(true)} className="p-1.5 text-ink-secondary hover:text-ink">
            <Menu className="w-5 h-5" />
          </button>
          <span className="text-sm font-semibold text-ink">DataVision AI</span>
          <button onClick={onToggleTheme} className="p-1.5 text-ink-secondary hover:text-ink">
            {isDark ? <Moon className="w-4 h-4" /> : <Sun className="w-4 h-4" />}
          </button>
        </header>
        <main className="flex-1 p-4 sm:p-6 max-w-[1600px] w-full mx-auto">{children}</main>
      </div>
    </div>
  );
};
