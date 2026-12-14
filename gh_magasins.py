#!/usr/bin/env python3
"""
gh_magasins.py - VERIFICATION DES MAGASINS (LECTURE SEULE) pour les 22 supermarches

But: savoir s'il manque des magasins quand on lit les prix/promos chaque matin.
Methode (rien n'est ecrit dans Supabase):
  A. direct: pour chaque supermarche, liste SEPAREMENT les fichiers PriceFull puis PromoFull
     (un seul listing "tout" est coupe a 1000 fichiers sur les portails Bina), compare avec la
     liste OFFICIELLE des magasins du supermarche.
  B. Kaggle: pour les 22, lit le fichier de prix (identifiants de magasins) et la liste officielle
     des magasins de Kaggle, et compare avec le direct. Mesure aussi les prix a 0.
Sortie: rapport_magasins.txt
"""
import os, re, io, csv, sys, time, gzip, zipfile, statistics, traceback, collections
import datetime as dt
from concurrent.futures import ThreadPoolExecutor, as_completed
from zoneinfo import ZoneInfo

csv.field_size_limit(10 ** 9)
T0 = time.time()
IL = ZoneInfo("Asia/Jerusalem")
KAGGLE_TOKEN = (os.environ.get("KAGGLE_API_TOKEN") or "").strip()
KAGGLE_SLUG = os.environ.get("KG_SLUG") or "erlichsefi/israeli-supermarkets-2024"
OUT = os.environ.get("OUT_FILE") or "rapport_magasins.txt"
WORKERS = int(os.environ.get("WORKERS") or "6")
KAGGLE_WORKERS = int(os.environ.get("KAGGLE_WORKERS") or "3")
KAGGLE_MAX_GB = float(os.environ.get("KAGGLE_MAX_GB") or "8")

CHAINS = {
    "shufersal": "shufersal", "yaynotbitanandcarrefour": "carrefour", "doralon": "dor-alon",
    "freshmarketandsuperdosh": "fresh-market", "hazihinam": "hatzi-hinam", "keshet": "keshet-teamim",
    "kingstore": "king-store", "maayan2000": "maayan-2000", "mahsaniashuknewsource": "mahsanei-hashuk",
    "netivhased": "nativ-hahesed", "osherad": "osher-ad", "polizer": "politzer", "ramilevy": "rami-levy",
    "shefabarcartashem": "shefa-birkat-hashem", "shukahir": "shuk-hayir", "stopmarket": "stop-market",
    "tivtaam": "tiv-taam", "victorynewsource": "victory", "yohananof": "yochananof",
    "zolvebegadol": "zol-vebegadol", "supersapir": "super-sapir", "superyuda": "super-yuda",
}
D, K, ERR = {}, {}, collections.defaultdict(list)


def say(s=""):
    print(s, flush=True)


def now_il():
    return dt.datetime.now(IL).replace(tzinfo=None)


def to_il(x):
    if x is None:
        return None
    if getattr(x, "tzinfo", None):
        x = x.astimezone(IL).replace(tzinfo=None)
    return x


def norm_id(s):
    s = str(s or "").strip()
    if s.isdigit():
        return str(int(s))
    return s


def fnum(x):
    try:
        return float(str(x).replace(",", "."))
    except Exception:
        return None


# --------------------------------------------------------------------------- A. direct
def direct_chain(mine, slug):
    import israeli_prices as ilp
    from israeli_prices import FileType
    out = {"mine": mine}
    res = {}
    for key, ft in (("price", FileType.PRICE_FULL), ("promo", FileType.PROMO_FULL)):
        files = ilp.list_files(slug, file_type=ft)
        best = {}
        for f in files:
            if not f.store_id:
                continue
            sid = norm_id(f.store_id)
            p = to_il(f.published_at) or dt.datetime.min
            if sid not in best or p > best[sid]:
                best[sid] = p
        res[key] = best
        out["n_" + key] = len(files)
    out["price"], out["promo"] = res["price"], res["promo"]
    try:
        stores = ilp.get_stores(slug).stores
        out["official"] = {norm_id(s.store_id) for s in stores}
    except Exception as e:
        out["official"] = None
        out["official_err"] = f"{type(e).__name__}: {str(e)[:100]}"
    return out


