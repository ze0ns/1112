"""Фоновые задания приложения (запускаются через ``BackgroundTasks``)."""

from app.workers.jobs import (
    Mail,
    applicant_message_mail,
    created_mail,
    send_message,
    send_status_changed,
    send_ticket_created,
    staff_answer_mail,
    status_changed_mail,
)

__all__ = [
    "Mail",
    "applicant_message_mail",
    "created_mail",
    "send_message",
    "send_status_changed",
    "send_ticket_created",
    "staff_answer_mail",
    "status_changed_mail",
]
