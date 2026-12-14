"""Условный GET карточки заявки: ETag и ``304 Not Modified``.

Открытая карточка опрашивается каждые 5 секунд, и почти всегда ответ тот же
самый. ETag считается от канонического JSON полезной нагрузки, поэтому любое
изменение (новое сообщение, вложение, статус, часы) меняет метку, а совпадение
``If-None-Match`` позволяет отдать пустой ``304`` вместо всего тела.

Метка сравнивается по RFC 9110: список значений через запятую, слабые метки
(``W/``) и ``*``. Ответ всегда несёт ``ETag`` — и 200, и 304, чтобы клиент мог
продолжить опрос с актуальным значением.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, Response

#: Ответ персональный (права на заявку разные) и устаревает сразу: кэшировать
#: его можно только приватно и с обязательной перепроверкой на сервере.
CACHE_CONTROL = "private, no-cache"


def payload_etag(payload: dict[str, Any]) -> str:
    """Сильная метка в кавычках: sha256 над каноническим JSON."""
    canonical = json.dumps(
        payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return f'"{digest}"'


def if_none_match_matches(header: str | None, etag: str) -> bool:
    """Совпал ли ``If-None-Match``: список меток, ``W/`` и ``*``."""
    if not header:
        return False
    for candidate in header.split(","):
        value = candidate.strip()
        if value == "*":
            return True
        if value.startswith("W/"):
            value = value[2:].strip()
        if value == etag:
            return True
    return False


def conditional_json(request: Request, payload: dict[str, Any]) -> Response:
    """200 с телом и ETag либо пустой 304, если клиент уже это видел."""
    etag = payload_etag(payload)
    headers = {"ETag": etag, "Cache-Control": CACHE_CONTROL}
    if if_none_match_matches(request.headers.get("if-none-match"), etag):
        return Response(status_code=304, headers=headers)
    return JSONResponse(content=payload, headers=headers)