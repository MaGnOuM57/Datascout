"""Connecteur Shopify.

Shopify expose le catalogue en JSON par variante sur `/products.json`, sans
anti-bot serieux sur la plupart des boutiques. C'est exactement la ou vit le
gisement vise: du stock ancien solde traine chez les boutiques moyennes et les
indes, pas chez Nike.com. La difficulte anti-bot est inversement correlee a
l'interet du stock, ce qui dicte l'ordre de construction.
"""

from __future__ import annotations

import re
from typing import Iterator

from ..resolver import RetailOffer
from .base import Connector, FetchError, MerchantConfig
from .categories import detect_category

PAGE_SIZE = 250

# Noms d'option qui portent la pointure, tous marches confondus.
_SIZE_OPTIONS = {
    "taille", "size", "pointure", "shoe size", "sizes", "eu", "uk", "us",
    "grosse", "talla", "taglia", "maat", "storlek",
}

_TAG_STRIP = re.compile(r"<[^>]+>")


class ShopifyConnector(Connector):
    platform_type = "shopify"

    def iter_offers(self) -> Iterator[RetailOffer]:
        for product in self._iter_products():
            self.stats.products += 1
            yield from self._offers_for(product)

    # -- pagination ----------------------------------------------------------

    def _iter_products(self) -> Iterator[dict]:
        for path in self._catalogue_paths():
            page = 1
            while True:
                url = f"{self._url(path)}?limit={PAGE_SIZE}&page={page}"
                try:
                    payload = self.fetcher.get_json(url)
                except FetchError:
                    # Boutique qui a desactive l'endpoint, ou collection absente:
                    # on passe au chemin suivant plutot que de faire echouer le passage.
                    self.stats.skip("endpoint_unavailable")
                    break

                self.stats.requests += 1
                products = payload.get("products", []) if isinstance(payload, dict) else []
                if not products:
                    break

                yield from products

                if len(products) < PAGE_SIZE:
                    break
                page += 1

    def _catalogue_paths(self) -> list[str]:
        if self.config.collections:
            return [f"/collections/{handle}/products.json" for handle in self.config.collections]
        return ["/products.json"]

    # -- extraction ----------------------------------------------------------

    def _offers_for(self, product: dict) -> Iterator[RetailOffer]:
        variants = product.get("variants") or []
        if not variants:
            self.stats.skip("no_variants")
            return

        brand = product.get("vendor") or ""
        title = product.get("title") or ""
        handle = product.get("handle") or ""
        tags = product.get("tags") or []
        if isinstance(tags, str):
            tags = [t.strip() for t in tags.split(",")]
        description = _TAG_STRIP.sub(" ", product.get("body_html") or "")

        category = detect_category(
            title,
            product.get("product_type"),
            " ".join(tags),
            default=self.config.default_category,
        )

        size_index = self._size_option_index(product)
        if size_index is None:
            self.stats.skip("no_size_option")
            return

        url = self._url(f"/products/{handle}") if handle else None
        # Les tags portent souvent le style code quand le SKU marchand est un code
        # interne. On les joint a la description pour l'extraction.
        searchable = f"{description} {' '.join(tags)}"

        for variant in variants:
            offer = self._offer_for_variant(
                variant,
                brand=brand,
                title=title,
                url=url,
                description=searchable,
                category=category,
                size_index=size_index,
            )
            if offer is not None:
                self.stats.offers += 1
                yield offer

    def _offer_for_variant(
        self,
        variant: dict,
        *,
        brand: str,
        title: str,
        url: str | None,
        description: str,
        category,
        size_index: int,
    ) -> RetailOffer | None:
        raw_size = variant.get(f"option{size_index}")
        if not raw_size:
            self.stats.skip("no_size_value")
            return None

        price = self._to_float(variant.get("price"))
        if price is None:
            self.stats.skip("no_price")
            return None

        # `available` est le champ fiable de /products.json. Quand il manque, on
        # retombe sur l'inventaire, et a defaut on considere la variante indisponible:
        # supposer du stock produit des candidats qu'on ne pourra pas acheter.
        if "available" in variant:
            in_stock = bool(variant["available"])
        elif variant.get("inventory_quantity") is not None:
            in_stock = int(variant["inventory_quantity"]) > 0
        else:
            in_stock = False
            self.stats.skip("stock_unknown")

        return RetailOffer(
            merchant=self.config.name,
            raw_size=str(raw_size),
            price=price,
            brand=brand,
            title=title,
            url=url,
            sku=variant.get("sku") or None,
            mpn=variant.get("barcode") or None,
            description=description,
            category=category,
            in_stock=in_stock,
            currency=self.config.currency,
        )

    @staticmethod
    def _size_option_index(product: dict) -> int | None:
        """Retrouve laquelle des options (1, 2, 3) porte la pointure.

        Se fier a `option1` par defaut est faux des qu'une boutique met la couleur
        en premier - et ca produit des "tailles" du genre "Noir".
        """
        options = product.get("options") or []
        for option in options:
            name = (option.get("name") or "").strip().lower()
            if name in _SIZE_OPTIONS:
                position = option.get("position")
                return int(position) if position else options.index(option) + 1
        return 1 if len(options) == 1 else None


def shopify(name: str, base_url: str, **kwargs) -> MerchantConfig:
    """Raccourci de configuration d'un marchand Shopify."""
    return MerchantConfig(name=name, base_url=base_url, platform_type="shopify", **kwargs)
