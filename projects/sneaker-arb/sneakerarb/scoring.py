"""Filtres de liquidite et valorisation d'un candidat.

Deux idees portent tout ce module.

1. La liquidite se mesure PAR VARIANTE, pas par modele. Une paire peut faire
   40 ventes/mois en 42-44 et zero en 47 depuis six mois. Acheter du 47 sur la foi
   de la velocite globale du SKU, c'est payer un retour a chaque fois.

2. Le droit de retractation est une option de vente gratuite, et la valeur d'une
   option croit avec sa duree. Un marchand a 60 jours de retour vaut mieux qu'un
   marchand a 14 jours moins cher: on passe d'une chance de matcher un ask a
   quatre. `return_window_days` est donc une entree du score, pas une note de bas
   de page.

Ce module ne filtre jamais sur le prix public conseille (MSRP). Une paire qui
trade 30 % sous MSRP reste un excellent trade si un marchand la solde a -60 %, et
c'est precisement le gisement vise. Le ratio au MSRP est un signal, pas un critere.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from enum import Enum

from .pricing import Exit, FeeSchedule, LandedCost, best_exit


class Decision(str, Enum):
    BUY = "buy"
    REVIEW = "review"
    REJECT = "reject"


class Basis(str, Enum):
    """Sur quel prix on evalue la sortie."""

    RECENT_SALES_MEDIAN = "recent_sales_median"
    HIGHEST_BID = "highest_bid"


@dataclass
class VariantMarket:
    """Etat de marche d'une variante (un SKU, une taille) sur une plateforme."""

    sales_90d: int = 0
    last_sale_days: int | None = None
    highest_bid: float | None = None
    lowest_ask: float | None = None
    recent_sales: list[float] = field(default_factory=list)
    asks_at_or_below: int = 0

    @property
    def spread_pct(self) -> float | None:
        if not self.highest_bid or not self.lowest_ask or self.highest_bid <= 0:
            return None
        return (self.lowest_ask - self.highest_bid) / self.lowest_ask

    @property
    def daily_sales_rate(self) -> float:
        return self.sales_90d / 90.0


@dataclass
class LiquidityPolicy:
    """Seuils d'admission. Volontairement stricts: le cout d'un faux positif
    (une paire immobilisee puis retournee) depasse celui d'un candidat manque."""

    min_sales_90d: int = 3
    max_last_sale_days: int = 30
    max_spread_pct: float = 0.20
    # Au-dessus de ce volume, le carnet est assez anime pour esperer matcher un ask
    # pres des dernieres ventes. En dessous, seul le bid est reellement executable.
    volume_threshold: int = 8


@dataclass
class EconomicPolicy:
    min_edge: float = 15.0
    min_ev: float = 8.0
    return_cost: float = 6.0  # port retour + emballage
    time_cost: float = 4.0  # ~25 min par paire, valorisees
    # Delai a garder pour declarer la retractation et reexpedier avant echeance.
    return_buffer_days: int = 3
    # Part du flux de ventes qu'une annonce capte quand on ignore la profondeur du carnet.
    default_capture_rate: float = 0.30
    horizon_days: int = 60


@dataclass(frozen=True)
class LiquidityVerdict:
    passed: bool
    reasons: tuple[str, ...] = ()


def assess_liquidity(market: VariantMarket, policy: LiquidityPolicy) -> LiquidityVerdict:
    reasons: list[str] = []

    if market.sales_90d < policy.min_sales_90d:
        reasons.append(
            f"{market.sales_90d} vente(s) sur 90j pour cette variante "
            f"(minimum {policy.min_sales_90d})"
        )

    if market.last_sale_days is None:
        reasons.append("aucune vente datee sur cette variante")
    elif market.last_sale_days > policy.max_last_sale_days:
        reasons.append(
            f"derniere vente il y a {market.last_sale_days}j "
            f"(maximum {policy.max_last_sale_days})"
        )

    spread = market.spread_pct
    if spread is not None and spread > policy.max_spread_pct:
        reasons.append(
            f"spread bid/ask de {spread:.0%} (maximum {policy.max_spread_pct:.0%}): "
            "carnet trop mince pour qu'un ask matche"
        )

    return LiquidityVerdict(passed=not reasons, reasons=tuple(reasons))


def reference_price(
    market: VariantMarket, policy: LiquidityPolicy
) -> tuple[float | None, Basis | None]:
    """Prix de sortie retenu, et sur quelle base.

    Avec du volume, la mediane des dernieres ventes est atteignable en posant un ask.
    Sans volume, on ne retient que le highest bid: c'est le seul prix qu'on peut
    reellement executer, et sur du stock ancien un last sale isole est souvent un
    accident.
    """
    if market.sales_90d >= policy.volume_threshold and market.recent_sales:
        return round(statistics.median(market.recent_sales), 2), Basis.RECENT_SALES_MEDIAN
    if market.highest_bid:
        return round(market.highest_bid, 2), Basis.HIGHEST_BID
    return None, None


