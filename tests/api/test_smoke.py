"""Сборка приложения: маршрут-агрегатор, ошибки, health checks, статика, CORS.

Проверяются сквозные обещания: всё API под ``/api``, единый формат ошибок,
401 с ``WWW-Authenticate``, OpenAPI по окружению и отсутствие ``create_all`` в
боевом коде.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session
from app.core.config import settings
from app.core.security import hash_password
from app.infrastructure.db.models import User, UserRole
from app.infrastructure.repositories.users import UserRepository
from app.main import PAGES, create_app
from app.services.auth import principal_for_employee

EXPECTED_API_PATHS = {
    "/api/auth/login",
    "/api/auth/sso",
    "/api/auth/me",
    "/api/me/equipment",
    "/api/categories",
    "/api/tickets",
    "/api/tickets/my",
    "/api/tickets/{ticket_id}",
    "/api/tickets/{ticket_id}/messages",
    "/api/tickets/{ticket_id}/attachments/{attachment_id}",
    "/api/workspace/tickets",
    "/api/workspace/tickets/{ticket_id}",
    "/api/workspace/assignees",
    "/api/workspace/initiators",
    "/api/workspace/tickets/{ticket_id}/assign",
    "/api/workspace/tickets/{ticket_id}/take",
    "/api/workspace/tickets/{ticket_id}/close",
    "/api/workspace/tickets/{ticket_id}/messages",
    "/api/workspace/phonebook",
    "/api/workspace/phonebook/departments",
    "/api/workspace/phonebook/tree",
    "/api/phonebook/tree",
    "/api/phonebook/entries",
    "/api/phonebook/sections",
    "/api/phonebook/page",
    "/api/phonebook/organizations/{name}/logo",
    "/api/phonebook/feedback",
    "/api/workspace/tools/pdf/convert",
    "/api/workspace/tools/pdf/{job_id}/download/{fmt}",
    "/api/admin/config/ldap",
    "/api/admin/config/smtp",
    "/api/admin/config/smtp/test",
    "/api/admin/config/pdf-converter",
    "/api/admin/config/pdf-converter/test",
    "/api/admin/config/access",
    "/api/admin/categories",
    "/api/admin/categories/{category_id}",
    "/api/admin/users",
    "/api/admin/users/{user_id}",
    "/api/admin/employees",
    "/api/admin/employees/{employee_id}",
    "/api/admin/employees/{employee_id}/access",
    "/api/admin/employees/{employee_id}/reset-manual",
    "/api/admin/employees/{employee_id}/restore",
    "/api/admin/employees/sync",
    "/api/admin/phonebook/nodes",
    "/api/admin/phonebook/nodes/{node_id}",
    "/api/admin/phonebook/nodes/{node_id}/employees/order",
    "/api/admin/phonebook/organizations/{name}",
    "/api/admin/phonebook/organizations/{name}/logo",
}


@pytest.fixture(autouse=True)
def _uploads_outside_the_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Ни один тест не должен оставлять каталоги в рабочем дереве проекта."""
    monkeypatch.setattr(settings, "upload_dir", tmp_path / "uploads")


@pytest.fixture
def frontend(tmp_path: Path) -> Path:
    """Макет каталога интерфейса: шаги 25-27 положат сюда настоящие страницы."""
    root = tmp_path / "frontend"
    (root / "workspace").mkdir(parents=True)
    (root / "static" / "assets").mkdir(parents=True)
    (root / "index.html").write_text(
        "<html><body>helpdesk-applicant</body></html>", encoding="utf-8"
    )
    (root / "workspace" / "login.html").write_text(
        "<html><body>helpdesk-login</body></html>", encoding="utf-8"
    )
    (root / "workspace" / "index.html").write_text(
        "<html><body>helpdesk-workspace</body></html>", encoding="utf-8"
    )
    (root / "workspace" / "admin.html").write_text(
        "<html><body>helpdesk-admin</body></html>", encoding="utf-8"
    )
    (root / "phonebook.html").write_text(
        "<html><body>helpdesk-phonebook</body></html>", encoding="utf-8"
    )
    (root / "workspace" / "phonebook.html").write_text(
        "<html><body>helpdesk-workspace-phonebook</body></html>", encoding="utf-8"
    )
    (root / "static" / "assets" / "app.js").write_text("console.log('helpdesk')", encoding="utf-8")
    return root


