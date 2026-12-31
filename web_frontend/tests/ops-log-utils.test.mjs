import test from 'node:test';
import assert from 'node:assert/strict';

import {
  buildOpsLogsQuery,
  formatBytes,
  formatDurationMs,
  formatOpsRetentionMeta,
  normalizeLevelTone,
  summarizeOpsEntryMeta,
} from '../app/ops-logs/ops-log-utils.ts';

test('buildOpsLogsQuery encodes active filters and omits ALL defaults', () => {
  assert.equal(
    buildOpsLogsQuery({
      limit: 100,
      level: 'ALL',
      component: 'ALL',
      runId: '',
      query: '',
    }),
    '/api/admin/logs?limit=100',
  );

  assert.equal(
    buildOpsLogsQuery({
      limit: 999,
      level: 'ERROR',
      component: 'EXTRACTION',
      runId: 'abc12345',
      query: 'timeout',
    }),
    '/api/admin/logs?limit=500&level=ERROR&component=EXTRACTION&run_id=abc12345&q=timeout',
  );
});

test('normalizeLevelTone, formatBytes, and formatDurationMs handle edge values cleanly', () => {
  assert.equal(normalizeLevelTone('CRITICAL'), 'error');
  assert.equal(normalizeLevelTone('ERROR'), 'error');
  assert.equal(normalizeLevelTone('WARNING'), 'warning');
  assert.equal(normalizeLevelTone('INFO'), 'info');
  assert.equal(normalizeLevelTone(undefined), 'info');

  assert.equal(formatBytes(512), '512 B');
  assert.equal(formatBytes(2048), '2.0 KB');
  assert.equal(formatBytes(2 * 1024 * 1024), '2.00 MB');

  assert.equal(formatDurationMs(undefined), null);
  assert.equal(formatDurationMs(84.4), '84 ms');
  assert.equal(formatDurationMs(1450), '1.45 s');
});

test('formatOpsRetentionMeta formats rolling window, total size, and archive count', () => {
  assert.equal(
    formatOpsRetentionMeta({
      log_file: 'ops_runtime.jsonl',
      file_size_bytes: 2048,
      total_size_bytes: 4 * 1024 * 1024,
      rotated_file_count: 12,
      retention_days: 7,
    }),
    'ops_runtime.jsonl · 4.00 MB · 7 天滾動保留 · 12 個歸檔',
  );

  assert.equal(
    formatOpsRetentionMeta({
      log_file: 'ops_runtime.jsonl',
      file_size_bytes: 512,
      total_size_bytes: 512,
      rotated_file_count: 0,
      retention_days: 7,
    }),
    'ops_runtime.jsonl · 512 B · 7 天滾動保留',
  );

  assert.equal(
    formatOpsRetentionMeta({
      log_file: 'ops_runtime.jsonl',
      file_size_bytes: 1024,
      rotated_file_count: 2,
    }),
    'ops_runtime.jsonl · 1.0 KB · 2 個歸檔',
  );
});

test('summarizeOpsEntryMeta builds concise admin diagnostic chips', () => {
  const chips = summarizeOpsEntryMeta({
    timestamp: '2026-12-30T05:00:00Z',
    level: 'INFO',
    event: 'admin_reanalyze',
    message: 'Admin forced PDF reanalysis',
    username: 'admin',
    role: 'admin',
    pdf_name: 'housing.pdf',
    force_reanalyze: true,
    duration_ms: 230,
    run_id: '0123456789abcdef',
  });
  assert.deepEqual(chips, [
    'admin (Admin)',
    'housing.pdf',
    '強制重新分析',
    '230 ms',
    '#01234567',
  ]);

  const zeroChips = summarizeOpsEntryMeta({
    timestamp: '2026-12-30T05:00:00Z',
    level: 'INFO',
    event: 'admin_zero_degree_test',
    message: 'Admin zero-degree test PDF accepted',
    username: 'admin',
    role: 'admin',
    pdf_name: 'sample.pdf',
    zero_degree_test: true,
  });
  assert.deepEqual(zeroChips, ['admin (Admin)', 'sample.pdf', '0度測試']);
});
