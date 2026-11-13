"""Публичные разделы справочника (организации) и админские шапки разделов.

Проверяются вещи, которые ломаются тихо:

* раздел — это значение поля «организация»: А-Я, «Без организации» последней;
  служебные учётки и отключённые сотрудники не открывают пустые разделы;
* экран раздела одним ответом: группы по отделу (А-Я, «Без отдела» последний),
  «порядок 1–100» приоритетнее алфавита;
* большой раздел режет 409, а не молча обрезает список;
* логотип лежит в отдельном подкаталоге хранилища, публичный роут отдаёт
  содержимое с кэшем на сутки; имя раздела с пробелом кодируется в URL;
* шапку можно править только для раздела с живыми карточками (404);
* граница контура: аноним — 401, инженер — 403.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.security import create_access_token
from app.infrastructure.db.models import PhonebookOrganization, User
from app.services.auth import principal_for_user
from app.services.org_logo import LOGO_MAX_SIZE, logo_url

PNG = b"\x89PNG\r\n\x1a\n" + b"logo-payload" * 32
PNG_ALT = b"\x89PNG\r\n\x1a\n" + b"second-logo" * 32


def bearer(user: User) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(principal_for_user(user))}"}


@pytest.fixture
def admin_headers(admin: User) -> dict[str, str]:
    return bearer(admin)


@pytest.fixture
def upload_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Хранилище логотипов вне дерева проекта: тесты не плодят файлы в var/."""
    root = tmp_path / "uploads"
    monkeypatch.setattr(settings, "upload_dir", root)
    return root


class TestPublicSections:
    async def test_sections_are_organizations_a_to_z_null_last(
        self, api_client: AsyncClient, employee_factory
    ) -> None:
        await employee_factory(username="a1", organization="Бета")
        await employee_factory(username="a2", organization="Бета")
        await employee_factory(username="b1", organization="Альфа")
        await employee_factory(username="c1")  # без организации

        sections = (await api_client.get("/api/phonebook/sections")).json()

        assert [item["organization"] for item in sections] == ["Альфа", "Бета", None]
        assert [item["count"] for item in sections] == [1, 2, 1]

    async def test_service_and_inactive_accounts_do_not_open_sections(
        self, api_client: AsyncClient, employee_factory
    ) -> None:
        await employee_factory(username="svc-sync", organization="Синк")
        await employee_factory(username="d1", organization="Отключённый", is_active=False)

        sections = (await api_client.get("/api/phonebook/sections")).json()

        assert sections == []


