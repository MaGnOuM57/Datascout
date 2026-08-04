import unittest

from sneakerarb import db, pipeline
from sneakerarb.connectors.http import FixtureFetcher
from sneakerarb.connectors.shopify import ShopifyConnector, shopify
from sneakerarb.market import CredentialsMissing, FixtureMarketSource, StockXClient
from sneakerarb.pricing import stockx
from sneakerarb.scoring import VariantMarket
from sneakerarb.sizes import CanonicalSize, Category

BASE = "https://boutique.example"
SCHEDULES = {"stockx_l1": stockx(level=1, shipping_fee=5.0)}

LIQUID = VariantMarket(
    sales_90d=16,
    last_sale_days=5,
    highest_bid=178.0,
    lowest_ask=205.0,
    recent_sales=[196.0, 199.0, 201.0, 200.0, 204.0],
)


def product(**kwargs):
    base = {
        "id": 1,
        "title": "Nike Air Max 1 '86 OG Homme",
        "handle": "air-max-1-86",
        "vendor": "Nike",
        "tags": ["FD1437-100"],
        "options": [{"name": "Taille", "position": 1}],
        "variants": [
            {"id": 11, "option1": "42.5", "sku": "FD1437-100", "price": "132.00", "available": True},
            {"id": 12, "option1": "44", "sku": "FD1437-100", "price": "132.00", "available": False},
            {"id": 13, "option1": "Taille unique", "sku": "FD1437-100", "price": "132.00", "available": True},
        ],
    }
    base.update(kwargs)
    return base


