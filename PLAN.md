# План реализации Helpdesk (FastAPI + SQLAlchemy 2.0 + PostgreSQL)

## 1. Допущения и осознанные упрощения
- Python 3.12, FastAPI, async SQLAlchemy 2.0, asyncpg, Alembic, Pydantic v2.
- JWT Bearer хранится в localStorage фронтенда (ТЗ допускает). HttpOnly-cookie можно добавить позже.
- «Реальное время» в MVP — polling 5 с. WebSocket/SSE не входят в лёгкую версию; при необходимости добавляются отдельным этапом с Redis pub/sub.
- Планировщик синхронизации AD — cron + CLI `python -m app.cli sync-employees`, без APScheduler/Celery.
- Письма — FastAPI `BackgroundTasks`. Очередь Celery не вводится.
- Пароли AD/SMTP шифруются Fernet-ключом, производным от `APP_SECRET_KEY`; в API возвращается только флаг `password_set`.

## 2. Слои
```mermaid
flowchart LR
  B[Browser] --> N[Nginx/SPNEGO]
  N --> A[FastAPI routes]
  A --> S[Services / UseCases]
  S --> R[Repositories]
  R --> D[(PostgreSQL)]
  S --> L[LDAP ldap3]
  S --> M[SMTP aiosmtplib]
  S --> F[Local file storage]
```
Правила: routes не содержат бизнес-логики; repositories не делают commit; commit/rollback — только в services; доступ к БД только через `AsyncSession`; никаких lazy-load вне greenlet.

## 3. Структура проекта

> **Корень репозитория — `/srv/1112`.** Все пути в `plan.json` и в дереве ниже отсчитываются от него; `helpdesk/` — имя проекта, а не вложенная папка. Код приложения живёт в `app/`, миграции — в `alembic/`, тесты — в `tests/`.

```text
helpdesk/
├── app/
│   ├── main.py, cli.py
│   ├── core/            config.py security.py crypto.py exceptions.py logging.py
│   ├── api/             deps.py router.py routes/{auth,categories,tickets,workspace}.py routes/admin/{config,categories,users,employees}.py
│   ├── schemas/         common.py auth.py category.py employee.py user.py ticket.py message.py attachment.py config.py
│   ├── services/        auth.py categories.py users.py settings.py employee_sync.py notifications.py
│   │   └── tickets/     logs.py queries.py creation.py messaging.py workflow.py
│   ├── infrastructure/
│   │   ├── db/          base.py session.py models/{enums,mixins,config,category,employee,user,ticket,message,attachment,log}.py
│   │   ├── repositories/ categories.py employees.py users.py configs.py tickets.py messages.py attachments.py logs.py
│   │   ├── ldap/client.py smtp/client.py storage/local.py
│   └── workers/jobs.py
├── alembic/{env.py,versions/}
├── frontend/{index.html,workspace/login.html,workspace/index.html,workspace/admin.html,assets/*.js}
├── tests/{conftest.py,unit/,api/}
├── deploy/{nginx.conf.example,initdb/01-test-db.sql}
├── docker-compose.yml Dockerfile pyproject.toml alembic.ini .env.example README.md
```

