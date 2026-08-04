"""Detection du rayon (homme / femme / enfant) depuis une fiche marchand.

C'est un des deux pieges qui coutent le prix d'une paire a chaque occurrence: une
paire grade-school apparie a la variante homme, et on achete du 38 enfant en le
valorisant comme du 38 adulte.

La detection est donc conservatrice: au moindre signal contradictoire ou en
l'absence de signal, on renvoie UNKNOWN et le resolveur ecarte la fiche.
"""

from __future__ import annotations

import re
import unicodedata

from ..sizes import Category

_MARKERS: dict[Category, tuple[str, ...]] = {
    Category.WOMEN: (
        "femme", "femmes", "women", "womens", "woman", "wmns", "w's", "damen",
        "donna", "mujer", "feminin",
    ),
    Category.MEN: (
        "homme", "hommes", "men", "mens", "man", "herren", "uomo", "hombre",
        "masculin",
    ),
    Category.GS: (
        "grade school", "grade-school", "junior", "enfant", "enfants", "kids",
        "kid", "youth", "gs", "garcon", "fille", "bambino", "nino",
    ),
    Category.PS: ("preschool", "pre-school", "ps", "petite enfance", "maternelle"),
    Category.TD: ("toddler", "td", "bebe", "baby", "creche"),
}


def _normalize(text: str) -> str:
    text = unicodedata.normalize("NFD", text.lower())
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Mn")
    return f" {re.sub(r'[^a-z0-9]+', ' ', text).strip()} "


def detect_category(*fields: str | None, default: Category = Category.UNKNOWN) -> Category:
    """Rayon deduit du titre, du type produit et des tags.

    Renvoie `default` si aucun marqueur n'est trouve, et UNKNOWN si plusieurs
    rayons incompatibles sont detectes - "Nike Air Force 1 homme femme enfant" est
    une fiche de categorie, pas un produit.
    """
    haystack = _normalize(" ".join(f for f in fields if f))

    found = {
        category
        for category, markers in _MARKERS.items()
        if any(f" {marker} " in haystack for marker in markers)
    }

    if not found:
        return default
    if len(found) > 1:
        # Les rayons enfants sont hierarchiques chez la plupart des marchands
        # ("Enfant > Junior"): PS et TD priment sur GS, qui prime sur le reste.
        for narrow in (Category.TD, Category.PS):
            if narrow in found:
                return narrow
        if found == {Category.GS, Category.MEN} or found == {Category.GS, Category.WOMEN}:
            return Category.GS
        return Category.UNKNOWN
    return found.pop()
