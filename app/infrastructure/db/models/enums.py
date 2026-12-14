"""Domain enumerations persisted as native PostgreSQL enum types."""

from __future__ import annotations

from enum import StrEnum


class UserRole(StrEnum):
    """Role of a local account (staff workspace)."""

    ADMIN = "admin"
    ENGINEER = "engineer"


class TicketStatus(StrEnum):
    """Ticket lifecycle state.

    ``WAITING`` — исполнитель ответил и ждёт реакции заявителя: заявка остаётся
    за ним, но не считается активной работой. Ответ заявителя возвращает её в
    ``IN_PROGRESS``, закрыть можно и из ``WAITING``.
    """

    NEW = "new"
    IN_PROGRESS = "in_progress"
    WAITING = "waiting"
    CLOSED = "closed"


class TicketAction(StrEnum):
    """Audit action recorded in ``ticket_logs``."""

    CREATED = "created"
    STATUS_CHANGED = "status_changed"
    ASSIGNED = "assigned"
    MESSAGE_ADDED = "message_added"
    ATTACHMENT_ADDED = "attachment_added"
    REOPENED = "reopened"


class SMTPEncryption(StrEnum):
    """SMTP transport security mode."""

    NONE = "none"
    STARTTLS = "starttls"
    SSL = "ssl"


class ServiceAccessMode(StrEnum):
    """Кто из сотрудников-заявителей попадает в сервис.

    ``ALL`` — прежтное поведение: активен в AD значит доступен (доступ выдаётся
    каталогом). ``SELECTED`` — пул закрытый: входят только сотрудники, которым
    администратор выдал доступ вручную (``employees.service_access``).
    """

    ALL = "all"
    SELECTED = "selected"
