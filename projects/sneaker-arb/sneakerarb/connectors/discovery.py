"""Detection de plateforme et generation de config marchand.

Le registre marchands ne se saisit pas a la main: une liste ecrite de memoire
contient des domaines morts, des plateformes mal classees et des systemes de taille
faux, et rien ne le signale avant que les candidats soient errones. Ici chaque
champ deductible est **constate**, et ce qui ne l'est pas est marque comme a
verifier plutot que devine.

Trois choses sont detectees:

- la plateforme (Shopify, SFCC), par sondage d'endpoint et marqueurs de page;
- le `site_id` SFCC, extrait des URLs Demandware plutot que devine;
- le systeme de taille, echantillonne sur de vraies valeurs d'option - c'est le
  champ qui casse le plus silencieusement, puisqu'une boutique UK lue en EU produit
  des pointures decalees de plusieurs tailles.

`return_window_days` n'est PAS detectable: il vit dans les CGV. Il reste au minimum
legal UE (14 jours) et marque non verifie. C'est volontairement conservateur -
sous-estimer la fenetre sous-estime p(vente), donc l'esperance, ce qui fait manquer
des trades plutot que d'en prendre des mauvais.
"""

from __future__ import annotations

import json
import re
import statistics
from dataclasses import dataclass, field
from typing import Any

from ..sizes import SizeSystem
from .base import FetchError, MerchantConfig

# Minimum legal de retractation en vente a distance UE.
EU_MINIMUM_RETURN_DAYS = 14

_DEMANDWARE_SITE = re.compile(r"/on/demandware\.store/Sites-([A-Za-z0-9_-]+)-Site")
_DEMANDWARE_MARKERS = ("demandware", "dwvar_", "/on/demandware.static/")

# Marqueurs HTML elargis: les premiers sondages ont classe "non reconnues" des
# boutiques Shopify avec un theme personnalise ou un CDN propre.
_SHOPIFY_MARKERS = (
    "cdn.shopify.com", "shopify-features", "myshopify.com", "Shopify.theme",
    "shopify-digital-wallet", "Shopify.shop", "/cdn/shop/", "shopifycloud",
    "window.Shopify", "shopify-payment-button",
)

# Les en-tetes sont bien plus fiables que le HTML: le theme peut tout masquer,
# l'infrastructure non.
_SHOPIFY_HEADERS = ("x-shopid", "x-shopify-stage", "x-shardid", "x-storefront-renderer-rendered")

# On echantillonne large: `limit=5` tombait souvent sur les 5 derniers produits
# ajoutes, qui peuvent tous etre des vetements.
SAMPLE_PRODUCTS = 25

_SIZE_OPTIONS = {
    "taille", "size", "pointure", "shoe size", "sizes", "eu", "uk", "us",
    "grosse", "talla", "taglia", "maat", "storlek",
}


@dataclass
class Probe:
    """Resultat du sondage d'un domaine."""

    domain: str
    reachable: bool = False
    platform: str | None = None
    site_id: str = ""
    evidence: list[str] = field(default_factory=list)
    products_seen: int = 0
    size_values: list[str] = field(default_factory=list)
    size_system: SizeSystem = SizeSystem.UNKNOWN
    size_system_confident: bool = False
    currency: str | None = None
    error: str = ""

    @property
    def usable(self) -> bool:
        return self.reachable and self.platform is not None and self.products_seen > 0

    def render(self) -> str:
        if not self.reachable:
            return f"{self.domain:<32} injoignable ({self.error})"
        if not self.platform:
            return f"{self.domain:<32} plateforme non reconnue"
        system = self.size_system.value + ("" if self.size_system_confident else " ?")
        return (
            f"{self.domain:<32} {self.platform:<8} "
            f"{self.products_seen:>4} produits  tailles={system:<8} "
            f"{self.currency or '?':<4} {' '.join(self.evidence[:2])}"
        )


