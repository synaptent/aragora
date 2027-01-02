"""Org scope for tenant-owned records.

The one implementation of "which organization is this caller acting for, and
may it see this record" used by legacy handlers, FastAPI routes and background
tasks for plans, plan executions, backbone runs, documents, receipts, debates
and pipeline runs.

Rules:

* The sign-in (JWT or user API key) only says who the caller is. The org and
  role are read from the user store on every request, so someone removed from an
  org stops acting for it at once. No authenticated user, or no active account
  behind the sign-in -> 401 ``auth_required``. A user without an org -> 403
  ``org_required``. The user store can't be read -> 503
  ``account_check_unavailable``. A request carrying only the static ``ARAGORA_API_TOKEN``
  (or a token signed with it) has no user and therefore no org -> 403
  ``org_required``.
* None of this depends on whether ``ARAGORA_API_TOKEN`` is configured. Unlike
  ``aragora.rbac.decorators.require_permission``, nothing here allows anonymous
  access when the static token is unset.
* A record is visible only when its ``org_id`` is non-empty and equals the
  caller's org. Records with an unknown (null) owner are visible to nobody.
* Another org's record and an unknown-owner record get exactly the same 404 as
  a missing record, so a response never reveals that a record exists.

Usage (legacy handler)::

    scope, err = require_org_scope(handler)
    if err:
        return err
    plan = store.get(plan_id)
    if plan is None or not record_visible(plan.org_id, scope):
        return record_not_found("Plan")

Usage (FastAPI route)::

    @router.get("/receipts/{receipt_id}")
    async def get_receipt(
        receipt_id: str, scope: OrgScope = Depends(require_org_scope_fastapi)
    ):
        receipt = store.get(receipt_id)
        if receipt is None or not record_visible(receipt.org_id, scope):
            raise record_not_found_error("Receipt")
"""

from __future__ import annotations

import asyncio
import hmac
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from aragora.tenancy.membership import MembershipLookupError, current_account
from aragora.tenancy.server_bindings import get_server_bindings

if TYPE_CHECKING:
    from starlette.requests import Request

    from aragora.server.fastapi.middleware.error_handling import APIError
    from aragora.server.handlers.utils.responses import HandlerResult
else:
    # FastAPI resolves the dependency's ``request: Request`` annotation at
    # runtime, but legacy handlers import this module on installs without the
    # optional gateway extra (fastapi/starlette).
    try:
        from starlette.requests import Request
    except ImportError:  # pragma: no cover - exercised only without the gateway extra
        Request = Any

logger = logging.getLogger(__name__)

ACCOUNT_CHECK_UNAVAILABLE_CODE = "account_check_unavailable"
AUTH_REQUIRED_CODE = "auth_required"
ORG_REQUIRED_CODE = "org_required"
NOT_FOUND_CODE = "not_found"

_ANONYMOUS_USER_ID = "anonymous"


@dataclass(frozen=True, slots=True)
class OrgScope:
    """The organization a caller acts for, with the user and role behind it."""

    org_id: str
    user_id: str
    role: str

    def __post_init__(self) -> None:
        if not isinstance(self.org_id, str) or not self.org_id.strip():
            raise ValueError("OrgScope requires a non-empty org_id")


@dataclass(frozen=True, slots=True)
class ScopeDenial:
    """Why a request has no org scope, as an HTTP status and error body."""

    status: int
    code: str
    message: str

    def body(self) -> dict[str, str]:
        return {"error": self.message, "code": self.code}


ACCOUNT_CHECK_UNAVAILABLE = ScopeDenial(
    503,
    ACCOUNT_CHECK_UNAVAILABLE_CODE,
    "Accounts can't be read right now; try again shortly",
)
AUTH_REQUIRED = ScopeDenial(401, AUTH_REQUIRED_CODE, "Authentication required")
ORG_REQUIRED = ScopeDenial(
    403,
    ORG_REQUIRED_CODE,
    "This resource belongs to an organization; sign in as a member of one",
)


def record_visible(record_org_id: str | None, scope: OrgScope | None) -> bool:
    """Return True only when the record has a known owner equal to the caller's org."""
    if scope is None or not isinstance(record_org_id, str) or not record_org_id:
        return False
    return record_org_id == scope.org_id


def resolve_org_scope(
    *, user_id: str | None, static_token: bool, user_store: Any | None = None
) -> OrgScope | ScopeDenial:
    """Decide the scope for an identity; shared by every entry point.

    ``user_id`` is None when no user is authenticated. ``static_token`` says
    whether the request carried the static API token (only consulted then).
    """
    if not isinstance(user_id, str) or not user_id:
        return ORG_REQUIRED if static_token else AUTH_REQUIRED
    try:
        account = current_account(user_id, user_store)
    except MembershipLookupError as exc:
        logger.warning("Org scope refused, account lookup failed: %s", exc)
        return ACCOUNT_CHECK_UNAVAILABLE
    if account is None:
        return AUTH_REQUIRED
    if not account.org_id:
        return ORG_REQUIRED
    role = account.role if isinstance(account.role, str) and account.role else "member"
    return OrgScope(org_id=account.org_id, user_id=user_id, role=role)


