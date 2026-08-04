import unittest

from sneakerarb.pricing import landed_cost, stockx, vinted
from sneakerarb.scoring import (
    Basis,
    Decision,
    EconomicPolicy,
    LiquidityPolicy,
    VariantMarket,
    assess_liquidity,
    reference_price,
    score_candidate,
    sell_probability,
)


def liquid_market(**kwargs):
    base = dict(
        sales_90d=18,
        last_sale_days=4,
        highest_bid=180.0,
        lowest_ask=205.0,
        recent_sales=[196.0, 200.0, 204.0, 199.0, 201.0],
    )
    base.update(kwargs)
    return VariantMarket(**base)


class TestLiquidity(unittest.TestCase):
    def test_liquid_variant_passes(self):
        self.assertTrue(assess_liquidity(liquid_market(), LiquidityPolicy()).passed)

    def test_too_few_sales(self):
        verdict = assess_liquidity(liquid_market(sales_90d=1), LiquidityPolicy())
        self.assertFalse(verdict.passed)
        self.assertIn("90j", verdict.reasons[0])

    def test_stale_variant(self):
        verdict = assess_liquidity(liquid_market(last_sale_days=120), LiquidityPolicy())
        self.assertFalse(verdict.passed)

    def test_no_dated_sale(self):
        verdict = assess_liquidity(liquid_market(last_sale_days=None), LiquidityPolicy())
        self.assertFalse(verdict.passed)

    def test_wide_spread_means_dead_book(self):
        verdict = assess_liquidity(
            liquid_market(highest_bid=100.0, lowest_ask=200.0), LiquidityPolicy()
        )
        self.assertFalse(verdict.passed)
        self.assertTrue(any("spread" in r for r in verdict.reasons))

    def test_liquidity_is_per_variant(self):
        # Meme SKU: la taille centrale tourne, la 47 est morte depuis six mois.
        policy = LiquidityPolicy()
        self.assertTrue(assess_liquidity(liquid_market(), policy).passed)
        dead_tail = liquid_market(sales_90d=1, last_sale_days=150)
        self.assertFalse(assess_liquidity(dead_tail, policy).passed)


class TestReferencePrice(unittest.TestCase):
    def test_volume_allows_the_sales_median(self):
        price, basis = reference_price(liquid_market(), LiquidityPolicy())
        self.assertEqual(basis, Basis.RECENT_SALES_MEDIAN)
        self.assertEqual(price, 200.0)

    def test_thin_book_falls_back_to_the_bid(self):
        # Sans volume, seul le bid est reellement executable.
        market = liquid_market(sales_90d=4)
        price, basis = reference_price(market, LiquidityPolicy())
        self.assertEqual(basis, Basis.HIGHEST_BID)
        self.assertEqual(price, 180.0)

    def test_no_price_at_all(self):
        market = VariantMarket(sales_90d=0, highest_bid=None, recent_sales=[])
        price, basis = reference_price(market, LiquidityPolicy())
        self.assertIsNone(price)
        self.assertIsNone(basis)


class TestSellProbability(unittest.TestCase):
    def test_longer_return_window_raises_it(self):
        market = liquid_market()
        policy = EconomicPolicy()
        short = sell_probability(market, 14, policy)
        long = sell_probability(market, 60, policy)
        self.assertGreater(long, short)

    def test_a_dead_variant_never_sells(self):
        self.assertEqual(sell_probability(liquid_market(sales_90d=0), 60, EconomicPolicy()), 0.0)

    def test_window_shorter_than_the_shipping_buffer(self):
        self.assertEqual(sell_probability(liquid_market(), 2, EconomicPolicy()), 0.0)

    def test_a_crowded_book_lowers_capture(self):
        alone = sell_probability(liquid_market(asks_at_or_below=0), 30, EconomicPolicy())
        crowded = sell_probability(liquid_market(asks_at_or_below=20), 30, EconomicPolicy())
        self.assertLess(crowded, alone)


class TestScoreCandidate(unittest.TestCase):
    schedules = {"stockx_l1": stockx(level=1), "vinted": vinted()}

    def score(self, *, cost, window=30, market=None, **kwargs):
        return score_candidate(
            market=market or liquid_market(),
            cost=landed_cost(cost),
            schedules=self.schedules,
            return_window_days=window,
            **kwargs,
        )

    def test_a_real_trade_is_a_buy(self):
        score = self.score(cost=120.0)
        self.assertIs(score.decision, Decision.BUY)
        self.assertGreater(score.edge, 15.0)
        self.assertGreater(score.expected_value, 0)

    def test_thin_margin_is_rejected(self):
        score = self.score(cost=170.0)
        self.assertIsNot(score.decision, Decision.BUY)

    def test_negative_edge_is_rejected(self):
        score = self.score(cost=250.0)
        self.assertIs(score.decision, Decision.REJECT)
        self.assertLess(score.edge, 0)

    def test_illiquid_variant_is_rejected_even_with_a_fat_margin(self):
        score = self.score(cost=50.0, market=liquid_market(sales_90d=0, last_sale_days=None))
        self.assertIs(score.decision, Decision.REJECT)

    def test_return_window_changes_the_decision(self):
        # Meme paire, meme prix: seule la fenetre de retour du marchand change.
        # Un marchand a 60 jours vend une option plus longue, donc plus de valeur.
        short = self.score(cost=145.0, window=14)
        long = self.score(cost=145.0, window=60)
        self.assertEqual(short.edge, long.edge)
        self.assertGreater(long.expected_value, short.expected_value)
        self.assertGreater(long.sell_probability, short.sell_probability)

    def test_breakeven_hit_rate_is_forgiving(self):
        # C'est tout l'interet de l'option de retour: le downside est plafonne au
        # port retour, donc il suffit d'une paire sur cinq pour etre a l'equilibre.
        score = self.score(cost=145.0)
        self.assertLess(score.breakeven_hit_rate, 0.25)

    def test_exit_is_chosen_on_net_not_headline(self):
        score = self.score(cost=120.0, quotes={"stockx_l1": 200.0, "vinted": 190.0})
        self.assertEqual(score.exit.platform, "vinted")

    def test_no_executable_price(self):
        market = VariantMarket(sales_90d=0, highest_bid=None, recent_sales=[])
        score = self.score(cost=100.0, market=market)
        self.assertIs(score.decision, Decision.REJECT)
        self.assertIsNone(score.exit)

    def test_msrp_is_never_a_filter(self):
        # Une paire qui trade sous son prix public reste un bon trade si le marchand
        # la solde plus bas encore: c'est exactement le gisement vise.
        market = liquid_market(recent_sales=[95.0] * 5, highest_bid=88.0, lowest_ask=99.0)
        score = self.score(cost=45.0, market=market)  # MSRP 150, trade a 95
        self.assertIs(score.decision, Decision.BUY)


if __name__ == "__main__":
    unittest.main()
