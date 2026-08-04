"""Tableau de bord: grille taille par taille d'un SKU, en HTML autonome.

La decision d'achat se prend par variante, donc le tableau de bord se lit par
variante. Trois colonnes portent l'essentiel:

- `ventes 90j` et `derniere vente` decident si la variante est seulement negociable.
- `prime` compare la mediane de la taille a celle du SKU. C'est la que vit l'edge:
  les tailles de queue (US 4-5, 13-15) restent disponibles au retail longtemps
  apres le drop, hors radar des bots qui cookent les tailles centrales, et leur
  prime est structurelle puisque l'offre y est rare.
- `verdict` applique les memes gates que le scoring, pour qu'un ecran et une
  decision ne puissent pas diverger.
"""

from __future__ import annotations

import html
import statistics
from dataclasses import dataclass, field
from datetime import datetime, timezone

from .sales import SalesHistory
from .scoring import LiquidityPolicy, assess_liquidity


@dataclass
class SkuView:
    """Un SKU et tout ce qu'il faut pour le rendre."""

    style_code: str
    label: str
    history: SalesHistory
    quotes: dict[str, tuple[float | None, float | None, int]] = field(default_factory=dict)
    currency: str = "EUR"


def _rows(view: SkuView, policy: LiquidityPolicy, asof: datetime) -> list[dict]:
    by_size = view.history.by_size()
    medians = {}
    for size_key, sales in by_size.items():
        recent = [s.amount for s in sales[:5]]
        if recent:
            medians[size_key] = statistics.median(recent)

    reference = statistics.median(medians.values()) if medians else None

    rows = []
    for size_key in sorted(by_size, key=_size_sort_key):
        bid, ask, asks_below = view.quotes.get(size_key, (None, None, 0))
        market = view.history.market_for(
            size_key, highest_bid=bid, lowest_ask=ask, asks_at_or_below=asks_below, asof=asof
        )
        verdict = assess_liquidity(market, policy)
        median = medians.get(size_key)
        rows.append(
            {
                "size": size_key,
                "sales_90d": market.sales_90d,
                "observed": len(by_size[size_key]),
                "last_sale_days": market.last_sale_days,
                "median": median,
                "premium": (median / reference) if median and reference else None,
                "bid": bid,
                "ask": ask,
                "spread": market.spread_pct,
                "passed": verdict.passed,
                "reasons": verdict.reasons,
                "series": [s.amount for s in reversed(by_size[size_key][:12])],
            }
        )
    return rows


def _size_sort_key(size_key: str) -> tuple[str, float]:
    category, _, value = size_key.partition(":")
    try:
        return (category, float(value))
    except ValueError:
        return (category, 0.0)


def _sparkline(series: list[float], width: int = 96, height: int = 24) -> str:
    """Courbe des ventes recentes, de la plus ancienne a la plus recente."""
    if len(series) < 2:
        return '<span class="muted">—</span>'

    low, high = min(series), max(series)
    span = high - low or 1.0
    step = width / (len(series) - 1)
    points = " ".join(
        f"{index * step:.1f},{height - (value - low) / span * (height - 4) - 2:.1f}"
        for index, value in enumerate(series)
    )
    trend = "up" if series[-1] >= series[0] else "down"
    return (
        f'<svg class="spark {trend}" viewBox="0 0 {width} {height}" width="{width}" '
        f'height="{height}" role="img" aria-label="ventes recentes">'
        f'<polyline points="{points}" fill="none" stroke="currentColor" '
        f'stroke-width="1.5" stroke-linejoin="round" stroke-linecap="round"/></svg>'
    )


def _fmt(value, suffix: str = "", digits: int = 2) -> str:
    if value is None:
        return '<span class="muted">—</span>'
    return f"{value:,.{digits}f}{suffix}".replace(",", " ")


