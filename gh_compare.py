#!/usr/bin/env python3
"""
gh_compare.py - met en une seule page les 3 sources (israeli-prices, il-supermarket-scraper, Kaggle)
pour les 22 supermarches: PRIX puis PROMOS. Lit les fichiers JSON des autres etapes.
Usage: python gh_compare.py DOSSIER   ->  comparaison.txt
"""
import os, sys, json, glob, datetime as dt
from zoneinfo import ZoneInfo

IL = ZoneInfo("Asia/Jerusalem")
DATA = sys.argv[1] if len(sys.argv) > 1 else "data"
OUT = os.environ.get("OUT_FILE") or "comparaison.txt"
ORDER = ["shufersal", "yaynotbitanandcarrefour", "doralon", "freshmarketandsuperdosh", "hazihinam", "keshet",
         "kingstore", "maayan2000", "mahsaniashuknewsource", "netivhased", "osherad", "polizer", "ramilevy",
         "shefabarcartashem", "shukahir", "stopmarket", "tivtaam", "victorynewsource", "yohananof",
         "zolvebegadol", "supersapir", "superyuda"]


def load(p):
    try:
        return json.load(open(p, encoding="utf-8"))
    except Exception:
        return None


def pdate(x):
    if not x:
        return None
    try:
        return dt.datetime.fromisoformat(x)
    except Exception:
        return None


now = dt.datetime.now(IL).replace(tzinfo=None)
mag = load(os.path.join(DATA, "magasins.json"))
scr = {}
for p in sorted(glob.glob(os.path.join(DATA, "scraper_*.json"))):
    j = load(p)
    if j:
        scr[j.get("version", os.path.basename(p))] = j.get("chains", {})
versions = sorted(scr)
L = []
A = L.append


def short(d):
    return d.strftime("%d/%m %H:%M") if d else "?"


def cell_ip(m, kind):
    e = ((mag or {}).get("chains", {}).get(m) or {}).get("direct")
    if not e:
        err = ((mag or {}).get("chains", {}).get(m) or {}).get("errors")
        return "ECHEC", None
    d = pdate(e.get(kind + "_latest"))
    return f"{short(d)} ({e.get(kind + '_stores')})", d


def cell_sc(v, m, kind):
    r = (scr.get(v) or {}).get(m)
    if r is None:
        return "-", None
    if r.get("list_err"):
        return "ECHEC", None
    k = "price_full" if kind == "price" else "promo_full"
    info = r.get(k) or {}
    d = pdate(info.get("latest"))
    dl = r.get("dl_" + kind) or {}
    mark = "ok" if dl.get("ok") else "dl-ECHEC"
    return f"{short(d)} ({info.get('stores')}) {mark}", d


def cell_kg(m, kind):
    e = ((mag or {}).get("chains", {}).get(m) or {}).get("kaggle")
    if not e:
        return "ECHEC", None
    if kind == "price":
        d = pdate(e.get("data_max"))
        return f"{d:%d/%m} ({e.get('stores')})" if d else f"? ({e.get('stores')})", d
    n = e.get("promo_stores")
    return (f"pas de date ({n} mag.)" if n is not None else "pas de date"), None


def table(kind, title):
    A(title)
    heads = ["supermarché", "israeli-prices"] + [f"scraper {v}" for v in versions] + ["Kaggle"] + (["Kaggle en ligne le"] if kind == "price" else [])
    w = [26, 20] + [24] * len(versions) + [14] + ([18] if kind == "price" else [])
    A(" ".join(h.ljust(x) for h, x in zip(heads, w)))
    stats = {h: [0, 0, 0] for h in heads[1:]}   # jour, vieux, echec
    for m in ORDER:
        cells, dates = [], []
        t, d = cell_ip(m, kind)
        cells.append(t)
        dates.append(d)
        for v in versions:
            t, d = cell_sc(v, m, kind)
            cells.append(t)
            dates.append(d)
        t, d = cell_kg(m, kind)
        cells.append(t)
        dates.append(d)
        if kind == "price":
            e = ((mag or {}).get("chains", {}).get(m) or {}).get("kaggle") or {}
            pub = pdate(e.get("published"))
            cells.append(short(pub) if pub else "?")
        A(" ".join([m.ljust(26)] + [c.ljust(x) for c, x in zip(cells, w[1:])]))
        for h, c, d in zip(heads[1:], cells, dates):
            if c == "ECHEC" or c.startswith("-") or "dl-ECHEC" in c and d is None:
                stats[h][2] += 1
            elif d is not None and (now - d).total_seconds() < 24 * 3600:
                stats[h][0] += 1
            elif d is not None:
                stats[h][1] += 1
    A("")
    A("Résumé " + ("prix" if kind == "price" else "promos") + " (moins de 24 h | plus vieux | ne répond pas):")
    for h in heads[1:]:
        if h == "Kaggle en ligne le":
            continue
        a, b, c = stats[h]
        A(f"  {h:24} {a:>2} | {b:>2} | {c:>2}")
    A("")


A(f"COMPARAISON DES 3 SOURCES - {now:%d/%m/%Y %H:%M} (heure d'Israël) - LECTURE SEULE")
A("Chaque case: date et heure du dernier fichier (nombre de magasins). 'ok' = un fichier a bien pu être téléchargé. ECHEC = la source ne répond pas.")
A("Kaggle: la date est celle des données dans le fichier (pas de date pour les promos, qui sont publiées avec les prix).")
A("")
table("price", "1) PRIX (fichiers de prix complets)")
table("promo", "2) PROMOS (fichiers de promos complets)")

A("3) TÉLÉCHARGEMENT TEST avec il-supermarket-scraper (un fichier de prix et un de promos par supermarché)")
for v in versions:
    A(f"--- scraper {v}")
    for m in ORDER:
        r = (scr.get(v) or {}).get(m) or {}
        dp, dq = r.get("dl_price") or {}, r.get("dl_promo") or {}
        def f(d):
            return (f"ok {d.get('mb')} Mo en {d.get('secs')} s" if d.get("ok") else f"ECHEC ({str(d.get('err'))[:60]})") if d else "-"
        A(f"  {m:26} liste: {'ok' if r and not r.get('list_err') else 'ECHEC ' + str(r.get('list_err'))[:60]:14} prix: {f(dp):32} promos: {f(dq)}")
A("")
A("4) ERREURS DES AUTRES ÉTAPES")
for m in ORDER:
    for e in ((mag or {}).get("chains", {}).get(m) or {}).get("errors", []):
        A(f"  {m}: {e}")
if not mag:
    A("  fichier magasins.json absent (l'étape israeli-prices/Kaggle n'a pas fini)")
if not versions:
    A("  aucun fichier scraper_*.json (l'étape il-supermarket-scraper n'a pas fini)")
open(OUT, "w", encoding="utf-8").write("\n".join(L) + "\n")
print("\n".join(L))
