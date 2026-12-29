export type QueueWaitBasis = 'unknown' | 'initial' | 'live';

export type QueueWaitInfo = {
  ahead_active: number;
  ahead_queued: number;
  ahead_total: number;
  max_concurrent_runs: number;
  available_slots: number;
  estimated_seconds: number | null;
  basis: QueueWaitBasis;
};

export type QueueWaitPresentation = {
  positionText: string;
  waitText: string | null;
  startingSoon: boolean;
};

export function formatWaitDuration(seconds: number): string {
  const rounded = Math.max(1, Math.round(seconds));
  if (rounded >= 3600) {
    const minutes = Math.round(rounded / 60);
    const hours = Math.floor(minutes / 60);
    return minutes % 60 ? `${hours} 小時 ${minutes % 60} 分鐘` : `${hours} 小時`;
  }
  if (rounded < 60) return `${rounded} 秒`;
  const minutes = Math.floor(rounded / 60);
  return rounded % 60 ? `${minutes} 分鐘 ${rounded % 60} 秒` : `${minutes} 分鐘`;
}

export function formatQueueWaitSummary(
  queueWait: QueueWaitInfo | null | undefined,
  queuePosition: number | null | undefined,
): QueueWaitPresentation {
  if (queueWait) {
    const {
      ahead_active: aheadActive,
      ahead_queued: aheadQueued,
      ahead_total: aheadTotal,
      max_concurrent_runs: capacity,
      available_slots: availableSlots,
      estimated_seconds: estimatedSeconds,
      basis,
    } = queueWait;

    if (availableSlots > aheadQueued || (basis !== 'unknown' && estimatedSeconds === 0)) {
      return {
        positionText: '即將開始處理',
        waitText: null,
        startingSoon: true,
      };
    }

    let positionText: string;
    if (capacity > 1) {
      positionText = aheadQueued === 0
        ? `${aheadActive} 個處理中 · 下一個處理`
        : `${aheadActive} 個處理中 · 前面還有 ${aheadQueued} 個排隊`;
    } else {
      positionText = aheadQueued === 0
        ? '下一個處理'
        : `前面還有 ${aheadTotal} 個任務`;
    }

    let waitText: string;
    if (basis === 'unknown' || estimatedSeconds == null || estimatedSeconds < 0) {
      waitText = '等待時間估算中…';
    } else if (basis === 'initial') {
      waitText = `初估等待 ${formatWaitDuration(estimatedSeconds)}`;
    } else {
      waitText = `預計等待 ${formatWaitDuration(estimatedSeconds)}`;
    }

    return {
      positionText,
      waitText,
      startingSoon: false,
    };
  }

  if (queuePosition === 0) {
    return {
      positionText: '即將開始處理',
      waitText: null,
      startingSoon: true,
    };
  }
  if (queuePosition != null && queuePosition > 0) {
    return {
      positionText: `前面還有 ${queuePosition} 個任務`,
      waitText: '等待時間估算中…',
      startingSoon: false,
    };
  }
  return {
    positionText: '任務開始後會顯示 PDF 頁面',
    waitText: null,
    startingSoon: false,
  };
}

export function getRunStatusLabel(
  status: string,
  baseLabels: Record<string, string>,
  finalizingMetadata?: boolean,
): string {
  if (
    finalizingMetadata &&
    (status === 'extracting' || status === 'completed' || status === 'partial_failed')
  ) {
    return '正在完成圖紙資料';
  }
  return baseLabels[status] ?? status;
}
