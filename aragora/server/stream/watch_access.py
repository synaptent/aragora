"""Who may watch a debate on the live feed.

The rule is the one of the debate page: public debates and debates without an organization are
open to everyone, and an organization's private debate only to its members. The organization
comes from the stored or running debate, and the membership from the caller's account.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Container, Mapping
from typing import Any

from aragora.server.validation.entities import validate_debate_id
from aragora.tenancy.account_lookups import run_account_lookup
from aragora.tenancy.record_scope import (
    AUTH_REQUIRED,
    NOT_FOUND_CODE,
    ORG_REQUIRED,
    ScopeDenial,
    carries_static_api_token,
    not_found_body,
)

from .server_base import WS_TOKEN_REVALIDATION_INTERVAL
from .sign_in import signed_in_caller

logger = logging.getLogger(__name__)

WEBSOCKET_PROTOCOL = "aragora-v1"
_TOKEN_PROTOCOL = "access_token."

_INVALID_ID = ScopeDenial(400, "invalid_debate_id", "subscribe requires a valid debate_id")
_NOT_FOUND = ScopeDenial(404, NOT_FOUND_CODE, not_found_body("Debate")["error"])
_UNAVAILABLE = ScopeDenial(
    503, "debate_check_unavailable", "This debate can't be checked right now; try again shortly"
)
TRY_AGAIN_LATER = 1013  # RFC 6455


def token_from_headers(headers: Mapping[str, str]) -> str | None:
    """The sign-in of a WebSocket request. Browsers can only send it as a subprotocol."""
    authorization = headers.get("Authorization", "")
    if authorization.startswith("Bearer "):
        return authorization[7:]
    for protocol in headers.get("Sec-WebSocket-Protocol", "").split(","):
        if protocol.strip().startswith(_TOKEN_PROTOCOL):
            return protocol.strip()[len(_TOKEN_PROTOCOL) :]
    return None


def running_debate_org(debate_id: str) -> str | None:
    """The organization of a running debate: "" without one, None when it isn't running."""
    from aragora.server.state import get_state_manager

    debate = get_state_manager().get_debate(debate_id)
    if debate is None:
        return get_state_manager().get_running_org(debate_id)
    return (debate.metadata or {}).get("org_id") or ""


def refusal_message(denial: ScopeDenial) -> dict[str, Any]:
    """The answer to a refused ``subscribe``, final unless the check couldn't be made."""
    return {
        "type": "error",
        "data": {
            "message": denial.message,
            "code": denial.status,
            "error_code": denial.code,
            "fatal": close_code(denial) != TRY_AGAIN_LATER,
        },
    }


def close_code(denial: ScopeDenial) -> int:
    """ "Try again later" when the check couldn't be made, else "policy violation"."""
    return TRY_AGAIN_LATER if denial.status == 503 else 1008


class DebateWatch:
    """What one connection may watch, checked when it asks and again while it watches."""

    def __init__(
        self,
        token: str | None,
        *,
        running_org: Callable[[str], str | None],
        open_loops: Container[str],
        storage: Any | None = None,
    ) -> None:
        self._headers = {"Authorization": f"Bearer {token}"} if token else {}
        self._running_org = running_org
        self._open_loops = open_loops
        self._storage = storage
        self._watching: tuple[str, str] | None = None
        self._checks: asyncio.Task[None] | None = None

    async def refusal(self, debate_id: Any) -> ScopeDenial | None:
        """Why the caller may not watch ``debate_id``, or None when they may."""
        if not isinstance(debate_id, str) or not validate_debate_id(debate_id)[0]:
            return _INVALID_ID
        # A debate someone already watches can be dropped from the running ones unstored
        known_org = self._watching[1] if self._watching and self._watching[0] == debate_id else None
        try:
            outcome = await run_account_lookup(self._check, debate_id, known_org)
        except Exception as exc:  # noqa: BLE001 - a check that can't be made must refuse
            logger.warning("Access check failed for %s: %s", debate_id, type(exc).__name__)
            return _UNAVAILABLE
        if isinstance(outcome, ScopeDenial):
            return outcome
        self._watching = (debate_id, outcome)
        return None

    def keep_checking(self, end: Callable[[ScopeDenial], Awaitable[None]]) -> None:
        """Repeat the last check every few minutes, and await ``end`` once it refuses."""
        self.stop()
        self._checks = asyncio.create_task(self._check_again(end))

    def stop(self) -> None:
        if self._checks is not None:
            self._checks.cancel()

    async def _check_again(self, end: Callable[[ScopeDenial], Awaitable[None]]) -> None:
        denial = None
        while denial is None and self._watching is not None:
            await asyncio.sleep(WS_TOKEN_REVALIDATION_INTERVAL)
            denial = await self.refusal(self._watching[0])
        if denial is not None:
            try:
                await end(denial)
            except Exception as exc:  # noqa: BLE001 - the connection can be gone already
                logger.debug("Could not close a connection: %s", type(exc).__name__)

    def _check(self, debate_id: str, known_org: str | None) -> str | ScopeDenial:
        """The organization that owns the debate ("" when it is open), or why it is refused."""
        # Read in this order, because a debate is stored before it stops running
        running_org = self._running_org(debate_id)
        stored = self._storage.get_read_access(debate_id) if self._storage is not None else None
        if stored is not None:
            _, org_id, is_public = stored
            org_id = "" if is_public is True else org_id or ""
        else:
            org_id = running_org
            if org_id is None:
                org_id = "" if debate_id in self._open_loops else known_org
            if org_id is None:
                return _NOT_FOUND
        return (_member_denial(org_id, self._headers) if org_id else None) or org_id


def _member_denial(org_id: str, headers: dict[str, str]) -> ScopeDenial | None:
    caller = signed_in_caller(headers)
    if isinstance(caller, ScopeDenial):
        return caller
    if caller is None:
        return ORG_REQUIRED if carries_static_api_token(headers) else AUTH_REQUIRED
    if caller.organization is None:
        return ORG_REQUIRED
    return None if caller.organization.id == org_id else _NOT_FOUND


__all__ = [
    "TRY_AGAIN_LATER",
    "WEBSOCKET_PROTOCOL",
    "DebateWatch",
    "close_code",
    "refusal_message",
    "running_debate_org",
    "token_from_headers",
]
