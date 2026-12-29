2026-12-28（5 项）
检验表常驻滚动条与全站繁体中文界面
左侧检验表取消“悬停中缝才显示滚动条”限制并加宽原生滚动条，分隔线拖拽区不再向左覆盖左表滑块。
首页 /、工作台 /scan、对比占位页 /compare（含 lang="zh-Hant" 及操作报错）统一切换为繁体中文，保留工程数据/文件名/导出原文；新增 ui-errors.ts 集中映射错误提示。
全工作台可编辑字段空值统一留白
顶部「圖紙資料」（PROJECT / REVISION / AUTHOR / DATE）、「檢驗資訊」表格及「審核模式」字段区空值去掉 — 占位符直接留白，保留悬停橙框、「點選以編輯」提示、最小点击热区，以及无变更失焦不发 PATCH 的防误锁保护。
移除首页背景 C L A W 字母底纹
移除 page.tsx 与 globals.css 中 Hero 浅色背景及黑色拖拽块内部的 .letter-field 字母矩阵，保留标题反色交互与入口卡片。
全图有效检验点进度统计与分段剩余时间估算
PyMuPDF 标记就绪后，orchestrator.py 一次性预统计全图有效自动检验点（仅读图片尺寸不解码像素）；store.py 新增 inspection_points / inspection_timing 表及单事务快照 get_run_snapshot。
首行字段落库即初估剩余时间，之后每新增 10 个完成点（第 1, 11, 21… 个）按实际耗时校准均速；失败单列并扣减剩余量，人工操作不重复计数，续跑保留已完成数并重置采样；/scan 顶栏文件名右侧展示繁体进度与估时。
检验表 No. 列右键菜单与一键删除行
数据行 No. 单元格右键同步高亮选中整行、联动右侧图纸并弹出数组式可扩展右键菜单执行「一鍵刪除該行」。
后端新增 DELETE /api/runs/{run_id}/records/{record_id}、deleted_candidates 墓碑表（防止续跑复活与迟到事件写回）及 cancel_record_extraction(record_id)，同步更新进度总数及 Excel/ZIP 导出重排。
2026-12-29（12 项）
手动框选三版历史版本切换（「上一框選 / 下一框選」）
扩展 crop_revisions / records 历史槽位字段并兼容旧库自动回填，支持每条 FAI 保留最近 3 版滚动历史、中间版本重调分支截断及双端/夹紧后无变更去重。
新增 POST /api/runs/{run_id}/records/{record_id}/crop/history，切回不重调大模型、不覆盖人工编辑字段，若旧版本仍在排队/在途则立即取消并拦截写回；审核模式与常规模式右侧底部控制条同步接入，联动黄框、预览、缩略图及 Excel/ZIP 导出。
手动新增与文字层唯一标记解耦 + 扫描结束后补录与原行重试
POST .../audit/detect 不再要求选区必须命中唯一文字层 FAI（仅唯一命中时沿用编号并画红框，无/多标记直接存原选区），先保存截图与正式行再提交优先抽取；扫描已完成或部分失败的任务可直接补录。
新增 POST /api/runs/{run_id}/records/{record_id}/extraction/retry 支持对 failed / needs_review 人工项原行重新识别；前端新增 manual-audit.ts 隔离请求标识与合并策略。
扫描工作台工程蓝图分色动效升级
统一采用工程钴蓝（#1d64b8）区分 AI 作业态与人工选中/拖拽态（橙/黄）：左侧表格通过 container-type: inline-size + 100cqi 实现跨 13 列连续上下光轨（根除列断节）及待填空白抽取字段骨架微光；右侧 Stage 3 扩框改为工程蓝测绘框、四角定位点、横向扫光、几何缓动过渡及 FAI xx · Rx 徽标；审核模式等待态同步降噪统一。
截图字段识别新增 SPC 纯字母编码规则
extraction.py 升级红框与无红框两套提示词为 inspection-crop-v8-spc-letters 与 inspection-manual-unmarked-v2-spc-letters，明确 SPC 为 1～3 位纯大写英文字母（A–Z / AA–ZZ / AAA–ZZZ，不含数字并防范 1/0/5/2/8 形近误判）。
_parse_response() 增加正则兜底校验与大写归一化，含数字、超长或误读 SPC/FAI 标签一律拦截不入库并标记 needs_review。
截图与图纸统一点击逐级循环放大 + 审核模式精简
彻底回收旧 .frame-magnifier 按钮、focusWindow 3× 局部放大视图以及审核模式左侧「3× 局部放大」卡片（改为全宽「FAI 截圖」，且拖拽右侧黄框实时刷新左侧画布）。
常规模式截图浮窗、审核模式「FAI 截圖」与右侧整页图纸共用 `zoom-utils.ts` 的点击循环缩放逻辑。底部和右侧滚动条常驻，右侧控制栏固定在视口下方，不随图纸横向滚动。
50/50 默认分栏、无外圈纯放大镜光标与审核模式定点锁定不缩放
常规模式与审核模式默认左右分栏由 60/40 调整为严格 50/50（保留分隔条 30%–75% 拖拽）。
自定义放大镜 SVG 光标移除外围圆圈，改为无外圈纯放大镜样式（+ / −）。
审核模式下点击右侧 FAI 圆点改为原地锁定（显示黄框与左侧详情，不切入部件图、不改变当前缩放倍率与滚动视野），并隔离悬停预览与锁定黄框防止误跳动/误保存。

**2026-12-29 · 提交 `0ad94dd` 的 6 项改动**

