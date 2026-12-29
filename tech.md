



web_frontend/app/scan/page.tsx —— 页面组件（结构 + 逻辑）
这个文件有 1564 行，同时负责三件事：

结构（JSX 标记）：渲染上传区、图纸查看器、审核面板、进度面板等 DOM，其中有 83 处 className，只有 3 处 style={{}} 内联样式。
状态与交互逻辑：useState、useEffect、useRef、useCallback，处理拖拽、缩放、框选、字段编辑、任务轮询与取消等。
数据契约：文件开头定义了 InspectionRecord、Stage1Module、Stage2Module 等类型，与后端 API 的数据结构一一对应。
所以它不是“纯交互逻辑”，而是页面本身的全部行为，包括渲染什么、长什么样（结构上）、怎么动（交互上）。

web_frontend/app/globals.css —— 全局样式表（不止 scan 页）
这个文件有 1018 行，由 app/layout.tsx 第 2 行统一 import './globals.css'，因此对整个应用生效，并不专属于 scan 页：

:root 变量、html/body、.site-shell、.hero、.entry-card（首页）
.placeholder-page、.back-link（占位页、compare 页共用）
第 386 行起 /* Smart scan workspace */：.scan-page、.viewer、.audit-*、.progress-* 等 scan 工作台专属样式
第 1017 行起：扫描任务取消控制相关样式



# Claw View 技术架构说明（tech.md）

> **适用版本**：代码基线 `ddaa241`（2026-12-23）之后，含 PyMuPDF 迁移  
> **文档定位**：本文件是**单文件、可离线阅读的整体技术架构说明**，面向新接手工程师与 Agent，回答"系统由什么组成、怎么跑起来、数据怎么流、边界在哪"。  
> **与其他文档的分工**：
> - `architecture.c4` + `Architecture/`：可交互/图片形式的 C4 模型（L1–L4 + 动态流程 + 部署拓扑），是架构的**权威可视化**；
> - `developing_stage.md`：当前项目状态快照（能力清单、已知限制、里程碑）；
> - `tech_stack.md`：技术栈与依赖明细；
> - `prd.md` / `implement_plan.md`：业务规则与历次改动方案；
> - **本文件**：把上述内容收敛成一份"系统是怎么设计的"叙事 + 结构表。
>
> 文档与代码冲突时以代码为准，并请回写本文件。

---

## 1. 系统定位

Claw View（仓库名 `Vision_Ironman_Max`）是一套**机械工程图纸 PDF 的智能检验识别与人工复核工作台**。

核心价值链：

```
多页工程图纸 PDF
   → 逐页渲染为 PNG
   → 从 PDF 文字层定位 FAI / SPC 标记
   → 生成检验截图（红色 FAI 框 + 蓝色 SPC 框）
   → 视觉大模型抽取检验字段（FAI/SPC 号、尺寸、公差、点数…）
   → 人工框选校正 / 手工新增 / 行内编辑
   → 导出带截图的检验 Excel
```

设计取舍的关键一句话：**几何定位交给确定性的 PDF 文字层解析（零模型请求、可复现），语义完整性交给视觉模型（可扩框、可重试），最终判断权交给人工。**

---

## 2. 总体架构

### 2.1 容器拓扑（L2）

```
                        ┌──────────────────────────────┐
   浏览器  ──:3030──▶    │  Nginx  (proxy, stable-alpine)│
                        │  /api  → backend:8010         │
                        │  /     → frontend:3030        │
                        │  不转发 /metrics              │
                        └───────┬──────────────┬────────┘
                                │              │
                  ┌─────────────▼───┐   ┌──────▼──────────────────┐
                  │ frontend        │   │ backend                 │
                  │ Next.js 16 /    │   │ FastAPI + Uvicorn       │
                  │ React 19        │   │ 单进程（不可水平扩展）    │
                  │ (vinext 生产)   │   │  ├ TaskQueue 调度线程    │
                  └─────────────────┘   │  ├ Orchestrator 编排     │
                                        │  ├ 抽取 worker（单线程）  │
                                        │  └ 子进程：视觉流水线 CLI │
                                        └───┬─────────┬───────────┘
                                            │         │
                          ┌─────────────────▼──┐  ┌───▼─────────────────┐
                          │ SQLite (WAL)       │  │ web_data/ 文件存储   │
                          │ web_data/          │  │ source.pdf / 页面图 / │
                          │   claw_view.sqlite3│  │ 截图 / JSONL / 日志   │
                          └────────────────────┘  └─────────────────────┘
                                            │
                          ┌─────────────────▼─────────────────────────┐
                          │ 外部 OpenAI-compatible 视觉大模型服务       │
                          │ (模型权重与服务不在本仓库)                  │
                          └───────────────────────────────────────────┘

  可选 monitoring profile：Prometheus :9090 → 抓取 backend /metrics → Grafana :3001
```

