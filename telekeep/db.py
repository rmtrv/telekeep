from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS videos (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    category TEXT NOT NULL,
    media_type TEXT NOT NULL DEFAULT 'video',
    rel_path TEXT NOT NULL UNIQUE,
    thumb_rel_path TEXT DEFAULT '',
    source_type TEXT NOT NULL,
    source_url TEXT DEFAULT '',
    source_chat TEXT DEFAULT '',
    telegram_file_unique_id TEXT DEFAULT '',
    file_size INTEGER NOT NULL DEFAULT 0,
    duration REAL DEFAULT NULL,
    width INTEGER DEFAULT NULL,
    height INTEGER DEFAULT NULL,
    favorite INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_videos_category ON videos(category);
CREATE INDEX IF NOT EXISTS idx_videos_created_at ON videos(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_videos_tg_uid ON videos(telegram_file_unique_id);
"""


class VideoDatabase:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)
            cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(videos)").fetchall()
            }
            if "media_type" not in cols:
                conn.execute(
                    "ALTER TABLE videos ADD COLUMN media_type TEXT NOT NULL DEFAULT 'video'"
                )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_videos_media_type ON videos(media_type)"
            )

    @staticmethod
    def _row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        d = dict(row)
        d["favorite"] = bool(d["favorite"])
        return d

    def insert_video(self, record: dict[str, Any]) -> dict[str, Any]:
        payload = {
            "id": record["id"],
            "title": record["title"],
            "category": record["category"],
            "media_type": record.get("media_type", "video"),
            "rel_path": record["rel_path"],
            "thumb_rel_path": record.get("thumb_rel_path", ""),
            "source_type": record.get("source_type", "local_upload"),
            "source_url": record.get("source_url", ""),
            "source_chat": record.get("source_chat", ""),
            "telegram_file_unique_id": record.get("telegram_file_unique_id", ""),
            "file_size": int(record.get("file_size", 0) or 0),
            "duration": record.get("duration"),
            "width": record.get("width"),
            "height": record.get("height"),
            "favorite": 1 if record.get("favorite") else 0,
            "notes": record.get("notes", ""),
            "created_at": record.get("created_at") or utc_now_iso(),
        }
        cols = ", ".join(payload.keys())
        placeholders = ", ".join(f":{k}" for k in payload.keys())
        with self._connect() as conn:
            conn.execute(f"INSERT INTO videos ({cols}) VALUES ({placeholders})", payload)
        saved = self.get_video(payload["id"])
        assert saved is not None
        return saved

    def get_video(self, video_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM videos WHERE id = ?", (video_id,)).fetchone()
        return self._row_to_dict(row)

    def get_by_rel_path(self, rel_path: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM videos WHERE rel_path = ?", (rel_path,)
            ).fetchone()
        return self._row_to_dict(row)

    def get_by_telegram_unique_id(self, unique_id: str) -> dict[str, Any] | None:
        if not unique_id:
            return None
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM videos WHERE telegram_file_unique_id = ? LIMIT 1",
                (unique_id,),
            ).fetchone()
        return self._row_to_dict(row)

    def list_videos(
        self,
        *,
        category: str | None = None,
        media_type: str | None = None,
        favorite_only: bool = False,
        query: str = "",
        sort: str = "newest",
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []

        if category and category.lower() != "all":
            clauses.append("category = ?")
            params.append(category)

        if media_type and media_type.lower() in ("video", "image"):
            clauses.append("media_type = ?")
            params.append(media_type.lower())

        if favorite_only:
            clauses.append("favorite = 1")

        if query.strip():
            like = f"%{query.strip()}%"
            clauses.append("(title LIKE ? OR notes LIKE ? OR rel_path LIKE ? OR source_chat LIKE ?)")
            params.extend([like, like, like, like])

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""

        order_map = {
            "newest": "created_at DESC",
            "oldest": "created_at ASC",
            "largest": "file_size DESC, created_at DESC",
            "longest": "COALESCE(duration, 0) DESC, created_at DESC",
            "title": "LOWER(title) ASC",
        }
        order_sql = order_map.get(sort, "created_at DESC")

        sql = f"SELECT * FROM videos {where_sql} ORDER BY {order_sql} LIMIT ?"
        params.append(limit)

        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_to_dict(r) for r in rows if r is not None]

    def update_video(self, video_id: str, **fields: Any) -> dict[str, Any] | None:
        allowed = {"title", "category", "rel_path", "thumb_rel_path", "favorite", "notes"}
        updates: dict[str, Any] = {}
        for k, v in fields.items():
            if k not in allowed:
                continue
            if k == "favorite":
                updates[k] = 1 if v else 0
            else:
                updates[k] = v
        if not updates:
            return self.get_video(video_id)

        set_sql = ", ".join(f"{k} = :{k}" for k in updates)
        updates["id"] = video_id
        with self._connect() as conn:
            conn.execute(f"UPDATE videos SET {set_sql} WHERE id = :id", updates)
        return self.get_video(video_id)

    def rename_category(self, old_category: str, new_category: str) -> int:
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE videos SET category = ?, rel_path = ? || substr(rel_path, ?) WHERE category = ?",
                (
                    new_category,
                    f"{new_category}/",
                    len(old_category) + 2,
                    old_category,
                ),
            )
            return cur.rowcount

    def delete_video(self, video_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM videos WHERE id = ?", (video_id,))
            return cur.rowcount > 0

    def stats(self, configured_categories: list[str] | None = None) -> dict[str, Any]:
        with self._connect() as conn:
            totals = conn.execute(
                "SELECT COUNT(*) AS count, COALESCE(SUM(file_size), 0) AS bytes, "
                "COALESCE(SUM(CASE WHEN favorite = 1 THEN 1 ELSE 0 END), 0) AS favorites, "
                "COALESCE(SUM(CASE WHEN media_type = 'video' THEN 1 ELSE 0 END), 0) AS video_count, "
                "COALESCE(SUM(CASE WHEN media_type = 'image' THEN 1 ELSE 0 END), 0) AS image_count "
                "FROM videos"
            ).fetchone()
            cat_rows = conn.execute(
                "SELECT category, COUNT(*) AS count, COALESCE(SUM(file_size), 0) AS bytes "
                "FROM videos GROUP BY category"
            ).fetchall()

        by_category: dict[str, dict[str, int]] = {}
        for cat in configured_categories or []:
            by_category[cat] = {"count": 0, "bytes": 0}
        for row in cat_rows:
            by_category[row["category"]] = {
                "count": int(row["count"]),
                "bytes": int(row["bytes"]),
            }

        return {
            "total_count": int(totals["count"]),
            "total_bytes": int(totals["bytes"]),
            "favorites_count": int(totals["favorites"]),
            "video_count": int(totals["video_count"]),
            "image_count": int(totals["image_count"]),
            "categories": by_category,
        }
