#!/usr/bin/env python3
"""Daglig tilbudsvagt: læser dagens snapshot, fører prishistorik og finder nye reelle kup.

Køres af run.sh efter scrape.py. Skriver:
  state/current.json   – nuværende pris pr. vin (ændres kun, når en pris ændres)
  state/events.jsonl   – log over nye vine, prisændringer og vine, der forsvinder
  state/shops.json     – hvornår hver butik første gang blev overvåget
  snapshots/<dato>/candidates.json – dagens kandidater (tom liste = ingen besked)

Reglerne er bevidst strenge ("kun klare kup"). Al tekst fra butikkerne er data.
"""
import datetime
import json
import pathlib
import re
import sys
import unicodedata

ROOT = pathlib.Path(__file__).resolve().parent
STATE = ROOT / "state"

# ---------- smag og prislofter ----------
GROUPS = {
    "bourgogne": {"navn": "Bourgogne", "loft": 350},
    "riesling_de": {"navn": "Tysk Riesling", "loft": 250},
    "spatburgunder_de": {"navn": "Tysk Spätburgunder", "loft": 250},
    "nebbiolo": {"navn": "Piemonte/Nebbiolo", "loft": 250},
    "etna": {"navn": "Etna", "loft": 250},
    "jura": {"navn": "Jura", "loft": 250},
    "galicien_bierzo": {"navn": "Bierzo/Galicien", "loft": 250},
    "loire": {"navn": "Loire", "loft": 250},
    "beaujolais": {"navn": "Beaujolais", "loft": 250},
    "alsace": {"navn": "Alsace", "loft": 250},
}
# Grupper, hvor en vin kun bliver kandidat, når René Langdahl har anbefalet vinen eller producenten.
# Prishistorikken føres for alle vine i grupperne.
KUN_ANBEFALEDE = {"loire", "beaujolais", "alsace"}
# Grupper, der er kommet til senere end deres kilder: tæller først som "nye" vine efter NEW_AFTER_DAYS dage.
SENERE_GRUPPER = KUN_ANBEFALEDE | {"spatburgunder_de"}
# Langdahls franske favoritliste (dec. 2026) for de overvågede grupper; regulære udtryk på norm()-tekst.
LANGDAHL = {
    "bourgogne": ["piuze", "jules billaud", "lavantureux", "arlaud", "rossignol.?trapet", "gerard mugneret",
                  "lorenzon", "dureuil.?janthial", "cellier aux moines", "guffens", "verget", "saumaize.?michelin",
                  "littaud", "domaine des croix", "jean.?marc vincent", "charles boigelot"],
    "jura": ["cellier (?:st|saint).{0,2}benoit", "benjamin benoit", "oxymore", "canons de jean"],
    "loire": ["luneau.?papin", "huchet", "pepiere", "plaisance", "roches neuves", "boudignon", "francois cotat",
              "agisson", "vacheron", "amirault", "clos naudin", "taille aux loups"],
    "beaujolais": ["bouland", "grand.?cour", "anne.?sophie dubois"],
    "alsace": ["barmes.?buecher", "kreydenweiss", "schoffit"],
}
HIST_MIN_DAYS = 14      # så mange dages egen historik før et prisfald tæller
NEW_AFTER_DAYS = 7      # nye vine tæller først, når butikken har været overvåget så længe
DROP_SMALL = 0.15       # fald i pris ved 1-3 fl. i forhold til butikkens egen 60-dages pris
DROP_SIX = 0.20         # fald i 6-flaskepris (kræver mere)
NEW_CLAIM_SMALL = 0.30  # ny vin: butikken skal selv angive mindst 30 % rabat (1-3 fl.)
NEW_CLAIM_SIX = 0.45    # ny vin kun med 6-pris: mindst 45 % i forhold til 1-flaskeprisen
REFLAG_STEP = 0.05      # samme vin meldes igen, hvis prisen falder yderligere 5 %
MARKET_GAP = 0.15       # billigst_dk: mindst 15 % under laveste pris for samme vin i en anden dansk butik
MAX_MARKET = 8          # højst så mange billigst_dk-kandidater pr. dag
MAX_CANDIDATES = 30


def txt(x):
    """Tekst ud af Supervins felter, der nu kan være lister af {"value": ...} i stedet for strenge."""
    if isinstance(x, (list, tuple)):
        return " ".join(t for t in (txt(i) for i in x) if t)
    if isinstance(x, dict):
        return str(x.get("value") or x.get("altText") or x.get("text") or "")
    return str(x or "")


def norm(s):
    s = unicodedata.normalize("NFKD", txt(s)).encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", s.lower())


BURG_WORDS = [
    "bourgogne", "burgund", "chablis", "macon", "pouilly-fuisse", "pouilly fuisse", "pouilly-vinzelles",
    "pouilly-loche", "saint-veran", "st-veran", "vire-clesse", "bouzeron", "rully", "mercurey", "givry",
    "montagny", "marsannay", "fixin", "gevrey", "morey", "chambolle", "vougeot", "vosne", "echezeaux",
    "nuits", "cote de nuits", "cote de beaune", "hautes-cotes", "hautes cotes", "ladoix", "aloxe",
    "corton", "pernand", "savigny", "chorey", "beaune", "pommard", "volnay", "monthelie", "auxey",
    "meursault", "puligny", "chassagne", "saint-aubin", "st-aubin", "saint-romain", "santenay",
    "maranges", "irancy", "saint-bris", "montrachet", "musigny", "chambertin", "bonnes-mares",
    "coteaux bourguignons",
]
# Matches som hele ord (se _word), så fx "gloire" ikke bliver til Loire.
LOIRE_WORDS = ["loire", "sancerre", "pouilly[- ]fume", "menetou[- ]salon", "reuilly", "vouvray", "montlouis",
               "chinon", "bourgueil", "saumur", "anjou", "savennieres", "muscadet", "touraine", "cheverny",
               "coteaux du layon"]
