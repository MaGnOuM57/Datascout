import json
import unittest

from sneakerarb.sizes import Category, SizeSystem
from sneakerarb.sources.stockx_web import (
    StockXPageSource,
    calibrate,
    extract_embedded_json,
    find_sale_records,
    find_style_code,
)


def page(payload: dict, extra: str = "") -> str:
    return (
        "<html><head><title>adidas Samba OG</title></head><body>"
        f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(payload)}</script>'
        f"{extra}</body></html>"
    )


SALES_PAYLOAD = {
    "props": {
        "pageProps": {
            "product": {
                "styleId": "B75806",
                "title": "adidas Samba OG",
                "market": {
                    "salesHistory": [
                        {"amount": 118, "createdAt": "2026-07-28T10:00:00Z", "shoeSize": "9"},
                        {"amount": 124, "createdAt": "2026-07-20T10:00:00Z", "shoeSize": "9"},
                        {"amount": 165, "createdAt": "2026-07-25T10:00:00Z", "shoeSize": "12.5"},
                    ]
                },
            }
        }
    }
}


class TestExtraction(unittest.TestCase):
    def test_reads_next_data(self):
        blobs = extract_embedded_json(page(SALES_PAYLOAD))
        self.assertEqual(len(blobs), 1)

    def test_reads_apollo_state(self):
        html = "<script>window.__APOLLO_STATE__ = {\"a\": 1};</script>"
        self.assertEqual(extract_embedded_json(html), [{"a": 1}])

    def test_ignores_invalid_json(self):
        html = '<script id="__NEXT_DATA__" type="application/json">{oops}</script>'
        self.assertEqual(extract_embedded_json(html), [])

    def test_no_script_at_all(self):
        self.assertEqual(extract_embedded_json("<html></html>"), [])


class TestFindSaleRecords(unittest.TestCase):
    def test_finds_records_regardless_of_nesting(self):
        # C'est tout l'interet de l'heuristique de forme: le chemin exact peut
        # changer sans casser la collecte.
        records = find_sale_records(SALES_PAYLOAD)
        self.assertEqual(len(records), 3)
        self.assertEqual({r.size for r in records}, {"9", "12.5"})

    def test_reports_where_it_found_them(self):
        records = find_sale_records(SALES_PAYLOAD)
        self.assertTrue(all("salesHistory" in r.path for r in records))

    def test_deeply_relocated_records_are_still_found(self):
        moved = {"x": {"y": {"z": [{"salePrice": 90, "soldAt": "2026-07-01", "size": "8"}]}}}
        self.assertEqual(len(find_sale_records(moved)), 1)

    def test_requires_both_an_amount_and_a_date(self):
        self.assertEqual(find_sale_records({"a": {"amount": 100}}), [])
        self.assertEqual(find_sale_records({"a": {"createdAt": "2026-07-01"}}), [])

    def test_wrapped_amounts(self):
        node = {"s": [{"amount": {"amount": 210, "currency": "EUR"}, "soldAt": "2026-07-01"}]}
        self.assertEqual(find_sale_records(node)[0].amount, 210.0)

    def test_formatted_amount_strings(self):
        node = {"s": [{"salePrice": "€ 1 234,50", "soldAt": "2026-07-01"}]}
        self.assertAlmostEqual(find_sale_records(node)[0].amount, 1234.50)

    def test_booleans_are_not_amounts(self):
        self.assertEqual(find_sale_records({"a": {"price": True, "date": "2026-07-01"}}), [])


class TestFindStyleCode(unittest.TestCase):
    def test_detects_and_validates(self):
        self.assertEqual(find_style_code(SALES_PAYLOAD, "adidas"), "B75806")

    def test_rejects_lookalikes(self):
        # Un identifiant interne n'est pas un style code.
        blob = {"product": {"styleId": "PRODUIT-INTERNE"}}
        self.assertIsNone(find_style_code(blob, "adidas"))

    def test_picks_the_most_frequent(self):
        blob = {
            "a": {"styleId": "B75806"},
            "b": {"sku": "B75806"},
            "c": {"styleId": "GY7386"},
        }
        self.assertEqual(find_style_code(blob, "adidas"), "B75806")


class TestStockXPageSource(unittest.TestCase):
    def setUp(self):
        self.source = StockXPageSource(
            brand="adidas", category=Category.MEN, size_system=SizeSystem.US
        )

    def test_parses_a_page_into_a_history(self):
        history = self.source.parse(page(SALES_PAYLOAD), "B75806")
        self.assertEqual(history.style_code, "B75806")
        self.assertEqual(len(history.sales), 3)
        self.assertEqual(history.sizes(), ["men:12.5", "men:9"])

    def test_sizes_map_to_canonical_variants(self):
        history = self.source.parse(page(SALES_PAYLOAD), "B75806")
        amounts = {s.size_key: s.amount for s in history.sales if s.size_key == "men:12.5"}
        self.assertEqual(amounts["men:12.5"], 165.0)

    def test_sizes_outside_the_chart_are_dropped_not_guessed(self):
        payload = {"s": [{"amount": 100, "createdAt": "2026-07-01", "shoeSize": "99"}]}
        history = self.source.parse(page(payload), "B75806")
        self.assertEqual(history.sales, [])

    def test_a_european_looking_size_is_read_as_such(self):
        # Une pointure >= 34 ne peut etre qu'europeenne, quel que soit le systeme
        # declare par defaut: la regle prime sur la config.
        payload = {"s": [{"amount": 100, "createdAt": "2026-07-01", "shoeSize": "42"}]}
        history = self.source.parse(page(payload), "B75806")
        self.assertEqual([s.size_key for s in history.sales], ["men:8.5"])

    def test_records_without_a_size_are_dropped(self):
        payload = {"s": [{"amount": 100, "createdAt": "2026-07-01"}]}
        self.assertEqual(self.source.parse(page(payload), "B75806").sales, [])

    def test_truncation_flag_above_threshold(self):
        source = StockXPageSource(brand="adidas", truncation_threshold=2)
        history = source.parse(page(SALES_PAYLOAD), "B75806")
        self.assertTrue(history.truncated)

    def test_no_truncation_below_threshold(self):
        history = self.source.parse(page(SALES_PAYLOAD), "B75806")
        self.assertFalse(history.truncated)


class TestCalibrate(unittest.TestCase):
    def test_reports_what_was_found(self):
        report = calibrate(page(SALES_PAYLOAD))
        self.assertEqual(report.blobs, 1)
        self.assertEqual(report.records, 3)
        self.assertEqual(report.with_size, 3)
        self.assertIn("salesHistory[]", report.sample_paths[0])

    def test_empty_page_is_reported_as_such(self):
        report = calibrate("<html></html>")
        self.assertEqual(report.records, 0)
        self.assertIn("aucun enregistrement", report.render())

    def test_render_is_readable(self):
        self.assertIn("enregistrements ventes", calibrate(page(SALES_PAYLOAD)).render())


if __name__ == "__main__":
    unittest.main()
