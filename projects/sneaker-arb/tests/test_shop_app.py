import unittest

from sneakerarb.sizes import Category
from sneakerarb.sources.shop_app import (
    ShopDiscovery,
    ShopHit,
    analyze,
    find_hits,
    looks_like_the_right_product,
)

RESULTS = {
    "data": {
        "search": {
            "results": [
                {
                    "title": "adidas Samba OG B75806",
                    "price": {"amount": "104.00", "currencyCode": "EUR"},
                    "shop": {"domain": "boutique-fr.example"},
                    "url": "https://boutique-fr.example/products/samba-og-b75806",
                    "size": "42",
                    "availableForSale": True,
                },
                {
                    "title": "adidas Samba OG B75806",
                    "price": {"amount": "99.00", "currencyCode": "EUR"},
                    "shop": {"domain": "www.boutique-de.example"},
                    "url": "https://boutique-de.example/products/samba",
                    "size": "43 1/3",
                    "availableForSale": False,
                },
                {
                    "title": "adidas Gazelle",
                    "price": {"amount": "89.00"},
                    "shop": {"domain": "boutique-fr.example"},
                    "url": "https://boutique-fr.example/products/gazelle",
                },
            ]
        }
    }
}


class TestFindHits(unittest.TestCase):
    def test_finds_offers_by_shape(self):
        self.assertEqual(len(find_hits(RESULTS)), 3)

    def test_extracts_domain_price_and_size(self):
        hit = find_hits(RESULTS)[0]
        self.assertEqual(hit.domain, "boutique-fr.example")
        self.assertEqual(hit.price, 104.0)
        self.assertEqual(hit.size, "42")
        self.assertTrue(hit.available)

    def test_strips_www(self):
        self.assertEqual(find_hits(RESULTS)[1].domain, "boutique-de.example")

    def test_shopify_infrastructure_is_not_a_merchant(self):
        blob = {"r": [{"price": 10, "shop": {"domain": "cdn.shopify.com"}}]}
        self.assertIsNone(find_hits(blob)[0].domain)

    def test_requires_both_a_price_and_a_shop(self):
        self.assertEqual(find_hits({"r": [{"price": 10}]}), [])
        self.assertEqual(find_hits({"r": [{"shop": {"domain": "a.example"}}]}), [])

    def test_nested_price_objects(self):
        blob = {"r": [{"price": {"amount": {"value": "55.50"}}, "shop": "a.example"}]}
        self.assertEqual(find_hits(blob)[0].price, 55.50)

    def test_formatted_price_strings(self):
        blob = {"r": [{"price": "€ 1 234,50", "shop": "a.example"}]}
        self.assertAlmostEqual(find_hits(blob)[0].price, 1234.50)

    def test_booleans_are_not_prices(self):
        blob = {"r": [{"price": True, "shop": "a.example"}]}
        self.assertIsNone(find_hits(blob)[0].price)

    def test_domain_from_a_bare_string(self):
        blob = {"r": [{"price": 10, "merchant": "https://shop.example/products/x"}]}
        self.assertEqual(find_hits(blob)[0].domain, "shop.example")

    def test_garbage_domain_is_rejected(self):
        blob = {"r": [{"price": 10, "shop": "Boutique du Coin"}]}
        self.assertIsNone(find_hits(blob)[0].domain)


class TestShopDiscovery(unittest.TestCase):
    def setUp(self):
        self.hits = find_hits(RESULTS)
        self.discovery = ShopDiscovery(brand="adidas", category=Category.MEN)

    def test_domains_ranked_by_frequency(self):
        domains = self.discovery.domains(self.hits)
        self.assertEqual(list(domains)[0], "boutique-fr.example")
        self.assertEqual(domains["boutique-fr.example"], 2)

    def test_candidates_exclude_known_domains(self):
        candidates = self.discovery.candidates(
            self.hits, known={"boutique-fr.example"}
        )
        self.assertEqual([c["domain"] for c in candidates], ["boutique-de.example"])

    def test_candidates_are_not_a_registry(self):
        # Ils doivent repasser par le sondage comme n'importe quel autre domaine.
        for candidate in self.discovery.candidates(self.hits):
            self.assertNotIn("platform_type", candidate)
            self.assertNotIn("size_system", candidate)

    def test_offers_require_a_size(self):
        # La ligne Gazelle n'a pas de taille: decouverte oui, achat non.
        offers = self.discovery.offers(self.hits)
        self.assertEqual(len(offers), 2)
        self.assertTrue(all(o.raw_size for o in offers))

    def test_offers_carry_availability(self):
        offers = self.discovery.offers(self.hits)
        self.assertEqual([o.in_stock for o in offers], [True, False])

    def test_offers_feed_the_resolver(self):
        from sneakerarb.resolver import ResolvedOffer, resolve_offer
        from sneakerarb.sizes import SizeSystem

        offer = self.discovery.offers(self.hits)[0]
        resolved = resolve_offer(offer, merchant_size_system=SizeSystem.EU)
        self.assertIsInstance(resolved, ResolvedOffer)
        self.assertEqual(resolved.style_code, "B75806")
        self.assertEqual(resolved.size.key, "men:8.5")


