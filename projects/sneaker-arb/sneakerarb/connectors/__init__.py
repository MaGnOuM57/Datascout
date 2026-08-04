"""Connecteurs marchands.

Ordre de construction volontaire: Shopify et SFCC d'abord. Ces plateformes exposent
le stock par variante en JSON sans anti-bot serieux, et c'est chez les boutiques
moyennes qui les utilisent que traine le vieux stock solde. Les sites sous Datadome
viennent plus tard, via fournisseur - leur inventaire est le moins interessant pour
cette strategie.
"""

from .base import Connector, CrawlStats, FetchError, Fetcher, MerchantConfig
from .categories import detect_category
from .http import BudgetExhausted, CrawlBudget, FixtureFetcher, HttpFetcher
from .sfcc import SFCCConnector, sfcc
from .shopify import ShopifyConnector, shopify

__all__ = [
    "BudgetExhausted",
    "Connector",
    "CrawlBudget",
    "CrawlStats",
    "FetchError",
    "Fetcher",
    "FixtureFetcher",
    "HttpFetcher",
    "MerchantConfig",
    "SFCCConnector",
    "ShopifyConnector",
    "detect_category",
    "sfcc",
    "shopify",
]


def build(config: MerchantConfig, fetcher: Fetcher) -> Connector:
    """Instancie le connecteur correspondant au `platform_type` du marchand."""
    connectors = {"shopify": ShopifyConnector, "sfcc": SFCCConnector}
    try:
        return connectors[config.platform_type](config, fetcher)
    except KeyError:
        raise ValueError(
            f"{config.name}: platform_type inconnu {config.platform_type!r} "
            f"(disponibles: {', '.join(sorted(connectors))})"
        ) from None
