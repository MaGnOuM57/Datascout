"""Collecte de l'historique de ventes depuis une fiche produit StockX.

Solution d'attente, le temps que la cle API soit delivree. A lire avant usage:

- StockX interdit le scraping dans ses conditions. Le risque n'est pas theorique:
  une collecte reperee peut faire refuser la demande d'API et toucher le compte
  vendeur, qui est l'actif principal de l'operation. A faire tourner depuis une IP
  residentielle, en volume faible, et a jeter des que la cle arrive.
- Ce module n'a **jamais** ete execute contre le site reel: l'environnement de
  developpement n'y a pas acces. La structure exacte de la page n'est donc pas
  verifiee.

D'ou le parti pris: aucun chemin JSON en dur. Les enregistrements sont reperes par
leur FORME - un objet qui porte un montant, une date et une taille est une vente,
ou qu'il se trouve dans l'arbre. Un chemin devine casse au premier remaniement du
site; une heuristique de forme survit, et `calibrate()` montre ce qui a ete trouve
et ou, pour lever les derniers doutes en une commande.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Iterator

from ..connectors.base import FetchError
from ..sales import SalesHistory, build_history
from ..sizes import Category, SizeSystem, resolve as resolve_size

# Un objet est une vente s'il porte au moins une cle de chaque famille.
AMOUNT_KEYS = {
    "amount", "localamount", "saleprice", "price", "salepriceamount",
    "lastsale", "lastsaleprice", "amountusd",
}
DATE_KEYS = {
    "createdat", "soldat", "date", "datetime", "timestamp", "saledate",
    "createdate", "occurredat",
}
SIZE_KEYS = {
    "shoesize", "size", "variantvalue", "sizevalue", "productsize", "variant",
}

_NEXT_DATA = re.compile(
    r'<script[^>]+id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.DOTALL | re.IGNORECASE
)
_JSON_SCRIPTS = re.compile(
    r'<script[^>]+type="application/(?:ld\+)?json"[^>]*>(.*?)</script>',
    re.DOTALL | re.IGNORECASE,
)
_APOLLO_STATE = re.compile(
    r'window\.__(?:APOLLO_STATE|INITIAL_STATE)__\s*=\s*(\{.*?\});', re.DOTALL
)


def extract_embedded_json(html: str) -> list[Any]:
    """Tous les blocs JSON embarques dans la page, du plus probable au moins.

    Le meme bloc peut satisfaire plusieurs motifs - le tag `__NEXT_DATA__` porte
    aussi `type="application/json"`. On dedoublonne sur le texte brut, sans quoi
    chaque vente serait comptee deux fois et tous les volumes seraient faux.
    """
    blobs: list[Any] = []
    seen: set[str] = set()
    for pattern in (_NEXT_DATA, _APOLLO_STATE, _JSON_SCRIPTS):
        for match in pattern.finditer(html or ""):
            raw = match.group(1).strip()
            if raw in seen:
                continue
            seen.add(raw)
            try:
                blobs.append(json.loads(raw))
            except json.JSONDecodeError:
                continue
    return blobs


def _norm(key: str) -> str:
    return re.sub(r"[^a-z]", "", str(key).lower())


def walk(node: Any, path: str = "$") -> Iterator[tuple[str, dict]]:
    """Parcourt recursivement l'arbre et rend chaque dict avec son chemin."""
    if isinstance(node, dict):
        yield path, node
        for key, value in node.items():
            yield from walk(value, f"{path}.{key}")
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from walk(value, f"{path}[{index}]")


@dataclass(frozen=True)
class RawSale:
    path: str
    amount: float
    sold_at: str
    size: str | None


def find_sale_records(blob: Any) -> list[RawSale]:
    """Repere les ventes par leur forme, sans presumer de leur emplacement."""
    found: list[RawSale] = []
    for path, node in walk(blob):
        keys = {_norm(k): k for k in node}
        amount_key = next((keys[k] for k in keys if k in AMOUNT_KEYS), None)
        date_key = next((keys[k] for k in keys if k in DATE_KEYS), None)
        if not amount_key or not date_key:
            continue

        amount = _as_float(node.get(amount_key))
        sold_at = node.get(date_key)
        if amount is None or not isinstance(sold_at, (str, int, float)):
            continue

        size_key = next((keys[k] for k in keys if k in SIZE_KEYS), None)
        size = node.get(size_key) if size_key else None
        found.append(
            RawSale(
                path=path,
                amount=amount,
                sold_at=str(sold_at),
                size=str(size) if size is not None else None,
            )
        )
    return found


def _as_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        cleaned = re.sub(r"[^\d.,-]", "", value).replace(",", ".")
        try:
            return float(cleaned)
        except ValueError:
            return None
    if isinstance(value, dict):
        # Montants encapsules: {"amount": 210, "currency": "EUR"}
        for key in ("amount", "value", "localAmount"):
            if key in value:
                return _as_float(value[key])
    return None


