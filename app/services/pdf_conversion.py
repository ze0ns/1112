"""PDF -> Word/Excel: определение типа, извлечение текста/OCR и LLM-структура.

Конвейер:

1. ``pypdf`` читает страницы и их текстовый слой;
2. страница считается «текстовой», если в ней не меньше ``TEXT_PAGE_MIN_CHARS``
   символов; иначе это картинка и её распознаёт tesseract (``rus+eng``);
3. весь текст уходит в OpenAI-совместимую модель, которая возвращает JSON
   с блоками (заголовки, абзацы, списки, таблицы); при недоступной модели
   используется обычное разбиение на абзацы;
4. из блоков собираются DOCX (полный документ) и XLSX (по листу на таблицу;
   если таблиц нет — лист с построчным текстом).

Готовые файлы лежат в ``settings.pdf_conversion_dir/<job_id>/`` и удаляются
через ``JOB_TTL``; скачать их может автор конвертации или администратор.
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

from docx import Document
from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter
from pypdf import PdfReader

from app.core.config import settings
from app.core.crypto import SecretError, decrypt_secret, encrypt_secret
from app.core.exceptions import (
    Conflict,
    FileTooLarge,
    IntegrationError,
    InvalidFileType,
    NotFound,
)
from app.core.logging import get_logger
from app.core.security import Principal
from app.infrastructure.db.models import (
    DEFAULT_SYSTEM_PROMPT,
    DocumentConversionConfiguration,
)
from app.infrastructure.llm import LLMClient, LLMConfigData, LLMError, safe_endpoint
from app.infrastructure.repositories.configs import ConfigRepository
from app.schemas.document_conversion import (
    PdfConversionResult,
    PdfConverterConfigRead,
    PdfConverterConfigUpdate,
    PdfConverterTestResult,
)

logger = get_logger(__name__)

#: Минимум символов текстового слоя, чтобы считать страницу «текстовой».
TEXT_PAGE_MIN_CHARS = 40
#: Сколько символов документа отправлять модели (остальное — в предупреждение).
MAX_LLM_CHARS = 60_000
#: Срок хранения готовых файлов.
JOB_TTL = timedelta(hours=2)
#: Предел одного запроса к модели на «проверке соединения».
TEST_REPLY_LIMIT = 500

PdfKind = Literal["text", "scanned", "mixed"]

_BULLET_RE = re.compile(r"^\s*(?:[-–—•*]|\d+[.)])\s+")
_FENCE_RE = re.compile(r"^```[a-zA-Z]*\s*")
_SHEET_BAD_CHARS = re.compile(r"[\\/*?:\[\]]")

_CYR_RE = re.compile(r"[а-яё]", re.IGNORECASE)
_LAT_RE = re.compile(r"[a-z]", re.IGNORECASE)
_LATIN1_RE = re.compile(r"[\u00c0-\u00ff]")
_DIGIT_RE = re.compile(r"\d")
_MULTI_DIGIT_RE = re.compile(r"\d{2,}")
_LETTER_RE = re.compile(r"[^\W\d_]", re.UNICODE)
_TOKEN_STRIP = ".,;:!?()[]{}\"'«»—–-/\\|"

_TEST_PROMPT = "Ответь одним коротким предложением: соединение с моделью работает."


@dataclass(slots=True)
class ExtractedPdf:
    kind: PdfKind
    page_texts: list[str]
    text_pages: int
    image_pages: int
    ocr_used: bool
    warnings: list[str] = field(default_factory=list)


# -- определение типа и извлечение ------------------------------------------


def _text_tokens(text: str) -> list[str]:
    """Слова текста без пунктуации; числа и пустые строки не считаются."""
    tokens = (token.strip(_TOKEN_STRIP) for token in re.split(r"\s+", text))
    return [token for token in tokens if token and _LETTER_RE.search(token)]


def text_layer_metrics(text: str) -> dict[str, float]:
    """Метрики «нормальности» текстового слоя для диагностики и эвристики."""
    tokens = _text_tokens(text)
    total = len(tokens) or 1
    cyr_lat = 0
    mixed_no_digit = 0
    cyr_any = 0
    cyr_multi_digit = 0
    single = 0
    for token in tokens:
        has_cyr = bool(_CYR_RE.search(token))
        has_lat = bool(_LAT_RE.search(token))
        has_digit = bool(_DIGIT_RE.search(token))
        if has_cyr and has_lat:
            cyr_lat += 1
            if not has_digit:
                mixed_no_digit += 1
        if has_cyr and (has_lat or has_digit):
            cyr_any += 1
        if has_cyr and _MULTI_DIGIT_RE.search(token):
            cyr_multi_digit += 1
        if len(token) == 1:
            single += 1

    letters = [ch for ch in text if ch.isalpha()]
    latin1 = sum(1 for ch in letters if _LATIN1_RE.match(ch))
    return {
        "tokens": float(len(tokens)),
        "cyr_lat": cyr_lat / total,
        "mixed_no_digit": mixed_no_digit / total,
        "cyr_any": cyr_any / total,
        "cyr_multi_digit": cyr_multi_digit / total,
        "single": single / total,
        "latin1": latin1 / max(len(letters), 1),
        "replacement": text.count("\ufffd") / max(len(text), 1),
    }


def looks_like_broken_text_layer(text: str) -> bool:
    """Текстовый слой есть, но символы подставлены неверно.

    Типичная причина — шрифт без корректной ToUnicode-таблицы: pypdf отдаёт
    «11знповле11ш1» вместо «Изготовление». Такой текст нельзя ни показать,
    ни отдать модели, поэтому страницу нужно распознать OCR заново.
    """
    stripped = text.strip()
    if len(stripped) < TEXT_PAGE_MIN_CHARS:
        return False
    tokens = _text_tokens(stripped)
    if len(tokens) < 8:
        return False

    metrics = text_layer_metrics(stripped)
    if text.count("\ufffd") >= 5 and metrics["replacement"] > 0.002:
        return True
    # Mojibake: кириллица, прочитанная как Latin-1 («Ïðèëîæåíèå»).
    if metrics["latin1"] > 0.50 and not _CYR_RE.search(stripped):
        return True
    # Латинские буквы внутри русских слов — почти всегда подмена глифов.
    if metrics["mixed_no_digit"] >= 0.05:
        return True
    if metrics["mixed_no_digit"] >= 0.02 and metrics["cyr_any"] >= 0.15:
        return True
    if metrics["cyr_multi_digit"] >= 0.20 and metrics["mixed_no_digit"] >= 0.02:
        return True
    if metrics["single"] >= 0.30:
        return True
    return False


def detect_kind(page_texts: list[str]) -> PdfKind:
    """Текстовая, сканированная или смешанная: по числу страниц с текстом."""
    if not page_texts:
        return "scanned"
    textual = sum(1 for text in page_texts if len(text.strip()) >= TEXT_PAGE_MIN_CHARS)
    if textual == len(page_texts):
        return "text"
    if textual == 0:
        return "scanned"
    return "mixed"


def ocr_available() -> bool:
    """Нужен и Python-пакет, и бинарник tesseract в PATH."""
    return shutil.which("tesseract") is not None


def _ocr_page(path: Path, index: int) -> str:
    import pytesseract
    from pdf2image import convert_from_path

    try:
        images = convert_from_path(
            str(path),
            dpi=settings.pdf_ocr_dpi,
            first_page=index + 1,
            last_page=index + 1,
            fmt="png",
        )
    except Exception as exc:  # noqa: BLE001 - poppler сообщает разное
        logger.warning(
            "pdf ocr render failed: page=%d dpi=%d error=%s: %s",
            index + 1,
            settings.pdf_ocr_dpi,
            type(exc).__name__,
            exc,
        )
        raise IntegrationError(
            f"Не удалось отрисовать страницу {index + 1} для OCR: {exc}"
        ) from exc
    if not images:
        logger.warning("pdf ocr render returned no image: page=%d", index + 1)
        return ""
    recognized = pytesseract.image_to_string(images[0], lang=settings.pdf_ocr_lang)
    logger.debug(
        "pdf ocr page done: page=%d lang=%s chars=%d",
        index + 1,
        settings.pdf_ocr_lang,
        len(recognized.strip()),
    )
    return recognized


def extract_pdf(path: Path, *, force_ocr: bool = False) -> ExtractedPdf:
    """Прочитать PDF, распознать сканы и вернуть текст по страницам.

    ``force_ocr`` игнорирует текстовый слой и распознаёт все страницы заново —
    на случай «кракозябр», которые эвристика не поймала.
    """
    try:
        reader = PdfReader(str(path))
    except Exception as exc:  # noqa: BLE001 - pypdf кидает разные исключения
        raise InvalidFileType("Не удалось прочитать PDF: файл повреждён") from exc

    if reader.is_encrypted:
        try:
            reader.decrypt("")
        except Exception as exc:  # noqa: BLE001
            raise IntegrationError(
                "PDF защищён паролем: снимите пароль перед конвертацией"
            ) from exc
        if reader.is_encrypted:
            raise IntegrationError("PDF защищён паролем: снимите пароль перед конвертацией")

    pages = len(reader.pages)
    if pages == 0:
        raise InvalidFileType("PDF не содержит страниц")
    if pages > settings.pdf_max_pages:
        raise FileTooLarge(
            f"В PDF {pages} страниц — больше допустимых {settings.pdf_max_pages}"
        )

    page_texts: list[str] = []
    for page in reader.pages:
        try:
            page_texts.append(page.extract_text() or "")
        except Exception:  # noqa: BLE001 - одна битая страница не рушит документ
            page_texts.append("")

    broken_pages = [
        index
        for index, text in enumerate(page_texts)
        if looks_like_broken_text_layer(text)
    ]
    for index in broken_pages:
        logger.warning(
            "pdf broken text layer: page=%d metrics=%s",
            index + 1,
            text_layer_metrics(page_texts[index]),
        )

    # «Текстовые» — только страницы с пригодным слоем: битый слой считаем
    # изображением, даже если символов формально хватает.
    text_pages = sum(
        1
        for index, text in enumerate(page_texts)
        if len(text.strip()) >= TEXT_PAGE_MIN_CHARS and index not in broken_pages
    )
    image_pages = pages - text_pages
    warnings: list[str] = []
    ocr_used = False
    ocr_pages: set[int] = set()

    if force_ocr:
        needs_ocr = list(range(pages))
    else:
        needs_ocr = [
            index
            for index, text in enumerate(page_texts)
            if len(text.strip()) < TEXT_PAGE_MIN_CHARS or index in broken_pages
        ]

    if needs_ocr:
        if not ocr_available():
            logger.warning(
                "pdf ocr unavailable: pages=%d needs_ocr=%d text_pages=%d force=%s "
                "(tesseract not found in PATH)",
                pages,
                len(needs_ocr),
                text_pages,
                force_ocr,
            )
            if force_ocr:
                raise IntegrationError(
                    "Принудительное OCR недоступно: установите tesseract-ocr "
                    "и tesseract-ocr-rus."
                )
            if text_pages == 0:
                raise IntegrationError(
                    "PDF состоит из изображений, а OCR не установлен. "
                    "Установите tesseract-ocr и tesseract-ocr-rus."
                )
            warnings.append(
                "На части страниц нет текстового слоя, OCR недоступен — "
                "эти страницы пропущены"
            )
        else:
            if force_ocr:
                warnings.append(
                    "Включено принудительное OCR: текстовый слой заменён распознанным"
                )
            for index in needs_ocr:
                recognized = _ocr_page(path, index)
                if recognized.strip():
                    page_texts[index] = recognized
                    ocr_used = True
                    ocr_pages.add(index)
                elif index in broken_pages:
                    warnings.append(
                        f"Страница {index + 1}: текстовый слой повреждён, "
                        "OCR не дал текста — оставлен исходный"
                    )
                elif force_ocr:
                    warnings.append(
                        f"Страница {index + 1}: OCR не дал текста — оставлен исходный"
                    )

    if broken_pages:
        replaced = len(ocr_pages & set(broken_pages))
        if replaced:
            warnings.append(
                "Текстовый слой PDF повреждён (неверная кодировка шрифта) — "
                f"страниц распознано заново: {replaced}"
            )
        else:
            warnings.append(
                "Текстовый слой PDF повреждён (неверная кодировка шрифта), "
                "OCR не выполнено — текст может быть нечитаемым"
            )

    if ocr_pages:
        kind: PdfKind = "scanned" if len(ocr_pages) == pages else "mixed"
    else:
        kind = detect_kind(page_texts)

    logger.info(
        "pdf extracted: pages=%d kind=%s text_pages=%d image_pages=%d ocr=%s "
        "ocr_pages=%d broken_pages=%d force_ocr=%s warnings=%d",
        pages,
        kind,
        text_pages,
        image_pages,
        ocr_used,
        len(ocr_pages),
        len(broken_pages),
        force_ocr,
        len(warnings),
    )

    return ExtractedPdf(
        kind=kind,
        page_texts=page_texts,
        text_pages=text_pages,
        image_pages=image_pages,
        ocr_used=ocr_used,
        warnings=warnings,
    )


# -- структура документа ----------------------------------------------------


def blocks_from_text(text: str) -> list[dict[str, Any]]:
    """Запасной путь без LLM: абзацы и простые перечисления."""
    blocks: list[dict[str, Any]] = []
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    for chunk in re.split(r"\n\s*\n", normalized):
        lines = [line.strip() for line in chunk.split("\n") if line.strip()]
        if not lines:
            continue
        if len(lines) > 1 and all(_BULLET_RE.match(line) for line in lines):
            items = [_BULLET_RE.sub("", line).strip() for line in lines]
            items = [item for item in items if item]
            if items:
                blocks.append({"type": "list", "items": items})
            continue
        paragraph = re.sub(r"\s+", " ", " ".join(lines)).strip()
        if paragraph:
            blocks.append({"type": "paragraph", "text": paragraph})
    return blocks


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (int, float)):
        return str(value)
    return ""


def _normalize_blocks(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    blocks: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        kind = _as_text(item.get("type")).lower()
        if kind == "heading":
            text = _as_text(item.get("text"))
            if not text:
                continue
            try:
                level = int(item.get("level", 1))
            except (TypeError, ValueError):
                level = 1
            blocks.append(
                {"type": "heading", "level": min(3, max(1, level)), "text": text}
            )
        elif kind == "paragraph":
            text = _as_text(item.get("text"))
            if text:
                blocks.append({"type": "paragraph", "text": text})
        elif kind == "list":
            items = [_as_text(value) for value in item.get("items") or []]
            items = [value for value in items if value]
            if items:
                blocks.append({"type": "list", "items": items})
        elif kind == "table":
            columns = [_as_text(value) for value in item.get("columns") or []]
            rows_raw = item.get("rows") or []
            rows: list[list[str]] = []
            for row in rows_raw if isinstance(rows_raw, list) else []:
                if isinstance(row, list):
                    rows.append([_as_text(cell) for cell in row])
                elif isinstance(row, dict):
                    rows.append([_as_text(row.get(column)) for column in columns])
            width = max([len(columns)] + [len(row) for row in rows]) if (columns or rows) else 0
            if width == 0:
                continue
            columns = columns + [""] * (width - len(columns))
            rows = [row + [""] * (width - len(row)) for row in rows]
            blocks.append(
                {
                    "type": "table",
                    "title": _as_text(item.get("title")),
                    "columns": columns,
                    "rows": rows,
                }
            )
    return blocks


def parse_document_json(raw: str) -> dict[str, Any] | None:
    """Достать JSON модели из ответа: допускаются ```-блоки и текст вокруг."""
    text = raw.strip()
    if text.startswith("```"):
        text = _FENCE_RE.sub("", text)
        text = text.rstrip("`").rstrip()
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    blocks = _normalize_blocks(data.get("blocks"))
    if not blocks:
        return None
    title = _as_text(data.get("title"))
    return {"title": title, "blocks": blocks}