BEAUJ_WORDS = ["beaujolais", "morgon", "fleurie", "brouilly", "julienas", "chenas", "chiroubles", "regnie",
               "moulin[- ]a[- ]vent", "saint[- ]amour"]
ALSACE_WORDS = ["alsace"]
DE_REGIONS = ["mosel", "saar", "ruwer", "nahe", "rheingau", "rheinhessen", "pfalz", "franken", "baden",
              "wurttemberg", "ahr", "mittelrhein", "sachsen", "saale", "bergstrasse", "tyskland", "germany"]
DE_HINTS = ["weingut", "kabinett", "spatlese", "auslese", "trocken", "grosses gewachs", "erste lage",
            "grosse lage", "vdp", "feinherb"] + DE_REGIONS
NEBB_WORDS = ["nebbiolo", "barolo", "barbaresco", "roero", "gattinara", "ghemme", "boca", "lessona",
              "bramaterra", "carema", "valtellina", "sforzato", "sfursat", "chiavennasca", "spanna"]
ETNA_WORDS = ["etna", "nerello", "carricante"]
JURA_WORDS = ["jura", "arbois", "l'etoile", "chateau-chalon", "savagnin", "poulsard", "ploussard", "trousseau"]
GAL_WORDS = ["bierzo", "ribeira sacra", "valdeorras", "galicia", "galicien", "rias baixas", "monterrei",
             "ribeiro", "mencia", "godello", "souson", "caino", "merenzao", "brancellao"]
NOT_WINE = ["gavekort", "cremant", "gin ", "whisky", "rom ", "glas ", "kasse med", "smagekasse", "vinpakke",
            "-tema", "-kassen", "blandet kasse", "luksus-", "creme de", "likor", "marc de", "eau de vie"]
# Jysk Vins kort viser "PRODUCENT, LAND"; druefiltret alene giver også fx australsk Mencía
JYSK_COUNTRY = {"nebbiolo": "italien", "etna": "italien", "jura": "frankrig", "galicien_bierzo": "spanien",
                "beaujolais": "frankrig", "alsace": "frankrig", "loire_ord": "frankrig",
                "tysk_roed": "tyskland"}


def _has(t, words):
    return any(w in t for w in words)


def _word(t, words):
    return any(re.search(r"\b" + w + r"\b", t) for w in words)


def french_region(t):
    """Loire, Beaujolais eller Alsace ud fra appellationer i teksten (norm()-tekst)."""
    if _word(t, ALSACE_WORDS):
        return "alsace"
    if _word(t, BEAUJ_WORDS):
        return "beaujolais"
    if _word(t, LOIRE_WORDS):
        return "loire"
    return None


def is_spatburgunder(t):
    """Tysk Spätburgunder/Pinot Noir som rødvin (norm()-tekst); ikke rosé, sekt eller blanc de noir."""
    if _word(t, ["rose", "roseva?in", "sekt", "blanc de noirs?", "alkoholfri", "ostrig", "schweiz"]):
        return False
    return "spatburgunder" in t or ("pinot noir" in t and _word(t, ["weingut", "kaiserstuhl"] + DE_REGIONS))


def langdahl(group, text):
    """"vin", hvis butikken angiver Langdahl ved netop denne vin; "producent", hvis producenten er på listen."""
    t = norm(text)
    if "langdahl" in t:
        return "vin"
    return "producent" if _word(t, LANGDAHL.get(group, [])) else None


def classify_text(text, hint=None):
    """Gruppe ud fra fri tekst (navn, producent, land, område, drue). hint = gruppe fra kategorien."""
    t = norm(text)
    if _has(t, NOT_WINE):
        return None
    if hint == "tysk_roed":        # kategori med tysk rødvin: kun Spätburgunder beholdes
        return "spatburgunder_de" if is_spatburgunder(t + " tyskland") else None
    if hint == "loire_ord":        # hele fransk hvid-/rødvin hos Jysk Vin: kun Loire beholdes
        return "loire" if french_region(t) == "loire" else None
    if hint == "bourgogne":
        region = french_region(t)  # Uhrskovs Bourgogne-kategorier rummer også Beaujolais og lidt Loire
        if region:
            return region
        return "bourgogne" if "gamay" not in t else None
    if hint == "nebbiolo":
        return "nebbiolo"
    if hint == "riesling_de":
        return "riesling_de" if "riesling" in t and _has(t, DE_HINTS) else None
    if hint == "jysk_bourgogne":   # Jysk: Pinot/Chardonnay/Aligoté – kun fra Bourgogne
        return "bourgogne" if "frankrig" in t and _has(t, BURG_WORDS) else None
    if hint == "jysk_riesling":
        return "riesling_de" if "tyskland" in t else None
    if hint == "tysk":             # kategori med kun tyske vine: Riesling er nok
        if _word(t, ALSACE_WORDS):
            return "alsace"        # Theis har enkelte Alsace-vine i den tyske kategori
        if is_spatburgunder(t + " tyskland"):
            return "spatburgunder_de"
        return "riesling_de" if "riesling" in t else None
    if hint in GROUPS:
        return hint
    # uden hint (fx Laudrups samlede tilbudsliste)
    region = french_region(t)
    if region:
        return region
    if is_spatburgunder(t):
        return "spatburgunder_de"
    t = re.sub(r"\w*burgunder", " ", t)   # Weissburgunder, Grauburgunder m.fl. er ikke Bourgogne
    if _has(t, ETNA_WORDS):
        return "etna"
    if _has(t, GAL_WORDS):
        return "galicien_bierzo"
    if "riesling" in t and _has(t, DE_HINTS):
        return "riesling_de"
    if _has(t, NEBB_WORDS):
        return "nebbiolo"
    if "frankrig" in t and _has(t, JURA_WORDS):
        return "jura"
    if ("bourgogne" in t or "burgund" in t) and _has(t, ["pinot noir", "chardonnay", "aligote"]):
        return "bourgogne"
    # fx Uhrskovs outlet, hvor teksten kun har producent og appellation (Meursault, Volnay ...)
    if _has(t, BURG_WORDS) and not _has(t, ["gamay", "beaujolais", "passetoutgrain"]):
        return "bourgogne"
    return None


