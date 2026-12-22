#!/usr/bin/env python3
"""Dagligt snapshot af tilbud hos Supervin, Jysk Vin, Uhrskov, Laudrup, Theis Vin, Philipson Wine, Løgismose, Vinova og Bichel.

Indlæser de offentlige lister i en headless Chromium (som en almindelig browser),
gemmer produkternes tekst og priser som JSON i snapshots/<dato>/ og skriver en
meta.json med antal og eventuelle fejl. Adresser, som butikkens robots.txt spærrer,
hentes ikke. watch.py læser bagefter snapshottet og finder nye reelle kup.
Én kørsel = ca. 180 sidevisninger fordelt på ni butikker.
"""
import datetime
import json
import pathlib
import re
import sys
import traceback

from playwright.sync_api import sync_playwright

ROOT = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
TODAY = datetime.date.today().isoformat()
OUT = ROOT / "snapshots" / TODAY

SUPERVIN = (
    "https://www.supervin.dk/vin/frankrig/bourgogne?Products_dk%5Bconfigure%5D%5BhitsPerPage%5D=48"
    "&Products_dk%5Bconfigure%5D%5Bfilters%5D=&Products_dk%5Btoggle%5D%5Bon_discount%5D=true"
    "&Products_dk%5BrefinementList%5D%5Bcountry%5D%5B0%5D=Frankrig"
    "&Products_dk%5BrefinementList%5D%5Barea%5D%5B0%5D=Bourgogne"
    "&Products_dk%5BrefinementList%5D%5Bfield_grapes%5D%5B0%5D=Chardonnay"
    "&Products_dk%5BrefinementList%5D%5Bfield_grapes%5D%5B1%5D=Pinot%20Noir"
    "&Products_dk%5BrefinementList%5D%5Battribute_set%5D%5B0%5D=Vin"
)
JYSKVIN = (
    "https://www.jyskvin.dk/bourgogne-vine?products_per_page=90&sorts=p.price-ASC"
    "&filter_type%5B%5D=447&filter_type%5B%5D=551&filter_drue%5B%5D=35&filter_drue%5B%5D=34"
)
# Uhrskovs robots.txt spærrer ?product_list_* (sortering/antal pr. side), men ikke ?p=.
# Vi bruger derfor kun sidenummeret: standardsortering og standardantal pr. side.
UHRSKOV_LIST_QS = "?p={p}"
UHRSKOV = ("https://www.uhrskov-vine.dk/produkter/vin/roedvin/frankrig-roedvin/bourgogne-roedvin"
           + UHRSKOV_LIST_QS)
UHRSKOV_OUTLET = "https://www.uhrskov-vine.dk/outlet" + UHRSKOV_LIST_QS
UHRSKOV_WHITE_GUESSES = (
    "https://www.uhrskov-vine.dk/produkter/vin/hvidvin/frankrig-hvidvin/bourgogne-hvidvin",
    "https://www.uhrskov-vine.dk/produkter/vin/hvidvin/frankrig-hvidvin/bourgogne",
)
# ---------- tilbudsvagt (alle overvågede grupper) ----------
SUPERVIN_WATCH = "https://www.supervin.dk/vin?Products_dk%5Btoggle%5D%5Bon_discount%5D=true"
JYSK_VINTILBUD = "https://www.jyskvin.dk/vintilbud?products_per_page=90&sorts=p.price-ASC"
JYSK_GROUPS = {   # gruppe-hint -> Jysk Vins drue-id'er i filteret
    "jysk_bourgogne": [34, 35, 894],        # Pinot Noir, Chardonnay, Aligoté (kun Bourgogne beholdes)
    "jysk_riesling": [27],                  # Riesling (kun tysk beholdes)
    "nebbiolo": [90],
    "etna": [240, 678, 680],                # Nerello Mascalese/Cappuccio, Carricante
    "jura": [1091, 1092, 912],              # Poulsard, Trousseau, Bastardo
    "galicien_bierzo": [397, 696, 868, 1164],  # Mencía, Godello, Sousón, Caiño
}
UHRSKOV_NEBBIOLO = "https://www.uhrskov-vine.dk/produkter/vin/druetype/nebbiolo" + UHRSKOV_LIST_QS
UHRSKOV_TYSK_HVID = "https://www.uhrskov-vine.dk/produkter/vin/hvidvin/tyskland-hvidvin" + UHRSKOV_LIST_QS
# Laudrup: den filtrerede Bourgogne-adresse (filter.p.m.custom.omrade=...) er spærret i
# Laudrups robots.txt, så vi henter hele tilbudslisten (ca. 100 vine) og filtrerer selv.
LAUDRUP = "https://laudrup.dk/collections/tilbud?page={p}"
# ---------- flere butikker (dec. 2026) ----------
# Theis Vin (Shopify): hele kategorier, så vi kender normalprisen og kan se reelle fald,
# plus tilbudslisten. Shopifys robots.txt spærrer sortering og kombinerede filtre, ikke ?page=.
THEIS = "https://www.theis-vine.dk/collections/{c}?page={{p}}"
THEIS_COLLECTIONS = {                       # snapshot-navn -> kollektion
    "theis_tilbud": "vintilbud",
    "theis_bourgogne": "bourgogne-vin",
    "theis_piemonte": "rodvin-fra-piemonte",
    "theis_tysk_hvid": "tysk-hvidvin",
    "theis_spansk": "spansk-vin",
}
# Philipson Wine: robots.txt spærrer PageNum (sidenummer), så vi tager kun den første side,
# som siden selv viser, og ruller/klikker ikke videre.
PHILIPSON = {
    "philipson_tilbud": "https://philipsonwine.com/alle-tilbud",
    "philipson_bourgogne": "https://philipsonwine.com/vin/alle-vine/omraader/bourgogne",
    "philipson_piemonte": "https://philipsonwine.com/vin/roedvin/lande/italien/piemonte",
    "philipson_tyskland": "https://philipsonwine.com/vin/alle-vine/lande/tyskland",
    "philipson_jura": "https://philipsonwine.com/vin/hvidvin/omraader/jura",
}
# Løgismose: Bourgogne-kategorien (ca. 290 vine). Flere vine hentes med sidens egen "Vis flere"-knap.
LOEGISMOSE = {
    "loegismose_bourgogne": "https://loegismose.dk/vin/omraader/bourgogne",
}
# ---------- Loire, Beaujolais og Alsace (dec. 2026) ----------
# Jysk Vin har ingen Loire-side, så fransk hvid- og rødvin hentes hele, og watch.py beholder kun Loire.
JYSK_PAGES = {                              # snapshot-navn -> (side, gruppe-hint)
    "jyskvin_beaujolais": ("beaujolais", "beaujolais"),
    "jyskvin_alsace": ("alsace-vine", "alsace"),
    "jyskvin_fransk_hvid": ("fransk-hvidvin", "loire_ord"),
    "jyskvin_fransk_roed": ("fransk-roedvin", "loire_ord"),
    "jyskvin_tysk_roed": ("tysk-roedvin", "tysk_roed"),
}
UHRSKOV_ALSACE = ("https://www.uhrskov-vine.dk/produkter/vin/hvidvin/frankrig-hvidvin/alsace-hvidvin"
                  + UHRSKOV_LIST_QS)
