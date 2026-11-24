# Backend image: API, PDF rendering, and the FAI recognition pipeline.
FROM python:3.11-slim AS backend

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app

WORKDIR /app

RUN sed -i 's|http://deb.debian.org/debian|https://mirrors.tuna.tsinghua.edu.cn/debian|g' /etc/apt/sources.list.d/debian.sources \
    && apt-get update \
    && apt-get install -y --no-install-recommends \
        libgomp1 \
        poppler-utils \
        tesseract-ocr \
    && rm -rf /var/lib/apt/lists/*

COPY web_backend/requirements.txt /app/web_backend/requirements.txt
RUN pip install --no-cache-dir --index-url https://mirrors.tuna.tsinghua.edu.cn/pypi/web/simple --upgrade pip \
    && pip install --no-cache-dir --index-url https://mirrors.tuna.tsinghua.edu.cn/pypi/web/simple -r /app/web_backend/requirements.txt

COPY web_backend /app/web_backend
COPY qwen_module_fai_pipeline.py qwen_fai_cluster_detector.py fai_xray.py stage1_module_detector.py spire_fai_markers.py /app/

RUN mkdir -p /app/web_data

EXPOSE 8010

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8010/api/health', timeout=3)" || exit 1

CMD ["uvicorn", "web_backend.app:app", "--host", "0.0.0.0", "--port", "8010"]


# Frontend image: build and run the existing vinext production app.
FROM node:22-bookworm-slim AS frontend

WORKDIR /app

COPY web_frontend/package.json web_frontend/package-lock.json ./
RUN npm ci \
    --registry=https://repo.huaweicloud.com/repository/npm/ \
    --replace-registry-host=always

COPY web_frontend/ ./

ARG NEXT_PUBLIC_CLAW_VIEW_API=
ENV NEXT_PUBLIC_CLAW_VIEW_API=${NEXT_PUBLIC_CLAW_VIEW_API} \
    HOST=0.0.0.0 \
    PORT=3030

RUN npm run build

EXPOSE 3030

CMD ["npm", "run", "start", "--", "--hostname", "0.0.0.0", "--port", "3030"]
