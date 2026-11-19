"""PDF -> Word/Excel: классификация, LLM-разбор, сборка файлов и сервис."""

from __future__ import annotations

import json
import logging
from io import BytesIO
from uuid import uuid4

import httpx
import pytest
from docx import Document
from openpyxl import load_workbook

from app.core.config import settings
from app.core.exceptions import Conflict, IntegrationError, NotFound
from app.core.security import Principal
from app.infrastructure.llm import LLMClient, LLMConfigData, LLMError
from app.infrastructure.repositories.configs import ConfigRepository
from app.services import pdf_conversion as pdf_module
from app.services.pdf_conversion import (
    PdfConversionService,
    blocks_from_text,
    build_docx,
    build_xlsx,
    detect_kind,
    extract_pdf,
    looks_like_broken_text_layer,
    parse_document_json,
    text_layer_metrics,
)
from tests.pdf_fixtures import make_blank_pdf, make_text_pdf

SAMPLE_BLOCKS = [
    {"type": "heading", "level": 1, "text": "Раздел 1"},
    {"type": "paragraph", "text": "Первый абзац документа."},
    {"type": "list", "items": ["Пункт 1", "Пункт 2"]},
    {
        "type": "table",
        "title": "Цены",
        "columns": ["Товар", "Цена"],
        "rows": [["Яблоки", "10"], ["Груши", "20"]],
    },
]


class TestClassification:
    def test_all_pages_with_text_is_text(self) -> None:
        assert detect_kind(["x" * 100, "y" * 60]) == "text"

    def test_no_text_is_scanned(self) -> None:
        assert detect_kind(["", "   "]) == "scanned"

    def test_mix_is_mixed(self) -> None:
        assert detect_kind(["x" * 100, ""]) == "mixed"

    def test_empty_document_is_scanned(self) -> None:
        assert detect_kind([]) == "scanned"

    def test_extract_reads_text_layer(self, tmp_path) -> None:
        source = tmp_path / "doc.pdf"
        source.write_bytes(make_text_pdf("Hello PDF world. This page has a text layer."))

        extracted = extract_pdf(source)

        assert extracted.kind == "text"
        assert extracted.text_pages == 1
        assert extracted.image_pages == 0
        assert not extracted.ocr_used
        assert "Hello PDF world" in extracted.page_texts[0]

    def test_scan_without_ocr_is_an_integration_error(
        self, tmp_path, monkeypatch
    ) -> None:
        source = tmp_path / "scan.pdf"
        source.write_bytes(make_blank_pdf(1))
        monkeypatch.setattr(pdf_module, "ocr_available", lambda: False)

        with pytest.raises(IntegrationError, match="OCR"):
            extract_pdf(source)

    def test_encrypted_pdf_is_rejected(self, tmp_path) -> None:
        source = tmp_path / "broken.pdf"
        source.write_bytes(b"%PDF-1.4\nnot really a pdf")

        with pytest.raises(Exception, match="повреждён|PDF"):
            extract_pdf(source)


BROKEN_LAYER = (
    "Приложение к письму ООО 11 Некст Трейд11 №485 для ООО 1 1 ПетроГазСтрой11 "
    "На11ме11ова1111е МТР в за11росе Фла11с11 DN 25 Class 2500 RTJ R 18 "
    "приварной встык WN к трубе 33,4х6,35 по ASME В 16.5-2020, ст.ЗОХМА. "
    "Рабочая сре;щ: нефть, газ. ОПЫТIIО-Промы111лен11ые 11СГIЫТ31/ИЯ. "
    "Шпилька М24х165 ASTM Л320-L 7М с двуш усиленными гайкам11 ASTM А 194 "
    "кнасс 2/-IM 36 (рез1,ба по 1SO/R-261). KoJI-вo п/11 IIДC, руб."
)

CLEAN_LAYER = (
    "Приложение к письму ООО «Некст Трейд» №485 от 18.11.2026 для ООО "
    "«ПетроГазСтрой». Цена за единицу без НДС, руб. Срок поставки 11 дней. "
    "Наименование МТР в запросе, единица измерения, количество. Фланец DN 25 "
    "Class 2500 RTJ R 18 приварной встык WN к трубе 33,4х6,35 по ASME B "
    "16.5-2020, сталь 30ХМА. Рабочая среда: нефть, газ, вода."
)

