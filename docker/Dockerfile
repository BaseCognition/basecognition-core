# BaseCognition Core: local API/worker image (non-root). Build from the repository root:
#   docker build -f docker/Dockerfile -t basecognition-core:0.1.0 .
FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.5.11 /uv /usr/local/bin/uv
WORKDIR /src
COPY pyproject.toml uv.lock README.md LICENSE NOTICE ./
COPY src ./src
COPY registry ./registry
RUN uv build --wheel --out-dir /wheels

FROM python:3.12-slim
RUN useradd --create-home --uid 10001 basecognition
COPY --from=build /wheels /wheels
RUN pip install --no-cache-dir "$(ls /wheels/*.whl)[api,postgres,mcp]" && rm -rf /wheels
USER basecognition
WORKDIR /home/basecognition
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
EXPOSE 8787
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8787/healthz').status == 200 else 1)"
ENTRYPOINT ["basecognition"]
CMD ["serve", "--config", "/config/basecognition.yaml", "--host", "0.0.0.0"]
