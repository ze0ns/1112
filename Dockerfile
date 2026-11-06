# syntax=docker/dockerfile:1

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Non-root runtime user.
RUN useradd --uid 1001 --gid 0 --no-create-home --shell /usr/sbin/nologin app

COPY pyproject.toml ./
COPY alembic.ini ./alembic.ini
COPY alembic ./alembic
COPY app ./app
COPY frontend ./frontend

RUN pip install --no-cache-dir .

# Drop in-tree build artifacts left by setuptools.
RUN rm -rf /app/build /app/helpdesk.egg-info

# Writable uploads directory owned by the runtime user (group 0 is root).
RUN mkdir -p /app/var/uploads && chown -R app:0 /app/var

USER app

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
