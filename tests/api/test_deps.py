"""Acceptance tests for authorization dependencies and domain error mapping (step 9)."""

from __future__ import annotations

import time
import uuid
from collections.abc import AsyncIterator

import jwt
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AdminDep, EmployeeDep, PrincipalDep, StaffDep
from app.core.config import settings
from app.core.exceptions import register_error_handlers
from app.core.security import Principal, create_access_token
from app.infrastructure.db.models import Employee, User
from app.infrastructure.db.session import get_session


def bearer(principal: Principal) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(principal)}"}


def employee_principal(employee: Employee) -> Principal:
    return Principal(id=employee.id, kind="employee", role="employee", name=employee.username)


def user_principal(user: User, role: str | None = None) -> Principal:
    return Principal(id=user.id, kind="user", role=role or user.role.value, name=user.full_name)


@pytest.fixture
def app_for_deps(session: AsyncSession) -> FastAPI:
    """Minimal app exposing one route per guard, bound to the test session."""
    app = FastAPI()
    register_error_handlers(app)

    async def _session_override() -> AsyncIterator[AsyncSession]:
        yield session

    app.dependency_overrides[get_session] = _session_override

    @app.get("/whoami")
    async def whoami(principal: PrincipalDep) -> dict[str, str]:
        return {
            "id": str(principal.id),
            "kind": principal.kind,
            "role": principal.role,
            "name": principal.name,
        }

    @app.get("/employee")
    async def employee_only(principal: EmployeeDep) -> dict[str, str]:
        return {"kind": principal.kind}

    @app.get("/staff")
    async def staff_only(principal: StaffDep) -> dict[str, str]:
        return {"kind": principal.kind, "role": principal.role}

    @app.get("/admin")
    async def admin_only(principal: AdminDep) -> dict[str, str]:
        return {"role": principal.role}

    return app


@pytest.fixture
async def client(app_for_deps: FastAPI) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=app_for_deps)
    async with AsyncClient(transport=transport, base_url="http://helpdesk") as http:
        yield http


