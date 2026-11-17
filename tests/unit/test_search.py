"""Unit tests for shared ILIKE search helpers (layout shift, patterns)."""

from __future__ import annotations

import pytest

from app.infrastructure.repositories.search import layout_shift


class TestLayoutShift:
    def test_user_case_gtnhjd_is_petrov(self) -> None:
        assert layout_shift("gtnhjd") == "петров"

    @pytest.mark.parametrize(
        ("query", "expected"),
        [
            ("qwer", "йцук"),
            ("asdfghjkl", "фывапролд"),
            ("zxcvbnm", "ячсмить"),
            ("GTNHJD", "ПЕТРОВ"),
            ("Gtnhjd", "Петров"),
            ("gtnhjd 123", "петров 123"),
            ("gtnhjd@", "петров@"),
        ],
    )
    def test_char_by_char(self, query: str, expected: str) -> None:
        assert layout_shift(query) == expected

    @pytest.mark.parametrize(
        "query",
        ["495123", "петров", "+7 (495)", ""],
    )
    def test_returns_none_when_nothing_to_shift(self, query: str) -> None:
        assert layout_shift(query) is None