def supervin_name(h):
    """Siden 2/12 2026 hedder feltet "title"; tidligere "field_product"."""
    return txt(h.get("field_product")) or txt(h.get("title")) or (h.get("node_path") or "").replace("-", " ") or None


def supervin_country(h):
    c = h.get("country")
    if c:
        return txt(c)
    return " ".join(t.get("altText") or "" for t in (h.get("tags") or [])
                    if isinstance(t, dict) and t.get("type") == "country")


def classify_supervin(h):
    grapes = [norm(g) for g in (h.get("field_grapes") or [])]
    area, district = norm(h.get("area")), norm(h.get("district"))
    country = norm(supervin_country(h))
    name = norm(supervin_name(h))
    where = " ".join([area, district, country, name])
    if "cremant" in name:
        return None
    if "frankrig" in country:
        region = french_region(where)
        if region:
            return region
        if _word(name, ["barmes.?buecher", "kreydenweiss", "schoffit"]):
            return "alsace"
        if not _has(name, BURG_WORDS):       # navnet nævner ikke altid området (fx "Rosenberg Riesling")
            if set(grapes) & {"riesling", "gewurztraminer", "sylvaner"}:
                return "alsace"
            if set(grapes) == {"chenin blanc"} or "melon de bourgogne" in grapes:
                return "loire"
    # Område mangler i de nye data: Bourgogne genkendes så på land + appellation i navnet.
    if area == "bourgogne" or (not area and "frankrig" in country and _has(name, BURG_WORDS)):
        return "bourgogne" if set(grapes) & {"pinot noir", "chardonnay", "aligote"} else None
    if ("tyskland" in country or not country) and is_spatburgunder(
            " ".join([where, "tyskland" if country else ""] + grapes)) \
            and set(grapes) <= {"pinot noir", "spatburgunder"}:
        return "spatburgunder_de"
    if "riesling" in grapes and (_has(where, DE_REGIONS)):
        return "riesling_de"
    if "nebbiolo" in grapes or _has(where, NEBB_WORDS[1:]):
        return "nebbiolo"
    if _has(where, ["etna"]) or set(grapes) & {"nerello mascalese", "nerello cappuccio", "carricante"}:
        return "etna"
    if _has(" ".join([area, district]), ["jura"]) or set(grapes) & {"savagnin", "poulsard", "ploussard", "trousseau"} \
            or (not area and "frankrig" in country and _has(name, JURA_WORDS)):
        return "jura"
    if _has(where, GAL_WORDS) or set(grapes) & {"mencia", "godello", "souson", "caino", "merenzao", "brancellao"}:
        return "galicien_bierzo"
    return None


# ---------- prisudtræk ----------
def P(s):
    return float(s.replace(".", "").replace(",", "."))


NUM = r"(\d{1,3}(?:\.\d{3})*,\d{2})"


def items_supervin(d):
    out = []
    for h in d.get("hits") or []:
        g = h.get("group") or classify_supervin(h)
        if not g:
            continue
        prices, before, exp = {}, None, None
        for x in (h.get("price_table") or {}).get("pricings") or []:
            disc = x.get("discount") or {}
            q = int(x.get("min") or 1)
            prices[q] = disc.get("price") or x.get("inc")
            if q == 1:
                before = x.get("inc")
            if disc.get("to"):
                exp = str(disc["to"])[:10]
        key = h.get("node_path") or h.get("objectID")
        reviewers = " ".join(txt(r.get("reviewer")) for r in (h.get("wine_ratings") or []) if isinstance(r, dict))
        out.append({"id": key, "name": supervin_name(h), "group": g,
                    "rec": langdahl(g, f"{supervin_name(h)} {txt(h.get('field_producer'))} {reviewers}"), "prices": prices,
                    "before": before, "exp": exp if exp and not exp.startswith("2080") else None,
                    "url": f"https://www.supervin.dk/{h.get('node_path')}" if h.get("node_path") else None,
                    "sold_out": h.get("commerce_stock_bool") in (0, False)})
    return out


JYSK_LANDE = ["FRANKRIG", "ITALIEN", "TYSKLAND", "SPANIEN", "PORTUGAL", "ØSTRIG", "UNGARN",
              "GRÆKENLAND", "SCHWEIZ", "SLOVENIEN", "USA", "AUSTRALIEN", "NEW ZEALAND",
              "SYDAFRIKA", "CHILE", "ARGENTINA"]


def _jysk_land(m):
    # Lange producentnavne afkortes på kortet ("…, FRA…"); udfyld landet, hvis forkortelsen er entydig
    hits = [x for x in JYSK_LANDE if x.startswith(m.group(1))]
    return ", " + hits[0] if len(hits) == 1 else m.group(0)


def items_jysk(d):
    out = []
    for c in d.get("items") or []:
        t = re.sub(r"\s+", " ", c.get("text") or "")
        t = re.sub(r", ([A-ZÆØÅ ]{1,20})…", _jysk_land, t)
        g = classify_text(t, c.get("hint"))
        if not g or (c.get("hint") in JYSK_COUNTRY and JYSK_COUNTRY[c["hint"]] not in norm(t)):
            continue
        prices = {int(q): P(p) for p, q in re.findall(NUM + r" DKK v/(\d+) stk", t)}
        m = re.search(NUM + r" DKK v/1 stk\. " + NUM + r" DKK (?!v/)", t)
        before = P(m.group(2)) if m else None
        out.append({"id": c["href"], "name": t[:140], "group": g, "rec": langdahl(g, t),
                    "prices": prices, "before": before,
                    "exp": (c.get("countdown") or "")[:10] or None, "url": c["href"],
                    "sold_out": "udsolgt" in t.lower()})
    return out


