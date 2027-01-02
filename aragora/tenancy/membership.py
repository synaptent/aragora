"""Org membership lookups against the user store.

Answers "which organizations does this user belong to right now" from the user
store, for the org-scope helpers in :mod:`aragora.tenancy.record_scope`, and for
code that holds a user id but no request: ownership backfills and background
re-checks of a scheduling user.

The user store is, in order: the one passed explicitly, the one the server
registered with :func:`register_user_store` (the store it authenticates
against), else the process-wide ``get_user_store()`` singleton. "No membership"
(unknown user, user without an org, org missing from the store) is an empty
set; "could not check" raises :class:`MembershipLookupError` so callers can
defer instead of recording a wrong answer.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

OrgMembershipResolver = Callable[[str], frozenset[str]]

# Not a role anyone can hold. An empty role would be read as "member" further on.
NO_ROLE = "none"

_registered_user_store: Any | None = None


class MembershipLookupError(RuntimeError):
    """The user store could not be consulted, so membership is undetermined."""


@dataclass(frozen=True, slots=True)
class CurrentAccount:
    """What the user store says about an active account right now."""

    org_id: str | None
    role: str | None


def register_user_store(user_store: Any | None) -> None:
    """Make ``user_store`` the default for membership lookups (None clears it)."""
    global _registered_user_store
    _registered_user_store = user_store


def registered_user_store() -> Any | None:
    """Return the store the server registered, or None outside a running server."""
    return _registered_user_store


def account_store() -> Any:
    """Return the store the server registered, else the global one."""
    store = _registered_user_store
    if store is None:
        store = _singleton_user_store()
    if store is None:
        raise MembershipLookupError("no user store is available")
    return store


@contextmanager
def reading_accounts() -> Iterator[None]:
    """Turn any user store failure into :class:`MembershipLookupError`."""
    try:
        yield
    except Exception as exc:  # noqa: BLE001 - any store failure leaves membership undetermined
        raise MembershipLookupError(f"user store lookup failed: {type(exc).__name__}") from exc


def user_org_ids(
    user_id: str, user_store: Any | None = None, *, require_active: bool = False
) -> frozenset[str]:
    """Return the orgs ``user_id`` belongs to; none if deactivated and ``require_active``."""
    account = _stored_account(user_id, user_store, require_active=require_active)
    return frozenset({account.org_id} if account is not None and account.org_id else ())


def current_account(user_id: str, user_store: Any | None = None) -> CurrentAccount | None:
    """Return the active account behind ``user_id``, or None when there isn't one."""
    return _stored_account(user_id, user_store, require_active=True)


def _stored_account(
    user_id: str, user_store: Any | None, *, require_active: bool
) -> CurrentAccount | None:
    if not isinstance(user_id, str) or not user_id.strip():
        return None
    store = user_store if user_store is not None else account_store()
    with reading_accounts():
        user = store.get_user_by_id(user_id)
        if user is None and stands_in_for_postgresql(store):
            raise LookupError("the accounts are in PostgreSQL")
        if user is None or (require_active and getattr(user, "is_active", True) is False):
            return None
        return account_of(user, store)


def account_of(user: Any, store: Any) -> CurrentAccount:
    """Return the org and role that apply to a stored ``user`` right now.

    An organization role applies only while the account has an organization that exists.
    """
    role = getattr(user, "role", None)
    org_id = getattr(user, "org_id", None)
    if isinstance(org_id, str) and org_id.strip():
        get_organization = getattr(store, "get_organization_by_id", None)
        if not callable(get_organization) or get_organization(org_id) is not None:
            return CurrentAccount(org_id, role)
    return CurrentAccount(None, _role_without_organization(role))


def _role_without_organization(role: str | None) -> str | None:
    """At most what ``member`` gives, and never more than ``role`` itself gives."""
    from aragora.rbac.defaults import SYSTEM_ROLES

    if not role or role in ("member", "viewer"):
        return role
    if role in ("owner", "admin"):
        return "member"
    # Older permission checks give the other roles nothing, so "member" would raise them there
    return "viewer" if role in SYSTEM_ROLES else NO_ROLE


def accounts_in_postgresql() -> bool:
    """True when the accounts belong in PostgreSQL, whether or not it can be reached."""
    from aragora.storage.connection_factory import uses_postgresql

    return uses_postgresql("user")


def stands_in_for_postgresql(store: Any) -> bool:
    """True for the local file a server falls back to while PostgreSQL can't be reached."""
    # Only the SQLite store has a file path
    return getattr(store, "db_path", None) is not None and accounts_in_postgresql()


def _singleton_user_store() -> Any | None:
    try:
        from aragora.storage.user_store.singleton import get_user_store

        return get_user_store()
    except (ImportError, OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
        # an unusable store means "could not check"
        raise MembershipLookupError(f"user store unavailable: {type(exc).__name__}") from exc


__all__ = [
    "NO_ROLE",
    "CurrentAccount",
    "MembershipLookupError",
    "OrgMembershipResolver",
    "account_of",
    "account_store",
    "accounts_in_postgresql",
    "current_account",
    "reading_accounts",
    "register_user_store",
    "registered_user_store",
    "stands_in_for_postgresql",
    "user_org_ids",
]