def infer_size_system(values: list[str]) -> tuple[SizeSystem, bool]:
    """Deduit le systeme de taille d'un echantillon de valeurs d'option.

    Une pointure >= 34 ne peut etre qu'europeenne. En dessous de 20, US et UK se
    recouvrent entierement et l'echantillon ne tranche pas: on renvoie UNKNOWN avec
    un drapeau non confiant, parce que se tromper ici decale toutes les pointures.
    """
    numbers: list[float] = []
    for value in values:
        match = re.search(r"\d+(?:[.,]\d+)?", str(value))
        if match:
            numbers.append(float(match.group().replace(",", ".")))

    # Un systeme explicite dans les libelles tranche immediatement, meme sans
    # echantillon numerique suffisant.
    joined = " ".join(str(v).upper() for v in values)
    for token, system in (("EU", SizeSystem.EU), ("UK", SizeSystem.UK), ("US", SizeSystem.US)):
        if re.search(rf"\b{token}\b", joined):
            return system, True

    if not numbers:
        return SizeSystem.UNKNOWN, False

    # Une pointure >= 34 est concluante en soi: aucun systeme US ou UK ne monte
    # si haut. Pas besoin d'un gros echantillon pour l'affirmer.
    median = statistics.median(numbers)
    if median >= 34:
        return SizeSystem.EU, True
    if median <= 20:
        return SizeSystem.UNKNOWN, False
    return SizeSystem.UNKNOWN, False


def _extract_size_values(products: list[dict]) -> list[str]:
    values: list[str] = []
    for product in products:
        options = product.get("options") or []
        position = None
        for option in options:
            if (option.get("name") or "").strip().lower() in _SIZE_OPTIONS:
                position = option.get("position") or options.index(option) + 1
                break
        if position is None:
            continue
        for variant in product.get("variants") or []:
            value = variant.get(f"option{position}")
            # Une valeur sans chiffre est une taille de vetement, pas une pointure.
            if value and any(ch.isdigit() for ch in str(value)):
                values.append(str(value))
    return values


def _hosts_to_try(domain: str) -> list[str]:
    """Domaine nu puis prefixe www.

    Certaines boutiques n'ont un certificat valide que pour `www.`: le domaine nu
    echoue alors sur une erreur SSL de nom d'hote, et la boutique serait perdue
    pour une raison qui n'a rien a voir avec sa plateforme.
    """
    clean = domain.replace("https://", "").replace("http://", "").rstrip("/")
    if clean.startswith("www."):
        return [clean, clean[4:]]
    return [clean, f"www.{clean}"]


def _fetch_page(fetcher, url: str) -> tuple[str, dict[str, str]]:
    """Corps et en-tetes, quel que soit le fetcher fourni."""
    if hasattr(fetcher, "get_text_and_headers"):
        return fetcher.get_text_and_headers(url)
    return fetcher.get_text(url), {}


def probe(domain: str, fetcher) -> Probe:
    """Sonde un domaine et renvoie ce qui a ete constate.

    Deux a trois requetes par domaine: c'est une operation de decouverte, pas un
    crawl. Le domaine est retente avec `www.` si le premier essai echoue, un
    certificat valide seulement pour `www.` etant une cause frequente de faux
    negatif.
    """
    hosts = _hosts_to_try(domain)
    result = Probe(domain=hosts[0])

    for index, host in enumerate(hosts):
        attempt = _probe_host(host, fetcher)
        if attempt.platform or attempt.reachable:
            attempt.domain = host
            if index:
                attempt.evidence.append("via www.")
            return attempt
        result = attempt
        result.domain = hosts[0]
    return result


