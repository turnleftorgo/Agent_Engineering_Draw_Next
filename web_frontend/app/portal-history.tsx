'use client';

import { useEffect, useState } from 'react';
import { useRouter } from 'next/navigation';
import Link from 'next/link';
import { useSession } from './session';
import { requireOk, uiErrorMessage } from './scan/ui-errors';

export type HistoryItem = {
  history_id: string;
  document_id: string;
  run_id: string;
  pdf_name: string;
  upload_count: number;
  first_uploaded_at: string | null;
  last_uploaded_at: string | null;
  status: string;
  total_pages: number;
  current_page: number;
  inspection_total: number;
  inspection_completed: number;
  record_count: number;
  has_metadata: boolean;
  data_version: number;
  verification_status: 'unverified' | 'partial' | 'verified';
  verified_by: string | null;
  verified_at: string | null;
  owner_username: string | null;
  owner_display_name: string | null;
  can_remove: boolean;
};

export type HistoryOwner = {
  username: string;
  display_name: string;
};

export type HistoryResponse = {
  items: HistoryItem[];
  total: number;
  limit: number;
  offset: number;
  has_more: boolean;
  owners: HistoryOwner[];
};

const shortTimeFormat = new Intl.DateTimeFormat('zh-TW', {
  month: '2-digit',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
  hourCycle: 'h23',
});

export function formatHistoryTime(iso: string | null): string {
  if (!iso) return '';
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return '';
  return shortTimeFormat.format(date);
}

const STATUS_LABELS: Record<string, string> = {
  queued: '排隊中',
  rendering: '轉檔中',
  processing: '辨識中',
  extracting: '擷取中',
  completed: '已完成',
  partial_failed: '部分失敗',
  failed: '失敗',
  cancelling: '取消中',
  cancelled: '已取消',
  interrupted: '已中斷',
};

const VERIFY_LABELS: Record<string, string> = {
  unverified: '未校驗',
  partial: '部分校驗',
  verified: '已校驗',
};

function buildSubtitleParts(item: HistoryItem, isAdmin: boolean): string[] {
  const parts: string[] = [];
  if (isAdmin && item.owner_display_name) {
    parts.push(item.owner_display_name);
  }
  const timeText = formatHistoryTime(item.last_uploaded_at);
  if (timeText) {
    parts.push(timeText);
  }
  if (item.total_pages > 0) {
    const pageNow = Math.max(1, Math.min(item.total_pages, item.current_page || item.total_pages));
    parts.push(`第 ${pageNow}/${item.total_pages} 頁`);
  }
  if (item.inspection_total > 0) {
    parts.push(`檢驗點 ${item.inspection_completed}/${item.inspection_total}`);
  } else if (item.record_count > 0) {
    parts.push(`${item.record_count} 筆檢驗`);
  }
  if (item.has_metadata) {
    parts.push('已擷取標題欄');
  } else {
    parts.push(STATUS_LABELS[item.status] ?? item.status);
  }
  return parts;
}

const PAGE_LIMIT = 6;

