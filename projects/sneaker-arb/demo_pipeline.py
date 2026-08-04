"""Passage complet sur deux marchands fictifs, sans reseau ni cle API.

    python3 demo_pipeline.py

Montre la chaine catalogue -> file de validation, le taux de rejet par motif (la
metrique de sante des connecteurs), et le signal de rarefaction.
"""

from __future__ import annotations

from sneakerarb import db, pipeline
from sneakerarb.connectors.http import FixtureFetcher
from sneakerarb.connectors.sfcc import SFCCConnector, sfcc
from sneakerarb.connectors.shopify import ShopifyConnector, shopify
from sneakerarb.market import FixtureMarketSource
from sneakerarb.pricing import stockx
from sneakerarb.scoring import VariantMarket

SCHEDULES = {"stockx_l1": stockx(level=1, shipping_fee=5.0)}

MARKET = FixtureMarketSource(
    {
        ("FD1437-100", "men:9"): VariantMarket(
            sales_90d=16, last_sale_days=5, highest_bid=178.0, lowest_ask=205.0,
            recent_sales=[196.0, 199.0, 201.0, 200.0, 204.0],
        ),
        ("FD1437-100", "men:12"): VariantMarket(
            # Taille de queue: peu de ventes mais un bid nettement plus haut,
            # parce que l'offre y est structurellement rare.
            sales_90d=5, last_sale_days=12, highest_bid=232.0, lowest_ask=265.0,
            recent_sales=[240.0, 236.0],
        ),
        ("GY7386", "men:9.5"): VariantMarket(
            sales_90d=1, last_sale_days=140, highest_bid=64.0, lowest_ask=119.0,
        ),
    }
)

SHOPIFY_PAYLOAD = {
    "https://boutique-longue.example/products.json?limit=250&page=1": {
        "products": [
            {
                "id": 1,
                "title": "Nike Air Max 1 '86 OG Big Bubble Homme",
                "handle": "air-max-1-86-og",
                "vendor": "Nike",
                "tags": ["FD1437-100"],
                "options": [{"name": "Couleur", "position": 1}, {"name": "Taille", "position": 2}],
                "variants": [
                    {"id": 11, "option1": "Blanc", "option2": "42.5", "sku": "FD1437-100",
                     "price": "139.00", "available": True},
                    {"id": 12, "option1": "Blanc", "option2": "46", "sku": "FD1437-100",
                     "price": "119.00", "available": True},
                    {"id": 13, "option1": "Blanc", "option2": "44", "sku": "FD1437-100",
                     "price": "139.00", "available": False},
                    {"id": 14, "option1": "Blanc", "option2": "UK 6", "sku": "FD1437-100",
                     "price": "109.00", "available": True},
                ],
            },
            {
                "id": 2,
                "title": "adidas Samba OG Homme",
                "handle": "samba-og",
                "vendor": "adidas",
                "tags": ["GY7386"],
                "options": [{"name": "Taille", "position": 1}],
                "variants": [
                    {"id": 21, "option1": "43 1/3", "sku": "GY7386", "price": "84.00",
                     "available": True}
                ],
            },
            {
                "id": 3,
                "title": "Nike Air Force 1 blanche",
                "handle": "af1",
                "vendor": "Nike",
                "tags": ["Promo"],
                "options": [{"name": "Taille", "position": 1}],
                "variants": [
                    {"id": 31, "option1": "42", "sku": "AF1-BLANC-42", "price": "89.00",
                     "available": True}
                ],
            },
        ]
    }
}

