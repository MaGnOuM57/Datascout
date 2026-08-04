# sneaker-arb

Noyau de decision d'un scanner d'arbitrage sneakers: reperer du stock retail ancien
solde, l'apparier a une variante StockX taille par taille, et decider a l'achat.

Le pipeline tourne de bout en bout — catalogue marchand jusqu'a la file de
validation — sans reseau ni cle API. Le client StockX est ecrit mais pas branche
(cle en attente): la source de marche est un adaptateur, on la substitue sans rien
changer en aval.

```
python3 bootstrap.py                         # installe, teste, sonde, ecrit rapport.txt
python3 demo.py                              # decision sur une paire, effet de la fenetre de retour
python3 demo_pipeline.py                     # crawl -> file de validation -> rarefaction
python3 demo_dashboard.py                    # tableau de bord HTML (donnees synthetiques)
python3 -m unittest discover -s tests -t .   # 309 tests, stdlib uniquement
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

```
python3 -m sneakerarb.cli review --db sneakerarb.db
```

Serveur local (127.0.0.1 uniquement: il manipule des decisions d'achat, il n'a rien
a faire sur un reseau), interface au clavier, tout ce qui decide sur un seul ecran —
pas de scroll, pas de clic, pas de navigation.

| touche | action |
|---|---|
| `A` / `→` | accepter |
| `R` / `←` | rejeter |
| `1`-`5` | rejeter avec motif: reference, taille, rayon, prix perime, autre |
| `U` | annuler la derniere decision |

Le motif de rejet n'est pas decoratif: sa repartition dit **ou** le matcher se
trompe. Beaucoup de `wrong_size` pointe une charte de pointures a corriger,
beaucoup de `price_stale` pointe une frequence de crawl trop basse.

`U` existe parce qu'a 5 secondes par item la faute de frappe est la norme, pas
l'exception — et l'annulation **supprime le label**, sinon la precision serait
calculee sur une decision annulee.

`ReviewService.auto_approve_threshold()` ne releve le seuil que sur une tranche
sans **aucun** rejet et avec au moins 30 decisions. Automatiser sur trois
validations reviendrait a automatiser une intuition.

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

## Registre marchands

Le registre ne se saisit pas a la main. Une liste ecrite de memoire contient des
domaines morts, des plateformes mal classees et des systemes de taille faux — et
rien ne le signale avant que les candidats soient errones. Chaque champ deductible
est donc **constate**, le reste est marque a verifier.

```
python3 -m sneakerarb.cli discover --out merchants.json   # sonde la liste EU
python3 -m sneakerarb.cli merchants merchants.json        # etat du registre
```

`data/eu_candidates.json` fournit ~50 enseignes europeennes (FR, DE, GB, IT, ES, NL,
SE, DK, CZ, PL, GR, CH) comme **candidats non verifies**. `discover` les sonde,
garde ce qui repond en Shopify ou SFCC, et jette le reste. Deux a trois requetes par
domaine: c'est une decouverte, pas un crawl.

Ce qui est detecte:

- **la plateforme** — Shopify par sondage de `/products.json`, SFCC par marqueurs
  Demandware;
- **le `site_id` SFCC** — extrait des URLs `/on/demandware.store/Sites-X-Site/`,
  jamais devine;
- **le systeme de taille** — echantillonne sur de vraies valeurs d'option. Des
  valeurs `42 / 43 1/3 / 44` donnent EU avec certitude. Des valeurs `8 / 9 / 10`
  peuvent etre UK ou US: la detection renvoie UNKNOWN et **le marchand est exclu du
  crawl** jusqu'a verification manuelle. Une boutique UK lue en EU decale toutes les
  pointures et produit des achats faux, silencieusement.

Ce qui ne l'est pas: **`return_window_days`**, qui vit dans les CGV. Il reste au
minimum legal UE (14 jours) et marque non verifie. C'est volontairement conservateur
— sous-estimer la fenetre sous-estime `p(vente)` donc l'esperance: on manque des
trades, on n'en prend pas de mauvais.

C'est pourtant l'entree qui pese le plus lourd dans tout le systeme. Relever la vraie
duree chez chaque enseigne est le travail manuel qui rapporte le plus par minute
passee: passer une fiche de 14 a 60 jours peut faire basculer une variante de
« a perte » a « achat ».

`merchants` liste exactement ce qui reste a completer, fiche par fiche.

## Decouverte par reference (canal Shop)

`sources/shop_app.py` retourne le sens de la decouverte. Le crawl classique part
d'une liste de domaines et ratisse des catalogues entiers pour y trouver quelques
references interessantes. Ici on part de la reference et on demande **qui la vend**.

Le cout passe de « proportionnel a la taille des catalogues » a « proportionnel au
nombre de references suivies »: deux ordres de grandeur sur le budget de crawl.
Et une liste de domaines ne contient que les boutiques auxquelles on a pense, alors
qu'une recherche par reference fait apparaitre des marchands qu'on n'aurait pas
listes — precisement la ou traine le vieux stock.

Attention au terme: **Shop Pay** est l'accelerateur de paiement et n'expose aucun
catalogue. C'est le **canal Shop** (shop.app) qui agrege les produits des marchands
l'ayant active.

```
python3 -m sneakerarb.cli shop reponse.json --style-code B75806 --brand adidas \
        --append sneakerarb/data/eu_candidates.json
