import React, { useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { CheckCircle2, KeyRound } from 'lucide-react';
import { apiFetch } from '../lib/api';

export const ResetPasswordPage: React.FC = () => {
  const [params] = useSearchParams();
  const token = params.get('token') || '';
  const [email, setEmail] = useState('');
  const [newPassword, setNewPassword] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [doneMessage, setDoneMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const handleRequest = async (e: React.FormEvent) => {
    e.preventDefault();
    setSubmitting(true);
    setError(null);
    try {
      const res = await apiFetch('/auth/password-reset/request', {
        method: 'POST',
        body: JSON.stringify({ email }),
      });
      setDoneMessage(res.message || 'If an account exists for that email, a reset link has been sent.');
    } catch (err: any) {
      setError(err.message || 'Could not submit reset request.');
    } finally {
      setSubmitting(false);
    }
  };

  const handleConfirm = async (e: React.FormEvent) => {
    e.preventDefault();
    setSubmitting(true);
    setError(null);
    try {
      const res = await apiFetch('/auth/password-reset/confirm', {
        method: 'POST',
        body: JSON.stringify({ token, new_password: newPassword }),
      });
      setDoneMessage(res.message || 'Password updated successfully.');
    } catch (err: any) {
      setError(err.message || 'Reset failed or link expired.');
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="min-h-screen flex items-center justify-center bg-surface p-6">
      <div className="dv-card p-8 max-w-md w-full space-y-5">
        <div className="flex items-center gap-2.5">
          <div className="p-2 rounded-lg bg-brand-600/15 text-brand-500">
            <KeyRound className="w-5 h-5" />
          </div>
          <div>
            <h1 className="text-lg font-semibold text-ink">
              {token ? 'Set a new password' : 'Reset your password'}
            </h1>
            <p className="text-xs text-ink-muted">
              {token ? 'Choose a strong password (min 8 chars, letters + digits).' : 'We will send a password reset link to your email.'}
            </p>
          </div>
        </div>

        {error && (
          <div className="p-3 rounded-lg bg-rose-500/10 border border-rose-500/30 text-xs text-rose-400">{error}</div>
        )}

        {doneMessage ? (
          <div className="space-y-4 text-center py-2">
            <CheckCircle2 className="w-8 h-8 mx-auto text-emerald-500" />
            <p className="text-sm text-ink-secondary">{doneMessage}</p>
            <Link to="/login" className="dv-btn-primary inline-flex">
              Return to sign in
            </Link>
          </div>
        ) : token ? (
          <form onSubmit={handleConfirm} className="space-y-4">
            <div>
              <label className="block text-xs font-medium text-ink-secondary mb-1">New password</label>
              <input
                type="password"
                required
                minLength={8}
                value={newPassword}
                onChange={(e) => setNewPassword(e.target.value)}
                placeholder="At least 8 characters, letters + digits"
                className="dv-input"
              />
            </div>
            <button type="submit" disabled={submitting} className="dv-btn-primary w-full">
              {submitting ? 'Updating...' : 'Update password'}
            </button>
          </form>
        ) : (
          <form onSubmit={handleRequest} className="space-y-4">
            <div>
              <label className="block text-xs font-medium text-ink-secondary mb-1">Work email</label>
              <input
                type="email"
                required
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder="you@company.com"
                className="dv-input"
              />
            </div>
            <button type="submit" disabled={submitting} className="dv-btn-primary w-full">
              {submitting ? 'Sending...' : 'Send reset link'}
            </button>
          </form>
        )}

        <div className="text-center pt-2 border-t border-line">
          <Link to="/login" className="text-xs text-brand-500 hover:underline">Back to sign in</Link>
        </div>
      </div>
    </div>
  );
};
