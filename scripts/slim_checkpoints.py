"""Opt-in maintenance: archive and prune legacy LangGraph checkpoints.

The 0.2 runtime no longer persists image base64, but old checkpoints may still
contain it. Close CCWerner, run a dry-run first, then pass --apply to back up
the checkpoint database and delete checkpoint state for selected finished
sessions. UI messages, deliverables, attachments and audit rows are retained.
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from ccwerner.core.storage import Store  # noqa: E402


@dataclass
class Candidate:
    session_id: str
    title: str
    checkpoints: int
    checkpoint_bytes: int
    writes: int


def inspect_candidates(
    store: Store,
    checkpoint_db: Path,
    *,
    session_ids: list[str] | None,
    before: str | None,
) -> list[Candidate]:
    if not checkpoint_db.is_file():
        return []
    cutoff = None
    if before:
        try:
            cutoff = datetime.fromisoformat(before.replace("Z", "+00:00")).astimezone(UTC)
        except ValueError as exc:
            raise SystemExit("--before must be an ISO date/time, for example 2027-01-02") from exc
    with sqlite3.connect(str(checkpoint_db), timeout=2) as conn:
        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if "checkpoints" not in tables:
            return []
        candidates: list[Candidate] = []
        for session in store.list_sessions():
            sid = str(session["id"])
            if session_ids is not None and sid not in session_ids:
                continue
            if any(run["status"] == "running" for run in store.list_runs(sid, 5000)):
                continue
            if cutoff is not None:
                finished = [
                    run.get("finished_at") or run.get("started_at") or ""
                    for run in store.list_runs(sid, 5000)
                ]
                if not finished:
                    continue
                try:
                    last = max(datetime.fromisoformat(value).astimezone(UTC) for value in finished)
                except ValueError:
                    continue
                if last >= cutoff:
                    continue
            row = conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(LENGTH(checkpoint)+COALESCE(LENGTH(metadata),0)),0) "
                "FROM checkpoints WHERE thread_id=?",
                (sid,),
            ).fetchone()
            write_count = (
                conn.execute("SELECT COUNT(*) FROM writes WHERE thread_id=?", (sid,)).fetchone()[0]
                if "writes" in tables
                else 0
            )
            if row[0] or write_count:
                candidates.append(
                    Candidate(sid, str(session.get("title") or ""), row[0], int(row[1]), write_count)
                )
        return candidates


def _backup_database(checkpoint_db: Path, backup_path: Path) -> None:
    backup_path.parent.mkdir(parents=True, exist_ok=True)
    if backup_path.exists():
        raise SystemExit(f"Backup already exists: {backup_path}")
    with sqlite3.connect(str(checkpoint_db), timeout=5) as source:
        with sqlite3.connect(str(backup_path)) as destination:
            source.backup(destination)
    with sqlite3.connect(str(backup_path)) as check:
        if check.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise SystemExit("Backup integrity check failed; nothing was deleted")


def prune(data_dir: Path, candidates: list[Candidate], *, apply: bool) -> dict[str, object]:
    checkpoint_db = data_dir / "checkpoints.sqlite"
    report: dict[str, object] = {
        "checkpoint_db": str(checkpoint_db),
        "candidate_sessions": len(candidates),
        "candidate_checkpoints": sum(c.checkpoints for c in candidates),
        "candidate_writes": sum(c.writes for c in candidates),
        "candidate_bytes": sum(c.checkpoint_bytes for c in candidates),
        "applied": False,
        "backup": None,
    }
    if not apply or not candidates:
        return report
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    backup = data_dir / "backups" / f"checkpoints-before-slim-{stamp}.sqlite"
    _backup_database(checkpoint_db, backup)
    report["backup"] = str(backup)
    ids = [(c.session_id,) for c in candidates]
    with sqlite3.connect(str(checkpoint_db), timeout=5) as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.executemany("DELETE FROM writes WHERE thread_id=?", ids)
            conn.executemany("DELETE FROM checkpoints WHERE thread_id=?", ids)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    with sqlite3.connect(str(checkpoint_db), timeout=5, isolation_level=None) as conn:
        conn.execute("VACUUM")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    report["applied"] = True
    report["db_bytes_after"] = checkpoint_db.stat().st_size
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", required=True, type=Path)
    parser.add_argument("--session", action="append", dest="session_ids")
    parser.add_argument("--before", help="Only sessions whose latest run ended before this ISO time")
    parser.add_argument("--apply", action="store_true", help="Back up, delete selected state, and VACUUM")
    args = parser.parse_args(argv)
    data_dir = args.data_dir.expanduser().resolve()
    if not data_dir.is_dir():
        raise SystemExit(f"Data directory not found: {data_dir}")
    store = Store(data_dir)
    candidates = inspect_candidates(
        store,
        data_dir / "checkpoints.sqlite",
        session_ids=args.session_ids,
        before=args.before,
    )
    if args.session_ids:
        known = {c.session_id for c in store.list_sessions()}
        missing = [sid for sid in args.session_ids if sid not in known]
        if missing:
            raise SystemExit(f"Unknown session id(s): {', '.join(missing)}")
    for c in candidates:
        print(
            f"{c.session_id}  checkpoints={c.checkpoints} writes={c.writes} "
            f"approx_bytes={c.checkpoint_bytes}  {c.title[:60]}"
        )
    report = prune(data_dir, candidates, apply=args.apply)
    print(report)
    if not args.apply and candidates:
        print("Dry run only. Close CCWerner, then re-run with --apply to create a backup and prune.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
