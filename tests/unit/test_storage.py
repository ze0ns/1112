"""Тесты локального хранилища: лимит, MIME, имена и выход за корень."""

from __future__ import annotations

import io
import os
from pathlib import Path

import pytest
from fastapi import UploadFile

from app.core.exceptions import FileTooLarge, InvalidFileType, NotFound
from app.infrastructure.storage.local import (
    CHUNK_SIZE,
    DEFAULT_ALLOWED_MIME,
    DEFAULT_MAX_SIZE,
    LocalFileStorage,
    normalize_mime,
    safe_display_name,
    sniff_mime,
)

PNG = b"\x89PNG\r\n\x1a\n" + b"p" * 64
JPEG = b"\xff\xd8\xff\xe0" + b"j" * 64
GIF = b"GIF89a" + b"g" * 64
WEBP = b"RIFF" + b"\x00\x00\x00\x00" + b"WEBP" + b"w" * 64
PDF = b"%PDF-1.7\n" + b"d" * 64
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
DOCX = b"PK\x03\x04" + b"\x00" * 64  # OOXML — это zip
TEXT = b"logo: fail\n" * 10

MAGIC_BY_MIME = {
    "image/png": PNG,
    "image/jpeg": JPEG,
    "image/gif": GIF,
    "image/webp": WEBP,
    "application/pdf": PDF,
    "text/plain": TEXT,
    DOCX_MIME: DOCX,
}


class FakeUpload:
    """Дuck-тип ``fastapi.UploadFile``: только read/filename/content_type."""

    def __init__(
        self,
        data: bytes,
        filename: str | None = "shot.png",
        content_type: str | None = "image/png",
    ) -> None:
        self._stream = io.BytesIO(data)
        self.filename = filename
        self.content_type = content_type
        self.read_sizes: list[int] = []

    async def read(self, size: int = -1) -> bytes:
        self.read_sizes.append(size)
        return self._stream.read(size)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return tmp_path / "uploads"


@pytest.fixture
def storage(root: Path) -> LocalFileStorage:
    return LocalFileStorage(root)


