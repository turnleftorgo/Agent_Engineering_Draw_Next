# Vision_Ironman_Max (Claw View) 当前项目全貌

> **最后更新**：2026-12-28（基于代码基线 `ddaa241` + 导出图片包与 SPC 截图命名改动）  
> **维护约定**：本文档是当前项目的最新状态快照，供新会话 Agent 快速掌握全貌。每次批准的改进完成后，仅增量更新受影响的章节，不保留冗长历史流水账（历史需求与详细方案见 `prd.md` 与 `implement_plan.md`）。

---

## 1. 项目定位与当前阶段

**Claw View（仓库名 `Vision_Ironman_Max`）** 是一套面向机械工程图纸 PDF 的智能检验识别与人工复核工作台。核心目标是把多页工程图纸 PDF 自动拆解为带红框标记的 FAI/SPC 检验截图，调用外部 OpenAI-compatible 视觉大模型抽取检验字段，支持人工框选校正、新增与字段编辑，最终导出包含截图的检验 Excel 表。

- **已完成并可用**：PDF 上传与同文件 SHA-256 历史恢复、单进程异步扫描队列、PyMuPDF 文字层 FAI/SPC 定位、Stage 1 / Stage 3 并行流水线、人工优先字段抽取队列、取消与手动续跑、前端 `/scan` 工作台、Excel 导出与全量截图包（ZIP）导出（统一按 SPC 编号命名截图）、Docker Compose 部署及可选 Prometheus + Grafana 监控栈。
- **规划中 / 未实现**：前端 `/compare`（不同版本图纸对比）目前仅为占位页面。

---

## 2. 目录与核心文件地图

| 路径 | 职责与当前状态 |
| :--- | :--- |
| `web_backend/app.py` | FastAPI 入口：REST API、HTTP 指标与日志中间件、`/metrics`、Excel 与全量图片包（ZIP）导出（统一 SPC 截图命名）、手动裁切与手工审计接口 |
| `web_backend/task_queue.py` | 单进程后台 PDF 调度器（`web_data/scheduler.lock` 文件锁保护，同一时刻只运行 1 个 PDF 任务） |
| `web_backend/orchestrator.py` | 单份 PDF 编排：Poppler 逐页渲染、PyMuPDF 标记抽取、按页并行调度 Stage 1 与 Stage 3 流水线及事件消费 |
| `web_backend/extraction.py` | 单 worker 优先队列字段抽取器（人工截图优先于普通截图；版本/SHA-256/人工编辑保护；Prompt `inspection-crop-v7-nonthinking-examples`） |
| `web_backend/store.py` | SQLite（WAL 模式，`web_data/claw_view.sqlite3`）持久化：`runs`、`records`、`crop_revisions`、`page_progress` |
| `web_backend/model_settings.py` | 模型请求代理配置（`CLAW_VIEW_PROXY_ENABLED` / `CLAW_VIEW_PROXY_URL`） |
| `web_backend/logging_config.py` / `metrics.py` | 结构化单行 JSON 日志与 Prometheus 指标定义 |
| `spire_fai_markers.py` | **PyMuPDF (`fitz`)** PDF 文字层 FAI/SPC 标记抽取与确定性 Stage 2 初始框生成（`schema_version=2`，保留历史文件名） |
| `qwen_module_fai_pipeline.py` | 单页视觉流水线 CLI：加载 Stage 1 模块检测、基于标记生成 Stage 2 种子框、执行 Stage 3 视觉完整性扩框恢复并通过 JSONL 输出事件 |
| `stage1_module_detector.py` | Stage 1 视觉大模型整页内容模块划分（由 `qwen_module_fai_pipeline.py` 动态加载，也可独立盲测） |
| `qwen_fai_cluster_detector.py` | 原生单次 VLM 集群检测脚本，当前仍被 `qwen_module_fai_pipeline.py` 复用其部分工具函数 |
| `web_frontend/app/` | React 19 + Next.js 16 + TypeScript 前端：`/`（首页）、`/scan`（核心扫描工作台）、`/compare`（占位页） |
| `nginx/default.conf` | Nginx 反向代理：`/api` 转发后端 `:8010`，其余转发前端 `:3030`（不暴露 `/metrics`，上传上限 1 GB） |
| `Dockerfile` / `docker-compose.yml` / `docker-compose.dev.yml` | 多阶段构建（Python 3.11 后端 + Node 22 vinext 前端）、生产/监控编排与本地热重载开发编排 |
| `run_claw_view.py` | 非 Docker 本地一键启动脚本（同时拉起 Uvicorn `:8010` 与 `npm run dev:local` `:3030`） |
| `monitoring/` | Prometheus 抓取与告警规则、Grafana 数据源与仪表板预置配置 |
| `tests/` | 8 个自动化测试文件 + `verify_pdf_markers.py` 标记核查脚本 |
| `architecture.c4` & `Architecture/` | LikeC4 DSL 系统 L1–L4 架构模型及导出的静态架构图 |
| `fai_xray.py` / `web/` | **非主链路残留**：`fai_xray.py`（旧 CPU OCR+OpenCV 方案）当前未被主流水线引用；`web/` 仅含旧 `.next` 开发缓存 |