# Tysk Spätburgunder: Theis har ingen tysk rødvinsside, så hele Tyskland hentes, og watch.py beholder de røde.
UHRSKOV_TYSK_ROED = "https://www.uhrskov-vine.dk/produkter/vin/roedvin/tyskland-roedvin" + UHRSKOV_LIST_QS
THEIS_COLLECTIONS.update({
    "theis_tyskland": "tyskland",
    "theis_beaujolais": "beaujolais",
    "theis_alsace": "alsace-vin",
    "theis_loire_hvid": "hvidvin-fra-loire",
})
PHILIPSON.update({                          # Philipsons Beaujolais-side viser ingen vine
    "philipson_loire_hvid": "https://philipsonwine.com/vin/hvidvin/omraader/loire",
    "philipson_tysk_roed": "https://philipsonwine.com/vin/roedvin/lande/tyskland",
    "philipson_alsace": "https://philipsonwine.com/vin/alle-vine/omraader/alsace",
})
LOEGISMOSE.update({
    "loegismose_beaujolais": "https://www.loegismose.dk/vin/omraader/beaujolais/",
    "loegismose_loire": "https://www.loegismose.dk/vin/omraader/loire/",
    "loegismose_tyskland": "https://www.loegismose.dk/vin/land/tyskland/",
})
# ---------- Vinova og Bichel (dec. 2026) ----------
# Vinova viser hele sortimentet (ca. 700 vine) på én side.
VINOVA = "https://vinova.dk/shop/"
# Bichel svarer med et bot-tjek på de bladrede kategorisider, så vi henter kun udvalgte
# producentsider (én visning hver). Producentside -> gruppe-hint til watch.py.
BICHEL_PRODUCERS = {
    "https://bichel.dk/producenten/yannick_amirault_bourgeuil": "loire",
    "https://bichel.dk/producenten/rossignol_trapet_bourgogne": "bourgogne",
    "https://bichel.dk/producenten/henri_prudhon_bourgogne": "bourgogne",
    "https://bichel.dk/producenten/machard_de_gramont_bourgogne": "bourgogne",
    "https://bichel.dk/producenten/martin_mullen_mosel": "tysk",
}
MORE_BUTTONS = ("Vis mere", "Vis flere", "Indlæs flere", "Se flere", "Hent flere")   # Løgismose: "Vis mere"

HOMEPAGES = {
    "supervin": "https://www.supervin.dk/",
    "jyskvin": "https://www.jyskvin.dk/",
    "uhrskov": "https://www.uhrskov-vine.dk/",
    "laudrup": "https://laudrup.dk/",
}

JS_SUPERVIN_CARDS = """() => [...document.querySelectorAll('article[app-product-widget]')].map(a => ({
  name: (a.querySelector('img[alt]') || {}).alt || '',
  href: (a.querySelector('a[href]') || {href: ''}).href,
  text: a.innerText
}))"""

