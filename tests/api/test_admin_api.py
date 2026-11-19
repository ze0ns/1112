"""API рабочего места инженера и панели администратора.

Проверяется и граница контуров (заявитель не проходит в ``/api/workspace`` и
``/api/admin``), и то, что секреты не покидают JSON.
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
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

import app.api.routes.admin as admin_routes
import app.api.routes.auth as auth_routes
import app.api.routes.categories as public_categories_routes
import app.api.routes.workspace as workspace_routes
from app.api.deps import get_session, get_storage
from app.core.crypto import encrypt_secret
from app.core.exceptions import register_error_handlers
from app.core.security import Principal, create_access_token, hash_password
from app.infrastructure.db.models import (
    ADConfiguration,
    Employee,
    SMTPConfiguration,
    TicketStatus,
    User,
    UserRole,
)
from app.infrastructure.storage.local import LocalFileStorage
from app.services import notifications
from app.services.auth import principal_for_employee, principal_for_user
from app.workers import jobs

PASSWORD = "quite-long-pass"


@pytest.fixture(autouse=True)
def background(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Заглушки фоновых заданий.

    Без них реальный job открыл бы сессию на боевом движке из другого event
    loop, и тесты падали бы не по делу.
    """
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
def api_app(tmp_path: Any, session: AsyncSession) -> FastAPI:
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(auth_routes.router)
    app.include_router(public_categories_routes.router)
    app.include_router(workspace_routes.router)
    app.include_router(admin_routes.router)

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


@pytest.fixture
async def job_factory(test_database_url: str) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """Отдельный движок: фон работает со своей сессией, а не с request-сессией."""
    from sqlalchemy import text

    engine = create_async_engine(test_database_url)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    finally:
        async with engine.begin() as connection:
            for table in (
                "ticket_attachments",
                "ticket_logs",
                "ticket_messages",
                "tickets",
                "phonebook_nodes",
                "categories",
                "employees",
                "users",
                "ad_configuration",
                "smtp_configuration",
            ):
                await connection.execute(text(f"TRUNCATE {table} CASCADE"))
        await engine.dispose()


def bearer(principal: Principal) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(principal)}"}


async def call(
    client: AsyncClient,
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    json: Any = None,
) -> Any:
    """httpx принимает json только у небезопасных методов — скрываем это здесь."""
    request = getattr(client, method)
    if method in {"post", "put", "patch"}:
        return await request(url, headers=headers, json=json)
    return await request(url, headers=headers)


as_staff = principal_for_user
as_applicant = principal_for_employee


class TestContourIsolation:
    @pytest.mark.parametrize(
        "method,path",
        [
            ("get", "/api/workspace/tickets"),
            ("get", "/api/workspace/tickets/{id}"),
            ("post", "/api/workspace/tickets/{id}/take"),
            ("post", "/api/workspace/tickets/{id}/close"),
            ("post", "/api/workspace/tickets/{id}/messages"),
        ],
    )
    async def test_applicant_is_forbidden_from_workspace(
        self, client: AsyncClient, method: str, path: str, employee_factory, ticket_factory
    ) -> None:
        employee = await employee_factory(username="peeker")
        ticket = await ticket_factory(employee=employee)
        url = path.format(id=ticket.id)
        payload = {"body": "попытка"} if path.endswith("messages") else None

        response = await call(
            client, method, url, headers=bearer(as_applicant(employee)), json=payload
        )

        assert response.status_code == 403

    @pytest.mark.parametrize(
        "method,path",
        [
            ("get", "/api/admin/categories"),
            ("post", "/api/admin/categories"),
            ("patch", "/api/admin/categories/{id}"),
            ("delete", "/api/admin/categories/{id}"),
            ("get", "/api/admin/users"),
            ("post", "/api/admin/users"),
            ("patch", "/api/admin/users/{id}"),
            ("get", "/api/admin/config/ldap"),
            ("put", "/api/admin/config/ldap"),
            ("get", "/api/admin/config/smtp"),
            ("put", "/api/admin/config/smtp"),
            ("post", "/api/admin/config/smtp/test"),
            ("get", "/api/admin/employees"),
            ("post", "/api/admin/employees/sync"),
            ("get", "/api/admin/phonebook/nodes"),
            ("post", "/api/admin/phonebook/nodes"),
            ("patch", "/api/admin/phonebook/nodes/{id}"),
            ("delete", "/api/admin/phonebook/nodes/{id}"),
            ("post", "/api/admin/phonebook/nodes/{id}/employees/order"),
        ],
    )
    async def test_anonymous_is_unauthorized(
        self, client: AsyncClient, method: str, path: str
    ) -> None:
        url = path.format(id=UUID(int=1))
        body = {} if method in {"post", "put", "patch"} else None

        response = await call(client, method, url, json=body)

        assert response.status_code == 401
        assert response.headers["WWW-Authenticate"] == "Bearer"

    @pytest.mark.parametrize(
        "method,path",
        [
            ("get", "/api/admin/categories"),
            ("get", "/api/admin/users"),
            ("get", "/api/admin/config/ldap"),
            ("get", "/api/admin/config/smtp"),
            ("get", "/api/admin/employees"),
            ("post", "/api/admin/employees/sync"),
            ("get", "/api/admin/phonebook/nodes"),
            ("post", "/api/admin/phonebook/nodes"),
        ],
    )
    async def test_engineer_is_forbidden_from_admin(
        self, client: AsyncClient, method: str, path: str, engineer
    ) -> None:
        response = await call(client, method, path, headers=bearer(as_staff(engineer)))
        assert response.status_code == 403

    async def test_applicant_is_forbidden_from_admin(
        self, client: AsyncClient, employee_factory
    ) -> None:
        employee = await employee_factory(username="intruder")
        response = await client.get("/api/admin/users", headers=bearer(as_applicant(employee)))
        assert response.status_code == 403