class TestCoverageReport(unittest.TestCase):
    def test_measures_what_is_actually_returned(self):
        _, report = analyze(RESULTS, "B75806")
        self.assertEqual(report.hits, 3)
        self.assertEqual(report.domains, 2)
        self.assertEqual(report.with_size, 2)
        self.assertEqual(report.with_availability, 2)
        self.assertTrue(report.usable_for_buying)

    def test_discovery_only_when_no_size_grid(self):
        blob = {"r": [{"price": 100, "shop": {"domain": "a.example"}, "title": "Samba"}]}
        _, report = analyze(blob, "B75806")
        self.assertFalse(report.usable_for_buying)
        self.assertIn("pas pour decider d'un achat", report.render())

    def test_empty_result_is_reported_as_such(self):
        _, report = analyze({"data": {}}, "B75806")
        self.assertEqual(report.domains, 0)
        self.assertIn("aucun marchand", report.render())

    def test_parses_embedded_json_from_html(self):
        import json

        html = (
            '<script id="__NEXT_DATA__" type="application/json">'
            f"{json.dumps(RESULTS)}</script>"
        )
        _, report = analyze(html, "B75806")
        self.assertEqual(report.domains, 2)


class TestProductMatching(unittest.TestCase):
    def test_accepts_the_right_reference(self):
        hit = ShopHit(path="$", domain="a.example", title="adidas Samba OG B75806",
                      price=104.0, url=None)
        self.assertTrue(looks_like_the_right_product(hit, "B75806", "adidas"))

    def test_rejects_a_neighbouring_colorway(self):
        # Un moteur de recherche rend des approchants: sans ce filtre on
        # rattacherait le prix d'un coloris a la cotation d'un autre.
        hit = ShopHit(path="$", domain="a.example", title="adidas Samba OG GY7386",
                      price=104.0, url=None)
        self.assertFalse(looks_like_the_right_product(hit, "B75806", "adidas"))

    def test_matches_on_the_url_too(self):
        hit = ShopHit(path="$", domain="a.example", title="adidas Samba OG",
                      price=104.0, url="https://a.example/p/samba-b75806")
        self.assertTrue(looks_like_the_right_product(hit, "B75806", "adidas"))

    def test_no_code_anywhere(self):
        hit = ShopHit(path="$", domain="a.example", title="adidas Samba OG",
                      price=104.0, url=None)
        self.assertFalse(looks_like_the_right_product(hit, "B75806", "adidas"))




class TestDomainNormalization(unittest.TestCase):
    def test_www_prefix_is_removed(self):
        blob = {"r": [{"price": 10, "shop": "www.boutique.example"}]}
        self.assertEqual(find_hits(blob)[0].domain, "boutique.example")

    def test_a_domain_starting_with_w_is_not_mangled(self):
        # lstrip("www.") aurait transforme wwf.example en f.example.
        blob = {"r": [{"price": 10, "shop": "wwf.example"}]}
        self.assertEqual(find_hits(blob)[0].domain, "wwf.example")

    def test_port_and_credentials_are_stripped(self):
        blob = {"r": [{"price": 10, "shop": "https://user@boutique.example:8443/p"}]}
        self.assertEqual(find_hits(blob)[0].domain, "boutique.example")


class TestAnalyzeInputForms(unittest.TestCase):
    def test_accepts_a_raw_json_string(self):
        import json as _json

        _, report = analyze(_json.dumps(RESULTS), "B75806")
        self.assertEqual(report.domains, 2)

    def test_accepts_a_decoded_object(self):
        _, report = analyze(RESULTS, "B75806")
        self.assertEqual(report.domains, 2)


if __name__ == "__main__":
    unittest.main()
