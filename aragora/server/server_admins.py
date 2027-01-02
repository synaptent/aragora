"""Who may use the pages that cover the whole server.

Organization roles say what someone may do inside their own organization, and
anyone who registers an organization owns it. Pages that show or change the
whole server, its other accounts or its own code therefore need an account
named in ``ARAGORA_SERVER_ADMIN_USER_IDS`` on the server itself. With the
setting empty, nobody can use those pages over HTTP.

Run ``python -m aragora.cli.server_admin <email>`` on the server to look up
an account and print the setting that names it.
"""

from __future__ import annotations

import logging
import os
import re
import sqlite3
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

from aragora.storage.connection_factory import _STORE_INIT_ERROR_TYPES

logger = logging.getLogger(__name__)

# Any other error still ends the request, as a 500.
ACCOUNT_STORE_ERRORS = _STORE_INIT_ERROR_TYPES + (sqlite3.Error, AttributeError, LookupError)

SERVER_ADMIN_SETTING = "ARAGORA_SERVER_ADMIN_USER_IDS"
HOW_TO_ADD_SERVER_ADMIN = (
    "Whoever runs this server can add one: run `python -m aragora.cli.server_admin <email>` "
    "on it, then restart it with the setting that command prints."
)

_VERSION_SEGMENT = re.compile(r"v\d+")

_SERVER_WIDE_FAMILIES = frozenset(
    """
    admin backup backups circuit-breakers coordination debug deploy diagnostics dr feature-flags
    federation feedback-hub metrics moderation monitoring nomic observability queue ralph
    review-queue self-improve slo slos system-intelligence tenants training
    """.split()
)
_SERVER_WIDE_PAGES = (
    "analytics/endpoints",
    "auth/oauth/diagnostics",
    "auth/sessions/health",
    "auth/sessions/sweep",
    "auth/stats",
    "autonomous/improve",
    "autonomous/monitoring",
    "compliance/audit-events",
    "compliance/audit-log",
    "compliance/rbac-coverage",
    "feedback/nps/summary",
    "gateway/config",
    "health/database",
    "health/slow-debates",
    "health/workers/all",
    "playground/landing/events/summary",
    "playground/landing/feedback",
    "rbac/assignments",
    "rbac/roles",
    "scheduler/status",
    "system/maintenance",
)
# Browsers report crashes and visitors send feedback without an account.
_OPEN_OPERATIONS = frozenset(
    {
        ("POST", "observability/crashes"),
        ("POST", "playground/landing/feedback"),
    }
)


def is_server_wide_path(path: str, method: str) -> bool:
    """Return True when the page covers the whole server rather than one organization."""
    segments = [segment for segment in path.split("?", 1)[0].split("/") if segment]
    if not segments or segments[0] != "api":
        return False
    segments = segments[1:]
    # Routing drops one version and some handlers drop another, so drop them all.
    while segments and _VERSION_SEGMENT.fullmatch(segments[0]):
        segments = segments[1:]
    if not segments:
        return False
    page = "/".join(segments)
    method = method.upper()
    if (method, page) in _OPEN_OPERATIONS:
        return False
    if method == "GET" and segments[:2] == ["rbac", "roles"]:
        return False  # Members' settings pages list what each role may do.
    return segments[0] in _SERVER_WIDE_FAMILIES or any(
        page == prefix or page.startswith(f"{prefix}/") for prefix in _SERVER_WIDE_PAGES
    )


def _configured_entries() -> list[str]:
    entries = os.environ.get(SERVER_ADMIN_SETTING, "").split(",")
    return [entry.strip() for entry in entries if entry.strip()]


def server_admin_ids() -> frozenset[str]:
    """Return the user ids named in the server setting.

    Email addresses don't count: nothing proves who registered an address.
    """
    return frozenset(entry for entry in _configured_entries() if "@" not in entry)


def is_server_admin(user_id: str | None) -> bool:
    """Return True when the server setting names this user id."""
    return bool(user_id) and user_id in server_admin_ids()


def log_server_admins() -> None:
    """Say at startup who can use the server-wide pages, and how to change it."""
    if any("@" in entry for entry in _configured_entries()):
        logger.warning(
            "%s takes user ids, so the email addresses in it are ignored. %s",
            SERVER_ADMIN_SETTING,
            HOW_TO_ADD_SERVER_ADMIN,
        )
    count = len(server_admin_ids())
    if count:
        logger.info("Server administrators named in %s: %d", SERVER_ADMIN_SETTING, count)
    else:
        logger.warning(
            "No server administrator is set, so the server-wide pages (admin, backups, "
            "feature flags and similar) refuse everyone. %s",
            HOW_TO_ADD_SERVER_ADMIN,
        )


@dataclass(frozen=True)
class ServerAdminCheck:
    """The administrator making the request, or the reason for refusing it."""

    user: Any = None
    status: int = 200
    code: str = ""
    error: str = ""

    @property
    def allowed(self) -> bool:
        return self.user is not None


def check_server_admin(request: Any, user_store: Any) -> ServerAdminCheck:
    """Check that the request comes from a current account named as a server administrator."""
    unavailable = ServerAdminCheck(
        status=503,
        code="server_admin_check_unavailable",
        error="Accounts can't be read right now, so this page is unavailable.",
    )
    signed_out = ServerAdminCheck(
        status=401,
        code="auth_required",
        error="Sign in as a server administrator to use this page.",
    )
    header = request.headers.get("Authorization", "")
    if not isinstance(header, str) or not header.startswith("Bearer "):
        return signed_out
    if user_store is None:
        return unavailable
    try:
        user = _signed_in_user(request, header[len("Bearer ") :], user_store)
        if user is None:
            return signed_out
        if not is_server_admin(user.id):
            return ServerAdminCheck(
                status=403,
                code="server_admin_required",
                error=f"Only a server administrator can use this page. {HOW_TO_ADD_SERVER_ADMIN}",
            )
        mfa_error = _mfa_error(user)
    except ACCOUNT_STORE_ERRORS as e:
        logger.warning("Server administrator check failed: %s", type(e).__name__)
        return unavailable
    if mfa_error:
        return ServerAdminCheck(status=403, code="ADMIN_MFA_REQUIRED", error=mfa_error)
    return ServerAdminCheck(user=user)


def _signed_in_user(request: Any, token: str, user_store: Any) -> Any | None:
    """Return the caller's stored, active account, or None."""
    from aragora.billing.jwt_auth import extract_user_from_request, validate_access_token

    if token.startswith("ara_"):
        caller = extract_user_from_request(request, user_store)
        user_id = caller.user_id if caller.authenticated else None
    else:
        # With the store, a session ended by "log out everywhere" is refused too.
        payload = validate_access_token(token, user_store=user_store)
        user_id = payload.user_id if payload else None
    user = user_store.get_user_by_id(user_id) if user_id else None
    return user if user is not None and user.is_active else None


def _mfa_error(user: Any) -> str | None:
    """Apply the administrator two-step sign-in policy, whatever the account's role."""
    from aragora.auth.mfa_enforcement import (
        MFAEnforcementMiddleware,
        MFAEnforcementPolicy,
        mfa_status_from_user,
    )
    from aragora.config.settings import get_settings

    security = get_settings().security
    policy = MFAEnforcementPolicy(
        enabled=security.admin_mfa_required,
        grace_period_hours=security.admin_mfa_grace_period_days * 24,
    )
    decision = MFAEnforcementMiddleware(policy).enforce(
        SimpleNamespace(user_id=user.id, roles={"owner"}),
        mfa_status=mfa_status_from_user(user.id, user),
    )
    return None if decision.allowed else decision.reason