def carries_static_api_token(headers: Any) -> bool:
    """Whether the Authorization header holds the configured static API token.

    Tokens signed with the static token (``AuthConfig.generate_token``) count
    too: the server's token gate admits both without identifying a user.
    """
    token = _bearer_token(headers)
    if not token:
        return False

    config = get_server_bindings().auth_config()
    api_token = getattr(config, "api_token", None)
    if not isinstance(api_token, str) or not api_token:
        return False
    if hmac.compare_digest(token.encode("utf-8"), api_token.encode("utf-8")):
        return True
    return config.validate_token(token) is True


def require_org_scope(
    handler: Any, user_store: Any | None = None
) -> tuple[OrgScope, None] | tuple[None, HandlerResult]:
    """Legacy-handler entry point: ``(scope, None)`` or ``(None, error_result)``.

    ``handler`` is the HTTP request handler. ``user_store`` holds the
    accounts and defaults to ``handler.user_store`` when present.
    """
    from aragora.billing.jwt_auth import extract_user_from_request

    if user_store is None:
        user_store = getattr(handler, "user_store", None)
    user = extract_user_from_request(handler, user_store)
    authenticated = bool(getattr(user, "is_authenticated", False))
    outcome = resolve_org_scope(
        user_id=getattr(user, "user_id", None) if authenticated else None,
        static_token=(
            not authenticated and carries_static_api_token(getattr(handler, "headers", None))
        ),
        user_store=user_store,
    )
    if isinstance(outcome, OrgScope):
        return outcome, None
    return None, _denial_result(outcome)


async def require_org_scope_fastapi(request: Request) -> OrgScope:
    """FastAPI dependency with the same semantics as :func:`require_org_scope`.

    Identity comes from the server's FastAPI auth context (see
    :mod:`aragora.tenancy.server_bindings`). Denials are raised as ``APIError``
    so the app's exception handler renders the same ``{"error", "code"}`` body
    as the legacy helper.
    """
    bindings = get_server_bindings()
    auth = await bindings.get_auth_context(request)
    user_id = auth.user_id if auth.user_id != _ANONYMOUS_USER_ID else None
    context = getattr(request.app.state, "context", None) or {}
    # Off the event loop: the lookup is synchronous on both storage backends.
    outcome = await asyncio.to_thread(
        resolve_org_scope,
        user_id=user_id,
        static_token=user_id is None and carries_static_api_token(request.headers),
        user_store=context.get("user_store"),
    )
    if isinstance(outcome, ScopeDenial):
        raise bindings.api_error(outcome.message, status_code=outcome.status, code=outcome.code)
    return outcome


def not_found_body(resource: str = "Record") -> dict[str, str]:
    """The not-found body; deliberately carries no record id, owner or content."""
    return {"error": f"{resource} not found", "code": NOT_FOUND_CODE}


def record_not_found(resource: str = "Record") -> HandlerResult:
    """Legacy 404 for a missing, other-org or unknown-owner record."""
    return get_server_bindings().json_response(not_found_body(resource), status=404)


def record_not_found_error(resource: str = "Record") -> APIError:
    """FastAPI 404 (to ``raise``) for a missing, other-org or unknown-owner record."""
    body = not_found_body(resource)
    return get_server_bindings().api_error(body["error"], status_code=404, code=body["code"])


def _denial_result(denial: ScopeDenial) -> HandlerResult:
    return get_server_bindings().json_response(denial.body(), status=denial.status)


def _bearer_token(headers: Any) -> str | None:
    if headers is None or not hasattr(headers, "get"):
        return None
    value = headers.get("Authorization", "")
    if not isinstance(value, str) or not value.startswith("Bearer "):
        return None
    return value[7:] or None


__all__ = [
    "ACCOUNT_CHECK_UNAVAILABLE",
    "ACCOUNT_CHECK_UNAVAILABLE_CODE",
    "AUTH_REQUIRED",
    "AUTH_REQUIRED_CODE",
    "NOT_FOUND_CODE",
    "ORG_REQUIRED",
    "ORG_REQUIRED_CODE",
    "OrgScope",
    "ScopeDenial",
    "carries_static_api_token",
    "not_found_body",
    "record_not_found",
    "record_not_found_error",
    "record_visible",
    "require_org_scope",
    "require_org_scope_fastapi",
    "resolve_org_scope",
]