class TestWorkspacePool:
    async def test_sees_all_company_tickets_with_filters(
        self, client: AsyncClient, engineer, ticket_factory, employee_factory, admin
    ) -> None:
        a = await employee_factory(username="a")
        b = await employee_factory(username="b")
        await ticket_factory(employee=a, assignee_id=engineer.id, status=TicketStatus.IN_PROGRESS)
        await ticket_factory(employee=b)
        await ticket_factory(employee=b, assignee_id=admin.id, status=TicketStatus.CLOSED)

        headers = bearer(as_staff(engineer))
        everything = await client.get("/api/workspace/tickets", headers=headers)
        in_progress = await client.get("/api/workspace/tickets?status=in_progress", headers=headers)
        mine = await client.get("/api/workspace/tickets?mine=true", headers=headers)
        fresh = await client.get("/api/workspace/tickets?unassigned=true", headers=headers)
        page2 = await client.get("/api/workspace/tickets?page=2&size=2", headers=headers)

        assert everything.json()["total"] == 3
        assert in_progress.json()["total"] == 1
        assert mine.json()["total"] == 1
        assert fresh.json()["total"] == 1
        assert len(page2.json()["items"]) == 1
        assert set(everything.json()) == {"items", "total", "page", "size"}
        assert "messages" not in everything.json()["items"][0]

    async def test_detail_and_missing(
        self, client: AsyncClient, engineer, ticket_factory, employee_factory
    ) -> None:
        applicant = await employee_factory(
            username="own", phone="+7 999 000-11-22", department="Бухгалтерия"
        )
        ticket = await ticket_factory(employee=applicant)
        headers = bearer(as_staff(engineer))

        detail = await client.get(f"/api/workspace/tickets/{ticket.id}", headers=headers)
        pool = await client.get("/api/workspace/tickets", headers=headers)
        unknown = await client.get(f"/api/workspace/tickets/{UUID(int=1)}", headers=headers)
        malformed = await client.get("/api/workspace/tickets/не-tикет", headers=headers)

        assert detail.status_code == 200
        card = detail.json()
        assert card["employee"]["display_name"] == applicant.last_name + " " + applicant.first_name
        # Инженер должен видеть, как связаться с заявителем.
        assert card["employee"]["phone"] == "+7 999 000-11-22"
        assert card["employee"]["department"] == "Бухгалтерия"
        assert card["employee"]["email"] == "ivanov@corp.local"
        # В пункте списка контакты не нужны и не должны утекать.
        assert "phone" not in pool.json()["items"][0]["employee"]
        assert unknown.status_code == 404
        assert malformed.status_code == 422


