# Claw View 技术栈

## 架构与部署

- **前端**：React 19、Next.js 16、TypeScript；本地开发使用 Next.js，Docker 生产镜像通过 vinext/Vite 构建和运行。交互使用浏览器 Pointer Events、Canvas 和 CSS。
- **后端**：Python 3.11（Docker）、FastAPI、Uvicorn、`psycopg[binary,pool]`、`PyJWT`；单后端进程由 `CLAW_VIEW_MAX_CONCURRENT_RUNS`（本机 `4`，未配置时为 `1`，已验证 `1～4`）统一控制并发容量 `K`，包含协调线程、K 槽位双存储 PDF 执行池（统一调度中央 PostgreSQL 库与访客本地临时 SQLite 库）、K 路首页 Stage 1/资料池、每份 PDF 显式 1 路 Stage 3 子进程、K 线程公平优先字段抽取池、1 槽低优先级预扫描线程及 1 条独立常驻 PostgreSQL `LISTEN/NOTIFY` 监听线程（客户端模型请求上限 `3K`，PDF/VLM 子进程环境变量采用白名单隔离数据库密码与 JWT 密钥）。
- **网关**：Docker Compose 启动 PostgreSQL（默认 `postgres:15-alpine`，兼容 12～17，可通过 `POSTGRES_IMAGE` 覆盖）、前端、后端和 Nginx；Nginx 对 `/api/runs/*/events` 关闭 `proxy_buffering` 以支持 SSE 实时推送，其余 `/api` 转发到后端、页面转发到前端，默认宿主机入口端口为 3030。
- **持久化**：
  - **中央共享库（PostgreSQL，默认 15，兼容 12～17）**：由 `web_backend/postgres.py` + 版本化纯 SQL 脚本（`postgres_001.sql`，`claw_schema_migrations` 校验与 `pg_advisory_xact_lock` 启动串行迁移，无 ORM/Alembic）管理，保存 `users`、`auth_sessions`、`documents`（全局 `sha256 UNIQUE`、`data_version`、`verification_status`）、`user_documents`（用户独立 History 与个人上传文件名）、`change_logs`（全量人工变更与删行快照）、`runs`（含 `document_id`、`metadata_versions` JSONB、`attempt_id`、`plan_ready`）、`records`（含 `row_version`、`field_versions` JSONB、`user_edited_fields`）、`crop_revisions`、`run_attempts`、`page_progress`、`inspection_points`、`inspection_timing`、`deleted_candidates`、`active_refinements`。
  - **访客与管理员「0度測試」物理隔离存储（本地临时 SQLite）**：访客与开启「0度測試」的管理员上传完全不读写 PostgreSQL（0度測試亦不计算/比对 SHA-256），独立落盘至本地 `web_data/guest_tmp/guest.sqlite3` + `web_data/guest_runs/`，到期由调度器自动清理；中央共享库文档与任务全面禁止从应用层删除。
  - **大体积文件与运维日志存储**：`web_data/runs/` 保存共享 PDF、页面 PNG、FAI 截图、事件与子进程日志；`web_data/logs/ops_runtime.jsonl`（当前活跃小时）与 `web_data/logs/archive/ops_runtime.YYYY-MM-DD-HH[.NNN].jsonl`（历史小时归档）由线程安全 `OpsJsonlHandler` 以 7 天（168 小时 UTC 滑动窗口）周期滚动覆盖持久化脱敏后的结构化 JSONL 运维日志（默认单分片上限 10 MB、总留存体积防爆盘硬顶 500 MB，兼容读取并过期清理旧版 `.1`～`.N` 轮转文件），均随 Docker `./web_data` 卷持久化。
