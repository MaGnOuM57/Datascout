"""Connecteur Salesforce Commerce Cloud (OCAPI Shop API).

Deuxieme plateforme de la traine europeenne apres Shopify. Elle expose le stock par
variante via `/dw/shop/v{version}/products`, avec deux specificites qui piegent:

- Les tailles sont codees ("425" pour 42.5, "090" pour US 9). Le libelle lisible est
  dans `variation_attributes`, pas dans la variante. Lire `variation_values` sans
  faire la jointure produit des tailles fantaisistes.
- Les deploiements different d'un marchand a l'autre (versions d'API, attributs
  custom `c_*`). D'ou les chemins configurables et les acces defensifs.

L'endpoint produits accepte une liste entre parentheses, ce qui divise le nombre de
requetes par la taille du lot - le budget de crawl est une contrainte economique,
pas un detail.
"""

from __future__ import annotations

from typing import Iterator

from ..resolver import RetailOffer
from .base import Connector, FetchError, MerchantConfig
from .categories import detect_category

SEARCH_PAGE_SIZE = 200
PRODUCT_BATCH_SIZE = 24  # limite usuelle de l'endpoint multi-produits OCAPI

_SIZE_ATTRIBUTE_IDS = {"size", "taille", "shoesize", "shoe_size", "pointure"}


