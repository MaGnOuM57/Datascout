"""Historique de ventes -> donnees de liquidite par variante.

C'est la brique qui debloque les gates de liquidite en attendant la cle API. Le
tableau d'historique d'une fiche produit donne ce que bid et ask ne donnent pas:
combien de fois cette taille s'est reellement vendue, quand, et a quel prix.

Un piege compte ici. Une fiche ne renvoie qu'un nombre borne de ventes recentes
(quelques centaines). Sur un modele qui tourne, ces ventes couvrent parfois deux
semaines et non trois mois: compter les enregistrements sur 90 jours sous-estime
alors lourdement le rythme reel. Quand l'historique est tronque, le rythme est
donc calcule sur la fenetre reellement observee, puis ramene a 90 jours.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from .scoring import VariantMarket
from .sizes import CanonicalSize

RECENT_SALES_KEPT = 5


def _now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class Sale:
    """Une vente conclue, telle que lue dans l'historique d'une fiche produit."""

    size_key: str
    amount: float
    sold_at: datetime
    currency: str = "EUR"

    def age_days(self, asof: datetime | None = None) -> float:
        return ((asof or _now()) - self.sold_at).total_seconds() / 86400


@dataclass
class SalesHistory:
    """Historique d'un SKU, toutes tailles confondues."""

    style_code: str
    sales: list[Sale] = field(default_factory=list)
    # Vrai quand la source a renvoye son maximum d'enregistrements: l'historique
    # est alors une fenetre recente, pas l'integralite des 90 derniers jours.
    truncated: bool = False

    def by_size(self) -> dict[str, list[Sale]]:
        grouped: dict[str, list[Sale]] = defaultdict(list)
        for sale in self.sales:
            grouped[sale.size_key].append(sale)
        return {
            size: sorted(items, key=lambda s: s.sold_at, reverse=True)
            for size, items in grouped.items()
        }

    def market_for(
        self,
        size: CanonicalSize | str,
        *,
        highest_bid: float | None = None,
        lowest_ask: float | None = None,
        asks_at_or_below: int = 0,
        asof: datetime | None = None,
    ) -> VariantMarket:
        """Etat de marche d'une variante, reconstitue depuis l'historique.

        Les cotations bid/ask ne se deduisent pas des ventes: elles sont passees
        telles quelles quand la fiche les expose.
        """
        size_key = size.key if isinstance(size, CanonicalSize) else size
        asof = asof or _now()
        sales = self.by_size().get(size_key, [])

        if not sales:
            return VariantMarket(
                sales_90d=0,
                last_sale_days=None,
                highest_bid=highest_bid,
                lowest_ask=lowest_ask,
                asks_at_or_below=asks_at_or_below,
            )

        window = [s for s in sales if s.age_days(asof) <= 90]
        last_sale_days = int(sales[0].age_days(asof))

        return VariantMarket(
            sales_90d=self._sales_90d(window, sales, asof),
            last_sale_days=last_sale_days,
            highest_bid=highest_bid,
            lowest_ask=lowest_ask,
            # Du plus recent au plus ancien: la mediane des dernieres ventes est le
            # prix de sortie retenu des qu'il y a du volume.
            recent_sales=[s.amount for s in sales[:RECENT_SALES_KEPT]],
            asks_at_or_below=asks_at_or_below,
        )

    def _sales_90d(self, window: list[Sale], sales: list[Sale], asof: datetime) -> int:
        """Nombre de ventes sur 90 jours, corrige de la troncature de l'historique."""
        if not self.truncated or len(window) < 2:
            return len(window)

        # `window` est trie du plus recent au plus ancien: l'etendue va donc du
        # dernier element (le plus vieux) au premier.
        span_days = window[-1].age_days(asof) - window[0].age_days(asof)
        if span_days <= 0:
            return len(window)

        # L'historique s'arrete avant 90 jours: on extrapole le rythme observe
        # plutot que de compter des ventes qu'on n'a simplement pas recues.
        oldest_age = window[-1].age_days(asof)
        if oldest_age >= 89:
            return len(window)
        return max(len(window), int(round(len(window) / span_days * 90)))

    def sizes(self) -> list[str]:
        return sorted(self.by_size())


@dataclass
class SalesHistoryMarketSource:
    """`MarketSource` alimente par des historiques de ventes.

    Se substitue a `StockXClient` dans le pipeline sans rien changer en aval, ce qui
    permet de tourner en attendant la cle API.
    """

    histories: dict[str, SalesHistory] = field(default_factory=dict)
    # Cotations bid/ask relevees en meme temps que l'historique, par (sku, taille).
    quotes: dict[tuple[str, str], tuple[float | None, float | None, int]] = field(
        default_factory=dict
    )
    platform: str = "stockx"

    def add(self, history: SalesHistory) -> None:
        self.histories[history.style_code] = history

    def quote(self, style_code: str, size: CanonicalSize) -> VariantMarket | None:
        history = self.histories.get(style_code)
        if history is None:
            return None

        bid, ask, asks = self.quotes.get((style_code, size.key), (None, None, 0))
        market = history.market_for(
            size, highest_bid=bid, lowest_ask=ask, asks_at_or_below=asks
        )
        # Une variante sans aucune vente ni cotation n'est pas "cotee a zero",
        # elle n'est pas cotee du tout.
        if market.sales_90d == 0 and market.highest_bid is None:
            return None
        return market


def build_history(
    style_code: str,
    records: list[dict],
    *,
    truncated: bool = False,
    currency: str = "EUR",
) -> SalesHistory:
    """Construit un `SalesHistory` depuis des enregistrements bruts normalises.

    Chaque enregistrement porte `size_key`, `amount` et `sold_at` (datetime ou
    chaine ISO). Les lignes inexploitables sont ignorees plutot que devinees.
    """
    sales: list[Sale] = []
    for record in records:
        sold_at = record.get("sold_at")
        if isinstance(sold_at, str):
            sold_at = _parse_datetime(sold_at)
        if not isinstance(sold_at, datetime):
            continue
        if sold_at.tzinfo is None:
            sold_at = sold_at.replace(tzinfo=timezone.utc)

        amount = record.get("amount")
        size_key = record.get("size_key")
        if amount is None or not size_key:
            continue

        try:
            sales.append(
                Sale(
                    size_key=str(size_key),
                    amount=float(amount),
                    sold_at=sold_at,
                    currency=record.get("currency") or currency,
                )
            )
        except (TypeError, ValueError):
            continue

    return SalesHistory(style_code=style_code, sales=sales, truncated=truncated)


def _parse_datetime(value: str) -> datetime | None:
    text = value.strip().replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def summarize(history: SalesHistory, asof: datetime | None = None) -> list[dict]:
    """Vue par taille: volume, fraicheur, prix. Alimente le tableau de bord."""
    asof = asof or _now()
    rows = []
    for size_key, sales in sorted(history.by_size().items()):
        market = history.market_for(size_key, asof=asof)
        amounts = [s.amount for s in sales]
        rows.append(
            {
                "size_key": size_key,
                "sales_90d": market.sales_90d,
                "last_sale_days": market.last_sale_days,
                "median_recent": (
                    sorted(market.recent_sales)[len(market.recent_sales) // 2]
                    if market.recent_sales
                    else None
                ),
                "min": min(amounts),
                "max": max(amounts),
                "observed": len(sales),
            }
        )
    return rows
