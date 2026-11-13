"""Чтение Active Directory через ldap3.

Клиент **синхронный**: у ldap3 нет async-драйвера. Сервис синхронизации (шаг 18)
и SSO-холодный старт (шаг 16) обязаны вызывать его через ``asyncio.to_thread``,
иначе запрос к домену заблокирует event loop всего процесса.

Про базу данных модуль не знает ничего: он отдаёт dataclass-ы, а решение о
создании/обновлении строки ``employees`` принимает сервис.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import ldap3
from ldap3.core.exceptions import LDAPException
from ldap3.utils.conv import escape_filter_chars

from app.core.exceptions import IntegrationError

DEFAULT_USER_FILTER = "(&(objectClass=user)(sAMAccountName=*))"
#: Флаг ACCOUNTDISABLE в userAccountControl (bit 2).
UAC_ACCOUNT_DISABLED = 0x00000002
PAGE_SIZE = 500
#: Только то, что реально нужно справочнику: полный дамп атрибута тормозит синк.
SEARCH_ATTRIBUTES: tuple[str, ...] = (
    "sAMAccountName",
    "mail",
    "cn",
    "givenName",
    "sn",
    "department",
    "title",
    "telephoneNumber",
    "mobile",
    "info",
    "company",
    "userAccountControl",
)


@dataclass(frozen=True, slots=True)
class LDAPConfigData:
    """Параметры подключения, обычно прочитанные из ``ad_configuration``."""

    host: str
    port: int = 389
    use_ssl: bool = False
    base_dn: str = ""
    bind_dn: str = ""
    bind_password: str = ""
    user_filter: str = DEFAULT_USER_FILTER
    timeout: int = 10

    def require_usable(self) -> None:
        """Fail fast on an unconfigured directory, before any socket is opened."""
        if not self.host.strip() or not self.base_dn.strip():
            raise IntegrationError(
                "Active Directory не настроен: укажите контроллер домена и Base DN"
            )
        if self.timeout <= 0:
            raise IntegrationError("Таймаут LDAP должен быть положительным")


@dataclass(frozen=True, slots=True)
class LDAPUser:
    """Запись каталога, сведённая к полям, которые нужны хелпдеску."""

    username: str
    email: str | None = None
    first_name: str = ""
    last_name: str = ""
    #: Отчество: только из ``cn``; если запись не «Фамилия Имя Отчество» — "".
    middle_name: str = ""
    department: str | None = None
    position: str | None = None
    phone: str | None = None
    mobile_phone: str | None = None
    note: str | None = None
    #: AD ``company``: организация — разделы публичного справочника.
    organization: str | None = None
    is_active: bool = True


def first_value(raw: Any) -> str | None:
    """AD attributes are multi-valued; the ones we use always carry one value."""
    if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes, bytearray)):
        raw = raw[0] if raw else None
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", errors="replace")
    if raw is None:
        return None
    return str(raw).strip() or None


def _attribute_or_first(attributes: Mapping[str, Any], name: str) -> str | None:
    return first_value(_attribute(attributes, name))


def split_cn(cn: str | None) -> tuple[str, str, str] | None:
    """Разобрать AD ``cn`` на (фамилия, имя, отчество).

    Конвенция каталога — «Фамилия Имя Отчество», ровно три слова. Любая
    другая форма не разбивается: вызывающий остаётся на ``sn``/``givenName``,
    а отчество остаётся пустым.
    """
    if not cn:
        return None
    parts = cn.split()
    if len(parts) != 3:
        return None
    return parts[0], parts[1], parts[2]


def is_account_active(raw_uac: Any) -> bool:
    """``userAccountControl`` with ACCOUNTDISABLE set means the account is off.

    Неизвестный или отсутствующий флаг трактуем как «активен»: массовая
    деактивация справочника из-за одного сброшенного атрибута опаснее, чем
    лишняя активная запись.
    """
    value = first_value(raw_uac)
    if value is None:
        return True
    try:
        return not int(value) & UAC_ACCOUNT_DISABLED
    except ValueError:
        return True


def _attribute(attributes: Mapping[str, Any], name: str) -> Any:
    """AD возвращает имена атрибутов в произвольном регистре — ищем без него.

    Реальный контроллер может отдать ``samaccountname``, mock-стратегия ldap3 —
    ``sAMAccountName``. Точное сравнение ключа молча вернуло бы пустой профиль.
    """
    if name in attributes:
        return attributes[name]
    wanted = name.lower()
    for key, value in attributes.items():
        if key.lower() == wanted:
            return value
    return None


def to_ldap_user(entry: Mapping[str, Any]) -> LDAPUser | None:
    """Convert one ldap3 response entry; ``None`` for non-entries and shadows."""
    if entry.get("type") != "searchResEntry":
        return None
    attributes: Mapping[str, Any] = entry.get("attributes") or {}
    username = first_value(_attribute(attributes, "sAMAccountName"))
    if not username:
        return None
    # ФИО берём из ``cn`` — это полное имя в записи каталога; ``sn`` и
    # ``givenName`` остаются запаской на случай, если ``cn`` не разбивается.
    cn_parts = split_cn(_attribute_or_first(attributes, "cn"))
    return LDAPUser(
        # Реестр хранит sAMAccountName в нижнем регистре: UNIQUE-индекс иначе
        # даст две записи на «Ivanov» и «ivanov».
        username=username.lower(),
        email=_attribute_or_first(attributes, "mail"),
        first_name=(
            cn_parts[1] if cn_parts else (_attribute_or_first(attributes, "givenName") or "")
        ),
        last_name=(
            cn_parts[0] if cn_parts else (_attribute_or_first(attributes, "sn") or "")
        ),
        middle_name=cn_parts[2] if cn_parts else "",
        department=_attribute_or_first(attributes, "department"),
        position=_attribute_or_first(attributes, "title"),
        phone=_attribute_or_first(attributes, "telephoneNumber"),
        mobile_phone=_attribute_or_first(attributes, "mobile"),
        note=_attribute_or_first(attributes, "info"),
        organization=_attribute_or_first(attributes, "company"),
        is_active=is_account_active(_attribute(attributes, "userAccountControl")),
    )


def build_lookup_filter(user_filter: str, username: str) -> str:
    """``(&(<user_filter>)(sAMAccountName=<escaped>))`` — no filter injection."""
    return f"(&{user_filter}(sAMAccountName={escape_filter_chars(username)}))"


class LDAPClient:
    """Read-only AD client: performs a directory search, never a write."""

    def __init__(self, config: LDAPConfigData) -> None:
        self._config = config

    def fetch_all(self) -> list[LDAPUser]:
        """Все пользователи под Base DN, постранично по 500 записей."""
        self._config.require_usable()
        config = self._config

        def _search(connection: Any) -> Sequence[Any]:
            return connection.extend.standard.paged_search(
                search_base=config.base_dn,
                search_filter=config.user_filter,
                search_scope=ldap3.SUBTREE,
                attributes=list(SEARCH_ATTRIBUTES),
                paged_size=PAGE_SIZE,
                generator=False,
            )

        return self._execute(_search)

    def fetch_one(self, username: str) -> LDAPUser | None:
        """Одиночный поиск — холодный старт SSO, когда сотрудника нет в реестре."""
        self._config.require_usable()
        wanted = (username or "").strip()
        if not wanted:
            return None
        config = self._config
        search_filter = build_lookup_filter(config.user_filter, wanted)

        def _search(connection: Any) -> Sequence[Any]:
            connection.search(
                search_base=config.base_dn,
                search_filter=search_filter,
                search_scope=ldap3.SUBTREE,
                attributes=list(SEARCH_ATTRIBUTES),
                size_limit=2,
            )
            return connection.response

        users = self._execute(_search)
        return users[0] if users else None

    def _execute(self, operation: Callable[[Any], Sequence[Any]]) -> list[LDAPUser]:
        connection = None
        try:
            connection = self._bind()
            entries = list(operation(connection))
        except (LDAPException, OSError) as exc:
            raise IntegrationError(f"Active Directory недоступен: {type(exc).__name__}") from exc
        finally:
            if connection is not None:
                # У ldap3.Connection нет close(): сокет освобождает unbind().
                with contextlib.suppress(LDAPException):
                    connection.unbind()
        return [user for entry in entries if (user := to_ldap_user(entry)) is not None]

    def _bind(self) -> Any:
        server = ldap3.Server(
            self._config.host,
            port=self._config.port,
            use_ssl=self._config.use_ssl,
            get_info=ldap3.NONE,
        )
        return ldap3.Connection(
            server,
            user=self._config.bind_dn,
            password=self._config.bind_password,
            auto_bind=True,
            raise_exceptions=True,
            receive_timeout=self._config.timeout,
        )