```

Deux limites a **mesurer** avant d'y investir, pas a supposer:

1. **La couverture est partielle et biaisee.** Seuls les marchands ayant active le
   canal y figurent, et l'adoption est plus forte cote DTC et US que chez les
   multimarques europeennes — qui sont la cible. `CoverageReport` chiffre ce que la
   reponse contient reellement plutot que de l'esperer.
2. **La grille de tailles peut manquer.** L'agregateur donne le produit et un prix,
   pas toujours l'etat de stock par variante. Sans taille, `offers()` ne renvoie
   rien: la decision se prend taille par taille, et un resultat agrege sert alors a
   decouvrir, jamais a acheter.

D'ou l'articulation retenue:

```
references liquides  ->  recherche Shop  ->  domaines qui les ont
                                          ->  discover  ->  registre
                                          ->  crawl direct /products.json
                                              (verite par taille)
```

Shop dit **ou chercher**, le connecteur direct dit **quoi acheter**.

Un filtre de reference (`looks_like_the_right_product`) ecarte les approchants: un
moteur de recherche rend volontiers un coloris voisin, et rattacher son prix a la
cotation d'un autre est exactement l'erreur que le resolveur evite partout ailleurs.
Les domaines trouves ne sont pas un registre — ils repassent par `discover` comme
n'importe quel candidat.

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
  sales.py              historique de ventes -> liquidite par variante
  dashboard.py          rendu HTML autonome, grille taille par taille
  review.py             file de validation: service, API, interface clavier
  cli.py                discover / shop / merchants / calibrate / collect / dashboard / review
  sources/stockx_web.py collecte d'attente depuis les fiches produit
  sources/shop_app.py   decouverte de marchands par reference (canal Shop)
  pipeline.py           chaine complete, catalogue -> file de validation
  db.py                 acces SQLite, rollups, signaux
  connectors/
    base.py             contrat commun, config marchand, stats de passage
    http.py             budget de crawl, cadencage, fixtures
    shopify.py          /products.json par variante
    sfcc.py             OCAPI, avec jointure des codes de taille
    categories.py       detection du rayon homme/femme/enfant
    discovery.py        detection de plateforme et de systeme de taille
    registry.py         registre marchands, etat de completude
  data/size_charts.json tables de correspondance par marque
  data/eu_candidates.json  ~50 enseignes EU a sonder (non verifiees)
tests/                  309 tests
demo.py                 effet de la fenetre de retour sur la decision
demo_pipeline.py        passage de crawl complet sur marchands fictifs
demo_dashboard.py       tableau de bord d'exemple (ventes synthetiques)
bootstrap.py            installation et diagnostic en une commande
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

## Source d'attente: l'historique de ventes des fiches produit

Les gates de liquidite reposent sur `sales_90d` et `last_sale_days`, que bid et ask
ne donnent pas. En attendant la cle API, `sources/stockx_web.py` reconstitue ces
donnees depuis le tableau d'historique d'une fiche produit, et
`SalesHistoryMarketSource` se substitue au client API dans le pipeline sans rien
changer en aval.

**A lire avant usage.** StockX interdit le scraping dans ses conditions. Le risque
n'est pas theorique: une collecte reperee peut faire refuser la demande d'API et
toucher le compte vendeur, qui est l'actif principal. Volume faible, cadencage a
6 s par defaut, IP residentielle, et on jette tout des que la cle arrive.

**Ce module n'a jamais tourne contre le site reel** — l'environnement de
developpement n'a pas acces a stockx.com. D'ou le parti pris: aucun chemin JSON en
dur. Les ventes sont reperees par leur **forme** (un objet portant un montant, une
date et une taille est une vente, ou qu'il se trouve dans l'arbre). Un chemin devine
casse au premier remaniement du site; une heuristique de forme survit.

D'ou aussi `calibrate`, a lancer en premier, toujours:

```
python3 -m sneakerarb.cli calibrate "<url fiche>" --brand adidas
python3 -m sneakerarb.cli collect   "<url fiche>" --brand adidas --out data/
python3 -m sneakerarb.cli dashboard data/*.json --out dashboard.html
```

`calibrate` dit combien d'enregistrements ont ete trouves, a quels chemins, et quel
style code a ete detecte. Si le compte est nul, l'historique est charge en second
temps par le navigateur: enregistrer le HTML apres rendu et le passer a la meme
commande, qui accepte un fichier local aussi bien qu'une URL.

Le style code est **detecte dans la page**, pas saisi a la main: une saisie manuelle
rattache silencieusement un historique a la mauvaise paire. La valeur trouvee passe
par le normaliseur, donc une chaine qui ressemble a un code sans en etre un est
rejetee.

### Le piege de la troncature

Une fiche ne rend qu'un nombre borne de ventes recentes. Sur un modele qui tourne,
ces ventes couvrent parfois deux semaines et non trois mois: compter les
enregistrements sur 90 jours sous-estime alors le rythme d'un facteur 4 ou 5, ce qui
ecrase `p(vente)` et fait rejeter de bons candidats.

Quand l'historique est marque tronque, le rythme est donc calcule sur la fenetre
reellement observee puis ramene a 90 jours. La colonne `obs.` du tableau de bord
montre les ventes reellement lues: quand elle est loin sous `ventes 90j`, le volume
affiche est extrapole.

## Tableau de bord

`python3 demo_dashboard.py` produit un HTML autonome, une section par SKU, une ligne
par variante. Trois colonnes portent la decision:

- **ventes 90j** et **derniere** disent si la variante est seulement negociable.
- **prime** compare la mediane de la taille a celle du SKU. C'est la que vit l'edge:
  au-dessus de 115 %, la taille se paie plus cher que le modele.
- **verdict** applique exactement les gates du scoring, pour qu'un ecran et une
  decision ne puissent pas diverger.

Le rendu de demonstration utilise des ventes **synthetiques** et le dit dans un
bandeau: aucune collecte reelle n'a pu avoir lieu depuis l'environnement de
developpement.

Ce qu'il rend visible tout de suite, sur le profil de demo:

```
men:9     ventes= 41  derniere=0 j   mediane=103.32  prime=100%   negociable
men:12    ventes=  5  derniere=1 j   mediane=123.61  prime=120%   negociable
men:12.5  ventes=  3  derniere=17 j  mediane=145.92  prime=141%   negociable
men:13    ventes=  2  derniere=2 j   mediane=160.26  prime=155%   ecartee
```

La 13 se paie 55 % au-dessus du modele et reste ecartee a deux ventes. C'est la
tension du tail: la prime y est reelle, la liquidite doit quand meme suivre.

## Reste a faire

Par ordre de valeur:

1. **Brancher la cle StockX** — le client est ecrit (OAuth2 client-credentials,
   recherche par style code, market data par variante) mais n'a jamais tourne
   contre l'API reelle. Recalibrer le mapping, puis retirer `sources/stockx_web.py`.
2. **Passer le registre en production** — lancer `discover` sur la liste EU, puis
   relever les `return_window_days` reelles dans les CGV. C'est le travail manuel
   qui rapporte le plus par minute passee.
3. **Diff de sitemap** — aujourd'hui le crawl pagine le catalogue. Detecter les
   changements de prix/stock par diff de sitemap divise le nombre de requetes d'un
   ordre de grandeur, donc le budget.
4. **Photos dans la file de validation** — l'interface est en place, mais elle
   n'affiche pas encore les visuels cote a cote. C'est ce qui manque pour trancher
   un coloris douteux sans ouvrir la fiche.
5. **Pool Vinted** — le suivi d'un cluster modele+taille donne la distribution des
   prix de clearing et le time-to-sale en Europe, la ou le carnet StockX est vide sur
   les GR anciennes. Suivre la **transition de statut** (vendu vs retire), pas la
   disparition, sinon les stats de velocite sont polluees.