| 改动模块 | 主要内容 |
| :--- | :--- |
| 扫描工作台与识别流水线 | Stage 1 仅在首页执行，预先登记全部页面尺寸。前端移除部件视图及相关入口，统一在整页图纸上操作。右侧工具栏显示本页有效自动检验点总数（`FAI`）、已填表数（`REFINED`）和完成百分比，修复续跑时已填表数超过总数的问题。 |
| 图纸资料自动抽取 | 将首页修订记录表与标题栏切片合并为一次多图请求，开启 Thinking，自动识别 `PROJECT`、`REVISION`、`AUTHOR`、`DATE`。仅回填空白且未被人工锁定的字段，保留人工编辑结果。 |
| AI 抽取动效 | 模型请求发出时，顶部「圖紙資料」栏显示工程蓝扫光和呼吸底色，待填空白字段显示骨架微光。写入完成、请求失败或任务取消时结束动效，期间仍可编辑。 |
| 首页漏切补识别 | 使用 PyMuPDF 的文字坐标和表格边界分别定位修订表与标题栏，从首页高清图裁切。未定位到的区域单独回退至 Stage 1 切片。支持历史任务续跑补切，以及识别同一修订记录内分行显示的署名和日期。 |
| 缩放交互优化 | 点击截图或图纸时以鼠标点击位置为锚点。新增「縮小」「放大」「1:1」三键，与主图倍率联动，滚动后以视口中心为锚点缩放，减少画面跳动。 |
| 高倍缩放扩展 | 缩放由 4 档扩展至 7 档，最高倍率从 3.5× 提升至 8.75×，覆盖常规模式、审核模式及截图预览。满档后再次点击图像回到 1×。 |

# Vision_Ironman_Max (Claw View) 当前项目全貌

> **最后更新**：2026-12-29（已完成全站高科技极简双主题 UI 改版与 `/scan` 零遮挡停靠工具栏/高清晰 13 列工程表格升级，并保留单参数多 PDF 并发调度、低优先级预扫描复用、K 槽位排队估时与首页槽位解耦能力）
> **维护约定**：本文档是当前项目的最新状态快照，供新会话 Agent 快速掌握全貌。每次批准的改进完成后，仅增量更新受影响的章节，不保留冗长历史流水账（历史需求与详细方案见 `prd.md` 与 `implement_plan.md`）。

---

## 1. 项目定位与当前阶段

**Claw View（仓库名 `Vision_Ironman_Max`）** 是一套面向机械工程图纸 PDF 的智能检验识别与人工复核工作台。核心目标是把多页工程图纸 PDF 自动拆解为带红框标记的 FAI/SPC 检验截图，调用外部 OpenAI-compatible 视觉大模型抽取检验字段，支持人工框选校正、新增与字段编辑，最终导出包含截图的检验 Excel 表。

- **已完成并可用**：PDF 上传与同文件 SHA-256 历史恢复、单参数 `CLAW_VIEW_MAX_CONCURRENT_RUNS` 控制的多槽位异步并发调度（默认 `1`，验证支持 `1～4` 份 PDF 与最高 `3K` 客户端模型请求）、低优先级预扫描与缓存复用、K 槽位最小堆排队等待时间估算、PyMuPDF 文字层 FAI/SPC 定位与全图有效检验点预统计、Stage 1（首页 K 池 + PyMuPDF 子进程隔离）/ Stage 3 并行流水线、人工优先 + 跨 PDF 轮转的 K 线程字段抽取队列、分段剩余时间估算、取消与手动续跑、前端 `/scan` 工作台、Excel 导出与全量截图包（ZIP）导出（统一按 SPC 编号命名截图）、Docker Compose 部署及可选 Prometheus + Grafana 监控栈。
- **规划中 / 未实现**：前端 `/compare`（不同版本图纸对比）目前仅为占位页面。

---

## 2. 目录与核心文件地图