# -- сборка файлов ----------------------------------------------------------


def build_docx(title: str, blocks: list[dict[str, Any]]) -> bytes:
    document = Document()
    document.add_heading(title or "Документ", level=0)

    for block in blocks:
        if block["type"] == "heading":
            document.add_heading(block["text"], level=block["level"])
        elif block["type"] == "paragraph":
            document.add_paragraph(block["text"])
        elif block["type"] == "list":
            for item in block["items"]:
                document.add_paragraph(item, style="List Bullet")
        elif block["type"] == "table":
            if block["title"]:
                run = document.add_paragraph().add_run(block["title"])
                run.bold = True
            table = document.add_table(rows=1, cols=max(1, len(block["columns"])))
            table.style = "Table Grid"
            for index, name in enumerate(block["columns"]):
                cell = table.rows[0].cells[index]
                cell.text = name
                for paragraph in cell.paragraphs:
                    for run in paragraph.runs:
                        run.bold = True
            for row in block["rows"]:
                cells = table.add_row().cells
                for index, value in enumerate(row[: len(cells)]):
                    cells[index].text = value

    buffer = BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _sheet_name(base: str, used: set[str]) -> str:
    cleaned = _SHEET_BAD_CHARS.sub(" ", base).strip() or "Таблица"
    cleaned = cleaned[:31]
    name = cleaned
    suffix = 2
    while name in used:
        tail = f" {suffix}"
        name = cleaned[: 31 - len(tail)] + tail
        suffix += 1
    used.add(name)
    return name


