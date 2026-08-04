import unittest

from sneakerarb.connectors import build, shopify
from sneakerarb.connectors.base import FetchError, MerchantConfig
from sneakerarb.connectors.categories import detect_category
from sneakerarb.connectors.http import BudgetExhausted, CrawlBudget, FixtureFetcher
from sneakerarb.connectors.sfcc import SFCCConnector, sfcc
from sneakerarb.connectors.shopify import ShopifyConnector
from sneakerarb.sizes import Category, SizeSystem

BASE = "https://boutique.example"


def shopify_product(**kwargs):
    product = {
        "id": 1,
        "title": "Nike Air Max 1 '86 OG Big Bubble Homme",
        "handle": "air-max-1-86-og",
        "vendor": "Nike",
        "product_type": "Chaussures",
        "tags": ["Nike", "FD1437-100"],
        "body_html": "<p>Air Max 1 OG</p>",
        "options": [{"name": "Taille", "position": 1}],
        "variants": [
            {"id": 11, "option1": "42.5", "sku": "FD1437-100", "price": "132.00", "available": True},
            {"id": 12, "option1": "44", "sku": "FD1437-100", "price": "132.00", "available": False},
        ],
    }
    product.update(kwargs)
    return product


def shopify_connector(pages, **config_kwargs):
    payloads = {}
    for index, products in enumerate(pages, start=1):
        payloads[f"{BASE}/products.json?limit=250&page={index}"] = {"products": products}
    fetcher = FixtureFetcher(payloads)
    config = shopify("boutique", BASE, **config_kwargs)
    return ShopifyConnector(config, fetcher), fetcher


class TestShopify(unittest.TestCase):
    def test_extracts_one_offer_per_variant(self):
        connector, _ = shopify_connector([[shopify_product()], []])
        offers = connector.crawl()
        self.assertEqual(len(offers), 2)
        self.assertEqual(offers[0].raw_size, "42.5")
        self.assertEqual(offers[0].price, 132.0)
        self.assertEqual(offers[0].sku, "FD1437-100")

    def test_out_of_stock_is_kept_not_dropped(self):
        # Les ruptures alimentent la courbe de rarefaction: les jeter, c'est perdre
        # le seul signal qui ne s'achete pas.
        connector, _ = shopify_connector([[shopify_product()], []])
        offers = connector.crawl()
        self.assertEqual([o.in_stock for o in offers], [True, False])

    def test_size_option_is_located_not_assumed(self):
        # Boutique qui met la couleur en option 1: se fier a option1 produirait
        # des "tailles" du genre "Noir".
        product = shopify_product(
            options=[{"name": "Couleur", "position": 1}, {"name": "Taille", "position": 2}],
            variants=[
                {
                    "id": 21,
                    "option1": "Noir",
                    "option2": "43",
                    "sku": "FD1437-100",
                    "price": "129.00",
                    "available": True,
                }
            ],
        )
        connector, _ = shopify_connector([[product], []])
        offers = connector.crawl()
        self.assertEqual(offers[0].raw_size, "43")

    def test_product_without_size_option_is_skipped(self):
        product = shopify_product(options=[{"name": "Couleur", "position": 1}, {"name": "Style", "position": 2}])
        connector, _ = shopify_connector([[product], []])
        self.assertEqual(connector.crawl(), [])
        self.assertEqual(connector.stats.skipped["no_size_option"], 1)

    def test_unknown_stock_defaults_to_unavailable(self):
        # Supposer du stock produit des candidats qu'on ne pourra pas acheter.
        product = shopify_product(
            variants=[{"id": 31, "option1": "42", "sku": "FD1437-100", "price": "99.00"}]
        )
        connector, _ = shopify_connector([[product], []])
        offers = connector.crawl()
        self.assertFalse(offers[0].in_stock)
        self.assertEqual(connector.stats.skipped["stock_unknown"], 1)

    def test_inventory_quantity_fallback(self):
        product = shopify_product(
            variants=[
                {"id": 32, "option1": "42", "sku": "FD1437-100", "price": "99.00", "inventory_quantity": 3}
            ]
        )
        connector, _ = shopify_connector([[product], []])
        self.assertTrue(connector.crawl()[0].in_stock)

    def test_category_detected_from_title(self):
        connector, _ = shopify_connector([[shopify_product()], []])
        self.assertEqual(connector.crawl()[0].category, Category.MEN)

    def test_kids_product_is_not_labelled_men(self):
        product = shopify_product(title="Nike Air Max 1 Junior GS")
        connector, _ = shopify_connector([[product], []])
        self.assertEqual(connector.crawl()[0].category, Category.GS)

    def test_tags_as_a_comma_string(self):
        product = shopify_product(tags="Nike, FD1437-100, Promo")
        connector, _ = shopify_connector([[product], []])
        self.assertIn("FD1437-100", connector.crawl()[0].description)

    def test_pagination_stops_on_short_page(self):
        connector, fetcher = shopify_connector([[shopify_product()]])
        connector.crawl()
        self.assertEqual(len(fetcher.requested), 1)

    def test_pagination_follows_full_pages(self):
        full_page = [shopify_product(id=i, handle=f"p{i}") for i in range(250)]
        connector, fetcher = shopify_connector([full_page, [shopify_product(id=999)], []])
        connector.crawl()
        self.assertEqual(len(fetcher.requested), 2)

    def test_disabled_endpoint_does_not_break_the_run(self):
        connector = ShopifyConnector(shopify("boutique", BASE), FixtureFetcher({}))
        self.assertEqual(connector.crawl(), [])
        self.assertEqual(connector.stats.skipped["endpoint_unavailable"], 1)

    def test_collections_are_crawled_when_configured(self):
        payloads = {
            f"{BASE}/collections/soldes/products.json?limit=250&page=1": {
                "products": [shopify_product()]
            }
        }
        connector = ShopifyConnector(
            shopify("boutique", BASE, collections=("soldes",)), FixtureFetcher(payloads)
        )
        self.assertEqual(len(connector.crawl()), 2)

    def test_platform_type_mismatch(self):
        with self.assertRaises(ValueError):
            ShopifyConnector(sfcc("x", BASE, "site"), FixtureFetcher({}))


