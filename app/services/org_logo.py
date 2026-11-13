"""Логотип шапки раздела: приём, замена и удаление файла.

Файл попадает на диск до записи в БД (путь без корня хранилища), поэтому
при любом сбое транзакции файл обязан быть удалён — иначе на диске копятся
сироты, о которых никто не знает. Лимит и whitelist жёстче, чем у вложений
заявок: логотип — картинка, а не документ.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import quote

from app.infrastructure.storage.local import LocalFileStorage

if TYPE_CHECKING:
    from fastapi import UploadFile

    from app.infrastructure.db.models import PhonebookOrganization

#: Не «10 МиБ по ТЗ», а разумный максимум для шапки: логотип в шапке
#: страницы не бывает больше нескольких сотен килобайт.
LOGO_MAX_SIZE = 1024 * 1024  # 1 МиБ

#: Только web-форматы: gif/pdf/docx у вложений заявлений не уместны.
LOGO_ALLOWED_MIME = frozenset(
    {"image/png", "image/jpeg", "image/webp"}
)

LOGO_SUBDIR = "phonebook"

#: Расширения, которые хранилище даёт сохранённым логотипам
#: (``EXTENSION_BY_MIME``), и MIME для выдачи файла наружу.
LOGO_MIME_BY_EXTENSION: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}


def logo_url(name: str) -> str:
    """Публичный адрес логотипа раздела; имя кодируется для URL.

    Единая точка построения пути: сервис шапок, публичный роут и админский
    ответ должны ссылаться на один и тот же адрес.
    """
    return "/api/phonebook/organizations/" + quote(name, safe="") + "/logo"


def logo_storage(upload_dir: str | Path) -> LocalFileStorage:
    """Хранилище логотипов: тот же корень, отдельный подкаталог."""
    return LocalFileStorage(
        upload_dir,
        max_size=LOGO_MAX_SIZE,
        allowed_mime=LOGO_ALLOWED_MIME,
    )


class OrganizationLogoService:
    def __init__(
        self,
        storage: LocalFileStorage,
    ) -> None:
        self._storage = storage

    async def upload(
        self, row: PhonebookOrganization, upload: UploadFile
    ) -> PhonebookOrganization:
        """Сохранить логотип и записать путь; старый файл стирается."""
        stored = await self._storage.save(upload, LOGO_SUBDIR)
        previous = row.logo_path
        row.logo_path = stored.relative_path
        if previous:
            await self._storage.delete(previous)
        return row

    async def remove(self, row: PhonebookOrganization) -> PhonebookOrganization:
        """Сбросить логотип: путь в БД и файл на диске."""
        previous = row.logo_path
        if previous:
            row.logo_path = None
            await self._storage.delete(previous)
        return row

    async def discard(self, logo_path: str | None) -> None:
        """Удалить файл, когда транзакция откатилась после его записи."""
        if logo_path:
            await self._storage.delete(logo_path)
