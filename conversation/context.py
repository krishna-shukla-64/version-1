"""Chat logger and recent-context window for EDITH.

Messages are stored in a local SQLite file, or in an online Turso database when
a Turso URL and token are given (so history survives on hosts with temporary disks).

The raw_messages table keeps `source` and `created_at` so that later versions
(autonomous memory, nightly consolidation) can build on the same log.
"""

import json
import logging
import sqlite3
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_VALID_SOURCES = ("text", "voice")
_VALID_ROLES = ("user", "assistant")
_REMOTE_TIMEOUT_SECONDS = 15

_SCHEMA = """
CREATE TABLE IF NOT EXISTS raw_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    role TEXT NOT NULL CHECK(role IN ('user', 'assistant')),
    content TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'text',
    created_at TEXT NOT NULL
)
"""

_INDEX = """
CREATE INDEX IF NOT EXISTS idx_raw_messages_session_id
ON raw_messages(session_id, id)
"""


class StorageError(Exception):
    """Raised when the online database fails. Messages are safe to show to users."""


class _RemoteResult:
    """The rows and last inserted ID of one online statement."""

    def __init__(self, rows: list[dict[str, Any]], lastrowid: int | None) -> None:
        self._rows = rows
        self.lastrowid = lastrowid

    def fetchall(self) -> list[dict[str, Any]]:
        """Return all result rows as dictionaries."""
        return self._rows


