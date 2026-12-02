"""SQLite persistence to avoid duplicate Discord notifications."""

from pathlib import Path
import sqlite3


class OfferStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._init_db()

    def _init_db(self) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS seen_offers (
                    offer_id TEXT PRIMARY KEY,
                    source TEXT NOT NULL,
                    title TEXT NOT NULL,
                    price_eur REAL,
                    url TEXT NOT NULL,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
                """
            )

    def has_seen(self, offer_id: str) -> bool:
        with sqlite3.connect(self.db_path) as conn:
            row = conn.execute(
                "SELECT 1 FROM seen_offers WHERE offer_id = ?",
                (offer_id,),
            ).fetchone()
            return row is not None

    def mark_seen(
        self,
        offer_id: str,
        source: str,
        title: str,
        price_eur: float | None,
        url: str,
    ) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO seen_offers (offer_id, source, title, price_eur, url)
                VALUES (?, ?, ?, ?, ?)
                """,
                (offer_id, source, title, price_eur, url),
            )
