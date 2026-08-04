import unittest

from sneakerarb.styles import Source, extract, extract_from_offer, is_truncated, normalize


class TestNormalize(unittest.TestCase):
    def test_nike_modern(self):
        self.assertEqual(normalize("FD1437-100", "Nike"), "FD1437-100")

    def test_nike_missing_dash(self):
        self.assertEqual(normalize("FD1437100", "Nike"), "FD1437-100")

    def test_nike_spaced(self):
        self.assertEqual(normalize("DZ5485 612", "Jordan"), "DZ5485-612")

    def test_nike_legacy_numeric(self):
        self.assertEqual(normalize("315122-111", "Nike"), "315122-111")

    def test_nike_without_colorway_is_refused(self):
        # Le suffixe porte le coloris, donc la valeur marchande: deux coloris du
        # meme modele n'ont pas le meme prix.
        self.assertIsNone(normalize("FD1437", "Nike"))
        self.assertTrue(is_truncated("FD1437", "Nike"))

    def test_adidas_is_atomic(self):
        self.assertEqual(normalize("GY7386", "adidas"), "GY7386")
        self.assertEqual(normalize("IE7797", "adidas Originals"), "IE7797")

    def test_adidas_legacy(self):
        self.assertEqual(normalize("B75806", "adidas"), "B75806")

    def test_yeezy_maps_to_adidas(self):
        self.assertEqual(normalize("GW0089", "Yeezy"), "GW0089")

    def test_new_balance(self):
        self.assertEqual(normalize("M990GL6", "New Balance"), "M990GL6")
        self.assertEqual(normalize("U574LGVC", "New Balance"), "U574LGVC")

    def test_asics(self):
        self.assertEqual(normalize("1201A789-020", "ASICS"), "1201A789-020")

    def test_lowercase_and_whitespace(self):
        self.assertEqual(normalize("  fd1437-100 ", "nike"), "FD1437-100")

    def test_garbage(self):
        self.assertIsNone(normalize("PROMO", "Nike"))
        self.assertIsNone(normalize("", "Nike"))


class TestExtract(unittest.TestCase):
    def test_from_url(self):
        codes = extract(
            "https://shop.example.com/p/nike-air-max-1-fd1437-100", "Nike", Source.URL
        )
        self.assertEqual(codes[0].value, "FD1437-100")

    def test_from_title(self):
        codes = extract("Nike Dunk Low Panda DD1391-100", "Nike", Source.TITLE)
        self.assertEqual(codes[0].value, "DD1391-100")

    def test_confidence_ranks_by_source(self):
        field = extract("FD1437-100", "Nike", Source.FIELD)[0]
        text = extract("FD1437-100", "Nike", Source.TEXT)[0]
        self.assertGreater(field.confidence, text.confidence)

    def test_unknown_brand_lowers_confidence(self):
        # 2 lettres + 4 chiffres = code adidas complet OU code Nike tronque.
        known = extract("GY7386", "adidas", Source.FIELD)[0]
        unknown = extract("GY7386", None, Source.FIELD)[0]
        self.assertLess(unknown.confidence, known.confidence)

    def test_no_code(self):
        self.assertEqual(extract("Nike Air Max 90 blanche", "Nike", Source.TITLE), [])


class TestExtractFromOffer(unittest.TestCase):
    def test_structured_field_wins(self):
        code = extract_from_offer(
            sku="FD1437-100",
            title="Nike Air Max 1 DD1391-100",
            brand="Nike",
        )
        self.assertEqual(code.value, "FD1437-100")
        self.assertEqual(code.source, Source.FIELD)
        self.assertEqual(code.confidence, 1.0)

    def test_falls_back_to_url(self):
        code = extract_from_offer(
            url="https://shop.example.com/nike-dunk-dd1391-100.html", brand="Nike"
        )
        self.assertEqual(code.value, "DD1391-100")
        self.assertEqual(code.source, Source.URL)

    def test_ambiguous_field_yields_nothing(self):
        # Bloc "articles similaires": rien ne dit quel code est celui de la fiche.
        code = extract_from_offer(
            description="Voir aussi DD1391-100 et FD1437-100 et DZ5485-612",
            brand="Nike",
        )
        self.assertIsNone(code)

    def test_no_code_at_all(self):
        self.assertIsNone(
            extract_from_offer(title="Nike Air Max 90 blanche", brand="Nike")
        )

    def test_truncated_sku_is_not_completed(self):
        self.assertIsNone(extract_from_offer(sku="FD1437", brand="Nike"))


if __name__ == "__main__":
    unittest.main()