def files_under(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*") if p.is_file()) if root.exists() else []


class TestSave:
    async def test_writes_file_and_metadata(self, storage: LocalFileStorage, root: Path) -> None:
        upload = FakeUpload(PNG, filename="Скриншот отчёта.png")

        stored = await storage.save(upload, "2026/11")

        assert stored.original_name == "Скриншот отчёта.png"
        assert stored.content_type == "image/png"
        assert stored.size == len(PNG)
        assert stored.relative_path.startswith("2026/11/")
        assert stored.relative_path.endswith(".png")
        assert len(files_under(root)) == 1
        assert (root / stored.relative_path).read_bytes() == PNG

    async def test_name_on_disk_is_not_the_user_name(
        self, storage: LocalFileStorage, root: Path
    ) -> None:
        stored = await storage.save(FakeUpload(PNG, filename="passwd"), "x")
        assert "passwd" not in stored.relative_path
        assert (root / stored.relative_path).is_file()

    async def test_two_saves_never_collide(self, storage: LocalFileStorage) -> None:
        first = await storage.save(FakeUpload(PNG), "d")
        second = await storage.save(FakeUpload(PNG), "d")
        assert first.relative_path != second.relative_path

    async def test_content_type_parameters_are_stripped(self, storage: LocalFileStorage) -> None:
        stored = await storage.save(
            FakeUpload(JPEG, filename="a.jpg", content_type="image/JPEG; charset=binary"), "p"
        )
        assert stored.content_type == "image/jpeg"

    async def test_empty_subdir_stays_in_root(self, storage: LocalFileStorage, root: Path) -> None:
        stored = await storage.save(FakeUpload(PNG), "")
        assert "/" not in stored.relative_path
        assert files_under(root)[0].parent == root.resolve()

    async def test_root_is_created_on_demand(self, root: Path) -> None:
        assert not root.exists()
        storage = LocalFileStorage(root)
        await storage.save(FakeUpload(PNG), "a")
        assert (root / "a").is_dir()

    def test_ensure_root(self, root: Path) -> None:
        LocalFileStorage(root).ensure_root()
        assert root.is_dir()

    async def test_reading_is_chunked(self, storage: LocalFileStorage) -> None:
        upload = FakeUpload(PNG * 3)
        await storage.save(upload, "c")
        assert set(upload.read_sizes) == {CHUNK_SIZE}
        assert CHUNK_SIZE == 1024 * 1024


class TestSizeLimit:
    def test_default_limit_is_ten_mebibytes(self) -> None:
        assert DEFAULT_MAX_SIZE == 10 * 1024 * 1024
        assert LocalFileStorage(Path("x")).max_size == DEFAULT_MAX_SIZE

    async def test_exact_limit_is_accepted(self, root: Path) -> None:
        storage = LocalFileStorage(root, max_size=4096)
        stored = await storage.save(FakeUpload(PNG + b"z" * (4096 - len(PNG))), "l")
        assert stored.size == 4096

    async def test_one_byte_over_is_rejected_and_leaves_nothing(self, root: Path) -> None:
        small = LocalFileStorage(root, max_size=2 * CHUNK_SIZE)
        upload = FakeUpload(b"\x89PNG\r\n\x1a\n" + b"x" * (2 * CHUNK_SIZE + 1))

        with pytest.raises(FileTooLarge) as caught:
            await small.save(upload, "big")

        assert caught.value.status_code == 413
        assert files_under(root) == []  # неполный файл удалён

    async def test_default_limit_blocks_an_eleven_megabyte_png(
        self, root: Path, storage: LocalFileStorage
    ) -> None:
        data = b"\x89PNG\r\n\x1a\n" + b"x" * (10 * 1024 * 1024 + 1)
        with pytest.raises(FileTooLarge):
            await storage.save(FakeUpload(data), "m")
        assert files_under(root) == []


class TestMimeWhitelist:
    @pytest.mark.parametrize("mime", sorted(DEFAULT_ALLOWED_MIME))
    async def test_every_allowed_type_can_be_saved(
        self, storage: LocalFileStorage, mime: str
    ) -> None:
        stored = await storage.save(
            FakeUpload(MAGIC_BY_MIME[mime], filename="f", content_type=mime), "w"
        )
        assert stored.content_type == mime

    @pytest.mark.parametrize(
        "mime",
        [
            "application/x-msdownload",
            "application/x-sh",
            "text/html",
            "text/javascript",
            "image/svg+xml",
            "application/zip",
            "multipart/form-data",
        ],
    )
    async def test_not_allowed_types_are_rejected(
        self, storage: LocalFileStorage, root: Path, mime: str
    ) -> None:
        with pytest.raises(InvalidFileType) as caught:
            await storage.save(FakeUpload(TEXT, filename="x", content_type=mime), "w")
        assert caught.value.status_code == 415
        assert files_under(root) == []

    async def test_missing_content_type_is_rejected(
        self, storage: LocalFileStorage, root: Path
    ) -> None:
        for content_type in (None, "", "   "):
            with pytest.raises(InvalidFileType):
                await storage.save(FakeUpload(PNG, content_type=content_type), "w")
        assert files_under(root) == []

    async def test_empty_file_is_rejected_without_leftovers(
        self, storage: LocalFileStorage, root: Path
    ) -> None:
        with pytest.raises(InvalidFileType, match="пустой"):
            await storage.save(FakeUpload(b"", content_type="image/png"), "e")
        assert files_under(root) == []

    @pytest.mark.parametrize(
        "declared,bytes_",
        [
            ("application/pdf", PNG),
            ("image/png", PDF),
            ("image/jpeg", GIF),
            ("image/gif", JPEG),
        ],
    )
    async def test_magic_contradiction_is_rejected(
        self, storage: LocalFileStorage, root: Path, declared: str, bytes_: bytes
    ) -> None:
        with pytest.raises(InvalidFileType, match="не соответствует"):
            await storage.save(FakeUpload(bytes_, content_type=declared), "m")
        assert files_under(root) == []

    async def test_undetectable_formats_are_not_false_rejected(
        self, storage: LocalFileStorage
    ) -> None:
        """DOCX — это zip, а текст не опознать по сигнатуре: отклонять нельзя."""
        assert sniff_mime(DOCX) is None
        assert sniff_mime(TEXT) is None
        await storage.save(FakeUpload(DOCX, content_type=DOCX_MIME), "ok")
        await storage.save(FakeUpload(TEXT, content_type="text/plain"), "ok")


class TestNames:
    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("../../etc/passwd", "passwd"),
            ("C:\\Users\\x\\report.pdf", "report.pdf"),
            ("/var/tmp/secret.txt", "secret.txt"),
            ("normal.png", "normal.png"),
            ("Скрипт отчёта.txt", "Скрипт отчёта.txt"),
            ("a\nb.txt", "ab.txt"),
            ("   spaced.txt   ", "spaced.txt"),
            ("", "attachment"),
            (None, "attachment"),
            (".", "attachment"),
            ("..", "attachment"),
            ("/", "attachment"),
        ],
    )
    def test_safe_display_name(self, raw: str | None, expected: str) -> None:
        assert safe_display_name(raw) == expected

    def test_long_name_is_cut_to_column_size(self) -> None:
        assert len(safe_display_name("x" * 500 + ".png")) == 255

    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("IMAGE/PNG; charset=x", "image/png"),
            ("text/plain", "text/plain"),
            ("", None),
            (None, None),
            ("   ", None),
        ],
    )
    def test_normalize_mime(self, raw: str | None, expected: str | None) -> None:
        assert normalize_mime(raw) == expected

    @pytest.mark.parametrize(
        "chunk,expected",
        [
            (PNG, "image/png"),
            (JPEG, "image/jpeg"),
            (GIF, "image/gif"),
            (WEBP, "image/webp"),
            (PDF, "application/pdf"),
            (b"MZ\x90\x00", None),
            (b"", None),
        ],
    )
    def test_sniff(self, chunk: bytes, expected: str | None) -> None:
        assert sniff_mime(chunk) == expected