def items_uhrskov(d, hint):
    out = []
    for c in d.get("items") or []:
        t = re.sub(r"\s+", " ", c.get("text") or "")
        g = classify_text(t, hint)
        if not g:
            continue
        prices = {int(q): P(p) for p, q in re.findall(NUM + r"\s*DKK\s*ved (\d+) stk", t)}
        m = re.search(r"Før:\s*" + NUM, t)
        out.append({"id": c["href"], "name": re.split(NUM, t)[0][:140], "group": g, "rec": langdahl(g, t),
                    "prices": prices,
                    "before": P(m.group(1)) if m else None, "exp": None, "url": c["href"],
                    "sold_out": "udsolgt" in t.lower() or "Læg i kurv" not in t})
    return out


def items_laudrup(d):
    out = []
    for c in d.get("items") or []:
        t = re.sub(r"\s+", " ", c.get("text") or "")
        g = classify_text(t)
        if not g:
            continue
        prices, before = {}, None
        m = re.search(r"Fra " + NUM + r" kr\.?.*?Spar (\d+)% ved køb af (\d+) stk", t)
        if m:
            p, pct, q = P(m.group(1)), int(m.group(2)), int(m.group(3))
            prices[q] = p
            before = round(p / (1 - pct / 100), 2) if pct < 100 else None
        else:
            nums = [P(x) for x in re.findall(NUM + r" kr", t)]
            if nums:
                prices[1] = nums[0]
                before = nums[1] if len(nums) > 1 and nums[1] > nums[0] else None
        if not prices:
            continue
        out.append({"id": c["href"], "name": t[:140], "group": g, "rec": langdahl(g, t),
                    "prices": prices, "before": before,
                    "exp": None, "url": c["href"], "sold_out": "udsolgt" in t.lower()})
    return out


# Generisk prisudtræk fra kortets tekst (Theis, Philipson, Løgismose). Kendte mønstre:
#   Theis:     "1 stk. 249,95 kr169,95 kr" (før, nu)  ·  "6 stk. 429,95 kr"
#   Philipson: "KUN 379,95 DKK Pr. fl. v/6 stk."  ·  "FRA 172,00 DKK PR. FL. V/12"
#   Løgismose: "111,60 pr. stk. v/6 Normalpris 279,-"  ·  "1.899,- pr. stk. v/1"
NUMX = r"(\d{1,3}(?:\.\d{3})+(?:,\d{2}|,-)?|\d+(?:,\d{2}|,-))"


def PX(s):
    return P(s.replace(",-", ",00")) if "," in s else float(s.replace(".", ""))


def parse_generic_prices(t):
    prices, before = {}, None
    # Løgismose: "Medlemspris 169,15 pr. stk. v/6" tæller som rigtig pris (medlemsklubben er gratis).
    for q, a, b in re.findall(r"(\d+)\s*stk\.?\s*" + NUMX + r"\s*kr\.?\s*(?:" + NUMX + r"\s*kr)?", t, re.I):
        q = int(q)
        if b:
            prices[q] = PX(b)
            if q == 1 and PX(a) > PX(b):
                before = PX(a)
        else:
            prices[q] = PX(a)
    for p, q in re.findall(NUMX + r"\s*(?:kr\.?|DKK)?\s*(?:pr\.?\s*(?:stk|fl)\.?\s*)?v/\s*(\d+)", t, re.I):
        prices.setdefault(int(q), PX(p))
    m = re.search(r"(?:Normalpris|Før|Vejl\.?\s*pris|Vejledende pris)[:\s]*" + NUMX, t, re.I)
    if m and not before:
        before = PX(m.group(1))
    # Løgismose: enkeltflaskeprisen står uden etiket lige før literprisen ("199,- 265,33 pr. l."),
    # eller som "Normalpris 129,-" ved siden af 6-prisen. Begge er butikkens almindelige pris pr. flaske.
    if 1 not in prices:
        m1 = re.search(NUMX + r"\s+" + NUMX + r"\s*pr\.?\s*l\.", t, re.I)
        if m1:
            prices[1] = PX(m1.group(1))
        elif m and re.match(r"Normalpris", m.group(0), re.I):
            prices[1] = PX(m.group(1))
    if not prices:
        nums = [PX(x) for x in re.findall(NUMX + r"\s*(?:kr|DKK)", t, re.I)]
        if nums:
            prices[1] = nums[-1] if len(nums) == 2 and nums[1] < nums[0] else nums[0]
            if len(nums) == 2 and nums[1] < nums[0]:
                before = before or nums[0]
    prices = {q: p for q, p in prices.items() if p and 20 <= p <= 20000 and 1 <= q <= 24}
    return prices, before


def items_generic(d, hint=None):
    out = []
    for c in d.get("items") or []:
        t = re.sub(r"\s+", " ", c.get("text") or "")
        g = classify_text(t, hint)
        if not g:
            continue
        prices, before = parse_generic_prices(t)
        if not prices:
            continue
        low = t.lower()
        out.append({"id": c["href"], "name": t[:140], "group": g, "rec": langdahl(g, t),
                    "prices": prices, "before": before,
                    "exp": None, "url": c["href"],
                    "sold_out": "udsolgt" in low or "ikke på lager" in low or "ikke paa lager" in low})
    return out


# Vinova: "210,00 kr. TILBUD 190 DKK v. 3 fl."  ·  "Den oprindelige pris var: 330,00 kr. ... 230,00 kr."
# Bichel: "Stykpris ved 6 stk. 180 kr 235" (kampagnepris, enkeltpris)  ·  "Stykpris ved 1 stk. Fra 1,204 kr"
def _with_year(href, name):
    """Begge butikker genbruger samme adresse til nye årgange; årgangen gør nøgle og link entydige."""
    y = re.findall(r"\b(?:19[5-9]\d|20[0-4]\d)\b", name)
    return f"{href}#{y[-1]}" if y else href


