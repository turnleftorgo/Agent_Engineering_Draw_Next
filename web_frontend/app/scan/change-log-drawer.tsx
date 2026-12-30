'use client';

import { useEffect, useState } from 'react';
import { createPortal } from 'react-dom';
import { useSession } from '../session';
import { formatHistoryTime } from '../portal-history';
import { requireOk, uiErrorMessage } from './ui-errors';

type ChangeLogItem = {
  id: number;
  document_id: string | null;
  run_id: string;
  record_id: string | null;
  fai: string | null;
  actor_username: string;
  actor_display_name: string;
  action: string;
  field_name: string | null;
  before_value: string | null;
  after_value: string | null;
  data_version: number;
  created_at: string | null;
  restorable: boolean;
};

const ACTION_LABELS: Record<string, string> = {
  field_update: '修改欄位',
  metadata_update: '修改圖紙資料',
  crop_update: '調整截圖',
  crop_history_switch: '切換截圖版本',
  manual_create: '手動新增',
  record_delete: '刪除檢驗行',
  verify_status: '校驗狀態',
  restore: '管理員恢復',
};

type Props = {
  runId: string;
  documentId: string | null;
  pdfName: string;
  onClose: () => void;
  onRestored: () => Promise<void>;
  onDocumentDeleted: () => void;
};

export function ChangeLogDrawer({
  runId,
  documentId,
  pdfName,
  onClose,
  onRestored,
  onDocumentDeleted,
}: Props) {
  const { request } = useSession();
  const [items, setItems] = useState<ChangeLogItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [restoringId, setRestoringId] = useState<number | null>(null);
  const [confirmDeleteDoc, setConfirmDeleteDoc] = useState(false);
  const [deletingDoc, setDeletingDoc] = useState(false);

  const [reloadTick, setReloadTick] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    request(`/api/runs/${encodeURIComponent(runId)}/changes?limit=100`, { signal: controller.signal })
      .then(async (res) => {
        await requireOk(res);
        const data = (await res.json()) as { items: ChangeLogItem[] };
        if (!controller.signal.aborted) {
          setItems(data.items ?? []);
          setError('');
        }
      })
      .catch((cause) => {
        if (!controller.signal.aborted) {
          setError(uiErrorMessage(cause, '無法讀取變更紀錄'));
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [request, runId, reloadTick]);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose();
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [onClose]);

  const handleRestore = async (changeId: number) => {
    setRestoringId(changeId);
    setError('');
    try {
      const res = await request(
        `/api/runs/${encodeURIComponent(runId)}/changes/${changeId}/restore`,
        { method: 'POST' },
      );
      await requireOk(res);
      await onRestored();
      setLoading(true);
      setReloadTick((t) => t + 1);
    } catch (cause) {
      setError(uiErrorMessage(cause, '恢復該筆變更失敗'));
    } finally {
      setRestoringId(null);
    }
  };

  const handleDeleteDocument = async () => {
    if (!documentId) return;
    setDeletingDoc(true);
    setError('');
    try {
      const res = await request(`/api/admin/documents/${encodeURIComponent(documentId)}`, {
        method: 'DELETE',
      });
      await requireOk(res);
      onDocumentDeleted();
    } catch (cause) {
      setError(uiErrorMessage(cause, '永久刪除圖紙失敗'));
    } finally {
      setDeletingDoc(false);
    }
  };

  return createPortal(
    <div
      className="changelog-backdrop"
      role="presentation"
      onClick={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <aside className="changelog-drawer" role="dialog" aria-label="圖紙變更紀錄">
        <header className="changelog-header">
          <div>
            <h2>變更紀錄與管理</h2>
            <p title={pdfName}>{pdfName}</p>
          </div>
          <button
            type="button"
            className="changelog-close"
            aria-label="關閉變更紀錄"
            onClick={onClose}
          >
            ×
          </button>
        </header>

        {error && (
          <div className="changelog-error" role="alert">
            {error}
          </div>
        )}

        <div className="changelog-body">
          {loading ? (
            <p className="changelog-empty">正在讀取修改紀錄…</p>
          ) : items.length === 0 ? (
            <p className="changelog-empty">尚無人工修改紀錄</p>
          ) : (
            <ul className="changelog-list">
              {items.map((item) => (
                <li key={item.id} className="changelog-item">
                  <div className="changelog-item-top">
                    <span className="changelog-actor">{item.actor_display_name}</span>
                    <span className="changelog-action">
                      {ACTION_LABELS[item.action] ?? item.action}
                      {item.fai ? ` · FAI ${item.fai}` : ''}
                      {item.field_name ? ` (${item.field_name})` : ''}
                    </span>
                    <span className="changelog-time">{formatHistoryTime(item.created_at)}</span>
                  </div>
                  {(item.before_value !== null || item.after_value !== null) && (
                    <div className="changelog-diff">
                      <span className="changelog-before">{item.before_value ?? '（空白）'}</span>
                      <span className="changelog-arrow">→</span>
                      <span className="changelog-after">{item.after_value ?? '（空白）'}</span>
                    </div>
                  )}
                  <div className="changelog-item-foot">
                    <span className="changelog-ver">v{item.data_version}</span>
                    {item.restorable && (
                      <button
                        type="button"
                        className="changelog-restore-btn"
                        disabled={restoringId !== null}
                        onClick={() => void handleRestore(item.id)}
                      >
                        {restoringId === item.id ? '恢復中…' : '恢復至修改前'}
                      </button>
                    )}
                  </div>
                </li>
              ))}
            </ul>
          )}
        </div>

        {documentId && (
          <footer className="changelog-footer">
            {confirmDeleteDoc ? (
              <div className="changelog-danger-confirm">
                <span>確定要永久刪除這份圖紙及所有人的歷史紀錄？</span>
                <div>
                  <button
                    type="button"
                    disabled={deletingDoc}
                    onClick={() => setConfirmDeleteDoc(false)}
                  >
                    取消
                  </button>
                  <button
                    type="button"
                    className="is-danger"
                    disabled={deletingDoc}
                    onClick={() => void handleDeleteDocument()}
                  >
                    {deletingDoc ? '刪除中…' : '確認永久刪除'}
                  </button>
                </div>
              </div>
            ) : (
              <button
                type="button"
                className="changelog-danger-btn"
                onClick={() => setConfirmDeleteDoc(true)}
              >
                永久刪除這份圖紙（管理員）
              </button>
            )}
          </footer>
        )}
      </aside>
    </div>,
    document.body,
  );
}
