import unittest

from sneakerarb.resolver import (
    Reject,
    Rejection,
    ResolvedOffer,
    RetailOffer,
    resolve_batch,
    resolve_offer,
)
from sneakerarb.sizes import Category, SizeSystem


def offer(**kwargs):
    base = dict(
        merchant="boutique-fr",
        raw_size="EU 42.5",
        price=119.0,
        brand="Nike",
        sku="FD1437-100",
        title="Nike Air Max 1 '86 OG Big Bubble",
        url="https://boutique.example/p/air-max-1-86-og",
        category=Category.MEN,
    )
    base.update(kwargs)
    return RetailOffer(**base)


class TestResolveOffer(unittest.TestCase):
    def test_clean_offer(self):
        result = resolve_offer(offer())
        self.assertIsInstance(result, ResolvedOffer)
        self.assertEqual(result.style_code, "FD1437-100")
        self.assertEqual(result.size.key, "men:9")
        self.assertEqual(result.variant_key, "FD1437-100/men:9")

    def test_no_style_code_is_rejected(self):
        result = resolve_offer(offer(sku=None, url=None, title="Nike Air Max 1 blanche"))
        self.assertIsInstance(result, Rejection)
        self.assertIs(result.reason, Reject.NO_STYLE_CODE)

    def test_truncated_style_code_is_flagged_as_such(self):
        result = resolve_offer(offer(sku="FD1437", url=None, title="Nike Air Max 1"))
        self.assertIs(result.reason, Reject.TRUNCATED_STYLE_CODE)

    def test_ambiguous_size_is_rejected(self):
        # UK 6 chez Nike vaut US 6.5 ET US 7: on n'en choisit aucun.
        result = resolve_offer(offer(raw_size="UK 6"))
        self.assertIs(result.reason, Reject.SIZE_AMBIGUOUS)

    def test_unknown_category_makes_the_size_ambiguous(self):
        # Sans rayon connu, EU 40 vaut US 7 homme ou US 8.5 femme.
        result = resolve_offer(offer(raw_size="EU 40", category=Category.UNKNOWN))
        self.assertIs(result.reason, Reject.SIZE_AMBIGUOUS)

    def test_gs_is_never_matched_to_the_mens_variant(self):
        # Le piege qui coute cher: acheter du 38 enfant valorise comme du 38 adulte.
        men = resolve_offer(offer(raw_size="EU 38.5", category=Category.MEN))
        gs = resolve_offer(offer(raw_size="EU 38.5", category=Category.GS))
        self.assertNotEqual(men.variant_key, gs.variant_key)
        self.assertEqual(gs.size.category, Category.GS)

    def test_merchant_size_system_disambiguates_bare_numbers(self):
        uk_shop = resolve_offer(
            offer(raw_size="9", brand="adidas", sku="GY7386"),
            merchant_size_system=SizeSystem.UK,
        )
        self.assertIsInstance(uk_shop, ResolvedOffer)
        self.assertEqual(uk_shop.size.us, 9.5)

    def test_bare_number_without_merchant_system_is_rejected(self):
        result = resolve_offer(
            offer(raw_size="9", brand="adidas", sku="GY7386"),
            merchant_size_system=SizeSystem.UNKNOWN,
        )
        self.assertIs(result.reason, Reject.SIZE_UNREADABLE)

    def test_unreadable_size(self):
        result = resolve_offer(offer(raw_size="Taille unique"))
        self.assertIs(result.reason, Reject.SIZE_UNREADABLE)

    def test_adidas_thirds(self):
        result = resolve_offer(
            offer(brand="adidas Originals", sku="GY7386", raw_size="44 2/3")
        )
        self.assertIsInstance(result, ResolvedOffer)
        self.assertEqual(result.style_code, "GY7386")
        self.assertEqual(result.size.us, 10.5)


class TestResolveBatch(unittest.TestCase):
    def test_splits_resolved_and_rejected(self):
        offers = [
            offer(),
            offer(raw_size="UK 6"),
            offer(sku=None, url=None, title="sans code"),
            offer(raw_size="EU 44"),
        ]
        resolved, rejected = resolve_batch(offers)
        self.assertEqual(len(resolved), 2)
        self.assertEqual(len(rejected), 2)
        self.assertEqual(
            {r.reason for r in rejected},
            {Reject.SIZE_AMBIGUOUS, Reject.NO_STYLE_CODE},
        )

    def test_rejection_reasons_are_the_connector_health_metric(self):
        # Une hausse de NO_STYLE_CODE sur un marchand signale que sa fiche a change.
        _, rejected = resolve_batch([offer(sku=None, url=None, title="x") for _ in range(3)])
        self.assertTrue(all(r.reason is Reject.NO_STYLE_CODE for r in rejected))


if __name__ == "__main__":
    unittest.main()
