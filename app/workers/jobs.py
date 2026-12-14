"""Фоновые почтовые задания.

Задание — единственное место, где уведомление открывает **свою** сессию: к
моменту запуска ``BackgroundTasks`` request-сессия уже закрыта, а читать нужно
закоммиченные данные. Поэтому аргументы заданий — только строковые id.

Любая проблема почты (нет настроек, нет адреса получателя, сервер упал) —
warning и молчаливый выход. Заявка уже создана, и валить пользователю ошибку из-за
SMTP нельзя; повторных попыток в MVP тоже нет — см. план шага 28.
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import IntegrationError
from app.core.logging import get_logger
from app.infrastructure.db.models import Employee, Ticket, TicketMessage, User
from app.infrastructure.db.session import SessionFactory
from app.infrastructure.repositories.configs import ConfigRepository
from app.infrastructure.repositories.employees import EmployeeRepository
from app.infrastructure.repositories.messages import MessageRepository
from app.infrastructure.repositories.tickets import TicketRepository
from app.infrastructure.repositories.users import UserRepository
from app.infrastructure.smtp.client import SMTPClient, SMTPConfigData
from app.services.employee_sync import EmployeeSyncService
from app.services.settings import smtp_data_from_model

logger = get_logger(__name__)

SUBJECT_PREFIX = "Helpdesk"
EXCERPT_LENGTH = 300


@dataclass(frozen=True, slots=True)
class Mail:
    to: str
    subject: str
    text: str


def ticket_ref(ticket: Ticket) -> str:
    """Пометка в теме письма: по номеру заявки люди её узнают и цитируют."""
    return f"{SUBJECT_PREFIX} №{ticket.number}"


def _excerpt(body: str) -> str:
    text = (body or "").strip()
    return text if len(text) <= EXCERPT_LENGTH else text[:EXCERPT_LENGTH] + "…"


def person_name(first: str, last: str, middle: str, fallback: str) -> str:
    """«Фамилия Имя Отчество», как в интерфейсе; если пусто — резервное значение."""
    name = " ".join(part for part in (last, first, middle) if part)
    return name or fallback


def ticket_link(ticket: Ticket, *, staff: bool = False) -> str:
    """Прямая ссылка на карточку заявки в браузере.

    Заявитель открывает её на своей странице (``/``), ИТ-отдел — на рабочем
    месте (``/workspace/``); обе страницы понимают параметр ``ticket`` и после
    SSO показывают именно эту заявку. Базовый URL из настроек; хвостовой
    слэш нормализуется, чтобы ссылка не дала ``//?ticket=``.
    """
    base = settings.public_base_url.rstrip("/") or "https://1112.ptgs.ru"
    path = "/workspace/" if staff else "/"
    return f"{base}{path}?ticket={ticket.id}"


# -- письма ---------------------------------------------------------------
def created_mail(ticket: Ticket, recipient: str) -> Mail:
    author = ticket.employee
    return Mail(
        to=recipient,
        subject=f"[{ticket_ref(ticket)}] новая заявка: {ticket.subject}",
        text="\n".join(
            (
                f"Создана заявка «{ticket.subject}».",
                "",
                f"Категория: {ticket.category.name}",
                f"Автор: {person_name(
                    author.first_name, author.last_name, author.middle_name, author.username
                )}",
                f"E-mail автора: {author.email or '—'}",
                f"Подразделение: {author.department or '—'}",
                f"Телефон: {author.phone or '—'}",
                "",
                "Описание:",
                _excerpt(ticket.description),
                "",
                f"Номер заявки: №{ticket.number}",
                f"Открыть заявку: {ticket_link(ticket, staff=True)}",
            )
        ),
    )


def status_changed_mail(ticket: Ticket, old: str, new: str) -> Mail:
    assignee = ticket.assignee
    return Mail(
        to=_applicant_email(ticket.employee),
        subject=f"[{ticket_ref(ticket)}] заявка: {ticket.subject}",
        text="\n".join(
            (
                f"Статус вашей заявки «{ticket.subject}» изменён: {old} → {new}.",
                "",
                f"Исполнитель: {assignee.full_name if assignee else 'ещё не назначен'}",
                f"Номер заявки: №{ticket.number}",
                f"Открыть заявку: {ticket_link(ticket)}",
            )
        ),
    )


def staff_answer_mail(ticket: Ticket, message: TicketMessage) -> Mail:
    return Mail(
        to=_applicant_email(ticket.employee),
        subject=f"[{ticket_ref(ticket)}] ответ по заявке: {ticket.subject}",
        text="\n".join(
            (
                f"Исполнитель {ticket.assignee.full_name if ticket.assignee else ''}"
                " ответил по заявке «" + ticket.subject + "»:",
                "",
                _excerpt(message.body),
                "",
                "Чтобы дополнить заявку, ответьте в чате на её странице.",
                f"Номер заявки: №{ticket.number}",
                f"Открыть заявку: {ticket_link(ticket)}",
            )
        ),
    )


def applicant_message_mail(ticket: Ticket, message: TicketMessage) -> Mail:
    author = message.author_employee
    assignee = ticket.assignee
    return Mail(
        to=_staff_email(assignee),
        subject=(f"[{ticket_ref(ticket)}] сообщение по заявке: {ticket.subject}"),
        text="\n".join(
            (
                f"Заявитель {_employee_label(author)} дополнил заявку «{ticket.subject}»"
                f" (сейчас в статусе «{ticket.status.value}»).",
                "",
                "Исполнитель: " + (assignee.full_name if assignee else "—"),
                _excerpt(message.body),
                "",
                f"Номер заявки: №{ticket.number}",
                f"Открыть заявку: {ticket_link(ticket, staff=True)}",
            )
        ),
    )


def _applicant_email(employee: Employee) -> str:
    return employee.email or ""


def _staff_email(user: User | None) -> str:
    return (user.email or "") if user else ""


def _employee_label(employee: Employee | None) -> str:
    if employee is None:
        return "сотрудник"
    return person_name(
        employee.first_name, employee.last_name, employee.middle_name, employee.username
    )


# -- служебное ------------------------------------------------------------
async def _ticket(session: AsyncSession, ticket_id: str) -> Ticket | None:
    ticket_uuid = _as_uuid(ticket_id, "ticket")
    if ticket_uuid is None:
        return None

    ticket = await TicketRepository(session).get(ticket_uuid)
    if ticket is None:
        logger.warning("notification skipped: ticket %s not found", ticket_id)
    return ticket


def _as_uuid(value: str, what: str) -> UUID | None:
    try:
        return UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        logger.warning("notification skipped: bad %s id %r", what, value)
        return None


@dataclass(frozen=True, slots=True)
class SmtpSettings:
    """Транспорт SMTP плюс адрес ящика ИТ.

    ``it_email`` — не параметр транспорта, а правило маршрутизации: он живёт в
    строке ``smtp_configuration`` и читается оттуда, поэтому ``SMTPConfigData``
    (шаг 13) остаётся описанием исключительно подключения к серверу.
    """

    transport: SMTPConfigData
    it_email: str


async def _smtp(session: AsyncSession) -> SmtpSettings | None:
    """Конфигурация почты или ``None``: отсутствие настроек — не авария."""
    try:
        row = await ConfigRepository(session).get_smtp(create=False)
    except LookupError:
        logger.warning("notification skipped: SMTP не настроен")
        return None
    if row is None:  # pragma: no cover - get_smtp(create=False) вернёт None или бросит
        logger.warning("notification skipped: SMTP не настроен")
        return None
    try:
        transport = smtp_data_from_model(row)
    except IntegrationError as exc:
        logger.warning("notification skipped: %s", exc)
        return None
    return SmtpSettings(transport=transport, it_email=row.it_email)


async def _deliver(settings: SmtpSettings, mail: Mail) -> None:
    if not mail.to:
        logger.warning("notification skipped: recipient is empty (%s)", mail.subject)
        return
    try:
        await SMTPClient(settings.transport).send(mail.to, mail.subject, mail.text)
    except Exception as exc:  # noqa: BLE001 - почта не должна ломать бизнес-операцию
        logger.warning(
            "notification to %s failed: %s: %s",
            mail.to,
            type(exc).__name__,
            str(exc)[:200],
        )
        return
    logger.info("notification sent to %s: %s", mail.to, mail.subject)


# -- задания --------------------------------------------------------------
async def send_ticket_created(ticket_id: str) -> None:
    """Письмо в общий ящик ИТ о новой заявке."""
    async with SessionFactory() as session:
        ticket = await _ticket(session, ticket_id)
        if ticket is None:
            return
        settings = await _smtp(session)
        if settings is None:
            return
        await _deliver(settings, created_mail(ticket, settings.it_email))


async def send_message(ticket_id: str, message_id: str) -> None:
    """Ответ инженера — заявителю, сообщение заявителя — исполнителю."""
    async with SessionFactory() as session:
        ticket = await _ticket(session, ticket_id)
        if ticket is None:
            return

        message_uuid = _as_uuid(message_id, "message")
        if message_uuid is None:
            return
        message = await MessageRepository(session).get(message_uuid)
        if message is None:
            logger.warning("notification skipped: message %s not found", message_id)
            return

        settings = await _smtp(session)
        if settings is None:
            return

        mail = (
            staff_answer_mail(ticket, message)
            if message.author_user_id is not None
            else applicant_message_mail(ticket, message)
        )
        await _deliver(settings, mail)


async def send_status_changed(ticket_id: str, old: str, new: str) -> None:
    """Смена статуса — заявителю."""
    async with SessionFactory() as session:
        ticket = await _ticket(session, ticket_id)
        if ticket is None:
            return
        settings = await _smtp(session)
        if settings is None:
            return
        await _deliver(settings, status_changed_mail(ticket, old, new))


#: Защита от наложения проходов: кнопка админа и расписание зовут один вызов,
#: а обход AD не должен идти дважды одновременно.
_ad_sync_in_progress = False


async def run_employee_sync() -> None:
    """Синхронизация справочника в фоне: своя сессия, наружу не бросаем.

    ``sync_and_record`` сам откатывает транзакцию и записывает причину сбоя в
    ``ad_configuration`` — админ увидит её в интерфейсе, а фоновая задача не
    должна ронять воркер Starlette. Повторный вызов во время прохода (кнопка
    админа поверх тика расписания) пропускается: AD дёргается один раз.
    """
    global _ad_sync_in_progress
    if _ad_sync_in_progress:
        logger.info("AD sync skipped: previous pass still running")
        return
    _ad_sync_in_progress = True
    try:
        async with SessionFactory() as session:
            service = EmployeeSyncService(
                session, EmployeeRepository(session), ConfigRepository(session)
            )
            try:
                result = await service.sync_and_record()
            except Exception as exc:  # noqa: BLE001 - статус уже записан сервисом
                logger.warning("background AD sync failed: %s", type(exc).__name__)
                return
            logger.info("background AD sync finished: %s", result.as_dict())
    finally:
        _ad_sync_in_progress = False


def assignment_mail(ticket: Ticket, assignee: User) -> Mail:
    """Письмо исполнителю о назначении заявки."""
    return Mail(
        to=_staff_email(assignee),
        subject=f"[{ticket_ref(ticket)}] назначена заявка: {ticket.subject}",
        text="\n".join(
            (
                f"Вам назначена заявка «{ticket.subject}» (№{ticket.number}).",
                "",
                f"Категория: {ticket.category.name}",
                f"Автор: {_employee_label(ticket.employee)}",
                f"Исполнитель: {assignee.full_name}",
                f"Открыть заявку: {ticket_link(ticket, staff=True)}",
            )
        ),
    )


async def send_assignment(ticket_id: str, assignee_id: str) -> None:
    """Уведомить нового исполнителя о назначении заявки."""
    async with SessionFactory() as session:
        ticket = await _ticket(session, ticket_id)
        if ticket is None:
            return
        assignee_uuid = _as_uuid(assignee_id, "assignee")
        if assignee_uuid is None:
            return
        assignee = await UserRepository(session).get_by_id(assignee_uuid)
        if assignee is None:
            logger.warning("notification skipped: assignee %s not found", assignee_id)
            return
        settings = await _smtp(session)
        if settings is None:
            return
        await _deliver(settings, assignment_mail(ticket, assignee))

