"""Normalisation des pointures.

La regle centrale de ce module: les conversions de pointures ne sont PAS bijectives.
Chez Nike, UK 6 correspond a la fois a US 6.5 et US 7. Une taille EU sans genre connu
correspond a une pointure homme ET a une pointure femme differentes.

Toute ambiguite est renvoyee telle quelle (`Status.AMBIGUOUS`) et jamais tranchee par
defaut: un mauvais appariement de taille coute le prix d'une paire, une ambiguite
signalee ne coute qu'un candidat ecarte.
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field
from enum import Enum
from functools import lru_cache
from pathlib import Path

_CHARTS_PATH = Path(__file__).parent / "data" / "size_charts.json"

# Tolerance de comparaison des flottants: adidas exprime ses tailles EU en tiers
# (44 2/3 -> 44.666...) et la table les stocke arrondies a 44.67.
_EPS = 0.05


class SizeSystem(str, Enum):
    US = "US"
    UK = "UK"
    EU = "EU"
    UNKNOWN = "UNKNOWN"


class Category(str, Enum):
    MEN = "men"
    WOMEN = "women"
    GS = "gs"
    PS = "ps"
    TD = "td"
    UNKNOWN = "unknown"


class Status(str, Enum):
    OK = "ok"
    AMBIGUOUS = "ambiguous"
    UNRESOLVED = "unresolved"


@dataclass(frozen=True)
class CanonicalSize:
    """Identite de taille utilisee partout en interne: (categorie, pointure US)."""

    category: Category
    us: float

    @property
    def key(self) -> str:
        return f"{self.category.value}:{self.us:g}"

    def __str__(self) -> str:
        return self.key


@dataclass(frozen=True)
class RawSize:
    """Resultat du parsing d'une chaine de taille marchand, avant conversion."""

    system: SizeSystem
    value: float
    category_hint: Category = Category.UNKNOWN
    display: str = ""


@dataclass(frozen=True)
class SizeResolution:
    status: Status
    size: CanonicalSize | None = None
    candidates: tuple[CanonicalSize, ...] = ()
    reason: str = ""

    @property
    def ok(self) -> bool:
        return self.status is Status.OK


# --- parsing ---------------------------------------------------------------

_FRACTIONS = {
    "½": 0.5,
    "⅓": 1 / 3,
    "⅔": 2 / 3,
    "¼": 0.25,
    "¾": 0.75,
}

_SYSTEM_TOKENS = {
    "US": SizeSystem.US,
    "USA": SizeSystem.US,
    "UK": SizeSystem.UK,
    "GB": SizeSystem.UK,
    "EU": SizeSystem.EU,
    "EUR": SizeSystem.EU,
    "FR": SizeSystem.EU,
    "CE": SizeSystem.EU,
}

_CATEGORY_TOKENS = {
    "M": Category.MEN,
    "MEN": Category.MEN,
    "MENS": Category.MEN,
    "HOMME": Category.MEN,
    "W": Category.WOMEN,
    "WMNS": Category.WOMEN,
    "WOMEN": Category.WOMEN,
    "WOMENS": Category.WOMEN,
    "FEMME": Category.WOMEN,
    "GS": Category.GS,
    "Y": Category.GS,
    "JUNIOR": Category.GS,
    "PS": Category.PS,
    "TD": Category.TD,
}

_NOISE = re.compile(
    r"\b(taille|size|pointure|t\.?|sz|shoe)\b",
    re.IGNORECASE,
)


def _strip_accents(text: str) -> str:
    return "".join(
        ch for ch in unicodedata.normalize("NFD", text) if unicodedata.category(ch) != "Mn"
    )


def _expand_fractions(text: str) -> str:
    for glyph, value in _FRACTIONS.items():
        text = text.replace(glyph, f" {value:.4f}")
    # "44 2/3" -> "44 0.6667"
    return re.sub(
        r"(?<=\d)\s+(\d)/(\d)",
        lambda m: f" {int(m.group(1)) / int(m.group(2)):.4f}",
        text,
    )


def parse_size(raw: str, default_system: SizeSystem = SizeSystem.UNKNOWN) -> RawSize | None:
    """Parse une chaine de taille marchand ("EU 42", "44 2/3", "9.5Y", "UK 8,5").

    `default_system` vient de la config marchand (une boutique FR liste en EU). Il ne
    sert qu'a lever l'ambiguite d'un nombre nu; un systeme explicite dans la chaine
    l'emporte toujours.

    Renvoie None si aucune pointure n'est identifiable.
    """
    if not raw:
        return None

    text = _expand_fractions(_strip_accents(str(raw)).upper())
    text = _NOISE.sub(" ", text)
    text = text.replace(",", ".")

    system = SizeSystem.UNKNOWN
    category = Category.UNKNOWN

    for token in re.findall(r"[A-Z]+", text):
        if token in _SYSTEM_TOKENS and system is SizeSystem.UNKNOWN:
            system = _SYSTEM_TOKENS[token]
        elif token in _CATEGORY_TOKENS and category is Category.UNKNOWN:
            category = _CATEGORY_TOKENS[token]

    # "9.5Y" / "5Y": suffixe youth colle au nombre, toujours exprime en US.
    if re.search(r"\d\s*Y\b", text):
        category = Category.GS
        system = SizeSystem.US

    numbers = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", text)]
    if not numbers:
        return None

    # "44 0.6667" (issu de "44 2/3") -> 44.6667
    value = numbers[0]
    if len(numbers) > 1 and 0 < numbers[1] < 1:
        value += numbers[1]

    if system is SizeSystem.UNKNOWN:
        # Une pointure >= 34 ne peut etre qu'europeenne; en dessous, US et UK se
        # recouvrent entierement et seul le systeme declare du marchand tranche.
        system = SizeSystem.EU if value >= 34 else default_system

    return RawSize(system=system, value=value, category_hint=category, display=str(raw).strip())