# Hver side har sine produkter i sidens egen server-renderede data (ng-state),
# inkl. alle tre prisniveauer (1 fl., "normal" 6-pris, kampagnepris) og udløbsdato.
# Robust over for omdøbte nøgler: finder enhver ng-state-værdi, der indeholder en "hits"-liste.
JS_SUPERVIN_HITS = """() => {
  try {
    const st = JSON.parse(document.getElementById('ng-state').textContent);
    const parse = v => { try { return typeof v === 'string' ? JSON.parse(v) : v; } catch (e) { return null; } };
    let res = parse(st['searchPageResults.hits']), resKey = 'searchPageResults.hits';
    if (!res || !Array.isArray(res.hits)) {
      res = null;
      for (const k of Object.keys(st)) {
        const v = parse(st[k]);
        if (v && Array.isArray(v.hits) && v.hits.length && v.hits[0].price_table) { res = v; resKey = k; break; }
      }
    }
    if (!res) return null;
    let nb = res.nbHits ?? null;
    const stats = parse(st['searchStats.state']);
    if (stats && stats.nbHits != null) nb = stats.nbHits;
    const keep = ['title', 'field_product', 'field_producer', 'field_vintage', 'area', 'district', 'facet_types',
      'field_grapes', 'country', 'default_price', 'price_table', 'wine_ratings', 'ratings', 'organic', 'tags',
      'discount_expiration_date', 'commerce_stock_bool', 'is_leftover', 'content_label', 'node_path'];
    return {nbHits: nb, key: resKey, hits: res.hits.map(h => {
      const o = {}; keep.forEach(k => { if (k in h) o[k] = h[k]; }); return o; })};
  } catch (e) { return null; }
}"""

# Hvis intet virker: gem nok til, at fejlen kan diagnosticeres udefra.
JS_SUPERVIN_DIAG = """() => {
  const ng = document.getElementById('ng-state');
  let keys = null; const hitKeys = [];
  try {
    const st = JSON.parse(ng.textContent); keys = Object.keys(st);
    for (const k of keys) { const v = st[k]; if (typeof v === 'string' && v.includes('"hits"')) hitKeys.push(k); }
  } catch (e) {}
  return {url: location.href, title: document.title, has_ng_state: !!ng,
          ng_keys: keys ? keys.filter(k => !/^menu$|^query-/.test(k)).slice(0, 120) : null, hit_keys: hitKeys,
          cards: document.querySelectorAll('article[app-product-widget]').length,
          main: (document.querySelector('main') || document.body).innerText.slice(0, 3000)};
}"""

SUPERVIN_DISCOUNT_ONLY = ("https://www.supervin.dk/vin/frankrig/bourgogne"
                          "?Products_dk%5Btoggle%5D%5Bon_discount%5D=true")
SUPERVIN_PLAIN = "https://www.supervin.dk/vin/frankrig/bourgogne"
JS_MAIN_TEXT = "() => (document.querySelector('main') || document.body).innerText"

JS_UHRSKOV_ITEMS = """() => [...document.querySelectorAll('.product-item')].map(i => ({
  text: i.innerText,
  href: (i.querySelector('a[href]') || {href: ''}).href
}))"""

JS_COUNTDOWNS = "() => [...document.querySelectorAll('[data-countdown]')].map(c => c.dataset.countdown)"


def log(msg):
    print(f"{datetime.datetime.now().isoformat(timespec='seconds')} {msg}", flush=True)


def find_chromium():
    for p in ("/usr/bin/chromium", "/usr/bin/chromium-browser"):
        if pathlib.Path(p).exists():
            return p
    return None


def launch(pw):
    """Starter Chromium MED sandbox (Playwright slår den ellers fra som standard).
    Falder kun tilbage til uden sandbox, hvis det ikke kan lade sig gøre – og noterer det i meta.json."""
    exe = find_chromium()
    attempts = [(exe, True), (None, True), (exe, False), (None, False)] if exe \
        else [(None, True), (None, False)]
    last = None
    for path, sandbox in attempts:
        kwargs = {"headless": True, "chromium_sandbox": sandbox}
        if path:
            kwargs["executable_path"] = path
        try:
            browser = pw.chromium.launch(**kwargs)
            info = {"executable": path or "playwright-bundled", "sandbox": sandbox}
            if not sandbox:
                log("ADVARSEL: Chromium kører uden sandbox")
            return browser, info
        except Exception as e:
            last = e
            log(f"Start fejlede ({path or 'bundled'}, sandbox={sandbox}): {str(e).splitlines()[0][:200]}")
    raise last


class RobotsDisallowed(Exception):
    pass


def goto(page, url):
    # Alle sidevisninger går herigennem: adresser, som butikkens robots.txt spærrer, hentes ikke.
    if not robots_allowed(page, url):
        raise RobotsDisallowed(f"spærret i robots.txt: {url}")
    page.goto(url, wait_until="domcontentloaded", timeout=60_000)
    try:
        page.wait_for_load_state("networkidle", timeout=20_000)
    except Exception:
        pass  # nogle sider bliver aldrig helt "idle"; det er OK


def _supervin_paginate(page, url, max_pages):
    """Bladrer med sidens egen URL-parameter (Products_dk[page]=N, 48 pr. side).
    Hver side er server-renderet med produktdata (inkl. alle tre prisniveauer) i ng-state."""
    hits, cards, total, key, diag = [], [], None, None, None
    sep = "&" if "?" in url else "?"
    for p in range(1, max_pages + 1):
        goto(page, f"{url}{sep}Products_dk%5Bpage%5D={p}")
        page.wait_for_timeout(1500)
        data = page.evaluate(JS_SUPERVIN_HITS)
        if not data or not data["hits"]:
            if p == 1:
                diag = page.evaluate(JS_SUPERVIN_DIAG)
                diag["nbHits"] = data["nbHits"] if data else None
            break
        total = data["nbHits"] if total is None else total
        key = data["key"]
        for h in data["hits"]:
            h["page"] = p
        hits.extend(data["hits"])
        cards.extend(page.evaluate(JS_SUPERVIN_CARDS))
        if total is not None and len(hits) >= total:
            break
    return hits, cards, total, key, diag