| 路径 | 职责与当前状态 |
| :--- | :--- |
| `web_backend/app.py` | FastAPI 入口：REST API、HTTP 指标与日志中间件、`/metrics`、Excel 与全量图片包（ZIP）导出（统一 SPC 截图命名）、手动裁切/三版框选历史切换与手工审计接口 |
| `web_backend/task_queue.py` | 单进程多槽位 PDF 调度器与单槽低优先级预扫描协调器（`web_data/scheduler.lock` 文件锁保护，由 `CLAW_VIEW_MAX_CONCURRENT_RUNS` 控制容量 K，实现单任务隔离、统一收尾与优雅停机） |
| `web_backend/orchestrator.py` | PDF 编排：Poppler 渲染（含轻量并发信号量背压与 5 字节头校验）、预扫描/正式扫描单飞共享 PyMuPDF 标记抽取、全图自动有效检验点预统计（`inspection_candidates`）、K 池首页 Stage 1 与显式 `--recovery-workers 1` 逐页 Stage 3 流水线及事件消费 |
| `web_backend/extraction.py` | K 线程公平优先字段抽取器（人工 FIFO 优先、自动 `K=1` FIFO / `K>1` 按 PDF 轮转，按 `(run_id, record_id, crop_version)` 版本安全取消，红框提示词 `inspection-crop-v8-spc-letters`、无红框人工选区提示词 `inspection-manual-unmarked-v2-spc-letters`，含 SPC 纯字母校验）及首页修订表/标题栏 `thinking` 图纸资料抽取（`page1-metadata-v2-revision-rows`） |
| `web_backend/page1_layout.py` | 在可取消独立子进程中执行 PyMuPDF 首页修订表/标题栏定位与高清 PNG 裁切，避免多线程调用 `fitz` |
| `web_backend/queue_estimator.py` | K 槽位最小堆排队等待时间估算器（结合实时校准进度与 `completed`/`partial_failed` 历史负载样本，仅按剩余预处理与检验点计算槽位占时，不含异步首页标题拖尾，含 0 点图纸与取消中槽位兜底） |
| `web_backend/store.py` | SQLite（WAL 模式，`web_data/claw_view.sqlite3`）持久化：`runs`（含预扫描与 `attempt_id` 轮次防旧写）、`run_attempts`（每轮耗时与并发负载样本）、`records`、`crop_revisions`、`page_progress`、`inspection_points`、`inspection_timing`、`deleted_candidates` 及单事务快照 `get_run_snapshot`（含 `page_summaries` 与 `queue_wait`） |
| `web_backend/model_settings.py` | 统一不可变并发配置 `ConcurrencySettings`（读取并校验 `CLAW_VIEW_MAX_CONCURRENT_RUNS`，默认 `1`）及模型请求代理配置（`CLAW_VIEW_PROXY_ENABLED` / `CLAW_VIEW_PROXY_URL`） |
| `web_backend/logging_config.py` / `metrics.py` | 结构化单行 JSON 日志与 Prometheus 指标定义（含 `claw_run_capacity`、`claw_run_available_slots`、`claw_model_capacity`、`claw_prescan_active`） |
| `spire_fai_markers.py` | **PyMuPDF (`fitz`)** PDF 文字层 FAI/SPC 标记抽取（唯一临时文件原子落盘）、预扫描预计有效 FAI 统计与确定性 Stage 2 初始框生成（`schema_version=2`，保留历史文件名） |
| `qwen_module_fai_pipeline.py` | 单页视觉流水线 CLI：加载 Stage 1 模块检测、基于标记生成 Stage 2 种子框、执行 Stage 3 视觉完整性扩框恢复并通过 JSONL 输出事件（含 `--seeds-only` 原图复用与零拷贝 RGB 内存优化） |
| `stage1_module_detector.py` | Stage 1 视觉大模型整页内容模块划分（由 `qwen_module_fai_pipeline.py` 动态加载，也可独立盲测） |
| `qwen_fai_cluster_detector.py` | 原生单次 VLM 集群检测脚本，当前仍被 `qwen_module_fai_pipeline.py` 复用其部分工具函数 |
| `web_frontend/app/` | React 19 + Next.js 16 + TypeScript 前端：`/`（高科技极简门户页）、`/scan`（零遮挡高清晰扫描与复核工作台，含繁体排队等待时间与「正在完成圖紙資料」状态）、`/compare`（双版本差异线框占位页），新增 `theme.tsx` 统一提供「淺色極簡 / 深邃黑藍」双主题切换、`BrandMark` 与实时 `/api/health` 引擎就绪状态 |
| `web_frontend/app/scan/queue-wait.ts` | 排队位置、等待时长与收尾状态文案纯函数（适配 K=1 / K>1 及 `unknown`/`initial`/`live`/空闲槽位状态） |
| `web_frontend/app/scan/ui-errors.ts` | 将已知接口错误转换为繁体提示，未知错误按操作显示提示，保留 HTTP 状态码和成功响应数据 |
| `web_frontend/app/scan/zoom-utils.ts` | 截图与图纸缩放纯函数：7 档倍率（`1×/1.75×/2.5×/3.5×/5.25×/7×/8.75×`）、图内点击循环与工具栏步进（`stepZoomIn`/`stepZoomOut`）、点击点中心锚点（`computePointAnchorScroll`，用于图内点击放大）与视口中心锚点（`computeViewportCenterAnchorScroll`，用于工具栏三键）滚动换算及 `1×` 基准适配尺寸 |
| `nginx/default.conf` | Nginx 反向代理：`/api` 转发后端 `:8010`，其余转发前端 `:3030`（不暴露 `/metrics`，上传上限 1 GB） |
| `Dockerfile` / `docker-compose.yml` / `docker-compose.dev.yml` | 多阶段构建（Python 3.11 后端 + Node 22 vinext 前端）、生产/监控编排与本地热重载开发编排 |
| `run_claw_view.py` | 非 Docker 本地一键启动脚本（同时拉起 Uvicorn `:8010` 与 `npm run dev:local` `:3030`） |
| `monitoring/` | Prometheus 抓取与告警规则（队列积压阈值随 `claw_run_capacity` 联动）、Grafana 数据源与仪表板预置配置 |
| `tests/` | 16 个自动化测试文件 + `verify_pdf_markers.py` 标记核查脚本 |
| `architecture.c4` & `Architecture/` | LikeC4 DSL 系统 L1–L4 架构模型及导出的静态架构图 |
| `fai_xray.py` / `web/` | **非主链路残留**：`fai_xray.py`（旧 CPU OCR+OpenCV 方案）当前未被主流水线引用；`web/` 仅含旧 `.next` 开发缓存 |

---

## 3. 端到端核心流水线与并发模型

1. **上传与去重恢复**：`POST /api/runs` 计算 PDF SHA-256，在锁保护下匹配历史最近相同文件（历史缺失哈希时现场补算）；命中直接恢复旧任务，否则新建任务进入 SQLite 队列。
2. **单参数 K 槽位并发调度与预扫描**：`TaskQueue` 由根目录 `.env` 唯一并发参数 `CLAW_VIEW_MAX_CONCURRENT_RUNS`（默认 `1`，已验证 `1～4`）驱动，内部维护协调线程、K 容量 PDF 执行池与 1 槽低优先级预扫描线程；原子领取（`BEGIN IMMEDIATE`）并登记 `attempt_id` 与 `run_attempts`，任意任务结束立即补槽，单任务异常隔离。排队中的 PDF 由低优先级线程提取 PyMuPDF 文字层并缓存 `spire_markers.json` 与预计点数，正式启动时直接复用已完成或进行中的同 PDF 提取任务。全部页面 Stage 3 与自动检验点字段抽取完成后立即写入终态并释放 PDF 槽位（让下一份排队 PDF 立即获得执行机会）；若首页标题/资料仍在后台运行，则在容量为 `K` 的首页池异步完成并自动回填（不突破 `3K` 模型上限），前端顶栏保持显示「正在完成圖紙資料」直至回填完毕。
3. **PDF 预处理（每份 PDF 一次）**：
   - 仅读 5 字节头校验 PDF；Poppler `pdftoppm -png -cropbox` 逐页渲染页面 PNG（受最多 2 路渲染信号量背压，防止 4 并发同时渲染超大页面引发内存尖峰）；
   - 单飞复用或子进程运行 `spire_fai_markers.py` 调用 **PyMuPDF** 读取文字层（自动处理页面旋转与 CropBox 映射，唯一临时文件原子落盘），输出带 `schema_version=2` 的全文件 FAI/SPC 坐标 JSON；
   - 标记就绪后、逐页识别开始前，编排层复用 `spire_fai_markers.py` 的有效候选与去重规则一次性预统计全图有效自动检验点清单（仅读取页面尺寸，不解码像素、不额外调模型），写入 `inspection_points` 与 `inspection_timing`（续跑时保留已完成点并重置本轮计时），同时记录本轮 `preprocess_seconds` 至 `run_attempts`。