---

## 3. 端到端核心流水线与并发模型

1. **上传与去重恢复**：`POST /api/runs` 计算 PDF SHA-256，在锁保护下匹配历史最近相同文件（历史缺失哈希时现场补算）；命中直接恢复旧任务，否则新建任务进入 SQLite 队列。
2. **单任务串行调度**：`TaskQueue` 单线程消费队列，启动时重定位路径并将上次异常退出遗留的运行中任务标为 `interrupted`（保留已生成数据，允许用户手动继续）。
3. **PDF 预处理（每份 PDF 一次）**：
   - Poppler `pdftoppm -png -cropbox` 逐页渲染页面 PNG；
   - 子进程运行 `spire_fai_markers.py` 调用 **PyMuPDF** 读取文字层（自动处理页面旋转与 CropBox 映射），输出带 `schema_version=2` 的全文件 FAI/SPC 坐标 JSON（续跑时复用 v2+ 缓存，日志写入任务目录 `spire_extraction.log`）。
4. **单页并行识别（Stage 1 ∥ Stage 3）**：
   - **Stage 2（零模型请求）**：按 PyMuPDF 提取的 FAI 位置去重生成初始框，边长 `max(10 × D, 页面短边 × 12%)`（`D` 为标记包围框较长边），受页面边界裁剪并允许跨模块；无文字层或抽取失败明确报错。
   - **Stage 3（视觉完整性恢复）**：直接使用整页 FAI 种子框并发启动，关闭 thinking，默认温度 `0.1`、输出上限 `2048`；观察图四边各扩 50%（最长边限 2400px），按模型指令单轮扩边 25%，最多 6 轮。**本页全部 Stage 3 结束即推进下一页**，不等待 Stage 1 或字段抽取。
   - **Stage 1（独立单 worker 异步模块划分）**：与 Stage 3 并发执行；截图与模块按 FAI 中心匹配（重叠取面积最小模块，未覆盖归入整页兜底模块），兼容模块先到或截图先到两种顺序且不重复触发字段抽取。
5. **实时优先队列字段抽取**：每张最终截图通过 JSONL 事件入库后立即提交单 worker 优先队列（`extraction.py`）。人工调框重截或手工新增的记录优先于自动截图；以 `crop_version`、`crop_sha256`、`user_edited_fields` 防止过期结果覆盖人工修改或最新截图。抽取字段包含 `fai`、`spc`、`description`、`nominal`、`usl`、`lsl`、`hundred_percent`、`dc`、`points`（含普通尺寸有符号偏差规则与几何公差归入 `usl` 规则）。
6. **人工复核、续跑、取消与导出**：
   - 支持人工拖拽调框重截（`PUT .../crop`）、框选页面唯一有效 FAI 手工新增记录（`POST .../audit/detect`）、行内编辑字段与文档头元数据（`Project / Revision / Author / Date` 改为纯人工填写）；
   - 支持随时取消（终止进程组、清空排队、阻止迟到结果写回，保留已生成数据）与手动续跑（复用已完成页、标记与已保存记录，仅重试未完成项）；
   - 通过 `GET /api/runs/{run_id}/export.xlsx` 导出带有效截图的 Excel，并通过 `GET /api/runs/{run_id}/export-images.zip` 一键打包下载全量有效截图 ZIP；两端共用统一命名规划（按 `SPC` 命名为 `{SPC}.png`，空 SPC 降级 `FAI_{fai}.png` / `ROW_{no:03d}.png`，大小写不敏感重名依次追加 `_2`、`_3`，Excel 同步写入对象名 `cNvPr.name` 与 `xl/media/` 路径）。

---

## 4. 对外接口与运行入口速览

