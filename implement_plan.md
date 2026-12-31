# Qwen 图像模块盲测工具实施说明

## 2026-12-31：运维日志 7 天（168 小时）周期滚动覆盖与全量流式导出

### 改动方案

1. **后端时间片轮转与防爆盘兜底（`web_backend/logging_config.py`）**：
   - 新增环境配置读取：`CLAW_VIEW_OPS_LOG_RETENTION_DAYS`（默认 `7`，正整数，换算为 `retention_days * 24` 个 UTC 小时时间片）与 `CLAW_VIEW_OPS_LOG_MAX_TOTAL_BYTES`（默认 `524288000` 即 500 MB，硬上限防爆盘），继续保留 `CLAW_VIEW_OPS_LOG_ENABLED`、`CLAW_VIEW_OPS_LOG_PATH` 与单分片上限 `CLAW_VIEW_OPS_LOG_MAX_BYTES`（默认 10 MB）。
   - 重构线程安全的 `OpsJsonlHandler` 替代标准库 `RotatingFileHandler`：
     - 活跃文件保持 `web_data/logs/ops_runtime.jsonl`；跨 UTC 小时产生新日志或单分片超 `max_bytes` 时，将非空活跃文件原子归档至 `web_data/logs/archive/ops_runtime.YYYY-MM-DD-HH[.NNN].jsonl`（同小时多段自动递增 `.001`、`.002` 不覆写已有内容）。
     - 支持进程重启自动探测已有 `ops_runtime.jsonl` 的所属时间桶（读取最后一条有效 JSON 日志的 `timestamp`，回退文件 `mtime`），同小时直接追加，早于当前小时先补归档再新建；对时钟轻微回拨（当前时间桶早于活跃时间桶）保持安全追加不误删。
     - 写入新日志触发轮转（或单分片切分）后执行 `prune`：先删除时间桶早于 `current_bucket - (retention_hours - 1)` 小时的所有归档及 `mtime` 超期的旧版 `.1`～`.N` 轮转文件；再检查全部保留文件总体积，超过 `max_total_bytes`（默认 500 MB）时按时间从最旧分片开始额外淘汰。
     - 支持通过可选时间源 `now_fn` 注入确定性时钟，便于自动化测试快速验证多周期滚动。
   - 升级 `_ops_log_files()` 与 `read_ops_logs()`：按「当前活跃文件 → `archive/` 按 `(时间桶, 分片序号)` 倒序 → 兼容期内旧 `.1`～`.N`」扫描；返回对象保持全部既有字段兼容，并补充 `total_size_bytes` 与 `retention_days`；新增 `iter_ops_log_files_chronological()` 与 `iter_ops_log_download_chunks()` 按时间正序流式读取完整 7 天窗口日志。
2. **后端全量流式导出（`web_backend/app.py`）**：
   - 升级 `GET /api/admin/logs/download` 为 `StreamingResponse`（`media_type="application/x-ndjson"`），按时间正序流式合并输出当前 7 天窗口内所有保留归档与活跃文件，确保换行边界完整且避免大文件一次性载入内存或因并发轮转报错。
3. **前端运维日志页元信息展示（`web_frontend/app/ops-logs/ops-log-utils.ts`、`web_frontend/app/ops-logs/page.tsx`）**：
   - 扩展 `OpsLogsResponse` 增加可选字段 `total_size_bytes`、`retention_days`，新增纯函数 `formatOpsRetentionMeta()` 格式化顶部文件状态文案（展示总留存体积、归档数量与 `N 天滾動保留` 周期，兼容旧响应结构），`/ops-logs` 顶栏直接复用该纯函数。
4. **验证计划**：
   - 在 `tests/test_admin_ops_and_reanalyze.py` 新增确定性时钟测试，覆盖第 1～7 天保留、第 8 天同小时出现新日志淘汰第 1 天最开头分片而保留第 1 天后续小时、第 9～15 天多周期循环、空闲跳天不误删且复写即清超窗旧文件、进程重启续写/补归档、单分片与总容量兜底淘汰、旧版 `.1`～`.N` 兼容与过期清理、跨归档查询筛选及 `/api/admin/logs/download` 全量正序 NDJSON 导出。
   - 运行后端 `pytest` 回归、前端 `node --test tests/*.test.mjs`、`npm run lint`、`npm run build`、`next typegen` 及 `tsc --noEmit`。

### 实施与验证结果

- **后端 7 天滚动轮转与全量导出落盘**：
  - `web_backend/logging_config.py` 完成线程安全小时级滚动 `OpsJsonlHandler`（UTC 168 小时滑动窗口，活跃文件 `ops_runtime.jsonl` + 归档 `archive/ops_runtime.YYYY-MM-DD-HH[.NNN].jsonl`），新增 `CLAW_VIEW_OPS_LOG_RETENTION_DAYS`（默认 `7`）、`CLAW_VIEW_OPS_LOG_MAX_TOTAL_BYTES`（默认 `524288000` / 500 MB）并保留 `CLAW_VIEW_OPS_LOG_MAX_BYTES`（默认 10 MB）。额外强化了以下边界：归档分片序号按当前桶最大历史序号单调递增（防止早期分片因总容量被淘汰后序号回绕）、淘汰计算计入待写入字节数 `pending_bytes`、时钟轻微回拨保持 `effective_bucket` 单调不误删、活跃文件被外部移除时通过 inode 校验自动重开，以及旧版 `.1`～`.N` 轮转文件按 `mtime` 兼容读取与过期清理。
  - `read_ops_logs()` 新增 `total_size_bytes` 与 `retention_days` 并保持原有字段向后兼容；`web_backend/app.py` 的 `GET /api/admin/logs/download` 升级为 `StreamingResponse`，经 `iter_ops_log_download_chunks()` 按时间正序流式拼接完整留存窗口 JSONL。
- **前端元信息更新**：
  - `web_frontend/app/ops-logs/ops-log-utils.ts` 扩展 `OpsLogsResponse` 并新增 `formatOpsRetentionMeta()`；`web_frontend/app/ops-logs/page.tsx` 顶栏改为展示总留存体积、`N 天滾動保留` 与归档份数。
- **自动化验证结果**：
  - `python3 -m pytest -q tests/test_admin_ops_and_reanalyze.py`：**9 passed, 2 skipped**（未配置 `CLAW_VIEW_TEST_DATABASE_URL` 跳过 2 项 PG 测试；新增 2 项完整覆盖 7 天 / 168 小时第 1→8→15 天多周期滚动覆盖、空闲跳天、重启续写/补归档、时钟回拨、旧 `.1`～`.2` 兼容清理、单分片与总容量硬顶单调序号淘汰、跨归档倒序查询及 `/api/admin/logs/download` 正序全量流式导出，并核验默认配置为 7 天 / 10 MB / 500 MB）。
  - `CLAW_VIEW_OPS_LOG_ENABLED=false CLAW_VIEW_MAX_CONCURRENT_RUNS=1 python3 -m pytest -q tests/`：**126 passed, 10 skipped（PG）, 1 failed**（唯一失败为 `tests/test_multi_pdf_concurrency.py::test_k1_serial_and_k4_concurrent_with_5th_queued_and_peak_http_limits`，因沙盒禁止访问本机模拟 HTTP 端口报 `URLError: [Errno 1] Operation not permitted`，与本次改动无关）。
  - 前端：`node --test tests/*.test.mjs` **40/40 通过**（含 `formatOpsRetentionMeta` 新增测试），`npm run lint`（ESLint）、`npm run build`（vinext 生产构建）、`npx next typegen` 与 `npx tsc --noEmit` 全部零错误通过。

## 2026-12-31：绿框右上角框选历史与两处截图右上角缩放控制

### 改动方案（保留既有滚轮缩放与拖动平移基线）

1. **纯函数与画布导航协调**：
   - 完善 `web_frontend/app/scan/crop-history-position.ts`，计算绿框右上角历史控件在视口坐标中的最终位置：默认右对齐绿框右上角上方并留出手柄间隙；窄框时先向右避开左上角 `FAI` 标签，仅当触及视口右边界才抬至标签正上方堆叠；贴近视口顶边时自动退让至框内上沿（避开角点）或极矮框下沿；选框完全离开视口返回 `null` 隐藏。
   - 在 `web_frontend/app/scan/zoom-utils.ts` 补充 `computeCenterZoomAnchorScroll()`，按当前视口中心映射到图像像素点的位置换算缩放后滚动坐标（`1×` 居中态下精准对准图像中心，放大平移后保持当前视野中心原位）。
   - 在 `web_frontend/app/scan/use-canvas-navigation.ts` 返回 `zoomTo(nextIndex)` 方法，统一由内部 `pendingScroll` 与 `useLayoutEffect` 恢复滚动锚点，使按钮缩放与鼠标点击、滚轮缩放、左键拖动平移无状态竞争；同时继续屏蔽 `.crop-history-controls` 上的非空格手势。
2. **工作台组件改造（`web_frontend/app/scan/page.tsx`）**：
   - 将 `DrawingZoomControls` 泛化为通用 `ZoomControls`（支持 `ariaLabel`、`targetLabel`、`className`），主图工具栏、表格完整截图浮窗与审核图片共用同一套 `− / % / + / 1:1` 控件。
   - `CropPreview`：在 `.crop-preview-header` 右侧新增 `.crop-preview-actions`，放置 `ZoomControls` + 分隔线 + `.crop-preview-close` 关闭按钮；跟踪图片就绪态防止未加载时误锁 `0×0` 尺寸；接入 `useCanvasNavigation().zoomTo` 并在 `1× → 放大` 时锁定 `lockedBase`、回到 `1×` 时解锁并重置滚动。
   - `AuditPanel` + `AuditCropCanvas`：将「FAI 截圖」卡片头部与 `AuditCropCanvas` 内聚，右侧放置 `ZoomControls`（底图未就绪时禁用），提示语改为独立 `.audit-image-hint` 弹性省略；接入 `useCanvasNavigation().zoomTo` 与点击/滚轮/平移共享 `zoomIndex`，切记录随 `key={record.id}` 自动归零。
   - `InteractiveDrawing` + `CropHistoryControls`：将 `CropHistoryControls` 锚定到 `.drawing-image-layer` 内与 `.inline-crop-box` 同级，仅在存在绿框且 `crop_history_count > 1`（非待建行、非手动画框态）时显示；在控件容器与 `isInteractiveDrawingTarget` 双重阻断事件冒泡；移除常规模式底部 `.drawing-right-controls`，审核模式底部 `.audit-right-controls` 仅保留手动框选入口。
3. **样式与双主题兼容（`web_frontend/app/globals.css`）**：
   - 将 `.crop-preview-header button` 收窄为 `.crop-preview-close`，新增 `.crop-preview-actions`、`.crop-preview-divider` 及标题截断样式；将 `.audit-image-card > header span` 收窄为 `.audit-image-hint`，避免污染 `.drawing-zoom-readout`。
   - 完善 `.crop-history-controls` 紧凑深海青悬浮条在浅色与深邃黑藍双主题下的对比度、禁用态与悬停样式。
4. **验证计划**：
   - 补充 `web_frontend/tests/crop-history-position.test.mjs` 与 `web_frontend/tests/zoom-utils.test.mjs` 单元测试（覆盖窄框、靠顶/靠右/超大缩放、中心锚点换算等）。
   - 执行 `node --test tests/*.test.mjs`、ESLint、vinext 生产构建、`next typegen` 及 `tsc --noEmit`。
   - 使用本机 Chromium 对生产构建和模拟图纸接口进行双模式、双主题真实浏览器验证，覆盖绿框右上角历史切换及避让、两处截图右上角缩放按钮、锚点稳定性、与滚轮/点击/平移联动及重置逻辑。不涉及后端与技术栈变更。

### 实施与验证结果

- **定位与缩放协同落盘**：
  - `web_frontend/app/scan/crop-history-position.ts` 实现视口像素级避让定位：宽框默认右对齐绿框右上角上方并留出 `7px` 角点间隙；窄框在视口右侧有空间时顺标签右缘延伸，触达视口右边界才抬至标签正上方堆叠；贴顶退让至框内上沿（或极矮框下沿）时不再受左上标签水平约束，改按绿框右缘/左缘就近对齐；选框完全滚出视口返回 `null` 隐藏。
  - `web_frontend/app/scan/zoom-utils.ts` 新增 `computeCenterZoomAnchorScroll()`；`web_frontend/app/scan/use-canvas-navigation.ts` 暴露 `zoomTo(nextIndex)`，与指针点击/滚轮共用 `pendingScroll` 队列，无滚动竞争。
  - `web_frontend/app/scan/page.tsx` 与 `web_frontend/app/globals.css` 完成通用 `ZoomControls`、`CropPreview` 右上角 `.crop-preview-actions` + `.crop-preview-close` 样式隔离、`AuditCropCanvas` 卡片头部内聚与 `.audit-image-hint` 省略、`CropHistoryControls` 锚定绿框右上角并双重阻断事件冒泡及首帧同步定位。
- **自动化检查与浏览器实测**：
  - `node --test tests/*.test.mjs` 39/39 全部通过（含 `crop-history-position.test.mjs` 5 项与 `zoom-utils.test.mjs` 新增中心锚点测试）；`npm run lint`（ESLint）、`npm run build`（vinext 生产构建）、`npx next typegen` 与 `npx tsc --noEmit` 全部零错误通过。
  - 使用本机 Chromium 对 `vinext start` 生产构建与模拟图纸接口完成 6 组端到端验证并人工核查 5 张深浅双主题截图：常规/审核模式单版隐藏与底部历史条移除、人工修改后绿框右上角 `2/2 ↔ 1/2` 切换与防误触、窄框/靠右/靠顶/350% 固定尺度及滚出隐藏、表格完整截图浮窗 `100%～875%` 中心缩放/锁定视口/滚轮同步/`1:1` 复位、审核模式「FAI 截圖」右上角缩放/切 FAI 缓存就绪与归零/手动框选态隐藏/窄屏提示省略，以及浅色极简与深邃黑藍双主题视觉一致性全部通过。

## 2026-12-31：统一图纸和截图的滚轮缩放、左键平移与空格抓手

1. 在 `web_frontend/app/scan/use-canvas-navigation.ts` 统一处理局部滚轮事件、触控板增量、鼠标按下及指针捕获、拖动判定、按帧更新滚动位置、空格临时平移和取消清理。扩充 `zoom-utils.ts` 的缩放与平移计算，复用现有七档倍率。
2. 在 `web_frontend/app/scan/page.tsx` 接入 `InteractiveDrawing`、`AuditCropCanvas` 和 `CropPreview`，分别保留主图工具栏联动、审核截图实时绘制与浮窗尺寸锁定。确保点选、调整选框、角点和手动框选优先，空格抓手不改变标注。更新 `web_frontend/app/globals.css` 的光标和局部滚动样式。
3. 在 `web_frontend/tests/` 补充输入判定、锚点、平移边界等测试。运行前端全量单测、类型检查、ESLint 和生产构建，浏览器验证三处画布的缩放与平移、拖动与轻点互斥、编辑手势、空格与输入框、翻页及预览关闭。无需修改后端或增加依赖。

### 实施与验证结果

- 三处画布共用 `useCanvasNavigation`，每个视口独立处理滚轮增量、缩放锚点和指针捕获。滚轮按输入单位归一化，累计至 40 像素步进，同向步进最短间隔 65ms，反向或停顿超过 180ms 后清空累计。鼠标位移一旦超过 4px，当前手势即按拖动处理。平移按帧更新原生滚动位置，松手时应用最后一次位移。
- 根据各自容器的内边距计算缩放位置。审核截图用内容区计算适配尺寸，完整截图浮窗首次放大时锁定视口大小。主图保留工具栏视口中心缩放和选框编辑，空格抓手在输入框中不生效。
- `node --test tests/*.test.mjs` 33 项通过，ESLint、vinext 生产构建、`next typegen` 及 TypeScript 检查通过。
- 在本机 Chromium 中使用生产构建、模拟图纸和接口完成 9 组验证。常规与审核主图、审核截图、表格浮窗均通过七档双向缩放、边界、锚点、斜向拖动与点击区分检查。另验证了工具栏、表格滚动、关闭浮窗、跨区域松手、失焦与取消、切页、输入空格、FAI 锁定、空格越过选框平移、调框及新增框选。平移和缩放均未误发写请求。触控板增量由单测模拟，未用实体触控板或 Magic Mouse 验证。

## 2026-12-31：恢复入口和会话主题，扩展管理员组判定

1. 在 `web_frontend/app/layout.tsx` 首屏脚本中优先读取有效的 URL 主题，回退到本机偏好和默认深色。在 `session-state.ts` 恢复独立的主题字段和解析，沿用 JWT 优先及清参逻辑。在 `session.tsx` 用 `applySessionTheme` 应用服务端返回的有效主题，保留手动选择的本机偏好。
2. 在 `web_backend/auth.py` 的 `_resolve_is_admin()` 中将 `admin` 与现有配置的管理员组合并匹配，复用 `parse_groups()`、JWT 验签和查询参数认证流程。前端与各业务接口继续使用会话的 `is_admin`，沿用现有数据库结构及接口。
3. 更新前端登录入口测试和后端认证与权限测试。验证首屏、会话、清参、刷新和手动切换，分别覆盖查询参数、JWT、编码多组、相似组名、访客、白名单与管理员接口授权。运行前端单测、类型检查、ESLint、生产构建及后端相关测试，并在浏览器核验主题和身份显示。

### 实施与验证结果

- 额外修复了已登录用户只带新主题进入时刷新会恢复旧色的问题。`web_backend/store.py` 新增 `update_auth_session_theme()`，仅更新当前有效会话已有的 `theme` 列，不延长会话或修改权限。访客继续使用签名 Cookie。
- 前端 30 项单测通过。vinext 生产构建和 ESLint 通过。构建生成的路由类型与本机 Next.js 检查文件不匹配，运行 `next typegen` 后 `tsc --noEmit` 通过。
- 本机 Chromium 使用生产构建、FastAPI 和隔离 SQLite 数据完成 9 个场景验证，覆盖入口与会话配色、手动切换和刷新、仅更新主题、存储不可用、JWT 优先、地址栏清理、组授权、运维入口和工作台「0度測試」。未连接生产认证服务。
- 后端全量测试使用独立 PostgreSQL 15 容器及本机 `K=4` 配置，135 项中 131 项通过，认证与会话相关测试全部通过。取消、框选历史、删行和抽取优先级各有 1 项依赖单线程排队的测试失败，在改动前的 `e577812` 上也能复现。仅将这 4 项按 `K=1` 单独复跑，全部通过。未更改项目并发配置。

## 2026-12-30：前端主题与上游登录解耦

1. `web_frontend/app/layout.tsx` 保留深色 HTML 初始值，首屏脚本只读取 `localStorage['claw-view.theme.v1']`。
2. `web_frontend/app/session-state.ts` 从登录请求类型和参数解析中移除独立的 `theme` 字段，保留 URL 清理、JWT 原样传递、用户信息和任务定位。
3. `web_frontend/app/session.tsx` 取消登录成功时的主题写入，沿用本机主题切换和保存逻辑。后端会话协议保持兼容。

更新 `web_frontend/tests/session-collab.test.mjs` 并运行前端单测、类型检查、ESLint 和生产构建。在浏览器中分别检查首屏和会话建立后的主题，覆盖入口参数、旧会话、手动选择与刷新、无效存储及身份显示。

### 实施与验证结果

- 按上述方案落地。更新的 3 项登录入口测试在旧实现上失败，修改后前端 29 项测试全部通过。TypeScript、改动文件 ESLint 和 vinext 生产构建通过。
- 在本机生产构建中用 Chromium 模拟会话接口，分别在会话响应前后检查页面主题和背景色。9 个场景均通过，覆盖门户登录、旧会话、手动切色后刷新和重新进入、JWT、访客、无偏好、无效偏好及存储不可用。验证了管理员标记、地址栏清理和扫描页往返导航。未连接生产认证服务或部署服务器。

## 2026-12-30：统一深色首屏与本机 PDF 并发配置

### 改动方案

1. 调整 `web_frontend/app/layout.tsx` 的 HTML 初始主题和首屏脚本，以及 `web_frontend/app/theme.tsx` 的服务端快照与客户端回退值。无有效偏好时使用 `dark`，保留显式主题和已有偏好。
2. 将根目录本机 `.env` 中的 `CLAW_VIEW_MAX_CONCURRENT_RUNS` 设为 `4`。沿用后端已有的并发校验、调度与模型请求上限计算逻辑。

### 验证计划

检查无偏好、存储异常、手动保存和 URL 指定主题的首屏行为，运行前端测试、类型检查和相关后端测试。核对新进程及 Compose 读取的并发配置，并检查本机服务是否需要重新加载。

### 实施与验证结果

- 将 HTML 初始值和 React 服务端、客户端回退统一为 `dark`。首屏脚本只在读到有效主题时覆盖初始值。React 服务端渲染、9 组首屏脚本场景、手动切换保存、会话覆盖与刷新验证通过。
- 前端 28 项测试、TypeScript 类型检查、改动文件 ESLint、vinext 生产构建和独立 Next.js 构建均通过。检查了 `/`、`/scan`、`/compare`、`/ops-logs` 的预渲染 HTML。构建时从本地缓存按锁文件补齐缺失的原生依赖文件，版本未变。
- 本机 `.env` 及 Compose 解析均为 4。后端排队、调度与抽取相关测试 13 项通过。隔离临时库中的进程内测试使用模拟 PDF 处理函数，`/api/health` 显示 4 份运行、1 份排队、模型请求上限 12，释放槽位后 5 份全部结束。模拟 HTTP 峰值测试因本机端口监听受限未完成，未实测模型请求峰值。
- 当前项目未运行 Compose 服务，未启动或重启部署。根目录 `.env` 由 Git 忽略，并发配置仅适用于本机。

## 2026-12-30：双库跨存储统一排队估时与全局 FIFO 调度对齐（修复 0 度测试不显示排队时间）

### 改动方案

