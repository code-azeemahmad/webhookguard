# WebhookGuard backend image (API now; worker/scheduler/dispatcher reuse it later).

# Base images are pinned by digest (tag kept for readability); Dependabot proposes updates.
# uv matches the version pinned in CI (.github/workflows/ci.yml).
FROM ghcr.io/astral-sh/uv:0.13.12@sha256:9a080616fc96583cc7014041433121eec66b0e00d255a25b4d9ba81397716fbb AS uv

# ---- build: resolve the locked runtime dependencies into /app/.venv
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS build
COPY --from=uv /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never
WORKDIR /app
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --locked --no-dev --no-install-project

# ---- runtime: no uv, no build tools, non-root
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS runtime
# Security updates that the base image does not have yet, and no pip: nothing is installed later
# (ADR-044).
RUN --mount=type=tmpfs,target=/var/lib/apt/lists \
    apt-get update -q && apt-get upgrade -y -q --no-install-recommends && apt-get clean \
    && python -m pip uninstall -y -q --root-user-action=ignore pip
RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --no-create-home --shell /usr/sbin/nologin app
WORKDIR /app
COPY --from=build --chown=root:root /app/.venv /app/.venv
COPY --chown=root:root app ./app
COPY --chown=root:root migrations ./migrations
COPY --chown=root:root alembic.ini ./
ENV PATH="/app/.venv/bin:${PATH}" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
USER app
EXPOSE 8000
# Liveness only; readiness (/health/ready) is for the orchestrator to query explicitly.
HEALTHCHECK --interval=10s --timeout=5s --start-period=30s --retries=3 \
    CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2).status == 200 else 1)"]
# Proxy headers are trusted only from FORWARDED_ALLOW_IPS (uvicorn env var; default 127.0.0.1).
# Compose sets it to Nginx's fixed proxy-network address. Never use "*" (ADR-013).
CMD ["uvicorn", "app.asgi:app", "--host", "0.0.0.0", "--port", "8000", \
     "--no-access-log", "--proxy-headers"]
