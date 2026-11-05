"""Локальное файловое хранилище вложений.

Правила безопасности:

* имя файла пользователя **никогда** не становится путём — на диске лежит
  ``uuid4`` с расширением из MIME, а оригинальное имя хранится
  отдельно для отображения и ``Content-Disposition``;
* лимит проверяется **во время** потокового чтения, поэтому файл на 10 МиБ + 1 байт
  не доезжает до диска целиком;
* любой путь при чтении/удалении проверяется на выход за корень (``../``,
  абсолютный путь, symlink);
* MIME берётся из whitelist, а magic-подпись отклоняет явное несоответствие
  (переименованный ``.exe`` под ``image/png``).
"""

from __future__ import annotations

import contextlib
import posixpath
import re
import uuid
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import aiofiles
import aiofiles.os

from app.core.exceptions import FileTooLarge, InvalidFileType, NotFound
from app.core.logging import get_logger

CHUNK_SIZE = 1024 * 1024  # 1 МиБ
DEFAULT_MAX_SIZE = 10 * 1024 * 1024  # 10 МиБ по ТЗ
MAX_NAME_LENGTH = 255  # размер колонки ticket_attachments.filename

DEFAULT_ALLOWED_MIME: frozenset[str] = frozenset(
    {
        "image/png",
        "image/jpeg",
        "image/gif",
        "image/webp",
        "application/pdf",
        "text/plain",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    }
)

EXTENSION_BY_MIME: dict[str, str] = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "application/pdf": ".pdf",
    "text/plain": ".txt",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
}

#: Только «безопасные» сегменты каталога; вызывающий код передаёт "2026/11".
_SUBDIR_PATTERN = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}(?:/[A-Za-z0-9][A-Za-z0-9._-]{0,63})*$"
)
logger = get_logger(__name__)


class UploadSource(Protocol):
    """Минимальный интерфейс ``fastapi.UploadFile`` без зависимости от FastAPI."""

    filename: str | None
    content_type: str | None

    async def read(self, size: int = -1) -> bytes: ...  # pragma: no cover - протокол


@dataclass(frozen=True, slots=True)
class StoredFile:
    """Результат сохранения: то, что идёт в ``ticket_attachments``."""

    relative_path: str
    original_name: str
    content_type: str
    size: int


def normalize_mime(content_type: str | None) -> str | None:
    """``image/jpeg; charset=binary`` -> ``image/jpeg``."""
    if not content_type:
        return None
    return content_type.split(";", 1)[0].strip().lower() or None


def safe_display_name(filename: str | None) -> str:
    """Имя только для отображения: без путей, управляющих символов и длины."""
    raw = (filename or "").replace("\\", "/").strip()
    name = posixpath.basename(raw)
    name = "".join(char for char in name if char.isprintable()).strip()
    if not name or name in {".", ".."}:
        return "attachment"
    return name[:MAX_NAME_LENGTH]


def sniff_mime(chunk: bytes) -> str | None:
    """Канонический MIME по сигнатуре, если она однозначна; иначе ``None``."""
    if chunk.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if chunk.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if chunk.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(chunk) >= 12 and chunk[:4] == b"RIFF" and chunk[8:12] == b"WEBP":
        return "image/webp"
    if chunk.startswith(b"%PDF-"):
        return "application/pdf"
    return None


