'use client';

import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { useCallback, useEffect, useState, type FormEvent } from 'react';
import { BrandMark, ThemeSwitch } from '../theme';
import { IdentityBadge, useSession } from '../session';
import { requireOk, uiErrorMessage } from '../scan/ui-errors';
import {
  OPS_COMPONENT_LABELS,
  OPS_COMPONENT_OPTIONS,
  OPS_LEVEL_OPTIONS,
  buildOpsLogsQuery,
  formatBytes,
  formatOpsTimestamp,
  normalizeLevelTone,
  summarizeOpsEntryMeta,
  type OpsLogEntry,
  type OpsLogsResponse,
  type RunSubprocessLogsResponse,
} from './ops-log-utils';

const LEVEL_LABELS: Record<string, string> = {
  ALL: '全部',
  INFO: 'INFO',
  WARNING: 'WARNING',
  ERROR: 'ERROR',
};

export default function OpsLogsPage() {
  const router = useRouter();
  const { identity, request } = useSession();

  const [level, setLevel] = useState<string>('ALL');
  const [component, setComponent] = useState<string>('ALL');
  const [limit, setLimit] = useState<number>(100);
  const [runIdFilter, setRunIdFilter] = useState<string>('');
  const [searchInput, setSearchInput] = useState<string>('');
  const [appliedQuery, setAppliedQuery] = useState<string>('');
  const [autoRefresh, setAutoRefresh] = useState<boolean>(true);
  const [reloadTick, setReloadTick] = useState<number>(0);

  const [data, setData] = useState<OpsLogsResponse | null>(null);
  const [loading, setLoading] = useState<boolean>(false);
  const [downloading, setDownloading] = useState<boolean>(false);
  const [error, setError] = useState<string>('');

  const [runLogsMap, setRunLogsMap] = useState<Record<string, RunSubprocessLogsResponse>>({});
  const [loadingRunLogs, setLoadingRunLogs] = useState<Record<string, boolean>>({});
  const [runLogsError, setRunLogsError] = useState<Record<string, string>>({});

  useEffect(() => {
    if (!identity.is_admin) return;
    const controller = new AbortController();
    const endpoint = buildOpsLogsQuery({
      limit,
      level,
      component,
      runId: runIdFilter,
      query: appliedQuery,
    });
    request(endpoint, { signal: controller.signal })
      .then(async (response) => {
        await requireOk(response);
        return (await response.json()) as OpsLogsResponse;
      })
      .then((payload) => {
        if (controller.signal.aborted) return;
        setData(payload);
        setError('');
      })
      .catch((cause) => {
        if (!controller.signal.aborted) {
          setError(uiErrorMessage(cause, '無法載入運維日誌'));
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [identity.is_admin, limit, level, component, runIdFilter, appliedQuery, reloadTick, request]);

  useEffect(() => {
    if (!identity.is_admin || !autoRefresh) return;
    const timer = window.setInterval(() => {
      setReloadTick((tick) => tick + 1);
    }, 5000);
    return () => window.clearInterval(timer);
  }, [identity.is_admin, autoRefresh]);

  const triggerReload = useCallback(() => {
    setLoading(true);
    setReloadTick((tick) => tick + 1);
  }, []);

  const handleSearchSubmit = (event: FormEvent) => {
    event.preventDefault();
    setLoading(true);
    setAppliedQuery(searchInput.trim());
  };

  const handleResetFilters = () => {
    setLoading(true);
    setLevel('ALL');
    setComponent('ALL');
    setRunIdFilter('');
    setSearchInput('');
    setAppliedQuery('');
  };

  const handleDownloadJsonl = async () => {
    setDownloading(true);
    setError('');
    try {
      const response = await request('/api/admin/logs/download');
      await requireOk(response);
      const blob = await response.blob();
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement('a');
      anchor.href = url;
      anchor.download = data?.log_file || 'claw_view_ops_runtime.jsonl';
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      URL.revokeObjectURL(url);
    } catch (cause) {
      setError(uiErrorMessage(cause, '匯出運維日誌失敗'));
    } finally {
      setDownloading(false);
    }
  };

  const handleLoadRunSubprocessLogs = async (runId: string) => {
    setLoadingRunLogs((prev) => ({ ...prev, [runId]: true }));
    setRunLogsError((prev) => ({ ...prev, [runId]: '' }));
    try {
      const response = await request(`/api/admin/logs/runs/${encodeURIComponent(runId)}`);
      await requireOk(response);
      const payload = (await response.json()) as RunSubprocessLogsResponse;
      setRunLogsMap((prev) => ({ ...prev, [runId]: payload }));
    } catch (cause) {
      setRunLogsError((prev) => ({
        ...prev,
        [runId]: uiErrorMessage(cause, '無法讀取子程序日誌'),
      }));
    } finally {
      setLoadingRunLogs((prev) => ({ ...prev, [runId]: false }));
    }
  };

  const hasFilters = level !== 'ALL' || component !== 'ALL' || Boolean(runIdFilter) || Boolean(appliedQuery);
  const items: OpsLogEntry[] = data?.items ?? [];

  return (
    <main className="ops-page">
      <nav className="app-strip" aria-label="頁面導覽">
        <div className="app-strip-tabs">
          <Link className="app-strip-tab" href="/">門戶頁</Link>
          <Link className="app-strip-tab" href="/scan">工作台 · 常規模式</Link>
          <Link className="app-strip-tab" href="/compare">版本比較</Link>
          <Link className="app-strip-tab is-active" href="/ops-logs" aria-current="page">運維日誌</Link>
        </div>
        <div className="app-strip-right">
          <IdentityBadge compact />
          <ThemeSwitch compact />
        </div>
      </nav>

      <header className="ops-header">
        <div className="ops-brand-group">
          <Link className="brand" href="/" aria-label="Claw View 首頁">
            <BrandMark size={19} />
            <span>Claw View</span>
          </Link>
          <span className="scan-breadcrumb-sep" aria-hidden="true">/</span>
          <h1 className="ops-title">運維日誌</h1>
          {data && (
            <span className="ops-file-meta">
              {data.log_file} · {formatBytes(data.file_size_bytes)}
              {data.rotated_file_count > 0 ? ` (+${data.rotated_file_count} 輪轉)` : ''}
            </span>
          )}
        </div>

        {identity.is_admin && (
          <div className="ops-header-actions">
            {data?.system && (
              <div className="ops-system-badges" aria-label="執行引擎狀態">
                <span className="ops-sys-pill">
                  槽位 <b>{data.system.active_runs}/{data.system.max_concurrent_runs}</b>
                </span>
                <span className="ops-sys-pill">
                  排隊 <b>{data.system.queued_runs}</b>
                </span>
              </div>
            )}
            <button
              type="button"
              className={`ops-toolbar-btn ${autoRefresh ? 'is-active' : ''}`}
              aria-pressed={autoRefresh}
              onClick={() => setAutoRefresh((value) => !value)}
            >
              {autoRefresh ? '自動更新：開 (5s)' : '自動更新：關'}
            </button>
            <button
              type="button"
              className="ops-toolbar-btn"
              disabled={loading}
              onClick={triggerReload}
            >
              {loading ? '載入中…' : '重新整理'}
            </button>
            <button
              type="button"
              className="ops-toolbar-btn"
              disabled={downloading}
              onClick={() => void handleDownloadJsonl()}
            >
              {downloading ? '匯出中…' : '匯出 JSONL'}
            </button>
          </div>
        )}
      </header>

      {!identity.is_admin ? (
        <section className="ops-state-panel ops-forbidden">
          <strong>僅管理員可檢視運維日誌</strong>
          <p>請使用管理員身分進入系統後再檢視後端運行紀錄與診斷日誌。</p>
          <div className="ops-forbidden-actions">
            <Link className="btn-hairline" href="/">返回總覽</Link>
            <Link className="btn-solid" href="/scan">前往工作台</Link>
          </div>
        </section>
      ) : (
        <div className="ops-container">
          <section className="ops-summary-strip" aria-label="近期日誌統計">
            <div className="ops-stat-card">
              <span>近期掃描</span>
              <strong>{data?.counts.total ?? 0}</strong>
            </div>
            <div className="ops-stat-card is-info">
              <span>INFO</span>
              <strong>{data?.counts.info ?? 0}</strong>
            </div>
            <div className="ops-stat-card is-warning">
              <span>WARNING</span>
              <strong>{data?.counts.warning ?? 0}</strong>
            </div>
            <div className="ops-stat-card is-error">
              <span>ERROR</span>
              <strong>{data?.counts.error ?? 0}</strong>
            </div>
          </section>

          <section className="ops-filters" aria-label="日誌篩選">
            <div className="ops-level-group" role="group" aria-label="日誌級別">
              {OPS_LEVEL_OPTIONS.map((opt) => (
                <button
                  key={opt}
                  type="button"
                  className={`ops-level-btn ${level === opt ? 'is-active' : ''} is-${opt.toLowerCase()}`}
                  onClick={() => {
                    setLoading(true);
                    setLevel(opt);
                  }}
                >
                  {LEVEL_LABELS[opt]}
                </button>
              ))}
            </div>

            <select
              className="ops-select"
              aria-label="篩選模組"
              value={component}
              onChange={(event) => {
                setLoading(true);
                setComponent(event.target.value);
              }}
            >
              {OPS_COMPONENT_OPTIONS.map((opt) => (
                <option key={opt} value={opt}>
                  {OPS_COMPONENT_LABELS[opt] ?? opt}
                </option>
              ))}
            </select>

            <form className="ops-search-form" onSubmit={handleSearchSubmit}>
              <input
                type="search"
                className="ops-search-input"
                placeholder="搜尋訊息、檔名、使用者、run_id、錯誤…"
                value={searchInput}
                onChange={(event) => setSearchInput(event.target.value)}
              />
              <button type="submit" className="ops-toolbar-btn">搜尋</button>
            </form>

            <select
              className="ops-select ops-limit-select"
              aria-label="顯示筆數"
              value={limit}
              onChange={(event) => {
                setLoading(true);
                setLimit(Number(event.target.value));
              }}
            >
              <option value={100}>最近 100 筆</option>
              <option value={200}>最近 200 筆</option>
              <option value={500}>最近 500 筆</option>
            </select>

            {hasFilters && (
              <button type="button" className="ops-clear-btn" onClick={handleResetFilters}>
                清除篩選
              </button>
            )}
          </section>

          {runIdFilter && (
            <div className="ops-active-chip-row">
              <span>目前僅檢視任務：<code>{runIdFilter}</code></span>
              <button
                type="button"
                onClick={() => {
                  setLoading(true);
                  setRunIdFilter('');
                }}
              >
                × 取消鎖定
              </button>
            </div>
          )}

          {error && (
            <div className="ops-error-banner" role="alert">
              <span>{error}</span>
              <button type="button" onClick={triggerReload}>重試</button>
            </div>
          )}

          <section className="ops-log-list" aria-label="日誌明細">
            {items.length === 0 ? (
              <div className="ops-empty">
                <strong>{hasFilters ? '沒有符合篩選條件的日誌' : '尚無運行日誌紀錄'}</strong>
                <p>上傳圖紙、觸發模型擷取或發生異常時，系統會自動於此記錄結構化日誌。</p>
              </div>
            ) : (
              items.map((entry, index) => {
                const tone = normalizeLevelTone(entry.level);
                const metaChips = summarizeOpsEntryMeta(entry);
                const entryKey = `${entry.timestamp}-${entry.request_id ?? ''}-${entry.event}-${index}`;
                const runId = entry.run_id;
                const subLogs = runId ? runLogsMap[runId] : undefined;
                const subLoading = runId ? Boolean(loadingRunLogs[runId]) : false;
                const subErr = runId ? runLogsError[runId] : '';

                return (
                  <details key={entryKey} className={`ops-log-card is-${tone}`}>
                    <summary className="ops-log-summary">
                      <span className="ops-log-time">{formatOpsTimestamp(entry.timestamp)}</span>
                      <span className={`ops-level-pill is-${tone}`}>{entry.level}</span>
                      <span className="ops-comp-pill">
                        {OPS_COMPONENT_LABELS[entry.component || ''] ?? entry.component ?? 'BACKEND'}
                      </span>
                      <span className="ops-event-code">{entry.event}</span>
                      <span className="ops-log-msg">{entry.message}</span>
                      <span className="ops-log-meta-chips">
                        {metaChips.map((chip, chipIdx) => (
                          <span key={`${chip}-${chipIdx}`} className="ops-meta-chip">
                            {chip}
                          </span>
                        ))}
                      </span>
                    </summary>

                    <div className="ops-log-detail">
                      <div className="ops-log-detail-actions">
                        {entry.request_id && (
                          <span className="ops-req-id">Request ID: <code>{entry.request_id}</code></span>
                        )}
                        {runId && (
                          <>
                            <button
                              type="button"
                              className="ops-mini-btn"
                              onClick={() => router.push(`/scan?run_id=${encodeURIComponent(runId)}`)}
                            >
                              開啟圖紙 ↗
                            </button>
                            <button
                              type="button"
                              className="ops-mini-btn"
                              onClick={() => {
                                setLoading(true);
                                setRunIdFilter(runId);
                              }}
                            >
                              僅看此任務
                            </button>
                            <button
                              type="button"
                              className="ops-mini-btn"
                              disabled={subLoading}
                              onClick={() => void handleLoadRunSubprocessLogs(runId)}
                            >
                              {subLoading ? '讀取子程序日誌…' : subLogs ? '重新整理子程序日誌' : '查看子程序日誌'}
                            </button>
                          </>
                        )}
                      </div>

                      {entry.exception && (
                        <div className="ops-exception-box">
                          <strong>{entry.exception}</strong>
                          {entry.traceback && entry.traceback.length > 0 && (
                            <pre className="ops-traceback-pre">
                              {entry.traceback
                                .map((frame) => `${frame.file}:${frame.line} in ${frame.function}()`)
                                .join('\n')}
                            </pre>
                          )}
                        </div>
                      )}

                      {subErr && <p className="ops-sublog-error">{subErr}</p>}

                      {subLogs && (
                        <div className="ops-sublogs">
                          <div className="ops-sublogs-head">
                            <strong>子程序日誌 · {subLogs.pdf_name || subLogs.run_id}</strong>
                            <span>狀態：{subLogs.status || '—'}</span>
                          </div>
                          {subLogs.error && <p className="ops-sublog-error">任務錯誤：{subLogs.error}</p>}
                          {subLogs.files.length === 0 ? (
                            <p className="ops-sublog-empty">此任務目錄尚無 spire_extraction.log 或 pipeline.log。</p>
                          ) : (
                            subLogs.files.map((file) => (
                              <details key={file.name} open className="ops-sublog-file">
                                <summary>
                                  <span>{file.name}</span>
                                  <span>
                                    {file.line_count} 行 · {formatBytes(file.size_bytes)}
                                    {file.truncated ? '（尾部截斷）' : ''}
                                  </span>
                                </summary>
                                <pre className="ops-json-pre">{file.content || '（空檔案）'}</pre>
                              </details>
                            ))
                          )}
                        </div>
                      )}

                      <pre className="ops-json-pre">{JSON.stringify(entry, null, 2)}</pre>
                    </div>
                  </details>
                );
              })
            )}
          </section>
        </div>
      )}
    </main>
  );
}
