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
2026-12-29（6 项）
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
常规模式截图浮窗、审核模式「FAI 截圖」与两侧右侧整页/部件图（部件全览保持不变）统一接入 1× → 1.75× → 2.5× → 3.5× → 1× 左键轻点左上角锚点逐级循环放大与常驻底部/右侧双滑条，右侧控制栏固定在视口外不随横滚；新增 zoom-utils.ts。
50/50 默认分栏、无外圈纯放大镜光标与审核模式定点锁定不缩放
常规模式与审核模式默认左右分栏由 60/40 调整为严格 50/50（保留分隔条 30%–75% 拖拽）。
自定义放大镜 SVG 光标移除外围圆圈，改为无外圈纯放大镜样式（+ / −）。
审核模式下点击右侧 FAI 圆点改为原地锁定（显示黄框与左侧详情，不切入部件图、不改变当前缩放倍率与滚动视野），并隔离悬停预览与锁定黄框防止误跳动/误保存。

# Vision_Ironman_Max (Claw View) 当前项目全貌

> **最后更新**：2026-12-29（基于 `028c211`，已同步检验表滚动条、繁体中文界面、扫描工作台空值留白显示、移除首页背景 C L A W 字母底纹、全图检验点进度与剩余时间估算、检验表 `No.` 列右键一键删除行、手动框选三版历史版本切换、扫描结束后手动补录与原行重试、扫描工作台工程蓝图分色动效、截图字段识别 SPC 纯字母编码规则、截图/图纸统一点击逐级循环放大与审核模式移除 3× 局部放大精简，以及默认 50/50 分栏、无外圈纯放大镜光标与审核模式点击圆点原地锁定不缩放）
> **维护约定**：本文档是当前项目的最新状态快照，供新会话 Agent 快速掌握全貌。每次批准的改进完成后，仅增量更新受影响的章节，不保留冗长历史流水账（历史需求与详细方案见 `prd.md` 与 `implement_plan.md`）。

---

## 1. 项目定位与当前阶段

**Claw View（仓库名 `Vision_Ironman_Max`）** 是一套面向机械工程图纸 PDF 的智能检验识别与人工复核工作台。核心目标是把多页工程图纸 PDF 自动拆解为带红框标记的 FAI/SPC 检验截图，调用外部 OpenAI-compatible 视觉大模型抽取检验字段，支持人工框选校正、新增与字段编辑，最终导出包含截图的检验 Excel 表。

- **已完成并可用**：PDF 上传与同文件 SHA-256 历史恢复、单进程异步扫描队列、PyMuPDF 文字层 FAI/SPC 定位与全图有效检验点预统计、Stage 1 / Stage 3 并行流水线、人工优先字段抽取队列、分段剩余时间估算、取消与手动续跑、前端 `/scan` 工作台、Excel 导出与全量截图包（ZIP）导出（统一按 SPC 编号命名截图）、Docker Compose 部署及可选 Prometheus + Grafana 监控栈。
- **规划中 / 未实现**：前端 `/compare`（不同版本图纸对比）目前仅为占位页面。

---

## 2. 目录与核心文件地图

