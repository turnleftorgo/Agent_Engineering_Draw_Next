'use client';

import { useEffect, useRef, useState } from 'react';
import { useSession } from '../session';
import { shouldRefreshFromEvent } from './collaboration';

export function useRunSync(
  runId: string | undefined,
  dataVersion: number,
  busy: boolean,
  isShared: boolean,
  refresh: (id: string) => Promise<void>,
): boolean {
  const { resource } = useSession();
  const [reconnecting, setReconnecting] = useState(false);
  const versionRef = useRef(dataVersion);
  const busyRef = useRef(busy);

  useEffect(() => {
    versionRef.current = dataVersion;
    busyRef.current = busy;
  }, [dataVersion, busy]);

  useEffect(() => {
    if (!runId) return;
    let disposed = false;
    let inFlight = false;
    let queued = false;
    let timer = 0;
    let sseConnected = false;

    const sync = async () => {
      if (disposed) return;
      if (inFlight) {
        queued = true;
        return;
      }
      inFlight = true;
      window.clearTimeout(timer);
      try {
        await refresh(runId);
        if (!disposed) setReconnecting(isShared && !sseConnected);
      } catch {
        if (!disposed) setReconnecting(true);
      } finally {
        inFlight = false;
        if (!disposed) {
          const interval = busyRef.current
            ? 900
            : isShared
              ? sseConnected
                ? 30000
                : 4000
              : 0;
          if (queued) {
            queued = false;
            timer = window.setTimeout(() => void sync(), 120);
          } else if (interval > 0) {
            timer = window.setTimeout(() => void sync(), interval);
          }
        }
      }
    };

    const stream =
      isShared && typeof EventSource !== 'undefined'
        ? new EventSource(resource(`/api/runs/${runId}/events`), { withCredentials: true })
        : null;

    if (stream) {
      stream.onopen = () => {
        sseConnected = true;
        if (!disposed) setReconnecting(false);
        void sync();
      };
      stream.onmessage = (event) => {
        if (shouldRefreshFromEvent(event.data, versionRef.current)) {
          void sync();
        }
      };
      stream.onerror = () => {
        sseConnected = false;
        if (!disposed) setReconnecting(true);
      };
    }

    const onVisibility = () => {
      if (!document.hidden && (busyRef.current || isShared)) {
        void sync();
      }
    };
    document.addEventListener('visibilitychange', onVisibility);

    if (busyRef.current) {
      timer = window.setTimeout(() => void sync(), 900);
    }

    return () => {
      disposed = true;
      window.clearTimeout(timer);
      document.removeEventListener('visibilitychange', onVisibility);
      stream?.close();
    };
  }, [runId, isShared, refresh, resource]);

  return reconnecting;
}
