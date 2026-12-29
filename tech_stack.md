# Claw View 技术栈

## 架构与部署

- **前端**：React 19、Next.js 16、TypeScript；本地开发使用 Next.js，Docker 生产镜像通过 vinext/Vite 构建和运行。交互使用浏览器 Pointer Events、Canvas 和 CSS。
- **后端**：Python 3.11（Docker）、FastAPI、Uvicorn；异步扫描由后台线程编排，逐页启动 Python 视觉流水线子进程。
- **网关**：Docker Compose 启动前端、后端和 Nginx；Nginx 将 `/api` 转发到后端，其余请求转发到前端。默认宿主机入口端口为 3030。
- **持久化**：SQLite（Python `sqlite3`、WAL）保存任务、页面进度、检验记录、截图版本、已删自动候选墓碑（`deleted_candidates`，防续跑复活）以及全图有效检验点进度与耗时采样状态（`inspection_points`、`inspection_timing`）；`web_data/` 保存 PDF、页面图、截图、事件和日志，Docker 挂载此目录。
- **导出**：后端使用 openpyxl 生成带有效截图的 Excel，使用标准库 `zipfile` 流式导出全量截图包（ZIP）。

## 图纸识别

1. Poppler `pdftoppm -cropbox` 将 PDF 转为页面 PNG；**PyMuPDF (`fitz`)** 通过 `spire_fai_markers.py`（保留历史文件名）从原始 PDF 的文字层提取 FAI/SPC 位置（`schema_version=2`），每份 PDF 提取一次，处理页面旋转与 CropBox 并映射到实际 PNG。标记就绪后、逐页识别开始前，编排层复用同一去重与有效性规则一次性预统计全图有效检验点总数，写入 SQLite 用于进度与分段剩余时间估算。
2. Stage 1 保留调用视觉模型划分模块的能力，但 Web 编排层仅对第 1 页（`page_index == 1`）执行一次，同一后台线程在首次分区后或续跑复用旧模块时，由 `web_backend/page1_layout.py` 单独读取原 PDF 首页，利用 PyMuPDF 组合表头、矢量表格边界与连续版本及日期位置，映射至 Poppler 页面 PNG 裁出 `metadata_revision.png` 和 `metadata_title.png`。各自缺失时回退 Stage 1 对应切片，排除整页兜底图。随后独立开启 `enable_thinking: True` 发起单次多图抽取以自动填充 `Project / Revision / Author / Date`（第 2 页及以后不再调用 Stage 1；全部页面宽高在渲染后预登记至 `page_progress`）。Stage 2 固定使用 `spire_fai_markers.py` 的规则生成初始框，不调用模型，也没有模式切换或分块模型重试。没有有效 FAI 的页面直接跳过 Stage 3；无文字层或提取失败时明确报错。
3. 初始框以 FAI 标记中心为中心，边长为 `max(10 × D, 页面短边 × 0.12)`，`D` 为文字层标记包围框的较长边。只按页面边界裁切，允许超出 module。按位置去重，同编号不同位置保留；缺编号或重叠编号冲突时留待人工核查。重叠模块只选择面积最小的一个归属，模块外的 FAI 使用整页兜底模块。
4. Stage 3 继续由模型判断尺寸、引线、物理目标是否完整。请求明确关闭 thinking，默认温度 0.1、输出上限 2048，与历史 Qwen 27B 直接判断设置一致。观察图取当前框四边各扩 50%，最长边限制 2400 像素，按模型指定方向每次扩 25%，最多 6 轮。未确认完整的截图保留并标为待审核。邻近 SPC 只作为诊断候选，最终字段仍从截图提取。
5. 流水线通过 JSONL 发布事件，后端消费事件并创建记录。Pillow 用于图片、截图和人工重截。手动新增通过 `POST .../audit/detect` 先保存截图与记录，再优先提交字段抽取，不调用 Stage 2 模型。唯一有效 FAI 沿用 PyMuPDF 的编号与红框。其余选区使用原图及 `inspection-manual-unmarked-v1` 提示词，由同一视觉模型判断目标是否明确，歧义时保留待审核行。
6. 字段抽取优先队列对截图调用视觉模型，使用 JSON mode、截图 SHA-256/版本和人工编辑标记保护结果；自动检验点首次有效写回时在同事务内推进完成数并按首行与每 10 个完成点校准单点均速。`Project / Revision / Author / Date` 由首页修订表与标题栏切片开启 `thinking` 单次多图自动抽取回填（`page1-metadata-v2-revision-rows`，支持同一记录内换行署名及日期），记录切片来源与缺失字段，仍支持人工随时编辑并通过 `*_user_set` 锁保护不被覆盖。
7. 模型由外部 OpenAI-compatible Chat Completions 服务提供；模型权重和服务本身不包含在本仓库。

人工记录的 `is_manual` 由初始截图所在的 `manual_crops/` 目录判定，重截与历史切换不改变来源。`POST /api/runs/{run_id}/records/{record_id}/extraction/retry` 复用优先队列对失败或待审核的人工记录重新识别，在 SQLite 事务中校验截图版本和状态，不重启 PDF 流水线。沿用现有表结构、模型服务和环境变量。

每页保存 `stage2_seed_plan.json`，包含初始框、SPC 诊断候选及拒绝原因。每个 Stage 2 模块保存 `module_original.png`、`spire_marked.png`、`spire_markers.json` 和 `results.json`。预览只增加红色 FAI 框和蓝色 SPC 框，不加文字、编号或配对线。crop2、Stage 3 观察图和最终截图继续从干净原图生成。PyMuPDF 标记提取子进程支持现有任务取消机制；运行日志为任务目录下的 `spire_extraction.log`（保留历史文件名）。页面异常会进入任务错误信息，不会标为成功完成。

命令行可用 `--seed-marker-scale` 和 `--seed-min-page-fraction` 调整几何参数，默认分别为 `10` 和 `0.12`；Web 流程使用此默认值。

## 任务取消

扫描页通过 `POST /api/runs/{run_id}/cancel` 请求取消。后端原子更新 SQLite 状态，停止 PDF 渲染或视觉流水线进程组，取消排队的字段抽取并阻止迟到结果写回；已生成的数据保留。已发送的模型请求不保证在外部服务端停止。

## 配置和启动

- Compose 从项目根目录 `.env` 读取配置；使用 `docker compose up --build` 启动。
- `CLAW_VIEW_ENDPOINT`、`CLAW_VIEW_MODEL`：视觉模型服务地址和模型名。
- `CLAW_VIEW_RECOVERY_ENDPOINT`、`CLAW_VIEW_RECOVERY_MODEL`：可分别指定截图恢复服务和模型。
- `CLAW_VIEW_EXTRACTION_ENDPOINT`、`CLAW_VIEW_EXTRACTION_MODEL`：可分别指定字段提取服务和模型，未指定时回退公共配置。
- `CLAW_VIEW_API_KEY`：模型服务凭证；`CLAW_VIEW_PROXY_ENABLED` / `CLAW_VIEW_PROXY_URL` 控制模型请求代理。
- `CLAW_VIEW_FRONTEND_PORT` 控制 Compose 的宿主机入口端口；本地非 Docker 开发可使用 `python3 run_claw_view.py`。

详细业务规则、状态及验收见 `prd.md` 与 `implement_plan.md`；Python 依赖见 `web_backend/requirements.txt`，前端依赖见 `web_frontend/package.json`。
