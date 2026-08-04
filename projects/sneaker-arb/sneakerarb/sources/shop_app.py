"""Decouverte de marchands via le canal Shop de Shopify.

Retourne le sens de la decouverte. Le crawl classique part d'une liste de domaines
et ratisse des catalogues entiers pour y trouver quelques references interessantes;
ici on part du SKU et on demande qui le vend. Le cout passe de « proportionnel a la
taille des catalogues » a « proportionnel au nombre de references suivies », ce qui
change l'ordre de grandeur du budget de crawl.

Deuxieme benefice, moins evident: une liste de domaines ne contient que les
boutiques auxquelles on a pense. Une recherche par reference fait apparaitre des
marchands qu'on n'aurait pas listes - et c'est justement chez les boutiques dont
personne ne parle que traine le vieux stock.

DEUX LIMITES A MESURER AVANT D'Y INVESTIR:

1. La couverture est partielle et biaisee. Seuls les marchands ayant active le
   canal Shop y figurent, et l'adoption est plus forte cote DTC et US que chez les
   multimarques europeennes - qui sont precisement la cible. Il se peut que Shop
   couvre mal les boutiques utiles. `coverage_report()` sert a le constater plutot
   qu'a l'esperer.
2. L'agregateur expose le produit et un prix, pas toujours l'etat de stock par
   variante. Or la decision se prend taille par taille.

D'ou l'usage retenu: Shop sert a DECOUVRIR des marchands, le connecteur direct
`/products.json` reste la source de verite par taille. Shop dit ou chercher, le
crawl direct dit quoi acheter.

Comme pour la collecte StockX, ce module n'a jamais tourne contre le service reel
(pas d'acces reseau ici): aucun chemin JSON en dur, extraction par forme, et un
mode calibrage pour verifier en une commande avant tout usage en volume.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

from .. import styles
from ..resolver import RetailOffer
from ..sizes import Category
from .stockx_web import _norm, extract_embedded_json, walk

# Un objet est une offre marchande s'il porte un prix et un rattachement boutique.
PRICE_KEYS = {"price", "amount", "minprice", "priceamount", "currentprice", "pricev2"}
SHOP_KEYS = {"shop", "shopdomain", "merchant", "store", "shopname", "vendor", "seller"}
URL_KEYS = {"url", "onlinestoreurl", "producturl", "link", "href", "canonicalurl"}
TITLE_KEYS = {"title", "name", "productname", "displayname"}
AVAILABILITY_KEYS = {"available", "availableforsale", "instock", "inventoryavailable"}

# Domaines de l'infrastructure Shopify: ce ne sont pas des boutiques.
_INFRA_DOMAINS = {
    "shop.app", "shopify.com", "cdn.shopify.com", "shopifycdn.net",
    "myshopify.com", "shop.myshopify.com", "shopifysvc.com",
}


@dataclass(frozen=True)
class ShopHit:
    """Une offre reperee dans les resultats, avant normalisation."""

    path: str
    domain: str | None
    title: str | None
    price: float | None
    url: str | None
    size: str | None = None
    available: bool | None = None


def _domain_of(value: Any) -> str | None:
    """Extrait un domaine de boutique, en ecartant l'infrastructure Shopify."""
    if isinstance(value, dict):
        for key in ("domain", "myshopifyDomain", "url", "name"):
            if key in value:
                found = _domain_of(value[key])
                if found:
                    return found
        return None
    if not isinstance(value, str) or not value:
        return None

    text = value.strip()
    host = urlparse(text if "://" in text else f"https://{text}").netloc or text
    # removeprefix et non lstrip: lstrip retire un ensemble de caracteres, donc
    # "wwf.example" deviendrait "f.example".
    host = host.split("@")[-1].split(":")[0].lower().removeprefix("www.")

    if not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", host):
        return None
    # `boutique.myshopify.com` est un vrai marchand mais pas son domaine public;
    # on le garde, il reste interrogeable en direct.
    if host in _INFRA_DOMAINS:
        return None
    return host


def _price_of(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, dict):
        for key in ("amount", "value", "price"):
            if key in value:
                return _price_of(value[key])
        return None
    if isinstance(value, str):
        cleaned = re.sub(r"[^\d.,]", "", value).replace(",", ".")
        try:
            return float(cleaned)
        except ValueError:
            return None
    return None


def find_hits(blob: Any) -> list[ShopHit]:
    """Repere les offres par leur forme: un prix et un rattachement boutique."""
    hits: list[ShopHit] = []
    for path, node in walk(blob):
        keys = {_norm(k): k for k in node}

        price_key = next((keys[k] for k in keys if k in PRICE_KEYS), None)
        shop_key = next((keys[k] for k in keys if k in SHOP_KEYS), None)
        if not price_key or not shop_key:
            continue

        domain = _domain_of(node.get(shop_key))
        price = _price_of(node.get(price_key))
        if domain is None and price is None:
            continue

        title_key = next((keys[k] for k in keys if k in TITLE_KEYS), None)
        url_key = next((keys[k] for k in keys if k in URL_KEYS), None)
        avail_key = next((keys[k] for k in keys if k in AVAILABILITY_KEYS), None)

        raw_available = node.get(avail_key) if avail_key else None
        hits.append(
            ShopHit(
                path=path,
                domain=domain,
                title=node.get(title_key) if title_key else None,
                price=price,
                url=node.get(url_key) if url_key else None,
                size=_size_of(node, keys),
                available=bool(raw_available) if isinstance(raw_available, bool) else None,
            )
        )
    return hits


