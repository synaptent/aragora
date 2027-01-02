"""
Centralized server state management.

Consolidates global state that was previously scattered across
stream.py and unified_server.py to prevent inconsistencies.
"""

from __future__ import annotations

import atexit
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any
from collections.abc import Callable, Iterator
from contextlib import contextmanager

from aragora.config import DEFAULT_ROUNDS

logger = logging.getLogger(__name__)


@dataclass
class DebateState:
    """State for an active debate."""

    debate_id: str
    task: str
    agents: list[str]
    start_time: float
    status: str = "running"
    current_round: int = 0
    total_rounds: int = DEFAULT_ROUNDS
    messages: list = field(default_factory=list)
    subscribers: set[Any] = field(default_factory=set)
    metadata: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        """Convert to dictionary for API responses."""
        payload = {
            "debate_id": self.debate_id,
            "task": self.task,
            "agents": self.agents,
            "start_time": self.start_time,
            "status": self.status,
            "current_round": self.current_round,
            "total_rounds": self.total_rounds,
            "message_count": len(self.messages),
            "subscriber_count": len(self.subscribers),
            "elapsed_seconds": time.time() - self.start_time,
        }

        mode = self.metadata.get("mode")
        settlement = self.metadata.get("settlement")
        comparison_config = self.metadata.get("comparison_config")
        result = self.metadata.get("result")

        if isinstance(result, dict):
            if not mode:
                mode = result.get("mode")
            if not settlement:
                settlement = result.get("settlement")

        if isinstance(mode, str) and mode.strip():
            payload["mode"] = mode
        if isinstance(settlement, dict):
            payload["settlement"] = settlement
        if isinstance(comparison_config, dict):
            payload["comparison_config"] = comparison_config

        return payload


