# 日志与性能监控

## 应用日志与 ELK

后端使用 Python `logging` 输出单行 JSON 到标准输出，包含 UTC 时间、级别、事件、请求 ID、任务 ID、路由、状态码和耗时等字段。Docker Compose 使用轮转的 `json-file` 日志驱动；可通过 `docker compose logs -f backend` 查看，也可让 Filebeat、Fluent Bit 或 Logstash 读取 Docker 容器日志并发送到 Elasticsearch/Kibana。日志不会记录模型请求正文。

PDF 原始流水线输出仍写入每个任务目录的 `pipeline.log`，作为更详细的本地诊断记录。

## Prometheus 与 Grafana

后端 `/metrics` 暴露请求数、HTTP 延迟、HTTP 5xx、SQLite PDF 队列长度、活动任务、任务耗时、阶段耗时、字段提取队列/耗时和模型请求指标。Prometheus 每 15 秒抓取一次，Grafana 自动配置 Prometheus 数据源和 Claw View 仪表板。

```sh
GRAFANA_ADMIN_PASSWORD='设置一个本机密码' docker compose --profile monitoring up -d --build
```

- Grafana：`http://127.0.0.1:3001`，默认用户名 `admin`。
- Prometheus：`http://127.0.0.1:9090`。
- 后端 metrics 端点只在 Docker 网络中暴露，Nginx 不转发 `/metrics`。
- 指标是单后端进程内数据；不要通过增加 Uvicorn worker 或后端副本来扩展此 SQLite 单 worker 队列。

Prometheus 保存 15 天数据。当前配置提供 Prometheus 告警规则，但没有配置 Alertmanager 通知目标。