def _size_of(node: dict, keys: dict[str, str]) -> str | None:
    for candidate in ("size", "variantvalue", "optionvalue", "variant"):
        if candidate in keys:
            value = node.get(keys[candidate])
            if isinstance(value, str):
                return value
    return None


@dataclass
class ShopDiscovery:
    """Transforme des resultats de recherche en marchands a sonder.

    La sortie n'est pas un registre: ce sont des domaines candidats, qui passent
    ensuite par `connectors.discovery.probe` comme n'importe quel autre.
    """

    brand: str = ""
    category: Category = Category.UNKNOWN

    def domains(self, hits: list[ShopHit]) -> dict[str, int]:
        """Domaines vus, par frequence decroissante."""
        counts: dict[str, int] = {}
        for hit in hits:
            if hit.domain:
                counts[hit.domain] = counts.get(hit.domain, 0) + 1
        return dict(sorted(counts.items(), key=lambda item: -item[1]))

    def candidates(self, hits: list[ShopHit], known: set[str] | None = None) -> list[dict]:
        """Nouveaux domaines, prets a etre ajoutes au fichier de candidats."""
        known = known or set()
        return [
            {"domain": domain, "country": "??", "name": domain.split(".")[0]}
            for domain in self.domains(hits)
            if domain not in known
        ]

    def offers(self, hits: list[ShopHit]) -> list[RetailOffer]:
        """Offres exploitables. Sans taille, une ligne n'est pas une offre.

        La decision se prenant taille par taille, un resultat agrege sans grille de
        tailles ne sert qu'a la decouverte, jamais a l'achat.
        """
        offers = []
        for hit in hits:
            if not hit.domain or not hit.size or hit.price is None:
                continue
            offers.append(
                RetailOffer(
                    merchant=hit.domain,
                    raw_size=hit.size,
                    price=hit.price,
                    brand=self.brand or None,
                    title=hit.title,
                    url=hit.url,
                    description=hit.title,
                    category=self.category,
                    in_stock=bool(hit.available),
                )
            )
        return offers


@dataclass
class CoverageReport:
    """Ce que Shop rend reellement, pour une reference donnee.

    Sert a decider si la piste vaut l'investissement, avec des chiffres plutot
    qu'une intuition sur l'adoption du canal.
    """

    style_code: str
    hits: int = 0
    domains: int = 0
    with_size: int = 0
    with_availability: int = 0
    sample_domains: list[str] = field(default_factory=list)

    @property
    def usable_for_buying(self) -> bool:
        """Utilisable pour decider d'un achat, et pas seulement pour decouvrir."""
        return self.with_size > 0 and self.with_availability > 0

    def render(self) -> str:
        lines = [
            f"{self.style_code}: {self.hits} resultats, {self.domains} marchands",
            f"  avec taille        : {self.with_size}",
            f"  avec disponibilite : {self.with_availability}",
        ]
        if self.sample_domains:
            lines.append("  domaines : " + ", ".join(self.sample_domains[:8]))
        if not self.domains:
            lines.append(
                "  aucun marchand: soit la reference n'est pas dans le canal Shop, "
                "soit les cles ont change (voir PRICE_KEYS / SHOP_KEYS)"
            )
        elif not self.usable_for_buying:
            lines.append(
                "  pas de grille de tailles: utilisable pour DECOUVRIR des marchands, "
                "pas pour decider d'un achat. Crawler ces domaines en direct."
            )
        return "\n".join(lines)


def _as_blobs(payload: str | Any) -> list[Any]:
    if not isinstance(payload, str):
        return [payload]
    try:
        return [json.loads(payload)]
    except json.JSONDecodeError:
        return extract_embedded_json(payload)


def analyze(html_or_json: str | Any, style_code: str) -> tuple[list[ShopHit], CoverageReport]:
    """Extrait les offres d'une reponse et mesure ce qu'elle contient reellement.

    Accepte indifferemment une reponse JSON brute (onglet reseau), une page HTML
    avec JSON embarque, ou un objet deja decode: on ne sait pas d'avance sous quelle
    forme la reponse aura ete sauvegardee.
    """
    blobs = _as_blobs(html_or_json)
    hits = [hit for blob in blobs for hit in find_hits(blob)]

    discovery = ShopDiscovery()
    domains = discovery.domains(hits)
    report = CoverageReport(
        style_code=style_code,
        hits=len(hits),
        domains=len(domains),
        with_size=sum(1 for h in hits if h.size),
        with_availability=sum(1 for h in hits if h.available is not None),
        sample_domains=list(domains),
    )
    return hits, report


def looks_like_the_right_product(hit: ShopHit, style_code: str, brand: str | None = None) -> bool:
    """Verifie qu'un resultat correspond bien a la reference cherchee.

    Un moteur de recherche rend des approchants. Sans ce filtre on rattacherait le
    prix d'un coloris voisin a la cotation d'un autre - l'erreur exacte que le
    resolveur passe son temps a eviter ailleurs.
    """
    haystack = " ".join(filter(None, [hit.title, hit.url]))
    found = styles.extract(haystack, brand)
    return any(code.value == style_code for code in found)
