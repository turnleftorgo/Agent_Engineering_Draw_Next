"""Prometheus metrics for this single backend process."""
from prometheus_client import Counter, Gauge, Histogram

HTTP_REQUESTS = Counter("claw_http_requests_total", "HTTP requests", ["method", "route", "status"])
HTTP_DURATION = Histogram("claw_http_request_duration_seconds", "HTTP request duration", ["method", "route"])
RUNS_QUEUED = Gauge("claw_runs_queued", "PDF jobs waiting in SQLite")
RUNS_ACTIVE = Gauge("claw_runs_active", "PDF jobs currently executing")
RUNS_TOTAL = Counter("claw_runs_total", "PDF jobs finished", ["result"])
RUN_DURATION = Histogram("claw_run_duration_seconds", "PDF job duration", buckets=(1, 5, 15, 30, 60, 120, 300, 600, 1800, 3600))
STAGE_DURATION = Histogram("claw_stage_duration_seconds", "PDF stage duration", ["stage"], buckets=(1, 5, 15, 30, 60, 120, 300, 600, 1800))
EXTRACTION_QUEUED = Gauge("claw_extraction_queued", "Field extraction jobs queued in the executor")
EXTRACTION_ACTIVE = Gauge("claw_extraction_active", "Field extraction jobs executing")
EXTRACTION_TOTAL = Counter("claw_extraction_total", "Field extraction jobs finished", ["result"])
EXTRACTION_DURATION = Histogram("claw_extraction_duration_seconds", "Field extraction duration", buckets=(1, 5, 15, 30, 60, 120, 180, 300))
MODEL_REQUESTS = Counter("claw_model_requests_total", "Instrumented model requests", ["stage", "result"])
MODEL_ACTIVE = Gauge("claw_model_requests_active", "Instrumented model requests executing", ["stage"])
MODEL_DURATION = Histogram("claw_model_request_duration_seconds", "Instrumented model request duration", ["stage"], buckets=(1, 5, 15, 30, 60, 120, 300, 600))
