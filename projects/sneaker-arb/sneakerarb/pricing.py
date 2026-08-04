"""Cout d'achat livre et payout net par plateforme.

Deux erreurs suffisent a rendre un scanner d'arbitrage systematiquement faux:
raisonner sur le "last sale" affiche plutot que sur ce qu'on encaisse reellement,
et oublier que le port vendeur et les frais de paiement mangent 12 a 15 % du prix.

Ce module ne calcule que des montants nets. Aucun autre module du pipeline ne
manipule un prix brut.

Les baremes ci-dessous sont des valeurs par defaut a verifier contre le tableau de
bord vendeur: ils changent (StockX a releve le port vendeur US de 4 a 5 $ en
fevrier 2026) et un bareme perime fausse tout le scoring.
"""

from __future__ import annotations

from dataclasses import dataclass, field

# Paliers vendeur StockX: la commission baisse avec le volume.
# C'est un actif: une non-livraison fait perdre un niveau, donc des points de marge
# sur toutes les ventes suivantes.
STOCKX_LEVEL_FEES = {
    1: 0.09,
    2: 0.085,
    3: 0.08,
    4: 0.075,
    5: 0.07,
}


@dataclass(frozen=True)
class FeeSchedule:
    """Bareme vendeur d'une plateforme de sortie."""

    platform: str
    transaction_pct: float = 0.0
    payment_pct: float = 0.0
    cashout_pct: float = 0.0
    flat_fee: float = 0.0
    shipping_fee: float = 0.0

    @property
    def total_pct(self) -> float:
        return self.transaction_pct + self.payment_pct + self.cashout_pct


def stockx(level: int = 1, shipping_fee: float = 5.0, currency: str = "EUR") -> FeeSchedule:
    if level not in STOCKX_LEVEL_FEES:
        raise ValueError(f"palier StockX inconnu: {level} (attendu 1-5)")
    return FeeSchedule(
        platform=f"stockx_l{level}",
        transaction_pct=STOCKX_LEVEL_FEES[level],
        payment_pct=0.03,
        shipping_fee=shipping_fee,
    )


def goat(commission_pct: float = 0.095, seller_fee: float = 5.0) -> FeeSchedule:
    return FeeSchedule(
        platform="goat",
        transaction_pct=commission_pct,
        cashout_pct=0.029,
        flat_fee=seller_fee,
    )


def vinted() -> FeeSchedule:
    """Cote vendeur, Vinted ne preleve rien: la protection acheteur est payee par
    l'acheteur. Le prix affiche est donc le montant encaisse."""
    return FeeSchedule(platform="vinted")


@dataclass(frozen=True)
class Payout:
    platform: str
    price: float
    fees: dict[str, float] = field(default_factory=dict)

    @property
    def total_fees(self) -> float:
        return round(sum(self.fees.values()), 2)

    @property
    def net(self) -> float:
        return round(self.price - self.total_fees, 2)


def net_payout(price: float, schedule: FeeSchedule) -> Payout:
    """Montant reellement encaisse pour une vente au prix `price`."""
    if price < 0:
        raise ValueError("prix negatif")
    fees = {
        "transaction": round(price * schedule.transaction_pct, 2),
        "payment": round(price * schedule.payment_pct, 2),
        "cashout": round(price * schedule.cashout_pct, 2),
        "flat": round(schedule.flat_fee, 2),
        "shipping": round(schedule.shipping_fee, 2),
    }
    return Payout(schedule.platform, round(price, 2), {k: v for k, v in fees.items() if v})


@dataclass(frozen=True)
class LandedCost:
    """Ce que la paire coute reellement, livree, une fois toutes les remises passees."""

    unit_price: float
    shipping: float = 0.0
    discount: float = 0.0
    cashback: float = 0.0
    vat_reclaimed: float = 0.0

    @property
    def total(self) -> float:
        return round(
            self.unit_price + self.shipping - self.discount - self.cashback - self.vat_reclaimed,
            2,
        )


def landed_cost(
    unit_price: float,
    shipping: float = 0.0,
    discount_pct: float = 0.0,
    discount_amount: float = 0.0,
    cashback_pct: float = 0.0,
    vat_rate: float | None = None,
    vat_reclaimable: bool = False,
) -> LandedCost:
    """Cout d'achat livre TTC.

    `vat_reclaimable` ne s'applique qu'a un acheteur assujetti disposant d'une
    facture: la TVA d'amont devient deductible et sort du cout de revient. Un
    particulier la subit et doit laisser ce drapeau a False.
    """
    if unit_price < 0:
        raise ValueError("prix negatif")

    discount = round(unit_price * discount_pct + discount_amount, 2)
    net_price = unit_price - discount
    cashback = round((net_price + shipping) * cashback_pct, 2)

    reclaimed = 0.0
    if vat_reclaimable and vat_rate:
        reclaimed = round((net_price + shipping) * vat_rate / (1 + vat_rate), 2)

    return LandedCost(
        unit_price=round(unit_price, 2),
        shipping=round(shipping, 2),
        discount=discount,
        cashback=cashback,
        vat_reclaimed=reclaimed,
    )


@dataclass(frozen=True)
class Exit:
    """Une sortie possible: une plateforme, un prix de reference, un net."""

    platform: str
    price: float
    net: float
    basis: str  # "highest_bid" ou "recent_sales_median"


def best_exit(quotes: dict[str, float], schedules: dict[str, FeeSchedule], basis: str) -> Exit | None:
    """Meilleure sortie nette parmi les plateformes cotees.

    Compare des nets, jamais des prix affiches: un prix Vinted plus bas peut battre
    un prix StockX plus haut une fois les 12-15 % de frais retires.
    """
    best: Exit | None = None
    for platform, price in quotes.items():
        schedule = schedules.get(platform)
        if schedule is None or price is None:
            continue
        payout = net_payout(price, schedule)
        candidate = Exit(platform, round(price, 2), payout.net, basis)
        if best is None or candidate.net > best.net:
            best = candidate
    return best
