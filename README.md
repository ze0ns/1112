# Helpdesk

Лёгкая тикет-система для внутренних заявок: сотрудник входит через домен и
пишет в ИТ-отдел, инженер берёт заявку в работу и отвечает, администратор
настраивает каталог и почту.

Стек: **Python 3.12**, **FastAPI**, **SQLAlchemy 2.0 async**, **PostgreSQL 15**,
**Alembic**, **Pydantic v2**, `ldap3`, `aiosmtplib`.

## Возможности

- Заявитель: вход через SSO (`X-Remote-User` от Nginx/SPNEGO), создание заявки
  с одним вложением, переписка, скачивание файлов. Сообщение по закрытой
  заявке возвращает её в работу.
- ИТ-отдел: пул заявок с фильтрами по статусу, «назначено мне» и «свободные»,
  взятие в работу, закрытие, ответы, история и вложения. Открытая карточка
  обновляется опросом каждые 5 секунд.
- Администратор: параметры Active Directory и SMTP, тестовое письмо,
  синхронизация сотрудников, CRUD категорий и локальных учётных записей.
- Уведомления по e-mail: новая заявка — в ИТ-отдел, ответ/смена статуса —
  заявителю, ответ заявителя — исполнителю. Ошибка SMTP не отменяет операцию.

## Быстрый старт (локально)

Нужны Python 3.12, [uv](https://docs.astral.sh/uv/) и PostgreSQL 15 (проще
всего — контейнер из `docker-compose.yml`).

```bash
cp .env.example .env

# Секреты: подставьте результат в JWT_SECRET и APP_SECRET_KEY.
python -c "import secrets; print(secrets.token_hex(32))"
python -c "import secrets; print(secrets.token_hex(32))"

# Пароль администратора для первого запуска (минимум 10 символов).
# ADMIN_LOGIN=odmin, ADMIN_PASSWORD=...

docker compose up -d db

uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -e ".[dev]"

.venv/bin/alembic upgrade head
.venv/bin/python -m app.cli seed-admin

.venv/bin/uvicorn app.main:app --reload
```

Адреса:

| URL | Назначение |
| --- | --- |
| `http://127.0.0.1:8000/` | страница заявителя |
| `http://127.0.0.1:8000/workspace/login` | локальный вход ИТ-отдела |
| `http://127.0.0.1:8000/workspace` | пул заявок |
| `http://127.0.0.1:8000/workspace/config` | админ-панель |
| `http://127.0.0.1:8000/docs` | OpenAPI (только не в production) |
| `http://127.0.0.1:8000/healthz` | health-check |

## Docker Compose

```bash
# .env должен содержать JWT_SECRET, APP_SECRET_KEY и ADMIN_PASSWORD.
docker compose up -d --build

# Миграции и первый администратор выполняются внутри контейнера.
docker compose run --rm app alembic upgrade head
docker compose run --rm app python -m app.cli seed-admin
```

Порт приложения опубликован только на `127.0.0.1:8000`. Наружу его стоит
отдавать только через Nginx: доверять заголовкам `X-Remote-User` можно лишь
тогда, когда клиент не может достучаться до приложения напрямую.

## Конфигурация

Все настройки читаются из переменных окружения или `.env` (образец —
`.env.example`). Секреты в репозиторий не попадают.

| Переменная | Назначение |
| --- | --- |
| `ENVIRONMENT` | `development` или `production`; в production отключается `/docs` |
| `DATABASE_URL` | `postgresql+asyncpg://user:pass@host:5432/helpdesk` |
| `TEST_DATABASE_URL` | отдельная БД для тестов; без неё тесты не запускаются |
| `JWT_SECRET` | подпись токенов, минимум 16 символов |
| `JWT_EXPIRE_MINUTES` | срок жизни токена, по умолчанию 720 |
| `APP_SECRET_KEY` | ключ Fernet для паролей AD/SMTP, минимум 16 символов |
| `UPLOAD_DIR` | каталог вложений, по умолчанию `var/uploads` |
| `MAX_UPLOAD_SIZE` | лимит файла в байтах, по умолчанию 10 МиБ |
| `FRONTEND_DIR` | каталог страниц, по умолчанию `frontend` |
| `SSO_HEADER` | заголовок с доменным логином, по умолчанию `X-Remote-User` |
| `SSO_SHARED_SECRET` | общий секрет с Nginx; пусто — проверка заголовка выключена (в production SSO отвечает 403) |
| `CORS_ORIGINS` | список origin через запятую; пусто — CORS выключен |
| `ADMIN_LOGIN` / `ADMIN_PASSWORD` | учётка для `seed-admin` |

