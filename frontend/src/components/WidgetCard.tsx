import React, { useEffect, useRef, useState } from 'react';
import {
  AlertTriangle,
  ArrowDownRight,
  ArrowUpRight,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Download,
  Info,
  Maximize2,
  Minimize2,
  MoveLeft,
  MoveRight,
  ShieldCheck,
  Sparkles,
  Trash2,
} from 'lucide-react';
import { apiFetch, formatMetricValue } from '../lib/api';
import type { DashboardWidget, FilterCondition, InsightItem, WidgetType } from '../types';
import { EChartView, type EChartViewHandle } from './EChartView';

interface WidgetCardProps {
  dashboardId: string;
  widget: DashboardWidget;
  globalFilters: FilterCondition[];
  dateColumn?: string | null;
  dateStart?: string;
  dateEnd?: string;
  drillFilter?: { column: string; value: string } | null;
  insights: InsightItem[];
  quality: {
    score: number | null;
    missing_cell_count: number;
    missing_ratio: number;
    duplicate_row_count: number;
    duplicate_ratio: number;
    issues: Array<{ severity: string; column: string | null; type: string; message: string }>;
    suggestions: Array<{ column: string | null; action: string; description: string }>;
  };
  isDark: boolean;
  editMode: boolean;
  onDrillDown?: (column: string, value: string) => void;
  onChangeType?: (widgetId: string, newType: WidgetType) => void;
  onResize?: (widgetId: string, newWidth: number) => void;
  onMove?: (widgetId: string, dir: 'left' | 'right') => void;
  onDelete?: (widgetId: string) => void;
  onCleanAction?: (action: string, column: string | null) => void;
}

const CHART_TYPE_SWITCH: WidgetType[] = ['bar', 'line', 'area', 'pie', 'donut', 'geo'];

