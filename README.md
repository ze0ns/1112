# Helpdesk

Лёгкая тикет-система для внутренних заявок: FastAPI + SQLAlchemy 2.0 (async) + PostgreSQL.

## Стек

- Python 3.12
- FastAPI / Uvicorn
- SQLAlchemy 2.0 (`AsyncSession`), asyncpg
- Alembic
- Pydantic v2 / pydantic-settings
- JWT (PyJWT), passlib + bcrypt

## Быстрый старт

```bash
# 1. Окружение (uv)
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -e ".[dev]"

# 2. Конфигурация
cp .env.example .env
python -c "import secrets; print(secrets.token_hex(32))"   # JWT_SECRET
python -c "import secrets; print(secrets.token_hex(32))"   # APP_SECRET_KEY
# впишите значения в .env

# 3. Запуск
.venv/bin/uvicorn app.main:app --reload
```

## Проверка

```bash
.venv/bin/python -c "from app.main import app; print(app.title)"
curl -s http://127.0.0.1:8000/healthz
# {"status":"ok"}
```

Swagger UI: `http://127.0.0.1:8000/docs` (кроме `ENVIRONMENT=production`).

## Конфигурация

Все настройки читаются из переменных окружения или `.env` (см. `.env.example`).
Секреты (`JWT_SECRET`, `APP_SECRET_KEY`, пароли AD/SMTP) в репозиторий не попадают.
`.env` добавлен в `.gitignore`; в `.env.example` только заглушки.

Ключевые параметры: `DATABASE_URL`, `JWT_SECRET`, `JWT_EXPIRE_MINUTES`,
`APP_SECRET_KEY`, `UPLOAD_DIR`, `MAX_UPLOAD_SIZE`, `SSO_HEADER`,
`SSO_SHARED_SECRET`, `CORS_ORIGINS`, `ADMIN_LOGIN`, `ADMIN_PASSWORD`,
`ENVIRONMENT`.

## Структура

```text
app/
├── main.py            # FastAPI, /healthz
├── core/              # config.py, logging.py (далее: security, crypto, exceptions)
├── api/               # роуты и зависимости
├── schemas/           # Pydantic-схемы
├── services/          # бизнес-логика
├── infrastructure/    # db, repositories, ldap, smtp, storage
└── workers/           # фоновые задачи
alembic/               # миграции
tests/                 # unit / api
frontend/              # интерфейсы заявителя и инженера
deploy/                # nginx, initdb
```

## Разработка

```bash
.venv/bin/ruff check .
.venv/bin/pytest -q
```

Правила проекта: `PLAN.md`; пошаговый план — `plan.json`.