class TestTakeAndClose:
    async def test_take_then_close_by_the_same_engineer(
        self, client: AsyncClient, engineer, ticket_factory, background
    ) -> None:
        ticket = await ticket_factory()
        headers = bearer(as_staff(engineer))

        taken = await client.post(f"/api/workspace/tickets/{ticket.id}/take", headers=headers)
        answered = await client.post(
            f"/api/workspace/tickets/{ticket.id}/messages",
            headers=headers,
            json={"body": "Смотрим"},
        )
        closed = await client.post(f"/api/workspace/tickets/{ticket.id}/close", headers=headers)

        assert taken.status_code == 200
        assert taken.json()["status"] == "in_progress"
        assert taken.json()["assignee"]["login"] == engineer.login
        assert answered.status_code == 201
        assert answered.json()["author_kind"] == "user"
        assert closed.status_code == 200
        assert closed.json()["status"] == "closed"
        assert closed.json()["closed_at"] is not None
        assert background.status == [
            (str(ticket.id), "new", "in_progress"),
            (str(ticket.id), "in_progress", "closed"),
        ]
        assert background.message == [(str(ticket.id), answered.json()["id"])]

    async def test_take_is_single_winner(
        self, client: AsyncClient, engineer, user_factory, ticket_factory, background
    ) -> None:
        rival = await user_factory(login="rival", role=UserRole.ENGINEER)
        ticket = await ticket_factory()

        first = await client.post(
            f"/api/workspace/tickets/{ticket.id}/take", headers=bearer(as_staff(engineer))
        )
        second = await client.post(
            f"/api/workspace/tickets/{ticket.id}/take", headers=bearer(as_staff(rival))
        )
        again = await client.post(
            f"/api/workspace/tickets/{ticket.id}/take", headers=bearer(as_staff(engineer))
        )

        assert first.status_code == 200
        assert second.status_code == 409
        assert again.status_code == 409
        assert "уже взят" in second.json()["detail"]
        assert len(background.status) == 1

    async def test_take_closed_is_409(self, client: AsyncClient, engineer, ticket_factory) -> None:
        ticket = await ticket_factory(status=TicketStatus.CLOSED)

        response = await client.post(
            f"/api/workspace/tickets/{ticket.id}/take", headers=bearer(as_staff(engineer))
        )
        assert response.status_code == 409
        assert "Закрытый" in response.json()["detail"]

    async def test_close_requires_be_the_assignee(
        self, client: AsyncClient, engineer, user_factory, ticket_factory
    ) -> None:
        other = await user_factory(login="other", role=UserRole.ENGINEER)
        ticket = await ticket_factory(assignee_id=other.id, status=TicketStatus.IN_PROGRESS)

        forbidden = await client.post(
            f"/api/workspace/tickets/{ticket.id}/close", headers=bearer(as_staff(engineer))
        )
        allowed = await client.post(
            f"/api/workspace/tickets/{ticket.id}/close", headers=bearer(as_staff(other))
        )

        assert forbidden.status_code == 403
        assert allowed.status_code == 200

    async def test_admin_closes_foreign_ticket(
        self, client: AsyncClient, admin, engineer, ticket_factory
    ) -> None:
        ticket = await ticket_factory(assignee_id=engineer.id, status=TicketStatus.IN_PROGRESS)

        response = await client.post(
            f"/api/workspace/tickets/{ticket.id}/close", headers=bearer(as_staff(admin))
        )

        assert response.status_code == 200
        assert response.json()["assignee"]["id"] == str(engineer.id)

    async def test_double_close_is_409(self, client: AsyncClient, engineer, ticket_factory) -> None:
        ticket = await ticket_factory(assignee_id=engineer.id, status=TicketStatus.IN_PROGRESS)
        headers = bearer(as_staff(engineer))

        await client.post(f"/api/workspace/tickets/{ticket.id}/close", headers=headers)
        again = await client.post(f"/api/workspace/tickets/{ticket.id}/close", headers=headers)

        assert again.status_code == 409


class TestWorkspaceMessages:
    async def test_engineer_must_take_before_answering(
        self, client: AsyncClient, engineer, ticket_factory, background
    ) -> None:
        ticket = await ticket_factory(assignee_id=engineer.id, status=TicketStatus.NEW)

        response = await client.post(
            f"/api/workspace/tickets/{ticket.id}/messages",
            headers=bearer(as_staff(engineer)),
            json={"body": "преждевременно"},
        )

        assert response.status_code == 409
        assert background.message == []

    async def test_non_assignee_cannot_answer(
        self, client: AsyncClient, engineer, user_factory, ticket_factory
    ) -> None:
        other = await user_factory(login="other2", role=UserRole.ENGINEER)
        ticket = await ticket_factory(assignee_id=other.id, status=TicketStatus.IN_PROGRESS)

        response = await client.post(
            f"/api/workspace/tickets/{ticket.id}/messages",
            headers=bearer(as_staff(engineer)),
            json={"body": "не мой"},
        )
        assert response.status_code == 403

    async def test_admin_answers_anywhere_and_does_not_reopen(
        self, client: AsyncClient, admin, ticket_factory
    ) -> None:
        closed = await ticket_factory(status=TicketStatus.CLOSED, closed_at=None)

        response = await client.post(
            f"/api/workspace/tickets/{closed.id}/messages",
            headers=bearer(as_staff(admin)),
            json={"body": "уточнение админа"},
        )
        detail = await client.get(
            f"/api/workspace/tickets/{closed.id}", headers=bearer(as_staff(admin))
        )

        assert response.status_code == 201
        assert detail.json()["status"] == "closed"

    @pytest.mark.parametrize("body", [{"body": ""}, {"body": "  "}, {}, {"body": "x" * 10001}])
    async def test_validation(
        self, client: AsyncClient, engineer, ticket_factory, body: dict[str, str]
    ) -> None:
        ticket = await ticket_factory(assignee_id=engineer.id, status=TicketStatus.IN_PROGRESS)

        response = await client.post(
            f"/api/workspace/tickets/{ticket.id}/messages",
            headers=bearer(as_staff(engineer)),
            json=body,
        )
        assert response.status_code == 422

    async def test_unknown_ticket_message_is_404(self, client: AsyncClient, engineer) -> None:
        response = await client.post(
            f"/api/workspace/tickets/{UUID(int=9)}/messages",
            headers=bearer(as_staff(engineer)),
            json={"body": "нет такого"},
        )
        assert response.status_code == 404


