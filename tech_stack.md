# Claw View 技术栈

## 架构与部署

- **前端**：React 19、Next.js 16、TypeScript；本地开发使用 Next.js，Docker 生产镜像通过 vinext/Vite 构建和运行。交互使用浏览器 Pointer Events、Canvas 和 CSS。
- **后端**：Python 3.11（Docker）、FastAPI、Uvicorn；异步扫描由后台线程编排，逐页启动 Python 视觉流水线子进程。
- **网关**：Docker Compose 启动前端、后端和 Nginx；Nginx 将 `/api` 转发到后端，其余请求转发到前端。默认宿主机入口端口为 3030。
- **持久化**：SQLite（Python `sqlite3`、WAL）保存任务、进度、检验记录及截图版本；`web_data/` 保存 PDF、页面图、截图、事件和日志，Docker 挂载此目录。
- **导出**：后端使用 openpyxl 生成带有效截图的 Excel。

## 图纸识别

1. Poppler `pdftoppm` 将 PDF 转为页面 PNG。
2. `spire_fai_markers.py` 使用 Spire.PDF 从原始 PDF 的文字层提取 FAI/SPC 位置，每份 PDF 提取一次。页面按 CropBox 渲染；标记坐标处理页面旋转并映射到实际 PNG、模块及重叠分块。Stage 2 输入为模块原图加红色 FAI 框和蓝色 SPC 框，不增加文字、编号、配对线或 OCR X-ray 标记。提取失败或无文字层时使用原始模块图并记录回退原因。
3. 流水线通过 JSONL 发布事件；后端消费事件并创建记录。Pillow 用于图片、截图和人工重截。
4. 字段抽取线程池对有效截图调用视觉模型，使用 JSON mode、截图 SHA-256/版本和人工编辑标记保护结果。
5. 模型由外部 OpenAI-compatible Chat Completions 服务提供；模型权重和服务本身不包含在本仓库。

每个 Stage 2 模块保存 `module_original.png`、`model_input.png` 和 `spire_markers.json`，便于核对实际模型输入。大模块还在 `tiles/tile_XX/stage2_fai/module_XXX/` 保存各分块的实际输入。crop2、Stage 3 观察图和最终截图继续从干净原图生成。Spire 提取子进程支持现有任务取消机制；运行日志为任务目录下的 `spire_extraction.log`。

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
