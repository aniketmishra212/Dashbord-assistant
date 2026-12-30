import React, { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { BarChart3, CheckCircle2, Lock, ShieldCheck, Sparkles, Zap } from 'lucide-react';
import { useAuth } from '../context/AuthContext';
import { useToast } from '../context/ToastContext';

export const AuthPage: React.FC<{ initialMode?: 'login' | 'register' }> = ({ initialMode = 'login' }) => {
  const [mode, setMode] = useState<'login' | 'register'>(initialMode);
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [fullName, setFullName] = useState('');
  const [orgName, setOrgName] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const { login, register } = useAuth();
  const { notify } = useToast();
  const navigate = useNavigate();

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      if (mode === 'login') {
        await login(email, password);
        notify('Signed in successfully', 'success');
      } else {
        await register(email, password, fullName, orgName);
        notify('Account created! Welcome to DataVision AI.', 'success');
      }
      navigate('/');
    } catch (err: any) {
      setError(err.message || 'Authentication failed');
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="min-h-screen flex bg-surface">
      {/* Left Enterprise Showcase */}
      <div className="hidden lg:flex lg:w-[48%] flex-col justify-between p-12 border-r border-line bg-surface-elevated">
        <div className="flex items-center gap-2.5">
          <div className="w-9 h-9 rounded-lg bg-brand-600 flex items-center justify-center text-white">
            <BarChart3 className="w-5 h-5" />
          </div>
          <div>
            <div className="text-base font-semibold text-ink tracking-tight">DataVision AI</div>
            <div className="text-xs text-ink-muted">Universal Business Intelligence</div>
          </div>
        </div>

        <div className="space-y-6 max-w-md">
          <h1 className="text-3xl font-semibold tracking-tight text-ink leading-tight">
            Upload any dataset. Get an executive-ready BI dashboard in seconds.
          </h1>
          <p className="text-sm text-ink-secondary leading-relaxed">
            Powered by Polars, DuckDB, Apache Parquet, and Groq AI — every KPI, trend, and insight is calculated deterministically with zero hallucinated numbers.
          </p>
          <div className="space-y-3 pt-2">
            {[
              { icon: Sparkles, title: 'Automatic domain & schema intelligence', desc: 'Sales, Finance, HR, Marketing, Healthcare, or custom datasets.' },
              { icon: Zap, title: 'High-speed Parquet & DuckDB engine', desc: 'Server-side aggregations, histograms, correlations, and drill-downs.' },
              { icon: ShieldCheck, title: 'Enterprise security & Row-Level Security', desc: 'PostgreSQL RLS, Argon2id, token rotation, and PII masking.' },
            ].map(({ icon: Icon, title, desc }) => (
              <div key={title} className="flex items-start gap-3">
                <div className="p-1.5 rounded-md bg-brand-600/10 text-brand-500 mt-0.5">
                  <Icon className="w-4 h-4" />
                </div>
                <div>
                  <p className="text-sm font-medium text-ink">{title}</p>
                  <p className="text-xs text-ink-muted">{desc}</p>
                </div>
              </div>
            ))}
          </div>
        </div>

        <div className="flex items-center gap-4 text-xs text-ink-muted">
          <span className="flex items-center gap-1"><Lock className="w-3.5 h-3.5" /> Zero arbitrary AI SQL</span>
          <span className="flex items-center gap-1"><CheckCircle2 className="w-3.5 h-3.5" /> Tenant-isolated storage</span>
        </div>
      </div>

      {/* Right Auth Form */}
      <div className="flex-1 flex items-center justify-center p-6">
        <div className="w-full max-w-md space-y-6">
          <div className="lg:hidden flex items-center gap-2 justify-center">
            <div className="w-8 h-8 rounded-lg bg-brand-600 flex items-center justify-center text-white">
              <BarChart3 className="w-4 h-4" />
            </div>
            <span className="text-base font-semibold text-ink">DataVision AI</span>
          </div>

          <div className="dv-card p-7 space-y-5">
            <div>
              <h2 className="text-xl font-semibold text-ink">
                {mode === 'login' ? 'Sign in to your workspace' : 'Create your account'}
              </h2>
              <p className="text-xs text-ink-muted mt-1">
                {mode === 'login'
                  ? 'Access your datasets, dashboards, and AI analytics.'
                  : 'Launch a private multi-tenant analytics workspace.'}
              </p>
            </div>

            {error && (
              <div className="p-3 rounded-lg bg-rose-500/10 border border-rose-500/30 text-xs text-rose-400">
                {error}
              </div>
            )}

            <form onSubmit={handleSubmit} className="space-y-4">
              {mode === 'register' && (
                <>
                  <div>
                    <label className="block text-xs font-medium text-ink-secondary mb-1">Full name</label>
                    <input
                      type="text"
                      required
                      value={fullName}
                      onChange={(e) => setFullName(e.target.value)}
                      placeholder="Priya Sharma"
                      className="dv-input"
                    />
                  </div>
                  <div>
                    <label className="block text-xs font-medium text-ink-secondary mb-1">Organization / Workspace</label>
                    <input
                      type="text"
                      value={orgName}
                      onChange={(e) => setOrgName(e.target.value)}
                      placeholder="Acme Analytics (optional)"
                      className="dv-input"
                    />
                  </div>
                </>
              )}

              <div>
                <label className="block text-xs font-medium text-ink-secondary mb-1">Work email</label>
                <input
                  type="email"
                  required
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  placeholder="you@company.com"
                  className="dv-input"
                  autoComplete="email"
                />
              </div>

              <div>
                <div className="flex items-center justify-between mb-1">
                  <label className="block text-xs font-medium text-ink-secondary">Password</label>
                  {mode === 'login' && (
                    <a href="/forgot-password" className="text-[11px] text-brand-500 hover:underline">
                      Forgot password?
                    </a>
                  )}
                </div>
                <input
                  type="password"
                  required
                  minLength={mode === 'register' ? 8 : 1}
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder={mode === 'register' ? 'At least 8 chars, letters + digits' : 'Enter password'}
                  className="dv-input"
                  autoComplete={mode === 'login' ? 'current-password' : 'new-password'}
                />
              </div>

              <button type="submit" disabled={submitting} className="dv-btn-primary w-full py-2.5">
                {submitting ? 'Please wait...' : mode === 'login' ? 'Sign in' : 'Create account'}
              </button>
            </form>

            <div className="pt-2 border-t border-line text-center text-xs text-ink-muted">
              {mode === 'login' ? (
                <>
                  New to DataVision AI?{' '}
                  <button onClick={() => { setMode('register'); setError(null); }} className="text-brand-500 font-medium hover:underline">
                    Create an account
                  </button>
                </>
              ) : (
                <>
                  Already have an account?{' '}
                  <button onClick={() => { setMode('login'); setError(null); }} className="text-brand-500 font-medium hover:underline">
                    Sign in
                  </button>
                </>
              )}
            </div>
          </div>
        </div>
      </div>
    </div>
  );
};