class TestSubdirValidation:
    @pytest.mark.parametrize(
        "bad", ["../../tmp", "../outside", "a/../b", "..", "a\\b", "a b", "$(rm)", "a?b", "a*b"]
    )
    async def test_dangerous_subdirs_are_programming_errors(
        self, storage: LocalFileStorage, root: Path, bad: str
    ) -> None:
        with pytest.raises(ValueError, match="подкаталог"):
            await storage.save(FakeUpload(PNG), bad)
        assert files_under(root) == []

    @pytest.mark.parametrize(
        "good", ["2026/11", "tickets", "a.b-c", "2026/11/05", "/leading/and/trailing/"]
    )
    async def test_normal_subdirs_work(self, storage: LocalFileStorage, good: str) -> None:
        stored = await storage.save(FakeUpload(PNG), good)
        assert ".." not in stored.relative_path
        assert stored.relative_path.startswith(good.strip("/"))


class TestResolveAndDelete:
    async def test_resolve_existing(self, storage: LocalFileStorage) -> None:
        stored = await storage.save(FakeUpload(PNG), "r")
        path = storage.resolve(stored.relative_path)
        assert path.is_file() and path.read_bytes() == PNG

    @pytest.mark.parametrize(
        "bad",
        [
            "../secret",
            "../../etc/passwd",
            "/etc/passwd",
            "2026/11/../../../etc/passwd",
            "",
            "\x00",
            "missing.png",
            "2026/11",  # каталог, не файл
        ],
    )
    async def test_resolve_rejects_escapes_and_gaps(
        self, storage: LocalFileStorage, root: Path, bad: str
    ) -> None:
        (root / "2026" / "11").mkdir(parents=True, exist_ok=True)
        with pytest.raises(NotFound):
            storage.resolve(bad)

    async def test_symlink_outside_root_is_rejected(
        self, storage: LocalFileStorage, root: Path, tmp_path: Path
    ) -> None:
        secret = tmp_path / "secret.txt"
        secret.write_text("top secret")
        root.mkdir(parents=True, exist_ok=True)
        os.symlink(secret, root / "link.txt")

        with pytest.raises(NotFound):
            storage.resolve("link.txt")

    async def test_delete_removes_file(self, storage: LocalFileStorage, root: Path) -> None:
        stored = await storage.save(FakeUpload(PNG), "d")
        assert await storage.delete(stored.relative_path) is True
        assert files_under(root) == []

    async def test_delete_missing_is_not_an_error(
        self, storage: LocalFileStorage, root: Path
    ) -> None:
        root.mkdir(parents=True, exist_ok=True)
        assert await storage.delete("d/nothing.png") is False

    async def test_delete_cannot_touch_files_outside_the_root(
        self, storage: LocalFileStorage, root: Path, tmp_path: Path
    ) -> None:
        outside = tmp_path / "keep.txt"
        outside.write_text("must survive")
        root.mkdir(parents=True, exist_ok=True)

        with pytest.raises(NotFound):
            await storage.delete("../keep.txt")

        assert outside.read_text() == "must survive"