class TestAdminCategories:
    async def test_lists_inactive_too(
        self, client: AsyncClient, admin, category_factory, engineer
    ) -> None:  # noqa: E501
        await category_factory(name="Активная")
        await category_factory(name="Скрытая", is_active=False)
        headers = bearer(as_staff(admin))

        admin_list = await client.get("/api/admin/categories", headers=headers)
        public_list = await client.get("/api/categories", headers=bearer(as_staff(engineer)))

        assert [c["name"] for c in admin_list.json()] == ["Активная", "Скрытая"]
        assert [c["name"] for c in public_list.json()] == ["Активная"]

    async def test_crud_cycle(self, client: AsyncClient, admin, category_factory) -> None:
        headers = bearer(as_staff(admin))

        created = await client.post(
            "/api/admin/categories",
            headers=headers,
            json={"name": "Доступы", "description": "Права"},
        )
        patched = await client.patch(
            f"/api/admin/categories/{created.json()['id']}",
            headers=headers,
            json={"description": "Доступы к файлам"},
        )
        deleted = await client.delete(
            f"/api/admin/categories/{created.json()['id']}", headers=headers
        )
        remaining = await client.get("/api/admin/categories", headers=headers)
        public = await client.get("/api/categories", headers=headers)

        assert created.status_code == 201 and created.json()["description"] == "Права"
        assert patched.json()["description"] == "Доступы к файлам"
        assert patched.json()["is_active"] is True  # description не трогает активность
        assert deleted.json()["is_active"] is False
        assert len(remaining.json()) == 1, "мягкое удаление: строка осталась"
        assert public.json() == []

    async def test_duplicate_name_is_409(
        self, client: AsyncClient, admin, category_factory
    ) -> None:
        await category_factory(name="Сеть")

        response = await client.post(
            "/api/admin/categories", headers=bearer(as_staff(admin)), json={"name": "Сеть"}
        )

        assert response.status_code == 409

    @pytest.mark.parametrize("payload", [{"name": ""}, {"name": "   "}, {}, {"title": "x"}])
    async def test_validation_and_extra_fields(
        self, client: AsyncClient, admin, payload: dict[str, str]
    ) -> None:
        response = await client.post(
            "/api/admin/categories", headers=bearer(as_staff(admin)), json=payload
        )
        assert response.status_code == 422

    async def test_unknown_ids_are_404(self, client: AsyncClient, admin) -> None:
        headers = bearer(as_staff(admin))

        patch = await client.patch(
            f"/api/admin/categories/{UUID(int=3)}", headers=headers, json={"name": "X"}
        )
        delete = await client.delete(f"/api/admin/categories/{UUID(int=3)}", headers=headers)

        assert patch.status_code == 404
        assert delete.status_code == 404