def _decline_cookies(page):
    """Vælger det mest privatlivsvenlige cookie-valg (kun nødvendige), hvis banneret vises."""
    for sel in ("#CybotCookiebotDialogBodyButtonDecline",
                "button:has-text('Afvis')", "button:has-text('Kun nødvendige')"):
        try:
            if page.locator(sel).first.is_visible(timeout=1000):
                page.locator(sel).first.click()
                page.wait_for_timeout(800)
                return
        except Exception:
            pass


def _scroll_step(page):
    page.evaluate("""() => {
      const a = document.querySelectorAll('article[app-product-widget]');
      if (a.length) a[a.length - 1].scrollIntoView({block: 'center'});
    }""")
    page.wait_for_timeout(600)
    page.mouse.wheel(0, 3000)
    page.wait_for_timeout(1400)


# Siden 2/12 2026 henter Supervins side kun udvalgte felter: navnet ligger i "title", landet i "tags",
# og område/distrikt mangler. Begge sæt felter gemmes, så klassificeringen virker med begge udgaver.
SUPERVIN_KEEP = ("objectID", "title", "field_product", "field_producer", "field_vintage", "country", "area", "district",
                 "facet_types", "field_grapes", "default_price", "price_table", "wine_ratings", "ratings",
                 "organic", "tags", "discount_expiration_date", "commerce_stock_bool", "is_leftover",
                 "content_label", "node_path")


def _supervin_network(page, url, max_rounds=120):
    """Indlæser siden som en almindelig browser og læser de produktsvar, siden SELV henter
    (som at kigge i netværksfanen), mens vi ruller ned. Siden står selv for alle forespørgsler."""
    # Siden kan sende flere slags søgninger (fx først uden filtre, så med). Svarene grupperes
    # derfor efter filter, og til sidst vælges gruppen med tilbudsfilteret.
    pending, groups, info = [], {}, {"nbHits": None, "responses": 0, "params": None, "groups": []}
    from urllib.parse import parse_qsl

    def group_key(params):
        drop = {"page", "hitsPerPage", "clickAnalytics", "analytics", "userToken", "analyticsTags",
                "highlightPreTag", "highlightPostTag", "attributesToRetrieve", "facets", "maxValuesPerFacet"}
        return "&".join(f"{k}={v}" for k, v in sorted(parse_qsl(params or "")) if k not in drop)

    def best():
        if not groups:
            return None
        disc = [g for g in groups.values() if "on_discount" in g["key"]]
        return max(disc or groups.values(), key=lambda g: len(g["hits"]))

    def on_response(resp):
        if "algolia" in resp.url and "queries" in resp.url:
            pending.append(resp)

    def drain():
        while pending:
            resp = pending.pop(0)
            try:
                data = resp.json()
            except Exception:
                continue
            info["responses"] += 1
            for r in data.get("results", []):
                hits = r.get("hits") or []
                if r.get("hitsPerPage", 0) and hits and "price_table" in hits[0]:
                    k = group_key(r.get("params"))
                    g = groups.setdefault(k, {"key": k, "params": (r.get("params") or "")[:600], "hits": {}})
                    g["nbHits"] = r.get("nbHits")
                    for h in hits:
                        g["hits"][h.get("objectID") or h.get("node_path")] = {x: h[x] for x in SUPERVIN_KEEP if x in h}
            b = best()
            if b:
                info["nbHits"], info["params"] = b["nbHits"], b["params"]
                captured.clear()
                captured.update(b["hits"])

    captured = {}

    page.on("response", on_response)
    try:
        goto(page, url)
        page.wait_for_timeout(2500)
        _decline_cookies(page)
        prev, stable = -1, 0
        for _ in range(max_rounds):
            drain()
            n = len(captured)
            if info["nbHits"] is not None and n >= info["nbHits"]:
                break
            stable = stable + 1 if n == prev else 0
            if stable >= 10:
                break
            prev = n
            _scroll_step(page)
        drain()
        cards = page.evaluate(JS_SUPERVIN_CARDS)
    finally:
        page.remove_listener("response", on_response)
    info["groups"] = [{"params": g["params"][:300], "nbHits": g.get("nbHits"), "count": len(g["hits"])}
                      for g in groups.values()]
    return list(captured.values()), cards, info


def _supervin_dom_fallback(page, url, rounds=80):
    """Sidste udvej: indlæs siden, afvis cookies (kun nødvendige), og rul."""
    goto(page, url)
    page.wait_for_timeout(2000)
    _decline_cookies(page)
    prev, stable = -1, 0
    for _ in range(rounds):
        _scroll_step(page)
        n = page.locator("article[app-product-widget]").count()
        stable = stable + 1 if n == prev else 0
        if stable >= 8:
            break
        prev = n
    return page.evaluate(JS_SUPERVIN_CARDS)