class LocalFileStorage:
    """Хранение файлов внутри одного корня (``settings.upload_dir``)."""

    def __init__(
        self,
        root: Path | str,
        max_size: int = DEFAULT_MAX_SIZE,
        allowed_mime: Collection[str] = DEFAULT_ALLOWED_MIME,
    ) -> None:
        self._root = Path(root).resolve()
        self._max_size = max_size
        self._allowed = frozenset(
            (normalize_mime(item) or "") for item in allowed_mime if normalize_mime(item)
        )

    @property
    def root(self) -> Path:
        return self._root

    @property
    def max_size(self) -> int:
        return self._max_size

    def ensure_root(self) -> None:
        self._root.mkdir(parents=True, exist_ok=True)

    # -- запись -----------------------------------------------------------
    async def save(self, upload: UploadSource, subdir: str) -> StoredFile:
        """Сохранить загруженный файл в ``root/subdir/<uuid><ext>``."""
        mime = normalize_mime(upload.content_type)
        if mime is None:
            raise InvalidFileType("У файла не указан тип содержимого")
        if mime not in self._allowed:
            raise InvalidFileType(f"Тип файла не разрешён: {mime}")

        original_name = safe_display_name(upload.filename)
        relative_dir = self._validate_subdir(subdir)
        target = self._root / relative_dir / f"{uuid.uuid4().hex}{EXTENSION_BY_MIME.get(mime, '')}"

        self._root.mkdir(parents=True, exist_ok=True)
        if relative_dir != Path():
            (self._root / relative_dir).mkdir(parents=True, exist_ok=True)

        size = 0
        first_chunk = True
        try:
            async with aiofiles.open(target, "wb") as handle:
                while True:
                    chunk = await upload.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    if first_chunk:
                        self._assert_mime_matches_content(mime, chunk)
                        first_chunk = False
                    size += len(chunk)
                    if size > self._max_size:
                        raise FileTooLarge(
                            f"Файл превышает limit {self._max_size // (1024 * 1024)} МиБ"
                        )
                    await handle.write(chunk)
        except BaseException:
            # Неполный файл оставаться не должен: он не виден ни в каком вложении.
            target.unlink(missing_ok=True)
            with contextlib.suppress(OSError):
                target.parent.rmdir()  # каталог этого запроса, если он уже пуст
            raise

        if size == 0:
            target.unlink(missing_ok=True)
            raise InvalidFileType("Файл пустой")

        relative_path = target.relative_to(self._root).as_posix()
        logger.info("stored attachment %s (%d bytes)", relative_path, size)
        return StoredFile(
            relative_path=relative_path,
            original_name=original_name,
            content_type=mime,
            size=size,
        )

    def _assert_mime_matches_content(self, declared: str, chunk: bytes) -> None:
        """Отклоняем только явное противоречие: false positives дороже защиты."""
        detected = sniff_mime(chunk)
        if detected is not None and detected != declared:
            raise InvalidFileType(
                f"Содержимое файла не соответствует объявленному типу ({declared})"
            )

    @staticmethod
    def _validate_subdir(subdir: str) -> Path:
        cleaned = (subdir or "").strip().strip("/")
        if cleaned in ("", "."):
            return Path()
        if "\\" in cleaned or not _SUBDIR_PATTERN.match(cleaned):
            raise ValueError(f"недопустимый подкаталог хранилища: {subdir!r}")
        parts = Path(cleaned).parts
        if any(part in {"", ".", ".."} for part in parts):
            raise ValueError(f"недопустимый подкаталог хранилища: {subdir!r}")
        return Path(*parts)

    # -- чтение и удаление ------------------------------------------------
    def resolve(self, relative_path: str) -> Path:
        """Путь к существующему файлу; всё остальное — ``NotFound``."""
        path = self._safe_path(relative_path)
        if not path.is_file():
            raise NotFound("Файл вложения не найден")
        return path

    async def delete(self, relative_path: str) -> bool:
        """Удалить файл. Отсутствие файла — не ошибка (идемпотентность)."""
        path = self._safe_path(relative_path)
        try:
            await aiofiles.os.remove(path)
        except FileNotFoundError:
            logger.info("attachment already gone: %s", relative_path)
            return False
        except IsADirectoryError as exc:
            raise NotFound("Указанный путь не является файлом") from exc
        return True

    def remove_empty_dir(self, relative_dir: str) -> bool:
        """Убрать пустой каталог внутри корня.

        После сбоя загрузки (размер, MIME) или после отката транзакции на диске
        остаётся ``tickets/<uuid>/`` без файлов. Молча плодить такие папки
        нельзя: их количество растёт с каждым неудачным запросом.
        """
        if not relative_dir or "\x00" in relative_dir:
            return False
        try:
            candidate = (self._root / relative_dir).resolve()
        except ValueError:
            return False
        if candidate == self._root or not candidate.is_relative_to(self._root):
            logger.warning("refused to remove path outside storage root: %r", relative_dir)
            return False
        try:
            candidate.rmdir()
        except OSError:  # каталог не пуст или уже удалён
            return False
        return True

    def _safe_path(self, relative_path: str) -> Path:
        """Только внутрь корня: ``../``, абсолютный путь и symlink наружу."""
        if not relative_path or "\x00" in relative_path:
            raise NotFound("Некорректный путь к файлу")
        try:
            candidate = (self._root / relative_path).resolve()
        except ValueError as exc:  # pragma: no cover - защита от экзотики Path
            raise NotFound("Некорректный путь к файлу") from exc
        if candidate == self._root or not candidate.is_relative_to(self._root):
            logger.warning("attachment path escapes storage root: %r", relative_path)
            raise NotFound("Вложение не найдено")
        return candidate
