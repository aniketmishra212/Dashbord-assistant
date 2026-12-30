export interface OrgSummary {
  id: string;
  name: string;
  slug: string;
  plan_tier: string;
  role: 'owner' | 'admin' | 'analyst' | 'viewer';
  workspace_id: string | null;
}

export interface User {
  id: string;
  email: string;
  full_name: string;
  email_verified: boolean;
  is_active: boolean;
  created_at: string;
  active_organization_id: string | null;
  active_role: string | null;
  organizations: OrgSummary[];
}

export interface Dataset {
  id: string;
  workspace_id: string;
  name: string;
  description: string | null;
  original_filename: string;
  file_format: string;
  encoding: string | null;
  sheet_name: string | null;
  file_size_bytes: number;
  row_count: number;
  column_count: number;
  status: 'pending' | 'processing' | 'ready' | 'failed' | 'cancelled';
  detected_domain: string | null;
  domain_confidence: number | null;
  quality_score: number | null;
  is_sensitive_flagged: boolean;
  error_message: string | null;
  version: number;
  created_at: string;
  updated_at: string;
}

export interface DatasetColumn {
  id?: string;
  column_name: string;
  physical_dtype: string;
  semantic_type: string;
  description?: string | null;
  is_primary_key_candidate?: boolean;
  is_foreign_key_candidate?: boolean;
  is_sensitive: boolean;
  null_count?: number;
  null_ratio?: number;
  distinct_count: number;
  min_value?: string | null;
  max_value?: string | null;
  mean_value?: number | null;
  median_value?: number | null;
  std_value?: number | null;
  sample_values?: string[];
}

export interface AnalysisJob {
  id: string;
  dataset_id: string | null;
  dashboard_id: string | null;
  job_type: string;
  status: 'queued' | 'running' | 'completed' | 'failed' | 'cancelled';
  progress_pct: number;
  current_step: string;
  result: Record<string, any>;
  error_message: string | null;
  cancel_requested: boolean;
  created_at: string;
  completed_at: string | null;
}

export interface InsightItem {
  id: string;
  insight_type: string;
  severity: 'info' | 'positive' | 'warning' | 'critical';
  title: string;
  explanation: string;
  evidence: Record<string, any>;
  provider: string;
  model_name: string | null;
}

export interface QuerySpec {
  mode: 'kpi' | 'aggregate' | 'timeseries' | 'scatter' | 'histogram' | 'table' | 'heatmap' | 'geo' | 'meta';
  dimension?: string | null;
  secondary_dimension?: string | null;
  metric?: string | null;
  secondary_metric?: string | null;
  aggregation?: 'sum' | 'avg' | 'mean' | 'min' | 'max' | 'count' | 'count_distinct' | 'median' | 'std';
  time_grain?: 'day' | 'week' | 'month' | 'quarter' | 'year' | null;
  sort_dir?: 'asc' | 'desc';
  sort_by?: 'metric' | 'dimension';
  limit?: number;
  bins?: number;
  columns?: string[];
  filters?: FilterCondition[];
  compare_previous?: boolean;
  value_format?: 'number' | 'currency' | 'percent' | 'compact' | 'duration';
}

export interface FilterCondition {
  column: string;
  op: 'eq' | 'neq' | 'gt' | 'gte' | 'lt' | 'lte' | 'in' | 'not_in' | 'contains' | 'between' | 'is_null' | 'not_null';
  value?: any;
}

export type WidgetType = 'kpi' | 'bar' | 'line' | 'area' | 'pie' | 'donut' | 'scatter' | 'histogram' | 'table' | 'heatmap' | 'geo' | 'insight' | 'quality';

export interface DashboardWidget {
  id: string;
  widget_type: WidgetType;
  title: string;
  subtitle: string | null;
  query_spec: QuerySpec;
  chart_config: Record<string, any>;
  widget_filters: FilterCondition[];
  grid_x: number;
  grid_y: number;
  grid_w: number;
  grid_h: number;
  sort_order: number;
}

export interface DashboardFilter {
  id: string;
  column_name: string;
  filter_type: 'date_range' | 'select' | 'multi_select' | 'range' | 'search';
  label: string;
  default_value: any;
  is_global: boolean;
  options: string[];
}

export interface DashboardSummary {
  id: string;
  dataset_id: string;
  dataset_name: string | null;
  dataset_domain: string | null;
  title: string;
  description: string | null;
  category: string;
  theme: 'light' | 'dark' | 'slate';
  is_auto_generated: boolean;
  current_version: number;
  widget_count: number;
  created_at: string;
  updated_at: string;
}

export interface DashboardDetail {
  dashboard: DashboardSummary;
  layout_config: Record<string, any>;
  widgets: DashboardWidget[];
  filters: DashboardFilter[];
  columns: DatasetColumn[];
  quality: {
    score: number | null;
    missing_cell_count: number;
    missing_ratio: number;
    duplicate_row_count: number;
    duplicate_ratio: number;
    issues: Array<{ severity: string; column: string | null; type: string; message: string }>;
    suggestions: Array<{ column: string | null; action: string; description: string }>;
  };
  insights: InsightItem[];
}
