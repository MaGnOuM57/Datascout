"""Installation et diagnostic en une commande.

    python3 bootstrap.py

Verifie l'environnement, lance les tests, sonde les marchands, et ecrit un rapport
unique dans `RAPPORT.TXT`. Rien a interpreter: le fichier se recolle tel quel.

Chaque etape est isolee - une etape qui echoue n'empeche pas les suivantes, et son
echec est lui-meme une information (un reseau qui bloque, un Python trop ancien,
une liste de candidats obsolete).

Optionnel, si une fiche produit StockX est disponible:

    python3 bootstrap.py --stockx "<url ou fichier.html>" --brand adidas
"""

from __future__ import annotations

import argparse
import io
import platform
import subprocess
import sys
import time
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).parent
MIN_PYTHON = (3, 11)


class Tee(io.TextIOBase):
    """Ecrit a la fois a l'ecran et dans le rapport.

    Le sondage de 50 domaines prend plusieurs minutes: avaler sa sortie donnerait
    l'impression d'un script fige. On la duplique donc au lieu de la rediriger.
    """

    def __init__(self, stream):
        self.stream = stream
        self.buffer_text = io.StringIO()

    def write(self, text: str) -> int:
        self.stream.write(text)
        self.stream.flush()
        return self.buffer_text.write(text)

    def getvalue(self) -> str:
        return self.buffer_text.getvalue()


class Report:
    def __init__(self):
        self.lines: list[str] = []

    def section(self, title: str) -> None:
        self.lines += ["", "=" * 72, title, "=" * 72]
        print(f"\n=== {title} ===")

    def write(self, text: str, echo: bool = True) -> None:
        self.lines.append(text)
        if echo:
            print(text)

    def save(self, path: Path) -> None:
        path.write_text("\n".join(self.lines) + "\n", encoding="utf-8")


def step_environment(report: Report) -> bool:
    report.section("ENVIRONNEMENT")
    report.write(f"date      : {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC")
    report.write(f"python    : {sys.version.split()[0]}")
    report.write(f"plateforme: {platform.system()} {platform.release()} ({platform.machine()})")

    if sys.version_info < MIN_PYTHON:
        report.write(
            f"\nARRET: Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]}+ requis, "
            f"{sys.version_info.major}.{sys.version_info.minor} installe."
        )
        return False

    report.write("version OK")
    return True


def step_tests(report: Report) -> None:
    report.section("TESTS")
    try:
        result = subprocess.run(
            [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-t", "."],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=300,
        )
    except (subprocess.SubprocessError, OSError) as exc:
        report.write(f"impossible de lancer les tests: {exc}")
        return

    tail = (result.stderr or result.stdout).strip().splitlines()[-4:]
    report.write("\n".join(tail))
    if result.returncode != 0:
        report.write("\nTESTS EN ECHEC — le rapport reste utile, mais signale-le.")


def step_discover(report: Report, out: Path) -> None:
    report.section("SONDAGE DES MARCHANDS")
    report.write(
        "Chaque ligne = un domaine sonde. On cherche combien repondent en shopify\n"
        "ou sfcc, et si le systeme de taille a pu etre tranche (un '?' = non).\n",
        echo=False,
    )

    from sneakerarb.cli import main as cli_main

    buffer = Tee(sys.stdout)
    started = time.monotonic()
    try:
        with redirect_stdout(buffer):
            cli_main(["discover", "--out", str(out)])
    except SystemExit:
        pass
    except Exception as exc:  # noqa: BLE001 - l'echec est une donnee du rapport
        report.write(f"sondage interrompu: {type(exc).__name__}: {exc}")

    output = buffer.getvalue()
    report.lines.append(output.rstrip() or "(aucune sortie)")
    report.write(f"\ndurée: {time.monotonic() - started:.0f} s")

    if "injoignable" in output and "shopify" not in output:
        report.write(
            "\nAUCUN DOMAINE JOIGNABLE. Soit le reseau bloque les sorties, soit un\n"
            "proxy/VPN intercepte. C'est cette machine qui doit avoir un acces normal."
        )


def step_registry(report: Report, path: Path) -> None:
    report.section("ETAT DU REGISTRE")
    if not path.exists():
        report.write(f"{path} absent — le sondage n'a rien produit.")
        return

    from sneakerarb.cli import main as cli_main

    buffer = Tee(sys.stdout)
    try:
        with redirect_stdout(buffer):
            cli_main(["merchants", str(path)])
    except SystemExit:
        pass
    except Exception as exc:  # noqa: BLE001
        report.write(f"lecture impossible: {exc}")
        return
    report.lines.append(buffer.getvalue().rstrip())


def step_stockx(report: Report, target: str, brand: str) -> None:
    report.section("EXTRACTION STOCKX")
    report.write(
        "Test decisif: si 0 enregistrement, les gates de liquidite n'ont aucune\n"
        "source de donnees tant que la cle API n'est pas delivree.\n",
        echo=False,
    )

    from sneakerarb.cli import main as cli_main

    buffer = Tee(sys.stdout)
    try:
        with redirect_stdout(buffer):
            cli_main(["calibrate", target, "--brand", brand])
    except SystemExit:
        pass
    except Exception as exc:  # noqa: BLE001
        report.write(f"calibrage interrompu: {type(exc).__name__}: {exc}")
    report.lines.append(buffer.getvalue().rstrip() or "(aucune sortie)")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stockx", help="URL d'une fiche produit, ou fichier HTML local")
    parser.add_argument("--brand", default="adidas")
    parser.add_argument("--merchants", default="merchants.json")
    parser.add_argument("--out", default="RAPPORT.TXT")
    parser.add_argument("--skip-network", action="store_true")
    args = parser.parse_args(argv)

    sys.path.insert(0, str(ROOT))
    report = Report()
    report.write("RAPPORT sneaker-arb", echo=False)

    if not step_environment(report):
        report.save(ROOT / args.out)
        print(f"\nrapport: {ROOT / args.out}")
        return 1

    step_tests(report)

    merchants = ROOT / args.merchants
    if args.skip_network:
        report.section("SONDAGE DES MARCHANDS")
        report.write("ignore (--skip-network)")
    else:
        step_discover(report, merchants)
        step_registry(report, merchants)

    if args.stockx:
        step_stockx(report, args.stockx, args.brand)
    else:
        report.section("EXTRACTION STOCKX")
        report.write(
            "non teste. Relancer avec:\n"
            '  python3 bootstrap.py --stockx "<url fiche>" --brand adidas'
        )

    report.section("SUITE")
    report.write(
        "1. Recoller ce fichier dans la conversation.\n"
        "2. Relever les durees de retractation des marchands exploitables\n"
        "   (dans leurs CGV) et les reporter dans merchants.json:\n"
        "   return_window_days + return_window_verified: true\n"
        "   C'est l'entree qui pese le plus lourd dans le score."
    )

    path = ROOT / args.out
    report.save(path)
    print(f"\n{'=' * 72}\nrapport ecrit: {path}\nrecolle-le dans la conversation.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