`APP_SECRET_KEY` нельзя менять на лету: зашифрованные пароли AD/SMTP станут
нечитаемыми, их придётся ввести заново в админ-панели.

## Миграции и данные

```bash
.venv/bin/alembic upgrade head          # применить
.venv/bin/alembic check                 # проверить, что модели и схема совпадают
.venv/bin/python -m app.cli seed-admin  # идемпотентно
.venv/bin/python -m app.cli seed-admin --force  # сменить пароль существующего
```

Категории и настройки AD/SMTP создаются через админ-панель. Справочник
сотрудников наполняется синхронизацией с Active Directory.

## Active Directory

Откройте `/workspace/config` → «Active Directory» и заполните:

- сервер и порт (389 или 636 для LDAPS);
- Base DN, например `DC=corp,DC=local`;
- bind DN сервисной учётной записи и её пароль;
- фильтр пользователей (пустой вернёт канонический).

Пароль хранится только в зашифрованном виде; поле пароля никогда не
показывает текущее значение, а пустое поле означает «не менять».

Синхронизация запускается кнопкой (задание уходит в фон, ответ `202`) либо по
расписанию:

```bash
# Каждые 30 минут; flock не даёт двум проходам пересечься.
*/30 * * * * cd /opt/helpdesk && flock -n /tmp/helpdesk-sync.lock \
  .venv/bin/python -m app.cli sync-employees >> /var/log/helpdesk-sync.log 2>&1
```

CLI печатает JSON со счётчиками. Сотрудники, пропавшие из каталога, **не
удаляются и не деактивируются**: на них ссылаются заявки, а причина пропажи
может быть в Base DN или фильтре. `is_active` меняется только по флагу
`ACCOUNTDISABLE` из AD.

## SMTP

Вкладка «SMTP»: сервер, порт, шифрование (`none`/`starttls`/`ssl`), логин и
пароль, адрес отправителя и адрес ИТ-отдела для новых заявок. Кнопка «Отправить
тест» ждёт ответа сервера: ошибка SMTP показывается текстом (HTTP 502), а не
теряется в фоне. Пароль — write-only, пустое поле не меняет сохранённый.

## Nginx и SSO (SPNEGO)

Готовый пример — `deploy/nginx.conf.example`. Nginx отдаёт `/assets` и
`/static`, а страницы и API проксирует в FastAPI: карта страниц живёт в
`app/main.py` и не дублируется в конфиге. Краткий порядок для Debian 12:

1. Установите пакеты:

   ```bash
   apt install nginx libnginx-mod-http-auth-spnego krb5-user
   ```

   Модуль подключается автоматически через `/etc/nginx/modules-enabled/`.

2. Получите keytab для HTTP-принципала (пример для MIT Kerberos; в домене AD
   можно использовать `ktpass`/`adcli`):

   ```bash
   ktutil
   addent -password -p HTTP/helpdesk.corp.local@CORP.LOCAL -k 1 -e aes256-cts-hmac-sha1-96
   wkt /etc/nginx/helpdesk.keytab
   quit
   chown www-data:www-data /etc/nginx/helpdesk.keytab
   chmod 640 /etc/nginx/helpdesk.keytab
   ```

3. Скопируйте конфиг, поправьте `server_name`, `root` и путь к keytab.
   Секрет SSO положите **вне репозитория**:

   ```bash
   printf 'set $helpdesk_sso_secret "%s";\n' "$SSO_SHARED_SECRET" \
     > /etc/nginx/helpdesk-sso-secret.conf
   chmod 600 /etc/nginx/helpdesk-sso-secret.conf
   # раскомментируйте include в server {}
   nginx -t && systemctl reload nginx
   ```

   Значение должно совпадать с `SSO_SHARED_SECRET` в `.env`.