def _write_table(sheet: Any, block: dict[str, Any]) -> None:
    columns = block["columns"]
    for index, name in enumerate(columns, start=1):
        cell = sheet.cell(row=1, column=index, value=name)
        cell.font = Font(bold=True)
    for row_index, row in enumerate(block["rows"], start=2):
        for column_index, value in enumerate(row, start=1):
            sheet.cell(row=row_index, column=column_index, value=value)
    sheet.freeze_panes = "A2"
    for index in range(1, len(columns) + 1):
        lengths = [len(str(columns[index - 1]))]
        lengths.extend(
            len(str(row[index - 1])) for row in block["rows"] if len(row) >= index
        )
        sheet.column_dimensions[get_column_letter(index)].width = max(
            10, min(60, max(lengths) + 2)
        )


def build_xlsx(title: str, blocks: list[dict[str, Any]]) -> bytes:
    workbook = Workbook()
    default = workbook.active
    tables = [block for block in blocks if block["type"] == "table"]
    used_names: set[str] = set()

    if tables:
        workbook.remove(default)
        for block in tables:
            sheet = workbook.create_sheet(
                _sheet_name(block["title"] or title or "Таблица", used_names)
            )
            _write_table(sheet, block)
    else:
        sheet = default
        sheet.title = "Текст"
        row = 1
        for block in blocks:
            if block["type"] == "heading":
                cell = sheet.cell(row=row, column=1, value=block["text"])
                cell.font = Font(bold=True)
                row += 1
            elif block["type"] == "paragraph":
                sheet.cell(row=row, column=1, value=block["text"])
                row += 1
            elif block["type"] == "list":
                for item in block["items"]:
                    sheet.cell(row=row, column=1, value=item)
                    row += 1
        sheet.column_dimensions["A"].width = 100

    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


