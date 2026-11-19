"""API контура заявителя: вход, SSO, категории, заявки, переписка, вложения.

Проверяются коды 401/403/404/409/413/415/422, то, что чужой объект отдаёт 404,
и что уведомление ставится уже после создания записи.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import app.api.routes.auth as auth_routes
import app.api.routes.categories as category_routes
import app.api.routes.tickets as ticket_routes
from app.api.deps import get_session, get_storage
from app.core.config import settings
from app.core.exceptions import IntegrationError, register_error_handlers
from app.core.security import Principal, create_access_token, hash_password
from app.infrastructure.db.models import (
    Employee,
    Ticket,
    TicketAttachment,
    TicketStatus,
    User,
    UserRole,
)
from app.infrastructure.ldap.client import LDAPUser
from app.infrastructure.storage.local import LocalFileStorage
from app.services import auth as auth_module
from app.services import notifications
from app.services.auth import principal_for_employee, principal_for_user

PNG = b"\x89PNG\r\n\x1a\n" + b"p" * 256
PASSWORD = "quite-long-pass"


@pytest.fixture
def api_app(tmp_path: Any, session: AsyncSession) -> FastAPI:
    app = FastAPI()
    register_error_handlers(app)
    for router in (auth_routes.router, category_routes.router, ticket_routes.router):
        app.include_router(router)

    storage = LocalFileStorage(tmp_path / "uploads", max_size=1024 * 1024)
    app.dependency_overrides[get_session] = lambda: session
    app.dependency_overrides[get_storage] = lambda: storage
    app.state.storage = storage
    return app


@pytest.fixture
async def client(api_app: FastAPI) -> AsyncIterator[AsyncClient]:
    async with AsyncClient(
        transport=ASGITransport(app=api_app), base_url="http://helpdesk"
    ) as http:
        yield http


@pytest.fixture(autouse=True)
def scheduled(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Заглушка заданий почты: проверяем факт и порядок постановки.

    Обязательна: реальный job открыл бы сессию на **боевом** движке из другого
    event loop — тесты падали бы с «attached to a different loop», а не по делу.
    """
    calls: dict[str, list[tuple[str, ...]]] = {"created": [], "message": [], "status": []}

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


async def configure_ad(session: AsyncSession) -> None:
    """Рабочая конфигурация AD: секрет шифруется по-настоящему."""
    from app.core.crypto import encrypt_secret
    from app.infrastructure.repositories.configs import ConfigRepository

    await ConfigRepository(session).upsert_ad(
        {
            "host": "dc01.corp.local",
            "port": 636,
            "use_ssl": True,
            "base_dn": "OU=Staff,DC=corp,DC=local",
            "bind_dn": "CN=svc-helpdesk,DC=corp,DC=local",
            "bind_password_encrypted": encrypt_secret("ad-secret"),
        }
    )


def _disposition_name(header: str) -> str:
    """Имя файла из Content-Disposition с учётом RFC 5987 (star-формат)."""
    from urllib.parse import unquote

    for part in header.split(";"):
        part = part.strip()
        if part.startswith("filename*="):
            return unquote(part.split("''", 1)[1])
        if part.startswith("filename="):
            return part.split("=", 1)[1].strip('"')
    raise AssertionError(f"no filename in {header!r}")


def token_for(principal: Principal) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(principal)}"}


def as_employee(employee: Employee) -> dict[str, str]:
    return token_for(principal_for_employee(employee))


def as_user(user: User) -> dict[str, str]:
    return token_for(principal_for_user(user))


class FakeDirectory:
    def __init__(self, result: LDAPUser | None, error: Exception | None = None) -> None:
        self.result = result
        self.error = error
        self.requested: list[str] = []

    def install(self, monkeypatch: pytest.MonkeyPatch) -> FakeDirectory:
        outer = self

        class Client:
            def __init__(self, config: Any) -> None:
                self.config = config

            def fetch_one(self, username: str) -> LDAPUser | None:
                outer.requested.append(username)
                if outer.error:
                    raise outer.error
                return outer.result

        monkeypatch.setattr(auth_module, "LDAPClient", Client)
        return self


