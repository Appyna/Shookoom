#!/usr/bin/env python3
"""
gh_scraper.py - TEST DE L'OUTIL il-supermarket-scraper (LECTURE SEULE) pour les 22 supermarches.

Pour chaque supermarche:
  1. liste les fichiers du site (sans rien telecharger): date du dernier fichier de PRIX COMPLET et de
     PROMOS COMPLET, nombre de magasins
  2. telecharge UN fichier de prix complet et UN fichier de promos complet (test de telechargement)
Ecrit scraper_<version>.json (lu ensuite par gh_compare.py)
Variables: SCRAPER_VERSION (juste pour le nom), PARALLEL, LIST_TIMEOUT, DL_TIMEOUT
"""
import os, sys, re, json, time, asyncio, shutil, logging, datetime as dt, collections, traceback, tempfile

VERSION = os.environ.get("SCRAPER_VERSION") or "inconnue"
OUT = os.environ.get("OUT_JSON") or f"scraper_{VERSION}.json"
PARALLEL = int(os.environ.get("PARALLEL") or "4")
LIST_TIMEOUT = int(os.environ.get("LIST_TIMEOUT") or "300")
DL_TIMEOUT = int(os.environ.get("DL_TIMEOUT") or "240")

CLASSES = {
    "shufersal": "Shufersal", "yaynotbitanandcarrefour": "YaynotBitanAndCarrefour", "doralon": "DorAlon",
    "freshmarketandsuperdosh": "FreshMarketAndSuperDosh", "hazihinam": "HaziHinam", "keshet": "Keshet",
    "kingstore": "KingStore", "maayan2000": "Maayan2000", "mahsaniashuknewsource": "MahsaniAShukNewSource",
    "netivhased": "NetivHased", "osherad": "Osherad", "polizer": "Polizer", "ramilevy": "RamiLevy",
    "shefabarcartashem": "ShefaBarcartAshem", "shukahir": "ShukAhir", "stopmarket": "StopMarket",
    "tivtaam": "TivTaam", "victorynewsource": "VictoryNewSource", "yohananof": "Yohananof",
    "zolvebegadol": "ZolVeBegadol", "supersapir": "SuperSapir", "superyuda": "SuperYuda",
}


def say(s=""):
    print(s, flush=True)


def get_class(slug):
    import il_supermarket_scarper.scrappers as allsc
    return getattr(allsc, CLASSES[slug])


# ---------------------------------------------------------------- lecture des noms de fichiers
NAME_RE = re.compile(r"^([A-Za-z]+)(\d{13})-(.+?)(?:\.(?:gz|xml|zip))?$", re.I)


def parse_name(name):
    """(type, magasin, date) a partir du nom du fichier"""
    low = name.lower()
    if low.startswith("pricefull"):
        ft = "price_full"
    elif low.startswith("promofull"):
        ft = "promo_full"
    elif low.startswith("price"):
        ft = "price"
    elif low.startswith("promo"):
        ft = "promo"
    elif low.startswith("store"):
        ft = "store"
    else:
        ft = None
    m = NAME_RE.match(name)
    if not m:
        return ft, None, None
    segs = m.group(3).split("-")
    di = next((i for i, s in enumerate(segs) if len(s) in (8, 12) and s.isdigit()), None)
    store = pub = None
    if di is not None:
        if di >= 2:
            store = segs[di - 1]
        elif di == 1 and ft not in ("store", None):
            store = segs[0]
        seg = segs[di]
        try:
            if len(seg) == 12:
                pub = dt.datetime.strptime(seg, "%Y%m%d%H%M")
            else:
                pub = dt.datetime.strptime(seg, "%Y%m%d")
                nxt = segs[di + 1] if di + 1 < len(segs) else ""
                if len(nxt) == 6 and nxt.isdigit():
                    pub = dt.datetime.strptime(seg + nxt, "%Y%m%d%H%M%S")
        except ValueError:
            pub = None
    return ft, store, pub


def entry_name_and_pub(e):
    name = getattr(e, "name", None)
    pub = getattr(e, "published_at", None)
    if name is None and isinstance(e, dict):
        name = e.get("name") or e.get("FileNm") or e.get("fname")
        pub = e.get("published_at")
    if name is None and isinstance(e, (tuple, list)):
        name = next((x for x in e if isinstance(x, str)), None)
    if name is None:
        return None, None
    name = str(name).rsplit("/", 1)[-1]
    pd = None
    if pub:
        try:
            pd = dt.datetime.fromisoformat(str(pub))
        except Exception:
            pd = None
    return name, pd


def norm_id(s):
    s = str(s or "").strip()
    return str(int(s)) if s.isdigit() else s


