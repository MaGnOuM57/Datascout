"""File de validation: service, API et interface clavier.

C'est la brique qui deplace le plafond de debit du systeme. Le crawl peut sortir
500 candidats par jour, le goulot reste l'humain qui valide chaque appariement
avant achat. A 60 secondes par item on plafonne a 10 paires/semaine; a 5 secondes
on passe a 50 sans y consacrer plus de temps.

Deux consequences de conception:

- L'interface est pilotee au clavier et affiche tout ce qui decide, sur un seul
  ecran: pas de scroll, pas de clic, pas de navigation.
- Chaque decision est un **label**, pas un log. `stats()` mesure la precision par
  tranche de confiance et en deduit le seuil au-dessus duquel l'appariement peut
  passer sans validation humaine. C'est ce qui rend le goulot temporaire.

Le serveur est volontairement local et mono-utilisateur: il manipule des decisions
d'achat, il n'a rien a faire sur un reseau.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlparse

# Motifs de rejet. La repartition dit ou le matcher se trompe: beaucoup de
# wrong_size pointe une charte de pointures a corriger, beaucoup de price_stale
# pointe une frequence de crawl trop basse.
REJECT_REASONS = {
    "1": ("wrong_sku", "mauvaise reference"),
    "2": ("wrong_size", "mauvaise taille"),
    "3": ("category_mismatch", "mauvais rayon (enfant/femme)"),
    "4": ("price_stale", "prix ou stock perime"),
    "5": ("other", "autre"),
}


@dataclass
class ReviewService:
    """Logique de la file, independante du transport pour rester testable."""

    conn: sqlite3.Connection

    def queue(self, limit: int = 50) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM v_validation_queue LIMIT ?", (limit,)
        ).fetchall()
        return [dict(row) for row in rows]

    def counts(self) -> dict[str, int]:
        row = self.conn.execute(
            """
            SELECT
                SUM(CASE WHEN status = 'pending'   THEN 1 ELSE 0 END) AS pending,
                SUM(CASE WHEN status = 'validated' THEN 1 ELSE 0 END) AS validated,
                SUM(CASE WHEN status = 'rejected'  THEN 1 ELSE 0 END) AS rejected
            FROM candidate
            """
        ).fetchone()
        return {key: int(row[key] or 0) for key in ("pending", "validated", "rejected")}

    def decide(
        self,
        candidate_id: int,
        verdict: str,
        *,
        reason: str | None = None,
        seconds: float | None = None,
    ) -> dict:
        if verdict not in ("accept", "reject"):
            raise ValueError(f"verdict invalide: {verdict!r}")

        exists = self.conn.execute(
            "SELECT status FROM candidate WHERE id = ?", (candidate_id,)
        ).fetchone()
        if exists is None:
            raise ValueError(f"candidat inconnu: {candidate_id}")

        self.conn.execute(
            """
            INSERT INTO validation (candidate_id, verdict, reject_reason, seconds_spent)
            VALUES (?, ?, ?, ?)
            """,
            (candidate_id, verdict, reason, seconds),
        )
        self.conn.execute(
            "UPDATE candidate SET status = ? WHERE id = ?",
            ("validated" if verdict == "accept" else "rejected", candidate_id),
        )
        self.conn.commit()
        return {"ok": True, "counts": self.counts()}

    def undo(self, candidate_id: int) -> dict:
        """Annule la derniere decision. Indispensable a 5 secondes par item:
        a cette cadence, la faute de frappe est la norme, pas l'exception."""
        row = self.conn.execute(
            "SELECT id FROM validation WHERE candidate_id = ? ORDER BY id DESC LIMIT 1",
            (candidate_id,),
        ).fetchone()
        if row is None:
            raise ValueError(f"aucune decision a annuler pour {candidate_id}")

        self.conn.execute("DELETE FROM validation WHERE id = ?", (row["id"],))
        self.conn.execute(
            "UPDATE candidate SET status = 'pending' WHERE id = ?", (candidate_id,)
        )
        self.conn.commit()
        return {"ok": True, "counts": self.counts()}

    def stats(self, buckets: int = 5) -> dict:
        from .db import matcher_precision

        precision = matcher_precision(self.conn, buckets=buckets)
        row = self.conn.execute(
            "SELECT COUNT(*) AS n, AVG(seconds_spent) AS avg_seconds FROM validation"
        ).fetchone()

        return {
            "decisions": int(row["n"] or 0),
            "avg_seconds": round(row["avg_seconds"], 1) if row["avg_seconds"] else None,
            "precision": precision,
            "auto_approve_from": self.auto_approve_threshold(precision),
        }

    @staticmethod
    def auto_approve_threshold(
        precision: list[dict], min_samples: int = 30, min_precision: float = 1.0
    ) -> float | None:
        """Seuil de confiance au-dessus duquel l'appariement peut passer sans humain.

        Exige une tranche sans aucun rejet ET un echantillon suffisant. Tant que les
        deux ne sont pas reunis, renvoie None: relever le seuil sur trois validations
        reviendrait a automatiser une intuition.
        """
        eligible = [
            bucket
            for bucket in precision
            if bucket["n"] >= min_samples
            and bucket["precision"] is not None
            and bucket["precision"] >= min_precision
        ]
        if not eligible:
            return None
        return min(bucket["confidence_from"] for bucket in eligible)