# --------------------------------------------------------------------------- B. Kaggle
def kg_open_stream(api, fname):
    from kagglesdk.datasets.types.dataset_api_service import ApiDownloadDatasetRequest
    owner, slug = KAGGLE_SLUG.split("/")
    with api.build_kaggle_client() as kaggle:
        rq = ApiDownloadDatasetRequest()
        rq.owner_slug, rq.dataset_slug, rq.file_name = owner, slug, fname
        rq.dataset_version_number = None
        return kaggle.datasets.dataset_api_client.download_dataset(rq)


def kg_list(api):
    rows, token = [], None
    while True:
        for attempt in range(5):
            try:
                r = api.dataset_list_files(KAGGLE_SLUG, page_token=token, page_size=1000)
                break
            except Exception:
                time.sleep(5 * (attempt + 1))
        else:
            raise RuntimeError("liste Kaggle impossible")
        files = getattr(r, "files", None) or getattr(r, "dataset_files", None) or []
        rows += [(f.name, int(getattr(f, "total_bytes", 0) or 0), fdate(f)) for f in files]
        token = getattr(r, "next_page_token", None)
        if not token or not files:
            break
    pat = re.compile(r"^(price_full|promo_full|store)_file_(.+)\.csv$")
    names = collections.defaultdict(dict)
    for n, sz, cr in rows:
        parts = n.split("/")
        if len(parts) == 2:
            m = pat.match(parts[1])
            if m:
                names[parts[0]][m.group(1)] = (n, sz, cr)
    return names


def fdate(f):
    d = getattr(f, "creation_date", None)
    if d is None:
        return None
    try:
        if hasattr(d, "year"):
            return dt.datetime(d.year, d.month, d.day, getattr(d, "hour", 0), getattr(d, "minute", 0))
        return dt.datetime.strptime(str(d)[:19].replace("T", " "), "%Y-%m-%d %H:%M:%S")
    except Exception:
        return None


def kg_download(api, fname, dest):
    last = None
    for attempt in range(3):
        try:
            resp = kg_open_stream(api, fname)
            with open(dest, "wb") as f:
                for chunk in resp.iter_content(chunk_size=8 << 20):
                    f.write(chunk)
            try:
                resp.close()
            except Exception:
                pass
            return
        except Exception as e:
            last = e
            time.sleep(10 * (attempt + 1))
    raise last


def open_text(path):
    with open(path, "rb") as f:
        magic = f.read(4)
    if magic[:4] == b"PK\x03\x04":
        zf = zipfile.ZipFile(path)
        return io.TextIOWrapper(zf.open(zf.infolist()[0]), encoding="utf-8-sig", errors="replace", newline="")
    if magic[:2] == b"\x1f\x8b":
        return gzip.open(path, "rt", encoding="utf-8-sig", errors="replace", newline="")
    return open(path, "r", encoding="utf-8-sig", errors="replace", newline="")


FDATE = re.compile(r"(20\d{2})(\d{2})(\d{2})")


def file_date(s):
    m = FDATE.search(s or "")
    if not m:
        return None
    try:
        return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def column_ids(path, wanted):
    """ensemble des valeurs d'une colonne (storeid) + nb de lignes"""
    ids, n = set(), 0
    with open_text(path) as f:
        rd = csv.reader(f)
        head = [(h or "").strip().lower() for h in next(rd)]
        i = head.index(wanted) if wanted in head else None
        if i is None:
            return None, 0
        for row in rd:
            n += 1
            if len(row) > i:
                ids.add(norm_id(row[i]))
    return ids, n


