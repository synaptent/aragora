"""
Token Blacklist Storage Backends.

Provides pluggable backends for persisting revoked JWT tokens:
- InMemoryBlacklist: Fast, single-instance only (default for dev)
- SQLiteBlacklist: Persisted, single-instance (default for production)
- RedisBlacklist: Shared across instances (optional, for multi-instance deployments)
"""

from __future__ import annotations

import contextvars
import logging
import os
import sqlite3
import threading
import time
from abc import ABC, abstractmethod
from pathlib import Path
from typing import TYPE_CHECKING, Any

# Pre-declare RedisBlacklist for optional import fallback
RedisBlacklist: Any

if TYPE_CHECKING:
    from asyncpg import Pool

from aragora.config import resolve_db_path
from aragora.utils.async_utils import run_async

logger = logging.getLogger(__name__)

_SQLITE_BUSY_TIMEOUT_SECONDS = 30.0
_SQLITE_SCHEMA_RETRY_BASE_SECONDS = 0.05
_SQLITE_SCHEMA_RETRY_MAX_SECONDS = 0.5
_SQLITE_SCHEMA_LOCKS: dict[Path, threading.RLock] = {}
_SQLITE_SCHEMA_LOCKS_GUARD = threading.Lock()
_REDIS_BACKEND_ERRORS: tuple[type[Exception], ...]


class BlacklistBackend(ABC):
    """Abstract base for token blacklist storage."""

    @abstractmethod
    def add(self, token_jti: str, expires_at: float) -> None:
        """
        Add token to blacklist.

        Args:
            token_jti: Token's unique identifier (hash of token)
            expires_at: Unix timestamp when token naturally expires
        """
        pass

    @abstractmethod
    def contains(self, token_jti: str) -> bool:
        """
        Check if token is blacklisted.

        Args:
            token_jti: Token's unique identifier

        Returns:
            True if token is in blacklist
        """
        pass

    @abstractmethod
    def cleanup_expired(self) -> int:
        """
        Remove expired entries from blacklist.

        Returns:
            Number of entries removed
        """
        pass

    def size(self) -> int:
        """Get current blacklist size (optional)."""
        return -1  # Not supported by default


MAX_BLACKLIST_SIZE = 100000  # Prevent unbounded memory growth


def _sqlite_schema_lock(db_path: Path) -> threading.RLock:
    """Return the process-wide schema init lock for a SQLite db path."""
    key = db_path.resolve()
    with _SQLITE_SCHEMA_LOCKS_GUARD:
        lock = _SQLITE_SCHEMA_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _SQLITE_SCHEMA_LOCKS[key] = lock
        return lock


def _is_sqlite_locked_error(exc: sqlite3.OperationalError) -> bool:
    return "locked" in str(exc).lower()


