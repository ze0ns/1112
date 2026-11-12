"""Pydantic v2 схемы API: единственный формат ввода и вывода."""

from app.schemas.attachment import AttachmentRead
from app.schemas.auth import MeResponse, TokenResponse
from app.schemas.category import CategoryCreate, CategoryRead, CategoryUpdate
from app.schemas.common import (
    ErrorResponse,
    Page,
    normalize_email,
    public_attributes,
    with_secret_flag,
)
from app.schemas.config import (
    LDAPConfigRead,
    LDAPConfigUpdate,
    SMTPConfigRead,
    SMTPConfigUpdate,
    SMTPTestRequest,
    SMTPTestResult,
    SyncAccepted,
)
from app.schemas.employee import (
    DepartmentNode,
    EmployeeRead,
    EmployeeShort,
    EmployeeUpdate,
    PhonebookEntry,
)
from app.schemas.message import MessageCreate, MessageRead
from app.schemas.phonebook import (
    NO_DEPARTMENT_NAME,
    AdminNodeRead,
    EmployeeOrderRequest,
    FeedbackAccepted,
    FeedbackCreate,
    NodeCreate,
    NodeUpdate,
    PublicEntry,
    PublicNode,
)
from app.schemas.ticket import (
    LogRead,
    TicketAssign,
    TicketCreate,
    TicketDetail,
    TicketRead,
)
from app.schemas.user import UserCreate, UserRead, UserShort, UserUpdate

__all__ = [
    "AttachmentRead",
    "CategoryCreate",
    "CategoryRead",
    "CategoryUpdate",
    "DepartmentNode",
    "EmployeeRead",
    "EmployeeShort",
    "EmployeeUpdate",
    "ErrorResponse",
    "LDAPConfigRead",
    "LDAPConfigUpdate",
    "LogRead",
    "MeResponse",
    "MessageCreate",
    "NO_DEPARTMENT_NAME",
    "NodeCreate",
    "NodeUpdate",
    "EmployeeOrderRequest",
    "AdminNodeRead",
    "FeedbackAccepted",
    "FeedbackCreate",
    "PublicEntry",
    "PublicNode",
    "MessageRead",
    "Page",
    "PhonebookEntry",
    "SMTPConfigRead",
    "SMTPConfigUpdate",
    "SMTPTestRequest",
    "SMTPTestResult",
    "TicketCreate",
    "TicketDetail",
    "TicketRead",
    "TicketAssign",
    "TokenResponse",
    "UserCreate",
    "UserRead",
    "UserShort",
    "SyncAccepted",
    "UserUpdate",
    "normalize_email",
    "public_attributes",
    "with_secret_flag",
]