# ------------------------------------------------------------------ transport


class _Handler(BaseHTTPRequestHandler):
    service: ReviewService

    def log_message(self, *args):  # silence: la sortie utile est dans le terminal
        pass

    def _send(self, payload, status: int = 200, content_type: str = "application/json"):
        body = (
            payload.encode("utf-8")
            if isinstance(payload, str)
            else json.dumps(payload).encode("utf-8")
        )
        self.send_response(status)
        self.send_header("Content-Type", f"{content_type}; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/":
            return self._send(PAGE, content_type="text/html")
        if path == "/api/queue":
            return self._send(
                {"items": self.service.queue(), "counts": self.service.counts()}
            )
        if path == "/api/stats":
            return self._send(self.service.stats())
        return self._send({"error": "not found"}, 404)

    def do_POST(self):
        path = urlparse(self.path).path
        length = int(self.headers.get("Content-Length") or 0)
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            return self._send({"error": "json invalide"}, 400)

        try:
            if path == "/api/decision":
                return self._send(
                    self.service.decide(
                        int(payload["candidate_id"]),
                        payload["verdict"],
                        reason=payload.get("reason"),
                        seconds=payload.get("seconds"),
                    )
                )
            if path == "/api/undo":
                return self._send(self.service.undo(int(payload["candidate_id"])))
        except (KeyError, TypeError, ValueError) as exc:
            return self._send({"error": str(exc)}, 400)

        return self._send({"error": "not found"}, 404)


def serve(conn: sqlite3.Connection, port: int = 8765, host: str = "127.0.0.1") -> None:
    handler = type("Handler", (_Handler,), {"service": ReviewService(conn)})
    server = HTTPServer((host, port), handler)
    print(f"file de validation : http://{host}:{port}")
    print("  A / fleche droite  accepter        R / fleche gauche  rejeter")
    print("  1-5                motif de rejet  U                  annuler")
    print("  Ctrl+C pour arreter")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\narret")
    finally:
        server.server_close()


PAGE = """<!doctype html>
<html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>File de validation</title>
<style>
  :root{--bg:#fbfbfa;--fg:#1a1a18;--muted:#76736c;--line:#e4e2dd;--card:#fff;
        --ok:#2f6f4f;--ko:#a33a2a;--accent:#b45309}
  @media (prefers-color-scheme:dark){:root{--bg:#16161a;--fg:#eceae5;--muted:#918d85;
        --line:#2c2c32;--card:#1d1d22;--ok:#6cc08b;--ko:#e0806f;--accent:#e0a458}}
  *{box-sizing:border-box}
  body{margin:0;padding:1.5rem 1rem 3rem;background:var(--bg);color:var(--fg);
       font:15px/1.5 ui-sans-serif,-apple-system,"Segoe UI",Roboto,sans-serif}
  main{max-width:820px;margin:0 auto}
  .bar{display:flex;justify-content:space-between;align-items:baseline;
       color:var(--muted);font-size:.82rem;margin-bottom:1rem}
  .card{background:var(--card);border:1px solid var(--line);border-radius:12px;
        padding:1.5rem;margin-bottom:1rem}
  h2{margin:0 0 .2rem;font-size:1.15rem}
  code{color:var(--muted);font-size:.85rem}
  .grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(120px,1fr));
        gap:1rem;margin:1.4rem 0}
  .grid div{display:flex;flex-direction:column}
  .grid strong{font-size:1.25rem;font-variant-numeric:tabular-nums}
  .grid span{color:var(--muted);font-size:.74rem;text-transform:uppercase;
             letter-spacing:.04em}
  .good{color:var(--ok)} .bad{color:var(--ko)}
  .row{display:flex;gap:1.5rem;flex-wrap:wrap;color:var(--muted);font-size:.85rem;
       border-top:1px solid var(--line);padding-top:1rem}
  .row b{color:var(--fg);font-weight:600}
  a{color:var(--accent)}
  .keys{display:flex;gap:.5rem;flex-wrap:wrap;margin-top:1rem}
  .key{border:1px solid var(--line);border-radius:6px;padding:.35rem .6rem;
       font-size:.78rem;color:var(--muted)}
  .key b{color:var(--fg)}
  .empty{text-align:center;padding:3rem 1rem;color:var(--muted)}
  .flash{position:fixed;bottom:1.5rem;left:50%;transform:translateX(-50%);
         background:var(--card);border:1px solid var(--line);border-radius:8px;
         padding:.6rem 1rem;font-size:.85rem;opacity:0;transition:opacity .15s}
  .flash.on{opacity:1}
  .pending{position:fixed;inset:auto 0 0 0;height:3px;background:var(--line)}
  .pending i{display:block;height:100%;background:var(--accent);transition:width .2s}
</style></head><body>
<main>
  <div class="bar"><span id="progress">chargement…</span><span id="rate"></span></div>
  <div id="card"></div>
  <div class="keys">
    <span class="key"><b>A</b> / &rarr; accepter</span>
    <span class="key"><b>R</b> / &larr; rejeter</span>
    <span class="key"><b>1</b> reference</span>
    <span class="key"><b>2</b> taille</span>
    <span class="key"><b>3</b> rayon</span>
    <span class="key"><b>4</b> prix perime</span>
    <span class="key"><b>U</b> annuler</span>
  </div>
</main>
<div class="flash" id="flash"></div>
<div class="pending"><i id="bar" style="width:0"></i></div>
<script>
const REASONS={"1":"wrong_sku","2":"wrong_size","3":"category_mismatch",
               "4":"price_stale","5":"other"};
let items=[],i=0,shown=0,done=0,t0=Date.now(),last=null;

const eur=v=>v==null?"—":Number(v).toFixed(2)+" €";
const pct=v=>v==null?"—":Math.round(v*100)+" %";

async function load(){
  const r=await fetch("/api/queue"); const d=await r.json();
  items=d.items; i=0; render();
}
function render(){
  const c=document.getElementById("card");
  if(i>=items.length){
    c.innerHTML='<div class="empty">File vide. Relancer un passage de crawl.</div>';
    document.getElementById("progress").textContent=done+" traites";
    return;
  }
  const it=items[i]; t0=Date.now(); shown=it.id;
  const edgeClass=it.edge>0?"good":"bad";
  c.innerHTML=`<div class="card">
    <h2>${it.brand||""} ${it.model||""}</h2>
    <code>${it.style_code} · ${it.size_key}</code>
    <div class="grid">
      <div><strong>${eur(it.landed_cost)}</strong><span>achat livre</span></div>
      <div><strong>${eur(it.exit_price)}</strong><span>${it.exit_basis}</span></div>
      <div><strong class="${edgeClass}">${eur(it.edge)}</strong><span>marge</span></div>
      <div><strong>${pct(it.sell_probability)}</strong><span>p(vente)</span></div>
      <div><strong>${eur(it.expected_value)}</strong><span>esperance</span></div>
    </div>
    <div class="row">
      <span>marchand <b>${it.merchant}</b></span>
      <span>retour <b>${it.return_window_days} j</b></span>
      <span>sortie <b>${it.exit_platform}</b></span>
      <span>confiance <b>${pct(it.match_confidence)}</b></span>
      ${it.offer_url?`<a href="${it.offer_url}" target="_blank" rel="noopener">ouvrir la fiche ↗</a>`:""}
    </div></div>`;
  document.getElementById("progress").textContent=
    `${i+1} / ${items.length} · ${done} traites`;
  document.getElementById("bar").style.width=(i/items.length*100)+"%";
}
function flash(msg){
  const f=document.getElementById("flash");
  f.textContent=msg; f.classList.add("on");
  clearTimeout(f._t); f._t=setTimeout(()=>f.classList.remove("on"),1200);
}
async function decide(verdict,reason){
  if(i>=items.length) return;
  const id=items[i].id, seconds=(Date.now()-t0)/1000;
  await fetch("/api/decision",{method:"POST",headers:{"Content-Type":"application/json"},
    body:JSON.stringify({candidate_id:id,verdict,reason,seconds})});
  last=id; done++; i++;
  const avg=done?((Date.now()-window._start)/1000/done).toFixed(1):0;
  document.getElementById("rate").textContent=avg+" s / item";
  flash(verdict==="accept"?"accepte":"rejete"+(reason?" · "+reason:""));
  render();
}
async function undo(){
  if(last==null){flash("rien a annuler");return;}
  await fetch("/api/undo",{method:"POST",headers:{"Content-Type":"application/json"},
    body:JSON.stringify({candidate_id:last})});
  done--; i=Math.max(0,i-1); last=null; flash("annule"); render();
}
window._start=Date.now();
addEventListener("keydown",e=>{
  const k=e.key.toLowerCase();
  if(k==="a"||e.key==="ArrowRight") {e.preventDefault(); decide("accept",null);}
  else if(k==="r"||e.key==="ArrowLeft") {e.preventDefault(); decide("reject","other");}
  else if(REASONS[k]) {e.preventDefault(); decide("reject",REASONS[k]);}
  else if(k==="u") {e.preventDefault(); undo();}
});
load();
</script></body></html>"""
