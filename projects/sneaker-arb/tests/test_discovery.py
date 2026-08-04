import json
import tempfile
import unittest
from pathlib import Path

from sneakerarb.connectors import registry
from sneakerarb.connectors.discovery import (
    EU_MINIMUM_RETURN_DAYS,
    dump_registry,
    infer_size_system,
    probe,
    to_config,
    to_registry_entry,
)
from sneakerarb.connectors.http import FixtureFetcher
from sneakerarb.sizes import SizeSystem

SHOPIFY_PRODUCTS = {
    "products": [
        {
            "id": 1,
            "title": "adidas Samba OG",
            "vendor": "adidas",
            "options": [{"name": "Taille", "position": 1}],
            "variants": [
                {"id": 11, "option1": "42", "price": "100.00", "available": True},
                {"id": 12, "option1": "43 1/3", "price": "100.00", "available": True},
                {"id": 13, "option1": "44", "price": "100.00", "available": True},
            ],
        }
    ]
}


def fetcher(products=None, html=None):
    payloads = {}
    pages = {}
    if products is not None:
        payloads["https://shop.example/products.json?limit=25"] = products
    if html is not None:
        pages["https://shop.example"] = html
    return FixtureFetcher(payloads=payloads, pages=pages)


class TestInferSizeSystem(unittest.TestCase):
    def test_european_sizes(self):
        system, confident = infer_size_system(["41", "42", "43", "44"])
        self.assertEqual(system, SizeSystem.EU)
        self.assertTrue(confident)

    def test_explicit_token_wins(self):
        system, confident = infer_size_system(["UK 7", "UK 8", "UK 9"])
        self.assertEqual(system, SizeSystem.UK)
        self.assertTrue(confident)

    def test_small_numbers_are_not_decidable(self):
        # 7/8/9 vaut UK ou US: se tromper decale toutes les pointures.
        system, confident = infer_size_system(["7", "8", "9"])
        self.assertEqual(system, SizeSystem.UNKNOWN)
        self.assertFalse(confident)

    def test_adidas_thirds(self):
        system, confident = infer_size_system(["42 2/3", "43 1/3"])
        self.assertEqual(system, SizeSystem.EU)
        self.assertTrue(confident)

    def test_no_numbers(self):
        system, confident = infer_size_system(["Taille unique", "S", "M"])
        self.assertEqual(system, SizeSystem.UNKNOWN)
        self.assertFalse(confident)

    def test_empty(self):
        self.assertEqual(infer_size_system([]), (SizeSystem.UNKNOWN, False))


class TestProbe(unittest.TestCase):
    def test_detects_shopify_from_the_json_endpoint(self):
        result = probe("shop.example", fetcher(products=SHOPIFY_PRODUCTS))
        self.assertTrue(result.usable)
        self.assertEqual(result.platform, "shopify")
        self.assertEqual(result.products_seen, 1)
        self.assertIn("/products.json", result.evidence)

    def test_samples_real_size_values(self):
        result = probe("shop.example", fetcher(products=SHOPIFY_PRODUCTS))
        self.assertEqual(result.size_system, SizeSystem.EU)
        self.assertTrue(result.size_system_confident)
        self.assertIn("43 1/3", result.size_values)

    def test_detects_sfcc_and_extracts_the_site_id(self):
        html = (
            '<html><link href="/on/demandware.static/x.css">'
            '<form action="/on/demandware.store/Sites-MyShop-Site/fr_FR/Cart"></form></html>'
        )
        result = probe("shop.example", fetcher(html=html))
        self.assertEqual(result.platform, "sfcc")
        self.assertEqual(result.site_id, "MyShop")

    def test_sfcc_without_a_site_id_says_so(self):
        result = probe("shop.example", fetcher(html="<html>demandware</html>"))
        self.assertEqual(result.platform, "sfcc")
        self.assertEqual(result.site_id, "")
        self.assertIn("site_id introuvable", result.evidence)

    def test_shopify_with_the_endpoint_disabled(self):
        html = '<html><script src="https://cdn.shopify.com/s/x.js"></script></html>'
        result = probe("shop.example", fetcher(html=html))
        self.assertEqual(result.platform, "shopify")
        self.assertFalse(result.usable)

    def test_unreachable_domain(self):
        result = probe("shop.example", FixtureFetcher())
        self.assertFalse(result.reachable)
        self.assertIn("injoignable", result.render())

    def test_unrecognized_platform(self):
        result = probe("shop.example", fetcher(html="<html>boutique maison</html>"))
        self.assertTrue(result.reachable)
        self.assertIsNone(result.platform)
        self.assertIn("non reconnue", result.render())

    def test_currency_detection(self):
        result = probe("shop.example", fetcher(html='<html>demandware "currency":"GBP"</html>'))
        self.assertEqual(result.currency, "GBP")

    def test_scheme_is_stripped_from_the_name(self):
        result = probe("https://shop.example/", fetcher(products=SHOPIFY_PRODUCTS))
        self.assertEqual(result.domain, "shop.example")