## 4. Модель данных
```mermaid
erDiagram
  EMPLOYEES ||--o{ TICKETS : requester
  USERS ||--o{ TICKETS : assignee
  CATEGORIES ||--o{ TICKETS : category
  TICKETS ||--o{ TICKET_MESSAGES : has
  TICKETS ||--o{ TICKET_ATTACHMENTS : has
  TICKETS ||--o{ TICKET_LOGS : audit
  EMPLOYEES ||--o{ TICKET_MESSAGES : author
  USERS ||--o{ TICKET_MESSAGES : author
```
Ключевые контракты (SQLAlchemy 2.0, `Mapped[...]`, `mapped_column`):
- UUID PK: `PG_UUID(as_uuid=True)`, default `uuid.uuid4`; время — `DateTime(timezone=True)`, `server_default=func.now()`.
- `ADConfiguration`/`SMTPConfiguration`: singleton `id=1`, `CheckConstraint("id=1")`, пароли только `*_encrypted`; SMTP: host, port, encryption(none/starttls/ssl), username, from_email, it_email, timeout.
- `Category`: name unique, description, is_active, timestamps.
- `Employee`: username unique index, email index, first_name, last_name, department, phone, is_active, last_synced_at.
- `User`: login unique, hashed_password, full_name, email, role(admin|engineer), is_active.
- `Ticket`: subject(200), description(Text), status(new|in_progress|closed), category_id, employee_id, assignee_id(nullable), closed_at; индексы `(status,created_at)`, `(employee_id,created_at)`, `(assignee_id,status)`; связи `lazy="selectin"`.
- `TicketMessage`: ticket_id, author_employee_id XOR author_user_id (`num_nonnulls(...)=1`), body, created_at.
- `TicketAttachment`: ticket_id, message_id(nullable), filename, stored_path unique, content_type, size_bytes, uploaded_by_*; файл лежит вне БД.
- `TicketLog`: ticket_id, actor_employee_id/actor_user_id(nullable), action(CREATED|STATUS_CHANGED|ASSIGNED|MESSAGE_ADDED|ATTACHMENT_ADDED|REOPENED), text, details JSONB, created_at.
- FK: category/employee RESTRICT; assignee SET NULL; messages/attachments/logs CASCADE.

## 5. Сессии и транзакции
```python
SessionFactory = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
async def get_session():
    async with SessionFactory() as session:
        try: yield session
        except Exception: await session.rollback(); raise
```
Services сами вызывают `await session.commit()` после мутаций и `rollback()` при ошибке. Repositories только `add/flush/execute`. Background job открывает собственную сессию. `take/close` используют `SELECT ... FOR UPDATE`, чтобы исключить двойное взятие тикета.

## 6. Аутентификация и безопасность
- JWT: `sub` (UUID), `kind` (employee|user), `role`, `name`, `iat`, `exp`, `iss=helpdesk`; PyJWT, HS256, TTL 12 ч.
- `get_current_principal` проверяет подпись, срок, наличие активной записи; роли: `require_employee`, `require_staff`, `require_admin`.
- SSO: только `GET /api/auth/sso` читает `X-Remote-User`; если задан `SSO_SHARED_SECRET`, обязателен `X-SSO-Secret`. Nginx обязан очищать входящие заголовки от клиента. Вне production и при пустом `SSO_SHARED_SECRET` допускается резервный `?username=` для локальной разработки; в production и при заданном секрете параметр игнорируется.
- Если сотрудника нет — асинхронный импорт из AD (`asyncio.to_thread` вокруг sync ldap3), затем выдача токена. AD недоступен — 502, пользователь не найден — 401.
- Пароли: passlib bcrypt (pin `bcrypt==4.0.1`), минимум 10 символов. Локальный вход — `OAuth2PasswordRequestForm`.
- Файлы: лимит 10 МБ потоково, whitelist MIME, UUID-имя, проверка `Path.resolve().is_relative_to(root)`, отдача через FileResponse.

