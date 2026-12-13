#!/usr/bin/env python3
"""
gh_essai.py - ESSAI COMPLET EN LECTURE SEULE (GitHub Actions)  -  Shookoom

Ce que fait ce script (RIEN n'est ecrit dans Supabase) :
  1. lit la liste des produits (products_v2) dans Supabase (lecture seule)
  2. pour chaque supermarche : essaie le telechargement DIRECT (bibliotheque israeli-prices)
     -> lit le dernier fichier de prix et de promos de plusieurs magasins
  3. pour ceux qui ne repondent pas depuis GitHub : essaie KAGGLE (si le secret existe)
  4. garde seulement les produits qui sont dans products_v2
  5. fabrique les offres en francais avec le moteur "promo_lab" (phrases fixes, aucun IA)
  6. ecrit un rapport : rapport.txt (court) et rapport_detail.txt (long)

Variables : SUPABASE_URL, SUPABASE_KEY (secrets), KAGGLE_API_TOKEN (secret, facultatif),
            STORES_PER_CHAIN (defaut 5 ; 0 = tous les magasins), WORKERS, DEADLINE_MIN
"""
import os, sys, re, io, csv, json, gc, time, gzip, zipfile, random, hashlib, statistics, traceback, collections
import datetime as dt
import urllib.request, urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from threading import Semaphore
from zoneinfo import ZoneInfo

import promo_lab as PL

csv.field_size_limit(10 ** 9)
T0 = time.time()
IL = ZoneInfo("Asia/Jerusalem")
STORES = int(os.environ.get("STORES_PER_CHAIN") or "5")
WORKERS = int(os.environ.get("WORKERS") or "6")
DEADLINE = T0 + 60 * int(os.environ.get("DEADLINE_MIN") or "300")
KAGGLE_MAX_GB = float(os.environ.get("KAGGLE_MAX_GB") or "6")
SUPABASE_URL = (os.environ.get("SUPABASE_URL") or PL.SUPABASE_URL).rstrip("/")
SUPABASE_KEY = (os.environ.get("SUPABASE_KEY") or "").strip()
KAGGLE_TOKEN = (os.environ.get("KAGGLE_API_TOKEN") or "").strip()
KAGGLE_SLUG = os.environ.get("KG_SLUG") or "erlichsefi/israeli-supermarkets-2024"
OUT_SHORT = os.environ.get("OUT_SHORT") or "rapport.txt"
OUT_LONG = os.environ.get("OUT_LONG") or "rapport_detail.txt"

# notre nom -> nom dans israeli-prices
CHAINS = {
    "shufersal": "shufersal", "yaynotbitanandcarrefour": "carrefour", "doralon": "dor-alon",
    "freshmarketandsuperdosh": "fresh-market", "hazihinam": "hatzi-hinam", "keshet": "keshet-teamim",
    "kingstore": "king-store", "maayan2000": "maayan-2000", "mahsaniashuknewsource": "mahsanei-hashuk",
    "netivhased": "nativ-hahesed", "osherad": "osher-ad", "polizer": "politzer", "ramilevy": "rami-levy",
    "shefabarcartashem": "shefa-birkat-hashem", "shukahir": "shuk-hayir", "stopmarket": "stop-market",
    "tivtaam": "tiv-taam", "victorynewsource": "victory", "yohananof": "yochananof",
    "zolvebegadol": "zol-vebegadol", "supersapir": "super-sapir", "superyuda": "super-yuda",
}
HEAVY = {"stopmarket": Semaphore(1)}      # fichiers geants: un seul a la fois (memoire)

SHORT, LONG = [], []
R = {}                                    # resultats par supermarche
WARN = []


def say(s=""):
    print(s, flush=True)


def now_il():
    return dt.datetime.now(IL).replace(tzinfo=None)


def to_il(x):
    if x is None:
        return None
    if isinstance(x, str):
        try:
            x = dt.datetime.fromisoformat(x)
        except Exception:
            return None
    if getattr(x, "tzinfo", None):
        x = x.astimezone(IL).replace(tzinfo=None)
    return x


def fnum(x):
    try:
        return float(x)
    except Exception:
        return None


def code_norm(c):
    return (c or "").strip().lstrip("0")


def valid_code(c):
    return c.isdigit() and 5 <= len(c) <= 14


def out_of_time():
    return time.time() > DEADLINE