def _probe_host(host: str, fetcher) -> Probe:
    base = f"https://{host}"
    result = Probe(domain=host)

    # Shopify d'abord: l'endpoint est franc, une seule requete suffit a conclure.
    try:
        payload = fetcher.get_json(f"{base}/products.json?limit={SAMPLE_PRODUCTS}")
        result.reachable = True
        if isinstance(payload, dict) and isinstance(payload.get("products"), list):
            products = payload["products"]
            result.platform = "shopify"
            result.products_seen = len(products)
            result.evidence.append("/products.json")
            result.size_values = _extract_size_values(products)[:60]
            result.size_system, result.size_system_confident = infer_size_system(
                result.size_values
            )
            return result
    except FetchError as exc:
        result.error = str(exc)
    except Exception as exc:  # noqa: BLE001
        result.error = str(exc)

    # Sinon on regarde la page d'accueil: en-tetes d'abord, HTML ensuite.
    try:
        html, headers = _fetch_page(fetcher, base)
        result.reachable = True
        result.error = ""
    except Exception as exc:  # noqa: BLE001
        if not result.reachable:
            result.error = str(exc)
        return result

    server = " ".join(
        headers.get(key, "") for key in ("powered-by", "server", "x-powered-by")
    ).lower()
    if any(key in headers for key in _SHOPIFY_HEADERS) or "shopify" in server:
        result.platform = "shopify"
        result.evidence.append("en-tetes shopify")
        result.evidence.append("/products.json desactive")
        return result

    if any(marker in html for marker in _DEMANDWARE_MARKERS):
        result.platform = "sfcc"
        result.evidence.append("demandware")
        match = _DEMANDWARE_SITE.search(html)
        if match:
            result.site_id = match.group(1)
            result.evidence.append(f"site={result.site_id}")
        else:
            result.evidence.append("site_id introuvable")
    elif any(marker in html for marker in _SHOPIFY_MARKERS):
        # Shopify dont l'endpoint JSON est desactive: la boutique est identifiee
        # mais inexploitable en l'etat.
        result.platform = "shopify"
        result.evidence.append("marqueurs shopify, /products.json desactive")

    match = re.search(r'["\']currency["\']\s*:\s*["\']([A-Z]{3})["\']', html)
    if match:
        result.currency = match.group(1)

    return result


def to_config(probe_result: Probe, *, country: str = "", name: str = "") -> MerchantConfig:
    """Transforme un sondage en config marchand exploitable.

    `return_window_days` reste au minimum legal: il n'est pas detectable et doit
    etre releve manuellement dans les CGV de chaque enseigne. C'est le champ qui
    pese le plus lourd dans le score, donc le seul qui merite ce travail.
    """
    if not probe_result.platform:
        raise ValueError(f"{probe_result.domain}: plateforme non identifiee")

    return MerchantConfig(
        name=name or probe_result.domain.split(".")[0],
        base_url=f"https://{probe_result.domain}",
        platform_type=probe_result.platform,
        country=country or "??",
        currency=probe_result.currency or "EUR",
        size_system=(
            probe_result.size_system
            if probe_result.size_system_confident
            else SizeSystem.UNKNOWN
        ),
        return_window_days=EU_MINIMUM_RETURN_DAYS,
        site_id=probe_result.site_id,
    )


def to_registry_entry(probe_result: Probe, *, country: str = "", name: str = "") -> dict[str, Any]:
    config = to_config(probe_result, country=country, name=name)
    return {
        "name": config.name,
        "base_url": config.base_url,
        "platform_type": config.platform_type,
        "country": config.country,
        "currency": config.currency,
        "size_system": config.size_system.value,
        "site_id": config.site_id,
        "return_window_days": config.return_window_days,
        # Les deux drapeaux qui disent ce qui reste a faire a la main.
        "return_window_verified": False,
        "size_system_verified": probe_result.size_system_confident,
        "evidence": probe_result.evidence,
        "sample_sizes": probe_result.size_values[:10],
    }


def dump_registry(entries: list[dict[str, Any]]) -> str:
    return json.dumps(
        {
            "_comment": [
                "Registre marchands. Les champs detectes sont constates, pas devines.",
                "return_window_verified=false : relever la duree de retractation dans",
                "les CGV. C'est l'entree qui pese le plus lourd dans le score - 60 jours",
                "chez un marchand valent plus que 5 EUR d'ecart sur le prix d'achat.",
                "size_system_verified=false : verifier a la main, une boutique UK lue en",
                "EU decale toutes les pointures.",
            ],
            "merchants": entries,
        },
        indent=2,
        ensure_ascii=False,
    )
