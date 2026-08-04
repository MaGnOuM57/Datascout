"""Ligne de commande: collecte des historiques, puis rendu du tableau de bord.

    python3 -m sneakerarb.cli calibrate  <url>
    python3 -m sneakerarb.cli collect    <url> [<url> ...] --brand adidas --out data/
    python3 -m sneakerarb.cli dashboard  data/*.json --out dashboard.html

Collecte et rendu sont separes volontairement: la collecte doit tourner depuis une
machine et une IP residentielle, le rendu peut tourner n'importe ou, sur les JSON
deja recuperes.

`calibrate` d'abord, toujours: il verifie en une commande que l'heuristique
d'extraction tape au bon endroit avant de lancer quoi que ce soit en volume.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from .connectors.http import CrawlBudget, HttpFetcher
from .dashboard import SkuView, write
from .sales import SalesHistory, build_history
from .sizes import Category, SizeSystem
from .sources.stockx_web import (
    StockXPageSource,
    calibrate,
    extract_embedded_json,
    find_sale_records,
    find_style_code,
)


def _fetcher(args) -> HttpFetcher:
    return HttpFetcher(
        budget=CrawlBudget(max_requests=args.max_requests),
        min_interval=args.interval,
    )


def _source(args) -> StockXPageSource:
    return StockXPageSource(
        brand=args.brand,
        category=Category(args.category),
        size_system=SizeSystem(args.size_system),
        currency=args.currency,
    )


def cmd_calibrate(args) -> int:
    html = (
        Path(args.target).read_text(encoding="utf-8")
        if Path(args.target).exists()
        else _fetcher(args).get_text(args.target)
    )
    report = calibrate(html)
    print(report.render())

    style_code = None
    for blob in extract_embedded_json(html):
        style_code = find_style_code(blob, args.brand)
        if style_code:
            break
    print(f"style code detecte : {style_code or 'aucun'}")

    if not report.records:
        print(
            "\nSi la page ne contient aucun enregistrement, l'historique est charge "
            "en second temps par le navigateur. Deux options: enregistrer le HTML "
            "apres rendu (DevTools > Copy outer HTML) et le passer a cette commande, "
            "ou repointer l'heuristique via AMOUNT_KEYS / DATE_KEYS / SIZE_KEYS."
        )
        return 1
    return 0


def cmd_collect(args) -> int:
    fetcher = _fetcher(args)
    source = _source(args)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    failures = 0
    for url in args.urls:
        try:
            html = Path(url).read_text(encoding="utf-8") if Path(url).exists() else fetcher.get_text(url)
        except Exception as exc:  # noqa: BLE001
            print(f"[ko] {url}: {exc}", file=sys.stderr)
            failures += 1
            continue

        blobs = extract_embedded_json(html)
        style_code = args.style_code or next(
            (code for blob in blobs for code in [find_style_code(blob, args.brand)] if code),
            None,
        )
        if not style_code:
            print(f"[ko] {url}: style code introuvable, page ignoree", file=sys.stderr)
            failures += 1
            continue

        records = [r for blob in blobs for r in find_sale_records(blob)]
        history = source.from_records(records, style_code)
        if not history.sales:
            print(f"[!!] {style_code}: aucune vente exploitable ({len(records)} bruts)")
            failures += 1
            continue

        path = out_dir / f"{style_code}.json"
        path.write_text(_dump(history, args.label or style_code, url), encoding="utf-8")
        print(
            f"[ok] {style_code}: {len(history.sales)} ventes, "
            f"{len(history.sizes())} tailles -> {path}"
        )

    return 1 if failures and not args.keep_going else 0


def _dump(history: SalesHistory, label: str, url: str) -> str:
    return json.dumps(
        {
            "style_code": history.style_code,
            "label": label,
            "source_url": url,
            "collected_at": datetime.now(timezone.utc).isoformat(),
            "truncated": history.truncated,
            "sales": [
                {
                    "size_key": s.size_key,
                    "amount": s.amount,
                    "sold_at": s.sold_at.isoformat(),
                    "currency": s.currency,
                }
                for s in history.sales
            ],
        },
        indent=2,
        ensure_ascii=False,
    )


def _load(path: Path) -> SkuView:
    payload = json.loads(path.read_text(encoding="utf-8"))
    history = build_history(
        payload["style_code"], payload.get("sales", []), truncated=payload.get("truncated", False)
    )
    quotes = {
        size: (q.get("bid"), q.get("ask"), int(q.get("asks", 0)))
        for size, q in (payload.get("quotes") or {}).items()
    }
    return SkuView(
        style_code=payload["style_code"],
        label=payload.get("label") or payload["style_code"],
        history=history,
        quotes=quotes,
    )


def cmd_dashboard(args) -> int:
    views = [_load(Path(p)) for p in args.inputs]
    if not views:
        print("aucun historique en entree", file=sys.stderr)
        return 1
    write(views, args.out, title=args.title, note=args.note)
    print(f"{args.out} ({len(views)} SKU, {sum(len(v.history.sales) for v in views)} ventes)")
    return 0


def cmd_discover(args) -> int:
    from .connectors import registry
    from .connectors.discovery import dump_registry, probe, to_registry_entry

    fetcher = _fetcher(args)
    candidates = (
        [{"domain": d, "country": "??", "name": ""} for d in args.domains]
        if args.domains
        else list(registry.load_candidates(args.candidates))
    )

    entries, unusable = [], 0
    for candidate in candidates:
        result = probe(candidate["domain"], fetcher)
        print(result.render())
        if not result.usable and not result.platform:
            unusable += 1
            continue
        try:
            entries.append(
                to_registry_entry(
                    result, country=candidate.get("country", "??"), name=candidate.get("name", "")
                )
            )
        except ValueError:
            unusable += 1

    Path(args.out).write_text(dump_registry(entries), encoding="utf-8")
    print(f"\n{len(entries)} marchands retenus, {unusable} ecartes -> {args.out}")
    print(
        "\nDeux champs restent a remplir a la main pour chaque fiche:\n"
        "  return_window_days  — dans les CGV. C'est l'entree qui pese le plus lourd\n"
        "                        dans le score: 60 j valent mieux que 5 EUR d'ecart.\n"
        "  size_system         — quand la detection n'a pas tranche. Une boutique UK\n"
        "                        lue en EU decale toutes les pointures."
    )
    return 0


def cmd_shop(args) -> int:
    """Mesure ce que le canal Shop rend pour une reference, et en tire des candidats."""
    from .connectors import registry
    from .sources.shop_app import ShopDiscovery, analyze, looks_like_the_right_product

    payload = (
        Path(args.target).read_text(encoding="utf-8")
        if Path(args.target).exists()
        else _fetcher(args).get_text(args.target)
    )
    hits, report = analyze(payload, args.style_code or "?")
    print(report.render())

    if args.style_code:
        matched = [h for h in hits if looks_like_the_right_product(h, args.style_code, args.brand)]
        print(
            f"  dont la bonne reference : {len(matched)}"
            f" (un moteur de recherche rend des approchants)"
        )
        hits = matched or hits

    known = {c["domain"] for c in registry.load_candidates()}
    candidates = ShopDiscovery(brand=args.brand).candidates(hits, known=known)
    if not candidates:
        print("\naucun marchand nouveau")
        return 0

    print(f"\n{len(candidates)} marchands absents de la liste de candidats:")
    for candidate in candidates:
        print(f"  {candidate['domain']}")

    if args.append:
        path = Path(args.append)
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["candidates"].extend(candidates)
        path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"\najoutes a {path} — les sonder avec `discover` avant tout usage")
    else:
        print("\n--append <fichier> pour les ajouter a la liste de candidats")
    return 0


def cmd_review(args) -> int:
    from . import db as database
    from .review import ReviewService, serve

    conn = database.connect(args.db)
    pending = ReviewService(conn).counts()["pending"]
    if not pending:
        print("file vide — lancer un passage de crawl d'abord")
        return 1
    print(f"{pending} candidats en attente")
    serve(conn, port=args.port)
    return 0


def cmd_merchants(args) -> int:
    from .connectors import registry

    entries = registry.load(args.path)
    print(registry.report(entries))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="sneakerarb", description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    def add_common(sub):
        sub.add_argument("--brand", default="adidas")
        sub.add_argument("--category", default="men", choices=[c.value for c in Category])
        sub.add_argument("--size-system", default="US", choices=[s.value for s in SizeSystem])
        sub.add_argument("--currency", default="EUR")
        sub.add_argument("--interval", type=float, default=6.0,
                         help="secondes entre deux requetes (defaut: 6, volontairement lent)")
        sub.add_argument("--max-requests", type=int, default=200)

    calibrate_cmd = subparsers.add_parser(
        "calibrate", help="verifie l'extraction sur une page (URL ou fichier HTML)"
    )
    calibrate_cmd.add_argument("target")
    add_common(calibrate_cmd)
    calibrate_cmd.set_defaults(func=cmd_calibrate)

    collect_cmd = subparsers.add_parser("collect", help="collecte des historiques de ventes")
    collect_cmd.add_argument("urls", nargs="+", help="URLs de fiches, ou fichiers HTML locaux")
    collect_cmd.add_argument("--out", default="data")
    collect_cmd.add_argument("--label")
    collect_cmd.add_argument("--style-code", help="force le code au lieu de le detecter")
    collect_cmd.add_argument("--keep-going", action="store_true")
    add_common(collect_cmd)
    collect_cmd.set_defaults(func=cmd_collect)

    dashboard_cmd = subparsers.add_parser("dashboard", help="rend le tableau de bord HTML")
    dashboard_cmd.add_argument("inputs", nargs="+")
    dashboard_cmd.add_argument("--out", default="dashboard.html")
    dashboard_cmd.add_argument("--title", default="Liquidite par variante")
    dashboard_cmd.add_argument("--note")
    dashboard_cmd.set_defaults(func=cmd_dashboard)

    discover_cmd = subparsers.add_parser(
        "discover", help="sonde des domaines et genere le registre marchands"
    )
    discover_cmd.add_argument("domains", nargs="*", help="domaines a sonder (defaut: la liste EU)")
    discover_cmd.add_argument("--candidates", help="fichier de candidats alternatif")
    discover_cmd.add_argument("--out", default="merchants.json")
    discover_cmd.add_argument("--interval", type=float, default=2.0)
    discover_cmd.add_argument("--max-requests", type=int, default=400)
    discover_cmd.set_defaults(func=cmd_discover)

    shop_cmd = subparsers.add_parser(
        "shop", help="decouvre des marchands via une reponse du canal Shop"
    )
    shop_cmd.add_argument("target", help="fichier de reponse sauvegarde, ou URL")
    shop_cmd.add_argument("--style-code", help="filtre sur la bonne reference")
    shop_cmd.add_argument("--append", help="ajoute les nouveaux domaines a ce fichier")
    add_common(shop_cmd)
    shop_cmd.set_defaults(func=cmd_shop)

    review_cmd = subparsers.add_parser(
        "review", help="ouvre la file de validation au clavier"
    )
    review_cmd.add_argument("--db", default="sneakerarb.db")
    review_cmd.add_argument("--port", type=int, default=8765)
    review_cmd.set_defaults(func=cmd_review)

    merchants_cmd = subparsers.add_parser(
        "merchants", help="etat du registre: exploitables et champs a completer"
    )
    merchants_cmd.add_argument("path", default="merchants.json", nargs="?")
    merchants_cmd.set_defaults(func=cmd_merchants)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
