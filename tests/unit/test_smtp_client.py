"""SMTP-клиент: параметры TLS, получатели, ошибки и реальный round-trip.

Часть тестов подменяет модуль ``aiosmtplib`` (проверка kwargs), часть гоняет
настоящий обмен по localhost через мини-сервер — так опечатка в имени параметра
или неверный режим TLS не доживают до продакшена.
"""

from __future__ import annotations

import asyncio
import email
from collections.abc import AsyncIterator
from email import policy as email_policy
from email.message import EmailMessage
from typing import Any

import pytest
from aiosmtplib.errors import SMTPAuthenticationError, SMTPConnectError, SMTPDataError

from app.core.exceptions import IntegrationError
from app.infrastructure.db.models.enums import SMTPEncryption
from app.infrastructure.smtp import client as client_module
from app.infrastructure.smtp.client import (
    DEFAULT_TIMEOUT,
    RecipientError,
    SMTPClient,
    SMTPConfigData,
    normalize_recipients,
)

PASSWORD = "smtp-s3cret"


@pytest.fixture
def config() -> SMTPConfigData:
    return SMTPConfigData(
        host="mail.corp.local",
        port=587,
        encryption=SMTPEncryption.STARTTLS,
        username="helpdesk@corp.local",
        password=PASSWORD,
        from_email="helpdesk@corp.local",
    )


class FakeAiosmtplib:
    def __init__(self, error: Exception | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.messages: list[EmailMessage] = []
        self.error = error

    async def send(self, message: Any, **kwargs: Any) -> tuple[dict[str, Any], str]:
        self.calls.append(kwargs)
        self.messages.append(message)
        if self.error:
            raise self.error
        return ({rcpt: None for rcpt in kwargs.get("recipients", [])}, "<generated@corp.local>")


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch):
    def _install(error: Exception | None = None) -> FakeAiosmtplib:
        stub = FakeAiosmtplib(error=error)
        monkeypatch.setattr(client_module, "aiosmtplib", stub)
        return stub

    return _install


class TestConfigGuard:
    async def test_empty_host_stops_before_send(self, fake: Any, config: SMTPConfigData) -> None:
        stub = fake()
        with pytest.raises(IntegrationError, match="адрес почтового сервера"):
            await SMTPClient(SMTPConfigData(host="", from_email="a@b")).send("x@y", "s", "t")
        assert stub.calls == []

    async def test_missing_from_stops_before_send(self, fake: Any) -> None:
        stub = fake()
        with pytest.raises(IntegrationError, match="отправителя"):
            await SMTPClient(SMTPConfigData(host="mail", from_email="  ")).send("x@y", "s", "t")
        assert stub.calls == []

    async def test_zero_timeout_is_rejected(self, fake, config: SMTPConfigData) -> None:
        stub = fake()
        with pytest.raises(IntegrationError, match="Таймаут"):
            await SMTPClient(
                SMTPConfigData(host="mail", from_email="a@b", username="u", password="p", timeout=0)
            ).send("x@y", "s", "t")
        assert stub.calls == []

    async def test_password_without_username_is_rejected(
        self, fake, config: SMTPConfigData
    ) -> None:
        stub = fake()
        with pytest.raises(IntegrationError, match="без имени пользователя"):
            await SMTPClient(SMTPConfigData(host="mail", from_email="a@b", password=PASSWORD)).send(
                "x@y", "s", "t"
            )
        assert stub.calls == []

    def test_default_timeout_matches_plan(self) -> None:
        assert DEFAULT_TIMEOUT == 15.0
        assert SMTPConfigData(host="m", from_email="a@b").timeout == DEFAULT_TIMEOUT


class TestTlsOptions:
    @pytest.mark.parametrize(
        "encryption,expected",
        [
            (SMTPEncryption.SSL, {"use_tls": True, "start_tls": False}),
            (SMTPEncryption.STARTTLS, {"use_tls": False, "start_tls": True}),
            (SMTPEncryption.NONE, {"use_tls": False, "start_tls": False}),
        ],
    )
    async def test_mode_maps_to_aiosmtplib_kwargs(
        self,
        fake: Any,
        config: SMTPConfigData,
        encryption: SMTPEncryption,
        expected: dict[str, bool],
    ) -> None:
        stub = fake()
        await SMTPClient(
            SMTPConfigData(
                host=config.host,
                port=config.port,
                encryption=encryption,
                from_email=config.from_email,
            )
        ).send("user@corp.local", "s", "t")

        call = stub.calls[0]
        assert call["use_tls"] is expected["use_tls"]
        assert call["start_tls"] is expected["start_tls"]

    def test_raw_string_from_database_is_accepted(self) -> None:
        """Колонка enum приходит и как значение, и как SMTPEncryption."""
        assert SMTPConfigData(host="m", from_email="a@b", encryption="ssl").tls_options == {
            "use_tls": True,
            "start_tls": False,
        }