def sfcc_product(**kwargs):
    product = {
        "id": "FD1437-100",
        "name": "Nike Air Max 1 '86 OG",
        "brand": "Nike",
        "manufacturer_sku": "FD1437-100",
        "c_productType": "Homme",
        "variation_attributes": [
            {
                "id": "size",
                "name": "Taille",
                "values": [
                    {"value": "425", "name": "42.5"},
                    {"value": "440", "name": "44"},
                ],
            }
        ],
        "variants": [
            {"product_id": "sku-425", "orderable": True, "price": 139.0,
             "variation_values": {"size": "425"}},
            {"product_id": "sku-440", "orderable": False, "price": 139.0,
             "variation_values": {"size": "440"}},
        ],
    }
    product.update(kwargs)
    return product


def sfcc_connector(products, **config_kwargs):
    root = f"{BASE}/s/shop/dw/shop/v21_3"
    ids = ",".join(p["id"] for p in products)
    payloads = {
        f"{root}/product_search?q=sneakers&count=200&start=0": {
            "hits": [{"product_id": p["id"]} for p in products],
            "total": len(products),
        },
        f"{root}/products/({ids})?expand=availability,prices,variations": {"data": products},
    }
    config = sfcc("boutique-sfcc", BASE, "shop", **config_kwargs)
    return SFCCConnector(config, FixtureFetcher(payloads))