def items_vinova(d):
    out = []
    for c in d.get("items") or []:
        t = re.sub(r"\s+", " ", c.get("text") or "")
        name = re.sub(r"\s+", " ", c.get("name") or "").strip()
        g, n = classify_text(name), norm(name)
        # Vinova skriver sjældent "Riesling" ved prädikatsvinene
        if not g and "weingut" in n and _has(n, ["vollenweider", "kabinett", "spatlese", "auslese"]) \
                and not _has(n, ["muskateller", "rieslaner", "scheurebe", "gewurz", "burgunder", "silvaner"]):
            g = "riesling_de"
        kr = sorted({PX(x) for x in re.findall(NUMX + r"\s*kr", t)})
        if not g or not kr:
            continue
        prices, before = {1: kr[0]}, kr[-1] if len(kr) > 1 else None
        for p, q in re.findall(r"(\d[\d.]*(?:,\d{2})?)\s*DKK\s*v\.?\s*(\d+)\s*fl", t):
            prices[int(q)] = P(p)
            if int(q) <= 3:
                before = before or prices[1]
        url = _with_year(c["href"], name)
        out.append({"id": url, "name": name[:140], "group": g, "rec": langdahl(g, t + " " + name),
                    "prices": prices, "before": before, "exp": None, "url": url,
                    "sold_out": "ikke på lager" in t.lower() or "udsolgt" in t.lower()})
    return out


def items_bichel(d):
    num = r"(\d{1,3}(?:[.,]\d{3})+|\d+)"
    out = []
    for c in d.get("items") or []:
        lines = [x.strip() for x in (c.get("text") or "").splitlines() if x.strip()]
        t = " ".join(lines)
        i = next((i for i, x in enumerate(lines) if re.search(r"\| .*\d|^Stykpris ved", x)), None)
        if not i:
            continue
        year = re.match(r"(\d{4}) \|", lines[i])
        name = lines[i - 1] + (f" {year.group(1)}" if year and year.group(1) not in lines[i - 1] else "")
        g = classify_text(name, c.get("hint"))
        m = re.search(r"Stykpris ved (\d+) stk\.?\s*(?:Fra\s*)?" + num + r"\s*(?:kr|DKK)\.?(?:\s*" + num + r"(?![.,]?\d))?", t)
        if not g or not m:
            continue
        q, p = int(m.group(1)), float(re.sub(r"[.,]", "", m.group(2)))
        one = float(re.sub(r"[.,]", "", m.group(3))) if m.group(3) else None
        if p < 20:
            continue
        prices = {q: p}
        if one and q > 1:
            prices[1] = one
        url = _with_year(c["href"], name)
        magnum = " Magnum" if "magnum" in lines[i].lower() else ""
        out.append({"id": url, "name": (name + magnum)[:140], "group": g,
                    "rec": langdahl(g, f"{t} {c.get('badges') or ''}"),
                    "prices": prices, "before": one, "exp": None, "url": url, "sold_out": "udsolgt" in t.lower()})
    return out


SOURCES = {  # snapshot-fil -> (butik, parser)
    "supervin.json": ("supervin", items_supervin),
    "jyskvin_tilbud.json": ("jyskvin", items_jysk),
    "uhrskov.json": ("uhrskov", lambda d: items_uhrskov(d, "bourgogne")),
    "uhrskov_hvid.json": ("uhrskov", lambda d: items_uhrskov(d, "bourgogne")),
    "uhrskov_outlet.json": ("uhrskov", lambda d: items_uhrskov(d, None)),
    "uhrskov_nebbiolo.json": ("uhrskov", lambda d: items_uhrskov(d, "nebbiolo")),
    "uhrskov_tysk_hvid.json": ("uhrskov", lambda d: items_uhrskov(d, "riesling_de")),
    "laudrup.json": ("laudrup", items_laudrup),
    "theis_tilbud.json": ("theis", items_generic),
    "theis_bourgogne.json": ("theis", items_generic),
    "theis_piemonte.json": ("theis", items_generic),
    "theis_tysk_hvid.json": ("theis", lambda d: items_generic(d, "tysk")),
    "theis_spansk.json": ("theis", items_generic),
    "philipson_tilbud.json": ("philipson", items_generic),
    "philipson_bourgogne.json": ("philipson", items_generic),
    "philipson_piemonte.json": ("philipson", items_generic),
    "philipson_tyskland.json": ("philipson", lambda d: items_generic(d, "tysk")),
    "philipson_jura.json": ("philipson", items_generic),
    "loegismose_bourgogne.json": ("loegismose", items_generic),
    # Loire, Beaujolais og Alsace (dec. 2026)
    "jyskvin_beaujolais.json": ("jyskvin", items_jysk),
    "jyskvin_alsace.json": ("jyskvin", items_jysk),
    "jyskvin_fransk_hvid.json": ("jyskvin", items_jysk),
    "jyskvin_fransk_roed.json": ("jyskvin", items_jysk),
    "uhrskov_alsace.json": ("uhrskov", lambda d: items_uhrskov(d, "alsace")),
    "theis_beaujolais.json": ("theis", lambda d: items_generic(d, "beaujolais")),
    "theis_alsace.json": ("theis", lambda d: items_generic(d, "alsace")),
    "theis_loire_hvid.json": ("theis", lambda d: items_generic(d, "loire")),
    "philipson_loire_hvid.json": ("philipson", lambda d: items_generic(d, "loire")),
    "philipson_alsace.json": ("philipson", lambda d: items_generic(d, "alsace")),
    "loegismose_beaujolais.json": ("loegismose", lambda d: items_generic(d, "beaujolais")),
    "loegismose_loire.json": ("loegismose", lambda d: items_generic(d, "loire")),
    "vinova.json": ("vinova", items_vinova),
    "bichel.json": ("bichel", items_bichel),
    # Tysk Spätburgunder (dec. 2026)
    "jyskvin_tysk_roed.json": ("jyskvin", items_jysk),
    "uhrskov_tysk_roed.json": ("uhrskov", lambda d: items_uhrskov(d, "tysk_roed")),
    "theis_tyskland.json": ("theis", lambda d: items_generic(d, "tysk_roed")),
    "philipson_tysk_roed.json": ("philipson", lambda d: items_generic(d, "tysk_roed")),
    "loegismose_tyskland.json": ("loegismose", lambda d: items_generic(d, "tysk_roed")),
}

