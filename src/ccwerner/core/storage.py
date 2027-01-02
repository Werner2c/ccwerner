from __future__ import annotations

import json
import shutil
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterator


def utcnow() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    workspace TEXT,
    provider_id TEXT,
    model TEXT,
    reasoning_effort TEXT,
    permission_mode TEXT NOT NULL DEFAULT 'workspace_write'
);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    reasoning_content TEXT NOT NULL DEFAULT '',
    attachments_json TEXT NOT NULL DEFAULT '[]',
    run_id TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, id);

CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    status TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    error TEXT,
    tool_calls INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS extensions (
    extension_id TEXT NOT NULL,
    version TEXT NOT NULL,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    type TEXT NOT NULL,
    archive_sha256 TEXT NOT NULL,
    content_sha256 TEXT NOT NULL,
    installed_at TEXT NOT NULL,
    test_status TEXT NOT NULL,
    tests_json TEXT NOT NULL DEFAULT '{}',
    manifest_json TEXT NOT NULL,
    install_consent INTEGER NOT NULL DEFAULT 0,
    enabled INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (extension_id, version)
);

CREATE TABLE IF NOT EXISTS extension_enable_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    extension_id TEXT NOT NULL,
    version TEXT NOT NULL,
    enabled_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS extension_grants (
    workspace TEXT NOT NULL,
    extension_id TEXT NOT NULL,
    version TEXT NOT NULL,
    permission TEXT NOT NULL,
    scope TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (workspace, extension_id, version, permission, scope)
);

CREATE TABLE IF NOT EXISTS attachments (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    mime TEXT NOT NULL,
    size INTEGER NOT NULL,
    kind TEXT NOT NULL,
    text_content TEXT NOT NULL DEFAULT '',
    stored_path TEXT NOT NULL,
    created_at TEXT NOT NULL,
    sha256 TEXT NOT NULL DEFAULT '',
    original_size INTEGER NOT NULL DEFAULT 0,
    original_mime TEXT NOT NULL DEFAULT '',
    width INTEGER,
    height INTEGER
);
CREATE INDEX IF NOT EXISTS idx_attachments_session ON attachments(session_id);