class TestWithRealUploadFile:
    """Не свой duck-type, а настоящий ``fastapi.UploadFile``."""

    async def test_uploadfile_is_accepted(self, storage: LocalFileStorage, root: Path) -> None:
        upload = UploadFile(
            filename="Отчёт.png",
            file=io.BytesIO(PNG),
            headers={"content-type": "image/png"},
        )

        stored = await storage.save(upload, "2026/11")

        assert stored.original_name == "Отчёт.png"
        assert stored.content_type == "image/png"
        assert stored.size == len(PNG)
        assert storage.resolve(stored.relative_path).read_bytes() == PNG

    async def test_uploadfile_without_content_type_header_is_rejected(
        self, storage: LocalFileStorage, root: Path
    ) -> None:
        upload = UploadFile(filename="x.png", file=io.BytesIO(PNG))
        assert upload.content_type is None

        with pytest.raises(InvalidFileType):
            await storage.save(upload, "2026/11")
        assert files_under(root) == []


class TestRemoveEmptyDir:
    """Зачистка каталогов после сбоя: только внутри корня и только пустых."""

    async def test_removes_the_created_ticket_dir(
        self, storage: LocalFileStorage, root: Path
    ) -> None:
        await storage.save(FakeUpload(PNG), "tickets/abc")
        created = root / "tickets" / "abc"
        file = next(p for p in created.iterdir() if p.is_file())
        file.unlink()

        assert storage.remove_empty_dir("tickets/abc") is True
        assert not created.exists()

    async def test_refuses_non_empty_dir(self, storage: LocalFileStorage, root: Path) -> None:
        await storage.save(FakeUpload(PNG), "tickets/full")

        assert storage.remove_empty_dir("tickets/full") is False
        assert (root / "tickets" / "full").is_dir()

    async def test_refuses_missing_dir(self, storage: LocalFileStorage, root: Path) -> None:
        root.mkdir(parents=True, exist_ok=True)
        assert storage.remove_empty_dir("tickets/nope") is False

    @pytest.mark.parametrize(
        "path",
        ["..", "../outside", "/tmp", "tickets/../../outside", "", "\x00"],
    )
    async def test_refuses_paths_outside_the_root(
        self, storage: LocalFileStorage, root: Path, tmp_path: Path, path: str
    ) -> None:
        outside = tmp_path / "outside"
        outside.mkdir(parents=True, exist_ok=True)
        root.mkdir(parents=True, exist_ok=True)

        assert storage.remove_empty_dir(path) is False
        assert outside.exists()
