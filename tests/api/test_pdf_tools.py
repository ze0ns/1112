"""HTTP-контракт конвертера PDF и его админ-настроек."""

from __future__ import annotations

from pathlib import Path

import pytest
from httpx import AsyncClient

from app.core.config import settings
from app.core.security import create_access_token
from app.services import pdf_conversion as pdf_module
from app.services.auth import principal_for_employee, principal_for_user
from tests.pdf_fixtures import make_text_pdf

DOCX_MEDIA = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX_MEDIA = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def engineer_headers(engineer) -> dict[str, str]:
    return auth(create_access_token(principal_for_user(engineer)))


@pytest.fixture
def admin_headers(admin) -> dict[str, str]:
    return auth(create_access_token(principal_for_user(admin)))


@pytest.fixture
def applicant_headers(employee) -> dict[str, str]:
    return auth(create_access_token(principal_for_employee(employee)))


@pytest.fixture
def pdf_dir(tmp_path, monkeypatch):
    target = tmp_path / "pdf-jobs"
    monkeypatch.setattr(settings, "pdf_conversion_dir", target)
    return target


async def upload(
    client: AsyncClient,
    headers: dict[str, str],
    content: bytes,
    **form: str,
):
    return await client.post(
        "/api/workspace/tools/pdf/convert",
        headers=headers,
        files={"file": ("документ.pdf", content, "application/pdf")},
        data=form,
    )


class TestConvert:
    async def test_engineer_converts_text_pdf(
        self, api_client: AsyncClient, engineer_headers, pdf_dir
    ) -> None:
        response = await upload(api_client, engineer_headers, make_text_pdf())

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["kind"] == "text"
        assert body["pages"] == 1
        assert body["text_pages"] == 1
        assert body["image_pages"] == 0
        assert body["llm_used"] is False
        assert body["docx_url"].startswith("/workspace/tools/pdf/")
        assert body["xlsx_url"].endswith("/xlsx")

        docx = await api_client.get("/api" + body["docx_url"], headers=engineer_headers)
        assert docx.status_code == 200
        assert docx.headers["content-type"].startswith(DOCX_MEDIA)
        assert docx.content[:2] == b"PK"

        xlsx = await api_client.get("/api" + body["xlsx_url"], headers=engineer_headers)
        assert xlsx.status_code == 200
        assert xlsx.headers["content-type"].startswith(XLSX_MEDIA)
        assert xlsx.content[:2] == b"PK"

    async def test_applicant_is_forbidden(
        self, api_client: AsyncClient, applicant_headers, pdf_dir
    ) -> None:
        response = await upload(api_client, applicant_headers, make_text_pdf())

        assert response.status_code == 403

    async def test_anonymous_is_401(self, api_client: AsyncClient, pdf_dir) -> None:
        response = await upload(api_client, {}, make_text_pdf())

        assert response.status_code == 401

    async def test_non_pdf_is_415(
        self, api_client: AsyncClient, engineer_headers, pdf_dir
    ) -> None:
        response = await upload(api_client, engineer_headers, b"not a pdf at all")

        assert response.status_code == 415

    async def test_force_ocr_flag_recognises_text_pdf(
        self, api_client: AsyncClient, engineer_headers, pdf_dir, monkeypatch
    ) -> None:
        calls: list[int] = []

        def fake_ocr(path, index):
            calls.append(index)
            return "Текст, распознанный принудительно. " * 3

        monkeypatch.setattr(pdf_module, "ocr_available", lambda: True)
        monkeypatch.setattr(pdf_module, "_ocr_page", fake_ocr)

        response = await upload(
            api_client, engineer_headers, make_text_pdf(), force_ocr="true"
        )

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["ocr_used"] is True
        assert body["kind"] == "scanned"
        assert calls == [0]

    async def test_foreign_result_is_hidden(
        self, api_client: AsyncClient, engineer_headers, admin_headers, user_factory, pdf_dir
    ) -> None:
        body = (await upload(api_client, engineer_headers, make_text_pdf())).json()
        rival = await user_factory(login="rival-engineer")
        rival_headers = auth(create_access_token(principal_for_user(rival)))

        hidden = await api_client.get(
            "/api" + body["docx_url"], headers=rival_headers
        )
        assert hidden.status_code == 404

        allowed = await api_client.get(
            "/api" + body["docx_url"], headers=admin_headers
        )
        assert allowed.status_code == 200