def scrape_supervin(page, url=SUPERVIN, max_pages=25, max_rounds=120):
    """1) Læs sidens egne produktsvar, mens vi ruller (virker uanset server-rendering).
    2) Ellers: server-renderede sider via URL-parameter (fuldt filter, kun tilbud, alle).
    3) Ellers: kortenes tekst. Gemmer diagnose for hver variant, der ikke gav resultater."""
    attempts = []
    try:
        hits, cards, info = _supervin_network(page, url, max_rounds=max_rounds)
        attempts.append({"variant": "netvaerk", "url": url, "count": len(hits), "total": info["nbHits"],
                         "responses": info["responses"], "params": info["params"], "groups": info["groups"]})
        if hits:
            return {"url": url, "variant": "netvaerk", "total_reported": info["nbHits"], "count": len(hits),
                    "truncated": bool(info["nbHits"] and len(hits) < info["nbHits"]),
                    "hits": hits, "cards": cards, "attempts": attempts}
    except Exception as e:
        attempts.append({"variant": "netvaerk", "error": f"{type(e).__name__}: {str(e).splitlines()[0][:200]}"})
    for variant, u in (("filter", url), ("kun_tilbud", SUPERVIN_DISCOUNT_ONLY), ("alle", SUPERVIN_PLAIN)):
        hits, cards, total, key, diag = _supervin_paginate(page, u, max_pages)
        attempts.append({"variant": variant, "url": u, "count": len(hits), "total": total,
                         "key": key, "diag": diag})
        if hits:
            return {"url": u, "variant": variant, "total_reported": total, "count": len(hits),
                    "truncated": bool(total and len(hits) < total),
                    "hits": hits, "cards": cards, "attempts": attempts}
    cards = _supervin_dom_fallback(page, SUPERVIN_DISCOUNT_ONLY)
    return {"url": SUPERVIN_DISCOUNT_ONLY, "variant": "dom_fallback", "total_reported": None,
            "count": len(cards), "hits": [], "cards": cards, "attempts": attempts}


def scrape_supervin_watch(page):
    """Alle Supervins vine på tilbud (ca. 1.800), men gemmer kun dem i de overvågede grupper."""
    from watch import classify_supervin
    data = scrape_supervin(page, SUPERVIN_WATCH, max_rounds=250)
    kept = []
    for h in data.get("hits") or []:
        g = classify_supervin(h)
        if g:
            kept.append(dict(h, group=g))
    data["count_all"] = len(data.get("hits") or [])
    data["hits"], data["count"] = kept, len(kept)
    if kept:
        data["cards"] = []   # kortteksten bruges kun, hvis produktdata mangler
    return data


def scrape_jyskvin(page, url=JYSKVIN):
    goto(page, url)
    page.wait_for_timeout(1500)
    return {"url": url, "text": page.evaluate(JS_MAIN_TEXT),
            "countdowns": page.evaluate(JS_COUNTDOWNS)}


JS_JYSK_CARDS = """() => [...document.querySelectorAll('a.entity-teaser--product')].map(a => {
  const box = a.closest('div[class*="col-"]') || a;
  const cd = box.querySelector('[data-countdown]');
  return {href: a.href.split('?')[0], text: a.innerText, countdown: cd ? cd.getAttribute('data-countdown') : null};
})"""


def scrape_jysk_watch(page):
    """Jysk Vins tilbudsside (/vintilbud), én filtreret liste pr. gruppe (druefiltre), alle sider."""
    items, seen, per_group = [], set(), {}
    for hint, grapes in JYSK_GROUPS.items():
        url_tpl = JYSK_VINTILBUD + "".join(f"&filter_drue%5B%5D={g}" for g in grapes) + "&page={p}"
        n_group, pages = 0, None
        for p in range(0, 10):          # Jysk Vin tæller sider fra 0
            goto(page, url_tpl.format(p=p))
            page.wait_for_timeout(1200)
            if pages is None:
                m = re.search(r"Side \d+ af (\d+)", page.evaluate(JS_MAIN_TEXT))
                pages = int(m.group(1)) if m else 1
            new = [c for c in page.evaluate(JS_JYSK_CARDS) if c["href"] not in seen]
            for c in new:
                c["hint"] = hint
                seen.add(c["href"])
            items.extend(new)
            n_group += len(new)
            if not new or p + 1 >= pages:
                break
        per_group[hint] = n_group
    return {"url": JYSK_VINTILBUD, "count": len(items), "per_group": per_group, "items": items}


def scrape_jysk_page(page, path, hint):
    """En hel kategori hos Jysk Vin (ikke kun tilbud), alle sider."""
    items, seen, pages = [], set(), None
    url_tpl = f"https://www.jyskvin.dk/{path}?products_per_page=90&page={{p}}"
    for p in range(0, 10):          # Jysk Vin tæller sider fra 0
        goto(page, url_tpl.format(p=p))
        page.wait_for_timeout(1200)
        if pages is None:
            m = re.search(r"Side \d+ af (\d+)", page.evaluate(JS_MAIN_TEXT))
            pages = int(m.group(1)) if m else 1
        new = [c for c in page.evaluate(JS_JYSK_CARDS) if c["href"] not in seen]
        for c in new:
            c["hint"] = hint
            seen.add(c["href"])
        items.extend(new)
        if not new or p + 1 >= pages:
            break
    return {"url": url_tpl, "count": len(items), "items": items}


class BotCheck(Exception):
    pass


