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
WORKSPACE = FRONTEND / "workspace"

#: Первый строковой аргумент вызова Api.* — это путь к API.
API_CALL = re.compile(
    r"""Api\.(?:get|postJson|putJson|patchJson|deleteJson|postForm|postMultipart|downloadBlob)\(\s*"([^"]+)\""""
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

    @pytest.mark.parametrize("asset", ("api.js", "auth.js", "user.js", "workspace.js"))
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
        for script in ("auth.js", "user.js", "workspace.js", "admin.js"):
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

    @pytest.mark.parametrize("script", ("user.js", "workspace.js", "admin.js"))
    def test_data_is_rendered_through_text_content(self, script: str) -> None:
        source = (ASSETS / script).read_text(encoding="utf-8")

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

        assert 'var DEFAULT_TOKEN_KEY = "helpdesk_token"' in source
        assert 'body.getAttribute("data-token-key")' in source
        assert 'headers.Authorization = "Bearer " + token' in source

    def test_contours_do_not_share_one_session_slot(self) -> None:
        """Один origin: без раздельных ключей токен заявителя попал бы в рабочее место."""
        staff_pages = {
            "login": (WORKSPACE / "login.html").read_text(encoding="utf-8"),
            "pool": (WORKSPACE / "index.html").read_text(encoding="utf-8"),
            "admin": (WORKSPACE / "admin.html").read_text(encoding="utf-8"),
            "phonebook": (WORKSPACE / "phonebook.html").read_text(encoding="utf-8"),
        }
        for name, html in staff_pages.items():
            assert 'data-token-key="helpdesk_staff_token"' in html, name

        applicant = (FRONTEND / "index.html").read_text(encoding="utf-8")
        assert "data-token-key" not in applicant
        assert "helpdesk_staff_token" not in applicant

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


class TestWorkspaceCreateForm:
    """Форма «создать от имени сотрудника» в пуле: контракт полей и запросов."""

    def test_pool_page_has_all_create_form_fields(self) -> None:
        html = (WORKSPACE / "index.html").read_text(encoding="utf-8")

        for element_id in (
            "create-form",
            "initiator-search",
            "initiator-select",
            "create-subject",
            "create-description",
            "create-category",
            "create-file",
            "create-submit",
            "create-status",
        ):
            assert f'id="{element_id}"' in html, element_id

        # Форма — отдельная карточка справа от карточки заявки.
        assert html.index('id="detail"') < html.index('id="create-form"')
        # Селект наполняется скриптом — статический disabled заблокировал бы выбор.
        assert 'id="initiator-select" disabled' not in html

    def test_create_form_posts_multipart_to_workspace(self) -> None:
        source = (ASSETS / "workspace.js").read_text(encoding="utf-8")

        assert 'Api.postMultipart("/workspace/tickets"' in source
        for field in ("employee_id", "subject", "description", "category_id"):
            assert f"{field}:" in source, field
        # Инициаторы — из справочника, а не из пула.
        assert '"/workspace/initiators"' in source
        # После наполнения селект обязан разблокироваться, а список — грузиться
        # сразу после проверки сессии.
        assert "select.disabled = false" in source
        assert 'searchInitiators("")' in source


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

    def test_retry_never_loads_data_without_a_token(self) -> None:
        user = (ASSETS / "user.js").read_text(encoding="utf-8")

        assert "Auth.retry().then(afterLogin)" not in user
        assert "if (!Api.getToken() || !state.me" in user

    def test_page_exposes_the_domain_login_gate(self) -> None:
        html = (FRONTEND / "index.html").read_text(encoding="utf-8")

        for element_id in (
            "gate",
            "gate-error",
            "gate-retry",
            "gate-dev-form",
            "gate-username",
            "gate-dev-submit",
            "to-workspace",
            "who",
            "logout",
        ):
            assert f'id="{element_id}"' in html, element_id
        # Паролей нет: заявитель аутентифицируется доменом, а не локальной формой.
        assert 'type="password"' not in html

    def test_dev_login_is_a_passwordless_fallback(self) -> None:
        html = (FRONTEND / "index.html").read_text(encoding="utf-8")
        auth = (ASSETS / "auth.js").read_text(encoding="utf-8")

        assert "devLogin" in auth
        assert '"/auth/sso?username="' in auth
        assert 'headers.get("X-Dev-Login") === "1"' in auth
        assert 'id="gate-dev-form"' in html
        assert 'type="password"' not in html

    def test_staff_is_pointed_to_the_workspace(self) -> None:
        html = (FRONTEND / "index.html").read_text(encoding="utf-8")
        user = (ASSETS / "user.js").read_text(encoding="utf-8")

        assert 'href="/workspace"' in html
        assert 'session.me.kind === "user"' in user


class TestWorkspacePages:
    async def test_login_and_pool_are_served(self, live_client: AsyncClient) -> None:
        login = await live_client.get("/workspace/login")
        pool = await live_client.get("/workspace")

        assert login.status_code == 200
        assert 'data-workspace-page="login"' in login.text
        assert "/assets/workspace.js" in login.text
        assert pool.status_code == 200
        assert 'data-workspace-page="pool"' in pool.text
        assert 'id="only-mine"' in pool.text and 'id="only-unassigned"' in pool.text

    async def test_admin_page_is_served(self, live_client: AsyncClient) -> None:
        page = await live_client.get("/workspace/config")
        script = await live_client.get("/assets/admin.js")

        assert page.status_code == 200
        assert 'data-workspace-page="admin"' in page.text
        assert "/assets/admin.js" in page.text
        assert script.status_code == 200
        assert "javascript" in script.headers["content-type"]

    async def test_phonebook_page_is_served(self, live_client: AsyncClient) -> None:
        page = await live_client.get("/workspace/phonebook")
        script = await live_client.get("/assets/phonebook.js")

        assert page.status_code == 200
        assert 'data-workspace-page="phonebook"' in page.text
        assert "/assets/phonebook.js" in page.text
        for element_id in ("search", "department", "results", "summary", "prev", "next", "empty"):
            assert f'id="{element_id}"' in page.text, element_id
        assert script.status_code == 200
        assert "javascript" in script.headers["content-type"]

    def test_phonebook_uses_the_staff_api_and_safe_dom(self) -> None:
        script = (ASSETS / "phonebook.js").read_text(encoding="utf-8")
        pool = (WORKSPACE / "index.html").read_text(encoding="utf-8")

        assert 'Api.get("/workspace/phonebook/departments")' in script
        assert 'return "/workspace/phonebook?" + params.toString()' in script
        assert "textContent" in script
        assert "innerHTML" not in script
        # Добавочный — SIP-абонент АТС, мобильный остаётся звонком по номеру.
        assert "sip.ptgs.ru" in script
        assert "tel:" in script
        assert 'href="/workspace/phonebook"' in pool

    def test_phonebook_tree_and_admin_editor_are_wired(self) -> None:
        page = (WORKSPACE / "phonebook.html").read_text(encoding="utf-8")
        script = (ASSETS / "phonebook.js").read_text(encoding="utf-8")

        for element_id in (
            "tree-panel",
            "department-tree",
            "tree-reset",
            "tree-empty",
            "employee-dialog",
            "employee-form",
            "employee-last-name",
            "employee-first-name",
            "employee-position",
            "employee-department",
            "employee-phone",
            "employee-mobile-phone",
            "employee-email",
            "employee-note",
            "employee-messenger",
            "employee-reset",
            "print",
        ):
            assert f'id="{element_id}"' in page, element_id

        assert 'Api.get("/workspace/phonebook/tree")' in script
        assert "function treeNode(node, depth)" in script
        assert "function selectDepartment(path)" in script
        assert "function groupByDepartment(items)" in script
        assert "function section(department, people)" in script
        assert "person.position" in script
        assert "person.mobile_phone" in script
        assert "person.note" in script
        assert "person.messenger" in script
        assert "function messengerHref(value)" in script
        assert "window.print()" in script
        assert "sticky top-0" in page
        # Клик по родителю фильтрует поддерево, а не только сам отдел.
        assert "state.department = path;" in script
        assert '"/admin/employees/" + encodeURIComponent(person.id)' in script
        assert '"/reset-manual"' in script
        assert "isAdmin()" in script
        # Форма правит только изменённые поля: остальные не закрепляются.
        assert "Object.keys(values).forEach" in script

    def test_phonebook_edit_is_admin_only(self) -> None:
        script = (ASSETS / "phonebook.js").read_text(encoding="utf-8")

        assert "function openEmployeeDialog(person)" in script
        assert "if (!isAdmin()) {" in script
        assert 'state.me.role === "admin"' in script

    def test_phonebook_card_links_to_the_ticket_form(self) -> None:
        """Из карточки справочника — прямой переход в форму заявки."""
        script = (ASSETS / "phonebook.js").read_text(encoding="utf-8")

        assert '"/workspace?new=1&initiator=" + encodeURIComponent(person.id)' in script
        assert "Создать заявку" in script
        # Ссылка не должна попадать на печать карточек.
        card = script.split("function card(person)", 1)[1].split("function phoneLine", 1)[0]
        assert "no-print" in card
        # Переход понимает и инженер: права на редактирование карточки не нужны.
        assert "if (isAdmin()) {" in card

    def test_pool_page_applies_the_phonebook_deep_link(self) -> None:
        """?new=1&initiator= подставляет инициатора и убирает параметры из строки."""
        script = (ASSETS / "workspace.js").read_text(encoding="utf-8")

        assert "function newTicketRequest()" in script
        assert 'params.get("new") !== "1"' in script
        assert '"/workspace/initiators?employee_id="' in script
        assert 'params.delete("initiator")' in script
        # Выбор должен пережить первичную загрузку справочников формы.
        boot = script.split("requireStaff().then", 1)[1]
        assert "Promise.all([" in boot
        assert "loadCreateCategories()" in boot and 'searchInitiators("")' in boot
        assert "applyNewTicketRequest" in boot
        assert 'el("create-subject").focus()' in script

    def test_login_posts_a_urlencoded_form(self) -> None:
        workspace = (ASSETS / "workspace.js").read_text(encoding="utf-8")
        api = (ASSETS / "api.js").read_text(encoding="utf-8")

        assert 'Api.postForm("/auth/login"' in workspace
        assert "application/x-www-form-urlencoded" in api

    def test_employee_token_is_not_accepted_as_a_staff_session(self) -> None:
        workspace = (ASSETS / "workspace.js").read_text(encoding="utf-8")

        assert 'me.kind !== "user"' in workspace
        assert workspace.count("Api.clearToken();") >= 2

    def test_action_buttons_follow_the_backend_transition_rules(self) -> None:
        workspace = (ASSETS / "workspace.js").read_text(encoding="utf-8")

        assert 'ticket.status === "new" && !ticket.assignee_id' in workspace
        assert 'ticket.status !== "in_progress"' in workspace
        assert "ticket.assignee_id === state.me.id" in workspace
        assert "isAdmin() ||" in workspace

    def test_assignee_transfer_controls_are_wired(self) -> None:
        workspace = (ASSETS / "workspace.js").read_text(encoding="utf-8")
        html = (WORKSPACE / "index.html").read_text(encoding="utf-8")

        assert "function canAssign(ticket)" in workspace
        assert 'Api.get("/workspace/assignees")' in workspace
        assert (
            '"/workspace/tickets/" + encodeURIComponent(state.selected) + "/assign"'
            in workspace
        )
        assert "assignee_id: assigneeId" in workspace
        assert 'id="assignee-select"' in html
        assert 'id="assign"' in html

    def test_assignee_and_history_are_separate_blocks(self) -> None:
        """Исполнитель и история — самостоятельные карточки, а не строки меты."""
        html = (WORKSPACE / "index.html").read_text(encoding="utf-8")
        workspace = (ASSETS / "workspace.js").read_text(encoding="utf-8")

        assert 'id="assignee-card"' in html
        assert 'id="assignee-current"' in html
        assert 'id="history-card"' in html
        assert 'id="detail-logs"' in html
        # В общей шапке карточки исполнителя быть не должно — он в своём блоке.
        assert '["Исполнитель",' not in workspace
        assert "function renderAssigneeInfo(ticket)" in workspace

    def test_ticket_sections_are_separate_tabs(self) -> None:
        """Разделы карточки — вкладки, независимые от фильтра пула."""
        html = (WORKSPACE / "index.html").read_text(encoding="utf-8")
        workspace = (ASSETS / "workspace.js").read_text(encoding="utf-8")

        for name in ("ticket", "applicant", "assignee", "history"):
            assert f'data-detail-tab="{name}"' in html
            assert f'data-detail-panel="{name}"' in html
        assert 'id="detail-panel-applicant"' in html
        assert 'id="detail-panel-assignee"' in html
        assert 'id="detail-panel-history"' in html
        assert (
            html.index('id="detail-panel-applicant"')
            < html.index('id="applicant-card"')
            < html.index('id="detail-panel-assignee"')
        )
        assert "function renderDetailTabs()" in workspace
        assert 'state.detailTab = "ticket"' in workspace
        # Статусные фильтры остаются на data-tab: атрибуты вкладок разные,
        # иначе renderTabs() перекрасил бы разделы карточки.
        assert 'data-tab="assignee"' not in html
        assert 'data-tab="history"' not in html

    def test_description_is_visually_highlighted(self) -> None:
        html = (WORKSPACE / "index.html").read_text(encoding="utf-8")

        assert 'id="description-card"' in html
        assert "border-l-4 border-l-blue-600 bg-blue-50" in html

    def test_messages_are_rendered_as_chat_bubbles(self) -> None:
        workspace = (ASSETS / "workspace.js").read_text(encoding="utf-8")
        html = (WORKSPACE / "index.html").read_text(encoding="utf-8")

        assert "function renderMessages(ticket)" in workspace
        assert 'fromStaff ? "justify-end" : "justify-start"' in workspace
        assert "rounded-2xl" in workspace
        assert 'id="messages-count"' in html

    def test_ticket_actions_are_next_to_the_reply_button(self) -> None:
        """«Взять в работу» и «Закрыть» стоят в одном ряду с ответом."""
        html = (WORKSPACE / "index.html").read_text(encoding="utf-8")
        workspace = (ASSETS / "workspace.js").read_text(encoding="utf-8")

        markers = ['id="reply-body"', 'id="reply-submit"', 'id="take"', 'id="close"']
        positions = [html.index(marker) for marker in markers]
        assert positions == sorted(positions)
        # Якорь — в пределах reply-form: форма создания выше не смещает его.
        reply_form = html[html.index('id="reply-form"'):]
        assert 'id="take"' in reply_form[: reply_form.index("</form>")]
        # Подсказки разделены: доступность ответа — у поля, действия — у кнопок.
        assert "var hints = [takeHint(ticket), closeHint(ticket), waitHint(ticket)]" in workspace
        assert 'el("reply-hint").textContent = replyHint' in workspace

    def test_mutually_exclusive_pool_flags(self) -> None:
        """«Мои» + «свободные» на сервере дают пустой выбор — фронд это исключает."""
        workspace = (ASSETS / "workspace.js").read_text(encoding="utf-8")

        assert "unassigned.checked = false;" in workspace
        assert "mine.checked = false;" in workspace

    def test_polling_and_download_path(self) -> None:
        workspace = (ASSETS / "workspace.js").read_text(encoding="utf-8")

        assert "POLL_INTERVAL_MS = 5000" in workspace
        assert 'ticket.status !== "closed"' in workspace
        assert "Api.downloadBlob(" in workspace
        # отдача вложений — общий маршрут, доступный владельцу и staff
        assert '"/tickets/" + encodeURIComponent(ticketId) + "/attachments/"' in workspace
        assert "document.hidden" in workspace

    def test_logout_clears_the_staff_session(self) -> None:
        workspace = (ASSETS / "workspace.js").read_text(encoding="utf-8")

        assert 'window.location.assign("/workspace/login")' in workspace
        assert "Api.clearToken();" in workspace

    def test_empty_notices_are_hidden_when_content_exists(self) -> None:
        """show() снимает hidden при true: перевёрнутый флаг скрывал бы переписку."""
        workspace = (ASSETS / "workspace.js").read_text(encoding="utf-8")

        assert 'show(el("messages-empty"), items.length === 0)' in workspace
        assert 'show(el("attachments-empty"), list.length === 0)' in workspace

    def test_returning_to_the_tab_refreshes_the_open_card(self) -> None:
        workspace = (ASSETS / "workspace.js").read_text(encoding="utf-8")

        assert "if (state.selected) {" in workspace
        assert "refreshSelected().catch" in workspace


class TestApplicantTicketCard:
    """Карточка заявителя повторяет рабочее место ИТ-отдела."""

    @pytest.fixture(scope="class")
    def page(self) -> str:
        return (FRONTEND / "index.html").read_text(encoding="utf-8")

    @pytest.fixture(scope="class")
    def script(self) -> str:
        return (ASSETS / "user.js").read_text(encoding="utf-8")

    def test_sections_are_the_same_tabs(self, page: str, script: str) -> None:
        for name in ("ticket", "applicant", "assignee", "history"):
            assert f'data-detail-tab="{name}"' in page
            assert f'data-detail-panel="{name}"' in page
        for element_id in (
            "detail-panel-applicant",
            "detail-panel-assignee",
            "detail-panel-history",
            "applicant-details",
            "assignee-current",
            "detail-logs",
            "history-empty",
        ):
            assert f'id="{element_id}"' in page, element_id
        assert "function renderDetailTabs()" in script
        assert 'state.detailTab = "ticket"' in script

    def test_description_and_chat_match_the_workspace(self, page: str, script: str) -> None:
        assert 'id="description-card"' in page
        assert "border-l-4 border-l-blue-600 bg-blue-50" in page
        assert "function renderMessages(ticket)" in script
        assert 'fromStaff ? "justify-end" : "justify-start"' in script
        assert "rounded-2xl" in script
        assert 'id="messages-count"' in page

    def test_status_filter_is_a_tab_row(self, page: str, script: str) -> None:
        for status in ("", "new", "in_progress", "closed"):
            assert f'data-tab="{status}"' in page
        assert "function renderTabs()" in script
        assert 'button.getAttribute("data-tab")' in script

    def test_actions_are_in_one_row_with_the_reply_button(self, page: str) -> None:
        markers = ['id="reply-body"', 'id="reply-submit"', 'id="reload"']
        positions = [page.index(marker) for marker in markers]
        assert positions == sorted(positions)
        assert page.index('id="reload"') < page.index(
            "</form>", page.index('id="reply-form"')
        )

    def test_applicant_cannot_take_close_or_reassign(self, page: str, script: str) -> None:
        assert 'id="take"' not in page
        assert 'id="close"' not in page
        assert 'id="assignee-select"' not in page
        assert '"/take"' not in script
        assert '"/close"' not in script
        assert '"/assign"' not in script
        # Контакты исполнителя и заявителя — ссылками, как в рабочем месте;
        # рабочий телефон — SIP-абонент АТС.
        assert 'person.email ? "mailto:" + person.email' in script
        assert "sipHref(person.phone)" in script


class TestTicketFlowImprovements:
    """Шаги 2, 4, 5, 6 плана: вложения в ответе, поиск пула, подтверждение закрытия."""

    def test_reply_forms_accept_a_file_in_both_contours(self) -> None:
        for page in (FRONTEND / "index.html", WORKSPACE / "index.html"):
            html = page.read_text(encoding="utf-8")
            assert 'id="reply-file"' in html, page
            assert 'id="reply-file-clear"' in html, page
            # Тот же whitelist и лимит, что и у вложения заявки.
            reply = html.split('id="reply-file"', 1)[1][:300]
            assert ".png" in reply and ".docx" in reply
            assert "до 10 МБ" in html.split('id="reply-file"', 1)[0][-300:]

    def test_reply_with_file_uses_multipart(self) -> None:
        for script in (ASSETS / "user.js", ASSETS / "workspace.js"):
            source = script.read_text(encoding="utf-8")
            assert "Api.postMultipart(" in source, script
            assert 'el("reply-file")' in source, script
            assert "Api.validateFile(file)" in source, script
            # Без файла остаётся прежний JSON-контракт.
            assert "Api.postJson(" in source, script

    def test_message_attachments_are_rendered_in_the_bubble(self) -> None:
        for script in (ASSETS / "user.js", ASSETS / "workspace.js"):
            source = script.read_text(encoding="utf-8")
            assert "message.attachments" in source, script
            assert "Api.formatSize(file.size_bytes)" in source, script

    def test_pool_has_search_filters_and_sort(self) -> None:
        html = (WORKSPACE / "index.html").read_text(encoding="utf-8")
        for element_id in (
            "pool-filters", "pool-q", "pool-category", "pool-assignee", "pool-sort", "pool-reset",
        ):
            assert f'id="{element_id}"' in html, element_id
        for value in ("created_desc", "created_asc", "updated_desc"):
            assert f'value="{value}"' in html, value

    def test_pool_query_sends_the_new_parameters(self) -> None:
        source = (ASSETS / "workspace.js").read_text(encoding="utf-8")
        query = source.split("function query()", 1)[1].split("function writeFiltersUrl", 1)[0]
        for param in ("q=", "category_id=", "assignee_id=", "sort="):
            assert param in query, param

    def test_pool_filters_live_in_the_url(self) -> None:
        source = (ASSETS / "workspace.js").read_text(encoding="utf-8")
        assert "function readFiltersUrl()" in source
        assert "function writeFiltersUrl()" in source
        assert "history.replaceState" in source
        # Поиск не дёргает сервер на каждую букву.
        assert "}, 300);" in source
        assert 'el("pool-reset")' in source

    def test_close_requires_confirmation(self) -> None:
        html = (WORKSPACE / "index.html").read_text(encoding="utf-8")
        source = (ASSETS / "workspace.js").read_text(encoding="utf-8")

        for element_id in (
            "close-dialog", "close-form", "close-hours", "close-confirm",
            "close-without-hours", "close-cancel", "close-dialog-error",
        ):
            assert f'id="{element_id}"' in html, element_id
        # Кнопка «Закрыть» открывает диалог, а не шлёт запрос немедленно.
        assert 'el("close").addEventListener("click", openCloseDialog)' in source
        assert "function openCloseDialog()" in source
        assert "showModal" in source
        # Запрос уходит только из обработчиков диалога.
        assert 'el("close-form").addEventListener("submit"' in source
        assert 'el("close-without-hours").addEventListener("click"' in source

    def test_close_hours_are_validated_before_the_request(self) -> None:
        source = (ASSETS / "workspace.js").read_text(encoding="utf-8")
        close = source.split("function closeTicket(withHours)", 1)[1]
        close = close.split("function sendReply", 1)[0]
        assert r"/^\d+(\.\d{1,2})?$/" in close
        assert "9999.99" in close
        assert 'el("close-dialog-error")' in close
        # «Без учёта» не отправляет часы вовсе.
        assert "if (withHours) {" in close

    def test_create_forms_show_limits_counters_and_category_hint(self) -> None:
        pool = (WORKSPACE / "index.html").read_text(encoding="utf-8")
        portal = (FRONTEND / "index.html").read_text(encoding="utf-8")

        create_file = pool.split('id="create-file"', 1)[1][:200]
        assert ".png" in create_file and ".docx" in create_file
        assert "до 10 МБ" in pool.split('id="create-file"', 1)[0][-200:]
        for element_id in (
            "create-subject-count", "create-description-count", "create-category-hint",
        ):
            assert f'id="{element_id}"' in pool, element_id
        for element_id in ("subject-count", "description-count", "category-hint"):
            assert f'id="{element_id}"' in portal, element_id

    def test_category_description_is_shown(self) -> None:
        for script in (ASSETS / "user.js", ASSETS / "workspace.js"):
            source = script.read_text(encoding="utf-8")
            assert "category.description" in source, script

    def test_created_on_behalf_ticket_opens_immediately(self) -> None:
        source = (ASSETS / "workspace.js").read_text(encoding="utf-8")
        create = source.split("function submitCreateTicket", 1)[1]
        create = create.split("function fetchDetail", 1)[0]
        assert "renderDetail(ticket)" in create
        assert "updateTicketUrl(ticket.id)" in create

    def test_errors_do_not_disappear_on_a_timer(self) -> None:
        for script in (ASSETS / "user.js", ASSETS / "workspace.js"):
            source = script.read_text(encoding="utf-8")
            notice = source.split("function notice(text, tone)", 1)[1]
            notice = notice.split("var STATUS_LABELS", 1)[0]
            assert 'tone === "error"' in notice, script
            assert "return;" in notice, script


class TestAdminPages:
    @pytest.fixture(scope="class")
    def page(self) -> str:
        return (WORKSPACE / "admin.html").read_text(encoding="utf-8")

    @pytest.fixture(scope="class")
    def script(self) -> str:
        return (ASSETS / "admin.js").read_text(encoding="utf-8")

    def test_all_sections_are_present(self, page: str) -> None:
        for tab in ("ldap", "smtp", "categories", "users", "employees"):
            assert f'data-admin-tab="{tab}"' in page, tab
            assert f'data-panel="{tab}"' in page, tab

    def test_passwords_are_write_only(self, page: str, script: str) -> None:
        # Поля есть, но ни одно не получает сохранённое значение.
        assert page.count('type="password"') >= 2
        assert 'el("ldap-password").value = "";' in script
        assert 'el("smtp-password").value = "";' in script
        assert "= cfg.bind_password;" not in script
        assert "= cfg.password;" not in script
        assert "Пароль задан" in script

    def test_empty_password_means_do_not_change(self, script: str) -> None:
        ldap = script.split("function saveLdap", 1)[1].split("function syncEmployees", 1)[0]
        smtp = script.split("function saveSmtp", 1)[1].split("function testSmtp", 1)[0]
        assert "if (password) {" in ldap and "payload.bind_password = password" in ldap
        assert "if (password) {" in smtp and "payload.password = password" in smtp
        # Пароль нового инженера — обязательное поле, это не «не менять».
        users = script.split("function renderUserEditor", 1)[1].split("function renderUsers", 1)[0]
        assert "if (password.value) {" in users

    def test_sync_and_test_email_buttons(self, script: str, page: str) -> None:
        assert 'Api.postJson("/admin/employees/sync"' in script
        assert 'Api.postJson("/admin/config/smtp/test"' in script
        assert 'id="ldap-sync"' in page
        assert 'id="smtp-test-form"' in page

    def test_crud_endpoints_match_the_admin_api(self, script: str) -> None:
        assert 'Api.get("/admin/config/ldap")' in script
        assert 'Api.putJson("/admin/config/ldap"' in script
        assert 'Api.get("/admin/config/smtp")' in script
        assert 'Api.putJson("/admin/config/smtp"' in script
        assert 'Api.get("/admin/categories")' in script
        assert 'Api.postJson("/admin/categories"' in script
        assert 'Api.patchJson("/admin/categories/"' in script
        assert 'Api.deleteJson("/admin/categories/"' in script
        assert 'Api.get("/admin/users?' in script
        assert 'Api.postJson("/admin/users"' in script
        assert 'Api.patchJson("/admin/users/"' in script
        assert 'Api.get("/admin/employees?' in script

    def test_service_access_controls_live_in_the_employees_tab(
        self, page: str, script: str
    ) -> None:
        """Режим доступа и личные разрешения админ правит в справочнике сотрудников."""
        for element_id in ("access-mode", "access-save", "access-hint", "employees-access-filter"):
            assert f'id="{element_id}"' in page, element_id
        assert 'value="all"' in page and 'value="selected"' in page

        assert 'Api.get("/admin/config/access")' in script
        assert 'Api.putJson("/admin/config/access"' in script
        assert '"/access"' in script
        assert "{ granted: !granted }" in script
        # Фильтр списка должен уходить в запрос, иначе «без доступа» не найти.
        query = script.split("function employeesQuery", 1)[1].split("return parts.join", 1)[0]
        assert "employees-access-filter" in query and 'parts.push("access=' in query

    def test_service_access_mode_warns_before_locking_everyone(self, script: str) -> None:
        """Переключение на закрытый список при нуле выдач требует подтверждения."""
        save = script.split("function saveAccessMode", 1)[1].split("function renderEmployees", 1)[0]
        assert "window.confirm" in save
        assert "Ни одному сотруднику не выдан доступ" in save

    def test_employee_editor_edits_name_department_and_pins_from_ad(
        self, script: str
    ) -> None:
        """Карточка сотрудника: ФИО и отдел редактируются; галочка закрепляет их от AD."""
        editor = (
            script.split("function renderEmployeeEditor", 1)[1]
            .split("function loadEmployees", 1)[0]
        )
        assert 'labeledInput("Фамилия"' in editor
        assert 'labeledInput("Имя"' in editor
        assert 'labeledInput("Отчество"' in editor
        assert 'labeledInput("Отдел"' in editor
        # Галочка «Не обновлять из AD» отправляет ФИО и отдел даже без
        # изменения значений — сервер закрепляет их в manual_fields.
        assert '"Не обновлять из AD"' in editor
        assert "pinFromAd.checked" in editor
        assert '["first_name", "last_name", "middle_name", "department"]' in editor

    def test_only_admin_can_use_the_page(self, script: str) -> None:
        assert 'me.role !== "admin"' in script
        assert "Эта страница доступна только администратору" in script

    def test_pool_links_to_admin_only_for_admin(self) -> None:
        worker = (ASSETS / "workspace.js").read_text(encoding="utf-8")
        html = (WORKSPACE / "index.html").read_text(encoding="utf-8")

        assert 'href="/workspace/config"' in html
        assert 'id="admin-link"' in html
        assert 'show(el("admin-link"), me.role === "admin")' in worker
        assert 'show(el("admin-link"), false);' in worker


class TestPublicPhonebookPage:
    """Публичный справочник (/phonebook): вкладки-разделы, шапка, поиск, заявка.

    Страница без авторизации, поэтому контракты проверяются особенно строго:
    токен не хранится, структура — значения «организации», порядок карточек
    решает сервер, а пользовательские строки идут в DOM только через textContent.
    """

    async def test_page_is_served_without_auth(self, live_client: AsyncClient) -> None:
        page = await live_client.get("/phonebook")
        script = await live_client.get("/assets/directory.js")

        assert page.status_code == 200
        assert "/assets/directory.js" in page.text
        # Публичная страница не хранит ни один токен.
        assert "data-token-key" not in page.text
        assert "helpdesk_staff_token" not in page.text
        assert script.status_code == 200
        assert "javascript" in script.headers["content-type"]

    def test_search_placeholder_matches_the_contract(self) -> None:
        html = (FRONTEND / "phonebook.html").read_text(encoding="utf-8")

        assert 'placeholder="примеры: мария иванова, секретарь, 2039"' in html

    def test_header_links_back_to_the_ticket_page(self) -> None:
        """Из справочника можно уйти в заявки: страницы ходят туда-обратно."""
        html = (FRONTEND / "phonebook.html").read_text(encoding="utf-8")

        assert 'id="tickets-link"' in html
        assert 'href="/" ' in html.replace("\n", " ")
        assert "Заявки" in html

    def test_required_elements_are_present(self) -> None:
        html = (FRONTEND / "phonebook.html").read_text(encoding="utf-8")

        for element_id in (
            "notice",
            "sections-nav",
            "sections-empty",
            "sections-loading",
            "org-header",
            "groups",
            "search-results",
            "search-summary",
            "loading",
            "empty",
            "feedback-dialog",
            "feedback-form",
            "fb-context",
            "fb-name",
            "fb-contact",
            "fb-message",
            "fb-error",
            "fb-close",
            "print",
            "admin-link",
        ):
            assert f'id="{element_id}"' in html, element_id

    def test_node_management_ui_is_removed(self) -> None:
        """Старое управление узлами на публичной странице не осталось."""
        html = (FRONTEND / "phonebook.html").read_text(encoding="utf-8")
        script = (ASSETS / "directory.js").read_text(encoding="utf-8")

        assert 'Api.get("/phonebook/tree"' not in script
        assert "/admin/phonebook/nodes" not in script
        assert "id=\"node\"" not in html

    def test_employee_card_phone_is_a_sip_link(self) -> None:
        """Рабочий телефон в карточке — sip:НОМЕР@sip.ptgs.ru, сотовый и шапка — tel:."""
        script = (ASSETS / "directory.js").read_text(encoding="utf-8")
        hint = (FRONTEND / "phonebook.html").read_text(encoding="utf-8")
        staff_hint = (WORKSPACE / "phonebook.html").read_text(encoding="utf-8")

        assert "sip:" in script and "sip.ptgs.ru" in script
        # Сотовый и телефон организации — обычные звонки, не добавочные АТС.
        assert script.count("tel:") >= 2
        assert "sip:НОМЕР@sip.ptgs.ru" in hint
        assert "sip:НОМЕР@sip.ptgs.ru" in staff_hint

    def test_sections_and_page_are_loaded_from_the_api(self) -> None:
        script = (ASSETS / "directory.js").read_text(encoding="utf-8")

        assert 'Api.get("/phonebook/sections")' in script
        assert (
            'Api.get("/phonebook/page?organization=" + encodeURIComponent(state.current)'
            in script
        )

    def test_search_queries_the_entries_endpoint(self) -> None:
        script = (ASSETS / "directory.js").read_text(encoding="utf-8")

        assert '"/phonebook/entries?q="' in script
        assert '"&page=1&size=" + SEARCH_PAGE_SIZE' in script

    def test_search_page_size_mirrors_the_backend(self) -> None:
        from app.core.pagination import MAX_PAGE_SIZE

        script = (ASSETS / "directory.js").read_text(encoding="utf-8")

        assert f"SEARCH_PAGE_SIZE = {MAX_PAGE_SIZE}" in script

    def test_feedback_carries_card_id(self) -> None:
        script = (ASSETS / "directory.js").read_text(encoding="utf-8")

        assert 'Api.postJson("/phonebook/feedback"' in script
        assert "payload.card_id = state.feedbackCard.id" in script
        # Контекст карточки виден отправителю в диалоге.
        assert '"О карточке: "' in script

    def test_retry_after_is_surfaced_for_throttle(self) -> None:
        script = (ASSETS / "directory.js").read_text(encoding="utf-8")

        assert '"Retry-After"' in script

    def test_copy_uses_clipboard_with_fallback(self) -> None:
        script = (ASSETS / "directory.js").read_text(encoding="utf-8")

        assert "navigator.clipboard.writeText" in script
        assert 'document.execCommand("copy")' in script

    def test_messenger_schemes_are_wired(self) -> None:
        script = (ASSETS / "directory.js").read_text(encoding="utf-8")

        assert 'scheme === "telegram"' in script
        assert '"https://t.me/"' in script
        assert '"https://wa.me/"' in script
        assert 'scheme === "skype"' in script
        assert 'scheme === "viber"' in script

    def test_section_is_kept_in_the_url(self) -> None:
        script = (ASSETS / "directory.js").read_text(encoding="utf-8")

        assert '"?organization="' in script
        assert "window.history.replaceState" in script

    def test_print_button_calls_window_print(self) -> None:
        html = (FRONTEND / "phonebook.html").read_text(encoding="utf-8")
        script = (ASSETS / "directory.js").read_text(encoding="utf-8")

        assert 'id="print"' in html
        assert "window.print()" in script

    def test_admin_link_points_to_workspace_admin(self) -> None:
        html = (FRONTEND / "phonebook.html").read_text(encoding="utf-8")

        assert 'href="/workspace/admin"' in html

    def test_phonebook_links_on_applicant_and_engineer_screens(self) -> None:
        """Кнопка перехода на экранах без авторизации, заявителя и инженера.

        Публичная страница ``/`` — это и экран без авторизации (затвор),
        и экран инициатора после входа; ссылка одна в шапке. У инженера в
        рабочем месте оба справочника: внутренний (узлы) и публичный.
        """
        applicant = (FRONTEND / "index.html").read_text(encoding="utf-8")
        pool = (WORKSPACE / "index.html").read_text(encoding="utf-8")

        assert 'href="/phonebook"' in applicant
        assert 'href="/workspace/phonebook"' in pool
        assert 'href="/phonebook"' in pool


class TestPrintablePhonebookPage:
    """Форма для печати (/phonebook/print): дерево разделов и отделов строками.

    Страница открыта без авторизации, как и сам справочник: новый API-контракт
    не вводится — документ собирается из /phonebook/sections и /phonebook/page,
    порядок разделов, отделов и карточек решает сервер. Столбцы формы:
    ФИО — Должность — адрес эл.почты — телефон.
    """

    async def test_print_page_is_served_without_auth(self, live_client: AsyncClient) -> None:
        page = await live_client.get("/phonebook/print")

        assert page.status_code == 200
        assert "/assets/api.js" in page.text
        # Публичная страница не хранит ни один токен.
        assert "data-token-key" not in page.text
        assert "helpdesk_staff_token" not in page.text

    def test_print_document_reuses_the_public_endpoints(self) -> None:
        script = (ASSETS / "phonebook-print.js").read_text(encoding="utf-8")

        assert 'Api.get("/phonebook/sections")' in script
        assert '"/phonebook/page?organization=" + encodeURIComponent(key)' in script

    def test_print_columns_match_the_contract(self) -> None:
        script = (ASSETS / "phonebook-print.js").read_text(encoding="utf-8")

        for column in ("ФИО", "Должность", "Адрес эл.почты", "Телефон"):
            assert column in script, column

    def test_print_button_calls_window_print(self) -> None:
        html = (FRONTEND / "phonebook-print.html").read_text(encoding="utf-8")
        script = (ASSETS / "phonebook-print.js").read_text(encoding="utf-8")

        assert 'id="print"' in html
        assert "window.print()" in script

    def test_phonebook_page_links_to_the_print_form(self) -> None:
        html = (FRONTEND / "phonebook.html").read_text(encoding="utf-8")

        assert 'href="/phonebook/print"' in html


class TestCspCompatiblePages:
    """Страницы не содержат inline-кода и внешних ресурсов.

    ``script-src 'self'`` остаётся строгим. Локальный Tailwind Browser
    генерирует CSS в inline <style>, поэтому CSP разрешает inline-стили;
    внешних CDN страница не использует.
    """

    PAGES = sorted(FRONTEND.glob("*.html")) + sorted(WORKSPACE.glob("*.html"))

    def test_page_set_is_not_empty(self) -> None:
        assert len(self.PAGES) >= 7

    def test_no_inline_scripts(self) -> None:
        for page in self.PAGES:
            text = page.read_text(encoding="utf-8")
            # Голый <script> без src — это inline-код, CSP его заблокирует.
            assert "<script>" not in text, page.name

    def test_no_inline_styles(self) -> None:
        for page in self.PAGES:
            text = page.read_text(encoding="utf-8")
            assert "<style>" not in text, page.name

    def test_no_external_resources(self) -> None:
        external = re.compile(r"""(?:src|href)\s*=\s*["']https?://""")
        for page in self.PAGES:
            text = page.read_text(encoding="utf-8")
            match = external.search(text)
            assert match is None, f"{page.name}: {match.group(0) if match else ''}"

    def test_scripts_and_styles_are_local(self) -> None:
        local = re.compile(r"""(?:src|href)\s*=\s*["'](/assets/|data:)""")
        resource = re.compile(r"""<(?:script|link)\b[^>]*>""")
        for page in self.PAGES:
            text = page.read_text(encoding="utf-8")
            for tag in resource.findall(text):
                if "src=" in tag or "href=" in tag:
                    assert local.search(tag), f"{page.name}: {tag}"
