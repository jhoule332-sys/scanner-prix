"""Archive quotidienne des circulaires autour d'un code postal → historique des prix.

Écrit :
  data/historique.json  tout l'historique (périodes de prix par article et magasin)
  data/resume.json      ce que lit le scanner : meilleurs prix 30 j / 90 j / 365 j par article
Le code postal vient de la variable d'environnement CODE_POSTAL (secret GitHub).
Bibliothèque standard seulement.
"""
import json
import urllib.parse
import os
import sys
import time
import unicodedata
import urllib.request
from datetime import date, timedelta
from pathlib import Path

ICI = Path(__file__).resolve().parent
HISTO = ICI / "data" / "historique.json"
RESUME = ICI / "data" / "resume.json"
MAGASINS = ICI / "data" / "magasins.json"
OVERPASS = ["https://overpass-api.de/api/interpreter", "https://overpass.kumi.systems/api/interpreter",
            "https://maps.mail.ru/osm/tools/overpass/api/interpreter"]
API = "https://backflipp.wishabi.com/flipp"
GARDER_JOURS = 400


def norm(t: str) -> str:
    t = unicodedata.normalize("NFKD", t or "").encode("ascii", "ignore").decode().lower()
    return " ".join("".join(c if c.isalnum() else " " for c in t).split())


def lire(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; scanner-prix/1.0; usage personnel)"})
    with urllib.request.urlopen(req, timeout=40) as r:
        return json.loads(r.read().decode("utf-8"))


def archiver(cp: str, histo: dict) -> int:
    circulaires = lire(f"{API}/flyers?locale=fr-ca&postal_code={cp}").get("flyers", [])
    vus = set(histo["flyers_vus"])
    nouveaux = 0
    for f in circulaires:
        if f["id"] in vus:
            continue
        try:
            articles = lire(f"{API}/flyers/{f['id']}?locale=fr-ca").get("items", [])
        except Exception as e:
            print(f"circulaire {f['id']} ignorée : {e}", file=sys.stderr)
            continue
        magasin = f.get("merchant") or ""
        for a in articles:
            try:
                prix = float(a.get("price") or "")
            except ValueError:
                continue  # « 2 pour 5 $ », prix absent, etc.
            nom = " ".join(x for x in (a.get("brand") or "", a.get("name") or "") if x).strip()
            if not nom or prix <= 0:
                continue
            cle = norm(magasin) + "|" + norm(nom)
            periode = [(a.get("valid_from") or f.get("valid_from") or "")[:10],
                       (a.get("valid_to") or f.get("valid_to") or "")[:10], prix]
            fiche = histo["articles"].setdefault(cle, {"m": magasin, "n": nom, "p": []})
            if periode not in fiche["p"]:
                fiche["p"].append(periode)
        vus.add(f["id"])
        nouveaux += 1
        time.sleep(1)  # poli envers le serveur
    histo["flyers_vus"] = sorted(vus)[-3000:]
    return nouveaux


def elaguer(histo: dict, aujourdhui: date) -> None:
    limite = str(aujourdhui - timedelta(days=GARDER_JOURS))
    for cle in list(histo["articles"]):
        fiche = histo["articles"][cle]
        fiche["p"] = [p for p in fiche["p"] if p[1] >= limite]
        if not fiche["p"]:
            del histo["articles"][cle]


def meilleur(periodes: list, debut: str, fin: str):
    """Plus bas prix parmi les périodes qui chevauchent [debut, fin]."""
    dans = [p for p in periodes if p[0] <= fin and p[1] >= debut]
    if not dans:
        return None
    p = min(dans, key=lambda x: x[2])
    return [p[2], p[0], p[1]]


def resumer(histo: dict, aujourdhui: date) -> dict:
    a = str(aujourdhui)
    fenetres = {k: str(aujourdhui - timedelta(days=j)) for k, j in (("j30", 30), ("j90", 90), ("j365", 365))}
    articles = []
    for fiche in histo["articles"].values():
        ligne = {"m": fiche["m"], "n": fiche["n"]}
        for k, debut in fenetres.items():
            b = meilleur(fiche["p"], debut, a)
            if b:
                ligne[k] = b
        actuel = [p for p in fiche["p"] if p[0] <= a <= p[1]]
        if actuel:
            ligne["actuel"] = min(actuel, key=lambda x: x[2])
        passes = [p for p in fiche["p"] if p[1] < a]
        if passes:
            ligne["dernier"] = max(passes, key=lambda x: x[1])  # dernier spécial terminé
        avenir = [p for p in fiche["p"] if p[0] > a]
        if avenir:
            ligne["avenir"] = min(avenir, key=lambda x: x[2])
        if len(ligne) > 2:
            articles.append(ligne)
    return {"depuis": histo["depuis"], "maj": a, "articles": articles}