def goto_checked(page, url):
    """Som goto, men giver op, hvis butikken viser et bot-tjek, der ikke forsvinder af sig selv.
    Tjekket forsøges aldrig løst eller omgået; kilden springes bare over den dag."""
    goto(page, url)
    for _ in range(8):
        if not re.search(r"(just a|one) moment", page.title(), re.I):
            return
        page.wait_for_timeout(2000)
    raise BotCheck(f"butikken viser et bot-tjek: {url}")


JS_VINOVA_CARDS = """() => [...document.querySelectorAll('a[href*="/vin/"]')]
  .filter(a => a.querySelector('h2'))
  .map(a => ({href: a.href.split('?')[0], name: a.querySelector('h2').innerText, text: a.innerText}))"""


def scrape_vinova(page):
    goto_checked(page, VINOVA)
    page.wait_for_selector('a[href*="/vin/"] h2', timeout=20_000)
    page.wait_for_timeout(1500)
    m = re.search(r"Viser (?:alle )?(\d+) resultater", page.evaluate(JS_MAIN_TEXT))
    items = page.evaluate(JS_VINOVA_CARDS)
    return {"url": VINOVA, "total_reported": int(m.group(1)) if m else None, "count": len(items), "items": items}


# Kortet er den største boks, der kun rummer én "Stykpris ved ..."-tekst. Anmelderpoint kan stå som
# alt-tekst på billeder og tilføjes derfor efter teksten.
JS_BICHEL_CARDS = """() => {
  const re = /Stykpris ved/g, count = n => (n.textContent.match(re) || []).length;
  const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT), out = new Map();
  while (w.nextNode()) {
    const t = w.currentNode;
    if (!/Stykpris ved/.test(t.nodeValue) || /SCRIPT|STYLE/.test(t.parentElement.tagName)) continue;
    let el = t.parentElement;
    while (el.parentElement && el.parentElement !== document.body && count(el.parentElement) === 1) el = el.parentElement;
    const a = el.querySelector('a[href*=".html"]');
    if (!a) continue;
    const href = a.href.split('?')[0];
    const alts = [...el.querySelectorAll('img[alt]')].map(i => i.alt).join(' | ');
    if (!out.has(href)) out.set(href, {href, text: el.innerText, badges: alts});
  }
  return [...out.values()];
}"""


def scrape_bichel(page):
    items = []
    for url, hint in BICHEL_PRODUCERS.items():
        goto_checked(page, url)
        page.wait_for_timeout(1500)
        items.extend(dict(c, hint=hint) for c in page.evaluate(JS_BICHEL_CARDS))
        page.wait_for_timeout(2000)
    return {"url": list(BICHEL_PRODUCERS), "count": len(items), "items": items}


# ---------- robots.txt ----------
# Python's urllib.robotparser forstår ikke wildcards (*, $), som fx Shopify bruger,
# så reglerne matches her efter samme princip som Google: længste matchende regel vinder,
# og ved lige lange regler vinder Allow.
_ROBOTS = {}
ROBOTS_LOG = {}


def _robots_rules(txt):
    groups, agents, rules, in_rules = [], [], [], False
    for line in txt.splitlines():
        line = line.split("#", 1)[0].strip()
        if ":" not in line:
            continue
        key, val = (s.strip() for s in line.split(":", 1))
        key = key.lower()
        if key == "user-agent":
            if in_rules:
                groups.append((agents, rules))
                agents, rules, in_rules = [], [], False
            agents.append(val.lower())
        elif key in ("allow", "disallow"):
            in_rules = True
            rules.append((key == "allow", val))
    if agents:
        groups.append((agents, rules))
    return [r for a, rs in groups if "*" in a for r in rs]


def _robots_match(rules, path):
    best = None
    for allow, pat in rules:
        if not pat:
            continue
        rx = "^" + re.escape(pat).replace(r"\*", ".*")
        if rx.endswith(r"\$"):
            rx = rx[:-2] + "$"
        if re.match(rx, path):
            cand = (len(pat), allow)
            if best is None or cand[0] > best[0] or (cand[0] == best[0] and allow):
                best = cand
    return True if best is None else best[1]


def robots_allowed(page, url):
    from urllib.parse import urlsplit
    u = urlsplit(url)
    origin = f"{u.scheme}://{u.netloc}"
    if origin not in _ROBOTS:
        try:
            r = page.request.get(origin + "/robots.txt", timeout=20000)
            _ROBOTS[origin] = _robots_rules(r.text()) if r.ok else []
        except Exception:
            _ROBOTS[origin] = []
    path = (u.path or "/") + (("?" + u.query) if u.query else "")
    ok = _robots_match(_ROBOTS[origin], path)
    ROBOTS_LOG[url] = ok
    return ok