# ---------- samme vin i flere danske butikker ----------
STOP = set("""domaine dom chateau ch maison bodegas bodega weingut cantina tenuta azienda agricola de du des la le
les di del della dello el the and et og vin wine vino rouge blanc rosso bianco tinto red white kr dkk stk fl pr v
tilbud spar point points pris normalpris for fra kun ved nu inkl moms frankrig italien tyskland spanien
bourgogne aoc doc docg igt cl l denne udl udlober jeb dunnuck james suckling robert parker advocate
spectator enthusiast vinous antonio galloni decanter falstaff gambero jancis robinson burghound tim atkin
stk spar procent magnum er nahe mosel saar ruwer rheingau rheinhessen pfalz franken baden sicilien sicilia
sicily piemonte piemont galicien galicia france italy germany spain""".split())
# Ord, der går igen på tværs af producenter; et match kræver, at de øvrige ("særlige") ord passer.
GENERIC = set("""pinot noir chardonnay aligote gamay vieilles vielles vignes vv cuvee premier cru grand
riesling trocken feinherb kabinett spatlese auslese gutswein ortswein gg grosses gewachs erste lage alte reben
nebbiolo langhe barolo barbaresco roero alba etna nerello mascalese carricante jura savagnin chardonnay
spatburgunder mencia godello bierzo ribeira sacra valdeorras sur lie reserve reserva riserva selection tradition
cotes cote nuits beaune villages hautes""".split())


def name_tokens(name):
    t = norm(name)
    t = re.sub(r"\d+[.,]\d+", " ", t)                    # priser
    years = set(re.findall(r"\b(19[5-9]\d|20[0-4]\d)\b", t))
    words = {w for w in re.findall(r"[a-z]{2,}", t) if w not in STOP}
    return words, years


def same_wine(a, b):
    """Samme årgang, og hvert navns særlige ord (producent, mark, cuvée) findes i det andet navn."""
    (wa, ya), (wb, yb) = a, b
    if len(ya) != 1 or ya != yb:
        return False
    da, db = wa - GENERIC, wb - GENERIC
    return bool(da) and bool(db) and da <= wb and db <= wa and len(wa & wb) >= 2


def kan_meldes(it):
    return it["group"] not in KUN_ANBEFALEDE or bool(it.get("rec"))


def judge_market(it, me, pool):
    """R3-kandidat: prisen ved 1-3 fl. er mindst 15 % under den laveste pris for samme vin og årgang
    hos en anden dansk butik (nuværende priser). Navne matches forsigtigt; Claude tjekker bagefter.
    pool = [(vin, tokens)] med samme gruppe og årgang."""
    if not kan_meldes(it) or not it["ps"] or it["ps"] > GROUPS[it["group"]]["loft"]:
        return None
    others = [v for v, tk in pool if v.get("shop") != it["shop"] and same_wine(me, tk)]
    if not others:
        return None
    low = min(others, key=lambda v: v["ps"])
    if it["ps"] <= low["ps"] * (1 - MARKET_GAP):
        q = min(q for q, p in it["prices"].items() if p == it["ps"])
        c = _base(it, "billigst_dk", it["ps"], q)
        gap = 1 - it["ps"] / low["ps"]
        c.update({"anden_butik": low["shop"], "anden_pris": low["ps"], "anden_url": low.get("url"),
                  "anden_navn": low.get("name"), "under_anden": round(gap, 3),
                  "styrke": round(c["styrke"] + gap * 2, 3)})
        return c
    return None


def effective(prices):
    small = [p for q, p in prices.items() if q <= 3 and p]
    return (min(small) if small else None, prices.get(6), prices.get(12))


# ---------- historik ----------
def load_json(p, default):
    try:
        return json.loads(p.read_text())
    except Exception:
        return default


def read_events():
    ev = {}
    p = STATE / "events.jsonl"
    if p.exists():
        for line in p.read_text().splitlines():
            try:
                e = json.loads(line)
                ev.setdefault(e["k"], []).append(e)
            except Exception:
                pass
    return ev


def tw_median(events, field, today, window=60):
    """Tidsvægtet median af en pris over de seneste `window` dage (før i dag)."""
    end = datetime.date.fromisoformat(today)
    start = end - datetime.timedelta(days=window)
    segs, cur, cur_d = [], None, None
    for e in sorted(events, key=lambda e: e["d"]):
        d = datetime.date.fromisoformat(e["d"])
        if cur_d is not None and cur is not None:
            a, b = max(cur_d, start), min(d, end)
            if b > a:
                segs.append((cur, (b - a).days))
        cur = None if e["e"] == "gone" else e.get(field)
        cur_d = d
    if cur_d is not None and cur is not None:
        a = max(cur_d, start)
        if end > a:
            segs.append((cur, (end - a).days))
    days = sum(n for _, n in segs)
    if not days:
        return None, 0
    acc = 0
    for v, n in sorted(segs):
        acc += n
        if acc >= days / 2:
            return v, days
    return segs[-1][0], days


