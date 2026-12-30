import React, { useCallback, useEffect, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import {
  Copy,
  Database,
  LayoutDashboard,
  Plus,
  Search,
  Sparkles,
  Trash2,
  UploadCloud,
} from 'lucide-react';
import { apiFetch } from '../lib/api';
import { useToast } from '../context/ToastContext';
import type { DashboardSummary, Dataset } from '../types';

export const DashboardsPage: React.FC = () => {
  const [dashboards, setDashboards] = useState<DashboardSummary[]>([]);
  const [datasets, setDatasets] = useState<Dataset[]>([]);
  const [loading, setLoading] = useState(true);
  const [search, setSearch] = useState('');
  const [confirmDelete, setConfirmDelete] = useState<DashboardSummary | null>(null);
  const { notify } = useToast();
  const navigate = useNavigate();

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [dList, dsList] = await Promise.all([
        apiFetch<DashboardSummary[]>('/dashboards'),
        apiFetch<Dataset[]>('/datasets'),
      ]);
      setDashboards(dList);
      setDatasets(dsList);
    } catch (err: any) {
      notify(err.message || 'Failed to load dashboards', 'error');
    } finally {
      setLoading(false);
    }
  }, [notify]);

  useEffect(() => {
    load();
  }, [load]);

  const handleDuplicate = async (d: DashboardSummary) => {
    try {
      const copy = await apiFetch<DashboardSummary>(`/dashboards/${d.id}/duplicate`, { method: 'POST' });
      notify('Dashboard duplicated', 'success');
      navigate(`/dashboards/${copy.id}`);
    } catch (err: any) {
      notify(err.message || 'Duplicate failed', 'error');
    }
  };

  const handleDelete = async (d: DashboardSummary) => {
    try {
      await apiFetch(`/dashboards/${d.id}`, { method: 'DELETE' });
      setConfirmDelete(null);
      notify('Dashboard deleted', 'success');
      load();
    } catch (err: any) {
      notify(err.message || 'Delete failed', 'error');
    }
  };

  const filtered = dashboards.filter(
    (d) =>
      d.title.toLowerCase().includes(search.toLowerCase()) ||
      d.category.toLowerCase().includes(search.toLowerCase()) ||
      (d.dataset_name || '').toLowerCase().includes(search.toLowerCase()),
  );

  const readyCount = datasets.filter((d) => d.status === 'ready').length;
  const totalRows = datasets.reduce((acc, d) => acc + (d.row_count || 0), 0);

  return (
    <div className="space-y-6">
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-ink">Dashboards</h1>
          <p className="text-sm text-ink-muted mt-0.5">
            AI-generated and custom interactive business intelligence dashboards
          </p>
        </div>
        <Link to="/upload" className="dv-btn-primary">
          <UploadCloud className="w-4 h-4" />
          Upload dataset
        </Link>
      </div>

      {/* Overview Stats */}
      <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
        <div className="dv-card p-4 flex items-center justify-between">
          <div>
            <p className="text-xs text-ink-muted">Active Dashboards</p>
            <p className="text-2xl font-semibold text-ink tabular-nums mt-1">{dashboards.length}</p>
          </div>
          <div className="p-2.5 rounded-lg bg-brand-600/10 text-brand-500">
            <LayoutDashboard className="w-5 h-5" />
          </div>
        </div>
        <div className="dv-card p-4 flex items-center justify-between">
          <div>
            <p className="text-xs text-ink-muted">Ready Datasets</p>
            <p className="text-2xl font-semibold text-ink tabular-nums mt-1">{readyCount}</p>
          </div>
          <div className="p-2.5 rounded-lg bg-emerald-500/10 text-emerald-500">
            <Database className="w-5 h-5" />
          </div>
        </div>
        <div className="dv-card p-4 flex items-center justify-between">
          <div>
            <p className="text-xs text-ink-muted">Indexed Parquet Rows</p>
            <p className="text-2xl font-semibold text-ink tabular-nums mt-1">{totalRows.toLocaleString()}</p>
          </div>
          <div className="p-2.5 rounded-lg bg-amber-500/10 text-amber-500">
            <Sparkles className="w-5 h-5" />
          </div>
        </div>
      </div>

      {/* Search */}
      {dashboards.length > 0 && (
        <div className="relative max-w-sm">
          <Search className="w-4 h-4 text-ink-muted absolute left-3 top-1/2 -translate-y-1/2" />
          <input
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Search dashboards by title, domain, or dataset..."
            className="dv-input pl-9"
          />
        </div>
      )}

      {/* Content */}
      {loading ? (
        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
          {[1, 2, 3].map((i) => (
            <div key={i} className="dv-card h-44 animate-pulse bg-surface-muted/40" />
          ))}
        </div>
      ) : filtered.length === 0 ? (
        <div className="dv-card p-12 text-center space-y-4">
          <div className="w-12 h-12 rounded-xl bg-brand-600/10 text-brand-500 flex items-center justify-center mx-auto">
            <Plus className="w-6 h-6" />
          </div>
          <div className="space-y-1">
            <h3 className="text-base font-semibold text-ink">
              {dashboards.length === 0 ? 'No dashboards yet' : 'No matching dashboards'}
            </h3>
            <p className="text-sm text-ink-muted max-w-md mx-auto">
              Upload any CSV, Excel, or JSON file and DataVision AI will profile the data, detect its domain, and build an interactive dashboard automatically.
            </p>
          </div>
          <Link to="/upload" className="dv-btn-primary">
            <UploadCloud className="w-4 h-4" />
            Upload your first dataset
          </Link>
        </div>
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
          {filtered.map((d) => (
            <div key={d.id} className="dv-card p-5 flex flex-col justify-between group hover:border-brand-500/40 transition-all">
              <div>
                <div className="flex items-start justify-between gap-2">
                  <span className="dv-badge">{d.category}</span>
                  {d.is_auto_generated && (
                    <span className="text-[10px] font-medium text-emerald-500 flex items-center gap-1">
                      <Sparkles className="w-3 h-3" /> Auto
                    </span>
                  )}
                </div>
                <Link to={`/dashboards/${d.id}`} className="block mt-3">
                  <h3 className="text-base font-semibold text-ink group-hover:text-brand-500 transition-colors line-clamp-1">
                    {d.title}
                  </h3>
                  <p className="text-xs text-ink-muted mt-1 line-clamp-2">
                    {d.description || `Dataset: ${d.dataset_name || 'Connected source'}`}
                  </p>
                </Link>
              </div>
              <div className="flex items-center justify-between pt-4 mt-4 border-t border-line text-xs text-ink-muted">
                <span>{d.widget_count} widgets • v{d.current_version}</span>
                <div className="flex items-center gap-1">
                  <button
                    title="Duplicate dashboard"
                    onClick={() => handleDuplicate(d)}
                    className="p-1.5 rounded hover:bg-surface-muted hover:text-ink"
                  >
                    <Copy className="w-3.5 h-3.5" />
                  </button>
                  <button
                    title="Delete dashboard"
                    onClick={() => setConfirmDelete(d)}
                    className="p-1.5 rounded hover:bg-rose-500/10 hover:text-rose-500"
                  >
                    <Trash2 className="w-3.5 h-3.5" />
                  </button>
                </div>
              </div>
            </div>
          ))}
        </div>
      )}

      {/* Delete Confirmation Modal */}
      {confirmDelete && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/60">
          <div className="dv-card p-6 max-w-sm w-full space-y-4">
            <h3 className="text-base font-semibold text-ink">Delete dashboard?</h3>
            <p className="text-xs text-ink-muted">
              This will permanently remove <b>{confirmDelete.title}</b> and its versions and share links. Your underlying dataset remains safe.
            </p>
            <div className="flex justify-end gap-2">
              <button onClick={() => setConfirmDelete(null)} className="dv-btn-secondary">Cancel</button>
              <button onClick={() => handleDelete(confirmDelete)} className="dv-btn-danger">Delete</button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