MOJIBAKE_LAYER = (
    "Ïðèëîæåíèå ê ïèñüìó ÎÎÎ Íåêñò Òðåéä ¹485 îò 18.11.2026 äëÿ ÎÎÎ "
    "ÏåòðîÃàçÑòðîé. Öåíà çà åäèíèöó áåç ÍÄÑ, ðóá. Ôëàíåö DN 25 Class 2500."
)


class TestBrokenTextLayer:
    """PDF с неверной ToUnicode-таблицей: текст есть, но это «кракозябры»."""

    def test_broken_layer_is_detected(self) -> None:
        assert looks_like_broken_text_layer(BROKEN_LAYER)

    def test_broken_layer_metrics(self) -> None:
        metrics = text_layer_metrics(BROKEN_LAYER)

        assert metrics["mixed_no_digit"] > 0.02
        assert metrics["cyr_any"] > 0.10
        assert metrics["tokens"] >= 20

    def test_clean_technical_text_is_not_flagged(self) -> None:
        assert not looks_like_broken_text_layer(CLEAN_LAYER)

    def test_mojibake_is_detected(self) -> None:
        assert looks_like_broken_text_layer(MOJIBAKE_LAYER)

    def test_short_page_is_not_flagged(self) -> None:
        assert not looks_like_broken_text_layer("На11ме11ова1111е")

    def test_broken_page_is_recognised_again(self, tmp_path, monkeypatch) -> None:
        source = tmp_path / "broken.pdf"
        source.write_bytes(make_text_pdf("Hello PDF world. This page has a text layer."))
        monkeypatch.setattr(pdf_module, "looks_like_broken_text_layer", lambda text: True)
        monkeypatch.setattr(pdf_module, "ocr_available", lambda: True)
        monkeypatch.setattr(
            pdf_module,
            "_ocr_page",
            lambda path, index: "Распознанный текст страницы после OCR. " * 3,
        )

        extracted = extract_pdf(source)

        assert extracted.ocr_used
        assert extracted.kind == "scanned"
        assert extracted.text_pages == 0
        assert extracted.image_pages == 1
        assert "Распознанный текст" in extracted.page_texts[0]
        assert any("повреждён" in warning for warning in extracted.warnings)

    def test_force_ocr_ignores_clean_layer(self, tmp_path, monkeypatch) -> None:
        source = tmp_path / "clean.pdf"
        source.write_bytes(make_text_pdf("Hello PDF world. This page has a text layer."))
        calls: list[int] = []

        def fake_ocr(path, index):
            calls.append(index)
            return "Текст, распознанный принудительно. " * 3

        monkeypatch.setattr(pdf_module, "ocr_available", lambda: True)
        monkeypatch.setattr(pdf_module, "_ocr_page", fake_ocr)

        extracted = extract_pdf(source, force_ocr=True)

        assert calls == [0]
        assert extracted.ocr_used
        assert extracted.kind == "scanned"
        assert "принудительное ocr" in " ".join(extracted.warnings).lower()

    def test_clean_layer_is_not_ocrd(self, tmp_path, monkeypatch) -> None:
        source = tmp_path / "clean.pdf"
        source.write_bytes(make_text_pdf("Hello PDF world. This page has a text layer."))

        def fail_ocr(path, index):
            raise AssertionError("OCR не должен вызываться для чистого слоя")

        monkeypatch.setattr(pdf_module, "_ocr_page", fail_ocr)

        extracted = extract_pdf(source)

        assert not extracted.ocr_used
        assert extracted.kind == "text"
        assert "Hello PDF world" in extracted.page_texts[0]


class TestDocumentJson:
    def test_plain_json(self) -> None:
        raw = json.dumps(
            {
                "title": "Договор",
                "blocks": [
                    {"type": "heading", "level": 2, "text": "Предмет"},
                    {"type": "paragraph", "text": "Поставка товаров."},
                ],
            }
        )

        parsed = parse_document_json(raw)

        assert parsed is not None
        assert parsed["title"] == "Договор"
        assert parsed["blocks"][0] == {"type": "heading", "level": 2, "text": "Предмет"}

    def test_markdown_fence_and_prose_around_json(self) -> None:
        raw = (
            "Вот результат:\n```json\n"
            '{"title": "", "blocks": [{"type": "paragraph", "text": "Текст"}]}\n'
            "```\nГотово."
        )

        parsed = parse_document_json(raw)

        assert parsed is not None
        assert parsed["blocks"] == [{"type": "paragraph", "text": "Текст"}]

    def test_invalid_json_returns_none(self) -> None:
        assert parse_document_json("никакого json здесь нет") is None
        assert parse_document_json('{"title": "x"}') is None
        assert parse_document_json('{"blocks": "not a list"}') is None

    def test_table_rows_are_padded_and_dicts_supported(self) -> None:
        raw = json.dumps(
            {
                "title": "Т",
                "blocks": [
                    {
                        "type": "table",
                        "columns": ["A", "B", "C"],
                        "rows": [["1"], {"A": "2", "B": "3", "C": "4"}],
                    }
                ],
            }
        )

        parsed = parse_document_json(raw)

        assert parsed is not None
        table = parsed["blocks"][0]
        assert table["rows"] == [["1", "", ""], ["2", "3", "4"]]

    def test_unknown_blocks_are_dropped(self) -> None:
        raw = json.dumps(
            {"blocks": [{"type": "image"}, {"type": "paragraph", "text": "ok"}]}
        )

        parsed = parse_document_json(raw)

        assert parsed is not None
        assert len(parsed["blocks"]) == 1


