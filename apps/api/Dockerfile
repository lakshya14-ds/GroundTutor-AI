FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.12.23 /uv /bin/uv
WORKDIR /app
ENV UV_PROJECT_ENVIRONMENT=/opt/venv
ENV E5_ONNX_QUANTIZED=1
ENV MALLOC_ARENA_MAX=2
ENV TOKENIZERS_PARALLELISM=false
ENV OMP_NUM_THREADS=1
ENV OPENBLAS_NUM_THREADS=1
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev
COPY app ./app
COPY scripts/provision_e5_onnx.py ./scripts/provision_e5_onnx.py
RUN /opt/venv/bin/python -m scripts.provision_e5_onnx
CMD ["sh", "-c", "exec /opt/venv/bin/uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
