export type VersionedRecord = {
  row_version?: number;
  field_versions?: Partial<Record<string, number>>;
};

export type VersionedRun = {
  data_version?: number;
  metadata_versions?: Partial<Record<string, number>>;
};

export type ConflictPayload = {
  code: 'version_conflict';
  detail: string;
  field: string;
  current_value: string | null;
  current_version: number;
  data_version: number;
};

export function fieldVersion(item: VersionedRecord | null | undefined, name: string): number {
  return Number(item?.field_versions?.[name] ?? 0);
}

export function metadataVersion(run: VersionedRun | null | undefined, name: string): number {
  return Number(run?.metadata_versions?.[name] ?? 0);
}

export function versionedWrite(init: RequestInit, expected?: number): RequestInit {
  if (expected === undefined) return init;
  const headers = new Headers(init.headers);
  headers.set('X-Claw-Version', String(expected));
  return { ...init, headers };
}

export function parseConflictPayload(data: unknown): ConflictPayload | null {
  if (!data || typeof data !== 'object') return null;
  const raw = data as Record<string, unknown>;
  if (raw.code !== 'version_conflict') return null;
  if (typeof raw.field !== 'string' || typeof raw.current_version !== 'number') return null;
  return {
    code: 'version_conflict',
    detail: typeof raw.detail === 'string' ? raw.detail : '此欄位已被其他使用者更新',
    field: raw.field,
    current_value:
      raw.current_value === null || raw.current_value === undefined
        ? null
        : String(raw.current_value),
    current_version: raw.current_version,
    data_version: typeof raw.data_version === 'number' ? raw.data_version : 0,
  };
}

export function shouldRefreshFromEvent(rawEventData: string, currentVersion: number): boolean {
  try {
    const parsed = JSON.parse(rawEventData) as { event?: string; data_version?: unknown };
    if (parsed?.event === 'resync') return true;
    const incoming = parsed?.data_version;
    return typeof incoming !== 'number' || !Number.isSafeInteger(incoming) || incoming > currentVersion;
  } catch {
    return true;
  }
}

export function snapshotIsCurrent(
  incomingVersion: number,
  latestVersion: number,
  requestSeq: number,
  acceptedSeq: number,
): boolean {
  return incomingVersion > latestVersion || (incomingVersion === latestVersion && requestSeq >= acceptedSeq);
}
