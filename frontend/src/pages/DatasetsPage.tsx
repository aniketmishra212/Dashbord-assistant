import React, { useCallback, useEffect, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import {
  CheckCircle2,
  Database,
  Download,
  Loader2,
  ShieldAlert,
  Sparkles,
  Trash2,
  UploadCloud,
  XCircle,
} from 'lucide-react';
import { apiFetch, downloadFile, formatBytes } from '../lib/api';
import { useToast } from '../context/ToastContext';
import type { AnalysisJob, Dataset, DatasetColumn } from '../types';

export const DatasetsPage: React.FC = () => {
  const [datasets, setDatasets] = useState<Dataset[]>([]);
  const [jobs, setJobs] = useState<AnalysisJob[]>([]);
  const [selected, setSelected] = useState<{ dataset: Dataset; columns: DatasetColumn[]; profile: any } | null>(null);
  const [loading, setLoading] = useState(true);
  const { notify } = useToast();
  const navigate = useNavigate();

  const load = useCallback(async () => {
    try {
      const [ds, jb] = await Promise.all([
        apiFetch<Dataset[]>('/datasets'),
        apiFetch<AnalysisJob[]>('/datasets/jobs'),
      ]);
      setDatasets(ds);
      setJobs(jb);
    } catch (err: any) {
      notify(err.message || 'Failed to load datasets', 'error');
    } finally {
      setLoading(false);
    }
  }, [notify]);

  useEffect(() => {
    load();
    const t = setInterval(load, 5000);
    return () => clearInterval(t);
  }, [load]);

  const inspect = async (dsId: string) => {
    const res = await apiFetch(`/datasets/${dsId}`);
    setSelected(res);
  };

  const generateDashboard = async (dsId: string) => {
    try {
      const dash = await apiFetch(`/dashboards/auto-generate/${dsId}`, { method: 'POST' });
      notify('New dashboard generated!', 'success');
      navigate(`/dashboards/${dash.id}`);
    } catch (err: any) {
      notify(err.message || 'Could not generate dashboard', 'error');
    }
  };

  const handleDelete = async (ds: Dataset) => {
    if (!confirm(`Delete dataset "${ds.name}" and its linked dashboards?`)) return;
    try {
      await apiFetch(`/datasets/${ds.id}`, { method: 'DELETE' });
      notify('Dataset deleted', 'success');
      if (selected?.dataset.id === ds.id) setSelected(null);
      load();
    } catch (err: any) {
      notify(err.message || 'Delete failed', 'error');
    }
  };

  const cancelJob = async (jobId: string) => {
    await apiFetch(`/datasets/jobs/${jobId}/cancel`, { method: 'POST' });
    notify('Cancellation requested', 'info');
    load();
  };

  const activeJobs = jobs.filter((j) => j.status === 'queued' || j.status === 'running');

  return (
    <div className="space-y-6">
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-ink">Datasets</h1>
          <p className="text-sm text-ink-muted mt-0.5">Manage uploaded files, Parquet profiles, quality checks, and exports</p>
        </div>
        <Link to="/upload" className="dv-btn-primary">
          <UploadCloud className="w-4 h-4" /> Upload dataset
        </Link>
      </div>

      {/* Active Jobs */}
      {activeJobs.length > 0 && (
        <div className="dv-card p-4 space-y-3 border-brand-500/30">
          <h2 className="text-xs font-semibold uppercase tracking-wider text-brand-500 flex items-center gap-1.5">
            <Loader2 className="w-3.5 h-3.5 animate-spin" /> Active Background Jobs ({activeJobs.length})
          </h2>
          {activeJobs.map((j) => (
            <div key={j.id} className="space-y-1.5">
              <div className="flex items-center justify-between text-xs">
                <span className="text-ink font-medium">{j.current_step}</span>
                <div className="flex items-center gap-2">
                  <span className="font-mono text-ink-muted">{j.progress_pct}%</span>
                  <button onClick={() => cancelJob(j.id)} className="text-rose-400 hover:underline">Cancel</button>
                </div>
              </div>
              <div className="h-1.5 rounded-full bg-surface-muted overflow-hidden">
                <div className="h-full bg-brand-500 transition-all duration-300" style={{ width: `${j.progress_pct}%` }} />
              </div>
            </div>
          ))}
        </div>
      )}

      {/* Table */}
      <div className="dv-card overflow-hidden">
        {loading ? (
          <div className="p-8 text-center text-sm text-ink-muted">Loading datasets...</div>
        ) : datasets.length === 0 ? (
          <div className="p-12 text-center space-y-3">
            <Database className="w-8 h-8 mx-auto text-ink-muted/40" />
            <p className="text-sm text-ink-muted">No datasets uploaded yet.</p>
            <Link to="/upload" className="dv-btn-primary">Upload your first file</Link>
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-xs text-left">
              <thead className="bg-surface-muted/70 text-ink-muted uppercase text-[10px] tracking-wider">
                <tr>
                  <th className="px-4 py-3">Dataset</th>
                  <th className="px-4 py-3">Format</th>
                  <th className="px-4 py-3">Domain</th>
                  <th className="px-4 py-3">Shape</th>
                  <th className="px-4 py-3">Quality</th>
                  <th className="px-4 py-3">Status</th>
                  <th className="px-4 py-3 text-right">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-line">
                {datasets.map((d) => (
                  <tr key={d.id} className="hover:bg-surface-muted/30">
                    <td className="px-4 py-3">
                      <button onClick={() => inspect(d.id)} className="font-medium text-ink hover:text-brand-500 text-left">
                        {d.name}
                      </button>
                      <div className="text-[11px] text-ink-muted flex items-center gap-1.5">
                        {formatBytes(d.file_size_bytes)}
                        {d.is_sensitive_flagged && (
                          <span className="text-amber-500 flex items-center gap-0.5"><ShieldAlert className="w-3 h-3" /> PII</span>
                        )}
                      </div>
                    </td>
                    <td className="px-4 py-3 uppercase font-mono text-ink-secondary">{d.file_format}</td>
                    <td className="px-4 py-3"><span className="dv-badge">{d.detected_domain || '—'}</span></td>
                    <td className="px-4 py-3 font-mono text-ink-secondary">{d.row_count.toLocaleString()} × {d.column_count}</td>
                    <td className="px-4 py-3 font-mono">{d.quality_score !== null ? `${d.quality_score}/100` : '—'}</td>
                    <td className="px-4 py-3">
                      <span className={`inline-flex items-center gap-1 font-medium ${
                        d.status === 'ready' ? 'text-emerald-500' : d.status === 'failed' ? 'text-rose-500' : 'text-amber-500'
                      }`}>
                        {d.status === 'ready' && <CheckCircle2 className="w-3.5 h-3.5" />}
                        {d.status === 'failed' && <XCircle className="w-3.5 h-3.5" />}
                        {(d.status === 'pending' || d.status === 'processing') && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
                        {d.status}
                      </span>
                    </td>
                    <td className="px-4 py-3 text-right whitespace-nowrap space-x-1">
                      {d.status === 'ready' && (
                        <>
                          <button title="Auto-generate new dashboard" onClick={() => generateDashboard(d.id)} className="dv-btn-ghost py-1 px-2 text-xs">
                            <Sparkles className="w-3.5 h-3.5 text-emerald-500" />
                          </button>
                          <button title="Export CSV" onClick={() => downloadFile(`/datasets/${d.id}/export/csv`, `${d.name}.csv`)} className="dv-btn-ghost py-1 px-2 text-xs">
                            <Download className="w-3.5 h-3.5" /> CSV
                          </button>
                          <button title="Export XLSX" onClick={() => downloadFile(`/datasets/${d.id}/export/xlsx`, `${d.name}.xlsx`)} className="dv-btn-ghost py-1 px-2 text-xs">
                            XLSX
                          </button>
                        </>
                      )}
                      <button title="Delete dataset" onClick={() => handleDelete(d)} className="dv-btn-ghost py-1 px-2 text-xs text-rose-400">
                        <Trash2 className="w-3.5 h-3.5" />
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {/* Schema & Profile Inspector Modal */}
      {selected && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/60">
          <div className="dv-card p-6 max-w-3xl w-full max-h-[85vh] overflow-y-auto space-y-4">
            <div className="flex items-start justify-between">
              <div>
                <h2 className="text-lg font-semibold text-ink">{selected.dataset.name}</h2>
                <p className="text-xs text-ink-muted">
                  Domain: {selected.dataset.detected_domain || 'Unknown'} • Encoding: {selected.dataset.encoding || 'N/A'} • Quality: {selected.dataset.quality_score}/100
                </p>
              </div>
              <button onClick={() => setSelected(null)} className="dv-btn-secondary py-1 px-2.5 text-xs">Close</button>
            </div>
            <div className="overflow-x-auto border border-line rounded-lg">
              <table className="w-full text-xs text-left">
                <thead className="bg-surface-muted/70 text-ink-muted uppercase text-[10px]">
                  <tr>
                    <th className="px-3 py-2">Column</th>
                    <th className="px-3 py-2">Semantic Type</th>
                    <th className="px-3 py-2">Null %</th>
                    <th className="px-3 py-2">Distinct</th>
                    <th className="px-3 py-2">Flags</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-line">
                  {selected.columns.map((c) => (
                    <tr key={c.column_name}>
                      <td className="px-3 py-2 font-mono font-medium text-ink">{c.column_name}</td>
                      <td className="px-3 py-2"><span className="dv-badge">{c.semantic_type}</span></td>
                      <td className="px-3 py-2 font-mono">{((c.null_ratio || 0) * 100).toFixed(1)}%</td>
                      <td className="px-3 py-2 font-mono">{c.distinct_count.toLocaleString()}</td>
                      <td className="px-3 py-2 space-x-1">
                        {c.is_primary_key_candidate && <span className="text-[10px] px-1.5 py-0.5 rounded bg-brand-600/15 text-brand-500">PK</span>}
                        {c.is_foreign_key_candidate && <span className="text-[10px] px-1.5 py-0.5 rounded bg-amber-500/15 text-amber-500">FK</span>}
                        {c.is_sensitive && <span className="text-[10px] px-1.5 py-0.5 rounded bg-rose-500/15 text-rose-400">Sensitive</span>}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
