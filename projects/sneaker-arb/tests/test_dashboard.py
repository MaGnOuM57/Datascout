import unittest
from datetime import datetime, timedelta, timezone

from sneakerarb.dashboard import SkuView, render
from sneakerarb.sales import Sale, SalesHistory
from sneakerarb.scoring import LiquidityPolicy

NOW = datetime(2026, 8, 1, tzinfo=timezone.utc)


def sale(days_ago, amount, size):
    return Sale(size_key=size, amount=amount, sold_at=NOW - timedelta(days=days_ago))


def view(sales, quotes=None, truncated=False):
    history = SalesHistory("B75806", sales, truncated=truncated)
    return SkuView("B75806", "adidas Samba OG", history, quotes or {})


def central_and_tail():
    sales = [sale(i % 30, 100, "men:9") for i in range(30)]
    sales += [sale(i * 5, 160, "men:13") for i in range(4)]
    return sales


class TestRender(unittest.TestCase):
    def test_is_self_contained(self):
        html = render([view(central_and_tail())], asof=NOW)
        for forbidden in ("http://", "https://", "<img", "src="):
            self.assertNotIn(forbidden, html)

    def test_handles_both_themes(self):
        html = render([view(central_and_tail())], asof=NOW)
        self.assertIn("prefers-color-scheme: dark", html)
        self.assertIn('data-theme="light"', html)

    def test_wide_table_scrolls_inside_its_container(self):
        html = render([view(central_and_tail())], asof=NOW)
        self.assertIn("overflow-x: auto", html)

    def test_one_row_per_size(self):
        html = render([view(central_and_tail())], asof=NOW)
        self.assertIn('<td class="size">men:9</td>', html)
        self.assertIn('<td class="size">men:13</td>', html)

    def test_tail_premium_is_highlighted(self):
        # La taille de queue se paie 160 contre 100 au centre: c'est l'edge, il
        # doit sauter aux yeux.
        html = render([view(central_and_tail())], asof=NOW)
        self.assertIn('class="premium"', html)

    def test_illiquid_size_is_marked_rejected(self):
        sales = [sale(1, 100, "men:9"), sale(200, 160, "men:13")]
        html = render([view(sales)], asof=NOW)
        self.assertIn('class="ko"', html)

    def test_rejection_reason_is_exposed_as_a_tooltip(self):
        sales = [sale(1, 100, "men:9")]
        html = render([view(sales)], asof=NOW)
        self.assertIn("title=", html)
        self.assertIn("vente(s) sur 90j", html)

    def test_truncation_is_flagged(self):
        html = render([view(central_and_tail(), truncated=True)], asof=NOW)
        self.assertIn("Historique tronque", html)

    def test_no_truncation_notice_when_complete(self):
        html = render([view(central_and_tail())], asof=NOW)
        self.assertNotIn("Historique tronque", html)

    def test_quotes_and_spread_are_rendered(self):
        html = render([view(central_and_tail(), {"men:9": (95.0, 105.0, 4)})], asof=NOW)
        self.assertIn("95.00", html)
        self.assertIn("105.00", html)

    def test_note_is_escaped(self):
        html = render([view(central_and_tail())], asof=NOW, note="<script>alert(1)</script>")
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("&lt;script&gt;", html)

    def test_label_is_escaped(self):
        hostile = SkuView("X", "<img onerror=x>", SalesHistory("X", [sale(1, 10, "men:9")]))
        self.assertNotIn("<img onerror=x>", render([hostile], asof=NOW))

    def test_policy_thresholds_are_shown(self):
        html = render([view(central_and_tail())], asof=NOW, policy=LiquidityPolicy(min_sales_90d=7))
        self.assertIn("7+ ventes", html)

    def test_empty_history(self):
        html = render([view([])], asof=NOW)
        self.assertIn("adidas Samba OG", html)

    def test_multiple_skus(self):
        views = [view(central_and_tail()), SkuView("GY7386", "Gazelle", SalesHistory("GY7386", [sale(1, 80, "men:9")]))]
        html = render(views, asof=NOW)
        self.assertIn("adidas Samba OG", html)
        self.assertIn("Gazelle", html)

    def test_sizes_are_sorted_numerically(self):
        sales = [sale(1, 100, "men:9"), sale(1, 100, "men:10"), sale(1, 100, "men:8.5")]
        html = render([view(sales)], asof=NOW)
        order = [
            html.index('<td class="size">men:8.5</td>'),
            html.index('<td class="size">men:9</td>'),
            html.index('<td class="size">men:10</td>'),
        ]
        self.assertEqual(order, sorted(order))


if __name__ == "__main__":
    unittest.main()
