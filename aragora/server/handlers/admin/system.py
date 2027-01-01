"""
System and utility endpoint handlers.

Endpoints:
- GET /api/debug/test - Debug test endpoint
- GET /api/history/cycles - Get cycle history
- GET /api/history/events - Get event history
- GET /api/history/debates - Get debate history
- GET /api/history/summary - Get history summary
- GET /api/system/maintenance?task=<task> - Run database maintenance
- GET /api/auth/stats - Get authentication statistics
- GET /api/circuit-breakers - Circuit breaker metrics

Note: Health, nomic, docs, metrics, and token-revocation endpoints are
handled by dedicated handlers:
- HealthHandler: /healthz, /readyz, /api/health/*
- NomicHandler: /api/nomic/*, /api/modes
- DocsHandler: /api/openapi*, /api/docs*, /api/redoc*, /api/postman.json
- MetricsHandler (aragora/server/handlers/metrics/handler.py): /metrics
  (public Prometheus scrape target, optional ARAGORA_METRICS_TOKEN gate —
  see docs/operations/PRODUCTION_RUNBOOK.md)
- AuthHandler (aragora/server/handlers/auth/handler.py): POST /api/auth/revoke
  (canonical token-revocation contract: session.revoke permission, see
  aragora/rbac/middleware.py and aragora/server/openapi/endpoints/auth.py)
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)
from aragora.billing.jwt_auth import extract_user_from_request
from aragora.exceptions import DatabaseError, StorageError

from ..base import (
    SAFE_ID_PATTERN,
    BaseHandler,
    HandlerResult,
    error_response,
    get_clamped_int_param,
    get_string_param,
    handle_errors,
    json_response,
    safe_error_message,
    ttl_cache,
    validate_path_segment,
)
from ..utils.rate_limit import rate_limit
from aragora.rbac.decorators import require_permission
from aragora.server.versioning.compat import strip_version_prefix

# Cache TTLs for system endpoints (in seconds)
CACHE_TTL_HISTORY = 60  # History queries

# Permission required for history endpoints (sensitive debate data)
# Uses introspection.export_history permission from RBAC defaults
HISTORY_PERMISSION = "introspection:export_history"


class SystemHandler(BaseHandler):
    """Handler for system-related endpoints."""

    def __init__(self, ctx: dict | None = None):
        """Initialize handler with optional context."""
        self.ctx = ctx or {}

    ROUTES = [
        # Debug endpoint
        "/api/debug/test",
        # History endpoints
        "/api/history/cycles",
        "/api/history/events",
        "/api/history/debates",
        "/api/history/summary",
        # System maintenance
        "/api/system/maintenance",
        # Auth stats
        "/api/auth/stats",
        # NOTE: /api/auth/revoke is owned by AuthHandler (session.revoke
        # contract). SystemHandler's legacy admin-gated claim was removed —
        # it shadowed AuthHandler via first-wins route registration.
        # Resilience monitoring
        "/api/circuit-breakers",
        # NOTE: /metrics is owned by MetricsHandler (public Prometheus scrape
        # target with optional ARAGORA_METRICS_TOKEN). SystemHandler's
        # RBAC-gated claim broke anonymous scrapes (PermissionDeniedError).
        # Diagnostics
        "/api/v1/diagnostics/handlers",
    ]

    # History endpoints require authentication (can expose debate data)
    HISTORY_ENDPOINTS = [
        "/api/history/cycles",
        "/api/history/events",
        "/api/history/debates",
        "/api/history/summary",
    ]

    # History endpoint configuration: path -> (method_name, default_limit, max_limit)
    _HISTORY_CONFIG: dict[str, tuple[str, int, int]] = {
        "/api/history/cycles": ("_get_history_cycles", 50, 200),
        "/api/history/events": ("_get_history_events", 100, 500),
        "/api/history/debates": ("_get_history_debates", 50, 200),
        "/api/history/summary": ("_get_history_summary", 0, 0),  # No limit param
    }

    def can_handle(self, path: str) -> bool:
        """Check if this handler can process the given path."""
        path = strip_version_prefix(path)
        return path in self.ROUTES

    def _check_history_auth(self, handler: Any) -> HandlerResult | None:
        """Check authentication for history endpoints.

        History endpoints can expose sensitive debate data and require
        authentication when auth is enabled.

        Returns:
            None if auth passes or is disabled, HandlerResult with 401 if auth fails.
        """
        from aragora.server.auth import auth_config

        # If auth is disabled globally, allow access
        if not auth_config.enabled:
            return None

        # Try JWT/API key auth first
        user_store = getattr(self.__class__, "user_store", None)
        if user_store is None:
            user_store = self.ctx.get("user_store")

        user_ctx = extract_user_from_request(handler, user_store)
        if user_ctx.is_authenticated:
            return None

        # Fall back to legacy API token
        if auth_config.api_token:
            auth_header = (
                handler.headers.get("Authorization", "") if hasattr(handler, "headers") else ""
            )
            token = auth_header[7:] if auth_header.startswith("Bearer ") else None
            if token and auth_config.validate_token(token):
                return None

        return error_response("Authentication required for history endpoints", 401)

    def handle(self, path: str, query_params: dict[str, Any], handler: Any) -> HandlerResult | None:
        """Route system requests to appropriate methods.

        Uses dispatch tables to reduce cyclomatic complexity.
        Note: Health, nomic, and docs endpoints are now handled by dedicated handlers.
        """
        path = strip_version_prefix(path)
        # Simple routes with no parameters
        # All routes now pass handler for RBAC permission checks
        simple_routes = {
            "/api/debug/test": lambda: self._handle_debug_test(handler),
            "/api/auth/stats": lambda: self._get_auth_stats(handler),
            "/api/circuit-breakers": lambda: self._get_circuit_breaker_metrics(handler),
            "/api/v1/diagnostics/handlers": lambda: self._get_handler_diagnostics(handler),
        }

        if path in simple_routes:
            return simple_routes[path]()

        # System maintenance (requires admin:system permission)
        if path == "/api/system/maintenance":
            return self._handle_maintenance(query_params, handler)

        # History endpoints (require auth)
        if path in self._HISTORY_CONFIG:
            return self._handle_history_endpoint(path, query_params, handler)

        return None

    def handle_post(
        self, path: str, query_params: dict[str, Any], handler: Any
    ) -> HandlerResult | None:
        """Keep OpenAPI placeholder inference without claiming POST routes."""
        return None

    # OpenAPI-only compatibility map for legacy placeholder POST surfaces.
    # Runtime dispatch still goes through ROUTES + handle(); handle_post is a
    # deliberate no-op and must not reclaim removed POST route ownership.
    _ROUTE_MAP: dict[str, Any] = {
        "POST /api/auth/stats": handle,
        "POST /api/circuit-breakers": handle,
        "POST /api/debug/test": handle,
        "POST /api/v1/diagnostics/handlers": handle,
    }

    @require_permission("admin:debug")
    def _handle_debug_test(self, handler: Any = None, user: Any = None) -> HandlerResult:
        """Handle debug test endpoint.

        Requires admin:debug permission.
        """
        method = getattr(handler, "command", "GET") if handler else "GET"
        return json_response({"status": "ok", "method": method, "message": "Modular handler works"})

    @require_permission("admin:system")
    def _handle_maintenance(
        self, query_params: dict[str, Any], handler: Any = None, user: Any = None
    ) -> HandlerResult:
        """Handle system maintenance endpoint.

        Requires admin:system permission.
        """
        task = get_string_param(query_params, "task", "status")
        valid_tasks = ("status", "vacuum", "analyze", "checkpoint", "full")
        if task not in valid_tasks:
            return error_response(f"Invalid task. Use: {', '.join(valid_tasks)}", 400)
        return self._run_maintenance(task)

    @require_permission(HISTORY_PERMISSION)
    def _handle_history_endpoint(
        self, path: str, query_params: dict[str, Any], handler: Any, user: Any = None
    ) -> HandlerResult:
        """Handle history endpoints with common auth and validation pattern.

        Requires authentication and history:read permission (RBAC).
        """
        # Require auth for history endpoints (legacy check, decorator handles RBAC)
        auth_error = self._check_history_auth(handler)
        if auth_error:
            return auth_error

        # Validate loop_id parameter
        loop_id = get_string_param(query_params, "loop_id")
        if loop_id:
            is_valid, err = validate_path_segment(loop_id, "loop_id", SAFE_ID_PATTERN)
            if not is_valid:
                return error_response(err, 400)

        # Get config for this endpoint
        method_name, default_limit, max_limit = self._HISTORY_CONFIG[path]
        method = getattr(self, method_name)

        # Summary endpoint doesn't use limit
        if max_limit == 0:
            return method(handler, loop_id)

        limit = get_clamped_int_param(query_params, "limit", default_limit, 1, max_limit)
        return method(handler, loop_id, limit)

    def _load_filtered_json(
        self, file_path: Path, loop_id: str | None = None, limit: int = 100
    ) -> list:
        """Load JSON file with optional filtering and early termination.

        Filters during load to avoid loading entire large datasets when
        only a subset is needed.

        Args:
            file_path: Path to JSON file
            loop_id: Optional loop_id filter
            limit: Maximum items to return

        Returns:
            List of matching items, limited to `limit` entries

        Raises:
            json.JSONDecodeError: If file contains invalid JSON
            OSError: If file cannot be read
        """
        if not file_path.exists():
            return []

        with open(file_path) as f:
            data = json.load(f)

        if loop_id:
            # Filter with early termination
            filtered = []
            for item in data:
                if item.get("loop_id") == loop_id:
                    filtered.append(item)
                    if len(filtered) >= limit:
                        break
            return filtered
        else:
            return data[:limit]

    @rate_limit(requests_per_minute=30, limiter_name="history_cycles")
    @ttl_cache(ttl_seconds=CACHE_TTL_HISTORY, key_prefix="history_cycles", skip_first=True)
    @handle_errors("get cycles")
    def _get_history_cycles(self, handler: Any, loop_id: str | None, limit: int) -> HandlerResult:
        """Get cycle history from Supabase or local storage."""
        nomic_dir = self.get_nomic_dir()
        if nomic_dir:
            cycles_file = nomic_dir / "cycles.json"
            cycles = self._load_filtered_json(cycles_file, loop_id, limit)
            return json_response({"cycles": cycles})

        return json_response({"cycles": []})

    @rate_limit(requests_per_minute=30, limiter_name="history_events")
    @ttl_cache(ttl_seconds=CACHE_TTL_HISTORY, key_prefix="history_events", skip_first=True)
    @handle_errors("get events")
    def _get_history_events(self, handler: Any, loop_id: str | None, limit: int) -> HandlerResult:
        """Get event history."""
        nomic_dir = self.get_nomic_dir()
        if nomic_dir:
            events_file = nomic_dir / "events.json"
            events = self._load_filtered_json(events_file, loop_id, limit)
            return json_response({"events": events})

        return json_response({"events": []})

    def _caller_org_id(self, handler: Any) -> str | None:
        user = self.get_current_user(handler)
        return (user.org_id if user else None) or None

    @staticmethod
    def _recent_debates(storage: Any, org_id: str | None, limit: int) -> list[Any]:
        """The org's debates or, without an org, public debates and those recorded without one."""
        if org_id:
            return storage.list_recent(limit=limit, org_id=org_id)
        return storage.list_readable(limit=limit)

    @rate_limit(requests_per_minute=20, limiter_name="history_debates")
    def _get_history_debates(self, handler: Any, loop_id: str | None, limit: int) -> HandlerResult:
        """Get the caller's debate history."""
        return self._history_debates_for(self._caller_org_id(handler), loop_id, limit)

    @ttl_cache(ttl_seconds=CACHE_TTL_HISTORY, key_prefix="history_debates", skip_first=True)
    @handle_errors("get debates")
    def _history_debates_for(
        self, org_id: str | None, loop_id: str | None, limit: int
    ) -> HandlerResult:
        storage = self.get_storage()
        if not storage:
            return json_response({"debates": []})

        # When filtering, fetch more to account for non-matching items
        fetch_limit = limit * 3 if loop_id else limit
        debate_metadata = self._recent_debates(storage, org_id, fetch_limit)

        if loop_id:
            # Filter with early termination
            debates: list[dict[str, Any]] = []
            for d in debate_metadata:
                item = vars(d)
                if item.get("loop_id") == loop_id:
                    debates.append(item)
                    if len(debates) >= limit:
                        break
        else:
            debates = [vars(d) for d in debate_metadata[:limit]]

        return json_response({"debates": debates})

    @rate_limit(requests_per_minute=30, limiter_name="history_summary")
    def _get_history_summary(self, handler: Any, loop_id: str | None) -> HandlerResult:
        """Get history summary statistics for the caller's debates."""
        return self._history_summary_for(self._caller_org_id(handler))

    @ttl_cache(ttl_seconds=CACHE_TTL_HISTORY, key_prefix="history_summary", skip_first=True)
    def _history_summary_for(self, org_id: str | None) -> HandlerResult:
        storage = self.get_storage()
        elo = self.get_elo_system()

        summary = {
            "total_debates": 0,
            "total_agents": 0,
            "total_matches": 0,
        }

        try:
            if storage:
                debates = self._recent_debates(storage, org_id, 1000)
                summary["total_debates"] = len(debates)

            if elo:
                rankings = elo.get_leaderboard(limit=100)
                summary["total_agents"] = len(rankings)

            return json_response(summary)
        except (StorageError, DatabaseError) as e:
            logger.error("Database error getting history summary: %s: %s", type(e).__name__, e)
            return error_response("Database error retrieving history summary", 500)
        except (KeyError, ValueError, TypeError, AttributeError, OSError) as e:
            logger.error("Failed to get history summary: %s", e, exc_info=True)
            return error_response(safe_error_message(e, "get summary"), 500)

    def _run_maintenance(self, task: str) -> HandlerResult:
        """Run database maintenance tasks.

        Args:
            task: One of 'status', 'vacuum', 'analyze', 'checkpoint', 'full'

        Returns:
            Maintenance results including affected databases and stats.
        """
        nomic_dir = self.get_nomic_dir()
        if not nomic_dir:
            return error_response("Nomic directory not configured", 503)

        try:
            from aragora.maintenance import DatabaseMaintenance

            maintenance = DatabaseMaintenance(nomic_dir)
            result: dict[str, Any] = {"task": task}

            if task == "status":
                result["stats"] = maintenance.get_stats()

            elif task == "checkpoint":
                result["checkpoint"] = maintenance.checkpoint_all_wal()
                result["stats"] = maintenance.get_stats()

            elif task == "analyze":
                result["analyze"] = maintenance.analyze_all()
                result["stats"] = maintenance.get_stats()

            elif task == "vacuum":
                result["vacuum"] = maintenance.vacuum_all()
                result["stats"] = maintenance.get_stats()

            elif task == "full":
                # Run all maintenance tasks
                result["checkpoint"] = maintenance.checkpoint_all_wal()
                result["analyze"] = maintenance.analyze_all()
                result["vacuum"] = maintenance.vacuum_all()
                result["stats"] = maintenance.get_stats()

            return json_response(result)

        except ImportError:
            return error_response("Maintenance module not available", 503)
        except (StorageError, DatabaseError) as e:
            logger.error(
                "Database error during maintenance '%s': %s: %s", task, type(e).__name__, e
            )
            return error_response(f"Database error during maintenance task '{task}'", 500)
        except OSError as e:
            logger.error("Filesystem error during maintenance '%s': %s", task, e)
            return error_response(f"Filesystem error during maintenance task '{task}'", 500)
        except (ValueError, KeyError, TypeError, RuntimeError, OSError) as e:
            logger.exception("Maintenance task '%s' failed: %s", task, e)
            return error_response(safe_error_message(e, "maintenance"), 500)

    @require_permission("admin:security")
    def _get_auth_stats(self, handler: Any = None, user: Any = None) -> HandlerResult:
        """Get authentication and rate limiting statistics.

        Requires admin:security permission.

        Returns:
            enabled: Whether auth is enabled
            rate_limit_stats: Current rate limiting counters
            revoked_tokens: Number of revoked tokens being tracked
        """
        from aragora.server.auth import auth_config

        stats = auth_config.get_rate_limit_stats()

        return json_response(
            {
                "enabled": auth_config.enabled,
                "rate_limit_per_minute": auth_config.rate_limit_per_minute,
                "ip_rate_limit_per_minute": auth_config.ip_rate_limit_per_minute,
                "token_ttl_seconds": auth_config.token_ttl,
                "stats": stats,
            }
        )

    @require_permission("monitoring:resilience")
    def _get_circuit_breaker_metrics(self, handler: Any = None, user: Any = None) -> HandlerResult:
        """Get circuit breaker metrics for monitoring.

        Requires monitoring:resilience permission.

        Returns comprehensive metrics for all registered circuit breakers:
        - summary: Aggregate counts (total, open, closed, half-open)
        - circuit_breakers: Per-circuit-breaker details with timing info
        - health: Overall health status and warnings for cascading failure detection

        Health status values:
        - healthy: All circuits closed
        - degraded: 1-2 circuits open
        - critical: 3+ circuits open (potential cascading failure)

        Returns:
            JSON metrics suitable for Prometheus/Grafana integration
        """
        try:
            from aragora.resilience import get_circuit_breaker_metrics

            metrics = get_circuit_breaker_metrics()
            return json_response(metrics)
        except ImportError:
            return error_response("Resilience module not available", 503)
        except (RuntimeError, ValueError, TypeError, AttributeError) as e:
            logger.exception("Circuit breaker metrics failed: %s", e)
            return error_response(safe_error_message(e, "circuit breaker metrics"), 500)

    @require_permission("admin:diagnostics")
    @rate_limit(requests_per_minute=10, limiter_name="diagnostics_handlers")
    def _get_handler_diagnostics(self, handler: Any = None, user: Any = None) -> HandlerResult:
        """Get handler registration diagnostics for debugging routing issues.

        Requires admin:diagnostics permission.

        Returns information about registered handlers:
        - handlers_count: Total registered handlers
        - loaded_count: Successfully loaded handlers
        - oauth_handler: OAuth-specific status check
        - handlers: List of all handlers with their routes

        Useful for debugging "Static directory not configured" and similar
        routing errors in production.
        """
        try:
            from aragora.server.handler_registry import HANDLER_REGISTRY

            handlers_info: list[dict[str, Any]] = []
            for attr_name, handler_class in HANDLER_REGISTRY:
                if handler_class is None:
                    handlers_info.append(
                        {
                            "name": attr_name,
                            "status": "not_loaded",
                            "routes": [],
                        }
                    )
                    continue

                routes = getattr(handler_class, "ROUTES", [])
                handlers_info.append(
                    {
                        "name": attr_name,
                        "status": "loaded",
                        "class": handler_class.__name__,
                        "routes_count": len(routes),
                        "sample_routes": routes[:5] if routes else [],
                    }
                )

            # Check OAuth handler specifically (common source of issues)
            oauth_handler_class = next(
                (h for n, h in HANDLER_REGISTRY if "_oauth_handler" in n.lower()), None
            )
            oauth_status: dict[str, Any] = {
                "registered": oauth_handler_class is not None,
                "can_handle_google_callback": False,
            }
            if oauth_handler_class:
                try:
                    instance = oauth_handler_class(self.ctx)
                    oauth_status["can_handle_google_callback"] = instance.can_handle(
                        "/api/auth/oauth/google/callback"
                    )
                    oauth_status["class"] = oauth_handler_class.__name__
                except (TypeError, ValueError, KeyError, AttributeError, RuntimeError) as e:
                    logger.warning("OAuth handler init failed: %s", e)
                    oauth_status["error"] = "OAuth handler initialization failed"

            return json_response(
                {
                    "handlers_count": len(handlers_info),
                    "loaded_count": sum(1 for h in handlers_info if h["status"] == "loaded"),
                    "oauth_handler": oauth_status,
                    "handlers": handlers_info,
                }
            )
        except ImportError as e:
            logger.warning("Handler error: %s", e)
            return error_response("Service temporarily unavailable", 503)
        except (TypeError, ValueError, KeyError, AttributeError, RuntimeError) as e:
            logger.exception("Handler diagnostics failed: %s", e)
            return error_response(safe_error_message(e, "handler diagnostics"), 500)
