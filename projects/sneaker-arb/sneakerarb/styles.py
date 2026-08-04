"""Extraction et normalisation des style codes.

Le style code (Nike FD1437-100, adidas GY7386, New Balance M990GL6) est le seul
identifiant qui designe sans ambiguite un modele ET son coloris. Les libelles
marchands, eux, sont libres: "Air Max 1 '86 OG Big Bubble" chez l'un, "Nike Air
Max 1 86 OG" chez l'autre.

Regle du pipeline: pas de style code -> pas d'appariement. Un faux positif efface
quatre bons trades, une ligne ecartee ne coute rien.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum

# Confiance minimale pour qu'un code soit exploitable en aval.
MIN_CONFIDENCE = 0.6


class Source(str, Enum):
    """Provenance du code, par ordre de fiabilite decroissante."""

    FIELD = "field"  # champ sku/mpn/gtin structure (JSON-LD, API storefront)
    URL = "url"
    TITLE = "title"
    TEXT = "text"  # description libre: le plus bruite


_SOURCE_CONFIDENCE = {
    Source.FIELD: 1.0,
    Source.URL: 0.8,
    Source.TITLE: 0.7,
    Source.TEXT: 0.45,
}


@dataclass(frozen=True)
class StyleCode:
    value: str
    brand: str
    source: Source
    confidence: float

    @property
    def usable(self) -> bool:
        return self.confidence >= MIN_CONFIDENCE

    def __str__(self) -> str:
        return self.value


# --- motifs par marque -----------------------------------------------------
#
# `complete` doit matcher le code entier, coloris compris. `partial` reconnait
# les codes tronques, qu'on refuse explicitement plutot que de les completer.

_PATTERNS: dict[str, dict[str, re.Pattern[str]]] = {
    "nike": {
        # FD1437-100, DZ5485-612 (moderne) et 315122-111 (legacy numerique)
        "complete": re.compile(r"\b((?:[A-Z]{2}\d{4}|\d{6})[-\s]?\d{3})\b"),
        "partial": re.compile(r"\b([A-Z]{2}\d{4})\b"),
    },
    "adidas": {
        # GY7386, IE7797 (moderne) et B75806 (legacy, 1 lettre + 5 chiffres)
        "complete": re.compile(r"\b([A-Z]{2}\d{4}|[A-Z]\d{5})\b"),
        "partial": re.compile(r"(?!)"),  # jamais: le code adidas est atomique
    },
    "new balance": {
        # M990GL6, U574LGVC, BB550PB1, ML610TAC
        "complete": re.compile(r"\b([A-Z]{1,3}\d{3,4}[A-Z]{1,4}\d{0,2})\b"),
        "partial": re.compile(r"(?!)"),
    },
    "asics": {
        # 1201A789-020, 1011B442-100
        "complete": re.compile(r"\b(\d{4}[A-Z]\d{3}[-\s]?\d{3})\b"),
        "partial": re.compile(r"\b(\d{4}[A-Z]\d{3})\b"),
    },
}

_BRAND_ALIASES = {
    "nike": "nike",
    "jordan": "nike",
    "air jordan": "nike",
    "jordan brand": "nike",
    "nike sb": "nike",
    "adidas": "adidas",
    "adidas originals": "adidas",
    "yeezy": "adidas",
    "new balance": "new balance",
    "nb": "new balance",
    "asics": "asics",
    "onitsuka tiger": "asics",
}


def brand_family(brand: str | None) -> str | None:
    """Ramene un libelle marchand libre a la famille de marque qui porte le motif."""
    if not brand:
        return None
    needle = brand.lower().strip()
    if needle in _BRAND_ALIASES:
        return _BRAND_ALIASES[needle]
    matches = sorted((a for a in _BRAND_ALIASES if a in needle), key=len, reverse=True)
    return _BRAND_ALIASES[matches[0]] if matches else None


def normalize(code: str, brand: str | None = None) -> str | None:
    """Met un code brut sous forme canonique, ou None s'il n'est pas valide.

    Nike sans coloris ("FD1437") est refuse: c'est le suffixe qui porte le coloris,
    donc la valeur marchande. Deux coloris du meme modele n'ont pas le meme prix.
    """
    if not code:
        return None

    cleaned = re.sub(r"[\s_/]+", "", str(code).upper())
    family = brand_family(brand)

    families = [family] if family else list(_PATTERNS)
    for fam in families:
        patterns = _PATTERNS[fam]
        # Le nettoyage a pu coller le tiret; on le retablit pour les marques
        # dont le code en comporte un.
        for candidate in _dash_variants(cleaned, fam):
            match = patterns["complete"].fullmatch(candidate)
            if match:
                return _canonical_form(match.group(1), fam)
    return None


def _dash_variants(cleaned: str, family: str) -> list[str]:
    if family in ("nike", "asics") and "-" not in cleaned and len(cleaned) > 3:
        return [cleaned, f"{cleaned[:-3]}-{cleaned[-3:]}"]
    return [cleaned]


def _canonical_form(code: str, family: str) -> str:
    code = re.sub(r"[\s]+", "", code.upper())
    if family in ("nike", "asics") and "-" not in code:
        code = f"{code[:-3]}-{code[-3:]}"
    return code


def is_truncated(code: str, brand: str | None = None) -> bool:
    """Vrai si le code est reconnaissable mais incomplet (Nike sans coloris)."""
    if normalize(code, brand) is not None:
        return False
    cleaned = re.sub(r"[\s_/-]+", "", str(code).upper())
    family = brand_family(brand)
    families = [family] if family else list(_PATTERNS)
    return any(_PATTERNS[fam]["partial"].fullmatch(cleaned) for fam in families)


def extract(text: str, brand: str | None = None, source: Source = Source.TEXT) -> list[StyleCode]:
    """Repere tous les style codes d'un texte libre, tries par confiance."""
    if not text:
        return []

    haystack = re.sub(r"[_/]+", " ", str(text).upper())
    family = brand_family(brand)
    families = [family] if family else list(_PATTERNS)

    found: dict[str, StyleCode] = {}
    for fam in families:
        for match in _PATTERNS[fam]["complete"].finditer(haystack):
            value = _canonical_form(match.group(1), fam)
            confidence = _SOURCE_CONFIDENCE[source]
            if family is None:
                # Sans marque declaree, un meme motif peut appartenir a plusieurs
                # familles (2 lettres + 4 chiffres = adidas complet ou Nike tronque).
                confidence *= 0.7
            if value not in found or found[value].confidence < confidence:
                found[value] = StyleCode(value, fam, source, round(confidence, 3))

    return sorted(found.values(), key=lambda c: -c.confidence)


