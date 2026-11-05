"""AD/LDAP integration package (synchronous ldap3 client)."""

from app.infrastructure.ldap.client import (
    DEFAULT_USER_FILTER,
    PAGE_SIZE,
    SEARCH_ATTRIBUTES,
    LDAPClient,
    LDAPConfigData,
    LDAPUser,
    build_lookup_filter,
    is_account_active,
    to_ldap_user,
)

__all__ = [
    "DEFAULT_USER_FILTER",
    "PAGE_SIZE",
    "SEARCH_ATTRIBUTES",
    "LDAPClient",
    "LDAPConfigData",
    "LDAPUser",
    "build_lookup_filter",
    "is_account_active",
    "to_ldap_user",
]
