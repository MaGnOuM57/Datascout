"""Couche HTTP: budget de crawl, cadencage, fixtures.

Le budget n'est pas une precaution d'ingenieur, c'est une contrainte economique.
A 1-3 $/1000 requetes chez un fournisseur d'unlock, 100k requetes/jour coutent plus
cher que la marge mensuelle du modele. Un crawl qui n'est pas plafonne est un crawl
qui mange le P&L, donc le plafond est dans le code et pas dans les bonnes intentions.
"""

from __future__ import annotations

import errno
import json
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

from .base import FetchError

# Un User-Agent d'outil se fait refuser en 403 par la plupart des protections
# anti-bot, y compris sur des pages publiques. Constate sur 6 des 24 premiers
# domaines sondes. On se presente donc comme un navigateur: la requete reste la
# meme, en volume faible et sur des ressources publiques.
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/127.0.0.0 Safari/537.36"
)


# Liste blanche volontaire: on ne reessaie que ce dont on sait que ca peut aboutir.
# L'inverse (reessayer par defaut) coute cher sur un sondage de 50 domaines dont
# plusieurs sont morts, refuses ou filtres - chaque tentative inutile ajoute son
# backoff. DNS introuvable, connexion refusee, tunnel proxy refuse: l'etat ne
# changera pas dans les secondes qui suivent.
_TRANSIENT_ERRNOS = {errno.ETIMEDOUT, errno.ECONNRESET, errno.EAGAIN, errno.EPIPE}


def _is_transient(error: urllib.error.URLError) -> bool:
    """Vrai si reessayer a une chance d'aboutir."""
    reason = getattr(error, "reason", None)
    if isinstance(reason, (TimeoutError, socket.timeout)):
        return True
    if isinstance(reason, ConnectionResetError):
        return True
    if isinstance(reason, OSError) and reason.errno in _TRANSIENT_ERRNOS:
        return True
    return False


class BudgetExhausted(RuntimeError):
    """Plafond de requetes atteint. On s'arrete: le passage suivant reprendra."""


@dataclass
class CrawlBudget:
    """Plafond de requetes d'un passage, et son cout.

    `cost_per_1k` reste a 0 pour un acces direct (traine Shopify/SFCC, sans
    anti-bot) et se renseigne des qu'on passe par un fournisseur.
    """

    max_requests: int = 5_000
    cost_per_1k: float = 0.0
    spent: int = 0

    @property
    def remaining(self) -> int:
        return max(0, self.max_requests - self.spent)

    @property
    def cost(self) -> float:
        return round(self.spent * self.cost_per_1k / 1000, 4)

    def charge(self, n: int = 1) -> None:
        if self.spent + n > self.max_requests:
            raise BudgetExhausted(
                f"plafond atteint: {self.spent}/{self.max_requests} requetes "
                f"({self.cost:.2f} EUR)"
            )
        self.spent += n


@dataclass
class HttpFetcher:
    """Fetcher urllib, cadence et plafonne. Aucune dependance externe.

    Volontairement lent par defaut: sur ce modele, la couverture bat la vitesse.
    On ne se bat pas contre un bot a 200 ms, on ratisse un catalogue une fois par
    heure.
    """

    budget: CrawlBudget = field(default_factory=CrawlBudget)
    min_interval: float = 1.0  # secondes entre deux requetes vers un meme hote
    timeout: float = 20.0
    max_retries: int = 3
    user_agent: str = USER_AGENT
    _last_request: dict[str, float] = field(default_factory=dict, repr=False)
    _headers: dict[str, str] = field(default_factory=dict, repr=False)

    def get_json(self, url: str) -> dict | list:
        return json.loads(self.get_text(url, accept="application/json"))

    def last_headers(self) -> dict[str, str]:
        return self._headers

    def get_text(self, url: str, accept: str = "text/html,application/xhtml+xml") -> str:
        return self.get_text_and_headers(url, accept)[0]

    def get_text_and_headers(
        self, url: str, accept: str = "text/html,application/xhtml+xml"
    ) -> tuple[str, dict[str, str]]:
        """Le corps ET les en-tetes.

        Shopify s'annonce dans ses en-tetes (`x-shopid`, `powered-by`) bien plus
        fiablement que dans le HTML, dont les marqueurs varient selon le theme.
        """
        self.budget.charge()
        self._wait(url)

        last_error: Exception | None = None
        for attempt in range(self.max_retries):
            try:
                body, headers = self._request(url, accept)
                self._headers = headers
                return body, headers
            except urllib.error.HTTPError as exc:
                # 4xx hors 429: la ressource n'existe pas ou est refusee, reessayer
                # ne fera que consommer du budget.
                if exc.code != 429 and 400 <= exc.code < 500:
                    raise FetchError(f"{url}: HTTP {exc.code}") from exc
                last_error = exc
            except urllib.error.URLError as exc:
                # Un domaine qui n'existe pas ou qui refuse la connexion ne
                # deviendra pas joignable en reessayant. Sur une liste de 50
                # candidats dont plusieurs sont morts, insister coute des minutes
                # d'attente pour un resultat connu d'avance.
                if not _is_transient(exc):
                    raise FetchError(f"{url}: {exc.reason}") from exc
                last_error = exc
            except (TimeoutError, json.JSONDecodeError) as exc:
                last_error = exc

            if attempt < self.max_retries - 1:
                time.sleep(2**attempt)

        raise FetchError(f"{url}: {last_error}") from last_error

    def _wait(self, url: str) -> None:
        """Cadence **par hote**: la politesse se doit a un serveur, pas au monde.

        Un intervalle global ferait payer 2 s a chaque domaine d'un sondage qui en
        touche 50 differents une seule fois - deux minutes d'attente pour rien.
        """
        host = urllib.parse.urlparse(url).netloc
        previous = self._last_request.get(host)
        if previous is not None:
            elapsed = time.monotonic() - previous
            if elapsed < self.min_interval:
                time.sleep(self.min_interval - elapsed)
        self._last_request[host] = time.monotonic()

    def _request(self, url: str, accept: str) -> tuple[str, dict[str, str]]:
        request = urllib.request.Request(
            url,
            headers={
                "User-Agent": self.user_agent,
                "Accept": accept,
                "Accept-Language": "fr-FR,fr;q=0.9,en;q=0.8",
            },
        )
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            charset = response.headers.get_content_charset() or "utf-8"
            body = response.read().decode(charset, errors="replace")
            headers = {k.lower(): v for k, v in response.headers.items()}
            return body, headers


@dataclass
class FixtureFetcher:
    """Fetcher de test: sert des payloads en memoire.

    Permet de valider un parseur sans dependre de la disponibilite ni de la bonne
    volonte d'un site tiers.
    """

    payloads: dict[str, dict | list] = field(default_factory=dict)
    pages: dict[str, str] = field(default_factory=dict)
    headers: dict[str, dict[str, str]] = field(default_factory=dict)
    requested: list[str] = field(default_factory=list)

    def get_json(self, url: str) -> dict | list:
        self.requested.append(url)
        if url not in self.payloads:
            raise FetchError(f"{url}: absent des fixtures")
        return self.payloads[url]

    def get_text(self, url: str) -> str:
        return self.get_text_and_headers(url)[0]

    def get_text_and_headers(self, url: str, accept: str = "") -> tuple[str, dict[str, str]]:
        self.requested.append(url)
        if url not in self.pages:
            raise FetchError(f"{url}: absent des fixtures")
        return self.pages[url], self.headers.get(url, {})
