'use client';

import { useEffect, useRef, useState } from 'react';
import { useSession } from '../session';
import {
  formatHistoryTime,
  type HistoryItem,
  type HistoryOwner,
  type HistoryResponse,
} from '../portal-history';
import { requireOk, uiErrorMessage } from './ui-errors';

const VERIFY_LABELS: Record<string, string> = {
  unverified: '未校驗',
  partial: '部分校驗',
  verified: '已校驗',
};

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

type Props = {
  activeRunId?: string;
  onSelectRun: (runId: string) => void;
  onRemovedActive: (runId: string) => void;
};

const LIMIT = 12;

export function HistoryPopover({ activeRunId, onSelectRun, onRemovedActive }: Props) {
  const { identity, request } = useSession();
  const [open, setOpen] = useState(false);
  const [items, setItems] = useState<HistoryItem[]>([]);
  const [owners, setOwners] = useState<HistoryOwner[]>([]);
  const [total, setTotal] = useState(0);
  const [offset, setOffset] = useState(0);
  const [hasMore, setHasMore] = useState(false);
  const [searchInput, setSearchInput] = useState('');
  const [query, setQuery] = useState('');
  const [ownerFilter, setOwnerFilter] = useState('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [confirmDocId, setConfirmDocId] = useState<string | null>(null);
  const [removingDocId, setRemovingDocId] = useState<string | null>(null);
  const wrapRef = useRef<HTMLDivElement>(null);

  const [reloadTick, setReloadTick] = useState(0);

  useEffect(() => {
    if (!open || identity.is_guest) return;
    const controller = new AbortController();
    const params = new URLSearchParams({ limit: String(LIMIT), offset: '0' });
    if (query) params.set('q', query);
    if (identity.is_admin && ownerFilter) params.set('owner', ownerFilter);
    request(`/api/runs?${params.toString()}`, { signal: controller.signal })
      .then(async (res) => {
        await requireOk(res);
        const data = (await res.json()) as HistoryResponse;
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
          setError(uiErrorMessage(cause, '無法讀取歷史紀錄'));
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [open, identity.is_guest, identity.is_admin, request, query, ownerFilter, reloadTick]);

  const loadMore = async () => {
    setLoading(true);
    setError('');
    try {
      const nextOffset = offset + LIMIT;
      const params = new URLSearchParams({ limit: String(LIMIT), offset: String(nextOffset) });
      if (query) params.set('q', query);
      if (identity.is_admin && ownerFilter) params.set('owner', ownerFilter);
      const res = await request(`/api/runs?${params.toString()}`);
      await requireOk(res);
      const data = (await res.json()) as HistoryResponse;
      setItems((prev) => [...prev, ...data.items]);
      setTotal(data.total);
      setOffset(nextOffset);
      setHasMore(data.has_more);
      if (identity.is_admin) setOwners(data.owners ?? []);
    } catch (cause) {
      setError(uiErrorMessage(cause, '無法讀取歷史紀錄'));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (event: MouseEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(event.target as Node)) {
        setOpen(false);
        setConfirmDocId(null);
      }
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setOpen(false);
        setConfirmDocId(null);
      }
    };
    document.addEventListener('mousedown', onPointerDown);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('mousedown', onPointerDown);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [open]);

  const removeHistory = async (item: HistoryItem) => {
    setRemovingDocId(item.document_id);
    setError('');
    try {
      const res = await request(`/api/history/${encodeURIComponent(item.document_id)}`, {
        method: 'DELETE',
      });
      await requireOk(res);
      setConfirmDocId(null);
      if (activeRunId === item.run_id && !identity.is_admin) {
        onRemovedActive(item.run_id);
      }
      setLoading(true);
      setReloadTick((t) => t + 1);
    } catch (cause) {
      setError(uiErrorMessage(cause, '移除紀錄失敗'));
    } finally {
      setRemovingDocId(null);
    }
  };

  return (
    <div className="history-popover-wrap" ref={wrapRef}>
      <button
        type="button"
        className={`scan-history-trigger ${open ? 'is-open' : ''}`}
        aria-expanded={open}
        aria-haspopup="dialog"
        onClick={() => {
          setOpen((prev) => {
            const next = !prev;
            if (next && !identity.is_guest) {
              setLoading(true);
              setError('');
            }
            return next;
          });
        }}
        title="快速切換歷史圖紙"
      >
        <svg
          width="13"
          height="13"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          strokeWidth="1.9"
          strokeLinecap="round"
          strokeLinejoin="round"
          aria-hidden="true"
        >
          <path d="M3 12a9 9 0 1 0 3-6.7L3 8" />
          <path d="M3 3v5h5" />
          <path d="M12 7v5l3 2" />
        </svg>
        <span>History</span>
      </button>

      {open && (
        <div className="history-popover-panel" role="dialog" aria-label="歷史紀錄">
          <div className="history-popover-header">
            <strong>{identity.is_admin ? 'History · 全部' : 'History'}</strong>
            <span>{identity.is_guest ? '訪客模式' : `${total} 筆`}</span>
          </div>

          {!identity.is_guest && (
            <form
              className="history-popover-search"
              onSubmit={(event) => {
                event.preventDefault();
                setQuery(searchInput.trim());
              }}
            >
              <input
                type="search"
                value={searchInput}
                onChange={(event) => {
                  const val = event.target.value;
                  setSearchInput(val);
                  if (!val.trim() && query) setQuery('');
                }}
                placeholder={identity.is_admin ? '搜尋檔案或使用者…' : '搜尋檔案…'}
                maxLength={120}
              />
              {identity.is_admin && owners.length > 0 && (
                <select
                  value={ownerFilter}
                  onChange={(event) => setOwnerFilter(event.target.value)}
                  aria-label="篩選上傳者"
                >
                  <option value="">全部</option>
                  {owners.map((owner) => (
                    <option key={owner.username} value={owner.username}>
                      {owner.display_name}
                    </option>
                  ))}
                </select>
              )}
            </form>
          )}

          {error && <p className="history-popover-error" role="alert">{error}</p>}

          {identity.is_guest ? (
            <div className="history-popover-empty">
              <strong>暫無歷史紀錄</strong>
            </div>
          ) : loading && items.length === 0 ? (
            <div className="history-popover-empty">正在讀取歷史紀錄…</div>
          ) : items.length === 0 ? (
            <div className="history-popover-empty">
              {query || ownerFilter ? '找不到符合的檔案' : '暫無歷史紀錄'}
            </div>
          ) : (
            <>
              <ul className="history-popover-list">
                {items.map((item) => {
                  const isCurrent = activeRunId === item.run_id;
                  const isConfirming = confirmDocId === item.document_id;
                  return (
                    <li
                      key={item.history_id}
                      className={`history-popover-item ${isCurrent ? 'is-current' : ''}`}
                    >
                      <button
                        type="button"
                        className="history-popover-open"
                        onClick={() => {
                          setOpen(false);
                          onSelectRun(item.run_id);
                        }}
                      >
                        <strong title={item.pdf_name}>{item.pdf_name}</strong>
                        <span className="history-popover-sub">
                          {identity.is_admin && item.owner_display_name
                            ? `${item.owner_display_name} · `
                            : ''}
                          {formatHistoryTime(item.last_uploaded_at)} ·{' '}
                          {STATUS_LABELS[item.status] ?? item.status}
                        </span>
                      </button>
                      <div className="history-popover-right">
                        <span className={`verify-pill is-${item.verification_status}`}>
                          {VERIFY_LABELS[item.verification_status] ?? '未校驗'}
                        </span>
                        {item.can_remove && (
                          isConfirming ? (
                            <span className="history-popover-confirm">
                              <button
                                type="button"
                                disabled={removingDocId === item.document_id}
                                onClick={() => void removeHistory(item)}
                              >
                                刪除
                              </button>
                              <button type="button" onClick={() => setConfirmDocId(null)}>
                                取消
                              </button>
                            </span>
                          ) : (
                            <button
                              type="button"
                              className="history-popover-remove"
                              title="從個人歷史紀錄中移除"
                              onClick={() => setConfirmDocId(item.document_id)}
                            >
                              ×
                            </button>
                          )
                        )}
                      </div>
                    </li>
                  );
                })}
              </ul>
              {hasMore && (
                <button
                  type="button"
                  className="history-popover-more"
                  disabled={loading}
                  onClick={() => void loadMore()}
                >
                  {loading ? '載入中…' : '載入更多'}
                </button>
              )}
            </>
          )}
        </div>
      )}
    </div>
  );
}