4. **单页并行识别（Stage 1 ∥ Stage 3，客户端总并发上限 3K）**：
   - **Stage 2（零模型请求）**：按 PyMuPDF 提取的 FAI 位置去重生成初始框，边长 `max(10 × D, 页面短边 × 12%)`（`D` 为标记包围框较长边），受页面边界裁剪并允许跨模块；无文字层或抽取失败明确报错。
   - **Stage 3（视觉完整性恢复，每份 PDF 显式 `--recovery-workers 1`）**：直接使用整页 FAI 种子框并发启动（复用已解码原图并零拷贝保存 RGB，显著降低 4 并发内存峰值），关闭 thinking，默认温度 `0.1`、输出上限 `2048`；观察图四边各扩 50%（最长边限 2400px），按模型指令单轮扩边 25%，最多 6 轮。**本页全部 Stage 3 结束即推进下一页**，不等待 Stage 1 或字段抽取。
   - **Stage 1（K 容量异步首页池，仅限第 1 页）**：仅在 `page_index == 1` 时与 Stage 3 并发执行一次，不同 PDF 最多 K 路并行；同一线程串行通过独立可取消子进程（`page1_layout.py`）定位修订表和标题栏高清切片，未命中时按对应 Stage 1 描述回退并独立开启 `enable_thinking: True` 发起单次多图抽取，原子回填未人工锁定的 `PROJECT / REVISION / AUTHOR / DATE` 并记录 `metadata_seconds`（不阻塞第 2 页及后续页扫描；全部页面宽高在渲染后预登记至 `page_progress`）。
5. **实时公平优先队列字段抽取与进度/排队估时**：每张最终截图通过 JSONL 事件入库后立即提交 K 线程优先队列（`extraction.py`）。人工调框重截、手工新增与原行重试优先于自动截图（不打断在途请求、不突破 K 线程上限）；自动抽取在 `K=1` 时保持 FIFO，在 `K>1` 时按 PDF 轮转公平取件，单份 PDF 独跑时可复用全部空闲线程；按 `(run_id, record_id, crop_version)` 精确取消旧版本并结合 `crop_sha256`、`user_edited_fields` 防止迟到覆盖。抽取字段包含 `fai`、`spc`、`description`、`nominal`、`usl`、`lsl`、`hundred_percent`、`dc`、`points`（含 SPC 纯字母校验、有符号偏差与几何公差归入 `usl` 规则）。计划内自动检验点的字段结果首次有效写入时在同一事务内计为完成并同步写入 `run_attempts` 样本（1/11/21… 个完成点校准均速）；`queue_estimator.py` 在单事务快照内结合实时进度与 `completed`/`partial_failed` 历史负载样本以 K 槽位最小堆计算排队等待时间。
6. **人工复核、续跑、取消与导出**：
   - 在整页图纸上手动框选新增（`POST .../audit/detect`）先保存截图和正式行，再优先抽取字段，适用于扫描已完成或部分失败的任务。仅在匹配到唯一有效 FAI 时预填编号并加红框，其他选区直接识别原图。审核区显示识别状态，失败或待审核的人工项可在原行点击「重新辨識」，也可直接手填。
   - 支持人工拖拽调框重截（`PUT .../crop`，含双端无变更去重与最多 3 版滚动历史/分支截断）、一键在最近 3 版框选间切换对比（`POST .../crop/history`，切回不重调模型、不覆盖人工编辑字段，若存在排队/在途旧抽取则立即取消并拦截写回）、行内编辑字段与文档头元数据（`Project / Revision / Author / Date` 支持自动抽取与人工编辑，人工修改优先），以及在检验表 `No.` 列右键同步选中整行并一键删除记录（`DELETE .../records/{record_id}`，同步取消排队抽取、扣减全图检验点总数并写入 `deleted_candidates` 防止续跑复活）；
   - 支持随时取消（终止进程组、清空排队、阻止迟到结果写回，保留已生成数据）与手动续跑（复用已完成页、标记与已保存记录，仅重试未完成项）；
   - 通过 `GET /api/runs/{run_id}/export.xlsx` 导出带有效截图的 Excel，并通过 `GET /api/runs/{run_id}/export-images.zip` 一键打包下载全量有效截图 ZIP；两端共用统一命名规划（按 `SPC` 命名为 `{SPC}.png`，空 SPC 降级 `FAI_{fai}.png` / `ROW_{no:03d}.png`，大小写不敏感重名依次追加 `_2`、`_3`，Excel 同步写入对象名 `cNvPr.name` 与 `xl/media/` 路径）。

---

## 4. 对外接口与运行入口速览