### 2.2 分层职责（L3 / L4）

| 层 | 组成 | 职责 | 代码 |
| :--- | :--- | :--- | :--- |
| 接入层 | Nginx | 反代、1 GB 上传上限、`Upgrade` 头透传、1 小时读写超时（大文件导出/长请求）、服务名动态解析（容器重建不失效） | `nginx/default.conf` |
| 表现层 | Next.js 16 + React 19 | 首页、`/scan` 工作台（轮询、Pointer Events 画布、Canvas 审核、可编辑表格）、`/compare` 占位 | `web_frontend/app/` |
| 应用层 | FastAPI | REST API、日志/指标中间件、Excel 导出、手动裁切、手工审计 | `web_backend/app.py` |
| 编排层 | TaskQueue + Orchestrator | 单任务串行调度、逐页并行流水线、JSONL 事件消费、取消/续跑 | `web_backend/task_queue.py`、`orchestrator.py` |
| 识别层 | 视觉流水线 CLI | Stage 1 模块划分、Stage 2 确定性种子框、Stage 3 完整性恢复 | `qwen_module_fai_pipeline.py`、`stage1_module_detector.py`、`spire_fai_markers.py` |
| 抽取层 | 单 worker 优先队列 | 截图 → 检验字段，版本号 + SHA-256 乐观锁防覆盖 | `web_backend/extraction.py` |
| 持久层 | SQLite (WAL) + 文件系统 | 任务/记录/进度/截图版本 + `web_data/` 原始产物 | `web_backend/store.py` |
| 观测层 | Prometheus + Grafana + JSON 日志 | 指标、单行结构化日志 | `metrics.py`、`logging_config.py`、`monitoring/` |

---

## 3. 技术栈

| 领域 | 选型 | 说明 |
| :--- | :--- | :--- |
| 后端语言/运行时 | Python 3.11（Docker `python:3.11-slim`） | `PYTHONPATH=/app` |
| Web 框架 | FastAPI ≥0.116 + Uvicorn ≥0.35 | 单进程单 worker |
| 前端 | Next.js 16.2.6 + React 19.2.6 + TypeScript 5.9 | 生产镜像走 `vinext`（Vite 8）构建；本地 `next dev --webpack` |
| 样式 | Tailwind CSS 4 | `@tailwindcss/postcss` |
| PDF 渲染 | Poppler `pdftoppm -png -cropbox` | 系统包 `poppler-utils`，默认 DPI 180 |
| PDF 文字层 | **PyMuPDF (`fitz`) ≥1.24** | 提取 FAI/SPC 坐标，处理页面旋转与 CropBox 映射，输出 `schema_version=2` |
| 图像处理 | Pillow ≥10.4、numpy、opencv-python-headless | 扩框、观察图、截图裁切 |
| 模型调用 | `openai` Python SDK ≥2,<3 | OpenAI-compatible Chat Completions |
| 持久化 | SQLite（`sqlite3`，WAL 模式） | 无 ORM，手写 SQL + 轻量迁移 |
| 导出 | openpyxl ≥3.1 | 内嵌截图到 xlsx |
| 监控 | prometheus-client、Prometheus v3.4.2、Grafana 11.6.2 | Compose `monitoring` profile |
| 网关 | nginx:stable-alpine | — |

> 历史遗留：`spire_fai_markers.py` 及其日志名 `spire_extraction.log`、参数 `--spire-markers` 保留 `spire` 前缀，**实际底层已是 PyMuPDF**；`fai_xray.py`（旧 CPU OCR+OpenCV 方案）与 `web/`（旧 `.next` 缓存）为未清理残留，不在主链路。

---

## 4. 运行时与并发模型

### 4.1 进程/线程结构

