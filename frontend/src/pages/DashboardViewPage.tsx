import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import {
  ArrowLeft,
  Calendar,
  Copy,
  Edit3,
  FileDown,
  Filter,
  History,
  Link2,
  Plus,
  RotateCcw,
  Share2,
  Sparkles,
  Trash2,
  X,
} from 'lucide-react';
import { apiFetch, downloadFile } from '../lib/api';
import { useAuth } from '../context/AuthContext';
import { useToast } from '../context/ToastContext';
import type { DashboardDetail, FilterCondition, WidgetType } from '../types';
import { WidgetCard } from '../components/WidgetCard';

interface ShareLinkRow {
  id: string;
  token_prefix: string;
  visibility: string;
  allow_export: boolean;
  expose_sensitive_columns: boolean;
  expires_at: string | null;
  revoked_at: string | null;
  access_count: number;
}

export const DashboardViewPage: React.FC<{ isDark: boolean; onOpenAssistantForDataset: (dsId: string) => void }> = ({
  isDark,
  onOpenAssistantForDataset,
}) => {
  const { id } = useParams<{ id: string }>();
  const navigate = useNavigate();
  const { user } = useAuth();
  const { notify } = useToast();

  // Role-aware UI gating (backend enforces RBAC authoritatively)
  const canEdit = ['owner', 'admin', 'analyst'].includes(user?.active_role || '');

  const [detail, setDetail] = useState<DashboardDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [editMode, setEditMode] = useState(false);
  const [renameTitle, setRenameTitle] = useState('');
  const [filterValues, setFilterValues] = useState<Record<string, string>>({});
  const [dateStart, setDateStart] = useState('');
  const [dateEnd, setDateEnd] = useState('');
  const [drillFilter, setDrillFilter] = useState<{ column: string; value: string } | null>(null);

  const [showAddWidget, setShowAddWidget] = useState(false);
  const [showShareModal, setShowShareModal] = useState(false);
  const [showVersionsModal, setShowVersionsModal] = useState(false);
  const [shares, setShares] = useState<ShareLinkRow[]>([]);
  const [newShareUrl, setNewShareUrl] = useState<string | null>(null);
  const [shareVisibility, setShareVisibility] = useState<'public_link' | 'org' | 'private'>('public_link');
  const [shareHours, setShareHours] = useState(168);
  const [versions, setVersions] = useState<Array<{ version_number: number; change_summary: string; created_at: string }>>([]);

  const [wTitle, setWTitle] = useState('');
  const [wType, setWType] = useState<WidgetType>('bar');
  const [wDimension, setWDimension] = useState('');
  const [wMetric, setWMetric] = useState('');
  const [wAgg, setWAgg] = useState<'sum' | 'avg' | 'count' | 'min' | 'max' | 'count_distinct'>('sum');

  const load = useCallback(async () => {
    if (!id) return;
    setLoading(true);
    try {
      const res = await apiFetch<DashboardDetail>(`/dashboards/${id}`);
      setDetail(res);
      setRenameTitle(res.dashboard.title);
      if (res.columns.length > 0 && !wDimension) {
        setWDimension(res.columns[0].column_name);
      }
      const numCol = res.columns.find((c) => ['currency', 'numeric', 'percentage'].includes(c.semantic_type));
      if (numCol && !wMetric) setWMetric(numCol.column_name);
    } catch (err: any) {
      notify(err.message || 'Dashboard not found', 'error');
      navigate('/');
    } finally {
      setLoading(false);
    }
  }, [id, navigate, notify]);

  useEffect(() => {
    load();
  }, [load]);

  const dateFilter = detail?.filters.find((f) => f.filter_type === 'date_range');
  const selectFilters = detail?.filters.filter((f) => f.filter_type === 'select') || [];

  const globalFilters: FilterCondition[] = useMemo(() => {
    return Object.entries(filterValues)
      .filter(([, val]) => Boolean(val))
      .map(([column, value]) => ({ column, op: 'eq' as const, value }));
  }, [filterValues]);

  const runMutation = async (fn: () => Promise<void>, successMsg?: string) => {
    try {
      await fn();
      if (successMsg) notify(successMsg, 'success');
    } catch (err: any) {
      notify(err?.message || 'Operation failed. Please try again.', 'error');
    }
  };

  const saveRename = () => {
    if (!detail || !renameTitle.trim()) return;
    return runMutation(async () => {
      await apiFetch(`/dashboards/${detail.dashboard.id}`, {
        method: 'PATCH',
        body: JSON.stringify({ title: renameTitle.trim(), change_summary: 'Renamed dashboard' }),
      });
      await load();
    }, 'Dashboard saved');
  };

  const handleChangeWidgetType = (widgetId: string, newType: WidgetType) => {
    if (!detail) return;
    return runMutation(async () => {
      await apiFetch(`/dashboards/${detail.dashboard.id}/widgets/${widgetId}`, {
        method: 'PATCH',
        body: JSON.stringify({ widget_type: newType }),
      });
      await load();
    }, 'Chart type updated');
  };

  const handleResizeWidget = (widgetId: string, newWidth: number) => {
    if (!detail) return;
    return runMutation(async () => {
      await apiFetch(`/dashboards/${detail.dashboard.id}/widgets/${widgetId}`, {
        method: 'PATCH',
        body: JSON.stringify({ grid_w: newWidth }),
      });
      await load();
    });
  };

  const handleMoveWidget = (widgetId: string, dir: 'left' | 'right') => {
    if (!detail) return;
    const ordered = [...detail.widgets].sort((a, b) => a.sort_order - b.sort_order);
    const idx = ordered.findIndex((w) => w.id === widgetId);
    const swapIdx = dir === 'left' ? idx - 1 : idx + 1;
    if (idx < 0 || swapIdx < 0 || swapIdx >= ordered.length) return;
    const temp = ordered[idx];
    ordered[idx] = ordered[swapIdx];
    ordered[swapIdx] = temp;
    return runMutation(async () => {
      await apiFetch(`/dashboards/${detail.dashboard.id}`, {
        method: 'PATCH',
        body: JSON.stringify({
          widget_layouts: ordered.map((w, i) => ({
            id: w.id,
            grid_x: w.grid_x,
            grid_y: w.grid_y,
            grid_w: w.grid_w,
            grid_h: w.grid_h,
            sort_order: i,
          })),
          change_summary: 'Reordered widgets',
        }),
      });
      await load();
    });
  };

  const handleDeleteWidget = (widgetId: string) => {
    if (!detail) return;
    return runMutation(async () => {
      await apiFetch(`/dashboards/${detail.dashboard.id}/widgets/${widgetId}`, { method: 'DELETE' });
      await load();
    }, 'Widget removed');
  };

  const handleAddWidget = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!detail || !wTitle.trim()) return;
    await runMutation(async () => {
      const isTs = detail.columns.find((c) => c.column_name === wDimension)?.semantic_type.startsWith('date');
      const mode = wType === 'kpi' ? 'kpi' : wType === 'histogram' ? 'histogram' : wType === 'table' ? 'table' : isTs && (wType === 'line' || wType === 'area') ? 'timeseries' : 'aggregate';
      await apiFetch(`/dashboards/${detail.dashboard.id}/widgets`, {
        method: 'POST',
        body: JSON.stringify({
          widget_type: wType,
          title: wTitle.trim(),
          subtitle: `Custom ${wType} visualization`,
          query_spec: {
            mode,
            dimension: wType === 'kpi' || wType === 'histogram' ? null : wDimension || null,
            metric: wMetric || null,
            aggregation: wAgg,
            time_grain: isTs ? 'month' : null,
            limit: 12,
          },
          grid_w: wType === 'kpi' ? 3 : wType === 'table' ? 12 : 6,
          grid_h: wType === 'kpi' ? 2 : 4,
        }),
      });
      setShowAddWidget(false);
      setWTitle('');
      await load();
    }, 'Widget added to dashboard');
  };

  const openShare = () => {
    if (!detail) return;
    setShowShareModal(true);
    setNewShareUrl(null);
    return runMutation(async () => {
      const list = await apiFetch<ShareLinkRow[]>(`/dashboards/${detail.dashboard.id}/shares`);
      setShares(list);
    });
  };

  const createShare = () => {
    if (!detail) return;
    return runMutation(async () => {
      const res = await apiFetch(`/dashboards/${detail.dashboard.id}/shares`, {
        method: 'POST',
        body: JSON.stringify({ visibility: shareVisibility, expires_hours: shareHours, expose_sensitive_columns: false }),
      });
      setNewShareUrl(`${window.location.origin}/share/${res.token}`);
      const list = await apiFetch<ShareLinkRow[]>(`/dashboards/${detail.dashboard.id}/shares`);
      setShares(list);
    }, 'Share link created (sensitive columns masked by default)');
  };

  const revokeShare = (shareId: string) => {
    if (!detail) return;
    return runMutation(async () => {
      await apiFetch(`/dashboards/${detail.dashboard.id}/shares/${shareId}`, { method: 'DELETE' });
      setShares((prev) => prev.map((s) => (s.id === shareId ? { ...s, revoked_at: new Date().toISOString() } : s)));
    }, 'Share link revoked');
  };

  const openVersions = () => {
    if (!detail) return;
    setShowVersionsModal(true);
    return runMutation(async () => {
      const list = await apiFetch(`/dashboards/${detail.dashboard.id}/versions`);
      setVersions(list);
    });
  };

  const restoreVersion = (vNum: number) => {
    if (!detail) return;
    return runMutation(async () => {
      await apiFetch(`/dashboards/${detail.dashboard.id}/versions/${vNum}/restore`, { method: 'POST' });
      setShowVersionsModal(false);
      await load();
    }, `Restored version v${vNum}`);
  };

  const handleCleanAction = (action: string, column: string | null) => {
    if (!detail) return;
    return runMutation(async () => {
      await apiFetch(`/datasets/${detail.dashboard.dataset_id}/clean`, {
        method: 'POST',
        body: JSON.stringify({ action, column }),
      });
    }, 'Cleaning job queued! Dashboard stats will update once worker finishes.');
  };

  if (loading || !detail) {
    return (
      <div className="space-y-4">
        <div className="h-12 w-72 rounded-lg bg-surface-muted animate-pulse" />
        <div className="grid grid-cols-12 gap-4">
          {[1, 2, 3, 4].map((i) => <div key={i} className="col-span-6 lg:col-span-3 h-28 dv-card animate-pulse" />)}
          <div className="col-span-12 lg:col-span-8 h-72 dv-card animate-pulse" />
          <div className="col-span-12 lg:col-span-4 h-72 dv-card animate-pulse" />
        </div>
      </div>
    );
  }

  return (
    <div className="space-y-5">
      <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-3">
        <div className="space-y-1 min-w-0">
          <div className="flex items-center gap-2 text-xs text-ink-muted">
            <Link to="/" className="hover:text-ink flex items-center gap-1">
              <ArrowLeft className="w-3.5 h-3.5" /> Dashboards
            </Link>
            <span>/</span>
            <span className="dv-badge">{detail.dashboard.category}</span>
            <span>v{detail.dashboard.current_version}</span>
          </div>
          {editMode && canEdit ? (
            <div className="flex items-center gap-2 max-w-xl">
              <input value={renameTitle} onChange={(e) => setRenameTitle(e.target.value)} className="dv-input font-semibold text-base" />
              <button onClick={saveRename} className="dv-btn-primary shrink-0">Save title</button>
            </div>
          ) : (
            <h1 className="text-xl sm:text-2xl font-semibold tracking-tight text-ink truncate">{detail.dashboard.title}</h1>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            onClick={() => onOpenAssistantForDataset(detail.dashboard.dataset_id)}
            className="dv-btn-secondary text-xs"
          >
            <Sparkles className="w-3.5 h-3.5 text-emerald-500" /> Ask AI
          </button>
          {canEdit && (
            <button onClick={() => setEditMode((v) => !v)} className={editMode ? 'dv-btn-primary text-xs' : 'dv-btn-secondary text-xs'}>
              <Edit3 className="w-3.5 h-3.5" /> {editMode ? 'Done editing' : 'Customize'}
            </button>
          )}
          {canEdit && editMode && (
            <button onClick={() => setShowAddWidget(true)} className="dv-btn-secondary text-xs">
              <Plus className="w-3.5 h-3.5" /> Add chart
            </button>
          )}
          <button onClick={openVersions} className="dv-btn-ghost text-xs">
            <History className="w-3.5 h-3.5" /> Versions
          </button>
          <button
            onClick={() => downloadFile(`/dashboards/${detail.dashboard.id}/export/pdf`, `${detail.dashboard.title}.pdf`).catch((e) => notify(e.message, 'error'))}
            className="dv-btn-ghost text-xs"
          >
            <FileDown className="w-3.5 h-3.5" /> PDF
          </button>
          {canEdit && (
            <button onClick={openShare} className="dv-btn-secondary text-xs">
              <Share2 className="w-3.5 h-3.5" /> Share
            </button>
          )}
        </div>
      </div>

      {(dateFilter || selectFilters.length > 0 || drillFilter) && (
        <div className="dv-card p-3 flex flex-wrap items-center gap-3">
          <span className="flex items-center gap-1.5 text-xs font-medium text-ink-muted">
            <Filter className="w-3.5 h-3.5" /> Filters:
          </span>
          {dateFilter && (
            <div className="flex items-center gap-1.5 text-xs">
              <Calendar className="w-3.5 h-3.5 text-ink-muted" />
              <input type="date" value={dateStart} onChange={(e) => setDateStart(e.target.value)} className="dv-input py-1 px-2 text-xs w-36" />
              <span className="text-ink-muted">to</span>
              <input type="date" value={dateEnd} onChange={(e) => setDateEnd(e.target.value)} className="dv-input py-1 px-2 text-xs w-36" />
            </div>
          )}
          {selectFilters.map((f) => (
            <select
              key={f.id}
              value={filterValues[f.column_name] || ''}
              onChange={(e) => setFilterValues((prev) => ({ ...prev, [f.column_name]: e.target.value }))}
              className="dv-input py-1 px-2.5 text-xs w-auto min-w-[130px]"
            >
              <option value="">All {f.label}</option>
              {f.options.map((opt) => (
                <option key={opt} value={opt}>{opt}</option>
              ))}
            </select>
          ))}
          {drillFilter && (
            <button
              onClick={() => setDrillFilter(null)}
              className="inline-flex items-center gap-1.5 text-xs px-2.5 py-1 rounded-full bg-brand-600/15 text-brand-500 border border-brand-500/30"
            >
              Drill: {drillFilter.column} = {drillFilter.value}
              <X className="w-3 h-3" />
            </button>
          )}
          {(dateStart || dateEnd || Object.values(filterValues).some(Boolean)) && (
            <button
              onClick={() => { setFilterValues({}); setDateStart(''); setDateEnd(''); setDrillFilter(null); }}
              className="text-xs text-ink-muted hover:text-ink ml-auto"
            >
              Clear all
            </button>
          )}
        </div>
      )}

      <div className="grid grid-cols-12 gap-4">
        {detail.widgets.map((widget) => (
          <WidgetCard
            key={widget.id}
            dashboardId={detail.dashboard.id}
            widget={widget}
            globalFilters={globalFilters}
            dateColumn={dateFilter?.column_name}
            dateStart={dateStart}
            dateEnd={dateEnd}
            drillFilter={drillFilter}
            insights={detail.insights}
            quality={detail.quality}
            isDark={isDark}
            editMode={canEdit && editMode}
            onDrillDown={(col, val) => setDrillFilter({ column: col, value: val })}
            onChangeType={canEdit ? handleChangeWidgetType : undefined}
            onResize={canEdit ? handleResizeWidget : undefined}
            onMove={canEdit ? handleMoveWidget : undefined}
            onDelete={canEdit ? handleDeleteWidget : undefined}
            onCleanAction={canEdit ? handleCleanAction : undefined}
          />
        ))}
      </div>

      {canEdit && showAddWidget && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/60">
          <form onSubmit={handleAddWidget} className="dv-card p-6 max-w-md w-full space-y-4">
            <div className="flex items-center justify-between">
              <h3 className="text-base font-semibold text-ink">Add Visualization</h3>
              <button type="button" onClick={() => setShowAddWidget(false)} className="text-ink-muted hover:text-ink"><X className="w-4 h-4" /></button>
            </div>
            <div>
              <label className="text-xs text-ink-secondary">Title</label>
              <input required value={wTitle} onChange={(e) => setWTitle(e.target.value)} placeholder="Revenue by Region" className="dv-input mt-1" />
            </div>
            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className="text-xs text-ink-secondary">Chart type</label>
                <select value={wType} onChange={(e) => setWType(e.target.value as WidgetType)} className="dv-input mt-1">
                  {['bar', 'line', 'area', 'pie', 'donut', 'kpi', 'histogram', 'table', 'geo'].map((t) => (
                    <option key={t} value={t}>{t}</option>
                  ))}
                </select>
              </div>
              <div>
                <label className="text-xs text-ink-secondary">Aggregation</label>
                <select value={wAgg} onChange={(e) => setWAgg(e.target.value as any)} className="dv-input mt-1">
                  {['sum', 'avg', 'count', 'count_distinct', 'min', 'max'].map((a) => (
                    <option key={a} value={a}>{a}</option>
                  ))}
                </select>
              </div>
            </div>
            <div>
              <label className="text-xs text-ink-secondary">Dimension (X-axis / Group by)</label>
              <select value={wDimension} onChange={(e) => setWDimension(e.target.value)} className="dv-input mt-1">
                {detail.columns.map((c) => <option key={c.column_name} value={c.column_name}>{c.column_name} ({c.semantic_type})</option>)}
              </select>
            </div>
            <div>
              <label className="text-xs text-ink-secondary">Metric (Y-axis / Value)</label>
              <select value={wMetric} onChange={(e) => setWMetric(e.target.value)} className="dv-input mt-1">
                <option value="">Row count (*)</option>
                {detail.columns.filter((c) => ['currency', 'numeric', 'percentage'].includes(c.semantic_type)).map((c) => (
                  <option key={c.column_name} value={c.column_name}>{c.column_name}</option>
                ))}
              </select>
            </div>
            <div className="flex justify-end gap-2 pt-2">
              <button type="button" onClick={() => setShowAddWidget(false)} className="dv-btn-secondary">Cancel</button>
              <button type="submit" className="dv-btn-primary">Add widget</button>
            </div>
          </form>
        </div>
      )}

      {canEdit && showShareModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/60">
          <div className="dv-card p-6 max-w-lg w-full space-y-4">
            <div className="flex items-center justify-between">
              <h3 className="text-base font-semibold text-ink flex items-center gap-2"><Link2 className="w-4 h-4 text-brand-500" /> Share Dashboard</h3>
              <button onClick={() => setShowShareModal(false)} className="text-ink-muted hover:text-ink"><X className="w-4 h-4" /></button>
            </div>
            <p className="text-xs text-ink-muted">
              Public share links show non-sensitive aggregated charts only. Sensitive/PII columns, PII insights, and raw dataset rows are omitted automatically.
            </p>
            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className="text-xs text-ink-secondary">Visibility</label>
                <select value={shareVisibility} onChange={(e) => setShareVisibility(e.target.value as any)} className="dv-input mt-1 text-xs">
                  <option value="public_link">Public expiring link</option>
                  <option value="org">Organization only</option>
                  <option value="private">Private</option>
                </select>
              </div>
              <div>
                <label className="text-xs text-ink-secondary">Expires after</label>
                <select value={shareHours} onChange={(e) => setShareHours(Number(e.target.value))} className="dv-input mt-1 text-xs">
                  <option value={24}>24 hours</option>
                  <option value={168}>7 days</option>
                  <option value={720}>30 days</option>
                </select>
              </div>
            </div>
            <button onClick={createShare} className="dv-btn-primary w-full">Create share link</button>

            {newShareUrl && (
              <div className="p-3 rounded-lg bg-emerald-500/10 border border-emerald-500/30 flex items-center gap-2">
                <input readOnly value={newShareUrl} className="bg-transparent text-xs font-mono flex-1 text-ink focus:outline-none" />
                <button
                  onClick={() => { navigator.clipboard.writeText(newShareUrl); notify('Copied link', 'success'); }}
                  className="dv-btn-secondary py-1 px-2 text-xs"
                >
                  <Copy className="w-3.5 h-3.5" />
                </button>
              </div>
            )}

            {shares.length > 0 && (
              <div className="space-y-2 max-h-44 overflow-y-auto pt-2 border-t border-line">
                {shares.map((s) => (
                  <div key={s.id} className="flex items-center justify-between text-xs p-2 rounded bg-surface-muted/50">
                    <div>
                      <span className="font-mono text-ink">{s.token_prefix}…</span>
                      <span className="ml-2 text-ink-muted">{s.visibility} • {s.access_count} views</span>
                    </div>
                    {s.revoked_at ? (
                      <span className="text-rose-400">Revoked</span>
                    ) : (
                      <button onClick={() => revokeShare(s.id)} className="text-rose-400 hover:underline flex items-center gap-1">
                        <Trash2 className="w-3 h-3" /> Revoke
                      </button>
                    )}
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      )}

      {showVersionsModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/60">
          <div className="dv-card p-6 max-w-md w-full space-y-4">
            <div className="flex items-center justify-between">
              <h3 className="text-base font-semibold text-ink">Version History</h3>
              <button onClick={() => setShowVersionsModal(false)} className="text-ink-muted hover:text-ink"><X className="w-4 h-4" /></button>
            </div>
            <div className="space-y-2 max-h-72 overflow-y-auto">
              {versions.map((v) => (
                <div key={v.version_number} className="flex items-center justify-between gap-2 p-2.5 rounded-lg border border-line text-xs">
                  <div>
                    <p className="font-semibold text-ink">v{v.version_number} — {v.change_summary}</p>
                    <p className="text-[11px] text-ink-muted">{new Date(v.created_at).toLocaleString()}</p>
                  </div>
                  {canEdit && v.version_number !== detail.dashboard.current_version && (
                    <button onClick={() => restoreVersion(v.version_number)} className="dv-btn-secondary py-1 px-2 text-xs">
                      <RotateCcw className="w-3 h-3" /> Restore
                    </button>
                  )}
                </div>
              ))}
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