class StateManager:
    """
    Thread-safe centralized state manager for the server.

    Consolidates:
    - Active debates tracking
    - Thread pool executor management
    - Cleanup counters
    - Server start time

    Thread Safety:
        All public methods are thread-safe. Internal state is protected by:
        - _debates_lock: Guards _active_debates and _running_orgs dicts
        - _executor_lock: Guards _executor creation/shutdown
        - _cleanup_counter_lock: Guards cleanup counter

        Lock acquisition order (to prevent deadlocks):
        1. _debates_lock
        2. _executor_lock
        3. _cleanup_counter_lock

    Usage:
        state = get_state_manager()
        state.register_debate("debate-123", {...})
        debates = state.get_active_debates()
    """

    def __init__(self) -> None:
        """Initialize state manager."""
        # Active debates
        self._active_debates: dict[str, DebateState] = {}
        self._running_orgs: dict[str, str] = {}
        self._debates_lock = threading.Lock()

        # Thread pool executor for debates
        self._executor: ThreadPoolExecutor | None = None
        self._executor_lock = threading.Lock()
        self._executor_max_workers = 4

        # Cleanup tracking
        self._cleanup_counter = 0
        self._cleanup_counter_lock = threading.Lock()
        self._cleanup_interval = 10  # Run cleanup every N debates

        # Server metadata
        self._server_start_time = time.time()
        self._shutdown_callbacks: list[Callable] = []

    @property
    def server_start_time(self) -> float:
        """Get server start timestamp."""
        return self._server_start_time

    @property
    def uptime_seconds(self) -> float:
        """Get server uptime in seconds."""
        return time.time() - self._server_start_time

    # ==================== Debate Management ====================

    def register_debate(
        self,
        debate_id: str,
        task: str,
        agents: list[str],
        total_rounds: int = DEFAULT_ROUNDS,
        metadata: dict | None = None,
    ) -> DebateState:
        """
        Register a new active debate.

        Args:
            debate_id: Unique debate identifier
            task: The debate task/topic
            agents: List of participating agent names
            total_rounds: Total number of debate rounds
            metadata: Optional additional metadata

        Returns:
            The created DebateState
        """
        state = DebateState(
            debate_id=debate_id,
            task=task,
            agents=agents,
            start_time=time.time(),
            total_rounds=total_rounds,
            metadata=metadata or {},
        )

        with self._debates_lock:
            self._active_debates[debate_id] = state
            logger.debug(
                "Registered debate %s, total active: %s", debate_id, len(self._active_debates)
            )

        return state

    def unregister_debate(self, debate_id: str) -> DebateState | None:
        """
        Unregister a debate when it completes.

        Args:
            debate_id: Debate identifier to remove

        Returns:
            The removed DebateState, or None if not found
        """
        with self._debates_lock:
            state = self._active_debates.pop(debate_id, None)
            if state:
                logger.debug(
                    "Unregistered debate %s, remaining: %s", debate_id, len(self._active_debates)
                )

        # Trigger periodic cleanup
        self._maybe_cleanup()

        return state

    def get_debate(self, debate_id: str) -> DebateState | None:
        """Get a debate's state by ID."""
        with self._debates_lock:
            return self._active_debates.get(debate_id)

    @contextmanager
    def running_for(self, debate_id: str, org_id: str | None) -> Iterator[None]:
        """Keep the debate's organization while it runs, also after the hourly cleanup.

        Used inside the debate's worker thread, so there are never more than there are workers.
        """
        with self._debates_lock:
            self._running_orgs[debate_id] = org_id or ""
        try:
            yield
        finally:
            with self._debates_lock:
                self._running_orgs.pop(debate_id, None)

    def get_running_org(self, debate_id: str) -> str | None:
        """The organization of a debate that runs now: "" without one, None when it doesn't run."""
        with self._debates_lock:
            return self._running_orgs.get(debate_id)

    def get_active_debates(self) -> dict[str, DebateState]:
        """Get a copy of all active debates."""
        with self._debates_lock:
            return dict(self._active_debates)

    def get_active_debate_count(self) -> int:
        """Get count of active debates."""
        with self._debates_lock:
            return len(self._active_debates)

    def update_debate_status(
        self,
        debate_id: str,
        status: str | None = None,
        current_round: int | None = None,
    ) -> bool:
        """
        Update a debate's status.

        Args:
            debate_id: Debate to update
            status: New status (e.g., "running", "completed", "failed")
            current_round: Current round number

        Returns:
            True if update succeeded, False if debate not found
        """
        with self._debates_lock:
            state = self._active_debates.get(debate_id)
            if state is None:
                return False

            if status is not None:
                state.status = status
            if current_round is not None:
                state.current_round = current_round

            return True

    def update_debate_agents(self, debate_id: str, agents: list[str]) -> bool:
        """Update the active agent list for a debate."""
        with self._debates_lock:
            state = self._active_debates.get(debate_id)
            if state is None:
                return False
            state.agents = list(agents)
            return True

    def add_debate_message(self, debate_id: str, message: Any) -> bool:
        """
        Add a message to a debate's history.

        Args:
            debate_id: Debate to update
            message: Message to add

        Returns:
            True if added, False if debate not found
        """
        with self._debates_lock:
            state = self._active_debates.get(debate_id)
            if state is None:
                return False

            state.messages.append(message)
            return True

    def add_subscriber(self, debate_id: str, subscriber: Any) -> bool:
        """Add a subscriber (WebSocket) to a debate."""
        with self._debates_lock:
            state = self._active_debates.get(debate_id)
            if state is None:
                return False

            state.subscribers.add(subscriber)
            return True

    def remove_subscriber(self, debate_id: str, subscriber: Any) -> bool:
        """Remove a subscriber from a debate."""
        with self._debates_lock:
            state = self._active_debates.get(debate_id)
            if state is None:
                return False

            state.subscribers.discard(subscriber)
            return True

    # ==================== Executor Management ====================

    def get_executor(self, max_workers: int | None = None) -> ThreadPoolExecutor:
        """
        Get or create the shared thread pool executor.

        Args:
            max_workers: Optional max workers (only used on first call)

        Returns:
            The thread pool executor
        """
        with self._executor_lock:
            if self._executor is None:
                workers = max_workers or self._executor_max_workers
                self._executor = ThreadPoolExecutor(
                    max_workers=workers, thread_name_prefix="debate-"
                )
                logger.info("Created debate executor with %s workers", workers)

            return self._executor

    def shutdown_executor(self, wait: bool = True) -> None:
        """
        Shutdown the thread pool executor.

        Args:
            wait: Whether to wait for pending tasks
        """
        with self._executor_lock:
            if self._executor is not None:
                logger.info("Shutting down debate executor")
                self._executor.shutdown(wait=wait)
                self._executor = None

    # ==================== Cleanup ====================

    def _maybe_cleanup(self) -> None:
        """Run periodic cleanup if counter threshold reached."""
        with self._cleanup_counter_lock:
            self._cleanup_counter += 1
            if self._cleanup_counter < self._cleanup_interval:
                return
            self._cleanup_counter = 0

        self.cleanup_stale_debates()

    def cleanup_stale_debates(self, max_age_seconds: float = 3600) -> int:
        """
        Remove debates that have been running too long.

        Args:
            max_age_seconds: Maximum age before considering stale

        Returns:
            Number of debates cleaned up
        """
        now = time.time()
        stale_ids = []

        with self._debates_lock:
            for debate_id, state in self._active_debates.items():
                if now - state.start_time > max_age_seconds:
                    stale_ids.append(debate_id)

        for debate_id in stale_ids:
            logger.warning("Cleaning up stale debate %s", debate_id)
            self.unregister_debate(debate_id)

        return len(stale_ids)

    # ==================== Shutdown ====================

    def register_shutdown_callback(self, callback: Callable) -> None:
        """Register a callback to run on shutdown."""
        self._shutdown_callbacks.append(callback)

    def shutdown(self) -> None:
        """
        Shutdown the state manager and cleanup resources.

        Runs registered shutdown callbacks and cleans up executor.
        """
        try:
            logger.info("StateManager shutdown initiated")
        except (ValueError, OSError):
            # Logger may be closed during interpreter shutdown
            pass

        # Run callbacks
        for callback in self._shutdown_callbacks:
            try:
                callback()
            except Exception as e:  # noqa: BLE001 - Shutdown must continue despite individual callback failures
                try:
                    logger.error("Shutdown callback error: %s", e)
                except (ValueError, OSError):
                    pass

        # Shutdown executor
        self.shutdown_executor(wait=True)

        # Clear debates
        with self._debates_lock:
            self._active_debates.clear()

        try:
            logger.info("StateManager shutdown complete")
        except (ValueError, OSError):
            # Logger may be closed during interpreter shutdown
            pass

    # ==================== Stats ====================

    def get_stats(self) -> dict:
        """Get current state statistics."""
        with self._debates_lock:
            active_count = len(self._active_debates)
            statuses: dict[str, int] = {}
            for state in self._active_debates.values():
                statuses[state.status] = statuses.get(state.status, 0) + 1

        return {
            "active_debates": active_count,
            "debate_statuses": statuses,
            "uptime_seconds": self.uptime_seconds,
            "executor_active": self._executor is not None,
            "cleanup_counter": self._cleanup_counter,
        }