export function PortalHistory() {
  const router = useRouter();
  const { identity, request, activeRunIdRef } = useSession();
  const [items, setItems] = useState<HistoryItem[]>([]);
  const [owners, setOwners] = useState<HistoryOwner[]>([]);
  const [total, setTotal] = useState(0);
  const [offset, setOffset] = useState(0);
  const [hasMore, setHasMore] = useState(false);
  const [searchInput, setSearchInput] = useState('');
  const [appliedQuery, setAppliedQuery] = useState('');
  const [ownerFilter, setOwnerFilter] = useState('');
  const [loading, setLoading] = useState(!identity.is_guest);
  const [error, setError] = useState('');
  const [confirmDocId, setConfirmDocId] = useState<string | null>(null);
  const [removingDocId, setRemovingDocId] = useState<string | null>(null);

  const [reloadTick, setReloadTick] = useState(0);

  const loadPage = async (nextOffset: number, append: boolean, q: string, owner: string) => {
    const params = new URLSearchParams({
      limit: String(PAGE_LIMIT),
      offset: String(nextOffset),
    });
    if (q) params.set('q', q);
    if (identity.is_admin && owner) params.set('owner', owner);
    const response = await request(`/api/runs?${params.toString()}`);
    await requireOk(response);
    const data = (await response.json()) as HistoryResponse;
    setItems((prev) => (append ? [...prev, ...data.items] : data.items));
    setTotal(data.total);
    setOffset(nextOffset);
    setHasMore(data.has_more);
    if (identity.is_admin) {
      setOwners(data.owners ?? []);
    }
  };

  useEffect(() => {
    if (identity.is_guest) return;
    const controller = new AbortController();
    const params = new URLSearchParams({ limit: String(PAGE_LIMIT), offset: '0' });
    if (appliedQuery) params.set('q', appliedQuery);
    if (identity.is_admin && ownerFilter) params.set('owner', ownerFilter);
    request(`/api/runs?${params.toString()}`, { signal: controller.signal })
      .then(async (response) => {
        await requireOk(response);
        const data = (await response.json()) as HistoryResponse;
        if (controller.signal.aborted) return;
        setItems(data.items);
        setTotal(data.total);
        setOffset(0);
        setHasMore(data.has_more);
        if (identity.is_admin) setOwners(data.owners ?? []);
        setError('');
      })
      .catch((cause) => {
        if (!controller.signal.aborted) {
          setError(uiErrorMessage(cause, '暫時無法讀取歷史紀錄'));
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [identity.is_guest, identity.is_admin, appliedQuery, ownerFilter, reloadTick, request]);

  const triggerReload = () => {
    setLoading(true);
    setError('');
    setReloadTick((tick) => tick + 1);
  };

  const loadMore = async () => {
    setLoading(true);
    setError('');
    try {
      await loadPage(offset + PAGE_LIMIT, true, appliedQuery, ownerFilter);
    } catch (cause) {
      setError(uiErrorMessage(cause, '暫時無法讀取歷史紀錄'));
    } finally {
      setLoading(false);
    }
  };

  const handleOpenRun = (runId: string) => {
    activeRunIdRef.current = runId;
    router.push(`/scan?run_id=${encodeURIComponent(runId)}`);
  };

  const handleRemoveHistory = async (documentId: string) => {
    setRemovingDocId(documentId);
    setError('');
    try {
      const response = await request(`/api/history/${encodeURIComponent(documentId)}`, {
        method: 'DELETE',
      });
      await requireOk(response);
      setConfirmDocId(null);
      triggerReload();
    } catch (cause) {
      setError(uiErrorMessage(cause, '移除個人紀錄失敗'));
    } finally {
      setRemovingDocId(null);
    }
  };

  const showFilterRow = !identity.is_guest && (identity.is_admin || total > 3 || appliedQuery.length > 0);

  return (
    <div className="portal-history" aria-label="歷史紀錄">
      <div className="portal-history-head">
        <span className="portal-history-title">
          {identity.is_admin ? '歷史紀錄 · 全部使用者' : '歷史紀錄'}
        </span>
        <span className="portal-history-count">
          {identity.is_guest
            ? '訪客模式'
            : loading && items.length === 0
              ? '讀取中…'
              : `${total} 筆紀錄`}
        </span>
      </div>

      {showFilterRow && (
        <form
          className="portal-history-filter"
          role="search"
          onSubmit={(event) => {
            event.preventDefault();
            setAppliedQuery(searchInput.trim());
          }}
        >
          <input
            type="search"
            value={searchInput}
            onChange={(event) => {
              const val = event.target.value;
              setSearchInput(val);
              if (!val.trim() && appliedQuery) setAppliedQuery('');
            }}
            placeholder={identity.is_admin ? '搜尋檔名或使用者…' : '搜尋檔名…'}
            aria-label={identity.is_admin ? '搜尋檔名或使用者' : '搜尋檔名'}
            maxLength={120}
          />
          {identity.is_admin && owners.length > 0 && (
            <select
              value={ownerFilter}
              onChange={(event) => setOwnerFilter(event.target.value)}
              aria-label="篩選上傳者"
            >
              <option value="">全部上傳者</option>
              {owners.map((owner) => (
                <option key={owner.username} value={owner.username}>
                  {owner.display_name} ({owner.username})
                </option>
              ))}
            </select>
          )}
          <button type="submit" className="portal-history-search-btn">
            搜尋
          </button>
        </form>
      )}

      {error && (
        <div className="portal-history-error" role="alert">
          <span>{error}</span>
          <button type="button" onClick={triggerReload}>
            重試
          </button>
        </div>
      )}

      {identity.is_guest ? (
        <div className="portal-history-empty">
          <div className="portal-history-empty-copy">
            <strong>暫無歷史紀錄</strong>
            <p>訪客模式僅於本次工作階段暫時處理</p>
          </div>
          <Link className="portal-history-action-link" href="/scan">
            開始掃描 ↗
          </Link>
        </div>
      ) : !loading && items.length === 0 ? (
        <div className="portal-history-empty">
          <div className="portal-history-empty-copy">
            <strong>{appliedQuery || ownerFilter ? '找不到符合的圖紙' : '尚無上傳紀錄'}</strong>
            <p>
              {appliedQuery || ownerFilter
                ? '請調整關鍵字或篩選條件。'
                : '上傳工程圖紙 PDF 後，系統將自動於此保留最新校驗紀錄。'}
            </p>
          </div>
          {!appliedQuery && !ownerFilter && (
            <Link className="portal-history-action-link" href="/scan">
              前往上傳 ↗
            </Link>
          )}
        </div>
      ) : (
        <div className="portal-history-list-wrap">
          <ul className="portal-history-list">
            {items.map((item) => {
              const subtitle = buildSubtitleParts(item, identity.is_admin).join(' · ');
              const isConfirming = confirmDocId === item.document_id;
              const isRemoving = removingDocId === item.document_id;
              const actionLabel =
                item.status === 'completed' && item.verification_status === 'verified'
                  ? '開啟 ↗'
                  : '繼續 ↗';

              return (
                <li key={item.history_id} className="portal-history-row">
                  <div className="portal-history-main">
                    <div className="portal-history-name-line">
                      <button
                        type="button"
                        className="portal-history-name-btn"
                        title={item.pdf_name}
                        onClick={() => handleOpenRun(item.run_id)}
                      >
                        {item.pdf_name}
                      </button>
                      <span
                        className={`verify-pill is-${item.verification_status}`}
                        title={
                          item.verification_status === 'verified'
                            ? '已標記校驗完成'
                            : item.verification_status === 'partial'
                              ? '已有人工編輯，待最終校驗'
                              : '尚未人工校驗'
                        }
                      >
                        {VERIFY_LABELS[item.verification_status] ?? '未校驗'}
                      </span>
                    </div>
                    <p className="portal-history-meta">{subtitle}</p>
                  </div>

                  <div className="portal-history-actions">
                    {isConfirming ? (
                      <span className="portal-history-confirm">
                        <button
                          type="button"
                          className="portal-history-confirm-yes"
                          disabled={isRemoving}
                          onClick={() => void handleRemoveHistory(item.document_id)}
                        >
                          {isRemoving ? '移除中…' : '確認移除'}
                        </button>
                        <button
                          type="button"
                          className="portal-history-confirm-no"
                          disabled={isRemoving}
                          onClick={() => setConfirmDocId(null)}
                        >
                          取消
                        </button>
                      </span>
                    ) : (
                      <>
                        <button
                          type="button"
                          className="portal-history-action-link"
                          onClick={() => handleOpenRun(item.run_id)}
                        >
                          {actionLabel}
                        </button>
                        {item.can_remove && (
                          <button
                            type="button"
                            className="portal-history-remove-btn"
                            title="從個人歷史紀錄中移除"
                            aria-label={`從我的歷史移除 ${item.pdf_name}`}
                            onClick={() => setConfirmDocId(item.document_id)}
                          >
                            ×
                          </button>
                        )}
                      </>
                    )}
                  </div>
                </li>
              );
            })}
          </ul>

          {hasMore && (
            <div className="portal-history-more">
              <button
                type="button"
                className="portal-history-more-btn"
                disabled={loading}
                onClick={() => void loadMore()}
              >
                {loading ? '載入中…' : '載入更多'}
              </button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