class TestSFCC(unittest.TestCase):
    def test_joins_size_codes_to_readable_labels(self):
        # "425" n'est pas une pointure, "42.5" en est une.
        connector = sfcc_connector([sfcc_product()])
        offers = connector.crawl()
        self.assertEqual([o.raw_size for o in offers], ["42.5", "44"])

    def test_orderable_drives_stock(self):
        connector = sfcc_connector([sfcc_product()])
        self.assertEqual([o.in_stock for o in connector.crawl()], [True, False])

    def test_unmapped_size_code_is_skipped(self):
        product = sfcc_product(
            variants=[
                {"product_id": "x", "orderable": True, "price": 139.0,
                 "variation_values": {"size": "999"}}
            ]
        )
        connector = sfcc_connector([product])
        self.assertEqual(connector.crawl(), [])
        self.assertEqual(connector.stats.skipped["size_code_unmapped"], 1)

    def test_product_without_size_attribute_is_skipped(self):
        product = sfcc_product(
            variation_attributes=[{"id": "color", "values": [{"value": "100", "name": "Blanc"}]}]
        )
        connector = sfcc_connector([product])
        self.assertEqual(connector.crawl(), [])
        self.assertEqual(connector.stats.skipped["no_size_attribute"], 1)

    def test_style_code_falls_back_across_deployment_variants(self):
        product = sfcc_product(manufacturer_sku=None, c_styleCode="FD1437-100")
        connector = sfcc_connector([product])
        self.assertEqual(connector.crawl()[0].sku, "FD1437-100")

    def test_site_id_is_required(self):
        with self.assertRaises(ValueError):
            SFCCConnector(
                MerchantConfig(name="x", base_url=BASE, platform_type="sfcc"),
                FixtureFetcher({}),
            )

    def test_batching_limits_requests(self):
        # 30 produits en un lot de 24 + un lot de 6: 1 recherche + 2 requetes produits.
        products = [sfcc_product(id=f"CODE-{i:03d}") for i in range(30)]
        root = f"{BASE}/s/shop/dw/shop/v21_3"
        payloads = {
            f"{root}/product_search?q=sneakers&count=200&start=0": {
                "hits": [{"product_id": p["id"]} for p in products],
                "total": 30,
            }
        }
        for start in (0, 24):
            chunk = products[start : start + 24]
            ids = ",".join(p["id"] for p in chunk)
            payloads[f"{root}/products/({ids})?expand=availability,prices,variations"] = {
                "data": chunk
            }
        connector = SFCCConnector(sfcc("m", BASE, "shop"), FixtureFetcher(payloads))
        connector.crawl()
        self.assertEqual(connector.stats.requests, 3)


class TestCategories(unittest.TestCase):
    def test_men(self):
        self.assertEqual(detect_category("Nike Air Max homme"), Category.MEN)

    def test_women(self):
        self.assertEqual(detect_category("Nike Dunk Low WMNS"), Category.WOMEN)

    def test_kids_beats_the_parent_ray(self):
        self.assertEqual(detect_category("Chaussures enfant", "Junior homme"), Category.GS)

    def test_toddler_is_narrower_than_kids(self):
        self.assertEqual(detect_category("Nike Air Max Toddler kids"), Category.TD)

    def test_contradictory_markers_yield_unknown(self):
        # "Air Force 1 homme femme" est une fiche de categorie, pas un produit.
        self.assertEqual(detect_category("Nike Air Force 1 homme femme"), Category.UNKNOWN)

    def test_no_marker_returns_the_default(self):
        self.assertEqual(detect_category("Nike Air Max 1"), Category.UNKNOWN)
        self.assertEqual(
            detect_category("Nike Air Max 1", default=Category.MEN), Category.MEN
        )

    def test_accents_and_punctuation(self):
        self.assertEqual(detect_category("Baskets Enfant - Nike"), Category.GS)

    def test_substrings_do_not_false_positive(self):
        # "men" ne doit pas matcher dans "vetement".
        self.assertEqual(detect_category("Vetement Nike"), Category.UNKNOWN)