- **前端路由**：`/`（产品首页）、`/scan`（扫描与复核工作台）、`/compare`（占位页）。
- **前端显示**：三页界面中文统一为繁体（`zh-Hant`），保留图纸、识别值、人工输入和导出文件原文，且 `next.config.ts` 已配置 `devIndicators: false` 隐藏本地开发模式左下角 `N` 角标；全站升级为高科技极简双主题视觉体系（默认「淺色極簡」冷白瑞士画布，支持全站一键切换「深邃黑藍」深石墨蓝灰提亮底色 `#0d1117 / #111722 / #161d2a / #1b2332` + 全站 VS Code High Contrast 冰蓝 `#6fc3df` 边框体系，`localStorage['claw-view.theme.v1']` 持久化并由 `layout.tsx` 首屏防闪烁初始化）。首页 `/` 与 `/compare` 统一采用 `min(1580px, 90vw)` 宽屏舒展容器与一致的顶栏（左品牌标、居中胶囊导航 `總覽 / 智慧掃描 / 版本比較`、右侧探测 `GET /api/health` 的「視覺辨識引擎就緒」状态与双主题切换，切换页面顶栏零跳动）；首页主视觉采用极淡冷灰/冰蓝科技材质板（`clamp(410px, 50vh, 560px)`）展示「從圖紙到數據，從檢驗到交付。」与右侧不重叠 CAD 几何线框，右栏展示高阶产品简介与三步「檢驗流程」，下方双栏大缩略图入口进入 `/scan` 与 `/compare`；`/compare` 采用同尺度左右双栏展示三项能力预览与双版本差异线框板。`/scan` 最上方配备 `34px` 顶部导航条（左：下划线页签 `門戶頁 / 工作台 · 常規模式 / 工作台 · 審核模式 / 版本比較`，右：「淺色極簡 / 深邃黑藍」分段切换），其下为 `44px` 工作台顶栏（左：`Claw View / 目前 PDF 檔名` 面包屑，中：运行态「正在完成圖紙資料」/排队位置与等待时间/全图「檢驗點」进度与估时，右：带统一边框的「審核模式」/续跑/取消/选择 PDF 及圆形日/月主题切换键，不设 AI 扫光关闭开关）；默认左右分栏保持 **50 / 50 五五开**（分隔条支持 `30%–75%` 拖拽）。左侧「檢驗資訊」标题栏压缩为 `32px` 紧凑条，13 列检验表升级为高对比中性表体与精确 `<colgroup>` 列宽（最小宽 `848px`，表头 `11px` 完整无省略号、正文 `12px` 数值列强制等宽单行不折行、窄分栏平滑横滚并冻结左侧 `No.` 列，保留 `No.` 列右键一键删除与防闪回逻辑）。右侧 `.drawing-toolbar` 改为置于图纸视口外部上方的 **`36px` 独立停靠条**（左页码、右本页 `FAI / REFINED / 进度条 / 縮小·实时倍率·放大·1:1`），底部控制条（手动框选、三版「上一框選 / 下一框選」）停靠于视口外下方，画布去除 `20px` 网格底纹改为纯净哑光缓冲底色，确保 `1×–8.75×` 任意放大及滚动至顶部时**零遮挡图纸**（同步校准 `(16, 16)` 缩放内边距锚点，继续支持图内鼠标点击点中心缩放、工具栏视口中心缩放、纯放大镜 SVG 光标及审核模式原地锁定）。顶部「圖紙資料」栏、左表与审核字段区空值直接留白，AI 工程蓝（`#1d64b8` / 深色 `#60a5fa`）扫光轨/骨架微光/Stage 3 测绘框、图纸手动拖拽调整框精密深海青配色（`#0f766e` 标签与角点手柄、`#0d9488` 虚线框与 `rgba(13, 148, 136, 0.06)` 透底）及全站人工选中橙色（`--sig-sel`）语义分色在双主题下完整保留。
- **后端核心 API**：
  - 任务生命周期：`GET /api/health`（附带 `max_concurrent_runs`、`active_runs`、`available_slots`、`queued_runs`、`model_concurrency_limit`）、`POST /api/runs`、`GET /api/runs/{run_id}`（单事务快照返回 `records`、`queue_wait`、`queue_position` 及含 `progress.inspection`/`progress.finalizing_metadata` 的 `progress`）、`POST /api/runs/{run_id}/resume`、`POST /api/runs/{run_id}/cancel`、`DELETE /api/runs/{run_id}`
  - 复核与编辑：`PATCH /api/runs/{run_id}/metadata`、`PATCH /api/runs/{run_id}/records/{record_id}`、`DELETE /api/runs/{run_id}/records/{record_id}`、`PUT /api/runs/{run_id}/records/{record_id}/crop`、`POST /api/runs/{run_id}/records/{record_id}/crop/history`、`POST /api/runs/{run_id}/pages/{page_index}/audit/detect`、`POST /api/runs/{run_id}/records/{record_id}/extraction/retry`
  - 图像与导出：`GET /api/runs/{run_id}/pages/{page_index}`、`GET .../records/{record_id}/crop`、`GET .../progress/{page_index}/overview`、`GET .../progress/{page_index}/modules/{module_index}[/source]`、`GET /api/runs/{run_id}/export.xlsx`、`GET /api/runs/{run_id}/export-images.zip`
  - 监控端点：`GET /metrics`（仅 Docker 内网可访问，Nginx 不对外转发）
- **启动方式**：
  - 生产 Docker：`docker compose up --build`（宿主机入口默认 `:3030`，由 `CLAW_VIEW_FRONTEND_PORT` 控制）
  - 带监控栈：`GRAFANA_ADMIN_PASSWORD=... docker compose --profile monitoring up -d --build`（Grafana `:3001`、Prometheus `:9090`）
  - 本地开发：`python3 run_claw_view.py` 或 `docker compose -f docker-compose.yml -f docker-compose.dev.yml up`

---

## 5. 测试与验证覆盖

`web_frontend/tests/ui-errors.test.mjs`、`manual-audit.test.mjs`、`zoom-utils.test.mjs` 和 `queue-wait.test.mjs` 共 21 项前端测试，覆盖繁体错误提示、响应处理、手动选框最小尺寸、独立请求标识、异步更新合并、逐级循环缩放与锚点换算，以及 K=1/K>1 排队等待文案与「正在完成圖紙資料」收尾态。

位于 `tests/`，共 108 项自动化测试覆盖核心流水线与后端回归：
- `test_queue_estimator.py`：`CLAW_VIEW_MAX_CONCURRENT_RUNS` 校验、K=1～4 2,000 组随机最小堆估时交叉验证、`partial_failed` 历史样本、0 点图纸与取消中槽位兜底、剔除异步标题拖尾及旧库无损增量迁移
- `test_multi_pdf_concurrency.py`：本地模拟 HTTP 模型服务实测 K=1（峰值 ≤ 3）与 K=4（4 并发 + 第 5 份排队 + 人工插队，峰值 ≤ 12）、多 PDF 轮转公平性、版本安全取消、单任务失败隔离、预扫描缓存复用、仅剩首页标题时立即释放槽位给下一份 PDF（首页池严格 ≤ K）与取消/删目录安全、快速取消/续跑轮次防护及 4 份大图并发内存压测
- `test_spire_markers.py` / `verify_pdf_markers.py`：PyMuPDF 文字层抽取、页面旋转映射、几何去重与真图核查
- `test_spire_seed_pipeline.py`：Stage 2 确定性种子框、干净截图、无文字层与异常传播
- `test_page1_layout.py`：首页组合表头、旋转与 CropBox、矢量表格和断线补切、标题栏独立定位与缺失保护
- `test_parallel_pipeline.py`：Stage 1 与 Stage 3 并行、模块先后到达匹配与翻页推进
- `test_extraction_priority.py` / `test_extraction_request.py`：人工截图优先队列、版本防护与字段抽取解析
- `test_manual_audit.py`：扫描结束后先建行再识别、失败导出与原行重试、跨页文件隔离、冲突编号保护与取消
- `test_pdf_restore.py`：同 PDF SHA-256 恢复、重启中断与续跑复用
- `test_cancel.py`：任务取消、进程组终止与防迟到写回
- `test_export_images.py`：Excel 内嵌图片名/媒体路径与全量图片包 ZIP 导出（统一 SPC 命名、空 SPC 降级、重名去重、人工重截优先、非 ASCII 兼容与越界防护）
- `test_inspection_plan.py` / `test_inspection_progress.py`：全图自动有效检验点预统计、仅读图尺寸、首次写回与 1/11/21 分段采样估时、失败单列、人工操作隔离、取消与续跑重新采样
- `test_delete_record.py`：检验表单行删除接口与 404、关联表及整任务级联清理、排队抽取取消与在途写回拦截、续跑跳过不复活与进度扣减、Excel/ZIP 导出剔除重排、手工记录删后重建无冲突
- `test_crop_history.py`：手动框选三版滚动淘汰、切回初始原图 A、分支截断、双端/标记夹紧无变更去重、排队与在途抽取防死锁与防误重调模型、旧库历史回填与路径重映射、缺文件 404 防护及 Excel/ZIP 导出版本一致性