- **认证与实时协同**　支持 URL `?jwt=...`（`PyJWT` 算法白名单验签，兼容无 `exp` 载荷，验签失败明确拒绝不降级）与 URL 查询参数（`username`/`user_name`、`display_name`、`email`、`groups`、`user`）入口。前端换取 `HttpOnly; SameSite=Lax` Cookie 与标签页级 `X-Claw-Context`（图片与 SSE 使用 `?ctx=` 参数），并清除地址栏入口参数。实时协同采用单连接 PostgreSQL `LISTEN/NOTIFY` + FastAPI SSE（200ms 合并节流、25s 心跳）。
- **管理员判定**　`web_backend/auth.py` 对已认证身份统一判定。用户名或 `user` 为 `admin`、`groups` 含独立的 `admin` 标签、命中额外用户或组白名单，任一条件成立即可。组支持 URL 编码的逗号分隔字符串及数组，匹配忽略首尾空格和大小写。JWT 入口仅信任验签后的身份与组。角色在建立会话时确定。
- **界面主题**　首屏优先读取 URL 的有效 `theme=light|dark`，再读取 `localStorage['claw-view.theme.v1']`，默认深色。`POST /api/auth/session` 接收入口主题，验签后的 JWT 主题优先。前端应用会话返回的有效主题，只有手动选择才写入本机偏好。刷新从 `auth_sessions.theme` 或访客签名 Cookie 恢复主题，单独传入有效主题也会更新现有会话。
- **导出**：后端使用 openpyxl 生成带有效截图的 Excel，使用标准库 `zipfile` 流式导出全量截图包（ZIP）。

## 图纸识别

1. Poppler `pdftoppm -cropbox` 将 PDF 转为页面 PNG（最多 2 路并行渲染信号量背压）；**PyMuPDF (`fitz`)** 通过 `spire_fai_markers.py`（保留历史文件名，唯一临时文件原子落盘）从原始 PDF 的文字层提取 FAI/SPC 位置（`schema_version=2`），排队中的 PDF 由低优先级单槽预扫描提前提取并统计预计有效 FAI 点数，正式扫描按 `run_id` 单飞共享缓存（正常每份 PDF 仅提取一次文字层），处理页面旋转与 CropBox 并映射到实际 PNG。标记就绪后、逐页识别开始前，编排层复用同一去重与有效性规则一次性预统计全图有效检验点总数，写入数据库用于进度与分段剩余时间估算。
2. Stage 1 保留调用视觉模型划分模块的能力，但 Web 编排层仅对第 1 页（`page_index == 1`）执行一次（不同 PDF 共享 K 容量首页池），同一后台线程在首次分区后或续跑复用旧模块时，通过 `web_backend/page1_layout.py` 启动独立可取消子进程隔离运行 PyMuPDF，利用组合表头、矢量表格边界与连续版本及日期位置，映射至 Poppler 页面 PNG 裁出 `metadata_revision.png` 和 `metadata_title.png`。各自缺失时回退 Stage 1 对应切片，排除整页兜底图。随后独立开启 `enable_thinking: True` 发起单次多图抽取以自动填充 `Project / Revision / Author / Date`（第 2 页及以后不再调用 Stage 1；全部页面宽高在渲染后预登记至 `page_progress`）。Stage 2 固定使用 `spire_fai_markers.py` 的规则生成初始框，不调用模型，也没有模式切换或分块模型重试。没有有效 FAI 的页面直接跳过 Stage 3；无文字层或提取失败时明确报错。
3. 初始框以 FAI 标记中心为中心，边长为 `max(10 × D, 页面短边 × 0.12)`，`D` 为文字层标记包围框的较长边。只按页面边界裁切，允许超出 module。按位置去重，同编号不同位置保留；缺编号或重叠编号冲突时留待人工核查。重叠模块只选择面积最小的一个归属，模块外的 FAI 使用整页兜底模块。
4. Stage 3 Web 编排层显式传入 `--recovery-workers 1`（每份 PDF 最多 1 路并发），并在 `--seeds-only` 复用已解码整页原图与零拷贝 RGB 保存以控制 4 并发内存峰值；继续由模型判断尺寸、引线、物理目标是否完整。请求明确关闭 thinking，默认温度 0.1、输出上限 2048，与历史 Qwen 27B 直接判断设置一致。观察图取当前框四边各扩 50%，最长边限制 2400 像素，按模型指定方向每次扩 25%，最多 6 轮。未确认完整的截图保留并标为待审核。邻近 SPC 只作为诊断候选，最终字段仍从截图提取。
5. 流水线通过 JSONL 发布事件，后端消费事件并创建记录。Pillow 用于图片、截图和人工重截。手动新增通过 `POST .../audit/detect` 先保存截图与记录，再优先提交字段抽取，不调用 Stage 2 模型。唯一有效 FAI 沿用 PyMuPDF 的编号与红框。其余选区使用原图及 `inspection-manual-unmarked-v2-spc-letters` 提示词，由同一视觉模型判断目标是否明确，歧义时保留待审核行。
6. 字段抽取 K 线程公平优先队列对截图调用视觉模型（人工 FIFO 优先，自动任务在 `K=1` 时 FIFO、`K>1` 时按 PDF 轮转公平领取，按 `(run_id, record_id, crop_version)` 精确取消旧版本），使用 JSON mode、截图 SHA-256/版本和人工编辑标记保护结果；自动检验点首次有效写回时在同事务内推进完成数、按首行与每 10 个完成点校准单点均速并写入 `run_attempts` 样本，由 `web_backend/queue_estimator.py` 以 K 槽位最小堆估算排队等待时间。`Project / Revision / Author / Date` 由首页修订表与标题栏切片开启 `thinking` 单次多图自动抽取回填（`page1-metadata-v2-revision-rows`，支持同一记录内换行署名及日期），记录切片来源与缺失字段，仍支持人工随时编辑并通过 `*_user_set` 锁保护不被覆盖。
7. 模型由外部 OpenAI-compatible Chat Completions 服务提供；模型权重和服务本身不包含在本仓库。