@pytest.fixture
def app_for_smoke(
    tmp_path: Path, frontend: Path, session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> FastAPI:
    monkeypatch.setattr(settings, "frontend_dir", frontend)
    monkeypatch.setattr(settings, "upload_dir", tmp_path / "uploads")
    monkeypatch.setattr(settings, "sso_shared_secret", "test-proxy-secret")
    application = create_app()
    application.dependency_overrides[get_session] = lambda: session
    return application


@pytest.fixture
async def client(app_for_smoke: FastAPI) -> AsyncIterator[AsyncClient]:
    async with AsyncClient(
        transport=ASGITransport(app=app_for_smoke), base_url="http://helpdesk"
    ) as http:
        yield http


class TestRouteTable:
    async def test_openapi_contains_every_api_route(self, client: AsyncClient) -> None:
        spec = (await client.get("/openapi.json")).json()

        api_paths = {p for p in spec["paths"] if p.startswith("/api")}
        assert api_paths == EXPECTED_API_PATHS
        assert set(spec["paths"]) == EXPECTED_API_PATHS | {"/healthz", "/healthz/db"}

    async def test_no_api_route_lives_outside_api_prefix(self, client: AsyncClient) -> None:
        spec = (await client.get("/openapi.json")).json()

        # Пробы и страницы — не API; всё остальное обязано быть под /api.
        non_api = {p for p in spec["paths"] if not p.startswith("/api")}
        assert non_api == {"/healthz", "/healthz/db"}
        assert spec["info"]["title"] == "Helpdesk API"

    async def test_pages_are_served_from_the_frontend_directory(self, client: AsyncClient) -> None:
        for path, marker in (
            ("/", "helpdesk-applicant"),
            ("/workspace/login", "helpdesk-login"),
            ("/workspace", "helpdesk-workspace"),
            ("/workspace/config", "helpdesk-admin"),
            ("/phonebook", "helpdesk-phonebook"),
        ):
            response = await client.get(path)
            assert response.status_code == 200, path
            assert marker in response.text
            assert response.headers["content-type"].startswith("text/html")

    async def test_static_assets_are_served(self, client: AsyncClient) -> None:
        response = await client.get("/static/assets/app.js")

        assert response.status_code == 200
        assert "console.log" in response.text

    async def test_unknown_page_is_404_with_the_single_error_shape(
        self, client: AsyncClient
    ) -> None:
        response = await client.get("/nope")

        assert response.status_code == 404
        assert response.json() == {"detail": "Not Found"}

    def test_page_map_matches_the_plan(self) -> None:
        assert set(PAGES) == {
            "/",
            "/workspace/login",
            "/workspace",
            "/workspace/config",
            "/workspace/phonebook",
            "/workspace/tools/pdf",
            "/my-equipment",
            "/phonebook",
            "/phonebook/print",
        }
        assert set(PAGES.values()) == {
            "index.html",
            "workspace/login.html",
            "workspace/index.html",
            "workspace/admin.html",
            "workspace/phonebook.html",
            "workspace/tools-pdf.html",
            "equipment.html",
            "phonebook.html",
            "phonebook-print.html",
        }


class TestHealthProbes:
    async def test_process_probe(self, client: AsyncClient) -> None:
        response = await client.get("/healthz")

        assert response.status_code == 200
        assert response.json() == {"status": "ok"}

    async def test_database_probe(self, client: AsyncClient) -> None:
        response = await client.get("/healthz/db")

        assert response.status_code == 200
        assert response.json() == {"status": "ok", "database": "reachable"}

    async def test_database_probe_reports_failure(
        self, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import app.main as main_module

        async def broken() -> bool:
            raise OSError("connection refused")

        monkeypatch.setattr(main_module, "check_database", broken)

        response = await client.get("/healthz/db")

        assert response.status_code == 503
        assert response.json() == {"detail": "База данных недоступна"}


class TestAuthSmoke:
    async def test_protected_route_without_token_is_401_with_challenge(
        self, client: AsyncClient
    ) -> None:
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

    async def test_happy_path_login_and_list(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        from app.core.security import Principal, create_access_token

        user = await UserRepository(session).add(
            User(
                login="smoke",
                hashed_password=hash_password("quite-long-pass"),
                full_name="Smoke",
                role=UserRole.ENGINEER,
            )
        )
        token = create_access_token(
            Principal(id=user.id, kind="user", role="engineer", name="Smoke")
        )

        login = await client.post(
            "/api/auth/login", data={"username": "smoke", "password": "quite-long-pass"}
        )
        me = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
        pool = await client.get(
            "/api/workspace/tickets", headers={"Authorization": f"Bearer {token}"}
        )

        assert login.status_code == 200
        assert me.status_code == 200 and me.json()["role"] == "engineer"
        assert pool.status_code == 200 and pool.json()["items"] == []

    async def test_sso_requires_the_proxy_secret(
        self, client: AsyncClient, employee_factory
    ) -> None:
        await employee_factory(username="sso-smoke")

        without = await client.get("/api/auth/sso", headers={settings.sso_header: "sso-smoke"})
        wrong = await client.get(
            "/api/auth/sso",
            headers={settings.sso_header: "sso-smoke", "X-SSO-Secret": "nope"},
        )
        good = await client.get(
            "/api/auth/sso",
            headers={settings.sso_header: "SSO-SMOKE", "X-SSO-Secret": "test-proxy-secret"},
        )

        assert without.status_code == 403
        assert wrong.status_code == 403
        assert good.status_code == 200
        assert good.json()["token_type"] == "bearer"


class TestErrorContract:
    async def test_domain_errors_share_one_shape(
        self, client: AsyncClient, employee_factory, category_factory
    ) -> None:
        """404/422/415 приходят из одного обработчика: поле ``detail`` обязательно."""
        import uuid

        employee = await employee_factory(username="errors")
        category = await category_factory(name="Проверка ошибок")
        headers = {"Authorization": f"Bearer {self._token(employee)}"}

        not_found = await client.get(f"/api/tickets/{uuid.uuid4()}", headers=headers)
        validation = await client.post(
            "/api/tickets",
            headers=headers,
            data={"subject": "аб", "description": "текст", "category_id": str(category.id)},
        )
        unsupported = await client.post(
            "/api/tickets",
            headers=headers,
            data={
                "subject": "Нормальная тема",
                "description": "текст",
                "category_id": str(category.id),
            },
            files={"attachment": ("page.html", b"<html>", "text/html")},
        )

        assert not_found.status_code == 404 and isinstance(not_found.json()["detail"], str)
        assert validation.status_code == 422 and isinstance(validation.json()["detail"], list)
        assert unsupported.status_code == 415 and isinstance(unsupported.json()["detail"], str)

    @staticmethod
    def _token(employee: Any) -> str:
        from app.core.security import create_access_token

        return create_access_token(principal_for_employee(employee))

    def test_unhandled_exception_is_neutral_and_logged(self, app_for_smoke: FastAPI) -> None:
        @app_for_smoke.get("/boom", include_in_schema=False)
        async def _boom() -> None:
            raise RuntimeError("строка с внутренними деталями: host=db pass=secret")

        # После ответа хендлеру Starlette пробрасывает исключение «на сервер»
        # (так прод логирует трейс), поэтому проверяем в том же режиме.
        with TestClient(app_for_smoke, raise_server_exceptions=False) as probe:
            response = probe.get("/boom")

        assert response.status_code == 500
        assert response.json() == {"detail": "Внутренняя ошибка сервера, обратитесь в ИТ-отдел"}
        assert "внутренними деталями" not in response.text


class TestConfigurationSwitches:
    def test_production_hides_openapi_and_docs(
        self, monkeypatch: pytest.MonkeyPatch, frontend: Path, tmp_path: Path
    ) -> None:
        monkeypatch.setattr(settings, "environment", "production")
        monkeypatch.setattr(settings, "frontend_dir", frontend)
        application = create_app()

        with TestClient(application) as probe:
            assert probe.get("/openapi.json").status_code == 404
            assert probe.get("/docs").status_code == 404
            assert probe.get("/redoc").status_code == 404
            assert probe.get("/healthz").status_code == 200

    def test_cors_follows_the_settings(
        self,
        monkeypatch: pytest.MonkeyPatch,
        frontend: Path,
        tmp_path: Path,
        session: AsyncSession,
    ) -> None:
        monkeypatch.setattr(settings, "frontend_dir", frontend)
        monkeypatch.setattr(settings, "cors_origins", "https://desk.corp.local")
        application = create_app()

        with TestClient(application) as probe:
            allowed = probe.options(
                "/api/auth/login",
                headers={
                    "Origin": "https://desk.corp.local",
                    "Access-Control-Request-Method": "POST",
                },
            )
            foreign = probe.options(
                "/api/auth/login",
                headers={
                    "Origin": "https://evil.example",
                    "Access-Control-Request-Method": "POST",
                },
            )

        assert allowed.status_code == 200
        assert allowed.headers["access-control-allow-origin"] == "https://desk.corp.local"
        assert allowed.headers["access-control-allow-credentials"] == "true"
        assert "access-control-allow-origin" not in foreign.headers

    def test_no_cors_middleware_without_origins(
        self, monkeypatch: pytest.MonkeyPatch, frontend: Path, tmp_path: Path
    ) -> None:
        monkeypatch.setattr(settings, "frontend_dir", frontend)
        monkeypatch.setattr(settings, "cors_origins", "")
        application = create_app()

        with TestClient(application) as probe:
            response = probe.options(
                "/api/auth/login",
                headers={
                    "Origin": "https://desk.corp.local",
                    "Access-Control-Request-Method": "POST",
                },
            )

        assert "access-control-allow-origin" not in response.headers

    def test_upload_dir_is_created_on_startup(
        self, monkeypatch: pytest.MonkeyPatch, frontend: Path, tmp_path: Path
    ) -> None:
        uploads = tmp_path / "var" / "uploads"
        monkeypatch.setattr(settings, "frontend_dir", frontend)
        monkeypatch.setattr(settings, "upload_dir", uploads)
        application = create_app()

        with TestClient(application):
            assert uploads.is_dir()


class TestProductionSafety:
    def test_application_code_never_creates_schema(self) -> None:
        """Схема живёт в миграциях Alembic: ``create_all`` в боевом коде запрещён."""
        offenders: list[str] = []
        for path in Path("app").rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            if "create_all" in text or "drop_all" in text:
                offenders.append(str(path))
        assert offenders == []

    def test_schema_of_the_test_database_is_rebuilt_by_fixtures(
        self, test_database_url: str
    ) -> None:
        """Страховка от опечатки: тестовая база отличается от боевой."""
        assert test_database_url != settings.database_url
        assert test_database_url.endswith("helpdesk_test")