class InMemoryBlacklist(BlacklistBackend):
    """
    Thread-safe in-memory token blacklist.

    Fast but not shared across instances. Suitable for development
    or single-instance deployments where restart clears all tokens.
    """

    def __init__(self, cleanup_interval: int = 300):
        """
        Initialize in-memory blacklist.

        Args:
            cleanup_interval: Seconds between automatic cleanups
        """
        self._blacklist: dict[str, float] = {}  # token_jti -> expires_at
        self._lock = threading.Lock()
        self._cleanup_interval = cleanup_interval
        self._last_cleanup = time.time()

    def add(self, token_jti: str, expires_at: float) -> None:
        """Add token to blacklist (with size limit enforcement)."""
        with self._lock:
            # Enforce max size - evict oldest expired first, then oldest entries
            if len(self._blacklist) >= MAX_BLACKLIST_SIZE:
                now = time.time()
                # First try to remove expired entries
                expired = [k for k, v in self._blacklist.items() if v < now]
                if expired:
                    remove_count = max(1, len(expired) // 2)
                    for k in expired[:remove_count]:
                        del self._blacklist[k]
                    logger.debug("InMemoryBlacklist evicted %s expired entries", remove_count)
                else:
                    # No expired entries - remove oldest 10% by expiration time
                    sorted_items = sorted(self._blacklist.items(), key=lambda x: x[1])
                    remove_count = max(1, len(sorted_items) // 10)
                    for k, _ in sorted_items[:remove_count]:
                        del self._blacklist[k]
                    logger.debug("InMemoryBlacklist evicted %s oldest entries", remove_count)

            self._blacklist[token_jti] = expires_at
            self._maybe_cleanup()

    def contains(self, token_jti: str) -> bool:
        """Check if token is blacklisted."""
        with self._lock:
            return token_jti in self._blacklist

    def cleanup_expired(self) -> int:
        """Remove expired tokens."""
        now = time.time()
        with self._lock:
            expired = [k for k, v in self._blacklist.items() if v < now]
            for k in expired:
                del self._blacklist[k]
            self._last_cleanup = now
            if expired:
                logger.debug("InMemoryBlacklist cleanup: removed %s", len(expired))
            return len(expired)

    def _maybe_cleanup(self) -> None:
        """Run cleanup if enough time has passed."""
        now = time.time()
        if now - self._last_cleanup > self._cleanup_interval:
            self.cleanup_expired()

    def size(self) -> int:
        """Get current blacklist size."""
        with self._lock:
            return len(self._blacklist)

    def clear(self) -> None:
        """Clear all entries (for testing)."""
        with self._lock:
            self._blacklist.clear()


class SQLiteBlacklist(BlacklistBackend):
    """
    SQLite-backed token blacklist.

    Persisted to disk, survives restarts. Suitable for single-instance
    production deployments.
    """

    def __init__(self, db_path: Path | str, cleanup_interval: int = 300):
        """
        Initialize SQLite blacklist.

        Args:
            db_path: Path to SQLite database file
            cleanup_interval: Seconds between automatic cleanups
        """
        self.db_path = Path(resolve_db_path(db_path))
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        # ContextVar for per-async-context connection (async-safe replacement for threading.local)
        self._conn_var: contextvars.ContextVar[sqlite3.Connection | None] = contextvars.ContextVar(
            f"tokenblackliststore_conn_{id(self)}", default=None
        )
        # Track all connections for proper cleanup
        self._connections: set[sqlite3.Connection] = set()
        self._connections_lock = threading.Lock()
        self._write_lock = threading.RLock()
        self._cleanup_interval = cleanup_interval
        self._last_cleanup = time.time()
        self._init_schema()
        logger.info("SQLiteBlacklist initialized: %s", self.db_path)

    def _get_conn(self) -> sqlite3.Connection:
        """Get per-context database connection (async-safe)."""
        conn = self._conn_var.get()
        if conn is None:
            conn = sqlite3.connect(
                str(self.db_path),
                check_same_thread=False,
                timeout=_SQLITE_BUSY_TIMEOUT_SECONDS,
            )
            conn.execute(f"PRAGMA busy_timeout={int(_SQLITE_BUSY_TIMEOUT_SECONDS * 1000)}")
            conn.execute("PRAGMA synchronous=NORMAL")
            self._conn_var.set(conn)
            with self._connections_lock:
                self._connections.add(conn)
        return conn

    def _init_schema(self) -> None:
        """Initialize database schema."""
        lock = _sqlite_schema_lock(self.db_path)
        deadline = time.monotonic() + _SQLITE_BUSY_TIMEOUT_SECONDS
        delay = _SQLITE_SCHEMA_RETRY_BASE_SECONDS
        with lock:
            while True:
                try:
                    self._init_schema_once()
                    return
                except sqlite3.OperationalError as exc:
                    if not _is_sqlite_locked_error(exc):
                        raise
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise
                    logger.debug(
                        "SQLiteBlacklist schema init hit lock for %s; retrying",
                        self.db_path,
                        exc_info=True,
                    )
                    time.sleep(min(delay, remaining))
                    delay = min(delay * 2, _SQLITE_SCHEMA_RETRY_MAX_SECONDS)

    def _init_schema_once(self) -> None:
        conn = sqlite3.connect(str(self.db_path), timeout=_SQLITE_BUSY_TIMEOUT_SECONDS)
        try:
            conn.execute(f"PRAGMA busy_timeout={int(_SQLITE_BUSY_TIMEOUT_SECONDS * 1000)}")
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS token_blacklist (
                    jti TEXT PRIMARY KEY,
                    expires_at REAL NOT NULL,
                    revoked_at REAL NOT NULL
                )
            """)
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_blacklist_expires ON token_blacklist(expires_at)"
            )
            conn.commit()
        finally:
            conn.close()

    def add(self, token_jti: str, expires_at: float) -> None:
        """Add token to blacklist."""
        with self._write_lock:
            conn = self._get_conn()
            conn.execute(
                """INSERT OR REPLACE INTO token_blacklist (jti, expires_at, revoked_at)
                   VALUES (?, ?, ?)""",
                (token_jti, expires_at, time.time()),
            )
            conn.commit()
            self._maybe_cleanup()

    def contains(self, token_jti: str) -> bool:
        """Check if token is blacklisted."""
        conn = self._get_conn()
        cursor = conn.execute(
            "SELECT 1 FROM token_blacklist WHERE jti = ? AND expires_at > ?",
            (token_jti, time.time()),
        )
        return cursor.fetchone() is not None

    def cleanup_expired(self) -> int:
        """Remove expired tokens."""
        with self._write_lock:
            conn = self._get_conn()
            cursor = conn.execute(
                "DELETE FROM token_blacklist WHERE expires_at < ?",
                (time.time(),),
            )
            conn.commit()
            removed = cursor.rowcount
            self._last_cleanup = time.time()
            if removed > 0:
                logger.debug("SQLiteBlacklist cleanup: removed %s", removed)
            return removed

    def _maybe_cleanup(self) -> None:
        """Run cleanup if enough time has passed."""
        now = time.time()
        if now - self._last_cleanup > self._cleanup_interval:
            self.cleanup_expired()

    def size(self) -> int:
        """Get current blacklist size."""
        conn = self._get_conn()
        cursor = conn.execute(
            "SELECT COUNT(*) FROM token_blacklist WHERE expires_at > ?",
            (time.time(),),
        )
        row = cursor.fetchone()
        return row[0] if row else 0

    def close(self) -> None:
        """Close all database connections."""
        with self._connections_lock:
            for conn in self._connections:
                try:
                    conn.close()
                except (sqlite3.Error, OSError) as e:
                    logger.debug("Error closing connection: %s", e)
            self._connections.clear()


# Optional Redis backend for multi-instance deployments
try:
    import redis

    _REDIS_BACKEND_ERRORS = (
        redis.exceptions.RedisError,
        ConnectionError,
        TimeoutError,
        OSError,
        RuntimeError,
    )

    class _RedisBlacklistImpl(BlacklistBackend):
        """
        Redis-backed token blacklist.

        Shared across multiple server instances. Suitable for distributed
        production deployments. Requires redis-py package.
        """

        def __init__(self, redis_url: str, key_prefix: str = "aragora:blacklist:"):
            """
            Initialize Redis blacklist.

            Args:
                redis_url: Redis connection URL (e.g., redis://localhost:6379/0)
                key_prefix: Prefix for blacklist keys
            """
            self._client = redis.from_url(redis_url)
            self._prefix = key_prefix
            # Test connection
            self._client.ping()
            logger.info("RedisBlacklist initialized: %s", redis_url)

        def add(self, token_jti: str, expires_at: float) -> None:
            """Add token to blacklist with auto-expiration."""
            ttl = max(1, int(expires_at - time.time()))
            self._client.setex(f"{self._prefix}{token_jti}", ttl, "1")

        def contains(self, token_jti: str) -> bool:
            """Check if token is blacklisted."""
            return self._client.exists(f"{self._prefix}{token_jti}") > 0

        def cleanup_expired(self) -> int:
            """Redis handles TTL automatically, no cleanup needed."""
            return 0

        def size(self) -> int:
            """Get approximate blacklist size."""
            # This is expensive for large keyspaces; use with caution
            keys = self._client.keys(f"{self._prefix}*")
            return len(keys)

    RedisBlacklist = _RedisBlacklistImpl
    HAS_REDIS = True

except ImportError:
    # Fallback when redis package is not installed; pre-declared above
    HAS_REDIS = False
    _REDIS_BACKEND_ERRORS = (ConnectionError, TimeoutError, OSError, RuntimeError)


class PostgresBlacklist(BlacklistBackend):
    """
    PostgreSQL-backed token blacklist.

    Async implementation for production multi-instance deployments
    with horizontal scaling and concurrent writes.
    """

    SCHEMA_NAME = "token_blacklist"
    SCHEMA_VERSION = 1

    INITIAL_SCHEMA = """
        CREATE TABLE IF NOT EXISTS token_blacklist (
            jti TEXT PRIMARY KEY,
            expires_at TIMESTAMPTZ NOT NULL,
            revoked_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        CREATE INDEX IF NOT EXISTS idx_blacklist_expires ON token_blacklist(expires_at);
    """

    def __init__(self, pool: Pool, cleanup_interval: int = 300):
        """
        Initialize PostgreSQL blacklist.

        Args:
            pool: asyncpg connection pool
            cleanup_interval: Seconds between automatic cleanups
        """
        self._pool = pool
        self._initialized = False
        self._cleanup_interval = cleanup_interval
        self._last_cleanup = time.time()
        logger.info("PostgresBlacklist initialized")

    async def initialize(self) -> None:
        """Initialize database schema."""
        if self._initialized:
            return

        async with self._pool.acquire() as conn:
            await conn.execute(self.INITIAL_SCHEMA)

        self._initialized = True
        logger.debug("[%s] Schema initialized", self.SCHEMA_NAME)

    def add(self, token_jti: str, expires_at: float) -> None:
        """Add token to blacklist (sync wrapper for async)."""
        run_async(self.add_async(token_jti, expires_at))

    async def add_async(self, token_jti: str, expires_at: float) -> None:
        """Add token to blacklist asynchronously."""
        async with self._pool.acquire() as conn:
            await conn.execute(
                """INSERT INTO token_blacklist (jti, expires_at, revoked_at)
                   VALUES ($1, to_timestamp($2), NOW())
                   ON CONFLICT (jti) DO UPDATE SET
                       expires_at = to_timestamp($2),
                       revoked_at = NOW()""",
                token_jti,
                expires_at,
            )
        if time.time() - self._last_cleanup > self._cleanup_interval:
            await self.cleanup_expired_async()

    def contains(self, token_jti: str) -> bool:
        """Check if token is blacklisted (sync wrapper for async)."""
        return run_async(self.contains_async(token_jti))

    async def contains_async(self, token_jti: str) -> bool:
        """Check if token is blacklisted asynchronously."""
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                """SELECT 1 FROM token_blacklist
                   WHERE jti = $1 AND expires_at > NOW()""",
                token_jti,
            )
            return row is not None

    def cleanup_expired(self) -> int:
        """Remove expired tokens (sync wrapper for async)."""
        return run_async(self.cleanup_expired_async())

    async def cleanup_expired_async(self) -> int:
        """Remove expired tokens asynchronously."""
        async with self._pool.acquire() as conn:
            result = await conn.execute("DELETE FROM token_blacklist WHERE expires_at < NOW()")
            # Extract count from result string like "DELETE 5"
            removed = 0
            if result and result.startswith("DELETE "):
                try:
                    removed = int(result.split()[1])
                except (IndexError, ValueError) as e:
                    logger.warning("Failed to parse numeric value: %s", e)
            self._last_cleanup = time.time()
            if removed > 0:
                logger.debug("PostgresBlacklist cleanup: removed %s", removed)
            return removed

    def size(self) -> int:
        """Get current blacklist size (sync wrapper for async)."""
        return run_async(self.size_async())

    async def size_async(self) -> int:
        """Get current blacklist size asynchronously."""
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT COUNT(*) as cnt FROM token_blacklist WHERE expires_at > NOW()"
            )
            return row["cnt"] if row else 0

    def close(self) -> None:
        """Close is a no-op for pool-based stores (pool managed externally)."""
        pass


# Global blacklist backend instance
_blacklist_backend: BlacklistBackend | None = None


def get_blacklist_backend() -> BlacklistBackend:
    """
    Get or create the token blacklist backend.

    Uses environment variables to configure:
    - ARAGORA_BLACKLIST_BACKEND: "memory", "sqlite", "postgres", "supabase", or "redis"
    - ARAGORA_DB_BACKEND: Global database backend (fallback if store-specific not set)
    - ARAGORA_DATA_DIR: Directory for SQLite database (from config)
    - ARAGORA_REDIS_URL: Redis URL for redis backend
    - SUPABASE_URL + SUPABASE_DB_PASSWORD or SUPABASE_POSTGRES_DSN
    - ARAGORA_POSTGRES_DSN or DATABASE_URL

    Returns:
        Configured BlacklistBackend instance
    """
    global _blacklist_backend
    if _blacklist_backend is not None:
        return _blacklist_backend

    # Check store-specific backend first, then global database backend
    backend_type = os.environ.get("ARAGORA_BLACKLIST_BACKEND")
    if not backend_type:
        backend_type = os.environ.get("ARAGORA_DB_BACKEND", "auto")
    backend_type = backend_type.lower()

    fallback_db_path = Path(resolve_db_path("token_blacklist.db"))
    data_dir = fallback_db_path.parent

    if backend_type == "redis":
        redis_url = os.environ.get("ARAGORA_REDIS_URL", "redis://localhost:6379/0")
        if not HAS_REDIS:
            logger.warning(
                "Redis requested but redis-py not installed. "
                "Falling back to SQLite. Install with: pip install redis"
            )
            _blacklist_backend = SQLiteBlacklist(fallback_db_path)
        else:
            try:
                _blacklist_backend = RedisBlacklist(redis_url)
            except _REDIS_BACKEND_ERRORS as e:
                logger.warning("Redis connection failed: %s. Falling back to SQLite.", e)
                _blacklist_backend = SQLiteBlacklist(fallback_db_path)
    else:
        from aragora.storage.connection_factory import create_persistent_store

        _blacklist_backend = create_persistent_store(
            store_name="blacklist",
            sqlite_class=SQLiteBlacklist,
            postgres_class=PostgresBlacklist,
            db_filename="token_blacklist.db",
            memory_class=InMemoryBlacklist,
            data_dir=str(data_dir),
        )

    return _blacklist_backend


def blacklist_in_postgresql() -> bool:
    """True when the blacklist belongs in PostgreSQL, whether or not it can be reached now."""
    from aragora.storage.connection_factory import _get_backend_override, uses_postgresql

    chosen = os.environ.get("ARAGORA_BLACKLIST_BACKEND") or os.environ.get("ARAGORA_DB_BACKEND", "")
    if chosen.lower() == "redis":
        return False
    if _get_backend_override("blacklist", include_global=False) == "memory":
        return False
    return uses_postgresql("blacklist")


def set_blacklist_backend(backend: BlacklistBackend) -> None:
    """
    Set custom blacklist backend.

    Useful for testing or custom deployments.

    Args:
        backend: BlacklistBackend instance to use
    """
    global _blacklist_backend
    _blacklist_backend = backend
    logger.info("Token blacklist backend set: %s", type(backend).__name__)


__all__ = [
    "BlacklistBackend",
    "InMemoryBlacklist",
    "SQLiteBlacklist",
    "PostgresBlacklist",
    "blacklist_in_postgresql",
    "get_blacklist_backend",
    "set_blacklist_backend",
    "HAS_REDIS",
]

if HAS_REDIS:
    __all__.append("RedisBlacklist")
