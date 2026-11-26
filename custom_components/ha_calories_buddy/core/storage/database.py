"""Async SQLite connection manager and schema migration runner."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

import aiosqlite

from custom_components.ha_calories_buddy.core.logging import get_logger, log_event

_LOGGER = get_logger(__name__)
MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"


_ALTER_ADD_COL_RE = re.compile(
    r"^\s*ALTER\s+TABLE\s+([A-Za-z_][A-Za-z0-9_]*)\s+ADD\s+COLUMN\s+([A-Za-z_][A-Za-z0-9_]*)\b",
    re.IGNORECASE,
)


async def _column_exists(
    conn: aiosqlite.Connection, table_name: str, column_name: str
) -> bool:
    """Return True if column_name already exists on table_name."""
    async with conn.execute(f"PRAGMA table_info({table_name})") as cursor:
        rows = await cursor.fetchall()
    target = column_name.lower()
    return any(str(row[1]).lower() == target for row in rows)


def _split_sql_statements(sql_script: str) -> list[str]:
    """Split a SQL script into individual statements, preserving triggers and strings.

    Handles single-quoted strings (with '' escapes), double-quoted and backtick
    identifiers, -- line comments, /* */ block comments, and CREATE TRIGGER ...
    BEGIN ...; END; blocks without splitting on semicolons inside trigger bodies.
    """
    statements: list[str] = []
    buf: list[str] = []
    leading_words: list[str] = []
    is_trigger = False
    block_depth = 0
    prev_non_ws = ""

    i = 0
    length = len(sql_script)
    while i < length:
        ch = sql_script[i]

        # Single-quoted string literal ('...' with '' escape)
        if ch == "'":
            buf.append(ch)
            i += 1
            while i < length:
                c = sql_script[i]
                buf.append(c)
                i += 1
                if c == "'":
                    if i < length and sql_script[i] == "'":
                        buf.append(sql_script[i])
                        i += 1
                    else:
                        break
            prev_non_ws = "'"
            continue

        # Double-quoted or backtick identifier
        if ch in ('"', "`"):
            quote_char = ch
            buf.append(ch)
            i += 1
            while i < length:
                c = sql_script[i]
                buf.append(c)
                i += 1
                if c == quote_char:
                    if i < length and sql_script[i] == quote_char:
                        buf.append(sql_script[i])
                        i += 1
                    else:
                        break
            prev_non_ws = quote_char
            continue

        # Line comment (-- ... \n)
        if ch == "-" and i + 1 < length and sql_script[i + 1] == "-":
            i += 2
            while i < length and sql_script[i] != "\n":
                i += 1
            if i < length and sql_script[i] == "\n":
                buf.append("\n")
                i += 1
            continue

        # Block comment (/* ... */)
        if ch == "/" and i + 1 < length and sql_script[i + 1] == "*":
            i += 2
            while i + 1 < length and not (
                sql_script[i] == "*" and sql_script[i + 1] == "/"
            ):
                i += 1
            if i + 1 < length:
                i += 2
            else:
                i = length
            buf.append(" ")
            continue

        # Unquoted keyword / identifier
        if ch.isalpha() or ch == "_":
            start = i
            i += 1
            while i < length and (sql_script[i].isalnum() or sql_script[i] == "_"):
                i += 1
            word = sql_script[start:i]
            buf.append(word)
            upper = word.upper()

            if prev_non_ws != ".":
                if len(leading_words) < 3:
                    leading_words.append(upper)
                    if leading_words == ["CREATE", "TRIGGER"] or (
                        len(leading_words) == 3
                        and leading_words[0] == "CREATE"
                        and leading_words[1] in ("TEMP", "TEMPORARY")
                        and leading_words[2] == "TRIGGER"
                    ):
                        is_trigger = True

                if is_trigger:
                    if upper == "BEGIN":
                        block_depth += 1
                    elif upper == "CASE" and block_depth > 0:
                        block_depth += 1
                    elif upper == "END" and block_depth > 0:
                        block_depth -= 1

            prev_non_ws = word[-1]
            continue

        # Statement terminator outside trigger BEGIN ... END block
        if ch == ";" and block_depth == 0:
            stmt = "".join(buf).strip()
            if stmt:
                statements.append(stmt)
            buf = []
            leading_words = []
            is_trigger = False
            block_depth = 0
            prev_non_ws = ""
            i += 1
            continue

        buf.append(ch)
        if not ch.isspace():
            prev_non_ws = ch
        i += 1

    tail = "".join(buf).strip()
    if tail:
        statements.append(tail)
    return statements


class Database:
    """Async SQLite wrapper with WAL mode, foreign keys, and versioned migrations."""

    def __init__(self, db_path: Path | str) -> None:
        self._db_path = str(db_path)
        self._conn: aiosqlite.Connection | None = None
        self._read_conn: aiosqlite.Connection | None = None
        self._write_lock = asyncio.Lock()

    @property
    def connection(self) -> aiosqlite.Connection:
        """Return active writer SQLite connection or raise if uninitialized."""
        if self._conn is None:
            raise RuntimeError("Database has not been initialized")
        return self._conn

    @property
    def read_connection(self) -> aiosqlite.Connection:
        """Return active read-only SQLite connection or raise if uninitialized."""
        if self._read_conn is None:
            raise RuntimeError("Database has not been initialized")
        return self._read_conn

    async def initialize(self) -> None:
        """Open connections, configure WAL pragmas, and apply pending SQL migrations."""
        if self._conn is not None and self._read_conn is not None:
            return

        if self._db_path != ":memory:":
            await asyncio.to_thread(
                Path(self._db_path).parent.mkdir, parents=True, exist_ok=True
            )

        conn = await aiosqlite.connect(self._db_path, isolation_level=None)
        conn.row_factory = aiosqlite.Row
        try:
            await conn.execute("PRAGMA journal_mode=WAL")
            await conn.execute("PRAGMA synchronous=NORMAL")
            await conn.execute("PRAGMA foreign_keys=ON")
            await conn.execute("PRAGMA busy_timeout=5000")
            await conn.execute("PRAGMA temp_store=MEMORY")
            await conn.execute("PRAGMA cache_size=-16000")
            self._conn = conn

            await self._apply_migrations()

            if self._db_path == ":memory:":
                self._read_conn = conn
            else:
                resolved_posix = await asyncio.to_thread(
                    lambda: Path(self._db_path).resolve().as_posix()
                )
                read_uri = f"file:{quote(resolved_posix)}?mode=ro"
                read_conn = await aiosqlite.connect(
                    read_uri, uri=True, isolation_level=None
                )
                read_conn.row_factory = aiosqlite.Row
                try:
                    await read_conn.execute("PRAGMA query_only=ON")
                    await read_conn.execute("PRAGMA busy_timeout=5000")
                    await read_conn.execute("PRAGMA temp_store=MEMORY")
                    await read_conn.execute("PRAGMA cache_size=-16000")
                except BaseException:
                    await read_conn.close()
                    raise
                self._read_conn = read_conn
        except BaseException:
            self._read_conn = None
            self._conn = None
            await conn.close()
            raise

        log_event(
            _LOGGER,
            logging.INFO,
            "database_initialized",
            path=self._db_path,
            read_only_conn=self._read_conn is not self._conn,
        )

    async def close(self) -> None:
        """Close read and write SQLite connections cleanly."""
        async with self._write_lock:
            if self._conn is None and self._read_conn is None:
                return
            read_conn = self._read_conn
            write_conn = self._conn
            self._read_conn = None
            self._conn = None

            try:
                if read_conn is not None and read_conn is not write_conn:
                    await read_conn.close()
            finally:
                if write_conn is not None:
                    try:
                        await write_conn.execute("PRAGMA optimize")
                    finally:
                        await write_conn.close()
            log_event(_LOGGER, logging.INFO, "database_closed")

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[aiosqlite.Connection]:
        """Serialize write operations with BEGIN IMMEDIATE and commit/rollback atomically."""
        conn = self.connection
        async with self._write_lock:
            await conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                if conn.in_transaction:
                    await conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    await conn.execute("ROLLBACK")
                raise

    async def fetch_one(
        self, query: str, params: tuple[Any, ...] = ()
    ) -> aiosqlite.Row | None:
        """Execute a read query on the read-only connection returning at most one row."""
        async with self.read_connection.execute(query, params) as cursor:
            row: aiosqlite.Row | None = await cursor.fetchone()
            return row

    async def fetch_all(
        self, query: str, params: tuple[Any, ...] = ()
    ) -> list[aiosqlite.Row]:
        """Execute a read query on the read-only connection returning all matching rows."""
        async with self.read_connection.execute(query, params) as cursor:
            rows = await cursor.fetchall()
            return list(rows)

    async def execute(self, query: str, params: tuple[Any, ...] = ()) -> None:
        """Execute a single write statement inside a serialized transaction."""
        async with self.transaction() as conn:
            await conn.execute(query, params)

    async def _apply_migrations(self) -> None:
        """Apply ordered *.sql files from migrations/ idempotently under the write lock."""
        conn = self.connection
        migration_files = await asyncio.to_thread(
            lambda: sorted(MIGRATIONS_DIR.glob("*.sql"))
        )
        file_contents: list[tuple[int, str]] = []
        for migration_file in migration_files:
            version_str = migration_file.name.split("_", maxsplit=1)[0]
            if not version_str.isdigit():
                continue
            sql_script = await asyncio.to_thread(
                migration_file.read_text, encoding="utf-8"
            )
            file_contents.append((int(version_str), sql_script))

        async with self._write_lock:
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version INTEGER PRIMARY KEY,
                    applied_at TEXT NOT NULL
                )
                """
            )
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS app_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
                """
            )

            async with conn.execute("SELECT version FROM schema_migrations") as cursor:
                applied_rows = await cursor.fetchall()
            applied_versions = {int(row["version"]) for row in applied_rows}

            for version, sql_script in file_contents:
                if version in applied_versions:
                    continue
                await conn.execute("BEGIN IMMEDIATE")
                try:
                    await self._execute_migration_script(conn, sql_script)
                    await conn.execute(
                        "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                        (version, datetime.now(UTC).isoformat()),
                    )
                    if conn.in_transaction:
                        await conn.execute("COMMIT")
                    log_event(
                        _LOGGER,
                        logging.INFO,
                        "database_migration_applied",
                        version=version,
                    )
                except BaseException:
                    if conn.in_transaction:
                        await conn.execute("ROLLBACK")
                    raise

    @staticmethod
    async def _execute_migration_script(
        conn: aiosqlite.Connection, sql_script: str
    ) -> None:
        """Execute migration DDL, skipping ALTER ADD COLUMN if already present."""
        statements = _split_sql_statements(sql_script)
        for stmt in statements:
            match = _ALTER_ADD_COL_RE.match(stmt)
            if match:
                table_name, col_name = match.group(1), match.group(2)
                if await _column_exists(conn, table_name, col_name):
                    continue
            await conn.execute(stmt)