class TestFallbackBlocks:
    def test_paragraphs_and_bullets(self) -> None:
        blocks = blocks_from_text(
            "Первый абзац\nс продолжением.\n\n- один\n- два\n\nВторой абзац."
        )

        assert blocks[0] == {
            "type": "paragraph",
            "text": "Первый абзац с продолжением.",
        }
        assert blocks[1] == {"type": "list", "items": ["один", "два"]}
        assert blocks[2] == {"type": "paragraph", "text": "Второй абзац."}

    def test_blank_text_gives_no_blocks(self) -> None:
        assert blocks_from_text("   \n\n \t ") == []


class TestBuilders:
    def test_docx_contains_headings_lists_and_tables(self) -> None:
        document = Document(BytesIO(build_docx("Договор", SAMPLE_BLOCKS)))

        texts = [paragraph.text for paragraph in document.paragraphs]
        assert "Договор" in texts
        assert "Раздел 1" in texts
        assert "Пункт 1" in texts
        assert len(document.tables) == 1
        table = document.tables[0]
        assert [cell.text for cell in table.rows[0].cells] == ["Товар", "Цена"]
        assert table.rows[2].cells[0].text == "Груши"

    def test_xlsx_has_a_sheet_per_table(self) -> None:
        workbook = load_workbook(BytesIO(build_xlsx("Договор", SAMPLE_BLOCKS)))

        assert workbook.sheetnames == ["Цены"]
        sheet = workbook["Цены"]
        assert sheet["A1"].value == "Товар"
        assert sheet["B3"].value == "20"
        assert sheet.freeze_panes == "A2"

    def test_xlsx_without_tables_lists_text(self) -> None:
        blocks = [
            {"type": "heading", "level": 1, "text": "Заголовок"},
            {"type": "paragraph", "text": "Абзац"},
            {"type": "list", "items": ["Пункт"]},
        ]
        workbook = load_workbook(BytesIO(build_xlsx("Без таблиц", blocks)))

        assert workbook.sheetnames == ["Текст"]
        sheet = workbook["Текст"]
        assert [sheet.cell(row=row, column=1).value for row in range(1, 4)] == [
            "Заголовок",
            "Абзац",
            "Пункт",
        ]

    def test_sheet_names_are_sanitized_and_unique(self) -> None:
        blocks = [
            {"type": "table", "title": "Отчёт/2026", "columns": ["A"], "rows": []},
            {"type": "table", "title": "Отчёт/2026", "columns": ["B"], "rows": []},
        ]
        workbook = load_workbook(BytesIO(build_xlsx("x", blocks)))

        assert workbook.sheetnames == ["Отчёт 2026", "Отчёт 2026 2"]


