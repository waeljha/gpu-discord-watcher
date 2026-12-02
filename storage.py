"""SQLite persistence with schema migration, price-drop detection, HTTP cache, and stats."""

from __future__ import annotations

import contextlib
import csv
from dataclasses import dataclass
from pathlib import Path
import sqlite3
import time
from typing import Any, Iterator


@dataclass(frozen=True)
class NotificationDecision:
    should_notify: bool
    is_price_drop: bool = False
    previous_price: float | None = None


class OfferStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    @contextlib.contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._connect() as conn:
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
            # Seamless schema migration for v2 columns
            existing_cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(seen_offers)").fetchall()
            }
            migrations = {
                "model": "TEXT DEFAULT ''",
                "shipping_eur": "REAL",
                "lowest_price_eur": "REAL",
                "aib_label": "TEXT DEFAULT ''",
                "score": "INTEGER DEFAULT 0",
                "verdict": "TEXT DEFAULT ''",
                "condition": "TEXT DEFAULT ''",
                "image_url": "TEXT DEFAULT ''",
                "fps_1440p": "REAL",
                "eur_per_fps": "REAL",
                "updated_at": "TEXT DEFAULT ''",
            }
            for col_name, col_def in migrations.items():
                if col_name not in existing_cols:
                    conn.execute(f"ALTER TABLE seen_offers ADD COLUMN {col_name} {col_def}")

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS price_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    offer_id TEXT NOT NULL,
                    price_eur REAL NOT NULL,
                    recorded_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_price_history_offer ON price_history(offer_id)"
            )

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS http_cache (
                    url TEXT PRIMARY KEY,
                    extracted_price REAL,
                    extracted_details TEXT DEFAULT '',
                    fetched_at REAL NOT NULL
                )
                """
            )

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS source_health (
                    source TEXT PRIMARY KEY,
                    last_run_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    last_ok_at TEXT DEFAULT '',
                    offers_count INTEGER DEFAULT 0,
                    consecutive_failures INTEGER DEFAULT 0,
                    last_error TEXT DEFAULT '',
                    duration_ms INTEGER DEFAULT 0
                )
                """
            )

    def has_seen(self, offer_id: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM seen_offers WHERE offer_id = ?",
                (offer_id,),
            ).fetchone()
            return row is not None

    def evaluate_notification(
        self,
        offer_id: str,
        effective_price: float | None,
        min_drop_eur: float = 15.0,
    ) -> NotificationDecision:
        """Decide if an offer is brand new or experienced a significant price drop."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT price_eur, lowest_price_eur FROM seen_offers WHERE offer_id = ?",
                (offer_id,),
            ).fetchone()
            if row is None:
                return NotificationDecision(should_notify=True, is_price_drop=False)

            baseline = row["lowest_price_eur"]
            if baseline is None:
                baseline = row["price_eur"]

            if (
                effective_price is not None
                and baseline is not None
                and min_drop_eur > 0
                and (baseline - effective_price) >= min_drop_eur
            ):
                return NotificationDecision(
                    should_notify=True,
                    is_price_drop=True,
                    previous_price=float(baseline),
                )

            return NotificationDecision(
                should_notify=False,
                is_price_drop=False,
                previous_price=float(baseline) if baseline is not None else None,
            )

    def mark_seen(
        self,
        offer_id: str,
        source: str,
        title: str,
        price_eur: float | None,
        url: str,
        *,
        model: str = "",
        shipping_eur: float | None = None,
        aib_label: str = "",
        score: int = 0,
        verdict: str = "",
        condition: str = "",
        image_url: str = "",
        fps_1440p: float | None = None,
        eur_per_fps: float | None = None,
    ) -> None:
        effective = (
            round(price_eur + shipping_eur, 2)
            if (price_eur is not None and shipping_eur is not None and shipping_eur > 0)
            else price_eur
        )
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT lowest_price_eur, price_eur FROM seen_offers WHERE offer_id = ?",
                (offer_id,),
            ).fetchone()

            if existing is None:
                conn.execute(
                    """
                    INSERT INTO seen_offers (
                        offer_id, source, title, price_eur, url,
                        model, shipping_eur, lowest_price_eur, aib_label,
                        score, verdict, condition, image_url,
                        fps_1440p, eur_per_fps, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                    """,
                    (
                        offer_id,
                        source,
                        title,
                        effective,
                        url,
                        model,
                        shipping_eur,
                        effective,
                        aib_label,
                        score,
                        verdict,
                        condition,
                        image_url,
                        fps_1440p,
                        eur_per_fps,
                    ),
                )
            else:
                prev_low = existing["lowest_price_eur"] or existing["price_eur"]
                new_low = (
                    min(prev_low, effective)
                    if (prev_low is not None and effective is not None)
                    else (effective if effective is not None else prev_low)
                )
                conn.execute(
                    """
                    UPDATE seen_offers
                    SET price_eur = ?,
                        lowest_price_eur = ?,
                        score = ?,
                        verdict = ?,
                        fps_1440p = COALESCE(?, fps_1440p),
                        eur_per_fps = COALESCE(?, eur_per_fps),
                        updated_at = CURRENT_TIMESTAMP
                    WHERE offer_id = ?
                    """,
                    (effective, new_low, score, verdict, fps_1440p, eur_per_fps, offer_id),
                )

            if effective is not None:
                conn.execute(
                    "INSERT INTO price_history (offer_id, price_eur) VALUES (?, ?)",
                    (offer_id, effective),
                )

    # --- Polite HTTP Subpage Cache (for Hardware.fr thread details) ---

    def get_cached_page(
        self, url: str, ttl_seconds: int = 1800
    ) -> tuple[float | None, str] | None:
        now = time.time()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT extracted_price, extracted_details, fetched_at FROM http_cache WHERE url = ?",
                (url,),
            ).fetchone()
            if row is None:
                return None
            if (now - float(row["fetched_at"])) > ttl_seconds:
                return None
            return row["extracted_price"], row["extracted_details"] or ""

    def set_cached_page(
        self, url: str, extracted_price: float | None, extracted_details: str
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO http_cache (url, extracted_price, extracted_details, fetched_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(url) DO UPDATE SET
                    extracted_price = excluded.extracted_price,
                    extracted_details = excluded.extracted_details,
                    fetched_at = excluded.fetched_at
                """,
                (url, extracted_price, extracted_details[:400], time.time()),
            )
            # Prune cache entries older than 7 days to keep DB tiny
            cutoff = time.time() - 7 * 86400
            conn.execute("DELETE FROM http_cache WHERE fetched_at < ?", (cutoff,))

    # --- Source Health Tracking ---

    def record_source_run(
        self,
        source: str,
        offers_count: int,
        duration_ms: int,
        error: str = "",
    ) -> int:
        """Record source fetch outcome and return current consecutive_failures count."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT consecutive_failures FROM source_health WHERE source = ?",
                (source,),
            ).fetchone()
            prev_failures = int(row["consecutive_failures"]) if row else 0
            failures = (prev_failures + 1) if error else 0

            if error:
                conn.execute(
                    """
                    INSERT INTO source_health (
                        source, last_run_at, offers_count, consecutive_failures, last_error, duration_ms
                    )
                    VALUES (?, CURRENT_TIMESTAMP, 0, ?, ?, ?)
                    ON CONFLICT(source) DO UPDATE SET
                        last_run_at = CURRENT_TIMESTAMP,
                        offers_count = 0,
                        consecutive_failures = ?,
                        last_error = ?,
                        duration_ms = ?
                    """,
                    (source, failures, error[:300], duration_ms, failures, error[:300], duration_ms),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO source_health (
                        source, last_run_at, last_ok_at, offers_count, consecutive_failures, last_error, duration_ms
                    )
                    VALUES (?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, ?, 0, '', ?)
                    ON CONFLICT(source) DO UPDATE SET
                        last_run_at = CURRENT_TIMESTAMP,
                        last_ok_at = CURRENT_TIMESTAMP,
                        offers_count = ?,
                        consecutive_failures = 0,
                        last_error = '',
                        duration_ms = ?
                    """,
                    (source, offers_count, duration_ms, offers_count, duration_ms),
                )
            return failures

    # --- Analytics & Export ---

    def get_stats(self) -> dict[str, Any]:
        with self._connect() as conn:
            total = conn.execute("SELECT COUNT(*) AS c FROM seen_offers").fetchone()["c"]
            by_model = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT
                        COALESCE(NULLIF(model, ''), 'Non spécifié') AS model,
                        COUNT(*) AS count,
                        ROUND(MIN(COALESCE(lowest_price_eur, price_eur)), 2) AS min_price,
                        ROUND(AVG(price_eur), 2) AS avg_price,
                        ROUND(MAX(price_eur), 2) AS max_price
                    FROM seen_offers
                    WHERE price_eur IS NOT NULL
                    GROUP BY COALESCE(NULLIF(model, ''), 'Non spécifié')
                    ORDER BY count DESC
                    """
                ).fetchall()
            ]
            by_source = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT source, COUNT(*) AS count, ROUND(MIN(price_eur), 2) AS min_price
                    FROM seen_offers
                    GROUP BY source
                    ORDER BY count DESC
                    """
                ).fetchall()
            ]
            recent_offers = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT
                        offer_id, source, model, title, price_eur, lowest_price_eur,
                        shipping_eur, aib_label, score, verdict, condition, image_url,
                        fps_1440p, eur_per_fps, url, created_at
                    FROM seen_offers
                    ORDER BY created_at DESC
                    LIMIT 60
                    """
                ).fetchall()
            ]
            best_ratio_row = conn.execute(
                """
                SELECT model, price_eur, eur_per_fps
                FROM seen_offers
                WHERE eur_per_fps IS NOT NULL
                ORDER BY eur_per_fps ASC
                LIMIT 1
                """
            ).fetchone()
            health = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM source_health ORDER BY source ASC"
                ).fetchall()
            ]
            return {
                "total_offers": total,
                "by_model": by_model,
                "by_source": by_source,
                "recent_offers": recent_offers,
                "best_ratio": dict(best_ratio_row) if best_ratio_row else None,
                "source_health": health,
            }

    def export_csv(self, output_path: Path) -> int:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    created_at, model, price_eur, lowest_price_eur, shipping_eur,
                    eur_per_fps, fps_1440p, score, verdict, aib_label, condition, source, title, url
                FROM seen_offers
                ORDER BY created_at DESC
                """
            ).fetchall()

        with output_path.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f, delimiter=";")
            writer.writerow(
                [
                    "Date",
                    "Modèle",
                    "Prix (EUR)",
                    "Plus bas vu (EUR)",
                    "Port (EUR)",
                    "EUR / FPS (1440p)",
                    "FPS 1440p Ultra",
                    "Score /100",
                    "Verdict",
                    "Custom AIB",
                    "État",
                    "Source",
                    "Titre",
                    "URL",
                ]
            )
            for r in rows:
                writer.writerow(list(r))
        return len(rows)