| 路径 | 职责与当前状态 |
| :--- | :--- |
| `web_backend/app.py` | FastAPI 入口：REST API、HTTP 指标与日志中间件、`/metrics`、Excel 与全量图片包（ZIP）导出（统一 SPC 截图命名）、手动裁切/三版框选历史切换与手工审计接口 |
| `web_backend/task_queue.py` | 单进程后台 PDF 调度器（`web_data/scheduler.lock` 文件锁保护，同一时刻只运行 1 个 PDF 任务） |
| `web_backend/orchestrator.py` | 单份 PDF 编排：Poppler 逐页渲染、PyMuPDF 标记抽取、全图自动有效检验点预统计（`inspection_candidates`）、按页并行调度 Stage 1 与 Stage 3 流水线及事件消费 |
| `web_backend/extraction.py` | 单 worker 优先队列字段抽取器（人工截图优先，版本/SHA-256/人工编辑保护，红框提示词 `inspection-crop-v8-spc-letters`、无红框人工选区提示词 `inspection-manual-unmarked-v2-spc-letters`，含 SPC 1～3 位纯大写字母规则与解析层非法值拦截复核） |
| `web_backend/store.py` | SQLite（WAL 模式，`web_data/claw_view.sqlite3`）持久化：`runs`、`records`、`crop_revisions`、`page_progress`、`inspection_points`、`inspection_timing`、`deleted_candidates` 及单事务快照 `get_run_snapshot` |
| `web_backend/model_settings.py` | 模型请求代理配置（`CLAW_VIEW_PROXY_ENABLED` / `CLAW_VIEW_PROXY_URL`） |
| `web_backend/logging_config.py` / `metrics.py` | 结构化单行 JSON 日志与 Prometheus 指标定义 |
| `spire_fai_markers.py` | **PyMuPDF (`fitz`)** PDF 文字层 FAI/SPC 标记抽取与确定性 Stage 2 初始框生成（`schema_version=2`，保留历史文件名） |
| `qwen_module_fai_pipeline.py` | 单页视觉流水线 CLI：加载 Stage 1 模块检测、基于标记生成 Stage 2 种子框、执行 Stage 3 视觉完整性扩框恢复并通过 JSONL 输出事件 |
| `stage1_module_detector.py` | Stage 1 视觉大模型整页内容模块划分（由 `qwen_module_fai_pipeline.py` 动态加载，也可独立盲测） |
| `qwen_fai_cluster_detector.py` | 原生单次 VLM 集群检测脚本，当前仍被 `qwen_module_fai_pipeline.py` 复用其部分工具函数 |
| `web_frontend/app/` | React 19 + Next.js 16 + TypeScript 前端：`/`（首页）、`/scan`（核心扫描工作台）、`/compare`（占位页） |
| `web_frontend/app/scan/ui-errors.ts` | 将已知接口错误转换为繁体提示，未知错误按操作显示提示，保留 HTTP 状态码和成功响应数据 |
| `web_frontend/app/scan/zoom-utils.ts` | 截图与图纸点击逐级循环缩放（`1×→1.75×→2.5×→3.5×→1×`）、左上角锚点滚动换算及 `1×` 基准适配尺寸纯函数 |
| `nginx/default.conf` | Nginx 反向代理：`/api` 转发后端 `:8010`，其余转发前端 `:3030`（不暴露 `/metrics`，上传上限 1 GB） |
| `Dockerfile` / `docker-compose.yml` / `docker-compose.dev.yml` | 多阶段构建（Python 3.11 后端 + Node 22 vinext 前端）、生产/监控编排与本地热重载开发编排 |
| `run_claw_view.py` | 非 Docker 本地一键启动脚本（同时拉起 Uvicorn `:8010` 与 `npm run dev:local` `:3030`） |
| `monitoring/` | Prometheus 抓取与告警规则、Grafana 数据源与仪表板预置配置 |
| `tests/` | 13 个自动化测试文件 + `verify_pdf_markers.py` 标记核查脚本 |
| `architecture.c4` & `Architecture/` | LikeC4 DSL 系统 L1–L4 架构模型及导出的静态架构图 |
| `fai_xray.py` / `web/` | **非主链路残留**：`fai_xray.py`（旧 CPU OCR+OpenCV 方案）当前未被主流水线引用；`web/` 仅含旧 `.next` 开发缓存 |

---

## 3. 端到端核心流水线与并发模型