纯后端修复，前端既有 [queue-wait.ts](file:///Users/macsuper/Desktop/development_stage/Vision_Ironman_Max/web_frontend/app/scan/queue-wait.ts) 与 `/scan` 展示及 900ms 轮询逻辑无需改动：

1. **跨库联合只读排队估时（`web_backend/queue_estimator.py`）**：
   - 保留现有 `estimate_queue_wait(db, run_id, max_concurrent_runs)` 单库签名与行为完全兼容。
   - 抽离队列任务采样与历史耗时采样函数，新增 `estimate_queue_wait_across_stores(target_db, run_id, max_concurrent_runs, peer_stores=())`：
     - 确认目标任务为 `status = 'queued' AND delete_when_done = 0`，规范化其 UTC `created_at` 时间戳；
     - 从目标库连接与去重后的有效对端库只读连接收集所有占槽活跃任务、按规范化 UTC `(created_at, id)` 排在目标之前的排队任务，以及 `run_attempts`（与旧库 `inspection_timing`）匿名数值历史样本；对端库缺失或临时只读异常时安全降级不影响主流程；
     - 合并后统一交由既有 `_estimate_slot_duration()` 与 `simulate_slot_wait()` 计算 K 槽位最小堆排队位置与等待时长。
2. **快照接口透传对端存储与负载辅助方法（`web_backend/store.py`、`web_backend/app.py`）**：
   - `ScanStore.get_run_snapshot()` 新增可选参数 `peer_stores: Sequence[ScanStore] = ()`，当任务处于 `queued` 时调用跨库估时。
   - `ScanStore` 新增只读 `peek_next_queued()` 与 `queued_prescans_with_created_at()`（或扩展 `queued_prescans` 兼容包装），并在 `claim_next_queued_attempt()` 新增可选参数 `concurrency_limit: int | None = None`、`external_active: int = 0`（默认向后兼容），在跨库并发时准确记录全局 `concurrency_limit` 与 `active_load`。
   - `app.py` 的 `get_run()` 自动构造去重后的 `peer_stores`（`GUEST_STORE` 对应 `STORE`，`STORE` 对应 `GUEST_STORE`）传入 `get_run_snapshot()`，`queue_position` 同步使用跨库 `queue_wait["ahead_total"]`。
3. **跨库全局 FIFO 调度与预扫描对齐（`web_backend/task_queue.py`）**：
   - `TaskQueue._run()` 领取任务前先通过各库 `peek_next_queued()` 比较队头规范化 UTC `(created_at, id)`，按全局先来先服务顺序依次尝试领取，并传入全局 `concurrency_limit=self.max_concurrent_runs` 与 `external_active=other_active`。
   - `TaskQueue._run_prescan()` 同步按全局 `(created_at, id)` 顺序调度两库的待预扫描 PDF。
4. **回归测试（`tests/test_queue_estimator.py`、`tests/test_admin_ops_and_reanalyze.py`）**：
   - 覆盖中央库占槽 + 0 度测试/访客排队、0 度测试占槽 + 中央库排队、`K > 1` 混合占槽、`GUEST_STORE` 冷启动借用匿名历史样本、跨库全局 FIFO 领取及隔离性校验（SQLite + 真实 `postgres:15-alpine` 双端验证）。

### 验证计划

- 运行全量后端 `pytest`（含对接真实 `postgres:15-alpine` 集成测试）。
- 运行前端 `web_frontend/tests/queue-wait.test.mjs` 与 `git diff --check`。
- 核查当前运行的开发模式 `backend` 容器热重载及 `/api/health` 正常。

### 实施结果与验证

- 严格按方案完成 `web_backend/queue_estimator.py`、`web_backend/store.py`、`web_backend/app.py` 与 `web_backend/task_queue.py` 改动，并在 `tests/test_queue_estimator.py` 与 `tests/test_admin_ops_and_reanalyze.py` 补齐双库跨存储估时、冷启动匿名样本借用、全局 FIFO 调度及真实 PostgreSQL 15 端到端集成测试。
- 实际落地时对 `_build_reference_timing()` 采用惰性加载 `load_legacy_rates`，仅在当前活跃任务与两库 `run_attempts` 均无有效速率样本时回退查询旧表 `inspection_timing`，避免多余查询并完全保持单库兼容语义；`ScanStore._dedupe_peer_stores()` 按对象身份与 SQLite 解析路径去重，防止同实例重复计入。
- 开发模式 `vision_ironman_max-backend-1` 容器已通过 `StatReload` 自动热重载最新代码，`PostgreSQL NOTIFY` 监听器与调度器正常重启，`/api/health` 返回 200（`database_driver: postgresql`）。

| 检查项 | 执行结果 |
| --- | --- |
| `CLAW_VIEW_OPS_LOG_ENABLED=false CLAW_VIEW_TEST_DATABASE_URL=... python3 -m pytest -q tests/`（对接独立临时 `postgres:15-alpine` 容器） | **131/131 通过**（0 失败 / 0 跳过；含新增 5 项跨库回归测试：SQLite 双库双向排队估时与 `K=2` 混合占槽、`GUEST_STORE` 冷启动借用中央库匿名历史样本、`TaskQueue` 跨库全局 FIFO 领取、API 层 SQLite 与真实 `postgres:15-alpine` 双端验证 0 度测试/正式任务双向排队估时且不泄露中央库信息） |
| `cd web_frontend && node --test tests/*.test.mjs` | **28/28 通过**（含 `queue-wait.test.mjs` 6 项单测） |
| `git diff --check` | 通过，无空白或格式问题 |

## 2026-12-30：修复 PostgreSQL 手动调框与框选历史切换 500 故障及补齐 500 运维日志堆栈

### 改动方案

1. **修复两处 PostgreSQL 未定类型参数 SQL（`web_backend/store.py`）**：
   - `save_user_crop()`（`PUT /api/runs/{run_id}/records/{record_id}/crop`）与 `select_crop_revision()`（`POST /api/runs/{run_id}/records/{record_id}/crop/history`）原先使用 `last_modified_at = CASE WHEN ? IS NOT NULL THEN ? ELSE last_modified_at END`，在 PostgreSQL（`psycopg` v3）下因 `IS NOT NULL` 左侧参数缺少列类型上下文抛出 `IndeterminateDatatype: could not determine data type of parameter $8`。
   - 改为在 Python 层归一化 `actor = actor_username or None` 与 `modified_at = now if actor else None`，SQL 统一改为 `last_modified_by = COALESCE(?, last_modified_by)` 与 `last_modified_at = COALESCE(?, last_modified_at)`，使 PostgreSQL 与 SQLite 均能安全推断列类型。
2. **补齐 500 未捕获异常的运维日志堆栈（`web_backend/app.py`）**：
   - 在 `observe_http` 中间件捕获未处理异常并向 `logger.error("HTTP request failed", ...)` 透传 `exc_info`，使 `JsonFormatter` 将 `error_type`、`exception` 与结构化 `traceback` 同步落盘至 `web_data/logs/ops_runtime.jsonl`，便于在 `/ops-logs` 直接定位 500 根因。
3. **补充 PostgreSQL 与运维日志回归测试（`tests/test_shared_collaboration.py`、`tests/test_admin_ops_and_reanalyze.py`）**：
   - 在 `SharedCollaborationApiTests`（自动覆盖 SQLite 与 `PostgreSQLFullApiIntegrationTests` 真实 PostgreSQL 双驱动）中补齐 `PUT .../crop`（正常保存、409 行版本冲突、Admin 变更恢复）与 `POST .../crop/history` 端到端回归测试。
   - 在 `test_admin_ops_and_reanalyze.py` 补充 500 未捕获异常在 `ops_runtime.jsonl` 中携带 `error_type` / `exception` / `traceback` 的测试。

### 验证计划

- 运行 `pytest` 全量后端测试（含对接真实 `postgres:15-alpine` 实例的 PostgreSQL 集成测试）。
- 检查当前 Docker `backend` 容器状态，按需重建重启 `backend` 并验证在线接口正常。

### 实施结果与验证

- 严格按方案完成 `web_backend/store.py`（`save_user_crop`、`select_crop_revision`）、`web_backend/app.py`（`observe_http`）以及双驱动回归测试改动。
- 开发模式 `backend` 容器（`docker-compose.dev.yml` `uvicorn --reload`）已自动热重载加载最新代码，`PostgreSQL NOTIFY` 监听器与调度器正常启动，`/api/health` 返回 200。

| 检查项 | 执行结果 |
| --- | --- |
| `CLAW_VIEW_OPS_LOG_ENABLED=false CLAW_VIEW_TEST_DATABASE_URL=... python3 -m pytest -q tests/`（对接独立临时 `postgres:15-alpine` 容器） | **126/126 通过**（0 失败 / 0 跳过；含新增 `test_crop_update_history_switch_conflict_and_restore` 在 SQLite 与真实 PostgreSQL 15 双端验证 `PUT .../crop`、`POST .../crop/history`、409 行版本冲突、Admin 恢复与访客无 actor 保存，以及 `test_unhandled_500_writes_exception_and_traceback_to_ops_logs` 验证 500 堆栈落盘） |
| `git diff --check` | 通过，无空白或格式问题 |

## 2026-12-30：顶栏视觉引擎胶囊移除合并为欢迎语与首页主视觉右侧图案更新

### 改动方案

纯前端视觉与组件调整，不改动后端接口、认证逻辑或依赖：

1. **移除 `EngineStatusBadge` 并合并身份欢迎语（`web_frontend/app/theme.tsx`、`web_frontend/app/session.tsx`、`web_frontend/app/page.tsx`、`web_frontend/app/compare/page.tsx`、`web_frontend/app/globals.css`）**：
   - `theme.tsx`：移除不再使用的 `EngineStatusBadge` 组件及多余导入/常量。
   - `page.tsx` 与 `compare/page.tsx`：从 `.portal-header-right` 删除 `<EngineStatusBadge />`，两页顶栏保持严格一致。
   - `session.tsx`：更新 `IdentityBadge`，在状态点后以 `Have a nice day, {label}` 展示合并后的欢迎语（保留 `Admin` 角色徽标与已登录用户的登出按钮及无障碍标签）。
   - `globals.css`：清理 `.engine-status-pill` / `.engine-status-dot*` 样式及对应变量，新增 `.identity-badge-greeting` / `.identity-badge-greeting-prefix` 排版规则（`≤ 1050px` 隐藏前缀防止窄屏拥挤）。
2. **仅更新首页主视觉板右侧图案（`web_frontend/app/page.tsx`、`web_frontend/app/globals.css`）**：
   - `page.tsx`：保留 `.hero-plate` 全部现有文案、页脚与四角定位十字不变，仅重写 `.hero-plate-schematic` SVG（`viewBox="0 0 260 320"`、`preserveAspectRatio="xMaxYMid meet"`）：按参考图比例重绘外圈实线圆、内圈虚线圆、横纵点划线中心轴、高清晰度蓝色检测框、左上/右下实体蓝角点及顶部蓝色等宽标注 `FAI 12 · Ø42.00`。
   - `globals.css`：新增双主题 `--hero-plate-schematic-line` 变量并将 `.hero-plate-schematic` 的 `max-width` 校准为 `56%`，保证图案贴右齐边、比例与对比度还原参考图且不与主标题冲突。

### 验证计划

- 执行 `cd web_frontend && node --test tests/*.test.mjs`、`./node_modules/.bin/tsc --noEmit --incremental false`、`npm run lint`、`./node_modules/.bin/next build --webpack` 与 `git diff --check`。

### 实施结果与验证

| 检查项 | 执行结果 |
| --- | --- |
| `cd web_frontend && node --test tests/*.test.mjs` | **28/28 通过** |
| `cd web_frontend && ./node_modules/.bin/tsc --noEmit --incremental false` | 通过（0 类型错误） |
| `cd web_frontend && npm run lint` | 通过（0 错误 / 0 警告） |
| `cd web_frontend && ./node_modules/.bin/next build --webpack` | 通过（6/6 静态页面含 `/`、`/compare`、`/ops-logs`、`/scan` 全部预渲染通过） |
| `git diff --check` | 通过，无空白或格式问题 |

## 2026-12-30：精简提示条、管理员「0度測試」沙盒、禁止删除中央库与共享任务本地暂停

### 改动方案

1. **后端「0度測試」物理隔离与中央库禁删硬保护（`web_backend/app.py`、`web_backend/logging_config.py`）**：
   - `logging_config.py`：`JsonFormatter.fields` 新增 `zero_degree_test` 字段用于运维日志追踪。
   - `app.py`：
     - `POST /api/runs` 新增表单字段 `zero_degree_test: bool = Form(default=False)`；非管理员传入 `true` 返回 HTTP 403。管理员勾选 `zero_degree_test=true` 时，跳过 SHA-256 去重且零触碰中央 PostgreSQL，直接以专属隔离键 `admin_zero:{username}` 写入本地临时 `GUEST_STORE` 与 `GUEST_RUNS_DIR` 从零分析（`is_shared=False, zero_degree_test=True`）；未勾选时移除此前 `force_reanalyze=session.is_admin`，使管理员与普通用户上传行为完全一致。
     - `_resolve_run_context()` 支持管理员透明访问自身 `admin_zero:{username}` 本地临时任务，与中央共享图纸完全隔离。
     - `DELETE /api/admin/documents/{document_id}` 固定返回 HTTP 403 禁止永久删除；`DELETE /api/runs/{run_id}` 仅允许删除隔离本地临时任务（访客 / 0度測試），对任意中央共享任务一律返回 HTTP 403。
     - `POST /api/runs/{run_id}/cancel` 在共享任务被多人共用或存在多路活跃连接且未传 `force=true` 时，无论普通用户还是管理员均返回 `{"status": "detached"}`，不中断后台任务。
2. **前端提示条精简、「0度測試」按钮与共享任务本地暂停（`web_frontend/app/scan/page.tsx`、`change-log-drawer.tsx`、`ui-errors.ts`、`ops-log-utils.ts`、`globals.css`）**：
   - `scan/page.tsx`：移除 `sharedNoticeDismissed` 与状态 1/3/4 文案，`.scan-shared-notice` 仅在 `created.restored && created.is_shared` 时显示「已比對到相同圖紙，直接載入最新校驗結果。」；在顶栏 `.scan-header-actions` 为管理员新增「0度測試」切换按钮（默认关闭），勾选上传时随 `FormData` 提交 `zero_degree_test=true`；新增 `locallyPausedRunId` 状态，当 `cancelRun` 收到 `detached` 时立即停止本页轮询与 SSE、隐藏 AI 动效、顶栏展示「已暫停」与「繼續處理 / 選擇 PDF」，点击「繼續處理」解除本地暂停并刷新（若后台已停止则再调 `/resume`）。
   - `change-log-drawer.tsx`：移除底部「永久刪除這份圖紙」区域及回调，仅保留审计追溯与单条变更恢复。
   - `ui-errors.ts` & `ops-log-utils.ts` & `globals.css`：补齐中文错误映射（不暴露底层数据库措辞）、「0度測試」按钮/标签与「已暫停」状态点样式。

### 验证计划

- 同步更新后端测试（`tests/test_admin_ops_and_reanalyze.py`、`tests/test_shared_collaboration.py`、`tests/test_delete_record.py` 等），对接真实 `postgres:15-alpine` 实例验证：管理员未勾「0度測試」与普通用户去重一致、勾选「0度測試」零触碰 PostgreSQL 且独立运行、删除中央文档/任务一律 403、多人共用取消返回 `detached` 不影响他人。
- 运行全量前端单测、`tsc --noEmit`、`npm run lint`、`next build --webpack` 及 `git diff --check`。

### 实施结果与验证

- 实际落地额外在 `_stream_and_validate_pdf()` 增加 `compute_sha256: bool = True` 开关，使管理员「0度測試」上传跳过 SHA-256 计算并将 `pdf_sha256` 记为 `None` 写入隔离临时库；同步在 `POST /api/runs/{run_id}/verify` 禁止对访客/0度測試临时任务执行共享校驗标記，并在 `tests/test_spire_seed_pipeline.py` 补齐 `orchestrator.wait_for_stage1()` 消除临时目录清理竞态。

| 检查项 | 执行结果 |
| --- | --- |
| `CLAW_VIEW_TEST_DATABASE_URL=... python3 -m pytest -q tests/`（对接真实 `postgres:15-alpine` 实例 + 本地模拟 VLM 并发压测） | **123/123 通过**（0 失败 / 0 跳过；覆盖管理员未勾「0度測試」走正常 SHA-256 去重、勾选「0度測試」零触碰 PostgreSQL 与跳过 SHA-256、非管理员 403、禁止删除中央共享文档与共享任务 403、多人共用任务取消返回 `detached` 不影响后台及 `admin_zero_degree_test` 运维日志记录） |
| `cd web_frontend && node --test tests/*.test.mjs` | **28/28 通过**（含 `ops-log-utils.test.mjs` 新增 `0度測試` 标签用例） |
| `cd web_frontend && ./node_modules/.bin/tsc --noEmit --incremental false` | 通过（0 类型错误） |
| `cd web_frontend && npm run lint` | 通过（0 错误 / 0 警告） |
| `cd web_frontend && ./node_modules/.bin/next build --webpack` | 通过（6/6 静态页面全部预渲染通过） |
| `git diff --check` | 通过，无空白或格式问题 |

## 2026-12-30：管理员运维日志与上传强制重新分析

### 改动方案

1. **管理员身份判定与操作者日志上下文（`web_backend/auth.py`、`web_backend/logging_config.py`）**：
   - `auth.py`：在 `_resolve_is_admin()` 中增加 `username.strip().lower() == "admin"` 判定，与 `user=admin` 和环境变量白名单保持一致。
   - `logging_config.py`：参考 `llm-graph-builder` 的 `RotatingFileHandler` JSONL 轮转写法，新增线程安全 `OpsJsonlHandler` 持久落盘到 `web_data/logs/ops_runtime.jsonl`（支持 `CLAW_VIEW_OPS_LOG_ENABLED`、`CLAW_VIEW_OPS_LOG_PATH`、`CLAW_VIEW_OPS_LOG_MAX_BYTES`、`CLAW_VIEW_OPS_LOG_BACKUP_COUNT`），新增 `actor_context`（`ContextVar`）与扩展字段（`username`、`role`、`document_id`、`pdf_name`、`model`、`force_reanalyze`、`restored`、`reanalyzed`、`detail`），对高频正常轮询降噪（`ops_log=False`）并脱敏敏感键；新增 `read_ops_logs()` 支持跨轮转文件倒序读取与过滤统计。
2. **管理员上传强制重分析与运维日志接口（`web_backend/store.py`、`web_backend/app.py`、`web_backend/orchestrator.py`、`web_backend/extraction.py`）**：
   - `store.py`：`register_or_match_document()` 新增 `force_reanalyze: bool = False` 参数；命中已有 `documents(sha256)` 且 `force_reanalyze=True` 时，为同一 `document_id` 创建全新 `runs` 记录，更新 `documents.current_run_id` / `storage_path` / `file_size` / `data_version+1` / `verification_status='unverified'`，写入 `change_logs(action='admin_reanalyze')`，并返回 `(doc, new_run, restored=False, replaced_run_id=old_run_id)`。
   - `app.py`：
     - `POST /api/runs` 为管理员传入 `force_reanalyze=True`；若替换了运行中的旧 `run_id`，安全取消旧任务与排队抽取，向旧任务发 `document_reanalyzed` 通知并返回 `reanalyzed: True`；
     - 在 HTTP 中间件与关键业务端点注入 `actor_context` 并补充业务日志字段（对健康检查/正常 200 轮询与图片拉取降噪）；
     - 新增 `GET /api/admin/logs`、`GET /api/admin/logs/runs/{run_id}`、`GET /api/admin/logs/download` 三个管理员专用接口（非管理员一律 403，子进程日志读取做严格路径归属校验）。
   - `orchestrator.py` & `extraction.py`：在关键日志中补充 `pdf_name` / `model` 等诊断字段。
3. **前端管理员导航入口与 `/ops-logs` 页面（新增 `web_frontend/app/ops-logs/page.tsx`、`web_frontend/app/ops-logs/ops-log-utils.ts`；改造 `session.tsx`、`page.tsx`、`compare/page.tsx`、`scan/page.tsx`、`globals.css`）**：
   - 在 `session.tsx` 新增 `AdminOpsNavLink`，于 `/`、`/compare` 与 `/scan` 顶栏「版本比較」右侧仅向管理员渲染「運維日誌」入口（直达 `/ops-logs`）。
   - 实现 `/ops-logs` 页面：顶部系统状态条（引擎、并发槽位、级别计数、5s 自动刷新开关、手动刷新、下载 JSONL）、多维度筛选栏（级别/模块/关键词/条数）、参考 `llm-graph-builder` `<details>` 的可折叠结构化日志列表（含 JSON 详情、错误栈、跳转对应图纸与按需展开 `spire_extraction.log` / `pipeline.log`），兼容繁体中文与「淺色極簡 / 深邃黑藍」双主题。
   - `/scan` 上传逻辑支持 `reanalyzed` 提示「管理員上傳已觸發全新圖紙分析」。

### 验证计划

- 后端新增自动化测试覆盖：`username=admin` 识别、管理员重复上传强制创建新 `run_id` + 取消旧活跃任务 + 写入 `admin_reanalyze` 审计 + 普通用户后续命中新任务、`ops_runtime.jsonl` 轮转落盘/脱敏/降噪、`/api/admin/logs` 筛选与权限 403、`/api/admin/logs/runs/{run_id}` 子进程日志读取与下载，并跑全量 pytest（含既有回归测试）。
- 前端新增 `ops-log-utils.test.mjs` 单测，运行全量前端测试、`tsc --noEmit`、`npm run lint` 与 `next build --webpack`。

### 实施结果与验证

- 实际落地时为保持 `register_or_match_document()` 与既有调用方完全兼容，保留 3 元组返回值 `(doc, run, restored)`，将 `reanalyzed`、`replaced_run_id`、`replaced_run_status` 附着在返回的 `doc` 字典中；`actor_context` 在 HTTP 中间件初始化为可变字典引用，确保 FastAPI 同步线程池端点中写入的 `username`/`role` 同步体现在中间件最终 `http_request` 运维日志中；`web_frontend/app/scan/change-log-drawer.tsx` 同步新增 `admin_reanalyze`（「管理員重新分析」）动作标签。

| 检查项 | 执行结果 |
| --- | --- |
| `CLAW_VIEW_TEST_DATABASE_URL=... python3 -m pytest -q tests/`（对接真实 `postgres:15-alpine` 实例 + 本地模拟 VLM 并发压测） | **123/123 通过**（0 失败 / 0 跳过；含新增 `tests/test_admin_ops_and_reanalyze.py` 4 项测试，覆盖 SQLite + 真实 PostgreSQL 15 端到端：`username=admin` 判定、管理员重复上传强制建新 `run` + 取消旧活跃任务 + `admin_reanalyze` 审计 + 普通用户自动命中新任务、`ops_runtime.jsonl` 落盘/脱敏/轮询降噪/actor 透传、`/api/admin/logs*` 权限 403 与子进程日志读取） |
| `cd web_frontend && node --test tests/*.test.mjs` | **28/28 通过**（含新增 `tests/ops-log-utils.test.mjs` 3 项单测） |
| `cd web_frontend && ./node_modules/.bin/tsc --noEmit --incremental false` | 通过（0 类型错误） |
| `cd web_frontend && npm run lint` | 通过（0 错误 / 0 警告） |
| `cd web_frontend && ./node_modules/.bin/next build --webpack` | 通过（6/6 静态页面含 `/`、`/scan`、`/compare`、`/ops-logs` 全部预渲染通过） |
| `git diff --check` | 通过，无空白或格式问题 |

## 2026-12-30：PostgreSQL 共享图纸库、URL/JWT 身份识别、访客隔离与首页 History

### 改动方案

按照批准的 5 阶段方案落地，不迁移旧 SQLite 历史数据，正式共享库直接启用 PostgreSQL，访客使用物理隔离的本地临时 SQLite，涉及以下模块：

1. **PostgreSQL 持久层与双存储架构（新增 `web_backend/postgres.py`、`web_backend/postgres_001.sql`；改造 `web_backend/store.py`、`web_backend/queue_estimator.py`、`web_backend/task_queue.py`、`web_backend/orchestrator.py`）**：
   - `postgres.py` 实现 `PostgresRow`、`PostgresConnection`（安全 `?` → `%s` 绑定转换）、`psycopg_pool.ConnectionPool` 连接池、基于 `pg_advisory_xact_lock` 与 `claw_schema_migrations` 的版本化纯 SQL 迁移（不引入 Alembic/ORM），以及单连接常驻 `PgNotificationHub`（1 条独立 `LISTEN claw_document_changed` 连接 + 断线指数退避重连 + 内存按 `run_id` 扇出，SQLite 测试态降级内存扇出）。
   - `postgres_001.sql` 一次性定义完整正式库表结构：`users`、`auth_sessions`、`documents`（`sha256 UNIQUE`、`storage_path`、`current_run_id`、`data_version`、`verification_status`）、`user_documents`（`UNIQUE(username, document_id)`、`uploaded_filename`、`last_uploaded_at`、`hidden_at`）、`change_logs`（含删行快照支持恢复）、扩展后的 `runs`（`document_id`、`data_version`、`metadata_versions`、`verification_status`）与 `records`（`row_version`、`field_versions`、`last_modified_by`、`last_modified_at`），以及其余 7 张既有任务/进度/截图表。
   - `store.py` 重构为支持 PostgreSQL 与本地 SQLite 双驱动：统一 `transaction(run_id=..., record_id=..., snapshot=...)` 锁顺序，新增用户/会话、并发原子 `register_or_match_document`（`INSERT ... ON CONFLICT (sha256)`）、分页 History 查询与个人隐藏、字段/图纸资料/截图/删行乐观锁校验（抛结构化 `VersionConflictError`）、`change_logs` 记录与管理员恢复、`verification_status` 切换，以及访客过期清理。
   - `task_queue.py` 扩展支持同时调度中央库（`central_store`）与访客隔离库（`guest_store`），共用同一套 `K` 槽位执行池（模型请求严格 `≤ 3K`），并后台定期清理过期访客任务与临时目录；`orchestrator.py` 增加 `_worker_environment()` 白名单隔离，防止向 PDF/VLM 子进程透传数据库密码与 JWT 密钥。
2. **认证会话与全接口鉴权（新增 `web_backend/auth.py`；改造 `web_backend/app.py`）**：
   - `auth.py` 实现 JWT（PyJWT，算法白名单默认 `HS256`，兼容无 `exp` 载荷，验签失败明确拒绝不降级）与 URL 查询参数（`username`/`user_name`、`display_name`、`email`、`groups` URL 解码拆分、`user=admin`、`theme`）解析，签发 `HttpOnly; SameSite=Lax` Cookie + 标签页级 `context_id`；访客使用独立 HMAC 签名临时会话，全程仅路由至 `GUEST_STORE` 与 `web_data/guest_runs/`，零触碰 PostgreSQL。
   - `app.py` 新增 `/api/auth/session`、`/api/auth/me`、`/api/auth/logout`、`GET /api/runs`（分页 History）、`DELETE /api/history/{document_id}`、`GET /api/runs/{id}/events`（SSE + 25s 心跳 + `X-Accel-Buffering: no`）、`POST /api/runs/{id}/verify`、`GET /api/runs/{id}/changes`、`POST /api/runs/{id}/changes/{change_id}/restore`、`DELETE /api/admin/documents/{document_id}`；全部既有接口（含图片、编辑、重截、删行、续跑、取消、导出）接入统一会话鉴权（图片与 SSE 支持 Cookie + `ctx` 参数）、本人上传文件名展示/导出、共享取消规则及 409 版本冲突结构化返回，并收紧 CORS 配置。
3. **前端会话、首页 History 与工作台协同（新增 `web_frontend/app/session.tsx`、`web_frontend/app/session-state.ts`、`web_frontend/app/portal-history.tsx`、`web_frontend/app/scan/collaboration.ts`、`web_frontend/app/scan/run-sync.ts`、`web_frontend/app/scan/history-popover.tsx`、`web_frontend/app/scan/change-log-drawer.tsx`；改造 `layout.tsx`、`theme.tsx`、`page.tsx`、`compare/page.tsx`、`scan/page.tsx`、`scan/ui-errors.ts`、`globals.css`）**：
   - `layout.tsx` 与 `session.tsx` 首屏解析 URL `jwt` / 查询参数并换取会话，立即 `history.replaceState` 清除地址栏参数、应用 `theme` 配色、清理旧无归属 `localStorage` 任务指针；顶栏展示当前用户身份胶囊与登出。
   - 首页 [page.tsx](file:///Users/macsuper/Desktop/development_stage/Vision_Ironman_Max/web_frontend/app/page.tsx) 右栏原「檢驗流程」位置替换为 `PortalHistory`（参考图二布局：标题与笔数、Admin 筛选搜索、文件名/时间/检验点进度/状态/已校驗/上传者、点击「繼續 ↗ / 開啟 ↗」直达 `/scan`、个人移除确认、访客空态提示）。
   - `/scan` 接入轻量 History 快捷切换、保存状态提示、共享图纸首访轻提示、已校驗按钮、409 冲突对比弹窗（「使用最新數值 / 確認覆蓋」）、SSE 实时同步（防乱序快照覆盖）及 Admin 变更记录与单条恢复抽屉。
4. **部署与开发配置（`web_backend/requirements.txt`、`docker-compose.yml`、`docker-compose.dev.yml`、`nginx/default.conf`、`run_claw_view.py`）**：
   - 后端依赖新增 `psycopg[binary,pool]` 与 `PyJWT`；Compose 新增 `postgres:16-alpine` 服务及持久化卷与健康检查；Nginx 为 `/events` 路由关闭 `proxy_buffering`；`run_claw_view.py` 兼容本地带/不带 PostgreSQL 启动。

### 验证计划

- 后端新增认证/JWT/查询参数/访客物理隔离/全局 SHA-256 并发去重/History 排序与隐藏/字段与图纸资料与截图 409 冲突/变更日志与 Admin 恢复/SSE 通知及 PostgreSQL 驱动测试，同步适配并运行全量既有 108 项回归测试（含真实 PostgreSQL 实例集成测试，视环境可用性）。
- 前端新增会话解析、版本冲突合并与同步纯函数单测，运行全量前端测试、`tsc --noEmit`、`npm run lint` 与 `next build --webpack`。

### 实施结果与验证

- 实际落地额外将 `web_backend/page1_layout.py` 子进程环境变量同步改为白名单隔离，并在 `web_backend/auth.py` 中对 `PyJWT` 不可用的纯离线环境提供等时间 `HMAC-SHA256/384/512` 回退验签，同时兼容不含 `exp` 与含 URL 编码 `groups` 的上游 JWT 载荷；未携带新 URL 参数的页面刷新自动复用现有有效会话 Cookie，登出或跨标签页切换身份通过 `X-Claw-Context` 隔离即时失效旧会话。`docker-compose.yml` 中的 PostgreSQL 服务已适配服务器本地镜像为 `${POSTGRES_IMAGE:-postgres:15-alpine}`（兼容官方 `postgres:12`～`17`）。
- 前端新增 `web_frontend/app/portal-history.tsx` 直接替换门户首页 `/` 右栏原「檢驗流程」区块（呈现文件名、页数/检验点/标题栏状态/校驗徽标、Admin 上传者信息与搜索筛选、「繼續 ↗ / 開啟 ↗」直达 `/scan`、个人移除确认与访客空态提示），并在 `/scan` 顶栏同步提供 `HistoryPopover`、实时保存态、`verify` 切换、409 冲突对比弹窗与 Admin `ChangeLogDrawer`（含单条恢复与永久删除共享图纸）。

| 检查项 | 执行结果 |
| --- | --- |
| `CLAW_VIEW_TEST_DATABASE_URL=... python3 -m pytest -q tests/`（对接真实 `postgres:16-alpine` 实例 + `psycopg` + `PyJWT` + 本地模拟 VLM 并发压测） | **119/119 通过**（0 失败 / 0 跳过；含新增 `tests/test_shared_collaboration.py` 11 项测试，覆盖 SQLite + 真实 PostgreSQL 16 双端端到端：URL 查询与 JWT 验签/拒错、访客物理隔离零触碰中央库、4 并发 `ON CONFLICT(sha256)` 原子去重、History 权限与按用户文件名导出、同/异字段 409 冲突、校验态流转、变更日志与 Admin 字段/元数据/删行恢复、共享取消与永久删除、真实 PG `LISTEN/NOTIFY` 及子进程凭证隔离） |
| `cd web_frontend && node --test tests/*.test.mjs` | **25/25 通过**（含新增 `tests/session-collab.test.mjs` 4 项单测） |
| `cd web_frontend && ./node_modules/.bin/tsc --noEmit --incremental false` | 通过（0 类型错误） |
| `cd web_frontend && npm run lint` | 通过（0 错误 / 0 警告） |
| `cd web_frontend && ./node_modules/.bin/next build --webpack` | 通过（5/5 静态页面含 `/`、`/scan`、`/compare` 全部预渲染通过） |
| `docker compose config --quiet` | 通过（默认 `postgres:15-alpine`、支持 `POSTGRES_IMAGE` 覆盖与依赖拓扑校验通过） |
| `git diff --check` | 通过，无空白或格式问题 |
| 浏览器真机交互核查 | 待用户在启动 Docker Compose (`postgres` + `backend` + `frontend` + `proxy`) 后直接体验门户 `/` 右栏 History、JWT/URL 入口跳转及双窗口 SSE 协同同步 |

## 2026-12-29：拖拽调整框配色改为精密深海青

### 改动方案

纯 CSS 局部配色改动，不涉及 TSX 结构、交互逻辑、后端或依赖变更：

1. **`web_frontend/app/globals.css`**：
   - `.inline-crop-box`：`border` 由 `1.5px dashed #eab308` 改为 `1.5px dashed #0d9488`，`background` 由 `rgba(250, 204, 21, 0.09)` 改为 `rgba(13, 148, 136, 0.06)`，`box-shadow` 由 `0 0 0 1px rgba(9, 9, 11, 0.42)` 改为 `0 0 0 1px rgba(17, 94, 89, 0.22)`。
   - `.inline-crop-label`：`background` 由 `var(--sig-sel)` 改为 `#0f766e`。
   - `.crop-handle`：`background` 由 `var(--sig-sel)` 改为 `#0f766e`。
   - 全站 `--sig-sel` 变量及拖拽框几何尺寸、圆角、定位与拖拽事件均保持不变。

### 实施结果与验证

| 检查项 | 执行结果 |
| --- | --- |
| `cd web_frontend && node --test tests/*.test.mjs` | **21/21 通过** |
| `cd web_frontend && ./node_modules/.bin/tsc --noEmit --incremental false` | 通过（0 类型错误） |
| `cd web_frontend && npm run lint` | 通过（0 错误 / 0 警告） |
| `cd web_frontend && ./node_modules/.bin/next build --webpack` | 通过（5/5 静态页面含 `/`、`/scan`、`/compare` 全部预渲染通过） |
| `git diff --check` | 通过，无空白或格式问题 |

## 2026-12-29：门户与对比页宽屏比例校准、审核按钮边框对齐与隐藏开发角标

### 改动方案

汇总落地 UI 改版后的三项视觉与开发体验微调，不涉及后端或依赖变化：

1. **门户页与对比页宽屏比例校准（`web_frontend/app/globals.css`、`web_frontend/app/compare/page.tsx`）**：
   - 将 `.portal-container` 与 `.compare-main` 扩宽至 `min(1580px, 90vw)` 并配置纵向居中与响应断点（`≤1050px` 堆叠、`≤760px` 满宽顶对齐）；放大 `.hero-plate`（`clamp(410px, 50vh, 560px)`）、标题字号（`clamp(38px, 3.8vw, 62px)`）、右侧三步流程与底部入口缩略图（`clamp(128px, 10.5vw, 168px)`）。
   - 重排 `compare/page.tsx` 为与首页对称的 `1fr : 1.32fr` 左右双栏（`.compare-layout`），左侧呈现标题、说明、三项核心能力预览与 `40px` 操作按钮，右侧呈现等尺寸级的双图纸 `REV A / REV B` 差异线框板；顶栏右侧补齐 `EngineStatusBadge` 消除切页跳动。
2. **「審核模式」按钮边框统一（`web_frontend/app/globals.css`）**：
   - 将 `.audit-mode-toggle` 常规态由透明无框改为 `border: 1px solid var(--border-strong); color: var(--text-primary)`，与同栏「繼續處理 / 選擇 PDF」对齐，并移除深色模式下悬停时的冗余 `outline`。
3. **关闭 Next.js 左下角调试角标（`web_frontend/next.config.ts`）**：
   - 配置 `devIndicators: false`，在本地 `next dev` 开发模式彻底隐藏左下角黑色 `N` 圆形指示器。

### 实施结果与验证

| 检查项 | 执行结果 |
| --- | --- |
| `cd web_frontend && node --test tests/*.test.mjs` | **21/21 通过** |
| `cd web_frontend && ./node_modules/.bin/tsc --noEmit --incremental false` | 通过（0 类型错误） |
| `cd web_frontend && npm run lint` | 通过（0 错误 / 0 警告） |
| `cd web_frontend && ./node_modules/.bin/next build --webpack` | 通过（5/5 静态页面含 `/`、`/scan`、`/compare` 全部预渲染通过） |
| `git diff --check` | 通过，无空白或格式问题 |

## 2026-12-29：深邃黑藍主题提亮与工作台顶部导航条

### 改动方案

纯前端改动，不涉及后端与依赖：

1. **`web_frontend/app/globals.css`**：重设 `html[data-theme='dark']` 背景阶梯（`#0d1117 / #111722 / #161d2a / #1b2332`），`--border-hair / --border-subtle / --border-strong / --nav-pill-border / --hero-plate-border / --thumb-plate-border / --sheet-border` 统一改为 `#6FC3DF` 系（结构线 0.6–1.0 透明度、表格内部网格 0.32）；新增 `.app-strip` 顶部导航条样式（下划线页签 + 右侧主题分段）、`.theme-icon-toggle` 圆形主题图标按钮与 `.scan-breadcrumb-file` 面包屑文件名样式。
2. **`web_frontend/app/theme.tsx`**：新增 `ThemeIconToggle`（日/月图标单键切换）。
3. **`web_frontend/app/scan/page.tsx`**：在 `scan-header` 之上渲染 `.app-strip`（`門戶頁` / `工作台 · 常規模式` / `工作台 · 審核模式` / `版本比較` + `ThemeSwitch`）；顶栏左侧面包屑改为 `Claw View / {pdf_name}`，中部移除重复文件名，右侧以 `ThemeIconToggle` 替换紧凑分段开关。

### 实施结果与验证

| 检查项 | 执行结果 |
| --- | --- |
| `cd web_frontend && node --test tests/*.test.mjs` | **21/21 通过** |
| `cd web_frontend && ./node_modules/.bin/tsc --noEmit --incremental false` | 通过（0 类型错误） |
| `cd web_frontend && npm run lint` | 通过（0 错误 / 0 警告） |
| `cd web_frontend && ./node_modules/.bin/next build --webpack` | 通过（5/5 静态页面含 `/`、`/scan`、`/compare` 全部预渲染通过） |
| `git diff --check` | 通过，无空白或格式问题 |

## 2026-12-29：全站高科技极简双主题 UI 改版与无遮挡高清晰工作台

### 改动方案

本次为纯前端视觉体系与工作台布局重构，不改动后端接口、数据库或外部依赖，涉及模块如下：

1. **共享主题与品牌基础组件（新增 `web_frontend/app/theme.tsx`、更新 `web_frontend/app/layout.tsx`）**：
   - 在 `layout.tsx` 的 `<head>` 注入极小无依赖防闪烁脚本，首屏读取 `localStorage['claw-view.theme.v1']`（默认 `'light'`）并设置 `<html data-theme="..." suppressHydrationWarning>`。
   - 新增客户端模块 `theme.tsx`，使用 `useSyncExternalStore` 导出 `useAppTheme` / `setAppTheme`（零水合警告并跨标签页同步）、`ThemeSwitch`（「淺色極簡 / 深邃黑藍」分段开关，工作台窄屏自动精简为图标）、`BrandMark` 几何品牌标，以及探测 `GET /api/health` 的 `EngineStatusBadge`（「視覺辨識引擎就緒」/「引擎連線中」）。
2. **门户页与版本对比页重构（`web_frontend/app/page.tsx`、`web_frontend/app/compare/page.tsx`）**：
   - 重构首页 `/`：顶部三段式导航（左 `BrandMark` + `Claw View`、居中胶囊导航 `總覽 / 智慧掃描 / 版本比較` 且无独立月亮图标、右侧 `EngineStatusBadge` + `ThemeSwitch`）；主视觉采用极淡冷灰/冰蓝科技材质板展示「從圖紙到數據，從檢驗到交付。」与右侧不重叠的极淡 CAD 投影线框（标题下方不放冗余按钮），右栏展示精炼产品介绍与三步「檢驗流程」（`01 智慧解析` / `02 聯動復核` / `03 標準交付`），底部双栏极简入口跳转 `/scan` 与 `/compare`。
   - 重构 `/compare` 占位页：接入统一顶栏、`ThemeSwitch` 及双版本差异线框示意。
3. **扫描工作台无遮挡与高清晰升级（`web_frontend/app/scan/page.tsx`）**：
   - 顶栏改为 `44px` 默认无框轻控件结构，保留全部状态（含 `queue-wait.ts` 排队等待时间与 `finalizing_metadata`「正在完成圖紙資料」、全图检验点进度与估时、审核模式/续跑/取消/上传按钮）并右侧挂载紧凑版 `ThemeSwitch`（不提供 AI 扫光关闭开关）。
   - 将 `.drawing-toolbar` 移入 `.drawing-panel` 顶部常规流（位于 `.drawing-content-area` / `.drawing-viewport` 外部上方），配合 `DrawingZoomControls` 内联实时倍率读数（`100%–875%`）与 `− / + / 1:1` 轻控件，从物理结构上根除任何缩放倍率下遮挡图纸的可能；同步将 `applyDrawingZoom` 及 `drawingBaseWidth` 计算中的内边距由 `(28, 72)` 调整为与新 `.drawing-stage` 一致的 `(16, 16)`，确保点击定点缩放与工具栏三键视口中心缩放精准无偏移。
   - 左侧面板将「檢驗資訊」标题栏压缩为 `32px` 紧凑条（含实时「N 筆擷取中」提示），检验表补充 `<colgroup>` 精确列宽（总最小宽 `848px`），表头完整不截断、数值列强制单行等宽对齐、窄分栏时横向滚动且冻结 `No.` 列。
4. **双主题与极简工业样式系统（`web_frontend/app/globals.css`）**：
   - 使用 `html[data-theme='light']`（「淺色極簡」）与 `html[data-theme='dark']`（「深邃黑藍」）CSS 变量系统重写全站样式：中性哑光表面阶梯、低干扰细结构线、默认无框悬停轻浮现控件、纯净无网格图纸画布、AI 工程蓝（`#1d64b8` / 深色 `#60a5fa`）与人工选中橙/黄（`#ea580c` / `#f97316`）分色动效，并完整覆盖 `<=1260px / <=1050px / <=900px / <=760px / <=540px` 响应式断点。

### 实施结果与验证

| 检查项 | 执行结果 |
| --- | --- |
| `cd web_frontend && node --test tests/*.test.mjs` | **21/21 通过**（覆盖缩放锚点、手动新增合并、繁体错误映射、排队等待与「正在完成圖紙資料」） |
| `cd web_frontend && ./node_modules/.bin/tsc --noEmit --incremental false` | 通过（0 类型错误） |
| `cd web_frontend && npm run lint` | 通过（0 错误 / 0 警告） |
| `cd web_frontend && ./node_modules/.bin/next build --webpack` | 通过（5/5 静态页面含 `/`、`/scan`、`/compare` 全部预渲染通过） |
| `git diff --check` | 通过，无空白或格式问题 |
| 真实浏览器视觉与交互核查 | 待用户在本地启动服务后直观验收双主题观感、零遮挡缩放与窄分栏横向滚动手感 |

## 2026-12-29：首页图纸资料抽取与 PDF 槽位解耦

### 改动方案

在不突破 `3K` 客户端模型并发上限的前提下，解除首页标题/资料抽取对 PDF 执行槽位与排队估时的阻塞，涉及以下模块：

1. **调度器立即释放槽位（`web_backend/task_queue.py`）**：
   - `_execute_run()` 在全部自动检验点字段抽取完成后不再阻塞等待 `stage1_pending(run_id)`，直接调用 `finish_attempt()` 写入终态并释放槽位，立即唤醒协调线程领取下一份排队的 PDF；首页任务继续留在容量为 `K` 的 `_STAGE1_EXECUTOR` 中完成并回填（后一份 PDF 的首页任务自然在 K 池排队，总并发严格 ≤ `3K`）。
   - 若任务在执行期间被请求删除（`delete_when_done=1`）且收尾时仍有后台首页或抽取任务在途，转交独立后台清理线程等待其退出后再删除目录，既保证目录安全又不卡住 PDF 槽位。
2. **排队估时移除标题拖尾项（`web_backend/queue_estimator.py`）**：
   - 槽位占用公式简化为 `remaining_prep + point_seconds`，移除 `metadata_seconds` 的 `max(...)` 拖尾与冷启动 3 秒收尾兜底；对于正在收尾且剩余自动点为 0、预处理已完成的活跃任务返回 `0.0s`，让后序任务直接进入「即將開始處理」而非虚假倒计时。
3. **状态信号、记账与取消保护（`web_backend/store.py`、`web_backend/app.py`）**：
   - `store.record_metadata_time()` 移除 `AND finished_at IS NULL` 过滤，确保释放槽位后完成的首页耗时仍可准确落库。
   - `store.request_cancellation()` 新增 `has_background_stage1` 参数，`app.py` 的 `POST /cancel` 传入 `stage1_pending(run_id) > 0`，确保在「任务已结单、仅剩标题在途」时取消也能拦截迟到元数据写回。
   - `app.py` 的 `GET /api/runs/{run_id}` 将 `progress.finalizing_metadata` 覆盖 `status in {'extracting', 'completed', 'partial_failed'}` 且 `stage1_pending > 0`、`pending_auto == 0`。
4. **前端收尾文案与 0 秒等待适配（`web_frontend/app/scan/queue-wait.ts`）**：
   - `getRunStatusLabel()` 在 `extracting`、`completed`、`partial_failed` 且 `finalizingMetadata === true` 时统一显示「正在完成圖紙資料」，标题完成后自动切回「處理完成」。
   - `formatQueueWaitSummary()` 在 `basis !== 'unknown'` 且 `estimated_seconds === 0` 时展示「即將開始處理」。

### 实施结果与验证

- 实际落地额外将 `store.cancellation_requested()` 扩展为对 `delete_when_done=1` 生效，确保任务已释放槽位、仅剩后台标题运行时若收到删除请求可尽快中止后台首页任务并安全删除目录。

| 检查项 | 执行结果 |
| --- | --- |
| `python3 -m pytest -q tests/`（含本地模拟 VLM 服务） | **108/108 通过**（含 `test_pending_page1_metadata_releases_slot_immediately_for_next_pdf_within_k_limit` 与 `test_slot_estimate_excludes_async_metadata_tail_and_zero_remaining_starts_immediately`，验证 `K=1` 下 PDF 1 仅剩标题时 PDF 2 立即获得槽位并完成、首页池峰值严格 ≤ `K`、标题随后正常回填与记账、取消拦截与延迟删目录安全） |
| `cd web_frontend && node --test tests/*.test.mjs` | **21/21 通过**（覆盖 `completed`/`partial_failed` + `finalizingMetadata` 显示「正在完成圖紙資料」及 `0s` 等待显示「即將開始處理」） |
| `cd web_frontend && ./node_modules/.bin/tsc --noEmit --incremental false` | 通过（0 类型错误） |
| `cd web_frontend && npm run lint` | 通过（0 错误 / 0 警告） |
| `cd web_frontend && ./node_modules/.bin/next build --webpack` | 通过（5/5 静态页面含 `/scan` 编译通过） |
| `git diff --check` | 通过，无空白或格式问题 |

## 2026-12-29：单参数多 PDF 并发调度与智能排队等待时间估算

### 改动方案

在保持单后端进程、SQLite（WAL）与 Docker Compose 部署不变的前提下，一次交付 `K = 1～4` 并发能力（默认 `K = 1`）：

1. **统一并发配置与监控（`web_backend/model_settings.py`、`web_backend/metrics.py`、`monitoring/alerts.yml`、`.env`）**：
   - 在 `model_settings.py` 加载项目根目录 `.env`（不覆盖已有进程环境变量），新增不可变 `ConcurrencySettings(max_concurrent_runs)` 及 `model_concurrency_limit = 3 * K`，严格校验 `CLAW_VIEW_MAX_CONCURRENT_RUNS` 为正整数（未设置默认 `1`，非法值启动即抛出 `ValueError`）。
   - `metrics.py` 新增 `claw_run_capacity`、`claw_run_available_slots`、`claw_model_capacity`、`claw_prescan_active`；`monitoring/alerts.yml` 的 `ExtractionBacklog` 阈值改为随 `claw_run_capacity` 联动（`> 10 * clamp_min(claw_run_capacity, 1)`）。`.env` 默认配置 `CLAW_VIEW_MAX_CONCURRENT_RUNS=1`。
2. **SQLite 增量迁移、事务加固与耗时采样（`web_backend/store.py`）**：
   - `runs` 增量新增 `estimated_points`、`estimated_pages`、`prescan_status`、`attempt_id`、`plan_ready`（老库已有计划自动回填 `plan_ready=1`），新增 `run_attempts` 表及排队/耗时索引。
   - 新增 `claim_next_queued_attempt(max_concurrent_runs)`、`finish_attempt()`、`record_preprocess_time()`、`record_metadata_time()`、`queued_prescans()`、`set_prescan_result()`、`pending_auto_extraction_count()`、`active_run_count()`、`is_attempt_active()` 等原子接口；`save_user_crop()` 返回递增后的新 `crop_version`；在 `update_run()` 等写路径补齐 `attempt_id` 校验，并为 `save_stage2_progress()`、`update_record_fields()`、`update_run_metadata()`、`set_extraction_status()`、`update_refinement()` 补齐 `BEGIN IMMEDIATE`；将 `latest_matching_pdf()` 的大文件 SHA-256 补算移出写事务避免阻塞并发。
   - 自动检验点采样校准时同步回填当前 `run_attempts` 的 `seconds_per_point`、`completed_points` 与采样窗口实际并发度，收尾仅等待未人工覆写的自动检验点抽取，避免用户持续人工调框卡死 PDF 槽位。
3. **K 槽位排队估时模块（新增 `web_backend/queue_estimator.py`）**：
   - 实现独立的纯函数 `simulate_slot_wait()` 与单事务只读查询 `estimate_queue_wait(db, run_id, max_concurrent_runs)`。
   - 参考速度同时纳入 `completed` 与 `partial_failed` 历史有效样本并按相近实际负载优先匹配，实时校准采用中位数抗抖动；首页与检验点并行按 `max` 计算；对 0 点图纸与 `cancelling` 槽位给出合理初估兜底，防止单个前序任务拖垮整队估算。
4. **多槽位调度、首页并发、抽取池与 PyMuPDF 隔离（`web_backend/task_queue.py`、`web_backend/orchestrator.py`、`web_backend/extraction.py`、`web_backend/page1_layout.py`、`spire_fai_markers.py`）**：
   - `task_queue.py` 升级为「单协调线程 + K 容量 PDF 执行池 + 单槽低优先级预扫描线程 + 活跃任务登记表」，实现单任务异常隔离、统一收尾顺序（Stage 3 → 自动字段抽取 → 首页后台任务 → 写终态 → 延迟删目录 → 释放槽位）与优雅停机回收。
   - `page1_layout.py` 将 PyMuPDF 首页裁切隔离至可取消进程组子进程（`python -m web_backend.page1_layout`），根除多线程调用 `fitz` 风险。
   - `spire_fai_markers.py` 使用唯一临时文件名原子落盘并新增 `count_estimated_fai_points()`；`orchestrator.py` 实现预扫描与正式扫描的按 `run_id` 单飞（single-flight）共享与缓存复用、Stage 1 线程池容量跟随 `K`、显式传入 `--recovery-workers 1`、修复 `validate_pdf()` 仅读 5 字节、并为 Poppler `pdftoppm` 增加轻量并发信号量背压（最多 2 路同时渲染）。
   - `extraction.py` 升级为 K 线程「人工 FIFO 优先 + 自动按 PDF 轮转」调度器，按 `(run_id, record_id, crop_version)` 登记 Future，支持 `before_version` 精确取消与优雅排空停机。
5. **大图内存优化（`qwen_module_fai_pipeline.py`、`stage1_module_detector.py`）**：
   - 在 `--seeds-only` 模式下直接复用已解码的 `large_image` 并通过文件拷贝替代重复 PNG 重编码；消除已为 RGB 模式图像的冗余 `.convert("RGB")` 拷贝（含 `run()`、`save_jpeg()` 与 `stage1_module_detector.draw_detections()`），在 Stage 3 提交前立即释放 `marked` 副本，并在各阶段结束及时关闭临时图像。
6. **后端接口与前端排队体验（`web_backend/app.py`、`web_frontend/app/scan/queue-wait.ts`、`web_frontend/app/scan/page.tsx`、`web_frontend/app/globals.css`）**：
   - 扩展 `GET /api/health`、`GET /api/runs/{run_id}`（返回 `queue_wait` 与 `progress.finalizing_metadata`），并在 `PUT /crop`、`POST /crop/history`、`POST /resume`、`DELETE /runs/{run_id}` 补齐版本取消与活跃态保护（含非槽位延迟删除后台回收）。
   - 前端新增纯函数模块 `queue-wait.ts` 与繁体中文排队/等待时间展示、收尾态「正在完成圖紙資料」、窄屏适配及单页标签页友好的 `sessionStorage`/`?run_id=` 恢复支持。

### 实施结果与验证

| 检查项 | 执行结果 |
| --- | --- |
| `python3 -m pytest -q tests/`（含本地模拟 HTTP 模型服务） | **108/108 通过**（含新增 `test_queue_estimator.py` 与 `test_multi_pdf_concurrency.py`，覆盖配置校验、K=1～4 2,000 组随机最小堆校验、`partial_failed` 历史样本、0 点图纸与取消中槽位兜底、旧库迁移、单任务故障隔离、预扫描复用、版本安全取消、快速取消/续跑轮次防护与延迟删目录） |
| 本地模拟 VLM 服务实测并发峰值 | **K=1**：并发 PDF 峰值 `1/1`，HTTP 模型请求峰值 `2/3`；**K=4（5 份上传 + 途中人工插队）**：并发 PDF 峰值 `4/4`（第 5 份排队并即时补槽），HTTP 模型请求峰值 `8/12`（严格 ≤ 12） |
| 4 份 4800 万像素（`8000×6000`）并发内存压测 | 优化前 4 进程峰值 RSS 合计 `3293.8 MiB`（约 `822 MiB`/进程）；零拷贝 RGB 与复图释放优化后降至 **`1834.2 MiB`（约 `454–464 MiB`/进程，降幅 44.3%）** |
| `cd web_frontend && node --test tests/*.test.mjs` | **21/21 通过**（含新增 `queue-wait.test.mjs` 6 项测试，覆盖 K=1/K=4 繁体文案、`unknown`/`initial`/`live`/下一個處理/即將開始處理与「正在完成圖紙資料」） |
| `cd web_frontend && ./node_modules/.bin/tsc --noEmit --incremental false` | 通过（0 类型错误） |
| `cd web_frontend && npm run lint` | 通过（0 错误 / 0 警告） |
| `cd web_frontend && ./node_modules/.bin/next build --webpack` | 通过（5/5 静态页面含 `/scan` 编译通过） |
| `git diff --check` | 通过，无空白或格式问题 |
| 真实外部推理服务器 12 路压测与浏览器真机观感 | 需在目标推理服务器与浏览器中由用户按需实测（当前生产默认 `CLAW_VIEW_MAX_CONCURRENT_RUNS=1`） |

## 2026-12-29：截图与图纸放大倍率上限延展至 8.75×

### 改动方案

由于各视图与工具栏缩放均单一依赖 `ZOOM_STEPS`，本次仅改动 `web_frontend/app/scan/zoom-utils.ts` 与 `web_frontend/tests/zoom-utils.test.mjs`，不改动后端或布局样式：

- **延展倍率阶梯（`web_frontend/app/scan/zoom-utils.ts`）**：将 `ZOOM_STEPS` 由 `[1, 1.75, 2.5, 3.5]` 调整为 `[1, 1.75, 2.5, 3.5, 5.25, 7, 8.75]`（保留前 4 档手感，后 3 档按 `+1.75` 等差延展至 `8.75×`，每级视觉倍率增幅平滑在 `1.25×–1.5×`）。`CropPreview`、`AuditCropCanvas`、`InteractiveDrawing` 与 `DrawingZoomControls` 自动继承 7 档倍率与 `isMaxZoomIndex` / `stepZoomIn` / `stepZoomOut` 边界判断。
- **单测同步更新（`web_frontend/tests/zoom-utils.test.mjs`）**：更新循环档位、工具栏步进边界（最大索引 `6`）及满档 `8.75× → 1×` 还原断言。

### 实施结果与验证

| 检查项 | 执行结果 |
| --- | --- |
| `cd web_frontend && node --test tests/*.test.mjs` | **15/15 通过**（覆盖 7 档循环 `1×→…→8.75×→1×`、工具栏边界夹紧及 `8.75×→1×` 还原） |
| `cd web_frontend && ./node_modules/.bin/tsc --noEmit --incremental false` | 通过（0 类型错误） |
| `cd web_frontend && npm run lint` | 通过（0 错误 / 0 警告） |
| `cd web_frontend && ./node_modules/.bin/next build --webpack` | 通过（5/5 静态页面含 `/scan` 编译通过） |
| `git diff --check` | 通过，无空白或格式问题 |

## 2026-12-29：截图与图纸图内点击放大锚点改为以鼠标点击点为中心

### 改动方案

本次为纯前端缩放锚点计算改动，涉及 `web_frontend/app/scan/zoom-utils.ts`、`web_frontend/app/scan/page.tsx` 与 `web_frontend/tests/zoom-utils.test.mjs`，不改动后端接口、样式结构或外部依赖：

- **点击点中心滚动换算（`web_frontend/app/scan/zoom-utils.ts`）**：
  - 新增 `computePointAnchorScroll({ pointX, pointY, pointerX, pointerY, prevZoom, nextZoom, paddingLeft, paddingTop })`：将点击点相对当前图像左上角的像素坐标 `(pointX, pointY)` 按倍率比 `nextZoom / prevZoom` 映射到目标倍率下的内容坐标，再扣除指针相对视口左上角的偏移 `(pointerX, pointerY)` 得到目标 `(scrollLeft, scrollTop)`，使被点击的像素在缩放前后稳定停留在指针下方；循环回 `1×` 时横向归零、纵向按同公式保留对应位置（由浏览器自动夹紧至合法区间）。
  - 保留 `stepZoomIn`、`stepZoomOut`、`isMinZoomIndex` 与 `computeViewportCenterAnchorScroll` 供右侧工具栏三枚线性缩放按钮（`縮小` / `放大` / `1:1`）继续使用；移除不再被引用的 `computeTopLeftAnchorScroll`。
- **三类视口统一接入（`web_frontend/app/scan/page.tsx`）**：
  - `CropPreview`：在 `onPointerUp` 将 `(clientX, clientY)` 传入 `stepZoom`，结合 `viewportRef` 与 `imageRef` 的 `getBoundingClientRect()` 调用 `computePointAnchorScroll`（零内边距）在 `useLayoutEffect` 同步写入滚动位置。
  - `AuditCropCanvas`：在 `onPointerUp` 将 `(clientX, clientY)` 传入 `stepZoom`，基于 `wrapRef` 与 `canvasRef` 的 `getBoundingClientRect()` 调用 `computePointAnchorScroll`（零内边距）。
  - `InteractiveDrawing` 与 `ScanPage`：扩展 `onZoomStep` 透传 `{ clientX, clientY, pointX, pointY }`（相对 `layerRef.getBoundingClientRect()`）；`applyDrawingZoom(nextIndex, anchor?)` 在传入 `anchor`（图内点击）时使用 `computePointAnchorScroll`（内边距 `28, 72`），未传 `anchor`（右侧工具栏三键）时继续使用 `computeViewportCenterAnchorScroll`。
- **单元测试更新（`web_frontend/tests/zoom-utils.test.mjs`）**：保留工具栏步进与视口中心锚点往返无漂移测试，新增并覆盖 `computePointAnchorScroll` 的 `1× → 1.75×`、`1.75× → 2.5×` 连续定点缩放、边缘夹紧及 `3.5× → 1×` 还原用例。

### 实施结果与验证

| 检查项 | 执行结果 |
| --- | --- |
| `cd web_frontend && node --test tests/*.test.mjs` | **15/15 通过**（含 `computePointAnchorScroll` 定点居中/连续缩放/边界夹紧/还原与工具栏 `computeViewportCenterAnchorScroll` 往返无漂移测试） |
| `cd web_frontend && ./node_modules/.bin/tsc --noEmit --incremental false` | 通过（0 类型错误） |
| `cd web_frontend && npm run lint` | 通过（0 错误 / 0 警告） |
| `cd web_frontend && ./node_modules/.bin/next build --webpack` | 通过（5/5 静态页面含 `/scan` 编译通过） |
| `git diff --check` | 通过，无空白或格式问题 |

## 2026-12-29：首页修订表与标题栏双来源定位及续跑补切

### 改动方案

- 复用 `spire_fai_markers.py` 的 PyMuPDF 显示坐标转换，在首页检查 REV、ECO#、DESCRIPTION OF REVISION 与 TITLE、DRAWING NUMBER、REV. 组合及边界，按高清页面实际尺寸映射并留出边距。保持 FAI/SPC 标记格式与检验点处理不变。
- `stage1_module_detector.py` 明确要求逐项检查两处小表。`web_backend/extraction.py` 按区域分别优先使用可靠文字层切片、回退已有视觉切片，记录来源与缺失原因，增强同一修订记录多行署名和日期的提示，沿用一次 thinking 请求和既有字段保护。
- `web_backend/orchestrator.py` 让新扫描和已有模块的续跑共用原 PDF 补切入口，避免复用旧的漏切结果后直接跳过作者和日期。

### 验证计划

增加定位、边界、来源组合、请求与续跑回归测试。用两份本地 PDF 核对单行及多行修订表、标题栏和实际送图，检查无匹配、人工锁、取消与失败降级，运行完整后端测试和差异检查。

### 实施结果与验证

- 新增 `web_backend/page1_layout.py` 处理首页版面。复用 `spire_fai_markers.extract_page_words` 的旋转和 CropBox 映射，合并矢量分隔线，再用连续的版本与日期位置核对缺线区域，保留跨行署名和日期。标题区域覆盖完整 TITLE 单元格和版本值。切片取自页面 PNG，PDF 文本只用于定位，不直接填值。
- `web_backend/orchestrator.py` 在新扫描与复用旧模块时传入原 PDF 和首页 PNG。`web_backend/extraction.py` 按角色独立选图、记录来源和缺失项，使用 `page1-metadata-v2-revision-rows` 进行一次多图抽取。定位异常回退原 Stage 1 路径，保留发送时的蓝光反馈和写入保护。
- 隔离副本运行 `python3 -B -m unittest discover -s tests -p "test_*.py" -v`，**91/91 通过**。新增 `test_page1_layout.py` 并扩展 `test_extraction_request.py`、`test_parallel_pipeline.py`，覆盖旋转、非零 CropBox、断线表格、单侧回退、无定位时不请求与缓存续跑。差异空白检查通过。
- 本地核对 6 份真实 PDF 的首页裁切，两份目标样图的 01 行与 B 行均完整入图。含 12 条文字层记录的样图暴露了边框不连续问题，已扩展到最后一条可定位记录，原图空白位置不推断填值。以上为切片和离线测试，真实模型返回及 Docker 界面由用户实测。

## 2026-12-29：顶部图纸资料栏 AI 抽取蓝光特效

### 改动方案

采用零数据库变更的轻量内存态信号方案，涉及 `web_backend/store.py`、`web_backend/extraction.py`、`web_backend/app.py`、`web_frontend/app/scan/page.tsx` 与 `web_frontend/app/globals.css`：

- **后端精准请求态上报（`web_backend/store.py`、`web_backend/extraction.py`、`web_backend/app.py`）**：
  - `store.py` 新增 `pending_page1_metadata_fields(run_id)` 返回当前空白且未被人工锁定（`*_user_set = 0`）的元数据字段列表，`needs_page1_metadata()` 直接复用。
  - `extraction.py` 新增进程内状态 `_METADATA_EXTRACTING: dict[str, list[str]]` 及读取接口 `page1_metadata_extracting_fields(run_id)`；在 `_call_page1_metadata_model()` 完成图片 base64 编码与请求 JSON 拼接后、发起 `opener.open()` 前通过 `on_request_ready` 回调置位本次请求可填充的待填字段，在 `extract_page1_metadata()` 的 `finally` 中（`store.fill_page1_metadata()` 落盘之后）清除，避免提前误亮、落盘空窗闪灭或异常残留。
  - `app.py` 的 `GET /api/runs/{run_id}` 在 `progress` 中附带 `metadata_extracting_fields`（若任务处于 `cancelling` / `cancelled` 直接返回 `[]`）。
- **前端顶部「圖紙資料」栏复用工程蓝图动效（`web_frontend/app/scan/page.tsx`、`web_frontend/app/globals.css`）**：
  - `ScanPage` 读取 `run.progress.metadata_extracting_fields`（并纳入轮询续活条件），仅在存在待填空白字段时为 `.inspection-metadata` 附加 `.is-ai-filling`，并向对应空白 `<EditableCell>` 传入既有的 `aiFilling` 骨架微光属性。
  - `globals.css` 为 `.inspection-metadata.is-ai-filling` 复用既有 `ai-row-breathe`（淡蓝呼吸底色）、左侧 `3px` `#1d64b8` 蓝条与 `::before` / `::after` 顶部/底部 `2px` 连续工程蓝扫光轨（`ai-blueprint-sweep`），全局 `prefers-reduced-motion` 自动生效。

### 实施结果与验证

| 检查项 | 执行结果 |
| --- | --- |
| `python3 -m unittest discover -s tests -p "test_*.py" -v` | **82/82 通过**（含新增 `test_page1_metadata_active_state_starts_on_send_and_clears_after_fill_or_error`，覆盖发请求瞬间置位、单图角色过滤、落盘/异常清理与取消态接口归零） |
| `cd web_frontend && node --test tests/*.test.mjs` | **15/15 通过** |
| `cd web_frontend && ./node_modules/.bin/tsc --noEmit --incremental false` | 通过（0 类型错误） |
| `cd web_frontend && npm run lint` | 通过（0 错误 / 0 警告） |
| `cd web_frontend && ./node_modules/.bin/next build --webpack` | 通过（5/5 静态页面含 `/scan` 编译通过） |
| `git diff --check` | 通过，无空白或格式问题 |
| 浏览器界面实测 | 待重启服务并上传 PDF 观察首页元数据发送请求期间顶部「圖紙資料」栏蓝光扫光与骨架微光表现 |

## 2026-12-29：首页 Stage 1 切片自动抽取图纸资料（PROJECT / REVISION / AUTHOR / DATE）

### 改动方案

保持实现简洁内聚，仅修改后端 3 个既有文件与 1 个单测文件，不新增环境变量或前端改动：

- **切片筛选与 `thinking` 多图抽取（`web_backend/extraction.py`）**：
  - 新增精简提示词 `PAGE1_METADATA_SYSTEM_PROMPT` / `PAGE1_METADATA_USER_PROMPT`（版本 `page1-metadata-v1-thinking`），输出最简扁平 JSON `{"project": null, "revision": null, "author": null, "date": null}`，约束 `project` 取标题栏完整 `TITLE`、`date` 保留原格式、`author`/`date` 仅来自修订记录表对应行、缺失即 `null`。
  - 新增 `select_page1_metadata_crops(modules, output_dir)`：过滤 `fallback.png` 与缺失文件，按 `description` 关键词（修订表：`修订`/`修訂`/`revision`；标题栏：`标题栏`/`標題欄`/`title block`/`apple`）各选首张且互斥。
  - 新增 `extract_page1_metadata(store, run_id, modules, output_dir)`：复用现有 `_model_config()` 与代理配置，合并 1～2 张切片为单次多图请求，独立传入 `chat_template_kwargs: {"enable_thinking": True}` 与 `max_tokens: 4096`（不传 `response_format=json_object`），并上报 `page1_metadata` 模型指标。
  - 新增 `_parse_page1_metadata_response()`：剥离 `<think>...</think>` 与代码围栏提取 JSON，压缩 `project` 多行空白为单空格、保留 `date` 原文，并按实际传入切片角色做防泄漏过滤（未传修订表忽略 `author`/`date`，未传标题栏忽略 `project`）。
- **原子回填与人工锁保护（`web_backend/store.py`）**：
  - 新增 `needs_page1_metadata(run_id)` 判断是否仍有空白且未人工锁定的图纸资料字段。
  - 新增 `fill_page1_metadata(run_id, fields)`：在 `BEGIN IMMEDIATE` 事务内校验任务未取消，仅更新 `*_user_set = 0` 且为空的 `runs` 字段，并同步回填同任务已有 `records` 中为空且不在 `user_edited_fields` 内的对应字段（不置位 `*_user_set`）。
- **首页 Stage 1 后台衔接（`web_backend/orchestrator.py`）**：
  - 在 `_run_stage1()` 第 1 页 `save_stage1_progress()` 后直接调用 `extract_page1_metadata()`（捕获非取消异常仅写日志，不阻断主流程）；续跑且第 1 页已有 `stage1_modules` 但仍需抽取元数据时，复用 `_STAGE1_EXECUTOR` 补跑一次元数据抽取而不再重跑 Stage 1。前端既有 `stage1_pending` 轮询会自动拉取更新。

### 实施结果与验证

| 检查项 | 执行结果 |
| --- | --- |
| `python3 -m unittest discover -s tests -p "test_*.py" -v` | **81/81 通过**（含新增 4 项首页选图、`enable_thinking: True` 多图请求体、`<think>` 剥离与跨图防泄漏解析、人工锁与取消防护单测） |
| 本地 4 份真实 PDF 切片回放（`select_page1_metadata_crops`） | **4/4 精准命中**：`613-32672-B`（`module_003` + `module_004`）、`debug_point_6.pdf`（`module_003` + `module_005`）、`source (3).pdf`（`module_008` + `module_007`）、`debugging_point2.pdf`（`module_005` + `module_006`）；`c32530d5`（`fallback.png`）准确跳过返回 `(None, None)` |
| `git diff --check` | 通过，无空白或格式问题 |
| 真实 VLM 端到端实测 | 待实际上传 PDF 扫描第 1 页后核对线上模型在 `enable_thinking: True` 下对 `PROJECT / REVISION / AUTHOR / DATE` 的回填准确率 |

## 2026-12-29：右侧工具栏精简重做、本页检验点精准计数、联动缩放控件与 Stage 1 收敛至首页

### 改动方案

本次改动覆盖后端调度/统计层（`web_backend/orchestrator.py`、`web_backend/store.py`）与前端扫描工作台（`web_frontend/app/scan/zoom-utils.ts`、`web_frontend/app/scan/page.tsx`、`web_frontend/app/globals.css`），保持 `qwen_module_fai_pipeline.py` 与 `stage1_module_detector.py` 零改动，不新增外部依赖：

- **Stage 1 收敛至第 1 页与页面尺寸预登记（`web_backend/orchestrator.py`、`web_backend/store.py`）**：
  - 保留 `stage1_module_detector.py`、`--stage1-only`、`submit_stage1` 与 `stage1_pending`，仅在 `process_pdf_run()` 的 `page_index == 1` 分支检查并提交异步 Stage 1 任务，第 2 页及以后不再提交 Stage 1。
  - 为避免第 2 页及以后的 0-FAI 页面因不跑 Stage 1 而缺失 `page_progress` 尺寸记录，在 PDF 渲染后通过 `store.ensure_page_dimensions()` 仅读图头尺寸预登记全部页面宽高（容错不可识别占位图以兼容离线取消单测），并在前端 `InteractiveDrawing` 补充 `onImageLoad` 自然尺寸兜底，确保所有页（含老任务未扫页）均可精准框选与叠加。
- **单事务按页检验点汇总与续跑保护（`web_backend/store.py`）**：
  - 在 `ScanStore._get_progress()` 中同一 SQLite 事务内聚合各页的 `page_summaries`（键为字符串页码 `"1".."N"`），返回 `fai_total`、`refined_count`、`failed_count`、`page_completed`：
    - 当任务存在 `inspection_timing`（即具备全图有效检验点计划）时，`fai_total` 取本页 `inspection_points` 总行数、`refined_count` 取 `state = 'completed'` 行数、`failed_count` 取 `state = 'failed'` 行数；`page_completed` 在无 `pending` 点、无本页 `active_refinements` 且（本页已有完成/失败点，或为 0-FAI 页且运行已过该页/处于终态/处于 `extracting`）时为 `true`。
    - 当历史老任务无 `inspection_timing` 时，降级取 `fai_total = max(stage2_valid_cluster_count, 本页自动记录数)`、`refined_count = 本页非手工且 extraction_status ∈ {'completed', 'needs_review'} 的记录数`，并按运行状态与待处理项推算 `page_completed`。
  - 在 `save_stage2_progress()` 中对同一页同一模块键合并 `valid_clusters` 去重并保留历史最大值 `valid_cluster_count`，防止续跑 `--skip-candidates-file` 将旧字段 `stage2_modules` 覆写变小。
- **视口中心锚点与步进缩放纯函数（`web_frontend/app/scan/zoom-utils.ts`）**：
  - 保留既有 `ZOOM_STEPS = [1, 1.75, 2.5, 3.5]`、`nextZoomIndex`、`computeTopLeftAnchorScroll` 等纯函数（左侧截图浮窗与审核「FAI 截圖」继续沿用），新增 `stepZoomIn`、`stepZoomOut`（边界夹紧不循环）、`isMinZoomIndex` 与 `computeViewportCenterAnchorScroll`（未滚动 `(0, 0)` 时保持从左上角展开；已滚动浏览时以视口中心 `(scrollLeft + viewportWidth / 2, scrollTop + viewportHeight / 2)` 对应的图像坐标按倍率比等比换算，归位 `1×` 时横向归零、纵向按中心比例平滑缩回）。
- **右侧工具栏重做与移除前端部件 UI（`web_frontend/app/scan/page.tsx`、`web_frontend/app/globals.css`）**：
  - 移除前端所有 Stage 1 部件视图相关状态与组件（`ViewMode` / `viewMode` / `viewModule` / `AuditFaiSelector` / `overviewModuleOverlays` / `moduleOverlays` / `moduleRefiningFrames` / `pendingComponentOverlay` / `isAuditComponentView` / `isOverviewView` / `manualDrawControl('module')` 等）及 `globals.css` 对应死样式；保留表格、审核面板与导出中的 `Module` 手填列。
  - 右侧 `.progress-summary` 统一展示本页 `FAI`、`REFINED`、百分比胶囊及三枚 SVG 线性图标按钮（`縮小`、`放大`、`還原 1:1`），常规模式与审核模式一致显示；窄屏下隐藏文字标签但保留百分比与缩放三键。
  - `ScanPage` 用单一状态 `drawingZoom` 与统一入口 `applyDrawingZoom(nextIndex)` 同时驱动主图左键点击与工具栏三键；在 `useLayoutEffect` 同步写回滚动位置，`.drawing-viewport` 增加 `scrollbar-gutter: stable` 消除垂直滚动条出现/消失引起的 12px `baseWidth` 抖动；主图 `InteractiveDrawing` 以 `key={\`page-${run.id}-${currentPage}\`}` 避免同页选行或切换审核模式时重挂载大图闪白。

### 实施结果与验证

| 检查项 | 执行结果 |
| --- | --- |
| `python3 -m unittest discover -s tests -p "test_*.py" -v` | **77/77 通过**（含新增仅第 1 页触发 Stage 1 + 全页尺寸预登记测试，及 `page_summaries` 续跑/删行/手工隔离/0-FAI/部分失败/老库降级测试） |
| `cd web_frontend && node --test tests/*.test.mjs` | **15/15 通过**（含新增 `stepZoomIn` / `stepZoomOut` / `computeViewportCenterAnchorScroll` 往返无漂移单测） |
| `cd web_frontend && ./node_modules/.bin/tsc --noEmit --incremental false` | 通过（0 类型错误） |
| `cd web_frontend && npm run lint` | 通过（0 错误 / 0 警告） |
| `cd web_frontend && ./node_modules/.bin/next build --webpack` | 通过（全部 5 个静态页面含 `/scan` 编译通过） |
| 本地真实 SQLite 快照核验（`web_data/claw_view.sqlite3`） | 通过：`3ff10117` 第 2 页 `18/18`、第 3 页 `24/24`（修正原 `FAI 7 / REFINED 24`）、第 5 页 `10/14`，各页求和精确等于全局 `62/118`；`c32530d5` 与旧库 `fbaa480a` 均正确 |
| `git diff --check` 与视觉脚本零改动检查 | 通过，`qwen_module_fai_pipeline.py` 与 `stage1_module_detector.py` 保持未改动 |
| 浏览器界面实测 | 未实测；待在真实浏览器中核对右侧工具栏 `🔍− / 🔍+ / 1:1` 图标外观、主图点击与三键交替缩放的视口中心锚点手感及窄屏响应 |

## 2026-12-29：工作台 50/50 分栏、无外圈放大镜光标与审核模式定点锁定不缩放

### 改动方案

本次为纯前端交互与样式微调，涉及 `web_frontend/app/globals.css` 与 `web_frontend/app/scan/page.tsx`，不改动后端 API 或依赖：

- **去外圈纯放大镜光标（`web_frontend/app/globals.css`）**：重写 `--cursor-zoom-in` 与 `--cursor-zoom-out` 为 `22×22` 纯放大镜 SVG（热点 `9 9` 居中镜片中心，内部带 `+` / `−` 号与半透明白底镜片 + 白色细描边衬底），移除外围圆环。
- **默认 50 / 50 左右等宽分栏（`web_frontend/app/scan/page.tsx`、`web_frontend/app/globals.css`）**：将 `ScanPage` 的 `leftWidth` 初始值由 `60` 改为 `50`，并将内联 `gridTemplateColumns` 与 `.scan-workspace` 初始样式统一改为 `calc(${leftWidth}% - 4px) 8px minmax(0, 1fr)` / `minmax(0, calc(50% - 4px)) 8px minmax(0, 1fr)`，覆盖常规模式与审核模式并保留分隔条 `30%–75%` 拖拽能力。
- **审核模式右侧点击圆点固定视野不缩放（`web_frontend/app/scan/page.tsx`）**：
  - 在 `auditOverlays.onClick` 中移除 `resetDrawingZoom()` 以及按 `module_index` 自动切换至 `viewMode = 'module'` 的逻辑，点击圆点仅锁定 `lockedAuditId` / `selectedId` / `auditDraft` 并保持当前图纸页面、缩放倍率与滚动位置完全不变。
  - 在 `InteractiveDrawing` 的 `.audit-marker` 按钮上补充 `onPointerDown` / `onClick` 的 `stopPropagation()`，确保点击圆点绝不向画布层冒泡触发点击缩放。
  - 新增 `lockedAuditBox` 绑定至审核整页图黄色选框，`auditOverlays.onMouseEnter` 不再覆盖已锁定项的 `auditDraft`，且 `saveAuditCrop` 优先针对 `lockedAuditRecord` 保存，避免在全页视图中悬停其他圆点时干扰正在拖拽的黄框或误存目标。

### 实施结果与验证

| 检查项 | 执行结果 |
| --- | --- |
| `cd web_frontend && node --test tests/*.test.mjs` | 13/13 通过 |
| `cd web_frontend && ./node_modules/.bin/tsc --noEmit --incremental false` | 通过（0 类型错误） |
| `cd web_frontend && npm run lint` | 通过（0 错误 / 0 警告） |
| `cd web_frontend && ./node_modules/.bin/next build --webpack` | 通过（CSS/PostCSS、TypeScript 与全部 5 个静态页面含 `/scan` 编译通过） |
| `git diff --check` | 通过，无空白或格式问题 |

## 2026-12-29：截图与图纸统一点击逐级放大及审核模式简化

### 改动方案

本次为纯前端交互与布局重构，不改动后端接口、SQLite 结构或引入外部依赖，涉及 `web_frontend/app/scan/zoom-utils.ts`（新增）、`web_frontend/app/scan/page.tsx`、`web_frontend/app/globals.css` 及 `web_frontend/tests/zoom-utils.test.mjs`（新增）：

- **纯函数缩放工具（`web_frontend/app/scan/zoom-utils.ts`）**：
  - 定义统一逐级循环倍率常量 `ZOOM_STEPS = [1, 1.75, 2.5, 3.5]`，提供 `nextZoomIndex`、`isMaxZoomIndex`、`computeTopLeftAnchorScroll`（以视口左上角为锚点按倍率比换算滚动偏移，兼顾容器内边距，回 `1×` 自动归位）与 `computeContainedFitSize`（计算 `1×` 基准展示尺寸，确保放大无跳变、宽窄屏拖拽分隔线自适应）。
- **彻底回收旧局部放大与审核模式 3× 卡片（`web_frontend/app/scan/page.tsx`、`web_frontend/app/globals.css`）**：
  - 删除 `FocusRequest`、`focusWindow`、`focusRequest`、`selectAndFocusRecord`、`InteractiveDrawing` 内的 `focusBounds` / `drawing-focus-canvas` / `focus-return` / `.frame-magnifier` / `hideFocusControls` / `scopeKey`，同步清理对应 CSS。
  - 删除 `AuditPanel` 内的「3× 局部放大」卡片（`audit-zoom-card` / `audit-zoom-editor`）及不再使用的 `onDraftChange`/`onSave`/`onSaveError` props；将 `.audit-images` 调整为单列全宽卡片展示「FAI 截圖」。
  - 为审核模式右侧整页图与部件图的 `InteractiveDrawing` 补齐 `onDraftChange` 回调（部件图按 `moduleOrigin` 还原至整页坐标），使拖拽右侧黄框期间左侧全宽「FAI 截圖」实时刷新。
- **迷你圆形放大镜光标与三类视图统一接入（`web_frontend/app/scan/page.tsx`、`web_frontend/app/globals.css`）**：
  - 在 `globals.css` 中通过 CSS 自定义变量提供内联 SVG 光标（`24×24` 圆形白底细黑边，放大态 `+` / 满档还原态 `−`，热点居中 `12 12`），仅作用于内层图片/画布元素（外层滚动容器保持 `cursor: default` 不污染滑条），黄框、手柄、FAI 圆点、手动框选模式沿用各自光标。
  - **右侧图纸（`InteractiveDrawing` + `.drawing-body` / `.drawing-viewport`）**：将右侧图纸区拆为「弹性滚动视口 `.drawing-viewport`（`flex: 1; min-height: 0; overflow: auto`）+ 固定底部控制条（`.audit-right-controls` / `.drawing-right-controls`）」，移除隐藏滚动条与仅悬停中缝才显示滚动条的旧规则；`ScanPage` 以单一状态 `drawingZoom = { index, scroll }` 统一驱动倍率与 `useLayoutEffect` 滚动归位（满足 React Compiler `react-hooks/refs` 约束，零渲染期 ref 读写），`zoomable` 默认为 `true`（仅「部件全覽」传 `zoomable={false}`），通过 `ResizeObserver` 跟踪基准宽度并以布局像素宽度 `baseWidth * zoom` 放大 `.drawing-image-layer`，所有百分比叠加层与拖框/画框坐标天然对齐；仅主按钮点击且指针位移 `≤ 4px`、非交互子元素且非 `drawMode` 时推进倍率。
  - **常规模式截图浮窗（`CropPreview`）**：增加 `.crop-preview-viewport` 滚动视口，在从 `1×` 放大前锁定外框基准宽高（容器与弹窗位置完全不跳动），图片按 `fitWidth * zoom × fitHeight * zoom` 从左上角撑开；在捕获阶段全局 `scroll` 监听中过滤 `previewRef.current.contains(event.target)` 避免内部滑条滚动触发重算抖动；通过 React `key`（`${record.id}-${record.crop_version}`）在记录或框选版本切换时自动重置回 `1×`。
  - **审核模式「FAI 截圖」（`AuditCropCanvas`）**：将 Canvas 分辨率上限提升至 `2400×1800` 保证 `3.5×` 清晰度；`.audit-crop-canvas-wrap` 改为固定外框的显式双滑条容器，`1×` 时居中展示、`zoom > 1` 时切换为左上对齐块级布局避免 Grid 居中裁切左上角，通过 `key={record.id}` 在切换 FAI 记录时自动归零，拖拽右侧黄框改变宽高比时按新比例实时重算无拉伸。
  - **macOS 显式双滑条样式（`.zoom-scroll-viewport`）**：复用左侧检验表同款暖纸轨道 `#dedad2` 与深灰圆角滑块 `#79746d`（悬停加深、拖拽橙色高亮、宽高 `12px` + `::-webkit-scrollbar-corner` + Firefox 回退）。

### 实施结果与验证

| 检查项 | 执行结果 |
| --- | --- |
| `cd web_frontend && node --test tests/*.test.mjs` | 13/13 通过（含新增 4 项 `zoom-utils.test.mjs`） |
| `cd web_frontend && ./node_modules/.bin/tsc --noEmit --incremental false` | 通过（0 类型错误） |
| `cd web_frontend && npm run lint` | 通过（0 错误 / 0 警告） |
| `cd web_frontend && ./node_modules/.bin/next build --webpack` | 通过（CSS/PostCSS、TypeScript 与全部 5 个静态页面含 `/scan` 编译通过；说明：`npm run build` 即 `vinext build` 因本地 macOS 未装 `@rolldown/binding-darwin-arm64` 原生包未执行，Docker Linux 镜像构建不受影响） |
| `git diff --check` 与旧放大代码残留扫描 | 通过，`focusWindow` / `focusBounds` / `focusRequest` / `frame-magnifier` / `focus-return` / `audit-zoom` / `drawing-scroll` / `drawing-focus-canvas` 均已清除 |
| 浏览器界面实测 | 未实测；待在 `/scan` 实际操作中验证 macOS 浏览器下自定义 SVG 迷你放大镜光标渲染、双滑条拖拽手感、`CropPreview` 固定外框及审核模式右拖黄框联动左侧全宽「FAI 截圖」表现 |

## 2026-12-29：截图字段识别增加 SPC 纯字母编码规则（方案 A）

### 改动方案

本次改动聚焦截图到字段抽取环节（`web_backend/extraction.py`）与对应单测（`tests/test_extraction_request.py`），不改变 `system + user` 调用架构、数据库结构、前端界面或外部模型服务接口：

- **提示词与版本更新（`web_backend/extraction.py`）**：
  - 升级 `PROMPT_VERSION` 为 `inspection-crop-v8-spc-letters`，同步升级 `MANUAL_PROMPT_VERSION` 为 `inspection-manual-unmarked-v2-spc-letters`，便于在 `extraction_result` 中区分新旧版本结果。
  - 在红框/无红框共用的 `_FIELD_RULES`（`- spc：` 条目）和 `_KEY_RULES` 中明确加入 SPC 编码规则：严格为 1～3 位纯大写英文字母（第一轮 `A–Z`、第二轮 `AA–ZZ`、第三轮 `AAA–ZZZ`），绝不含数字（0–9）；显式提醒遇到形似 `1/0/5/2/8` 的字形时严禁输出数字而应辨认对应字母（如 `I/O/S/Z/B`），确实无法辨认时标 `unreadable` 不得猜测，并排除 `SPC` 标签本身、数字编号和几何公差基准字母干扰；同时适度精简 `_KEY_RULES` 冗余措辞以保持非思考模式信噪比。
  - 在 `SYSTEM_PROMPT` 的「识别顺序与归属」第 2 条、`USER_PROMPT` 与 `MANUAL_USER_PROMPT` 中补充一句话前置提醒（无红框提示词继续保持不含「红框/红色矩形框」文案）。
- **解析层纯字母兜底校验（`web_backend/extraction.py`）**：
  - 在 `_parse_response()` 中新增 `SPC_CODE_RE = re.compile(r"^[A-Za-z]{1,3}$")` 与保留标签排除集 `{"FAI", "SPC"}`。
  - 当模型返回 `spc` 且 `status == "found"` 时：合法的 1～3 位纯英文字母统一转为大写写入 `cleaned["spc"]` 与 `normalized["spc"]["value"]`；若含数字、超长、含非字母字符或误读标签，则拦截不写入 `cleaned`，将 `normalized["spc"]` 降级为 `value=None, status="unreadable", confidence=0.0`（保留 `evidence` 便于排查），并置 `needs_review = True`。

### 验证计划与实际结论

- 在 `tests/test_extraction_request.py` 中补充 4 项单测及 1 项遗留无红框用例，覆盖红框与无红框两套提示词均携带 SPC 纯字母规则及版本更新，以及 `_parse_response()` 对合法 1～3 位字母（含大小写与首尾空白归一化）放行、对纯数字/字母数字混合/超长/符号/`SPC`/`FAI` 标签拦截并置 `needs_review=True`（涵盖常规模式与 `manual_unmarked` 模式）。
- **实际验证结果**：
  - `python3 -m unittest discover -s tests -p "test_extraction_request.py" -v`：**10/10 通过**。
  - 隔离默认库路径执行全量后端回归测试（全部 `tests/test_*.py`）：**74/74 通过**（3.72s），无回归。
  - `git diff --check`：通过，无空白或格式问题。
  - 说明：本次验证均使用离线模型桩，未消耗外部大模型请求；待实际图纸扫描中观察线上 VLM 对形近字母（如 `I/1`、`O/0`、`B/8`）的识别改善效果。

## 2026-12-29：扫描工作台工程蓝图分色动效升级（方案 B）

### 改动方案

本次为纯前端视觉与动效升级，仅改动 `web_frontend/app/globals.css` 与 `web_frontend/app/scan/page.tsx`，不改动后端 API、SQLite 结构或引入外部依赖：

- **左侧检验表整行连续光轨与字段骨架微光（`web_frontend/app/globals.css`、`web_frontend/app/scan/page.tsx`）**：
  - 为 `.inspection-table-scroll` 启用 `container-type: inline-size`（`100cqi` 精确等于扣除原生垂直滚动条后的表格可视宽度；`CropPreview` 与 `RowContextMenu` 均挂载至 `document.body` Portal，不受 containment 影响）。
  - 删除此前挂在全部 13 个 `td::after` 上的紫青渐变规则；改为在 `tr.is-ai-filling td:first-child` 的 `::before` / `::after` 绘制 `width: 100cqi; height: 2px` 的上下连续工程蓝（`#1d64b8`）扫光轨，确保跨列完全连续且在 `td:first-child`（`z-index: 2`）层级下低于吸顶表头 `th`（`z-index: 3/4`）。
  - 整行单元格施加柔和淡蓝图呼吸底色，`No.` 列左侧添加 `3px` 工程蓝条；当 `tr.is-selected.is-ai-filling` 叠加时保留暖橙选中底色与左侧 `4px` 信号橙条，仅叠加工程蓝连续光轨。
  - 为 `EditableCell` 增加可选 `aiFilling?: boolean` 属性；在数据行渲染中仅对 `extraction_status === 'processing'` 且字段为空且不在 `user_edited_fields` 中的 AI 抽取字段传入 `aiFilling`，以轻量淡蓝骨架微光条展示待填状态，点击即进入编辑不阻断操作。
- **右侧图纸工程蓝图测绘扩框与元数据徽标（`web_frontend/app/scan/page.tsx`、`web_frontend/app/globals.css`）**：
  - 扩展 `InteractiveDrawing` 的 `refiningFrames` 类型为 `{ key: string; box: Box; faiNumber?: string | null; roundNumber?: number }[]`，在 `pageRefiningFrames` 与 `moduleRefiningFrames` 中透传后端已下发的 `fai_number` 与 `round_number`。
  - 在 `.refinement-frame` 内渲染横向扫描层 `.refinement-scan`、四角定位方点 `.refinement-corner-*` 与紧凑蓝底徽标 `.refinement-badge`（`FAI xx · Rx`）。
  - 替换原四边紫青渐变与 `16px` 紫色外发光为 `1.5px solid #1d64b8`、内侧 `1px` 白色反差衬线、极淡蓝底与横向扫光，并为 `left / top / width / height` 添加 `280ms cubic-bezier(0.22, 1, 0.36, 1)` 缓动过渡。
- **审核模式字段等待态统一降噪（`web_frontend/app/globals.css`、`web_frontend/app/scan/page.tsx`）**：
  - 重写 `.audit-field.is-model-filling`，移除 `0 0 14px` 亮蓝发光晕，改为 `1px solid rgba(29, 100, 184, 0.55)` 细边、左侧 `2px` 工程蓝条与柔和淡蓝微光扫过；`AuditPanel` 同步将 `modelFilling` 透传至 `EditableCell` 的 `aiFilling`，与主检验表空白格骨架微光保持一致。

### 实施结果与验证

| 检查项 | 执行结果 |
| --- | --- |
| `cd web_frontend && node --test tests/*.test.mjs` | 9/9 通过 |
| `cd web_frontend && ./node_modules/.bin/tsc --noEmit --incremental false` | 通过（0 类型错误） |
| `cd web_frontend && npm run lint` | 通过（0 错误 / 0 警告） |
| `cd web_frontend && ./node_modules/.bin/next build --webpack` | 通过（CSS/PostCSS、TypeScript 与全部 5 个静态页面含 `/scan` 编译通过；说明：`npm run build` 即 `vinext build` 因本地 macOS `node_modules` 未装 `@rolldown/binding-darwin-arm64` 原生包未执行，Docker Linux 镜像构建不受影响） |
| `git diff --check` 与残留检查 | 通过，旧紫青分段渐变与 `ai-row-flow` / `refinement-border-flow` / `audit-field-glow` 已全部清除 |
| 浏览器界面实测 | 未实测；待在 `/scan` 实际扫描任务中观察拖拽分隔线时 100cqi 连续光轨适配、吸顶表头层级及多框并发扩框过渡效果 |

## 2026-12-29：手动新增与文字层唯一标记解耦

### 改动方案

- `web_backend/app.py` 保留页码和范围校验，把文字层唯一匹配改为可选提示。保存人工截图与正式记录后提交优先抽取，提供原行重试接口。隔离人工请求标识及文件路径，防止刷新后复用旧截图。
- `web_backend/extraction.py` 复用原模型服务及优先队列，为无唯一标记的人工选区切换为不依赖红框的提示词，对目标不明确的结果标记待审核。
- `web_backend/store.py` 复用现有记录、版本及人工编辑保护，允许显式重试失败或待审核截图，防止重复提交和过期写回。保持 PDF 队列、自动候选及进度统计规则不变。
- `web_frontend/app/scan/` 在新增成功后合并正式记录，展示识别状态并支持原行重试。新选框使用独立请求标识，失败重发复用标识。

### 验证计划

在隔离数据库用模型桩验证单标记、零/多标记、缺缓存、识别失败与重试、已结束任务、重复请求和人工编辑保护。复测第 5 页 FAI 222 原始大框，并运行后端回归、前端测试、类型检查及 lint。

### 实施结果与验证

- `POST .../audit/detect` 接受裁剪至页内后宽高均至少 12 像素的选区。保留单一标记的红框与编号，其他情况保存原选区。前端使用随机标识，后端为每次写入分配独立文件路径，同页同键同框复用已有行，异框返回 409。通过原截图所在目录识别人工项并返回 `is_manual`，无需改表。
- 无红框模式采用 `inspection-manual-unmarked-v1`。模型可明确指向单一目标但缺少编号时保留可读尺寸并提示复核。目标不明确或模型返回的编号与已填写编号冲突时不混填。通过 `POST /api/runs/{run_id}/records/{record_id}/extraction/retry` 对 `failed` 或 `needs_review` 人工行重新排队，事务内检查版本，重复点击不重复提交在途任务。`partial_failed` 的在途人工识别也可取消。
- `web_frontend/app/scan/page.tsx`、`manual-audit.ts`、`ui-errors.ts` 和 `globals.css` 区分未提交的临时框与已落库的正式行，展示繁体状态和重试操作，合并响应时防止过期快照覆盖新增行。
- 真实图纸第 5 页在临时库分别模拟 `completed`、`partial_failed`。FAI 222 原始大框（同时覆盖 115）、无标记框、仅含 222 的框共 6 次请求全部返回 200，每次均新增一行、调用一次模型桩。歧义响应未写入错误编号，单标记保留 222，两种状态下 Excel 和 ZIP 导出均成功。
- 临时副本执行全量后端测试 70/70 通过。前端 `node --test tests/*.test.mjs` 9/9 通过，TypeScript、ESLint 与 `git diff --check` 通过。未调用外部模型，未做浏览器交互实测。

## 2026-12-29：手动框选历史版本切换（上一框选 / 下一框选）

### 改动方案

- **后端历史槽位持久化与旧数据兼容（`web_backend/store.py`）**：
  - 复用现有 SQLite `crop_revisions` 与 `records` 表，不新增数据库或新表：在 `_initialize` 通过 `PRAGMA table_info` 无损为 `crop_revisions` 追加 `source`（`'model' | 'user'`）、`history_index`（`0 / 1 / 2` 或 `NULL`）、`crop_sha256`、`extraction_status` 四列及索引 `idx_crop_revisions_record_history(record_id, history_index)`，为 `records` 追加 `active_crop_index` 列。所有路径仍存于 `crop_revisions.crop_path`，天然兼容 `rebase_run_paths()` 与删除任务清理。
  - 新增 `_backfill_crop_history(db)`：对已有 `user_bbox IS NOT NULL` 且尚未建立 `history_index` 的旧记录，按 `[初始 model 截图] + 已有 crop_revisions` 截取最近 3 版回填槽位并设置 `active_crop_index`。
  - 新增轻量异常 `CropHistoryError(ValueError)`（携带 `status_code` 与 `detail`）。
  - 改造 `save_user_crop(record_id, bbox, crop_path, crop_sha256=None)`：单事务实现首次手调自动补种原图 A（`source='model', history_index=0`）、在中间版本手调时截断未来分支（置 `history_index=NULL` 保留历史文件）、满 3 版滚出槽位 `0` 并左移槽位、递增 `crop_version`；若上一版仍处于 `queued`/`processing`，重置为 `not_started` 交由紧随其后的优先抽取接管。
  - 新增 `select_crop_revision(run_id, record_id, target_index, run_dir)`：校验目标索引与磁盘 PNG（防目录越界与缺失文件）、切回 `source='model'` 时将 `user_bbox`/`user_crop_path` 置空以恢复 `user_override=False`、原子递增 `crop_version` 并写入目标 `crop_sha256`；若切换前记录处于 `queued`/`processing`，将其切为目标版本记录过的终态（`completed`/`needs_review`/`failed`）或 `cancelled`（绝不置为 `not_started`，防止 `TaskQueue` 死锁或误重调模型）。
  - 在 `apply_extraction` / `set_extraction_status` 成功写入终态时同步更新当前激活槽位的 `extraction_status`；在 `_list_records` / `get_record` / `_serialize_record` 批量附带 `crop_history_count` 与 `crop_history_index`（单条 `GROUP BY` 查询，避免 N+1 和额外历史查询接口）。
- **后端路由、无变更去重与队列取消复用（`web_backend/app.py`）**：
  - 直接复用 `web_backend/extraction.py` 已有的 `cancel_record_extraction(record_id)`（无需改动 `extraction.py`）。
  - 在 `update_crop` 中：于 `marker_rect` 夹紧后增加与当前 `effective_bbox` 的终态去重（未变化且文件存在时直接返回原记录）；将人工截图命名改为时间戳 + 随机短后缀防止文件撞名；保存前/后取消同记录残留排队抽取再入队新抽取。
  - 新增 `CropHistorySelect(BaseModel)` 与 `POST /api/runs/{run_id}/records/{record_id}/crop/history` 接口，调用 `STORE.select_crop_revision`，若中断了排队抽取则调用 `cancel_record_extraction(record_id)`，返回最新 `public_record`。
- **前端控件、黄框同步与轮询防护（`web_frontend/app/scan/page.tsx`、`web_frontend/app/globals.css`、`web_frontend/app/scan/ui-errors.ts`）**：
  - `ui-errors.ts` 追加 3 条新增后端报错的繁体中文映射。
  - `scan/page.tsx`：扩展 `InspectionRecord`（`crop_version`、`crop_history_count`、`crop_history_index`）；新增纯展示组件 `CropHistoryControls` 并接入审核模式（整页/部件 `.audit-right-controls`）与一般阅读模式（整页/部件 `.drawing-right-controls`）。
  - 加固 `InteractiveDrawing`：`endDrag` 过滤零位移点击、补充 `onPointerCancel` 清理、补齐一般阅读模式（整页/部件）与审核模式整页图的 `syncSelection`，并在左侧 `3× 局部放大` 切到超出当前视野的版本时自动扩展视野。
  - 新增 `switchCropHistory`（连点禁用、递增 `mutationSeqRef`、同步更新 `run.records` 并通过函数式 `setAuditDraft` 更新审核草稿以兼容 React Compiler 规则），并在 `refreshRun` 中增加按 `crop_version` 合并保护防止在途轮询闪回；表格缩略图与 `CropPreview` 图片参数统一携带 `crop_version` 破缓存。
  - `globals.css` 增加 `.drawing-right-controls`、`.crop-history-controls`、按钮悬停橙色/禁用态与 `.audit-right-controls` `flex-wrap` 窄屏适配样式。
- **自动化测试（`tests/test_crop_history.py`、`web_frontend/tests/ui-errors.test.mjs`）**：
  - 新建 `tests/test_crop_history.py`（6 项用例）覆盖三版滚动、分支截断、切回原图 A、无变更去重、抽取排队/运行中切版本防写回与防调度器死锁、旧库历史回填、`rebase_run_paths` 兼容、导出 Excel/ZIP 一致性及非法索引/缺文件报错。
  - 更新 `web_frontend/tests/ui-errors.test.mjs` 补充新增错误文案的繁体映射验证。

### 验证计划与实际结论

| 检查项 | 执行结果 |
| --- | --- |
| 隔离默认库路径执行 `tests/test_crop_history.py` | 6/6 通过（覆盖 3 版滚动淘汰、切回原图 A、记录隔离、中间/起点分支截断、`marker_rect` 夹紧后无变更去重、排队与在途抽取取消/防写回/防调度器死锁且不重调模型、Excel/ZIP 导出同步、旧库回填与 `rebase_run_paths` 及缺文件 404 防护） |
| 隔离默认库路径执行全量后端回归测试（全部 12 个 `tests/test_*.py`） | 60/60 通过，无后端回归 |
| 在 `web_frontend/` 执行 `node --test tests/ui-errors.test.mjs` | 5/5 通过（含新增 3 条框选历史报错的繁体映射） |
| 在 `web_frontend/` 执行 `./node_modules/.bin/tsc --noEmit --incremental false` | 通过（0 类型错误） |
| 在 `web_frontend/` 执行 `npm run lint` | 通过（0 错误 / 0 警告） |
| 浏览器界面实测 | 未实测；需在 `/scan` 实际验证审核模式（整页/部件含圆形 FAI 选择器）与一般阅读模式下点击「上一框選 / 下一框選」的视觉联动、3× 局部放大视野自适应及窄屏折行表现 |

## 2026-12-28：检验表 No. 列右键菜单与一键删除该行

### 改动方案

- **后端持久化与墓碑防复活（`web_backend/store.py`、`web_backend/orchestrator.py`）**：
  - 在 SQLite 新增 `deleted_candidates(run_id, page_index, candidate_key, deleted_at, PRIMARY KEY(run_id, page_index, candidate_key))` 表，并在 `_delete_run_rows` 中同步级联清理。
  - 新增 `ScanStore.delete_record(run_id, record_id)`：在 `BEGIN IMMEDIATE` 事务内原子删除 `crop_revisions`、`records`、`active_refinements`、`inspection_points` 对应记录，并将 `(run_id, page_index, candidate_key)` 写入 `deleted_candidates`。
  - `page_candidate_keys(run_id, page_index)` 合并返回现有 `records` 与 `deleted_candidates` 的 `candidate_key`，确保「繼續處理」复用已完成页或传 `--skip-candidates-file` 时跳过已删除自动项、不复活已删行。
  - `prepare_inspection(run_id, candidates)` 在重建全图检验点计划时排除 `deleted_candidates`，避免续跑把已删项重新计入总数。
  - `upsert_refined_record(run_id, event)` 检查 `deleted_candidates`，若遇迟到事件返回空字符串 `""`（与任务取消返回的 `None` 区分）；`orchestrator.consume_new_events` 遇空字符串跳过不入队且不误判 `RunCancelled`。
  - `upsert_refined_record` 与 `create_manual_record` 的 `sequence` 改为 `COALESCE(MAX(sequence), 0) + 1`，避免删行后序号重复；`create_manual_record` 不受 `deleted_candidates` 阻塞并清理同键墓碑（便于误删后手工补框）。
- **后端抽取队列与删除接口（`web_backend/extraction.py`、`web_backend/app.py`）**：
  - 将 `extraction._FUTURES` 值由 `run_id` 扩展为 `(run_id, record_id)`，新增 `cancel_record_extraction(record_id)` 取消队列中尚未执行的抽取 Future（在途模型返回后由 `apply_extraction` / `set_extraction_status` 查无记录自然丢弃）。
  - 新增 `DELETE /api/runs/{run_id}/records/{record_id}`：记录不存在返回 `404`（`"检验记录不存在"`），存在则调用 `STORE.delete_record`、取消排队抽取并记录结构化日志，返回 `{"status": "deleted", "record_id": record_id}`。磁盘截图 PNG 留待整任务删除时统一清理，避免与在途读取竞态。
- **前端 `No.` 右键菜单、整行高亮与状态同步（`web_frontend/app/scan/page.tsx`、`web_frontend/app/globals.css`）**：
  - 在 `web_frontend/app/scan/page.tsx` 内新增紧凑的 `RowContextMenu` 组件（`createPortal(..., document.body)`、`position: fixed`、视口边界防溢出、支持数组式可扩展动作项、`Escape`/外部点击/左表及窗口滚动/缩放自动关闭，忽略右侧 `.drawing-scroll` 滚动避免切页误关）。
  - 仅在数据行 `No.` 单元格绑定 `onContextMenu`：调用 `selectRecord(record, 'page', true)` 立即高亮选中整行（复用 `.is-selected`）并同步右侧图纸定位，同时以 `{ x, y, recordId }` 记录菜单目标，渲染时动态从最新 `run.records` 读取记录与行号。
  - 新增 `deleteRecord(record)`：使用 `deletingRecordId` 防连点，维护 `mutationSeqRef` 丢弃删除前的在途轮询旧快照防止闪回；成功后立即更新 `run.records`、清理关联 `selectedId` / `previewRecordId` / `lockedAuditId` / `hoveredAuditId` / `auditDraft` 并刷新快照同步全图进度；失败在 `editError` 展示繁体错误（复用 `ui-errors.ts` 现有 `404` 映射）。顺带补齐 `documentRecord` 对顶层 `run` 元数据的兜底，避免删空行后顶部「圖紙資料」变空。
  - 在 `web_frontend/app/globals.css` 增加 `.row-no-cell` 悬停/激活样式及 `.row-context-menu` 菜单卡片与危险项样式。
- **自动化测试（`tests/test_delete_record.py`）**：
  - 新增后端回归测试，覆盖接口删行与 404、关联表清理、排队抽取取消与在途写回拦截、续跑跳过不复活与进度扣减、Excel/ZIP 导出剔除与顺延编号、手工记录删后再增无冲突。

### 验证计划与实际结论

| 检查项 | 执行结果 |
| --- | --- |
| 隔离默认库路径执行 `tests/test_delete_record.py` | 5/5 通过（覆盖删除接口与 404、关联表与整任务级联清理、排队抽取取消与在途写回阻断、续跑跳过不复活与进度扣减、Excel/ZIP 导出剔除与重排、手工记录删后再建无冲突） |
| 隔离默认库路径执行全量后端回归测试（全部 11 个 `tests/test_*.py`） | 54/54 通过，无后端回归 |
| 在 `web_frontend/` 执行 `node --test tests/ui-errors.test.mjs` | 5/5 通过 |
| 在 `web_frontend/` 执行 `./node_modules/.bin/tsc --noEmit --incremental false` | 通过（0 类型错误） |
| 在 `web_frontend/` 执行 `npm run lint` | 通过（0 错误/警告） |
| 在 `web_frontend/` 执行 `npm run build`（`vinext build`） | 沙箱内受 macOS 原生扩展签名策略拦截（`rolldown-binding.darwin-arm64.node` 无法 `dlopen`），类型与 ESLint 已独立验证通过 |
| 浏览器界面实测 | 未实测；需在 `/scan` 实际测试右键 `No.` 整行高亮、底部行菜单防溢出翻折、点击「一鍵刪除該行」及刷新页面后的持久化表现 |

## 2026-12-28：全图有效检验点统计与分组时间估算

### 改动方案与实际实现

- **全图候选预统计（`web_backend/orchestrator.py`）**：
  - 新增 `inspection_candidates(pages, markers, *, check_active=None)`，仅通过 `Image.open(path).size` 读取页面尺寸（不解码整图像素），逐页复用 `spire_fai_markers.load_page_markers`、`generate_seed_candidates` 及 `qwen_fai_cluster_detector.safe_name` 生成与 Stage 2 / `--skip-candidates-file` 完全一致的 `(page_index, candidate_key)` 自动候选清单。
  - 页间支持取消检查；跳过 `no_text`/`error` 页但不掩盖其他可读页（原流水线仍按既定逻辑上报页面错误）；严格区分 `[]`（0 个有效点）与 `None`（无法统计或存在重复键/异常）。
  - 在 `process_pdf_run` 完成渲染与 PyMuPDF 全文标记提取或缓存复用后、进入逐页循环前调用 `store.prepare_inspection(run_id, candidates)`。`spire_fai_markers.py` 保持零改动。
- **进度持久化、计时采样与一致快照（`web_backend/store.py`）**：
  - 新增 `INSPECTION_SAMPLE_SIZE = 10` 及 SQLite 表 `inspection_points(run_id, page_index, candidate_key, state, started_tick)`、`inspection_timing(run_id, completed_in_attempt, sample_tick, seconds_per_point)`，并在 `_delete_run_rows` 中同步级联清理。
  - 新增 `prepare_inspection`：在 `BEGIN IMMEDIATE` 事务中仅对 `processing` 状态写入去重后的全图候选清单，兼容合并 `inspection_points` 与历史 `records`（`extraction_status IN ('completed', 'needs_review')`）中的已完成点，并重置本轮 `inspection_timing`。
  - 计时与状态流转：`_start_inspection_point` 在 `update_refinement`（`refinement_started`）或续跑复用已有截图进入 `prepare_extraction` 时首次写入 `time.monotonic()`；`_finish_inspection_point` 在 `apply_extraction` 同事务中仅于 `status IN ('completed', 'needs_review')` 且 `run_status IN ('processing', 'extracting')` 时对计划内首次完成的点计数，并在本轮第 `1、11、21…` 个完成点更新 `sample_tick` 与 `seconds_per_point`（首行用 `tick - started_tick`，后续每 10 行用 `(tick - sample_tick) / 10`），人工新增、重截或过期写回不重复计数。
  - 失败与续跑处理：`update_refinement`（`refinement_finished` 且 `status == 'error'`）、`set_extraction_status`（`failed`）以及 `update_run`（进入 `extracting` 时无对应 `records` 的残留 `pending`）将失败点标为 `failed` 并扣减剩余待处理数；`resume_run` 删除 `inspection_timing` 以清空跨暂停单调时钟样本，保留已完成点。
  - 新增 `_inspection_progress` 并接入 `_get_progress` 返回 `progress.inspection`（`total / completed / failed / estimated_seconds / sample_size`），仅在 `processing`/`extracting` 且有剩余点与有效均速样本时输出 `estimated_seconds`（最小 1 秒）。新增 `get_run_snapshot(run_id)` 在单事务内读取 `runs`、`records` 与 `progress`，避免接口返回记录表与进度不同步。
- **任务接口（`web_backend/app.py`）**：
  - `GET /api/runs/{run_id}` 改为调用 `STORE.get_run_snapshot(run_id)`，复用现有接口结构返回 `progress.inspection` 并保留全部既有进度字段。
- **顶部进度与估时 UI（`web_frontend/app/scan/page.tsx`、`web_frontend/app/globals.css`）**：
  - 扩展 `ScanProgress` 类型，新增 `formatRemainingTime` 与 `InspectionProgress` 组件，复用现有约 900ms 轮询在顶部文件名右侧（竖分隔线后）展示「檢驗點 已完成/總數」、可选「失敗 N」及带橙色时钟图标的「估算中…」「初估剩餘 …」「預計剩餘 …」；排队、无计划、0 点、停止或全部结束时自动隐藏估时。
  - 补齐 `.status-extracting` 脉冲指示点样式，调整 `.scan-header` 网格列宽（`minmax(max-content, 1fr) auto minmax(max-content, 1fr)`）与 `tabular-nums`，并补充 `≤1050px`、`≤900px`、`≤540px` 响应式折行规则，优先保留状态与右侧操作按钮。
- **新增自动化测试**：
  - `tests/test_inspection_plan.py`（4 项）：覆盖去重/缺号/冲突/SPC 过滤、不解码页面像素、异常页不掩盖可读页、`0` 与 `None` 区分及取消中断。
  - `tests/test_inspection_progress.py`（5 项）：覆盖无计划/空计划/历史记录兼容、首行与第 11/21 行分段采样、人工记录/重截/过期结果隔离、失败扣减与续跑重采样、取消隐藏估时与阻断迟到写回。

### 验证计划与实际结论

| 检查项 | 执行结果 |
| --- | --- |
| 执行 `python3 -m unittest discover -s tests -p 'test_inspection_*.py' -v` | 9/9 通过（`test_inspection_plan.py` 4 项 + `test_inspection_progress.py` 5 项） |
| 离线全量后端回归测试（全部 10 个 `tests/test_*.py`，隔离重定向 `web_backend.app` 导入时的默认库路径，避免触碰运行中的 Docker SQLite WAL 文件） | 49/49 通过，无后端回归 |
| 只读校验本地 14 页图纸缓存（`web_data/runs/c32530d55cca4a179075c1fb995f0039`，`613-32672.pdf`）调用 `orchestrator.inspection_candidates` | 通过（14 页统计出 118 个有效自动检验点，与预期一致） |
| 在 `web_frontend/` 执行 `./node_modules/.bin/tsc --noEmit --incremental false` | 通过（0 类型错误） |
| 在 `web_frontend/` 执行 `npm run lint` | 通过（0 错误/警告） |
| 在 `web_frontend/` 执行 `node --test tests/ui-errors.test.mjs` | 5/5 通过 |
| 浏览器界面实测 | 未实测；需在 `/scan` 实际检查任务运行/切换/取消/续跑、长文件名及窄屏（≤1050px / ≤900px / ≤540px）下的顶栏展示效果 |

## 2026-12-28：移除首页背景 C L A W 字母底纹

### 改动方案

- **首页组件（`web_frontend/app/page.tsx`）**：
  - 删除生成 54 个循环 `C / L / A / W` 字母的 `pattern` 常量。
  - 删除 Hero 浅色主背景中的 `<div className="letter-field" aria-hidden="true">...</div>`。
  - 删除可拖拽黑色图形 `.blob-world` 内部的 `<div className="letter-field letter-field-inverse">...</div>`，保留 `.hero-copy`、`.hero-copy-inverse` 及黑色图形拖拽与反色切换交互。
- **全局样式（`web_frontend/app/globals.css`）**：
  - 删除不再使用的 `.letter-field`、`.letter-field-inverse` 以及 `@media (max-width: 760px)` 下的 `.letter-field` 样式规则，避免残留无用样式。

### 验证计划与实际结论

| 检查项 | 执行结果 |
| --- | --- |
| 在 `web_frontend/` 执行 `./node_modules/.bin/tsc --noEmit --incremental false` | 通过（0 类型错误） |
| 在 `web_frontend/` 执行 `npm run lint` | 通过（0 错误/警告） |
| 在 `web_frontend/` 执行 `node --test tests/ui-errors.test.mjs` | 5/5 通过 |
| 检索 `web_frontend/` 确认无 `letter-field` 残留 | 通过（0 处残留） |
| 后端回归测试 | 未在宿主机重复执行（本次仅改动首页前端组件与样式，不涉及后端逻辑） |
| 浏览器界面实测 | 未实测；刷新首页 `/` 并拖拽黑色图形即可确认浅色背景与黑块内部均已无 `C L A W` 字母残留 |

## 2026-12-28：顶部图纸资料栏空值同步留白

### 改动方案

- **统一 `EditableCell` 空值留白（`web_frontend/app/scan/page.tsx`）**：
  - 移除顶部「圖紙資料」栏（`PROJECT`、`REVISION`、`AUTHOR`、`DATE`）传入的 `emptyPlaceholder="—"`，并精简 `EditableCell` 不再需要的 `emptyPlaceholder` 参数与占位符节点，使全部可编辑单元格在空值时统一留白。
  - 保留 `title={error || '點選以編輯'}`、`aria-label` 无障碍提示、点击/回车/失焦/`Escape` 编辑交互及无变更失焦不发送冗余 `PATCH` 请求的保护逻辑。
- **清理冗余占位样式（`web_frontend/app/globals.css`）**：
  - 移除不再使用的 `.editable-placeholder` 样式规则；保留 `.editable-cell-value` 的 `min-height: 20px` 与 `:hover` / `:focus-visible` 橙框样式，确保顶部四个字段留白时高度不塌陷且可正常悬停与点击编辑。

### 验证计划与实际结论

| 检查项 | 执行结果 |
| --- | --- |
| 在 `web_frontend/` 执行 `node --test tests/ui-errors.test.mjs` | 5/5 通过 |
| 在 `web_frontend/` 执行 `./node_modules/.bin/tsc --noEmit --incremental false` | 通过（0 类型错误） |
| 在 `web_frontend/` 执行 `npm run lint` | 通过（0 错误/警告） |
| 后端回归测试 | 未在宿主机重复执行（本次仅改动前端组件与样式，且避免宿主机测试导入 `web_backend.app` 访问正在运行的 Docker SQLite WAL 文件） |
| 浏览器界面实测 | 未实测；刷新 `/scan` 可直接确认顶部四栏留白及悬停「點選以編輯」提示 |

## 2026-12-28：检验表与审核模式空值留白显示

### 改动方案

- **可编辑单元格组件（`web_frontend/app/scan/page.tsx`）**：
  - 为 `EditableCell` 增加可选参数 `emptyPlaceholder?: string`（默认为空字符串 `''`），统一通过 `value == null ? '' : String(value)` 计算显示文本（移除不再使用的 `emptyCell` 辅助函数，同时避免数字 `0` 被误判为空）。
  - 「檢驗資訊」表格（`.inspection-table`）与「審核模式」字段区（`AuditPanel`）使用默认留白渲染，不再展示 `—`；顶部「圖紙資料」栏（`PROJECT / REVISION / AUTHOR / DATE`）显式传入 `emptyPlaceholder="—"` 保留原占位符。
  - 保留按钮的 `title={error || '點選以編輯'}` 悬停提示与点击编辑逻辑，仅在空值无占位符时补充 `aria-label` 以保障无障碍可读性。
  - 在进入编辑态时记录初始草稿值（`initialDraftRef`）并重置 `skipBlurSave`，若失焦时内容相对初始值未变更则直接退出编辑态，不触发无意义的 `PATCH` 请求，防止误触空白格后污染 `user_edited_fields` 锁定后端自动回填。
- **空白单元格点击热区样式（`web_frontend/app/globals.css`）**：
  - 为 `.editable-cell-value` 增加 `min-height: 20px`，避免「審核模式」等单行区域留白后按钮高度塌陷，同时保持 `display: block` 以兼容单行 `text-overflow: ellipsis`。
  - 为 `.inspection-table .editable-cell-value` 增加 `display: grid; grid-template-columns: minmax(0, 1fr); align-items: center; min-height: 32px;`，在 44px 高表格行中提供充足的悬停与点击热区，并确保单行/多行内容垂直居中与长词正常换行，保留现有 `:hover` / `:focus-visible` 橙框反馈。

### 验证计划与实际结论

| 检查项 | 执行结果 |
| --- | --- |
| 在 `web_frontend/` 执行 `node --test tests/ui-errors.test.mjs` | 5/5 通过 |
| 在 `web_frontend/` 执行 `./node_modules/.bin/tsc --noEmit --incremental false` | 通过（0 类型错误） |
| 在 `web_frontend/` 执行 `npm run lint` | 通过（0 错误/警告） |
| 在仓库根目录执行 `python3 -m unittest discover -s tests -p 'test_*.py' -q` | 40/40 通过，无后端回归 |
| 浏览器界面实测 | 未实测；建议在 `/scan` 实际查看检验表与审核模式留白效果、悬停「點選以編輯」提示、顶部「圖紙資料」栏 `—` 占位及点击填写/失焦行为 |

## 2026-12-28：检验表滚动区与繁体中文界面

### 改动方案与实际实现

- **滚动与分栏**（`web_frontend/app/globals.css`）移除 `.inspection-table-scroll` 的默认隐藏样式，保留原生 `overflow-y: auto` 和 `overflow-x: hidden`。分隔线悬停和窄屏下的 7px 规则只作用于右侧 `.drawing-scroll`。分隔线的透明拖动区只向右延伸 5px，避免覆盖左表滑块。
- **滚动条样式** 支持 `::-webkit-scrollbar` 的浏览器使用 16px 轨道和最小高度 40px 的滑块。滑块悬停时加深，按下时使用项目强调色。其他浏览器通过 `scrollbar-color` 设置配色，沿用原生尺寸。本次仅使用 CSS，未增加 React 自绘滚动条，系统或浏览器的自动隐藏设置仍可能影响实际可见性。
- **界面文案** 在 `web_frontend/app/layout.tsx` 声明 `zh-Hant`，更新同目录下 `page.tsx`、`compare/page.tsx` 和 `scan/page.tsx` 的中文文案、任务状态、预览、控件提示及无障碍标签。保留英文标识、文件名、工程数据及 Excel/ZIP 输出。
- **错误处理** 在 `web_frontend/app/scan/ui-errors.ts` 集中处理上传、取消、续跑、编辑、重截、手动框选和导出等操作的错误。`requireOk` 保留 HTTP 状态码供任务恢复逻辑判断，成功响应原样交由调用方读取。已知的 `detail`、纯文本及含 FAI 数量的提示映射为繁体，未知失败使用当前操作的繁体提示。后端响应格式不变。

### 验证计划与实际结论

| 检查项 | 执行结果 |
| --- | --- |
| 在 `web_frontend/` 执行 `node --test tests/ui-errors.test.mjs` | 5/5 通过，覆盖已知及未知错误、无效响应、网络异常提示、成功响应数据与 404/410 状态保留 |
| 在 `web_frontend/` 执行 `./node_modules/.bin/tsc --noEmit --incremental false` 和 `npm run lint` | 类型检查和 ESLint 均通过 |
| 在仓库根目录执行 `python3 -m unittest discover -s tests -p 'test_*.py' -q` | 40/40 通过，包含 Excel 与 ZIP 导出回归测试 |
| 浏览器交互与布局 | 未实测。需检查 macOS 下长短表的滚动条可见性、滑块与分隔线拖动、左右独立滚动、窄屏布局及审核与导出提示 |

## 2026-12-28：导出全部图片包与统一 SPC 截图命名

### 改动方案
- **统一 SPC 截图命名（`web_backend/app.py`）**：
  - 新增统一命名规划与文件名清洗函数，按 `STORE.list_records(run_id)` 顺序为每条有效截图记录生成唯一导出名（优先 `{SPC}.png`，空 SPC 降级 `FAI_{FAI}.png`，均为空兜底 `ROW_{no:03d}.png`；按大小写不敏感判重，冲突依次加 `_2`、`_3` 后缀；针对 OOXML `/xl/media/` 路径额外做 ASCII URI 安全兜底，防止非 ASCII SPC 触发 Excel 修复提示）。
- **改造 Excel 导出 `GET /api/runs/{run_id}/export.xlsx`（`web_backend/app.py`）**：
  - 新增 `NamedExcelImage(ExcelImage)` 覆写 `path` 为 `/xl/media/{media_name}`；按原比例缩放后构造带自定义 `PictureFrame` 的 `OneCellAnchor`，设置唯一递增 `cNvPr.id` 及 `cNvPr.name` / `descr` 为导出图片名，保持 Q 列原有嵌图尺寸与外观不变。
- **新增图片包导出 `GET /api/runs/{run_id}/export-images.zip`（`web_backend/app.py`）**：
  - 复用同一命名规划函数，校验每条记录的 `effective_crop_path` 位于 `run["run_dir"]` 内且存在，使用标准库 `zipfile.ZIP_STORED` 写入 `tempfile.SpooledTemporaryFile` 并以 `StreamingResponse` 分块输出 `{base_name}_images.zip`；任务不存在或无有效截图返回 `404`。
- **前端底部导出按钮与样式（`web_frontend/app/scan/page.tsx`、`web_frontend/app/globals.css`）**：
  - 新增 `exportingImages` 状态与 `exportImages()` 下载逻辑（解析后端 `detail` 错误提示并写入 `editError`）；在 `.inspection-table-actions` 右侧以 `.inspection-table-action-buttons` 包裹“导出全部图片包”（线框次级按钮）和“导出 Excel”主按钮。

### 验证计划与实际结论
- 新增后端单测 `tests/test_export_images.py`（5 个用例），覆盖 Excel 内嵌图片名/媒体路径、ZIP 图片包内容与顺序、人工重截优先、空 SPC 降级（`FAI_{fai}.png` / `ROW_{no:03d}.png`）、重名去重（含大小写冲突）、非法与非 ASCII 字符清洗、缺失文件跳过、空包 404 及路径越界防护。
- **实际验证结果**：
  - `python3 -m unittest discover -s tests -p "test_*.py" -v`：**40/40 通过**（含 `test_export_images.py` 5 项）。
  - `cd web_frontend && npm run lint`：**通过（0 错误/警告）**。
  - `cd web_frontend && npx tsc --noEmit`：**通过（0 类型错误）**。
  - 注：当前 macOS 沙箱策略限制加载本地未签名 `.node` 原生绑定（`@rolldown/binding-darwin-arm64` / `@next/swc-darwin-arm64`），`vinext build` / `next build` 需在宿主机常规环境或 Docker 容器内执行。

## 2026-11-25：同一 PDF 恢复最近任务

- 上传时计算 SHA-256，匹配历史记录中最近创建的相同文件；历史记录缺少哈希时读取保留的原 PDF 补算。匹配时直接打开旧任务，不再上传新任务覆盖结果。
- 后端重启后允许读取历史任务；进行中的旧任务标为中断并保留数据。完成任务直接展示，中断、取消或部分失败任务支持手动继续。
- 继续时复用已生成页面和 Spire 结果，跳过已完成页面及已保存的 FAI，重试尚未生成的 FAI 和失败或中止的字段提取；保留人工截图、字段和版本保护。
- 取消保留任务数据，上传新文件不自动删除旧任务；验证同文件恢复、历史迁移、并发上传去重、重启访问和续跑。

## 2026-11-25：人工截图优先读图

- 字段提取使用单 worker 优先队列；人工调整或手工选取的截图先于普通待处理截图，同优先级按提交顺序处理，不中断已经发送的请求。
- 保留截图版本校验和任务取消；被新截图替代的旧队列项不会覆盖最新结果。

## 2026-11-25：Stage 1 与 Stage 3 并行、实时字段提取

- 按整页 Spire FAI 标记直接启动 Stage 3，Stage 1 使用独立单 worker 异步识别 module；以本页全部 Stage 3 任务结束为翻页条件，不等待 Stage 1 或字段提取。
- FAI 候选 ID 基于页码与 Spire 标记，截图和模块按页坐标的 FAI 标记中心匹配；重叠时取面积最小的 module，未覆盖保留整页未分区入口。截图先到与 module 先到两种顺序均支持，关联更新不重复提取字段。
- 每张最终截图生成后立即提交到独立的单 worker 字段提取队列；使用数据库状态补扫未提交记录，保留取消、去重、版本防护与失败诊断。
- 前端隐藏待审核、页面警告红框和“处理部分失败”文案；保留后台日志与实际状态，字段提取结束后显示处理完成。
- 验证阶段并行、先后到达的 module 匹配、队列串行、页面推进、取消及前端构建。

## 2026-11-24：固定 Spire Stage 2（已实施）

本节覆盖下文历史 Stage 2 大模型调用与分块重试实现。

- `spire_fai_markers.py`：页坐标初始框、位置去重、编号冲突及缺失核查、SPC 诊断候选。
- `qwen_module_fai_pipeline.py`：移除 Stage 2 模型及 tile 路径，初始框直接提交 Stage 3；记录 `stage2_seed_plan.json` 和零模型请求计数。
- 模块重叠仅归属一次，未被 Stage 1 覆盖的标记保留在整页模块。初始截图来自完整页面原图。
- 手动新增使用 Spire 标记唯一相交匹配。移除原 Stage 2 首页元数据自动提取。
- 后端传播无文字层、提取失败、编号问题及 Stage 3 未完成状态；前端显示处理部分失败和待审核。
- 回归覆盖几何规则、坐标、干净截图、去重、模块外标记、无文字层、事件、未完成截图、后端异常传播及取消流程。模型响应使用离线桩验证，不消耗外部模型请求。

## Claw View PDF 扫描工作台（已实现）

### Approach

网页把 PDF 处理视为一个长期运行的 scan run，而不是一次同步 HTTP 请求。上传后，
本地后端先用 Poppler 把 PDF 逐页渲染成 PNG，再按页调用现有
`qwen_module_fai_pipeline.py`。只有 Stage 3 已经生成且验证为有效的
`crop2_refined` 才写入检验表；candidate 创建、恢复中的中间状态和失败结果不会显示。

目前没有可靠来源的 `Project / Revision / Author / Date / Module / Nominal / USL /
LSL / 100% / DC / Points` 全部作为 nullable 字段保留，UI 显示完整列但不填值。未来的
“第一页检验信息抽取层”只负责更新这些字段，不改变 pipeline 的识别协议和网页表格结构。

### Algorithm

```text
PDF upload
  -> Poppler CPU render (page PNGs)
  -> page 1..N sequential orchestration
  -> existing module / FAI / recovery pipeline
  -> valid crop2_refined JSONL event
  -> SQLite record (model bbox + model crop)
  -> table polling update, sorted by numeric FAI
  -> row click selects the PDF page and shows an editable dashed crop box
  -> progress view opens the Stage 1 overview, then a clickable module FAI overview
  -> user edits the dashed bbox directly on the current large drawing
  -> crop original rendered page
  -> append crop revision + set user override
  -> effective result = user result, otherwise model result
```

### Architecture

```text
web_frontend/app/scan/page.tsx
  | POST/GET/PUT
  v
web_backend/app.py (FastAPI)
  |-- ScanStore ----------------------> web_data/claw_view.sqlite3
  |-- process_pdf_run()
        |-- pdftoppm -----------------> web_data/runs/<id>/pages
        |-- qwen_module_fai_pipeline.py per page
              |-- append refined_crop_ready JSONL event
              v
        consume_new_events() ----------> records table

manual crop PUT
  -> crop source page with Pillow
  -> web_data/runs/<id>/user_crops
  -> crop_revisions + records.user_bbox/user_crop_path
```

`records` 同时保存模型版本与用户版本。接口只计算 `effective_bbox` 和
`effective_crop_path`，优先级固定为 user > model，因此人工修改不会破坏原始模型证据，
也不会被后续刷新覆盖。

## 0. IronMan Stage 2 CPU Structural X-Ray（新增）

`qwen_module_fai_pipeline.py` 在生成 `crop2` 的第一次 27B FAI 集群识别前，
先调用 `fai_xray.py` 对每张 `crop1/module` 执行一次纯 CPU 证据编码：

```text
module image
  -> Tesseract proposes FAI/text evidence
  -> OpenCV proposes FAI bubbles, annotation frames, lines and arrowheads
  -> CPU associates A/T/L/H/G/R by spatial continuity
  -> render xray.png and save xray.json
  -> one existing 27B Stage 2 request
  -> crop2
```

颜色表示 `Cxx` 集群归属，字母表示证据类型。未能可靠归属的全量 OCR、Hough
线段和轮廓不会绘制到模型输入。每个 Stage 2 module 固定保存：

- `module_original.png`：未标记的原始 module；
- `xray.png`：给 Qwen 且供人检查的 CPU 结构 X 光图；
- `xray.json`：每个 cluster 的 A/T/L/H/G/R、缺失类别和诊断计数；
- `system_prompt_xray.txt`：实际使用的 X 光图说明。

该阶段不调用 LocateAnything，不增加 GPU 模型调用。X-ray 仅使用 Tesseract、OpenCV
和 NumPy 在 CPU 上生成；Stage 2 仍然只调用一次 Qwen 27B，Stage 3 recovery 保持原流程。

## 1. 实施范围

当前实现位于 `qwen_module_blind_test.py`，是一个单文件命令行程序。本文件描述其 Approach、Algorithm 和函数级 Architecture，不规划目录重构，也不引入未实现的多轮推理、传统视觉检测或评估指标。

## 2. Approach

### 2.1 核心方法

采用 **single-pass full-image blind test**：

1. 将未经切片的完整原图直接交给 Qwen VLM；
2. 要求模型自行发现图像中的独立内容模块；
3. 要求模型以固定 JSON 协议输出 `0..1000` 归一化边界框；
4. 客户端只做严格解析、schema 校验、坐标换算和可视化；
5. 保存原始响应和全部运行参数，确保结果可审计。

这个方法刻意减少外围工程干预，使检测结果能够代表模型在指定 prompt 和完整图输入下的原生能力。

### 2.2 设计原则

#### 原始答案优先

模型响应先原样落盘，再进入解析。解析失败不能覆盖或改写原始回答。

#### 最小后处理

允许的后处理只有：

- 移除常见 `<think>...</think>` 包装；
- 移除包围整个回答的 Markdown JSON fence；
- JSON 解析；
- schema 和坐标合法性校验；
- 从归一化坐标线性换算到像素坐标。

不允许自动修复 JSON、补全字段、NMS、框合并、框缩放或重复请求。

#### 部分结果保留

如果 `objects` 中部分对象非法，保留其他合法检测，同时把非法对象及其错误原因记录到结果中。

#### 运行可追溯

保存 prompt、输入路径、图片尺寸、模型配置、耗时、原始响应、解析响应和最终结果。

## 3. Algorithm

### 3.1 主流程

```text
解析 CLI 参数
      |
      v
检查 max_tokens 和 timeout
      |
      v
解析输入/输出路径并检查图片存在
      |
      v
读取图片并转换为 RGB
      |
      v
保存 prompt 与 run_config
      |
      v
创建 OpenAI-compatible client
      |
      v
完整原图编码为 PNG data URL
      |
      v
单次调用 Qwen Chat Completions
      |
      v
保存 raw_response.txt
      |
      v
移除 think/fence 包装并严格解析 JSON
      |
      +---- 失败 ----> 写 json_parse_error，退出 2
      |
      v
保存 parsed_response.json
      |
      v
检查 objects 顶层 schema
      |
      +---- 失败 ----> 写 schema_error，退出 3
      |
      v
逐个校验 object 和 bbox
      |
      v
归一化坐标转换为像素坐标
      |
      v
写 results.json 并绘制 visualization.png
      |
      +---- 全部合法 ----> 退出 0
      |
      +---- 部分非法 ----> 退出 4
```

任何未在上述分支内处理的异常由 `main()` 捕获，打印错误后退出 `1`。

### 3.2 图片编码算法

输入图片先转换为 RGB，再以 PNG 写入内存缓冲区：

```text
PIL Image
   -> RGB
   -> PNG bytes
   -> Base64 string
   -> data:image/png;base64,...
```

编码过程不修改原图尺寸。

### 3.3 JSON 清理与解析算法

对模型文本依次执行：

1. 删除完整的 `<think>...</think>` 内容；
2. 删除开头的 ` ```json ` 或 ` ``` `；
3. 删除结尾的 ` ``` `；
4. 调用 `json.loads()`；
5. 检查顶层必须是 object。

这里的“清理”只处理输出包装，不修复 JSON 内容。

### 3.4 Detection 校验算法

对 `objects` 中每个元素独立检查：

```text
object 是 dict？
   |
   v
bbox 是长度为 4 的数组？
   |
   v
四个值都是非 bool 数字？
   |
   v
所有坐标位于 0..1000？
   |
   v
x_min < x_max 且 y_min < y_max？
   |
   v
description 是字符串？
   |
   v
id 是允许的标量？
```

任一检查失败时，该对象进入 `invalid_objects`；全部检查通过时，构造不可变的 `Detection`。

### 3.5 坐标换算算法

设原图尺寸为 `W × H`，模型输出归一化框为：

```text
[x1, y1, x2, y2], 每个值范围为 0..1000
```

像素坐标计算为：

```text
pixel_x1 = round(x1 / 1000 × W)
pixel_y1 = round(y1 / 1000 × H)
pixel_x2 = round(x2 / 1000 × W)
pixel_y2 = round(y2 / 1000 × H)
```

换算后不执行 NMS、clamp、padding 或几何修正。

### 3.6 可视化算法

1. 复制 RGB 原图；
2. 根据图像尺寸计算最小线宽；
3. 按预设颜色表循环选择框颜色；
4. 绘制每个合法 `bbox_pixels`；
5. 在框顶部绘制 ID 标签；
6. 如果标签会超出底边，则尝试放到框的上方；
7. 保存为 `visualization.png`。

## 4. Architecture

### 4.1 函数调用总览

```text
__main__
  |
  v
main()
  |
  +-- build_parser()
  |
  +-- parser.parse_args()
  |
  +-- 参数范围检查
  |
  +-- run(args)
        |
        +-- Path / PIL.Image.open()
        |
        +-- write_json(run_config.json)
        |
        +-- OpenAI(...)
        |
        +-- call_qwen(...)
        |     |
        |     +-- image_to_data_url(image)
        |     |
        |     +-- client.chat.completions.create(...)
        |
        +-- parse_model_json(raw_response)
        |     |
        |     +-- remove_thinking_and_fences(raw_response)
        |     |
        |     +-- json.loads(...)
        |
        +-- write_json(parsed_response.json)
        |
        +-- validate_detections(parsed, width, height)
        |     |
        |     +-- Detection(...)
        |
        +-- write_json(results.json)
        |     |
        |     +-- dataclasses.asdict(Detection)
        |
        +-- draw_detections(image, detections)
              |
              +-- PIL.ImageDraw
```

### 4.2 函数职责与连接

| 函数/类型 | 输入 | 输出 | 上游调用者 | 下游依赖 |
|---|---|---|---|---|
| `Detection` | ID、描述、两套坐标 | 不可变检测记录 | `validate_detections()` | `asdict()`、`draw_detections()` |
| `image_to_data_url()` | Pillow Image | PNG Base64 data URL | `call_qwen()` | `io.BytesIO`、`base64`、Pillow |
| `remove_thinking_and_fences()` | 模型原始文本 | 去除包装后的文本 | `parse_model_json()` | `re` |
| `parse_model_json()` | 模型原始文本 | 顶层 JSON object | `run()` | `remove_thinking_and_fences()`、`json.loads()` |
| `validate_detections()` | JSON object、图像宽高 | 合法 Detection 列表、非法对象列表 | `run()` | `Detection` |
| `draw_detections()` | 原图、合法 Detection | 带框 Pillow Image | `run()` | `PIL.ImageDraw` |
| `call_qwen()` | client、模型、图片、生成参数 | 模型响应文本 | `run()` | `image_to_data_url()`、OpenAI client |
| `write_json()` | 文件路径、Python value | JSON 文件 | `run()` | `json.dumps()`、`Path.write_text()` |
| `run()` | CLI namespace | 业务退出码 | `main()` | 上述所有核心函数 |
| `build_parser()` | 无 | ArgumentParser | `main()` | `argparse` |
| `main()` | 命令行环境 | 最终退出码 | `__main__` | `build_parser()`、`run()` |

### 4.3 控制职责

`main()` 负责进程级控制：

- 创建和解析 CLI；
- 校验数值型参数；
- 捕获未处理异常；
- 将异常统一转换为退出码 `1`。

`run()` 负责一次测试运行的业务编排：

- 文件和输出目录处理；
- 配置落盘；
- 模型调用；
- 解析与校验分支；
- 结果与可视化落盘；
- 返回精确业务退出码。

其他函数均保持单一职责，不直接控制完整运行生命周期。

### 4.4 数据流

```text
Image path
   -> PIL Image
   -> PNG data URL
   -> Qwen raw text
   -> parsed dict
   -> valid Detection[] + invalid object[]
   -> results.json + visualization.png
```

旁路审计数据为：

```text
固定 prompt -----------------> system_prompt.txt / user_prompt.txt
CLI 参数 + 图片信息 ---------> run_config.json
Qwen 原始文本 ---------------> raw_response.txt
成功解析的原始 JSON ---------> parsed_response.json
```

## 5. 验证计划

### 5.1 正常路径

- 模型返回空 `objects` 数组；
- 模型返回一个合法对象；
- 模型返回多个合法对象；
- 检查归一化坐标到像素坐标的换算；
- 检查可视化框和 ID。

### 5.2 格式错误

- 非 JSON 文本；
- JSON array 作为顶层；
- 缺少 `objects`；
- `objects` 不是数组；
- 混合合法与非法对象；
- bbox 长度错误、包含 bool、越界或坐标倒置；
- description 不是字符串；
- id 是 object、array 或 null。

### 5.3 运行错误

- 输入文件不存在；
- Pillow 无法读取图片；
- endpoint 无法连接；
- API 请求超时；
- 无权限创建输出目录或写入结果。

## 6. 当前限制与后续边界

当前保持单文件结构有利于盲测逻辑审计。如果未来增加批量评估、ground truth、IoU 统计或多模型实验，应另行设计评估层，避免改变本脚本的单次、完整图、最小后处理基准语义。

---

# `qwen_module_fai_pipeline.py` 双模型流式精修变更

## 7. 变更目标

现有两阶段 pipeline 保留 27B 的前置识别能力，并在每个 `crop2` 生成后立即启动一个独立的精修任务：

```text
Qwen3.8-27B-MLX-8bit
  Stage 1：完整原图 -> module/crop1
  Stage 2：crop1 -> FAI cluster/crop2
                         |
                         | crop2 一旦保存立即提交
                         v
Qwen3.8-27B-MLX-8bit（Recovery role）
  Stage 3：单个 agent 判断完整性，并可同时要求扩张多个方向
```

原始 `crop2` 不覆盖。精修结果保存到 `crop2_refined`，完整决策记录保存到 `stage3_recovery`。

## 8. Approach

### 8.1 双模型职责分离

- 27B 继续负责完整图 module 检测和每个 module 的一次 FAI 集群判断；
- Recovery模型不重新发现或验证 FAI、SPC、描述文字和 leader 起点，只判断箭头实际指向的目标部件是否足够完整；
- Recovery模型只允许输出 `finish` 或 `expand`；`expand` 携带一个或多个 `left/right/up/down`；
- 方向只表示缺失内容位于当前 crop 的哪一侧，不能解释为箭头自身的视觉朝向；
- 模型只做决策，Python 是唯一可以修改 crop 坐标的组件。

### 8.2 流式生产者/消费者

Stage 2 是 crop2 生产者。每次 `save_stage2_crops()` 保存一张新图，立即通过 callback 提交 recovery Future。默认只有一个 crop recovery worker，每个 crop 的每一轮只发出一次 Recovery模型请求。

27B 提交 recovery 后不等待该 crop 完成，继续处理下一个 module。全部 Stage 2 工作提交完毕后，主线程等待剩余 recovery Future 收敛。

### 8.3 单 Agent 多方向决策

单个 Recovery agent 从红圈 FAI 的箭头端点开始追踪目标轮廓。目标完整时输出 `finish`；目标越过洋红框时输出 `expand`，并在 `expand_sides` 中一次列出所有缺失方向，例如 `left + down`。非法响应不修改 crop，下一轮重新观察。

判断规则按通用工程图标注拓扑分为三类，而不是针对某个 FAI 编号或某张图设置特例：

1. direct leader/callout：箭头直接接触物理目标，从接触点追踪目标轮廓；
2. linear/angular/distance dimension：尺寸箭头落在 extension/witness line 或角度射线上，必须继续沿这些线找到被测物理表面；
3. diameter/radius dimension：识别 `Ø`、`⌀`、`R`，继续找到对应圆、孔、圆柱或圆弧特征。

尺寸线、extension line、centerline、leader、箭头和文字均属于 annotation geometry，不等于 physical target geometry。未找到物理目标时禁止 `finish`；标注路径离开观察范围时，沿其离开方向继续扩张。

## 9. Algorithm

### 9.1 全局坐标恢复

Stage 2 的 cluster bbox 是 crop1/module 局部坐标。精修前转换为完整原图坐标：

```text
global_x1 = module_x1 + cluster_x1
global_y1 = module_y1 + cluster_y1
global_x2 = module_x1 + cluster_x2
global_y2 = module_y1 + cluster_y2
```

每一轮观察和最终裁图都从完整原图生成，不能从上一轮已经裁剪的图片继续裁，以免累积缩放和编码损失。

### 9.2 单张带框 Observation

每轮 agent 看见一张观察图。Python 以当前 crop 为中心，从完整原图向上、下各增加当前 crop 高度的 50%，向左、右各增加当前 crop 宽度的 50%，用洋红色矩形框出扩张前的当前 crop，并用红色椭圆圈出当前候选对应的 FAI 圆形标记。只把这一张带框、带红圈的扩展观察图发送给 Recovery模型。

模型只追踪红圈 FAI 自己的标注、leader 和箭头，不追踪其他 FAI。它判断该箭头目标在洋红框内部是否足够完整；如果目标轮廓越过洋红框，则在 `expand_sides` 中输出所有缺失方向。Python 在同一轮同时更新这些边，下一轮围绕新的 crop 再构造观察图。观察图最长边默认限制为 2400 像素；该缩放只影响模型输入，不改变全局坐标或最终输出分辨率。

### 9.3 严格决策协议

agent 必须只返回：

```json
{
  "action": "finish|expand",
  "expand_sides": ["left|right|up|down"],
  "reason": "complete|target_clipped|uncertain",
  "confidence": 0.0
}
```

`finish` 必须对应空的 `expand_sides` 和 `reason=complete`；`expand` 必须至少包含一个方向，并允许同时包含多个不重复方向。字段缺失、多余字段、非法枚举或非法 confidence 时，该轮决策无效，crop 保持不变。

Recovery 请求通过 OpenAI-compatible `response_format.type=json_schema` 发送 `RECOVERY_DECISION_SCHEMA`，在解码阶段约束最终内容只能是上述 JSON 对象。该约束仅添加到 `call_recovery_agent()`，不影响 Stage 1 module detection 或 Stage 2 FAI detection。Recovery 默认 `max_tokens=2048`，为模型完成标注拓扑判断保留足够输出预算。

### 9.4 六轮状态机

```text
current = initial crop2 global bbox

for round in 1..6:
    observation = 当前 crop 四边各扩 50%，框出当前 crop，并红圈标出候选 FAI
    decision = 调用一次 Recovery agent

    decision 无效:
        crop 不变
        下一轮重新观察

    decision.action == finish:
        status = finished
        停止

    decision.action == expand:
        Python 同时向 expand_sides 中的所有方向扩图
        下一轮重新观察

    扩张因原图边界没有产生像素变化:
        status = boundary_exhausted
        停止

六轮结束仍未 finish:
    status = max_rounds_exhausted
```

每轮最多调用一次 Recovery模型。最坏情况为每个 crop2 调用 6 次。

### 9.5 扩图

默认 `step_norm=250`：每个被选中的水平边扩大当前宽度的 25%，每个被选中的垂直边扩大当前高度的 25%。例如 `left + down` 会在同一轮同时修改 `x1` 和 `y2`。所有新坐标 clamp 到完整原图。模型不输出坐标或扩张量。

`finish` 使用物理目标的四边审计：可识别的局部目标不等于完整目标；从箭头落点或被测表面继续追踪同一物理轮廓/结构单元。如果相关物理轮廓、表面、壁、剖面线区域或连接结构接触或穿过洋红框任意一边，并在框外继续，则禁止 `finish`，且必须一次返回所有对应方向。标注线穿框不等同于物理目标穿框。

## 10. Architecture

```text
run()
  |
  +-- stage1_detect_modules()                    # 27B
  |
  +-- stage2_detect_fai_for_module()             # 27B
  |     |
  |     +-- save_stage2_crops()
  |            |
  |            +-- local_box_to_global()
  |            +-- on_crop(RecoveryCandidate)
  |                    |
  |                    +-- recovery_executor.submit()
  |
  +-- recover_crop_candidate()                   # Recovery worker
        |
        +-- build_recovery_observation()
        +-- request_recovery_decision()
        |      |
        |      +-- call_recovery_agent() x 1
        |      +-- parse_recovery_decision()
        |
        +-- finish
        |      or
        +-- expand_crop_sides()
               |
               +-- next observation
```

## 11. 输出与状态

```text
output/
├── crop2/                    # 27B 原始结果
├── crop2_refined/            # 精修图；目标 FAI marker 由红色矩形框标出
└── stage3_recovery/
    └── <candidate_key>/
        ├── initial_crop.png
        ├── round_01/
        │   ├── observation.png
        │   ├── decision_raw.txt
        │   ├── decision.json
        │   └── decision_result.json
        └── result.json
```

只有 `finished` 表示 agent 已确认完整；`boundary_exhausted`、`max_rounds_exhausted` 和 `error` 都保持 `valid=false`，pipeline 返回 partial error 状态，不能把未确认 crop 当作成功结果。

## 12. 验证计划

- `expand_sides=[left,down]` 在同一轮同时扩张左边和下边；
- `finish` 携带非空 `expand_sides` 时判定为非法；
- 非法响应不修改 crop 并触发下一轮；
- crop1 局部坐标正确转换为完整原图坐标；
- left/right/up/down 扩张方向和 clamp 正确；
- 第六轮没有 finish 时返回 `max_rounds_exhausted`；
- 每轮恰好启动一次 agent 请求；
- crop2 保存 callback 在 Stage 2 继续下一个 module 前提交 recovery；
- 原始 crop2 不被精修结果覆盖；
- mock client 集成测试不依赖真实模型服务。


# Claw View 工作台编辑、导出与滚动体验实施计划

## 目标与范围

在既有 PDF 扫描工作台上增加检验记录字段编辑、Excel 导出以及左右面板的宽度和垂直滚动体验。保留已有记录识别、截图重截和进度轮询流程。

## 实施方案

### 1. 更新文档

- 在 `prd.md` 现有内容末尾增加工作台产品需求；仓库不存在 `pre.md`。
- 在本实施计划末尾记录本次功能架构、数据流和验收点。
- 在 `tech_stack.md` 增加 xlsx 生成依赖和浏览器端交互实现说明。

### 2. 可编辑记录

- 后端增加受字段白名单约束的记录更新请求模型和 `PATCH /api/runs/{run_id}/records/{record_id}`。
- SQLite 更新接口只写入被允许的业务字段并更新 `updated_at`；不允许修改 id、序号、候选键、bbox、截图路径等系统/审计字段。
- Project、Revision、Author、Date 同时保存在 scan run 和已有记录中；扫描尚未完成时新增的记录也继承 run 级图纸资料。
- 前端单元格切换为受控输入，失焦或 Enter 保存、Escape 取消；保存状态与失败提示可见。
- API 返回更新后的记录，前端合并至当前任务状态。

### 3. Excel 导出

- 后端新增 `GET /api/runs/{run_id}/export.xlsx`，用 openpyxl 创建工作簿并通过 `StreamingResponse` 下载。
- 列顺序固定为 No.、Project、Revision、Author、Date、Module、Page、FAI、SPC、Description、Nominal、USL、LSL、100%、DC、Points、SPC截图。
- 按记录当前有效截图路径插入 PNG，按列设置宽度、表头填充、边框、冻结首行和筛选。
- 前端在左侧结果区底部放置导出按钮；无任务/无记录时禁用。

### 4. 面板尺寸与滚动

- 用 CSS grid 的可拖拽列尺寸控制左右面板；维持 30%–75% 左栏边界并处理极窄视口。
- 左侧 table 使用固定布局和 `width: 100%`，避免 `max-content` 引入横向滚动；长内容换行/省略，截图列按空间缩放。
- 左面板本身承担垂直滚动，右侧图纸的 `.drawing-scroll` 保持自己的纵向滚动；不允许横向滚动。
- 分隔条设为 hover/focus 的交互热点，通过父级状态控制左右各自 scrollbar 可见；鼠标进入表格或绘图区时滚动归属保持在当前面板。
- `No.` 和表头使用 sticky 定位，确保压缩宽度时仍可快速定位。

## 数据流

```text
表格编辑 -> PATCH record -> SQLite 白名单字段更新 -> 返回记录 -> 更新 React run.records
导出按钮 -> GET export.xlsx -> 数据库读取任务记录 -> openpyxl 写表格和有效 PNG -> 浏览器下载
左右滚轮 -> 面板各自 overflow-y:auto -> 分隔线 hover/focus 显示对应滚动提示
```

## 验收点

- 修改多个字段并刷新，数据库持久化值正确；不能通过接口改写系统字段。
- xlsx 有 17 列，`No.` 第一列，四个元数据列紧随其后；截图对应记录且用户重截优先。
- 通过 Excel 软件可打开导出文件，图片不遮挡文字且行高/列宽可用。
- 拖分隔条向左压缩左栏时无水平滚动条；鼠标滚轮只滚动当前所在面板。
- 鼠标靠近中分隔区域显示垂直滚动条，移开后收起；键盘焦点也能访问面板。

# 精修框交互与局部放大实施补充

## 数据与框呈现

- 使用 `run.records` 作为唯一精修框数据源；记录由现有 Stage 3 `crop2_refined` 消费流程产生。
- 大图按记录的 `effective_bbox` 绘制普通精修框；部件图通过当前页、模块和候选 key 将记录映射到部件局部坐标。
- 移除来自 `stage1_modules` 和所有 `stage2_modules.valid_clusters` 的可见候选 overlay。
- 以 `selectedId` 作为唯一编辑框身份。未选框只可点击，选中框复用现有虚线框拖动/缩放与 crop PUT 保存逻辑。

## 局部放大视图

- 扩展 `InteractiveDrawing`，为每个普通精修框提供右上角放大镜控件。
- 点击后从当前已加载的原始视图像素生成带边界约束的上下文窗口；窗口以 bbox 为中心并留出周边空间，优先覆盖约 2.5 倍 bbox 宽高，触及图像边界时平移窗口而不越界。
- 将焦点窗口映射为局部坐标系，在现有绘图容器内 fit 显示；绘制选中框及其调整控制点。
- 局部坐标的拖动/缩放变更反算为原图坐标后调用现有保存回调，避免新增记录或改动 API 数据协议。
- 放大控件切换为返回全图状态；返回后保留选中记录及已保存 bbox。

## 验收检查

- 大图及部件图只显示记录中存在的精修框。
- 任意时刻仅 `selectedId` 对应的一个框可编辑；点击其他精修框会切换编辑目标。
- 放大镜区域可以点击而不触发框拖动、框选择以外的 overlay 行为。
- 在局部放大视图的四边和图像边角拖动、缩放，保存 bbox 仍落在原始图像坐标范围内。
- 返回全图后记录截图与表格状态保持一致。

## 兼容既有 Stage 1 部件全览

- `viewMode === 'overview'` 继续加载后端已生成的 `overview_url` 整页总览图，保留图中 Stage 1 模块框和标签。
- 部件全览是独立只读视图；精修框唯一来源和单框编辑规则只约束大图与部件编辑视图。
- 在 Stage 1 全览图上按 `stage1_modules[].bbox_pixels` 放置透明点击命中框，并叠加黑底白字 `MODULE N` 标签；点击框或标签后切换到对应模块原图，并仅用该模块的 refined records 绘制可交互框。
- “查看部件全览”与“返回原图”切换时清空局部放大状态，保留当前任务和页码。

## 大图选中框规则

- 大图编辑视图不渲染 records 全量 overlay；只有左侧表格点击明确选中的记录才显示对应黄色编辑框。
- 加入独立的表格选中来源标记，模块图内部选择记录不自动污染整页大图。
- 页码切换、进入部件全览或从部件图选择记录时清除大图选中框状态。

## 任务恢复与实例隔离实施

1. 后端模块初始化时创建进程级 UUID `BACKEND_INSTANCE_ID`；扩展 `runs` 表保存任务所属实例。
2. SQLite 初始化后，将旧实例仍处于 queued/rendering/processing 的任务更新为 `interrupted`，记录服务进程重启原因；已完成/失败历史不改写。
3. `/api/health` 与任务创建响应返回 `backend_instance_id`。
4. 实现统一 run 查验：所有 `/api/runs/{run_id}` 详情、记录编辑、图片资源和 Excel 导出端点均检查任务实例；旧实例任务返回 HTTP 410 Gone。
5. 前端使用版本化 localStorage 键保存 `{run_id, backend_instance_id}`。上传成功后先保存指针，再读取任务详情；新上传成功后替换旧指针。
6. 页面启动先显示恢复态并请求 health。实例相同则获取任务并恢复任务视图、对运行中任务继续轮询；实例不同则清理指针并回到待扫描页。
7. 轮询网络错误不清空任务，采用有上限的退避重试；成功后重置退避。遇到 410、实例变化或任务明确不存在时清理指针与页面数据，禁止自动重新上传 PDF。
8. 防止竞态：启动恢复完成前不显示待扫描页；仅当异步响应对应的 run_id 仍为当前任务时才可更新界面，防止旧响应覆盖新任务。

## 验收检查

- 前端重新挂载恢复相同 run_id，且不会重复 POST `/api/runs`。
- 短时断网期间保留已加载任务/记录，网络恢复后轮询继续。
- 重启 FastAPI 后 health 返回新实例 ID，旧未完成任务成为 interrupted，其详情及子资源 API 返回 410。
- 新任务创建、编辑记录、进度读取、图片读取、导出等路由均不能通过旧 run_id 访问。

## SPC 截图预览与右侧取景实施

1. 缩略图本身成为语义化点击目标；点击时复用 `selectRecord(record, 'page', true)` 同步右侧选框，并记录当前预览 `record.id` 与触发元素。
2. 使用 React Portal 将浮层渲染到 `document.body`。垂直位置以触发元素所在 `<tr>` 的顶边为锚点，动态限制图片最大高度，先完整缩放截图，再让浮层底边落在当前行顶边上方；不回退到当前行下方。横向仍按缩略图位置对齐并限制在视口内，避免表格 overflow 裁切。
3. 浮层直接加载 `record.crop_url` 对应的有效截图，按原比例完整显示并受视口最大宽高限制；沿用 `updated_at` 缓存版本，保存人工重截后自动更新。
4. 监听滚动与窗口尺寸改变重新定位；左侧其他区域点击、按 Esc、换页、换任务及记录不存在时关闭。右侧框编辑期间保留浮层，保存后由 `updated_at` 驱动截图更新。
5. 将 `focusWindow` 的取景系数从 2.5 改为 3.0，使右侧放大视图包含更多上下文；框的原图坐标映射及 `PUT crop` 保存逻辑保持不变。
6. 仅在未进入局部放大模式时渲染框上的放大镜；放大模式保留返回全图按钮。
7. 将右侧 PDF 视图的组件 key 纳入表格选框状态，确保同一记录从普通大图切入选中态时重建可拖动框，而不保留旧的空草稿。

## 验收检查

- 处理中的已有截图无需等待任务完成即可弹出完整预览、选中右侧框。
- 第 1 行、第 8 行及更靠下的记录预览都位于各自表格行上方，不覆盖当前行编辑控件；窗口缩放/滚动后位置仍正确，外部点击和 Esc 可关闭。
- 连续选择不同截图时无旧图闪现，人工重截后预览跟随有效截图更新。
- 框靠近图片边界时取景不会越界，拖动、缩放后的保存坐标仍正确。


# Claw View 审核模式实施补充

## 高层方案

审核模式作为 `scan/page.tsx` 的独立视图状态实现，普通模式的现有检验表和右侧图纸流程保持原样。模式开启时，左侧表格替换为审核面板；右侧当前页绘制所有可审核记录的 FAI 圆圈。所有框编辑继续使用页面像素坐标系，避免引入第二套持久化协议。

## 组件与函数职责

1. **审核模式状态与切换处理**
   - 在扫描页增加 `auditMode` 状态，以及 `hoveredRecordId`、`lockedRecordId` 和当前临时 bbox 状态。
   - `toggleAuditMode()` 负责切换布局、关闭旧的截图浮层/临时焦点，并在退出审核模式时保留扫描任务、页码和已保存记录。
   - `getActiveAuditRecord()` 按“悬停记录优先，否则点击锁定记录”的规则返回当前审核记录；悬停离开时回退到锁定项。

2. **FAI 圆圈 overlay 生成**
   - `buildAuditOverlays(records, pageIndex)` 只选择当前页可审核的 `run.records`，依据每条记录的 `effective_bbox` 计算圆心和标签。
   - 扩展 `Overlay` 支持圆形标记、`onMouseEnter`、`onMouseLeave` 与现有 `onClick`；悬停只切换临时预览，点击更新锁定记录。
   - 将选中圆圈绘制为强调态。保持 Stage 1 全览和现有普通模式的 overlay 规则独立。

3. **审核信息面板**
   - 新建 `AuditPanel`（可放在 `web_frontend/app/scan/` 下），接收当前记录、临时 bbox、指针拖动回调和保存状态。
   - 顶部字段复用 `EditableCell` 与现有字段更新函数；底部左右两图分别呈现完整 FAI 截图和 3 倍局部视图。
   - 未选择记录时显示空状态；没有截图或正在保存时分别显示对应状态，不隐藏错误反馈。

4. **双图实时 bbox 同步**
   - 扩展 `InteractiveDrawing` 的选框移动/缩放逻辑，增加 `onDraftChange(bbox)` 回调，在每次 pointer move 后报告未提交 bbox；仍由组件内部约束 bbox 不越出图像边界。
   - 将现有 pointer 坐标换算逻辑复用到审核视图。若右侧编辑图是局部窗口，先加窗口原点偏移，再换算回整页坐标；临时 bbox 始终用整页像素坐标保存。
   - 完整截图预览按临时 bbox 即时绘制当前框/新 crop 范围；Canvas 2D 用同一 bbox 和现有 `focusWindow()` 生成约 3 倍取景。两图共享状态，避免分别维护造成不同步。
   - pointer move 只更新本地草稿，不请求后端；pointer up 时调用现有 `saveRecord(record, finalBbox)` 一次提交。保存失败时保留草稿及选中记录，成功后以服务端返回记录替换旧记录并通过 `updated_at` 刷新截图缓存。

5. **布局与样式**
   - `scan/page.tsx` 根据 `auditMode` 条件渲染原检验表或 `AuditPanel`，右侧图纸沿用现有页码导航和绘图容器。
   - 在 `globals.css` 增加审核面板字段布局、双图响应式布局、圆圈默认/悬停/锁定样式、选框手柄和保存状态样式。
   - 窄屏下两张截图改为纵向排列；保留可操作的点击锁定，不依赖 hover 才能审核。

## 数据与接口边界

- 不新增 Python 包、npm 包、API 路由或 SQLite 表。
- 字段编辑沿用现有字段更新接口；框保存沿用 `saveRecord` 和现有 crop PUT。
- 截图仍由现有后端从源 PDF 页面重截；模型 bbox 与人工 bbox 的优先级、裁剪历史和 AI 字段提取触发规则不变。
- 现有普通模式仅单条显式选中框的规则继续有效；审核模式的“显示当前页全部 FAI 圆圈”是独立的只读定位层，只有当前审核项的编辑框可拖动或缩放。

## 高层验收检查

- 普通模式进出审核模式后布局及任务状态正确；右侧页码变化后只显示对应页的 FAI 圆圈。
- 鼠标悬停可预览，点击可锁定；鼠标离开后保持点击项，点击另一标记后切换。
- 编辑局部截图框时两张图随临时 bbox 同步变化；仅 pointer up 触发一次保存。
- 保存成功后完整图、局部图和表格缩略图均使用新版本；失败保留草稿且可重试。
- 无截图、空记录、窄窗口、触控/无 hover 输入等状态都有可用界面反馈。

# 审核模式扩展：部件图、手动画框与模型字段并发

本节是在既有审核模式实施思路上的增量，不替换前面已经记录的悬停/锁定和双截图联动方案。

## 高层实现思路

### 1. 锁定记录时切换到部件图

- 在 `scan/page.tsx` 继续用当前页 `run.records` 生成 FAI 圆圈；将圆心从 `effective_bbox` 中心改为优先使用 `marker_bbox` 中心，缺失时才回退。
- 悬停态只更新左侧预览；点击态设置 `lockedAuditId` 并进入部件审核视图。悬停离开后仍恢复锁定项。
- 增加 `AuditComponentView`，读取锁定记录的 `module_index`，复用 `progressPage.stage1_modules[module_index - 1]` 的原始部件图和尺寸。
- 计算唯一选中框时把全页 `effective_bbox` 减去模块原点，转换为部件局部坐标。部件视图的 overlay 列表只传当前锁定记录，避免把同部件的其他 FAI 框绘出。
- 增加 `AuditFaiSelector`，从当前页记录生成 FAI 小圆圈按钮；点击后更新锁定记录、部件图、框和左侧面板。若记录所属模块不同，自动加载新模块图。

### 2. 复用绘图组件支持新建矩形

- 扩展 `InteractiveDrawing` 的 props，增加 `drawMode` 和 `onDrawComplete(box)`。已有框的 move/resize 行为保留；画框模式下在空白图面 pointer down 时记录起点，pointer move 更新临时矩形，pointer up 后 clamp 到图像边界并回调最终框。
- 页面图的框直接是全页像素坐标；部件图的回调通过模块原点转换成全页坐标。新建、保存和模型返回结果均使用全页像素坐标，避免持久化两套坐标格式。
- `AuditPanel` 和 `AuditComponentView` 下方分别提供画框按钮。画框完成后前端立即建立 provisional audit record，显示手绘选区的小圆圈、顶部字段状态、截图和 3× 局部放大预览。

### 3. 手绘框交给 Stage 2 判断 FAI

- 新增后端请求模型 `ManualAuditDetectRequest`，载荷包含 `page_index`、全页 bbox、来源视图/模块信息。
- 新增 `POST /api/runs/{run_id}/pages/{page_index}/audit/detect`，校验任务、页面、框大小与坐标；从源页面按选框取上下文图像，并明确标注用户选区是目标种子。
- 在 `qwen_module_fai_pipeline.py` 抽出可复用的 Stage 2 focused-detection helper，调用现有 `call_vision_once`、`fai.parse_response` 和 `fai.validate_clusters`。用户选区只限制本次识别目标，不改变正常整模块扫描的 Stage 2 行为。
- 将有效 cluster 的整体 bbox 与 marker bbox 从模型输入局部坐标映射回全页坐标；用模型返回的 FAI 编号、SPC 和描述创建正式审核记录，并返回记录及截图 URL。随后复用截图 extraction 队列填写公差、Points 等字段。若模型结果缺失/无效，保留 provisional 框并返回可人工确认的状态。
- 复用 `_queue_extraction_safely` 处理新截图中的字段提取，避免再造另一条字段识别队列。新建记录需有稳定的 `candidate_key`，保证重试不会重复创建记录。

### 4. 字段处理状态和人工编辑保护

- 前端按字段状态给正在自动填写的单元格添加蓝色光效；识别状态在提交手绘框后立即开始，字段提取状态沿用 `extraction_status`。
- 扩展 records 表的 SQLite 迁移，增加已由用户明确编辑的字段集合。`update_record_fields` 每次写字段时同步登记来源。
- 修改 `ScanStore.apply_extraction`：模型结果只允许写入没有被用户锁定的字段；其他字段照常合并。即使用户明确清空字段，后续识别也不覆盖它。
- API 返回每字段的模型/用户/空值状态，前端按该状态决定蓝光、显示值及完成态，不能只依赖整条记录的单一 extraction 状态。

## 计划新增或调整的函数

| 文件 | 函数/组件 | 职责 |
| --- | --- | --- |
| `web_frontend/app/scan/page.tsx` | `InteractiveDrawing` 新增 draw props | 绘制临时框并回调全图坐标 |
| `web_frontend/app/scan/page.tsx` | `AuditComponentView` | 展示锁定记录所属部件和唯一选中框 |
| `web_frontend/app/scan/page.tsx` | `AuditFaiSelector` | 切换当前页锁定 FAI |
| `web_frontend/app/scan/page.tsx` | `submitManualAuditBox` | 建立 provisional UI、提交后端并替换正式结果 |
| `web_backend/app.py` | `detect_manual_audit_record` | 校验请求、调用 focused Stage 2 并返回新记录 |
| `qwen_module_fai_pipeline.py` | `detect_fai_in_user_region` | 复用 Stage 2 模型调用/解析/校验，返回局部坐标 cluster |
| `web_backend/store.py` | `create_manual_record` | 幂等写入手动画框识别出的新记录 |
| `web_backend/store.py` | `update_record_fields` / `apply_extraction` | 记录用户字段来源并阻止模型覆盖 |

## 验收检查

- 点击锁定后右侧为当前记录的 Stage 1 部件图，只有该记录的框可见；切换下方 FAI 按钮后所有视图同步更新。
- 两处画框工具都能创建矩形；部件图选框换算到整页后位置正确，重载后记录框仍对齐。
- 完成手绘后 provisional 框和左右截图立即出现；Stage 2 返回的 FAI 编号、marker bbox 和字段更新同一审核项，不产生重复项。
- 模型定位失败时保留手绘框并进入人工确认状态；请求失败可重试。
- 字段模型处理中有蓝色光效；模型返回前后用户改过的字段均保持用户值，其他字段仍能由模型补全。
- 普通扫描、已有记录的 crop PUT、Stage 3 recovery 和非审核模式视图不受手动识别链路影响。

# 审核模式增量：即时待识别圈与部件内 FAI 列表

本节仅补充两个审核交互细节，沿用上文的 provisional record、圆圈 overlay、模块坐标和 FAI 选择器设计。

## 高层实现

- 在 `submitManualAuditBox()` 创建临时记录并提交网络请求前，继续同步设置 `manualPendingRecord`、`lockedAuditId` 和 `auditDraft`；将该 provisional record 合并进当前页 `auditDisplayRecords`，让 overlay 在本地状态更新后立即渲染，无需等待 Stage 2 响应。
- provisional marker 的中心使用临时 `effective_bbox` 中心，`fai` 未识别时标签显示“—”。等待期间保持黑色未选中样式；服务端返回后，以正式 record 更新当前记录和圆圈，不保留重复临时圈。失败时保留临时圈与选框，支持原有重试操作。
- 页面全图的 audit overlay 可以显示当前页所有正式圆圈及 provisional 圆圈；部件图 overlay 仅加入当前 `module_index` 匹配的 provisional 圈，继续保持部件图只显示当前审核框的约束。
- 将选择器的数据源限制为当前页且 `module_index` 等于锁定记录/当前部件的 records，并包含该模块内的 provisional record。锁定项切换或模块切换时重新计算列表；不同模块的 FAI 不出现在当前部件的列表中。

## 涉及函数与验收

- 调整 `auditDisplayRecords`、`auditOverlays` 和部件临时 overlay 生成逻辑；保持 `submitManualAuditBox()` 的立即本地更新和成功替换顺序。
- 调整 `auditSelectorRecords`：基于锁定记录的 `module_index` 过滤，而不是直接使用当前页全部记录。
- 更新 `AuditFaiSelector` 的未知编号占位显示为“—”。无需增加后端接口、数据库字段、模型调用或第三方依赖。
- 验证手动画框后响应未返回时页面/部件可见黑色“—”圆圈；Stage 2 返回后更新为编号且不重复；失败重试时临时圈保留。
- 验证部件选择器只显示当前模块 FAI，跨模块切换后成员变化；全页图仍显示当前页全部正式 FAI 标记。

# 审核部件图选框同步修复

## 实现

- 在部件图的 `InteractiveDrawing` 调用上启用已有 `syncSelection` prop。切换 FAI 时，父组件传入的新 `selection` 被同步到部件图内部的 `draft`，橙色编辑框随锁定记录更新。
- 保留稳定的 `key={page + module}`，不把选中记录 ID 加入 key，避免切换 FAI 时卸载图片组件。
- 复用 `InteractiveDrawing` 已有同步 effect：若当前正拖动/缩放审核框，则暂不覆盖 `draft`；完成手动画框使用独立的 `drawStartRef` 和 `drawBox`，选框同步不触碰这份手绘草稿。

## 验收

- 在同一部件图下连续点击不同 FAI 圆圈，选中态、左侧字段和部件图上的编辑框都切换到对应记录。
- 切换 FAI 不触发部件图重新加载；手动画框过程中其它待识别请求返回，不清除正在绘制的临时框。
- 当前审核框拖动时，外部 props 更新不会打断本次拖动；拖动结束后仍可切换到其他 FAI。


# 检验截图 Qwen VL 字段提取实施计划

## 实施步骤

1. 扩展 SQLite records schema：保存当前截图哈希/版本、识别状态、结构化结果、错误和模型标识；为已有数据库提供安全迁移。
2. 增加统一异步识别服务：读取有效截图，使用 OpenAI-compatible Chat Completions 发送图文请求，默认模型为 `Qwen3.6-35B-A3B-MLX-8bit`。
3. 编写严格中文提示词和 JSON 校验：区分找到、未出现、不可读、有歧义；字段按可见原文提取，不允许推测。
4. 接入 `refined_crop_ready` 记录创建路径与人工保存裁剪路径。截图内容哈希未变化时跳过；新版本触发推理。
5. 使用线程池限制并发；推理完成后在数据库事务中验证截图版本，只对空值字段写入，保留人工录入内容。
6. 在 records API 返回识别状态和错误摘要，让前端可展示异步处理进度及人工复核提示。
7. 更新技术栈与运行配置文档，记录模型名称、endpoint、模型服务前置条件和字段映射规则。

## 字段映射

- `fai`、`spc`、`description`、`nominal`、`usl`、`lsl`、`hundred_percent`、`dc`、`points` 可由单条截图识别。
- `No.`、Project、Revision、Author、Date 不由单条截图识别；Page、Module 优先取已有后端上下文。
- `SPC截图`来自当前有效截图文件，而非视觉模型输出。

## 可靠性策略

- 识别任务绑定 `record_id + crop_sha256`；写回前再次检查当前哈希，忽略过期结果。
- 同一有效截图仅推理一次；人工裁剪内容没有实际变化时不重复调用。
- 返回值必须通过 JSON 解析与白名单校验；字段键缺失、null 或 unreadable 只影响该字段，按 not_found/unreadable 保存，其他有效字段仍可回写。
- 自动填充只更新数据库中为空的字段；保留已有值及人工编辑。
- 网络、服务或解析错误保存为失败状态，不影响扫描任务和截图操作。

## 验证

- 运行 Python 编译检查和现有后端测试/手动 API 验证；重点验证 schema 迁移、JSON 校验、幂等哈希和过期结果防护。
- 若本机 Qwen 服务未运行，应明确报告真实模型调用未完成；不以模拟输出冒充模型验证。

## 第 1 页 module 元数据增强

1. 在 `qwen_module_fai_pipeline.py` 的 Stage 2 调用处检查 `page_index == 1`，为每个 module 的 Qwen 27B 调用追加纯文字 Project/Revision/Author/Date 提示词；不附加整页或标题栏图片。
2. 扩展同一 JSON 响应根对象，返回 `page_metadata` 四项候选及 found/not_found/unreadable/ambiguous 状态和证据；Project 从 Metric / Title 表格底行读取，Revision/Author/Date 必须取自最新修订历史的同一行；不改变 `fai_clusters` schema。
3. 将 module 候选随 `stage2_module_complete` 事件保存到已有 `page_progress.stage2_modules` JSON。
4. 等第一页全部 module 完成后汇总：Project 独立比对；Revision/Author/Date 作为同一修订记录的整体候选比对。仅采纳带证据且一致的候选；冲突时不写；一致值填充 run 顶部空字段并同步 records。
5. 对用户手动设置的 metadata 字段持久化锁标记，自动提取不得覆盖，包括用户主动清空的字段。
6. 非第一页保持原 prompt 与输出行为。

## 精修进度框与表格行状态

1. Crop 2 进入精修队列时发布带候选 ID、页码和当前原图坐标框的开始事件；每轮方向决策后发布实际 `crop_after`，完成或失败时发布结束事件。
2. 后端按 run、页码、候选 ID 保存活动精修框，并随进度 API 返回；多个候选并行时互不覆盖。
3. 前端在原图坐标层绘制不可交互的蓝紫色流动框；仅活动候选显示，逐轮移动，结束即移除。
4. 表格记录在截图提取模型状态为 queued/processing 时给整行加流动边框，completed/needs_review/failed 时移除；运行主流程结束而提取仍在进行时继续轮询。
5. 新增记录时 Description 留空，精修事件不更新 Description；截图提取只写空字段并保留人工编辑。
6. 移除 SPC 缩略图下的 AI 状态与人工修改标签，不影响缩略图点击及编辑。

## 截图识别强制 JSON mode

1. 截图字段识别的 Chat Completions 请求携带 `response_format: {"type":"json_object"}`，启用本地 oMLX 支持的 JSON/Guided Grammar 输出约束。
2. 保留现有字段解析和校验，验证最终仍是 `fields` JSON 对象；识别结果标记新的 JSON mode 版本，方便和之前的纯提示词结果区分。

## Qwen 35B 请求诊断脚本

1. 在 `tests/diagnose_qwen35b_extraction.py` 新增独立 CLI，默认只读数据库定位最近一次 35B 失败截图，也支持传入其他图像、endpoint、model、API key 和输出目录。
2. 提供生产等价请求、无 JSON mode 对照、JSON mode 且关闭 thinking 对照，用于区分模型视觉识别、JSON 参数、thinking 和服务端处理问题。
3. 保存请求脱敏摘要、HTTP/网络异常、完整响应、assistant 原文、finish_reason、token usage、JSON/业务 schema 解析诊断和总耗时；不得把 image base64 写入日志。
4. 脚本只请求模型并写本地诊断文件，不触发扫描任务、不操作生产记录；报告每项结果并返回有意义的退出码。

# 扫描任务中途取消

## 流程与实现

1. 扫描页在主流程活动或尚有字段抽取时显示取消按钮，通过 `POST /api/runs/{run_id}/cancel` 发送请求并轮询状态；状态为 `cancelling` 时禁用按钮，终态为 `cancelled`。
2. `ScanStore.request_cancellation` 在 SQLite 写事务内检查任务及字段抽取状态，原子地设置取消状态、标记 queued/processing 的抽取为 cancelled 并清理活动精修框。终态且无抽取时维持原状态。主流程结束后仍有抽取时，取消剩余抽取并直接进入 cancelled。
3. 编排线程在渲染、页面循环和事件消费中检查状态。PDF 渲染与视觉流水线均使用独立进程组；取消时先发送 SIGTERM，等待后必要时发送 SIGKILL 并回收进程。最终将 cancelling 变为 cancelled，保留已有结果和文件。
4. 抽取队列以 run_id 登记 Future，取消未开始的任务；数据库操作在事务中检查任务和截图版本，拒绝迟到的结果。已发出的 HTTP 请求可能在模型服务端继续运行。取消后的任务不再自动抽取后续人工重截。
5. 普通状态更新不得覆盖 cancelling/cancelled；后台重启时未完成的 cancelling 任务标为 interrupted；删除与取消同时发生时，清理延后到编排线程退出。

## 验证

使用 `python3 -m unittest discover -s tests -p 'test_cancel.py' -v` 验证渲染/流水线进程取消、字段抽取排队及迟到结果、重复请求和完成竞争；用 TypeScript 检查前端。真实外部模型服务的服务端中断不在本项目控制范围内。