```
uvicorn（1 个进程，1 个 worker）
├── FastAPI 事件循环（API 请求、SSE 日志、Excel 导出）
├── TaskQueue 守护线程 "pdf-scheduler"      ← 文件锁 web_data/scheduler.lock
│   └── 串行消费 SQLite 队列：同一时刻只跑 1 个 PDF
├── Orchestrator（在调度线程内同步执行）
│   ├── Stage 1 执行器（ThreadPoolExecutor，与 Stage 3 并发）
│   ├── 子进程：qwen_module_fai_pipeline.py（每页一个，负责 Stage 2 + Stage 3）
│   ├── 子进程：spire_fai_markers.py（每份 PDF 一次）
│   └── 子进程：pdftoppm（逐页渲染）
└── 抽取 worker 守护线程（单线程，PriorityQueue）  ← 全局唯一
```

**关键约束**：`TaskQueue.start()` 用 `fcntl.flock(LOCK_EX | LOCK_NB)` 抢 `web_data/scheduler.lock`，抢不到直接抛 `RuntimeError("已有 PDF 调度器运行；请使用单个后端进程")`。因此**不能用 `--workers N` 或多后端实例水平扩展**，指标也是进程内状态。

### 4.2 并发与推进规则

- 页面级并行：Stage 1（模块划分）与 Stage 3（完整性恢复）**同时**开跑，互不阻塞。
- 翻页规则：**本页全部 Stage 3 结束即推进下一页**，不等待 Stage 1，也不等待字段抽取。
- 字段抽取：截图一入库立即入队，抽取与后续页识别重叠进行。
- 取消：`POST /cancel` 原子更新状态 → 终止子进程组（`os.killpg`）→ 清空排队抽取 → 迟到结果被 `ensure_active` / 版本校验拦截，已生成数据保留。

---

## 5. 核心流水线

### 5.1 端到端阶段

| 阶段 | 触发时机 | 是否调模型 | 产物 |
| :--- | :--- | :--- | :--- |
| 上传 & 去重 | `POST /api/runs` | 否 | `source.pdf`、`pdf_sha256`；命中历史则直接恢复 |
| 预处理-渲染 | 每份 PDF 一次 | 否 | `pages/page-N.png` |
| 预处理-标记抽取 | 每份 PDF 一次 | 否 | `spire_markers.json`（`schema_version=2`）、`spire_extraction.log` |
| **Stage 1** 模块划分 | 每页，后台并发 | **是** | 模块框列表 → `stage1_complete` 事件 |
| **Stage 2** 种子框 | 每页，逐模块 | 否（纯几何规则） | 初始框（边长 `max(10 × D, 页面短边 × 12%)`） |
| **Stage 3** 完整性恢复 | 每页，逐候选 | **是** | 最终截图 + `ui_events.jsonl` |
| 字段抽取 | 截图入库后立刻 | **是** | 检验字段落库 |
| 导出 | 用户点导出 | 否 | `export.xlsx` |

### 5.2 几何规则细节

- **Stage 2 种子框**：以 FAI 标记中心为中心，边长 `max(10 × D, 页面短边 × 0.12)`（`D` = 标记包围框较长边）；仅按页面边界裁切，**允许跨模块**；按位置去重，同编号不同位置保留；缺编号/重叠编号冲突留待人工核查。
- **模块归属**：截图与模块按 FAI 中心匹配，重叠时取**面积最小**的模块；未覆盖的 FAI 归入整页兜底模块；兼容"模块先到"与"截图先到"两种顺序且不重复触发抽取。
- **Stage 3 扩框**：观察图四边各扩 50%，最长边限 2400 px；按模型指令**单轮扩边 25%，最多 6 轮**；请求显式关闭 thinking，默认温度 `0.1`、输出上限 `2048`；未确认完整的截图保留并标为待审核。
- **无文字层 / 抽取失败**：明确报错（不静默降级）；没有有效 FAI 的页面直接跳过 Stage 1/3。
- CLI 可用 `--seed-marker-scale`、`--seed-min-page-fraction` 覆盖上述两个系数，Web 流程用默认值。

### 5.3 字段抽取