人工记录的 `is_manual` 由初始截图所在的 `manual_crops/` 目录判定，重截与历史切换不改变来源。`POST /api/runs/{run_id}/records/{record_id}/extraction/retry` 复用优先队列对失败或待审核的人工记录重新识别，在数据库事务中校验截图版本和状态，不重启 PDF 流水线。沿用现有模型服务和识别参数。

每页保存 `stage2_seed_plan.json`，包含初始框、SPC 诊断候选及拒绝原因。每个 Stage 2 模块保存 `module_original.png`、`spire_marked.png`、`spire_markers.json` 和 `results.json`。预览只增加红色 FAI 框和蓝色 SPC 框，不加文字、编号或配对线。crop2、Stage 3 观察图和最终截图继续从干净原图生成。PyMuPDF 标记提取子进程支持现有任务取消机制；运行日志为任务目录下的 `spire_extraction.log`（保留历史文件名）。页面异常会进入任务错误信息，不会标为成功完成。

命令行可用 `--seed-marker-scale` 和 `--seed-min-page-fraction` 调整几何参数，默认分别为 `10` 和 `0.12`；Web 流程使用此默认值。

## 任务取消

扫描页通过 `POST /api/runs/{run_id}/cancel` 请求取消。若为多人共享运行中的正式任务（未带 `?force=true`），后端返回 `detached` 不中断后台为他人继续处理的任务，当前点击用户的前端页签立即进入本地「已暫停」态（停止轮询与 SSE，点击「繼續處理」可无缝恢复同步）；仅本人使用或本地临时任务（访客 / 0度測試）时，后端原子更新数据库状态，停止 PDF 渲染或视觉流水线进程组，取消排队的字段抽取并阻止迟到结果写回；已生成的数据保留。已发送的模型请求不保证在外部服务端停止。

## 配置和启动

