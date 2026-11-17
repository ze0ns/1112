"""Shared helpers for ILIKE free-text search in repositories."""

from __future__ import annotations

ILIKE_ESCAPE = "\\"


def escape_ilike(value: str) -> str:
    """Neutralise ``%``, ``_`` and the escape character in user input.

    Without this, a search box would let a user type ``%`` and match every row
    (or ``_`` and silently widen the query). PostgreSQL needs ``ESCAPE`` to be
    declared on the ``ILIKE`` expression for this to take effect.
    """
    return (
        value.replace(ILIKE_ESCAPE, ILIKE_ESCAPE * 2)
        .replace("%", ILIKE_ESCAPE + "%")
        .replace("_", ILIKE_ESCAPE + "_")
    )


def like_pattern(value: str) -> str:
    """Wrap an escaped fragment in a substring pattern."""
    return f"%{escape_ilike(value.strip())}%"


#: Соответствие физических клавиш QWERTY -> ЙЦУКЕН (строчные буквы). Латинская
#: буква, набранная на русской раскладке, даёт именно этот символ.
LAYOUT_SHIFT_MAP = {
    "q": "й", "w": "ц", "e": "у", "r": "к", "t": "е",
    "y": "н", "u": "г", "i": "ш", "o": "щ", "p": "з",
    "a": "ф", "s": "ы", "d": "в", "f": "а", "g": "п",
    "h": "р", "j": "о", "k": "л", "l": "д",
    "z": "я", "x": "ч", "c": "с", "v": "м", "b": "и",
    "n": "т", "m": "ь",
}


def layout_shift(query: str) -> str | None:
    """Запрос, набранный не тем раскладом клавиатуры, в кирилличном виде.

    ``gtnhjd`` превращается в ``петров``: каждая латинская буква заменяется
    символом той же физической клавиши русской (ЙЦУКЕН) раскладки, прописные
    буквы дают прописные, а цифры и прочие символы остаются как есть.
    Возвращает ``None``, когда меняться нечего: без латинских букв второй
    паттерн дублировал бы первый.
    """
    shifted: list[str] = []
    for char in query:
        if not (char.isascii() and char.isalpha()):
            shifted.append(char)
            continue
        target = LAYOUT_SHIFT_MAP.get(char.lower())
        if target is None:
            shifted.append(char)
            continue
        shifted.append(target.upper() if char.isupper() else target)
    result = "".join(shifted)
    return result if result != query else None