# Use ServiceRegistry for singleton management
from aragora.services import ServiceRegistry


def get_state_manager() -> StateManager:
    """
    Get the singleton StateManager instance.

    Thread-safe initialization via ServiceRegistry.
    """
    registry = ServiceRegistry.get()

    if not registry.has(StateManager):
        registry.register_factory(StateManager, StateManager)
        # Register atexit cleanup for the state manager
        atexit.register(_shutdown_state_manager)

    return registry.resolve(StateManager)


def _shutdown_state_manager() -> None:
    """Atexit handler to cleanup StateManager resources.

    Note: During interpreter shutdown, logging handlers may already be closed,
    so we disable logging for this module to avoid "I/O operation on closed file" errors.
    """
    # Disable logging for this module during shutdown to avoid I/O errors
    # when the logging system's file handlers are already closed
    logging.getLogger(__name__).disabled = True

    try:
        registry = ServiceRegistry.get()
        if registry.has(StateManager):
            state_manager = registry.resolve(StateManager)
            state_manager.shutdown()
    except Exception as e:  # noqa: BLE001 - atexit handler: interpreter shutdown may cause any exception
        # During shutdown, logging is disabled and may not work reliably.
        # Write to stderr for debugging (stderr is more reliable than logging at exit).
        import sys

        try:
            sys.stderr.write(f"[StateManager shutdown error] {type(e).__name__}: {e}\n")
        except Exception as exc:  # noqa: BLE001, S110, F841 - atexit stderr: interpreter shutdown may raise any exception
            # Even stderr might fail during final shutdown - silently ignore
            # exc: captured for debugging if needed
            pass


def reset_state_manager() -> None:
    """
    Reset the state manager (for testing).

    Warning: Only use in tests!
    """
    registry = ServiceRegistry.get()

    if registry.has(StateManager):
        try:
            manager = registry.resolve(StateManager)
            manager.shutdown()
        except (RuntimeError, OSError, ValueError) as e:
            logger.warning("Error during StateManager shutdown: %s", e)
        registry.unregister(StateManager)