4. Проверьте:

   ```bash
   kinit user@CORP.LOCAL
   curl -i --negotiate -u : http://helpdesk.corp.local/api/auth/sso
   ```

Конфиг устроен так, что `auth_gssapi` включён только на точном
`location = /api/auth/sso`. На всех остальных location заголовки
`X-Remote-User` и `X-SSO-Secret` очищаются, поэтому подделать личность через
обычный запрос к API нельзя. Не публикуйте порт приложения в обход Nginx и не
передавайте эти заголовки из внешнего прокси.

## Безопасность

- Пароли AD/SMTP шифруются Fernet-ключом, производным от `APP_SECRET_KEY`;
  API возвращает только флаги `*_password_set`.
- JWT хранится в `localStorage`; у заявителя и ИТ-отдела разные ключи, поэтому
  сессии не смешиваются. Страницы выводят данные только через `textContent`.
- Чужой тикет или вложение отвечают `404`, а не `403`: существование объекта
  не подтверждается.
- Вложения: белый список MIME, лимит 10 МиБ, имя файла очищается, путь не
  может выйти за `UPLOAD_DIR`.
- Ошибки API имеют вид `{"detail": ...}`; `401` сопровождается
  `WWW-Authenticate: Bearer`.
- В production отключены `/docs` и `/openapi.json`; секреты не логируются.
- SSO без `SSO_SHARED_SECRET` разрешён только вне production.

## Опрос и производительность

Открытая карточка заявки опрашивается каждые 5 секунд, список — реже. При
скрытой вкладке опрос останавливается, при возврате данные догружаются.
Закрытая заявка не опрашивается: её обновляют кнопкой. Фоновые задания
открывают собственную сессию БД и ставятся только после коммита транзакции.

## Разработка и тесты

```bash
docker compose up -d db
.venv/bin/pytest -q
.venv/bin/ruff check app tests
.venv/bin/ruff format --check app tests
.venv/bin/alembic check
```

Тесты используют `TEST_DATABASE_URL` и транзакционную изоляцию: схема
пересобирается один раз за сессию, каждый тест откатывается, dev-БД не
загрязняется. Архитектурные договорённости — в `PLAN.md`, пошаговый план — в
`plan.json`.

Сквозной сценарий живёт в `tests/api/test_e2e.py` и проходит через настоящий
`create_app()`: SSO заявителя, создание заявки с файлом, локальный вход
инженера, общий пул, взятие в работу, ответ, закрытие и реанимация сообщением.
Проверяются коды ответов, права, история сообщений, порядок записей аудита и
постановка писем в очередь. Почтовые задания в тестах перехватываются на
границе `BackgroundTasks` (фикстура `mail_outbox`), поэтому в боевую БД и SMTP
ничего не уходит.

Негативные сценарии — `tests/api/test_security.py`: подделка JWT и SSO,
эскалация роли, чужие тикеты и вложения, лимит размера, MIME, path traversal,
конфликты статусов и защита последнего администратора.

```bash
.venv/bin/pytest tests/api/test_e2e.py -q       # только сквозной сценарий
.venv/bin/pytest tests/api/test_security.py -q  # только негативные проверки
```

Последний полный прогон на PostgreSQL 15: `822 passed`, `ruff check app tests`
и `ruff format --check app tests` — без замечаний, `alembic check` — без
расхождений.

## Структура

```text
app/
├── main.py              # сборка FastAPI, страницы, /healthz
├── core/                # конфигурация, безопасность, ошибки, пагинация
├── api/                 # роуты и зависимости
├── schemas/             # Pydantic-схемы
├── services/            # бизнес-логика (тикеты, настройки, синхронизация)
├── infrastructure/      # db, repositories, ldap, smtp, storage
└── workers/             # фоновые задания и уведомления
alembic/                 # миграции
frontend/
├── index.html           # заявитель
├── assets/              # api.js, auth.js, user.js, workspace.js, admin.js
└── workspace/           # login.html, index.html, admin.html
deploy/
├── initdb/              # создание тестовой БД
└── nginx.conf.example   # SSO/SPNEGO, очистка заголовков, статика
tests/                   # unit и API-контракты
```
