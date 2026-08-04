import unittest

from sneakerarb import db
from sneakerarb.sizes import CanonicalSize, Category


class DBTestCase(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        db.init_schema(self.conn)
        self.conn.execute(
            "INSERT INTO merchant (id, name, domain, return_window_days) VALUES (1, 'boutique', 'x.fr', 60)"
        )
        db.upsert_sku(self.conn, "FD1437-100", "Nike", "nike", model="Air Max 1", msrp=150.0)
        self.variant = db.upsert_variant(
            self.conn, "FD1437-100", CanonicalSize(Category.MEN, 9.0)
        )
        self.conn.commit()

    def tearDown(self):
        self.conn.close()


class TestSchema(DBTestCase):
    def test_variant_is_unique_per_size(self):
        again = db.upsert_variant(self.conn, "FD1437-100", CanonicalSize(Category.MEN, 9.0))
        self.assertEqual(again, self.variant)

    def test_men_and_gs_are_distinct_variants(self):
        gs = db.upsert_variant(self.conn, "FD1437-100", CanonicalSize(Category.GS, 9.0))
        self.assertNotEqual(gs, self.variant)

    def test_snapshots_accumulate_rather_than_overwrite(self):
        for price in (159.0, 139.0, 119.0):
            db.record_retail_offer(
                self.conn, merchant_id=1, variant_id=self.variant, price=price, in_stock=True
            )
        count = self.conn.execute("SELECT COUNT(*) AS n FROM retail_offer_snapshot").fetchone()
        self.assertEqual(count["n"], 3)

    def test_market_snapshot(self):
        db.record_market(
            self.conn,
            variant_id=self.variant,
            platform="stockx",
            highest_bid=180.0,
            lowest_ask=205.0,
            sales_90d=18,
        )
        row = self.conn.execute("SELECT * FROM market_snapshot").fetchone()
        self.assertEqual(row["sales_90d"], 18)
        self.assertEqual(row["platform"], "stockx")


class TestCoverage(DBTestCase):
    def _seed_day(self, day, merchants, price):
        for merchant_id in range(1, merchants + 1):
            self.conn.execute(
                "INSERT OR IGNORE INTO merchant (id, name, domain) VALUES (?, ?, ?)",
                (merchant_id, f"m{merchant_id}", f"m{merchant_id}.fr"),
            )
            self.conn.execute(
                """
                INSERT INTO retail_offer_snapshot
                    (merchant_id, variant_id, observed_at, price, in_stock)
                VALUES (?, ?, ?, ?, 1)
                """,
                (merchant_id, self.variant, f"{day} 09:00:00", price),
            )
        self.conn.commit()
        db.rollup_coverage(self.conn, day)

    def test_rollup_counts_merchants_in_stock(self):
        self._seed_day("2026-06-01", merchants=8, price=140.0)
        row = self.conn.execute("SELECT * FROM sku_coverage_daily").fetchone()
        self.assertEqual(row["merchants_in_stock"], 8)
        self.assertEqual(row["min_price"], 140.0)

    def test_rollup_is_idempotent(self):
        self._seed_day("2026-06-01", merchants=8, price=140.0)
        db.rollup_coverage(self.conn, "2026-06-01")
        rows = self.conn.execute("SELECT COUNT(*) AS n FROM sku_coverage_daily").fetchone()
        self.assertEqual(rows["n"], 1)

    def test_drying_up_signal(self):
        # 12 marchands -> 3, a prix inchange: le plafond de prix retail disparait.
        self._seed_day("2026-06-01", merchants=12, price=140.0)
        self._seed_day("2026-06-25", merchants=3, price=140.0)
        trend = db.coverage_trend(self.conn, "FD1437-100", days=100000)
        self.assertEqual(trend.merchants_start, 12)
        self.assertEqual(trend.merchants_end, 3)
        self.assertEqual(trend.scarcity_ratio, 0.25)
        self.assertTrue(trend.is_drying_up)

    def test_still_widely_available_is_not_a_signal(self):
        self._seed_day("2026-06-01", merchants=12, price=140.0)
        self._seed_day("2026-06-25", merchants=11, price=140.0)
        trend = db.coverage_trend(self.conn, "FD1437-100", days=100000)
        self.assertFalse(trend.is_drying_up)

    def test_stock_drop_with_a_collapsing_price_is_not_a_signal(self):
        # Le stock part parce que c'est brade, pas parce que ca devient rare.
        self._seed_day("2026-06-01", merchants=12, price=140.0)
        self._seed_day("2026-06-25", merchants=3, price=70.0)
        trend = db.coverage_trend(self.conn, "FD1437-100", days=100000)
        self.assertFalse(trend.is_drying_up)

    def test_trend_needs_at_least_two_points(self):
        self._seed_day("2026-06-01", merchants=5, price=140.0)
        self.assertIsNone(db.coverage_trend(self.conn, "FD1437-100", days=100000))


class TestMatcherPrecision(DBTestCase):
    def _candidate(self, confidence):
        cur = self.conn.execute(
            """
            INSERT INTO candidate
                (variant_id, merchant_id, landed_cost, exit_platform, exit_price,
                 exit_basis, net_payout, edge, expected_value, sell_probability,
                 decision, match_confidence)
            VALUES (?, 1, 120, 'stockx_l1', 200, 'recent_sales_median', 171, 51, 35, 0.8, 'buy', ?)
            """,
            (self.variant, confidence),
        )
        return int(cur.lastrowid)

    def test_precision_by_confidence_bucket(self):
        for confidence, verdict in [
            (0.95, "accept"),
            (0.95, "accept"),
            (0.95, "accept"),
            (0.65, "accept"),
            (0.65, "reject"),
        ]:
            candidate_id = self._candidate(confidence)
            self.conn.execute(
                "INSERT INTO validation (candidate_id, verdict) VALUES (?, ?)",
                (candidate_id, verdict),
            )
        self.conn.commit()

        buckets = {b["confidence_from"]: b for b in db.matcher_precision(self.conn, buckets=5)}
        self.assertEqual(buckets[0.8]["precision"], 1.0)
        self.assertEqual(buckets[0.6]["precision"], 0.5)


class TestViews(DBTestCase):
    def test_validation_queue_orders_by_expected_value(self):
        for ev in (12.0, 48.0, 30.0):
            self.conn.execute(
                """
                INSERT INTO candidate
                    (variant_id, merchant_id, landed_cost, exit_platform, exit_price,
                     exit_basis, net_payout, edge, expected_value, sell_probability, decision)
                VALUES (?, 1, 120, 'stockx_l1', 200, 'recent_sales_median', 171, 51, ?, 0.8, 'buy')
                """,
                (self.variant, ev),
            )
        self.conn.commit()
        rows = self.conn.execute("SELECT expected_value FROM v_validation_queue").fetchall()
        self.assertEqual([r["expected_value"] for r in rows], [48.0, 30.0, 12.0])

    def test_return_deadline_view(self):
        self.conn.execute(
            """
            INSERT INTO candidate
                (id, variant_id, merchant_id, landed_cost, exit_platform, exit_price,
                 exit_basis, net_payout, edge, expected_value, sell_probability, decision)
            VALUES (1, ?, 1, 120, 'stockx_l1', 200, 'recent_sales_median', 171, 51, 35, 0.8, 'buy')
            """,
            (self.variant,),
        )
        self.conn.execute(
            """
            INSERT INTO position (candidate_id, purchased_at, return_deadline, cost, status)
            VALUES (1, date('now', '-50 days'), date('now', '+7 days'), 120, 'listed')
            """
        )
        self.conn.commit()
        row = self.conn.execute("SELECT * FROM v_return_deadlines").fetchone()
        self.assertEqual(row["days_left"], 6)  # julianday tronque a l'entier inferieur

    def test_merchant_return_rate(self):
        self.conn.execute(
            """
            INSERT INTO candidate
                (id, variant_id, merchant_id, landed_cost, exit_platform, exit_price,
                 exit_basis, net_payout, edge, expected_value, sell_probability, decision)
            VALUES (1, ?, 1, 120, 'stockx_l1', 200, 'recent_sales_median', 171, 51, 35, 0.8, 'buy')
            """,
            (self.variant,),
        )
        for status in ("returned", "returned", "sold", "sold"):
            self.conn.execute(
                "INSERT INTO position (candidate_id, purchased_at, cost, status) VALUES (1, date('now'), 120, ?)",
                (status,),
            )
        self.conn.commit()
        row = self.conn.execute("SELECT * FROM v_merchant_return_rate").fetchone()
        self.assertEqual(row["return_rate"], 0.5)
        self.assertGreater(row["return_rate"], row["max_return_rate"])


if __name__ == "__main__":
    unittest.main()
