# Rizq Cloud hub: standard library only, so the image is just Python + the app files.
# Build from the repository root:   docker build -f deploy/cloud/Dockerfile -t rizq-cloud .
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    RIZQ_CLOUD_DIR=/data RIZQ_CLOUD_HOST=0.0.0.0 PORT=8080

WORKDIR /app
# Only what the hub serves or runs: the cashier, the agent package, the cloud pages.
# Fixtures, tests, results and any local data stay out of the image.
COPY rizq-pos/index.html rizq-pos/favicon.svg rizq-pos/icons.svg rizq-pos/sql-wasm.wasm rizq-pos/
COPY rizq-pos/assets/ rizq-pos/assets/
COPY agent/runtime/rizq_agent/ agent/runtime/rizq_agent/
COPY agent/runtime/cloud/ agent/runtime/cloud/
COPY agent/runtime/web/pos-cloud.js agent/runtime/web/pos-cloud.js

RUN rm -f rizq-pos/assets/*.bak \
 && useradd --system --uid 10001 --home /data rizq \
 && mkdir -p /data && chown rizq /data
USER rizq
VOLUME ["/data"]
EXPOSE 8080
WORKDIR /app/agent/runtime
HEALTHCHECK --interval=30s --timeout=3s CMD python3 -c "import urllib.request,os;urllib.request.urlopen('http://127.0.0.1:'+os.environ.get('PORT','8080')+'/cloud/api/health',timeout=2)"
CMD ["python3", "-m", "rizq_agent", "cloud", "serve"]
