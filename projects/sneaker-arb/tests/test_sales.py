import unittest
from datetime import datetime, timedelta, timezone

from sneakerarb.sales import (
    Sale,
    SalesHistory,
    SalesHistoryMarketSource,
    build_history,
    summarize,
)
from sneakerarb.sizes import CanonicalSize, Category

NOW = datetime(2026, 8, 1, tzinfo=timezone.utc)


def sale(days_ago, amount, size="men:9"):
    return Sale(size_key=size, amount=amount, sold_at=NOW - timedelta(days=days_ago))


class TestSalesHistory(unittest.TestCase):
    def test_groups_by_size(self):
        history = SalesHistory("GY7386", [sale(1, 100), sale(2, 110, "men:10")])
        self.assertEqual(history.sizes(), ["men:10", "men:9"])

    def test_market_counts_the_90_day_window(self):
        history = SalesHistory(
            "GY7386", [sale(5, 100), sale(40, 105), sale(120, 90)]
        )
        market = history.market_for("men:9", asof=NOW)
        self.assertEqual(market.sales_90d, 2)
        self.assertEqual(market.last_sale_days, 5)

    def test_recent_sales_are_most_recent_first(self):
        history = SalesHistory(
            "GY7386", [sale(1, 100), sale(3, 200), sale(2, 150)]
        )
        market = history.market_for("men:9", asof=NOW)
        self.assertEqual(market.recent_sales, [100.0, 150.0, 200.0])

    def test_recent_sales_are_capped(self):
        history = SalesHistory("GY7386", [sale(i, 100 + i) for i in range(1, 12)])
        self.assertEqual(len(history.market_for("men:9", asof=NOW).recent_sales), 5)

    def test_size_without_sales(self):
        history = SalesHistory("GY7386", [sale(1, 100)])
        market = history.market_for("men:12", asof=NOW)
        self.assertEqual(market.sales_90d, 0)
        self.assertIsNone(market.last_sale_days)

    def test_quotes_are_passed_through_not_deduced(self):
        history = SalesHistory("GY7386", [sale(1, 100)])
        market = history.market_for("men:9", highest_bid=88.0, lowest_ask=112.0, asof=NOW)
        self.assertEqual(market.highest_bid, 88.0)
        self.assertEqual(market.lowest_ask, 112.0)

    def test_liquidity_is_computed_per_size(self):
        # Taille centrale qui tourne, taille de queue morte: meme SKU.
        sales = [sale(i, 100, "men:9") for i in range(1, 30)]
        sales.append(sale(200, 240, "men:13"))
        history = SalesHistory("GY7386", sales)
        self.assertGreater(history.market_for("men:9", asof=NOW).sales_90d, 20)
        self.assertEqual(history.market_for("men:13", asof=NOW).sales_90d, 0)


class TestTruncation(unittest.TestCase):
    def test_untruncated_history_counts_records(self):
        history = SalesHistory("GY7386", [sale(i, 100) for i in range(1, 20)], truncated=False)
        self.assertEqual(history.market_for("men:9", asof=NOW).sales_90d, 19)

    def test_truncated_history_extrapolates_the_rate(self):
        # 40 ventes lues sur 20 jours: le rythme reel donne ~180 ventes sur 90 j.
        # Compter les enregistrements sous-estimerait le rythme d'un facteur 4.
        sales = [sale(days, 100) for days in range(1, 21) for _ in range(2)]
        history = SalesHistory("GY7386", sales, truncated=True)
        market = history.market_for("men:9", asof=NOW)
        self.assertGreater(market.sales_90d, 150)
        self.assertLess(market.sales_90d, 210)

    def test_truncated_but_spanning_the_full_window(self):
        # L'historique couvre deja 90 jours: rien a extrapoler.
        sales = [sale(1, 100), sale(89, 100)]
        history = SalesHistory("GY7386", sales, truncated=True)
        self.assertEqual(history.market_for("men:9", asof=NOW).sales_90d, 2)

    def test_extrapolation_never_lowers_the_count(self):
        sales = [sale(1, 100), sale(2, 100), sale(3, 100)]
        history = SalesHistory("GY7386", sales, truncated=True)
        self.assertGreaterEqual(history.market_for("men:9", asof=NOW).sales_90d, 3)


class TestBuildHistory(unittest.TestCase):
    def test_iso_dates(self):
        history = build_history(
            "GY7386",
            [{"size_key": "men:9", "amount": 100, "sold_at": "2026-07-30T10:00:00Z"}],
        )
        self.assertEqual(len(history.sales), 1)

    def test_alternative_date_formats(self):
        for value in ("2026-07-30", "2026-07-30 10:00:00", "30/07/2026"):
            with self.subTest(value=value):
                history = build_history(
                    "GY7386", [{"size_key": "men:9", "amount": 100, "sold_at": value}]
                )
                self.assertEqual(len(history.sales), 1)

    def test_unparseable_rows_are_dropped_not_guessed(self):
        history = build_history(
            "GY7386",
            [
                {"size_key": "men:9", "amount": 100, "sold_at": "hier"},
                {"size_key": "men:9", "sold_at": "2026-07-30"},
                {"amount": 100, "sold_at": "2026-07-30"},
                {"size_key": "men:9", "amount": 100, "sold_at": "2026-07-30"},
            ],
        )
        self.assertEqual(len(history.sales), 1)

    def test_naive_datetimes_are_assumed_utc(self):
        history = build_history(
            "GY7386",
            [{"size_key": "men:9", "amount": 100, "sold_at": datetime(2026, 7, 30)}],
        )
        self.assertEqual(history.sales[0].sold_at.tzinfo, timezone.utc)


class TestMarketSource(unittest.TestCase):
    def setUp(self):
        self.source = SalesHistoryMarketSource()
        self.source.add(SalesHistory("GY7386", [sale(2, 100), sale(10, 105), sale(20, 98)]))
        self.source.quotes[("GY7386", "men:9")] = (95.0, 118.0, 6)

    def test_quote_combines_history_and_book(self):
        market = self.source.quote("GY7386", CanonicalSize(Category.MEN, 9.0))
        self.assertEqual(market.sales_90d, 3)
        self.assertEqual(market.highest_bid, 95.0)
        self.assertEqual(market.asks_at_or_below, 6)

    def test_unknown_sku(self):
        self.assertIsNone(self.source.quote("XX0000-000", CanonicalSize(Category.MEN, 9.0)))

    def test_size_with_neither_sales_nor_book_is_not_quoted(self):
        # Pas "cotee a zero": pas cotee du tout.
        self.assertIsNone(self.source.quote("GY7386", CanonicalSize(Category.MEN, 13.0)))

    def test_plugs_into_the_pipeline_contract(self):
        from sneakerarb.market import MarketSource

        self.assertIsInstance(self.source, MarketSource)


class TestSummarize(unittest.TestCase):
    def test_rows_per_size(self):
        history = SalesHistory(
            "GY7386", [sale(1, 100), sale(5, 120), sale(2, 240, "men:13")]
        )
        rows = {r["size_key"]: r for r in summarize(history, asof=NOW)}
        self.assertEqual(rows["men:9"]["observed"], 2)
        self.assertEqual(rows["men:9"]["min"], 100.0)
        self.assertEqual(rows["men:9"]["max"], 120.0)
        self.assertEqual(rows["men:13"]["sales_90d"], 1)


if __name__ == "__main__":
    unittest.main()
