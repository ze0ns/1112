"""Доступ заявителей к сервису: режим, личные разрешения, отказ.

Проверяются обе точки применения политики — вход по SSO и каждый последующий
запрос по уже выданному токену, — потому что смысл функции в том, чтобы отзыв
сработал сразу, а не после истечения JWT.
"""

from __future__ import annotations

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.security import create_access_token
from app.infrastructure.db.models import Employee, User
from app.services.auth import principal_for_employee, principal_for_user
from app.services.service_access import NO_ACCESS_MESSAGE


def as_staff(user: User) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(principal_for_user(user))}"}


def as_applicant(employee: Employee) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(principal_for_employee(employee))}"}


async def sso_login(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    username: str,
):
    """Вход по SSO так, будто запрос пришёл из-за доверенного Nginx.

    В рабочем окружении задан ``SSO_SHARED_SECRET``, и без подмены заголовка
    любой запрос получил бы 403 «только через прокси» — не по нашей причине.
    """
    monkeypatch.setattr(settings, "sso_shared_secret", None)
    monkeypatch.setattr(settings, "environment", "development")
    return await client.get("/api/auth/sso", headers={settings.sso_header: username})


class TestAccessPolicy:
    """Сводка режима: администратор обязан видеть цену переключения."""

    async def test_defaults_to_open_mode(self, api_client: AsyncClient, admin) -> None:
        response = await api_client.get("/api/admin/config/access", headers=as_staff(admin))

        assert response.status_code == 200
        body = response.json()
        assert set(body) == {"mode", "granted", "active_total"}
        # Ничего не выдано, но и никто не заблокирован: прежнее поведение.
        assert body["mode"] == "all"
        assert body["granted"] == 0

    async def test_counts_active_people_only(
        self, api_client: AsyncClient, admin, employee_factory
    ) -> None:
        await employee_factory(username="a1", is_active=True, service_access=True)
        await employee_factory(username="a2", is_active=True, service_access=False)
        await employee_factory(username="a3", is_active=False, service_access=True)
        await employee_factory(username="svc-feedback", is_active=True, service_access=True)

        response = await api_client.get("/api/admin/config/access", headers=as_staff(admin))

        body = response.json()
        # Неактивный скрыт, служебная учётка не человек: в счёт не идут.
        assert body == {"mode": "all", "granted": 1, "active_total": 2}

    async def test_engineer_cannot_read_or_change_policy(
        self, api_client: AsyncClient, engineer
    ) -> None:
        headers = as_staff(engineer)

        read = await api_client.get("/api/admin/config/access", headers=headers)
        write = await api_client.put(
            "/api/admin/config/access", json={"mode": "selected"}, headers=headers
        )

        assert read.status_code == 403
        assert write.status_code == 403

    async def test_mode_is_switchable_back_and_forth(
        self, api_client: AsyncClient, admin
    ) -> None:
        headers = as_staff(admin)

        closed = await api_client.put(
            "/api/admin/config/access", json={"mode": "selected"}, headers=headers
        )
        assert closed.status_code == 200
        assert closed.json()["mode"] == "selected"

        opened = await api_client.put(
            "/api/admin/config/access", json={"mode": "all"}, headers=headers
        )
        assert opened.json()["mode"] == "all"

    async def test_unknown_mode_is_422(self, api_client: AsyncClient, admin) -> None:
        response = await api_client.put(
            "/api/admin/config/access",
            json={"mode": "everyone"},
            headers=as_staff(admin),
        )

        assert response.status_code == 422


class TestEmployeeAccess:
    """Личное разрешение в карточке сотрудника."""

    async def test_grant_and_revoke(
        self, api_client: AsyncClient, admin, session: AsyncSession, employee_factory
    ) -> None:
        employee = await employee_factory(username="granted", service_access=False)
        headers = as_staff(admin)

        granted = await api_client.put(
            f"/api/admin/employees/{employee.id}/access",
            json={"granted": True},
            headers=headers,
        )
        assert granted.status_code == 200
        assert granted.json()["service_access"] is True
        assert granted.json()["username"] == "granted"

        revoked = await api_client.put(
            f"/api/admin/employees/{employee.id}/access",
            json={"granted": False},
            headers=headers,
        )
        assert revoked.json()["service_access"] is False

        await session.refresh(employee)
        assert employee.service_access is False

    async def test_missing_employee_is_404(
        self, api_client: AsyncClient, admin, employee
    ) -> None:
        response = await api_client.put(
            "/api/admin/employees/00000000-0000-0000-0000-000000000000/access",
            json={"granted": True},
            headers=as_staff(admin),
        )

        assert response.status_code == 404

    async def test_hidden_employee_is_rejected(
        self, api_client: AsyncClient, admin, employee_factory
    ) -> None:
        hidden = await employee_factory(username="hidden", is_active=False)

        response = await api_client.put(
            f"/api/admin/employees/{hidden.id}/access",
            json={"granted": True},
            headers=as_staff(admin),
        )

        assert response.status_code == 403
        assert "справочник" in response.json()["detail"]

    async def test_engineer_cannot_change_access(
        self, api_client: AsyncClient, engineer, employee_factory
    ) -> None:
        """Права на выдачу доступа — админские: инженер их не получает."""
        employee = await employee_factory(username="by-engineer")

        response = await api_client.put(
            f"/api/admin/employees/{employee.id}/access",
            json={"granted": True},
            headers=as_staff(engineer),
        )

        assert response.status_code == 403

    async def test_card_edit_cannot_set_access(
        self, api_client: AsyncClient, admin, employee_factory
    ) -> None:
        """Доступ меняется только отдельным действием, а не правкой карточки."""
        employee = await employee_factory(username="via-patch")

        response = await api_client.patch(
            f"/api/admin/employees/{employee.id}",
            json={"service_access": True},
            headers=as_staff(admin),
        )

        assert response.status_code == 422

    async def test_list_filters_by_access(
        self, api_client: AsyncClient, admin, employee_factory
    ) -> None:
        with_access = await employee_factory(username="with-access", service_access=True)
        without = await employee_factory(username="without-access")

        granted = await api_client.get(
            "/api/admin/employees?access=granted", headers=as_staff(admin)
        )
        revoked = await api_client.get(
            "/api/admin/employees?access=revoked", headers=as_staff(admin)
        )
        everything = await api_client.get("/api/admin/employees", headers=as_staff(admin))

        assert [item["username"] for item in granted.json()["items"]] == [with_access.username]
        assert [item["username"] for item in revoked.json()["items"]] == [without.username]
        assert everything.json()["total"] == 2
        assert granted.json()["items"][0]["service_access"] is True

    async def test_bad_access_filter_is_422(self, api_client: AsyncClient, admin) -> None:
        response = await api_client.get(
            "/api/admin/employees?access=all", headers=as_staff(admin)
        )

        assert response.status_code == 422


