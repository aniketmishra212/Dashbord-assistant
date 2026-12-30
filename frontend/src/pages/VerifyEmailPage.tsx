import React, { useEffect, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { CheckCircle2, Loader2, XCircle } from 'lucide-react';
import { apiFetch } from '../lib/api';

export const VerifyEmailPage: React.FC = () => {
  const [params] = useSearchParams();
  const token = params.get('token') || '';
  const [status, setStatus] = useState<'loading' | 'success' | 'error'>('loading');
  const [message, setMessage] = useState('');

  useEffect(() => {
    if (!token) {
      setStatus('error');
      setMessage('Missing verification token.');
      return;
    }
    apiFetch('/auth/verify-email', {
      method: 'POST',
      body: JSON.stringify({ token }),
    })
      .then((res) => {
        setStatus('success');
        setMessage(res.message || 'Your email has been verified.');
      })
      .catch((err: any) => {
        setStatus('error');
        setMessage(err.message || 'Verification failed or link expired.');
      });
  }, [token]);

  return (
    <div className="min-h-screen flex items-center justify-center bg-surface p-6">
      <div className="dv-card p-8 max-w-md w-full text-center space-y-4">
        {status === 'loading' && <Loader2 className="w-8 h-8 mx-auto animate-spin text-brand-500" />}
        {status === 'success' && <CheckCircle2 className="w-9 h-9 mx-auto text-emerald-500" />}
        {status === 'error' && <XCircle className="w-9 h-9 mx-auto text-rose-500" />}
        <h1 className="text-lg font-semibold text-ink">
          {status === 'loading' ? 'Verifying your email...' : status === 'success' ? 'Email Verified' : 'Verification Failed'}
        </h1>
        <p className="text-sm text-ink-muted">{message}</p>
        <Link to="/" className="dv-btn-primary inline-flex">
          Go to DataVision AI
        </Link>
      </div>
    </div>
  );
};