1. **上传与去重恢复**：`POST /api/runs` 计算 PDF SHA-256，在锁保护下匹配历史最近相同文件（历史缺失哈希时现场补算）；命中直接恢复旧任务，否则新建任务进入 SQLite 队列。
2. **单任务串行调度**：`TaskQueue` 单线程消费队列，启动时重定位路径并将上次异常退出遗留的运行中任务标为 `interrupted`（保留已生成数据，允许用户手动继续）。
3. **PDF 预处理（每份 PDF 一次）**：
   - Poppler `pdftoppm -png -cropbox` 逐页渲染页面 PNG；
   - 子进程运行 `spire_fai_markers.py` 调用 **PyMuPDF** 读取文字层（自动处理页面旋转与 CropBox 映射），输出带 `schema_version=2` 的全文件 FAI/SPC 坐标 JSON（续跑时复用 v2+ 缓存，日志写入任务目录 `spire_extraction.log`）；
   - 标记就绪后、逐页识别开始前，编排层复用 `spire_fai_markers.py` 的有效候选与去重规则一次性预统计全图有效自动检验点清单（仅读取页面尺寸，不解码像素、不额外调模型），写入 `inspection_points` 与 `inspection_timing`（续跑时保留已完成点并重置本轮计时）。
4. **单页并行识别（Stage 1 ∥ Stage 3）**：
   - **Stage 2（零模型请求）**：按 PyMuPDF 提取的 FAI 位置去重生成初始框，边长 `max(10 × D, 页面短边 × 12%)`（`D` 为标记包围框较长边），受页面边界裁剪并允许跨模块；无文字层或抽取失败明确报错。
   - **Stage 3（视觉完整性恢复）**：直接使用整页 FAI 种子框并发启动，关闭 thinking，默认温度 `0.1`、输出上限 `2048`；观察图四边各扩 50%（最长边限 2400px），按模型指令单轮扩边 25%，最多 6 轮。**本页全部 Stage 3 结束即推进下一页**，不等待 Stage 1 或字段抽取。
   - **Stage 1（独立单 worker 异步模块划分）**：与 Stage 3 并发执行；截图与模块按 FAI 中心匹配（重叠取面积最小模块，未覆盖归入整页兜底模块），兼容模块先到或截图先到两种顺序且不重复触发字段抽取。
5. **实时优先队列字段抽取与进度估时**：每张最终截图通过 JSONL 事件入库后立即提交单 worker 优先队列（`extraction.py`）。人工调框重截或手工新增的记录优先于自动截图；以 `crop_version`、`crop_sha256`、`user_edited_fields` 防止过期结果覆盖人工修改或最新截图。抽取字段包含 `fai`、`spc`、`description`、`nominal`、`usl`、`lsl`、`hundred_percent`、`dc`、`points`（含 SPC 严格为 1～3 位纯大写英文字母 `A–Z`/`AA–ZZ`/`AAA–ZZZ` 不含数字规则与解析层兜底拦截、普通尺寸有符号偏差规则与几何公差归入 `usl` 规则）。计划内自动检验点的字段结果首次有效写入（含 `completed` 与 `needs_review`）时在同一事务内计为完成，首个点开始处理时启动单调计时，首行完成即初估剩余时间，此后每新增 10 个完成点（本轮第 `1、11、21…` 个）按该组实际耗时校准均速；人工新增、重截或过期写回不重复计数，失败点单独记录并从剩余量扣减。
6. **人工复核、续跑、取消与导出**：
   - 整页或部件图手动新增（`POST .../audit/detect`）先保存截图和正式行，再优先抽取字段，适用于扫描已完成或部分失败的任务。仅在匹配到唯一有效 FAI 时预填编号并加红框，其他选区直接识别原图。审核区显示识别状态，失败或待审核的人工项可在原行点击「重新辨識」，也可直接手填。
   - 支持人工拖拽调框重截（`PUT .../crop`，含双端无变更去重与最多 3 版滚动历史/分支截断）、一键在最近 3 版框选间切换对比（`POST .../crop/history`，切回不重调模型、不覆盖人工编辑字段，若存在排队/在途旧抽取则立即取消并拦截写回）、行内编辑字段与文档头元数据（`Project / Revision / Author / Date` 改为纯人工填写），以及在检验表 `No.` 列右键同步选中整行并一键删除记录（`DELETE .../records/{record_id}`，同步取消排队抽取、扣减全图检验点总数并写入 `deleted_candidates` 防止续跑复活）；
   - 支持随时取消（终止进程组、清空排队、阻止迟到结果写回，保留已生成数据）与手动续跑（复用已完成页、标记与已保存记录，仅重试未完成项）；
   - 通过 `GET /api/runs/{run_id}/export.xlsx` 导出带有效截图的 Excel，并通过 `GET /api/runs/{run_id}/export-images.zip` 一键打包下载全量有效截图 ZIP；两端共用统一命名规划（按 `SPC` 命名为 `{SPC}.png`，空 SPC 降级 `FAI_{fai}.png` / `ROW_{no:03d}.png`，大小写不敏感重名依次追加 `_2`、`_3`，Excel 同步写入对象名 `cNvPr.name` 与 `xl/media/` 路径）。