## 7. API-контракты (MVP)
| Метод и путь | Доступ | Назначение |
|---|---|---|
| POST `/api/auth/login` | публичный | форма логин/пароль, JWT |
| GET `/api/auth/sso` | Nginx/SPNEGO | заголовок `X-Remote-User`, JWT сотрудника |
| GET `/api/auth/me` | любой авторизованный | профиль и роль |
| GET `/api/categories` | сотрудник/инженер | активные категории |
| POST `/api/tickets` | сотрудник | multipart: subject, description, category_id, attachment? |
| GET `/api/tickets/my` | сотрудник | свои тикеты, `status,page,size` |
| GET `/api/tickets/{id}` | владелец | детали, сообщения, логи, вложения |
| POST `/api/tickets/{id}/messages` | владелец | сообщение; закрытый тикет реанимируется в in_progress |
| GET `/api/tickets/{id}/attachments/{aid}` | владелец или staff | скачивание файла |
| GET `/api/workspace/tickets` | engineer/admin | общий пул, фильтр status |
| GET `/api/workspace/tickets/{id}` | engineer/admin | детали тикета |
| POST `/api/workspace/tickets/{id}/take` | engineer/admin | new -> in_progress, assignee=текущий |
| POST `/api/workspace/tickets/{id}/close` | assignee/admin | in_progress -> closed |
| POST `/api/workspace/tickets/{id}/messages` | assignee/admin | ответ инженера |
| GET/PUT `/api/admin/config/ldap` | admin | настройки AD, секрет не возвращается |
| GET/PUT `/api/admin/config/smtp` | admin | настройки SMTP |
| POST `/api/admin/config/smtp/test` | admin | тестовое письмо |
| POST `/api/admin/employees/sync` | admin | 202 + BackgroundTasks |
| GET `/api/admin/employees` | admin | справочник, поиск, пагинация |
| GET/POST/PUT `/api/admin/categories` | admin | CRUD, деактивация вместо удаления |
| GET/POST/PUT `/api/admin/users` | admin | инженеры/админ, смена пароля |

Пагинация: `page>=1`, `size=1..100`, ответ `{items,total,page,size}`. Ошибки: `{"detail":"..."}`; 401/403/404/409/413/415/422/502. 404 используется и для чужих тикетов (не раскрываем существование).

## 8. Интеграции и уведомления
- LDAP: `ldap3`, `Server(host,port,use_ssl)`, `Connection(auto_bind=True, receive_timeout=10)`, `extend.standard.paged_search(paged_size=500, generator=False)`, фильтр по умолчанию `(&(objectClass=user)(sAMAccountName=*))`, значения экранируются `escape_filter_chars`, UAC bit 2 = disabled. Клиент sync; сервис оборачивает вызов в `asyncio.to_thread` и только потом пишет в БД.
- SMTP: `aiosmtplib.send(EmailMessage, ...)`, режимы none/starttls/ssl, timeout 15 с. Ошибки логируются, но не ломают ответ API.
- События: создан тикет -> письмо на `it_email`; ответ инженера/смена статуса -> заявителю; ответ пользователя -> назначенному инженеру. Background job сам открывает сессию, загружает тикет и конфиг, при отсутствии настроек пишет warning и выходит.
- Синхронизация: upsert по `username`, обновление полей и `is_active`, `last_synced_at`; отсутствующие в AD не удаляются и не деактивируются автоматически.

## 9. Тестирование и приёмка
- `pytest` + `pytest-asyncio` + `httpx.ASGITransport`; тестовая PostgreSQL (`TEST_DATABASE_URL`), схема через `Base.metadata.create_all`, между тестами `TRUNCATE ... CASCADE`.
- Обязательные тесты: хэш/JWT, SSO с импортом и без, роли, создание тикета с файлом, лимит 10 МБ, чужой тикет, take/close конфликты, реанимация, логи, письма с mock SMTP, path traversal, отсутствие секретов в ответах.
- Definition of Done каждого шага: код импортируется, миграция применяется, `ruff check .` и профильные тесты проходят. Не менять файлы вне шага, не добавлять зависимости без указания.

## 10. Правила для qwen3-coder-30b
1. Один шаг = один коммит; сначала прочитать контракты шага и соседние файлы, затем писать.
2. Не использовать sync `Session`, `declarative_base`, Pydantic `orm_mode`, lazy-load в async-коде.
3. Все даты — timezone-aware UTC; все ID — UUID; деньги/размеры — целые.
4. После каждого шага запускать указанную проверку; при падении исправлять только этот шаг.
5. Секреты не логировать и не возвращать; в ответах только `password_set: bool`.
