"""Sources de donnees de marche.

Le scoring ne connait qu'un `MarketSource`. Tant que la cle API StockX n'est pas
delivree, on branche `FixtureMarketSource` et tout le pipeline tourne de bout en
bout; le client reel se substitue ensuite sans rien changer en aval.

Point de vigilance a lever des reception de la cle: les gates de liquidite
reposent sur `sales_90d` et `last_sale_days`. L'API publique documente clairement
bid et ask, beaucoup moins le volume de ventes. Si le volume n'y est pas, il faudra
le reconstituer - soit depuis notre propre serie `market_snapshot`, soit depuis les
ventes conclues eBay. En attendant, `sales_90d = 0` fait echouer la gate et le
candidat est ecarte: c'est le comportement voulu, mieux vaut ne rien acheter que
d'acheter a l'aveugle.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from .scoring import VariantMarket
from .sizes import CanonicalSize


class MarketError(RuntimeError):
    pass


class CredentialsMissing(MarketError):
    pass


@runtime_checkable
class MarketSource(Protocol):
    platform: str

    def quote(self, style_code: str, size: CanonicalSize) -> VariantMarket | None:
        """Etat du carnet pour une variante, ou None si elle n'est pas cotee."""


@dataclass
class FixtureMarketSource:
    """Source de test: cotations en memoire, indexees par (style_code, size_key)."""

    quotes: dict[tuple[str, str], VariantMarket] = field(default_factory=dict)
    platform: str = "stockx"
    asked: list[tuple[str, str]] = field(default_factory=list)

    def quote(self, style_code: str, size: CanonicalSize) -> VariantMarket | None:
        key = (style_code, size.key)
        self.asked.append(key)
        return self.quotes.get(key)


# --------------------------------------------------------------------- StockX


@dataclass(frozen=True)
class StockXCredentials:
    api_key: str
    client_id: str
    client_secret: str
    token_url: str = "https://accounts.stockx.com/oauth/token"
    audience: str = "gateway.stockx.com"


@dataclass
class StockXClient:
    """Client de l'API publique StockX.

    ATTENTION: ecrit d'apres la documentation, jamais execute contre l'API reelle
    (cle non delivree a ce jour). Le mapping des champs est volontairement isole
    dans `_to_variant_market` et `_variant_matches`: c'est la seule zone a corriger
    au premier appel reel.
    """

    credentials: StockXCredentials | None = None
    base_url: str = "https://api.stockx.com/v2"
    currency: str = "EUR"
    timeout: float = 20.0
    platform: str = "stockx"
    _token: str | None = field(default=None, repr=False)
    _token_expiry: float = field(default=0.0, repr=False)
    _variant_cache: dict[str, list[dict]] = field(default_factory=dict, repr=False)

    # -- authentification ----------------------------------------------------

    def _access_token(self) -> str:
        if self.credentials is None:
            raise CredentialsMissing(
                "aucune cle API StockX configuree - utiliser FixtureMarketSource "
                "en attendant la validation du portail developpeur"
            )
        if self._token and time.time() < self._token_expiry - 60:
            return self._token

        body = urllib.parse.urlencode(
            {
                "grant_type": "client_credentials",
                "client_id": self.credentials.client_id,
                "client_secret": self.credentials.client_secret,
                "audience": self.credentials.audience,
            }
        ).encode()

        request = urllib.request.Request(
            self.credentials.token_url,
            data=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except (urllib.error.URLError, json.JSONDecodeError) as exc:
            raise MarketError(f"echec d'obtention du token: {exc}") from exc

        self._token = payload["access_token"]
        self._token_expiry = time.time() + int(payload.get("expires_in", 3600))
        return self._token

    def _get(self, path: str, params: dict | None = None) -> dict:
        if self.credentials is None:
            raise CredentialsMissing("aucune cle API StockX configuree")

        url = f"{self.base_url.rstrip('/')}/{path.lstrip('/')}"
        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"

        request = urllib.request.Request(
            url,
            headers={
                "Authorization": f"Bearer {self._access_token()}",
                "x-api-key": self.credentials.api_key,
                "Accept": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise MarketError(f"{path}: HTTP {exc.code}") from exc
        except (urllib.error.URLError, json.JSONDecodeError) as exc:
            raise MarketError(f"{path}: {exc}") from exc

    # -- cotation ------------------------------------------------------------

    def quote(self, style_code: str, size: CanonicalSize) -> VariantMarket | None:
        product_id = self._product_id(style_code)
        if product_id is None:
            return None

        variant_id = self._variant_id(product_id, size)
        if variant_id is None:
            return None

        data = self._get(
            f"/catalog/products/{product_id}/variants/{variant_id}/market-data",
            {"currencyCode": self.currency},
        )
        return self._to_variant_market(data)

    def _product_id(self, style_code: str) -> str | None:
        """Recherche par style code. C'est le seul identifiant fiable: apparier sur
        le nom produit revient a comparer des libelles marchands libres."""
        payload = self._get("/catalog/search", {"query": style_code, "pageSize": 20})
        for product in payload.get("products") or []:
            if str(product.get("styleId") or "").upper() == style_code.upper():
                return str(product.get("productId"))
        return None

    def _variants(self, product_id: str) -> list[dict]:
        if product_id not in self._variant_cache:
            payload = self._get(f"/catalog/products/{product_id}/variants")
            self._variant_cache[product_id] = (
                payload if isinstance(payload, list) else payload.get("variants") or []
            )
        return self._variant_cache[product_id]

    def _variant_id(self, product_id: str, size: CanonicalSize) -> str | None:
        for variant in self._variants(product_id):
            if self._variant_matches(variant, size):
                return str(variant.get("variantId"))
        return None

    @staticmethod
    def _variant_matches(variant: dict, size: CanonicalSize) -> bool:
        """Zone a recalibrer au premier appel reel.

        StockX exprime ses tailles en US avec le rayon dans le libelle. On compare
        sur la valeur numerique, jamais sur la chaine brute, et on refuse le match
        si le libelle ne contient pas de nombre exploitable.
        """
        for key in ("variantValue", "size", "sizeChart"):
            raw = variant.get(key)
            if not isinstance(raw, str):
                continue
            digits = "".join(ch for ch in raw if ch.isdigit() or ch == ".")
            try:
                return abs(float(digits) - size.us) < 0.01
            except ValueError:
                continue
        return False

    @staticmethod
    def _to_variant_market(data: dict) -> VariantMarket:
        """Mapping API -> modele interne.

        `salesLast72Hours` / `numberOfAsks` sont des noms plausibles mais non
        verifies. Tant que le volume n'est pas confirme, il reste a 0 et la gate de
        liquidite ecarte le candidat.
        """
        return VariantMarket(
            sales_90d=int(data.get("salesLast90Days") or 0),
            last_sale_days=data.get("daysSinceLastSale"),
            highest_bid=data.get("highestBidAmount"),
            lowest_ask=data.get("lowestAskAmount"),
            recent_sales=list(data.get("recentSales") or []),
            asks_at_or_below=int(data.get("numberOfAsks") or 0),
        )