class TestToConfig(unittest.TestCase):
    def test_config_from_a_probe(self):
        result = probe("shop.example", fetcher(products=SHOPIFY_PRODUCTS))
        config = to_config(result, country="FR", name="boutique")
        self.assertEqual(config.platform_type, "shopify")
        self.assertEqual(config.size_system, SizeSystem.EU)
        self.assertEqual(config.country, "FR")

    def test_return_window_defaults_to_the_legal_minimum(self):
        # Non detectable: il vit dans les CGV. Sous-estimer est le sens sur.
        result = probe("shop.example", fetcher(products=SHOPIFY_PRODUCTS))
        self.assertEqual(to_config(result).return_window_days, EU_MINIMUM_RETURN_DAYS)

    def test_uncertain_size_system_is_not_guessed(self):
        products = {
            "products": [
                {
                    "options": [{"name": "Size", "position": 1}],
                    "variants": [{"option1": "8"}, {"option1": "9"}, {"option1": "10"}],
                }
            ]
        }
        result = probe("shop.example", fetcher(products=products))
        self.assertEqual(to_config(result).size_system, SizeSystem.UNKNOWN)

    def test_unidentified_platform_cannot_become_a_config(self):
        result = probe("shop.example", fetcher(html="<html>rien</html>"))
        with self.assertRaises(ValueError):
            to_config(result)

    def test_registry_entry_carries_the_verification_flags(self):
        result = probe("shop.example", fetcher(products=SHOPIFY_PRODUCTS))
        entry = to_registry_entry(result, country="FR", name="boutique")
        self.assertTrue(entry["size_system_verified"])
        self.assertFalse(entry["return_window_verified"])
        self.assertIn("43 1/3", entry["sample_sizes"])


class TestRegistry(unittest.TestCase):
    def _write(self, entries):
        path = Path(tempfile.mkdtemp()) / "merchants.json"
        path.write_text(dump_registry(entries), encoding="utf-8")
        return path

    def test_round_trip(self):
        result = probe("shop.example", fetcher(products=SHOPIFY_PRODUCTS))
        path = self._write([to_registry_entry(result, country="FR", name="boutique")])
        entries = registry.load(path)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].config.name, "boutique")
        self.assertEqual(entries[0].config.size_system, SizeSystem.EU)

    def test_verified_size_system_makes_it_crawlable(self):
        result = probe("shop.example", fetcher(products=SHOPIFY_PRODUCTS))
        entries = registry.load(self._write([to_registry_entry(result)]))
        self.assertTrue(entries[0].crawlable)
        self.assertEqual(len(registry.crawlable(entries)), 1)

    def test_unverified_size_system_blocks_the_crawl(self):
        products = {
            "products": [
                {"options": [{"name": "Size", "position": 1}],
                 "variants": [{"option1": "8"}, {"option1": "9"}, {"option1": "10"}]}
            ]
        }
        result = probe("shop.example", fetcher(products=products))
        entries = registry.load(self._write([to_registry_entry(result)]))
        self.assertFalse(entries[0].crawlable)
        self.assertIn("systeme de taille a verifier", entries[0].todo)

    def test_sfcc_without_site_id_is_not_crawlable(self):
        result = probe("shop.example", fetcher(html="<html>demandware</html>"))
        entries = registry.load(self._write([to_registry_entry(result)]))
        self.assertFalse(entries[0].crawlable)

    def test_return_window_is_always_listed_as_todo_until_verified(self):
        result = probe("shop.example", fetcher(products=SHOPIFY_PRODUCTS))
        entries = registry.load(self._write([to_registry_entry(result)]))
        self.assertTrue(any("retractation" in t for t in entries[0].todo))

    def test_report_counts_and_flags(self):
        result = probe("shop.example", fetcher(products=SHOPIFY_PRODUCTS))
        entries = registry.load(self._write([to_registry_entry(result, country="FR")]))
        text = registry.report(entries)
        self.assertIn("1 marchands enregistres, 1 exploitables", text)
        self.assertIn("FR 1", text)

    def test_candidates_list_is_well_formed(self):
        candidates = list(registry.load_candidates())
        self.assertGreater(len(candidates), 30)
        for candidate in candidates:
            self.assertIn("domain", candidate)
            self.assertIn("country", candidate)
            self.assertNotIn("://", candidate["domain"])

    def test_candidates_cover_several_countries(self):
        countries = {c["country"] for c in registry.load_candidates()}
        self.assertGreaterEqual(len(countries), 8)

    def test_candidates_are_not_a_registry(self):
        # Un candidat n'a ni plateforme ni systeme de taille: il doit etre sonde.
        for candidate in registry.load_candidates():
            self.assertNotIn("platform_type", candidate)

    def test_dump_is_valid_json_with_guidance(self):
        result = probe("shop.example", fetcher(products=SHOPIFY_PRODUCTS))
        payload = json.loads(dump_registry([to_registry_entry(result)]))
        self.assertIn("_comment", payload)
        self.assertEqual(len(payload["merchants"]), 1)




