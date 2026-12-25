from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import json
from pathlib import Path
import sqlite3


@dataclass
class LedgerRow:
    id: int
    sha256: str
    source_path: str
    dest_path: str | None
    subject: str | None
    capture_time: str
    time_source: str
    uncertain: bool
    included: bool
    synced: bool
    batch_id: str | None
    item_type: str
    class_date: str
    created_at: str


class Ledger:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        self._init_schema()

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> Ledger:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def _init_schema(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS photos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sha256 TEXT NOT NULL UNIQUE,
                source_path TEXT NOT NULL,
                dest_path TEXT,
                subject TEXT,
                capture_time TEXT NOT NULL,
                time_source TEXT NOT NULL,
                uncertain INTEGER NOT NULL DEFAULT 0,
                included INTEGER NOT NULL,
                synced INTEGER NOT NULL DEFAULT 0,
                batch_id TEXT,
                item_type TEXT NOT NULL DEFAULT 'class',
                class_date TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS pdf_state (
                pdf_path TEXT PRIMARY KEY,
                hashes TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            """
        )
        self.conn.commit()

    def has_sha256(self, sha256: str) -> bool:
        cur = self.conn.execute("SELECT 1 FROM photos WHERE sha256 = ? LIMIT 1", (sha256,))
        return cur.fetchone() is not None

    def get_all_sha256s(self) -> set[str]:
        cur = self.conn.execute("SELECT sha256 FROM photos")
        return {row["sha256"] for row in cur.fetchall()}

    def add_entry(
        self,
        *,
        sha256: str,
        source_path: str,
        dest_path: str | None,
        subject: str | None,
        capture_time: str,
        time_source: str,
        uncertain: bool,
        included: bool,
        synced: bool,
        batch_id: str | None,
        item_type: str,
        class_date: str,
    ) -> None:
        now_iso = datetime.now().isoformat(timespec="seconds")
        self.conn.execute(
            """
            INSERT INTO photos (
                sha256, source_path, dest_path, subject, capture_time,
                time_source, uncertain, included, synced, batch_id,
                item_type, class_date, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                sha256,
                source_path,
                dest_path,
                subject,
                capture_time,
                time_source,
                1 if uncertain else 0,
                1 if included else 0,
                1 if synced else 0,
                batch_id,
                item_type,
                class_date,
                now_iso,
            ),
        )
        self.conn.commit()

    @staticmethod
    def _row_to_model(row: sqlite3.Row) -> LedgerRow:
        return LedgerRow(
            id=row["id"],
            sha256=row["sha256"],
            source_path=row["source_path"],
            dest_path=row["dest_path"],
            subject=row["subject"],
            capture_time=row["capture_time"],
            time_source=row["time_source"],
            uncertain=bool(row["uncertain"]),
            included=bool(row["included"]),
            synced=bool(row["synced"]),
            batch_id=row["batch_id"],
            item_type=row["item_type"],
            class_date=row["class_date"],
            created_at=row["created_at"],
        )

    def get_class_photos(self, subject: str, class_date: str) -> list[LedgerRow]:
        cur = self.conn.execute(
            """
            SELECT * FROM photos
            WHERE subject = ? AND class_date = ? AND included = 1 AND item_type = 'class'
            ORDER BY capture_time ASC, id ASC
            """,
            (subject, class_date),
        )
        return [self._row_to_model(r) for r in cur.fetchall()]

    def get_filed_for_date(self, class_date: str) -> list[LedgerRow]:
        cur = self.conn.execute(
            """
            SELECT * FROM photos
            WHERE class_date = ? AND included = 1 AND item_type = 'class'
            ORDER BY capture_time ASC, id ASC
            """,
            (class_date,),
        )
        return [self._row_to_model(r) for r in cur.fetchall()]

    def get_dropped_for_date(self, class_date: str) -> list[LedgerRow]:
        cur = self.conn.execute(
            """
            SELECT * FROM photos
            WHERE class_date = ? AND included = 0
            ORDER BY capture_time ASC, id ASC
            """,
            (class_date,),
        )
        return [self._row_to_model(r) for r in cur.fetchall()]

    def delete_row_by_id(self, row_id: int) -> None:
        self.conn.execute("DELETE FROM photos WHERE id = ?", (row_id,))
        self.conn.commit()

    def query_library(
        self,
        *,
        subject: str | None = None,
        item_type: str | None = None,
        class_date: str | None = None,
        limit: int = 300,
    ) -> list[LedgerRow]:
        clauses = ["included = 1"]
        params: list[object] = []
        if subject:
            clauses.append("subject = ?")
            params.append(subject)
        if item_type:
            clauses.append("item_type = ?")
            params.append(item_type)
        if class_date:
            clauses.append("class_date = ?")
            params.append(class_date)
        where = " AND ".join(clauses)
        params.append(limit)
        cur = self.conn.execute(
            f"""
            SELECT * FROM photos
            WHERE {where}
            ORDER BY class_date DESC, capture_time ASC, id ASC
            LIMIT ?
            """,
            params,
        )
        return [self._row_to_model(r) for r in cur.fetchall()]

    def get_recent_batches(self, limit: int = 10) -> list[dict]:
        cur = self.conn.execute(
            """
            SELECT
                batch_id,
                MIN(class_date) AS class_date,
                SUM(CASE WHEN included = 1 THEN 1 ELSE 0 END) AS filed_count,
                SUM(CASE WHEN included = 0 THEN 1 ELSE 0 END) AS dropped_count,
                MAX(created_at) AS created_at
            FROM photos
            WHERE batch_id IS NOT NULL
            GROUP BY batch_id
            ORDER BY MAX(id) DESC
            LIMIT ?
            """,
            (limit,),
        )
        return [dict(r) for r in cur.fetchall()]

    def get_last_batch_id(self) -> str | None:
        cur = self.conn.execute(
            """
            SELECT batch_id FROM photos
            WHERE batch_id IS NOT NULL
            ORDER BY id DESC
            LIMIT 1
            """
        )
        row = cur.fetchone()
        return row["batch_id"] if row else None

    def get_batch_rows(self, batch_id: str) -> list[LedgerRow]:
        cur = self.conn.execute(
            "SELECT * FROM photos WHERE batch_id = ? ORDER BY id ASC",
            (batch_id,),
        )
        return [self._row_to_model(r) for r in cur.fetchall()]

    def delete_batch(self, batch_id: str) -> None:
        self.conn.execute("DELETE FROM photos WHERE batch_id = ?", (batch_id,))
        self.conn.commit()

    def update_photo_subject(self, photo_id: int, new_subject: str, new_dest: str) -> None:
        self.conn.execute(
            "UPDATE photos SET subject = ?, dest_path = ?, synced = 0 WHERE id = ?",
            (new_subject, new_dest, photo_id),
        )
        self.conn.commit()

    def count_pending_uploads(self) -> int:
        cur = self.conn.execute(
            "SELECT COUNT(*) AS cnt FROM photos WHERE included = 1 AND synced = 0"
        )
        return int(cur.fetchone()["cnt"])

    def mark_all_synced(self) -> int:
        cur = self.conn.execute(
            "UPDATE photos SET synced = 1 WHERE included = 1 AND synced = 0"
        )
        self.conn.commit()
        return cur.rowcount

    def get_pdf_hashes(self, pdf_path: Path) -> list[str] | None:
        cur = self.conn.execute(
            "SELECT hashes FROM pdf_state WHERE pdf_path = ?",
            (str(pdf_path),),
        )
        row = cur.fetchone()
        return json.loads(row["hashes"]) if row else None

    def set_pdf_hashes(self, pdf_path: Path, hashes: list[str]) -> None:
        self.conn.execute(
            """
            INSERT INTO pdf_state (pdf_path, hashes) VALUES (?, ?)
            ON CONFLICT(pdf_path) DO UPDATE SET hashes = excluded.hashes
            """,
            (str(pdf_path), json.dumps(hashes)),
        )
        self.conn.commit()

    def delete_pdf_state(self, pdf_path: Path) -> None:
        self.conn.execute("DELETE FROM pdf_state WHERE pdf_path = ?", (str(pdf_path),))
        self.conn.commit()

    def get_meta(self, key: str) -> str | None:
        cur = self.conn.execute("SELECT value FROM meta WHERE key = ?", (key,))
        row = cur.fetchone()
        return row["value"] if row else None

    def set_meta(self, key: str, value: str) -> None:
        self.conn.execute(
            """
            INSERT INTO meta (key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (key, value),
        )
        self.conn.commit()

    def snapshot_copy(self, dest_path: Path) -> None:
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(dest_path) as dst:
            self.conn.backup(dst)