- Compose 从项目根目录 `.env` 读取配置；使用 `docker compose up --build` 启动（自动拉起默认 `postgres:15-alpine` 服务并等待健康检查就绪）。
- `CLAW_VIEW_DATABASE_URL`：中央共享库 PostgreSQL 连接串（Compose 中默认指向内置 `postgres` 服务，可由 `.env` 覆盖；本地非 Docker 运行时未设置则仅启用物理隔离访客模式，可先 `docker compose up -d postgres` 再配置该变量启用完整共享库与 History）。
- `CLAW_VIEW_DB_POOL_MIN` / `CLAW_VIEW_DB_POOL_MAX`：PostgreSQL 连接池最小/最大连接数（默认 `2` / `15`）。
- `CLAW_VIEW_JWT_SECRET` / `CLAW_VIEW_JWT_ALGORITHM` / `CLAW_VIEW_JWT_REQUIRE_EXP` / `CLAW_VIEW_JWT_ISSUER` / `CLAW_VIEW_JWT_AUDIENCE`：JWT 验签密钥与校验选项（默认算法 `HS256`、`REQUIRE_EXP=false` 兼容无 `exp` 载荷）。
- `CLAW_VIEW_ALLOW_QUERY_AUTH` / `CLAW_VIEW_TRUSTED_UPSTREAMS` / `CLAW_VIEW_ADMIN_USERS` / `CLAW_VIEW_ADMIN_GROUPS` / `CLAW_VIEW_SESSION_TTL_SECONDS` / `CLAW_VIEW_GUEST_TTL_SECONDS` / `CLAW_VIEW_COOKIE_SECURE`：URL 查询参数入口开关、可信上游过滤、额外管理员白名单、会话有效期与安全 Cookie 控制。
- `POSTGRES_IMAGE` / `POSTGRES_DB` / `POSTGRES_USER` / `POSTGRES_PASSWORD` / `POSTGRES_PORT`：Docker Compose 内置 PostgreSQL 服务配置（默认镜像 `postgres:15-alpine`，兼容官方 `postgres:12`～`17`；宿主机默认监听 `127.0.0.1:3034`）。
- `CLAW_VIEW_MAX_CONCURRENT_RUNS`：唯一并发控制参数（正整数，未配置时为 `1`，已验证 `1～4`，客户端模型并发上限自动为 `3K`）。本机根目录 `.env` 设置为 `4`，对应 4 份 PDF 和最多 12 个客户端模型请求。`.env` 由 Git 忽略，其他部署环境单独配置。修改后在 Docker 下需执行 `docker compose up -d --no-deps --force-recreate backend` 重建容器以刷新环境变量（单独 `docker compose restart` 不会重载 `.env`），本地运行重启 `run_claw_view.py` 即可。
- `CLAW_VIEW_ENDPOINT`、`CLAW_VIEW_MODEL`：视觉模型服务地址和模型名。
- `CLAW_VIEW_RECOVERY_ENDPOINT`、`CLAW_VIEW_RECOVERY_MODEL`：可分别指定截图恢复服务和模型。
- `CLAW_VIEW_EXTRACTION_ENDPOINT`、`CLAW_VIEW_EXTRACTION_MODEL`：可分别指定字段提取服务和模型，未指定时回退公共配置。
- `CLAW_VIEW_API_KEY`：模型服务凭证；`CLAW_VIEW_PROXY_ENABLED` / `CLAW_VIEW_PROXY_URL` 控制模型请求代理。
- `CLAW_VIEW_OPS_LOG_ENABLED` / `CLAW_VIEW_OPS_LOG_PATH` / `CLAW_VIEW_OPS_LOG_RETENTION_DAYS` / `CLAW_VIEW_OPS_LOG_MAX_BYTES` / `CLAW_VIEW_OPS_LOG_MAX_TOTAL_BYTES`：运维 JSONL 日志持久化开关、活跃文件路径（默认 `web_data/logs/ops_runtime.jsonl`，历史小时归档至同目录 `archive/`）、滚动保留天数（默认 `7`，按 `7×24` 小时 UTC 窗口覆盖淘汰）、单分片体积上限（默认 10 MB）与总留存体积防爆盘硬顶（默认 500 MB）；旧参数 `CLAW_VIEW_OPS_LOG_BACKUP_COUNT` 不再作为主保留条件，遗留 `.1`～`.N` 文件将按 7 天周期自动清理。
- `CLAW_VIEW_FRONTEND_PORT` 控制 Compose 的宿主机入口端口；本地非 Docker 开发可使用 `python3 run_claw_view.py`。

详细业务规则、状态及验收见 `prd.md` 与 `implement_plan.md`；Python 依赖见 `web_backend/requirements.txt`，前端依赖见 `web_frontend/package.json`。