class TestAdminConfig:
    async def test_engineer_cannot_read_or_write(
        self, api_client: AsyncClient, engineer_headers
    ) -> None:
        read = await api_client.get(
            "/api/admin/config/pdf-converter", headers=engineer_headers
        )
        write = await api_client.put(
            "/api/admin/config/pdf-converter",
            headers=engineer_headers,
            json={"enabled": True},
        )

        assert read.status_code == 403
        assert write.status_code == 403

    async def test_defaults_and_update(
        self, api_client: AsyncClient, admin_headers
    ) -> None:
        current = await api_client.get(
            "/api/admin/config/pdf-converter", headers=admin_headers
        )
        assert current.status_code == 200
        body = current.json()
        assert body["enabled"] is True
        assert body["llm_api_key_set"] is False
        assert float(body["llm_temperature"]) == 0.2

        saved = await api_client.put(
            "/api/admin/config/pdf-converter",
            headers=admin_headers,
            json={
                "llm_base_url": " https://api.local/v1 ",
                "llm_model": " test-model ",
                "llm_api_key": "super-secret",
                "llm_temperature": 0.35,
                "llm_system_prompt": "Верни JSON",
                "llm_timeout": 90,
            },
        )
        assert saved.status_code == 200, saved.text
        saved_body = saved.json()
        assert saved_body["llm_base_url"] == "https://api.local/v1"
        assert saved_body["llm_model"] == "test-model"
        assert saved_body["llm_api_key_set"] is True
        assert float(saved_body["llm_temperature"]) == 0.35
        assert saved_body["llm_timeout"] == 90
        assert "super-secret" not in saved.text

        again = await api_client.get(
            "/api/admin/config/pdf-converter", headers=admin_headers
        )
        assert again.json()["llm_model"] == "test-model"

    async def test_empty_update_is_422(
        self, api_client: AsyncClient, admin_headers
    ) -> None:
        response = await api_client.put(
            "/api/admin/config/pdf-converter", headers=admin_headers, json={}
        )

        assert response.status_code == 422

    async def test_temperature_out_of_range_is_422(
        self, api_client: AsyncClient, admin_headers
    ) -> None:
        response = await api_client.put(
            "/api/admin/config/pdf-converter",
            headers=admin_headers,
            json={"llm_temperature": 3},
        )

        assert response.status_code == 422

    async def test_model_test_endpoint(
        self, api_client: AsyncClient, admin_headers, monkeypatch
    ) -> None:
        await api_client.put(
            "/api/admin/config/pdf-converter",
            headers=admin_headers,
            json={
                "llm_base_url": "https://api.local/v1",
                "llm_model": "test-model",
                "llm_api_key": "secret",
            },
        )

        class FakeLLM:
            def __init__(self, config) -> None:
                self.config = config

            async def chat(self, system_prompt, user_prompt, *, temperature=0.2):
                return "соединение работает"

        monkeypatch.setattr(pdf_module, "LLMClient", FakeLLM)

        response = await api_client.post(
            "/api/admin/config/pdf-converter/test", headers=admin_headers
        )

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["ok"] is True
        assert body["model"] == "test-model"
        assert body["reply"] == "соединение работает"
        assert body["latency_ms"] >= 0

    async def test_model_test_without_config_is_502(
        self, api_client: AsyncClient, admin_headers
    ) -> None:
        response = await api_client.post(
            "/api/admin/config/pdf-converter/test", headers=admin_headers
        )

        assert response.status_code == 502
        assert "не настроена" in response.json()["detail"]


class TestPages:
    async def test_tools_page_is_served(self, api_client: AsyncClient) -> None:
        page = await api_client.get("/workspace/tools/pdf")
        script = await api_client.get("/assets/pdf-tools.js")

        assert page.status_code == 200
        assert 'data-workspace-page="pdf-tools"' in page.text
        assert "/assets/pdf-tools.js" in page.text
        for element_id in (
            "pdf-file",
            "force-ocr",
            "convert-form",
            "result",
            "download-docx",
            "download-xlsx",
        ):
            assert f'id="{element_id}"' in page.text
        assert script.status_code == 200
        assert "javascript" in script.headers["content-type"]

    async def test_admin_has_the_pdf_tab(self) -> None:
        html = (Path("frontend") / "workspace" / "admin.html").read_text(encoding="utf-8")
        assert 'data-admin-tab="pdf"' in html
        assert 'data-panel="pdf"' in html
        for element_id in (
            "pdf-base-url",
            "pdf-model",
            "pdf-api-key",
            "pdf-system-prompt",
            "pdf-temperature",
            "pdf-timeout",
        ):
            assert f'id="{element_id}"' in html

    async def test_script_uses_the_staff_api(self) -> None:
        script = (Path("frontend") / "assets" / "pdf-tools.js").read_text(encoding="utf-8")
        assert '"/workspace/tools/pdf/convert"' in script
        assert "postMultipart" in script
        assert "downloadBlob" in script
        assert "force_ocr" in script
        assert "innerHTML" not in script