SFCC_ROOT = "https://boutique-rapide.example/s/shop/dw/shop/v21_3"
SFCC_PAYLOAD = {
    f"{SFCC_ROOT}/product_search?q=&count=200&start=0": {
        "hits": [{"product_id": "FD1437-100"}],
        "total": 1,
    },
    f"{SFCC_ROOT}/products/(FD1437-100)?expand=availability,prices,variations": {
        "data": [
            {
                "id": "FD1437-100",
                "name": "Nike Air Max 1 '86 OG",
                "brand": "Nike",
                "manufacturer_sku": "FD1437-100",
                "c_productType": "Homme",
                "variation_attributes": [
                    {"id": "size", "values": [{"value": "425", "name": "42.5"},
                                              {"value": "460", "name": "46"}]}
                ],
                "variants": [
                    {"product_id": "s-425", "orderable": True, "price": 132.0,
                     "variation_values": {"size": "425"}},
                    {"product_id": "s-460", "orderable": True, "price": 132.0,
                     "variation_values": {"size": "460"}},
                ],
            }
        ]
    },
}


def main() -> None:
    conn = db.connect(":memory:")
    db.init_schema(conn)

    connectors = [
        ShopifyConnector(
            shopify("boutique-longue", "https://boutique-longue.example",
                    return_window_days=60, shipping_cost=4.9),
            FixtureFetcher(SHOPIFY_PAYLOAD),
        ),
        SFCCConnector(
            sfcc("boutique-rapide", "https://boutique-rapide.example", "shop",
                 return_window_days=14, shipping_cost=4.9),
            FixtureFetcher(SFCC_PAYLOAD),
        ),
    ]

    print("=" * 78)
    print("PASSAGE DE CRAWL")
    print("=" * 78)

    for connector in connectors:
        result = pipeline.run(connector, MARKET, conn, schedules=SCHEDULES)
        print(f"\n{result.summary()}")
        if result.rejections:
            print("  rejets par motif (sante du connecteur):")
            for reason, count in sorted(result.rejections.items()):
                print(f"    {reason:<24} {count}")

    print("\n" + "=" * 78)
    print("FILE DE VALIDATION  (esperance decroissante)")
    print("=" * 78)
    print(
        f"\n{'taille':<9} {'marchand':<17} {'retour':>7} {'achat':>8} "
        f"{'net':>8} {'marge':>8} {'p(v)':>6} {'esp.':>8}"
    )
    for row in conn.execute("SELECT * FROM v_validation_queue"):
        print(
            f"{row['size_key']:<9} {row['merchant']:<17} "
            f"{row['return_window_days']:>5} j {row['landed_cost']:>8.2f} "
            f"{row['exit_price']:>8.2f} {row['edge']:>8.2f} "
            f"{row['sell_probability']:>6.0%} {row['expected_value']:>8.2f}"
        )

    print("\n" + "=" * 78)
    print("SIGNAL DE RAREFACTION")
    print("=" * 78)

    variant = conn.execute("SELECT id FROM variant LIMIT 1").fetchone()["id"]
    for day, merchants in (("2026-06-01", 12), ("2026-07-15", 3)):
        for merchant_id in range(1, merchants + 1):
            conn.execute(
                "INSERT OR IGNORE INTO merchant (id, name, domain) VALUES (?, ?, ?)",
                (100 + merchant_id, f"m{merchant_id}", f"m{merchant_id}.fr"),
            )
            conn.execute(
                """
                INSERT INTO retail_offer_snapshot
                    (merchant_id, variant_id, observed_at, price, in_stock)
                VALUES (?, ?, ?, 139.0, 1)
                """,
                (100 + merchant_id, variant, f"{day} 09:00:00"),
            )
        db.rollup_coverage(conn, day)

    trend = db.coverage_trend(conn, "FD1437-100", days=100000)
    print(
        f"\nFD1437-100  {trend.merchants_start} marchands le {trend.first_day}"
        f"  ->  {trend.merchants_end} le {trend.last_day}"
    )
    print(f"  couverture restante  {trend.scarcity_ratio:.0%}")
    print(f"  prix plancher        {trend.min_price_start:.2f} -> {trend.min_price_end:.2f} EUR")
    print(f"  signal d'achat       {'OUI' if trend.is_drying_up else 'non'}")
    print("\n  Le stock retail s'effondre alors que le prix n'a pas bouge: le plafond")
    print("  de prix resale disparait. Une paire soldee chez 12 marchands est un")
    print("  piege, la meme chez 2 est une opportunite.")

    conn.close()


if __name__ == "__main__":
    main()