- 模型链路：`CLAW_VIEW_EXTRACTION_ENDPOINT/MODEL` → 回退 `CLAW_VIEW_ENDPOINT/MODEL`；`CLAW_VIEW_EXTRACTION_TIMEOUT` 默认 180 s。
- Prompt 版本：`inspection-crop-v7-nonthinking-examples`（`extraction.py:33`），JSON mode 输出。
- 抽取字段：`fai`、`spc`、`description`、`nominal`、`usl`、`lsl`、`hundred_percent`、`dc`、`points`。
- 规则：普通尺寸的有符号偏差按上下限拆分；几何公差归入 `usl`；`Project/Revision/Author/Date` 改为**纯人工填写**。
- 防覆盖：写回前校验 `crop_version` + `crop_sha256`，并跳过 `user_edited_fields` 中的人工编辑字段；人工重截/手工新增的记录走 `priority=True` 插队。

### 5.4 事件协议

子进程通过 **JSONL** 追加事件，后端按文件 offset 增量消费（`consume_new_events`）：

| 事件 | 作用 |
| :--- | :--- |
| `stage1_complete` | 写入 Stage 1 模块列表（`page_progress.stage1_modules`），尝试匹配已到达截图 |
| `stage2_module_started` | 推进 `runs.current_module`，记录运行日志 |
| `stage2_module_complete` | 写入 `stage2_modules` 进度与有效 cluster 数 |
| `refinement_started` / `refinement_round` / `refinement_finished` | 更新 `active_refinements`，供前端实时展示 Stage 3 扩框过程 |
| `refined_crop_ready` | **核心事件**：`upsert_refined_record` 落库截图记录 → `on_record_ready` 提交抽取队列 |

> 事件名以 `web_backend/orchestrator.py::consume_new_events` 的分支为准；新增事件类型必须同时更新该消费端。消费过程每读一行都调用 `ensure_active`，任务被取消时立即抛 `RunCancelled` 中断。

---

## 6. 数据模型

### 6.1 SQLite（`web_data/claw_view.sqlite3`，WAL）

| 表 | 主键 | 作用 |
| :--- | :--- | :--- |
| `runs` | `id` | 任务：`status`、页码进度、PDF SHA-256、文档头元数据（含 `*_user_set` 标记人工填写）、`resume_requested`、`delete_when_done`、`backend_instance_id` |
| `records` | `id`，唯一键 `(run_id, page_index, candidate_key)` | 检验记录：字段值、`model_bbox`/`user_bbox`/`marker_bbox`、截图路径与 `crop_sha256`/`crop_version`、`extraction_status/result/model`、`recovery_status`、`user_edited_fields` |
| `crop_revisions` | 自增 `id` | 人工重截历史（bbox + 截图路径） |
| `page_progress` | `(run_id, page_index)` | 页面尺寸、overview 图、`stage1_modules`、`stage2_modules`（JSON 文本） |
| `active_refinements` | `(run_id, page_index, candidate_key)` | Stage 3 进行中的实时框（供前端实时预览） |

迁移策略：`CREATE TABLE IF NOT EXISTS` + `PRAGMA table_info` 比对后 `ALTER TABLE ADD COLUMN`，无版本号表。

### 6.2 任务状态机

```
queued → rendering → processing → extracting → completed
                                      ├→ partial_failed
                                      ├→ failed
                                      ├→ cancelled        （cancelling → cancelled）
                                      └→ interrupted      （后端中断，可手动续跑）
```

取消状态单独说明：`request_cancellation` 原子地把 `queued` 直接置 `cancelled`、把运行中的置 `cancelling`（并批量把未完成的 `extraction_status` 置 `cancelled`），子进程组退出后再由 `finish_cancellation` 收敛为 `cancelled`。

### 6.3 磁盘布局（`web_data/`，Docker 挂载）

```
web_data/
├── claw_view.sqlite3 (+ -wal/-shm)
├── scheduler.lock
└── runs/<run_id>/
    ├── source.pdf
    ├── spire_markers.json          # schema_version=2
    ├── spire_extraction.log
    ├── pages/page-N.png            # Poppler 渲染
    └── pipeline/page_XXXX/         # 每页流水线产物
        ├── stage2_seed_plan.json   # 种子框、SPC 诊断候选、拒绝原因
        ├── ui_events.jsonl         # 事件流
        ├── module_original.png / spire_marked.png / spire_markers.json / results.json
        └── 最终截图（红框 FAI + 蓝框 SPC，不加文字/编号/配对线）
```

---

## 7. 对外接口

### 7.1 REST API（`web_backend/app.py`）