class TestPipeline(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        db.init_schema(self.conn)
        fetcher = FixtureFetcher(
            {f"{BASE}/products.json?limit=250&page=1": {"products": [product()]}}
        )
        self.connector = ShopifyConnector(
            shopify("boutique", BASE, return_window_days=60, shipping_cost=4.9), fetcher
        )
        self.market = FixtureMarketSource(
            {("FD1437-100", "men:9"): LIQUID, ("FD1437-100", "men:10"): LIQUID}
        )

    def tearDown(self):
        self.conn.close()

    def run_pipeline(self, market=None):
        return pipeline.run(
            self.connector,
            market or self.market,
            self.conn,
            schedules=SCHEDULES,
        )

    def test_end_to_end_produces_a_candidate(self):
        result = self.run_pipeline()
        self.assertEqual(result.offers, 3)
        self.assertEqual(result.resolved, 2)
        self.assertEqual(result.rejected, 1)
        self.assertEqual(result.buys, 1)

        row = self.conn.execute("SELECT * FROM v_validation_queue").fetchone()
        self.assertEqual(row["style_code"], "FD1437-100")
        self.assertEqual(row["size_key"], "men:9")
        self.assertEqual(row["merchant"], "boutique")
        self.assertAlmostEqual(row["landed_cost"], 136.9)

    def test_rejections_are_counted_by_reason(self):
        result = self.run_pipeline()
        self.assertEqual(result.rejections, {"size_unreadable": 1})

    def test_out_of_stock_variants_feed_the_series_but_not_the_candidates(self):
        self.run_pipeline()
        snapshots = self.conn.execute(
            "SELECT in_stock FROM retail_offer_snapshot ORDER BY in_stock"
        ).fetchall()
        self.assertEqual([r["in_stock"] for r in snapshots], [0, 1])
        candidates = self.conn.execute("SELECT COUNT(*) AS n FROM candidate").fetchone()
        self.assertEqual(candidates["n"], 1)

    def test_market_snapshots_are_persisted(self):
        self.run_pipeline()
        row = self.conn.execute("SELECT * FROM market_snapshot").fetchone()
        self.assertEqual(row["platform"], "stockx")
        self.assertEqual(row["sales_90d"], 16)

    def test_merchant_is_created_with_its_return_window(self):
        self.run_pipeline()
        row = self.conn.execute("SELECT * FROM merchant WHERE name = 'boutique'").fetchone()
        self.assertEqual(row["return_window_days"], 60)
        self.assertEqual(row["platform_type"], "shopify")

    def test_uncoted_variant_yields_no_candidate(self):
        result = self.run_pipeline(market=FixtureMarketSource({}))
        self.assertEqual(result.quoted, 0)
        self.assertEqual(result.candidates, 0)
        # La serie de stock est quand meme alimentee.
        rows = self.conn.execute("SELECT COUNT(*) AS n FROM retail_offer_snapshot").fetchone()
        self.assertEqual(rows["n"], 2)

    def test_illiquid_market_rejects_everything(self):
        dead = VariantMarket(sales_90d=0, last_sale_days=None, highest_bid=None)
        result = self.run_pipeline(
            market=FixtureMarketSource({("FD1437-100", "men:9"): dead})
        )
        self.assertEqual(result.candidates, 0)

    def test_return_window_flows_into_the_score(self):
        short = ShopifyConnector(
            shopify("rapide", BASE, return_window_days=14, shipping_cost=4.9),
            self.connector.fetcher,
        )
        long_result = self.run_pipeline()
        short_result = pipeline.run(short, self.market, self.conn, schedules=SCHEDULES)

        long_score = long_result.scored[0][1]
        short_score = short_result.scored[0][1]
        self.assertEqual(long_score.edge, short_score.edge)
        self.assertGreater(long_score.sell_probability, short_score.sell_probability)
        self.assertGreater(long_score.expected_value, short_score.expected_value)

    def test_second_pass_accumulates_snapshots(self):
        self.run_pipeline()
        self.run_pipeline()
        rows = self.conn.execute("SELECT COUNT(*) AS n FROM retail_offer_snapshot").fetchone()
        self.assertEqual(rows["n"], 4)
        variants = self.conn.execute("SELECT COUNT(*) AS n FROM variant").fetchone()
        self.assertEqual(variants["n"], 2)

    def test_summary_is_readable(self):
        self.assertIn("candidats", self.run_pipeline().summary())


class TestStockXClient(unittest.TestCase):
    def test_no_credentials_is_an_explicit_error(self):
        with self.assertRaises(CredentialsMissing):
            StockXClient().quote("FD1437-100", CanonicalSize(Category.MEN, 9.0))

    def test_variant_matching_is_numeric(self):
        size = CanonicalSize(Category.MEN, 9.0)
        self.assertTrue(StockXClient._variant_matches({"variantValue": "9"}, size))
        self.assertTrue(StockXClient._variant_matches({"variantValue": "US 9"}, size))
        self.assertFalse(StockXClient._variant_matches({"variantValue": "9.5"}, size))
        self.assertFalse(StockXClient._variant_matches({"variantValue": "M"}, size))

    def test_market_data_mapping(self):
        market = StockXClient._to_variant_market(
            {"highestBidAmount": 178.0, "lowestAskAmount": 205.0, "salesLast90Days": 16}
        )
        self.assertEqual(market.highest_bid, 178.0)
        self.assertEqual(market.sales_90d, 16)

    def test_missing_volume_defaults_to_zero_and_fails_the_gate(self):
        # Comportement voulu tant que la source de volume n'est pas confirmee:
        # mieux vaut ne rien acheter que d'acheter a l'aveugle.
        market = StockXClient._to_variant_market({"highestBidAmount": 178.0})
        self.assertEqual(market.sales_90d, 0)


class TestFixtureMarketSource(unittest.TestCase):
    def test_records_what_was_asked(self):
        source = FixtureMarketSource({("FD1437-100", "men:9"): LIQUID})
        source.quote("FD1437-100", CanonicalSize(Category.MEN, 9.0))
        source.quote("XX0000-000", CanonicalSize(Category.MEN, 9.0))
        self.assertEqual(source.asked, [("FD1437-100", "men:9"), ("XX0000-000", "men:9")])


if __name__ == "__main__":
    unittest.main()
