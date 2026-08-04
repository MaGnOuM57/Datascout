# sneaker-arb

Noyau de decision d'un scanner d'arbitrage sneakers: reperer du stock retail ancien
solde, l'apparier a une variante StockX taille par taille, et decider a l'achat.

Ce depot contient le **coeur** du pipeline (referentiel, appariement, pricing,
scoring, schema). Les connecteurs marchands et le client StockX ne sont pas encore
ecrits: voir [Reste a faire](#reste-a-faire).

```
python3 demo.py                              # pipeline de bout en bout
python3 -m unittest discover -s tests -t .   # 109 tests, stdlib uniquement
```

## Le modele en trois decisions

### 1. La liquidite se mesure par variante, jamais par SKU

Une paire peut faire 40 ventes/mois en 42-44 et zero en 47 depuis six mois.
Acheter du 47 sur la foi de la velocite globale du modele, c'est payer un retour a
chaque fois. Tout le systeme travaille sur des variantes `(style_code, taille)`.

Seuils d'admission par defaut (`scoring.LiquidityPolicy`):

| critere | defaut |
|---|---|
| ventes sur 90 j (variante) | >= 3 |
| derniere vente | <= 30 j |
| spread bid/ask | <= 20 % |

Le prix de sortie retenu depend du volume: au-dessus de 8 ventes/90 j on prend la
mediane des dernieres ventes (un ask a des chances de matcher), en dessous on ne
retient que le **highest bid**, seul prix reellement executable. Sur du stock ancien,
un last sale isole est souvent un accident.

### 2. Le droit de retractation est une option de vente gratuite

C'est ce qui rend le modele viable a 15-25 EUR de marge. Le downside n'est pas le
prix de la paire, c'est le port retour.

```
gain si vente      +25 EUR
perte si retour     -6 EUR
seuil d'equilibre   6 / (25+6) = 19 % de reussite
```

Et la valeur d'une option croit avec sa duree, donc `return_window_days` est une
**entree du score**, pas une note de bas de page. La probabilite de vendre avant
echeance suit un Poisson sur le rythme de ventes observe:

```
p = 1 - exp(-lambda * jours_restants)
```

Consequence directe, visible dans `demo.py`: une paire a 139 EUR chez un marchand a
60 jours de retour bat la meme a 132 EUR chez un marchand a 14 jours. La duree de la
fenetre pese plus lourd que 7 EUR de prix d'achat.

Corollaires qui sont dans le schema:

- **Le retour bat Vinted, toujours.** Un retour rend ~95 % du cout, Vinted 60-75 %.
  Vinted est la voiture-balai des cas ou le retour est impossible, pas le tier 3 de
  l'entonnoir.
- **Couperet a date fixe** (`v_return_deadlines`). On ne decide pas "quand on voit
  que ca ne se vend pas": a cette date la fenetre est deja fermee.
- **Le modele s'use a mesure qu'on l'utilise.** Les enseignes flaggent les
  retourneurs en serie. `v_merchant_return_rate` surveille le taux par marchand
  contre son `max_return_rate`.

### 3. Aucune ambiguite n'est tranchee par defaut

Les conversions de pointures ne sont pas bijectives et les deux pieges classiques
coutent le prix d'une paire a chaque occurrence:

- UK 6 chez Nike vaut US 6.5 **et** US 7.
- EU 40 sans rayon connu vaut US 7 homme **ou** US 8.5 femme.
- Une paire grade-school apparie a la variante homme: on achete du 38 enfant en le
  valorisant comme du 38 adulte.

Regle: `AMBIGUOUS` remonte tel quel et le candidat est ecarte. De meme,
**pas de style code -> pas d'appariement**, et un code Nike sans coloris
(`FD1437` au lieu de `FD1437-100`) est refuse, jamais complete: le suffixe porte le
coloris, donc la valeur marchande.

Mieux vaut 60 % de couverture fiable que 100 % avec 5 % de faux positifs. A 25 EUR
de marge, un faux positif efface quatre bons trades.

## Ce que le scanner ne filtre pas

**Le prix public conseille (MSRP).** Une paire qui trade 30 % sous son MSRP reste un
excellent trade si un marchand la solde a -60 % — et c'est precisement le gisement
vise. Le ratio au MSRP est stocke comme signal, jamais utilise comme critere
d'exclusion.

## Le signal qui ne s'achete pas

`retail_offer_snapshot` est une serie temporelle: on n'ecrase jamais une ligne de
stock, on en insere une a chaque passage. `sku_coverage_daily` en tire la courbe de
rarefaction — combien de marchands ont encore cette reference, dans le temps.

Une GR qui passe de 14 marchands a 3 en six semaines voit son plafond de prix
disparaitre: l'offre retail *etait* le plafond. `db.CoverageTrend.is_drying_up`
declenche quand la couverture tombe sous 40 % **et** que le prix promo n'a pas
encore suivi.

Ca retourne le critere naif: une paire soldee chez 12 marchands est un piege (elle
est soldee parce qu'elle ne vaut rien), la meme chez 2 est une opportunite.

Cette donnee ne s'achete pas, elle se constitue en crawlant longtemps. C'est le seul
element du systeme qui devient un avantage cumulatif.

## Le goulot est la validation humaine

Chaque candidat passe par une validation manuelle avant achat (`v_validation_queue`,
triee par esperance decroissante). C'est le bon choix tant que le matcher se calibre,
mais c'est aussi le plafond de debit du systeme: 10 paires/semaine, c'est le plafond
d'un humain qui valide.

D'ou la table `validation`: chaque decision est un **label**, pas un log.
`db.matcher_precision()` donne la precision par tranche de confiance, et c'est elle
qui autorise a relever le seuil d'auto-approbation — la tranche haute ou l'on n'a
jamais rejete peut passer sans validation. C'est le seul chemin de 10 a 50
paires/semaine sans y passer plus de temps.

## Structure

```
schema.sql              tables, index et vues (SQLite)
sneakerarb/
  sizes.py              parsing et conversion des pointures, par marque
  styles.py             extraction/normalisation des style codes
  resolver.py           fiche marchand -> variante canonique, ou rejet motive
  pricing.py            cout d'achat livre et payout net par plateforme
  scoring.py            filtres de liquidite, marge, esperance sous option
  db.py                 acces SQLite, rollups, signaux
  data/size_charts.json tables de correspondance par marque
tests/                  109 tests
demo.py                 pipeline de bout en bout sur des fiches fictives
```

Aucune dependance externe: stdlib Python 3.11+.

## Calibration a verifier avant de trader

Les baremes de `pricing.py` sont des valeurs par defaut et ils **changent** — StockX
a releve le port vendeur US de 4 a 5 $ en fevrier 2026. Un bareme perime fausse tout
le scoring dans le sens dangereux (marge surestimee).

- Paliers vendeur StockX: 9 % -> 7 % de commission selon le niveau, + 3 % de frais
  de paiement, + port vendeur. A relire sur le tableau de bord vendeur.
- Le palier est un actif: une non-livraison le fait perdre, donc des points de
  commission sur toutes les ventes suivantes. D'ou la table `listing` avec contrainte
  d'unicite par `(position, plateforme)`, qui empeche la double vente d'une meme
  paire physique.
- Les tables de pointures de `data/size_charts.json` se corrigent **la** et nulle
  part ailleurs.

## Reste a faire

Par ordre de valeur:

1. **Client StockX** — API officielle (`developer.stockx.com`, OAuth2 + cle API,
   1-2 semaines de validation). Le scraping direct est derriere Cloudflare et
   cassera en permanence.
2. **Connecteurs marchands** — commencer par la traine Shopify/SFCC, qui expose le
   stock par variante en JSON sans anti-bot serieux. La difficulte anti-bot est
   inversement correlee a l'interet du stock: le vieux stock solde n'est pas chez
   Nike.com. Les sites sous Datadome viennent plus tard, via fournisseur, quand le
   modele finance son infra.
3. **Discipline de budget de crawl** — a 1-3 $/1000 requetes chez un fournisseur
   d'unlock, 100k requetes/jour coutent plus cher que la marge mensuelle. Diff de
   sitemap et pagination de categories plutot que polling par produit.
4. **Interface de validation** — pensee pour 5 secondes par item: photos cote a cote,
   style code, grille de tailles, accept/reject au clavier.
5. **Pool Vinted** — le suivi d'un cluster modele+taille donne la distribution des
   prix de clearing et le time-to-sale en Europe, la ou le carnet StockX est vide sur
   les GR anciennes. Suivre la **transition de statut** (vendu vs retire), pas la
   disparition, sinon les stats de velocite sont polluees.
