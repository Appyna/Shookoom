#!/usr/bin/env python3
"""
TEST "STRATEGIE PRICEZ" - Shookoom  (LECTURE SEULE, 0 $, aucune IA)

Idee: ne plus traduire le texte des promos. On lit les CHAMPS CHIFFRES du fichier du magasin
(prix, quantite, remise, club, limite, achat minimum, dates), on retrouve le(s) produit(s) par
code-barres (nom francais deja dans products_v2) et le CODE ecrit l'offre en francais avec des
phrases fixes. Chaque offre construite est CONTROLEE contre les chiffres du texte hebreu.

Statuts:
  VERIFIE     les chiffres du champ == les chiffres du texte (offre sure)
  APPROX      identique a 0,02 pres (arrondi)
  CHAMPS_SEULS le texte n'a aucun chiffre: seul le champ donne l'offre (a surveiller)
  CONFLIT     champ et texte se contredisent -> promo cachee
  NON_GERE    cas complique (cadeau croise, au poids, prix multiples...) -> cachee
Ecrit ~/Shookoom/promo_offer_report.txt
"""
import os, re, csv, sys, json, ast, time, random, collections
import urllib.request, urllib.parse, urllib.error

csv.field_size_limit(10_000_000)

BASE = os.path.expanduser(os.environ.get("KAGGLE_DIR", "~/kaggle_2024"))
OUT_DIR = os.path.expanduser("~/Shookoom")
MAX_ROWS = int(os.environ.get("MAX_ROWS", "400000"))
SAMPLE_PER_CHAIN = int(os.environ.get("SAMPLE_PER_CHAIN", "600"))
SUPABASE_URL = os.environ.get("SUPABASE_URL", "https://iwqaichmldpsutfujoco.supabase.co").rstrip("/")

CHAINS = [
    "shufersal", "yaynotbitanandcarrefour", "doralon", "freshmarketandsuperdosh",
    "hazihinam", "keshet", "kingstore", "maayan2000", "mahsaniashuknewsource",
    "netivhased", "osherad", "polizer", "ramilevy", "shefabarcartashem",
    "shukahir", "stopmarket", "tivtaam", "victorynewsource", "yohananof",
    "zolvebegadol", "supersapir", "superyuda",
]
NUM = re.compile(r"\d+(?:[.,]\d+)?")
INTERNAL = re.compile(r"פיצוי|שילוט|להחלטה|טסט|\btest\b", re.I)


# ------------------------------------------------------------------ lecture des champs
def parse_cell(v):
    v = (v or "").strip()
    if not v or v[0] not in "{[":
        return None
    try:
        return json.loads(v)
    except Exception:
        try:
            return ast.literal_eval(v)
        except Exception:
            return None


def walk(o, out, depth=0):
    if depth > 8:
        return
    if isinstance(o, dict):
        for k, v in o.items():
            kl = str(k).lower().strip()
            if isinstance(v, (dict, list)):
                walk(v, out, depth + 1)
            elif v is not None and str(v).strip() != "":
                out[kl].append(str(v).strip())
    elif isinstance(o, list):
        for x in o:
            walk(x, out, depth + 1)


def flatten_row(row):
    out = collections.defaultdict(list)
    for k, v in row.items():
        if k is None or v is None or not str(v).strip():
            continue
        parsed = parse_cell(v)
        if parsed is None:
            out[k.lower().strip()].append(str(v).strip())
        else:
            walk(parsed, out)
    return out


def tonum(x):
    try:
        return float(str(x).replace(",", ".").strip())
    except ValueError:
        return None


def vals(d, *keys, lo=0.0, hi=9999.0):
    res = set()
    for key in keys:
        for x in d.get(key, []):
            n = tonum(x)
            if n is not None and lo < n < hi:
                res.add(round(n, 4))
    return sorted(res)


def first(d, key):
    v = d.get(key, [])
    return v[0] if v else ""


def canon(n):
    return "%g" % n


def fmt(n):
    if abs(n - round(n)) < 1e-9:
        return "%d" % round(n)
    s = "%.2f" % n
    return s.replace(".", ",")


