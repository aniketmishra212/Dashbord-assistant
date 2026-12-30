import React, { useCallback, useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  CheckCircle2,
  Database,
  FileSpreadsheet,
  Globe,
  Loader2,
  Sheet,
  UploadCloud,
  XCircle,
} from 'lucide-react';
import { apiFetch, formatBytes } from '../lib/api';
import { useToast } from '../context/ToastContext';
import type { AnalysisJob } from '../types';

type Tab = 'upload' | 'sql' | 'rest' | 'sheets';

export const UploadPage: React.FC = () => {
  const [tab, setTab] = useState<Tab>('upload');
  const [files, setFiles] = useState<File[]>([]);
  const [dragActive, setDragActive] = useState(false);
  const [dsName, setDsName] = useState('');
  const [mergeCsvs, setMergeCsvs] = useState(false);
  const [allSheets, setAllSheets] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [trackedJobId, setTrackedJobId] = useState<string | null>(null);
  const [trackedJob, setTrackedJob] = useState<AnalysisJob | null>(null);

  // SQL Connector state
  const [sqlName, setSqlName] = useState('');
  const [sqlDialect, setSqlDialect] = useState<'postgresql' | 'mysql' | 'sqlite'>('postgresql');
  const [sqlUrl, setSqlUrl] = useState('');
  const [sqlTable, setSqlTable] = useState('');

  // REST Connector state
  const [restName, setRestName] = useState('');
  const [restUrl, setRestUrl] = useState('');
  const [restPath, setRestPath] = useState('');

  const [sheetsInfo, setSheetsInfo] = useState<{ message: string; requires: string[] } | null>(null);

  const { notify } = useToast();
  const navigate = useNavigate();

  useEffect(() => {
    if (tab === 'sheets' && !sheetsInfo) {
      apiFetch('/datasets/connectors/google-sheets/status').then(setSheetsInfo).catch(() => {});
    }
  }, [tab, sheetsInfo]);

  useEffect(() => {
    if (!trackedJobId) return;
    let cancelled = false;
    const poll = async () => {
      try {
        const j = await apiFetch<AnalysisJob>(`/datasets/jobs/${trackedJobId}`);
        if (cancelled) return;
        setTrackedJob(j);
        if (j.status === 'completed' && j.dashboard_id) {
          notify('Dashboard generated successfully!', 'success');
          setTimeout(() => navigate(`/dashboards/${j.dashboard_id}`), 500);
        } else if (j.status === 'failed' || j.status === 'cancelled') {
          notify(j.error_message || 'Processing stopped', 'error');
        }
      } catch {
        // ignore transient poll error
      }
    };
    poll();
    const timer = setInterval(poll, 1200);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [trackedJobId, navigate, notify]);

  const onDrop = useCallback((e: React.DragEvent) => {
    e.preventDefault();
    setDragActive(false);
    const dropped = Array.from(e.dataTransfer.files || []);
    if (dropped.length) setFiles((prev) => [...prev, ...dropped].slice(0, 10));
  }, []);

  const handleUpload = async (e: React.FormEvent) => {
    e.preventDefault();
    if (files.length === 0) return;
    setSubmitting(true);
    try {
      const fd = new FormData();
      files.forEach((f) => fd.append('files', f));
      if (dsName.trim()) fd.append('name', dsName.trim());
      fd.append('auto_generate_dashboard', 'true');
      fd.append('merge_csvs', String(mergeCsvs));
      fd.append('all_sheets', String(allSheets));
      const res = await apiFetch('/datasets/upload', { method: 'POST', body: fd });
      const firstJobId = res.items?.[0]?.job_id;
      if (firstJobId) {
        setTrackedJobId(firstJobId);
        notify('Upload accepted! Analyzing your data...', 'success');
      } else {
        navigate('/datasets');
      }
    } catch (err: any) {
      notify(err.message || 'Upload failed', 'error');
    } finally {
      setSubmitting(false);
    }
  };

  const handleSqlImport = async (e: React.FormEvent) => {
    e.preventDefault();
    setSubmitting(true);
    try {
      const res = await apiFetch('/datasets/connectors/sql', {
        method: 'POST',
        body: JSON.stringify({ name: sqlName, dialect: sqlDialect, connection_url: sqlUrl, table_name: sqlTable }),
      });
      setTrackedJobId(res.job_id);
      notify('SQL table imported! Generating dashboard...', 'success');
    } catch (err: any) {
      notify(err.message || 'SQL import failed', 'error');
    } finally {
      setSubmitting(false);
    }
  };

  const handleRestImport = async (e: React.FormEvent) => {
    e.preventDefault();
    setSubmitting(true);
    try {
      const res = await apiFetch('/datasets/connectors/rest', {
        method: 'POST',
        body: JSON.stringify({ name: restName, url: restUrl, json_path: restPath || null }),
      });
      setTrackedJobId(res.job_id);
      notify('REST data imported! Generating dashboard...', 'success');
    } catch (err: any) {
      notify(err.message || 'REST import failed', 'error');
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="max-w-3xl mx-auto space-y-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight text-ink">Upload & Connect Data</h1>
        <p className="text-sm text-ink-muted mt-0.5">
          Supported: CSV, TSV, XLSX, XLS, JSON, NDJSON, multi-sheet Excel, multi-CSV merge, SQL & REST APIs
        </p>
      </div>

      {/* Live Processing Progress */}
      {trackedJob && (
        <div className="dv-card p-5 space-y-3 border-brand-500/40">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2 text-sm font-semibold text-ink">
              {trackedJob.status === 'completed' && <CheckCircle2 className="w-4 h-4 text-emerald-500" />}
              {trackedJob.status === 'failed' && <XCircle className="w-4 h-4 text-rose-500" />}
              {(trackedJob.status === 'queued' || trackedJob.status === 'running') && <Loader2 className="w-4 h-4 animate-spin text-brand-500" />}
              <span>{trackedJob.current_step}</span>
            </div>
            <span className="font-mono text-xs text-ink-muted">{trackedJob.progress_pct}%</span>
          </div>
          <div className="h-2 rounded-full bg-surface-muted overflow-hidden">
            <div className="h-full bg-brand-500 transition-all duration-300" style={{ width: `${trackedJob.progress_pct}%` }} />
          </div>
          {trackedJob.error_message && <p className="text-xs text-rose-400">{trackedJob.error_message}</p>}
          {trackedJob.status === 'completed' && trackedJob.dashboard_id && (
            <button onClick={() => navigate(`/dashboards/${trackedJob.dashboard_id}`)} className="dv-btn-primary text-xs">
              Open generated dashboard
            </button>
          )}
        </div>
      )}

      {/* Tabs */}
      <div className="flex gap-1 border-b border-line">
        {[
          { id: 'upload', label: 'File Upload', icon: UploadCloud },
          { id: 'sql', label: 'SQL Database', icon: Database },
          { id: 'rest', label: 'REST API', icon: Globe },
          { id: 'sheets', label: 'Google Sheets', icon: Sheet },
        ].map(({ id, label, icon: Icon }) => (
          <button
            key={id}
            onClick={() => setTab(id as Tab)}
            className={`flex items-center gap-2 px-4 py-2.5 text-xs font-medium border-b-2 transition-colors ${
              tab === id ? 'border-brand-500 text-brand-500' : 'border-transparent text-ink-muted hover:text-ink'
            }`}
          >
            <Icon className="w-3.5 h-3.5" /> {label}
          </button>
        ))}
      </div>

      {/* Tab Content */}
      {tab === 'upload' && (
        <form onSubmit={handleUpload} className="dv-card p-6 space-y-5">
          <div
            onDragOver={(e) => { e.preventDefault(); setDragActive(true); }}
            onDragLeave={() => setDragActive(false)}
            onDrop={onDrop}
            className={`border-2 border-dashed rounded-xl p-10 text-center transition-colors ${
              dragActive ? 'border-brand-500 bg-brand-600/5' : 'border-line hover:border-slate-500/50'
            }`}
          >
            <UploadCloud className="w-9 h-9 mx-auto text-brand-500 mb-3" />
            <p className="text-sm font-medium text-ink">Drag & drop files here, or click to browse</p>
            <p className="text-xs text-ink-muted mt-1">CSV, XLSX, XLS, JSON, NDJSON (up to 100 MB per file)</p>
            <label className="dv-btn-secondary mt-4 cursor-pointer">
              Select files
              <input
                type="file"
                multiple
                accept=".csv,.tsv,.txt,.xlsx,.xlsm,.xls,.json,.ndjson,.jsonl"
                className="hidden"
                onChange={(e) => {
                  const picked = Array.from(e.target.files || []);
                  if (picked.length) setFiles((prev) => [...prev, ...picked].slice(0, 10));
                }}
              />
            </label>
          </div>

          {files.length > 0 && (
            <div className="space-y-2">
              {files.map((f, i) => (
                <div key={i} className="flex items-center justify-between text-xs p-2.5 rounded-lg bg-surface-muted/60 border border-line">
                  <div className="flex items-center gap-2 min-w-0">
                    <FileSpreadsheet className="w-4 h-4 text-emerald-500 shrink-0" />
                    <span className="truncate font-medium text-ink">{f.name}</span>
                    <span className="text-ink-muted shrink-0">({formatBytes(f.size)})</span>
                  </div>
                  <button type="button" onClick={() => setFiles((prev) => prev.filter((_, idx) => idx !== i))} className="text-ink-muted hover:text-rose-400">
                    Remove
                  </button>
                </div>
              ))}
            </div>
          )}

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            <div>
              <label className="text-xs font-medium text-ink-secondary">Dataset name (optional)</label>
              <input value={dsName} onChange={(e) => setDsName(e.target.value)} placeholder="Auto-detected from filename" className="dv-input mt-1" />
            </div>
            <div className="flex flex-col justify-end gap-2 text-xs text-ink-secondary">
              <label className="flex items-center gap-2 cursor-pointer">
                <input type="checkbox" checked={allSheets} onChange={(e) => setAllSheets(e.target.checked)} className="rounded" />
                Extract all sheets from Excel workbooks
              </label>
              {files.length > 1 && (
                <label className="flex items-center gap-2 cursor-pointer">
                  <input type="checkbox" checked={mergeCsvs} onChange={(e) => setMergeCsvs(e.target.checked)} className="rounded" />
                  Merge multiple CSV files into one dataset
                </label>
              )}
            </div>
          </div>

          <button type="submit" disabled={files.length === 0 || submitting} className="dv-btn-primary w-full py-2.5">
            {submitting ? 'Uploading & validating...' : 'Upload & auto-generate dashboard'}
          </button>
        </form>
      )}

      {tab === 'sql' && (
        <form onSubmit={handleSqlImport} className="dv-card p-6 space-y-4">
          <p className="text-xs text-ink-muted">
            Connections execute strictly in read-only mode with row limits and encrypted credential storage.
          </p>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            <div>
              <label className="text-xs text-ink-secondary">Dataset name</label>
              <input required value={sqlName} onChange={(e) => setSqlName(e.target.value)} placeholder="Production Orders" className="dv-input mt-1" />
            </div>
            <div>
              <label className="text-xs text-ink-secondary">Dialect</label>
              <select value={sqlDialect} onChange={(e) => setSqlDialect(e.target.value as any)} className="dv-input mt-1">
                <option value="postgresql">PostgreSQL</option>
                <option value="mysql">MySQL</option>
                <option value="sqlite">SQLite (dev only)</option>
              </select>
            </div>
          </div>
          <div>
            <label className="text-xs text-ink-secondary">Read-only Connection URL</label>
            <input required value={sqlUrl} onChange={(e) => setSqlUrl(e.target.value)} placeholder="postgresql+psycopg://readonly_user:pass@host:5432/db" className="dv-input mt-1 font-mono text-xs" />
          </div>
          <div>
            <label className="text-xs text-ink-secondary">Table name</label>
            <input required value={sqlTable} onChange={(e) => setSqlTable(e.target.value)} placeholder="orders" className="dv-input mt-1 font-mono text-xs" />
          </div>
          <button type="submit" disabled={submitting} className="dv-btn-primary w-full">
            {submitting ? 'Connecting...' : 'Import read-only table & build dashboard'}
          </button>
        </form>
      )}

      {tab === 'rest' && (
        <form onSubmit={handleRestImport} className="dv-card p-6 space-y-4">
          <p className="text-xs text-ink-muted">
            Protected with SSRF IP validation (internal/metadata addresses are blocked) and a 25 MB response limit.
          </p>
          <div>
            <label className="text-xs text-ink-secondary">Dataset name</label>
            <input required value={restName} onChange={(e) => setRestName(e.target.value)} placeholder="Public Sales API" className="dv-input mt-1" />
          </div>
          <div>
            <label className="text-xs text-ink-secondary">HTTPS GET URL</label>
            <input required type="url" value={restUrl} onChange={(e) => setRestUrl(e.target.value)} placeholder="https://api.example.com/v1/records" className="dv-input mt-1 font-mono text-xs" />
          </div>
          <div>
            <label className="text-xs text-ink-secondary">JSON path (optional, e.g. data.items)</label>
            <input value={restPath} onChange={(e) => setRestPath(e.target.value)} placeholder="data.items" className="dv-input mt-1 font-mono text-xs" />
          </div>
          <button type="submit" disabled={submitting} className="dv-btn-primary w-full">
            {submitting ? 'Fetching...' : 'Fetch API data & build dashboard'}
          </button>
        </form>
      )}

      {tab === 'sheets' && (
        <div className="dv-card p-6 space-y-3">
          <div className="flex items-center gap-2">
            <Sheet className="w-5 h-5 text-emerald-500" />
            <h3 className="text-sm font-semibold text-ink">Google Sheets Integration (Future-Ready)</h3>
          </div>
          <p className="text-xs text-ink-muted leading-relaxed">
            {sheetsInfo?.message || 'Google Sheets OAuth integration interface is ready. Export your sheet as CSV/XLSX today or configure OAuth credentials.'}
          </p>
          {sheetsInfo?.requires && (
            <p className="text-[11px] font-mono text-ink-secondary">
              Required env vars: {sheetsInfo.requires.join(', ')}
            </p>
          )}
        </div>
      )}
    </div>
  );
};