def sell_probability(
    market: VariantMarket,
    return_window_days: int,
    policy: EconomicPolicy,
) -> float:
    """Probabilite de vendre avant l'echeance de retractation.

    Modele de Poisson: les ventes de la variante arrivent au rythme observe, on en
    capte une fraction, et on dispose de la fenetre de retour moins le delai de
    reexpedition. D'ou p = 1 - exp(-lambda * jours) - et donc une fenetre marchand
    plus longue qui remonte mecaniquement le score.
    """
    days = max(0, min(return_window_days - policy.return_buffer_days, policy.horizon_days))
    if days == 0 or market.sales_90d <= 0:
        return 0.0

    capture = (
        1.0 / (1 + market.asks_at_or_below)
        if market.asks_at_or_below
        else policy.default_capture_rate
    )
    lam = market.daily_sales_rate * capture
    return round(1.0 - math.exp(-lam * days), 4)


@dataclass(frozen=True)
class Score:
    decision: Decision
    edge: float
    expected_value: float
    sell_probability: float
    breakeven_hit_rate: float
    exit: Exit | None
    liquidity: LiquidityVerdict
    reasons: tuple[str, ...] = ()


def score_candidate(
    *,
    market: VariantMarket,
    cost: LandedCost,
    schedules: dict[str, FeeSchedule],
    return_window_days: int,
    quotes: dict[str, float] | None = None,
    market_platform: str = "stockx",
    liquidity_policy: LiquidityPolicy | None = None,
    economic_policy: EconomicPolicy | None = None,
) -> Score:
    """Evalue un candidat: liquidite, marge nette, esperance sous option de retour.

    `market` decrit l'etat du carnet sur `market_platform`. Les autres plateformes de
    sortie ne sont prises en compte que si `quotes` fournit leur propre cotation.
    """
    liquidity_policy = liquidity_policy or LiquidityPolicy()
    economic_policy = economic_policy or EconomicPolicy()

    liquidity = assess_liquidity(market, liquidity_policy)
    price, basis = reference_price(market, liquidity_policy)

    if price is None:
        return Score(
            decision=Decision.REJECT,
            edge=0.0,
            expected_value=0.0,
            sell_probability=0.0,
            breakeven_hit_rate=1.0,
            exit=None,
            liquidity=liquidity,
            reasons=("aucun prix de sortie executable (ni ventes recentes, ni bid)",),
        )

    # Le prix de reference ne vaut que sur la plateforme dont viennent les donnees
    # de marche. Le reporter ailleurs surestime systematiquement la marge: Vinted ne
    # preleve rien cote vendeur, donc au meme prix affiche il gagnerait toujours -
    # alors qu'une GR ancienne s'y negocie bien en dessous de StockX.
    # Une plateforme sans cotation propre est simplement ecartee de la comparaison.
    all_quotes = {
        platform: price for platform in schedules if platform.startswith(market_platform)
    }
    if quotes:
        all_quotes.update(quotes)

    exit_ = best_exit(all_quotes, schedules, basis.value if basis else "")
    if exit_ is None:
        return Score(
            decision=Decision.REJECT,
            edge=0.0,
            expected_value=0.0,
            sell_probability=0.0,
            breakeven_hit_rate=1.0,
            exit=None,
            liquidity=liquidity,
            reasons=("aucune plateforme de sortie configuree",),
        )

    edge = round(exit_.net - cost.total, 2)
    p_sell = sell_probability(market, return_window_days, economic_policy)

    downside = economic_policy.return_cost
    ev = round(
        p_sell * edge - (1 - p_sell) * downside - economic_policy.time_cost,
        2,
    )
    breakeven = round(downside / (edge + downside), 4) if edge + downside > 0 else 1.0

    reasons: list[str] = list(liquidity.reasons)
    if edge < economic_policy.min_edge:
        reasons.append(f"marge nette de {edge:.2f} EUR (minimum {economic_policy.min_edge:.2f})")
    if ev < economic_policy.min_ev:
        reasons.append(f"esperance de {ev:.2f} EUR (minimum {economic_policy.min_ev:.2f})")

    if not reasons:
        decision = Decision.BUY
    elif liquidity.passed and edge > 0:
        decision = Decision.REVIEW
    else:
        decision = Decision.REJECT

    return Score(
        decision=decision,
        edge=edge,
        expected_value=ev,
        sell_probability=p_sell,
        breakeven_hit_rate=breakeven,
        exit=exit_,
        liquidity=liquidity,
        reasons=tuple(reasons),
    )