STYLE_KEYS = {"styleid", "stylecode", "sku", "productid", "manufacturersku", "modelnumber"}


def find_style_code(blob: Any, brand: str | None = None) -> str | None:
    """Repere le style code dans la page plutot que de le faire saisir a la main.

    Une saisie manuelle est une source d'erreur silencieuse: un mauvais code
    rattache un historique de ventes a la mauvaise paire. La valeur trouvee est
    validee par le normaliseur, donc une chaine qui ressemble a un code sans en
    etre un est rejetee.
    """
    from .. import styles

    counts: dict[str, int] = {}
    for _, node in walk(blob):
        for key, value in node.items():
            if _norm(key) not in STYLE_KEYS or not isinstance(value, str):
                continue
            normalized = styles.normalize(value, brand)
            if normalized:
                counts[normalized] = counts.get(normalized, 0) + 1
    if not counts:
        return None
    return max(counts.items(), key=lambda item: item[1])[0]


@dataclass
class CalibrationReport:
    """Ce que le collecteur a trouve dans une page, et ou.

    Sert a verifier en une commande que l'heuristique tape au bon endroit avant de
    faire tourner quoi que ce soit en volume.
    """

    blobs: int = 0
    records: int = 0
    with_size: int = 0
    sample_paths: list[str] = field(default_factory=list)
    samples: list[RawSale] = field(default_factory=list)

    def render(self) -> str:
        lines = [
            f"blocs JSON embarques : {self.blobs}",
            f"enregistrements ventes : {self.records} (dont {self.with_size} avec taille)",
        ]
        if not self.records:
            lines.append(
                "  aucun enregistrement: la page est probablement rendue cote client, "
                "ou les cles ont change (voir AMOUNT_KEYS / DATE_KEYS / SIZE_KEYS)"
            )
        for path in self.sample_paths[:5]:
            lines.append(f"  chemin : {path}")
        for sale in self.samples[:5]:
            lines.append(f"  exemple: {sale.size or '?':>6}  {sale.amount:>8.2f}  {sale.sold_at}")
        return "\n".join(lines)


def calibrate(html: str) -> CalibrationReport:
    blobs = extract_embedded_json(html)
    records = [r for blob in blobs for r in find_sale_records(blob)]
    with_size = [r for r in records if r.size]
    return CalibrationReport(
        blobs=len(blobs),
        records=len(records),
        with_size=len(with_size),
        sample_paths=list(dict.fromkeys(_generalize(r.path) for r in records)),
        samples=with_size[:5] or records[:5],
    )


def _generalize(path: str) -> str:
    return re.sub(r"\[\d+\]", "[]", path)


@dataclass
class StockXPageSource:
    """Extrait un `SalesHistory` depuis le HTML d'une fiche produit.

    Le `fetcher` est injecte: en test on sert du HTML fixture, en production une
    couche HTTP cadencee. Ce module ne fait aucune requete par lui-meme.
    """

    brand: str
    category: Category = Category.MEN
    size_system: SizeSystem = SizeSystem.US
    currency: str = "EUR"
    # Au-dela de ce nombre d'enregistrements, la fiche a rendu son maximum et
    # l'historique est une fenetre recente, pas 90 jours complets.
    truncation_threshold: int = 100

    def parse(self, html: str, style_code: str) -> SalesHistory:
        blobs = extract_embedded_json(html)
        records = [r for blob in blobs for r in find_sale_records(blob)]
        return self.from_records(records, style_code)

    def from_records(self, records: list[RawSale], style_code: str) -> SalesHistory:
        normalized: list[dict] = []
        for record in records:
            if not record.size:
                continue
            size = resolve_size(
                record.size,
                self.brand,
                category=self.category,
                default_system=self.size_system,
            )
            # Meme regle que partout: une taille ambigue est ecartee, pas devinee.
            if not size.ok or size.size is None:
                continue
            normalized.append(
                {
                    "size_key": size.size.key,
                    "amount": record.amount,
                    "sold_at": record.sold_at,
                    "currency": self.currency,
                }
            )

        return build_history(
            style_code,
            normalized,
            truncated=len(records) >= self.truncation_threshold,
            currency=self.currency,
        )

    def fetch(self, fetcher, url: str, style_code: str) -> SalesHistory:
        """Recupere et parse une fiche. `fetcher.get_text(url)` doit rendre du HTML."""
        try:
            html = fetcher.get_text(url)
        except Exception as exc:  # noqa: BLE001 - remonte tel quel, le contexte compte
            raise FetchError(f"{url}: {exc}") from exc
        return self.parse(html, style_code)
