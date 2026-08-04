# sneaker-arb

Noyau de decision d'un scanner d'arbitrage sneakers: reperer du stock retail ancien
solde, l'apparier a une variante StockX taille par taille, et decider a l'achat.

Le pipeline tourne de bout en bout — catalogue marchand jusqu'a la file de
validation — sans reseau ni cle API. Le client StockX est ecrit mais pas branche
(cle en attente): la source de marche est un adaptateur, on la substitue sans rien
changer en aval.

```
python3 demo.py                              # decision sur une paire, effet de la fenetre de retour
python3 demo_pipeline.py                     # crawl -> file de validation -> rarefaction
python3 -m unittest discover -s tests -t .   # 161 tests, stdlib uniquement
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

## Connecteurs

Shopify et SFCC d'abord, et ce n'est pas un choix de confort: **la difficulte
anti-bot est inversement correlee a l'interet du stock**. Du vieux stock solde
taille par taille ne traine pas chez Nike.com, il traine chez les boutiques
moyennes — qui tournent massivement sur ces deux plateformes et exposent leur stock
par variante en JSON. Les sites sous Datadome viennent plus tard, via fournisseur,
quand le modele finance son infra.

Les deux pieges reels, couverts par les tests:

- **Shopify** — se fier a `option1` pour la taille est faux des qu'une boutique met
  la couleur en premier, et ca produit des « tailles » du genre `Noir`. Le
  connecteur localise l'option de pointure via le tableau `options`.
- **SFCC** — les tailles sont codees (`425`, `090`). Le libelle lisible vit dans
  `variation_attributes`, pas dans la variante. Lire `variation_values` sans faire
  la jointure produit des pointures fantaisistes.

Dans les deux cas, un stock indetermine est traite comme **indisponible**: supposer
du stock produit des candidats qu'on ne peut pas acheter. Et les ruptures sont
enregistrees, jamais jetees — c'est leur accumulation qui fait la courbe de
rarefaction.

`CrawlBudget` plafonne les requetes d'un passage et en chiffre le cout. A
1-3 $/1000 requetes chez un fournisseur d'unlock, 100k requetes/jour coutent plus
cher que la marge mensuelle: le plafond est dans le code, pas dans les bonnes
intentions.

## Structure

```
schema.sql              tables, index et vues (SQLite)
sneakerarb/
  sizes.py              parsing et conversion des pointures, par marque
  styles.py             extraction/normalisation des style codes
  resolver.py           fiche marchand -> variante canonique, ou rejet motive
  pricing.py            cout d'achat livre et payout net par plateforme
  scoring.py            filtres de liquidite, marge, esperance sous option
  market.py             sources de cotation: fixtures + client StockX
  pipeline.py           chaine complete, catalogue -> file de validation
  db.py                 acces SQLite, rollups, signaux
  connectors/
    base.py             contrat commun, config marchand, stats de passage
    http.py             budget de crawl, cadencage, fixtures
    shopify.py          /products.json par variante
    sfcc.py             OCAPI, avec jointure des codes de taille
    categories.py       detection du rayon homme/femme/enfant
  data/size_charts.json tables de correspondance par marque
tests/                  161 tests
demo.py                 effet de la fenetre de retour sur la decision
demo_pipeline.py        passage de crawl complet sur marchands fictifs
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

## Point ouvert: d'ou vient le volume de ventes

Les gates de liquidite reposent sur `sales_90d` et `last_sale_days`. L'API publique
StockX documente clairement bid et ask; le **volume de ventes** l'est beaucoup
moins. A verifier des le premier appel reel, parce que c'est structurant:

- Si le volume est expose, `market.py` le mappe deja et rien ne bouge.
- Sinon il faut le reconstituer: soit depuis notre propre serie `market_snapshot`
  (rythme de disparition des asks), soit depuis les ventes conclues eBay, qui ont
  l'avantage d'etre de vraies transactions.

En attendant, `sales_90d = 0` fait echouer la gate et le candidat est ecarte. C'est
le comportement voulu: mieux vaut ne rien acheter que d'acheter a l'aveugle. Le
mapping est isole dans `StockXClient._to_variant_market` et `_variant_matches` —
c'est la seule zone a recalibrer a la reception de la cle.

## Reste a faire

Par ordre de valeur:

1. **Brancher la cle StockX** — le client est ecrit (OAuth2 client-credentials,
   recherche par style code, market data par variante) mais n'a jamais tourne
   contre l'API reelle. Recalibrer le mapping, puis lever le point ci-dessus.
2. **Marchands reels** — les connecteurs sont testes sur fixtures. Ajouter des
   `MerchantConfig` avec les vraies `return_window_days` (la donnee qui pese le
   plus lourd dans le score) et verifier le format de taille de chaque boutique.
3. **Diff de sitemap** — aujourd'hui le crawl pagine le catalogue. Detecter les
   changements de prix/stock par diff de sitemap divise le nombre de requetes d'un
   ordre de grandeur, donc le budget.
4. **Interface de validation** — pensee pour 5 secondes par item: photos cote a cote,
   style code, grille de tailles, accept/reject au clavier. C'est le plafond de
   debit du systeme, pas le crawl.
5. **Pool Vinted** — le suivi d'un cluster modele+taille donne la distribution des
   prix de clearing et le time-to-sale en Europe, la ou le carnet StockX est vide sur
   les GR anciennes. Suivre la **transition de statut** (vendu vs retire), pas la
   disparition, sinon les stats de velocite sont polluees.
