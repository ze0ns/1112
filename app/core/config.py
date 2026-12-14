"""Application settings loaded from environment variables / .env file."""

from __future__ import annotations

import sys
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration.

    All secrets must come from the environment (or a local, git-ignored .env).
    No real secrets are stored in code or in .env.example.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    environment: str = "development"

    database_url: str = "postgresql+asyncpg://helpdesk:helpdesk@localhost:5432/helpdesk"
    # Separate database for the test suite. Empty means the tests refuse to run
    # instead of silently falling back to the development database.
    test_database_url: str = ""

    jwt_secret: str = Field(min_length=16)
    jwt_expire_minutes: int = Field(default=720, gt=0)

    app_secret_key: str = Field(min_length=16)

    upload_dir: Path = Path("var/uploads")
    #: Готовые файлы конвертера PDF (временные, чистятся по TTL).
    pdf_conversion_dir: Path = Path("var/pdf-conversions")
    #: Предел страниц в одном PDF: защита от «простыней» и таймаутов OCR.
    pdf_max_pages: int = Field(default=200, ge=1, le=2000)
    #: Предел размера загружаемого PDF (у заявок лимит меньше — 10 МБ).
    pdf_max_size: int = Field(default=25 * 1024 * 1024, gt=0)
    #: Языки OCR: tesseract-пакеты через «+».
    pdf_ocr_lang: str = "rus+eng"
    pdf_ocr_dpi: int = Field(default=250, ge=72, le=600)
    #: Каталог собранных страниц интерфейса (шаги 25-27); читается при каждом
    #: запросе, чтобы тесты могли подменить его без пересборки приложения.
    frontend_dir: Path = Path("frontend")
    max_upload_size: int = Field(default=10 * 1024 * 1024, gt=0)

    sso_header: str = "X-Remote-User"
    sso_shared_secret: str | None = None
    cors_origins: str = ""

    #: Базовый URL публичного сайта: прямые ссылки на заявки в письмах.
    #: Хвостовой слэш нормализуется при построении ссылки.
    public_base_url: str = "https://1112.ptgs.ru"

    #: Автоматическая синхронизация справочника с AD: интервал проходов
    #: в минутах; 0 — расписание отключено (кнопка админа продолжает работать).
    ad_sync_interval_minutes: int = Field(default=60, ge=0)

    #: Защита локального входа от подбора пароля: после стольких неудачных
    #: попыток подряд учётная запись временно блокируется (счётчик сбрасывается
    #: успешным входом).
    login_max_attempts: int = Field(default=5, ge=1)

    #: Длительность временной блокировки учётной записи, в минутах.
    login_lockout_minutes: int = Field(default=15, ge=1)

    #: Интеграция с CMDB (cmdb.ptgs.ru): страница «Моё оборудование» заявителя.
    #: Запрос уходит сервисным токеном (scope ``ci:read``) от имени helpdesk'а;
    #: без токена функция отключена и отвечает 503, остальной портал жив.
    cmdb_base_url: str = "https://cmdb.ptgs.ru"
    cmdb_service_token: str | None = None
    cmdb_timeout_seconds: float = Field(default=10.0, gt=0)

    @field_validator("sso_shared_secret", mode="before")
    @classmethod
    def _empty_secret_to_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @property
    def cors_origins_list(self) -> list[str]:
        """CORS origins as a list (comma-separated env value)."""
        return [item.strip() for item in self.cors_origins.split(",") if item.strip()]


settings = Settings()
# In the test suite the developer's .env must not decide whether SSO is guarded
# or OpenAPI is hidden: tests set up their own state and patch production
# switches explicitly.  In a running application this block is skipped.
if "pytest" in sys.modules:
    settings.environment = "development"
    settings.sso_shared_secret = None