# ---------- Shopify (Laudrup) ----------
# Finder hvert produktkort som den største boks omkring et produktlink, der ikke også
# indeholder links til andre produkter. Uafhængigt af temaets klassenavne.
JS_PRODUCT_CARDS = """(pat) => {
  const key = h => h.split('?')[0].split('#')[0];
  const sel = 'a[href*="' + pat + '"]';
  const rawText = n => {   // tekstnoder med mellemrum imellem (textContent klistrer navn og pris sammen)
    const w = document.createTreeWalker(n, NodeFilter.SHOW_TEXT), parts = [];
    while (w.nextNode()) {
      const t = w.currentNode.parentElement && w.currentNode.parentElement.tagName;
      if (t !== 'SCRIPT' && t !== 'STYLE') parts.push(w.currentNode.nodeValue);
    }
    return parts.join(' ').replace(/\\s+/g, ' ').trim();
  };
  const out = new Map();
  for (const a of document.querySelectorAll(sel)) {
    const href = key(a.href);
    if (out.has(href)) continue;
    let el = a;
    while (el.parentElement && el.parentElement !== document.body) {
      const hrefs = new Set([...el.parentElement.querySelectorAll(sel)].map(x => key(x.href)));
      if (hrefs.size > 1) break;
      el = el.parentElement;
    }
    // innerText er tom for kort, der ikke er tegnet endnu (lazy rendering, fx Theis): læs så tekstnoderne direkte
    out.set(href, {href, text: (el.innerText || '').trim() || rawText(el)});
  }
  return [...out.values()];
}"""
JS_SHOPIFY_CARDS = "() => (" + JS_PRODUCT_CARDS + ")('/products/')"


def scrape_shopify_listing(page, url_tpl, max_pages=10):
    """Bladrer ?page=1,2,... til en side ikke giver nye produkter. Respekterer robots.txt."""
    items, seen, skipped = [], set(), []
    total = None
    for p in range(1, max_pages + 1):
        url = url_tpl.format(p=p)
        if not robots_allowed(page, url):
            skipped.append(url)
            break
        goto(page, url)
        page.wait_for_timeout(1500)
        # rul siden igennem, så lazy-renderede produktkort bliver tegnet
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        page.wait_for_timeout(1000)
        if total is None:
            m = re.search(r"(\d+)\s+produkter", page.evaluate(JS_MAIN_TEXT), re.I)
            total = int(m.group(1)) if m else None
        new = [c for c in page.evaluate(JS_SHOPIFY_CARDS) if c["href"] not in seen]
        if not new:
            break
        for c in new:
            c["page"] = p
            seen.add(c["href"])
        items.extend(new)
    return {"url": url_tpl, "total_reported": total, "count": len(items), "items": items,
            "robots_skipped": skipped}


def scrape_cards_page(page, url, link_pat, more_clicks=0):
    """Én listeside (ingen URL-parametre): læs produktkortene omkring links, der indeholder link_pat.
    more_clicks > 0: klik sidens egen "Vis flere"-knap op til så mange gange (kun hvor det er i orden)."""
    goto(page, url)
    page.wait_for_timeout(2500)
    _decline_cookies(page)
    clicks = 0
    for _ in range(more_clicks):
        before = len(page.evaluate(JS_PRODUCT_CARDS, link_pat))
        btn = None
        for label in MORE_BUTTONS:
            loc = page.locator(f"button:has-text('{label}'), a:has-text('{label}')").first
            try:
                if loc.is_visible(timeout=800):
                    btn = loc
                    break
            except Exception:
                pass
        if btn is None:
            break
        try:
            btn.scroll_into_view_if_needed(timeout=3000)
            btn.click(timeout=5000)
        except Exception:
            break
        page.wait_for_timeout(2500)
        clicks += 1
        if len(page.evaluate(JS_PRODUCT_CARDS, link_pat)) <= before:
            break
    m = re.search(r"(\d[\d.]*)\s+(?:resultater|produkter|vine)\b", page.evaluate(JS_MAIN_TEXT), re.I)
    items = page.evaluate(JS_PRODUCT_CARDS, link_pat)
    return {"url": url, "total_reported": int(m.group(1).replace(".", "")) if m else None,
            "count": len(items), "clicks": clicks, "items": items}


def scrape_magento_listing(page, url_tpl, max_pages=60):
    """Bladrer gennem en Magento-liste, til en side er tom eller gentager forrige side."""
    items, first_hrefs = [], set()
    total = None
    for p in range(1, max_pages + 1):
        goto(page, url_tpl.format(p=p))
        page.wait_for_timeout(1500)
        if total is None:
            m = re.search(r"(\d+)\s+produkter", page.evaluate(JS_MAIN_TEXT), re.I)
            total = int(m.group(1)) if m else None
        batch = page.evaluate(JS_UHRSKOV_ITEMS)
        if not batch or batch[0]["href"] in first_hrefs:
            break
        first_hrefs.add(batch[0]["href"])
        for it in batch:
            it["page"] = p
        items.extend(batch)
        if total and len(items) >= total:
            break
    return {"url": url_tpl, "total_reported": total, "count": len(items), "items": items}


def scrape_uhrskov_white(page):
    """Finder kategorien for hvid Bourgogne via sidens egne menulinks (fra den røde kategori),
    med et par gæt som reserve, og henter den som den røde liste."""
    goto(page, UHRSKOV.format(p=1))
    hrefs = page.evaluate("() => [...document.querySelectorAll('a[href]')].map(a => a.href)")
    found = []
    for h in hrefs:
        base = h.split("?")[0].split("#")[0].rstrip("/")
        low = base.lower()
        if "uhrskov-vine.dk/produkter/" in low and "hvid" in low and "bourgogne" in low and base not in found:
            found.append(base)
    tried = []
    for base in sorted(found, key=len) + [g for g in UHRSKOV_WHITE_GUESSES if g not in found]:
        goto(page, base + UHRSKOV_LIST_QS.format(p=1))
        page.wait_for_timeout(1500)
        n = len(page.evaluate(JS_UHRSKOV_ITEMS))
        tried.append({"url": base, "from_menu": base in found, "items_p1": n})
        if n:
            data = scrape_magento_listing(page, base + UHRSKOV_LIST_QS)
            data["discovery"] = tried
            return data
    return {"url": None, "total_reported": None, "count": 0, "items": [], "discovery": tried}


