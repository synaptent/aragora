"""
FastAPI Authentication & RBAC Dependencies.

Provides dependency injection for auth context extraction and
permission checking, mirroring the legacy handler auth system.

Usage:
    from aragora.server.fastapi.dependencies.auth import (
        get_auth_context,
        require_authenticated,
        require_permission,
    )

    # Optional auth (returns anonymous context if no token)
    @router.get("/public")
    async def public_endpoint(auth: AuthorizationContext = Depends(get_auth_context)):
        ...

    # Required auth (returns 401 if not authenticated)
    @router.get("/private")
    async def private_endpoint(auth: AuthorizationContext = Depends(require_authenticated)):
        ...

    # Required permission (returns 401/403 as appropriate)
    @router.post("/admin")
    async def admin_endpoint(auth: AuthorizationContext = Depends(require_permission("admin:write"))):
        ...
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import Depends, HTTPException, Request

from aragora.rbac.models import AuthorizationContext
from aragora.server.server_admins import check_server_admin

logger = logging.getLogger(__name__)


async def get_auth_context(request: Request) -> AuthorizationContext:
    """Extract authentication context from the request.

    Returns an AuthorizationContext (possibly anonymous) based on the
    Authorization header. Never raises - returns anonymous context on failure.

    Args:
        request: FastAPI request object.

    Returns:
        AuthorizationContext with user info or anonymous context.
    """
    from aragora.server.handlers.utils.auth import (
        get_auth_context as _extract_auth,
    )

    approved = getattr(request.state, "server_admin", None)
    if isinstance(approved, AuthorizationContext):
        return approved

    try:
        return await _extract_auth(request, require_auth=False)
    except (ValueError, TypeError, KeyError, RuntimeError, AttributeError) as e:
        logger.debug("Auth context extraction failed: %s", e)
        return AuthorizationContext(
            user_id="anonymous",
            org_id=None,
            workspace_id=None,
            roles=set(),
            permissions=set(),
        )


async def require_authenticated(
    auth: AuthorizationContext = Depends(get_auth_context),
) -> AuthorizationContext:
    """Require an authenticated user.

    Raises 401 if the request is not authenticated.

    Returns:
        AuthorizationContext for the authenticated user.
    """
    if auth.user_id == "anonymous":
        raise HTTPException(
            status_code=401,
            detail="Authentication required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return auth


def require_server_admin(request: Request) -> AuthorizationContext:
    """Require an account named as a server administrator.

    For routes that cover the whole server. The permission checks on those
    routes then see this context. It uses a role of its own, so a cached
    permission decision never applies to the account's ordinary requests.
    """
    from aragora.server.handlers.utils.auth import _get_global_user_store

    context = getattr(request.app.state, "context", None) or {}
    check = check_server_admin(request, context.get("user_store") or _get_global_user_store())
    if not check.allowed:
        raise HTTPException(
            status_code=check.status,
            detail=check.error,
            headers={"WWW-Authenticate": "Bearer"} if check.status == 401 else None,
        )
    request.state.server_admin = AuthorizationContext(
        user_id=check.user.id,
        user_email=check.user.email,
        org_id=check.user.org_id,
        workspace_id=request.headers.get("X-Workspace-ID"),
        roles={"server_admin"},
        permissions={"*"},
    )
    return request.state.server_admin


def require_permission(permission: str) -> Any:
    """Create a dependency that requires a specific RBAC permission.

    Args:
        permission: Permission string (e.g., "debates:create", "admin:write").

    Returns:
        FastAPI dependency function that validates the permission.

    Usage:
        @router.post("/decisions")
        async def create(auth = Depends(require_permission("debates:create"))):
            ...
    """

    async def _check_permission(
        auth: AuthorizationContext = Depends(require_authenticated),
    ) -> AuthorizationContext:
        if not auth.has_permission(permission):
            # Try the RBAC checker for role-based resolution
            try:
                from aragora.rbac.checker import get_permission_checker

                checker = get_permission_checker()
                if checker:
                    decision = checker.check_permission(auth, permission)
                    if decision.allowed:
                        return auth
            except (ValueError, RuntimeError, ImportError, AttributeError) as e:
                logger.debug("RBAC checker error: %s", e)

            raise HTTPException(
                status_code=403,
                detail=f"Permission denied: {permission}",
            )
        return auth

    return _check_permission
