# One image definition for the API and the UI; the extras decide what is installed:
#   api: --extra api --extra index  (FastAPI + bge-m3/reranker on CPU-only torch)
#   ui:  --extra ui                 (Streamlit + httpx, no torch)
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.8 /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1

WORKDIR /app
ARG EXTRAS="--extra api --extra index"

# dependencies first: this layer is reused while only the source code changes
COPY pyproject.toml uv.lock README.md ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-project $EXTRAS

COPY src ./src
COPY configs ./configs
COPY app ./app
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev $EXTRAS

# data/ (index, docstore, manifest, traces) is mounted at run time, never baked in
EXPOSE 8000 8501
CMD ["uvicorn", "mifid_compass.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
