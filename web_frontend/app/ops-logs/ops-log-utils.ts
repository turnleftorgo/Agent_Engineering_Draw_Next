export type OpsLogEntry = {
  timestamp: string;
  level: string;
  service?: string;
  event: string;
  component?: string;
  message: string;
  request_id?: string;
  username?: string;
  role?: string;
  run_id?: string;
  document_id?: string;
  pdf_name?: string;
  record_id?: string;
  stage?: string;
  page_index?: number;
  model?: string;
  duration_ms?: number;
  result?: string;
  status_code?: number;
  method?: string;
  route?: string;
  force_reanalyze?: boolean;
  zero_degree_test?: boolean;
  restored?: boolean;
  reanalyzed?: boolean;
  error_type?: string;
  exception?: string;
  detail?: unknown;
  traceback?: Array<{ file: string; line: number; function: string }>;
};

export type OpsSystemSnapshot = {
  status: string;
  max_concurrent_runs: number;
  active_runs: number;
  available_slots: number;
  queued_runs: number;
  model_concurrency_limit: number;
  central_db_ready: boolean;
  database_driver: string;
};

export type OpsLogsResponse = {
  items: OpsLogEntry[];
  returned: number;
  scanned: number;
  counts: {
    total: number;
    info: number;
    warning: number;
    error: number;
  };
  log_file: string;
  file_size_bytes: number;
  total_size_bytes?: number;
  rotated_file_count: number;
  retention_days?: number;
  enabled: boolean;
  system?: OpsSystemSnapshot;
};

export type RunSubprocessLogFile = {
  name: string;
  content: string;
  line_count: number;
  size_bytes: number;
  truncated: boolean;
};

export type RunSubprocessLogsResponse = {
  run_id: string;
  pdf_name: string | null;
  status: string | null;
  error: string | null;
  files: RunSubprocessLogFile[];
};

export type OpsLogFilters = {
  limit: number;
  level: string;
  component: string;
  runId: string;
  query: string;
};

export const OPS_LEVEL_OPTIONS = ['ALL', 'INFO', 'WARNING', 'ERROR'] as const;

export const OPS_COMPONENT_OPTIONS = [
  'ALL',
  'API',
  'AUTH',
  'ORCHESTRATOR',
  'PIPELINE',
  'EXTRACTION',
  'SCHEDULER',
  'DB',
  'BACKEND',
] as const;

export const OPS_COMPONENT_LABELS: Record<string, string> = {
  ALL: '全部模組',
  API: 'API',
  AUTH: '認證',
  ORCHESTRATOR: '掃描編排',
  PIPELINE: '頁面管線',
  EXTRACTION: '模型擷取',
  SCHEDULER: '任務排程',
  DB: '資料連線',
  BACKEND: '後端',
};

export function normalizeLevelTone(level: string | undefined): 'error' | 'warning' | 'info' {
  const upper = (level || 'INFO').toUpperCase();
  if (upper === 'ERROR' || upper === 'CRITICAL') return 'error';
  if (upper === 'WARNING' || upper === 'WARN') return 'warning';
  return 'info';
}

export function buildOpsLogsQuery(filters: OpsLogFilters): string {
  const params = new URLSearchParams();
  params.set('limit', String(Math.max(1, Math.min(500, filters.limit || 100))));
  if (filters.level && filters.level !== 'ALL') {
    params.set('level', filters.level);
  }
  if (filters.component && filters.component !== 'ALL') {
    params.set('component', filters.component);
  }
  if (filters.runId.trim()) {
    params.set('run_id', filters.runId.trim());
  }
  if (filters.query.trim()) {
    params.set('q', filters.query.trim());
  }
  return `/api/admin/logs?${params.toString()}`;
}

export function formatOpsTimestamp(iso: string | undefined): string {
  if (!iso) return '--/-- --:--:--';
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return iso;
  const pad = (value: number) => String(value).padStart(2, '0');
  return `${pad(parsed.getMonth() + 1)}/${pad(parsed.getDate())} ${pad(parsed.getHours())}:${pad(parsed.getMinutes())}:${pad(parsed.getSeconds())}`;
}

export function formatBytes(bytes: number | undefined): string {
  const size = Math.max(0, Number(bytes || 0));
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
  return `${(size / (1024 * 1024)).toFixed(2)} MB`;
}

export function formatOpsRetentionMeta(
  data: Pick<
    OpsLogsResponse,
    'log_file' | 'file_size_bytes' | 'total_size_bytes' | 'rotated_file_count' | 'retention_days'
  >,
): string {
  const totalBytes = data.total_size_bytes ?? data.file_size_bytes;
  const parts: string[] = [data.log_file, formatBytes(totalBytes)];
  if (data.retention_days && data.retention_days > 0) {
    parts.push(`${data.retention_days} 天滾動保留`);
  }
  if (data.rotated_file_count > 0) {
    parts.push(`${data.rotated_file_count} 個歸檔`);
  }
  return parts.join(' · ');
}

export function formatDurationMs(ms: number | undefined): string | null {
  if (ms === undefined || ms === null || Number.isNaN(Number(ms))) return null;
  const value = Number(ms);
  if (value < 1000) return `${Math.round(value)} ms`;
  return `${(value / 1000).toFixed(2)} s`;
}

export function summarizeOpsEntryMeta(entry: OpsLogEntry): string[] {
  const chips: string[] = [];
  if (entry.username) {
    chips.push(entry.role === 'admin' ? `${entry.username} (Admin)` : entry.username);
  }
  if (entry.pdf_name) {
    chips.push(entry.pdf_name);
  }
  if (entry.method && entry.route) {
    chips.push(`${entry.method} ${entry.route}`);
  }
  if (typeof entry.status_code === 'number') {
    chips.push(`HTTP ${entry.status_code}`);
  }
  if (entry.model) {
    chips.push(entry.model);
  }
  if (entry.zero_degree_test) {
    chips.push('0度測試');
  } else if (entry.reanalyzed || entry.force_reanalyze) {
    chips.push('強制重新分析');
  }
  if (entry.error_type) {
    chips.push(entry.error_type);
  }
  const duration = formatDurationMs(entry.duration_ms);
  if (duration) {
    chips.push(duration);
  }
  if (entry.run_id) {
    chips.push(`#${entry.run_id.slice(0, 8)}`);
  }
  return chips;
}
