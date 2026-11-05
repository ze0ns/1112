"""Pagination bounds shared by repositories (step 10) and API schemas (step 15).

Kept in ``core`` because both layers must agree on the same contract:
``page >= 1`` and ``1 <= size <= 100`` (PLAN.md section 7).
"""

from __future__ import annotations

from dataclasses import dataclass

MIN_PAGE = 1
MAX_PAGE_SIZE = 100
DEFAULT_PAGE_SIZE = 20


@dataclass(frozen=True, slots=True)
class PageParams:
    """Clamped pagination request: never raises for out-of-range input."""

    page: int = MIN_PAGE
    size: int = DEFAULT_PAGE_SIZE

    def __post_init__(self) -> None:
        object.__setattr__(self, "page", max(MIN_PAGE, int(self.page)))
        object.__setattr__(self, "size", min(MAX_PAGE_SIZE, max(1, int(self.size))))

    @property
    def offset(self) -> int:
        return (self.page - 1) * self.size

    @property
    def limit(self) -> int:
        return self.size

    def as_dict(self) -> dict[str, int]:
        return {"page": self.page, "size": self.size, "offset": self.offset}
