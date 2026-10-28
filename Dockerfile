FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt && groupadd -g 10001 combine && useradd -m -u 10001 -g combine combine && mkdir /app/storage && chown combine:combine /app/storage
COPY --chown=combine:combine app ./app
COPY --chown=combine:combine migrations ./migrations
COPY --chown=combine:combine alembic.ini .
COPY --chown=combine:combine data ./data
USER combine
EXPOSE 8000
FROM base AS development
CMD ["uvicorn","app.main:app","--host","0.0.0.0","--port","8000","--reload"]
FROM base AS production
CMD ["uvicorn","app.main:app","--host","0.0.0.0","--port","8000"]