def kaggle_chain(mine, api, names, workdir, with_promo):
    nm = names.get(mine, {})
    out = {"mine": mine}
    if "price_full" not in nm:
        raise RuntimeError("fichier de prix absent de la liste Kaggle")
    if nm["price_full"][1] > KAGGLE_MAX_GB * 1e9:
        raise RuntimeError(f"fichier de prix trop gros ({nm['price_full'][1] / 1e9:.1f} Go)")
    dest = os.path.join(workdir, mine + "_price.csv")
    kg_download(api, nm["price_full"][0], dest)
    ids, rows, zero, fdates = set(), 0, 0, []
    zero_ex, seen_files = [], set()
    st_by_store = collections.Counter()
    with open_text(dest) as f:
        rd = csv.reader(f)
        head = [(h or "").strip().lower() for h in next(rd)]
        ix = {h: i for i, h in enumerate(head)}
        sc, pc, fc = ix.get("storeid"), ix.get("itemprice", ix.get("price")), ix.get("file_name")
        ic, nc = ix.get("itemcode"), ix.get("itemname")
        for row in rd:
            rows += 1
            if sc is not None and len(row) > sc:
                ids.add(norm_id(row[sc]))
            if fc is not None and len(row) > fc and row[fc] not in seen_files:
                seen_files.add(row[fc])
                d_ = file_date(row[fc])
                if d_:
                    fdates.append(d_)
            v = fnum(row[pc]) if pc is not None and len(row) > pc else None
            if not v or v <= 0:
                zero += 1
                if len(zero_ex) < 6 and ic is not None and len(row) > max(ic, nc or 0):
                    zero_ex.append({h: (row[i] if len(row) > i else "")[:28] for h, i in ix.items()
                                    if h in ("itemcode", "itemname", "itemprice", "unitofmeasureprice", "itemstatus", "bisweighted", "itemtype")})
    os.remove(dest)
    out.update(ids=ids, rows=rows, zero=zero, zero_ex=zero_ex, size_mb=nm["price_full"][1] / 1e6,
               created=nm["price_full"][2] if len(nm["price_full"]) > 2 else None)
    if fdates:
        out["dmin"], out["dmax"] = min(fdates), max(fdates)
    if "store" in nm:
        try:
            dest = os.path.join(workdir, mine + "_store.csv")
            kg_download(api, nm["store"][0], dest)
            off, _ = column_ids(dest, "storeid")
            os.remove(dest)
            out["official"] = off
        except Exception as e:
            out["official_err"] = f"{type(e).__name__}: {str(e)[:80]}"
    if with_promo and "promo_full" in nm and nm["promo_full"][1] <= KAGGLE_MAX_GB * 1e9:
        try:
            dest = os.path.join(workdir, mine + "_promo.csv")
            kg_download(api, nm["promo_full"][0], dest)
            pids, prows = column_ids(dest, "storeid")
            os.remove(dest)
            out["promo_ids"], out["promo_rows"] = pids, prows
        except Exception as e:
            out["promo_err"] = f"{type(e).__name__}: {str(e)[:80]}"
    return out


# --------------------------------------------------------------------------- rapport
def sample(s, n=10):
    def key(x):
        return (0, int(x)) if x.isdigit() else (1, x)
    s = sorted(s, key=key)
    return ", ".join(s[:n]) + (f" (+{len(s) - n})" if len(s) > n else "")


def pct(a, b):
    return f"{100.0 * a / b:.0f}%" if b else "-"


