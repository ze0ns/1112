"""Domain enumerations persisted as native PostgreSQL enum types."""

from __future__ import annotations

from enum import StrEnum


class UserRole(StrEnum):
    """Role of a local account (staff workspace)."""

    ADMIN = "admin"
    ENGINEER = "engineer"


class TicketStatus(StrEnum):
    """Ticket lifecycle state."""

    NEW = "new"
    IN_PROGRESS = "in_progress"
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
