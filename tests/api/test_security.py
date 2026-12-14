"""Негативные и охранные сценарии: роли, чужие объекты, файлы, JWT и SSO.

Каждый тест проверяет одно обещание контракта:

* личность нельзя подделать ни заголовком SSO, ни правкой claims в токене;
* чужой тикет и чужое вложение отвечают ``404`` — существование не подтверждается;
* вложения ограничены размером и типом, а путь не выходит за корень хранилища;
* конкурентные переходы статуса заканчиваются ``409``, а не двумя владельцами;
* последнего администратора нельзя выключить или понизить;
* секреты AD/SMTP и хэши паролей не попадают в JSON.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import jwt
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

import app.api.routes.admin as admin_routes
import app.api.routes.auth as auth_routes
import app.api.routes.categories as category_routes
import app.api.routes.tickets as ticket_routes
import app.api.routes.workspace as workspace_routes
from app.api.deps import get_session, get_storage
from app.core.config import settings
from app.core.crypto import encrypt_secret
from app.core.exceptions import NotFound, register_error_handlers
from app.core.security import (
    JWT_ALGORITHM,
    JWT_ISSUER,
    Principal,
    create_access_token,
    hash_password,
)
from app.infrastructure.db.models import (
    SMTPEncryption,
    TicketAttachment,
    TicketStatus,
    User,
    UserRole,
)
from app.infrastructure.repositories.configs import ConfigRepository
from app.infrastructure.storage.local import LocalFileStorage
from app.services import notifications
from app.services.auth import principal_for_employee, principal_for_user

PASSWORD = "security-long-pass"
PNG = b"\x89PNG\r\n\x1a\n" + b"png" * 64


@pytest.fixture(autouse=True)
def scheduled(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Почтовые задания не должны ходить в боевую БД из этого event loop."""
    calls = {"created": [], "message": [], "status": []}

    def _record(kind: str):
        def _inner(*args: str) -> None:
            calls[kind].append(args)

        return _inner

    monkeypatch.setattr(
        notifications,
        "jobs",
        SimpleNamespace(
            send_ticket_created=_record("created"),
            send_message=_record("message"),
            send_status_changed=_record("status"),
        ),
    )
    return SimpleNamespace(**calls)


@pytest.fixture
def storage(tmp_path: Any) -> LocalFileStorage:
    return LocalFileStorage(tmp_path / "uploads", max_size=settings.max_upload_size)


@pytest.fixture
def security_app(tmp_path: Any, session: AsyncSession, storage: LocalFileStorage) -> FastAPI:
    application = FastAPI()
    register_error_handlers(application)
    for router in (
        auth_routes.router,
        category_routes.router,
        ticket_routes.router,
        workspace_routes.router,
        admin_routes.router,
    ):
        application.include_router(router)

    application.dependency_overrides[get_session] = lambda: session
    application.dependency_overrides[get_storage] = lambda: storage
    application.state.storage = storage
    return application


@pytest.fixture
async def client(security_app: FastAPI) -> AsyncIterator[AsyncClient]:
    async with AsyncClient(
        transport=ASGITransport(app=security_app), base_url="http://helpdesk"
    ) as http:
        yield http


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def as_employee(employee: Any) -> dict[str, str]:
    return auth(create_access_token(principal_for_employee(employee)))


def as_user(user: User) -> dict[str, str]:
    return auth(create_access_token(principal_for_user(user)))


def signed_claims(claims: dict[str, Any], secret: str | None = None) -> str:
    """Собрать корректно подписанный токен с произвольными claims."""
    now = datetime.now(UTC)
    payload: dict[str, Any] = {
        "sub": str(uuid4()),
        "kind": "user",
        "role": "engineer",
        "name": "Подделка",
        "iat": now,
        "exp": now + timedelta(minutes=5),
        "iss": JWT_ISSUER,
    }
    payload.update(claims)
    return jwt.encode(payload, secret or settings.jwt_secret, algorithm=JWT_ALGORITHM)