# ---------------------------------------------------------------------------- produits
def load_products():
    if not SUPABASE_KEY:
        raise SystemExit("SUPABASE_KEY absente (secret GitHub manquant).")
    prods, off = {}, 0
    while True:
        q = urllib.parse.urlencode({"select": "barcode,name_he,name_fr", "order": "barcode", "limit": "1000", "offset": str(off)})
        req = urllib.request.Request(f"{SUPABASE_URL}/rest/v1/products_v2?{q}",
                                     headers={"apikey": SUPABASE_KEY, "Authorization": "Bearer " + SUPABASE_KEY})
        for attempt in range(4):
            try:
                with urllib.request.urlopen(req, timeout=90) as r:
                    rows = json.loads(r.read().decode("utf-8"))
                break
            except Exception as e:
                if attempt == 3:
                    raise SystemExit(f"Supabase injoignable: {type(e).__name__}")
                time.sleep(3 * (attempt + 1))
        if not rows:
            break
        for o in rows:
            prods[code_norm(str(o.get("barcode")))] = (o.get("name_he") or "", o.get("name_fr") or "")
        off += len(rows)
        if (off // 1000) % 10 == 0:
            say(f"  produits lus: {off}")
    return prods


# ---------------------------------------------------------------------------- partie DIRECTE
def list_chain(mine, slug):
    import israeli_prices as ilp
    from israeli_prices import FileType
    t0 = time.time()
    files = ilp.list_files(slug)
    info = {"files": len(files), "truncated": len(files) >= 1000}

    def key(f):
        return to_il(f.published_at) or dt.datetime.min

    by_store = collections.defaultdict(dict)
    for f in files:
        if f.file_type in (FileType.PRICE_FULL, FileType.PROMO_FULL) and f.store_id:
            cur = by_store[f.store_id].get(f.file_type)
            if cur is None or key(f) > key(cur):
                by_store[f.store_id][f.file_type] = f
    both = [s for s, d in by_store.items() if FileType.PRICE_FULL in d and FileType.PROMO_FULL in d]
    price_only = [s for s, d in by_store.items() if FileType.PRICE_FULL in d and FileType.PROMO_FULL not in d]
    ages = []
    for s, d in by_store.items():
        if FileType.PRICE_FULL in d and d[FileType.PRICE_FULL].published_at:
            ages.append((now_il() - key(d[FileType.PRICE_FULL])).total_seconds() / 3600)
    info.update(stores_listed=len(by_store), stores_both=len(both), stores_price_only=len(price_only))
    if ages:
        info["age_med_h"] = statistics.median(ages)
        info["fresh24"] = 100.0 * sum(1 for a in ages if a < 24) / len(ages)
        info["last_pub"] = max(key(d[FileType.PRICE_FULL]) for d in by_store.values() if FileType.PRICE_FULL in d)
    try:
        info["stores_official"] = len(ilp.get_stores(slug).stores)
    except Exception:
        info["stores_official"] = None
    both.sort(key=lambda s: (0, int(s)) if s.isdigit() else (1, s))
    if STORES > 0 and len(both) > STORES:
        if STORES == 1:
            idx = [len(both) // 2]
        else:
            idx = sorted({round(i * (len(both) - 1) / (STORES - 1)) for i in range(STORES)})
        chosen = [both[i] for i in idx]
    else:
        chosen = both
    info["tasks"] = [(s, by_store[s][FileType.PRICE_FULL], by_store[s][FileType.PROMO_FULL]) for s in chosen]
    info["secs_list"] = time.time() - t0
    return info


def build_record(pr, prods):
    """-> ('expired'|'future'|None, rec)"""
    today = now_il().date()
    start, end = to_il(pr.start_time), to_il(pr.end_time)
    if end and end.date() < today:
        return "expired", None
    if start and start.date() > today + dt.timedelta(days=1):
        return "future", None
    he = (pr.description or "").strip()
    d = collections.defaultdict(list)

    def put(key, v):
        if v is not None:
            d[key].append(str(v))

    put("discountedprice", fnum(pr.discounted_price))
    put("minqty", fnum(pr.min_qty))
    put("discountrate", fnum(pr.discount_rate))
    put("minnoofitemoffered", fnum(pr.min_items_offered))
    put("minpurchaseamount", fnum(pr.min_purchase_amount))
    if pr.club_id not in (None, ""):
        d["clubid"].append(str(pr.club_id))
    d["additionaliscoupon"].append("1" if pr.is_coupon else "0")
    if end:
        d["promotionenddatetime"].append(end.strftime("%Y-%m-%d %H:%M:%S"))
    if start:
        d["promotionstartdatetime"].append(start.strftime("%Y-%m-%d %H:%M:%S"))
    seen, codes, pairs, gift = set(), [], {}, False
    for it in pr.items:
        c = code_norm(it.item_code)
        if not valid_code(c) or c in seen:
            continue
        seen.add(c)
        if len(codes) < 61:
            codes.append(c)
            d["itemcode"].append(c)
        if len(pairs) < 200:
            ip, iq, ir = fnum(it.discounted_price), fnum(it.min_qty), fnum(it.discount_rate)
            put("discountedprice", ip)
            put("minqty", iq)
            put("discountrate", ir)
            put("maxqty", fnum(it.max_qty))
            put("minpurchaseamount", fnum(it.min_purchase_amount))
            if it.item_type is not None:
                d["itemtype"].append(str(it.item_type))
            if it.is_gift_item:
                gift = True
            pairs[c] = (ip if ip is not None else fnum(pr.discounted_price),
                        iq if iq is not None else fnum(pr.min_qty),
                        ir if ir is not None else fnum(pr.discount_rate))
    if gift:
        d["isgiftitem"].append("1")
    h = hashlib.md5()
    h.update(repr((he, pr.club_id, fnum(pr.discounted_price), fnum(pr.min_qty), fnum(pr.discount_rate),
                   fnum(pr.min_items_offered), end.date().isoformat() if end else None, bool(pr.is_coupon),
                   len(seen), tuple(sorted(pairs.items())))).encode("utf-8", "replace"))
    h.update(",".join(sorted(seen)).encode())
    rec = {"he": he, "d": d, "codes": codes, "pairs": pairs, "n_items": len(seen), "stores": 0}
    return None, (h.hexdigest(), rec)


def do_store(mine, slug, sid, pref, qref, prods, uniq):
    import israeli_prices as ilp
    sem = HEAVY.get(mine)
    if sem:
        sem.acquire()
    t0 = time.time()
    out = {"ok": False, "store": sid}
    try:
        pf = ilp.parse(ilp.download(pref))
        prices, n_items, matched, dups, zero, internal, weighed_n, placeholder = {}, 0, 0, 0, 0, 0, 0, 0
        seen, maxdate = set(), None
        for it in pf.items:
            n_items += 1
            c = code_norm(it.item_code)
            if not valid_code(c):
                internal += 1
            if c in seen:
                dups += 1
            seen.add(c)
            pr_ = fnum(it.price)
            if not pr_ or pr_ <= 0:
                zero += 1
            if it.is_weighted:
                weighed_n += 1
            pu = to_il(it.price_update_time)
            if pu:
                if pu.year <= 2015:
                    placeholder += 1
                elif maxdate is None or pu > maxdate:
                    maxdate = pu
            if c in prods:
                matched += 1
                if pr_ and pr_ > 0:
                    prices.setdefault(c, (pr_, bool(it.is_weighted)))
        out.update(n_items=n_items, matched=matched, dups=dups, zero=zero, internal=internal,
                   weighted=weighed_n, placeholder=placeholder, price_max_date=maxdate, prices=prices)
        del pf
        gc.collect()
        qf = ilp.parse(ilp.download(qref))
        tot = exp = fut = 0
        recs = []
        for pr in qf.promotions:
            tot += 1
            kind, res = build_record(pr, prods)
            if kind == "expired":
                exp += 1
            elif kind == "future":
                fut += 1
            else:
                sig, rec = res
                recs.append((sig, None if sig in uniq else rec))
        out.update(promos_total=tot, promos_expired=exp, promos_future=fut, recs=recs)
        del qf
        gc.collect()
        out["ok"] = True
    except Exception as e:
        out["err"] = f"{type(e).__name__}: {str(e)[:160]}"
    finally:
        if sem:
            sem.release()
    out["secs"] = time.time() - t0
    return out


def new_acc():
    return {"regs": collections.defaultdict(list), "weighed": {}, "uniq": {}, "stores": [], "errs": [],
            "n_items": 0, "matched": 0, "dups": 0, "zero": 0, "internal": 0, "placeholder": 0,
            "ptot": 0, "pexp": 0, "pfut": 0, "dates": [], "codes_seen": set()}


def merge_store(acc, out):
    acc["stores"].append(out)
    if not out["ok"]:
        acc["errs"].append(f"magasin {out['store']}: {out.get('err')}")
        return
    for k, k2 in (("n_items", "n_items"), ("matched", "matched"), ("dups", "dups"), ("zero", "zero"),
                  ("internal", "internal"), ("placeholder", "placeholder"),
                  ("promos_total", "ptot"), ("promos_expired", "pexp"), ("promos_future", "pfut")):
        acc[k2] += out.get(k, 0)
    if out.get("price_max_date"):
        acc["dates"].append(out["price_max_date"])
    for c, (p, w) in out["prices"].items():
        acc["codes_seen"].add(c)
        if len(acc["regs"][c]) < 9:
            acc["regs"][c].append(p)
        if w:
            acc["weighed"][c] = True
    for sig, rec in out["recs"]:
        if sig in acc["uniq"]:
            acc["uniq"][sig]["stores"] += 1
        elif rec is not None:
            rec["stores"] = 1
            acc["uniq"][sig] = rec
    out.pop("recs", None)
    out.pop("prices", None)


def regs_of(acc):
    res = {}
    for c, lst in acc["regs"].items():
        lst = sorted(lst)
        res[c] = (lst[len(lst) // 2], acc["weighed"].get(c, False))
    return res


# ---------------------------------------------------------------------------- moteur d'offres
def evaluate_chain(mine, acc, prods):
    regs = {mine: regs_of(acc)}
    S = collections.Counter()
    tiers, hidden = collections.Counter(), collections.Counter()
    examples, hebrew = [], 0
    rng = random.Random(5)
    for sig, rec in acc["uniq"].items():
        w = max(1, rec.get("stores", 1))
        S["uniques"] += 1
        S["uniques_x_stores"] += w
        if rec.get("big"):
            S["gros_non_analyses"] += 1
            hidden[("-", "trop_de_produits")] += 1
            continue
        he = rec["he"]
        linked = [x for x in rec["codes"][:5] if x in prods]
        if not linked:
            S["sans_produit"] += 1
            continue
        if PL.INTERNAL.search(he):
            S["internes"] += 1
            continue
        S["avec_produit"] += 1
        try:
            p = {"he": he, "d": rec["d"], "codes": rec["codes"], "pairs": rec["pairs"], "linked": linked, "row": None}
            p["b"] = PL.build(rec["d"], rec["n_items"], he)
            p["st"] = "NON_GERE" if p["b"]["fr"] is None else PL.check_against_text(he, p["b"]["req"])
            ev = PL.evaluate(p, prods, regs, mine)
        except Exception as e:
            S["erreur_moteur"] += 1
            if S["erreur_moteur"] <= 3:
                WARN.append(f"{mine}: erreur du moteur d'offres ({type(e).__name__}: {str(e)[:100]})")
            continue
        t = ev["steps"][4]
        tiers[t or "CACHEE"] += 1
        S["x_stores_" + (t or "CACHEE")] += w
        if t:
            fr = ev["fr_final"]
            if fr and PL.HEBREW.search(fr):
                hebrew += 1
            if len(examples) < 400:
                examples.append((he, prods[linked[0]][1], fr, t, w))
        else:
            why = p["b"]["why"] or ("poids_ambigu" if ev.get("poids_ambigu") else ev["plaus"])
            if ev.get("size_conflict"):
                why = "taille_differente"
            hidden[(p["st"], why)] += 1
    rng.shuffle(examples)
    return {"S": S, "tiers": tiers, "hidden": hidden, "examples": examples[:12], "hebrew": hebrew}


# ---------------------------------------------------------------------------- partie KAGGLE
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
        rows += [(f.name, int(getattr(f, "total_bytes", 0) or 0)) for f in files]
        token = getattr(r, "next_page_token", None)
        if not token or not files:
            break
    pat = re.compile(r"^(price_full|promo_full)_file_(.+)\.csv$")
    names = collections.defaultdict(dict)
    for n, sz in rows:
        parts = n.split("/")
        if len(parts) == 2:
            m = pat.match(parts[1])
            if m:
                names[parts[0]][m.group(1)] = (n, sz)
    return names


def kg_download(api, fname, dest):
    last = None
    for attempt in range(3):
        try:
            resp = kg_open_stream(api, fname)
            lm = resp.headers.get("Last-Modified")
            with open(dest, "wb") as f:
                for chunk in resp.iter_content(chunk_size=8 << 20):
                    f.write(chunk)
            try:
                resp.close()
            except Exception:
                pass
            return lm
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


def kaggle_chain(mine, api, names, prods, workdir):
    acc = new_acc()
    info = {"mode": "kaggle"}
    nm = names.get(mine, {})
    if "price_full" not in nm or "promo_full" not in nm:
        raise RuntimeError("fichiers absents de la liste Kaggle")
    for kind in ("price_full", "promo_full"):
        if nm[kind][1] > KAGGLE_MAX_GB * 1e9:
            raise RuntimeError(f"{kind} trop gros ({nm[kind][1] / 1e9:.1f} Go)")
    # ---- prix
    dest = os.path.join(workdir, mine + "_price.csv")
    t0 = time.time()
    lm = kg_download(api, nm["price_full"][0], dest)
    info["price_mb"] = os.path.getsize(dest) / 1e6
    info["last_modified"] = lm
    stores, fdates = set(), []
    with open_text(dest) as f:
        rd = csv.reader(f)
        head = [(h or "").strip().lower() for h in next(rd)]
        ix = {h: i for i, h in enumerate(head)}
        ic, pc = ix.get("itemcode"), ix.get("itemprice", ix.get("price"))
        sc, wc, fc = ix.get("storeid"), ix.get("bisweighted"), ix.get("file_name")
        uc = ix.get("priceupdatetime")
        seen_files = set()
        for row in rd:
            if ic is None or len(row) <= ic:
                continue
            acc["n_items"] += 1
            c = code_norm(row[ic])
            if not valid_code(c):
                acc["internal"] += 1
            if sc is not None and len(row) > sc:
                stores.add(row[sc])
            if fc is not None and len(row) > fc and row[fc] not in seen_files:
                seen_files.add(row[fc])
                d_ = file_date(row[fc])
                if d_:
                    fdates.append(d_)
            v = fnum(row[pc]) if pc is not None and len(row) > pc else None
            if not v or v <= 0:
                acc["zero"] += 1
            if c in prods:
                acc["matched"] += 1
                if v and v > 0:
                    acc["codes_seen"].add(c)
                    if len(acc["regs"][c]) < 9:
                        acc["regs"][c].append(v)
                    if wc is not None and len(row) > wc and row[wc].strip().lower() in ("1", "true", "yes"):
                        acc["weighed"][c] = True
    os.remove(dest)
    info["stores"] = len(stores)
    if fdates:
        info["data_min"], info["data_max"] = min(fdates), max(fdates)
    # ---- promos
    dest = os.path.join(workdir, mine + "_promo.csv")
    kg_download(api, nm["promo_full"][0], dest)
    info["promo_mb"] = os.path.getsize(dest) / 1e6
    today = now_il().date()
    with open_text(dest) as f:
        rd = csv.DictReader(f)
        rd.fieldnames = [(c or "").strip().lower() for c in (rd.fieldnames or [])]
        for row in rd:
            he = (row.get("promotiondescription") or "").strip()
            if len(he) < 3:
                continue
            acc["ptot"] += 1
            ends = PL.date_vals({"e": [row.get("promotionenddatetime") or row.get("promotionenddate") or ""]}, ["e"])
            if ends and dt.date(*min(ends)) < today:
                acc["pexp"] += 1
                continue
            starts = PL.date_vals({"s": [row.get("promotionstartdatetime") or row.get("promotionstartdate") or ""]}, ["s"])
            if starts and dt.date(*max(starts)) > today + dt.timedelta(days=1):
                acc["pfut"] += 1
                continue
            groups = row.get("groups") or ""
            h = hashlib.md5()
            for k in ("promotiondescription", "promotionstartdatetime", "promotionenddatetime", "clubid",
                      "minnoofitemoffered", "additionaliscoupon", "isgiftitem", "redemptionlimit",
                      "additionalrestrictions", "remarks", "groups"):
                h.update(((row.get(k) or "") + "\x1f").encode("utf-8", "replace"))
            sig = h.hexdigest()
            if sig in acc["uniq"]:
                acc["uniq"][sig]["stores"] += 1
                continue
            if len(groups) > 400_000:
                acc["uniq"][sig] = {"he": he, "big": True, "stores": 1}
                continue
            d = PL.flatten_row(row)
            codes = PL.item_codes(d)
            acc["uniq"][sig] = {"he": he, "d": d, "codes": codes[:61], "pairs": PL.item_pairs(row),
                                "n_items": len(codes), "stores": 1}
    os.remove(dest)
    info["secs"] = time.time() - t0
    return acc, info


# ---------------------------------------------------------------------------- rapport
def pct(a, b):
    return f"{100.0 * a / b:.0f}%" if b else "-"


def fmt_dt(x):
    return x.strftime("%d/%m %H:%M") if x else "-"


def build_report(prods, order):
    total_min = (time.time() - T0) / 60
    SH, LG = [], []
    A = SH.append
    A(f"ESSAI GITHUB - {now_il():%d/%m/%Y %H:%M} (heure d'Israel) - durée {total_min:.0f} min - LECTURE SEULE, rien écrit dans Supabase")
    A(f"Produits dans products_v2: {len(prods)} | magasins testés par supermarché: {'tous' if STORES == 0 else STORES}")
    A("")
    A("1) SOURCE ET FRAÎCHEUR (par supermarché)")
    A(f"{'supermarché':26} {'source':8} {'magasins ok/testés/listés':26} {'dernier fichier':14} {'âge médian':10} {'<24h':5}")
    ok_direct = ok_kaggle = fail = 0
    for mine in order:
        r = R.get(mine, {})
        mode = r.get("mode", "ECHEC")
        if mode == "direct":
            ok_direct += 1
        elif mode == "kaggle":
            ok_kaggle += 1
        else:
            fail += 1
        stores = f"{r.get('stores_ok', 0)}/{r.get('stores_tested', 0)}/{r.get('stores_listed', 0)}"
        if mode == "kaggle":
            lastf = "données " + (r["info"]["data_max"].strftime("%d/%m") if r["info"].get("data_max") else "?")
            A(f"{mine:26} {mode:8} {str(r['info'].get('stores', '?')) + ' magasins (fichier unique)':26} {lastf:14} {r.get('age_h_txt', '-'):10} {'-':5}")
        else:
            A(f"{mine:26} {mode:8} {stores:26} {fmt_dt(r.get('last_pub')):14} {('%.0f h' % r['age_med_h']) if r.get('age_med_h') is not None else '-':10} {('%.0f%%' % r['fresh24']) if r.get('fresh24') is not None else '-':5}")
    A("")
    A(f"=> {ok_direct} supermarchés en direct depuis GitHub, {ok_kaggle} via Kaggle, {fail} sans aucune source")
    A("")
    A("2) PRIX: qualité des fichiers lus")
    A(f"{'supermarché':26} {'articles/magasin':16} {'dans products_v2':16} {'produits distincts':18} {'doublons':9} {'prix=0':7} {'codes internes':14}")
    for mine in order:
        r = R.get(mine)
        if not r or "acc" not in r:
            continue
        a = r["acc"]
        n = max(1, r["stores_ok"] if r["mode"] == "direct" else (r.get("info", {}).get("stores") or 1))
        A(f"{mine:26} {a['n_items'] // n:<16} {pct(a['matched'], a['n_items']):16} {len(a['codes_seen']):<18} {pct(a['dups'], a['n_items']):9} {pct(a['zero'], a['n_items']):7} {pct(a['internal'], a['n_items']):14}")
    A("")
    A("3) PROMOS: du fichier du magasin à l'offre en français")
    A("(promos du fichier d'un magasin = en moyenne par magasin ; 'uniques' = promos différentes une fois les doublons entre magasins retirés)")
    A(f"{'supermarché':26} {'promos/magasin':14} {'expirées/magasin':16} {'uniques':8} {'sans produit':13} {'affichées sûres':16} {'plausibles':11} {'non vérif.':11} {'cachées':8} {'% affichées':11}")
    G = collections.Counter()
    hid_all = collections.Counter()
    ex_all = []
    for mine in order:
        r = R.get(mine)
        if not r or "ev" not in r:
            continue
        ev, a = r["ev"], r["acc"]
        t, S = ev["tiers"], ev["S"]
        base = S["avec_produit"] - S["erreur_moteur"]
        shown = t["SUR"] + t["PLAUSIBLE"] + t["NONVERIF"]
        nst = max(1, r["stores_ok"] if r["mode"] == "direct" else (r.get("info", {}).get("stores") or 1))
        A(f"{mine:26} {a['ptot'] // nst:<14} {a['pexp'] // nst:<16} {S['uniques']:<8} {S['sans_produit']:<13} {t['SUR']:<16} {t['PLAUSIBLE']:<11} {t['NONVERIF']:<11} {t['CACHEE']:<8} {pct(shown, base):11}")
        G["base"] += base
        G["shown"] += shown
        G["sur"] += t["SUR"]
        G["hebrew"] += ev["hebrew"]
        G["err"] += S["erreur_moteur"]
        for k, v in ev["hidden"].items():
            hid_all[k] += v
        for e in ev["examples"][:2]:
            ex_all.append((mine,) + e)
    A("")
    A(f"=> sur {G['base']} promos (avec produit connu, non expirées): {G['shown']} affichables = {pct(G['shown'], G['base'])}, dont {G['sur']} 'sûres' (chiffres du champ = chiffres du texte)")
    A(f"=> hébreu visible dans une offre française: {G['hebrew']} (doit être 0) | erreurs du moteur: {G['err']} (doit être 0)")
    A("")
    A("4) POURQUOI DES PROMOS RESTENT CACHÉES (statut, raison, nombre)")
    for k, v in hid_all.most_common(10):
        A(f"  {k[0]:<12} {k[1]:<28} {v}")
    A("")
    A("5) EXEMPLES D'OFFRES FABRIQUÉES (24 au hasard)  [supermarché] produit : offre (niveau)")
    random.Random(2).shuffle(ex_all)
    for mine, he, name_fr, fr, tier, w in ex_all[:24]:
        A(f"  [{mine}] {name_fr[:42]} : {fr} ({tier.lower()})")
    A("")
    A("6) COMPLÉTUDE DES LISTES DE FICHIERS (signal d'alerte si la liste est tronquée)")
    nflag = 0
    for mine in order:
        r = R.get(mine, {})
        if r.get("mode") == "direct":
            flag = []
            if r.get("truncated"):
                flag.append("LISTE À 1000 FICHIERS = peut-être tronquée")
            if r.get("stores_official") and r["stores_listed"] < 0.9 * r["stores_official"]:
                flag.append(f"magasins vus {r['stores_listed']} < magasins officiels {r['stores_official']}")
            if r.get("stores_price_only"):
                flag.append(f"{r['stores_price_only']} magasins avec prix mais sans fichier promos")
            if flag:
                A(f"  {mine}: " + " ; ".join(flag))
                nflag += 1
    if not nflag:
        A("  aucune alerte")
    A("")
    A("7) ERREURS ET AVERTISSEMENTS")
    for mine in order:
        r = R.get(mine, {})
        if r.get("err"):
            A(f"  {mine}: {r['err']}")
        for e in (r.get("acc") or {}).get("errs", [])[:3]:
            A(f"  {mine}: {e}")
    for w in WARN[:15]:
        A("  " + w)
    A("")
    A("8) TEMPS PAR SUPERMARCHÉ (secondes de lecture)")
    A("  " + " | ".join(f"{m} {R[m].get('secs', 0):.0f}" for m in order if m in R and R[m].get('secs')))
    # ---- rapport long
    LG.extend(SH)
    LG.append("")
    LG.append("=" * 80)
    LG.append("DÉTAIL: exemples d'offres par supermarché (12 chacun)  [niveau] produit | texte hébreu | offre")
    for mine in order:
        r = R.get(mine)
        if not r or "ev" not in r:
            continue
        LG.append(f"\n--- {mine} ---")
        for he, name_fr, fr, tier, w in r["ev"]["examples"]:
            LG.append(f"  [{tier}] {name_fr[:45]} | {he[:80]} | {fr}")
    return SH, LG


def write_reports(prods, order):
    try:
        SH, LG = build_report(prods, order)
    except Exception:
        SH = ["ERREUR en fabriquant le rapport:", traceback.format_exc()]
        LG = SH
    with open(OUT_SHORT, "w", encoding="utf-8") as f:
        f.write("\n".join(SH) + "\n")
    with open(OUT_LONG, "w", encoding="utf-8") as f:
        f.write("\n".join(LG) + "\n")


# ---------------------------------------------------------------------------- programme principal
def main():
    say(f"Démarrage {now_il():%Y-%m-%d %H:%M} (Israël) | magasins par supermarché: {STORES} | workers: {WORKERS}")
    prods = {}
    order = list(CHAINS)
    try:
        say("[1] lecture de products_v2 ...")
        prods = load_products()
        say(f"    {len(prods)} produits")
        if len(prods) < 30000:
            WARN.append(f"seulement {len(prods)} produits lus (attendu ~52000)")
        import israeli_prices as ilp  # noqa

        # ---- liste des fichiers
        say("[2] liste des fichiers de chaque supermarché ...")
        infos = {}
        with ThreadPoolExecutor(WORKERS) as ex:
            futs = {ex.submit(list_chain, m, s): m for m, s in CHAINS.items()}
            for fu in as_completed(futs):
                m = futs[fu]
                try:
                    infos[m] = fu.result()
                    say(f"    {m}: {infos[m]['files']} fichiers, {infos[m]['stores_listed']} magasins")
                except Exception as e:
                    R[m] = {"mode": "ECHEC", "err": f"liste impossible: {type(e).__name__}: {str(e)[:140]}"}
                    say(f"    {m}: ECHEC {type(e).__name__}")
        # ---- magasins
        say("[3] lecture des prix et promos des magasins ...")
        accs = {m: new_acc() for m in infos}
        uniqs = {m: accs[m]["uniq"] for m in infos}
        jobs = []
        for m, inf in infos.items():
            for sid, pref, qref in inf["tasks"]:
                jobs.append((m, sid, pref, qref))
        jobs.sort(key=lambda j: 0 if j[0] in HEAVY else 1)
        t_chain = collections.defaultdict(float)
        with ThreadPoolExecutor(WORKERS) as ex:
            futs = {}
            for m, sid, pref, qref in jobs:
                if out_of_time():
                    break
                futs[ex.submit(do_store, m, CHAINS[m], sid, pref, qref, prods, uniqs[m])] = m
            for n, fu in enumerate(as_completed(futs), 1):
                m = futs[fu]
                out = fu.result()
                t_chain[m] += out["secs"]
                merge_store(accs[m], out)
                say(f"    {n}/{len(futs)} {m} magasin {out['store']}: {'ok' if out['ok'] else 'ECHEC ' + str(out.get('err'))} ({out['secs']:.0f}s)")
        for m, inf in infos.items():
            a = accs[m]
            ok_n = sum(1 for s in a["stores"] if s["ok"])
            r = {"mode": "direct" if ok_n else "ECHEC", "acc": a, "secs": t_chain[m], "stores_tested": len(a["stores"]),
                 "stores_ok": ok_n, "stores_listed": inf["stores_listed"], "stores_both": inf["stores_both"],
                 "stores_price_only": inf["stores_price_only"], "stores_official": inf.get("stores_official"),
                 "truncated": inf["truncated"], "age_med_h": inf.get("age_med_h"), "fresh24": inf.get("fresh24"),
                 "last_pub": inf.get("last_pub")}
            if not ok_n:
                r["err"] = "la liste marche mais aucun magasin lu (" + "; ".join(a["errs"][:2]) + ")"
            R[m] = r
        write_reports(prods, order)

        # ---- Kaggle pour ceux qui ne marchent pas en direct
        need = [m for m in order if R.get(m, {}).get("mode") != "direct"]
        say(f"[4] à prendre sur Kaggle: {need}")
        if need and not KAGGLE_TOKEN:
            for m in need:
                R.setdefault(m, {"mode": "ECHEC"})["err"] = (R[m].get("err") or "") + " | Kaggle non testé (secret KAGGLE_API_TOKEN absent)"
        elif need:
            try:
                from kaggle.api.kaggle_api_extended import KaggleApi
                api = KaggleApi()
                api.authenticate()
                names = kg_list(api)
                workdir = os.path.abspath("kg_tmp")
                os.makedirs(workdir, exist_ok=True)
                for m in need:
                    if out_of_time():
                        break
                    say(f"    Kaggle: {m} ...")
                    try:
                        acc, info = kaggle_chain(m, api, names, prods, workdir)
                        age = None
                        if info.get("data_max"):
                            age = (now_il().date() - info["data_max"]).days
                        R[m] = {"mode": "kaggle", "acc": acc, "info": info, "secs": info["secs"],
                                "age_h_txt": (f"{age} jour(s)" if age is not None else "-"),
                                "stores_ok": info.get("stores", 0), "stores_tested": info.get("stores", 0),
                                "stores_listed": info.get("stores", 0)}
                        say(f"      ok: prix {info['price_mb']:.0f} Mo, promos {info['promo_mb']:.0f} Mo, {info['secs']:.0f}s")
                    except Exception as e:
                        R.setdefault(m, {"mode": "ECHEC"})
                        R[m]["mode"] = "ECHEC"
                        R[m]["err"] = (R[m].get("err") or "") + f" | Kaggle: {type(e).__name__}: {str(e)[:140]}"
                        say(f"      ECHEC Kaggle {m}: {type(e).__name__}: {str(e)[:120]}")
            except Exception as e:
                for m in need:
                    R.setdefault(m, {"mode": "ECHEC"})["err"] = (R[m].get("err") or "") + f" | Kaggle inutilisable: {type(e).__name__}: {str(e)[:120]}"

        # ---- moteur d'offres
        say("[5] fabrication des offres en français ...")
        for m in order:
            r = R.get(m)
            if r and "acc" in r:
                try:
                    r["ev"] = evaluate_chain(m, r["acc"], prods)
                    t = r["ev"]["tiers"]
                    say(f"    {m}: {r['ev']['S']['uniques']} promos uniques, affichées {t['SUR'] + t['PLAUSIBLE'] + t['NONVERIF']}, cachées {t['CACHEE']}")
                except Exception as e:
                    r["err"] = (r.get("err") or "") + f" | moteur: {type(e).__name__}: {str(e)[:120]}"
    except SystemExit as e:
        WARN.append(f"ARRÊT: {e}")
        say(f"ARRÊT: {e}")
    except Exception:
        WARN.append("ERREUR GÉNÉRALE: " + traceback.format_exc()[-600:])
        say(traceback.format_exc())
    finally:
        write_reports(prods, order)
        say("Rapport écrit: " + OUT_SHORT)


if __name__ == "__main__":
    main()
    sys.stdout.flush()
    os._exit(0)