---

## 6. 已知限制、技术债与待办

1. **版本对比功能未开发**：`/compare` 页面目前仅展示繁体中文占位说明。
2. **单进程架构约束**：依赖 SQLite + 文件锁（`scheduler.lock`）与进程内指标，不可通过增加 Uvicorn worker 或多后端实例水平扩展。
3. **监控告警未接通知渠道**：Prometheus 已配置 `alerts.yml`，但尚未配置 Alertmanager 推送目标。
4. **命名与遗留文件**：`spire_fai_markers.py` 及相关日志/参数名（`--spire-markers`、`spire_extraction.log`）因历史兼容性仍沿用 `spire` 前缀，实际底层已切换为 PyMuPDF；`fai_xray.py` 与 `web/` 属于未清理历史残留。
5. **浏览器界面实测待补**：新版双主题（「淺色極簡 / 深邃黑藍」）全站观感、`/scan` 顶部停靠工具栏在高倍缩放下的零遮挡表现、左表 `min-width: 848px` 横向滚动与冻结 `No.` 列交互、`/scan` 顶栏在长文件名与窄屏（≤1260px / ≤1050px / ≤900px / ≤540px）下的折行表现、审核模式右拖黄框实时联动及 AI 工程蓝 `100cqi` 扫光轨尚未完成真机浏览器实测。

---

## 7. 最近关键里程碑

- **2026-12-29 · 拖拽调整框配色升级为精密深海青**：将 `/scan` 图纸手动拖拽调整框（`.inline-crop-box` / `.inline-crop-label` / `.crop-handle`）由原橙/黄/黑三色组合统一调整为精密深海青（标签与角点手柄 `#0f766e`、虚线边框 `#0d9488`、底色 `rgba(13, 148, 136, 0.06)`、外描边 `rgba(17, 94, 89, 0.22)`），框体几何结构及全站 `--sig-sel` 保持不变（前端 21/21 单测、`tsc`、`eslint` 与 Next.js 构建全部通过）。
- **2026-12-29 · 门户与对比页宽屏比例校准、审核按钮边框对齐与隐藏开发角标**：将 `/` 与 `/compare` 主容器统一扩宽至 `min(1580px, 90vw)` 并等比放大主视觉板与排版，`/compare` 升级为与首页呼应的左右双栏并补齐顶栏 `EngineStatusBadge`；`/scan` 顶栏「審核模式」按钮补齐与相邻操作一致的边框；`web_frontend/next.config.ts` 新增 `devIndicators: false` 隐藏本地开发左下角 `N` 角标（前端 21/21 单测、`tsc`、`eslint` 与 Next.js 构建全部通过）。
- **2026-12-29 · 深邃黑藍主题提亮与工作台顶部双层导航条**：提亮 `html[data-theme='dark']` 表面阶梯（`#0d1117 / #111722 / #161d2a / #1b2332`）并将全站深色边框统一为 VS Code High Contrast 冰蓝 `#6fc3df` 体系；`/scan` 顶部新增 `34px` 下划线页签导航条（`門戶頁 / 工作台 · 常規模式 / 工作台 · 審核模式 / 版本比較` + 「淺色極簡 / 深邃黑藍」分段切换），其下 `44px` 工作台顶栏改为 `Claw View / 目前檔名` 面包屑与圆形 `ThemeIconToggle`（前端 21/21 单测、`tsc`、`eslint` 与 Next.js 构建全部通过）。
- **2026-12-29 · 全站高科技极简双主题 UI 改版与无遮挡高清晰工作台**：新增 `web_frontend/app/theme.tsx` 并更新 `layout.tsx`、`page.tsx`、`compare/page.tsx`、`scan/page.tsx` 与 `globals.css`，落地「淺色極簡 / 深邃黑藍」全站持久化双主题（首屏防闪烁）；门户页重构为极淡冷灰/冰蓝科技材质主视觉板、高阶产品文案、三步「檢驗流程」与实时 `/api/health` 引擎就绪态；`/scan` 工作台将右侧图纸工具栏改为视口外上方 `36px` 独立停靠条并校准 `(16, 16)` 缩放锚点、去除画布网格底纹彻底消除任何倍率下的遮挡风险，压缩左侧标题栏并升级 13 列检验表为 `min-width: 848px` 零截断零折行工程表格（前端 21/21 单测、`tsc`、`eslint` 与 Next.js 构建全部通过）。
- **2026-12-29 · 首页图纸资料抽取与 PDF 槽位解耦**：`task_queue.py` 在全部自动检验点抽取完成后立即写入终态并释放 PDF 槽位，首页标题抽取留在容量为 `K` 的 `_STAGE1_EXECUTOR` 异步收尾并回填（总并发严格 ≤ `3K`）；`queue_estimator.py` 移除标题拖尾与 3 秒兜底，活跃任务自动点归零直接返回 `0s`（前端显示「即將開始處理」）；`app.py`、`store.py` 与 `queue-wait.ts` 补齐结单后标题收尾态「正在完成圖紙資料」、`metadata_seconds` 记账与取消/延迟删目录保护（后端 108/108、前端 21/21、`tsc`、`eslint` 与 Next.js 构建全部通过）。
- **2026-12-29 · 单参数多 PDF 并发调度与智能排队等待时间估算**：新增唯一并发配置 `CLAW_VIEW_MAX_CONCURRENT_RUNS`（默认 `1`，一次交付并验证 `K = 1～4`、最高 `3K` 客户端并发）；`task_queue.py` 升级为 K 槽位多 PDF 调度与单槽低优先级预扫描协调器；`page1_layout.py` 隔离 PyMuPDF 至可取消子进程；`extraction.py` 升级为 K 线程人工优先 + 按 PDF 轮转队列与按版本取消；`store.py` 增量迁移 `run_attempts` / 轮次 `attempt_id` 并补齐读后写 `BEGIN IMMEDIATE`；新增 `queue_estimator.py` 实现 K 槽位最小堆等待估算；优化 `--seeds-only` 零拷贝 RGB 使 4×48M 像素并发 RSS 峰值下降 44.3%（`3293.8 → 1834.2 MiB`）；`/scan` 顶栏与画布接入繁体排队等待与「正在完成圖紙資料」收尾提示（后端 108/108、前端 21/21、`tsc`、`eslint` 与 Next.js 构建全部通过）。