class TestConnectionParameters:
    async def test_host_port_timeout_and_auth(self, fake: Any, config: SMTPConfigData) -> None:
        stub = fake()
        await SMTPClient(config).send("user@corp.local", "Тема", "Текст")

        call = stub.calls[0]
        assert call["hostname"] == "mail.corp.local"
        assert call["port"] == 587
        assert call["timeout"] == DEFAULT_TIMEOUT
        assert call["username"] == "helpdesk@corp.local"
        assert call["password"] == PASSWORD

    async def test_credentials_are_omitted_when_not_configured(
        self, fake: Any, config: SMTPConfigData
    ) -> None:
        stub = fake()
        await SMTPClient(
            SMTPConfigData(host=config.host, from_email=config.from_email, timeout=3)
        ).send("user@corp.local", "s", "t")

        call = stub.calls[0]
        assert "username" not in call and "password" not in call
        assert call["timeout"] == 3

    async def test_username_without_password_is_sent(self, fake: Any) -> None:
        stub = fake()
        await SMTPClient(SMTPConfigData(host="m", from_email="a@b", username="anon")).send(
            "x@y", "s", "t"
        )
        assert stub.calls[0]["username"] == "anon"
        assert "password" not in stub.calls[0]


class TestRecipients:
    @pytest.mark.parametrize(
        "value,expected",
        [
            ("a@corp.local", ("a@corp.local",)),
            (["a@corp.local", "b@corp.local"], ("a@corp.local", "b@corp.local")),
            (["  a@corp.local  ", "a@corp.local", ""], ("a@corp.local",)),
            (["", "   "], ()),
            ([], ()),
            ("", ()),
        ],
    )
    def test_normalize(self, value: Any, expected: tuple[str, ...]) -> None:
        if expected:
            assert normalize_recipients(value) == expected
        else:
            with pytest.raises(RecipientError):
                normalize_recipients(value)

    async def test_empty_recipient_is_rejected_before_connect(
        self, fake: Any, config: SMTPConfigData
    ) -> None:
        stub = fake()
        with pytest.raises(RecipientError):
            await SMTPClient(config).send([], "s", "t")
        assert stub.calls == []

    async def test_recipient_error_is_not_an_integration_error(self) -> None:
        """Пустой адрес — ошибка данных, её нельзя путать с падением сервера."""
        assert not issubclass(RecipientError, IntegrationError)
        assert issubclass(RecipientError, ValueError)

    async def test_multiple_recipients_reach_the_envelope(
        self, fake: Any, config: SMTPConfigData
    ) -> None:
        stub = fake()
        await SMTPClient(config).send(["a@corp.local", "b@corp.local"], "s", "t")
        assert stub.messages[0]["To"] == "a@corp.local, b@corp.local"


class TestMessageShape:
    async def test_plain_message(self, fake: Any, config: SMTPConfigData) -> None:
        stub = fake()
        await SMTPClient(config).send("user@corp.local", "Не работает принтер", "Описание")

        message = stub.messages[0]
        assert message["From"] == "helpdesk@corp.local"
        assert message["Subject"] == "Не работает принтер"
        assert message.get_content_type() == "text/plain"
        assert message.is_multipart() is False
        assert "Описание" in message.get_body(preferencelist=("plain",)).get_content()

    async def test_html_alternative_added_only_when_present(
        self, fake: Any, config: SMTPConfigData
    ) -> None:
        stub = fake()
        await SMTPClient(config).send("u@corp.local", "s", "текст", html="<p>текст</p>")

        message = stub.messages[0]
        assert message.get_content_type() == "multipart/alternative"
        kinds = [part.get_content_type() for part in message.iter_parts()]
        assert kinds == ["text/plain", "text/html"]

    async def test_returned_message_id_is_propagated(
        self, fake: Any, config: SMTPConfigData
    ) -> None:
        fake()
        message_id = await SMTPClient(config).send("u@corp.local", "s", "t")
        assert message_id == "<generated@corp.local>"


class TestErrorHandling:
    @pytest.mark.parametrize(
        "error",
        [
            SMTPConnectError("Connection refused"),
            SMTPDataError(451, "temporary failure"),
            SMTPAuthenticationError(535, "5.7.8 Authentication credentials invalid"),
            OSError("timed out"),
        ],
    )
    async def test_failures_become_integration_error(
        self, fake: Any, config: SMTPConfigData, error: Exception
    ) -> None:
        fake(error=error)
        with pytest.raises(IntegrationError, match=type(error).__name__):
            await SMTPClient(config).send("u@corp.local", "s", "t")

    async def test_password_never_reaches_the_message_or_the_log(
        self, fake: Any, config: SMTPConfigData, caplog: pytest.LogCaptureFixture
    ) -> None:
        fake(error=SMTPDataError(500, f"auth failed for {PASSWORD}"))
        with caplog.at_level("WARNING"):
            with pytest.raises(IntegrationError) as caught:
                await SMTPClient(config).send("u@corp.local", "s", "t")

        assert PASSWORD not in str(caught.value)
        assert "***" in str(caught.value)
        assert PASSWORD not in caplog.text

    async def test_error_message_keeps_server_reason(
        self, fake: Any, config: SMTPConfigData
    ) -> None:
        fake(error=SMTPConnectError("Connection refused"))
        with pytest.raises(IntegrationError, match="Connection refused"):
            await SMTPClient(config).send("u@corp.local", "s", "t")


