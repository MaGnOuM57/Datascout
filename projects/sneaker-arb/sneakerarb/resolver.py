"""Appariement d'une fiche marchand a une variante StockX.

C'est ici que se perd l'argent quand c'est mal fait. Deux pieges dominent:

- Une paire grade-school appariee a la variante homme: on achete du 38 enfant en le
  valorisant comme du 38 adulte. Ce sont deux marches sans rapport.
- Une conversion de pointure approximative: EU 42 vaut UK 7.5 ou UK 8 selon la
  marque et l'annee.

Le module ne resout donc jamais une ambiguite par defaut. Mieux vaut 60 % de
couverture fiable que 100 % avec 5 % de faux positifs: a 25 EUR de marge, un faux
positif efface quatre bons trades.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from . import styles
from .sizes import Category, CanonicalSize, SizeSystem, Status, resolve as resolve_size


class Reject(str, Enum):
    NO_STYLE_CODE = "no_style_code"
    TRUNCATED_STYLE_CODE = "truncated_style_code"
    SIZE_UNREADABLE = "size_unreadable"
    SIZE_AMBIGUOUS = "size_ambiguous"
    LOW_CONFIDENCE = "low_confidence"


@dataclass(frozen=True)
class RetailOffer:
    """Fiche produit marchand, telle que sortie d'un connecteur."""

    merchant: str
    raw_size: str
    price: float
    brand: str | None = None
    title: str | None = None
    url: str | None = None
    sku: str | None = None
    mpn: str | None = None
    description: str | None = None
    category: Category = Category.UNKNOWN
    in_stock: bool = True
    currency: str = "EUR"


@dataclass(frozen=True)
class ResolvedOffer:
    offer: RetailOffer
    style_code: str
    size: CanonicalSize
    confidence: float

    @property
    def variant_key(self) -> str:
        return f"{self.style_code}/{self.size.key}"


@dataclass(frozen=True)
class Rejection:
    offer: RetailOffer
    reason: Reject
    detail: str = ""


def resolve_offer(
    offer: RetailOffer,
    *,
    merchant_size_system: SizeSystem = SizeSystem.EU,
    min_confidence: float = styles.MIN_CONFIDENCE,
) -> ResolvedOffer | Rejection:
    """Fiche marchand -> variante canonique, ou rejet motive.

    `merchant_size_system` vient de la config marchand: une boutique FR liste en EU,
    une boutique UK en UK. Il ne sert qu'a lever l'ambiguite d'un nombre nu, qui est
    sinon indecidable entre US et UK.
    """
    code = styles.extract_from_offer(
        sku=offer.sku,
        mpn=offer.mpn,
        url=offer.url,
        title=offer.title,
        description=offer.description,
        brand=offer.brand,
    )

    if code is None:
        for raw in (offer.sku, offer.mpn):
            if raw and styles.is_truncated(raw, offer.brand):
                return Rejection(
                    offer,
                    Reject.TRUNCATED_STYLE_CODE,
                    f"{raw!r} sans coloris: le suffixe porte la valeur marchande",
                )
        return Rejection(offer, Reject.NO_STYLE_CODE, "aucun style code exploitable")

    if code.confidence < min_confidence:
        return Rejection(
            offer,
            Reject.LOW_CONFIDENCE,
            f"{code.value} extrait de {code.source.value} (confiance {code.confidence})",
        )

    brand = offer.brand or code.brand
    size = resolve_size(
        offer.raw_size,
        brand,
        category=offer.category,
        default_system=merchant_size_system,
    )

    if size.status is Status.AMBIGUOUS:
        return Rejection(offer, Reject.SIZE_AMBIGUOUS, size.reason)
    if size.status is Status.UNRESOLVED or size.size is None:
        return Rejection(offer, Reject.SIZE_UNREADABLE, size.reason)

    return ResolvedOffer(
        offer=offer,
        style_code=code.value,
        size=size.size,
        confidence=code.confidence,
    )


def resolve_batch(
    offers: list[RetailOffer],
    *,
    merchant_size_system: SizeSystem = SizeSystem.EU,
) -> tuple[list[ResolvedOffer], list[Rejection]]:
    """Resout un lot et separe resolus et rejets.

    Le taux de rejet par motif est la metrique de sante des connecteurs: une hausse
    de NO_STYLE_CODE sur un marchand signale que sa fiche produit a change.
    """
    resolved: list[ResolvedOffer] = []
    rejected: list[Rejection] = []
    for offer in offers:
        result = resolve_offer(offer, merchant_size_system=merchant_size_system)
        (resolved if isinstance(result, ResolvedOffer) else rejected).append(result)  # type: ignore[arg-type]
    return resolved, rejected
