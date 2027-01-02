"""FastAPI dependency injection modules for auth, RBAC, and shared resources."""

from .auth import get_auth_context, require_authenticated, require_permission, require_server_admin

__all__ = [
    "get_auth_context",
    "require_authenticated",
    "require_permission",
    "require_server_admin",
]
