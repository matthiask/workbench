# See https://docs.astral.sh/uv/guides/integration/docker/#available-images
FROM --platform=linux/amd64 ghcr.io/astral-sh/uv:debian-slim as backend
WORKDIR /src
ENV PYTHONUNBUFFERED=1 \
    UV_PYTHON_INSTALL_DIR=/opt/uv \
    UV_PYTHON_CACHE_DIR=/root/.cache/uv/python \
    UV_NO_DEV=1 \
    UV_FROZEN=1
# WeasyPrint renders offers and invoices with Pango; the QR bill needs
# Arial or a font with its metrics (Liberation Sans)
RUN apt-get update \
    && apt-get install -y --no-install-recommends libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 fonts-liberation \
    && rm -rf /var/lib/apt/lists/*
ADD pyproject.toml uv.lock .
RUN --mount=type=cache,id=uv-cache,target=/root/.cache/uv uv sync
ADD . /src
COPY conf/_env .env
RUN uv run python manage.py collectstatic --noinput && rm .env
RUN useradd -U -m deploy
USER deploy
EXPOSE 8000
CMD ["uv", "run", "granian", "--interface", "wsgi", "wsgi:application", "--workers", "2", "--host", "0.0.0.0", "--port", "8000", "--respawn-failed-workers", "--static-path-mount", "/src/static/", "--static-path-expires", "720d"]