| 方法 | 路径 | 用途 |
| :--- | :--- | :--- |
| GET | `/api/health` | 健康检查（Compose healthcheck 用） |
| POST | `/api/runs` | 上传 PDF、SHA-256 去重、建任务 |
| GET | `/api/runs/{run_id}` | 任务详情 + 记录 + 日志 |
| POST | `/api/runs/{run_id}/resume` | 手动续跑 |
| POST | `/api/runs/{run_id}/cancel` | 取消（终止进程组、清队列、防迟到写回） |
| DELETE | `/api/runs/{run_id}` | 删除（运行中则标记 `delete_when_done`） |
| PATCH | `/api/runs/{run_id}/metadata` | 文档头元数据（纯人工） |
| PATCH | `/api/runs/{run_id}/records/{record_id}` | 行内编辑字段 |
| PUT | `/api/runs/{run_id}/records/{record_id}/crop` | 人工调框重截（优先级插队） |
| POST | `/api/runs/{run_id}/pages/{page_index}/audit/detect` | 手工框选新增记录（需框内唯一可读 FAI 编号） |
| GET | `/api/runs/{run_id}/pages/{page_index}` | 页面原图 |
| GET | `/api/runs/{run_id}/records/{record_id}/crop` | 记录截图 |
| GET | `/api/runs/{run_id}/progress/{page_index}/overview` | 页面总览图（含 Stage 3 实时框） |
| GET | `/api/runs/{run_id}/progress/{page_index}/modules/{module_index}` | 模块视图 |
| GET | `/api/runs/{run_id}/progress/{page_index}/modules/{module_index}/source` | 模块原图 |
| GET | `/api/runs/{run_id}/export.xlsx` | 导出 Excel（仅含有效截图） |
| GET | `/metrics` | Prometheus 指标（`include_in_schema=False`，Nginx 不转发） |

### 7.2 前端路由

| 路由 | 状态 | 说明 |
| :--- | :--- | :--- |
| `/` | 可用 | 产品首页 |
| `/scan` | 可用 | 核心工作台：上传、轮询、画布复核、表格编辑、导出 |
| `/compare` | 占位 | 版本对比，仅"即将上线" |

前端通过 `NEXT_PUBLIC_CLAW_VIEW_API` 决定 API base（默认同源走 Nginx），当前活动任务 id 存 `localStorage['claw-view.active-run.v1']`。

---

## 8. 部署与配置

### 8.1 三种启动方式

```bash
# 生产（Nginx 入口默认 :3030，由 CLAW_VIEW_FRONTEND_PORT 控制）
docker compose up --build

# 带监控栈（Grafana :3001、Prometheus :9090，均只绑 127.0.0.1）
GRAFANA_ADMIN_PASSWORD=... docker compose --profile monitoring up -d --build

# 本地非 Docker（Uvicorn :8010 + next dev :3030）
python3 run_claw_view.py

# 本地热重载
docker compose -f docker-compose.yml -f docker-compose.dev.yml up
```

### 8.2 环境变量

| 变量 | 作用 |
| :--- | :--- |
| `CLAW_VIEW_ENDPOINT` / `CLAW_VIEW_MODEL` | 主视觉模型服务地址 / 模型名 |
| `CLAW_VIEW_RECOVERY_ENDPOINT` / `CLAW_VIEW_RECOVERY_MODEL` | Stage 3 恢复专用（可分离） |
| `CLAW_VIEW_EXTRACTION_ENDPOINT` / `CLAW_VIEW_EXTRACTION_MODEL` | 字段抽取专用（未设则回退公共配置） |
| `CLAW_VIEW_API_KEY` | 模型服务凭证 |
| `CLAW_VIEW_PROXY_ENABLED` / `CLAW_VIEW_PROXY_URL` | 模型请求是否走代理及代理地址 |
| `CLAW_VIEW_FRONTEND_PORT` | Compose 宿主机入口端口（默认 3030） |
| `CLAW_VIEW_BACKEND_PORT` | 后端监听端口（默认 8010） |
| `CLAW_VIEW_CORS_ORIGINS` | 允许的跨域来源（逗号分隔） |
| `CLAW_VIEW_MAX_PDF_BYTES` | 上传大小上限（默认 256 MB；Nginx 侧 1 GB） |
| `CLAW_VIEW_PDF_DPI` | 渲染 DPI（默认 180） |
| `CLAW_VIEW_EXTRACTION_TIMEOUT` | 单次抽取超时（默认 180 s） |
| `CLAW_VIEW_LOG_LEVEL` | 日志级别（默认 INFO） |
| `NEXT_PUBLIC_CLAW_VIEW_API` | 前端 API base（构建期注入） |