class TestPolicyEnforcement:
    """Применение: вход и уже идущая сессия заявителя."""

    async def test_open_mode_lets_any_active_employee_in(
        self, api_client: AsyncClient, admin, employee_factory, monkeypatch
    ) -> None:
        await employee_factory(username="old-behaviour", service_access=False)

        response = await sso_login(api_client, monkeypatch, "old-behaviour")

        assert response.status_code == 200

    async def test_closed_mode_blocks_without_grant(
        self, api_client: AsyncClient, admin, employee_factory, monkeypatch
    ) -> None:
        await api_client.put(
            "/api/admin/config/access", json={"mode": "selected"}, headers=as_staff(admin)
        )
        await employee_factory(username="stranger", service_access=False)

        response = await sso_login(api_client, monkeypatch, "stranger")

        assert response.status_code == 403
        assert NO_ACCESS_MESSAGE in response.json()["detail"]

    async def test_closed_mode_lets_granted_employee_in(
        self, api_client: AsyncClient, admin, employee_factory, monkeypatch
    ) -> None:
        headers = as_staff(admin)
        await api_client.put("/api/admin/config/access", json={"mode": "selected"}, headers=headers)
        employee = await employee_factory(username="insider", service_access=False)

        await api_client.put(
            f"/api/admin/employees/{employee.id}/access", json={"granted": True}, headers=headers
        )
        response = await sso_login(api_client, monkeypatch, "insider")
        assert response.status_code == 200
        token = response.json()["access_token"]

        me = await api_client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
        assert me.status_code == 200
        assert me.json()["id"] == str(employee.id)

    async def test_revocation_stops_an_existing_token(
        self, api_client: AsyncClient, admin, employee_factory
    ) -> None:
        """Отозвать доступ — значит остановить и начатую сессию, а не только вход."""
        headers = as_staff(admin)
        await api_client.put("/api/admin/config/access", json={"mode": "selected"}, headers=headers)
        employee = await employee_factory(username="walking-out", service_access=True)
        applicant = as_applicant(employee)

        assert (await api_client.get("/api/auth/me", headers=applicant)).status_code == 200

        await api_client.put(
            f"/api/admin/employees/{employee.id}/access", json={"granted": False}, headers=headers
        )
        blocked = await api_client.get("/api/auth/me", headers=applicant)

        assert blocked.status_code == 403
        assert NO_ACCESS_MESSAGE in blocked.json()["detail"]

    async def test_opening_the_mode_returns_access(
        self, api_client: AsyncClient, admin, employee_factory
    ) -> None:
        headers = as_staff(admin)
        await api_client.put("/api/admin/config/access", json={"mode": "selected"}, headers=headers)
        employee = await employee_factory(username="nobody", service_access=False)
        applicant = as_applicant(employee)

        assert (await api_client.get("/api/auth/me", headers=applicant)).status_code == 403

        await api_client.put("/api/admin/config/access", json={"mode": "all"}, headers=headers)

        assert (await api_client.get("/api/auth/me", headers=applicant)).status_code == 200

    async def test_staff_contour_is_not_affected(
        self, api_client: AsyncClient, admin, engineer
    ) -> None:
        """Закрытый список касается только заявителей: ИТ-отдел входит по паролю."""
        await api_client.put(
            "/api/admin/config/access", json={"mode": "selected"}, headers=as_staff(admin)
        )

        assert (await api_client.get("/api/auth/me", headers=as_staff(engineer))).status_code == 200
        assert (await api_client.get("/api/auth/me", headers=as_staff(admin))).status_code == 200

    async def test_ticket_api_is_closed_for_blocked_applicant(
        self, api_client: AsyncClient, admin, employee_factory
    ) -> None:
        headers = as_staff(admin)
        await api_client.put("/api/admin/config/access", json={"mode": "selected"}, headers=headers)
        employee = await employee_factory(username="locked-out", service_access=False)

        response = await api_client.get("/api/tickets/my", headers=as_applicant(employee))

        assert response.status_code == 403