class TestCrawlBudget(unittest.TestCase):
    def test_charges_and_reports_cost(self):
        budget = CrawlBudget(max_requests=1000, cost_per_1k=2.0)
        budget.charge(500)
        self.assertEqual(budget.remaining, 500)
        self.assertEqual(budget.cost, 1.0)

    def test_raises_before_overspending(self):
        budget = CrawlBudget(max_requests=10)
        budget.charge(10)
        with self.assertRaises(BudgetExhausted):
            budget.charge()

    def test_free_access_costs_nothing(self):
        budget = CrawlBudget(max_requests=100_000)
        budget.charge(50_000)
        self.assertEqual(budget.cost, 0.0)


class TestBuild(unittest.TestCase):
    def test_dispatches_on_platform_type(self):
        self.assertIsInstance(build(shopify("a", BASE), FixtureFetcher({})), ShopifyConnector)
        self.assertIsInstance(
            build(sfcc("b", BASE, "site"), FixtureFetcher({})), SFCCConnector
        )

    def test_unknown_platform(self):
        config = MerchantConfig(name="x", base_url=BASE, platform_type="magento")
        with self.assertRaises(ValueError):
            build(config, FixtureFetcher({}))


class TestFixtureFetcher(unittest.TestCase):
    def test_missing_url_raises(self):
        with self.assertRaises(FetchError):
            FixtureFetcher({}).get_json("https://x/y")


class TestMerchantConfig(unittest.TestCase):
    def test_free_shipping_threshold(self):
        config = shopify("m", BASE, shipping_cost=4.9, free_shipping_above=100.0)
        self.assertEqual(config.landed_shipping(80.0), 4.9)
        self.assertEqual(config.landed_shipping(120.0), 0.0)

    def test_size_system_is_carried(self):
        config = shopify("m", BASE, size_system=SizeSystem.UK)
        self.assertEqual(config.size_system, SizeSystem.UK)




class TestRetryPolicy(unittest.TestCase):
    def _url_error(self, reason):
        import urllib.error

        return urllib.error.URLError(reason)

    def test_timeouts_are_retried(self):
        from sneakerarb.connectors.http import _is_transient

        self.assertTrue(_is_transient(self._url_error(TimeoutError())))

    def test_connection_reset_is_retried(self):
        from sneakerarb.connectors.http import _is_transient

        self.assertTrue(_is_transient(self._url_error(ConnectionResetError())))

    def test_dns_failure_is_not_retried(self):
        # Un domaine mort ne ressuscite pas en 2 secondes: insister coute le
        # backoff a chaque candidat obsolete de la liste.
        import socket

        from sneakerarb.connectors.http import _is_transient

        self.assertFalse(_is_transient(self._url_error(socket.gaierror())))

    def test_connection_refused_is_not_retried(self):
        from sneakerarb.connectors.http import _is_transient

        self.assertFalse(_is_transient(self._url_error(ConnectionRefusedError())))

    def test_proxy_tunnel_refusal_is_not_retried(self):
        # Erreur reelle d'un proxy filtrant: OSError nu, sans errno.
        from sneakerarb.connectors.http import _is_transient

        error = self._url_error(OSError("Tunnel connection failed: 403 Forbidden"))
        self.assertFalse(_is_transient(error))


class TestRateLimitIsPerHost(unittest.TestCase):
    def test_different_hosts_do_not_wait_for_each_other(self):
        import time

        from sneakerarb.connectors.http import HttpFetcher

        fetcher = HttpFetcher(min_interval=5.0)
        started = time.monotonic()
        for index in range(6):
            fetcher._wait(f"https://shop{index}.example/products.json")
        self.assertLess(time.monotonic() - started, 1.0)

    def test_same_host_is_still_paced(self):
        import time

        from sneakerarb.connectors.http import HttpFetcher

        fetcher = HttpFetcher(min_interval=0.2)
        started = time.monotonic()
        fetcher._wait("https://shop.example/a")
        fetcher._wait("https://shop.example/b")
        self.assertGreaterEqual(time.monotonic() - started, 0.2)


if __name__ == "__main__":
    unittest.main()
