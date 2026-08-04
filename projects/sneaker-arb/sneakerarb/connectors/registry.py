"""Registre marchands: chargement, filtrage, etat de completude.

Le registre est un fichier de donnees, pas du code: il change plus vite que le
programme et doit rester relisible par un humain qui verifie une duree de retour.

Un marchand n'entre en production que s'il est **exploitable**: plateforme
identifiee, systeme de taille verifie. Un marchand dont le systeme de taille est
incertain est charge mais exclu du crawl - une boutique UK lue en EU decale toutes
les pointures et produit des achats faux, silencieusement.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from ..sizes import Category, SizeSystem
from .base import MerchantConfig
from .discovery import EU_MINIMUM_RETURN_DAYS

CANDIDATES_PATH = Path(__file__).parent.parent / "data" / "eu_candidates.json"


@dataclass(frozen=True)
class RegistryEntry:
    config: MerchantConfig
    return_window_verified: bool = False
    size_system_verified: bool = False

    @property
    def crawlable(self) -> bool:
        """Pret pour un passage de crawl."""
        return (
            self.size_system_verified
            and self.config.size_system is not SizeSystem.UNKNOWN
            and (self.config.platform_type != "sfcc" or bool(self.config.site_id))
        )

    @property
    def todo(self) -> list[str]:
        """Ce qu'il reste a faire a la main sur cette fiche."""
        missing = []
        if not self.size_system_verified or self.config.size_system is SizeSystem.UNKNOWN:
            missing.append("systeme de taille a verifier")
        if not self.return_window_verified:
            missing.append(
                f"duree de retractation a relever dans les CGV "
                f"(actuellement {self.config.return_window_days} j, minimum legal)"
            )
        if self.config.platform_type == "sfcc" and not self.config.site_id:
            missing.append("site_id SFCC introuvable")
        return missing


def load(path: str | Path) -> list[RegistryEntry]:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    return [_entry(item) for item in payload.get("merchants", [])]


def _entry(item: dict) -> RegistryEntry:
    return RegistryEntry(
        config=MerchantConfig(
            name=item["name"],
            base_url=item["base_url"],
            platform_type=item["platform_type"],
            country=item.get("country", "??"),
            currency=item.get("currency", "EUR"),
            size_system=SizeSystem(item.get("size_system", "UNKNOWN")),
            return_window_days=int(item.get("return_window_days", EU_MINIMUM_RETURN_DAYS)),
            return_shipping_cost=float(item.get("return_shipping_cost", 6.0)),
            shipping_cost=float(item.get("shipping_cost", 0.0)),
            free_shipping_above=item.get("free_shipping_above"),
            collections=tuple(item.get("collections", ())),
            default_category=Category(item.get("default_category", "unknown")),
            site_id=item.get("site_id", ""),
        ),
        return_window_verified=bool(item.get("return_window_verified", False)),
        size_system_verified=bool(item.get("size_system_verified", False)),
    )


def crawlable(entries: list[RegistryEntry]) -> list[MerchantConfig]:
    return [entry.config for entry in entries if entry.crawlable]


def pending(entries: list[RegistryEntry]) -> list[RegistryEntry]:
    return [entry for entry in entries if not entry.crawlable or entry.todo]


def load_candidates(path: str | Path | None = None) -> Iterator[dict]:
    """Candidats a sonder. Ce ne sont pas des marchands, seulement des domaines."""
    payload = json.loads(Path(path or CANDIDATES_PATH).read_text(encoding="utf-8"))
    yield from payload.get("candidates", [])


def report(entries: list[RegistryEntry]) -> str:
    ready = crawlable(entries)
    lines = [
        f"{len(entries)} marchands enregistres, {len(ready)} exploitables",
        "",
    ]

    by_country: dict[str, int] = {}
    windows_verified = 0
    for entry in entries:
        by_country[entry.config.country] = by_country.get(entry.config.country, 0) + 1
        if entry.return_window_verified:
            windows_verified += 1

    lines.append(
        "  pays : "
        + ", ".join(f"{country} {count}" for country, count in sorted(by_country.items()))
    )
    lines.append(
        f"  durees de retractation verifiees : {windows_verified}/{len(entries)}"
    )
    if windows_verified < len(entries):
        lines.append(
            "  (les non verifiees restent a 14 j, ce qui sous-estime p(vente) donc "
            "l'esperance: on manque des trades, on n'en prend pas de mauvais)"
        )

    blocked = pending(entries)
    if blocked:
        lines.append("")
        lines.append("A completer:")
        for entry in blocked:
            lines.append(f"  {entry.config.name:<20} {' · '.join(entry.todo)}")
    return "\n".join(lines)
