from __future__ import annotations

import sqlite3
from pathlib import Path

from ccwerner.core.storage import Store


def test_session_fields_messages_and_cascade(store: Store, tmp_path: Path) -> None:
    session = store.create_session(
        "Rename me",
        workspace=str(tmp_path),
        provider_id="custom",
        model="qwen4",
        reasoning_effort="high",
        permission_mode="full_access",
    )
    assert session["workspace"] == str(tmp_path)
    assert session["permission_mode"] == "full_access"
    assert session["reasoning_effort"] == "high"

    updated = store.update_session(
        session["id"], title="Renamed", permission_mode="view_only", model=None
    )
    assert updated["title"] == "Renamed"
    assert updated["permission_mode"] == "view_only"
    assert updated["model"] is None

    attachments = [{"id": "a1", "name": "note.md", "kind": "text"}]
    store.add_message(
        session["id"], "assistant", "answer", reasoning_content="thinking", attachments=attachments
    )
    messages = store.list_messages(session["id"])
    assert messages[-1]["reasoning_content"] == "thinking"
    assert messages[-1]["attachments"] == attachments

    store.create_run("run-1", session["id"])
    store.add_audit(
        session_id=session["id"],
        run_id="run-1",
        extension_id=None,
        extension_version=None,
        permission="shell.exec",
        scope="workspace",
        decision="allowed:full_access",
        summary="echo hi",
    )
    store.finish_run("run-1", "completed", tool_calls=1)

    checkpoints = store.data_dir / "checkpoints.sqlite"
    with sqlite3.connect(checkpoints) as conn:
        conn.execute("CREATE TABLE writes(thread_id TEXT, value TEXT)")
        conn.execute("CREATE TABLE checkpoints(thread_id TEXT, value TEXT)")
        conn.execute("INSERT INTO writes VALUES(?, ?)", (session["id"], "x"))
        conn.execute("INSERT INTO checkpoints VALUES(?, ?)", (session["id"], "x"))

    assert store.delete_session(session["id"]) is True
    assert store.get_session_meta(session["id"]) is None
    assert store.list_messages(session["id"]) == []
    assert store.list_runs(session["id"]) == []
    assert store.fetchall("SELECT * FROM audit WHERE session_id=?", (session["id"],)) == []
    with sqlite3.connect(checkpoints) as conn:
        assert conn.execute("SELECT COUNT(*) FROM writes WHERE thread_id=?", (session["id"],)).fetchone()[0] == 0
        assert (
            conn.execute("SELECT COUNT(*) FROM checkpoints WHERE thread_id=?", (session["id"],)).fetchone()[0]
            == 0
        )
    assert store.delete_session(session["id"]) is False


def test_run_log_delete_and_clear(store: Store, tmp_path: Path) -> None:
    session = store.create_session("Logs", workspace=str(tmp_path))
    store.create_run("run-1", session["id"])
    store.add_audit(
        session_id=session["id"],
        run_id="run-1",
        extension_id=None,
        extension_version=None,
        permission="shell.exec",
        scope="workspace",
        decision="allowed:full_access",
        summary="echo",
    )
    store.finish_run("run-1", "completed")
    store.create_run("run-2", session["id"])
    store.add_audit(
        session_id=session["id"],
        run_id="run-2",
        extension_id=None,
        extension_version=None,
        permission="shell.exec",
        scope="workspace",
        decision="denied",
        summary="rm",
    )
    store.finish_run("run-2", "failed", error="denied")
    assert store.get_run("run-1") and store.get_run("run-2")

    assert store.delete_run("run-1") is True
    assert store.get_run("run-1") is None
    with store.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM audit WHERE run_id=?", ("run-1",)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM audit WHERE run_id=?", ("run-2",)).fetchone()[0] == 1

    cleared = store.clear_logs()
    assert cleared["runs_deleted"] == 1
    assert cleared["audit_deleted"] == 1
    assert store.list_runs() == []
    with store.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM audit").fetchone()[0] == 0
    assert store.get_session_meta(session["id"]) is not None


def test_legacy_run_audit_removed_by_time_window(store: Store, tmp_path: Path) -> None:
    session = store.create_session("Legacy", workspace=str(tmp_path))
    store.create_run("run-legacy", session["id"])
    store.add_audit(
        session_id=session["id"],
        extension_id="demo",
        extension_version="1.0.0",
        permission="fs.write",
        scope="workspace",
        decision="allowed:once",
        summary="legacy",
    )
    store.finish_run("run-legacy", "completed")
    run = store.get_run("run-legacy")
    assert run and run["audit"]
    assert store.delete_run("run-legacy") is True
    assert store.list_audit() == []