def summarize(entries):
    by = {"price_full": {}, "promo_full": {}}
    counts = collections.Counter()
    for e in entries:
        name, pub = entry_name_and_pub(e)
        if not name:
            continue
        ft, store, pub2 = parse_name(name)
        counts[ft] += 1
        if ft not in by or not store:
            continue
        p = pub2 or pub
        sid = norm_id(store)
        if sid not in by[ft] or (p and (by[ft][sid] is None or p > by[ft][sid])):
            by[ft][sid] = p
    out = {"n_files": sum(counts.values())}
    for ft in ("price_full", "promo_full"):
        dates = [p for p in by[ft].values() if p]
        out[ft] = {"stores": len(by[ft]), "files": counts[ft],
                   "latest": max(dates).isoformat() if dates else None,
                   "oldest_store": min(dates).isoformat() if dates else None}
    return out


# ---------------------------------------------------------------- une chaine
async def one_chain(slug, tmp, sem):
    async with sem:
        res = {"slug": slug}
        folder = os.path.join(tmp, slug)
        os.makedirs(folder, exist_ok=True)
        t0 = time.time()
        try:
            from il_supermarket_scarper.utils import DiskFileOutput
            from il_supermarket_scarper.utils.scraping.state import FilterState
            cls = get_class(slug)

            def make():
                return cls(file_output=DiskFileOutput(storage_path=folder))

            entries = []

            async def lst():
                sc = make()
                async for fe in sc.collect_files_details_from_site(FilterState(), files_types=None):
                    entries.append(fe)
                    if len(entries) >= 200000:
                        break
            await asyncio.wait_for(lst(), LIST_TIMEOUT)
            res.update(summarize(entries))
            res["list_secs"] = round(time.time() - t0)
            if res["n_files"] == 0:
                res["list_err"] = "le site ne liste aucun fichier"
        except Exception as e:
            res["list_err"] = f"{type(e).__name__}: {str(e)[:160]}"
        # ---- test de telechargement (un fichier de chaque)
        for key, kind, label in (("dl_price", "PRICE_FULL_FILE", "pricefull"), ("dl_promo", "PROMO_FULL_FILE", "promofull")):
            d = {"ok": False}
            t1 = time.time()
            try:
                from il_supermarket_scarper.utils import DiskFileOutput
                cls = get_class(slug)
                sc = cls(file_output=DiskFileOutput(storage_path=folder))

                async def go():
                    async for r in sc.scrape(limit=1, files_types=[kind]):
                        pass
                await asyncio.wait_for(go(), DL_TIMEOUT)
                size, name = 0, None
                for root, _, files in os.walk(folder):
                    for f in files:
                        if label in f.lower():
                            size += os.path.getsize(os.path.join(root, f))
                            name = name or f
                d["ok"] = size > 0
                d["mb"] = round(size / 1e6, 2)
                d["file"] = name
                if size == 0:
                    d["err"] = "aucun fichier reçu"
            except Exception as e:
                d["err"] = f"{type(e).__name__}: {str(e)[:140]}"
            d["secs"] = round(time.time() - t1)
            res[key] = d
            for root, dirs, files in os.walk(folder):
                for f in files:
                    try:
                        os.remove(os.path.join(root, f))
                    except OSError:
                        pass
        shutil.rmtree(folder, ignore_errors=True)
        say(f"  {slug}: liste {'OK' if not res.get('list_err') else 'ECHEC'} | prix {'OK' if res['dl_price']['ok'] else 'ECHEC'} | promos {'OK' if res['dl_promo']['ok'] else 'ECHEC'} ({time.time() - t0:.0f}s)")
        return res


async def main():
    logging.getLogger("Logger").setLevel(logging.CRITICAL)
    say(f"Test il-supermarket-scraper {VERSION} - {dt.datetime.now():%Y-%m-%d %H:%M} (heure du serveur)")
    tmp = tempfile.mkdtemp(prefix="scr_")
    sem = asyncio.Semaphore(PARALLEL)
    results = await asyncio.gather(*[one_chain(s, tmp, sem) for s in CLASSES], return_exceptions=True)
    data = {}
    for slug, r in zip(CLASSES, results):
        data[slug] = r if isinstance(r, dict) else {"slug": slug, "list_err": f"{type(r).__name__}: {str(r)[:150]}"}
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump({"version": VERSION, "chains": data}, f, ensure_ascii=False)
    ok = sum(1 for r in data.values() if not r.get("list_err"))
    say(f"Fini: {ok}/{len(data)} listes OK -> {OUT}")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception:
        say(traceback.format_exc())
        with open(OUT, "w", encoding="utf-8") as f:
            json.dump({"version": VERSION, "chains": {}, "error": traceback.format_exc()[-400:]}, f)
    sys.stdout.flush()
    os._exit(0)
