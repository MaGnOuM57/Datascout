"""Genere un tableau de bord d'exemple.

    python3 demo_dashboard.py [chemin.html]

ATTENTION: les ventes de ce script sont SYNTHETIQUES. L'environnement de
developpement n'a pas acces a stockx.com, aucune donnee reelle n'a pu etre
collectee. Ce fichier sert a valider la forme du tableau de bord, pas a decider
d'un achat.

Pour du reel, depuis une machine qui a acces au site:

    python3 -m sneakerarb.cli calibrate "<url fiche>" --brand adidas
    python3 -m sneakerarb.cli collect "<url fiche>" --brand adidas --out data/
    python3 -m sneakerarb.cli dashboard data/*.json --out dashboard.html
"""

from __future__ import annotations

import random
import sys
from datetime import datetime, timedelta, timezone

from sneakerarb.dashboard import SkuView, write
from sneakerarb.sales import Sale, SalesHistory

NOW = datetime(2026, 8, 4, tzinfo=timezone.utc)

# (taille, ventes sur 90 j, prix median). Le profil reproduit ce que la strategie
# cherche: du volume au centre, et sur les tailles de queue peu de ventes mais un
# prix nettement plus haut, parce que l'offre y est structurellement rare.
SAMBA = [
    ("men:7", 9, 96), ("men:7.5", 14, 98), ("men:8", 26, 101), ("men:8.5", 34, 104),
    ("men:9", 41, 106), ("men:9.5", 38, 105), ("men:10", 33, 103), ("men:10.5", 21, 102),
    ("men:11", 15, 104), ("men:11.5", 8, 112), ("men:12", 5, 127), ("men:12.5", 3, 149),
    ("men:13", 2, 161), ("men:14", 0, 0),
]

GAZELLE = [
    ("men:7", 4, 78), ("men:7.5", 6, 79), ("men:8", 11, 82), ("men:8.5", 13, 84),
    ("men:9", 16, 85), ("men:9.5", 12, 84), ("men:10", 9, 83), ("men:10.5", 5, 86),
    ("men:11", 3, 91), ("men:11.5", 1, 104), ("men:12", 1, 118), ("men:12.5", 0, 0),
]


def synth(profile, rng, days=88):
    sales, quotes = [], {}
    for size_key, count, median in profile:
        if not count:
            continue
        for _ in range(count):
            sales.append(
                Sale(
                    size_key=size_key,
                    amount=round(median * rng.uniform(0.92, 1.08), 2),
                    sold_at=NOW - timedelta(days=rng.uniform(0, days)),
                )
            )
        # Le carnet se resserre quand la taille tourne: spread etroit au centre,
        # plus large sur les tailles de queue, ou l'ask attend plus longtemps.
        half_spread = 0.05 if count >= 10 else 0.09
        quotes[size_key] = (
            round(median * (1 - half_spread), 2),
            round(median * (1 + half_spread), 2),
            max(1, count // 3),
        )
    return sales, quotes


def main() -> None:
    rng = random.Random(20260804)
    out = sys.argv[1] if len(sys.argv) > 1 else "dashboard.html"

    views = []
    for style_code, label, profile in [
        ("B75806", "adidas Samba OG", SAMBA),
        ("BB5476", "adidas Gazelle", GAZELLE),
    ]:
        sales, quotes = synth(profile, rng)
        views.append(
            SkuView(
                style_code=style_code,
                label=label,
                history=SalesHistory(style_code, sales),
                quotes=quotes,
            )
        )

    write(
        views,
        out,
        title="Liquidite par variante — adidas Samba / Gazelle",
        asof=NOW,
        note=(
            "DONNEES SYNTHETIQUES. Aucune collecte reelle n'a eu lieu: "
            "l'environnement de developpement n'a pas acces a stockx.com. Ce rendu "
            "valide la forme du tableau, pas un prix. Lancer la collecte en local "
            "pour des chiffres exploitables."
        ),
    )

    total = sum(len(v.history.sales) for v in views)
    print(f"{out} — {len(views)} SKU, {total} ventes synthetiques")
    for view in views:
        print(f"  {view.style_code:<10} {view.label:<20} {len(view.history.sizes())} tailles")


if __name__ == "__main__":
    main()