class TestHeaderDetection(unittest.TestCase):
    def test_shopify_detected_from_headers_when_html_is_silent(self):
        # Cas reel: des boutiques Shopify a theme personnalise etaient classees
        # "plateforme non reconnue" parce qu'aucun marqueur HTML ne sortait.
        f = FixtureFetcher(
            pages={"https://shop.example": "<html>boutique</html>"},
            headers={"https://shop.example": {"x-shopid": "12345"}},
        )
        result = probe("shop.example", f)
        self.assertEqual(result.platform, "shopify")
        self.assertIn("en-tetes shopify", result.evidence)

    def test_powered_by_header(self):
        f = FixtureFetcher(
            pages={"https://shop.example": "<html></html>"},
            headers={"https://shop.example": {"powered-by": "Shopify"}},
        )
        self.assertEqual(probe("shop.example", f).platform, "shopify")

    def test_broadened_html_markers(self):
        for marker in ("shopify-digital-wallet", "/cdn/shop/", "window.Shopify"):
            with self.subTest(marker=marker):
                f = FixtureFetcher(pages={"https://shop.example": f"<html>{marker}</html>"})
                self.assertEqual(probe("shop.example", f).platform, "shopify")


class TestWwwFallback(unittest.TestCase):
    def test_falls_back_to_www_when_the_bare_domain_fails(self):
        # Cas reel: hanon-shop.com a un certificat valide seulement pour www.
        f = FixtureFetcher(
            payloads={"https://www.shop.example/products.json?limit=25": SHOPIFY_PRODUCTS}
        )
        result = probe("shop.example", f)
        self.assertEqual(result.platform, "shopify")
        self.assertEqual(result.domain, "www.shop.example")
        self.assertIn("via www.", result.evidence)

    def test_bare_domain_wins_when_it_works(self):
        result = probe("shop.example", fetcher(products=SHOPIFY_PRODUCTS))
        self.assertEqual(result.domain, "shop.example")
        self.assertNotIn("via www.", result.evidence)

    def test_a_www_candidate_also_tries_the_bare_domain(self):
        f = FixtureFetcher(
            payloads={"https://shop.example/products.json?limit=25": SHOPIFY_PRODUCTS}
        )
        self.assertEqual(probe("www.shop.example", f).platform, "shopify")

    def test_both_failing_keeps_the_original_domain(self):
        result = probe("shop.example", FixtureFetcher())
        self.assertEqual(result.domain, "shop.example")
        self.assertFalse(result.reachable)


class TestClothingSizesAreIgnored(unittest.TestCase):
    def test_apparel_letters_do_not_pollute_the_sample(self):
        products = {
            "products": [
                {
                    "options": [{"name": "Taille", "position": 1}],
                    "variants": [{"option1": "S"}, {"option1": "M"}, {"option1": "L"}],
                },
                {
                    "options": [{"name": "Taille", "position": 1}],
                    "variants": [{"option1": "42"}, {"option1": "43"}],
                },
            ]
        }
        result = probe("shop.example", fetcher(products=products))
        self.assertNotIn("S", result.size_values)
        self.assertEqual(result.size_system, SizeSystem.EU)


if __name__ == "__main__":
    unittest.main()