class TestLLMClient:
    async def test_posts_openai_payload(self) -> None:
        captured: dict[str, object] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured["url"] = str(request.url)
            captured["auth"] = request.headers.get("authorization")
            captured["body"] = json.loads(request.content)
            return httpx.Response(
                200, json={"choices": [{"message": {"content": "привет"}}]}
            )

        client = LLMClient(
            LLMConfigData(
                base_url="https://api.local/v1",
                model="test-model",
                api_key="secret",
                timeout=5,
            ),
            transport=httpx.MockTransport(handler),
        )

        reply = await client.chat("system", "user", temperature=0.5)

        assert reply == "привет"
        assert captured["url"] == "https://api.local/v1/chat/completions"
        assert captured["auth"] == "Bearer secret"
        body = captured["body"]
        assert body["model"] == "test-model"
        assert body["temperature"] == 0.5
        assert body["messages"][0] == {"role": "system", "content": "system"}

    async def test_full_endpoint_is_not_duplicated(self) -> None:
        seen: dict[str, str] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["url"] = str(request.url)
            return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

        client = LLMClient(
            LLMConfigData(
                base_url="https://api.local/v1/chat/completions",
                model="m",
            ),
            transport=httpx.MockTransport(handler),
        )
        await client.chat("s", "u")

        assert seen["url"] == "https://api.local/v1/chat/completions"

    async def test_error_status_becomes_llm_error(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(500, text="boom")

        client = LLMClient(
            LLMConfigData(base_url="https://api.local/v1", model="m"),
            transport=httpx.MockTransport(handler),
        )

        with pytest.raises(LLMError, match="500"):
            await client.chat("s", "u")

    async def test_missing_choices_is_an_error(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"choices": []})

        client = LLMClient(
            LLMConfigData(base_url="https://api.local/v1", model="m"),
            transport=httpx.MockTransport(handler),
        )

        with pytest.raises(LLMError, match="choices"):
            await client.chat("s", "u")


class TestLLMLogging:
    """Журнал должен объяснять отказ модели, не раскрывая ключ и тексты."""

    async def test_http_error_logs_status_body_and_request_id(self, caplog) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                401,
                json={"error": {"message": "invalid api key"}},
                headers={"x-request-id": "req-42"},
            )

        client = LLMClient(
            LLMConfigData(
                base_url="https://api.local/v1",
                model="test-model",
                api_key="super-secret-key",
            ),
            transport=httpx.MockTransport(handler),
        )

        with caplog.at_level(logging.INFO, logger="app.infrastructure.llm.client"):
            with pytest.raises(LLMError, match="401"):
                await client.chat("s", "u")

        assert "llm request: endpoint=https://api.local/v1/chat/completions" in caplog.text
        assert "model=test-model" in caplog.text
        assert "key=set" in caplog.text
        assert "llm http error" in caplog.text
        assert "status=401" in caplog.text
        assert "invalid api key" in caplog.text
        assert "req-42" in caplog.text
        assert "super-secret-key" not in caplog.text

    async def test_timeout_is_logged(self, caplog) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectTimeout("connect timed out")

        client = LLMClient(
            LLMConfigData(base_url="https://api.local/v1", model="slow-model", timeout=3),
            transport=httpx.MockTransport(handler),
        )

        with caplog.at_level(logging.WARNING, logger="app.infrastructure.llm.client"):
            with pytest.raises(LLMError, match="3 с"):
                await client.chat("s", "u")

        assert "llm timeout" in caplog.text
        assert "model=slow-model" in caplog.text
        assert "timeout=3s" in caplog.text
        assert "ConnectTimeout" in caplog.text

    async def test_connection_error_is_logged(self, caplog) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("connection refused")

        client = LLMClient(
            LLMConfigData(base_url="https://api.local/v1", model="m"),
            transport=httpx.MockTransport(handler),
        )

        with caplog.at_level(logging.WARNING, logger="app.infrastructure.llm.client"):
            with pytest.raises(LLMError, match="ConnectError"):
                await client.chat("s", "u")

        assert "llm connection error" in caplog.text
        assert "connection refused" in caplog.text

    async def test_non_json_response_is_logged(self, caplog) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                text="<html>proxy authentication required</html>",
                headers={"content-type": "text/html"},
            )

        client = LLMClient(
            LLMConfigData(base_url="https://api.local/v1", model="m"),
            transport=httpx.MockTransport(handler),
        )

        with caplog.at_level(logging.WARNING, logger="app.infrastructure.llm.client"):
            with pytest.raises(LLMError, match="не JSON"):
                await client.chat("s", "u")

        assert "llm non-json response" in caplog.text
        assert "content_type='text/html'" in caplog.text
        assert "proxy authentication required" in caplog.text

    async def test_missing_choices_and_empty_content_are_logged(self, caplog) -> None:
        responses = iter(
            [
                httpx.Response(200, json={"error": "no choices"}),
                httpx.Response(
                    200,
                    json={
                        "choices": [
                            {
                                "message": {"role": "assistant", "content": ""},
                                "finish_reason": "content_filter",
                            }
                        ]
                    },
                ),
            ]
        )

        def handler(request: httpx.Request) -> httpx.Response:
            return next(responses)

        client = LLMClient(
            LLMConfigData(base_url="https://api.local/v1", model="m"),
            transport=httpx.MockTransport(handler),
        )

        with caplog.at_level(logging.WARNING, logger="app.infrastructure.llm.client"):
            with pytest.raises(LLMError, match="choices"):
                await client.chat("s", "u")
            with pytest.raises(LLMError, match="пустой ответ"):
                await client.chat("s", "u")

        assert "llm response without choices" in caplog.text
        assert "llm empty content" in caplog.text
        assert "finish_reason=content_filter" in caplog.text

    async def test_success_logs_latency_and_sizes(self, caplog) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200, json={"choices": [{"message": {"content": "ответ модели"}}]}
            )

        client = LLMClient(
            LLMConfigData(base_url="https://api.local/v1", model="m"),
            transport=httpx.MockTransport(handler),
        )

        with caplog.at_level(logging.INFO, logger="app.infrastructure.llm.client"):
            await client.chat("system", "user")

        assert "llm request" in caplog.text
        assert "system_chars=6" in caplog.text
        assert "user_chars=4" in caplog.text
        assert "llm response" in caplog.text
        assert "latency_ms=" in caplog.text
        assert "chars=12" in caplog.text

    async def test_unusable_config_is_logged(self, caplog) -> None:
        client = LLMClient(LLMConfigData(base_url="", model="m"))

        with caplog.at_level(logging.WARNING, logger="app.infrastructure.llm.client"):
            with pytest.raises(LLMError, match="адрес API"):
                await client.chat("s", "u")

        assert "llm request rejected" in caplog.text
        assert "адрес API" in caplog.text

    def test_safe_endpoint_strips_query_and_credentials(self) -> None:
        from app.infrastructure.llm import safe_endpoint

        assert (
            safe_endpoint("https://user:pass@llm.local:8443/v1/chat/completions?api_key=x")
            == "https://llm.local:8443/v1/chat/completions"
        )
        assert safe_endpoint("not a url") == "<invalid url>"


