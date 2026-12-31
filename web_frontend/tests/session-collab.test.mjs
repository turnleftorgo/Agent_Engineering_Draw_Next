import assert from 'node:assert/strict';
import test from 'node:test';
import {
  cleanUrlAfterExchange,
  parseEntryFromUrl,
  requestOptions,
  resourcePath,
} from '../app/session-state.ts';
import {
  fieldVersion,
  metadataVersion,
  parseConflictPayload,
  shouldRefreshFromEvent,
  snapshotIsCurrent,
  versionedWrite,
} from '../app/scan/collaboration.ts';

test('parseEntryFromUrl forwards the portal identity, decoded groups and theme', () => {
  const url = new URL(
    'http://localhost:3030/?username=admin&display_name=Administrator&email=mceg-mac1-abay%40mail.foxconn.com&groups=EBR%2CEmailTest%2Cadmin%2C%E6%B7%B1%E5%9C%B3%E5%B7%A5%E7%A8%8B%E6%8A%80%E8%A1%93%E4%B8%AD%E5%BF%83&user=admin&theme=light',
  );
  const { input, runId, hasAuthParams } = parseEntryFromUrl(url);
  assert.equal(hasAuthParams, true);
  assert.equal(runId, null);
  assert.equal(input.username, 'admin');
  assert.equal(input.display_name, 'Administrator');
  assert.equal(input.email, 'mceg-mac1-abay@mail.foxconn.com');
  assert.equal(input.user, 'admin');
  assert.equal(input.theme, 'light');
  assert.equal(input.groups, 'EBR,EmailTest,admin,深圳工程技術中心');
  assert.equal(cleanUrlAfterExchange(url), '/');
});

test('parseEntryFromUrl prioritizes jwt over query username and preserves empty jwt for rejection', () => {
  const jwtUrl = new URL('http://localhost:3030/?jwt=abc.def.ghi&username=spoof&groups=admin&theme=dark');
  const parsed = parseEntryFromUrl(jwtUrl);
  assert.deepEqual(parsed.input, { jwt: 'abc.def.ghi', theme: 'dark' });
  assert.equal(cleanUrlAfterExchange(jwtUrl), '/');

  const emptyJwtUrl = new URL('http://localhost:3030/?jwt=&username=spoof');
  const emptyParsed = parseEntryFromUrl(emptyJwtUrl);
  assert.equal(emptyParsed.input.jwt, '');
  assert.equal(emptyParsed.input.username, undefined);
});

test('theme-only entries use the first value and clean all theme parameters', () => {
  const url = new URL('http://localhost:3030/scan?theme=%20Light%20&view=full&theme=dark');
  const { input, hasAuthParams } = parseEntryFromUrl(url);
  assert.equal(hasAuthParams, true);
  assert.deepEqual(input, { theme: 'light' });
  assert.equal(cleanUrlAfterExchange(url), '/scan?view=full');
});

test('missing or invalid themes do not override preferences, groups alone provide no identity', () => {
  for (const query of ['', '?theme=', '?theme=auto', '?theme=invalid&groups=admin']) {
    const url = new URL(`http://localhost:3030/${query}`);
    assert.deepEqual(parseEntryFromUrl(url).input, {});
    assert.equal(cleanUrlAfterExchange(url), '/');
  }
});

test('resourcePath and requestOptions attach per-tab session context safely', () => {
  assert.equal(resourcePath('/api/runs/r1/pages/1', 'ctx-123'), '/api/runs/r1/pages/1?ctx=ctx-123');
  assert.equal(resourcePath('/api/runs/r1/crop?v=2', 'ctx-123'), '/api/runs/r1/crop?v=2&ctx=ctx-123');
  const opts = requestOptions('ctx-123', { method: 'PATCH' });
  const headers = new Headers(opts.headers);
  assert.equal(headers.get('X-Claw-Context'), 'ctx-123');
  assert.equal(opts.credentials, 'include');
});

test('collaboration helpers parse structured 409 conflicts and guard snapshot ordering', () => {
  assert.equal(fieldVersion({ field_versions: { nominal: 4 } }, 'nominal'), 4);
  assert.equal(fieldVersion({ field_versions: {} }, 'usl'), 0);
  assert.equal(metadataVersion({ metadata_versions: { project: 2 } }, 'project'), 2);

  const req = versionedWrite({ method: 'PATCH' }, 7);
  assert.equal(new Headers(req.headers).get('X-Claw-Version'), '7');

  const conflict = parseConflictPayload({
    code: 'version_conflict',
    detail: '此欄位已被其他使用者更新',
    field: 'nominal',
    current_value: '15.5',
    current_version: 9,
    data_version: 40,
  });
  assert.deepEqual(conflict, {
    code: 'version_conflict',
    detail: '此欄位已被其他使用者更新',
    field: 'nominal',
    current_value: '15.5',
    current_version: 9,
    data_version: 40,
  });
  assert.equal(parseConflictPayload({ detail: 'other error' }), null);

  assert.equal(shouldRefreshFromEvent(JSON.stringify({ data_version: 10 }), 9), true);
  assert.equal(shouldRefreshFromEvent(JSON.stringify({ data_version: 9 }), 9), false);
  assert.equal(shouldRefreshFromEvent(JSON.stringify({ event: 'resync' }), 9), true);
  assert.equal(snapshotIsCurrent(10, 9, 1, 5), true);
  assert.equal(snapshotIsCurrent(9, 10, 6, 5), false);
  assert.equal(snapshotIsCurrent(9, 9, 6, 5), true);
  assert.equal(snapshotIsCurrent(9, 9, 4, 5), false);
});
