import os, sys, time, threading, datetime
from concurrent.futures import ThreadPoolExecutor
import israeli_prices as ilp
from israeli_prices import FileType

CHAINS = {
 "shufersal":"shufersal","yaynotbitanandcarrefour":"carrefour","doralon":"dor-alon",
 "freshmarketandsuperdosh":"fresh-market","hazihinam":"hatzi-hinam","keshet":"keshet-teamim",
 "kingstore":"king-store","maayan2000":"maayan-2000","mahsaniashuknewsource":"mahsanei-hashuk",
 "netivhased":"nativ-hahesed","osherad":"osher-ad","polizer":"politzer","ramilevy":"rami-levy",
 "shefabarcartashem":"shefa-birkat-hashem","shukahir":"shuk-hayir","stopmarket":"stop-market",
 "tivtaam":"tiv-taam","victorynewsource":"victory","yohananof":"yochananof",
 "zolvebegadol":"zol-vebegadol","supersapir":"super-sapir","superyuda":"super-yuda"}

def run_timeout(fn, sec):
    box = {}
    def w():
        try: box["v"] = fn()
        except Exception as e: box["e"] = "%s: %s" % (type(e).__name__, str(e)[:150])
    t = threading.Thread(target=w, daemon=True); t.start(); t.join(sec)
    if t.is_alive(): return None, "TROP LONG (>%ds)" % sec
    return box.get("v"), box.get("e")

def test(item):
    mine, slug = item
    out = {"mine": mine, "slug": slug}
    files, err = run_timeout(lambda: ilp.list_files(slug), 120)
    if err or files is None:
        out["res"] = "ECHEC liste : %s" % err; return out
    full = {}
    for ft in (FileType.PRICE_FULL, FileType.PROMO_FULL):
        L = [f for f in files if f.file_type == ft and f.published_at]
        full[ft] = sorted(L, key=lambda f: f.published_at)
    parts = ["%d fichiers" % len(files)]
    for label, ft in (("prix", FileType.PRICE_FULL), ("promos", FileType.PROMO_FULL)):
        L = full[ft]
        if not L:
            parts.append("%s: aucun fichier" % label); continue
        last = L[-1]
        t0 = time.time()
        data, err = run_timeout(lambda: ilp.download(last), 240)
        if err or data is None:
            parts.append("%s: liste OK mais TELECHARGEMENT ECHEC (%s)" % (label, err))
        else:
            parts.append("%s: telechargement OK %.1f Mo en %.0f s, dernier fichier du %s" % (label, len(data)/1e6, time.time()-t0, last.published_at.strftime("%d/%m %H:%M")))
    out["res"] = " | ".join(parts)
    return out

print("Test du %s UTC" % datetime.datetime.utcnow().strftime("%Y-%m-%d %H:%M"))
try:
    import httpx
    print("Pays vu par internet :", httpx.get("https://ipinfo.io/country", timeout=10).text.strip(), "(IL = Israel)")
except Exception as e:
    print("Pays : inconnu", type(e).__name__)
sys.stdout.flush()
with ThreadPoolExecutor(4) as ex:
    results = list(ex.map(test, CHAINS.items()))
ok = 0
for r in results:
    good = "ECHEC" not in r["res"] and "aucun" not in r["res"]
    ok += good
    print("%s %-26s %s" % ("OK  " if good else "PROBLEME", r["mine"], r["res"]))
print("\nResume : %d sur %d supermarches OK depuis GitHub" % (ok, len(results)))
sys.stdout.flush()
os._exit(0)
