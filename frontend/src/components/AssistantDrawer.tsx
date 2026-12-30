import React, { useState } from 'react';
import { ChevronDown, ChevronUp, Loader2, Send, Sparkles, X } from 'lucide-react';
import { apiFetch } from '../lib/api';
import type { Dataset } from '../types';
import { EChartView } from './EChartView';

interface AssistantMessage {
  id: string;
  question: string;
  answer: string;
  provider: string;
  model_name: string;
  trace: Record<string, any>;
  data: any;
}

interface AssistantDrawerProps {
  open: boolean;
  onClose: () => void;
  datasets: Dataset[];
  defaultDatasetId?: string;
  isDark: boolean;
}

const EXAMPLE_PROMPTS = [
  'What are the top performing categories?',
  'Which month had the highest value?',
  'Show monthly growth trend',
  'What is the average value across records?',
];

export const AssistantDrawer: React.FC<AssistantDrawerProps> = ({ open, onClose, datasets, defaultDatasetId, isDark }) => {
  const readyDatasets = datasets.filter((d) => d.status === 'ready');
  const [selectedId, setSelectedId] = useState(defaultDatasetId || readyDatasets[0]?.id || '');
  const [question, setQuestion] = useState('');
  const [loading, setLoading] = useState(false);
  const [messages, setMessages] = useState<AssistantMessage[]>([]);
  const [openTrace, setOpenTrace] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  if (!open) return null;

  const activeDsId = selectedId && readyDatasets.some((d) => d.id === selectedId) ? selectedId : defaultDatasetId || readyDatasets[0]?.id || '';

  const ask = async (qText?: string) => {
    const q = (qText ?? question).trim();
    if (!q || !activeDsId) return;
    setLoading(true);
    setError(null);
    try {
      const res = await apiFetch('/dashboards/assistant/ask', {
        method: 'POST',
        body: JSON.stringify({ question: q, dataset_id: activeDsId }),
      });
      setMessages((prev) => [{ id: crypto.randomUUID(), ...res }, ...prev]);
      setQuestion('');
    } catch (err: any) {
      setError(err.message || 'Assistant query failed.');
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex justify-end">
      <div className="fixed inset-0 bg-black/50" onClick={onClose} />
      <div className="relative w-full max-w-lg bg-surface-elevated border-l border-line h-full flex flex-col z-10 shadow-2xl">
        <div className="flex items-center justify-between px-4 h-14 border-b border-line">
          <div className="flex items-center gap-2">
            <Sparkles className="w-4 h-4 text-emerald-500" />
            <h2 className="text-sm font-semibold text-ink">Analytics Assistant</h2>
          </div>
          <button onClick={onClose} className="p-1.5 rounded text-ink-muted hover:text-ink">
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="p-4 border-b border-line space-y-2.5">
          <div>
            <label className="text-[11px] font-medium text-ink-muted">Target dataset</label>
            <select
              value={activeDsId}
              onChange={(e) => setSelectedId(e.target.value)}
              className="dv-input mt-1 text-xs"
            >
              {readyDatasets.length === 0 && <option value="">Upload a dataset first</option>}
              {readyDatasets.map((d) => (
                <option key={d.id} value={d.id}>
                  {d.name} ({d.row_count.toLocaleString()} rows)
                </option>
              ))}
            </select>
          </div>
          <div className="flex flex-wrap gap-1.5">
            {EXAMPLE_PROMPTS.map((p) => (
              <button
                key={p}
                onClick={() => ask(p)}
                disabled={!activeDsId || loading}
                className="text-[11px] px-2.5 py-1 rounded-md border border-line bg-surface-muted text-ink-secondary hover:text-ink hover:border-brand-500/40 transition-colors"
              >
                {p}
              </button>
            ))}
          </div>
        </div>

        <div className="flex-1 overflow-y-auto p-4 space-y-4">
          {error && <div className="p-3 rounded-lg bg-rose-500/10 border border-rose-500/30 text-xs text-rose-400">{error}</div>}
          {messages.length === 0 && !loading && (
            <div className="text-center py-10 text-xs text-ink-muted space-y-2">
              <Sparkles className="w-8 h-8 mx-auto text-ink-muted/40" />
              <p>Ask any question about your dataset.</p>
              <p className="text-[11px]">Every answer is calculated via DuckDB over Apache Parquet — never fabricated.</p>
            </div>
          )}
          {messages.map((m) => (
            <div key={m.id} className="dv-card p-3.5 space-y-2.5">
              <div className="flex items-start justify-between gap-2">
                <p className="text-xs font-semibold text-brand-500">{m.question}</p>
                <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-surface-muted text-ink-muted shrink-0">
                  {m.provider === 'groq' ? 'Groq' : 'DuckDB'}
                </span>
              </div>
              <p className="text-xs text-ink leading-relaxed whitespace-pre-wrap">{m.answer.replace(/\*\*/g, '')}</p>
              {m.data && (m.data.mode === 'aggregate' || m.data.mode === 'timeseries') && (m.data.labels?.length || 0) > 0 && (
                <div className="h-[190px] w-full pt-1">
                  <EChartView
                    widgetType={m.data.mode === 'timeseries' ? 'area' : 'bar'}
                    data={m.data}
                    isDark={isDark}
                  />
                </div>
              )}
              <button
                onClick={() => setOpenTrace(openTrace === m.id ? null : m.id)}
                className="flex items-center gap-1 text-[11px] text-ink-muted hover:text-ink"
              >
                {openTrace === m.id ? <ChevronUp className="w-3 h-3" /> : <ChevronDown className="w-3 h-3" />}
                Traceable calculation proof
              </button>
              {openTrace === m.id && (
                <pre className="text-[10px] font-mono bg-surface p-2.5 rounded-lg border border-line overflow-x-auto text-ink-secondary">
                  {JSON.stringify(m.trace, null, 2)}
                </pre>
              )}
            </div>
          ))}
        </div>

        <form
          onSubmit={(e) => {
            e.preventDefault();
            ask();
          }}
          className="p-3 border-t border-line flex items-center gap-2"
        >
          <input
            value={question}
            onChange={(e) => setQuestion(e.target.value)}
            placeholder="Ask a question about your data..."
            className="dv-input flex-1 text-xs"
            disabled={!activeDsId || loading}
          />
          <button type="submit" disabled={!activeDsId || loading || !question.trim()} className="dv-btn-primary px-3 py-2">
            {loading ? <Loader2 className="w-4 h-4 animate-spin" /> : <Send className="w-4 h-4" />}
          </button>
        </form>
      </div>
    </div>
  );
};
