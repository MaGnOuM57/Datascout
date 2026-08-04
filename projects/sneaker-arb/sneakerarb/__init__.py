"""Scanner d'arbitrage sneakers: stock retail ancien -> revente StockX/GOAT/Vinted.

Le pipeline, dans l'ordre:

    styles + sizes  ->  resolver  ->  pricing  ->  scoring  ->  file de validation

Deux invariants tiennent l'ensemble:

- On ne raisonne jamais sur un prix affiche, uniquement sur un net encaisse.
- On ne tranche jamais une ambiguite d'appariement: on ecarte le candidat.
"""

from .pricing import FeeSchedule, LandedCost, Payout, goat, landed_cost, net_payout, stockx, vinted
from .resolver import RetailOffer, Rejection, ResolvedOffer, resolve_offer
from .scoring import Decision, EconomicPolicy, LiquidityPolicy, VariantMarket, score_candidate
from .sizes import CanonicalSize, Category, SizeSystem, resolve as resolve_size
from .styles import StyleCode, extract_from_offer, normalize

__all__ = [
    "CanonicalSize",
    "Category",
    "Decision",
    "EconomicPolicy",
    "FeeSchedule",
    "LandedCost",
    "LiquidityPolicy",
    "Payout",
    "Rejection",
    "ResolvedOffer",
    "RetailOffer",
    "SizeSystem",
    "StyleCode",
    "VariantMarket",
    "extract_from_offer",
    "goat",
    "landed_cost",
    "net_payout",
    "normalize",
    "resolve_offer",
    "resolve_size",
    "score_candidate",
    "stockx",
    "vinted",
]
