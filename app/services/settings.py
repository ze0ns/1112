"""Настройки AD и SMTP: чтение, запись, шифрование секретов.

Секреты (пароль сервисной учётки AD и пароль SMTP) хранятся только в
зашифрованном виде: наружу уходят булевы флаги ``*_password_set``, а
расшифровка происходит в момент сборки подключения.

Семантика поля пароля в форме: **пусто = не менять**. Поле намеренно нельзя
использовать для очистки секрета — очистка выполняется явным сервисным вызовом,
чтобы случайная отправка формы с пустым полем не сломала вход в домен.
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.crypto import SecretError, decrypt_secret, encrypt_secret
from app.core.exceptions import IntegrationError
from app.infrastructure.db.models import ADConfiguration, SMTPConfiguration
from app.infrastructure.ldap.client import DEFAULT_USER_FILTER, LDAPConfigData
from app.infrastructure.repositories.configs import ConfigRepository
from app.infrastructure.smtp.client import SMTPClient, SMTPConfigData
from app.schemas import (
    LDAPConfigRead,
    LDAPConfigUpdate,
    SMTPConfigRead,
    SMTPConfigUpdate,
)

TEST_EMAIL_SUBJECT = "Helpdesk: тестовое письмо"
TEST_EMAIL_TEXT = (
    "Это тестовое письмо из Helpdesk.\n\n"
    "Если вы его получили, SMTP настроен правильно: хост, порт, шифрование "
    "и адрес отправителя работают."
)


def ldap_data_from_model(ad: ADConfiguration) -> LDAPConfigData:
    """Собрать параметры подключения к AD, расшифровав секрет."""
    if not ad.host or not ad.base_dn or not ad.bind_dn:
        raise IntegrationError("Active Directory настроен не полностью")
    if not ad.bind_password_encrypted:
        raise IntegrationError("В настройках AD не задан пароль сервисной учётки")
    try:
        password = decrypt_secret(ad.bind_password_encrypted)
    except SecretError as exc:
        raise IntegrationError(
            "Не удалось расшифровать пароль AD (изменён APP_SECRET_KEY?)"
        ) from exc

    return LDAPConfigData(
        host=ad.host,
        port=ad.port,
        use_ssl=ad.use_ssl,
        base_dn=ad.base_dn,
        bind_dn=ad.bind_dn,
        bind_password=password,
        user_filter=ad.user_filter or DEFAULT_USER_FILTER,
    )


def smtp_data_from_model(smtp: SMTPConfiguration) -> SMTPConfigData:
    """Собрать параметры SMTP, расшифровав секрет."""
    if not smtp.host:
        raise IntegrationError("SMTP не настроен: укажите адрес почтового сервера")
    if not smtp.from_email:
        raise IntegrationError("SMTP не настроен: укажите адрес отправителя")

    password: str | None = None
    if smtp.password_encrypted:
        try:
            password = decrypt_secret(smtp.password_encrypted)
        except SecretError as exc:
            raise IntegrationError(
                "Не удалось расшифровать пароль SMTP (изменён APP_SECRET_KEY?)"
            ) from exc

    return SMTPConfigData(
        host=smtp.host,
        port=smtp.port,
        encryption=smtp.encryption,
        username=smtp.username or None,
        password=password,
        from_email=smtp.from_email,
        timeout=float(smtp.timeout),
    )


async def load_ldap_data(configs: ConfigRepository) -> LDAPConfigData:
    """Параметры AD из БД без создания строки настроек."""
    try:
        ad = await configs.get_ad(create=False)
    except LookupError as exc:
        raise IntegrationError("Active Directory не настроен") from exc
    return ldap_data_from_model(ad)


async def load_smtp_data(configs: ConfigRepository) -> SMTPConfigData:
    try:
        smtp = await configs.get_smtp(create=False)
    except LookupError as exc:
        raise IntegrationError("SMTP не настроен") from exc
    return smtp_data_from_model(smtp)


class SettingsService:
    def __init__(self, session: AsyncSession, configs: ConfigRepository) -> None:
        self._session = session
        self._configs = configs

    # -- Active Directory ------------------------------------------------
    async def get_ldap(self) -> LDAPConfigRead:
        return LDAPConfigRead.model_validate(await self._configs.get_ad())

    async def update_ldap(self, payload: LDAPConfigUpdate) -> LDAPConfigRead:
        changes = payload.model_dump(exclude_unset=True)
        values: dict[str, object] = {}

        for field in ("host", "base_dn", "bind_dn"):
            if field in changes:
                values[field] = (changes[field] or "").strip()
        if "port" in changes:
            values["port"] = changes["port"]
        if "use_ssl" in changes:
            values["use_ssl"] = changes["use_ssl"]
        if "user_filter" in changes:
            # Пустой фильтр — невалидный LDAP-синтаксис: возвращаем канонический.
            values["user_filter"] = (changes["user_filter"] or "").strip() or DEFAULT_USER_FILTER

        secret = (changes.get("bind_password") or "").strip()
        if secret:
            values["bind_password_encrypted"] = encrypt_secret(secret)

        config = await self._configs.upsert_ad(values)
        await self._session.commit()
        return LDAPConfigRead.model_validate(config)

    async def ldap_connection(self) -> LDAPConfigData:
        return await load_ldap_data(self._configs)

    # -- SMTP ------------------------------------------------------------
    async def get_smtp(self) -> SMTPConfigRead:
        return SMTPConfigRead.model_validate(await self._configs.get_smtp())

    async def update_smtp(self, payload: SMTPConfigUpdate) -> SMTPConfigRead:
        changes = payload.model_dump(exclude_unset=True)
        values: dict[str, object] = {}

        for field in ("host", "username", "from_email", "it_email"):
            if field in changes:
                values[field] = changes[field]
        if "port" in changes:
            values["port"] = changes["port"]
        if "timeout" in changes:
            values["timeout"] = changes["timeout"]
        if "encryption" in changes:
            values["encryption"] = changes["encryption"]

        secret = (changes.get("password") or "").strip()
        if secret:
            values["password_encrypted"] = encrypt_secret(secret)

        config = await self._configs.upsert_smtp(values)
        await self._session.commit()
        return SMTPConfigRead.model_validate(config)

    async def smtp_connection(self) -> SMTPConfigData:
        return await load_smtp_data(self._configs)

    async def send_test_email(self, to_email: str) -> str:
        """Отправить проверочное письмо; ошибка сервера — ``IntegrationError``."""
        client = SMTPClient(await self.smtp_connection())
        return await client.send(
            to_email,
            TEST_EMAIL_SUBJECT,
            TEST_EMAIL_TEXT,
            html=f"<p>{TEST_EMAIL_TEXT.replace(chr(10), '<br />')}</p>",
        )