class TestAdminUsers:
    async def test_list_with_search_and_no_password(
        self, client: AsyncClient, admin, user_factory, session: AsyncSession
    ) -> None:
        await user_factory(login="ivan", full_name="Иван Царёв", role=UserRole.ENGINEER)
        await user_factory(
            login="anna", full_name="Анна Смирнова", role=UserRole.ENGINEER, is_active=False
        )

        everything = await client.get("/api/admin/users", headers=bearer(as_staff(admin)))
        found = await client.get("/api/admin/users?q=anna", headers=bearer(as_staff(admin)))
        active = await client.get(
            "/api/admin/users?include_inactive=false", headers=bearer(as_staff(admin))
        )

        assert everything.json()["total"] == 3  # админ из фикстуры + двое
        assert [u["login"] for u in found.json()["items"]] == ["anna"]
        assert active.json()["total"] == 2
        assert "hashed_password" not in everything.text
        assert set(everything.json()["items"][0]) == {
            "id",
            "login",
            "full_name",
            "email",
            "role",
            "is_active",
        }

    async def test_create_login_and_role(
        self, client: AsyncClient, admin, session: AsyncSession
    ) -> None:
        response = await client.post(
            "/api/admin/users",
            headers=bearer(as_staff(admin)),
            json={
                "login": "Petrov.P",
                "password": PASSWORD,
                "full_name": "Пётр Петров",
                "email": "Petrov@Corp.Local",
                "role": "engineer",
            },
        )
        stored = await session.scalar(select(User).where(User.login == "petrov.p"))

        assert response.status_code == 201
        assert response.json()["login"] == "petrov.p"
        assert response.json()["email"] == "petrov@corp.local"
        assert stored is not None and stored.hashed_password != PASSWORD
        assert PASSWORD not in response.text

    async def test_duplicate_login_is_409(self, client: AsyncClient, admin, user_factory) -> None:
        await user_factory(login="dup")

        response = await client.post(
            "/api/admin/users",
            headers=bearer(as_staff(admin)),
            json={"login": "DUP", "password": PASSWORD, "full_name": "Дубль"},
        )
        assert response.status_code == 409

    @pytest.mark.parametrize(
        "payload",
        [
            {"login": "ok", "password": "123", "full_name": "F"},
            {"password": PASSWORD, "full_name": "  "},
        ],
    )
    async def test_validation(self, client: AsyncClient, admin, payload: dict[str, str]) -> None:
        response = await client.post(
            "/api/admin/users", headers=bearer(as_staff(admin)), json=payload
        )
        assert response.status_code == 422

    async def test_password_change_enables_login_with_the_new_one(
        self, client: AsyncClient, admin, user_factory
    ) -> None:
        engineer = await user_factory(
            login="rotator", hashed_password=hash_password("old-long-pass")
        )

        patched = await client.patch(
            f"/api/admin/users/{engineer.id}",
            headers=bearer(as_staff(admin)),
            json={"password": PASSWORD},
        )
        old_login = await client.post(
            "/api/auth/login", data={"username": "rotator", "password": "old-long-pass"}
        )
        new_login = await client.post(
            "/api/auth/login", data={"username": "rotator", "password": PASSWORD}
        )

        assert patched.status_code == 200
        assert "hashed_password" not in patched.text
        assert old_login.status_code == 401
        assert new_login.status_code == 200

    async def test_update_profile_fields(self, client: AsyncClient, admin, user_factory) -> None:
        engineer = await user_factory(login="profile", full_name="Старое Имя")

        patched = await client.patch(
            f"/api/admin/users/{engineer.id}",
            headers=bearer(as_staff(admin)),
            json={"full_name": "Новое Имя", "email": "new@corp.local", "role": "admin"},
        )

        assert patched.json()["full_name"] == "Новое Имя"
        assert patched.json()["email"] == "new@corp.local"
        assert patched.json()["role"] == "admin"

    async def test_last_admin_is_protected(
        self, client: AsyncClient, admin, session: AsyncSession
    ) -> None:
        headers = bearer(as_staff(admin))

        deactivated = await client.patch(
            f"/api/admin/users/{admin.id}", headers=headers, json={"is_active": False}
        )
        demoted = await client.patch(
            f"/api/admin/users/{admin.id}", headers=headers, json={"role": "engineer"}
        )
        still = await session.scalar(select(User).where(User.id == admin.id))

        assert deactivated.status_code == 409
        assert demoted.status_code == 409
        assert "последнего активного администратора" in deactivated.json()["detail"]
        assert still is not None and still.is_active is True and still.role is UserRole.ADMIN

    async def test_self_deactivation_is_blocked_even_with_a_peer(
        self, client: AsyncClient, admin, user_factory
    ) -> None:
        await user_factory(login="admin2", role=UserRole.ADMIN)
        headers = bearer(as_staff(admin))

        response = await client.patch(
            f"/api/admin/users/{admin.id}", headers=headers, json={"is_active": False}
        )
        assert response.status_code == 409
        assert "собственну" in response.json()["detail"]

    async def test_a_peer_admin_can_be_deactivated(
        self, client: AsyncClient, admin, user_factory
    ) -> None:
        peer = await user_factory(login="admin2", role=UserRole.ADMIN)

        response = await client.patch(
            f"/api/admin/users/{peer.id}",
            headers=bearer(as_staff(admin)),
            json={"is_active": False},
        )

        assert response.status_code == 200
        assert response.json()["is_active"] is False

    async def test_unknown_user_is_404(self, client: AsyncClient, admin) -> None:
        response = await client.patch(
            f"/api/admin/users/{UUID(int=11)}",
            headers=bearer(as_staff(admin)),
            json={"full_name": "Нет"},
        )
        assert response.status_code == 404