def magasins(cp: str) -> None:
    """Liste des épiceries, pharmacies et dépanneurs de la région (OpenStreetMap), une fois par semaine.
    Ce sont des adresses publiques de commerces : le fichier ne contient pas ta position,
    l'app calcule elle-même la distance depuis ton code postal."""
    if MAGASINS.exists():
        vieux = json.loads(MAGASINS.read_text(encoding="utf-8"))
        if (date.today() - date.fromisoformat(vieux.get("maj", "2000-01-01"))).days < 7:
            return
    ua = {"User-Agent": "scanner-prix (archive hebdomadaire)"}
    q = urllib.parse.urlencode({"postalcode": f"{cp[:3]} {cp[3:]}", "country": "ca", "format": "json", "limit": 1})
    with urllib.request.urlopen(urllib.request.Request(f"https://nominatim.openstreetmap.org/search?{q}", headers=ua), timeout=30) as r:
        geo = json.loads(r.read())
    if not geo:
        print("Code postal introuvable sur la carte : liste des magasins non mise à jour.")
        return
    lat, lon = float(geo[0]["lat"]), float(geo[0]["lon"])
    zone = f"(around:70000,{lat},{lon})"
    requete = (f'[out:json][timeout:120];(nwr["shop"~"^(supermarket|convenience|chemist|pharmacy|wholesale|department_store|variety_store)$"]{zone};'
               f'nwr["amenity"="pharmacy"]{zone};);out center tags qt;')
    donnees = None
    for essai in range(6):
        serveur = OVERPASS[essai % len(OVERPASS)]
        try:
            req = urllib.request.Request(serveur, data=urllib.parse.urlencode({"data": requete}).encode(), headers=ua)
            with urllib.request.urlopen(req, timeout=180) as r:
                donnees = json.loads(r.read())
            break
        except Exception as e:   # serveur saturé : on attend et on réessaie ailleurs
            print(f"Overpass {serveur} : {e}")
            time.sleep(30)
    if not donnees:
        print("Carte indisponible : on garde l'ancienne liste des magasins.")
        return
    liste = []
    for e in donnees.get("elements", []):
        t = e.get("tags", {})
        la, lo = e.get("lat", e.get("center", {}).get("lat")), e.get("lon", e.get("center", {}).get("lon"))
        nom = t.get("name") or t.get("brand")
        if la is None or not nom:
            continue
        liste.append({"n": nom, "b": t.get("brand", ""), "v": t.get("addr:city", ""), "la": round(la, 5), "lo": round(lo, 5)})
    MAGASINS.write_text(json.dumps({"maj": str(date.today()), "source": "© OpenStreetMap (ODbL)", "magasins": liste},
                                   ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"{len(liste)} magasins dans la région.")


def main() -> None:
    cp = os.environ.get("CODE_POSTAL", "").replace(" ", "").upper()
    if len(cp) != 6:
        sys.exit("CODE_POSTAL manquant ou invalide (6 caractères, ex. H2X1Y4).")
    aujourdhui = date.today()
    histo = json.loads(HISTO.read_text(encoding="utf-8")) if HISTO.exists() else \
        {"depuis": str(aujourdhui), "flyers_vus": [], "articles": {}}
    try:
        magasins(cp)
    except Exception as e:
        print(f"Magasins non mis à jour : {e}")
    n = archiver(cp, histo)
    elaguer(histo, aujourdhui)
    HISTO.parent.mkdir(exist_ok=True)
    HISTO.write_text(json.dumps(histo, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    resume = resumer(histo, aujourdhui)
    RESUME.write_text(json.dumps(resume, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"{n} nouvelles circulaires, {len(histo['articles'])} articles suivis, "
          f"résumé : {len(resume['articles'])} articles, {RESUME.stat().st_size // 1024} Ko")


if __name__ == "__main__":
    main()
