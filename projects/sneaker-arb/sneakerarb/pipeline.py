"""Chaine complete: catalogue marchand -> candidats en file de validation.

    connecteur -> resolveur -> marche -> pricing -> scoring -> base

Le passage enregistre TOUTES les observations de stock, y compris les ruptures:
c'est la disparition d'une reference chez les marchands qui produit la courbe de
rarefaction, et une serie ou l'on n'ecrit que les presences ne mesure plus rien.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field

from . import db, styles
from .connectors.base import Connector
from .market import MarketSource
from .pricing import FeeSchedule, landed_cost
from .resolver import Rejection, ResolvedOffer, resolve_batch
from .scoring import Decision, EconomicPolicy, LiquidityPolicy, Score, score_candidate


@dataclass
class PipelineResult:
    merchant: str
    offers: int = 0
    resolved: int = 0
    rejected: int = 0
    quoted: int = 0
    candidates: int = 0
    buys: int = 0
    rejections: dict[str, int] = field(default_factory=dict)
    scored: list[tuple[ResolvedOffer, Score]] = field(default_factory=list)

    @property
    def resolution_rate(self) -> float:
        return round(self.resolved / self.offers, 3) if self.offers else 0.0

    def summary(self) -> str:
        return (
            f"{self.merchant}: {self.offers} offres, {self.resolved} resolues "
            f"({self.resolution_rate:.0%}), {self.quoted} cotees, "
            f"{self.candidates} candidats dont {self.buys} en achat"
        )


def _ensure_merchant(conn: sqlite3.Connection, connector: Connector) -> int:
    config = connector.config
    conn.execute(
        """
        INSERT INTO merchant
            (name, domain, platform_type, country, currency, size_system,
             return_window_days, return_shipping_cost, shipping_cost, free_shipping_above)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(name) DO UPDATE SET
            return_window_days   = excluded.return_window_days,
            return_shipping_cost = excluded.return_shipping_cost,
            shipping_cost        = excluded.shipping_cost,
            free_shipping_above  = excluded.free_shipping_above
        """,
        (
            config.name,
            config.base_url,
            config.platform_type,
            config.country,
            config.currency,
            config.size_system.value,
            config.return_window_days,
            config.return_shipping_cost,
            config.shipping_cost,
            config.free_shipping_above,
        ),
    )
    row = conn.execute("SELECT id FROM merchant WHERE name = ?", (config.name,)).fetchone()
    return int(row["id"])


def run(
    connector: Connector,
    market_source: MarketSource,
    conn: sqlite3.Connection,
    *,
    schedules: dict[str, FeeSchedule],
    liquidity_policy: LiquidityPolicy | None = None,
    economic_policy: EconomicPolicy | None = None,
) -> PipelineResult:
    """Execute un passage complet pour un marchand."""
    config = connector.config
    result = PipelineResult(merchant=config.name)
    merchant_id = _ensure_merchant(conn, connector)

    offers = connector.crawl()
    result.offers = len(offers)

    resolved, rejected = resolve_batch(offers, merchant_size_system=config.size_system)
    result.resolved = len(resolved)
    result.rejected = len(rejected)
    for rejection in rejected:
        _count(result.rejections, rejection)

    for item in resolved:
        variant_id = _persist_variant(conn, item)
        offer = item.offer

        db.record_retail_offer(
            conn,
            merchant_id=merchant_id,
            variant_id=variant_id,
            price=offer.price,
            in_stock=offer.in_stock,
            url=offer.url,
            raw_size=offer.raw_size,
            currency=offer.currency,
        )

        # Une variante en rupture alimente la serie mais ne peut pas etre achetee.
        if not offer.in_stock:
            continue

        market = market_source.quote(item.style_code, item.size)
        if market is None:
            continue
        result.quoted += 1

        db.record_market(
            conn,
            variant_id=variant_id,
            platform=market_source.platform,
            highest_bid=market.highest_bid,
            lowest_ask=market.lowest_ask,
            sales_90d=market.sales_90d,
            asks_at_or_below=market.asks_at_or_below,
            currency=offer.currency,
        )

        cost = landed_cost(offer.price, shipping=config.landed_shipping(offer.price))
        score = score_candidate(
            market=market,
            cost=cost,
            schedules=schedules,
            return_window_days=config.return_window_days,
            market_platform=market_source.platform,
            liquidity_policy=liquidity_policy,
            economic_policy=economic_policy or EconomicPolicy(
                return_cost=config.return_shipping_cost
            ),
        )
        result.scored.append((item, score))

        if score.decision is Decision.REJECT:
            continue

        _persist_candidate(conn, item, score, variant_id, merchant_id, cost.total)
        result.candidates += 1
        if score.decision is Decision.BUY:
            result.buys += 1

    conn.commit()
    return result


def _count(counter: dict[str, int], rejection: Rejection) -> None:
    key = rejection.reason.value
    counter[key] = counter.get(key, 0) + 1


def _persist_variant(conn: sqlite3.Connection, item: ResolvedOffer) -> int:
    db.upsert_sku(
        conn,
        item.style_code,
        item.offer.brand or "",
        styles.brand_family(item.offer.brand) or "unknown",
        model=item.offer.title,
        category=item.size.category.value,
    )
    return db.upsert_variant(conn, item.style_code, item.size)


def _persist_candidate(
    conn: sqlite3.Connection,
    item: ResolvedOffer,
    score: Score,
    variant_id: int,
    merchant_id: int,
    landed: float,
) -> None:
    exit_ = score.exit
    conn.execute(
        """
        INSERT INTO candidate
            (variant_id, merchant_id, landed_cost, exit_platform, exit_price,
             exit_basis, net_payout, edge, expected_value, sell_probability,
             decision, match_confidence, offer_url)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            variant_id,
            merchant_id,
            landed,
            exit_.platform,
            exit_.price,
            exit_.basis,
            exit_.net,
            score.edge,
            score.expected_value,
            score.sell_probability,
            score.decision.value,
            item.confidence,
            item.offer.url,
        ),
    )