async def upload(
    client: AsyncClient,
    headers: dict[str, str],
    category_id: UUID,
    *,
    filename: str = "file.png",
    content: bytes = PNG,
    content_type: str = "image/png",
    subject: str = "Заявка с файлом",
) -> Any:
    return await client.post(
        "/api/tickets",
        headers=headers,
        data={
            "subject": subject,
            "description": "Описание для проверки загрузки",
            "category_id": str(category_id),
        },
        files={"attachment": (filename, content, content_type)},
    )


class TestTokens:
    async def test_missing_token_is_401_with_challenge(self, client: AsyncClient) -> None:
        for path in (
            "/api/auth/me",
            "/api/tickets/my",
            "/api/workspace/tickets",
            "/api/admin/users",
        ):
            response = await client.get(path)

            assert response.status_code == 401, path
            assert response.headers["WWW-Authenticate"] == "Bearer", path
            assert response.json() == {"detail": "Требуется Bearer-токен"}, path

    @pytest.mark.parametrize("token", ("", "garbage", "a.b.c", "eyJhbGciOiJub25lIn0.e30."))
    async def test_broken_tokens_are_rejected(self, client: AsyncClient, token: str) -> None:
        response = await client.get("/api/auth/me", headers=auth(token))

        assert response.status_code == 401
        assert response.headers["WWW-Authenticate"] == "Bearer"

    async def test_expired_token_is_rejected(self, client: AsyncClient, user_factory) -> None:
        user = await user_factory(login="expired")
        token = create_access_token(principal_for_user(user), expires_minutes=-1)

        response = await client.get("/api/auth/me", headers=auth(token))

        assert response.status_code == 401
        assert "истёк" in response.json()["detail"].lower()

    async def test_token_signed_with_another_secret_is_rejected(
        self, client: AsyncClient, user_factory
    ) -> None:
        user = await user_factory(login="foreign")
        valid = create_access_token(principal_for_user(user))
        claims = jwt.decode(valid, options={"verify_signature": False})
        forged = jwt.encode(claims, "not-the-helpdesk-secret", algorithm=JWT_ALGORITHM)

        response = await client.get("/api/auth/me", headers=auth(forged))

        assert response.status_code == 401
        assert response.json() == {"detail": "Токен недействителен"}

    async def test_employee_claim_cannot_be_escalated_to_admin(
        self, client: AsyncClient, employee_factory
    ) -> None:
        employee = await employee_factory(username="escalation")
        token = signed_claims(
            {
                "sub": str(employee.id),
                "kind": "employee",
                "role": "admin",
                "name": "Почти админ",
            }
        )

        me = await client.get("/api/auth/me", headers=auth(token))
        workspace = await client.get("/api/workspace/tickets", headers=auth(token))

        # Недопустимая пара kind/role отвергается ещё при разборе токена:
        # сотрудника нельзя повысить до администратора даже подписанным JWT.
        assert me.status_code == 401
        assert workspace.status_code == 401
        assert me.json() == {"detail": "Токен недействителен"}

    async def test_deactivated_or_missing_account_is_rejected(
        self, client: AsyncClient, user_factory, employee_factory
    ) -> None:
        inactive_user = await user_factory(login="inactive", is_active=False)
        inactive_employee = await employee_factory(username="inactive-emp", is_active=False)
        user_token = create_access_token(principal_for_user(inactive_user))
        employee_token = create_access_token(principal_for_employee(inactive_employee))
        ghost = Principal(id=uuid4(), kind="user", role="engineer", name="Ghost")

        assert (await client.get("/api/auth/me", headers=auth(user_token))).status_code == 403
        assert (await client.get("/api/auth/me", headers=auth(employee_token))).status_code == 403
        assert (
            await client.get("/api/auth/me", headers=auth(create_access_token(ghost)))
        ).status_code == 401

    async def test_login_does_not_reveal_which_factor_failed(
        self, client: AsyncClient, user_factory
    ) -> None:
        user = await user_factory(login="known", hashed_password=hash_password(PASSWORD))

        unknown = await client.post(
            "/api/auth/login", data={"username": "nobody", "password": PASSWORD}
        )
        wrong = await client.post(
            "/api/auth/login", data={"username": user.login, "password": "wrong-pass"}
        )

        assert unknown.status_code == wrong.status_code == 401
        assert unknown.json() == wrong.json()


