import assert from 'node:assert/strict';
import test from 'node:test';
import { readErrorMessage, requireOk, UiError, uiErrorMessage } from '../app/scan/ui-errors.ts';

const fallback = '操作失敗，請稍後再試';

test('translates known FastAPI errors without exposing their JSON envelope', async () => {
  for (const [detail, expected] of [
    ['上传文件不是有效 PDF', '上傳的檔案不是有效的 PDF'],
    ['没有可更新的检验字段', '沒有可更新的檢驗欄位'],
    ['手动画框区域过小', '手動框選的範圍太小'],
    ['任务已取消，无法识别截图', '任務已取消，無法辨識截圖'],
    ['当前记录无法重新识别', '目前的記錄無法重新辨識'],
    ['手动选框编号已用于其他区域，请重新框选', '此選框編號已用於其他區域，請重新框選'],
    ['当前任务没有可导出的截图文件', '目前的任務沒有可匯出的截圖檔案'],
    ['没有可切换的历史截图版本', '沒有可切換的歷史截圖版本'],
    ['截图版本索引无效', '截圖版本索引無效'],
    ['历史截图文件不存在', '歷史截圖檔案不存在'],
    ['12 个 FAI 文字候选缺少编号或编号冲突，未自动提交 Stage 3。', '12 個 FAI 文字候選項缺少編號或編號衝突，未自動提交至 Stage 3。'],
  ]) {
    const response = Response.json({ detail }, { status: 422 });
    assert.equal(await readErrorMessage(response, fallback), expected);
  }
});

test('handles plain text and unreadable response bodies', async () => {
  const response = new Response('  扫描任务不存在\n', { status: 404 });
  assert.equal(await readErrorMessage(response, fallback), '掃描任務不存在');
  assert.equal(await readErrorMessage(response, fallback), fallback);
});

test('unknown, malformed and structured errors use the operation fallback', async () => {
  for (const text of [
    '', 'null', 'constructor', '<html>Bad Gateway</html>', '{"detail":"未预期错误"}',
    '{"detail":[{"msg":"validation failed"}]}', '{"detail":{"raw":"test"}}',
  ]) {
    assert.equal(await readErrorMessage(new Response(text), fallback), fallback);
  }
});

test('only explicitly localized errors are suitable for display', () => {
  assert.equal(uiErrorMessage(new UiError('無法儲存'), fallback), '無法儲存');
  for (const error of [new UiError(), new TypeError('Failed to fetch'), { message: 'debug' }, null]) {
    assert.equal(uiErrorMessage(error, fallback), fallback);
  }
});

test('preserves success payloads and status codes used by task recovery', async () => {
  const success = Response.json({ description: '关键尺寸', spc: '关键尺寸.png' });
  await requireOk(success);
  assert.deepEqual(await success.json(), { description: '关键尺寸', spc: '关键尺寸.png' });
  await assert.rejects(requireOk(Response.json({ detail: '扫描任务不存在' }, { status: 404 })),
    { status: 404, message: '掃描任務不存在' });
  await assert.rejects(requireOk(new Response('other', { status: 410 })), error =>
    error.status === 410 && uiErrorMessage(error, fallback) === fallback);
});