---

## 4. 对外接口与运行入口速览

- **前端路由**：`/`（产品首页）、`/scan`（扫描与复核工作台）、`/compare`（占位页）。
- **前端显示**：三页的界面中文统一为繁体（`zh-Hant`），保留图纸、识别值、人工输入和导出文件原文。首页 `/` 的 Hero 区域（含浅色主背景与可拖拽黑色图形内部）保持纯色干净背景，不再渲染 `C L A W` 字母底纹，保留标题与黑块反色切换交互。`/scan` 默认左右面板按严格 **50 / 50 五五开**分栏（常规模式与审核模式一致，中间 8px 分隔条仍支持 `30%–75%` 自由拖拽）；顶栏文件名右侧展示全图「檢驗點 已完成/總數」、可选失败计数及分阶段预计剩余时间（「估算中…」「初估剩餘」「預計剩餘」，仅运行中且存在剩余点时显示，窄屏自适应折行）；左表有溢出时无需悬停分隔线即可使用原生滚动条，分隔线的拖动区不再向左扩展，右侧图纸仍独立滚动。左表数据行 `No.` 单元格支持右键同步高亮选中整行（联动右侧图纸定位）并弹出数组式可扩展上下文菜单，提供「一鍵刪除該行」（删除后自动顺延重排序号并防轮询闪回）。无论审核模式还是普通阅读模式，对已手动修改过截图的 FAI 在右侧图纸下方展示「‹ 上一框選」「下一框選 ›」与 `x/y` 版本指示器（最多保留最近 3 版），切换实时联动右侧黄框、审核模式左侧全宽「FAI 截圖」、表格缩略图/悬浮预览及导出内容。常规模式完整截图浮窗（`CropPreview`）、审核模式左侧全宽「FAI 截圖」（已移除原「3× 局部放大」卡片，且拖拽右侧黄框实时刷新左侧「FAI 截圖」），以及两种模式的右侧整页图与部件图（常规模式「部件全覽」保持不变）统一支持鼠标移入自动切换为无外圈的纯放大镜 SVG 光标（`+` 放大、满档 `−` 还原，回收原角标放大按钮且底部无新增放大按钮），左键轻点按 `1× → 1.75× → 2.5× → 3.5× → 1×` 以左上角为锚点在固定容器内逐级循环放大，并配备常驻可见的底部左右与右侧上下双滑条（右侧控制条固定在视口下方不随图纸横滚，放大态下拖框/画框/历史切换均精准对齐且不重置倍率）；审核模式下点击右侧 FAI 圆形标记仅原地锁定该点并展示黄色拖拽框与左侧详情，不切入部件图且保持当前缩放与滚动视野固定不动（悬停其他圆点仅左侧预览，不牵动已锁定黄框）。顶部「圖紙資料」栏（`PROJECT / REVISION / AUTHOR / DATE`）、「檢驗資訊」表格与「審核模式」字段区在空值时统一直接留白（保留悬停橙框、「點選以編輯」提示、点击热区与行内编辑逻辑，无变更失焦不发冗余保存请求）。AI 扫描与填表动效统一采用工程钴蓝（`#1d64b8`）与人工橙/黄操作态分色：左侧检验表 AI 填表行使用基于 `container-type: inline-size`（`100cqi`）的整行连续工程蓝上下光轨、淡蓝微呼吸、左侧蓝条及待填空白抽取字段的轻量骨架微光（支持与橙色选中态叠加且不阻断点击编辑），右侧图纸 Stage 3 扩框展示工程蓝测绘框、四角定位方点、横向扫光、紧凑 `FAI xx · Rx` 徽标与几何缓动过渡，审核模式字段等待态同步移除强外发光统一为细边扫光与骨架微光。
- **后端核心 API**：
  - 任务生命周期：`GET /api/health`、`POST /api/runs`、`GET /api/runs/{run_id}`（单事务快照返回 `records` 与含 `progress.inspection` 的 `progress`）、`POST /api/runs/{run_id}/resume`、`POST /api/runs/{run_id}/cancel`、`DELETE /api/runs/{run_id}`
  - 复核与编辑：`PATCH /api/runs/{run_id}/metadata`、`PATCH /api/runs/{run_id}/records/{record_id}`、`DELETE /api/runs/{run_id}/records/{record_id}`、`PUT /api/runs/{run_id}/records/{record_id}/crop`、`POST /api/runs/{run_id}/records/{record_id}/crop/history`、`POST /api/runs/{run_id}/pages/{page_index}/audit/detect`、`POST /api/runs/{run_id}/records/{record_id}/extraction/retry`
  - 图像与导出：`GET /api/runs/{run_id}/pages/{page_index}`、`GET .../records/{record_id}/crop`、`GET .../progress/{page_index}/overview`、`GET .../progress/{page_index}/modules/{module_index}[/source]`、`GET /api/runs/{run_id}/export.xlsx`、`GET /api/runs/{run_id}/export-images.zip`
  - 监控端点：`GET /metrics`（仅 Docker 内网可访问，Nginx 不对外转发）