def scrape_homepage(page, url):
    goto(page, url)
    page.wait_for_timeout(1500)
    return {"url": url, "text": page.evaluate(JS_MAIN_TEXT)[:6000]}


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    meta = {"date": TODAY, "started": datetime.datetime.now().isoformat(timespec="seconds"),
            "results": {}, "errors": {}}
    jobs = {
        "supervin": lambda pg: scrape_supervin_watch(pg),
        "jyskvin": lambda pg: scrape_jyskvin(pg),   # Bourgogne-siden som tekst (bruges af Black Friday-tjekket)
        "jyskvin_tilbud": lambda pg: scrape_jysk_watch(pg),
        "uhrskov": lambda pg: scrape_magento_listing(pg, UHRSKOV),
        "uhrskov_hvid": lambda pg: scrape_uhrskov_white(pg),
        "uhrskov_outlet": lambda pg: scrape_magento_listing(pg, UHRSKOV_OUTLET, max_pages=5),
        "uhrskov_nebbiolo": lambda pg: scrape_magento_listing(pg, UHRSKOV_NEBBIOLO),
        "uhrskov_tysk_hvid": lambda pg: scrape_magento_listing(pg, UHRSKOV_TYSK_HVID),
        "laudrup": lambda pg: scrape_shopify_listing(pg, LAUDRUP),
        "vinova": lambda pg: scrape_vinova(pg),
        "bichel": lambda pg: scrape_bichel(pg),
        "uhrskov_tysk_roed": lambda pg: scrape_magento_listing(pg, UHRSKOV_TYSK_ROED),
        "uhrskov_alsace": lambda pg: scrape_magento_listing(pg, UHRSKOV_ALSACE),
    }
    for name, (path, hint) in JYSK_PAGES.items():
        jobs[name] = (lambda u, h: (lambda pg: scrape_jysk_page(pg, u, h)))(path, hint)
    for name, coll in THEIS_COLLECTIONS.items():
        jobs[name] = (lambda u: (lambda pg: scrape_shopify_listing(pg, u, max_pages=30)))(THEIS.format(c=coll))
    for name, url in PHILIPSON.items():
        jobs[name] = (lambda u: (lambda pg: scrape_cards_page(pg, u, "/produkter/")))(url)
    for name, url in LOEGISMOSE.items():
        jobs[name] = (lambda u: (lambda pg: scrape_cards_page(pg, u, "/produkter/", more_clicks=25)))(url)
    for name, url in HOMEPAGES.items():
        jobs[f"forside_{name}"] = (lambda u: (lambda pg: scrape_homepage(pg, u)))(url)

    with sync_playwright() as pw:
        browser, meta["browser"] = launch(pw)
        ctx = browser.new_context(locale="da-DK", viewport={"width": 1280, "height": 1600})
        for name, job in jobs.items():
            page = ctx.new_page()
            try:
                log(f"Henter {name} ...")
                data = job(page)
                (OUT / f"{name}.json").write_text(json.dumps(data, ensure_ascii=False, indent=1))
                meta["results"][name] = data.get("count", len(data.get("text", "")))
                # 0 produkter er næsten altid en fejl (siden nede, blokeret eller nyt layout), ikke en tom butik.
                # Supervin gemmer kun de overvågede grupper, så dér tæller det samlede antal (count_all).
                n_all = data.get("count_all", data.get("count"))
                if not name.startswith("forside_") and n_all == 0:
                    meta["errors"][name] = "TOM: 0 produkter fundet - siden er måske nede eller har ændret layout"
                    log(f"  FEJL i {name}: {meta['errors'][name]}")
                else:
                    log(f"  ok: {meta['results'][name]}")
            except Exception as e:
                meta["errors"][name] = f"{type(e).__name__}: {str(e).splitlines()[0][:300]}"
                log(f"  FEJL i {name}: {e}")
                traceback.print_exc()
            finally:
                page.close()
        # Kun registrering for de øvrige butikker (håndhæves for Laudrup): står deres
        # adresser åbne i robots.txt for almindelige robotter?
        page = ctx.new_page()
        for u in (SUPERVIN_WATCH, JYSK_VINTILBUD, UHRSKOV.format(p=1), UHRSKOV_OUTLET.format(p=1)):
            try:
                robots_allowed(page, u)
            except Exception:
                pass
        page.close()
        browser.close()

    meta["robots"] = ROBOTS_LOG
    meta["finished"] = datetime.datetime.now().isoformat(timespec="seconds")
    (OUT / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1))
    log(f"Færdig: {meta['results']} fejl: {list(meta['errors'])}")
    if meta["errors"]:
        log(f"ADVARSEL: {len(meta['errors'])} kilde(r) gav ingen brugbare data i dag:")
        for name, err in meta["errors"].items():
            log(f"  - {name}: {err}")
    return 0 if meta["results"] else 1


if __name__ == "__main__":
    sys.exit(main())
