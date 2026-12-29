import assert from 'node:assert/strict';
import test from 'node:test';

import {
  formatQueueWaitSummary,
  formatWaitDuration,
  getRunStatusLabel,
} from '../app/scan/queue-wait.ts';

test('formatWaitDuration formats seconds, minutes, and hours in Traditional Chinese', () => {
  assert.equal(formatWaitDuration(45), '45 秒');
  assert.equal(formatWaitDuration(120), '2 分鐘');
  assert.equal(formatWaitDuration(190), '3 分鐘 10 秒');
  assert.equal(formatWaitDuration(750), '12 分鐘 30 秒');
  assert.equal(formatWaitDuration(3600), '1 小時');
  assert.equal(formatWaitDuration(3900), '1 小時 5 分鐘');
});

test('formatQueueWaitSummary renders K=1 queued copy accurately', () => {
  const result = formatQueueWaitSummary(
    {
      ahead_active: 1,
      ahead_queued: 1,
      ahead_total: 2,
      max_concurrent_runs: 1,
      available_slots: 0,
      estimated_seconds: 750,
      basis: 'live',
    },
    2,
  );
  assert.deepEqual(result, {
    positionText: '前面還有 2 個任務',
    waitText: '預計等待 12 分鐘 30 秒',
    startingSoon: false,
  });
});

test('formatQueueWaitSummary renders K=4 queued copy accurately', () => {
  const result = formatQueueWaitSummary(
    {
      ahead_active: 4,
      ahead_queued: 1,
      ahead_total: 5,
      max_concurrent_runs: 4,
      available_slots: 0,
      estimated_seconds: 190,
      basis: 'live',
    },
    5,
  );
  assert.deepEqual(result, {
    positionText: '4 個處理中 · 前面還有 1 個排隊',
    waitText: '預計等待 3 分鐘 10 秒',
    startingSoon: false,
  });
});

test('formatQueueWaitSummary handles unknown, initial, next-up, and free-slot states', () => {
  assert.deepEqual(
    formatQueueWaitSummary(
      {
        ahead_active: 1,
        ahead_queued: 0,
        ahead_total: 1,
        max_concurrent_runs: 1,
        available_slots: 0,
        estimated_seconds: null,
        basis: 'unknown',
      },
      1,
    ),
    {
      positionText: '下一個處理',
      waitText: '等待時間估算中…',
      startingSoon: false,
    },
  );

  assert.deepEqual(
    formatQueueWaitSummary(
      {
        ahead_active: 4,
        ahead_queued: 0,
        ahead_total: 4,
        max_concurrent_runs: 4,
        available_slots: 0,
        estimated_seconds: 480,
        basis: 'initial',
      },
      4,
    ),
    {
      positionText: '4 個處理中 · 下一個處理',
      waitText: '初估等待 8 分鐘',
      startingSoon: false,
    },
  );

  assert.deepEqual(
    formatQueueWaitSummary(
      {
        ahead_active: 2,
        ahead_queued: 1,
        ahead_total: 3,
        max_concurrent_runs: 4,
        available_slots: 2,
        estimated_seconds: 0,
        basis: 'live',
      },
      3,
    ),
    {
      positionText: '即將開始處理',
      waitText: null,
      startingSoon: true,
    },
  );

  assert.deepEqual(
    formatQueueWaitSummary(
      {
        ahead_active: 1,
        ahead_queued: 0,
        ahead_total: 1,
        max_concurrent_runs: 1,
        available_slots: 0,
        estimated_seconds: 0,
        basis: 'live',
      },
      1,
    ),
    {
      positionText: '即將開始處理',
      waitText: null,
      startingSoon: true,
    },
  );
});

test('formatQueueWaitSummary preserves legacy queue_position fallback when queue_wait is absent', () => {
  assert.deepEqual(formatQueueWaitSummary(null, 2), {
    positionText: '前面還有 2 個任務',
    waitText: '等待時間估算中…',
    startingSoon: false,
  });
  assert.deepEqual(formatQueueWaitSummary(null, 0), {
    positionText: '即將開始處理',
    waitText: null,
    startingSoon: true,
  });
});

test('getRunStatusLabel switches label when finalizing page 1 metadata after slot release', () => {
  const labels = {
    extracting: '正在擷取欄位',
    completed: '處理完成',
    partial_failed: '處理完成',
    processing: '正在處理',
  };
  assert.equal(getRunStatusLabel('extracting', labels, false), '正在擷取欄位');
  assert.equal(getRunStatusLabel('extracting', labels, true), '正在完成圖紙資料');
  assert.equal(getRunStatusLabel('completed', labels, true), '正在完成圖紙資料');
  assert.equal(getRunStatusLabel('completed', labels, false), '處理完成');
  assert.equal(getRunStatusLabel('partial_failed', labels, true), '正在完成圖紙資料');
  assert.equal(getRunStatusLabel('processing', labels, true), '正在處理');
});