class MiniSmtpServer:
    """Мини-сервер на 127.0.0.1: проверяем настоящий код aiosmtplib без внешней сети."""

    def __init__(self) -> None:
        self.lines: list[str] = []
        self.payload = b""
        self._server: asyncio.AbstractServer | None = None

    @property
    def port(self) -> int:
        assert self._server is not None
        return int(self._server.sockets[0].getsockname()[1])

    async def __aenter__(self) -> MiniSmtpServer:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        return self

    async def __aexit__(self, *exc: Any) -> None:
        assert self._server is not None
        self._server.close()
        await self._server.wait_closed()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write(b"220 smtp.test ESMTP\r\n")
        await writer.drain()
        while True:
            line = await reader.readline()
            if not line:
                break
            command = line.decode(errors="replace").strip()
            self.lines.append(command)
            upper = command.upper()
            if upper.startswith(("EHLO", "HELO")):
                writer.write(b"250-smtp.test\r\n250 8BITMIME\r\n")
            elif upper == "DATA":
                writer.write(b"354 End data\r\n")
                await writer.drain()
                chunks = []
                while True:
                    body_line = await reader.readline()
                    if body_line in (b".\r\n", b".\n", b""):
                        break
                    chunks.append(body_line)
                self.payload = b"".join(chunks)
                writer.write(b"250 2.0.0 Ok: queued\r\n")
            elif upper.startswith("STARTTLS"):
                # Не рекламируем STARTTLS и честно отказываем: клиент обязан
                # упасть быстро и предсказуемо.
                writer.write(b"502 5.5.2 Error: command not recognized\r\n")
            elif upper == "QUIT":
                writer.write(b"221 Bye\r\n")
                await writer.drain()
                break
            else:
                writer.write(b"250 Ok\r\n")
            await writer.drain()
        writer.close()


class TestRealRoundtrip:
    """Без подмены библиотеки: реальный сокет, реальный парсер aiosmtplib."""

    @pytest.fixture
    async def server(self) -> AsyncIterator[MiniSmtpServer]:
        async with MiniSmtpServer() as instance:
            yield instance

    def _client(self, server: MiniSmtpServer) -> SMTPClient:
        return SMTPClient(
            SMTPConfigData(
                host="127.0.0.1",
                port=server.port,
                encryption=SMTPEncryption.NONE,
                from_email="helpdesk@corp.local",
                timeout=5,
            )
        )

    async def test_message_reaches_the_server(self, server: MiniSmtpServer) -> None:
        await self._client(server).send(
            "ivanov@corp.local", "Не работает принтер", "Печатает полосами"
        )

        commands = [line.upper() for line in server.lines]
        assert any(cmd.startswith("EHLO") for cmd in commands)
        assert any(
            cmd.startswith("MAIL FROM:") and "HELPDESK@CORP.LOCAL" in cmd for cmd in commands
        )
        assert any(cmd.startswith("RCPT TO:") and "IVANOV@CORP.LOCAL" in cmd for cmd in commands)
        assert "DATA" in commands
        assert "QUIT" in commands

        # default policy декодирует RFC 2047 заголовки и body-charset
        received = email.message_from_bytes(server.payload, policy=email_policy.default)
        assert received["Subject"] == "Не работает принтер"
        assert received["To"] == "ivanov@corp.local"
        assert received.get_content_type() == "text/plain"
        assert "Печатает полосами" in received.get_content()

    async def test_both_recipients_are_enveloped(self, server: MiniSmtpServer) -> None:
        await self._client(server).send(["a@corp.local", "b@corp.local"], "Тема", "текст")

        rcpt = [line for line in server.lines if line.upper().startswith("RCPT TO")]
        assert len(rcpt) == 2
        received = email.message_from_bytes(server.payload)
        assert received["To"] == "a@corp.local, b@corp.local"

    async def test_starttls_mode_is_rejected_by_plaintext_server(
        self, server: MiniSmtpServer
    ) -> None:
        """Режим starttls против сервера без STARTTLS обязан дать ошибку, а не тишину."""
        client = SMTPClient(
            SMTPConfigData(
                host="127.0.0.1",
                port=server.port,
                encryption=SMTPEncryption.STARTTLS,
                from_email="helpdesk@corp.local",
                timeout=5,
            )
        )
        with pytest.raises(IntegrationError):
            await client.send("u@corp.local", "s", "t")
