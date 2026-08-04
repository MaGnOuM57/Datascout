-- Schema du scanner d'arbitrage sneakers.
--
-- Trois partis pris structurants:
--
-- 1. `retail_offer_snapshot` est une serie temporelle, jamais un etat courant. On ne
--    met pas a jour une ligne de stock, on en insere une nouvelle a chaque passage.
--    C'est ce qui produit la courbe de rarefaction (combien de marchands ont encore
--    cette taille, dans le temps) - la donnee qui ne s'achete pas et qui predit le
--    mouvement de prix resale. Elle se construit toute seule en crawlant longtemps.
--
-- 2. L'unite de travail est la VARIANTE (sku + taille canonique), jamais le SKU.
--    Liquidite, stock, prix et decision se raisonnent taille par taille.
--
-- 3. `validation` stocke chaque decision humaine. Ce ne sont pas des logs: c'est le
--    jeu d'entrainement qui permettra de relever le seuil d'auto-approbation et de
--    passer de 10 a 50 paires/semaine sans y passer plus de temps.

PRAGMA foreign_keys = ON;


-- ---------------------------------------------------------------- referentiel

CREATE TABLE IF NOT EXISTS sku (
    style_code      TEXT PRIMARY KEY,           -- forme canonique: FD1437-100, GY7386
    brand           TEXT NOT NULL,
    brand_family    TEXT NOT NULL,              -- nike | adidas | new balance | asics
    model           TEXT,
    colorway        TEXT,
    category        TEXT NOT NULL DEFAULT 'men',-- men | women | gs | ps | td
    msrp            REAL,                       -- signal, jamais un critere de filtre
    release_date    TEXT,
    stockx_slug     TEXT,
    created_at      TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS variant (
    id              INTEGER PRIMARY KEY,
    style_code      TEXT NOT NULL REFERENCES sku(style_code) ON DELETE CASCADE,
    category        TEXT NOT NULL,              -- categorie de la taille canonique
    us_size         REAL NOT NULL,
    size_key        TEXT NOT NULL,              -- "men:9.5", identite interne
    UNIQUE (style_code, size_key)
);

CREATE INDEX IF NOT EXISTS idx_variant_sku ON variant(style_code);


-- ------------------------------------------------------------------ marchands

CREATE TABLE IF NOT EXISTS merchant (
    id                    INTEGER PRIMARY KEY,
    name                  TEXT NOT NULL UNIQUE,
    domain                TEXT NOT NULL,
    -- shopify | sfcc | magento | custom : determine le connecteur et le cout de crawl.
    -- La traine shopify/sfcc expose le stock par variante en JSON, sans anti-bot serieux.
    platform_type         TEXT NOT NULL DEFAULT 'custom',
    country               TEXT NOT NULL DEFAULT 'FR',
    currency              TEXT NOT NULL DEFAULT 'EUR',
    size_system           TEXT NOT NULL DEFAULT 'EU',  -- leve l'ambiguite des nombres nus
    -- Duree de l'option de vente gratuite. Entre directement dans le scoring:
    -- 60 jours chez un marchand valent plus que 5 EUR d'ecart sur le prix d'achat.
    return_window_days    INTEGER NOT NULL DEFAULT 14,
    return_shipping_cost  REAL NOT NULL DEFAULT 6.0,
    shipping_cost         REAL NOT NULL DEFAULT 0.0,
    free_shipping_above   REAL,
    -- 0 = aucune protection, 3 = Datadome/Kasada. On construit la traine d'abord:
    -- la difficulte anti-bot est inversement correlee a l'interet du stock.
    antibot_tier          INTEGER NOT NULL DEFAULT 0,
    -- Garde-fou anti-blacklist: le modele s'use si on retourne trop chez un marchand.
    max_return_rate       REAL NOT NULL DEFAULT 0.30,
    active                INTEGER NOT NULL DEFAULT 1,
    created_at            TEXT NOT NULL DEFAULT (datetime('now'))
);


-- ------------------------------------------------- series temporelles (le moat)

CREATE TABLE IF NOT EXISTS retail_offer_snapshot (
    id            INTEGER PRIMARY KEY,
    merchant_id   INTEGER NOT NULL REFERENCES merchant(id) ON DELETE CASCADE,
    variant_id    INTEGER NOT NULL REFERENCES variant(id) ON DELETE CASCADE,
    observed_at   TEXT NOT NULL DEFAULT (datetime('now')),
    price         REAL NOT NULL,
    currency      TEXT NOT NULL DEFAULT 'EUR',
    in_stock      INTEGER NOT NULL,
    discount_pct  REAL NOT NULL DEFAULT 0.0,
    url           TEXT,
    raw_size      TEXT                          -- taille telle qu'affichee, pour audit
);

CREATE INDEX IF NOT EXISTS idx_offer_variant_time
    ON retail_offer_snapshot(variant_id, observed_at DESC);
CREATE INDEX IF NOT EXISTS idx_offer_merchant_time
    ON retail_offer_snapshot(merchant_id, observed_at DESC);

CREATE TABLE IF NOT EXISTS market_snapshot (
    id             INTEGER PRIMARY KEY,
    variant_id     INTEGER NOT NULL REFERENCES variant(id) ON DELETE CASCADE,
    platform       TEXT NOT NULL,               -- stockx | goat | vinted | laced
    observed_at    TEXT NOT NULL DEFAULT (datetime('now')),
    highest_bid    REAL,
    lowest_ask     REAL,
    last_sale      REAL,
    last_sale_at   TEXT,
    sales_90d      INTEGER NOT NULL DEFAULT 0,
    asks_at_or_below INTEGER NOT NULL DEFAULT 0,
    currency       TEXT NOT NULL DEFAULT 'EUR'
);

CREATE INDEX IF NOT EXISTS idx_market_variant_time
    ON market_snapshot(variant_id, platform, observed_at DESC);

-- Couverture retail par SKU et par jour: le signal de rarefaction.
-- Une reference qui passe de 14 marchands a 3 en six semaines voit son plafond de
-- prix disparaitre. C'est un signal d'achat bien meilleur que "c'est en promo".
CREATE TABLE IF NOT EXISTS sku_coverage_daily (
    style_code       TEXT NOT NULL REFERENCES sku(style_code) ON DELETE CASCADE,
    day              TEXT NOT NULL,
    merchants_in_stock INTEGER NOT NULL,
    variants_in_stock  INTEGER NOT NULL,
    min_price        REAL,
    PRIMARY KEY (style_code, day)
);


-- ------------------------------------------------------- candidats & validation

CREATE TABLE IF NOT EXISTS candidate (
    id                INTEGER PRIMARY KEY,
    variant_id        INTEGER NOT NULL REFERENCES variant(id) ON DELETE CASCADE,
    merchant_id       INTEGER NOT NULL REFERENCES merchant(id) ON DELETE CASCADE,
    detected_at       TEXT NOT NULL DEFAULT (datetime('now')),
    landed_cost       REAL NOT NULL,
    exit_platform     TEXT NOT NULL,
    exit_price        REAL NOT NULL,
    exit_basis        TEXT NOT NULL,            -- highest_bid | recent_sales_median
    net_payout        REAL NOT NULL,
    edge              REAL NOT NULL,
    expected_value    REAL NOT NULL,
    sell_probability  REAL NOT NULL,
    decision          TEXT NOT NULL,            -- buy | review | reject
    match_confidence  REAL NOT NULL DEFAULT 0.0,
    offer_url         TEXT,
    status            TEXT NOT NULL DEFAULT 'pending'  -- pending | validated | rejected | bought
);

CREATE INDEX IF NOT EXISTS idx_candidate_status ON candidate(status, expected_value DESC);

-- Chaque ligne est un label. La precision par tranche de confiance se lit ici, et
-- c'est elle qui autorise a relever le seuil d'auto-approbation.
CREATE TABLE IF NOT EXISTS validation (
    id             INTEGER PRIMARY KEY,
    candidate_id   INTEGER NOT NULL REFERENCES candidate(id) ON DELETE CASCADE,
    decided_at     TEXT NOT NULL DEFAULT (datetime('now')),
    verdict        TEXT NOT NULL,               -- accept | reject
    reject_reason  TEXT,                        -- wrong_sku | wrong_size | price_stale | ...
    seconds_spent  REAL
);


-- --------------------------------------------------------- stock & annonces

CREATE TABLE IF NOT EXISTS position (
    id                INTEGER PRIMARY KEY,
    candidate_id      INTEGER NOT NULL REFERENCES candidate(id),
    purchased_at      TEXT NOT NULL,
    received_at       TEXT,
    -- Couperet de retractation. Non vendue a cette date: on retourne, sans discuter.
    -- Le retour rend ~95 % du cout, Vinted 60-75 %: le retour bat Vinted, toujours.
    return_deadline   TEXT,
    cost              REAL NOT NULL,
    status            TEXT NOT NULL DEFAULT 'in_transit',
    -- in_transit | listed | sold | returned | stuck
    sold_at           TEXT,
    sold_platform     TEXT,
    sold_price        REAL,
    net_realized      REAL
);

CREATE INDEX IF NOT EXISTS idx_position_deadline ON position(status, return_deadline);

-- Une paire physique, plusieurs annonces simultanees. Cette table est la source de
-- verite qui empeche la double vente: deux matchs simultanes = une non-livraison =
-- penalite StockX et perte de palier vendeur, donc des points de commission sur
-- toutes les ventes suivantes.
CREATE TABLE IF NOT EXISTS listing (
    id           INTEGER PRIMARY KEY,
    position_id  INTEGER NOT NULL REFERENCES position(id) ON DELETE CASCADE,
    platform     TEXT NOT NULL,
    listed_at    TEXT NOT NULL DEFAULT (datetime('now')),
    price        REAL NOT NULL,
    external_id  TEXT,
    status       TEXT NOT NULL DEFAULT 'active',  -- active | matched | cancelled
    UNIQUE (position_id, platform)
);

CREATE INDEX IF NOT EXISTS idx_listing_active ON listing(status, position_id);


-- ------------------------------------------------------------------- vues

-- File de validation: les candidats a trancher, les plus rentables d'abord.
CREATE VIEW IF NOT EXISTS v_validation_queue AS
SELECT
    c.id,
    s.style_code,
    s.brand,
    s.model,
    s.colorway,
    v.size_key,
    m.name AS merchant,
    m.return_window_days,
    c.landed_cost,
    c.exit_platform,
    c.exit_price,
    c.exit_basis,
    c.edge,
    c.expected_value,
    c.sell_probability,
    c.match_confidence,
    c.offer_url
FROM candidate c
JOIN variant  v ON v.id = c.variant_id
JOIN sku      s ON s.style_code = v.style_code
JOIN merchant m ON m.id = c.merchant_id
WHERE c.status = 'pending' AND c.decision IN ('buy', 'review')
ORDER BY c.expected_value DESC;

-- Paires dont la fenetre de retractation se referme: a arbitrer avant echeance.
CREATE VIEW IF NOT EXISTS v_return_deadlines AS
SELECT
    p.id,
    s.style_code,
    v.size_key,
    p.return_deadline,
    CAST(julianday(p.return_deadline) - julianday('now') AS INTEGER) AS days_left,
    p.cost,
    p.status
FROM position p
JOIN candidate c ON c.id = p.candidate_id
JOIN variant   v ON v.id = c.variant_id
JOIN sku       s ON s.style_code = v.style_code
WHERE p.status IN ('in_transit', 'listed')
ORDER BY p.return_deadline;

-- Taux de retour par marchand: garde-fou anti-blacklist.
CREATE VIEW IF NOT EXISTS v_merchant_return_rate AS
SELECT
    m.name,
    m.max_return_rate,
    COUNT(*) AS positions,
    SUM(CASE WHEN p.status = 'returned' THEN 1 ELSE 0 END) AS returns,
    ROUND(
        CAST(SUM(CASE WHEN p.status = 'returned' THEN 1 ELSE 0 END) AS REAL)
        / NULLIF(COUNT(*), 0), 3
    ) AS return_rate
FROM position p
JOIN candidate c ON c.id = p.candidate_id
JOIN merchant  m ON m.id = c.merchant_id
GROUP BY m.id;
