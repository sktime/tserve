# we avoid using python3.13-bookworm-slim here
# see https://github.com/sktime/tserve/issues/92
FROM ghcr.io/astral-sh/uv:python3.13-trixie-slim AS builder

WORKDIR /app

# Cache mount lives on another filesystem, so copy instead of hardlinking.
# UV_PYTHON_DOWNLOADS=0 uses the image Python so the venv shebang still
# works after we copy it onto python:3.13-slim-trixie.
# uv's HTTP read timeout is 30s by default; a full bake saturates the network
# and large wheels (torch, CUDA) then fail.
ENV UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=0 \
    UV_HTTP_TIMEOUT=300 \
    UV_HTTP_RETRIES=10

RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/*

# `server` is always in, and it pulls `sktime`, so the process can load naive. Heavier
# extras come from the build arg, one word each, e.g.
#   docker build --build-arg TSERVE_EXTRAS=hub .
ARG TSERVE_EXTRAS=""
# Empty keeps PyPI torch (CUDA on Linux). Any value appends the CPU index, e.g.
#   docker build --build-arg TSERVE_CPU=1 .
ARG TSERVE_CPU=""

# Optional `--extra` for every sync. Empty when TSERVE_EXTRAS is unset.
ENV SYNC_EXTRAS="${TSERVE_EXTRAS:+--extra ${TSERVE_EXTRAS}}"

# Resolve and install third-party deps from pyproject.toml only. Source changes
# then do not rebuild this layer.
COPY docker/pytorch-cpu.toml /pytorch-cpu.toml
COPY pyproject.toml ./
RUN --mount=type=cache,target=/root/.cache/uv \
    if [ -n "$TSERVE_CPU" ]; then cat /pytorch-cpu.toml >> pyproject.toml; fi \
    && uv sync \
        --no-dev \
        --no-install-project \
        --no-editable \
        --extra server \
        $SYNC_EXTRAS

# Install tserve now that the source tree is present. Third-party deps stay in
# the layer above, so a source edit rebuilds only this step.
COPY . .
RUN --mount=type=cache,target=/root/.cache/uv \
    if [ -n "$TSERVE_CPU" ]; then cat /pytorch-cpu.toml >> pyproject.toml; fi \
    && uv sync \
        --no-dev \
        --no-editable \
        --extra server \
        $SYNC_EXTRAS

# Runtime image: no uv, no source tree. `--no-editable` baked tserve
# into the venv, so only `.venv` is copied. Python path must match the builder.
FROM python:3.13-slim-trixie

RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY --from=builder /app/.venv /app/.venv

ENV PATH="/app/.venv/bin:$PATH"

EXPOSE 8000

# Models load before the port is bound, so a 200 from /health means every
# requested model is warm. The slim image has no curl, so use the venv's Python.
# The start period covers first-start weight downloads; a check that passes ends
# it early, so a warm start is marked healthy within one interval.
# ProxyHandler({}) ignores http_proxy, which would otherwise apply to 127.0.0.1.
HEALTHCHECK --interval=30s --timeout=5s --start-period=10m --retries=3 \
    CMD ["python", "-c", "import urllib.request as u; u.build_opener(u.ProxyHandler({})).open('http://127.0.0.1:8000/health', timeout=4)"]

ENTRYPOINT ["tserve", "--host", "0.0.0.0", "--port", "8000"]