export const WidgetCard: React.FC<WidgetCardProps> = ({
  dashboardId,
  widget,
  globalFilters,
  dateColumn,
  dateStart,
  dateEnd,
  drillFilter,
  insights,
  quality,
  isDark,
  editMode,
  onDrillDown,
  onChangeType,
  onResize,
  onMove,
  onDelete,
  onCleanAction,
}) => {
  const [data, setData] = useState<any>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [page, setPage] = useState(1);
  const chartRef = useRef<EChartViewHandle>(null);

  const isMeta = widget.widget_type === 'insight' || widget.widget_type === 'quality';

  useEffect(() => {
    if (isMeta) {
      setLoading(false);
      return;
    }
    let active = true;
    setLoading(true);
    setError(null);
    apiFetch(`/dashboards/${dashboardId}/widgets/${widget.id}/data?page=${page}&page_size=25`, {
      method: 'POST',
      body: JSON.stringify({
        global_filters: globalFilters,
        date_column: dateColumn || undefined,
        date_start: dateStart || undefined,
        date_end: dateEnd || undefined,
        drill_column: drillFilter?.column || undefined,
        drill_value: drillFilter?.value || undefined,
      }),
    })
      .then((res) => {
        if (active) setData(res);
      })
      .catch((err) => {
        if (active) setError(err.message || 'Failed to load data');
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [dashboardId, widget.id, widget.query_spec, globalFilters, dateColumn, dateStart, dateEnd, drillFilter, page, isMeta]);

  const spanClass =
    widget.grid_w >= 11
      ? 'lg:col-span-12'
      : widget.grid_w >= 8
      ? 'lg:col-span-8'
      : widget.grid_w >= 7
      ? 'lg:col-span-7'
      : widget.grid_w >= 6
      ? 'lg:col-span-6'
      : widget.grid_w >= 5
      ? 'lg:col-span-5'
      : widget.grid_w >= 4
      ? 'lg:col-span-4'
      : 'lg:col-span-3';

  const canSwitchChart = ['bar', 'line', 'area', 'pie', 'donut', 'geo'].includes(widget.widget_type);

  // KPI Card
  if (widget.widget_type === 'kpi') {
    const val = data?.value;
    const fmt = widget.query_spec.value_format || 'compact';
    const delta = data?.delta_pct;
    return (
      <div className={`col-span-12 sm:col-span-6 ${spanClass} dv-card p-4 flex flex-col justify-between relative`}>
        <div className="flex items-start justify-between gap-2">
          <div className="min-w-0">
            <p className="text-xs font-medium text-ink-muted truncate">{widget.title}</p>
            {loading ? (
              <div className="h-8 w-28 mt-2 rounded bg-surface-muted animate-pulse" />
            ) : error ? (
              <p className="text-xs text-rose-400 mt-2">{error}</p>
            ) : (
              <div className="flex items-baseline gap-2 mt-1.5">
                <span className="text-2xl font-semibold tracking-tight text-ink tabular-nums">
                  {formatMetricValue(val, fmt)}
                  {data?.suffix ? <span className="text-sm font-normal text-ink-muted">{data.suffix}</span> : null}
                </span>
              </div>
            )}
          </div>
          {typeof delta === 'number' && !loading && (
            <span
              className={`inline-flex items-center gap-0.5 text-xs font-medium px-2 py-0.5 rounded-full ${
                delta >= 0
                  ? 'bg-emerald-500/10 text-emerald-500'
                  : 'bg-rose-500/10 text-rose-500'
              }`}
            >
              {delta >= 0 ? <ArrowUpRight className="w-3 h-3" /> : <ArrowDownRight className="w-3 h-3" />}
              {Math.abs(delta).toFixed(1)}%
            </span>
          )}
        </div>
        <div className="flex items-center justify-between mt-3">
          <span className="text-[11px] text-ink-muted truncate">{widget.subtitle || 'Calculated via DuckDB'}</span>
          {editMode && onDelete && (
            <button onClick={() => onDelete(widget.id)} className="text-ink-muted hover:text-rose-500 p-1 rounded">
              <Trash2 className="w-3.5 h-3.5" />
            </button>
          )}
        </div>
      </div>
    );
  }

  return (
    <div className={`col-span-12 ${spanClass} dv-card p-4 flex flex-col min-h-[290px]`}>
      {/* Header */}
      <div className="flex items-start justify-between gap-3 mb-3">
        <div className="min-w-0">
          <h3 className="text-sm font-semibold text-ink truncate">{widget.title}</h3>
          {widget.subtitle && <p className="text-xs text-ink-muted truncate mt-0.5">{widget.subtitle}</p>}
        </div>
        <div className="flex items-center gap-1 shrink-0">
          {!isMeta && widget.widget_type !== 'table' && (
            <button
              title="Export chart as PNG"
              onClick={() => chartRef.current?.exportPng(widget.title)}
              className="p-1.5 rounded-md text-ink-muted hover:text-ink hover:bg-surface-muted transition-colors"
            >
              <Download className="w-3.5 h-3.5" />
            </button>
          )}
          {editMode && (
            <>
              {canSwitchChart && onChangeType && (
                <select
                  aria-label="Change chart type"
                  value={widget.widget_type}
                  onChange={(e) => onChangeType(widget.id, e.target.value as WidgetType)}
                  className="text-xs bg-surface-muted border border-line rounded-md px-1.5 py-1 text-ink"
                >
                  {CHART_TYPE_SWITCH.map((t) => (
                    <option key={t} value={t}>
                      {t}
                    </option>
                  ))}
                </select>
              )}
              {onMove && (
                <>
                  <button title="Move earlier" onClick={() => onMove(widget.id, 'left')} className="p-1 rounded text-ink-muted hover:text-ink hover:bg-surface-muted">
                    <MoveLeft className="w-3.5 h-3.5" />
                  </button>
                  <button title="Move later" onClick={() => onMove(widget.id, 'right')} className="p-1 rounded text-ink-muted hover:text-ink hover:bg-surface-muted">
                    <MoveRight className="w-3.5 h-3.5" />
                  </button>
                </>
              )}
              {onResize && (
                <button
                  title={widget.grid_w >= 8 ? 'Shrink widget' : 'Expand widget'}
                  onClick={() => onResize(widget.id, widget.grid_w >= 12 ? 6 : widget.grid_w >= 8 ? 12 : widget.grid_w >= 6 ? 8 : 6)}
                  className="p-1 rounded text-ink-muted hover:text-ink hover:bg-surface-muted"
                >
                  {widget.grid_w >= 10 ? <Minimize2 className="w-3.5 h-3.5" /> : <Maximize2 className="w-3.5 h-3.5" />}
                </button>
              )}
              {onDelete && (
                <button title="Remove widget" onClick={() => onDelete(widget.id)} className="p-1 rounded text-ink-muted hover:text-rose-500 hover:bg-rose-500/10">
                  <Trash2 className="w-3.5 h-3.5" />
                </button>
              )}
            </>
          )}
        </div>
      </div>

      {/* Body */}
      <div className="flex-1 flex flex-col min-h-0">
        {widget.widget_type === 'insight' ? (
          <div className="space-y-2.5 overflow-y-auto max-h-[300px] pr-1">
            {insights.length === 0 ? (
              <p className="text-xs text-ink-muted py-6 text-center">No insights generated yet.</p>
            ) : (
              insights.map((ins) => (
                <div key={ins.id} className="rounded-lg border border-line bg-surface/60 p-3">
                  <div className="flex items-start justify-between gap-2">
                    <div className="flex items-center gap-1.5 text-xs font-semibold text-ink">
                      {ins.severity === 'positive' && <CheckCircle2 className="w-3.5 h-3.5 text-emerald-500 shrink-0" />}
                      {ins.severity === 'warning' && <AlertTriangle className="w-3.5 h-3.5 text-amber-500 shrink-0" />}
                      {ins.severity === 'critical' && <AlertTriangle className="w-3.5 h-3.5 text-rose-500 shrink-0" />}
                      {ins.severity === 'info' && <Info className="w-3.5 h-3.5 text-brand-500 shrink-0" />}
                      <span>{ins.title}</span>
                    </div>
                    <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-surface-muted text-ink-muted shrink-0 flex items-center gap-1">
                      <Sparkles className="w-2.5 h-2.5" />
                      {ins.provider === 'groq' ? 'Groq AI' : 'Verified Calc'}
                    </span>
                  </div>
                  <p className="text-xs text-ink-secondary mt-1.5 leading-relaxed">{ins.explanation}</p>
                </div>
              ))
            )}
          </div>
        ) : widget.widget_type === 'quality' ? (
          <div className="flex flex-col gap-3 overflow-y-auto max-h-[300px] pr-1">
            <div className="flex items-center justify-between rounded-lg bg-surface-muted/60 p-3 border border-line">
              <div className="flex items-center gap-2">
                <ShieldCheck className="w-5 h-5 text-emerald-500" />
                <div>
                  <p className="text-xs text-ink-muted">Overall Quality</p>
                  <p className="text-lg font-semibold text-ink tabular-nums">
                    {quality.score !== null ? `${quality.score}/100` : '—'}
                  </p>
                </div>
              </div>
              <div className="text-right text-[11px] text-ink-muted space-y-0.5">
                <p>Missing: {(quality.missing_ratio * 100).toFixed(1)}%</p>
                <p>Duplicates: {quality.duplicate_row_count.toLocaleString()}</p>
              </div>
            </div>
            {quality.suggestions.length > 0 ? (
              <div className="space-y-2">
                <p className="text-[11px] font-medium text-ink-muted uppercase tracking-wide">Recommended Cleaning</p>
                {quality.suggestions.slice(0, 4).map((s, idx) => (
                  <div key={idx} className="flex items-start justify-between gap-2 text-xs rounded-lg border border-line p-2.5">
                    <span className="text-ink-secondary leading-snug">{s.description}</span>
                    {onCleanAction && (
                      <button
                        onClick={() => onCleanAction(s.action, s.column)}
                        className="shrink-0 text-[11px] font-medium text-brand-500 hover:text-brand-600"
                      >
                        Apply
                      </button>
                    )}
                  </div>
                ))}
              </div>
            ) : (
              <p className="text-xs text-emerald-500/90 flex items-center gap-1.5">
                <CheckCircle2 className="w-3.5 h-3.5" /> Dataset looks clean and well-structured.
              </p>
            )}
          </div>
        ) : loading ? (
          <div className="flex-1 flex items-center justify-center">
            <div className="w-full h-48 rounded-lg bg-surface-muted/60 animate-pulse" />
          </div>
        ) : error ? (
          <div className="flex-1 flex items-center justify-center text-xs text-rose-400">{error}</div>
        ) : widget.widget_type === 'table' ? (
          <div className="flex flex-col flex-1 min-h-0">
            <div className="overflow-x-auto border border-line rounded-lg flex-1">
              <table className="w-full text-xs text-left">
                <thead className="bg-surface-muted/70 text-ink-muted uppercase text-[10px] tracking-wider">
                  <tr>
                    {(data?.columns || []).map((col: string) => (
                      <th key={col} className="px-3 py-2 font-medium whitespace-nowrap border-b border-line">
                        {col}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody className="divide-y divide-line">
                  {(data?.rows || []).map((row: any[], ri: number) => (
                    <tr key={ri} className="hover:bg-surface-muted/40 transition-colors">
                      {row.map((cell, ci) => (
                        <td key={ci} className="px-3 py-2 whitespace-nowrap text-ink-secondary font-mono text-[11px]">
                          {cell === null || cell === undefined ? <span className="text-ink-muted italic">null</span> : String(cell)}
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className="flex items-center justify-between mt-2.5 text-xs text-ink-muted">
              <span>
                Page {page} • {(data?.total_rows ?? 0).toLocaleString()} total rows
              </span>
              <div className="flex items-center gap-1">
                <button
                  disabled={page <= 1}
                  onClick={() => setPage((p) => Math.max(1, p - 1))}
                  className="p-1 rounded border border-line disabled:opacity-40 hover:bg-surface-muted"
                >
                  <ChevronLeft className="w-3.5 h-3.5" />
                </button>
                <button
                  disabled={page * 25 >= (data?.total_rows ?? 0)}
                  onClick={() => setPage((p) => p + 1)}
                  className="p-1 rounded border border-line disabled:opacity-40 hover:bg-surface-muted"
                >
                  <ChevronRight className="w-3.5 h-3.5" />
                </button>
              </div>
            </div>
          </div>
        ) : (
          <div className="flex-1 min-h-[220px]">
            <EChartView
              ref={chartRef}
              widgetType={widget.widget_type}
              data={data}
              isDark={isDark}
              valueFormat={widget.query_spec.value_format || 'compact'}
              horizontal={Boolean(widget.chart_config?.horizontal)}
              onPointClick={
                onDrillDown && widget.query_spec.dimension && widget.query_spec.mode === 'aggregate'
                  ? (lbl) => onDrillDown(widget.query_spec.dimension!, lbl)
                  : undefined
              }
            />
          </div>
        )}
      </div>
    </div>
  );
};
