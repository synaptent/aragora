"""
Health Check Endpoints.

Provides Kubernetes-compatible health endpoints:
- /healthz - Basic health check
- /livez - Liveness probe (no dependency checks)
- /readyz - Readiness probe
- /api/v2/health - Detailed health status
"""

from __future__ import annotations

import json
import logging
import os
import platform
import time
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from aragora.server.fastapi.dependencies.auth import require_server_admin
from aragora.server.handlers.admin.health import HealthHandler, readiness_probe_fast

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Health"])

# Track server start time
_start_time = time.time()


def _get_uptime() -> str:
    """Get server uptime as human-readable string."""
    uptime_seconds = int(time.time() - _start_time)
    days, remainder = divmod(uptime_seconds, 86400)
    hours, remainder = divmod(remainder, 3600)
    minutes, seconds = divmod(remainder, 60)

    parts = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if minutes:
        parts.append(f"{minutes}m")
    parts.append(f"{seconds}s")

    return " ".join(parts)


@router.get("/healthz", include_in_schema=False)
async def healthz() -> dict[str, str]:
    """
    Kubernetes liveness probe.

    Returns 200 if the server is running.
    """
    return {"status": "ok"}


@router.get("/livez", include_in_schema=False)
async def livez() -> dict[str, str]:
    """
    Kubernetes liveness probe (strict).

    Returns 200 immediately with no dependency checks.
    Proves the process is responding to HTTP requests.
    """
    return {"status": "alive"}


@router.get("/readyz", include_in_schema=False)
async def readyz(request: Request) -> JSONResponse:
    """
    Kubernetes readiness probe.

    Returns 200 if the server is ready to accept traffic.
    Checks that essential subsystems are initialized.
    """
    ctx = getattr(request.app.state, "context", None) or {}
    health_handler = HealthHandler(ctx)
    result = readiness_probe_fast(health_handler)
    payload = json.loads(result.body.decode("utf-8")) if result.body else {}
    return JSONResponse(
        content=payload,
        status_code=result.status_code,
        headers=result.headers or {},
    )


@router.get("/api/v2/health")
async def health_detailed(request: Request) -> dict[str, Any]:
    """
    Detailed health status.

    Returns comprehensive health information including:
    - Server status
    - Subsystem health
    - Uptime and version info
    """
    ctx = getattr(request.app.state, "context", {})

    subsystems: dict[str, dict[str, Any]] = {}

    # Check storage
    storage = ctx.get("storage")
    if storage:
        try:
            count = storage.count_debates() if hasattr(storage, "count_debates") else 0
            subsystems["storage"] = {
                "status": "healthy",
                "debates_count": count,
            }
        except (OSError, RuntimeError, ValueError, ConnectionError) as e:
            logger.warning("Storage health check failed: %s", e)
            subsystems["storage"] = {"status": "unhealthy", "error": "Storage health check failed"}
    else:
        subsystems["storage"] = {"status": "not_initialized"}

    # Check ELO system
    elo = ctx.get("elo_system")
    if elo:
        subsystems["elo_system"] = {"status": "healthy"}
    else:
        subsystems["elo_system"] = {"status": "not_initialized"}

    # Check RBAC
    rbac = ctx.get("rbac_checker")
    if rbac:
        subsystems["rbac"] = {"status": "healthy"}
    else:
        subsystems["rbac"] = {"status": "not_initialized"}

    # Overall status
    all_healthy = all(
        s.get("status") in ("healthy", "not_initialized") for s in subsystems.values()
    )

    return {
        "status": "healthy" if all_healthy else "degraded",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "uptime": _get_uptime(),
        "version": {
            "api": "2.0.0",
            "server": "fastapi",
            "python": platform.python_version(),
        },
        "environment": os.environ.get("ARAGORA_ENV", "development"),
        "subsystems": subsystems,
    }


@router.get("/api/v2/metrics/summary", dependencies=[Depends(require_server_admin)])
async def metrics_summary(request: Request) -> dict[str, Any]:
    """
    Basic metrics summary.

    For full metrics, use the Prometheus /metrics endpoint.
    """
    ctx = getattr(request.app.state, "context", {})

    metrics: dict[str, Any] = {
        "uptime_seconds": int(time.time() - _start_time),
    }

    # Get debate count if available
    storage = ctx.get("storage")
    if storage and hasattr(storage, "count_debates"):
        try:
            metrics["debates_total"] = storage.count_debates()
        except (OSError, RuntimeError, ValueError, ConnectionError) as e:
            logger.debug("Failed to retrieve debate count from storage: %s", e)

    return metrics