> `.env` 中另见 `MODEL_API_*`、`LOCAL_VLM_*` 等历史变量名，当前主链路只读取上表 `CLAW_VIEW_*` 系列。

### 8.3 镜像构建

- backend：`python:3.11-slim` + `poppler-utils`/`tesseract-ocr`/`libgomp1`，清华镜像源，`CMD uvicorn web_backend.app:app --host 0.0.0.0 --port 8010`。
- frontend：`node:22-bookworm-slim`，`npm ci` + `npm run build`（vinext），`PORT=3030`。
- 单 `Dockerfile` 多 target（`backend` / `frontend`），Compose 用 `target` 选择。

---

## 9. 可观测性

- **日志**：单行 JSON（`logging_config.JsonFormatter`），字段 `timestamp/level/service/event/message` + `request_id/run_id/record_id/stage/page_index/duration_ms/result/status_code/method/route/component/error_type`，异常附 `traceback`（仅文件/行号/函数名）。
- **指标**（`metrics.py`）：`claw_http_requests_total`、`claw_http_request_duration_seconds`、`claw_runs_queued`、`claw_runs_active`、`claw_runs_total`、`claw_run_duration_seconds`、`claw_stage_duration_seconds`、`claw_extraction_queued/active/total/duration_seconds`、`claw_model_requests_total/active/duration_seconds`。
- **监控栈**：`monitoring/prometheus.yml` 抓取 backend；`monitoring/alerts.yml` 已定义告警规则但**未接 Alertmanager 通知渠道**；Grafana 数据源与仪表板以 provisioning 方式预置。

---

## 10. 测试

`tests/`（pytest，外部模型请求全部用离线桩隔离）：

| 文件 | 覆盖点 |
| :--- | :--- |
| `test_spire_markers.py` / `verify_pdf_markers.py` | PyMuPDF 文字层抽取、页面旋转映射、几何去重、真图核查 |
| `test_spire_seed_pipeline.py` | Stage 2 确定性种子框、干净截图、无文字层与异常传播 |
| `test_parallel_pipeline.py` | Stage 1 与 Stage 3 并行、模块先后到达匹配、翻页推进 |
| `test_extraction_priority.py` / `test_extraction_request.py` | 人工截图优先队列、版本防护、字段抽取解析 |
| `test_pdf_restore.py` | 同 PDF SHA-256 恢复、重启中断、续跑复用 |
| `test_cancel.py` | 取消、进程组终止、防迟到写回 |

---

## 11. 已知限制与技术债

1. **单进程硬约束**：SQLite + `scheduler.lock` + 进程内指标，禁止多 worker / 多实例；吞吐上限即单机单 PDF 串行。
2. **`/compare` 未实现**：版本对比仍是占位页。
3. **告警无出口**：Prometheus 规则已就绪，缺 Alertmanager 推送目标。
4. **命名遗留**：`spire_*` 前缀与实际 PyMuPDF 实现不符（含日志名、CLI 参数）。
5. **残留代码**：`fai_xray.py`（旧 OCR 方案）、`web/`（旧构建缓存）未清理。
6. **文档漂移**：`tech_stack.md` 与 `architecture.c4` 的视图描述仍写 Spire.PDF，需同步为 PyMuPDF。
7. **无鉴权**：API 无认证与多租户隔离，默认部署在受控内网/本机。
8. **无迁移框架**：schema 变更靠手写 `ALTER TABLE` 探测，无版本表与回滚。

---

## 12. 阅读路线建议

1. 本文件（30 分钟建立全貌）
2. `developing_stage.md` §3 端到端流水线 + §6 已知限制
3. `architecture.c4` 用 IDE 预览逐层下钻（`index → containers → backendComponents → orchestratorCode / extractionCode → pdfScanFlow`）
4. 代码入口：`web_backend/app.py` → `task_queue.py` → `orchestrator.py` → `qwen_module_fai_pipeline.py` → `extraction.py`
5. 细节规则按需查 `prd.md` / `implement_plan.md`

---

> 维护约定：本文件随架构级改动同步更新；与 `AGENTS.md` 中四份受管文档（`prd.md`、`implement_plan.md`、`developing_stage.md`、`tech_stack.md`）并行维护，不替代它们。