class TestLocalLogin:
    async def test_login_returns_token_with_ttl(self, client: AsyncClient, user_factory) -> None:
        await user_factory(login="eng", hashed_password=hash_password(PASSWORD))

        response = await client.post(
            "/api/auth/login", data={"username": "eng", "password": PASSWORD}
        )

        assert response.status_code == 200
        body = response.json()
        assert set(body) == {"access_token", "token_type", "expires_in"}
        assert body["token_type"] == "bearer"
        assert body["expires_in"] == settings.jwt_expire_minutes * 60

    async def test_me_after_login_uses_the_issued_token(
        self, client: AsyncClient, user_factory
    ) -> None:
        user = await user_factory(
            login="eng2", hashed_password=hash_password(PASSWORD), role=UserRole.ADMIN
        )
        token = (
            await client.post("/api/auth/login", data={"username": "eng2", "password": PASSWORD})
        ).json()

        me = await client.get(
            "/api/auth/me", headers={"Authorization": f"Bearer {token['access_token']}"}
        )

        assert me.status_code == 200
        assert me.json() == {
            "id": str(user.id),
            "kind": "user",
            "role": "admin",
            "name": user.full_name,
            "can_convert_pdf": True,
        }

    async def test_empty_password_is_a_form_error(self, client: AsyncClient, user_factory) -> None:
        """Пустое поле — не «неверные данные», а невалидная форма: 422."""
        await user_factory(login="eng_empty", hashed_password=hash_password(PASSWORD))

        response = await client.post(
            "/api/auth/login", data={"username": "eng_empty", "password": ""}
        )

        assert response.status_code == 422

    @pytest.mark.parametrize("password", ["wrong-password!", "short", "x" * 200])
    async def test_wrong_password_is_401_with_challenge(
        self, client: AsyncClient, user_factory, password: str
    ) -> None:
        await user_factory(login="eng3", hashed_password=hash_password(PASSWORD))

        response = await client.post(
            "/api/auth/login", data={"username": "eng3", "password": password}
        )

        assert response.status_code == 401
        assert response.headers["WWW-Authenticate"] == "Bearer"

    async def test_unknown_login_and_wrong_password_are_identical(
        self, client: AsyncClient, user_factory
    ) -> None:
        await user_factory(login="eng4", hashed_password=hash_password(PASSWORD))

        ghost = await client.post(
            "/api/auth/login", data={"username": "nobody", "password": PASSWORD}
        )
        wrong = await client.post(
            "/api/auth/login", data={"username": "eng4", "password": "no-no-no-pass"}
        )

        assert ghost.status_code == wrong.status_code == 401
        assert ghost.json() == wrong.json()

    async def test_deactivated_account_is_403(self, client: AsyncClient, user_factory) -> None:
        await user_factory(login="eng5", hashed_password=hash_password(PASSWORD), is_active=False)

        response = await client.post(
            "/api/auth/login", data={"username": "eng5", "password": PASSWORD}
        )
        assert response.status_code == 403

    async def test_login_requires_form_fields(self, client: AsyncClient) -> None:
        missing_password = await client.post("/api/auth/login", data={"username": "x"})
        missing_all = await client.post("/api/auth/login", data={})

        assert missing_password.status_code == 422
        assert missing_all.status_code == 422


class TestMe:
    async def test_without_token_is_401(self, client: AsyncClient) -> None:
        response = await client.get("/api/auth/me")
        assert response.status_code == 401
        assert response.headers["WWW-Authenticate"] == "Bearer"

    async def test_garbage_token_is_401(self, client: AsyncClient) -> None:
        response = await client.get("/api/auth/me", headers={"Authorization": "Bearer ab.cd.ef"})
        assert response.status_code == 401

    async def test_employee_token_shape(self, client: AsyncClient, employee_factory) -> None:
        employee = await employee_factory(username="smith", first_name="Ann", last_name="Smith")

        me = await client.get("/api/auth/me", headers=as_employee(employee))

        assert me.json() == {
            "id": str(employee.id),
            "kind": "employee",
            "role": "employee",
            "name": "Smith Ann",
            "can_convert_pdf": False,
        }


