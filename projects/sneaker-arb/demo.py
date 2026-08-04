"""Deroule le pipeline complet sur des fiches marchand fictives.

    python3 demo.py

Montre les trois comportements qui decident de la rentabilite du systeme:
appariement refuse plutot que devine, marge calculee en net, et fenetre de retour
qui pese sur la decision.
"""

from __future__ import annotations

from sneakerarb.pricing import goat, landed_cost, stockx
from sneakerarb.resolver import Rejection, RetailOffer, resolve_offer
from sneakerarb.scoring import VariantMarket, score_candidate
from sneakerarb.sizes import Category, SizeSystem

SCHEDULES = {"stockx_l1": stockx(level=1, shipping_fee=5.0), "goat": goat()}

# Etat du carnet StockX pour la variante visee (FD1437-100 en US 9 homme).
MARKET = VariantMarket(
    sales_90d=16,
    last_sale_days=5,
    highest_bid=178.0,
    lowest_ask=205.0,
    recent_sales=[196.0, 199.0, 201.0, 200.0, 204.0],
    asks_at_or_below=4,
)

# Meme paire, meme taille, deux marchands: l'un moins cher mais a 14 jours de
# retour, l'autre plus cher mais a 60 jours.
MERCHANTS = {
    "boutique-rapide": {"return_window_days": 14, "size_system": SizeSystem.EU},
    "boutique-longue": {"return_window_days": 60, "size_system": SizeSystem.EU},
}

OFFERS = [
    RetailOffer(
        merchant="boutique-rapide",
        raw_size="EU 42.5",
        price=132.0,
        brand="Nike",
        sku="FD1437-100",
        title="Nike Air Max 1 '86 OG Big Bubble",
        category=Category.MEN,
    ),
    RetailOffer(
        merchant="boutique-longue",
        raw_size="EU 42.5",
        price=139.0,
        brand="Nike",
        sku="FD1437100",  # sans tiret: normalise
        title="Nike Air Max 1 86 OG",
        category=Category.MEN,
    ),
    RetailOffer(  # taille ambigue: UK 6 vaut US 6.5 ET US 7 chez Nike
        merchant="boutique-rapide",
        raw_size="UK 6",
        price=99.0,
        brand="Nike",
        sku="FD1437-100",
        category=Category.MEN,
    ),
    RetailOffer(  # pas de style code exploitable
        merchant="boutique-longue",
        raw_size="EU 42.5",
        price=95.0,
        brand="Nike",
        title="Nike Air Max 1 blanche",
        category=Category.MEN,
    ),
]


def main() -> None:
    print("=" * 78)
    print("PIPELINE  fiche marchand -> variante -> net -> decision")
    print("=" * 78)

    for offer in OFFERS:
        config = MERCHANTS[offer.merchant]
        print(f"\n{offer.merchant:<18} {offer.raw_size:<10} {offer.price:>7.2f} EUR")

        resolved = resolve_offer(offer, merchant_size_system=config["size_system"])
        if isinstance(resolved, Rejection):
            print(f"  ECARTE   {resolved.reason.value}: {resolved.detail}")
            continue

        print(f"  variante {resolved.variant_key}  (confiance {resolved.confidence})")

        cost = landed_cost(offer.price, shipping=4.9)
        score = score_candidate(
            market=MARKET,
            cost=cost,
            schedules=SCHEDULES,
            return_window_days=config["return_window_days"],
        )

        exit_ = score.exit
        print(f"  cout livre        {cost.total:>7.2f} EUR")
        print(f"  sortie            {exit_.platform} @ {exit_.price:.2f} ({exit_.basis})")
        print(f"  net encaisse      {exit_.net:>7.2f} EUR")
        print(f"  marge             {score.edge:>7.2f} EUR")
        print(
            f"  fenetre retour    {config['return_window_days']:>3} j"
            f"  -> p(vente) {score.sell_probability:.0%}"
        )
        print(f"  esperance         {score.expected_value:>7.2f} EUR")
        print(f"  seuil rentabilite {score.breakeven_hit_rate:>7.0%} de reussite")
        print(f"  DECISION          {score.decision.value.upper()}")
        for reason in score.reasons:
            print(f"    - {reason}")

    print("\n" + "=" * 78)
    print("A retenir: seul le prix d'achat separe les deux premieres lignes, et c'est")
    print("la fenetre de retour qui fait basculer la decision - pas les 7 EUR d'ecart.")
    print("=" * 78)


if __name__ == "__main__":
    main()