**2026-12-29 · `0ad94dd` · 首页图纸资料抽取、按页检验点统计与工作台缩放**

- **2026-12-29**：将 `/scan` 截图与图纸统一缩放倍率阶梯延展至 `8.75×`（`ZOOM_STEPS = [1, 1.75, 2.5, 3.5, 5.25, 7, 8.75]`，共 7 档），覆盖常规模式完整截图浮窗、审核模式全宽「FAI 截圖」、两侧右侧主图点击循环及右侧工具栏 `縮小 / 放大 / 1:1` 三键（前端 15/15 单测、`tsc`、`eslint` 与 Next.js 构建全部通过）。
- **2026-12-29**：将 `/scan` 全视口图内点击缩放（常规模式完整截图浮窗 `CropPreview`、审核模式全宽「FAI 截圖」`AuditCropCanvas` 以及常规/审核模式右侧整页图纸 `InteractiveDrawing`）统一改为**以鼠标点击点为中心放大**（`zoom-utils.ts` 新增 `computePointAnchorScroll`，使被点击细节在多级点击放大前后保持停留在指针下方、仍保留底部/右侧常驻双滑条自由拖看，右侧工具栏 `縮小 / 放大 / 1:1` 三键继续沿用视口中心锚点；前端 15/15 单测、`tsc`、`eslint` 与 Next.js 构建全部通过）。
- **2026-12-29**：首页修订表和标题栏优先使用 PyMuPDF 定位，按区域回退 Stage 1，续跑旧模块时仍从原 PDF 补切。支持说明下方的署名和日期。91 项后端离线测试通过，已核对两份目标样图的实际切片，真实模型输出待实测。

- **2026-12-29**：为 `/scan` 顶部「圖紙資料」栏（`PROJECT / REVISION / AUTHOR / DATE`）补齐同款工程蓝图 AI 填表蓝光特效——后端 `extraction.py` 在挑出首页切片并完成图片与 prompt 拼装即将发请求前通过 `_METADATA_EXTRACTING` 置位本次可填字段，落盘写回/异常时在 `finally` 清除，`app.py` 经 `progress.metadata_extracting_fields` 暴露（取消态立即归空）；前端 `.inspection-metadata.is-ai-filling` 复用左表一致的淡蓝呼吸底色、左侧 3px `#1d64b8` 蓝条、上下贯穿 4 列的 2px 扫光轨及空白待填格骨架微光（后端 82/82、前端 15/15、`tsc`、`eslint` 与 Next.js 构建全部通过）。
- **2026-12-29**：上线首页 Stage 1 切片自动抽取图纸资料（`PROJECT / REVISION / AUTHOR / DATE`）——在 `web_backend/extraction.py` 新增 `select_page1_metadata_crops`（过滤 `fallback.png` 后按描述关键词挑出修订记录表与标题栏切片，本地 4 份真实 PDF 4/4 命中）与 `extract_page1_metadata`（单次多图请求独立传 `enable_thinking: True`、`max_tokens: 4096`，提示词 `page1-metadata-v1-thinking` 输出扁平 JSON：`PROJECT` 取完整 `TITLE`、`DATE` 保留原格式、`AUTHOR`/`DATE` 仅取修订表对应行、缺失留空）；`store.py` 新增 `needs_page1_metadata` / `fill_page1_metadata` 严格保护 `*_user_set` 人工锁与行级人工编辑；`orchestrator.py` 在第 1 页 Stage 1 后台线程串行衔接（不阻塞主扫描、前端零改动自动刷新；全量后端单测 81/81 通过）。
- **2026-12-29**：右侧图纸工具栏精简重做、本页检验点精准计数、联动缩放三键上线与 Stage 1 收敛至首页——后端 `orchestrator.py` 保留 Stage 1 代码但仅对第 1 页执行一次并预登记全页宽高；`store.py` 单事务快照新增按页汇总 `page_summaries`（`FAI` 取本页检索点总数、`REFINED` 取已填入表格的本页自动点数）并保护 `stage2_modules` 续跑不缩水；前端彻底移除部件全覽/部件图与「模組」「處理中的模組」UI，右侧工具栏在常规与审核模式统一展示 `FAI`、`REFINED`、百分比与 `縮小 / 放大 / 1:1` 三键，与主图共用 `drawingZoom` 状态，图内点击锚定鼠标位置，工具栏在滚动后锚定视口中心（`scrollbar-gutter: stable` 消除滚动条 12px 抖动，同页不重挂载大图）；后端 77/77、前端 15/15、`tsc`、`eslint` 与 Next.js 构建全部通过。

**此前里程碑**