class SFCCConnector(Connector):
    platform_type = "sfcc"

    def __init__(self, config: MerchantConfig, fetcher, api_version: str = "v21_3"):
        super().__init__(config, fetcher)
        if not config.site_id:
            raise ValueError(f"{config.name}: site_id requis pour un marchand SFCC")
        self.api_version = api_version

    @property
    def _shop_root(self) -> str:
        return self._url(f"/s/{self.config.site_id}/dw/shop/{self.api_version}")

    def iter_offers(self) -> Iterator[RetailOffer]:
        batch: list[str] = []
        for product_id in self._iter_product_ids():
            batch.append(product_id)
            if len(batch) >= PRODUCT_BATCH_SIZE:
                yield from self._offers_for_batch(batch)
                batch = []
        if batch:
            yield from self._offers_for_batch(batch)

    # -- recherche -----------------------------------------------------------

    def _iter_product_ids(self) -> Iterator[str]:
        # Plusieurs termes de recherche ramenent forcement des produits communs.
        # Sans dedoublonnage, la meme variante serait offerte, cotee et enregistree
        # plusieurs fois - et la serie de stock compterait des marchands fantomes.
        seen: set[str] = set()
        for refinement in self._search_refinements():
            start = 0
            while True:
                url = (
                    f"{self._shop_root}/product_search"
                    f"?{refinement}&count={SEARCH_PAGE_SIZE}&start={start}"
                )
                try:
                    payload = self.fetcher.get_json(url)
                except FetchError:
                    self.stats.skip("search_unavailable")
                    break

                self.stats.requests += 1
                hits = payload.get("hits") or [] if isinstance(payload, dict) else []
                if not hits:
                    break

                for hit in hits:
                    product_id = hit.get("product_id") or hit.get("id")
                    if product_id and str(product_id) not in seen:
                        seen.add(str(product_id))
                        yield str(product_id)

                start += len(hits)
                total = payload.get("total")
                if total is not None and start >= int(total):
                    break
                if len(hits) < SEARCH_PAGE_SIZE:
                    break

    def _search_refinements(self) -> list[str]:
        if self.config.collections:
            return [f"refine=cgid={handle}" for handle in self.config.collections]
        # Une recherche vide ne renvoie rien chez la plupart des deploiements:
        # constate sur courir.com, qui repondait 0 produit malgre un site_id valide.
        return [f"q={term}" for term in ("sneakers", "chaussures", "shoes")]

    # -- produits ------------------------------------------------------------

    def _offers_for_batch(self, product_ids: list[str]) -> Iterator[RetailOffer]:
        ids = ",".join(product_ids)
        url = (
            f"{self._shop_root}/products/({ids})"
            "?expand=availability,prices,variations"
        )
        try:
            payload = self.fetcher.get_json(url)
        except FetchError:
            self.stats.skip("product_fetch_failed")
            return

        self.stats.requests += 1
        products = payload.get("data") or [] if isinstance(payload, dict) else []
        for product in products:
            self.stats.products += 1
            yield from self._offers_for(product)

    def _offers_for(self, product: dict) -> Iterator[RetailOffer]:
        variants = product.get("variants") or []
        if not variants:
            self.stats.skip("no_variants")
            return

        size_attribute, size_labels = self._size_attribute(product)
        if size_attribute is None:
            self.stats.skip("no_size_attribute")
            return

        brand = product.get("brand") or ""
        name = product.get("name") or ""
        category = detect_category(
            name,
            product.get("c_productType"),
            product.get("page_title"),
            default=self.config.default_category,
        )

        # Le style code vit selon les deploiements dans l'id produit, le manufacturer
        # sku, ou un attribut custom. On les passe tous au resolveur, qui tranche.
        style_hints = [
            product.get("manufacturer_sku"),
            product.get("c_styleCode"),
            product.get("c_styleNumber"),
            product.get("id"),
        ]
        sku_hint = next((h for h in style_hints if h), None)

        was_price = self._list_price(product)
        url = product.get("c_pdpUrl") or self._url(f"/{product.get('id', '')}.html")

        for variant in variants:
            offer = self._offer_for_variant(
                variant,
                brand=brand,
                title=name,
                url=url,
                sku_hint=sku_hint,
                category=category,
                size_attribute=size_attribute,
                size_labels=size_labels,
                was_price=was_price,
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
        url: str,
        sku_hint: str | None,
        category,
        size_attribute: str,
        size_labels: dict[str, str],
        was_price: float | None,
    ) -> RetailOffer | None:
        values = variant.get("variation_values") or {}
        coded = values.get(size_attribute)
        if coded is None:
            self.stats.skip("no_size_value")
            return None

        # Jointure indispensable: "425" n'est pas une pointure, "42.5" en est une.
        raw_size = size_labels.get(str(coded))
        if raw_size is None:
            self.stats.skip("size_code_unmapped")
            return None

        price = self._to_float(variant.get("price"))
        if price is None:
            self.stats.skip("no_price")
            return None

        orderable = variant.get("orderable")
        in_stock = bool(orderable) if orderable is not None else False
        if orderable is None:
            self.stats.skip("stock_unknown")

        return RetailOffer(
            merchant=self.config.name,
            raw_size=str(raw_size),
            price=price,
            brand=brand,
            title=title,
            url=url,
            sku=variant.get("c_styleCode") or sku_hint,
            mpn=variant.get("product_id"),
            description=None,
            category=category,
            in_stock=in_stock,
            currency=self.config.currency,
        )

    # -- utilitaires ---------------------------------------------------------

    @staticmethod
    def _size_attribute(product: dict) -> tuple[str | None, dict[str, str]]:
        """Identifiant de l'attribut de taille, et table code -> libelle lisible."""
        for attribute in product.get("variation_attributes") or []:
            attribute_id = str(attribute.get("id") or "").lower().replace(" ", "")
            if attribute_id not in _SIZE_ATTRIBUTE_IDS:
                continue
            labels = {
                str(value.get("value")): str(value.get("name") or value.get("value"))
                for value in attribute.get("values") or []
                if value.get("value") is not None
            }
            return str(attribute.get("id")), labels
        return None, {}

    def _list_price(self, product: dict) -> float | None:
        """Prix barre, quand le marchand expose plusieurs livres de prix."""
        prices = product.get("prices")
        if not isinstance(prices, dict):
            return self._to_float(product.get("c_listPrice"))
        values = [self._to_float(v) for v in prices.values()]
        values = [v for v in values if v is not None]
        return max(values) if values else None


def sfcc(name: str, base_url: str, site_id: str, **kwargs) -> MerchantConfig:
    """Raccourci de configuration d'un marchand SFCC."""
    return MerchantConfig(
        name=name, base_url=base_url, platform_type="sfcc", site_id=site_id, **kwargs
    )