class _RemoteConnection:
    """Run SQL on a Turso database through its HTTP API (no extra packages)."""

    def __init__(self, base_url: str, token: str) -> None:
        self._endpoint = f"{base_url}/v2/pipeline"
        self._token = token

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> _RemoteResult:
        """Run one statement and return its result."""
        body = {
            "requests": [
                {"type": "execute", "stmt": {"sql": sql, "args": [_encode(p) for p in params]}},
                {"type": "close"},
            ]
        }
        request = urllib.request.Request(
            self._endpoint,
            data=json.dumps(body).encode("utf-8"),
            method="POST",
            headers={
                "Authorization": f"Bearer {self._token}",
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=_REMOTE_TIMEOUT_SECONDS) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise self._http_error(exc.code) from None
        except TimeoutError:
            raise StorageError("The online database took too long to respond.") from None
        except (urllib.error.URLError, OSError):
            raise StorageError(
                "Could not reach the online database. Check your internet connection."
            ) from None
        except ValueError:
            raise StorageError("The online database sent an unreadable response.") from None
        return self._parse(payload)

    @staticmethod
    def _http_error(status: int) -> StorageError:
        """Describe an HTTP failure without exposing the token."""
        logger.warning("Online database request failed (status=%s)", status)
        if status in (401, 403):
            return StorageError("The online database rejected the token. Check TURSO_AUTH_TOKEN.")
        if status == 404:
            return StorageError("The online database was not found. Check TURSO_DATABASE_URL.")
        if status == 429:
            return StorageError("The online database limit was reached. Please try again later.")
        if status >= 500:
            return StorageError("The online database is having problems. Please try again shortly.")
        return StorageError("The online database rejected the request.")

    @staticmethod
    def _parse(payload: dict[str, Any]) -> _RemoteResult:
        """Convert the API's typed values into plain Python values."""
        try:
            first = payload["results"][0]
            if first.get("type") == "error":
                logger.warning(
                    "Online database statement failed: %s",
                    first.get("error", {}).get("message", "unknown error"),
                )
                raise StorageError("The online database could not run the request.")
            result = first["response"]["result"]
            names = [col["name"] for col in result["cols"]]
            rows = [
                {name: _decode(cell) for name, cell in zip(names, row)}
                for row in result["rows"]
            ]
            rowid = result.get("last_insert_rowid")
            return _RemoteResult(rows, int(rowid) if rowid is not None else None)
        except StorageError:
            raise
        except (KeyError, IndexError, TypeError, ValueError):
            raise StorageError("The online database sent an unexpected response.") from None


def _encode(value: Any) -> dict[str, str | None]:
    """Convert a Python value to the API's typed format."""
    if value is None:
        return {"type": "null"}
    if isinstance(value, bool) or isinstance(value, int):
        return {"type": "integer", "value": str(int(value))}
    if isinstance(value, float):
        return {"type": "float", "value": repr(value)}
    return {"type": "text", "value": str(value)}


def _decode(cell: dict[str, Any]) -> Any:
    """Convert a typed API value to a Python value."""
    kind = cell.get("type")
    if kind == "null":
        return None
    if kind == "integer":
        return int(cell["value"])
    if kind == "float":
        return float(cell["value"])
    return cell["value"]


class ConversationContext:
    """Store every message and return the most recent ones for a session."""

    def __init__(
        self,
        db_path: str,
        max_messages: int = 16,
        turso_url: str | None = None,
        turso_token: str | None = None,
    ) -> None:
        """Prepare the schema in the local file, or in Turso if URL and token are set.

        Raises:
            ValueError: If only one of `turso_url` and `turso_token` is given.
            StorageError: If the online database cannot be reached.
        """
        if bool(turso_url) != bool(turso_token):
            raise ValueError("Give both turso_url and turso_token, or neither.")
        self.db_path = db_path
        self.max_messages = max_messages
        self._remote: _RemoteConnection | None = None
        if turso_url and turso_token:
            self._remote = _RemoteConnection(turso_url.rstrip("/"), turso_token)
        else:
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self.init_db()

    @property
    def storage_name(self) -> str:
        """Where messages are kept, for startup logs."""
        return "online Turso database" if self._remote else f"local file {self.db_path}"

    @contextmanager
    def _connect(self) -> Iterator[Any]:
        """Yield a connection; local ones commit or roll back, then always close.

        sqlite3's own `with` block only handles the transaction; it does not
        close the connection.
        """
        if self._remote:
            yield self._remote
            return
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def init_db(self) -> None:
        """Create the message table and its index if they do not exist."""
        with self._connect() as conn:
            conn.execute(_SCHEMA)
            conn.execute(_INDEX)

    def add_message(
        self, session_id: str, role: str, content: str, source: str = "text"
    ) -> int:
        """Save one message and return its row ID.

        Raises:
            ValueError: If `role` or `source` is invalid.
            StorageError: If the online database fails.
        """
        if role not in _VALID_ROLES:
            raise ValueError("role must be 'user' or 'assistant'.")
        if source not in _VALID_SOURCES:
            raise ValueError("source must be 'text' or 'voice'.")
        created_at = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            cursor = conn.execute(
                "INSERT INTO raw_messages (session_id, role, content, source, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (session_id, role, content, source, created_at),
            )
            return int(cursor.lastrowid)

    def get_recent_messages(
        self, session_id: str, limit: int | None = None
    ) -> list[dict[str, str]]:
        """Return the newest messages, oldest first, ready for the language model."""
        rows = self._fetch_latest(session_id, limit or self.max_messages)
        return [{"role": row["role"], "content": row["content"]} for row in rows]

    def get_history_for_ui(
        self, session_id: str, limit: int = 50
    ) -> list[dict[str, Any]]:
        """Return the newest messages with full details, oldest first.

        `id` is an integer; all other values are strings.
        """
        return [dict(row) for row in self._fetch_latest(session_id, limit)]

    def clear_session(self, session_id: str) -> None:
        """Delete all messages belonging to a session."""
        with self._connect() as conn:
            conn.execute("DELETE FROM raw_messages WHERE session_id = ?", (session_id,))

    def _fetch_latest(self, session_id: str, limit: int) -> list[Any]:
        """Fetch up to `limit` of the newest rows in chronological order."""
        # SQLite treats a negative LIMIT as "no limit", so reject it here.
        if limit < 1:
            return []
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, role, content, source, created_at FROM raw_messages "
                "WHERE session_id = ? ORDER BY id DESC LIMIT ?",
                (session_id, limit),
            ).fetchall()
        return rows[::-1]