class TestAdminConfig:
    async def test_ldap_defaults_have_no_secret(
        self, client: AsyncClient, admin, session: AsyncSession
    ) -> None:
        response = await client.get("/api/admin/config/ldap", headers=bearer(as_staff(admin)))

        body = response.json()
        assert response.status_code == 200
        assert body["bind_password_set"] is False
        assert "bind_password" not in body and "bind_password_encrypted" not in body
        assert set(body) == {
            "host",
            "port",
            "use_ssl",
            "base_dn",
            "bind_dn",
            "user_filter",
            "bind_password_set",
            "last_sync_at",
            "last_sync_status",
            "last_sync_error",
        }

    async def test_put_ldap_encrypts_and_keeps_secret_on_blank(
        self, client: AsyncClient, admin, session: AsyncSession
    ) -> None:
        headers = bearer(as_staff(admin))

        first = await client.put(
            "/api/admin/config/ldap",
            headers=headers,
            json={
                "host": "dc01.corp.local",
                "base_dn": "DC=corp,DC=local",
                "bind_password": "s3cret-ad",
            },
        )
        stored_after_first = await session.scalar(select(ADConfiguration))
        second = await client.put(
            "/api/admin/config/ldap", headers=headers, json={"host": "dc02", "bind_password": ""}
        )
        stored_after_second = await session.scalar(select(ADConfiguration))

        assert first.json()["bind_password_set"] is True
        assert "s3cret-ad" not in first.text
        assert stored_after_first.bind_password_encrypted != "s3cret-ad"
        assert stored_after_first.bind_password_encrypted.startswith("gAAAAA")
        assert second.json()["host"] == "dc02"
        assert (
            stored_after_second.bind_password_encrypted
            == stored_after_first.bind_password_encrypted
        )

    async def test_put_rejects_unknown_and_out_of_range(self, client: AsyncClient, admin) -> None:
        headers = bearer(as_staff(admin))

        unknown = await client.put(
            "/api/admin/config/ldap", headers=headers, json={"password": "x"}
        )
        bad_port = await client.put("/api/admin/config/ldap", headers=headers, json={"port": 70000})
        empty = await client.put("/api/admin/config/ldap", headers=headers, json={})

        assert unknown.status_code == 422
        assert bad_port.status_code == 422
        assert empty.status_code == 422

    async def test_smtp_validation_and_secret_flag(
        self, client: AsyncClient, admin, session: AsyncSession
    ) -> None:
        headers = bearer(as_staff(admin))

        bad_email = await client.put(
            "/api/admin/config/smtp", headers=headers, json={"from_email": "not-an-email"}
        )
        saved = await client.put(
            "/api/admin/config/smtp",
            headers=headers,
            json={
                "host": "mail.corp.local",
                "port": 465,
                "encryption": "ssl",
                "from_email": "Helpdesk@Corp.Local",
                "it_email": "it-queue@corp.local",
                "password": "smtp-s3cret",
            },
        )
        stored = await session.scalar(select(SMTPConfiguration))

        assert bad_email.status_code == 422
        assert saved.json()["from_email"] == "helpdesk@corp.local"
        assert saved.json()["password_set"] is True
        assert "smtp-s3cret" not in saved.text
        assert stored.password_encrypted.startswith("gAAAAA")

    async def test_smtp_test_without_config_is_502(self, client: AsyncClient, admin) -> None:
        response = await client.post(
            "/api/admin/config/smtp/test",
            headers=bearer(as_staff(admin)),
            json={"to_email": "someone@corp.local"},
        )

        assert response.status_code == 502
        assert "SMTP" in response.json()["detail"]

    async def test_smtp_test_sends_with_decrypted_password(
        self, client: AsyncClient, admin, session: AsyncSession, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.core.crypto import encrypt_secret
        from app.infrastructure.repositories.configs import ConfigRepository

        await ConfigRepository(session).upsert_smtp(
            {
                "host": "mail.corp.local",
                "port": 465,
                "encryption": "ssl",
                "from_email": "helpdesk@corp.local",
                "it_email": "it@corp.local",
                "password_encrypted": encrypt_secret("smtp-s3cret"),
            }
        )
        captured: dict[str, Any] = {}

        class FakeClient:
            def __init__(self, config: Any) -> None:
                captured["config"] = config

            async def send(self, to: Any, subject: str, text: str, html: str | None = None) -> str:
                captured.update({"to": to, "subject": subject})
                return "<test-id@corp.local>"

        import app.services.settings as settings_module

        monkeypatch.setattr(settings_module, "SMTPClient", FakeClient)

        response = await client.post(
            "/api/admin/config/smtp/test",
            headers=bearer(as_staff(admin)),
            json={"to_email": "Admin@Corp.Local"},
        )

        assert response.status_code == 200
        assert response.json() == {
            "status": "sent",
            "to": "admin@corp.local",
            "message_id": "<test-id@corp.local>",
        }
        assert captured["config"].password == "smtp-s3cret"
        assert captured["to"] == "admin@corp.local"

    async def test_smtp_test_failure_is_502(
        self, client: AsyncClient, admin, session: AsyncSession, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import app.services.settings as settings_module
        from app.core.exceptions import IntegrationError
        from app.infrastructure.repositories.configs import ConfigRepository

        await ConfigRepository(session).upsert_smtp(
            {
                "host": "mail",
                "from_email": "h@corp.local",
                "password_encrypted": encrypt_secret("x"),
            }
        )

        class BrokenClient:
            def __init__(self, config: Any) -> None:
                pass

            async def send(self, *args: Any, **kwargs: Any) -> str:
                raise IntegrationError("Почтовый сервер недоступен: SMTPConnectError")

        monkeypatch.setattr(settings_module, "SMTPClient", BrokenClient)

        response = await client.post(
            "/api/admin/config/smtp/test",
            headers=bearer(as_staff(admin)),
            json={"to_email": "a@corp.local"},
        )

        assert response.status_code == 502


class TestAdminEmployees:
    async def test_directory_listing(self, client: AsyncClient, admin, employee_factory) -> None:
        await employee_factory(username="aa", first_name="Аа", last_name="Бб", department="ИТ")
        await employee_factory(username="bb", is_active=False)
        await employee_factory(username="cc")

        everything = await client.get("/api/admin/employees", headers=bearer(as_staff(admin)))
        found = await client.get("/api/admin/employees?q=ИТ", headers=bearer(as_staff(admin)))
        page = await client.get(
            "/api/admin/employees?page=2&size=2", headers=bearer(as_staff(admin))
        )
        bounds = await client.get("/api/admin/employees?size=500", headers=bearer(as_staff(admin)))

        assert everything.json()["total"] == 3
        assert [e["username"] for e in found.json()["items"]] == ["aa"]
        assert len(page.json()["items"]) == 1
        assert bounds.status_code == 422
        assert set(everything.json()["items"][0]) == {
            "id",
            "username",
            "first_name",
            "last_name",
            "middle_name",
            "display_name",
            "email",
            "department",
            "position",
            "phone",
            "mobile_phone",
            "note",
            "messenger",
            "is_active",
            "last_synced_at",
            "manual_fields",
            "node_id",
            "organization",
            "sort_order",
            # Админский список показывает и состояние доступа к сервису.
            "service_access",
        }

    async def test_admin_can_edit_employee_card_and_pin_fields(
        self, client: AsyncClient, admin, employee_factory, session: AsyncSession
    ) -> None:
        person = await employee_factory(
            username="petrov",
            first_name="Пётр",
            last_name="Петров",
            department="ИТ",
            phone="100",
            email="petrov@corp.local",
        )

        response = await client.patch(
            f"/api/admin/employees/{person.id}",
            headers=bearer(as_staff(admin)),
            json={
                "phone": "3081",
                "department": "ИТ/Сервис",
                "position": "Инженер",
                "mobile_phone": "+7 (922) 000-00-00",
                "note": "на удалёнке",
                "messenger": "Telegram:valera",
            },
        )

        assert response.status_code == 200
        payload = response.json()
        assert payload["phone"] == "3081"
        assert payload["department"] == "ИТ/Сервис"
        assert payload["position"] == "Инженер"
        assert payload["mobile_phone"] == "+7 (922) 000-00-00"
        assert payload["note"] == "на удалёнке"
        assert payload["messenger"] == "telegram:valera"
        assert payload["email"] == "petrov@corp.local"
        assert payload["manual_fields"] == [
            "department",
            "messenger",
            "mobile_phone",
            "note",
            "phone",
            "position",
        ]
        stored = await session.get(Employee, person.id)
        assert stored is not None and stored.phone == "3081"

    async def test_admin_can_edit_name_and_department(
        self, client: AsyncClient, admin, employee_factory
    ) -> None:
        """ФИО и отдел редактируются в карточке и закрепляются от AD."""
        person = await employee_factory(
            username="petrov", first_name="Пётр", last_name="Петров", department="ИТ"
        )

        response = await client.patch(
            f"/api/admin/employees/{person.id}",
            headers=bearer(as_staff(admin)),
            json={"first_name": "Мария", "last_name": "Петрова", "department": "Кадры"},
        )

        assert response.status_code == 200
        payload = response.json()
        assert payload["first_name"] == "Мария"
        assert payload["last_name"] == "Петрова"
        assert payload["department"] == "Кадры"
        assert payload["manual_fields"] == ["department", "first_name", "last_name"]

    async def test_unchanged_value_still_pins_the_field(
        self, client: AsyncClient, admin, employee_factory
    ) -> None:
        """Галочка «Не обновлять из AD»: присланное без изменения значение
        закрепляет поле в ``manual_fields`` — это её серверный контракт."""
        person = await employee_factory(username="petrov", first_name="Пётр")

        response = await client.patch(
            f"/api/admin/employees/{person.id}",
            headers=bearer(as_staff(admin)),
            json={"first_name": "Пётр"},
        )

        assert response.status_code == 200
        payload = response.json()
        assert payload["first_name"] == "Пётр"
        assert payload["manual_fields"] == ["first_name"]

    async def test_employee_edit_validation(
        self, client: AsyncClient, admin, employee_factory
    ) -> None:
        person = await employee_factory(username="petrov")

        empty_name = await client.patch(
            f"/api/admin/employees/{person.id}",
            headers=bearer(as_staff(admin)),
            json={"first_name": "   "},
        )
        bad_email = await client.patch(
            f"/api/admin/employees/{person.id}",
            headers=bearer(as_staff(admin)),
            json={"email": "не-адрес"},
        )
        foreign_field = await client.patch(
            f"/api/admin/employees/{person.id}",
            headers=bearer(as_staff(admin)),
            json={"is_active": False},
        )
        no_fields = await client.patch(
            f"/api/admin/employees/{person.id}",
            headers=bearer(as_staff(admin)),
            json={},
        )

        assert empty_name.status_code == 422
        assert bad_email.status_code == 422
        assert foreign_field.status_code == 422
        assert no_fields.status_code == 409

    async def test_employee_edit_requires_admin(
        self, client: AsyncClient, admin, engineer, employee_factory
    ) -> None:
        person = await employee_factory(username="petrov")

        engineer_response = await client.patch(
            f"/api/admin/employees/{person.id}",
            headers=bearer(as_staff(engineer)),
            json={"phone": "3081"},
        )
        applicant = await employee_factory(username="applicant")
        applicant_response = await client.patch(
            f"/api/admin/employees/{person.id}",
            headers=bearer(as_applicant(applicant)),
            json={"phone": "3081"},
        )
        missing = await client.patch(
            f"/api/admin/employees/{UUID(int=0)}",
            headers=bearer(as_staff(admin)),
            json={"phone": "3081"},
        )

        assert engineer_response.status_code == 403
        assert applicant_response.status_code == 403
        assert missing.status_code == 404

    async def test_admin_can_release_manual_fields(
        self, client: AsyncClient, admin, employee_factory
    ) -> None:
        person = await employee_factory(username="petrov")
        await client.patch(
            f"/api/admin/employees/{person.id}",
            headers=bearer(as_staff(admin)),
            json={"phone": "3081"},
        )

        response = await client.post(
            f"/api/admin/employees/{person.id}/reset-manual",
            headers=bearer(as_staff(admin)),
        )

        assert response.status_code == 200
        assert response.json()["manual_fields"] == []

    async def test_admin_can_remove_employee_from_phonebook(
        self, client: AsyncClient, admin, employee_factory, session: AsyncSession
    ) -> None:
        person = await employee_factory(username="petrov")

        response = await client.delete(
            f"/api/admin/employees/{person.id}", headers=bearer(as_staff(admin))
        )

        assert response.status_code == 204
        stored = await session.get(Employee, person.id)
        assert stored is not None
        assert stored.is_active is False
        assert "is_active" in stored.manual_fields

    async def test_remove_missing_employee_is_404(
        self, client: AsyncClient, admin
    ) -> None:
        response = await client.delete(
            f"/api/admin/employees/{UUID(int=0)}", headers=bearer(as_staff(admin))
        )
        assert response.status_code == 404

    async def test_admin_can_restore_employee_to_phonebook(
        self, client: AsyncClient, admin, employee_factory
    ) -> None:
        person = await employee_factory(username="petrov")
        await client.delete(
            f"/api/admin/employees/{person.id}", headers=bearer(as_staff(admin))
        )

        response = await client.post(
            f"/api/admin/employees/{person.id}/restore", headers=bearer(as_staff(admin))
        )

        assert response.status_code == 200
        payload = response.json()
        assert payload["is_active"] is True
        assert "is_active" not in payload["manual_fields"]

    async def test_remove_and_restore_require_admin(
        self, client: AsyncClient, admin, engineer, employee_factory
    ) -> None:
        person = await employee_factory(username="petrov")

        engineer_delete = await client.delete(
            f"/api/admin/employees/{person.id}", headers=bearer(as_staff(engineer))
        )
        applicant = await employee_factory(username="applicant")
        applicant_restore = await client.post(
            f"/api/admin/employees/{person.id}/restore",
            headers=bearer(as_applicant(applicant)),
        )

        assert engineer_delete.status_code == 403
        assert applicant_restore.status_code == 403

    async def test_sync_is_accepted_and_queued_as_background_task(
        self, client: AsyncClient, admin, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """202 + одна постановка в фон: обход каталога не живёт в HTTP-запросе."""
        runs: list[str] = []

        async def fake_sync() -> None:
            runs.append("called")

        monkeypatch.setattr(jobs, "run_employee_sync", fake_sync)

        response = await client.post("/api/admin/employees/sync", headers=bearer(as_staff(admin)))

        assert response.status_code == 202
        assert response.json() == {
            "status": "scheduled",
            "detail": response.json()["detail"],
        }
        assert runs == ["called"]

    async def test_sync_task_runs_in_background_with_its_own_session(
        self, job_factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Фактическое выполнение: фоновая задача видит закоммиченные данные."""
        from app.infrastructure.ldap.client import LDAPUser

        class Directory:
            def __init__(self, config: Any) -> None:
                pass

            def fetch_all(self) -> list[LDAPUser]:
                return [
                    LDAPUser(
                        username="from_bg",
                        email=None,
                        first_name="Фон",
                        last_name="Задачи",
                        department=None,
                        phone=None,
                        is_active=True,
                    )
                ]

        async with job_factory() as session:
            from app.infrastructure.repositories.configs import ConfigRepository

            await ConfigRepository(session).upsert_ad(
                {
                    "host": "dc01",
                    "base_dn": "DC=corp",
                    "bind_dn": "CN=svc",
                    "bind_password_encrypted": encrypt_secret("ad-secret"),
                }
            )
            await session.commit()

        import app.services.employee_sync as sync_module

        monkeypatch.setattr(sync_module, "LDAPClient", Directory)
        monkeypatch.setattr(jobs, "SessionFactory", job_factory)

        await jobs.run_employee_sync()

        async with job_factory() as check:
            stored = await check.scalar(select(ADConfiguration))
            employee = await check.scalar(select(Employee).where(Employee.username == "from_bg"))

        assert stored.last_sync_status == "ok"
        assert stored.last_sync_error is None
        assert employee is not None and employee.last_synced_at is not None