def _staff() -> Principal:
    return Principal(id=uuid4(), kind="user", role="engineer", name="Инженер")


class TestService:
    async def test_converts_text_pdf_without_llm(
        self, session, tmp_path, monkeypatch, caplog
    ) -> None:
        monkeypatch.setattr(settings, "pdf_conversion_dir", tmp_path / "jobs")
        source = tmp_path / "doc.pdf"
        source.write_bytes(make_text_pdf("Hello PDF world. This page has a text layer."))
        service = PdfConversionService(session, ConfigRepository(session))
        owner = _staff()

        with caplog.at_level(logging.INFO, logger="app.services.pdf_conversion"):
            result = await service.convert(
                source=source,
                filename="Акт проверки.pdf",
                principal=owner,
            )

        assert result.kind == "text"
        assert result.pages == 1
        assert not result.llm_used
        assert "pdf convert start" in caplog.text
        assert "kind=text" in caplog.text
        assert "pdf llm not configured" in caplog.text
        assert "pdf llm skipped" in caplog.text
        assert "pdf fallback used" in caplog.text
        assert "pdf converted" in caplog.text
        docx_path = service.job_file(result.job_id, "docx", owner)
        xlsx_path = service.job_file(result.job_id, "xlsx", owner)
        assert docx_path.is_file() and docx_path.stat().st_size > 0
        assert xlsx_path.is_file() and xlsx_path.stat().st_size > 0
        assert service.download_name(result.job_id, "docx") == "Акт проверки.docx"

    async def test_converts_with_llm_structure(
        self, session, tmp_path, monkeypatch
    ) -> None:
        monkeypatch.setattr(settings, "pdf_conversion_dir", tmp_path / "jobs")
        configs = ConfigRepository(session)
        config = await configs.get_pdf_converter()
        config.llm_base_url = "https://llm.local/v1"
        config.llm_model = "test-model"
        await session.flush()

        payload = {
            "title": "Договор поставки",
            "blocks": [
                {"type": "heading", "level": 1, "text": "Предмет договора"},
                {"type": "table", "title": "Цены", "columns": ["Товар", "Цена"],
                 "rows": [["Яблоки", "10"]]},
            ],
        }

        class FakeLLM:
            def __init__(self, llm_config) -> None:
                self.config = llm_config

            async def chat(self, system_prompt, user_prompt, *, temperature=0.2):
                assert "Текст документа" in user_prompt
                return json.dumps(payload, ensure_ascii=False)

        monkeypatch.setattr(pdf_module, "LLMClient", FakeLLM)
        source = tmp_path / "doc.pdf"
        source.write_bytes(make_text_pdf("Hello PDF world. This page has a text layer."))
        service = PdfConversionService(session, configs)

        owner = _staff()
        result = await service.convert(
            source=source, filename="dogovor.pdf", principal=owner
        )

        assert result.llm_used
        assert result.warnings == []
        docx_path = service.job_file(result.job_id, "docx", owner)
        document = Document(str(docx_path))
        assert "Договор поставки" in [p.text for p in document.paragraphs]
        assert "Предмет договора" in [p.text for p in document.paragraphs]
        xlsx_path = service.job_file(result.job_id, "xlsx", owner)
        workbook = load_workbook(str(xlsx_path))
        assert workbook.sheetnames == ["Цены"]

    async def test_disabled_converter_is_409(
        self, session, tmp_path, monkeypatch
    ) -> None:
        monkeypatch.setattr(settings, "pdf_conversion_dir", tmp_path / "jobs")
        configs = ConfigRepository(session)
        config = await configs.get_pdf_converter()
        config.enabled = False
        await session.flush()
        source = tmp_path / "doc.pdf"
        source.write_bytes(make_text_pdf())

        with pytest.raises(Conflict, match="отключён"):
            await PdfConversionService(session, configs).convert(
                source=source, filename="x.pdf", principal=_staff()
            )

    async def test_foreign_job_is_not_visible(self, session, tmp_path, monkeypatch) -> None:
        monkeypatch.setattr(settings, "pdf_conversion_dir", tmp_path / "jobs")
        source = tmp_path / "doc.pdf"
        source.write_bytes(make_text_pdf())
        service = PdfConversionService(session, ConfigRepository(session))
        owner = _staff()
        result = await service.convert(source=source, filename="x.pdf", principal=owner)

        with pytest.raises(NotFound):
            service.job_file(result.job_id, "docx", _staff())

    async def _configured_service(self, session, tmp_path, monkeypatch):
        monkeypatch.setattr(settings, "pdf_conversion_dir", tmp_path / "jobs")
        configs = ConfigRepository(session)
        config = await configs.get_pdf_converter()
        config.llm_base_url = "https://llm.local/v1"
        config.llm_model = "test-model"
        await session.flush()
        source = tmp_path / "doc.pdf"
        source.write_bytes(make_text_pdf("Hello PDF world. This page has a text layer."))
        return PdfConversionService(session, configs), source

    async def test_llm_failure_is_logged_and_falls_back(
        self, session, tmp_path, monkeypatch, caplog
    ) -> None:
        service, source = await self._configured_service(session, tmp_path, monkeypatch)

        class FailingLLM:
            def __init__(self, llm_config) -> None:
                self.config = llm_config

            async def chat(self, system_prompt, user_prompt, *, temperature=0.2):
                raise LLMError("API модели вернуло 401: invalid api key")

        monkeypatch.setattr(pdf_module, "LLMClient", FailingLLM)

        with caplog.at_level(logging.INFO, logger="app.services.pdf_conversion"):
            result = await service.convert(
                source=source, filename="scan.pdf", principal=_staff()
            )

        assert result.llm_used is False
        assert any("LLM недоступна" in warning for warning in result.warnings)
        assert "pdf llm request" in caplog.text
        assert "model=test-model" in caplog.text
        assert "endpoint=https://llm.local/v1/chat/completions" in caplog.text
        assert "pdf llm failed" in caplog.text
        assert "401" in caplog.text
        assert "pdf fallback used" in caplog.text

    async def test_llm_answer_outside_schema_is_logged_with_preview(
        self, session, tmp_path, monkeypatch, caplog
    ) -> None:
        service, source = await self._configured_service(session, tmp_path, monkeypatch)

        class ChattyLLM:
            def __init__(self, llm_config) -> None:
                self.config = llm_config

            async def chat(self, system_prompt, user_prompt, *, temperature=0.2):
                return "Извините, я не могу вернуть JSON по этому документу."

        monkeypatch.setattr(pdf_module, "LLMClient", ChattyLLM)

        with caplog.at_level(logging.INFO, logger="app.services.pdf_conversion"):
            result = await service.convert(
                source=source, filename="scan.pdf", principal=_staff()
            )

        assert result.llm_used is False
        assert any("не по схеме" in warning for warning in result.warnings)
        assert "pdf llm response rejected" in caplog.text
        assert "reason=not-document-json" in caplog.text
        assert "Извините" in caplog.text
        assert "pdf fallback used" in caplog.text
