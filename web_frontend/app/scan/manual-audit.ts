export const MIN_MANUAL_EDGE = 12;

export function validManualBox([x1, y1, x2, y2]: number[]): boolean {
  return x2 - x1 >= MIN_MANUAL_EDGE && y2 - y1 >= MIN_MANUAL_EDGE;
}

export function newManualKey(): string {
  // getRandomValues also works on an HTTP intranet without crypto.randomUUID.
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return 'manual_' + Array.from(bytes, (value) => value.toString(16).padStart(2, '0')).join('');
}

export const MANUAL_STATUS_LABELS = {
  not_started: '等待辨識',
  queued: '辨識排隊中',
  processing: '正在辨識…',
  completed: '辨識完成',
  needs_review: '待審核，請核對欄位',
  failed: '辨識失敗，可手動填寫',
  cancelled: '辨識已取消',
};

type VersionedRecord = { id: string; crop_version: number; updated_at: string };

// A parallel edit or extraction can finish before the response to its original request.
export function mergeRecordUpdate<T extends VersionedRecord>(records: T[], update: T, insert = false): T[] {
  const index = records.findIndex((record) => record.id === update.id);
  if (index === -1) return insert ? [...records, update] : records;
  const local = records[index];
  if (local.crop_version > update.crop_version ||
    (local.crop_version === update.crop_version && local.updated_at > update.updated_at)) return records;
  const next = [...records];
  next[index] = update;
  return next;
}
