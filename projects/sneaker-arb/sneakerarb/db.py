"""Acces SQLite: init du schema, ecriture des snapshots, lecture des signaux."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from .sizes import CanonicalSize

SCHEMA_PATH = Path(__file__).parent.parent / "schema.sql"


def connect(path: str | Path = "sneakerarb.db") -> sqlite3.Connection:
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    conn.commit()


# ------------------------------------------------------------------ ecriture


def upsert_sku(
    conn: sqlite3.Connection,
    style_code: str,
    brand: str,
    brand_family: str,
    *,
    model: str | None = None,
    colorway: str | None = None,
    category: str = "men",
    msrp: float | None = None,
) -> str:
    conn.execute(
        """
        INSERT INTO sku (style_code, brand, brand_family, model, colorway, category, msrp)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(style_code) DO UPDATE SET
            model    = COALESCE(excluded.model, sku.model),
            colorway = COALESCE(excluded.colorway, sku.colorway),
            msrp     = COALESCE(excluded.msrp, sku.msrp)
        """,
        (style_code, brand, brand_family, model, colorway, category, msrp),
    )
    return style_code


def upsert_variant(conn: sqlite3.Connection, style_code: str, size: CanonicalSize) -> int:
    conn.execute(
        """
        INSERT INTO variant (style_code, category, us_size, size_key)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(style_code, size_key) DO NOTHING
        """,
        (style_code, size.category.value, size.us, size.key),
    )
    row = conn.execute(
        "SELECT id FROM variant WHERE style_code = ? AND size_key = ?",
        (style_code, size.key),
    ).fetchone()
    return int(row["id"])


def record_retail_offer(
    conn: sqlite3.Connection,
    *,
    merchant_id: int,
    variant_id: int,
    price: float,
    in_stock: bool,
    discount_pct: float = 0.0,
    url: str | None = None,
    raw_size: str | None = None,
    currency: str = "EUR",
) -> int:
    """Insere un point de mesure. On n'ecrase jamais: c'est la serie qui a de la valeur."""
    cur = conn.execute(
        """
        INSERT INTO retail_offer_snapshot
            (merchant_id, variant_id, price, currency, in_stock, discount_pct, url, raw_size)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (merchant_id, variant_id, price, currency, int(in_stock), discount_pct, url, raw_size),
    )
    return int(cur.lastrowid)


def record_market(
    conn: sqlite3.Connection,
    *,
    variant_id: int,
    platform: str,
    highest_bid: float | None = None,
    lowest_ask: float | None = None,
    last_sale: float | None = None,
    last_sale_at: str | None = None,
    sales_90d: int = 0,
    asks_at_or_below: int = 0,
    currency: str = "EUR",
) -> int:
    cur = conn.execute(
        """
        INSERT INTO market_snapshot
            (variant_id, platform, highest_bid, lowest_ask, last_sale, last_sale_at,
             sales_90d, asks_at_or_below, currency)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            variant_id,
            platform,
            highest_bid,
            lowest_ask,
            last_sale,
            last_sale_at,
            sales_90d,
            asks_at_or_below,
            currency,
        ),
    )
    return int(cur.lastrowid)


# ------------------------------------------------------------------- signaux


def rollup_coverage(conn: sqlite3.Connection, day: str | None = None) -> int:
    """Agrege la couverture retail du jour a partir des snapshots.

    A lancer une fois par passage de crawl. C'est l'accumulation de ces lignes qui
    constitue la serie de rarefaction.
    """
    day_expr = "date('now')" if day is None else "?"
    params = () if day is None else (day, day)
    conn.execute(
        f"""
        INSERT INTO sku_coverage_daily (style_code, day, merchants_in_stock, variants_in_stock, min_price)
        SELECT
            v.style_code,
            {day_expr} AS day,
            COUNT(DISTINCT s.merchant_id),
            COUNT(DISTINCT s.variant_id),
            MIN(s.price)
        FROM retail_offer_snapshot s
        JOIN variant v ON v.id = s.variant_id
        WHERE s.in_stock = 1 AND date(s.observed_at) = {day_expr}
        GROUP BY v.style_code
        ON CONFLICT(style_code, day) DO UPDATE SET
            merchants_in_stock = excluded.merchants_in_stock,
            variants_in_stock  = excluded.variants_in_stock,
            min_price          = excluded.min_price
        """,
        params,
    )
    conn.commit()
    return conn.total_changes


@dataclass(frozen=True)
class CoverageTrend:
    """Evolution de la couverture retail d'un SKU sur une fenetre."""

    style_code: str
    first_day: str
    last_day: str
    merchants_start: int
    merchants_end: int
    min_price_start: float | None
    min_price_end: float | None

    @property
    def merchants_delta(self) -> int:
        return self.merchants_end - self.merchants_start

    @property
    def scarcity_ratio(self) -> float | None:
        """Part de la couverture initiale encore en stock. 0.2 = 80 % des marchands
        sont sortis du stock."""
        if not self.merchants_start:
            return None
        return round(self.merchants_end / self.merchants_start, 3)

    @property
    def is_drying_up(self) -> bool:
        """Le stock retail s'effondre alors que le prix promo n'a pas encore bouge.

        C'est le moment d'achat: l'offre retail etait le plafond de prix resale, et
        elle disparait. Bien meilleur signal que "c'est en promo" - une paire soldee
        chez 12 marchands est un piege, la meme chez 2 est une opportunite.
        """
        ratio = self.scarcity_ratio
        if ratio is None or self.merchants_start < 4:
            return False
        price_held = (
            self.min_price_start is not None
            and self.min_price_end is not None
            and self.min_price_end >= self.min_price_start * 0.95
        )
        return ratio <= 0.4 and price_held


def coverage_trend(
    conn: sqlite3.Connection, style_code: str, days: int = 42
) -> CoverageTrend | None:
    rows = conn.execute(
        """
        SELECT day, merchants_in_stock, min_price
        FROM sku_coverage_daily
        WHERE style_code = ? AND day >= date('now', ?)
        ORDER BY day
        """,
        (style_code, f"-{days} days"),
    ).fetchall()

    if len(rows) < 2:
        return None

    first, last = rows[0], rows[-1]
    return CoverageTrend(
        style_code=style_code,
        first_day=first["day"],
        last_day=last["day"],
        merchants_start=int(first["merchants_in_stock"]),
        merchants_end=int(last["merchants_in_stock"]),
        min_price_start=first["min_price"],
        min_price_end=last["min_price"],
    )


def matcher_precision(conn: sqlite3.Connection, buckets: int = 5) -> list[dict]:
    """Precision de l'appariement par tranche de confiance.

    Sert a decider ou placer le seuil d'auto-approbation: la tranche haute ou l'on
    n'a jamais rejete peut passer sans validation humaine, ce qui deplace le plafond
    de debit du systeme.
    """
    rows = conn.execute(
        """
        SELECT
            CAST(c.match_confidence * ? AS INTEGER) AS bucket,
            COUNT(*) AS n,
            SUM(CASE WHEN v.verdict = 'accept' THEN 1 ELSE 0 END) AS accepted
        FROM validation v
        JOIN candidate c ON c.id = v.candidate_id
        GROUP BY bucket
        ORDER BY bucket DESC
        """,
        (buckets,),
    ).fetchall()

    return [
        {
            "confidence_from": round(int(r["bucket"]) / buckets, 2),
            "confidence_to": round((int(r["bucket"]) + 1) / buckets, 2),
            "n": int(r["n"]),
            "precision": round(int(r["accepted"]) / int(r["n"]), 3) if r["n"] else None,
        }
        for r in rows
    ]
