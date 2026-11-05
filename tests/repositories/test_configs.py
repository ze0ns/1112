"""Repository tests: AD and SMTP configuration singletons (step 10 acceptance)."""

from __future__ import annotations

import pytest
from sqlalchemy import insert, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.db.models import ADConfiguration
from app.infrastructure.db.models.enums import SMTPEncryption
from app.infrastructure.repositories.configs import ConfigRepository


@pytest.fixture
def repo(session: AsyncSession) -> ConfigRepository:
    return ConfigRepository(session)


class TestSingletonBootstrap:
    async def test_get_ad_creates_row_once(
        self, repo: ConfigRepository, session: AsyncSession
    ) -> None:
        first = await repo.get_ad()
        assert first.id == 1
        assert first.host == "" and first.port == 389

        second = await repo.get_ad()
        assert second is first
        rows = (await session.scalars(select(ADConfiguration))).all()
        assert len(rows) == 1

    async def test_get_smtp_creates_row_once(self, repo: ConfigRepository) -> None:
        config = await repo.get_smtp()
        assert config.id == 1
        assert config.encryption is SMTPEncryption.STARTTLS
        assert config.timeout == 15

    async def test_create_false_does_not_write(self, repo: ConfigRepository) -> None:
        with pytest.raises(LookupError):
            await repo.get_ad(create=False)

    async def test_second_physical_row_is_rejected(
        self, repo: ConfigRepository, session: AsyncSession, savepoint
    ) -> None:
        await repo.get_ad()
        async with savepoint():
            with pytest.raises(IntegrityError):
                await session.execute(insert(ADConfiguration).values(id=2))


class TestUpsert:
    async def test_upsert_ad_writes_only_provided_fields(self, repo: ConfigRepository) -> None:
        await repo.upsert_ad(
            {
                "host": "dc01.corp.local",
                "port": 636,
                "use_ssl": True,
                "base_dn": "OU=Staff,DC=corp,DC=local",
                "bind_dn": "CN=svc-helpdesk,OU=Service,DC=corp,DC=local",
            }
        )
        config = await repo.upsert_ad({"user_filter": "(&(objectClass=user)(sAMAccountName=*))"})

        assert config.host == "dc01.corp.local"  # untouched by the second call
        assert config.port == 636
        assert config.use_ssl is True
        assert config.base_dn.startswith("OU=Staff")

    async def test_repository_does_not_transform_secrets(self, repo: ConfigRepository) -> None:
        """Encryption is the service's job: what goes in must come out verbatim."""
        config = await repo.upsert_ad({"bind_password_encrypted": "gAAAAAB123notreallyencrypted"})
        assert config.bind_password_encrypted == "gAAAAAB123notreallyencrypted"

        cleared = await repo.upsert_ad({"bind_password_encrypted": None})
        assert cleared.bind_password_encrypted is None

    async def test_unknown_field_is_a_programming_error(self, repo: ConfigRepository) -> None:
        with pytest.raises(ValueError, match="неизвестные поля"):
            await repo.upsert_ad({"password": "plaintext-mistake"})

        with pytest.raises(ValueError, match="неизвестные поля"):
            await repo.upsert_smtp({"bind_dn": "typo"})

    async def test_id_is_not_upsertable(self, repo: ConfigRepository) -> None:
        with pytest.raises(ValueError, match="неизвестные поля"):
            await repo.upsert_ad({"id": 2})

    async def test_upsert_smtp(self, repo: ConfigRepository) -> None:
        config = await repo.upsert_smtp(
            {
                "host": "mail.corp.local",
                "port": 465,
                "encryption": SMTPEncryption.SSL,
                "username": "helpdesk@corp.local",
                "password_encrypted": "gAAAAABx",
                "from_email": "helpdesk@corp.local",
                "it_email": "it-queue@corp.local",
                "timeout": 30,
            }
        )
        assert config.encryption is SMTPEncryption.SSL
        assert config.it_email == "it-queue@corp.local"
        assert config.timeout == 30


class TestSyncBookkeeping:
    async def test_sync_status_fields_are_writable(self, repo: ConfigRepository) -> None:
        from datetime import UTC, datetime

        stamp = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)
        config = await repo.upsert_ad(
            {"last_sync_at": stamp, "last_sync_status": "ok", "last_sync_error": None}
        )
        assert config.last_sync_at == stamp
        assert config.last_sync_status == "ok"

        failed = await repo.upsert_ad(
            {"last_sync_status": "error", "last_sync_error": "can't bind"}
        )
        assert failed.last_sync_error == "can't bind"


class TestTransactionOwnership:
    async def test_never_commits(
        self, repo: ConfigRepository, session: AsyncSession, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def _forbidden() -> None:
            raise AssertionError("repository must not commit")

        monkeypatch.setattr(session, "commit", _forbidden)
        await repo.get_ad()
        await repo.upsert_ad({"host": "dc02"})
        await repo.get_smtp()
        await repo.upsert_smtp({"host": "mail2"})