class TestSso:
    async def test_existing_employee_gets_token(
        self, client: AsyncClient, employee_factory
    ) -> None:
        employee = await employee_factory(username="ivanov")

        response = await client.get("/api/auth/sso", headers={settings.sso_header: "ivanov"})

        assert response.status_code == 200
        token = response.json()["access_token"]
        me = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
        assert me.json()["id"] == str(employee.id)
        assert me.json()["role"] == "employee"

    async def test_lookup_is_case_insensitive(self, client: AsyncClient, employee_factory) -> None:
        employee = await employee_factory(username="petrov")

        response = await client.get("/api/auth/sso", headers={settings.sso_header: "  Petrov "})

        assert response.status_code == 200
        assert create_access_token and employee.id is not None

    async def test_dev_login_is_advertised_only_outside_production(
        self,
        client: AsyncClient,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(settings, "environment", "development")
        monkeypatch.setattr(settings, "sso_shared_secret", None)

        available = await client.get("/api/auth/sso")
        assert available.status_code == 401
        assert available.headers["X-Dev-Login"] == "1"

        monkeypatch.setattr(settings, "environment", "production")
        monkeypatch.setattr(settings, "sso_shared_secret", "proxy-secret")
        hidden = await client.get(
            "/api/auth/sso",
            headers={"X-SSO-Secret": "proxy-secret"},
        )

        assert hidden.status_code == 401
        assert "X-Dev-Login" not in hidden.headers

    async def test_dev_username_query_works_outside_production(
        self,
        client: AsyncClient,
        employee_factory,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        employee = await employee_factory(username="dev-login")
        monkeypatch.setattr(settings, "environment", "development")
        monkeypatch.setattr(settings, "sso_shared_secret", None)

        response = await client.get("/api/auth/sso", params={"username": "dev-login"})

        assert response.status_code == 200
        token = response.json()["access_token"]
        me = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
        assert me.json()["id"] == str(employee.id)
        assert me.json()["kind"] == "employee"

    async def test_dev_username_query_is_ignored_in_production(
        self,
        client: AsyncClient,
        employee_factory,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        await employee_factory(username="dev-prod")
        monkeypatch.setattr(settings, "environment", "production")
        monkeypatch.setattr(settings, "sso_shared_secret", "proxy-secret")

        response = await client.get(
            "/api/auth/sso",
            params={"username": "dev-prod"},
            headers={"X-SSO-Secret": "proxy-secret"},
        )

        assert response.status_code == 401
        assert "не получено" in response.json()["detail"]

    async def test_dev_username_query_requires_no_proxy_secret(
        self,
        client: AsyncClient,
        employee_factory,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        await employee_factory(username="dev-guarded")
        monkeypatch.setattr(settings, "environment", "development")
        monkeypatch.setattr(settings, "sso_shared_secret", "proxy-secret")

        response = await client.get("/api/auth/sso", params={"username": "dev-guarded"})

        assert response.status_code == 403
        assert "доверенный веб-прокси" in response.json()["detail"]

    async def test_unknown_employee_is_imported_from_ad(
        self, client: AsyncClient, session: AsyncSession, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        await configure_ad(session)
        directory = FakeDirectory(
            LDAPUser(
                username="smirnov",
                email="smirnov@corp.local",
                first_name="Пётр",
                last_name="Смирнов",
                department="ИТ",
                phone=None,
                is_active=True,
            )
        ).install(monkeypatch)

        response = await client.get("/api/auth/sso", headers={settings.sso_header: "SMIRNOV"})

        assert response.status_code == 200
        assert directory.requested == ["SMIRNOV"]
        stored = await session.scalar(select(Employee).where(Employee.username == "smirnov"))
        assert stored is not None
        assert (stored.first_name, stored.last_name, stored.department) == ("Пётр", "Смирнов", "ИТ")
        assert stored.last_synced_at is not None

    async def test_absent_in_ad_is_401(
        self, client: AsyncClient, session: AsyncSession, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        await configure_ad(session)
        FakeDirectory(None).install(monkeypatch)

        response = await client.get("/api/auth/sso", headers={settings.sso_header: "ghost"})

        assert response.status_code == 401
        assert "не найден" in response.json()["detail"]

    async def test_ad_failure_is_502(
        self, client: AsyncClient, session: AsyncSession, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        await configure_ad(session)
        FakeDirectory(
            None,
            error=IntegrationError("Active Directory недоступен: LDAPSocketOpenError"),
        ).install(monkeypatch)

        response = await client.get("/api/auth/sso", headers={settings.sso_header: "anyone"})

        assert response.status_code == 502
        assert "недоступен" in response.json()["detail"]

    async def test_missing_header_is_401(self, client: AsyncClient) -> None:
        response = await client.get("/api/auth/sso")
        assert response.status_code == 401

    async def test_inactive_employee_is_403(self, client: AsyncClient, employee_factory) -> None:
        await employee_factory(username="frozen", is_active=False)
        response = await client.get("/api/auth/sso", headers={settings.sso_header: "frozen"})
        assert response.status_code == 403

    async def test_proxy_secret_required_when_configured(
        self, client: AsyncClient, employee_factory, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        await employee_factory(username="guarded")
        monkeypatch.setattr(settings, "sso_shared_secret", "shared-secret-value")

        without = await client.get("/api/auth/sso", headers={settings.sso_header: "guarded"})
        wrong = await client.get(
            "/api/auth/sso", headers={settings.sso_header: "guarded", "X-SSO-Secret": "nope"}
        )
        good = await client.get(
            "/api/auth/sso",
            headers={settings.sso_header: "guarded", "X-SSO-Secret": "shared-secret-value"},
        )

        assert without.status_code == 403
        assert wrong.status_code == 403
        assert good.status_code == 200

    async def test_production_refuses_sso_without_secret(
        self, client: AsyncClient, employee_factory, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        await employee_factory(username="prod")
        monkeypatch.setattr(settings, "environment", "production")
        monkeypatch.setattr(settings, "sso_shared_secret", None)

        response = await client.get("/api/auth/sso", headers={settings.sso_header: "prod"})

        assert response.status_code == 403
        assert "SSO_SHARED_SECRET" in response.json()["detail"]


class TestCategories:
    async def test_active_only_for_any_principal(
        self, client: AsyncClient, employee_factory, engineer, category_factory
    ) -> None:
        employee = await employee_factory(username="caller")
        await category_factory(name="Сеть")
        await category_factory(name="Архив", is_active=False)

        as_staff = await client.get("/api/categories", headers=as_user(engineer))
        as_requester = await client.get("/api/categories", headers=as_employee(employee))
        anonymous = await client.get("/api/categories")

        assert [c["name"] for c in as_staff.json()] == ["Сеть"]
        assert [c["name"] for c in as_requester.json()] == ["Сеть"]
        assert anonymous.status_code == 401


class TestTicketCreation:
    async def _create(
        self,
        client: AsyncClient,
        employee: Employee,
        category_id: UUID,
        *,
        with_file: bool = True,
        filename: str = "screen.png",
        mime: str = "image/png",
        data: dict[str, Any] | None = None,
    ):
        payload = data or {
            "subject": "Принтер печатает полосами",
            "description": "С 3 этажа, с утра",
            "category_id": str(category_id),
        }
        files = {"attachment": (filename, PNG, mime)} if with_file else None
        return await client.post(
            "/api/tickets", headers=as_employee(employee), data=payload, files=files
        )

    async def test_create_with_file_returns_detail(
        self,
        client: AsyncClient,
        employee_factory,
        category_factory,
        session: AsyncSession,
        scheduled,
    ) -> None:
        employee = await employee_factory(username="author", first_name="Иван", last_name="Иванов")
        category = await category_factory(name="Оборудование")

        response = await self._create(client, employee, category.id)

        assert response.status_code == 201
        body = response.json()
        assert body["status"] == "new"
        assert body["subject"] == "Принтер печатает полосами"
        assert body["category"]["name"] == "Оборудование"
        assert body["employee"]["display_name"] == "Иванов Иван"
        assert body["assignee"] is None
        assert [a["filename"] for a in body["attachments"]] == ["screen.png"]
        assert body["attachments"][0]["size_bytes"] == len(PNG)
        assert [log["action"] for log in body["logs"]] == ["created", "attachment_added"]
        assert scheduled.created == [(body["id"],)]
        assert scheduled.message == [] and scheduled.status == []

    async def test_attachment_is_downloadable(
        self,
        client: AsyncClient,
        api_app: FastAPI,
        employee_factory,
        category_factory,
        session: AsyncSession,
    ) -> None:
        employee = await employee_factory(username="upl")
        category = await category_factory()

        response = await self._create(client, employee, category.id)
        ticket_id = response.json()["id"]
        attachment = await session.scalar(
            select(TicketAttachment).where(TicketAttachment.ticket_id == UUID(ticket_id))
        )

        download = await client.get(
            f"/api/tickets/{ticket_id}/attachments/{attachment.id}", headers=as_employee(employee)
        )

        assert download.status_code == 200
        assert download.content == PNG
        assert download.headers["content-type"] == "image/png"
        disposition = download.headers["content-disposition"]
        assert "attachment" in disposition
        assert _disposition_name(disposition) == "screen.png"

    async def test_create_without_file(
        self, client: AsyncClient, employee_factory, category_factory, scheduled
    ) -> None:
        employee = await employee_factory(username="nofile")
        category = await category_factory()

        response = await self._create(client, employee, category.id, with_file=False)

        assert response.status_code == 201
        assert response.json()["attachments"] == []
        assert len(scheduled.created) == 1

    @pytest.mark.parametrize(
        "case", ["short_subject", "blank_description", "bad_uuid", "no_category"]
    )
    async def test_form_validation_is_422(
        self, client: AsyncClient, employee_factory, case: str, scheduled
    ) -> None:
        employee = await employee_factory(username="validator")
        payload: dict[str, str] = {"subject": "Нормальная тема", "description": "Описание"}
        if case == "short_subject":
            payload["subject"] = "аб"
            payload["category_id"] = str(UUID(int=1))
        elif case == "blank_description":
            payload["description"] = "   "
            payload["category_id"] = str(UUID(int=1))
        elif case == "bad_uuid":
            payload["category_id"] = "не-uuid"
        else:
            del payload["description"]

        response = await client.post(
            "/api/tickets",
            headers=as_employee(employee),
            data=payload,
            files={"attachment": ("x.png", PNG, "image/png")},
        )

        assert response.status_code == 422
        assert isinstance(response.json()["detail"], list)
        assert scheduled.created == []

    async def test_unknown_category_is_404(self, client: AsyncClient, employee_factory) -> None:
        import uuid

        employee = await employee_factory(username="nocat")

        response = await self._create(
            client,
            employee,
            uuid.uuid4(),
            data={
                "subject": "Тема заявки",
                "description": "Описание",
                "category_id": str(uuid.uuid4()),
            },
        )
        assert response.status_code == 404

    async def test_inactive_category_is_409(
        self, client: AsyncClient, employee_factory, category_factory
    ) -> None:
        employee = await employee_factory(username="old")
        category = await category_factory(name="Архив", is_active=False)

        response = await self._create(client, employee, category.id)

        assert response.status_code == 409

    async def test_forbidden_mime_is_415(
        self, client: AsyncClient, employee_factory, category_factory, api_app: FastAPI
    ) -> None:
        employee = await employee_factory(username="mime")
        category = await category_factory()

        response = await self._create(
            client, employee, category.id, filename="page.html", mime="text/html"
        )

        assert response.status_code == 415
        assert list(api_app.state.storage.root.rglob("*")) == []

    async def test_too_large_file_is_413_and_leaves_nothing(
        self,
        client: AsyncClient,
        api_app: FastAPI,
        employee_factory,
        category_factory,
        session: AsyncSession,
        scheduled,
    ) -> None:
        employee = await employee_factory(username="big")
        category = await category_factory()

        response = await client.post(
            "/api/tickets",
            headers=as_employee(employee),
            data={
                "subject": "Слишком большой файл",
                "description": "Описание",
                "category_id": str(category.id),
            },
            files={"attachment": ("big.png", PNG + b"z" * (2 * 1024 * 1024), "image/png")},
        )

        assert response.status_code == 413
        assert await session.scalar(select(Ticket)) is None
        root = api_app.state.storage.root
        assert [p for p in root.rglob("*") if p.is_file()] == []
        assert not (root / "tickets").exists() or list((root / "tickets").iterdir()) == []
        assert scheduled.created == []

    async def test_staff_cannot_create_a_request(
        self, client: AsyncClient, engineer, category_factory
    ) -> None:
        category = await category_factory()

        response = await client.post(
            "/api/tickets",
            headers=as_user(engineer),
            data={
                "subject": "От инженера",
                "description": "не должно пройти",
                "category_id": str(category.id),
            },
        )
        assert response.status_code == 403


class TestMyListAndDetail:
    async def test_list_is_paginated_and_own_only(
        self, client: AsyncClient, ticket_factory, employee_factory, category_factory
    ) -> None:
        mine = await employee_factory(username="mine")
        other = await employee_factory(username="theirs")
        for index in range(3):
            await ticket_factory(employee=mine, subject=f"Моя {index}")
        await ticket_factory(employee=other, subject="Чужая")

        first = await client.get("/api/tickets/my?page=1&size=2", headers=as_employee(mine))
        second = await client.get("/api/tickets/my?page=2&size=2", headers=as_employee(mine))

        assert first.status_code == 200
        body = first.json()
        assert set(body) == {"items", "total", "page", "size"}
        assert body["total"] == 3 and len(body["items"]) == 2
        assert len(second.json()["items"]) == 1
        assert all(item["employee"]["username"] == "mine" for item in body["items"])
        assert "messages" not in body["items"][0]

    async def test_status_filter(
        self, client: AsyncClient, ticket_factory, employee_factory
    ) -> None:
        employee = await employee_factory(username="filtered")
        await ticket_factory(employee=employee, status=TicketStatus.NEW)
        await ticket_factory(employee=employee, status=TicketStatus.CLOSED)

        closed = await client.get("/api/tickets/my?status=closed", headers=as_employee(employee))

        assert closed.json()["total"] == 1
        assert closed.json()["items"][0]["status"] == "closed"

    @pytest.mark.parametrize("query", ["?size=1000", "?page=0", "?status=nope"])
    async def test_query_bounds(self, client: AsyncClient, employee_factory, query: str) -> None:
        employee = await employee_factory(username="bounds")
        response = await client.get(f"/api/tickets/my{query}", headers=as_employee(employee))
        assert response.status_code == 422

    async def test_detail_for_owner(
        self, client: AsyncClient, ticket_factory, employee_factory
    ) -> None:
        employee = await employee_factory(username="owner")
        ticket = await ticket_factory(employee=employee)

        response = await client.get(f"/api/tickets/{ticket.id}", headers=as_employee(employee))

        assert response.status_code == 200
        assert response.json()["description"] == ticket.description
        assert set(response.json()) >= {"messages", "logs", "attachments"}

    async def test_foreign_ticket_is_404(
        self, client: AsyncClient, ticket_factory, employee_factory
    ) -> None:
        owner = await employee_factory(username="owner2")
        stranger = await employee_factory(username="stranger2")
        ticket = await ticket_factory(employee=owner)

        response = await client.get(f"/api/tickets/{ticket.id}", headers=as_employee(stranger))

        assert response.status_code == 404
        assert response.json()["detail"] == "Тикет не найден"

    async def test_unknown_and_malformed_ids(self, client: AsyncClient, employee_factory) -> None:
        import uuid

        employee = await employee_factory(username="probe")
        headers = as_employee(employee)

        unknown = await client.get(f"/api/tickets/{uuid.uuid4()}", headers=headers)
        malformed = await client.get("/api/tickets/не-tикет", headers=headers)

        assert unknown.status_code == 404
        assert malformed.status_code == 422

    async def test_staff_cannot_use_the_applicant_routes(
        self, client: AsyncClient, engineer, ticket_factory, employee_factory
    ) -> None:
        employee = await employee_factory(username="owned")
        ticket = await ticket_factory(employee=employee)

        listing = await client.get("/api/tickets/my", headers=as_user(engineer))
        detail = await client.get(f"/api/tickets/{ticket.id}", headers=as_user(engineer))

        assert listing.status_code == 403
        assert detail.status_code == 403


class TestMessages:
    async def test_message_appends_and_notifies(
        self, client: AsyncClient, ticket_factory, employee_factory, scheduled
    ) -> None:
        employee = await employee_factory(username="writer", first_name="Свет", last_name="Кора")
        ticket = await ticket_factory(employee=employee)

        response = await client.post(
            f"/api/tickets/{ticket.id}/messages",
            headers=as_employee(employee),
            json={"body": "Дополню: ошибка повторяется утром"},
        )

        assert response.status_code == 201
        body = response.json()
        assert body["body"] == "Дополню: ошибка повторяется утром"
        assert body["author_kind"] == "employee"
        assert body["author_name"] == "Кора Свет"
        assert scheduled.message == [(str(ticket.id), body["id"])]

    async def test_message_reopens_closed_ticket(
        self, client: AsyncClient, ticket_factory, employee_factory
    ) -> None:
        employee = await employee_factory(username="opener2")
        ticket = await ticket_factory(employee=employee, status=TicketStatus.CLOSED, closed_at=None)

        posted = await client.post(
            f"/api/tickets/{ticket.id}/messages",
            headers=as_employee(employee),
            json={"body": "Снова не работает"},
        )
        detail = await client.get(f"/api/tickets/{ticket.id}", headers=as_employee(employee))

        assert posted.status_code == 201
        assert detail.json()["status"] == "in_progress"
        assert [log["action"] for log in detail.json()["logs"]] == ["reopened", "message_added"]

    async def test_message_to_foreign_ticket_is_404(
        self, client: AsyncClient, ticket_factory, employee_factory, scheduled
    ) -> None:
        owner = await employee_factory(username="own")
        stranger = await employee_factory(username="not_owner")
        ticket = await ticket_factory(employee=owner)

        response = await client.post(
            f"/api/tickets/{ticket.id}/messages",
            headers=as_employee(stranger),
            json={"body": "чужое сообщение"},
        )

        assert response.status_code == 404
        assert scheduled.message == []

    @pytest.mark.parametrize("body", [{"body": ""}, {"body": "   "}, {}, {"body": "x" * 10001}])
    async def test_body_validation(
        self, client: AsyncClient, ticket_factory, employee_factory, body: dict[str, str]
    ) -> None:
        employee = await employee_factory(username="validator2")
        ticket = await ticket_factory(employee=employee)

        response = await client.post(
            f"/api/tickets/{ticket.id}/messages", headers=as_employee(employee), json=body
        )
        assert response.status_code == 422

    async def test_staff_cannot_post_into_applicant_chat(
        self, client: AsyncClient, ticket_factory, employee_factory, engineer
    ) -> None:
        employee = await employee_factory(username="own2")
        ticket = await ticket_factory(employee=employee)

        response = await client.post(
            f"/api/tickets/{ticket.id}/messages",
            headers=as_user(engineer),
            json={"body": "ответ инженера не здесь"},
        )
        assert response.status_code == 403


class TestAttachmentDownload:
    async def _ticket_with_file(
        self,
        client: AsyncClient,
        employee: Employee,
        api_app: FastAPI,
        session: AsyncSession,
        category_id: UUID,
    ) -> tuple[str, str]:
        created = await client.post(
            "/api/tickets",
            headers=as_employee(employee),
            data={
                "subject": "Заявка с файлом",
                "description": "Описание",
                "category_id": str(category_id),
            },
            files={"attachment": ("отчёт.png", PNG, "image/png")},
        )
        ticket_id = created.json()["id"]
        attachment = await session.scalar(
            select(TicketAttachment).where(TicketAttachment.ticket_id == UUID(ticket_id))
        )
        return ticket_id, str(attachment.id)

    async def test_owner_downloads(
        self,
        client: AsyncClient,
        api_app: FastAPI,
        employee_factory,
        category_factory,
        session: AsyncSession,
    ) -> None:
        employee = await employee_factory(username="downloader")
        category = await category_factory()
        ticket_id, attachment_id = await self._ticket_with_file(
            client, employee, api_app, session, category.id
        )

        response = await client.get(
            f"/api/tickets/{ticket_id}/attachments/{attachment_id}", headers=as_employee(employee)
        )

        assert response.status_code == 200
        assert response.content == PNG
        assert response.headers["content-type"] == "image/png"
        assert _disposition_name(response.headers["content-disposition"]) == "отчёт.png"

    async def test_staff_may_download(
        self,
        client: AsyncClient,
        api_app: FastAPI,
        employee_factory,
        engineer,
        category_factory,
        session: AsyncSession,
    ) -> None:
        employee = await employee_factory(username="owner3")
        category = await category_factory()
        ticket_id, attachment_id = await self._ticket_with_file(
            client, employee, api_app, session, category.id
        )

        response = await client.get(
            f"/api/tickets/{ticket_id}/attachments/{attachment_id}", headers=as_user(engineer)
        )
        assert response.status_code == 200

    async def test_stranger_gets_404(
        self,
        client: AsyncClient,
        api_app: FastAPI,
        employee_factory,
        category_factory,
        session: AsyncSession,
    ) -> None:
        owner = await employee_factory(username="owner4")
        stranger = await employee_factory(username="stranger4")
        category = await category_factory()
        ticket_id, attachment_id = await self._ticket_with_file(
            client, owner, api_app, session, category.id
        )

        response = await client.get(
            f"/api/tickets/{ticket_id}/attachments/{attachment_id}", headers=as_employee(stranger)
        )
        assert response.status_code == 404

    async def test_anonymous_is_401(
        self,
        client: AsyncClient,
        api_app: FastAPI,
        employee_factory,
        category_factory,
        session: AsyncSession,
    ) -> None:
        owner = await employee_factory(username="owner5")
        category = await category_factory()
        ticket_id, attachment_id = await self._ticket_with_file(
            client, owner, api_app, session, category.id
        )

        response = await client.get(f"/api/tickets/{ticket_id}/attachments/{attachment_id}")
        assert response.status_code == 401

    async def test_missing_file_on_disk_is_404(
        self,
        client: AsyncClient,
        api_app: FastAPI,
        employee_factory,
        category_factory,
        session: AsyncSession,
    ) -> None:
        owner = await employee_factory(username="owner6")
        category = await category_factory()
        ticket_id, attachment_id = await self._ticket_with_file(
            client, owner, api_app, session, category.id
        )
        storage: LocalFileStorage = api_app.state.storage
        attachment = await session.get(TicketAttachment, UUID(attachment_id))
        (storage.root / attachment.stored_path).unlink()

        response = await client.get(
            f"/api/tickets/{ticket_id}/attachments/{attachment_id}", headers=as_employee(owner)
        )
        assert response.status_code == 404

    async def test_attachment_of_another_ticket_is_404(
        self,
        client: AsyncClient,
        api_app: FastAPI,
        employee_factory,
        category_factory,
        session: AsyncSession,
    ) -> None:
        owner = await employee_factory(username="owner7")
        category = await category_factory()
        first, attachment_id = await self._ticket_with_file(
            client, owner, api_app, session, category.id
        )
        second = await client.post(
            "/api/tickets",
            headers=as_employee(owner),
            data={
                "subject": "Вторая заявка",
                "description": "Описание",
                "category_id": str(category.id),
            },
        )

        response = await client.get(
            f"/api/tickets/{second.json()['id']}/attachments/{attachment_id}",
            headers=as_employee(owner),
        )
        assert response.status_code == 404