- **2026-12-29**：优化 `/scan` 工作台缩放与审核模式交互细节——放大镜自定义 SVG 光标移除外围圆圈改为纯放大镜样式（`+` / `−`）；常规模式与审核模式默认左右分栏比例由 60/40 调整为严格 50/50（保留分隔条 `30%–75%` 拖拽）；审核模式点击右侧 FAI 圆点改为原地锁定不切入部件图且保持当前缩放与滚动位置固定不动，并隔离悬停预览与已锁定黄框防误跳动/误保存（前端 13/13 单测、`tsc`、`eslint` 与 Next.js 构建全部通过）。
- **2026-12-29**：统一 `/scan` 常规模式与审核模式的截图/图纸点击逐级循环放大体验并精简审核模式界面——回收原黄框/未选中框右上角 `.frame-magnifier` 与旧 `focusWindow` 3× 裁剪局部放大，移除审核模式左侧「3× 局部放大」卡片改为单卡全宽「FAI 截圖」并补齐右侧拖拽黄框时的实时草稿联动；鼠标移入常规模式截图浮窗（`CropPreview`）、审核模式「FAI 截圖」（`AuditCropCanvas`）及两种模式右侧整页/部件图（部件全览保持不变）自动变为复刻原样式的迷你圆形放大镜 SVG 光标（满档切换 `−` 还原镜，无任何新增放大按钮），左键轻点按 `1× → 1.75× → 2.5× → 3.5× → 1×` 以左上角为锚点在固定容器内放大，配备常驻底部左右与右侧上下双滑条，右侧控制栏固定在滚动视口下方不随图纸横滚（新增 `zoom-utils.ts` 与 4 项单测，前端 13/13 测试、`tsc`、`eslint` 与 Next.js 构建全部通过）。
- **2026-12-29**：在 `web_backend/extraction.py` 的红框与无红框两套字段抽取提示词中统一加入 SPC 尺寸号纯字母编码规则（1～3 位纯大写英文字母：第一轮 `A–Z`、第二轮 `AA–ZZ`、第三轮 `AAA–ZZZ`，绝不含数字，并提示核对 `1/0/5/2/8` 等形近字母），提示词版本升级为 `inspection-crop-v8-spc-letters` 与 `inspection-manual-unmarked-v2-spc-letters`；同时在 `_parse_response()` 增加纯字母格式兜底校验与大写归一化，含数字或非法值不入库并标记 `needs_review`（全量后端单测 74/74 通过）。
- **2026-12-29**：升级 `/scan` 扫描工作台截图框选与 AI 填表动效为工程蓝图分色方案（`#1d64b8`），与人工选中/拖拽（橙/黄）明确区分：通过 `.inspection-table-scroll` `container-type: inline-size` + `100cqi` 首列伪元素根除原 13 列紫青渐变“一节一节”断层，并在待回填空白抽取字段增加轻量淡蓝骨架微光；右侧图纸 Stage 3 扩框改为工程蓝测绘框、横向扫光、四角定位点、平滑扩边过渡并展示 `FAI xx · Rx` 徽标；审核模式字段等待态同步降噪统一。
- **2026-12-29**：修复无唯一文字层 FAI 时手动新增返回 422 的问题。完成或部分失败的任务可直接补录，模型无法确认目标时保留截图和待审核行，支持原行重试。第 5 页 FAI 222 原始大框的隔离回放通过。
- **2026-12-29**：上线手动框选三版历史版本切换（「上一框選 / 下一框選」）——扩展 `crop_revisions` / `records` 槽位字段并自动回填旧库历史，新增 `POST /api/runs/{run_id}/records/{record_id}/crop/history`（复用单记录排队取消、防调度器死锁、不重调模型与不覆盖人工字段），`/scan` 审核模式与一般阅读模式右侧底部条共用历史切换控件并全链路联动黄框、3× 放大图、缩略图/预览与 Excel/ZIP 导出（新增 6 项后端单测与 3 条繁体错误映射测试）。
- **2026-12-28**：上线检验表 `No.` 列右键菜单与一键删除行——数据行 `No.` 单元格右键同步高亮选中整行并联动右侧图纸，弹出数组式可扩展菜单执行「一鍵刪除該行」；后端新增 `DELETE /api/runs/{run_id}/records/{record_id}`、`deleted_candidates` 墓碑表（防续跑复活与迟到事件回写）及按记录取消排队抽取，进度总数与 Excel/ZIP 导出自动同步（新增 5 项后端单测）。
- **2026-12-28**：上线扫描工作台全图检验点进度统计与分组剩余时间估算——PyMuPDF 标记就绪后一次性统计有效检验点总数，SQLite 新增 `inspection_points` / `inspection_timing` 表与单事务快照接口，首行完成初估并每新增 10 个完成点校准均速，`/scan` 顶栏文件名右侧展示繁体进度、失败数与预计剩余时间（新增 9 项离线单测）。
- **2026-12-28**：移除首页 `/` Hero 区域浅色背景与可拖拽黑色图形内部的 `C L A W` 网格字母底纹及相关样式，保留标题、黑块反色中文切换交互与入口卡片。
- **2026-12-28**：`/scan` 顶部「圖紙資料」栏（`PROJECT / REVISION / AUTHOR / DATE`）、「檢驗資訊」表格与「審核模式」字段区空值全部改为直接留白（保留悬停「點選以編輯」提示、防塌陷点击热区及无变更失焦防误锁）。
- **2026-12-28**：左侧检验表取消分隔线悬停显示限制并加宽滚动条。首页、扫描与审核工作台、版本对比页及操作错误提示统一使用繁体中文。
- **2026-12-28**：扫描工作台底部新增“导出全部图片包”按钮与 `GET /api/runs/{run_id}/export-images.zip` 流式接口；Excel 内嵌图片（对象名与 `xl/media/` 媒体文件）与 ZIP 图片包统一改为按 SPC 编号命名（空 SPC 降级 `FAI_{fai}.png`，重名追加序号）。
- **2026-12-23 (`ddaa241`)**：使用 **PyMuPDF** 替代 Spire.PDF 抽取 PDF 文字层 FAI/SPC 标记（`schema_version=2`），提升输入 PDF 鲁棒性；新增 `architecture.c4` 与 `Architecture/` C4 架构图。
- **2026-11-25 (`b34604e`)**：完成 Stage 1 与 Stage 3 并行、实时单 worker 优先队列字段抽取（人工截图优先）、同 PDF SHA-256 恢复与中断续跑。
- **2026-11-24 (`ff68186`)**：Stage 2 改为确定性文字层标记规则（零模型调用），接入字段抽取与任务取消机制。
- **2026-11-16 (`20fa48b`)**：项目初始提交（Claw View 扫描工作台基础版）。
