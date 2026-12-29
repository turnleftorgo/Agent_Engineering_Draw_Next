import assert from 'node:assert/strict';
import test from 'node:test';
import { mergeRecordUpdate, newManualKey, validManualBox } from '../app/scan/manual-audit.ts';

test('manual boxes require both dimensions to reach 12 image pixels', () => {
  assert.equal(validManualBox([40, 20, 52, 32]), true);
  assert.equal(validManualBox([40, 20, 51, 120]), false);
  assert.equal(validManualBox([40, 20, 152, 31]), false);
});

test('separate manual selections receive independent keys valid for the API', () => {
  const keys = Array.from({ length: 100 }, newManualKey);
  assert.equal(new Set(keys).size, keys.length);
  for (const key of keys) assert.match(key, /^manual_[a-f0-9]{32}$/);
});

const created = { id: 'row', crop_version: 1, updated_at: '2026-12-29T01:00:00+00:00', extraction_status: 'failed' };

test('manual submission inserts once, retries update the original row and never revive a deleted row', () => {
  const inserted = mergeRecordUpdate([], created, true);
  const repeated = mergeRecordUpdate(inserted, created, true);
  assert.deepEqual(repeated, [created]);
  const retried = { ...created, crop_version: 2, extraction_status: 'queued' };
  assert.deepEqual(mergeRecordUpdate(repeated, retried), [retried]);
  assert.deepEqual(mergeRecordUpdate([], retried), []);
});

test('a late response cannot replace a newer crop or an edited field', () => {
  const newerCrop = { ...created, crop_version: 2 };
  const edited = { ...created, updated_at: '2026-12-29T01:00:01+00:00', nominal: '12' };
  assert.deepEqual(mergeRecordUpdate([newerCrop], created, true), [newerCrop]);
  assert.deepEqual(mergeRecordUpdate([edited], created), [edited]);
});
