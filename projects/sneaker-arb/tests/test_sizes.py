import unittest

from sneakerarb.sizes import (
    Category,
    SizeSystem,
    Status,
    parse_size,
    resolve,
    to_canonical,
)


class TestParsing(unittest.TestCase):
    def test_explicit_systems(self):
        for raw, system, value in [
            ("EU 42", SizeSystem.EU, 42.0),
            ("UK 8.5", SizeSystem.UK, 8.5),
            ("US 9.5", SizeSystem.US, 9.5),
            ("42 EUR", SizeSystem.EU, 42.0),
        ]:
            with self.subTest(raw=raw):
                parsed = parse_size(raw)
                self.assertEqual(parsed.system, system)
                self.assertEqual(parsed.value, value)

    def test_adidas_thirds(self):
        parsed = parse_size("44 2/3")
        self.assertEqual(parsed.system, SizeSystem.EU)
        self.assertAlmostEqual(parsed.value, 44.667, places=2)

    def test_unicode_fraction(self):
        parsed = parse_size("42⅔")
        self.assertAlmostEqual(parsed.value, 42.667, places=2)

    def test_french_decimal_comma(self):
        self.assertEqual(parse_size("42,5").value, 42.5)

    def test_noise_words_ignored(self):
        self.assertEqual(parse_size("Taille 43").value, 43.0)
        self.assertEqual(parse_size("Size 43").value, 43.0)

    def test_large_bare_number_is_european(self):
        self.assertEqual(parse_size("42").system, SizeSystem.EU)

    def test_small_bare_number_needs_merchant_system(self):
        # 8.5 vaut UK ou US selon la boutique: indecidable sans config marchand.
        self.assertEqual(parse_size("8.5").system, SizeSystem.UNKNOWN)
        self.assertEqual(
            parse_size("8.5", default_system=SizeSystem.UK).system, SizeSystem.UK
        )

    def test_explicit_system_beats_merchant_default(self):
        parsed = parse_size("US 9", default_system=SizeSystem.UK)
        self.assertEqual(parsed.system, SizeSystem.US)

    def test_youth_suffix_is_us(self):
        parsed = parse_size("5.5Y")
        self.assertEqual(parsed.category_hint, Category.GS)
        self.assertEqual(parsed.system, SizeSystem.US)

    def test_gender_hint(self):
        self.assertEqual(parse_size("WMNS 8").category_hint, Category.WOMEN)

    def test_unparseable(self):
        self.assertIsNone(parse_size("Taille unique"))
        self.assertIsNone(parse_size(""))


class TestConversion(unittest.TestCase):
    def test_nike_eu_to_us_men(self):
        r = resolve("EU 42.5", "Nike", Category.MEN)
        self.assertTrue(r.ok)
        self.assertEqual(r.size.us, 9.0)

    def test_adidas_eu_thirds_to_us(self):
        r = resolve("44 2/3", "adidas Originals", Category.MEN)
        self.assertTrue(r.ok)
        self.assertEqual(r.size.us, 10.5)

    def test_new_balance_has_its_own_table(self):
        # EU 42.5 vaut US 9 chez Nike comme chez NB, mais EU 41.5 n'existe
        # que dans la table NB.
        r = resolve("EU 41.5", "New Balance", Category.MEN)
        self.assertTrue(r.ok)
        self.assertEqual(r.size.us, 8.0)

    def test_brand_matters(self):
        nike = resolve("EU 44", "Nike", Category.MEN)
        adidas = resolve("EU 44", "adidas", Category.MEN)
        self.assertEqual(nike.size.us, 10.0)
        self.assertEqual(adidas.size.us, 10.0)
        # ... mais pas partout: EU 43 diverge.
        self.assertEqual(resolve("EU 43", "Nike", Category.MEN).size.us, 9.5)
        self.assertEqual(resolve("EU 43.33", "adidas", Category.MEN).size.us, 9.5)

    def test_nike_uk6_is_ambiguous(self):
        # La charte Nike fait correspondre UK 6 a US 6.5 ET US 7.
        r = resolve("UK 6", "Nike", Category.MEN)
        self.assertIs(r.status, Status.AMBIGUOUS)
        self.assertEqual({c.us for c in r.candidates}, {6.5, 7.0})

    def test_category_unknown_is_ambiguous(self):
        # EU 40 vaut US 7 homme ou US 8.5 femme: deux marches differents.
        r = resolve("EU 40", "Nike")
        self.assertIs(r.status, Status.AMBIGUOUS)
        categories = {c.category for c in r.candidates}
        self.assertIn(Category.MEN, categories)
        self.assertIn(Category.WOMEN, categories)

    def test_category_resolves_the_ambiguity(self):
        self.assertEqual(resolve("EU 40", "Nike", Category.MEN).size.us, 7.0)
        self.assertEqual(resolve("EU 40", "Nike", Category.WOMEN).size.us, 8.5)

    def test_gs_and_men_are_never_merged(self):
        men = resolve("EU 38.5", "Nike", Category.MEN)
        gs = resolve("EU 38.5", "Nike", Category.GS)
        self.assertEqual(men.size.us, gs.size.us)
        self.assertNotEqual(men.size.key, gs.size.key)

    def test_unknown_brand_is_rejected(self):
        r = resolve("EU 42", "Salomon", Category.MEN)
        self.assertIs(r.status, Status.UNRESOLVED)

    def test_size_absent_from_chart(self):
        r = resolve("EU 41.7", "Nike", Category.MEN)
        self.assertIs(r.status, Status.UNRESOLVED)

    def test_us_in_known_category_is_already_canonical(self):
        r = to_canonical(parse_size("US 9.5"), "Nike", Category.MEN)
        self.assertTrue(r.ok)
        self.assertEqual(r.size.key, "men:9.5")

    def test_unknown_system_is_rejected(self):
        r = resolve("8.5", "Nike", Category.MEN)
        self.assertIs(r.status, Status.UNRESOLVED)
        self.assertIn("indetermine", r.reason)

    def test_merchant_system_unlocks_it(self):
        r = resolve("8.5", "Nike", Category.MEN, default_system=SizeSystem.UK)
        self.assertTrue(r.ok)
        self.assertEqual(r.size.us, 9.5)


if __name__ == "__main__":
    unittest.main()
