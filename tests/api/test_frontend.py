"""Контракты клиентского интерфейса заявителя.

JS-логику здесь не исполняем (браузера в тестовой среде нет) — проверяем то,
что ломается тихо и дорого: URL относительно OpenAPI, способ вывода данных в
DOM, зеркала серверных лимитов и обязательные элементы страницы.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.core.config import settings
from app.infrastructure.storage.local import DEFAULT_ALLOWED_MIME
from app.main import create_app

FRONTEND = Path("frontend")
ASSETS = FRONTEND / "assets"

#: Первый строковой аргумент вызова Api.* — это путь к API.
API_CALL = re.compile(
    r"""Api\.(?:get|postJson|postForm|postMultipart|downloadBlob)\(\s*"([^"]+)\""""
)
DANGEROUS_DOM = re.compile(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write")


@pytest.fixture(scope="module")
def live_app() -> FastAPI:
    return create_app()


@pytest.fixture
async def live_client(live_app: FastAPI) -> AsyncIterator[AsyncClient]:
    async with AsyncClient(
        transport=ASGITransport(app=live_app), base_url="http://helpdesk"
    ) as http:
        yield http


def frontend_files() -> list[Path]:
    return sorted([*FRONTEND.rglob("*.js"), *FRONTEND.rglob("*.html")])


class TestServing:
    async def test_applicant_page_is_served(self, live_client: AsyncClient) -> None:
        response = await live_client.get("/")

        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/html")
        assert "<title>Helpdesk" in response.text
        for script in ("/assets/api.js", "/assets/auth.js", "/assets/user.js"):
            assert script in response.text, script

    @pytest.mark.parametrize("asset", ("api.js", "auth.js", "user.js"))
    async def test_scripts_are_served_from_assets(
        self, live_client: AsyncClient, asset: str
    ) -> None:
        response = await live_client.get(f"/assets/{asset}")

        assert response.status_code == 200
        assert "javascript" in response.headers["content-type"]
        assert len(response.text) > 200

    async def test_missing_asset_is_404_not_500(self, live_client: AsyncClient) -> None:
        response = await live_client.get("/assets/does-not-exist.js")
        assert response.status_code == 404


class TestEndpointContract:
    def test_every_called_path_exists_in_openapi(self, live_app: FastAPI) -> None:
        spec = live_app.openapi()
        known = set(spec["paths"])
        source = (ASSETS / "api.js").read_text(encoding="utf-8")
        assert 'var BASE = "/api"' in source

        used: set[str] = set()
        for script in ("auth.js", "user.js"):
            for literal in API_CALL.finditer((ASSETS / script).read_text(encoding="utf-8")):
                used.add(literal.group(1).split("?", 1)[0])

        assert used, "фронтенд не обращается к API"
        unknown = []
        for path in sorted(used):
            candidate = "/api" + path
            if candidate in known or any(known_path.startswith(candidate) for known_path in known):
                continue
            unknown.append(path)
        assert unknown == [], f"фронтенд зовёт несуществующие маршруты: {unknown}"

    def test_download_uses_authorized_fetch_not_a_plain_link(self) -> None:
        source = (ASSETS / "user.js").read_text(encoding="utf-8")

        assert "Api.downloadBlob(" in source
        assert 'href = "/api/' not in source
        assert "link.download = name" in (ASSETS / "api.js").read_text(encoding="utf-8")


class TestOutputSafety:
    def test_no_html_sinks_in_frontend(self) -> None:
        offenders = [
            str(path)
            for path in frontend_files()
            if DANGEROUS_DOM.search(path.read_text(encoding="utf-8"))
        ]
        assert offenders == []

    def test_data_is_rendered_through_text_content(self) -> None:
        source = (ASSETS / "user.js").read_text(encoding="utf-8")

        assert source.count("textContent") >= 10
        # Пользовательские поля не пишутся атрибутом, который парсится как HTML.
        assert ".html =" not in source


class TestClientMirrorsServerRules:
    def test_upload_limit_matches_backend_setting(self) -> None:
        source = (ASSETS / "api.js").read_text(encoding="utf-8")

        assert "MAX_UPLOAD_BYTES = 10 * 1024 * 1024" in source
        assert settings.max_upload_size == 10 * 1024 * 1024
        # Проверка именно в момент выбора файла, а не после отправки формы.
        assert "file.size > MAX_UPLOAD_BYTES" in source
        assert "Api.validateFile(file)" in (ASSETS / "user.js").read_text(encoding="utf-8")

    def test_allowed_mime_matches_storage_whitelist(self) -> None:
        source = (ASSETS / "api.js").read_text(encoding="utf-8")
        block = source.split("var ALLOWED_MIME = [", 1)[1].split("];", 1)[0]
        client_mime = set(re.findall(r'"([^"]+)"', block))

        assert client_mime == set(DEFAULT_ALLOWED_MIME)

    def test_token_storage_key_matches_the_contract(self) -> None:
        source = (ASSETS / "api.js").read_text(encoding="utf-8")

        assert 'var TOKEN_KEY = "helpdesk_token"' in source
        assert 'headers.Authorization = "Bearer " + token' in source

    def test_polling_interval_is_five_seconds_and_stops_on_closed(self) -> None:
        source = (ASSETS / "user.js").read_text(encoding="utf-8")

        assert "POLL_INTERVAL_MS = 5000" in source
        assert 'ticket.status !== "closed"' in source
        assert "visibilitychange" in source

    def test_client_validates_the_same_fields_as_the_api(self) -> None:
        source = (ASSETS / "user.js").read_text(encoding="utf-8")

        assert "subject.trim().length < 3" in source
        assert "subject.trim().length > 200" in source
        html = (FRONTEND / "index.html").read_text(encoding="utf-8")
        assert 'maxlength="200"' in html
        assert 'maxlength="10000"' in html


class TestSessionFlow:
    def test_unauthorized_clears_token_and_reports_the_reason(self) -> None:
        api = (ASSETS / "api.js").read_text(encoding="utf-8")
        auth = (ASSETS / "auth.js").read_text(encoding="utf-8")

        assert "function handleUnauthorized()" in api
        assert "clearToken();" in api.split("function handleUnauthorized()", 1)[1][:200]
        assert 'Api.on("onUnauthorized"' in auth
        assert "Сессия истекла" in auth

    def test_bootstrap_prefers_saved_token_then_sso(self) -> None:
        auth = (ASSETS / "auth.js").read_text(encoding="utf-8")

        assert 'Api.get("/auth/sso")' in auth
        assert 'Api.get("/auth/me")' in auth
        assert "function bootstrap()" in auth
        assert "function logout()" in auth

    def test_page_exposes_the_domain_login_gate(self) -> None:
        html = (FRONTEND / "index.html").read_text(encoding="utf-8")

        for element_id in ("gate", "gate-error", "gate-retry", "to-workspace", "who", "logout"):
            assert f'id="{element_id}"' in html, element_id
        # Ни одного поля логина: заявитель аутентифицируется доменом.
        assert 'type="password"' not in html

    def test_staff_is_pointed_to_the_workspace(self) -> None:
        html = (FRONTEND / "index.html").read_text(encoding="utf-8")
        user = (ASSETS / "user.js").read_text(encoding="utf-8")

        assert 'href="/workspace"' in html
        assert 'session.me.kind === "user"' in user