- **启动方式**：
  - 生产 Docker：`docker compose up --build`（宿主机入口默认 `:3030`，由 `CLAW_VIEW_FRONTEND_PORT` 控制）
  - 带监控栈：`GRAFANA_ADMIN_PASSWORD=... docker compose --profile monitoring up -d --build`（Grafana `:3001`、Prometheus `:9090`）
  - 本地开发：`python3 run_claw_view.py` 或 `docker compose -f docker-compose.yml -f docker-compose.dev.yml up`

---

## 5. 测试与验证覆盖

`web_frontend/tests/ui-errors.test.mjs`、`manual-audit.test.mjs` 和 `zoom-utils.test.mjs` 共 13 项前端测试，覆盖繁体错误提示、响应处理、手动选框最小尺寸、独立请求标识、异步更新合并，以及逐级循环缩放、左上角锚点滚动换算、点击防误触与基准适配尺寸。

位于 `tests/`，核心流水线与后端回归测试通过离线桩隔离外部模型请求：
- `test_spire_markers.py` / `verify_pdf_markers.py`：PyMuPDF 文字层抽取、页面旋转映射、几何去重与真图核查
- `test_spire_seed_pipeline.py`：Stage 2 确定性种子框、干净截图、无文字层与异常传播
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
5. **浏览器界面实测待补**：左表原生滚动条在不同系统/浏览器下的自动隐藏行为、拖动体验、`/scan` 顶栏在长文件名与窄屏（≤1050px / ≤900px / ≤540px）下的全图进度与估时折行表现、审核模式/一般阅读模式右侧底部「上一框選 / 下一框選」在部件图多 FAI 按钮及窄屏下的折行、截图/图纸自定义 SVG 迷你放大镜光标与常驻双滑条在真实浏览器中的点击/滚动及审核模式右拖黄框实时联动体验，以及工程蓝图分色动效在真实扫描中的 `100cqi` 分隔线拖拽适配与多框并发过渡尚未完成真机浏览器实测。

---

## 7. 最近关键里程碑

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