def render(
    views: list[SkuView],
    *,
    title: str = "Liquidite par variante",
    policy: LiquidityPolicy | None = None,
    asof: datetime | None = None,
    note: str | None = None,
) -> str:
    """Rend un document HTML autonome (aucune ressource externe)."""
    policy = policy or LiquidityPolicy()
    asof = asof or datetime.now(timezone.utc)

    sections = []
    for view in views:
        rows = _rows(view, policy, asof)
        tradable = sum(1 for r in rows if r["passed"])
        total_sales = sum(r["sales_90d"] for r in rows)

        body = []
        for row in rows:
            premium = row["premium"]
            premium_class = ""
            if premium is not None:
                if premium >= 1.15:
                    premium_class = " class=\"premium\""
                elif premium <= 0.9:
                    premium_class = " class=\"discount\""

            reasons = html.escape(" · ".join(row["reasons"])) if row["reasons"] else ""
            verdict = (
                '<span class="ok">negociable</span>'
                if row["passed"]
                else f'<span class="ko" title="{reasons}">ecartee</span>'
            )
            last_sale = (
                f"{row['last_sale_days']} j" if row["last_sale_days"] is not None else None
            )

            body.append(
                f"<tr><td class=\"size\">{html.escape(row['size'])}</td>"
                f"<td class=\"num\">{row['sales_90d']}</td>"
                f"<td class=\"num muted-cell\">{row['observed']}</td>"
                f"<td class=\"num\">{_fmt(last_sale, digits=0) if last_sale is None else last_sale}</td>"
                f"<td class=\"num\">{_fmt(row['median'])}</td>"
                f"<td class=\"num\"{premium_class}>"
                f"{_fmt(premium * 100 if premium else None, '%', 0)}</td>"
                f"<td class=\"num\">{_fmt(row['bid'])}</td>"
                f"<td class=\"num\">{_fmt(row['ask'])}</td>"
                f"<td class=\"num\">{_fmt(row['spread'] * 100 if row['spread'] else None, '%', 0)}</td>"
                f"<td class=\"spark-cell\">{_sparkline(row['series'])}</td>"
                f"<td>{verdict}</td></tr>"
            )

        truncated = (
            '<p class="warn">Historique tronque par la source: le volume 90 j est '
            "extrapole depuis la fenetre reellement observee.</p>"
            if view.history.truncated
            else ""
        )

        sections.append(
            f"""
      <section>
        <header class="sku">
          <h2>{html.escape(view.label)}</h2>
          <code>{html.escape(view.style_code)}</code>
        </header>
        <div class="stats">
          <div><strong>{len(rows)}</strong><span>variantes</span></div>
          <div><strong>{tradable}</strong><span>negociables</span></div>
          <div><strong>{total_sales}</strong><span>ventes 90 j</span></div>
        </div>
        {truncated}
        <div class="scroll">
          <table>
            <thead><tr>
              <th>taille</th><th class="num">ventes 90j</th><th class="num">obs.</th>
              <th class="num">derniere</th><th class="num">mediane</th>
              <th class="num">prime</th><th class="num">bid</th><th class="num">ask</th>
              <th class="num">spread</th><th>tendance</th><th>verdict</th>
            </tr></thead>
            <tbody>{''.join(body)}</tbody>
          </table>
        </div>
      </section>"""
        )

    banner = f'<p class="note">{html.escape(note)}</p>' if note else ""

    return f"""<!doctype html>
<html lang="fr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title>
<style>
  :root {{
    --bg: #fbfbfa; --fg: #1a1a18; --muted: #76736c; --line: #e4e2dd;
    --card: #ffffff; --ok: #2f6f4f; --ko: #a33a2a; --accent: #b45309;
  }}
  @media (prefers-color-scheme: dark) {{
    :root {{
      --bg: #16161a; --fg: #eceae5; --muted: #918d85; --line: #2c2c32;
      --card: #1d1d22; --ok: #6cc08b; --ko: #e0806f; --accent: #e0a458;
    }}
  }}
  :root[data-theme="dark"] {{
    --bg: #16161a; --fg: #eceae5; --muted: #918d85; --line: #2c2c32;
    --card: #1d1d22; --ok: #6cc08b; --ko: #e0806f; --accent: #e0a458;
  }}
  :root[data-theme="light"] {{
    --bg: #fbfbfa; --fg: #1a1a18; --muted: #76736c; --line: #e4e2dd;
    --card: #ffffff; --ok: #2f6f4f; --ko: #a33a2a; --accent: #b45309;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; padding: 2rem 1.25rem 4rem; background: var(--bg); color: var(--fg);
    font: 15px/1.5 ui-sans-serif, -apple-system, "Segoe UI", Roboto, sans-serif;
  }}
  main {{ max-width: 1100px; margin: 0 auto; }}
  h1 {{ font-size: 1.5rem; margin: 0 0 .25rem; letter-spacing: -.01em; }}
  .sub {{ color: var(--muted); margin: 0 0 2rem; font-size: .9rem; }}
  .note {{
    background: color-mix(in srgb, var(--accent) 12%, transparent);
    border-left: 3px solid var(--accent); padding: .7rem .9rem;
    margin: 0 0 2rem; font-size: .87rem; border-radius: 0 4px 4px 0;
  }}
  .warn {{ color: var(--accent); font-size: .82rem; margin: 0 0 .75rem; }}
  section {{
    background: var(--card); border: 1px solid var(--line);
    border-radius: 10px; padding: 1.25rem; margin-bottom: 1.5rem;
  }}
  .sku {{ display: flex; align-items: baseline; gap: .75rem; flex-wrap: wrap; }}
  .sku h2 {{ font-size: 1.05rem; margin: 0; }}
  .sku code {{ color: var(--muted); font-size: .82rem; }}
  .stats {{ display: flex; gap: 2rem; margin: 1rem 0 1.25rem; }}
  .stats div {{ display: flex; flex-direction: column; }}
  .stats strong {{ font-size: 1.35rem; font-variant-numeric: tabular-nums; }}
  .stats span {{ color: var(--muted); font-size: .78rem; }}
  .scroll {{ overflow-x: auto; }}
  table {{ width: 100%; border-collapse: collapse; font-size: .87rem; }}
  th {{
    text-align: left; font-weight: 500; color: var(--muted); font-size: .76rem;
    text-transform: uppercase; letter-spacing: .04em;
    padding: 0 .6rem .5rem; border-bottom: 1px solid var(--line); white-space: nowrap;
  }}
  td {{ padding: .5rem .6rem; border-bottom: 1px solid var(--line); white-space: nowrap; }}
  tr:last-child td {{ border-bottom: none; }}
  .num {{ text-align: right; font-variant-numeric: tabular-nums; }}
  .size {{ font-weight: 600; }}
  .muted, .muted-cell {{ color: var(--muted); }}
  .premium {{ color: var(--ok); font-weight: 600; }}
  .discount {{ color: var(--muted); }}
  .ok {{ color: var(--ok); }}
  .ko {{ color: var(--ko); cursor: help; }}
  .spark {{ color: var(--muted); display: block; }}
  .spark.up {{ color: var(--ok); }}
  .spark.down {{ color: var(--ko); }}
  .spark-cell {{ width: 100px; }}
  footer {{ color: var(--muted); font-size: .8rem; margin-top: 2rem; }}
</style>
</head>
<body>
<main>
  <h1>{html.escape(title)}</h1>
  <p class="sub">Genere le {asof:%Y-%m-%d %H:%M} UTC · gates: {policy.min_sales_90d}+ ventes/90j,
     derniere vente &lt; {policy.max_last_sale_days} j, spread &lt; {policy.max_spread_pct:.0%}</p>
  {banner}
  {''.join(sections)}
  <footer>
    <p><strong>prime</strong> = mediane de la taille rapportee a la mediane du SKU.
       Au-dessus de 115 %, la taille se paie plus cher que le modele: c'est la ou
       l'offre retail resiste le plus longtemps.</p>
    <p><strong>obs.</strong> = ventes reellement lues. Quand elle est loin sous
       « ventes 90j », le volume affiche est extrapole.</p>
  </footer>
</main>
</body>
</html>"""


def write(views: list[SkuView], path: str, **kwargs) -> str:
    document = render(views, **kwargs)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(document)
    return path
