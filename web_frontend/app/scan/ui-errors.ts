// Only translate known API errors. Drawing text, filenames and field values stay untouched.
const messages = new Map([
  ['PDF 调度器不可用', 'PDF 排程服務暫時無法使用'],
  ['请选择 PDF 文件', '請選擇 PDF 檔案'],
  ['PDF 文件超过大小限制', 'PDF 檔案超過大小限制'],
  ['上传文件不是有效 PDF', '上傳的檔案不是有效的 PDF'],
  ['扫描任务不存在', '掃描任務不存在'],
  ['上一轮页面处理仍在结束，请稍后重试', '上一輪頁面處理尚未結束，請稍後再試'],
  ['原 PDF 文件不存在，无法继续', '原始 PDF 檔案不存在，無法繼續處理'],
  ['当前任务状态无法继续', '目前的任務狀態無法繼續處理'],
  ['扫描缓存路径无效', '掃描快取路徑無效'],
  ['检验记录不存在', '檢驗記錄不存在'],
  ['没有可更新的检验字段', '沒有可更新的檢驗欄位'],
  ['不允许修改该图纸资料字段', '無法修改此圖紙資料欄位'],
  ['bbox 必须有四个整数', '選取範圍必須包含四個整數座標'],
  ['PDF 页面不存在', 'PDF 頁面不存在'],
  ['原始 PDF 页面不存在', '原始 PDF 頁面不存在'],
  ['手动画框区域过小', '手動框選的範圍太小'],
  ['任务已取消，无法识别截图', '任務已取消，無法辨識截圖'],
  ['当前记录无法重新识别', '目前的記錄無法重新辨識'],
  ['手动选框编号已用于其他区域，请重新框选', '此選框編號已用於其他區域，請重新框選'],
  ['截图区域过小', '截圖範圍太小'],
  ['当前任务没有可导出的截图文件', '目前的任務沒有可匯出的截圖檔案'],
  ['截图文件不存在', '截圖檔案不存在'],
  ['没有可切换的历史截图版本', '沒有可切換的歷史截圖版本'],
  ['截图版本索引无效', '截圖版本索引無效'],
  ['历史截图文件不存在', '歷史截圖檔案不存在'],
  ['模块不存在', '模組不存在'],
  ['模块截图尚未生成', '模組截圖尚未產生'],
  ['模块截图不存在', '模組截圖不存在'],
  ['Stage 1 总览尚未生成', 'Stage 1 總覽尚未產生'],
  ['模块 FAI 总览尚未生成', '模組 FAI 總覽尚未產生'],
  ['无权访问该文件', '沒有權限存取此檔案'],
  ['本页没有可读取编号的 FAI 标记。', '本頁沒有可讀取編號的 FAI 標記。'],
  ['请让选区包含一个可读取编号的 FAI 标记；当前没有唯一匹配，手动选框已保留。',
    '請只框選一個可讀取編號的 FAI 標記。已保留手動選框。'],
  ['PDF 本页没有可提取文字层，无法生成 FAI 初始框；请使用带文字层的 PDF。',
    '本頁沒有可擷取的文字層，無法建立 FAI 初始框。請使用含文字層的 PDF。'],
  ['PDF 本页文字提取失败，无法生成 FAI 初始框；请检查 spire_extraction.log。',
    '本頁文字擷取失敗，無法建立 FAI 初始框。請檢查 spire_extraction.log。'],
  ['缺少或无法读取 PDF 标记提取结果，无法生成 FAI 初始框；请检查依赖及提取日志。',
    '找不到或無法讀取 PDF 標記擷取結果，無法建立 FAI 初始框。請檢查相依套件及擷取紀錄。'],
  ['工作階段無效或已過期，請重新進入', '工作階段無效或已過期，請重新進入'],
  ['無權限存取未上傳的他人圖紙', '沒有權限存取尚未上傳的他人圖紙'],
  ['中央資料庫 PostgreSQL 尚未啟用', '系統儲存服務尚未就緒，請稍後再試'],
  ['中央資料庫 PostgreSQL 尚未啟用，暫無法建立帳號工作階段', '系統儲存服務尚未就緒，暫無法登入帳號'],
  ['此欄位已被其他使用者更新', '此欄位已被其他使用者更新'],
  ['僅管理員可查看完整修改紀錄', '僅管理員可查看完整修改紀錄'],
  ['僅管理員可恢復修改紀錄', '僅管理員可恢復修改紀錄'],
  ['僅管理員可存取運維日誌', '僅管理員可檢視運維日誌'],
  ['僅管理員可使用 0 度測試模式', '僅管理員可使用 0 度測試模式'],
  ['系統已鎖定禁止刪除中央共享圖紙', '系統已鎖定，無法刪除圖紙資料'],
  ['系統已鎖定禁止刪除中央共享任務', '系統已鎖定，無法刪除圖紙任務'],
  ['訪客模式或 0 度測試不支援校驗標記', '目前模式不支援校驗標記'],
  ['找不到對應的掃描任務', '找不到對應的掃描任務'],
  ['僅管理員可永久刪除中央資料庫圖紙', '僅管理員可永久刪除這份圖紙'],
  ['普通使用者請從 History 移除個人紀錄；永久刪除中央共享檔案僅限管理員',
    '請從 History 移除個人紀錄；永久刪除圖紙僅限管理員'],
  ['找不到該筆個人歷史紀錄', '找不到該筆個人歷史紀錄'],
  ['修改记录不存在', '修改紀錄不存在'],
  ['该检验记录当前已存在，无需重复恢复', '該檢驗紀錄目前已存在，無需重複恢復'],
  ['对应检验记录已不存在，请先恢复删除记录', '對應檢驗紀錄已不存在，請先恢復刪除紀錄'],
  ['历史截图文件已不存在，无法恢复', '歷史截圖檔案已不存在，無法恢復'],
]);

function mapKnownMessage(raw: string, fallback: string): string {
  const key = raw.trim();
  const rejected = key.match(/^(\d+) 个 FAI 文字候选缺少编号或编号冲突，未自动提交 Stage 3。$/);
  if (rejected) return `${rejected[1]} 個 FAI 文字候選項缺少編號或編號衝突，未自動提交至 Stage 3。`;
  return messages.get(key) ?? fallback;
}

export async function readErrorMessage(response: Response, fallback: string): Promise<string> {
  const text = await response.text().catch(() => '');
  let detail: unknown = text;
  try {
    const body = JSON.parse(text);
    detail = typeof body === 'string' ? body : body?.detail;
  } catch {
    // Plain-text responses use the same list of known messages.
  }
  if (typeof detail !== 'string') return fallback;
  return mapKnownMessage(detail, fallback);
}

export class UiError extends Error {
  status?: number;
  data?: unknown;
}

export async function requireOk(response: Response): Promise<void> {
  if (response.ok) return;
  const text = await response.text().catch(() => '');
  let parsed: unknown = undefined;
  let detail: unknown = text;
  try {
    parsed = JSON.parse(text);
    detail = typeof parsed === 'string' ? parsed : (parsed as { detail?: unknown })?.detail;
  } catch {
    // Plain-text error payload.
  }
  const message = typeof detail === 'string' ? mapKnownMessage(detail, '') : '';
  const error = new UiError(message);
  error.status = response.status;
  error.data = parsed;
  throw error;
}

export function uiErrorMessage(error: unknown, fallback: string): string {
  return error instanceof UiError && error.message ? error.message : fallback;
}