def extract_from_offer(
    *,
    sku: str | None = None,
    mpn: str | None = None,
    url: str | None = None,
    title: str | None = None,
    description: str | None = None,
    brand: str | None = None,
) -> StyleCode | None:
    """Meilleur style code d'une fiche produit marchand, champs structures d'abord.

    Renvoie None si rien d'exploitable n'est trouve: la fiche est alors ecartee du
    pipeline plutot qu'appariee au jugé.
    """
    for value, source in ((sku, Source.FIELD), (mpn, Source.FIELD)):
        if not value:
            continue
        normalized = normalize(value, brand)
        if normalized:
            family = brand_family(brand) or _family_of(normalized)
            return StyleCode(normalized, family or "unknown", source, _SOURCE_CONFIDENCE[source])

    for value, source in (
        (url, Source.URL),
        (title, Source.TITLE),
        (description, Source.TEXT),
    ):
        if not value:
            continue
        candidates = [c for c in extract(value, brand, source) if c.usable]
        if len(candidates) == 1:
            return candidates[0]
        # Plusieurs codes dans le meme champ (fiche multi-produits, bloc "articles
        # similaires"): rien ne dit lequel est le bon, on n'en choisit aucun.

    return None


def _family_of(normalized: str) -> str | None:
    for fam, patterns in _PATTERNS.items():
        if patterns["complete"].fullmatch(normalized):
            return fam
    return None