class TestPublicOrgPage:
    async def test_page_groups_by_department_a_to_z_null_last(
        self, api_client: AsyncClient, employee_factory
    ) -> None:
        await employee_factory(
            username="g1", last_name="Бухгалтеров", organization="Альфа", department="Бухгалтерия"
        )
        await employee_factory(
            username="g2", last_name="Иванов", organization="Альфа", department="ИТ"
        )
        await employee_factory(username="g3", last_name="Свободов", organization="Альфа")

        page = (
            await api_client.get("/api/phonebook/page", params={"organization": "Альфа"})
        ).json()

        assert page["organization"] == "Альфа"
        departments = [group["department"] for group in page["groups"]]
        assert departments == ["Бухгалтерия", "ИТ", None]
        # Карточки несут контакты: имя для отображения и отдел группы.
        entry = page["groups"][0]["entries"][0]
        assert entry["display_name"] == "Бухгалтеров Ivan"
        assert entry["department"] == "Бухгалтерия"

    async def test_sort_order_priority_then_alphabetical(
        self, api_client: AsyncClient, employee_factory
    ) -> None:
        await employee_factory(
            username="s1", last_name="Беляев", first_name="Иван",
            organization="Альфа", department="ИТ", sort_order=2,
        )
        await employee_factory(
            username="s2", last_name="Яковлев", first_name="Пётр",
            organization="Альфа", department="ИТ", sort_order=1,
        )
        await employee_factory(
            username="s3", last_name="Алексеев", first_name="Мария",
            organization="Альфа", department="ИТ",
        )
        await employee_factory(
            username="s4", last_name="Васильев", first_name="Ольга",
            organization="Альфа", department="ИТ",
        )

        page = (
            await api_client.get("/api/phonebook/page", params={"organization": "Альфа"})
        ).json()

        names = [
            entry["last_name"] for group in page["groups"] for entry in group["entries"]
        ]
        assert names == ["Яковлев", "Беляев", "Алексеев", "Васильев"]

    async def test_service_accounts_are_hidden_from_page(
        self, api_client: AsyncClient, employee_factory
    ) -> None:
        await employee_factory(username="svc-feedback", organization="Альфа")

        page = (
            await api_client.get("/api/phonebook/page", params={"organization": "Альфа"})
        ).json()

        assert page["groups"] == []

    async def test_page_cap_returns_409(
        self, api_client: AsyncClient, employee_factory, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import app.services.phonebook as phonebook_module

        monkeypatch.setattr(phonebook_module, "MAX_PAGE_ENTRIES", 3)
        for index in range(4):
            await employee_factory(username=f"m{index}", organization="Много")

        response = await api_client.get("/api/phonebook/page", params={"organization": "Много"})

        assert response.status_code == 409
        assert "лимит" in response.json()["detail"]

    async def test_header_without_admin_row_is_name_only(
        self, api_client: AsyncClient, employee_factory
    ) -> None:
        await employee_factory(username="h1", organization="Свежий")

        page = (
            await api_client.get("/api/phonebook/page", params={"organization": "Свежий"})
        ).json()

        assert page["header"] == {
            "organization": "Свежий",
            "phone": None,
            "email": None,
            "site": None,
            "address": None,
            "logo_url": None,
        }

    async def test_empty_organization_is_the_null_section(
        self, api_client: AsyncClient, employee_factory
    ) -> None:
        await employee_factory(username="n1")  # organization: null

        page = await api_client.get("/api/phonebook/page", params={"organization": ""})

        assert page.status_code == 200
        body = page.json()
        assert body["organization"] is None
        assert body["header"]["organization"] == "Без организации"


class TestPublicLogo:
    async def test_logo_is_served_with_cache_and_mime(
        self,
        api_client: AsyncClient,
        admin_headers: dict[str, str],
        upload_root: Path,
        employee_factory,
    ) -> None:
        await employee_factory(username="l1", organization="Лого")
        uploaded = await api_client.post(
            "/api/admin/phonebook/organizations/Лого/logo",
            headers=admin_headers,
            files={"file": ("logo.png", PNG, "image/png")},
        )
        assert uploaded.status_code == 200

        fetched = await api_client.get(logo_url("Лого"))

        assert fetched.status_code == 200
        assert fetched.content == PNG
        assert fetched.headers["content-type"] == "image/png"
        assert fetched.headers["cache-control"] == "public, max-age=86400"

    async def test_logo_404_without_file(
        self, api_client: AsyncClient, employee_factory
    ) -> None:
        await employee_factory(username="l2", organization="БезЛоготипа")

        response = await api_client.get("/api/phonebook/organizations/БезЛоготипа/logo")

        assert response.status_code == 404

    async def test_name_with_space_is_quoted_in_url(
        self,
        api_client: AsyncClient,
        admin_headers: dict[str, str],
        upload_root: Path,
        employee_factory,
    ) -> None:
        name = "Рос atom"
        await employee_factory(username="l3", organization=name)

        uploaded = await api_client.post(
            f"/api/admin/phonebook/organizations/{name}/logo",
            headers=admin_headers,
            files={"file": ("logo.png", PNG, "image/png")},
        )
        assert uploaded.status_code == 200
        # Ответ и публичный роут сходятся на одном закодированном адресе.
        assert uploaded.json()["logo_url"] == logo_url(name)

        fetched = await api_client.get(logo_url(name))

        assert fetched.status_code == 200
        assert fetched.content == PNG


class TestAdminOrgHeader:
    async def test_anonymous_is_unauthorized(self, api_client: AsyncClient) -> None:
        response = await api_client.patch(
            "/api/admin/phonebook/organizations/Альфа", json={"phone": "1"}
        )

        assert response.status_code == 401
        assert response.headers["WWW-Authenticate"] == "Bearer"

    async def test_engineer_is_forbidden(
        self, api_client: AsyncClient, engineer: User
    ) -> None:
        response = await api_client.patch(
            "/api/admin/phonebook/organizations/Альфа",
            headers=bearer(engineer),
            json={"phone": "1"},
        )

        assert response.status_code == 403

    async def test_first_edit_creates_row_and_returns_header(
        self,
        api_client: AsyncClient,
        admin_headers: dict[str, str],
        employee_factory,
        session: AsyncSession,
    ) -> None:
        await employee_factory(username="h2", organization="Альфа")

        response = await api_client.patch(
            "/api/admin/phonebook/organizations/Альфа",
            headers=admin_headers,
            json={"phone": "+7 (495) 000-00-00", "address": "ул. Пример, 1"},
        )

        assert response.status_code == 200
        assert response.json() == {
            "organization": "Альфа",
            "phone": "+7 (495) 000-00-00",
            "email": None,
            "site": None,
            "address": "ул. Пример, 1",
            "logo_url": None,
        }
        row = await session.scalar(
            select(PhonebookOrganization).where(PhonebookOrganization.name == "Альфа")
        )
        assert row is not None and row.phone == "+7 (495) 000-00-00"

    async def test_unknown_section_is_404(
        self, api_client: AsyncClient, admin_headers: dict[str, str]
    ) -> None:
        response = await api_client.patch(
            "/api/admin/phonebook/organizations/НикогдаНеБыло",
            headers=admin_headers,
            json={"phone": "1"},
        )

        assert response.status_code == 404

    async def test_empty_payload_is_409(
        self, api_client: AsyncClient, admin_headers: dict[str, str], employee_factory
    ) -> None:
        await employee_factory(username="h3", organization="Альфа")

        response = await api_client.patch(
            "/api/admin/phonebook/organizations/Альфа", headers=admin_headers, json={}
        )

        assert response.status_code == 409

    async def test_blank_value_clears_the_field(
        self, api_client: AsyncClient, admin_headers: dict[str, str], employee_factory
    ) -> None:
        await employee_factory(username="h4", organization="Альфа")
        await api_client.patch(
            "/api/admin/phonebook/organizations/Альфа",
            headers=admin_headers,
            json={"phone": "+7 (495) 000-00-00"},
        )

        cleared = await api_client.patch(
            "/api/admin/phonebook/organizations/Альфа",
            headers=admin_headers,
            json={"phone": ""},
        )

        assert cleared.status_code == 200
        assert cleared.json()["phone"] is None

    async def test_extra_field_is_rejected(
        self, api_client: AsyncClient, admin_headers: dict[str, str], employee_factory
    ) -> None:
        await employee_factory(username="h5", organization="Альфа")

        response = await api_client.patch(
            "/api/admin/phonebook/organizations/Альфа",
            headers=admin_headers,
            json={"fax": "1"},
        )

        assert response.status_code == 422


class TestAdminOrgLogo:
    async def test_upload_stores_file_in_logo_subdir(
        self,
        api_client: AsyncClient,
        admin_headers: dict[str, str],
        upload_root: Path,
        employee_factory,
        session: AsyncSession,
    ) -> None:
        await employee_factory(username="u1", organization="Альфа")

        response = await api_client.post(
            "/api/admin/phonebook/organizations/Альфа/logo",
            headers=admin_headers,
            files={"file": ("logo.png", PNG, "image/png")},
        )

        assert response.status_code == 200
        row = await session.scalar(
            select(PhonebookOrganization).where(PhonebookOrganization.name == "Альфа")
        )
        assert row is not None and row.logo_path.startswith("phonebook/")
        stored = upload_root / row.logo_path
        assert stored.exists() and stored.read_bytes() == PNG

    async def test_upload_replaces_previous_file(
        self,
        api_client: AsyncClient,
        admin_headers: dict[str, str],
        upload_root: Path,
        employee_factory,
    ) -> None:
        await employee_factory(username="u2", organization="Альфа")
        for payload in (PNG, PNG_ALT):
            response = await api_client.post(
                "/api/admin/phonebook/organizations/Альфа/logo",
                headers=admin_headers,
                files={"file": ("logo.png", payload, "image/png")},
            )
            assert response.status_code == 200

        files = list((upload_root / "phonebook").iterdir())
        assert len(files) == 1
        fetched = await api_client.get(logo_url("Альфа"))
        assert fetched.content == PNG_ALT

    async def test_upload_too_large_is_413(
        self,
        api_client: AsyncClient,
        admin_headers: dict[str, str],
        upload_root: Path,
        employee_factory,
    ) -> None:
        await employee_factory(username="u3", organization="Альфа")
        too_large = PNG[:8] + b"x" * (LOGO_MAX_SIZE - 7)

        response = await api_client.post(
            "/api/admin/phonebook/organizations/Альфа/logo",
            headers=admin_headers,
            files={"file": ("big.png", too_large, "image/png")},
        )

        assert response.status_code == 413

    async def test_upload_wrong_mime_is_415(
        self,
        api_client: AsyncClient,
        admin_headers: dict[str, str],
        upload_root: Path,
        employee_factory,
    ) -> None:
        await employee_factory(username="u4", organization="Альфа")

        response = await api_client.post(
            "/api/admin/phonebook/organizations/Альфа/logo",
            headers=admin_headers,
            files={"file": ("doc.pdf", b"%PDF-1.5 fake content", "application/pdf")},
        )

        assert response.status_code == 415

    async def test_declared_png_with_pdf_content_is_415(
        self,
        api_client: AsyncClient,
        admin_headers: dict[str, str],
        upload_root: Path,
        employee_factory,
    ) -> None:
        await employee_factory(username="u5", organization="Альфа")

        response = await api_client.post(
            "/api/admin/phonebook/organizations/Альфа/logo",
            headers=admin_headers,
            files={"file": ("fake.png", b"%PDF-1.5 fake content", "image/png")},
        )

        assert response.status_code == 415

    async def test_delete_removes_file_and_url(
        self,
        api_client: AsyncClient,
        admin_headers: dict[str, str],
        upload_root: Path,
        employee_factory,
        session: AsyncSession,
    ) -> None:
        await employee_factory(username="u6", organization="Альфа")
        uploaded = await api_client.post(
            "/api/admin/phonebook/organizations/Альфа/logo",
            headers=admin_headers,
            files={"file": ("logo.png", PNG, "image/png")},
        )
        assert uploaded.status_code == 200

        deleted = await api_client.delete(
            "/api/admin/phonebook/organizations/Альфа/logo", headers=admin_headers
        )

        assert deleted.status_code == 200
        assert deleted.json()["logo_url"] is None
        row = await session.scalar(
            select(PhonebookOrganization).where(PhonebookOrganization.name == "Альфа")
        )
        assert row is not None and row.logo_path is None
        assert not (upload_root / "phonebook").exists() or not any(
            (upload_root / "phonebook").iterdir()
        )
        fetched = await api_client.get(logo_url("Альфа"))
        assert fetched.status_code == 404

    async def test_delete_without_logo_is_404(
        self,
        api_client: AsyncClient,
        admin_headers: dict[str, str],
        upload_root: Path,
        employee_factory,
    ) -> None:
        await employee_factory(username="u7", organization="Альфа")

        response = await api_client.delete(
            "/api/admin/phonebook/organizations/Альфа/logo", headers=admin_headers
        )

        assert response.status_code == 404

    async def test_engineer_cannot_upload_logo(
        self,
        api_client: AsyncClient,
        engineer: User,
        upload_root: Path,
        employee_factory,
    ) -> None:
        await employee_factory(username="u8", organization="Альфа")

        response = await api_client.post(
            "/api/admin/phonebook/organizations/Альфа/logo",
            headers=bearer(engineer),
            files={"file": ("logo.png", PNG, "image/png")},
        )

        assert response.status_code == 403
