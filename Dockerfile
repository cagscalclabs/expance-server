# ExpanCE game server
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN useradd --system --uid 10001 --home-dir /app --shell /usr/sbin/nologin expance \
    && mkdir -p /data /app/data && chown expance:expance /data /app/data
WORKDIR /app
# Sprites (expance_server/raster.py): rasterised on the GPU through OpenGL
# (moderngl over EGL with Mesa's drivers, Intel/AMD) when the host's
# /dev/dri is passed in (compose.gpu.yaml, or the platform), else by numba-compiled code;
# numpy and Pillow do the rest
# (g++ only while pip runs: some platforms, ARM among them, build moderngl
# from source)
RUN apt-get update \
    && apt-get install -y --no-install-recommends libegl1 libgl1 libegl-mesa0 libgl1-mesa-dri g++ \
    && pip install --no-cache-dir "numpy>=2.0,<3" "pillow>=10,<13" "numba>=0.60,<1" \
       "moderngl>=5.10,<6" \
    && apt-get purge -y --auto-remove g++ \
    && rm -rf /var/lib/apt/lists/*
COPY --chown=expance:expance expance_server/ ./expance_server/
COPY --chown=expance:expance tools/ ./tools/
COPY --chown=expance:expance PROTOCOL.md pyproject.toml README.md ./
COPY docker-entrypoint.sh /usr/local/bin/expance-entrypoint

# No USER: the entrypoint starts as root only to join the group of the
# host's GPU render node (/dev/dri, when passed in), then drops to
# `expance` with no capabilities before the server starts.
EXPOSE 7470 8080

# A bare TCP connect; the server drops it silently (no HELLO).
HEALTHCHECK --interval=15s --timeout=3s --start-period=5s --retries=3 \
  CMD ["python", "-c", "import socket; socket.create_connection(('127.0.0.1', 7470), 2).close()"]

# Settings come from EXPANCE_* environment variables (see --help) or flags.
ENV EXPANCE_DATA_DIR=/data \
    NUMBA_CACHE_DIR=/tmp/numba-cache \
    MESA_SHADER_CACHE_DIR=/tmp/mesa-shader-cache
ENTRYPOINT ["expance-entrypoint"]
CMD ["--host", "0.0.0.0", "--port", "7470", "--http-port", "8080"]
