import unittest

from sneakerarb.pricing import (
    best_exit,
    goat,
    landed_cost,
    net_payout,
    stockx,
    vinted,
)


class TestStockX(unittest.TestCase):
    def test_level_1_payout(self):
        # 200 EUR, palier 1: 9 % transaction + 3 % paiement + 5 EUR de port vendeur.
        payout = net_payout(200.0, stockx(level=1, shipping_fee=5.0))
        self.assertEqual(payout.fees["transaction"], 18.0)
        self.assertEqual(payout.fees["payment"], 6.0)
        self.assertEqual(payout.fees["shipping"], 5.0)
        self.assertEqual(payout.net, 171.0)

    def test_level_5_is_worth_real_money(self):
        low = net_payout(200.0, stockx(level=1))
        high = net_payout(200.0, stockx(level=5))
        self.assertEqual(round(high.net - low.net, 2), 4.0)

    def test_fees_are_12_to_15_percent(self):
        payout = net_payout(200.0, stockx(level=1))
        ratio = payout.total_fees / payout.price
        self.assertGreater(ratio, 0.12)
        self.assertLess(ratio, 0.16)

    def test_unknown_level(self):
        with self.assertRaises(ValueError):
            stockx(level=9)


class TestOtherPlatforms(unittest.TestCase):
    def test_goat_has_a_flat_seller_fee(self):
        payout = net_payout(200.0, goat())
        self.assertEqual(payout.fees["flat"], 5.0)
        self.assertLess(payout.net, 200.0)

    def test_vinted_seller_pays_nothing(self):
        # La protection acheteur est payee par l'acheteur: le prix affiche est encaisse.
        payout = net_payout(120.0, vinted())
        self.assertEqual(payout.net, 120.0)
        self.assertEqual(payout.total_fees, 0.0)


class TestLandedCost(unittest.TestCase):
    def test_simple(self):
        cost = landed_cost(130.0, shipping=4.9)
        self.assertEqual(cost.total, 134.9)

    def test_percentage_discount(self):
        cost = landed_cost(200.0, discount_pct=0.40)
        self.assertEqual(cost.discount, 80.0)
        self.assertEqual(cost.total, 120.0)

    def test_discount_then_cashback(self):
        # Le cashback porte sur le montant reellement paye, pas sur le prix affiche.
        cost = landed_cost(200.0, shipping=5.0, discount_pct=0.50, cashback_pct=0.10)
        self.assertEqual(cost.discount, 100.0)
        self.assertEqual(cost.cashback, 10.5)
        self.assertEqual(cost.total, 94.5)

    def test_vat_not_reclaimable_for_a_private_buyer(self):
        cost = landed_cost(120.0, vat_rate=0.20, vat_reclaimable=False)
        self.assertEqual(cost.vat_reclaimed, 0.0)
        self.assertEqual(cost.total, 120.0)

    def test_vat_reclaimable_for_a_business(self):
        cost = landed_cost(120.0, vat_rate=0.20, vat_reclaimable=True)
        self.assertEqual(cost.vat_reclaimed, 20.0)
        self.assertEqual(cost.total, 100.0)

    def test_negative_price(self):
        with self.assertRaises(ValueError):
            landed_cost(-1.0)


class TestBestExit(unittest.TestCase):
    def test_compares_nets_not_headline_prices(self):
        # Vinted affiche moins cher mais ne prend rien: c'est la meilleure sortie.
        schedules = {"stockx_l1": stockx(level=1), "vinted": vinted()}
        quotes = {"stockx_l1": 200.0, "vinted": 180.0}
        exit_ = best_exit(quotes, schedules, "highest_bid")
        self.assertEqual(exit_.platform, "vinted")
        self.assertEqual(exit_.net, 180.0)

    def test_ignores_platforms_without_a_schedule(self):
        exit_ = best_exit({"laced": 300.0}, {"vinted": vinted()}, "highest_bid")
        self.assertIsNone(exit_)

    def test_no_quotes(self):
        self.assertIsNone(best_exit({}, {"vinted": vinted()}, "highest_bid"))


if __name__ == "__main__":
    unittest.main()