def report(order):
    L = []
    A = L.append
    now = now_il()
    A(f"VÉRIFICATION DES MAGASINS - {now:%d/%m/%Y %H:%M} (heure d'Israël) - durée {(time.time() - T0) / 60:.0f} min - LECTURE SEULE")
    A("Question: quand on lit les fichiers chaque matin, voit-on TOUS les magasins ?")
    A("")
    A("0) FRAÎCHEUR CE MATIN: DIRECT (israeli-prices) CONTRE KAGGLE")
    A("direct = date du dernier fichier publié par le supermarché | écart prix/promos = écart médian entre le fichier de prix et le fichier de promos d'un même magasin | Kaggle données = dates lues dans le fichier de prix Kaggle | Kaggle publié = date de mise en ligne du fichier chez Kaggle | retard = direct moins Kaggle")
    A(f"{'supermarché':26} {'direct prix':12} {'direct promos':13} {'écart p/p':9} {'Kaggle données':15} {'Kaggle publié':14} {'retard Kaggle':13}")
    for m in order:
        d, k = D.get(m), K.get(m)
        dp = max(d["price"].values()) if d and d["price"] else None
        dq = max(d["promo"].values()) if d and d["promo"] else None
        gap = ""
        if d and d["price"] and d["promo"]:
            gaps = [abs((d["price"][s] - d["promo"][s]).total_seconds()) / 60 for s in d["price"] if s in d["promo"]
                    and d["price"][s] != dt.datetime.min and d["promo"][s] != dt.datetime.min]
            if gaps:
                gap = f"{statistics.median(gaps):.0f} min"
        kd = f"{k['dmin']:%d/%m}->{k['dmax']:%d/%m}" if k and k.get("dmin") else "-"
        kp = f"{k['created']:%d/%m %H:%M}" if k and k.get("created") else "-"
        late = "-"
        if dp and k and k.get("dmax"):
            late = f"{(dp.date() - k['dmax']).days} jour(s)"
        A(f"{m:26} {(f'{dp:%d/%m %H:%M}' if dp else '-'):12} {(f'{dq:%d/%m %H:%M}' if dq else '-'):13} {gap or '-':9} {kd:15} {kp:14} {late:13}")
    A("")
    A("1) COMPTE DES MAGASINS PAR SUPERMARCHÉ")
    A("officiels = liste officielle du supermarché | prix/promos = magasins ayant un fichier complet (direct) | kaggle = magasins dans le fichier de prix Kaggle | manque = officiels sans fichier de prix | en +Kaggle = vus par Kaggle mais pas en direct | >24h / >48h = dernier fichier de prix plus vieux")
    A(f"{'supermarché':26} {'officiels':9} {'prix':5} {'promos':7} {'kaggle':7} {'manque':7} {'en+Kaggle':10} {'>24h':5} {'>48h':5}  {'listes (nb fichiers prix/promos)':30}")
    detail = []
    for m in order:
        d, k = D.get(m), K.get(m)
        off = (d or {}).get("official")
        if off is None and k:
            off = k.get("official")
        price = d["price"] if d else None
        promo = d["promo"] if d else None
        kid = k["ids"] if k else None
        o_txt = str(len(off)) if off is not None else "?"
        p_txt = str(len(price)) if price is not None else "-"
        q_txt = str(len(promo)) if promo is not None else ("-" if not k or "promo_ids" not in k else str(len(k["promo_ids"])) + "K")
        k_txt = str(len(kid)) if kid is not None else "-"
        base = set(price) if price is not None else kid
        manque = (off - base) if (off is not None and base is not None) else None
        only_k = (kid - set(price)) if (kid is not None and price is not None) else None
        old24 = old48 = 0
        if price:
            for sid, p in price.items():
                age = (now - p).total_seconds() / 3600 if p != dt.datetime.min else 999
                old24 += age > 24
                old48 += age > 48
        lst = f"{d['n_price']}/{d['n_promo']}" if d else "-"
        A(f"{m:26} {o_txt:9} {p_txt:5} {q_txt:7} {k_txt:7} {str(len(manque)) if manque is not None else '?':7} {str(len(only_k)) if only_k is not None else '-':10} {old24 if price else '-':<5} {old48 if price else '-':<5}  {lst:30}")
        if manque:
            detail.append(f"  {m}: officiels SANS fichier de prix ({len(manque)}): {sample(manque)}")
        if only_k:
            detail.append(f"  {m}: vus par Kaggle mais pas en direct ({len(only_k)}): {sample(only_k)}")
        if price and promo is not None:
            nop = set(price) - set(promo)
            if nop:
                detail.append(f"  {m}: magasins avec fichier de prix mais SANS fichier de promos ({len(nop)}): {sample(nop)}")
        if price and off is not None:
            extra = set(price) - off
            if extra:
                detail.append(f"  {m}: magasins avec fichier mais ABSENTS de la liste officielle ({len(extra)}): {sample(extra)}")
        if price:
            stale = [sid for sid, p in price.items() if p != dt.datetime.min and (now - p).total_seconds() / 3600 > 48]
            if stale:
                detail.append(f"  {m}: dernier fichier de prix >48h ({len(stale)}): {sample(stale)}")
        if d and d.get("official_err"):
            detail.append(f"  {m}: liste officielle illisible ({d['official_err']})")
        if k and k.get("promo_ids") is not None and k.get("ids") is not None:
            nop = k["ids"] - k["promo_ids"]
            if nop:
                detail.append(f"  {m} (Kaggle): magasins avec prix mais sans promos ({len(nop)}): {sample(nop)}")
    A("")
    A("2) DÉTAIL DES ÉCARTS")
    L.extend(detail or ["  aucun écart"])
    A("")
    A("3) KAGGLE: DATE DES DONNÉES ET PRIX À 0")
    A(f"{'supermarché':26} {'données du':14} {'lignes':10} {'prix à 0':9} {'taille Mo':9}")
    zero_notes = []
    for m in order:
        k = K.get(m)
        if not k:
            continue
        dd = f"{k['dmin']:%d/%m} -> {k['dmax']:%d/%m}" if k.get("dmin") else "?"
        A(f"{m:26} {dd:14} {k['rows']:<10} {pct(k['zero'], k['rows']):9} {k['size_mb']:<9.0f}")
        if k["rows"] and k["zero"] / k["rows"] >= 0.03:
            for ex in k["zero_ex"][:4]:
                zero_notes.append(f"  {m}: " + " | ".join(f"{a}={b}" for a, b in ex.items()))
    if zero_notes:
        A("")
        A("Exemples de lignes à prix 0 (supermarchés avec au moins 3 % de lignes à 0):")
        L.extend(zero_notes)
    A("")
    A("4) ERREURS")
    for m in order:
        for e in ERR.get(m, []):
            A(f"  {m}: {e}")
    if not any(ERR.values()):
        A("  aucune")
    return L


