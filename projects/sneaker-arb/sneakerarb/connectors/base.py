"""Contrat commun aux connecteurs marchands.

Un connecteur transforme le catalogue d'un marchand en `RetailOffer` par variante.
Il ne resout rien et ne decide rien: l'appariement reste au resolveur, qui sait
refuser. Un connecteur qui devine une taille pour "faire du volume" injecte des
faux positifs que plus rien en aval ne rattrape.

L'acces reseau passe par un `Fetcher` injecte: en test on branche des fixtures, ce
qui evite de dependre d'un site tiers pour valider un parseur.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterator, Protocol, runtime_checkable

from ..resolver import RetailOffer
from ..sizes import Category, SizeSystem


class FetchError(RuntimeError):
    """Echec de recuperation d'une URL (reseau, HTTP, JSON invalide)."""


@runtime_checkable
class Fetcher(Protocol):
    def get_json(self, url: str) -> dict | list:
        """Recupere une URL et renvoie son JSON decode. Leve `FetchError` sinon."""


@dataclass(frozen=True)
class MerchantConfig:
    """Tout ce qu'un connecteur doit savoir d'un marchand.

    `size_system` et `return_window_days` ne sont pas cosmetiques: le premier leve
    l'ambiguite des tailles en nombre nu (une boutique UK liste en UK), le second
    entre directement dans le scoring puisqu'il fixe la duree de l'option de retour.
    """

    name: str
    base_url: str
    platform_type: str  # shopify | sfcc
    country: str = "FR"
    currency: str = "EUR"
    size_system: SizeSystem = SizeSystem.EU
    return_window_days: int = 14
    return_shipping_cost: float = 6.0
    shipping_cost: float = 0.0
    free_shipping_above: float | None = None
    # Attributs de collection/categorie a parcourir. Vide = tout le catalogue.
    collections: tuple[str, ...] = ()
    # Rayon par defaut quand la fiche ne le precise pas. UNKNOWN est le choix sur:
    # il force le resolveur a ecarter plutot qu'a supposer homme.
    default_category: Category = Category.UNKNOWN
    # Site SFCC (segment /s/<site>/ des URLs OCAPI).
    site_id: str = ""

    def landed_shipping(self, order_total: float) -> float:
        if self.free_shipping_above is not None and order_total >= self.free_shipping_above:
            return 0.0
        return self.shipping_cost


@dataclass
class CrawlStats:
    """Compteurs d'un passage. Le taux de rejet par motif est la metrique de sante
    d'un connecteur: une hausse soudaine signale que la fiche produit a change."""

    products: int = 0
    offers: int = 0
    requests: int = 0
    skipped: dict[str, int] = field(default_factory=dict)

    def skip(self, reason: str) -> None:
        self.skipped[reason] = self.skipped.get(reason, 0) + 1


class Connector:
    """Base des connecteurs marchands."""

    platform_type = "base"

    def __init__(self, config: MerchantConfig, fetcher: Fetcher):
        if config.platform_type != self.platform_type:
            raise ValueError(
                f"{type(self).__name__} attend platform_type={self.platform_type!r}, "
                f"recu {config.platform_type!r}"
            )
        self.config = config
        self.fetcher = fetcher
        self.stats = CrawlStats()

    def iter_offers(self) -> Iterator[RetailOffer]:
        raise NotImplementedError

    def crawl(self) -> list[RetailOffer]:
        return list(self.iter_offers())

    # -- utilitaires partages ------------------------------------------------

    def _url(self, path: str) -> str:
        return f"{self.config.base_url.rstrip('/')}/{path.lstrip('/')}"

    @staticmethod
    def _to_float(value) -> float | None:
        if value is None or value == "":
            return None
        try:
            return float(str(value).replace(",", "."))
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _discount_pct(price: float | None, was: float | None) -> float:
        """Remise constatee. Sert de signal, jamais de critere: une paire soldee
        chez douze marchands est un piege, pas une opportunite."""
        if not price or not was or was <= 0 or price >= was:
            return 0.0
        return round((was - price) / was, 4)