class TestUnauthorized:
    async def test_missing_token_is_401_with_challenge(self, client: AsyncClient) -> None:
        response = await client.get("/whoami")
        assert response.status_code == 401
        assert response.headers["WWW-Authenticate"] == "Bearer"
        assert "detail" in response.json()

    async def test_garbage_token_is_401(self, client: AsyncClient) -> None:
        response = await client.get("/whoami", headers={"Authorization": "Bearer not.a.jwt"})
        assert response.status_code == 401

    @pytest.mark.parametrize(
        "header",
        [
            pytest.param({"Authorization": "Basic Zm9vOmJhcg=="}, id="basic-scheme"),
            pytest.param({"Authorization": "Bearer "}, id="empty-credentials"),
            pytest.param({"Authorization": ""}, id="blank-header"),
        ],
    )
    async def test_non_bearer_or_empty_credentials_are_401(
        self, client: AsyncClient, header: dict[str, str]
    ) -> None:
        response = await client.get("/whoami", headers=header)
        assert response.status_code == 401
        assert response.headers["WWW-Authenticate"] == "Bearer"

    async def test_expired_token_is_401(self, client: AsyncClient, employee: Employee) -> None:
        token = create_access_token(employee_principal(employee), expires_minutes=-1)
        response = await client.get("/whoami", headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 401
        assert "истёк" in response.json()["detail"]

    async def test_foreign_signature_is_401(self, client: AsyncClient, employee: Employee) -> None:
        forged = jwt.encode(
            {
                "sub": str(employee.id),
                "kind": "employee",
                "role": "employee",
                "name": employee.username,
                "iat": 1,
                "exp": 2**31 - 1,
                "iss": "helpdesk",
            },
            "attacker-key-that-is-long-enough-32b",
            algorithm="HS256",
        )
        response = await client.get("/whoami", headers={"Authorization": f"Bearer {forged}"})
        assert response.status_code == 401

    async def test_unknown_account_is_401(self, client: AsyncClient) -> None:
        ghost = Principal(id=uuid.uuid4(), kind="employee", role="employee", name="ghost")
        response = await client.get("/whoami", headers=bearer(ghost))
        assert response.status_code == 401


class TestRoleSeparation:
    async def test_valid_token_returns_principal_built_from_db(
        self, client: AsyncClient, employee: Employee
    ) -> None:
        employee.first_name, employee.last_name = "Пётр", "Петров"
        response = await client.get("/whoami", headers=bearer(employee_principal(employee)))
        assert response.status_code == 200
        body = response.json()
        assert body["kind"] == "employee"
        assert body["role"] == "employee"
        # Порядок «Фамилия Имя» — единое правило для Principal.name и
        # EmployeeShort.display_name; берётся из строки БД, а не из claims.
        assert body["name"] == "Петров Пётр"

    async def test_employee_cannot_enter_staff_area(
        self, client: AsyncClient, employee: Employee
    ) -> None:
        headers = bearer(employee_principal(employee))
        assert (await client.get("/employee", headers=headers)).status_code == 200
        assert (await client.get("/staff", headers=headers)).status_code == 403
        assert (await client.get("/admin", headers=headers)).status_code == 403

    def test_escalated_employee_token_cannot_even_be_issued(self, employee: Employee) -> None:
        escalated = Principal(id=employee.id, kind="employee", role="admin", name="x")
        with pytest.raises(ValueError, match="not allowed for kind"):
            create_access_token(escalated)

    async def test_escalated_employee_token_is_rejected(
        self, client: AsyncClient, employee: Employee
    ) -> None:
        """Signed with the real secret, as a buggy legacy issuer would produce."""
        now = int(time.time())
        token = jwt.encode(
            {
                "sub": str(employee.id),
                "kind": "employee",
                "role": "admin",
                "name": employee.username,
                "iat": now,
                "exp": now + 3600,
                "iss": "helpdesk",
            },
            settings.jwt_secret,
            algorithm="HS256",
        )
        response = await client.get("/whoami", headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 401

    async def test_engineer_enters_staff_but_not_admin(
        self, client: AsyncClient, engineer: User
    ) -> None:
        headers = bearer(user_principal(engineer))
        assert (await client.get("/staff", headers=headers)).status_code == 200
        assert (await client.get("/employee", headers=headers)).status_code == 403
        assert (await client.get("/admin", headers=headers)).status_code == 403

    async def test_admin_passes_all_guards(self, client: AsyncClient, admin: User) -> None:
        headers = bearer(user_principal(admin))
        assert (await client.get("/staff", headers=headers)).status_code == 200
        assert (await client.get("/admin", headers=headers)).status_code == 200

    async def test_demoted_admin_loses_admin_immediately(
        self, client: AsyncClient, session: AsyncSession, admin: User
    ) -> None:
        from app.infrastructure.db.models import UserRole

        stale_token = bearer(user_principal(admin, role="admin"))
        admin.role = UserRole.ENGINEER
        await session.flush()

        assert (await client.get("/staff", headers=stale_token)).status_code == 200
        response = await client.get("/admin", headers=stale_token)
        assert response.status_code == 403
        assert (await client.get("/whoami", headers=stale_token)).json()["role"] == "engineer"


class TestNoRedundantQueries:
    async def test_guard_chain_does_not_read_the_account_twice(
        self, client: AsyncClient, sql_log: list[str], admin: User
    ) -> None:
        """``require_admin -> require_staff -> get_current_principal`` runs once per request.

        Zero reads are allowed: the object may already sit in the session identity
        map. What must never happen is one SELECT per guard in the chain.
        """

        def account_reads() -> int:
            return sum(1 for stmt in sql_log if "FROM users" in stmt)

        sql_log.clear()
        assert (
            await client.get("/admin", headers=bearer(user_principal(admin)))
        ).status_code == 200
        first_request = account_reads()

        assert (
            await client.get("/admin", headers=bearer(user_principal(admin)))
        ).status_code == 200
        second_request = account_reads() - first_request

        assert first_request <= 1
        assert second_request <= 1

    async def test_missing_token_does_not_touch_the_database(
        self, client: AsyncClient, sql_log: list[str]
    ) -> None:
        sql_log.clear()
        assert (await client.get("/whoami")).status_code == 401
        assert [stmt for stmt in sql_log if stmt.upper().lstrip().startswith("SELECT")] == []


class TestDisabledAccounts:
    async def test_deactivated_employee_is_403(
        self, client: AsyncClient, employee: Employee
    ) -> None:
        employee.is_active = False
        response = await client.get("/whoami", headers=bearer(employee_principal(employee)))
        assert response.status_code == 403

    async def test_deactivated_user_is_403(self, client: AsyncClient, engineer: User) -> None:
        engineer.is_active = False
        response = await client.get("/staff", headers=bearer(user_principal(engineer)))
        assert response.status_code == 403