# -- сервис -----------------------------------------------------------------


def _llm_prompt(text: str) -> str:
    return (
        "Преобразуй документ в JSON по схеме из системного сообщения. "
        "Текст документа:\n\n" + text
    )


class PdfConversionService:
    """Настройки инструмента и сам конвейер конвертации."""

    def __init__(self, session: Any, configs: ConfigRepository) -> None:
        self._session = session
        self._configs = configs

    # -- настройки ------------------------------------------------------
    async def get_config(self) -> PdfConverterConfigRead:
        config = await self._configs.get_pdf_converter()
        return PdfConverterConfigRead.model_validate(config)

    async def update_config(
        self, payload: PdfConverterConfigUpdate
    ) -> PdfConverterConfigRead:
        changes = payload.model_dump(exclude_unset=True)
        values: dict[str, Any] = {}

        for field_name in ("llm_base_url", "llm_model"):
            if field_name in changes:
                values[field_name] = (changes[field_name] or "").strip()
        if "llm_system_prompt" in changes:
            values["llm_system_prompt"] = (
                changes["llm_system_prompt"] or ""
            ).strip() or DEFAULT_SYSTEM_PROMPT
        if "enabled" in changes:
            values["enabled"] = changes["enabled"]
        if "llm_temperature" in changes:
            values["llm_temperature"] = changes["llm_temperature"]
        if "llm_timeout" in changes:
            values["llm_timeout"] = changes["llm_timeout"]

        secret = (changes.get("llm_api_key") or "").strip()
        if secret:
            values["llm_api_key_encrypted"] = encrypt_secret(secret)

        config = await self._configs.upsert_pdf_converter(values)
        await self._session.commit()
        return PdfConverterConfigRead.model_validate(config)

    def _llm_config(
        self, config: DocumentConversionConfiguration
    ) -> tuple[LLMConfigData | None, str | None]:
        """Собрать параметры модели; второй элемент — предупреждение."""
        if not config.llm_configured:
            logger.info(
                "pdf llm not configured: base_url=%r model=%r — fallback to paragraphs",
                config.llm_base_url,
                config.llm_model,
            )
            return None, None
        key: str | None = None
        if config.llm_api_key_encrypted:
            try:
                key = decrypt_secret(config.llm_api_key_encrypted)
            except SecretError as exc:
                logger.warning(
                    "pdf llm key decrypt failed: model=%s error=%s: %s",
                    config.llm_model,
                    type(exc).__name__,
                    exc,
                )
                return None, (
                    "Ключ API модели не расшифровывается (изменён APP_SECRET_KEY?) — "
                    "LLM пропущена"
                )
        return (
            LLMConfigData(
                base_url=config.llm_base_url,
                model=config.llm_model,
                api_key=key,
                timeout=float(config.llm_timeout),
            ),
            None,
        )

    async def test_llm(self) -> PdfConverterTestResult:
        config = await self._configs.get_pdf_converter()
        llm, warning = self._llm_config(config)
        if llm is None:
            logger.warning(
                "pdf llm test rejected: %s",
                warning or "адрес API и модель не заполнены",
            )
            raise IntegrationError(warning or "LLM не настроена: заполните адрес API и модель")
        logger.info(
            "pdf llm test start: model=%s endpoint=%s timeout=%.0fs",
            llm.model,
            safe_endpoint(llm.endpoint),
            llm.timeout,
        )
        started = time.perf_counter()
        try:
            reply = await LLMClient(llm).chat(
                config.llm_system_prompt or DEFAULT_SYSTEM_PROMPT,
                _TEST_PROMPT,
                temperature=float(config.llm_temperature),
            )
        except LLMError as exc:
            logger.warning("pdf llm test failed: model=%s error=%s", llm.model, exc)
            raise IntegrationError(str(exc)) from exc
        latency = int((time.perf_counter() - started) * 1000)
        logger.info(
            "pdf llm test ok: model=%s latency_ms=%d reply_chars=%d",
            llm.model,
            latency,
            len(reply),
        )
        return PdfConverterTestResult(
            ok=True,
            model=llm.model,
            latency_ms=latency,
            reply=reply.strip()[:TEST_REPLY_LIMIT],
        )

    # -- конвертация ----------------------------------------------------
    @property
    def _root(self) -> Path:
        return Path(settings.pdf_conversion_dir)

    def _job_dir(self, job_id: UUID) -> Path:
        return self._root / str(job_id)

    async def convert(
        self,
        *,
        source: Path,
        filename: str,
        principal: Principal,
        force_ocr: bool = False,
    ) -> PdfConversionResult:
        job_id = uuid.uuid4()
        started = time.perf_counter()
        try:
            size = source.stat().st_size
        except OSError:
            size = 0
        logger.info(
            "pdf convert start: job=%s filename=%r size=%d owner=%s force_ocr=%s",
            job_id,
            filename,
            size,
            principal.id,
            force_ocr,
        )

        config = await self._configs.get_pdf_converter()
        if not config.enabled:
            logger.warning(
                "pdf convert rejected: job=%s reason=disabled-by-admin", job_id
            )
            raise Conflict("Конвертер PDF отключён администратором")

        extract_started = time.perf_counter()
        extracted = await asyncio.to_thread(extract_pdf, source, force_ocr=force_ocr)
        logger.info(
            "pdf convert extracted: job=%s kind=%s pages=%d text_pages=%d "
            "image_pages=%d ocr=%s duration_ms=%d",
            job_id,
            extracted.kind,
            len(extracted.page_texts),
            extracted.text_pages,
            extracted.image_pages,
            extracted.ocr_used,
            int((time.perf_counter() - extract_started) * 1000),
        )
        for warning in extracted.warnings:
            logger.warning("pdf extract warning: job=%s %s", job_id, warning)

        full_text = "\n\n".join(
            text for text in extracted.page_texts if text.strip()
        )
        if not full_text.strip():
            logger.warning(
                "pdf convert failed: job=%s reason=no-text kind=%s pages=%d",
                job_id,
                extracted.kind,
                len(extracted.page_texts),
            )
            raise IntegrationError("В PDF не удалось найти текст даже после OCR")

        warnings = list(extracted.warnings)
        blocks = blocks_from_text(full_text)
        title = Path(filename).stem
        llm_used = False

        llm, warning = self._llm_config(config)
        if warning:
            warnings.append(warning)
        if llm is None:
            logger.info(
                "pdf llm skipped: job=%s reason=not-configured fallback_blocks=%d",
                job_id,
                len(blocks),
            )
        else:
            prompt_text = full_text
            if len(prompt_text) > MAX_LLM_CHARS:
                prompt_text = prompt_text[:MAX_LLM_CHARS]
                warnings.append(
                    f"Текст обрезан до {MAX_LLM_CHARS} символов для модели"
                )
                logger.warning(
                    "pdf llm prompt truncated: job=%s chars=%d limit=%d",
                    job_id,
                    len(full_text),
                    MAX_LLM_CHARS,
                )
            logger.info(
                "pdf llm request: job=%s model=%s endpoint=%s chars=%d "
                "temperature=%s timeout=%.0fs",
                job_id,
                llm.model,
                safe_endpoint(llm.endpoint),
                len(prompt_text),
                config.llm_temperature,
                llm.timeout,
            )
            llm_started = time.perf_counter()
            try:
                raw = await LLMClient(llm).chat(
                    config.llm_system_prompt or DEFAULT_SYSTEM_PROMPT,
                    _llm_prompt(prompt_text),
                    temperature=float(config.llm_temperature),
                )
            except LLMError as exc:
                logger.warning(
                    "pdf llm failed: job=%s model=%s elapsed_ms=%d error=%s",
                    job_id,
                    llm.model,
                    int((time.perf_counter() - llm_started) * 1000),
                    exc,
                )
                warnings.append(
                    f"LLM недоступна: {exc}. Использовано обычное извлечение текста"
                )
            else:
                logger.info(
                    "pdf llm response: job=%s model=%s chars=%d elapsed_ms=%d",
                    job_id,
                    llm.model,
                    len(raw),
                    int((time.perf_counter() - llm_started) * 1000),
                )
                parsed = parse_document_json(raw)
                if parsed is None:
                    logger.warning(
                        "pdf llm response rejected: job=%s model=%s "
                        "reason=not-document-json preview=%r",
                        job_id,
                        llm.model,
                        raw[:300],
                    )
                    warnings.append(
                        "Модель вернула ответ не по схеме — использовано обычное "
                        "извлечение текста"
                    )
                else:
                    blocks = parsed["blocks"]
                    title = parsed["title"] or title
                    llm_used = True
                    logger.info(
                        "pdf llm structured: job=%s model=%s blocks=%d tables=%d "
                        "title=%r",
                        job_id,
                        llm.model,
                        len(blocks),
                        sum(1 for block in blocks if block["type"] == "table"),
                        title,
                    )

        if not llm_used:
            logger.info(
                "pdf fallback used: job=%s blocks=%d", job_id, len(blocks)
            )

        build_started = time.perf_counter()
        docx_bytes, xlsx_bytes = await asyncio.to_thread(
            lambda: (build_docx(title, blocks), build_xlsx(title, blocks))
        )
        logger.info(
            "pdf files built: job=%s docx_bytes=%d xlsx_bytes=%d duration_ms=%d",
            job_id,
            len(docx_bytes),
            len(xlsx_bytes),
            int((time.perf_counter() - build_started) * 1000),
        )

        job_dir = self._job_dir(job_id)
        job_dir.mkdir(parents=True, exist_ok=True)
        (job_dir / "result.docx").write_bytes(docx_bytes)
        (job_dir / "result.xlsx").write_bytes(xlsx_bytes)
        meta = {
            "owner_id": str(principal.id),
            "owner_kind": principal.kind,
            "filename": filename,
            "created_at": datetime.now(UTC).isoformat(),
            "kind": extracted.kind,
            "pages": len(extracted.page_texts),
            "llm_used": llm_used,
        }
        (job_dir / "meta.json").write_text(
            json.dumps(meta, ensure_ascii=False), encoding="utf-8"
        )
        await asyncio.to_thread(self._cleanup_old)

        # Пути без префикса ``/api``: фронтенд добавляет его сам (Api.BASE).
        base = f"/workspace/tools/pdf/{job_id}/download"
        logger.info(
            "pdf converted: job=%s kind=%s pages=%s llm=%s ocr=%s warnings=%d "
            "duration_ms=%d",
            job_id,
            extracted.kind,
            len(extracted.page_texts),
            llm_used,
            extracted.ocr_used,
            len(warnings),
            int((time.perf_counter() - started) * 1000),
        )
        return PdfConversionResult(
            job_id=job_id,
            filename=filename,
            kind=extracted.kind,
            pages=len(extracted.page_texts),
            text_pages=extracted.text_pages,
            image_pages=extracted.image_pages,
            ocr_used=extracted.ocr_used,
            llm_used=llm_used,
            warnings=warnings,
            docx_url=f"{base}/docx",
            xlsx_url=f"{base}/xlsx",
        )

    def job_file(self, job_id: UUID, fmt: str, principal: Principal) -> Path:
        """Файл результата с проверкой владельца (админ видит всё)."""
        job_dir = self._job_dir(job_id)
        meta_path = job_dir / "meta.json"
        if not meta_path.is_file():
            raise NotFound("Файлы конвертации не найдены или срок их хранения истёк")
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            raise NotFound("Файлы конвертации повреждены") from None
        if not principal.is_admin and meta.get("owner_id") != str(principal.id):
            # Не подтверждаем существование чужих файлов.
            raise NotFound("Файлы конвертации не найдены")
        path = job_dir / f"result.{fmt}"
        if not path.is_file():
            raise NotFound("Файл результата не найден")
        return path

    def download_name(self, job_id: UUID, fmt: str) -> str:
        """Имя файла для браузера: исходное имя документа + нужное расширение."""
        stem = "document"
        try:
            meta = json.loads(
                (self._job_dir(job_id) / "meta.json").read_text(encoding="utf-8")
            )
            stem = Path(meta.get("filename") or "document").stem or "document"
        except (OSError, json.JSONDecodeError):
            pass
        return f"{stem}.{fmt}"

    def _cleanup_old(self) -> None:
        """Удалить каталоги старше ``JOB_TTL``; ошибки уборки не критичны."""
        root = self._root
        if not root.is_dir():
            return
        threshold = datetime.now(UTC) - JOB_TTL
        removed = 0
        for child in root.iterdir():
            if not child.is_dir():
                continue
            try:
                modified = datetime.fromtimestamp(child.stat().st_mtime, UTC)
                if modified < threshold:
                    shutil.rmtree(child, ignore_errors=True)
                    removed += 1
            except OSError as exc:
                logger.warning(
                    "pdf cleanup failed: dir=%s error=%s: %s",
                    child.name,
                    type(exc).__name__,
                    exc,
                )
                continue
        if removed:
            logger.info(
                "pdf cleanup: removed=%d ttl_hours=%s",
                removed,
                JOB_TTL.total_seconds() / 3600,
            )


__all__ = [
    "ExtractedPdf",
    "PdfConversionService",
    "blocks_from_text",
    "build_docx",
    "build_xlsx",
    "detect_kind",
    "extract_pdf",
    "ocr_available",
    "parse_document_json",
]