UNITS = r"(?:גרם|גר'|גר|ג'|ג|מ\"ל|מ'ל|מ ל|מל|ליטר|ל'|ק\"ג|ק ג|קג|קילו|יח'|יח|מטר|ס\"מ|שק|ל)"
SIZE_RE = re.compile(r"(?<![\d.,])\d+(?:[.,]\d+)?(?:\s*-\s*\d+(?:[.,]\d+)?)?\s*" + UNITS + r"(?![\u0590-\u05FF])")
QTY_UNIT_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:יח['’]?|יחידות|ק\"ג|ק ג|קג|קילו)\s*(?=-?\s*ב\s*-?\s*\d)")


def norm_he(he):
    """'2 יח' ב 25' / '2 ק"ג ב-120' -> '2 ב 25' (la quantité reste, l'unité part)."""
    return QTY_UNIT_RE.sub(r"\1 ", he)


def text_nums(he):
    he = SIZE_RE.sub(" ", norm_he(he))
    out = []
    for m in NUM.findall(he):
        n = tonum(m)
        if n is not None:
            out.append(n)
    return out


NONPUBLIC = re.compile(r"עובד|סיטונא|ארגון|קיבוץ")
HEB = re.compile(r"[\u0590-\u05FF]")


def club_info(d, he=""):
    """Retourne (club_public: bool, non_public: bool, inconnu: bool).
    Formats vus: '0', '1', '0 - כלל הלקוחות', '1=עובדים', '(2=מועדון קרפור אשראי|...)'."""
    club, nonpub, unknown = False, False, False
    _joined = " ".join(d.get("clubid", []))
    if "HEBREW" in _joined and "ARABIC" in _joined:
        # liste qui énumère tous les groupes de clients (hébreu, arabe, employés, etc.) = promo pour tout le monde
        return False, False, False
    for x in d.get("clubid", []):
        s = x.strip()
        if not s or s.lower() in ("none", "null"):
            continue
        if HEB.search(s):
            if NONPUBLIC.search(s):
                nonpub = True
            elif "כלל הלקוחות" in s:
                pass
            else:
                club = True
        else:
            m = re.match(r"\(?\s*(\d+)", s)
            if m and int(m.group(1)) != 0:
                unknown = True
    if re.search(r"מועדון|חברי", he):
        club = True
    return club, nonpub, unknown


def is_true(x):
    return str(x).strip().lower() in ("1", "true", "y", "yes", "כן")


def end_date(d):
    for key in ("promotionenddate", "promotionenddatetime"):
        for x in d.get(key, []):
            m = re.search(r"(\d{4})-(\d{2})-(\d{2})", x)
            if m:
                y, mo, da = int(m.group(1)), int(m.group(2)), int(m.group(3))
            else:
                m = re.search(r"(\d{1,2})[/.](\d{1,2})[/.](\d{4})", x)
                if not m:
                    continue
                da, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
            if 2025 <= y <= 2030 and 1 <= mo <= 12 and 1 <= da <= 31:
                try:
                    import datetime as _dt
                    if (_dt.date(y, mo, da) - _dt.date.today()).days > 300:
                        return None
                except ValueError:
                    continue
                return f"{da:02d}/{mo:02d}/{y}"
    return None


# ------------------------------------------------------------------ construction de l'offre (phrases fixes)
def pl(n, sing, plur):
    return sing if n < 2 else plur


def build(d, n_items, he=""):
    """Retourne dict(status, fr, kind, why, req_nums, flags, approx_tol)."""
    res = {"fr": None, "kind": "", "why": "", "req": [], "flags": []}
    prices = vals(d, "discountedprice")
    qtys = vals(d, "minqty")
    rates = vals(d, "discountrate", hi=10000.0)
    offered = vals(d, "minnoofitemoffered", "minnoofitemofered")
    maxq = vals(d, "maxqty")
    minbuy = vals(d, "minpurchaseamount", "minpurchaseamnt", "minamount")
    club, nonpub, club_unknown = club_info(d, he)
    if re.search(r"עובד|קיבוץ|סיטונא", he):
        nonpub = True
        club = False
    minbuy = [m for m in minbuy if m > 1]
    coupon = any(is_true(x) for x in d.get("additionaliscoupon", []))
    gift_item = any(is_true(x) for x in d.get("isgiftitem", []))
    weighed = any(is_true(x) for x in d.get("bisweighted", []) + d.get("isweightedpromo", []))
    if club:
        res["flags"].append("club")
    if club_unknown:
        res["flags"].append("club_inconnu")
    if coupon:
        res["flags"].append("coupon")
    if maxq:
        res["flags"].append("limite")
    if minbuy:
        res["flags"].append("achat_min")

    if nonpub:
        res["why"] = "reserve_employes_ou_pro"
        return res
    # plusieurs taux sont normaux (un par produit, calcules): ils ne comptent que s'il n'y a pas de prix
    if len(prices) > 1 or len(qtys) > 1 or len(minbuy) > 1 or len(maxq) > 1 or (not prices and len(rates) > 1):
        res["why"] = "valeurs_multiples"
        return res
    if (qtys and qtys[0] >= 100) or (prices and prices[0] >= 2000):
        res["why"] = "gros_ou_pro"
        return res
    if n_items > 60:
        res["why"] = "trop_de_produits"
        return res
    gift_words = bool(re.search(r"מתנה|חינם|קנה|קבל|1\+1|\+1", he))
    if gift_item and (gift_words or not prices):
        res["why"] = "article_cadeau_croise"
        return res
    if weighed and qtys and qtys[0] >= 2:
        res["why"] = "au_poids"
        return res
    if weighed:
        if prices and re.search(r"ק\"ג|קג|קילו|ק'ג|לק", he) and not (qtys and qtys[0] >= 1):
            res["weighed_kg"] = True
        elif prices and re.search(r"ק\"ג|קג|קילו|לק", he):
            res["weighed_kg"] = True
        else:
            res["why"] = "au_poids"
            return res

    q = qtys[0] if qtys else None
    base = None
    if prices:
        p = prices[0]
        if q and q >= 2:
            base = f"{fmt(q)} pour {fmt(p)} ₪"
            res["kind"] = "N_pour_prix"
            res["req"] = [q, p]
            res["unit"] = p / q
            if n_items > 1:
                base += f" (à choisir parmi {n_items} produits)"
        else:
            base = f"{fmt(p)} ₪"
            res["kind"] = "prix_unique"
            res["req"] = [p]
            res["unit"] = p
    elif rates:
        r = rates[0] * 100 if rates[0] <= 1 else rates[0]
        if r >= 100:
            res["why"] = "coupon_cadeau"
            return res
        else:
            base = f"-{fmt(r)} %"
            res["kind"] = "remise_pct"
            res["req"] = [r]
        if q and q >= 2:
            base += f" dès {fmt(q)} achetés"
            res["req"].append(q)
    elif offered and q:
        o = offered[0]
        base = f"{fmt(q)} {pl(q, 'acheté', 'achetés')}, {fmt(o)} {pl(o, 'offert', 'offerts')}"
        res["kind"] = "N_plus_M"
        res["req"] = [q, o]
    else:
        res["why"] = "ni_prix_ni_taux_ni_cadeau"
        return res

    if res.get("weighed_kg") and res["kind"] in ("prix_unique", "N_pour_prix"):
        base = base.replace(" ₪", " ₪ le kg", 1)
    parts = [base]
    if club:
        parts.append("réservé aux membres du club")
    if coupon:
        parts.append("coupon")
    if maxq:
        parts.append(f"limité à {fmt(maxq[0])}")
        res["req_soft"] = [maxq[0]]
    if minbuy:
        parts.append(f"dès {fmt(minbuy[0])} ₪ d'achat")
    ed = end_date(d)
    if ed:
        parts.append(f"jusqu'au {ed}")
    res["fr"] = " – ".join(parts)
    return res


def check_against_text(he, req):
    """VERIFIE / APPROX / CHAMPS_SEULS / CONFLIT"""
    tn = text_nums(he)
    if not tn:
        return "CHAMPS_SEULS"
    approx = False
    for need in req:
        if any(abs(t - need) < 1e-6 for t in tn):
            continue
        if any(abs(t - need) <= 0.021 for t in tn):
            approx = True
            continue
        return "CONFLIT"
    return "APPROX" if approx else "VERIFIE"


# ------------------------------------------------------------------ fichiers et base
def find_promo_file(folder):
    cands = []
    for root, _, files in os.walk(folder):
        for f in files:
            fl = f.lower()
            if fl.endswith(".csv") and "promo" in fl and "full" in fl:
                cands.append(os.path.join(root, f))
    return sorted(cands)[-1] if cands else None


def read_chain(slug):
    folder = os.path.join(BASE, slug)
    p = find_promo_file(folder) if os.path.isdir(folder) else None
    if not p:
        return None
    rng = random.Random(11)
    res, seen = [], set()
    with open(p, newline="", encoding="utf-8-sig", errors="replace") as f:
        rd = csv.DictReader(f)
        rd.fieldnames = [(c or "").strip().lower() for c in (rd.fieldnames or [])]
        for i, row in enumerate(rd):
            if i >= MAX_ROWS:
                break
            d = (row.get("promotiondescription") or "").strip()
            if len(d) < 3 or d in seen:
                continue
            seen.add(d)
            j = len(seen)
            if len(res) < SAMPLE_PER_CHAIN:
                res.append(row)
            else:
                r = rng.randint(0, j - 1)
                if r < SAMPLE_PER_CHAIN:
                    res[r] = row
    return res


def fetch_products(codes):
    key = os.environ.get("SUPABASE_KEY", "").strip()
    if not key:
        sys.exit("SUPABASE_KEY manquante: relance la commande avec la cle Supabase.")
    codes = sorted(codes)
    found = {}
    for s in range(0, len(codes), 80):
        chunk = codes[s:s + 80]
        variants = []
        for c in chunk:
            variants += [c, c.zfill(13)]
        q = urllib.parse.urlencode({"select": "barcode,name_he,name_fr",
                                    "barcode": "in.(" + ",".join(dict.fromkeys(variants)) + ")"}, safe="(),.")
        req = urllib.request.Request(f"{SUPABASE_URL}/rest/v1/products_v2?{q}",
                                     headers={"apikey": key, "Authorization": "Bearer " + key})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                rows = json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            sys.exit(f"Supabase a repondu {e.code}: {e.read().decode('utf-8', 'replace')[:300]}")
        except Exception as e:
            sys.exit(f"Supabase injoignable: {e}")
        for o in rows:
            found[str(o["barcode"]).lstrip("0")] = (o.get("name_he") or "", o.get("name_fr") or "")
        if (s // 80) % 25 == 0:
            print(f"    produits: {min(s + 80, len(codes))}/{len(codes)}", flush=True)
    return found


def item_codes(d):
    out, seen = [], set()
    for x in d.get("itemcode", []) + d.get("item_code", []):
        c = x.strip().lstrip("0")
        if c.isdigit() and 5 <= len(c) <= 14 and c not in seen:
            seen.add(c)
            out.append(c)
    return out


# ------------------------------------------------------------------ analyse


# =====================================================================================
#                              LABORATOIRE  (tout dans un seul script)
# =====================================================================================
SAMPLE_PER_CHAIN = int(os.environ.get("SAMPLE_PER_CHAIN", "500"))
MAX_PRICE_ROWS = int(os.environ.get("MAX_PRICE_ROWS", "1500000"))
AI_MAX = int(os.environ.get("AI_MAX", "120"))
ANTHROPIC_KEY = os.environ.get("ANTHROPIC_API_KEY", "").strip()
AI_MODEL = os.environ.get("AI_MODEL", "claude-sonnet-5-5")
HEBREW = re.compile(r"[֐-׿]")

CHAIN_FR = {
    "shufersal": "Shufersal", "yaynotbitanandcarrefour": "Yeinot Bitan / Carrefour", "doralon": "Dor Alon (AM:PM)",
    "freshmarketandsuperdosh": "Fresh Market / Super Dosh", "hazihinam": "Hazi Hinam", "keshet": "Keshet Teamim",
    "kingstore": "King Store", "maayan2000": "Maayan 2000", "mahsaniashuknewsource": "Mahsanei HaShuk",
    "netivhased": "Netiv HaHesed", "osherad": "Osher Ad", "polizer": "Polizer", "ramilevy": "Rami Levy",
    "shefabarcartashem": "Shefa Barcart Ashem", "shukahir": "Shuk HaIr", "stopmarket": "Stop Market",
    "tivtaam": "Tiv Taam", "victorynewsource": "Victory", "yohananof": "Yochananof", "zolvebegadol": "Zol Bega'dol",
    "supersapir": "Super Sapir", "superyuda": "Super Yuda",
}
GIFT_WORDS = re.compile(r"מתנה|חינם|קנה|קבל")
SIZE_STRIP = SIZE_RE


# ------------------------------------------------------------------ 1) lecture independante du TEXTE hebreu
def parse_text_offer(he):
    """Deuxieme source: lit l'offre directement dans le texte hebreu avec des motifs fixes.
    Retourne dict(kind, q, p, r, o, club, limit) ou None si ambigu / rien de clair."""
    m2 = re.search(r"השני\s*ב?\s*-?\s*(\d+)\s*%", he)
    if m2 and not GIFT_WORDS.search(he):
        return {"club": bool(re.search(r"מועדון", he)), "kind": "second_pct", "r": float(m2.group(1))}
    if GIFT_WORDS.search(he) or re.search(r"השני|שנייה|שניה|הזול|1/2|חצי", he):
        return None
    t = SIZE_STRIP.sub(" ", norm_he(he))
    t = re.sub(r'ש"ח|שח|ש\'|₪|ש$', " ", t)
    t = t.replace("־", "-")
    out = {"club": bool(re.search(r"מועדון|חברי", he))}
    m = re.search(r"מוגבל\s*(?:ל)?\s*-?\s*(\d+)|מוג\s*\.?\s*(\d+)", t)
    if m:
        out["limit"] = float(m.group(1) or m.group(2))
        t = t[:m.start()] + " " + t[m.end():]
    m = re.search(r"(\d+)\s*\+\s*(\d+)", t)
    if m and "%" not in t:
        out.update(kind="N_plus_M", q=float(m.group(1)), o=float(m.group(2)))
        return out
    pcts = re.findall(r"(\d+(?:[.,]\d+)?)\s*%", t)
    t_nopct = re.sub(r"\d+(?:[.,]\d+)?\s*%", " ", t)
    # "N ב P"
    ms = list(re.finditer(r"(?<![\d.,])(\d{1,2})\s*-?\s*ב\s*-?\s*(\d+(?:[.,]\d+)?)", t_nopct))
    if len(ms) == 1:
        q, p = tonum(ms[0].group(1)), tonum(ms[0].group(2))
        if q and q >= 2 and p:
            out.update(kind="N_pour_prix", q=q, p=p)
            return out
    if len(ms) > 1:
        return None
    # "ב P"  (prix unique) ou nombre decimal isole
    ms = list(re.finditer(r"ב\s*-?\s*(\d+(?:[.,]\d+)?)", t_nopct))
    if len(ms) == 1:
        p = tonum(ms[0].group(1))
        if p:
            out.update(kind="prix_unique", p=p)
            return out
    if len(ms) > 1:
        return None
    nums = [tonum(x) for x in NUM.findall(t_nopct)]
    nums = [n for n in nums if n]
    if len(pcts) == 1 and not nums and "הנחה" in he:
        r = tonum(pcts[0])
        if r and 0 < r < 100:
            out.update(kind="remise_pct", r=r)
            return out
    if len(nums) == 1 and not pcts:
        out.update(kind="prix_unique", p=nums[0], weak=True)
        return out
    if len(nums) == 1 and len(pcts) == 1:
        out.update(kind="prix_unique", p=nums[0], weak=True)  # ex "8 50%": le % est du bruit pres du prix
        return out
    return None


def phrase_from(tp, extra_club=False):
    k = tp.get("kind")
    if k == "N_pour_prix":
        base = f"{fmt(tp['q'])} pour {fmt(tp['p'])} ₪"
    elif k == "prix_unique":
        base = f"{fmt(tp['p'])} ₪"
    elif k == "remise_pct":
        base = f"-{fmt(tp['r'])} %"
    elif k == "second_pct":
        base = f"2ᵉ article à -{fmt(tp['r'])} %"
    elif k == "N_plus_M":
        base = f"{fmt(tp['q'])} {pl(tp['q'], 'acheté', 'achetés')}, {fmt(tp['o'])} {pl(tp['o'], 'offert', 'offerts')}"
    else:
        return None
    parts = [base]
    if tp.get("club") or extra_club:
        parts.append("réservé aux membres du club")
    if tp.get("limit"):
        parts.append(f"limité à {fmt(tp['limit'])}")
    return " – ".join(parts)


# ------------------------------------------------------------------ 2) prix normal (fichiers de prix)
def find_price_file(folder):
    cands = []
    for root, _, files in os.walk(folder):
        for f in files:
            fl = f.lower()
            if fl.endswith(".csv") and "price" in fl and "promo" not in fl and "full" in fl:
                cands.append(os.path.join(root, f))
    return sorted(cands)[-1] if cands else None


def load_regular_prices(slug, wanted):
    """{code_sans_zeros: (prix_normal_median, vendu_au_poids)} pour les codes demandes (lecture limitee)."""
    folder = os.path.join(BASE, slug)
    p = find_price_file(folder) if os.path.isdir(folder) else None
    if not p or not wanted:
        return None
    found = collections.defaultdict(list)
    weighed = {}
    with open(p, newline="", encoding="utf-8-sig", errors="replace") as f:
        rd = csv.reader(f)
        try:
            head = [(h or "").strip().lower() for h in next(rd)]
        except StopIteration:
            return None
        ic = next((i for i, h in enumerate(head) if h == "itemcode"), None)
        pc = next((i for i, h in enumerate(head) if h in ("itemprice", "price")), None)
        wc = next((i for i, h in enumerate(head) if h in ("bisweighted", "isweighted")), None)
        if ic is None or pc is None:
            return None
        for n, row in enumerate(rd):
            if n >= MAX_PRICE_ROWS:
                break
            if len(row) <= max(ic, pc):
                continue
            c = row[ic].strip().lstrip("0")
            if c in wanted:
                v = tonum(row[pc])
                if v and 0 < v < 100000 and len(found[c]) < 5:
                    found[c].append(v)
                if wc is not None and len(row) > wc and is_true(row[wc]):
                    weighed[c] = True
    out = {}
    for c, lst in found.items():
        lst.sort()
        out[c] = (lst[len(lst) // 2], weighed.get(c, False))
    return out


def plaus(unit, reg):
    """'ok' | 'sans_economie' | 'trop_bas' | 'inconnu' (pas de prix normal) | 'na'"""
    if unit is None:
        return "na"
    if not reg:
        return "inconnu"
    ratio = unit / reg
    if ratio > 1.02:
        return "sans_economie"
    if ratio < 0.15:
        return "trop_bas"
    return "ok"


# ------------------------------------------------------------------ 3) prix par produit (groupes JSON)
def item_pairs(row):
    """{code: (prix, qte, taux)} quand le fichier donne un prix propre a chaque groupe/produit."""
    pairs = {}

    def rec(o, ctx, depth=0):
        if depth > 9:
            return
        if isinstance(o, dict):
            c2 = dict(ctx)
            for k, v in o.items():
                kl = str(k).lower().strip()
                if kl in ("discountedprice", "minqty", "discountrate") and not isinstance(v, (dict, list)):
                    c2[kl] = v
            for k, v in o.items():
                kl = str(k).lower().strip()
                if kl == "itemcode" and not isinstance(v, (dict, list)):
                    code = str(v).strip().lstrip("0")
                    if code.isdigit():
                        pairs[code] = (tonum(c2.get("discountedprice")), tonum(c2.get("minqty")), tonum(c2.get("discountrate")))
                elif isinstance(v, (dict, list)):
                    rec(v, c2, depth + 1)
        elif isinstance(o, list):
            for x in o:
                rec(x, ctx, depth + 1)

    top = {}
    for k, v in row.items():
        if k is None or v is None:
            continue
        kl = k.lower().strip()
        parsed = parse_cell(v)
        if parsed is None:
            if kl in ("discountedprice", "minqty", "discountrate") and str(v).strip():
                top[kl] = v
    for k, v in row.items():
        if k is None or v is None:
            continue
        parsed = parse_cell(v)
        if parsed is not None:
            rec(parsed, top)
    return pairs


# ------------------------------------------------------------------ 4) dates
def date_vals(d, keys):
    res = []
    for key in keys:
        for x in d.get(key, []):
            m = re.search(r"(\d{4})-(\d{2})-(\d{2})", x)
            if m:
                res.append((int(m.group(1)), int(m.group(2)), int(m.group(3))))
                continue
            m = re.search(r"(\d{1,2})[/.](\d{1,2})[/.](\d{4})", x)
            if m:
                res.append((int(m.group(3)), int(m.group(2)), int(m.group(1))))
    return [t for t in res if 2020 <= t[0] <= 2030]


# ------------------------------------------------------------------ 5) variantes de code-barres
def variants(c):
    c = c.strip()
    z = c.lstrip("0")
    v = {c, z, z.zfill(8), z.zfill(12), z.zfill(13), z.zfill(14)}
    if z.isdigit() and len(z) == 12:
        s = sum(int(x) * (3 if i % 2 else 1) for i, x in enumerate(z))
        v.add(z + str((10 - s % 10) % 10))
    return v


def fetch_by_variants(codes):
    key = os.environ.get("SUPABASE_KEY", "").strip()
    codes = sorted(codes)
    found = {}
    for s in range(0, len(codes), 40):
        chunk = codes[s:s + 40]
        allv = set()
        back = {}
        for c in chunk:
            for v in variants(c):
                allv.add(v)
                back[v.lstrip("0")] = c
        q = urllib.parse.urlencode({"select": "barcode,name_fr", "barcode": "in.(" + ",".join(sorted(allv)) + ")"}, safe="(),.")
        req = urllib.request.Request(f"{SUPABASE_URL}/rest/v1/products_v2?{q}",
                                     headers={"apikey": key, "Authorization": "Bearer " + key})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                rows = json.loads(r.read().decode("utf-8"))
        except Exception:
            continue
        for o in rows:
            b = str(o["barcode"]).lstrip("0")
            if b in back:
                found[back[b]] = (o.get("name_fr") or "", b)
    return found


# ------------------------------------------------------------------ 6) option IA (extraction de chiffres seulement)
def ai_extract(he):
    prompt = ("Texte de promotion d'un supermarché israélien (hébreu): " + he +
              "\nExtrais UNIQUEMENT ce qui est écrit, sans rien deviner. Réponds par un JSON seul: "
              '{"quantite": nombre ou null, "prix_total": nombre ou null, "pourcent": nombre ou null, '
              '"offerts": nombre ou null, "club": true/false, "limite": nombre ou null, "clair": true/false}. '
              '"clair" est false si le texte est ambigu ou ne contient pas d\'offre chiffrée.')
    body = json.dumps({"model": AI_MODEL, "max_tokens": 300, "messages": [{"role": "user", "content": prompt}]}).encode()
    req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=body, headers={
        "x-api-key": ANTHROPIC_KEY, "anthropic-version": "2023-06-01", "content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=90) as r:
        data = json.loads(r.read().decode("utf-8"))
    txt = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
    m = re.search(r"\{.*\}", txt, re.S)
    usage = data.get("usage", {})
    return (json.loads(m.group(0)) if m else None), usage


# ------------------------------------------------------------------ 7) tests principaux
def tier_name(t):
    return {"SUR": "sûr (champ = texte)", "PLAUSIBLE": "plausible (1 source + prix normal)",
            "NONVERIF": "non vérifiable (1 source, pas de prix normal)"}.get(t, t)


STOPW = {"מבצע", "במבצע", "קופון", "מועדון", "הנחה", "מתנה", "שח", "טרי", "קפוא", "ארוז", "גרם", "ליטר", "מוגבל",
         "יחידות", "קניה", "בקניה", "מעל", "סניפי", "עד", "כל", "גם", "אחד", "שני", "שלישיית", "מארז"}


def stems(txt):
    txt = re.sub(r"[^\u0590-\u05FF ]", " ", txt or "")
    out = set()
    for w in txt.split():
        if len(w) > 3 and w[0] in "הוכלמבש":
            w = w[1:]
        if len(w) >= 3 and w not in STOPW:
            out.add(w[:3])
    return out


def name_overlap(he, name_he):
    a, b = stems(he), stems(name_he)
    if not a or not b:
        return None
    return len(a & b) / len(a)


def ean_ok(c):
    c = c.strip()
    if not c.isdigit() or len(c) not in (8, 12, 13, 14):
        return False
    digs = [int(x) for x in c]
    body, chk = digs[:-1], digs[-1]
    tot = sum(x * (3 if j % 2 == 0 else 1) for j, x in enumerate(reversed(body)))
    return (10 - tot % 10) % 10 == chk


def suffix_parts(d, he):
    club, nonpub, _ = club_info(d, he)
    parts = []
    if club:
        parts.append("réservé aux membres du club")
    if any(is_true(x) for x in d.get("additionaliscoupon", [])):
        parts.append("coupon")
    mq = vals(d, "maxqty")
    if mq:
        parts.append(f"limité à {fmt(mq[0])}")
    mb = [m for m in vals(d, "minpurchaseamount", "minpurchaseamnt", "minamount") if m > 1]
    if mb:
        parts.append(f"dès {fmt(mb[0])} ₪ d'achat")
    ed = end_date(d)
    if ed:
        parts.append(f"jusqu'au {ed}")
    return parts


SZ_RE2 = re.compile(r"(\d+(?:[.,]\d+)?)(?:\s*-\s*(\d+(?:[.,]\d+)?))?\s*(גרם|גר'|גר|ג'|ג|ק\"ג|ק ג|קג|קילו|מ\"ל|מ'ל|מ ל|מל|ליטר|ל')(?![\u0590-\u05FF])")
MULT_RE = re.compile(r"(\d+)\s*[*xX×]\s*(\d+(?:[.,]\d+)?)\s*(גרם|גר'|גר|ג'|ג|ק\"ג|ק ג|קג|קילו|מ\"ל|מ'ל|מ ל|מל|ליטר|ל')(?![\u0590-\u05FF])")


def _unit(u):
    if u in ("ק\"ג", "ק ג", "קג", "קילו"):
        return "g", 1000.0
    if u in ("ליטר", "ל'"):
        return "ml", 1000.0
    if u in ("גרם", "גר'", "גר", "ג'", "ג"):
        return "g", 1.0
    return "ml", 1.0


def sizes_of(txt, product=False):
    """[(dim, lo, hi)] tailles lues dans un texte (g ou ml). Pour un nom produit on ajoute le total des multi-paquets."""
    out = []
    t = txt or ""
    for m in MULT_RE.finditer(t):
        dim, k = _unit(m.group(3))
        n, v = float(m.group(1)), float(m.group(2).replace(",", ".")) * k
        out.append((dim, v, v))
        if product:
            out.append((dim, n * v, n * v))
    t2 = MULT_RE.sub(" ", t)
    for m in SZ_RE2.finditer(t2):
        dim, k = _unit(m.group(3))
        lo = float(m.group(1).replace(",", ".")) * k
        hi = float(m.group(2).replace(",", ".")) * k if m.group(2) else lo
        out.append((dim, min(lo, hi), max(lo, hi)))
    return out


def size_conflict(he, name_he, n_codes):
    """True si la promo vise UN seul produit et que la taille écrite dans le texte n'existe pas dans le nom du produit."""
    if n_codes != 1:
        return False
    ts, ps = sizes_of(he), sizes_of(name_he, product=True)
    if not ts or not ps:
        return False
    for dim, lo, hi in ts:
        same = [(a, b) for (dm, a, b) in ps if dm == dim]
        if not same:
            continue
        ok = any(lo * 0.98 <= a <= hi * 1.02 for a, _ in same)
        if not ok:
            return True
    return False


def evaluate(p, prods, regs, slug):
    """Calcule, pour une promo, son sort a chaque etape de l'echelle (cumul)."""
    d, he, b = p["d"], p["he"], p["b"]
    linked = p["linked"]
    code0 = linked[0] if linked else None
    regt = (regs.get(slug) or {}).get(code0) if code0 else None
    reg, prod_weighed = (regt if regt else (None, False))
    st0 = p["st"]
    res = {"st0": st0, "reg": reg, "steps": {}}
    # E0: v2 tel quel
    shown0 = st0 in ("VERIFIE", "APPROX", "CHAMPS_SEULS")
    res["steps"][0] = ("SUR" if st0 in ("VERIFIE", "APPROX") else "NONVERIF") if shown0 else None
    res["fr"] = b["fr"] if shown0 else None
    # E1: garde-fou prix normal sur les offres venant d'une seule source
    pl_ = plaus(b.get("unit"), reg) if b["fr"] else "na"
    res["plaus"] = pl_
    cur = res["steps"][0]
    if cur == "NONVERIF":
        if pl_ == "ok":
            cur = "PLAUSIBLE"
        elif pl_ in ("sans_economie", "trop_bas"):
            cur = None
    elif cur == "SUR" and pl_ == "trop_bas":
        cur = None
    elif cur == "SUR" and pl_ == "sans_economie" and len(p["codes"]) == 1:
        # promo à UN seul produit dont le prix promo dépasse le prix normal du même magasin: on ne l'affiche pas
        cur = None
        res["plus_cher"] = True
    if cur and prod_weighed and not b.get("weighed_kg"):
        if b["kind"] == "prix_unique":
            res["fr"] = res["fr"].replace(" ₪", " ₪ le kg", 1)
        elif b["kind"] in ("N_pour_prix",):
            cur = None
            res["poids_ambigu"] = True
    # taux de remise du fichier coherent avec prix normal -> deuxieme source independante du texte
    if cur == "PLAUSIBLE" and pl_ == "ok" and reg and b.get("unit") and not prod_weighed:
        _rates = vals(d, "discountrate", hi=10000.0)
        if any(abs(reg * (1 - (r * 100 if r <= 1 else r) / 100.0) - b["unit"]) <= max(0.06, 0.006 * reg) for r in _rates):
            cur = "SUR"
            res["rate_ok"] = True
    res["steps"][1] = cur
    # E2: lecture independante du texte pour sauver les cas non geres
    tp = parse_text_offer(he)
    res["tp"] = tp
    cur2, fr2 = cur, (res["fr"] if cur else None)
    if cur is None and st0 == "NON_GERE" and tp and tp.get("kind") in ("N_pour_prix", "prix_unique", "remise_pct", "N_plus_M", "second_pct"):
        unit = tp["p"] / tp["q"] if tp.get("kind") == "N_pour_prix" else tp.get("p")
        pt = plaus(unit, reg)
        nonpub = b["why"] in ("reserve_employes_ou_pro", "gros_ou_pro", "trop_de_produits", "coupon_cadeau")
        if tp.get("weak") and pt != "ok":
            pt = "inconnu"
        if not nonpub and pt in ("ok", "na"):
            wz = b["why"] == "au_poids" or prod_weighed
            if wz and tp["kind"] == "prix_unique" and reg and tp["p"] / reg < 0.3:
                pt = "poids_ambigu"
                res["poids_ambigu"] = True
            if pt == "poids_ambigu":
                pass
            elif wz and tp["kind"] == "prix_unique":
                tp2 = dict(tp)
                fr2 = phrase_from(tp2).replace(" ₪", " ₪ le kg", 1)
            elif wz and tp["kind"] == "N_pour_prix":
                fr2 = phrase_from(tp).replace(f"{fmt(tp['q'])} pour", f"{fmt(tp['q'])} kg pour", 1)
            else:
                fr2 = phrase_from(tp)
            if pt != "poids_ambigu":
                cur2 = "PLAUSIBLE" if pt == "ok" else "NONVERIF"
                res["rescue"] = "texte"
    res["steps"][2] = cur2
    # E3: conflits champ/texte expliques (consigne, TVA) ou tranches avec le prix normal
    cur3, fr3 = cur2, fr2
    second_words = bool(re.search(r"השני|הזול|1/2|חצי", he))
    if cur2 is None and st0 == "CONFLIT" and b["fr"] and b.get("unit") and b["kind"] in ("N_pour_prix", "prix_unique") and not second_words:
        nums = text_nums(he)
        ptot = vals(d, "discountedprice")
        fT = ptot[0] if ptot else None
        done = False
        if fT and "פקדון" in he:
            for n in nums:
                diff = fT - n
                if 0 < diff <= 3.01 and abs(diff / 0.30 - round(diff / 0.30)) < 0.07:
                    cur3, fr3 = "SUR", b["fr"] + " – consigne incluse"
                    res["rescue"] = "consigne"
                    done = True
                    break
        if not done and fT:
            for n in nums:
                if n > 1 and any(abs(fT * v - n) <= 0.03 for v in (1.18, 1.17, 1.16, 1.15)):
                    cur3, fr3 = "SUR", b["fr"].replace(f"{fmt(fT)} ₪", f"{fmt(n)} ₪", 1)
                    res["rescue"] = "tva"
                    done = True
                    break
        if not done and tp and tp.get("kind") in ("N_pour_prix", "prix_unique") and reg:
            uf = b["unit"]
            ut = tp["p"] / tp["q"] if tp.get("kind") == "N_pour_prix" else tp["p"]
            pf, pt2 = plaus(uf, reg), plaus(ut, reg)
            rates = vals(d, "discountrate", hi=10000.0)
            coh = any(abs(reg * (1 - (r * 100 if r <= 1 else r) / 100.0) - uf) <= max(0.06, 0.005 * reg) for r in rates)
            res["field_rate_coherent"] = coh
            if pf == "ok" and coh and pt2 != "ok":
                cur3, fr3 = "PLAUSIBLE", b["fr"]
                res["rescue"] = "conflit_champ"
            elif pt2 == "ok" and pf != "ok":
                cur3, fr3 = "PLAUSIBLE", phrase_from(tp)
                res["rescue"] = "conflit_texte"
    res["steps"][3] = cur3
    # E4: prix propre a chaque produit
    cur4, fr4 = cur3, fr3
    if cur3 is None and st0 in ("NON_GERE", "CONFLIT") and code0 and code0 in p.get("pairs", {}) and not second_words:
        pr, qq, rt = p["pairs"][code0]
        if pr and pr < 2000 and not (qq and qq >= 100):
            q = qq if qq and qq >= 2 else None
            req = [q, pr] if q else [pr]
            unit = pr / q if q else pr
            pt = plaus(unit, reg)
            chk = check_against_text(he, req)
            if chk in ("VERIFIE", "APPROX") and pt in ("ok", "na", "inconnu") and b["why"] not in ("reserve_employes_ou_pro", "trop_de_produits", "gros_ou_pro", "coupon_cadeau"):
                cur4 = "SUR"
                fr4 = " – ".join([(f"{fmt(q)} pour {fmt(pr)} ₪" if q else f"{fmt(pr)} ₪")] + suffix_parts(d, he))
                res["rescue"] = "par_produit"
    # garde-fou produit au poids: un prix seul sur un produit vendu au poids doit dire "le kg"
    name_fr0 = prods[code0][1] if code0 and code0 in prods else ""
    name_he0 = prods[code0][0] if code0 and code0 in prods else ""
    is_w = bool(prod_weighed) or bool(re.search(r"au poids", name_fr0 or "")) or ("במשקל" in (name_he0 or ""))
    if cur4 and is_w and fr4 and "kg" not in fr4 and "₪" in fr4:
        m_ = re.match(r"^(\d+(?:,\d+)?) ₪", fr4)
        pr_ = tonum(m_.group(1)) if m_ else None
        own_w = any(is_true(x) for x in d.get("bisweighted", []) + d.get("isweightedpromo", []))
        if m_ and pr_ and ((reg and 0.3 <= pr_ / reg <= 1.02) or (not reg and own_w)):
            fr4 = fr4.replace(" ₪", " ₪ le kg", 1)
            res["kg_fix"] = True
        else:
            cur4 = None
            res["poids_ambigu"] = True
    # garde-fou taille: texte et produit lie ne parlent pas de la meme taille
    if cur4 and code0 and size_conflict(he, name_he0, len(p["codes"])):
        cur4 = None
        res["size_conflict"] = True
    res["steps"][4] = cur4
    res["fr_final"] = fr4
    return res


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    t0 = time.time()
    promos, all_codes = {}, set()
    for slug in CHAINS:
        print(f"[1/6] lecture promos {slug} ...", flush=True)
        rows = read_chain(slug)
        if not rows:
            continue
        lst = []
        for row in rows:
            d = flatten_row(row)
            he = (row.get("promotiondescription") or "").strip()
            codes = item_codes(d)
            all_codes.update(codes[:5])
            lst.append({"he": he, "d": d, "codes": codes, "row": row})
        promos[slug] = lst
    if not promos:
        sys.exit("Aucun fichier promo trouve dans " + BASE)
    print(f"[2/6] recherche de {len(all_codes)} produits dans Supabase (lecture seule) ...", flush=True)
    prods = fetch_products(all_codes) if all_codes else {}

    # codes non retrouves -> variantes
    unmatched = set()
    for lst in promos.values():
        for p in lst:
            for c in p["codes"][:5]:
                if c not in prods:
                    unmatched.add(c)
    print(f"[3/6] variantes de codes pour {len(unmatched)} codes non retrouves ...", flush=True)
    var_found = fetch_by_variants(list(unmatched)[:3000]) if unmatched else {}

    print("[4/6] lecture des prix normaux (fichiers de prix) ...", flush=True)
    regs = {}
    for slug, lst in promos.items():
        wanted = set()
        for p in lst:
            for c in p["codes"][:5]:
                if c in prods:
                    wanted.add(c)
        regs[slug] = load_regular_prices(slug, wanted)
        print(f"    {slug}: prix normal pour {len(regs[slug] or {})}/{len(wanted)} codes", flush=True)

    print("[5/6] analyse ...", flush=True)
    # statistiques generales
    S = collections.defaultdict(collections.Counter)      # par chaine
    G = collections.Counter()
    step_tier = collections.defaultdict(collections.Counter)  # etape -> tier -> n
    step_chain = collections.defaultdict(lambda: collections.defaultdict(int))
    rescues = collections.defaultdict(list)
    samples = collections.defaultdict(list)
    plaus_c = collections.defaultdict(collections.Counter)
    ratio_buckets = collections.Counter()
    coh = collections.Counter()
    tp_agree = collections.defaultdict(collections.Counter)
    unmatched_why = collections.defaultdict(collections.Counter)
    hebrew_leak = []
    expired = collections.Counter()
    bycode = collections.defaultdict(list)
    all_pert = []
    snapshot = (0, 0, 0)
    for lst in promos.values():
        for p in lst:
            for t in date_vals(p["d"], ["promotionstartdate", "promotionstartdatetime"]):
                snapshot = max(snapshot, t)

    for slug, lst in promos.items():
        for p in lst:
            d = p["d"]
            p["linked"] = [x for x in p["codes"][:5] if x in prods]
            p["b"] = build(d, len(p["codes"]), p["he"])
            internal = bool(INTERNAL.search(p["he"]))
            if internal:
                p["st"] = "INTERNE"
            elif p["b"]["fr"] is None:
                p["st"] = "NON_GERE"
            else:
                p["st"] = check_against_text(p["he"], p["b"]["req"])
            p["pairs"] = item_pairs(p["row"])
            G["total"] += 1
            if not p["linked"]:
                G["sans_produit"] += 1
                S[slug]["sans_produit"] += 1
                if p["codes"]:
                    c0 = p["codes"][0]
                    it = first(d, "itemtype")
                    if c0 in var_found:
                        unmatched_why[slug]["retrouve_avec_variante"] += 1
                    elif it == "0" or len(c0) < 7:
                        unmatched_why[slug]["code_interne_magasin"] += 1
                    else:
                        unmatched_why[slug]["code_barres_absent_de_ta_base"] += 1
                else:
                    unmatched_why[slug]["aucun_code"] += 1
                continue
            if internal:
                G["interne"] += 1
                continue
            G["pertinent"] += 1
            S[slug]["pertinent"] += 1
            ev = evaluate(p, prods, regs, slug)
            p["ev"] = ev
            c0 = p["linked"][0]
            p["link"] = {"code": c0, "ean": ean_ok(c0), "itype": sorted(set(d.get("itemtype", []))),
                         "ov": name_overlap(p["he"], prods[c0][0])}
            all_pert.append((slug, p))
            for k in range(5):
                t = ev["steps"][k]
                step_tier[k][t or "CACHE"] += 1
                if t:
                    step_chain[k][slug] += 1
            plaus_c[slug][ev["plaus"]] += 1
            if ev["reg"]:
                S[slug]["avec_prix_normal"] += 1
            if "field_rate_coherent" in ev:
                coh[ev["field_rate_coherent"]] += 1
            if p["b"].get("unit") and ev["reg"]:
                r = p["b"]["unit"] / ev["reg"]
                bk = "<0.15" if r < 0.15 else "0.15-0.5" if r < 0.5 else "0.5-0.8" if r < 0.8 else "0.8-1.0" if r <= 1.02 else ">1 (aucune économie)"
                ratio_buckets[bk] += 1
            tp = ev["tp"]
            b = p["b"]
            if b["fr"] and tp and tp.get("kind") in ("N_pour_prix", "prix_unique") and b.get("unit") is not None:
                ut = tp["p"] / tp["q"] if tp["kind"] == "N_pour_prix" else tp["p"]
                tp_agree[slug]["accord" if abs(ut - b["unit"]) < 0.025 else "desaccord"] += 1
            elif b["fr"] and not tp:
                tp_agree[slug]["texte_illisible"] += 1
            elif b["fr"] and tp:
                tp_agree[slug]["autre_type"] += 1
            if ev["fr_final"] and HEBREW.search(ev["fr_final"]):
                hebrew_leak.append((slug, ev["fr_final"]))
            nm = prods[p["linked"][0]][1]
            if nm and HEBREW.search(nm):
                hebrew_leak.append((slug, "NOM:" + nm))
            if ev.get("rescue"):
                rescues[ev["rescue"]].append((slug, p, ev))
            # dates
            ends = date_vals(d, ["promotionenddate", "promotionenddatetime"])
            if ends and snapshot > (0, 0, 0) and min(ends) < snapshot:
                expired["fin_avant_snapshot"] += 1
            # doublons par produit
            if ev["steps"][4]:
                bycode[(slug, p["linked"][0])].append(ev["fr_final"])
            for k in ("VERIFIE", "APPROX", "CHAMPS_SEULS", "CONFLIT", "NON_GERE"):
                if p["st"] == k:
                    samples[k].append((slug, p, ev))

    # ---- test de sensibilite du controleur (mutation)
    rng = random.Random(3)
    ver = [(s, p) for s, p in all_pert if p["st"] == "VERIFIE" and p["b"]["req"]]
    mut_fail = 0
    mut_n = 0
    for s, p in rng.sample(ver, min(2000, len(ver))):
        req = list(p["b"]["req"])
        i = rng.randrange(len(req))
        bad = req[:]
        bad[i] = bad[i] + rng.choice([1, 2, -1, 0.5, 10])
        if bad[i] <= 0:
            continue
        mut_n += 1
        if check_against_text(p["he"], bad) in ("VERIFIE", "APPROX"):
            mut_fail += 1

    # ---- IA (optionnelle): extraction de chiffres seulement
    ai_lines = []
    ai_cost = 0.0
    if ANTHROPIC_KEY:
        print("[5b] test IA (extraction de chiffres, quelques dizaines de promos) ...", flush=True)
        cand = [(s, p, e) for (s, p) in all_pert for e in [p["ev"]]
                if e["steps"][4] is None and HEBREW.search(p["he"]) and text_nums(p["he"])]
        rng.shuffle(cand)
        agree = dis = fail = unclear = 0
        for s, p, e in cand[:AI_MAX]:
            try:
                r, u = ai_extract(p["he"])
                ai_cost += (u.get("input_tokens", 0) * 2 + u.get("output_tokens", 0) * 10) / 1e6
            except Exception as ex:
                fail += 1
                continue
            if not r or not r.get("clair"):
                unclear += 1
                continue
            tp = e["tp"]
            if tp and tp.get("kind") == "N_pour_prix":
                same = r.get("prix_total") is not None and abs(float(r["prix_total"]) - tp["p"]) < 0.01
            elif tp and tp.get("kind") == "prix_unique":
                same = r.get("prix_total") is not None and abs(float(r["prix_total"]) - tp["p"]) < 0.01
            else:
                same = False
            agree += same
            dis += (not same)
            if len(ai_lines) < 25:
                ai_lines.append(f"  [{s}] {p['he']} | statut={p['st']} | IA={json.dumps(r, ensure_ascii=False)} | regex={e['tp']}")
        ai_lines.insert(0, f"IA testée sur {min(AI_MAX, len(cand))} promos encore cachées avec chiffres dans le texte: "
                           f"accord avec la lecture par motifs {agree}, désaccord {dis}, texte pas clair {unclear}, erreurs d'appel {fail}. Coût ≈ {ai_cost:.2f} $")

    # ================= RAPPORT =================
    P = max(1, G["pertinent"])
    L = []
    L.append("LABORATOIRE PROMOS - " + time.strftime("%Y-%m-%d %H:%M") + f"   (durée {int(time.time() - t0)} s, 0 € hors IA, rien modifié)")
    L.append(f"Promos lues: {G['total']} | avec produit dans ta base ('pertinentes'): {G['pertinent']} | sans produit: {G['sans_produit']} | internes: {G['interne']}")
    L.append("")
    L.append("=== 1. ÉCHELLE DES AMÉLIORATIONS (cumulatif) : % des promos pertinentes AFFICHABLES et leur niveau de preuve ===")
    names = {0: "E0 v2 actuel (champs + contrôle texte)",
             1: "E1 + garde-fou prix normal (cache les prix absurdes)",
             2: "E2 + lecture indépendante du texte (sauve les cas non gérés)",
             3: "E3 + conflits tranchés par le prix normal",
             4: "E4 + prix propre à chaque produit"}
    for k in range(5):
        t = step_tier[k]
        shown = t["SUR"] + t["PLAUSIBLE"] + t["NONVERIF"]
        L.append(f"{names[k]}: affichées {shown} = {100.0 * shown / P:.1f} %   [sûr {t['SUR']} ({100.0 * t['SUR'] / P:.1f} %) | plausible {t['PLAUSIBLE']} | non vérifiable {t['NONVERIF']}]   cachées {t['CACHE']}")
    L.append("")
    L.append("Par chaîne (E0 -> E4): affichées %  [dont sûr % à E4]")
    for slug in promos:
        n = max(1, S[slug]["pertinent"])
        sure = sum(1 for (s, p) in all_pert if s == slug and p["ev"]["steps"][4] == "SUR")
        L.append(f"  {slug:<26} n={S[slug]['pertinent']:>4}  {100.0 * step_chain[0][slug] / n:5.1f} -> {100.0 * step_chain[4][slug] / n:5.1f}   [sûr {100.0 * sure / n:4.0f}]  prix normal trouvé {100.0 * S[slug]['avec_prix_normal'] / n:3.0f} %")
    L.append("")
    L.append("=== 2. PRIX NORMAL: l'offre est-elle plausible ? (prix promo unitaire / prix normal) ===")
    L.append("répartition: " + " | ".join(f"{k}: {v}" for k, v in ratio_buckets.most_common()))
    L.append(f"champ cohérent avec taux et prix normal (conflits seulement): oui {coh[True]} / non {coh[False]}")
    L.append("plausibilité par chaîne: " + " ; ".join(f"{s}: " + "/".join(f"{k[:5]}{v}" for k, v in c.most_common(4)) for s, c in plaus_c.items()))
    L.append("")
    L.append("=== 3. DEUX SOURCES: la lecture du texte par motifs est-elle d'accord avec les champs ? ===")
    for slug, c in tp_agree.items():
        n = max(1, sum(c.values()))
        L.append(f"  {slug:<26} accord {100.0 * c['accord'] / n:3.0f} %  désaccord {100.0 * c['desaccord'] / n:3.0f} %  texte illisible {100.0 * c['texte_illisible'] / n:3.0f} %  autre {100.0 * c['autre_type'] / n:3.0f} %")
    L.append("")
    L.append("=== 4. PRODUITS: pourquoi des promos n'ont pas de produit dans ta base ===")
    for slug, c in unmatched_why.items():
        L.append(f"  {slug:<26} " + " | ".join(f"{k} {v}" for k, v in c.most_common()))
    L.append(f"  codes retrouvés grâce aux variantes (zéros, 12/13 chiffres, clé): {len(var_found)} sur {len(unmatched)} non retrouvés")
    L.append("")
    L.append("=== 5. CONTRÔLES DE SÉCURITÉ ===")
    L.append(f"  Test de sensibilité du contrôleur (on casse un chiffre exprès): {mut_fail} fausses acceptations sur {mut_n} = {100.0 * mut_fail / max(1, mut_n):.2f} %  (doit être proche de 0)")
    L.append(f"  Hébreu dans ce que l'utilisateur verrait: {len(hebrew_leak)} cas (doit être 0)" + ("".join("\n     " + str(x) for x in hebrew_leak[:10])))
    L.append(f"  Promos dont la date de fin est avant la date du fichier ({snapshot}): {expired['fin_avant_snapshot']}")
    dup = sum(1 for k, v in bycode.items() if len(v) > 1)
    L.append(f"  Produits/magasin avec plusieurs promos simultanées: {dup} sur {len(bycode)}")
    L.append("")
    if ai_lines:
        L.append("=== 6. IA (option) ===")
        L += ai_lines
        L.append("")
    # ---- 8. verification des liens promo -> produit
    L8 = ["=== 8. LIENS PROMO -> PRODUIT: la promo est-elle bien rattachée au bon produit ? (promos affichées à E4) ==="]
    shown = [(s_, p) for (s_, p) in all_pert if p["ev"]["steps"][4]]
    cnt = collections.Counter()
    for s_, p in shown:
        lk = p["link"]
        key = ("EAN valide" if lk["ean"] else "EAN invalide", "type0" if "0" in lk["itype"] else "type1/autre")
        cnt[key] += 1
        if lk["ov"] is not None:
            cnt[key + ("ov_defini",)] += 1
            if lk["ov"] == 0:
                cnt[key + ("ov_zero",)] += 1
    for key in sorted({k[:2] for k in cnt}):
        n = cnt[key]
        d_ = cnt[key + ("ov_defini",)]
        z_ = cnt[key + ("ov_zero",)]
        L8.append(f"  {key[0]:<13} {key[1]:<12} promos {n:>5} | nom comparable {d_:>5} | AUCUN mot en commun avec le produit: {z_:>4} ({100.0 * z_ / max(1, d_):.1f} %)")
    by_ch = collections.defaultdict(lambda: [0, 0, 0, 0])
    for s_, p in shown:
        lk = p["link"]
        r = by_ch[s_]
        r[0] += 1
        r[1] += (not lk["ean"])
        r[2] += (lk["ov"] is not None)
        r[3] += (lk["ov"] == 0)
    L8.append("  par chaîne: n | EAN invalide % | mots communs = 0 (sur comparables) %")
    for s_, r in by_ch.items():
        L8.append(f"    {s_:<26} {r[0]:>4} | {100.0 * r[1] / max(1, r[0]):4.0f} % | {100.0 * r[3] / max(1, r[2]):4.0f} %")
    guard = [(s_, p) for (s_, p) in shown if (not p["link"]["ean"]) and p["link"]["ov"] == 0]
    L8.append(f"  GARDE-FOU 'code invalide ET aucun mot commun': retire {len(guard)} promos affichées = {100.0 * len(guard) / max(1, len(all_pert)):.2f} % des pertinentes -> E5 affichées {len(shown) - len(guard)} = {100.0 * (len(shown) - len(guard)) / max(1, len(all_pert)):.1f} %")
    zero_all = [(s_, p) for (s_, p) in shown if p["link"]["ov"] == 0 and len(stems(p["he"])) >= 2]
    L8.append(f"  Promos (≥2 mots) sans AUCUN mot commun avec le produit lié: {len(zero_all)}")
    L8.append("  EXEMPLES (40): [chaîne] texte promo | nom hébreu du produit lié | produit FR | code (EAN valide?, type) -> offre affichée")
    for s_, p in random.Random(4).sample(zero_all, min(40, len(zero_all))):
        lk = p["link"]
        L8.append(f"    [{s_}] {p['he']} | {prods[lk['code']][0]} | {prods[lk['code']][1][:45]} | {lk['code']} ({lk['ean']}, {lk['itype']}) -> {p['ev']['fr_final']}")
    L8.append("")
    L += L8
    hid = collections.Counter()
    for slug, p in all_pert:
        if not p["ev"]["steps"][4]:
            hid[(p["st"], p["b"]["why"] or ("poids_ambigu" if p["ev"].get("poids_ambigu") else p["ev"]["plaus"]))] += 1
    L.append("=== 6b. POURQUOI LES PROMOS RESTENT CACHÉES À E4 (statut, raison) ===")
    for k, v in hid.most_common(18):
        L.append(f"  {k[0]:<13} {k[1]:<28} {v}")
    L.append("")
    L.append("=== 7. RÉSUMÉ DES SAUVETAGES (nombre de promos regagnées par piste) ===")
    for k, v in rescues.items():
        L.append(f"  {k}: {len(v)}")
    L.append("")

    rr = random.Random(9)

    def dump(title, arr, n, fn):
        L.append(title)
        for it in rr.sample(arr, min(n, len(arr))):
            L.append(fn(*it))
        L.append("")

    def show(slug, p, ev):
        nm = prods[p["linked"][0]][1][:50]
        return (f"  [{slug}] HE: {p['he']}\n      champ-> {p['b']['fr']}   | texte-> {phrase_from(ev['tp']) if ev['tp'] else None}"
                f"\n      final-> {nm} : {ev['fr_final']}   | prix normal={ev['reg']} plaus={ev['plaus']}")

    for kind, label in (("texte", "SAUVÉES par lecture du texte (30)"), ("conflit_champ", "CONFLITS tranchés en faveur du champ (30)"),
                        ("conflit_texte", "CONFLITS tranchés en faveur du texte (30)"),
                        ("tva", "CONFLITS expliqués par la TVA (champ x 1,18 = texte) (30)"),
                        ("consigne", "CONFLITS expliqués par la consigne bouteille (30)"), ("par_produit", "SAUVÉES par prix propre au produit (30)")):
        dump(f"=== EXEMPLES {label} ===", rescues.get(kind, []), 30, show)
    dump("=== EXEMPLES CACHÉS PAR LE GARDE-FOU PRIX NORMAL (30): prix absurde ou sans économie ===",
         [(s, p, e) for (s, p) in all_pert for e in [p["ev"]] if e["steps"][0] and not e["steps"][1]], 30, show)
    dump("=== EXEMPLES ENCORE CACHÉS À E4 (40) ===",
         [(s, p, e) for (s, p) in all_pert for e in [p["ev"]] if not e["steps"][4]], 40,
         lambda s, p, e: f"  [{s}] HE: {p['he']}  | statut={p['st']} raison={p['b']['why']} champs-> {p['b']['fr']} | texte-> {phrase_from(e['tp']) if e['tp'] else None} | prix normal={e['reg']}")
    dump("=== EXEMPLES 'NON VÉRIFIABLE' À E4 (25): une seule source, pas de prix normal ===",
         [(s, p, e) for (s, p) in all_pert for e in [p["ev"]] if e["steps"][4] == "NONVERIF"], 25, show)

    # simulation pages produit
    L.append("=== SIMULATION: ce que verrait l'utilisateur sur 20 pages produit (toutes chaînes de l'échantillon) ===")
    byprod = collections.defaultdict(list)
    for slug, p in all_pert:
        if p["ev"]["steps"][4]:
            byprod[p["linked"][0]].append((slug, p["ev"]["fr_final"], p["ev"]["steps"][4]))
    multi = [c for c, v in byprod.items() if len({x[0] for x in v}) >= 2]
    pool = multi if len(multi) >= 20 else list(byprod.keys())
    for c in rr.sample(pool, min(20, len(pool))):
        L.append(f"  {prods[c][1]}")
        for s, fr, t in byprod[c]:
            L.append(f"      {CHAIN_FR.get(s, s)}: {fr}   ({t.lower()})")
    text = "\n".join(L) + "\n"
    path = os.path.join(OUT_DIR, "promo_lab_report.txt")
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    print("\n".join(L[:14]))
    print("\nRapport complet:", path)


if __name__ == "__main__":
    main()