def export_json(order, path="magasins.json"):
    import json

    def iso(x):
        return x.isoformat() if x and x != dt.datetime.min else None
    data = {}
    for m in order:
        d, k = D.get(m), K.get(m)
        e = {}
        if d:
            pv = [v for v in d["price"].values() if v != dt.datetime.min]
            qv = [v for v in d["promo"].values() if v != dt.datetime.min]
            e["direct"] = {"price_latest": iso(max(pv)) if pv else None, "promo_latest": iso(max(qv)) if qv else None,
                           "price_stores": len(d["price"]), "promo_stores": len(d["promo"]),
                           "official": len(d["official"]) if d["official"] is not None else None}
        if k:
            e["kaggle"] = {"data_min": k["dmin"].isoformat() if k.get("dmin") else None,
                           "data_max": k["dmax"].isoformat() if k.get("dmax") else None,
                           "published": iso(k.get("created")), "stores": len(k["ids"]), "rows": k["rows"],
                           "zero_pct": round(100.0 * k["zero"] / k["rows"], 1) if k["rows"] else None,
                           "promo_stores": len(k["promo_ids"]) if k.get("promo_ids") is not None else None,
                           "official": len(k["official"]) if k.get("official") is not None else None}
        if ERR.get(m):
            e["errors"] = ERR[m]
        data[m] = e
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"generated": now_il().isoformat(), "chains": data}, f, ensure_ascii=False)


def main():
    say(f"Démarrage {now_il():%Y-%m-%d %H:%M} (Israël)")
    order = list(CHAINS)
    try:
        say("[A] listes directes (PriceFull puis PromoFull, séparément) ...")
        with ThreadPoolExecutor(WORKERS) as ex:
            futs = {ex.submit(direct_chain, m, s): m for m, s in CHAINS.items()}
            for fu in as_completed(futs):
                m = futs[fu]
                try:
                    D[m] = fu.result()
                    say(f"    {m}: prix {len(D[m]['price'])} magasins ({D[m]['n_price']} fichiers), promos {len(D[m]['promo'])} magasins ({D[m]['n_promo']} fichiers), officiels {len(D[m]['official']) if D[m]['official'] is not None else '?'}")
                except Exception as e:
                    ERR[m].append(f"direct impossible: {type(e).__name__}: {str(e)[:120]}")
                    say(f"    {m}: ECHEC {type(e).__name__}")
        if KAGGLE_TOKEN:
            say("[B] Kaggle ...")
            from kaggle.api.kaggle_api_extended import KaggleApi
            api = KaggleApi()
            api.authenticate()
            names = kg_list(api)
            workdir = os.path.abspath("kg_tmp")
            os.makedirs(workdir, exist_ok=True)

            def job(m):
                return kaggle_chain(m, api, names, workdir, with_promo=(m not in D))
            with ThreadPoolExecutor(KAGGLE_WORKERS) as ex:
                futs = {ex.submit(job, m): m for m in order}
                for fu in as_completed(futs):
                    m = futs[fu]
                    try:
                        K[m] = fu.result()
                        say(f"    {m}: {len(K[m]['ids'])} magasins, {K[m]['rows']} lignes, prix à 0: {pct(K[m]['zero'], K[m]['rows'])}")
                    except Exception as e:
                        ERR[m].append(f"Kaggle: {type(e).__name__}: {str(e)[:120]}")
                        say(f"    {m}: ECHEC Kaggle {type(e).__name__}: {str(e)[:100]}")
        else:
            say("[B] Kaggle ignoré (secret KAGGLE_API_TOKEN absent)")
    except Exception:
        say(traceback.format_exc())
        ERR["general"].append(traceback.format_exc()[-500:])
    finally:
        lines = report(order)
        with open(OUT, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        try:
            export_json(order)
        except Exception:
            say(traceback.format_exc())
        say("Rapport écrit: " + OUT)


if __name__ == "__main__":
    main()
    sys.stdout.flush()
    os._exit(0)
