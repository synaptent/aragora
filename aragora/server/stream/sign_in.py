"""Who is behind a request to the combined HTTP and WebSocket server."""

from __future__ import annotations

import logging
import os
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aiohttp.web as web

from aragora.server.startup.accounts import accounts_unreadable_since
from aragora.tenancy.membership import (
    MembershipLookupError,
    account_store,
    accounts_in_postgresql,
    current_account,
    reading_accounts,
    register_user_store,
    registered_user_store,
    stands_in_for_postgresql,
)
from aragora.tenancy.record_scope import ACCOUNT_CHECK_UNAVAILABLE, AUTH_REQUIRED, ScopeDenial

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class SignedInCaller:
    """An active account and the organization it belongs to now, if any."""

    user_id: str
    organization: Any | None


def signed_in_caller(headers: Any) -> SignedInCaller | ScopeDenial | None:
    """Return the caller's account, why it can't be used, or None without a personal sign-in.

    A personal sign-in is a JWT or a user's API key. The server's own API token, and tokens
    signed with it, name no user. Blocks on the user store, so call it off the event loop.
    """
    token = _personal_token(headers)
    if token is None:
        return None
    try:
        store = _accounts()
        user_id = _user_id(token, store)
        account = current_account(user_id, store) if user_id else None
        if account is None or user_id is None:
            return AUTH_REQUIRED
        with reading_accounts():
            organization = store.get_organization_by_id(account.org_id) if account.org_id else None
    except MembershipLookupError as exc:
        logger.warning("Account lookup failed: %s", exc)
        return ACCOUNT_CHECK_UNAVAILABLE
    return SignedInCaller(user_id, organization)


def unreadable_accounts_answer_503(cors_headers: Callable[[str | None], dict[str, str]]) -> Any:
    """Keep "accounts can't be read" from looking like a bad sign-in or a broken page."""
    not_the_callers_fault = (401, 403, 500)

    @web.middleware
    async def middleware(request: web.Request, handler: Any) -> web.StreamResponse:
        if _personal_token(request.headers) is None:
            return await handler(request)
        started = time.monotonic()
        try:
            response = await handler(request)
            if response.status not in not_the_callers_fault or not accounts_unreadable_since(
                started
            ):
                return response
        except web.HTTPException as raised:
            if raised.status not in not_the_callers_fault or not accounts_unreadable_since(started):
                raise
        except MembershipLookupError:
            pass
        denial = ACCOUNT_CHECK_UNAVAILABLE
        headers = cors_headers(request.headers.get("Origin"))
        return web.json_response(denial.body(), status=denial.status, headers=headers)

    return middleware


def register_local_accounts(folder: Path) -> Any | None:
    """Register and return the local accounts file, unless another store is used.

    The other servers keep accounts in the folder that the settings name, which may not be the
    server's own ``folder``. The first of the two that holds any accounts is used.
    """
    from aragora.persistence.db_config import get_default_data_dir
    from aragora.storage.user_store import UserStore

    if registered_user_store() is not None or accounts_in_postgresql():
        return None
    folders = [folder]
    if os.environ.get("ARAGORA_DATA_DIR") or os.environ.get("ARAGORA_NOMIC_DIR"):
        folders.insert(0, get_default_data_dir())
    try:
        opened = [UserStore(each / "users.db") for each in folders]
        stores = {str(store.db_path): store for store in opened}
        in_use = [path for path, store in stores.items() if store.list_all_users(limit=1)[1]]
    except (OSError, sqlite3.Error) as exc:
        logger.error("Accounts in %s can't be opened: %s", " or ".join(map(str, folders)), exc)
        return None
    if len(in_use) > 1:
        logger.warning("Accounts are read from %s. Those in %s are not used", *in_use)
    store = stores[in_use[0]] if in_use else opened[0]
    register_user_store(store)
    return store


def _personal_token(headers: Any) -> str | None:
    header = headers.get("Authorization", "")
    token = header[7:] if header.startswith("Bearer ") else ""
    return token if token.startswith("ara_") or token.count(".") == 2 else None


def _accounts() -> Any:
    store = account_store()
    with reading_accounts():
        stand_in = store is not registered_user_store() and stands_in_for_postgresql(store)
    if stand_in:
        raise MembershipLookupError("PostgreSQL could not be used")
    return store


def _user_id(token: str, store: Any) -> str | None:
    from aragora.billing.auth.context import _api_key_expired
    from aragora.billing.jwt_auth import validate_access_token

    with reading_accounts():
        if not token.startswith("ara_"):
            # Reads the list of signed-out tokens, which can be in the same database
            payload = validate_access_token(token)
            return payload.user_id if payload else None
        user = store.get_user_by_api_key(token)
    return user.id if user is not None and not _api_key_expired(user) else None


__all__ = [
    "SignedInCaller",
    "register_local_accounts",
    "signed_in_caller",
    "unreadable_accounts_answer_503",
]
