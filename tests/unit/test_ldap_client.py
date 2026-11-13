"""LDAP-клиент: контракт поиска, UAC, пагинация и закрытие соединения.

Сеть не используется: модуль ``ldap3`` подменяется фейком, который пишет все
вызовы. Это и есть приёмка шага 12.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import ldap3
import pytest
from ldap3.core.exceptions import LDAPInvalidFilterError, LDAPSocketOpenError

from app.core.exceptions import IntegrationError
from app.infrastructure.ldap import client as client_module
from app.infrastructure.ldap.client import (
    DEFAULT_USER_FILTER,
    PAGE_SIZE,
    SEARCH_ATTRIBUTES,
    LDAPClient,
    LDAPConfigData,
    build_lookup_filter,
    is_account_active,
    split_cn,
    to_ldap_user,
)

BIND_PASSWORD = "sup3r-s3cret-bind"


def entry(username: str = "ivanov", **attributes: Any) -> dict[str, Any]:
    attrs: dict[str, Any] = {"sAMAccountName": username}
    attrs.update(attributes)
    return {"type": "searchResEntry", "dn": f"CN={username}", "attributes": attrs}


class FakeConnection:
    def __init__(
        self, entries: list[dict[str, Any]], search_error: Exception | None = None
    ) -> None:
        self.entries = entries
        self.search_error = search_error
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.closed = False
        self.response: list[dict[str, Any]] = []
        self.extend = SimpleNamespace(standard=SimpleNamespace(paged_search=self._paged_search))

    def _paged_search(self, **kwargs: Any) -> list[dict[str, Any]]:
        self.calls.append(("paged_search", kwargs))
        if self.search_error:
            raise self.search_error
        return self.entries

    def search(self, **kwargs: Any) -> bool:
        self.calls.append(("search", kwargs))
        if self.search_error:
            raise self.search_error
        self.response = self.entries
        return True

    def unbind(self) -> None:  # ldap3 не имеет close(), только unbind()
        self.unbound = True


class FakeLdap3:
    """Заменяет модуль ldap3: фиксирует Server/Connection, ничего не подключает."""

    SUBTREE = ldap3.SUBTREE
    NONE = ldap3.NONE

    def __init__(self, entries: list[dict[str, Any]] | None = None, **errors: Any) -> None:
        self.entries = entries or []
        self.bind_error = errors.get("bind_error")
        self.search_error = errors.get("search_error")
        self.servers: list[dict[str, Any]] = []
        self.connections: list[FakeConnection] = []

    def Server(self, host: str, **kwargs: Any) -> dict[str, Any]:  # noqa: N802 - ldap3 API
        self.servers.append({"host": host, **kwargs})
        return self.servers[-1]

    def Connection(self, server: Any, **kwargs: Any) -> FakeConnection:  # noqa: N802
        self.connections.append(FakeConnection(self.entries, self.search_error))
        if self.bind_error:
            raise self.bind_error
        return self.connections[-1]

    @property
    def last(self) -> FakeConnection:
        return self.connections[-1]


@pytest.fixture
def config() -> LDAPConfigData:
    return LDAPConfigData(
        host="dc01.corp.local",
        port=636,
        use_ssl=True,
        base_dn="OU=Staff,DC=corp,DC=local",
        bind_dn="CN=svc-helpdesk,OU=Service,DC=corp,DC=local",
        bind_password=BIND_PASSWORD,
        timeout=7,
    )


@pytest.fixture
def install(monkeypatch: pytest.MonkeyPatch):
    def _install(fake: FakeLdap3) -> FakeLdap3:
        monkeypatch.setattr(client_module, "ldap3", fake)
        return fake

    return _install


class TestConfigurationGuard:
    def test_missing_host_stops_before_any_socket(self, install, config: LDAPConfigData) -> None:
        fake = install(FakeLdap3())
        with pytest.raises(IntegrationError, match="не настроен"):
            LDAPClient(LDAPConfigData(host="", base_dn=config.base_dn)).fetch_all()
        assert fake.servers == [] and fake.connections == []

    def test_missing_base_dn_stops_before_any_socket(self, install) -> None:
        fake = install(FakeLdap3())
        with pytest.raises(IntegrationError, match="не настроен"):
            LDAPClient(LDAPConfigData(host="dc01", base_dn="")).fetch_one("ivanov")
        assert fake.connections == []

    def test_non_positive_timeout_is_rejected(self, install, config: LDAPConfigData) -> None:
        install(FakeLdap3())
        with pytest.raises(IntegrationError, match="Таймаут"):
            LDAPClient(LDAPConfigData(host="dc", base_dn="dc=x", timeout=0)).fetch_all()

    def test_default_filter_constant(self) -> None:
        assert LDAPConfigData(host="h", base_dn="b").user_filter == DEFAULT_USER_FILTER


class TestConnectionSetup:
    def test_server_and_connection_parameters(self, install, config: LDAPConfigData) -> None:
        fake = install(FakeLdap3(entries=[entry()]))
        LDAPClient(config).fetch_all()

        server = fake.servers[0]
        assert server == {
            "host": "dc01.corp.local",
            "port": 636,
            "use_ssl": True,
            "get_info": ldap3.NONE,
        }
        connection_kwargs = fake.connections[0]
        assert connection_kwargs.unbound is True  # сокет всегда освобождён

        # Проверка аргументов bind через повторный вызов с записью kwargs.
        recorded: dict[str, Any] = {}

        class SpyLdap3(FakeLdap3):
            def Connection(self, server: Any, **kwargs: Any) -> FakeConnection:  # noqa: N802
                recorded.update(kwargs)
                return super().Connection(server, **kwargs)

        install(SpyLdap3(entries=[entry()]))
        LDAPClient(config).fetch_all()
        assert recorded["user"] == config.bind_dn
        assert recorded["password"] == BIND_PASSWORD
        assert recorded["auto_bind"] is True
        assert recorded["raise_exceptions"] is True
        assert recorded["receive_timeout"] == 7


class TestSearchContract:
    def test_fetch_all_uses_paged_search(self, install, config: LDAPConfigData) -> None:
        fake = install(FakeLdap3(entries=[entry("a"), entry("b")]))
        users = LDAPClient(config).fetch_all()

        call, kwargs = fake.last.calls[0]
        assert call == "paged_search"
        assert kwargs["search_base"] == config.base_dn
        assert kwargs["search_filter"] == DEFAULT_USER_FILTER
        assert kwargs["search_scope"] == ldap3.SUBTREE
        assert kwargs["attributes"] == list(SEARCH_ATTRIBUTES)
        assert kwargs["paged_size"] == PAGE_SIZE == 500
        assert kwargs["generator"] is False
        assert [u.username for u in users] == ["a", "b"]

    def test_fetch_one_escaped_filter(self, install, config: LDAPConfigData) -> None:
        fake = install(FakeLdap3(entries=[entry("petrov")]))
        user = LDAPClient(config).fetch_one(" Petrov ")

        call, kwargs = fake.last.calls[0]
        assert call == "search"
        # В фильтр идёт исходный регистр: sAMAccountName в AD сравнивается
        # без учёта регистра, а нормализация в lower-case — задача репозитория.
        assert kwargs["search_filter"] == (
            "(&(&(objectClass=user)(sAMAccountName=*))(sAMAccountName=Petrov))"
        )
        assert kwargs["search_base"] == config.base_dn
        assert user is not None and user.username == "petrov"

    def test_injected_filter_characters_are_neutralised(
        self, install, config: LDAPConfigData
    ) -> None:
        install(FakeLdap3(entries=[]))
        attack = "*)(objectClass=*"
        escaped = build_lookup_filter(DEFAULT_USER_FILTER, attack)

        # Хвост фильтра — это и есть подставленное «имя».
        condition = escaped.rsplit("(sAMAccountName=", 1)[1][:-2]
        assert condition == "\\2a\\29\\28objectClass=\\2a"
        assert set(condition) & set("*()") == set()
        # Скобки всего фильтра сбалансированы: инъекция осталась внутри условия.
        assert escaped.count("(") == escaped.count(")")

    def test_fetch_one_without_username_does_not_connect(
        self, install, config: LDAPConfigData
    ) -> None:
        fake = install(FakeLdap3())
        assert LDAPClient(config).fetch_one("   ") is None
        assert fake.connections == []


class TestAttributeMapping:
    def test_full_mapping(self, install, config: LDAPConfigData) -> None:
        install(
            FakeLdap3(
                entries=[
                    entry(
                        "SMIRNOV",
                        mail=["a@corp.local", "b@corp.local"],
                        givenName="Пётр",
                        sn="Смирнов",
                        department="ИТ",
                        telephoneNumber="+7 495 000",
                        userAccountControl=512,
                    )
                ]
            )
        )
        user = LDAPClient(config).fetch_all()[0]

        assert user.username == "smirnov"  # lower-case, чтобы UNIQUE работал
        assert user.email == "a@corp.local"  # multi-valued -> first
        assert user.first_name == "Пётр"
        assert user.last_name == "Смирнов"
        assert user.department == "ИТ"
        assert user.phone == "+7 495 000"
        assert user.is_active is True

    def test_lowercase_attribute_names_from_real_dc(self, install, config: LDAPConfigData) -> None:
        """Контроллер может отдать имена в нижнем регистре — профиль не должен пустеть."""
        install(
            FakeLdap3(
                entries=[
                    {
                        "type": "searchResEntry",
                        "dn": "CN=x",
                        "attributes": {
                            "samaccountname": "SMIRNOV",
                            "mail": "s@corp.local",
                            "givenname": "Пётр",
                            "sn": "Смирнов",
                            "title": "Директор",
                            "mobile": "+7 (922) 320 11 10",
                            "info": "в отпуске до 12.11",
                            "useraccountcontrol": "512",
                        },
                    }
                ]
            )
        )
        user = LDAPClient(config).fetch_all()[0]
        assert user.username == "smirnov"
        assert user.email == "s@corp.local"
        assert user.first_name == "Пётр" and user.last_name == "Смирнов"
        assert user.position == "Директор"
        assert user.mobile_phone == "+7 (922) 320 11 10"
        assert user.note == "в отпуске до 12.11"
        assert user.is_active is True

    def test_bytes_are_decoded(self, install, config: LDAPConfigData) -> None:
        install(FakeLdap3(entries=[entry("x", givenName=b"John", mail=b"")]))
        user = LDAPClient(config).fetch_all()[0]
        assert user.first_name == "John"
        assert user.email is None

    def test_missing_optional_attributes(self, install, config: LDAPConfigData) -> None:
        install(FakeLdap3(entries=[entry("onlyname")]))
        user = LDAPClient(config).fetch_all()[0]
        assert user.first_name == "" and user.last_name == ""
        assert user.email is None and user.department is None and user.phone is None
        assert user.position is None and user.mobile_phone is None and user.note is None
        assert user.is_active is True

    @pytest.mark.parametrize(
        "uac,expected",
        [
            (512, True),  # NORMAL_ACCOUNT
            (514, False),  # NORMAL_ACCOUNT | ACCOUNTDISABLE
            ("514", False),
            (0x20222, False),  # smartcard + disabled
            (66048, True),
            (None, True),
            ("не число", True),
            ([514], False),
        ],
    )
    def test_user_account_control(self, uac: Any, expected: bool) -> None:
        assert is_account_active(uac) is expected

    def test_non_entry_responses_are_skipped(self, install, config: LDAPConfigData) -> None:
        install(
            FakeLdap3(
                entries=[
                    {"type": "searchResRef", "attributes": {}},
                    {"type": "searchResEntry", "attributes": {"mail": "x@y"}},  # нет sAMAccountName
                    entry("ok"),
                    {"type": "searchResDone", "description": "success"},
                ]
            )
        )
        assert [u.username for u in LDAPClient(config).fetch_all()] == ["ok"]

    def test_to_ldap_user_is_pure(self) -> None:
        assert to_ldap_user({"type": "searchResRef", "attributes": {}}) is None
        assert to_ldap_user(entry("ghost", userAccountControl=514)).is_active is False

    def test_cn_three_words_wins_over_sn_and_given(self, install, config: LDAPConfigData) -> None:
        """cn «Фамилия Имя Отчество» побеждает sn/givenName; отчество — только из cn."""
        install(
            FakeLdap3(
                entries=[
                    entry(
                        "PETROV",
                        mail=["p@corp.local"],
                        cn="Петров Пётр Петрович",
                        givenName="Peter",
                        sn="Petrov",
                    )
                ]
            )
        )
        user = LDAPClient(config).fetch_all()[0]

        assert user.first_name == "Пётр"
        assert user.last_name == "Петров"
        assert user.middle_name == "Петрович"

    def test_cn_without_three_words_falls_back(self, install, config: LDAPConfigData) -> None:
        """cn не на три слова — остаёмся на sn/givenName, отчество пустое."""
        install(
            FakeLdap3(
                entries=[entry("ivanov", cn="Иванов Иван", givenName="Иван", sn="Иванов")]
            )
        )
        user = LDAPClient(config).fetch_all()[0]

        assert user.first_name == "Иван" and user.last_name == "Иванов"
        assert user.middle_name == ""


class TestSplitCn:
    def test_exactly_three_words(self) -> None:
        assert split_cn("Петров Пётр Петрович") == ("Петров", "Пётр", "Петрович")

    @pytest.mark.parametrize(
        "cn", [None, "", "  ", "Петров", "Петров Пётр", "Петров Пётр Петрович Иванович"]
    )
    def test_not_three_words_is_none(self, cn: str | None) -> None:
        assert split_cn(cn) is None


class TestFailureHandling:
    def test_bind_failure_becomes_integration_error(self, install, config: LDAPConfigData) -> None:
        install(FakeLdap3(bind_error=LDAPSocketOpenError("connection reset")))
        with pytest.raises(IntegrationError, match="LDAPSocketOpenError") as caught:
            LDAPClient(config).fetch_all()
        assert BIND_PASSWORD not in str(caught.value)
        assert "connection reset" not in str(caught.value)  # текст AD не утекаем наружу

    def test_search_failure_becomes_integration_error(
        self, install, config: LDAPConfigData
    ) -> None:
        install(
            FakeLdap3(
                entries=[],
                search_error=LDAPInvalidFilterError(f"bad filter, password {BIND_PASSWORD}"),
            )
        )
        with pytest.raises(IntegrationError, match="LDAPInvalidFilterError") as caught:
            LDAPClient(config).fetch_all()
        assert BIND_PASSWORD not in str(caught.value)

    def test_os_error_becomes_integration_error(self, install, config: LDAPConfigData) -> None:
        install(FakeLdap3(bind_error=OSError("timed out")))
        with pytest.raises(IntegrationError, match="OSError"):
            LDAPClient(config).fetch_all()

    def test_connection_is_closed_after_fetch_all(self, install, config: LDAPConfigData) -> None:
        fake = install(FakeLdap3(entries=[entry("u")]))
        LDAPClient(config).fetch_all()
        assert fake.last.unbound is True

    def test_connection_is_closed_after_fetch_one(self, install, config: LDAPConfigData) -> None:
        fake = install(FakeLdap3(entries=[entry("u")]))
        LDAPClient(config).fetch_one("u")
        assert fake.last.unbound is True

    def test_connection_is_closed_when_search_raises(self, install, config: LDAPConfigData) -> None:
        fake = install(FakeLdap3(entries=[], search_error=LDAPSocketOpenError("reset")))
        with pytest.raises(IntegrationError):
            LDAPClient(config).fetch_all()
        assert fake.last.unbound is True


class RealLdap3:
    """Настоящий ldap3 с офлайн-стратегией ``MOCK_SYNC``: код библиотеки исполняется
    полностью, но сокеты не открываются. Страховка от выдуманных имён API."""

    SUBTREE = ldap3.SUBTREE
    NONE = ldap3.NONE

    def __init__(self, entries: list[tuple[str, dict[str, Any]]]) -> None:
        self._entries = entries
        self.connections: list[Any] = []

    def Server(self, host: str, **kwargs: Any) -> Any:  # noqa: N802 - api ldap3
        return ldap3.Server(
            host,
            port=kwargs.get("port", 389),
            use_ssl=kwargs.get("use_ssl", False),
            mode=ldap3.OFFLINE_SLAPD_2_4,
            get_info=ldap3.NONE,
        )

    def Connection(self, server: Any, **kwargs: Any) -> Any:  # noqa: N802
        connection = ldap3.Connection(
            server,
            user=kwargs.get("user"),
            password=kwargs.get("password"),
            client_strategy=ldap3.MOCK_SYNC,
            raise_exceptions=kwargs.get("raise_exceptions", False),
            receive_timeout=kwargs.get("receive_timeout"),
        )
        # MOCK_SYNC сверяет bind с DIT: сервисная учётка должна существовать.
        bind_dn = kwargs.get("user")
        if bind_dn:
            connection.strategy.add_entry(
                bind_dn,
                {"objectClass": ["top", "person"], "userPassword": kwargs.get("password", "")},
            )
        for dn, attributes in self._entries:
            connection.strategy.add_entry(dn, attributes)
        connection.bind()
        self.connections.append(connection)
        return connection


PERSON = {
    "objectClass": ["top", "person", "organizationalPerson", "user"],
    "sAMAccountName": ["Ivanov"],
    "mail": ["ivanov@corp.local"],
    "givenName": ["Ivan"],
    "sn": ["Ivanov"],
    "department": ["ИТ-отдел"],
    "telephoneNumber": ["+7 495 123-45-67"],
    "userAccountControl": ["512"],
}
DISABLED = {
    **PERSON,
    "sAMAccountName": ["petrov"],
    "givenName": ["Petr"],
    "userAccountControl": ["514"],
}
BASE = "ou=Staff,dc=corp,dc=local"


class TestAgainstRealLdap3Library:
    @pytest.fixture(autouse=True)
    def _real_client(self, install: Any) -> None:
        self.ldap3 = install(
            RealLdap3([(f"cn=Ivan,{BASE}", PERSON), (f"cn=Petr,{BASE}", DISABLED)])
        )

    def test_fetch_all_maps_real_entries(self, config: LDAPConfigData) -> None:
        users = sorted(LDAPClient(config).fetch_all(), key=lambda u: u.username)

        assert [u.username for u in users] == ["ivanov", "petrov"]
        assert users[0].email == "ivanov@corp.local"
        assert users[0].department == "ИТ-отдел"
        assert users[0].is_active is True
        assert users[1].is_active is False  # UAC 514 из настоящего парсера ldap3

    def test_fetch_one_matches_by_escaped_name(self, config: LDAPConfigData) -> None:
        user = LDAPClient(config).fetch_one("Ivanov")

        assert user is not None
        assert user.username == "ivanov" and user.first_name == "Ivan"

    def test_fetch_one_for_absent_user(self, config: LDAPConfigData) -> None:
        assert LDAPClient(config).fetch_one("sidorov") is None

    def test_connection_is_released_by_unbind(self, config: LDAPConfigData) -> None:
        LDAPClient(config).fetch_all()

        connection = self.ldap3.connections[-1]
        assert connection.bound is False