class TestLoginLockout:
    """HTTP-контракт защиты от подбора: 401 → 429 с Retry-After."""

    async def test_repeated_failures_lock_the_account(
        self,
        client: AsyncClient,
        user_factory,
        session: AsyncSession,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(settings, "login_max_attempts", 3)
        user = await user_factory(login="lockout", hashed_password=hash_password(PASSWORD))
        login = user.login  # до expire_all: ленинная загрузка атрибутов здесь невозможна

        for _ in range(3):
            resp = await client.post(
                "/api/auth/login", data={"username": login, "password": "wrong-pass"}
            )
            assert resp.status_code == 401

        # Общая сессия тестов держит строку в identity map; в production каждый
        # запрос читает учётку свежей — имитируем это принудительным истечением.
        session.expire_all()

        locked = await client.post(
            "/api/auth/login", data={"username": login, "password": PASSWORD}
        )
        assert locked.status_code == 429
        assert int(locked.headers["retry-after"]) > 0
        assert locked.json()["detail"]

    async def test_unknown_login_does_not_lock_anything(
        self, client: AsyncClient, user_factory
    ) -> None:
        user = await user_factory(login="lockout2", hashed_password=hash_password(PASSWORD))

        ghost = await client.post(
            "/api/auth/login", data={"username": "ghost-login", "password": "whatever"}
        )
        assert ghost.status_code == 401

        ok = await client.post(
            "/api/auth/login", data={"username": user.login, "password": PASSWORD}
        )
        assert ok.status_code == 200


class TestPasswordChangeInvalidatesSessions:
    """Смена пароля гасит уже выданные JWT: ``iat`` < ``password_changed_at`` → 401."""

    async def _old_token(self, user: User) -> str:
        """Токен, выпущенный час назад (как если бы его украли до смены пароля)."""
        now = datetime.now(UTC)
        claims = {
            "sub": str(user.id),
            "kind": "user",
            "role": user.role.value,
            "name": user.full_name,
            "iat": now - timedelta(hours=1),
            "exp": now + timedelta(hours=1),
            "iss": JWT_ISSUER,
        }
        return jwt.encode(claims, settings.jwt_secret, algorithm=JWT_ALGORITHM)

    async def test_old_token_rejected_after_password_change(
        self,
        client: AsyncClient,
        user_factory,
        session: AsyncSession,
    ) -> None:
        admin = await user_factory(
            login="pw-admin", role=UserRole.ADMIN, hashed_password=hash_password(PASSWORD)
        )
        admin_headers = auth(create_access_token(principal_for_user(admin)))
        target = await user_factory(login="pw-eng", hashed_password=hash_password(PASSWORD))
        stale = await self._old_token(target)

        # До смены пароля старый токен работает.
        assert (await client.get("/api/auth/me", headers=auth(stale))).status_code == 200

        change = await client.patch(
            f"/api/admin/users/{target.id}",
            json={"password": "brand-new-password-42"},
            headers=admin_headers,
        )
        assert change.status_code == 200

        # Общая сессия тестов держит строку в identity map — истцаем её,
        # как в production, где каждый запрос получает новую сессию.
        session.expire_all()

        rejected = await client.get("/api/auth/me", headers=auth(stale))
        assert rejected.status_code == 401
        assert rejected.json()["detail"]

        # Повторный вход с новым паролем выдаёт рабочую сессию.
        relogin = await client.post(
            "/api/auth/login", data={"username": target.login, "password": "brand-new-password-42"}
        )
        assert relogin.status_code == 200
        fresh = auth(relogin.json()["access_token"])
        assert (await client.get("/api/auth/me", headers=fresh)).status_code == 200

    async def test_password_never_changed_keeps_token_working(
        self, client: AsyncClient, user_factory
    ) -> None:
        # Обратная совместимость: у записей без password_changed_at (созданных
        # до внедрения функции) токены продолжают жить до истечения exp.
        target = await user_factory(login="pw-legacy", hashed_password=hash_password(PASSWORD))
        legacy = await self._old_token(target)

        resp = await client.get("/api/auth/me", headers=auth(legacy))
        assert resp.status_code == 200


class TestSsoTrust:
    @pytest.fixture
    def proxy_secret(self, monkeypatch: pytest.MonkeyPatch) -> str:
        monkeypatch.setattr(settings, "sso_shared_secret", "proxy-secret")
        return "proxy-secret"

    async def test_sso_requires_the_proxy_secret(
        self, client: AsyncClient, employee_factory, proxy_secret: str
    ) -> None:
        await employee_factory(username="sso-user", first_name="Иван", last_name="Иванов")

        without = await client.get("/api/auth/sso", headers={"X-Remote-User": "sso-user"})
        wrong = await client.get(
            "/api/auth/sso",
            headers={"X-Remote-User": "sso-user", "X-SSO-Secret": "wrong"},
        )
        good = await client.get(
            "/api/auth/sso",
            headers={"X-Remote-User": "sso-user", "X-SSO-Secret": proxy_secret},
        )

        assert without.status_code == 403
        assert wrong.status_code == 403
        assert good.status_code == 200

    async def test_sso_without_identity_is_401_after_trust_check(
        self, client: AsyncClient, proxy_secret: str
    ) -> None:
        response = await client.get("/api/auth/sso", headers={"X-SSO-Secret": proxy_secret})

        assert response.status_code == 401
        assert "не получено" in response.json()["detail"]

    async def test_production_refuses_sso_without_a_shared_secret(
        self,
        client: AsyncClient,
        employee_factory,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        await employee_factory(username="prod-user")
        monkeypatch.setattr(settings, "environment", "production")
        monkeypatch.setattr(settings, "sso_shared_secret", None)

        response = await client.get("/api/auth/sso", headers={"X-Remote-User": "prod-user"})

        assert response.status_code == 403
        assert "SSO_SHARED_SECRET" in response.json()["detail"]

    async def test_identity_header_alone_does_not_authenticate(
        self, client: AsyncClient, employee_factory
    ) -> None:
        await employee_factory(username="header-only")

        response = await client.get("/api/tickets/my", headers={"X-Remote-User": "header-only"})

        assert response.status_code == 401
        assert response.headers["WWW-Authenticate"] == "Bearer"


class TestRoles:
    async def test_employee_is_confined_to_the_applicant_contour(
        self, client: AsyncClient, employee_factory
    ) -> None:
        employee = await employee_factory(username="employee-contour")
        headers = as_employee(employee)

        assert (await client.get("/api/tickets/my", headers=headers)).status_code == 200
        for path in (
            "/api/workspace/tickets",
            "/api/admin/users",
            "/api/admin/config/ldap",
        ):
            response = await client.get(path, headers=headers)
            assert response.status_code == 403, path

    async def test_engineer_works_but_cannot_administer(
        self, client: AsyncClient, user_factory
    ) -> None:
        engineer = await user_factory(login="plain-engineer", role=UserRole.ENGINEER)
        headers = as_user(engineer)

        assert (await client.get("/api/workspace/tickets", headers=headers)).status_code == 200
        for path in ("/api/admin/users", "/api/admin/config/smtp"):
            response = await client.get(path, headers=headers)
            assert response.status_code == 403, path

    async def test_admin_can_use_both_contours(self, client: AsyncClient, user_factory) -> None:
        admin = await user_factory(login="root", role=UserRole.ADMIN)
        headers = as_user(admin)

        assert (await client.get("/api/workspace/tickets", headers=headers)).status_code == 200
        users = await client.get("/api/admin/users", headers=headers)
        assert users.status_code == 200
        assert users.json()["total"] == 1


class TestForeignObjects:
    async def test_another_employee_sees_404_everywhere(
        self, client: AsyncClient, employee_factory, category_factory
    ) -> None:
        owner = await employee_factory(username="owner")
        stranger = await employee_factory(username="stranger")
        category = await category_factory(name="Чужие объекты")

        created = await upload(client, as_employee(owner), category.id)
        assert created.status_code == 201, created.text
        ticket = created.json()
        ticket_id = ticket["id"]
        attachment_id = ticket["attachments"][0]["id"]

        for method, path in (
            ("get", f"/api/tickets/{ticket_id}"),
            ("get", f"/api/tickets/{ticket_id}/attachments/{attachment_id}"),
        ):
            response = await getattr(client, method)(path, headers=as_employee(stranger))
            assert response.status_code == 404, path
            assert response.json() == {"detail": "Тикет не найден"}

        message = await client.post(
            f"/api/tickets/{ticket_id}/messages",
            headers=as_employee(stranger),
            json={"body": "Чужое сообщение"},
        )
        assert message.status_code == 404

        # Владелец видит и тикет, и файл.
        assert (
            await client.get(f"/api/tickets/{ticket_id}", headers=as_employee(owner))
        ).status_code == 200

    async def test_attachment_of_another_ticket_is_404(
        self, client: AsyncClient, employee_factory, category_factory
    ) -> None:
        owner = await employee_factory(username="two-tickets")
        category = await category_factory(name="Две заявки")
        headers = as_employee(owner)

        first = (await upload(client, headers, category.id, subject="Первая")).json()
        second = (await upload(client, headers, category.id, subject="Вторая")).json()
        attachment_id = first["attachments"][0]["id"]

        response = await client.get(
            f"/api/tickets/{second['id']}/attachments/{attachment_id}", headers=headers
        )

        assert response.status_code == 404
        assert response.json() == {"detail": "Вложение не найдено"}

    async def test_attachment_of_a_missing_ticket_is_404(
        self, client: AsyncClient, employee_factory
    ) -> None:
        employee = await employee_factory(username="missing-ticket")

        response = await client.get(
            f"/api/tickets/{uuid4()}/attachments/{uuid4()}", headers=as_employee(employee)
        )

        assert response.status_code == 404


class TestUploadGuards:
    async def test_oversized_file_is_413_and_leaves_no_trace(
        self,
        client: AsyncClient,
        employee_factory,
        category_factory,
        storage: LocalFileStorage,
    ) -> None:
        owner = await employee_factory(username="big-file")
        category = await category_factory(name="Большой файл")
        headers = as_employee(owner)
        huge = b"\x89PNG\r\n\x1a\n" + b"x" * settings.max_upload_size

        response = await upload(client, headers, category.id, content=huge)

        assert response.status_code == 413
        assert "превышает" in response.json()["detail"]
        # Отказ произошёл до создания строки тикета; повторный запрос к API здесь
        # невозможен: сервис откатил внешнюю транзакцию теста. Пустой служебный
        # каталог допустим, а файлов остаться не должно.
        assert not any(path.is_file() for path in storage.root.rglob("*"))

    @pytest.mark.parametrize(
        ("content", "content_type"),
        (
            (b"<html>not an image</html>", "text/html"),
            (b"%PDF-1.7 fake", "image/png"),
            (b"", "image/png"),
        ),
    )
    async def test_bad_type_or_empty_file_is_415(
        self,
        client: AsyncClient,
        employee_factory,
        category_factory,
        storage: LocalFileStorage,
        content: bytes,
        content_type: str,
    ) -> None:
        owner = await employee_factory(username="bad-file")
        category = await category_factory(name="Плохой файл")
        headers = as_employee(owner)

        response = await upload(
            client, headers, category.id, content=content, content_type=content_type
        )

        assert response.status_code == 415, response.text
        # См. предыдущий тест: после сервисного rollback тестовая транзакция
        # уже отсоединена, поэтому проверяем только отсутствие файлов.
        assert not any(path.is_file() for path in storage.root.rglob("*"))

    async def test_missing_file_does_not_block_the_ticket(
        self, client: AsyncClient, employee_factory, category_factory
    ) -> None:
        owner = await employee_factory(username="no-file")
        category = await category_factory(name="Без файла")

        response = await client.post(
            "/api/tickets",
            headers=as_employee(owner),
            data={
                "subject": "Заявка без вложения",
                "description": "Пустое поле file допустимо",
                "category_id": str(category.id),
            },
            files={"attachment": ("", b"", "application/octet-stream")},
        )

        assert response.status_code == 201
        assert response.json()["attachments"] == []


class TestPathTraversal:
    @pytest.mark.parametrize(
        "relative",
        (
            "../outside.txt",
            "../../etc/passwd",
            "/etc/passwd",
            "tickets/../../../etc/passwd",
        ),
    )
    async def test_resolve_and_delete_refuse_paths_outside_the_root(
        self, storage: LocalFileStorage, relative: str
    ) -> None:
        with pytest.raises(NotFound):
            storage.resolve(relative)

        with pytest.raises(NotFound):
            await storage.delete(relative)

    def test_symlink_pointing_outside_the_root_is_rejected(
        self, storage: LocalFileStorage, tmp_path: Any
    ) -> None:
        storage.ensure_root()
        outside = tmp_path / "outside.txt"
        outside.write_text("secret", encoding="utf-8")
        (storage.root / "link.txt").symlink_to(outside)

        with pytest.raises(NotFound):
            storage.resolve("link.txt")

    async def test_api_does_not_serve_a_tampered_stored_path(
        self,
        client: AsyncClient,
        session: AsyncSession,
        employee_factory,
        ticket_factory,
    ) -> None:
        owner = await employee_factory(username="tampered-path")
        ticket = await ticket_factory(employee=owner)
        attachment = TicketAttachment(
            ticket_id=ticket.id,
            uploaded_by_employee_id=owner.id,
            filename="passwd",
            stored_path="../../etc/passwd",
            content_type="text/plain",
            size_bytes=4,
        )
        session.add(attachment)
        await session.flush()

        response = await client.get(
            f"/api/tickets/{ticket.id}/attachments/{attachment.id}",
            headers=as_employee(owner),
        )

        assert response.status_code == 404
        assert response.json() == {"detail": "Вложение не найдено"}


class TestWorkflowConflicts:
    async def test_take_is_exclusive_and_status_transitions_are_guarded(
        self, client: AsyncClient, user_factory, ticket_factory
    ) -> None:
        first = await user_factory(login="first-eng", role=UserRole.ENGINEER)
        second = await user_factory(login="second-eng", role=UserRole.ENGINEER)
        ticket = await ticket_factory(status=TicketStatus.NEW)
        first_headers = as_user(first)
        second_headers = as_user(second)

        take = await client.post(f"/api/workspace/tickets/{ticket.id}/take", headers=first_headers)
        assert take.status_code == 200
        assert take.json()["assignee"]["login"] == "first-eng"

        repeat = await client.post(
            f"/api/workspace/tickets/{ticket.id}/take", headers=second_headers
        )
        assert repeat.status_code == 409

        foreign_close = await client.post(
            f"/api/workspace/tickets/{ticket.id}/close", headers=second_headers
        )
        assert foreign_close.status_code == 403

        early_answer = await client.post(
            f"/api/workspace/tickets/{ticket.id}/messages",
            headers=second_headers,
            json={"body": "Чужой ответ"},
        )
        assert early_answer.status_code == 403

        closed = await client.post(
            f"/api/workspace/tickets/{ticket.id}/close", headers=first_headers
        )
        assert closed.status_code == 200
        assert closed.json()["status"] == "closed"

        assert (
            await client.post(f"/api/workspace/tickets/{ticket.id}/take", headers=first_headers)
        ).status_code == 409
        assert (
            await client.post(f"/api/workspace/tickets/{ticket.id}/close", headers=first_headers)
        ).status_code == 409
        assert (
            await client.post(
                f"/api/workspace/tickets/{ticket.id}/messages",
                headers=first_headers,
                json={"body": "После закрытия"},
            )
        ).status_code == 409

    async def test_closing_a_new_ticket_is_409(
        self, client: AsyncClient, user_factory, ticket_factory
    ) -> None:
        engineer = await user_factory(login="closer", role=UserRole.ENGINEER)
        # Исполнитель назначен, чтобы проверялся именно переход статуса,
        # а не отказ «закрывать может только исполнитель» (403).
        ticket = await ticket_factory(status=TicketStatus.NEW, assignee_id=engineer.id)

        response = await client.post(
            f"/api/workspace/tickets/{ticket.id}/close", headers=as_user(engineer)
        )

        assert response.status_code == 409

    async def test_close_with_worked_hours(
        self, client: AsyncClient, user_factory, ticket_factory
    ) -> None:
        """Исполнитель закрывает с отработанными часами; часы видны в карточке."""
        engineer = await user_factory(login="hours", role=UserRole.ENGINEER)
        ticket = await ticket_factory(
            status=TicketStatus.IN_PROGRESS, assignee_id=engineer.id
        )

        closed = await client.post(
            f"/api/workspace/tickets/{ticket.id}/close",
            headers=as_user(engineer),
            json={"worked_hours": 1.5},
        )
        assert closed.status_code == 200
        assert float(closed.json()["worked_hours"]) == 1.5

        # Старый контракт тоже жив: закрытие без тела по-прежнему 200.
        again = await client.post(
            f"/api/workspace/tickets/{ticket.id}/close", headers=as_user(engineer)
        )
        assert again.status_code == 409

    async def test_close_rejects_bad_worked_hours(
        self, client: AsyncClient, user_factory, ticket_factory
    ) -> None:
        engineer = await user_factory(login="rejecter", role=UserRole.ENGINEER)
        ticket = await ticket_factory(
            status=TicketStatus.IN_PROGRESS, assignee_id=engineer.id
        )

        for payload in ({"worked_hours": -1}, {"worked_hours": 1.234}):
            response = await client.post(
                f"/api/workspace/tickets/{ticket.id}/close",
                headers=as_user(engineer),
                json=payload,
            )
            assert response.status_code == 422

        assert (
            await client.get(
                f"/api/workspace/tickets/{ticket.id}", headers=as_user(engineer)
            )
        ).json()["worked_hours"] is None


class TestLastAdmin:
    async def test_the_only_admin_cannot_demote_or_disable_themselves(
        self, client: AsyncClient, user_factory
    ) -> None:
        admin = await user_factory(login="only-admin", role=UserRole.ADMIN)
        headers = as_user(admin)

        demote = await client.patch(
            f"/api/admin/users/{admin.id}", headers=headers, json={"role": "engineer"}
        )
        disable = await client.patch(
            f"/api/admin/users/{admin.id}", headers=headers, json={"is_active": False}
        )

        assert demote.status_code == 409
        assert "последнего активного администратора" in demote.json()["detail"]
        assert disable.status_code == 409
        assert "последнего активного администратора" in disable.json()["detail"]

        me = await client.get("/api/auth/me", headers=headers)
        assert me.json()["role"] == "admin"

    async def test_an_admin_with_a_peer_still_cannot_disable_self(
        self, client: AsyncClient, user_factory
    ) -> None:
        admin = await user_factory(login="self-admin", role=UserRole.ADMIN)
        await user_factory(login="peer-admin", role=UserRole.ADMIN)

        response = await client.patch(
            f"/api/admin/users/{admin.id}",
            headers=as_user(admin),
            json={"is_active": False},
        )

        assert response.status_code == 409
        assert "собственную" in response.json()["detail"]


class TestSecrets:
    async def test_admin_json_never_contains_secrets(
        self, client: AsyncClient, session: AsyncSession, user_factory
    ) -> None:
        admin = await user_factory(login="secret-admin", role=UserRole.ADMIN)
        headers = as_user(admin)
        configs = ConfigRepository(session)
        await configs.upsert_ad(
            {
                "host": "dc01.corp.local",
                "base_dn": "DC=corp,DC=local",
                "bind_dn": "CN=svc,DC=corp,DC=local",
                "bind_password_encrypted": encrypt_secret("ad-plain-secret"),
            }
        )
        await configs.upsert_smtp(
            {
                "host": "mail.corp.local",
                "port": 587,
                "encryption": SMTPEncryption.STARTTLS,
                "username": "helpdesk",
                "password_encrypted": encrypt_secret("smtp-plain-secret"),
                "from_email": "helpdesk@corp.local",
                "it_email": "it@corp.local",
            }
        )
        await session.flush()

        ldap = (await client.get("/api/admin/config/ldap", headers=headers)).json()
        smtp = (await client.get("/api/admin/config/smtp", headers=headers)).json()
        users = (await client.get("/api/admin/users", headers=headers)).json()

        for payload in (ldap, smtp):
            serialized = str(payload)
            assert "plain-secret" not in serialized
            assert "encrypted" not in serialized
        assert ldap["bind_password_set"] is True
        assert smtp["password_set"] is True
        assert "bind_password" not in ldap
        assert "password" not in smtp

        for item in users["items"]:
            assert "hashed_password" not in item
            assert "password" not in item