CREATE TABLE IF NOT EXISTS deliverables (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    run_id TEXT NOT NULL,
    path TEXT NOT NULL,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,
    size INTEGER NOT NULL,
    mtime_ns INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_deliverables_run_path
    ON deliverables(run_id, path);
CREATE INDEX IF NOT EXISTS idx_deliverables_session
    ON deliverables(session_id);

CREATE TABLE IF NOT EXISTS providers (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    base_url TEXT NOT NULL,
    default_model TEXT NOT NULL,
  api_key_ref TEXT NOT NULL,
  temperature REAL NOT NULL DEFAULT 0.2,
  max_output_tokens INTEGER NOT NULL DEFAULT 8192,
  max_context_tokens INTEGER NOT NULL DEFAULT 128000,
  models_json TEXT NOT NULL DEFAULT '[]',
    supports_vision INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    session_id TEXT,
    run_id TEXT,
    extension_id TEXT,
    extension_version TEXT,
    permission TEXT NOT NULL,
    scope TEXT NOT NULL,
    decision TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT ''
);
"""


class Store:
    """SQLite-backed application state. One short-lived connection per operation."""

    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.data_dir / "app.sqlite"
        with self.connect() as conn:
            self._migrate_legacy_extension_schema(conn)
            conn.executescript(SCHEMA)
            self._migrate(conn)
        with self.connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")

    @staticmethod
    def _migrate_legacy_extension_schema(conn: sqlite3.Connection) -> None:
        """Rename the v1.3 capability-pack tables to the extension layer.

        Existing bundle rows are preserved as plugins. A plugin may provide a
        skill, so no information is lost when the legacy `bundle` type is
        collapsed into `plugin`.
        """

        def table_exists(name: str) -> bool:
            return (
                conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                    (name,),
                ).fetchone()
                is not None
            )

        def columns(table: str) -> set[str]:
            return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}

        if table_exists("packs") and not table_exists("extensions"):
            conn.execute("ALTER TABLE packs RENAME TO extensions")
        if table_exists("pack_enable_history") and not table_exists("extension_enable_history"):
            conn.execute("ALTER TABLE pack_enable_history RENAME TO extension_enable_history")
        if table_exists("pack_grants") and not table_exists("extension_grants"):
            conn.execute("ALTER TABLE pack_grants RENAME TO extension_grants")

        for table in ("extensions", "extension_enable_history", "extension_grants", "audit"):
            if not table_exists(table):
                continue
            existing = columns(table)
            for old_name, new_name in (
                ("pack_id", "extension_id"),
                ("pack_version", "extension_version"),
            ):
                if old_name in existing and new_name not in existing:
                    conn.execute(f"ALTER TABLE {table} RENAME COLUMN {old_name} TO {new_name}")

        if table_exists("extensions") and columns("extensions") >= {"type", "manifest_json"}:
            rows = conn.execute(
                "SELECT extension_id, version, manifest_json FROM extensions WHERE type='bundle'"
            ).fetchall()
            for row in rows:
                try:
                    manifest = json.loads(row["manifest_json"])
                except (TypeError, json.JSONDecodeError):
                    manifest = None
                if isinstance(manifest, dict):
                    manifest["type"] = "plugin"
                conn.execute(
                    "UPDATE extensions SET type='plugin', manifest_json=? WHERE extension_id=? AND version=?",
                    (
                        json.dumps(manifest, ensure_ascii=False, separators=(",", ":"))
                        if manifest is not None
                        else row["manifest_json"],
                        row["extension_id"],
                        row["version"],
                    ),
                )

    @staticmethod
    def _migrate(conn: sqlite3.Connection) -> None:
        """Add v1.3 columns to databases created by earlier versions."""

        def columns(table: str) -> set[str]:
            return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}

        additions: dict[str, list[tuple[str, str]]] = {
            "sessions": [
                ("workspace", "TEXT"),
                ("provider_id", "TEXT"),
                ("model", "TEXT"),
                ("reasoning_effort", "TEXT"),
                ("permission_mode", "TEXT NOT NULL DEFAULT 'workspace_write'"),
            ],
            "messages": [
                ("reasoning_content", "TEXT NOT NULL DEFAULT ''"),
                ("attachments_json", "TEXT NOT NULL DEFAULT '[]'"),
                ("run_id", "TEXT"),
            ],
            "audit": [("run_id", "TEXT")],
            "providers": [
                ("max_output_tokens", "INTEGER NOT NULL DEFAULT 8192"),
                ("max_context_tokens", "INTEGER NOT NULL DEFAULT 128000"),
            ],
            "attachments": [
                ("sha256", "TEXT NOT NULL DEFAULT ''"),
                ("original_size", "INTEGER NOT NULL DEFAULT 0"),
                ("original_mime", "TEXT NOT NULL DEFAULT ''"),
                ("width", "INTEGER"),
                ("height", "INTEGER"),
            ],
        }
        for table, definitions in additions.items():
            existing = columns(table)
            for name, declaration in definitions:
                if name not in existing:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {declaration}")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_audit_run ON audit(run_id)")

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys=ON")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    # ---- settings -------------------------------------------------------

    def get_setting(self, key: str, default: str | None = None) -> str | None:
        with self.connect() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO settings(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )

    # ---- sessions & messages -------------------------------------------

    def create_session(
        self,
        title: str = "New chat",
        *,
        workspace: str | None = None,
        provider_id: str | None = None,
        model: str | None = None,
        reasoning_effort: str | None = None,
        permission_mode: str = "workspace_write",
    ) -> dict[str, Any]:
        session_id = uuid.uuid4().hex
        now = utcnow()
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO sessions(id, title, created_at, updated_at, workspace, provider_id, "
                "model, reasoning_effort, permission_mode) VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    session_id,
                    title,
                    now,
                    now,
                    workspace,
                    provider_id,
                    model,
                    reasoning_effort,
                    permission_mode,
                ),
            )
        return self.get_session_meta(session_id)

    def get_session_meta(self, session_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone()
        return dict(row) if row else None

    def list_sessions(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT s.*, "
                "(SELECT content FROM messages m WHERE m.session_id=s.id "
                " ORDER BY m.id DESC LIMIT 1) AS preview, "
                "(SELECT COUNT(*) FROM messages m WHERE m.session_id=s.id) AS message_count "
                "FROM sessions s ORDER BY s.updated_at DESC"
            ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            preview = item.get("preview") or ""
            item["preview"] = " ".join(preview.split())[:120]
            result.append(item)
        return result

    def add_message(
                self,
                session_id: str,
                role: str,
                content: str,
                *,
                reasoning_content: str = "",
                attachments: list[dict[str, Any]] | None = None,
                run_id: str | None = None,
            ) -> dict[str, Any]:
        now = utcnow()
        attachments_json = self.dumps(attachments or [])
        with self.connect() as conn:
            cur = conn.execute(
                "INSERT INTO messages(session_id, role, content, reasoning_content, "
                "attachments_json, run_id, created_at) VALUES(?,?,?,?,?,?,?)",
                (
                    session_id,
                    role,
                    content,
                    reasoning_content,
                    attachments_json,
                    run_id,
                    now,
                ),
            )
            conn.execute(
                "UPDATE sessions SET updated_at=? WHERE id=?", (now, session_id)
            )
            meta = conn.execute(
                "SELECT title FROM sessions WHERE id=?", (session_id,)
            ).fetchone()
            if meta and meta["title"] == "New chat" and role == "user":
                title = " ".join(content.split())[:48] or "New chat"
                conn.execute("UPDATE sessions SET title=? WHERE id=?", (title, session_id))
        return {
            "id": cur.lastrowid,
            "session_id": session_id,
            "role": role,
            "content": content,
            "reasoning_content": reasoning_content,
            "attachments": attachments or [],
            "run_id": run_id,
            "created_at": now,
        }

    def list_messages(self, session_id: str) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT id, session_id, role, content, reasoning_content, "
                "attachments_json, run_id, created_at "
                "FROM messages "
                "WHERE session_id=? ORDER BY id",
                (session_id,),
            ).fetchall()
        messages: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            raw_attachments = item.pop("attachments_json", "[]")
            try:
                item["attachments"] = json.loads(raw_attachments or "[]")
            except json.JSONDecodeError:
                item["attachments"] = []
            item.setdefault("run_id", None)
            item["deliverables"] = []
            messages.append(item)
        deliverables_by_run: dict[str, list[dict[str, Any]]] = {}
        for deliverable in self.list_deliverables(session_id):
            deliverables_by_run.setdefault(deliverable["run_id"], []).append(deliverable)
        for item in messages:
            if item.get("role") == "assistant" and item.get("run_id"):
                item["deliverables"] = deliverables_by_run.get(item["run_id"], [])
        return messages

    def add_deliverables(
        self,
        session_id: str,
        run_id: str,
        items: list[dict[str, Any]],
    ) -> int:
        """Record or refresh deliverables for one run; one row per absolute path."""
        if not items:
            return 0
        now = utcnow()
        with self.connect() as conn:
            count = 0
            for item in items:
                path = str(item["path"])
                existing = conn.execute(
                    "SELECT id FROM deliverables WHERE run_id=? AND path=?",
                    (run_id, path),
                ).fetchone()
                if existing:
                    conn.execute(
                        "UPDATE deliverables SET name=?, kind=?, size=?, mtime_ns=? "
                        "WHERE id=?",
                        (
                            str(item["name"]),
                            str(item["kind"]),
                            int(item["size"]),
                            int(item.get("mtime_ns") or 0),
                            existing["id"],
                        ),
                    )
                else:
                    conn.execute(
                        "INSERT INTO deliverables("
                        "id, session_id, run_id, path, name, kind, size, mtime_ns, created_at"
                        ") VALUES(?,?,?,?,?,?,?,?,?)",
                        (
                            uuid.uuid4().hex,
                            session_id,
                            run_id,
                            path,
                            str(item["name"]),
                            str(item["kind"]),
                            int(item["size"]),
                            int(item.get("mtime_ns") or 0),
                            now,
                        ),
                    )
                count += 1
            conn.execute("UPDATE sessions SET updated_at=? WHERE id=?", (now, session_id))
            return count

    def list_deliverables(
        self,
        session_id: str,
        run_id: str | None = None,
    ) -> list[dict[str, Any]]:
        with self.connect() as conn:
            if run_id:
                rows = conn.execute(
                    "SELECT id, session_id, run_id, path, name, kind, size, mtime_ns, created_at "
                    "FROM deliverables WHERE session_id=? AND run_id=? ORDER BY rowid",
                    (session_id, run_id),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT id, session_id, run_id, path, name, kind, size, mtime_ns, created_at "
                    "FROM deliverables WHERE session_id=? ORDER BY rowid",
                    (session_id,),
                ).fetchall()
        result: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            try:
                item["exists"] = Path(item["path"]).is_file()
            except OSError:
                item["exists"] = False
            result.append(item)
        return result

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        meta = self.get_session_meta(session_id)
        if meta is None:
            return None
        meta["messages"] = self.list_messages(session_id)
        return meta

    def delete_session(self, session_id: str) -> bool:
        session = self.get_session_meta(session_id)
        if session is None:
            return False
        with self.connect() as conn:
            attachment_ids = [
                str(row["id"])
                for row in conn.execute(
                    "SELECT id FROM attachments WHERE session_id=?", (session_id,)
                ).fetchall()
            ]
            run_ids = [
                str(row["id"])
                for row in conn.execute(
                    "SELECT id FROM runs WHERE session_id=?", (session_id,)
                ).fetchall()
            ]
        with self.connect() as conn:
            conn.execute("DELETE FROM audit WHERE session_id=?", (session_id,))
            conn.execute("DELETE FROM runs WHERE session_id=?", (session_id,))
            conn.execute("DELETE FROM attachments WHERE session_id=?", (session_id,))
            cur = conn.execute("DELETE FROM sessions WHERE id=?", (session_id,))
        attachments_dir = self.data_dir / "attachments" / session_id
        shutil.rmtree(attachments_dir, ignore_errors=True)
        workspace = str(session.get("workspace") or "")
        if workspace:
            mirror_root = Path(workspace) / ".ccwerner" / "attachments"
            for attachment_id in attachment_ids:
                try:
                    candidate = (mirror_root / attachment_id).resolve()
                    if candidate.is_relative_to(mirror_root.resolve()):
                        shutil.rmtree(candidate, ignore_errors=True)
                except OSError:
                    continue
        # Content-addressed objects may be shared by multiple sessions. Only
        # this session's rows were deleted above; GC removes now-unreferenced bytes.
        try:
            from ccwerner.core.attachments import gc_attachment_objects

            gc_attachment_objects(self)
        except Exception:  # noqa: BLE001 - session deletion must not fail on GC
            pass
        try:
            from ccwerner.core.diagnostics import delete_run_artifacts

            for run_id in run_ids:
                delete_run_artifacts(self.data_dir, run_id)
        except Exception:  # noqa: BLE001
            pass
        checkpoints = self.data_dir / "checkpoints.sqlite"
        if checkpoints.exists():
            try:
                with sqlite3.connect(checkpoints) as conn:
                    conn.execute("DELETE FROM writes WHERE thread_id=?", (session_id,))
                    conn.execute("DELETE FROM checkpoints WHERE thread_id=?", (session_id,))
            except sqlite3.Error:
                pass
        return cur.rowcount > 0

    def update_session(self, session_id: str, **fields: Any) -> dict[str, Any] | None:
        allowed = {
            "title",
            "workspace",
            "provider_id",
            "model",
            "reasoning_effort",
            "permission_mode",
        }
        updates = {key: value for key, value in fields.items() if key in allowed}
        if not updates:
            return self.get_session_meta(session_id)
        if "title" in updates:
            title = str(updates["title"] or "").strip()
            if not title:
                raise ValueError("Session title must not be empty")
            updates["title"] = title[:120]
        assignments = ", ".join(f"{key}=?" for key in updates)
        with self.connect() as conn:
            conn.execute(
                f"UPDATE sessions SET {assignments} WHERE id=?",
                (*updates.values(), session_id),
            )
        return self.get_session_meta(session_id)

    # ---- runs -----------------------------------------------------------

    def create_run(self, run_id: str, session_id: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO runs(id, session_id, status, started_at) VALUES(?,?,?,?)",
                (run_id, session_id, "running", utcnow()),
            )

    def finish_run(
        self, run_id: str, status: str, *, error: str | None = None, tool_calls: int = 0
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE runs SET status=?, finished_at=?, error=?, tool_calls=? WHERE id=?",
                (status, utcnow(), error, tool_calls, run_id),
            )

    def recover_interrupted_runs(self) -> int:
        """Mark runs left active by a previous sidecar process as failed."""
        with self.connect() as conn:
            cursor = conn.execute(
                "UPDATE runs SET status='failed', finished_at=?, "
                "error=COALESCE(error, ?) WHERE status='running'",
                (
                    utcnow(),
                    "应用上次关闭时运行被中断。可以重新发送消息继续处理。",
                ),
            )
            return int(cursor.rowcount or 0)

    def list_runs(self, session_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        with self.connect() as conn:
            if session_id:
                rows = conn.execute(
                    "SELECT * FROM runs WHERE session_id=? ORDER BY started_at DESC LIMIT ?",
                    (session_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM runs ORDER BY started_at DESC LIMIT ?", (limit,)
                ).fetchall()
        return [dict(r) for r in rows]

    def delete_run(self, run_id: str) -> bool:
        run = self.get_run(run_id)
        if run is None:
            return False
        with self.connect() as conn:
            conn.execute("DELETE FROM audit WHERE run_id=?", (run_id,))
            if run.get("finished_at"):
                conn.execute(
                    "DELETE FROM audit WHERE run_id IS NULL AND session_id=? AND ts BETWEEN ? AND ?",
                    (run["session_id"], run["started_at"], run["finished_at"]),
                )
            cur = conn.execute("DELETE FROM runs WHERE id=?", (run_id,))
        return cur.rowcount > 0

    def clear_logs(self) -> dict[str, int]:
        with self.connect() as conn:
            audit_count = conn.execute("DELETE FROM audit").rowcount
            run_count = conn.execute("DELETE FROM runs").rowcount
        return {"runs_deleted": run_count, "audit_deleted": audit_count}

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
            if not row:
                return None
            run = dict(row)
            run["audit"] = [
                dict(a)
                for a in conn.execute(
                    "SELECT ts, run_id, extension_id, extension_version, permission, scope, decision, summary "
                    "FROM audit WHERE session_id=? AND (run_id=? OR (run_id IS NULL AND ts BETWEEN ? AND COALESCE(?, ?))) "
                    "ORDER BY id",
                    (
                        run["session_id"],
                        run["id"],
                        run["started_at"],
                        run["finished_at"],
                        utcnow(),
                    ),
                ).fetchall()
            ]
        return run

    # ---- grants & audit --------------------------------------------------

    def add_grant(self, workspace: str, extension_id: str, version: str, permission: str, scope: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO extension_grants"
                "(workspace, extension_id, version, permission, scope, created_at) VALUES(?,?,?,?,?,?)",
                (workspace, extension_id, version, permission, scope, utcnow()),
            )

    def find_grant(self, workspace: str, extension_id: str, version: str, permission: str, scope: str) -> bool:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM extension_grants WHERE workspace=? AND extension_id=? AND version=? "
                "AND permission=? AND scope=?",
                (workspace, extension_id, version, permission, scope),
            ).fetchone()
        return row is not None

    def list_grants(self, workspace: str) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT extension_id, version, permission, scope, created_at FROM extension_grants "
                "WHERE workspace=? ORDER BY extension_id, version, permission, scope",
                (workspace,),
            ).fetchall()
        return [dict(r) for r in rows]

    def revoke_grant(self, workspace: str, extension_id: str, version: str, permission: str, scope: str) -> bool:
        with self.connect() as conn:
            cur = conn.execute(
                "DELETE FROM extension_grants WHERE workspace=? AND extension_id=? AND version=? "
                "AND permission=? AND scope=?",
                (workspace, extension_id, version, permission, scope),
            )
        return cur.rowcount > 0

    def add_audit(
        self,
        *,
        session_id: str | None,
        run_id: str | None = None,
        extension_id: str | None,
        extension_version: str | None,
        permission: str,
        scope: str,
        decision: str,
        summary: str = "",
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO audit(ts, session_id, run_id, extension_id, extension_version, permission, scope, "
                "decision, summary) VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    utcnow(),
                    session_id,
                    run_id,
                    extension_id,
                    extension_version,
                    permission,
                    scope,
                    decision,
                    summary[:500],
                ),
            )

    def list_audit(self, limit: int = 200) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]

    # ---- raw helpers used by the extension manager -------------------------

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        with self.connect() as conn:
            conn.execute(sql, params)

    def fetchall(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        with self.connect() as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def fetchone(self, sql: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(sql, params).fetchone()
        return dict(row) if row else None

    @staticmethod
    def dumps(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