# --- tables ----------------------------------------------------------------


@dataclass
class SizeChart:
    brand: str
    rows: dict[Category, list[dict[str, float]]] = field(default_factory=dict)

    def lookup(self, system: SizeSystem, value: float, category: Category) -> list[CanonicalSize]:
        """Toutes les pointures US compatibles avec (systeme, valeur) dans une categorie."""
        rows = self.rows.get(category)
        if not rows:
            return []
        column = system.value.lower()
        return [
            CanonicalSize(category=category, us=row["us"])
            for row in rows
            if column in row and abs(row[column] - value) < _EPS
        ]

    @property
    def categories(self) -> list[Category]:
        return list(self.rows)


@lru_cache(maxsize=1)
def _load_charts() -> tuple[dict[str, SizeChart], dict[str, str]]:
    data = json.loads(_CHARTS_PATH.read_text(encoding="utf-8"))
    charts: dict[str, SizeChart] = {}
    aliases: dict[str, str] = {}
    for brand, payload in data.items():
        if brand.startswith("_"):
            continue
        rows = {
            Category(key): value
            for key, value in payload.items()
            if key != "aliases"
        }
        charts[brand] = SizeChart(brand=brand, rows=rows)
        for alias in payload.get("aliases", [brand]):
            aliases[alias.lower()] = brand
    return charts, aliases


def chart_for(brand: str) -> SizeChart | None:
    """Retrouve la charte d'une marque a partir d'un libelle marchand libre."""
    if not brand:
        return None
    charts, aliases = _load_charts()
    needle = _strip_accents(brand).lower().strip()
    if needle in aliases:
        return charts[aliases[needle]]
    # "Nike Air Max 90" -> nike. On prend l'alias le plus long pour que
    # "new balance" l'emporte sur une eventuelle sous-chaine plus courte.
    matches = sorted((a for a in aliases if a in needle), key=len, reverse=True)
    return charts[aliases[matches[0]]] if matches else None


def supported_brands() -> list[str]:
    return sorted(_load_charts()[0])


# --- conversion ------------------------------------------------------------


def to_canonical(
    raw: RawSize,
    brand: str,
    category: Category = Category.UNKNOWN,
) -> SizeResolution:
    """Convertit une taille marchand en `CanonicalSize`.

    `category` vient de la fiche produit (rayon homme/femme/enfant). Quand elle est
    inconnue, la conversion est tentee sur toutes les categories de la charte et
    renvoie AMBIGUOUS des que plusieurs correspondent - une EU 40 vaut US 7 homme
    ou US 8.5 femme, deux marches differents.
    """
    chart = chart_for(brand)
    if chart is None:
        return SizeResolution(Status.UNRESOLVED, reason=f"marque inconnue: {brand!r}")

    if raw.system is SizeSystem.UNKNOWN:
        return SizeResolution(
            Status.UNRESOLVED,
            reason=f"systeme de taille indetermine pour {raw.display!r} (US ou UK)",
        )

    # Un indice porte par la chaine elle-meme ("WMNS 8") complete la fiche produit,
    # mais ne la contredit jamais.
    if category is Category.UNKNOWN:
        category = raw.category_hint

    categories = [category] if category is not Category.UNKNOWN else chart.categories

    if raw.system is SizeSystem.US and category is not Category.UNKNOWN:
        # Une taille US declaree dans une categorie connue est deja canonique.
        return SizeResolution(Status.OK, size=CanonicalSize(category=category, us=raw.value))

    candidates: list[CanonicalSize] = []
    for cat in categories:
        candidates.extend(chart.lookup(raw.system, raw.value, cat))

    unique = tuple(dict.fromkeys(candidates))
    if not unique:
        return SizeResolution(
            Status.UNRESOLVED,
            reason=f"{raw.system.value} {raw.value:g} absent de la charte {chart.brand}",
        )
    if len(unique) > 1:
        listed = ", ".join(c.key for c in unique)
        return SizeResolution(
            Status.AMBIGUOUS,
            candidates=unique,
            reason=f"{raw.system.value} {raw.value:g} ({chart.brand}) correspond a {listed}",
        )
    return SizeResolution(Status.OK, size=unique[0], candidates=unique)


def resolve(
    raw_size: str,
    brand: str,
    category: Category = Category.UNKNOWN,
    default_system: SizeSystem = SizeSystem.UNKNOWN,
) -> SizeResolution:
    """Chaine complete: chaine marchand brute -> `CanonicalSize`."""
    parsed = parse_size(raw_size, default_system=default_system)
    if parsed is None:
        return SizeResolution(Status.UNRESOLVED, reason=f"taille illisible: {raw_size!r}")
    return to_canonical(parsed, brand, category)
