import { describe, expect, it } from 'vitest';
import { formatBytes, formatMetricValue } from '../lib/api';
import { render, screen } from '@testing-library/react';
import { BrowserRouter } from 'react-router-dom';
import { AuthProvider } from '../context/AuthContext';
import { ToastProvider } from '../context/ToastContext';
import { AuthPage } from '../pages/AuthPage';

describe('DataVision AI Frontend', () => {
  it('formats currency, compact, and percent values accurately', () => {
    expect(formatMetricValue(1250000, 'currency')).toBe('$1.25M');
    expect(formatMetricValue(4250, 'currency')).toBe('$4.3K');
    expect(formatMetricValue(18.456, 'percent')).toBe('18.5%');
    expect(formatMetricValue(null, 'number')).toBe('—');
    expect(formatBytes(2048)).toBe('2.0 KB');
  });

  it('renders login page cleanly', () => {
    render(
      <ToastProvider>
        <AuthProvider>
          <BrowserRouter>
            <AuthPage initialMode="login" />
          </BrowserRouter>
        </AuthProvider>
      </ToastProvider>,
    );
    expect(screen.getByText(/Sign in to your workspace/i)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Sign in/i })).toBeInTheDocument();
  });
});