def main(date=None):
    today = date or datetime.date.today().isoformat()
    snap = ROOT / "snapshots" / today
    meta = load_json(snap / "meta.json", {})
    STATE.mkdir(exist_ok=True)
    current = load_json(STATE / "current.json", {})
    sources = load_json(STATE / "sources.json", {})   # kilde -> første overvågningsdag
    events = read_events()
    new_events, cands = [], []

    # saml dagens vine pr. kilde (fil). En kilde, der fejlede, ændrer ingenting i historikken.
    seen, src_ok = {}, {}
    for fname, (shop, parse) in SOURCES.items():
        f = snap / fname
        if not f.exists() or fname[:-5] in (meta.get("errors") or {}):
            src_ok[fname] = False
            continue
        try:
            items = parse(load_json(f, {}))
        except Exception as e:
            print(f"parse-fejl {fname}: {e}", file=sys.stderr)
            src_ok[fname] = False
            continue
        src_ok[fname] = True
        sources.setdefault(fname, today)
        for it in items:
            seen[f"{shop}|{it['id']}"] = dict(it, shop=shop, src=fname)

    # Nye grupper i gamle kilder: vine tæller først som "nye", når gruppen er overvåget i NEW_AFTER_DAYS dage.
    for g in SENERE_GRUPPER:
        if any(it["group"] == g for it in seen.values()):
            sources.setdefault(f"gruppe:{g}", today)

    for fname, ok in list(src_ok.items()):
        prev_n = sum(1 for v in current.values() if v.get("src") == fname and not v.get("gone"))
        now_n = sum(1 for v in seen.values() if v["src"] == fname)
        if ok and prev_n >= 10 and now_n < prev_n * 0.5:   # under halvdelen af i går: nok en delvis fejl
            src_ok[fname] = False

    # Butikkens "normale" påståede rabat (median). Nye vine skal ligge klart under den,
    # ellers er rabatten bare butikkens sædvanlige anker (fx Supervins 1-flaskepris).
    typical = {}
    for it in seen.values():
        it["ps"], it["p6"], it["p12"] = effective(it["prices"])
        one = it["prices"].get(1) or it.get("before")
        t = typical.setdefault(it["shop"], {"small": [], "six": []})
        if it["ps"] and it.get("before") and it["ps"] < it["before"]:
            t["small"].append(it["ps"] / it["before"])
        if it["p6"] and one:
            t["six"].append(it["p6"] / one)
    for t in typical.values():
        for kind in ("small", "six"):
            v = sorted(t[kind])
            t[kind] = v[len(v) // 2] if len(v) >= 5 else None

    def ev(k, kind, it=None, prev=None):
        e = {"d": today, "k": k, "e": kind}
        if it:
            e.update({"ps": it["ps"], "p6": it["p6"], "p12": it["p12"]})
        new_events.append(e)
        events.setdefault(k, []).append(e)

    for k, it in seen.items():
        old = current.get(k)
        hist_before_today = list(events.get(k, []))
        if not src_ok.get(it["src"]):
            continue
        if old is None:
            current[k] = {"shop": it["shop"], "src": it["src"], "name": it["name"], "group": it["group"],
                          "url": it["url"], "ps": it["ps"], "p6": it["p6"], "p12": it["p12"],
                          "before": it["before"], "exp": it["exp"], "first": today, "since": today}
            ev(k, "new", it)
            start = max(sources[it["src"]], sources.get(f"gruppe:{it['group']}", ""))
            base_age = (datetime.date.fromisoformat(today) - datetime.date.fromisoformat(start)).days
            if base_age >= NEW_AFTER_DAYS and not it["sold_out"]:
                c = judge_new(it, typical.get(it["shop"], {}))
                if c:
                    cands.append(c)
                    current[k]["flag"] = c["pris"]
            continue
        changed = (old.get("ps"), old.get("p6"), old.get("p12")) != (it["ps"], it["p6"], it["p12"])
        came_back = bool(old.get("gone"))
        old.update({"src": it["src"], "name": it["name"], "group": it["group"], "url": it["url"],
                    "before": it["before"], "exp": it["exp"]})
        old.pop("gone", None)
        if changed or came_back:
            old.update({"ps": it["ps"], "p6": it["p6"], "p12": it["p12"], "since": today})
            ev(k, "back" if came_back else "chg", it)
            if not it["sold_out"]:
                c = judge_drop(it, hist_before_today, today, old.get("flag"))
                if c:
                    cands.append(c)
                    old["flag"] = c["pris"]
                elif old.get("flag") and (it["ps"] or it["p6"] or 0) > old["flag"] * 1.10:
                    old.pop("flag", None)   # prisen er steget igen: et senere fald må meldes på ny

    for k, v in current.items():
        if k not in seen and not v.get("gone") and src_ok.get(v.get("src")):
            v["gone"] = today
            ev(k, "gone")

    # Samme vin billigere end i alle andre overvågede danske butikker (R3). Vurderes dagligt for alle
    # vine, der er på listen i dag; en kilde skal have været overvåget i NEW_AFTER_DAYS dage, så nye
    # butikker ikke giver falske kup, før deres priser er tjekket.
    buckets = {}
    for k, v in current.items():
        if v.get("gone") or not v.get("ps"):
            continue
        tk = name_tokens(v.get("name"))
        if len(tk[1]) == 1:
            buckets.setdefault((v.get("group"), next(iter(tk[1]))), []).append((v, tk))
    market, cand_urls = [], {c["url"] for c in cands}
    for k, it in seen.items():
        v = current.get(k)
        if not v or v.get("gone") or it["sold_out"] or not src_ok.get(it["src"]) or it["url"] in cand_urls:
            continue
        age = (datetime.date.fromisoformat(today) - datetime.date.fromisoformat(sources[it["src"]])).days
        if age < NEW_AFTER_DAYS:
            continue
        me = name_tokens(it["name"])
        if len(me[1]) != 1:
            continue
        c = judge_market(it, me, buckets.get((it["group"], next(iter(me[1]))), []))
        if c:
            if not v.get("flag_dk") or it["ps"] <= v["flag_dk"] * (1 - REFLAG_STEP):
                market.append((c, v))
        else:
            v.pop("flag_dk", None)   # ikke længere billigst: må meldes igen senere
    market = sorted(market, key=lambda cv: -cv[0]["styrke"])[:MAX_MARKET]
    for c, v in market:
        v["flag_dk"] = c["pris"]
    market = [c for c, _ in market]

    # Fald i butikkens egen pris vejer tungest; nye vine (kun butikkens egen rabat) højst 8 om dagen.
    strong = sorted([c for c in cands if c["type"].startswith("fald")], key=lambda c: -c["styrke"])
    weak = sorted([c for c in cands if c["type"].startswith("ny")], key=lambda c: -c["styrke"])[:8]
    flagged = {c["url"] for c in strong + weak}
    for c in cands:   # vine, der ikke kom med, må gerne meldes senere
        if c["url"] not in flagged:
            for v in current.values():
                if v.get("url") == c["url"] and v.get("flag") == c["pris"]:
                    v.pop("flag", None)
    cands = (strong + market + weak)[:MAX_CANDIDATES]
    (STATE / "current.json").write_text(json.dumps(dict(sorted(current.items())), ensure_ascii=False, indent=0))
    (STATE / "sources.json").write_text(json.dumps(sources, ensure_ascii=False, indent=1))
    with open(STATE / "events.jsonl", "a") as fh:
        for e in new_events:
            fh.write(json.dumps(e, ensure_ascii=False) + "\n")
    out = {"date": today, "regler": {"grupper": GROUPS, "fald_1_3_fl": DROP_SMALL, "fald_6_fl": DROP_SIX,
                                     "historik_dage": HIST_MIN_DAYS, "billigst_dk": MARKET_GAP,
                                     "kun_langdahl_anbefalede": sorted(KUN_ANBEFALEDE)},
           "kilder": {f: {"ok": ok, "vine": sum(1 for v in seen.values() if v["src"] == f),
                          "overvaaget_siden": sources.get(f)} for f, ok in src_ok.items()},
           "candidates": cands}
    snap.mkdir(parents=True, exist_ok=True)
    (snap / "candidates.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    print(f"watch: {len(seen)} vine, {len(new_events)} hændelser, {len(cands)} kandidater")
    bad = [f[:-5] for f, ok in src_ok.items() if not ok]
    if bad:   # fejlede i scrape.py, eller under halvdelen af gårsdagens antal vine (delvis fejl)
        print(f"watch: ADVARSEL – ingen brugbare data fra: {', '.join(bad)}")
    return out


def _base(it, kind, price, qty, ref=None, hist_days=None):
    loft = GROUPS[it["group"]]["loft"]
    claimed = (1 - price / it["before"]) if it.get("before") else None
    drop = (1 - price / ref) if ref else None
    styrke = (drop or 0) * 2 + (claimed or 0) * 0.5 + max(0, 1 - price / loft) * 0.5 + (0.3 if qty <= 3 else 0)
    return {"type": kind, "butik": it["shop"], "gruppe": GROUPS[it["group"]]["navn"], "navn": it["name"],
            "url": it["url"], "pris": price, "antal": qty, "priser": it["prices"],
            "butikkens_foerpris": it.get("before"), "butikkens_rabat": round(claimed, 3) if claimed else None,
            "egen_60d_pris": ref, "reelt_fald": round(drop, 3) if drop else None, "historik_dage": hist_days,
            "udloeber": it.get("exp"), "langdahl": it.get("rec"), "loft": loft, "styrke": round(styrke, 3)}


def judge_drop(it, hist, today, flag):
    if not kan_meldes(it):
        return None
    loft = GROUPS[it["group"]]["loft"]
    ref_s, days_s = tw_median(hist, "ps", today)
    ref_6, days_6 = tw_median(hist, "p6", today)
    small_ok = it["ps"] and it["ps"] <= loft and not (it["p6"] and it["ps"] > it["p6"] * 1.3)
    if small_ok and ref_s and days_s >= HIST_MIN_DAYS and it["ps"] <= ref_s * (1 - DROP_SMALL):
        if not flag or it["ps"] <= flag * (1 - REFLAG_STEP):
            q = min(q for q, p in it["prices"].items() if p == it["ps"])
            c = _base(it, "fald", it["ps"], q, ref_s, days_s)
            c["tidligere_6_pris"] = ref_6
            return c
    if it["p6"] and it["p6"] <= loft and ref_6 and days_6 >= HIST_MIN_DAYS and it["p6"] <= ref_6 * (1 - DROP_SIX):
        if not flag or it["p6"] <= flag * (1 - REFLAG_STEP):
            return _base(it, "fald_6", it["p6"], 6, ref_6, days_6)
    return None


def judge_new(it, typical):
    """Ny vin uden egen historik: kun hvis rabatten er stor OG klart større end butikkens sædvane."""
    if not kan_meldes(it):
        return None
    loft = GROUPS[it["group"]]["loft"]
    b = it.get("before")
    t_small = typical.get("small") or 1.0
    t_six = typical.get("six") or 1.0
    if it["ps"] and it["ps"] <= loft and b:
        r = it["ps"] / b
        if r <= 1 - NEW_CLAIM_SMALL and r <= t_small - 0.10:
            q = min(q for q, p in it["prices"].items() if p == it["ps"])
            return dict(_base(it, "ny", it["ps"], q), butikkens_typiske_rabat=round(1 - t_small, 3))
    if it["p6"] and it["p6"] <= loft:
        one = it["prices"].get(1) or b
        if one:
            r = it["p6"] / one
            if r <= 1 - NEW_CLAIM_SIX and r <= t_six - 0.15:
                return dict(_base(it, "ny_6", it["p6"], 6), butikkens_typiske_rabat=round(1 - t_six, 3))
    return None


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else None)
