# ExpanCE game server
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN useradd --system --uid 10001 --home-dir /app --shell /usr/sbin/nologin expance \
    && mkdir -p /data /backups /app/data && chown expance:expance /data /backups /app/data
WORKDIR /app
# Sprites (expance_server/raster.py): rasterised on the GPU through OpenGL
# (moderngl over EGL with Mesa's drivers, Intel/AMD) when the host's
# /dev/dri is passed in (compose.gpu.yaml), else by numba-compiled code;
# numpy and Pillow do the rest
# (g++ only while pip runs: some platforms, ARM among them, build moderngl
# from source). Battle films (battles.py, battlefilm.py) render with the same
# OpenGL and encode with ffmpeg.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libegl1 libgl1 libegl-mesa0 libgl1-mesa-dri g++ \
       ffmpeg \
    && pip install --no-cache-dir "numpy>=2.0,<3" "pillow>=10,<13" "numba>=0.60,<1" \
       "moderngl>=5.10,<6" \
    && apt-get purge -y --auto-remove g++ \
    && rm -rf /var/lib/apt/lists/*
COPY --chown=expance:expance expance_server/ ./expance_server/
COPY --chown=expance:expance tools/ ./tools/
COPY --chown=expance:expance PROTOCOL.md pyproject.toml README.md ./

USER expance
# Fail the build if the packaged server cannot load its startup imports.
RUN python -m expance_server --help > /dev/null
EXPOSE 7470 8080

# A bare TCP connect; the server drops it silently (no HELLO).
HEALTHCHECK --interval=15s --timeout=3s --start-period=5s --retries=3 \
  CMD ["python", "-c", "import socket; socket.create_connection(('127.0.0.1', 7470), 2).close()"]

# Settings come from EXPANCE_* environment variables (see --help) or flags.
# Every night at midnight (TZ, else UTC) the server renders the day's battle
# films and starts again. It also backs /data up first if EXPANCE_BACKUP_DIR
# names a mounted volume (/backups: see compose.yaml); off here, because
# CagsCalcLabs hosting makes the backups itself.
ENV EXPANCE_DATA_DIR=/data \
    EXPANCE_NIGHTLY_AT=daily \
    NUMBA_CACHE_DIR=/tmp/numba-cache \
    MESA_SHADER_CACHE_DIR=/tmp/mesa-shader-cache
ENTRYPOINT ["python", "-m", "expance_server"]
CMD ["--host", "0.0.0.0", "--port", "7470", "--http-port", "8080"]