- **前端路由**：`/`（产品首页）、`/scan`（扫描与复核工作台）、`/compare`（占位页）。
- **后端核心 API**：
  - 任务生命周期：`GET /api/health`、`POST /api/runs`、`GET /api/runs/{run_id}`、`POST /api/runs/{run_id}/resume`、`POST /api/runs/{run_id}/cancel`、`DELETE /api/runs/{run_id}`
  - 复核与编辑：`PATCH /api/runs/{run_id}/metadata`、`PATCH /api/runs/{run_id}/records/{record_id}`、`PUT /api/runs/{run_id}/records/{record_id}/crop`、`POST /api/runs/{run_id}/pages/{page_index}/audit/detect`
  - 图像与导出：`GET /api/runs/{run_id}/pages/{page_index}`、`GET .../records/{record_id}/crop`、`GET .../progress/{page_index}/overview`、`GET .../progress/{page_index}/modules/{module_index}[/source]`、`GET /api/runs/{run_id}/export.xlsx`、`GET /api/runs/{run_id}/export-images.zip`
  - 监控端点：`GET /metrics`（仅 Docker 内网可访问，Nginx 不对外转发）
- **启动方式**：
  - 生产 Docker：`docker compose up --build`（宿主机入口默认 `:3030`，由 `CLAW_VIEW_FRONTEND_PORT` 控制）
  - 带监控栈：`GRAFANA_ADMIN_PASSWORD=... docker compose --profile monitoring up -d --build`（Grafana `:3001`、Prometheus `:9090`）
  - 本地开发：`python3 run_claw_view.py` 或 `docker compose -f docker-compose.yml -f docker-compose.dev.yml up`

---

## 5. 测试与验证覆盖

位于 `tests/`，核心流水线与后端回归测试通过离线桩隔离外部模型请求：
- `test_spire_markers.py` / `verify_pdf_markers.py`：PyMuPDF 文字层抽取、页面旋转映射、几何去重与真图核查
- `test_spire_seed_pipeline.py`：Stage 2 确定性种子框、干净截图、无文字层与异常传播
- `test_parallel_pipeline.py`：Stage 1 与 Stage 3 并行、模块先后到达匹配与翻页推进
- `test_extraction_priority.py` / `test_extraction_request.py`：人工截图优先队列、版本防护与字段抽取解析
- `test_pdf_restore.py`：同 PDF SHA-256 恢复、重启中断与续跑复用
- `test_cancel.py`：任务取消、进程组终止与防迟到写回
- `test_export_images.py`：Excel 内嵌图片名/媒体路径与全量图片包 ZIP 导出（统一 SPC 命名、空 SPC 降级、重名去重、人工重截优先、非 ASCII 兼容与越界防护）

---

## 6. 已知限制、技术债与待办

1. **版本对比功能未开发**：`/compare` 页面目前仅展示“即将上线”占位信息。
2. **单进程架构约束**：依赖 SQLite + 文件锁（`scheduler.lock`）与进程内指标，不可通过增加 Uvicorn worker 或多后端实例水平扩展。
3. **监控告警未接通知渠道**：Prometheus 已配置 `alerts.yml`，但尚未配置 Alertmanager 推送目标。
4. **命名与遗留文件**：`spire_fai_markers.py` 及相关日志/参数名（`--spire-markers`、`spire_extraction.log`）因历史兼容性仍沿用 `spire` 前缀，实际底层已切换为 PyMuPDF；`fai_xray.py` 与 `web/` 属于未清理历史残留。
5. **待同步旧文档**：`tech_stack.md`（最后更新 2026-11-24）仍写有旧版 `Spire.PDF` 描述，尚未同步 `2026-12-23` 切换为 PyMuPDF 的变更。

---

## 7. 最近关键里程碑

- **2026-12-28**：扫描工作台底部新增“导出全部图片包”按钮与 `GET /api/runs/{run_id}/export-images.zip` 流式接口；Excel 内嵌图片（对象名与 `xl/media/` 媒体文件）与 ZIP 图片包统一改为按 SPC 编号命名（空 SPC 降级 `FAI_{fai}.png`，重名追加序号）。
- **2026-12-23 (`ddaa241`)**：使用 **PyMuPDF** 替代 Spire.PDF 抽取 PDF 文字层 FAI/SPC 标记（`schema_version=2`），提升输入 PDF 鲁棒性；新增 `architecture.c4` 与 `Architecture/` C4 架构图。
- **2026-11-25 (`b34604e`)**：完成 Stage 1 与 Stage 3 并行、实时单 worker 优先队列字段抽取（人工截图优先）、同 PDF SHA-256 恢复与中断续跑。
- **2026-11-24 (`ff68186`)**：Stage 2 改为确定性文字层标记规则（零模型调用），接入字段抽取与任务取消机制。
- **2026-11-16 (`20fa48b`)**：项目初始提交（Claw View 扫描工作台基础版）。
