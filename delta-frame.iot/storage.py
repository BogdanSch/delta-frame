from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class OfflineQueueStore:
    """Персистентна SQLite-черга офлайн-сесій і кеш еталонних параметрів інструментів."""

    def __init__(self, storage_dir: Path) -> None:
        self.storage_dir = storage_dir
        self.db_path = storage_dir / "queue.db"
        self.photos_dir = storage_dir / "buffer"
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        self.photos_dir.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS queued_sessions (
                    id TEXT PRIMARY KEY,
                    tool_id TEXT NOT NULL,
                    worker_id INTEGER,
                    session_type TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'PENDING',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    next_retry_at TEXT,
                    last_error TEXT,
                    synced_at TEXT
                );

                CREATE TABLE IF NOT EXISTS queued_photos (
                    id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL REFERENCES queued_sessions(id) ON DELETE CASCADE,
                    angle_id INTEGER NOT NULL,
                    local_path TEXT NOT NULL,
                    source_device TEXT NOT NULL DEFAULT 'IOT',
                    measured_distance_cm REAL NOT NULL,
                    measured_lux INTEGER NOT NULL,
                    is_telemetry_valid INTEGER NOT NULL,
                    quality_score REAL NOT NULL,
                    sharpness REAL NOT NULL,
                    timestamp TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS tool_cache (
                    qr_code TEXT PRIMARY KEY,
                    payload_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )

    def cache_tool(self, qr_code: str, tool_payload: dict[str, Any]) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO tool_cache (qr_code, payload_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(qr_code) DO UPDATE SET
                    payload_json = excluded.payload_json,
                    updated_at = excluded.updated_at
                """,
                (qr_code, json.dumps(tool_payload, ensure_ascii=False), utc_now_iso()),
            )

    def get_cached_tool(self, qr_code: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json FROM tool_cache WHERE qr_code = ?",
                (qr_code,),
            ).fetchone()
        return json.loads(row["payload_json"]) if row else None

    def enqueue_session(
        self,
        *,
        session_id: str,
        tool_id: str,
        worker_id: int | None,
        session_type: str,
        created_at: str,
        photos: list[dict[str, Any]],
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO queued_sessions (id, tool_id, worker_id, session_type, created_at, status)
                VALUES (?, ?, ?, ?, ?, 'PENDING')
                """,
                (session_id, tool_id, worker_id, session_type, created_at),
            )
            conn.executemany(
                """
                INSERT INTO queued_photos (
                    id, session_id, angle_id, local_path, source_device,
                    measured_distance_cm, measured_lux, is_telemetry_valid,
                    quality_score, sharpness, timestamp
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        p["id"],
                        session_id,
                        p["angle_id"],
                        p["local_path"],
                        p.get("source_device", "IOT"),
                        p["measured_distance_cm"],
                        p["measured_lux"],
                        1 if p["is_telemetry_valid"] else 0,
                        p["quality_score"],
                        p["sharpness"],
                        p["timestamp"],
                    )
                    for p in photos
                ],
            )

    def get_due_sessions(self, now_iso: str | None = None, limit: int = 10) -> list[tuple[dict[str, Any], list[dict[str, Any]]]]:
        now_val = now_iso or utc_now_iso()
        with self._connect() as conn:
            session_rows = conn.execute(
                """
                SELECT * FROM queued_sessions
                WHERE status IN ('PENDING', 'FAILED')
                  AND (next_retry_at IS NULL OR next_retry_at <= ?)
                ORDER BY created_at ASC
                LIMIT ?
                """,
                (now_val, limit),
            ).fetchall()

            result: list[tuple[dict[str, Any], list[dict[str, Any]]]] = []
            for s_row in session_rows:
                p_rows = conn.execute(
                    "SELECT * FROM queued_photos WHERE session_id = ? ORDER BY angle_id ASC",
                    (s_row["id"],),
                ).fetchall()
                result.append((dict(s_row), [dict(p) for p in p_rows]))
            return result

    def build_manifest(
        self,
        session_row: dict[str, Any],
        photo_rows: list[dict[str, Any]],
    ) -> tuple[dict[str, Any], list[tuple[str, Path]]]:
        """Формує контракт POST /api/v1/sessions/batch-sync/."""
        manifest_photos: list[dict[str, Any]] = []
        file_pairs: list[tuple[str, Path]] = []

        for idx, photo in enumerate(photo_rows):
            field_name = f"photo_{idx}"
            manifest_photos.append(
                {
                    "id": photo["id"],
                    "angle_id": photo["angle_id"],
                    "file_field": field_name,
                    "source_device": photo["source_device"],
                    "measured_distance_cm": photo["measured_distance_cm"],
                    "measured_lux": photo["measured_lux"],
                    "timestamp": photo["timestamp"],
                }
            )
            file_pairs.append((field_name, Path(photo["local_path"])))

        manifest = {
            "id": session_row["id"],
            "tool_id": session_row["tool_id"],
            "worker_id": session_row["worker_id"],
            "session_type": session_row["session_type"],
            "created_at": session_row["created_at"],
            "complete": False,
            "conclusion": "UNVERIFIED",
            "photos": manifest_photos,
        }
        return manifest, file_pairs

    def mark_synced(self, session_id: str) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE queued_sessions
                SET status = 'SYNCED', synced_at = ?, last_error = NULL, next_retry_at = NULL
                WHERE id = ?
                """,
                (utc_now_iso(), session_id),
            )

    def mark_failed(self, session_id: str, error_msg: str, next_retry_at: str) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE queued_sessions
                SET status = 'FAILED',
                    attempts = attempts + 1,
                    last_error = ?,
                    next_retry_at = ?
                WHERE id = ?
                """,
                (error_msg[:500], next_retry_at, session_id),
            )

    def get_stats(self) -> dict[str, int]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM queued_sessions GROUP BY status"
            ).fetchall()
            total_photos = conn.execute("SELECT COUNT(*) FROM queued_photos").fetchone()[0]

        counts = {"PENDING": 0, "FAILED": 0, "SYNCED": 0}
        for row in rows:
            counts[row["status"]] = int(row["cnt"])
        return {
            "pending": counts["PENDING"],
            "failed": counts["FAILED"],
            "synced": counts["SYNCED"],
            "total_photos": int(total_photos),
        }