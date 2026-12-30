import React, { useEffect, useState } from 'react';
import { useParams } from 'react-router-dom';
import { BarChart3, Lock, ShieldCheck } from 'lucide-react';
import { EChartView } from '../components/EChartView';
import { API_BASE, formatMetricValue } from '../lib/api';

export const PublicSharePage: React.FC = () => {
  const { token } = useParams<{ token: string }>();
  const [payload, setPayload] = useState<any>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!token) return;
    fetch(`${API_BASE}/share/${token}`)
      .then(async (r) => {
        if (!r.ok) {
          const d = await r.json().catch(() => ({}));
          throw new Error(d.detail || 'Share link unavailable');
        }
        return r.json();
      })
      .then(setPayload)
      .catch((e) => setError(e.message));
  }, [token]);

  if (error) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-surface p-6">
        <div className="dv-card p-8 max-w-md text-center space-y-3">
          <Lock className="w-8 h-8 mx-auto text-rose-400" />
          <h1 className="text-lg font-semibold text-ink">Link Unavailable</h1>
          <p className="text-sm text-ink-muted">{error}</p>
        </div>
      </div>
    );
  }

  if (!payload) {
    return <div className="min-h-screen flex items-center justify-center bg-surface text-sm text-ink-muted">Loading shared dashboard...</div>;
  }

  return (
    <div className="min-h-screen bg-surface p-6 max-w-7xl mx-auto space-y-6">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 border-b border-line pb-4">
        <div>
          <div className="flex items-center gap-2 text-xs text-brand-500 font-medium mb-1">
            <BarChart3 className="w-4 h-4" /> DataVision AI • Shared Report
          </div>
          <h1 className="text-2xl font-semibold text-ink">{payload.dashboard.title}</h1>
          <p className="text-xs text-ink-muted mt-0.5">{payload.dashboard.category}</p>
        </div>
        {payload.dashboard.sensitive_columns_masked && (
          <div className="dv-badge text-emerald-500 border-emerald-500/30">
            <ShieldCheck className="w-3.5 h-3.5" /> Sensitive columns &amp; raw rows masked
          </div>
        )}
      </div>

      {payload.dashboard.privacy_notice && (
        <div className="rounded-lg border border-emerald-500/25 bg-emerald-500/10 px-4 py-2.5 text-xs text-emerald-300 flex items-center gap-2">
          <ShieldCheck className="w-4 h-4 shrink-0 text-emerald-400" />
          <span>{payload.dashboard.privacy_notice}</span>
        </div>
      )}

      <div className="grid grid-cols-12 gap-4">
        {payload.widgets.map((w: any) => {
          const span =
            w.grid_w >= 11
              ? 'lg:col-span-12'
              : w.grid_w >= 8
              ? 'lg:col-span-8'
              : w.grid_w >= 7
              ? 'lg:col-span-7'
              : w.grid_w >= 6
              ? 'lg:col-span-6'
              : w.grid_w >= 5
              ? 'lg:col-span-5'
              : w.grid_w >= 4
              ? 'lg:col-span-4'
              : 'lg:col-span-3';
          if (w.widget_type === 'kpi') {
            return (
              <div key={w.id} className={`col-span-12 sm:col-span-6 ${span} dv-card p-4`}>
                <p className="text-xs text-ink-muted">{w.title}</p>
                <p className="text-2xl font-semibold text-ink mt-1 tabular-nums">
                  {formatMetricValue(w.data?.value, w.data?.value_format || 'compact')}
                </p>
              </div>
            );
          }
          if (w.widget_type === 'insight') {
            return (
              <div key={w.id} className="col-span-12 dv-card p-4 space-y-2.5">
                <h3 className="text-sm font-semibold text-ink">{w.title}</h3>
                <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5">
                  {payload.insights.map((ins: any, idx: number) => (
                    <div key={idx} className="rounded-lg border border-line bg-surface/60 p-3">
                      <p className="text-xs font-semibold text-ink">{ins.title}</p>
                      <p className="text-xs text-ink-secondary mt-1 leading-relaxed">{ins.explanation}</p>
                    </div>
                  ))}
                </div>
              </div>
            );
          }
          if (w.widget_type === 'quality') return null;
          return (
            <div key={w.id} className={`col-span-12 ${span} dv-card p-4 min-h-[290px] flex flex-col`}>
              <h3 className="text-sm font-semibold text-ink mb-2">{w.title}</h3>
              <div className="flex-1 min-h-[220px]">
                <EChartView
                  widgetType={w.widget_type}
                  data={w.data}
                  valueFormat={w.data?.value_format || 'compact'}
                  isDark
                />
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
};
