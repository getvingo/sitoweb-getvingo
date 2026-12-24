"""Vetture e veicoli commerciali caricati tutti allo stesso modo (11/11/2026).

Al salvataggio marca, modello, versione e colore si correggono da soli:
1. spazi in più tolti;
2. se esiste già lo stesso valore scritto in un altro modo ("golf", "GOLF", "Golf ") si usa quello già
   presente, il più usato (modello cercato tra le auto della stessa marca, versione tra quelle dello stesso
   modello, colore tra tutte);
3. la marca prende il nome ufficiale se è tra quelle note (VW → Volkswagen, mercedes → Mercedes-Benz);
4. altrimenti: iniziale maiuscola per parola ("grigio moonstone" → "Grigio Moonstone"); le sigle restano
   maiuscole (GTI, TDI, BMW), le parole con cifre in maiuscolo (a3 → A3, cx-30 → CX-30) e quelle già
   scritte a lettere miste restano come sono (eTSI, iX).
Prima di tutto (15/11/2026) vale il **catalogo delle vetture** caricato da Gestione (CatalogoAuto): se marca,
modello o versione corrispondono a una sua voce (stessa chiave), si usa la scrittura del catalogo così com'è."""
import csv
import io
import re
import unicodedata
import zipfile
from collections import Counter
from xml.etree import ElementTree

from flask import g, has_app_context

from .vin import WMI

MARCHE = {m.lower(): m for m in WMI.values()}
MARCHE.update({"vw": "Volkswagen", "mercedes": "Mercedes-Benz", "mercedes benz": "Mercedes-Benz",
               "alfa": "Alfa Romeo", "alfaromeo": "Alfa Romeo", "land rover": "Land Rover", "landrover": "Land Rover",
               "mini": "Mini", "ds": "DS", "mg": "MG", "byd": "BYD", "kia": "Kia", "seat": "Seat", "cupra": "Cupra",
               "skoda": "Škoda", "citroen": "Citroën",
               # 24/12/2026: marche arrivate dal gestionale che Getvingo non conosceva
               "ssangyong": "SsangYong", "kgm": "KGM", "great wall": "Great Wall", "greatwall": "Great Wall",
               "maxus": "Maxus", "omoda": "Omoda", "jaecoo": "Jaecoo", "leapmotor": "Leapmotor", "dr": "DR",
               "evo": "EVO", "xev": "XEV", "lynk & co": "Lynk & Co", "polestar": "Polestar", "chevrolet": "Chevrolet",
               "chrysler": "Chrysler", "dodge": "Dodge", "infiniti": "Infiniti", "isuzu": "Isuzu", "lada": "Lada",
               "rover": "Rover", "saab": "Saab", "daihatsu": "Daihatsu", "daewoo": "Daewoo", "piaggio": "Piaggio",
               "aixam": "Aixam", "ligier": "Ligier", "microcar": "Microcar", "mahindra": "Mahindra", "tata": "Tata"})  # come nell'elenco dei costruttori (vin.WMI)
SIGLE = {"gti", "gtd", "gte", "gt", "tdi", "tsi", "tfsi", "dci", "hdi", "crdi", "jtd", "suv", "amg", "rs", "st",
         "cng", "lpg", "gpl", "phev", "hev", "mhev", "bev", "ev", "awd", "4wd", "fwd", "rwd", "bmw", "dsg", "cv", "kw", "dct", "cvt",
         "fhev", "gdi", "tgi", "hdi", "sw", "eat8", "eat6"}
PAROLE_FISSE = {"e-tron": "e-tron", "etsi": "eTSI", "etfsi": "eTFSI", "ehybrid": "eHybrid", "e-hybrid": "e-Hybrid",
                "xdrive": "xDrive", "sdrive": "sDrive", "4motion": "4Motion", "bluehdi": "BlueHDi", "puretech": "PureTech",
                "ecoblue": "EcoBlue", "ecoboost": "EcoBoost", "multijet": "MultiJet", "tce": "TCe", "dci": "dCi",
                "edct": "eDCT", "ecvt": "e-CVT", "kwh": "kWh", "plug-in": "Plug-in",
                "porte": "porte", "posti": "posti"}


def chiave(testo):
    """Forma per confrontare due scritture: minuscolo, senza accenti, spazi, trattini e punti."""
    t = unicodedata.normalize("NFKD", (testo or "").lower())
    return "".join(c for c in t if c.isalnum())


def _pezzo(w):
    if w.lower() in PAROLE_FISSE:
        return PAROLE_FISSE[w.lower()]
    if any(c.isdigit() for c in w):
        # codici: a3 → A3, x3 → X3, id.4 → ID.4; quelli che iniziano con una cifra restano (118i, 600e, 4xe)
        return w.upper() if w[:1].isalpha() and w == w.lower() else w
    if w.lower() in SIGLE:
        return w.upper()
    if w.isupper() and len(w) <= 3:  # sigle brevi scritte in maiuscolo: VZ, LX, HR, DS
        return w
    if w not in (w.lower(), w.upper()):  # lettere miste scritte apposta: eTSI, iX
        return w
    return w[:1].upper() + w[1:].lower()


def _parola(w):
    if w.lower() in PAROLE_FISSE:
        return PAROLE_FISSE[w.lower()]
    if any(c.isdigit() for c in w) and w[:1].isalpha() and w == w.lower():
        return w.upper()  # cx-30 → CX-30
    pezzi = w.split("-")
    # "e-" minuscola davanti al trattino è voluta: e-Power, e-tron, e-Hybrid
    return "-".join(p if i == 0 and p == "e" and len(pezzi) > 1 else _pezzo(p) for i, p in enumerate(pezzi))


def _colore(w):
    # colori: sempre iniziale maiuscola e il resto minuscolo (BLU → Blu, bIANCO → Bianco), anche col trattino
    return "-".join(p[:1].upper() + p[1:].lower() for p in w.split("-"))


def formatta(testo, campo=None):
    if campo == "colore":
        return colore_comune(testo)  # 24/12/2026: una linea comune per i colori di tutte le marche
    return " ".join(_parola(w) for w in (testo or "").split())


def _gia_usato(campo, valore, escludi_id=None, **filtri):
    """Lo stesso valore già presente in Getvingo scritto in un altro modo (il più usato), o None."""
    from .models import Veicolo, db
    k = chiave(valore)
    if not k:
        return None
    colonna = getattr(Veicolo, campo)
    with db.session.no_autoflush:
        q = Veicolo.query.with_entities(colonna).filter(colonna.isnot(None), colonna != "")
        for nome, v in filtri.items():
            q = q.filter(getattr(Veicolo, nome) == v)
        if escludi_id:
            q = q.filter(Veicolo.id != escludi_id)
        conta = Counter(r[0] for r in q if chiave(r[0]) == k)
    return conta.most_common(1)[0][0] if conta else None


def valore(campo, testo, escludi_id=None, marca=None, modello=None):
    testo = " ".join((testo or "").split())
    if not testo:
        return testo
    dal_catalogo = da_catalogo(campo, testo, marca, modello)
    if dal_catalogo:
        return dal_catalogo
    if campo == "marca" and testo.lower() in MARCHE:
        return MARCHE[testo.lower()]
    filtri = {"marca": marca} if campo == "modello" else (
        {"marca": marca, "modello": modello} if campo == "versione" else {})
    # anche il valore già presente passa dalle regole: se era scritto male (es. "bianco perla") non si ricopia
    return formatta(_gia_usato(campo, testo, escludi_id, **filtri) or testo, campo)


def auto(v):
    """Corregge sul posto marca, modello, versione e colore dell'auto (da chiamare prima del salvataggio)."""
    v.marca = valore("marca", v.marca, v.id)
    v.modello = valore("modello", v.modello, v.id, marca=v.marca)
    v.versione = valore("versione", v.versione, v.id, marca=v.marca, modello=v.modello)
    v.colore = valore("colore", v.colore, v.id)
    return v


# ---------------------------------------------------------------- correzione una tantum delle auto già presenti

CAMPI = (("marca", "Marca"), ("modello", "Modello"), ("versione", "Versione"), ("colore", "Colore"))


def _scelta(scritture, campo=None):
    """Fra le scritture dello stesso valore: la più usata, poi con le regole di scrittura."""
    return formatta(scritture.most_common(1)[0][0], campo)


def proposte():
    """Correzioni per le auto già presenti, senza salvarle: [(veicolo, campo, etichetta, prima, dopo)].
    Stesse regole del salvataggio; fra più scritture dello stesso valore vince la più usata."""
    from .models import Veicolo
    auto_ = Veicolo.query.order_by(Veicolo.marca, Veicolo.modello, Veicolo.id).all()
    nuova = {v.id: {} for v in auto_}

    def pulito(t):
        return " ".join((t or "").split())

    def uniforma_campo(campo, contesto, ufficiale=None, catalogo_=lambda v, t: None):
        gruppi = {}
        for v in auto_:
            t = pulito(getattr(v, campo))
            if t:
                gruppi.setdefault((contesto(v), chiave(t)), Counter())[t] += 1
        scelte = {k: _scelta(c, campo) for k, c in gruppi.items()}
        for v in auto_:
            t = pulito(getattr(v, campo))
            if not t:
                nuova[v.id][campo] = getattr(v, campo)
            else:
                nuova[v.id][campo] = catalogo_(v, t) or (ufficiale or {}).get(t.lower()) \
                    or scelte[(contesto(v), chiave(t))]

    uniforma_campo("marca", lambda v: "", MARCHE, lambda v, t: da_catalogo("marca", t))
    uniforma_campo("modello", lambda v: chiave(nuova[v.id]["marca"]),
                   catalogo_=lambda v, t: da_catalogo("modello", t, nuova[v.id]["marca"]))
    uniforma_campo("versione", lambda v: (chiave(nuova[v.id]["marca"]), chiave(nuova[v.id]["modello"])),
                   catalogo_=lambda v, t: da_catalogo("versione", t, nuova[v.id]["marca"], nuova[v.id]["modello"]))
    uniforma_campo("colore", lambda v: "")
    elenco = []
    for v in auto_:
        for campo, etichetta in CAMPI:
            prima, dopo = getattr(v, campo), nuova[v.id][campo]
            if (prima or "") != (dopo or ""):
                elenco.append((v, campo, etichetta, prima, dopo))
    return elenco


def applica():
    """Applica le correzioni proposte (le ricalcola al momento). Ritorna quante modifiche ha fatto."""
    elenco = proposte()
    for v, campo, _, _, dopo in elenco:
        setattr(v, campo, dopo)
    return len(elenco)


# ---------------------------------------------------------------- catalogo delle vetture (Gestione, 15/11/2026)

def catalogo():
    """Il catalogo della concessionaria pronto per i confronti (una lettura per richiesta):
    {"marche": {k: Marca}, "modelli": {k_marca: {k: Modello}}, "versioni": {(k_marca, k_modello): {k: Versione}}}."""
    from .models import CatalogoAuto, org_attiva
    tieni = has_app_context()
    if tieni and g.get("_catalogo_auto") is not None and g.get("_catalogo_org") == org_attiva():
        return g._catalogo_auto
    c = {"marche": {}, "modelli": {}, "versioni": {}}
    for r in CatalogoAuto.query.order_by(CatalogoAuto.id):
        km, kmod = chiave(r.marca), chiave(r.modello)
        c["marche"].setdefault(km, r.marca)
        c["modelli"].setdefault(km, {}).setdefault(kmod, r.modello)
        if r.versione:
            c["versioni"].setdefault((km, kmod), {}).setdefault(chiave(r.versione), r.versione)
    if tieni:
        g._catalogo_auto, g._catalogo_org = c, org_attiva()
    return c


def svuota_cache_catalogo():
    if has_app_context():
        g.pop("_catalogo_auto", None)


def da_catalogo(campo, testo, marca=None, modello=None):
    """La scrittura del catalogo per questo valore (stessa chiave), o None se il catalogo non lo ha."""
    k = chiave(testo)
    if not k:
        return None
    c = catalogo()
    km = chiave(c["marche"].get(chiave(marca), marca)) if marca else ""
    if campo == "marca":
        return c["marche"].get(k)
    if campo == "modello":
        return c["modelli"].get(km, {}).get(k)
    if campo == "versione":
        return c["versioni"].get((km, chiave(modello)), {}).get(k)
    return None


def opzioni_catalogo(marca=None, modello=None):
    """Marche, modelli della marca e versioni del modello del catalogo, nell'ordine del file."""
    c = catalogo()
    km, kmod = chiave(marca), chiave(modello)
    return {"marche": list(c["marche"].values()),
            "modelli": list(c["modelli"].get(km, {}).values()) if km else [],
            "versioni": list(c["versioni"].get((km, kmod), {}).values()) if km and kmod else []}


def _righe_xlsx(dati):
    """Righe del primo foglio di un file Excel .xlsx (solo i valori, senza librerie esterne)."""
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    with zipfile.ZipFile(io.BytesIO(dati)) as z:
        condivise = []
        if "xl/sharedStrings.xml" in z.namelist():
            for si in ElementTree.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", ns):
                condivise.append("".join(t.text or "" for t in si.iter("{%s}t" % ns["m"])))
        fogli = sorted(n for n in z.namelist() if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n))
        if not fogli:
            return []
        foglio = "xl/worksheets/sheet1.xml" if "xl/worksheets/sheet1.xml" in fogli else fogli[0]
        righe = []
        for riga in ElementTree.fromstring(z.read(foglio)).iter("{%s}row" % ns["m"]):
            celle = {}
            for c in riga.findall("m:c", ns):
                lettere = re.match(r"[A-Z]+", c.get("r", "")).group(0) if c.get("r") else None
                col = 0
                for ch in lettere or "":
                    col = col * 26 + ord(ch) - 64
                col = col - 1 if lettere else len(celle)
                t, v = c.get("t"), c.find("m:v", ns)
                if t == "s" and v is not None:
                    testo = condivise[int(v.text)]
                elif t == "inlineStr":
                    testo = "".join(x.text or "" for x in c.iter("{%s}t" % ns["m"]))
                else:
                    testo = v.text if v is not None and v.text else ""
                    if re.fullmatch(r"-?\d+\.0", testo):
                        testo = testo[:-2]  # numeri interi salvati come 2.0
                celle[col] = testo
            if celle:
                righe.append([celle.get(i, "") for i in range(max(celle) + 1)])
        return righe


class _TabellaHtml:
    """Righe della prima tabella di una pagina HTML: molti gestionali salvano così i loro "Excel" .xls."""
    def __init__(self, testo):
        from html.parser import HTMLParser
        righe, stato = [], {"riga": None, "cella": None, "fatto": False}

        class P(HTMLParser):
            def handle_starttag(self, tag, attrs):
                if stato["fatto"]:
                    return
                if tag == "tr":
                    stato["riga"] = []
                elif tag in ("td", "th") and stato["riga"] is not None:
                    stato["cella"] = []

            def handle_endtag(self, tag):
                if stato["fatto"]:
                    return
                if tag in ("td", "th") and stato["cella"] is not None:
                    stato["riga"].append(" ".join("".join(stato["cella"]).split()))
                    stato["cella"] = None
                elif tag == "tr" and stato["riga"] is not None:
                    righe.append(stato["riga"])
                    stato["riga"] = None
                elif tag == "table" and righe:
                    stato["fatto"] = True

            def handle_data(self, data):
                if stato["cella"] is not None:
                    stato["cella"].append(data)

        P().feed(testo)
        self.righe = righe


def _righe_xls(dati):
    """Righe del primo foglio di un vecchio file Excel .xls (formato binario, con xlrd)."""
    import xlrd
    libro = xlrd.open_workbook(file_contents=dati)
    foglio = libro.sheet_by_index(0)
    righe = []
    for r in range(foglio.nrows):
        riga = []
        for c in range(foglio.ncols):
            cella = foglio.cell(r, c)
            v = cella.value
            if cella.ctype == xlrd.XL_CELL_NUMBER and float(v).is_integer():
                v = int(v)
            elif cella.ctype == xlrd.XL_CELL_DATE:
                try:
                    v = xlrd.xldate.xldate_as_datetime(v, libro.datemode).strftime("%d/%m/%Y")
                except Exception:  # noqa: BLE001
                    pass
            riga.append("" if v is None else str(v))
        righe.append(riga)
    return righe


def _testo(dati):
    testo = dati.decode("utf-8-sig", errors="replace")
    if "\ufffd" in testo:
        testo = dati.decode("cp1252", errors="replace")  # salvato da Excel per Windows
    return testo


def righe_foglio(nome, dati):
    """Righe di un file Excel (.xlsx, .xlsm, .xls), di una tabella HTML salvata come .xls o di un CSV (; , tab).
    Il formato si riconosce dal contenuto, non dal nome: tanti gestionali danno .xls che sono HTML o testo.
    23/12/2026: prima i .xls non si potevano caricare."""
    if dati[:2] == b"PK":
        return _righe_xlsx(dati)
    if dati[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":  # vecchio Excel binario
        return _righe_xls(dati)
    testo = _testo(dati)
    if re.search(r"<\s*table", testo[:20000], re.I):
        return _TabellaHtml(testo).righe
    prima = next((r for r in testo.splitlines() if r.strip()), "")
    sep = max(";,\t", key=prima.count) if prima else ";"
    return list(csv.reader(io.StringIO(testo), delimiter=sep))


def leggi_file_catalogo(nome, dati):
    """Voci (marca, modello, versione) da un file CSV (; , o tab) o Excel (.xlsx o .xls).
    Colonne riconosciute dall'intestazione (marca/brand, modello/model, versione/allestimento); senza intestazione
    valgono nell'ordine marca, modello, versione. Ritorna (voci, righe_scartate)."""
    righe = righe_foglio(nome, dati)
    righe = [[(x or "").strip() for x in r] for r in righe if any((x or "").strip() for x in r)]
    if not righe:
        return [], []
    nomi = {"marca": ("marca", "brand", "marchio", "costruttore", "make"),
            "modello": ("modello", "model", "modelli"),
            "versione": ("versione", "versioni", "allestimento", "version", "variante", "trim")}
    testa = [chiave(x) for x in righe[0]]
    pos = {campo: next((i for i, t in enumerate(testa) if t in alias), None) for campo, alias in nomi.items()}
    inizio = 1
    if pos["marca"] is not None and pos["modello"] is not None:
        righe, inizio = righe[1:], 2
    else:
        pos = {"marca": 0, "modello": 1, "versione": 2}
    voci, scartate, viste = [], [], set()
    for n, r in enumerate(righe, start=inizio):
        prendi = lambda campo: " ".join(r[pos[campo]].split()) if pos[campo] is not None and pos[campo] < len(r) else ""  # noqa: E731
        marca, modello, versione = prendi("marca")[:80], prendi("modello")[:120], prendi("versione")[:120]
        if not marca or not modello:
            scartate.append(n)
            continue
        k = (chiave(marca), chiave(modello), chiave(versione))
        if k in viste:
            continue
        viste.add(k)
        voci.append((marca, modello, versione))
    return voci, scartate


# 12/12/2026: elenco di base dei modelli più diffusi in Italia (auto e commerciali), così un dealer nuovo con il
# catalogo vuoto non resta bloccato; il catalogo di Gestione e le auto già caricate su Getvingo lo allargano.
MODELLI_BASE = {
    "Abarth": "500, 595, 695, 500e, 600e",
    "Alfa Romeo": "Giulia, Stelvio, Tonale, Junior, Giulietta, MiTo, 4C, 33 Stradale",
    "Audi": "A1, A3, A4, A5, A6, A7, A8, Q2, Q3, Q4 e-tron, Q5, Q6 e-tron, Q7, Q8, e-tron GT, TT, R8, RS3, RS4, RS6, S3",
    "BMW": "Serie 1, Serie 2, Serie 3, Serie 4, Serie 5, Serie 7, Serie 8, X1, X2, X3, X4, X5, X6, X7, iX, iX1, iX3, i4, i5, i7, Z4, M2, M3, M4",
    "BYD": "Dolphin, Dolphin Surf, Atto 2, Atto 3, Seal, Seal U, Sealion 7, Han, Tang",
    "Citroën": "C1, C3, C3 Aircross, C4, C4 X, C5 Aircross, C5 X, Berlingo, Jumpy, Jumper, SpaceTourer, Ami",
    "Cupra": "Born, Formentor, Leon, Ateca, Tavascan, Terramar",
    "Dacia": "Sandero, Duster, Jogger, Spring, Bigster, Logan",
    "DS": "DS 3, DS 4, DS 7, DS 9",
    "Fiat": "500, 500X, 500L, 500e, 600, 600e, Panda, Grande Panda, Tipo, Punto, Doblò, Fiorino, Ducato, Scudo, Qubo, Talento",
    "Ford": "Fiesta, Focus, Puma, Kuga, Mustang, Mustang Mach-E, Explorer, Capri, Ranger, Transit, Transit Custom, Transit Connect, Transit Courier, Tourneo Custom, Tourneo Connect",
    "Honda": "Jazz, Civic, HR-V, CR-V, ZR-V, e:Ny1",
    "Hyundai": "i10, i20, i30, Bayon, Kona, Tucson, Santa Fe, Ioniq 5, Ioniq 6, Inster",
    "Jeep": "Avenger, Renegade, Compass, Wrangler, Grand Cherokee",
    "Kia": "Picanto, Rio, Stonic, Ceed, XCeed, Niro, Sportage, Sorento, EV3, EV6, EV9",
    "Lancia": "Ypsilon",
    "Land Rover": "Defender, Discovery, Discovery Sport, Range Rover, Range Rover Sport, Range Rover Evoque, Range Rover Velar",
    "Lexus": "UX, NX, RX, LBX, ES, RZ",
    "Lynk & Co": "01, 02, 08",
    "Mazda": "Mazda2, Mazda3, CX-3, CX-30, CX-5, CX-60, CX-80, MX-5, MX-30",
    "Mercedes-Benz": "Classe A, Classe B, Classe C, Classe E, Classe S, CLA, GLA, GLB, GLC, GLE, GLS, Classe G, EQA, EQB, EQE, EQS, Vito, Sprinter, Citan, Classe V",
    "MG": "MG3, MG4, MG5, ZS, HS, Marvel R, Cyberster",
    "Mini": "Cooper, Countryman, Clubman, Aceman, Cabrio",
    "Mitsubishi": "Space Star, ASX, Colt, Eclipse Cross, Outlander, L200",
    "Nissan": "Micra, Juke, Qashqai, X-Trail, Ariya, Leaf, Townstar, Primastar, Interstar, Navara",
    "Opel": "Corsa, Astra, Mokka, Crossland, Grandland, Frontera, Zafira, Combo, Vivaro, Movano",
    "Peugeot": "108, 208, 2008, 308, 3008, 408, 508, 5008, Rifter, Partner, Expert, Boxer, Traveller",
    "Porsche": "911, 718, Taycan, Macan, Cayenne, Panamera",
    "Renault": "Twingo, Clio, Captur, Megane, Austral, Arkana, Espace, Rafale, Scenic, Symbioz, 5, 4, Kangoo, Trafic, Master",
    "Seat": "Ibiza, Arona, Leon, Ateca, Tarraco",
    "Škoda": "Fabia, Scala, Kamiq, Octavia, Karoq, Kodiaq, Superb, Enyaq, Elroq",
    "smart": "fortwo, forfour, #1, #3",
    "Suzuki": "Ignis, Swift, Vitara, S-Cross, Jimny, Across, Swace",
    "Tesla": "Model 3, Model Y, Model S, Model X",
    "Toyota": "Aygo X, Yaris, Yaris Cross, Corolla, Corolla Cross, C-HR, RAV4, bZ4X, Land Cruiser, Hilux, Proace, Proace City",
    "Volkswagen": "up!, Polo, Golf, T-Cross, T-Roc, Taigo, Tiguan, Touareg, Passat, Arteon, ID.3, ID.4, ID.5, ID.7, ID. Buzz, Caddy, Transporter, Multivan, Crafter, Amarok",
    "Volvo": "EX30, EX40, EC40, XC40, XC60, XC90, EX90, V60, V90, S60, S90",
    "Iveco": "Daily, Eurocargo, S-Way",
}


def marche_e_modelli_noti(escluso_id=None):
    """12/12/2026, richiesta dell'utente: marche e modelli che Getvingo conosce per la concessionaria attiva.
    Catalogo caricato in Gestione + modelli già usati per le sue auto + marche dei costruttori (WMI).
    Ritorna ({chiave_marca}, {chiave_marca: {chiave_modello}})."""
    from .models import Veicolo, db
    c = catalogo()
    marche = set(MARCHE) | {chiave(m) for m in MARCHE.values()} | set(c["marche"])
    modelli = {k: set(v) for k, v in c["modelli"].items()}
    for ma, elenco in MODELLI_BASE.items():
        marche.add(chiave(ma))
        modelli.setdefault(chiave(ma), set()).update(chiave(x) for x in elenco.split(", "))
    with db.session.no_autoflush:  # le auto già caricate da tutti i dealer di Getvingo
        q = db.session.query(Veicolo.marca, Veicolo.modello).filter(Veicolo.marca != "", Veicolo.modello != "") \
            .execution_options(tutte_le_organizzazioni=True)
        if escluso_id:
            q = q.filter(Veicolo.id != escluso_id)
        for ma, mo in q.distinct():
            km = chiave(ma)
            marche.add(km)
            modelli.setdefault(km, set()).add(chiave(mo))
    return marche, modelli


def controlla_marca_modello(marca, modello, vin=None, escluso_id=None):
    """Messaggio d'errore se marca o modello non esistono (né nel catalogo, né tra le auto già caricate, né letti dal
    VIN), altrimenti None. Vale per l'ingresso di un'auto nuova in stock."""
    from . import vin as vin_mod
    km, kmod = chiave(marca), chiave(modello)
    if not km:
        return "Scrivi la marca."
    if not kmod:
        return "Scrivi il modello."
    marche, modelli = marche_e_modelli_noti(escluso_id)
    if km not in marche:
        return f"La marca «{marca}» non esiste: controlla come è scritta."
    if vin:
        d = vin_mod.decodifica(vin)
        if d.get("modello") and chiave(d["modello"]) == kmod and chiave(d.get("marca")) == km:
            return None
    if kmod not in modelli.get(km, set()):
        return (f"Il modello «{modello}» di {marca} non è nel catalogo né tra le auto già caricate: controlla come è "
                "scritto. Se è giusto, l'amministratore lo aggiunge al catalogo con un tocco.")
    return None


# --- marca e modello del gestionale (23/12/2026, richiesta dell'utente) -----------------------------------------------
# Formula fissa: il testo del file si divide in parole; vale il nome noto più lungo (catalogo, elenco di base, veicoli
# già caricati) che coincide con le prime parole (es. «GOLF 8 VARIANT» → Golf, «MERCEDES BENZ VANS» → Mercedes-Benz,
# «T ROC» → T-Roc); se le prime parole non danno niente, con parole più avanti («NUOVA PANDA» → Panda) o con l'inizio
# attaccato («GOLF8» → Golf). Quello che avanza del modello passa nell'allestimento.

def _parole(testo):
    return [p for p in re.split(r"[\s/,;()]+", testo or "") if chiave(p)]


def _miglior_nome(testo, noti):
    """(nome noto, parole che avanzano come scritte nel file) per il testo, oppure (None, None).
    noti = {chiave: nome scritto bene}."""
    parole = _parole(testo)
    chiavi = [chiave(p) for p in parole]
    if not parole:
        return None, None
    if "".join(chiavi) in noti:
        return noti["".join(chiavi)], []
    for inizio in range(len(parole)):
        trovato = None
        for fine in range(inizio + 1, len(parole) + 1):
            k = "".join(chiavi[inizio:fine])
            if k in noti:
                trovato = (noti[k], fine)
        if trovato:
            return trovato[0], parole[trovato[1]:]  # «NUOVA» davanti non serve
        if inizio == 0:  # attaccato: «GOLF8», «500XCROSS» (il nome noto più lungo)
            attaccati = [k for k in noti if len(k) >= 3 and chiavi[0].startswith(k)]
            if attaccati:
                k = max(attaccati, key=len)
                resto = chiavi[0][len(k):].upper()
                return noti[k], ([resto] if resto else []) + parole[1:]
    return None, None


def marche_scritte():
    """{chiave: marca scritta bene} di tutte le marche note (anche le forme brevi: VW, Mercedes, Alfa…)."""
    c = catalogo()
    noti = {chiave(k): v for k, v in MARCHE.items()}
    noti.update({chiave(v): v for v in MARCHE.values()})
    noti.update({chiave(m): m for m in MODELLI_BASE})
    noti.update(c["marche"])
    return noti


def modelli_scritti(marca):
    """{chiave: modello scritto bene} della marca: veicoli già caricati, elenco di base, catalogo (vince il catalogo)."""
    from .models import Veicolo, db
    km = chiave(marca)
    noti = {}
    with db.session.no_autoflush:
        q = (db.session.query(Veicolo.marca, Veicolo.modello).filter(Veicolo.modello != "")
             .execution_options(tutte_le_organizzazioni=True).distinct())
        for ma, mo in q:
            if chiave(ma) == km:
                noti.setdefault(chiave(mo), mo)
    for ma, elenco in MODELLI_BASE.items():
        if chiave(ma) == km:
            noti.update({chiave(x): x for x in elenco.split(", ")})
    noti.update(catalogo()["modelli"].get(km, {}))
    return noti


def marca_base(testo):
    nome, _ = _miglior_nome(testo, marche_scritte())
    return nome


def modello_base(marca, modello, descrizione=""):
    """(modello noto, parole che avanzano) dal modello del file; se non basta, dalla descrizione del veicolo.
    (None, None) se Getvingo non conosce il modello."""
    noti = modelli_scritti(marca)
    if not noti:
        return None, None
    nome, resto = _miglior_nome(modello, noti)
    if nome is None and descrizione:
        nome, _ = _miglior_nome(descrizione, noti)
        resto = []
    return nome, resto


def allestimento_pulito(descrizione, marca, modello):
    """La descrizione del veicolo senza marca e modello ripetuti all'inizio («GOLF 1.5 ETSI LIFE» → «1.5 ETSI LIFE»)."""
    pezzi = (descrizione or "").split()
    for nome in (marca, modello):
        k = chiave(nome)
        for n in range(1, min(len(pezzi), 4) + 1):
            if chiave(" ".join(pezzi[:n])) == k:
                pezzi = pezzi[n:]
                break
    return " ".join(pezzi)


# ---------------------------------------------------------------- allestimento sempre nello stesso ordine
# 24/12/2026, richiesta dell'utente: all'importazione dal gestionale l'allestimento si scrive per tutti i veicoli allo
# stesso modo, comunque il file lo disponga nelle colonne: prima la motorizzazione (cilindrata e tipo di motore),
# poi la versione, poi i cavalli, poi il resto (cambio, trazione, carrozzeria, porte…).
# «JEEP AVENGER LA PRIMA 145CV 1.2 HYBRID EDCT» → «1.2 Hybrid La Prima 145cv eDCT».
MOTORE = {
    "hybrid", "ibrida", "ibrido", "phev", "hev", "mhev", "fhev", "bev", "ev", "elettrica", "elettrico", "electric",
    "turbo", "tsi", "etsi", "tfsi", "etfsi", "tdi", "tgi", "tce", "dci", "hdi", "bluehdi", "puretech", "multijet",
    "mjet", "jtd", "jtdm", "crdi", "gdi", "tgdi", "ecoboost", "ecoblue", "ehybrid", "etense", "epower", "etech",
    "skyactiv", "skyactivg", "skyactivd", "skyactivx", "benzina", "diesel", "gasolio", "gpl", "metano", "cng", "lpg",
    "bifuel", "firefly", "tjet", "gse", "vvt", "48v", "hybrid4", "4xe", "plugin", "plug", "mhybrid", "selfcharging",
    "ecog", "etron", "erpower", "ibridaplugin", "vtec", "ivtec", "dynamicforce", "boosterjet", "smarthybrid",
}
MOTORE_DAVANTI = {"mild", "full", "plug", "plugin", "self"}  # valgono come motore solo davanti a un "hybrid"
RESTO = {
    # cambio
    "dsg", "edct", "dct", "at", "mt", "aut", "automatico", "automatica", "automatic", "manuale", "cambio", "cvt",
    "ecvt", "stronic", "steptronic", "tiptronic", "powershift", "eat6", "eat8", "at6", "at7", "at8", "at9", "6m",
    "6mt", "7dct", "8at", "dualogic", "edc", "xtronic", "multitronic",
    # trazione
    "awd", "4wd", "fwd", "rwd", "4x4", "4x2", "4motion", "xdrive", "sdrive", "q4", "quattro", "all4", "4matic",
    # carrozzeria e porte
    "variant", "sportback", "sw", "sportwagon", "touring", "avant", "allspace", "cabrio", "cabriolet", "coupe",
    "berlina", "wagon", "station", "hatchback", "5p", "3p", "4p", "2p", "porte", "5porte", "3porte", "van", "furgone",
    "combi", "kombi", "crossback", "limousine", "spider", "roadster", "shootingbrake", "sportstourer", "tourer",
}
_CILINDRATA = re.compile(r"^(\d)[.,](\d{1,2})$")
_CILINDRATA_ATTACCATA = re.compile(r"^(\d[.,]\d{1,2})([a-z].*)$", re.I)
_CV = re.compile(r"^(\d{2,4})(cv|hp|ch|ps)$", re.I)
_KW = re.compile(r"^(\d{2,3})kw$", re.I)
_UNITA_CV = {"cv", "hp", "ch", "ps"}


def _pezzi_allestimento(testo):
    """Il testo diviso in parole, con le unità staccate riattaccate al numero («145 CV» → «145CV») e la cilindrata
    staccata dal motore («1.5TSI» → «1.5», «TSI»)."""
    grezzi = []
    for w in re.split(r"[\s/()\[\];]+|,(?!\d)", testo or ""):
        w = w.strip(" -+·.").strip()
        if not w:
            continue
        m = _CILINDRATA_ATTACCATA.match(w)
        grezzi += [m[1], m[2]] if m and not _CV.match(w) else [w]
    pezzi, i = [], 0
    while i < len(grezzi):
        w, dopo = grezzi[i], (grezzi[i + 1] if i + 1 < len(grezzi) else "")
        if w.isdigit() and dopo.lower() in _UNITA_CV | {"kw"}:
            pezzi.append(w + dopo)
            i += 2
            continue
        if w.isdigit() and dopo.lower() in ("porte", "posti"):
            pezzi.append(f"{w} {dopo}")
            i += 2
            continue
        pezzi.append(w)
        i += 1
    return pezzi


def _tipo_pezzo(w, dopo=""):
    k = chiave(w)
    if _CILINDRATA.match(w):
        return "cilindrata"
    if _CV.match(w):
        return "cv"
    if _KW.match(w):
        return "kw"
    if k.endswith("kwh") and k[:-3].replace(".", "").isdigit():
        return "motore"  # batteria delle elettriche: 54kWh
    if k in MOTORE or (k.startswith("hybrid") and len(k) <= 8):
        return "motore"
    if k in MOTORE_DAVANTI and chiave(dopo) in ("hybrid", "ibrida", "ibrido", "in", "inhybrid", "electric",
                                                "elettrica", "elettrico"):
        return "motore"
    if k in ("in",) and chiave(dopo).startswith("hybrid"):
        return "motore"  # «Plug in Hybrid»
    if k in RESTO or re.fullmatch(r"my\d{2}", k) or re.fullmatch(r"\d (porte|posti)", w.lower()):
        return "resto"
    return "versione"


def allestimento_ordinato(descrizione, resto_modello=(), cilindrata="", potenza="", potenza_kw="", con_parti=False):
    """L'allestimento nell'ordine fisso: motorizzazione · versione · cavalli · resto.
    descrizione = la descrizione del veicolo (già senza marca e modello); resto_modello = le parole del Modello del
    file che non fanno parte del nome del modello («8 Variant» di «GOLF 8 VARIANT»): vanno nel resto, tranne
    motore e cavalli. cilindrata (cc o litri), potenza (cv) e potenza_kw: colonne a parte del file, usate se la
    descrizione non le dice già. Mai dati inventati: i kW diventano cavalli solo con la conversione esatta.
    con_parti=True: anche [(motore|versione|cavalli|resto, testo)] per l'anteprima dell'importazione."""
    parti = {"cilindrata": [], "motore": [], "versione": [], "cv": [], "kw": [], "resto": []}
    visti = set()

    def metti(pezzi, dal_modello):
        for n, w in enumerate(pezzi):
            tipo = _tipo_pezzo(w, pezzi[n + 1] if n + 1 < len(pezzi) else "")
            k = chiave(w)
            if k in visti and tipo != "versione":
                continue  # lo stesso motore scritto sia nel modello sia nella descrizione
            visti.add(k)
            if dal_modello and tipo == "versione":
                tipo = "resto"
            parti[tipo].append(w.replace(",", ".") if tipo == "cilindrata" else w)

    metti(_pezzi_allestimento(" ".join(resto_modello or [])), True)
    metti(_pezzi_allestimento(descrizione), False)
    if not parti["cilindrata"]:
        c = (cilindrata or "").replace(",", ".").strip()
        if re.fullmatch(r"\d{3,4}", c) and 600 <= int(c) <= 8000:
            parti["cilindrata"].append(f"{round(int(c) / 1000, 1):.1f}")
        elif re.fullmatch(r"\d\.\d{1,2}", c):
            parti["cilindrata"].append(c)
    cavalli = ""
    if parti["cv"]:
        cavalli = _CV.match(parti["cv"][0])[1]
    else:
        p = chiave(potenza)
        kw = chiave(potenza_kw)
        if p.endswith("kw"):
            p, kw = "", kw or p[:-2]
        p = re.sub(r"(cv|hp|ch|ps)$", "", p)
        if p.isdigit() and 30 <= int(p) <= 2000:
            cavalli = p
        elif kw.endswith("kw"):
            kw = kw[:-2]
        if not cavalli and parti["kw"]:
            kw = _KW.match(parti["kw"][0])[1]
        if not cavalli and kw.isdigit() and 20 <= int(kw) <= 1500:
            cavalli = str(round(int(kw) * 1.35962))
    gruppi = (("motore", parti["cilindrata"][:1] + parti["motore"]), ("versione", parti["versione"]),
              ("cavalli", [f"{cavalli}cv"] if cavalli else []), ("resto", parti["resto"]))
    uscita = [(nome, formatta(" ".join(_scritto(w) for w in pezzi))) for nome, pezzi in gruppi if pezzi]
    testo = " ".join(t for _, t in uscita)
    return (testo, uscita) if con_parti else testo


def _scritto(w):
    m = re.fullmatch(r"(\d+(?:[.,]\d+)?)kwh", w, re.I)
    if m:
        return m[1] + "kWh"
    if re.fullmatch(r"\d (porte|posti)", w, re.I):
        return w.lower()
    if w.upper() in _PAROLINE:
        return w.lower()  # dal gestionale in maiuscolo: «LA PRIMA» → «La Prima», non «LA Prima»
    return w


_PAROLINE = {"LA", "LE", "IL", "LO", "GLI", "DI", "DA", "DEL", "DELLA", "CON", "PER", "BY", "THE", "OF", "AND", "ONE",
             "TOP", "PRO", "MAX", "ACE", "SKY", "GO"}


# ---------------------------------------------------------------- modello mai visto (24/12/2026)
# Richiesta dell'utente: un modello che Getvingo non conosce ancora si configura la prima volta che arriva dal file
# del gestionale, invece di lasciare fuori il veicolo. Si tengono le parole del nome e si tolgono anno e generazione:
# «Pandina III 2024 Cross» → Pandina (avanza «Cross», che va nell'allestimento), «Ka III» → Ka, «Cherokee V 2014» →
# Cherokee, «NV400 35 FWD E5 2014» → NV400, «Mini IV F54-F55-F56-F57» → Mini. Dal veicolo dopo è un modello noto.
_ROMANI = {"i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x"}
_ANNO = re.compile(r"^(19|20)\d{2}$")
_CODICI_TELAIO = re.compile(r"^[a-z]\d{2}(-[a-z]\d{2})+$", re.I)  # F54-F55-F56-F57


def modello_nuovo(testo, marca=""):
    """(modello scritto bene, parole che avanzano) per un modello che Getvingo non conosce. La marca ripetuta davanti
    si toglie («Omoda 5» di Omoda → 5); un numero dopo il nome resta se è una cifra sola («Deliver 9»), mentre dopo
    un nome con cifre o di più cifre è già allestimento («NV400 35»)."""
    parole = _parole(testo)
    if marca and len(parole) > 1 and chiave(parole[0]) == chiave(marca):
        parole = parole[1:]
    nome, resto, fermo = [], [], False
    for p in parole:
        k = p.lower().strip(".")
        generazione = k in _ROMANI or bool(_ANNO.match(k)) or bool(_CODICI_TELAIO.match(k))
        numero = k.isdigit() and (len(k) > 1 or any(c.isdigit() for c in "".join(nome)))
        # 24/12/2026 sera: dopo un nome con cifre, un'altra parola con cifre è già allestimento («Deliver 9 L3 H2»)
        numero = numero or (any(c.isdigit() for c in k) and any(c.isdigit() for c in "".join(nome)))
        if chiave(p) in _NUOVO_PAROLE and not nome:
            continue  # «NEW D9»
        if nome and _carburante_parola(p):  # «PANDINA HYBRID», «EDUCATO (ELETTRICO)»: il carburante non è il nome
            fermo = True
        if nome and (generazione or numero):
            fermo = True
        if generazione:
            continue
        (resto if fermo else nome).append(p)
    if not nome and marca:  # «Mini IV F54…» di Mini: senza la marca non resta niente, quindi il modello è la marca
        return modello_nuovo(testo)
    return formatta(accenti(" ".join(nome))), resto


# ---------------------------------------------------------------- linea comune dei colori (24/12/2026)
# Richiesta dell'utente: i colori di tutte le marche si scrivono con la stessa linea, comunque li scriva il
# gestionale: prima il colore di base in italiano, poi il nome del colore, poi la finitura, poi il tetto.
# «STONE GREY MATELLIC» → «Grigio Stone metallizzato», «NERO MET» → «Nero metallizzato», «ALPINE WHITE TETTO NERO» →
# «Bianco Alpine con tetto nero», «JAZZ BLUE PEARL COAT» → «Blu Jazz perla», «Vernice Blu Lancia» → «Blu Lancia».
# Senza un colore di base riconosciuto il nome resta com'è (solo finitura scritta per esteso e in fondo).
BASI_COLORE = {
    "bianco": "Bianco", "bianca": "Bianco", "white": "Bianco", "blanc": "Bianco", "weiss": "Bianco",
    "nero": "Nero", "nera": "Nero", "black": "Nero", "noir": "Nero", "schwarz": "Nero",
    "grigio": "Grigio", "grigia": "Grigio", "grey": "Grigio", "gray": "Grigio", "gris": "Grigio", "grau": "Grigio",
    "argento": "Argento", "silver": "Argento", "blu": "Blu", "blue": "Blu", "bleu": "Blu", "azzurro": "Azzurro",
    "rosso": "Rosso", "rossa": "Rosso", "red": "Rosso", "rouge": "Rosso", "verde": "Verde", "green": "Verde",
    "giallo": "Giallo", "yellow": "Giallo", "arancio": "Arancione", "arancione": "Arancione", "orange": "Arancione",
    "marrone": "Marrone", "brown": "Marrone", "beige": "Beige", "bronzo": "Bronzo", "bronze": "Bronzo",
    "oro": "Oro", "gold": "Oro", "viola": "Viola", "purple": "Viola", "bordeaux": "Bordeaux", "bordo": "Bordeaux",
    "avorio": "Avorio", "ivory": "Avorio",
}
FINITURE_COLORE = {
    "met": "metallizzato", "metal": "metallizzato", "metallic": "metallizzato", "metallizzato": "metallizzato",
    "metallizzata": "metallizzato", "metallizato": "metallizzato", "metalizzato": "metallizzato",
    "metallizzati": "metallizzato", "matellic": "metallizzato", "metalic": "metallizzato", "metallico": "metallizzato",
    "metallica": "metallizzato", "pastello": "pastello", "pastel": "pastello", "solid": "pastello",
    "perla": "perla", "pearl": "perla", "perlato": "perla", "perlata": "perla", "perlescente": "perla",
    "opaco": "opaco", "opaca": "opaco", "matt": "opaco", "matte": "opaco",
}
_RUMORE_COLORE = {"vernice", "colore", "col", "tinta", "carrozzeria", "bicolore"}
_PAROLINE_COLORE = {"di", "del", "della", "dello", "e", "la", "il", "lo", "de", "du", "of", "the"}


def _parola_colore(w):
    if w.lower() in _PAROLINE_COLORE:
        return w.lower()
    if "'" in w and len(w.split("'")[0]) == 1:  # «D'ITALIA» → «d'Italia»
        prima, dopo = w.split("'", 1)
        return prima.lower() + "'" + dopo[:1].upper() + dopo[1:].lower()
    if w.lower() in SIGLE:  # BMW Individual
        return w.upper()
    return "-".join(p[:1].upper() + p[1:].lower() for p in w.split("-"))


def _base_colore(w):
    k = chiave(w)
    if k in BASI_COLORE:
        return BASI_COLORE[k]
    if len(k) >= 7 and k[1:] in BASI_COLORE:  # una lettera in più davanti: «BARANCIONE», «GARANCIO»
        return BASI_COLORE[k[1:]]
    return None


def _un_colore(testo):
    t = " ".join((testo or "").split())
    t = re.sub(r"\bclear\s*-?\s*coat\b", " pastello ", t, flags=re.I)
    t = re.sub(r"\bpearl\s*-?\s*coat\b", " perla ", t, flags=re.I)
    # 24/12/2026 sera: tra parentesi resta solo la finitura («(Pastello)»), il resto si toglie («(ispirato a Luna
    # Rossa)»)
    def _parentesi(m):
        dentro = m[1]
        parole = dentro.split()
        tenute = [w for w in parole if chiave(w) in FINITURE_COLORE]
        if len(parole) == 1 and _base_colore(parole[0]):
            tenute = parole  # «(RED)»
        return " " + " ".join(tenute) + " "
    t = re.sub(r"\(([^)]*)\)", _parentesi, t)
    tetto = ""
    m = re.search(r"[\s-]*\b(?:con\s+)?(?:tetto|roof)\s+(in\s+vetro|panoramico|apribile|[a-zà-ü]+)", t, flags=re.I)
    if m:
        colore_tetto = _base_colore(m[1])
        tetto = "con tetto " + (colore_tetto or " ".join(m[1].split())).lower()
        t = t[:m.start()] + " " + t[m.end():]
        t = re.sub(r"\broof\b", " ", t, flags=re.I)
    parole = [w for w in re.split(r"\s+", t) if chiave(w) and chiave(w) not in _RUMORE_COLORE]
    if not any(_base_colore(w) for w in parole):  # senza colore di base l'ordine resta quello scritto
        pezzi = [FINITURE_COLORE.get(chiave(w)) or _parola_colore(w.strip(".,")) for w in parole]
        scritto = " ".join(pezzi + ([tetto] if tetto else []))
        return scritto[:1].upper() + scritto[1:]
    base, nome, finiture = None, [], []
    for w in parole:
        k = chiave(w)
        if k in FINITURE_COLORE:
            if FINITURE_COLORE[k] not in finiture:
                finiture.append(FINITURE_COLORE[k])
            continue
        if base is None and _base_colore(w):
            base = _base_colore(w)
            continue
        if base is not None and _base_colore(w) == base:
            continue  # «Blanc White»: lo stesso colore di base scritto due volte
        nome.append(w.strip(".,"))
    pezzi = ([base] if base else []) + [_parola_colore(w) for w in nome if w] + finiture + ([tetto] if tetto else [])
    scritto = " ".join(pezzi)
    return scritto[:1].upper() + scritto[1:]


def colore_comune(testo):
    """Il colore con la linea comune a tutte le marche (vedi sopra). Due colori con «/» restano due."""
    testo = " ".join((testo or "").split())
    if not testo:
        return testo
    testo = re.sub(r"\s*/\s*(?=(?:con\s+)?tetto\b)", " ", testo, flags=re.I)  # «Bianco / Tetto Nero» è un colore solo
    return " / ".join(x for x in (_un_colore(p) for p in testo.split("/")) if x)


# ---------------------------------------------------------------- dati del gestionale, quinto giro (24/12/2026 sera)
# Richieste dell'utente, valgono per i due file (nuovi e usati): parole doppie tolte e spazi tra le parole attaccate
# nelle descrizioni, colore senza il codice del costruttore, targa vuota se non ha il formato italiano, alimentazione
# letta dalla descrizione, marca ricavata dal modello («500» → Fiat). Quando un dato non è sicuro non si inventa:
# fatturate.py lo segna "da confermare" nell'anteprima.

# parole con maiuscole in mezzo che non vanno divise («MultiJet» non è «Multi Jet»)
_NON_DIVIDERE = {"multijet", "bluehdi", "puretech", "ecotsi", "ecoboost", "ecoblue", "twinair", "firefly", "skyactiv",
                 "etsi", "etfsi", "xdrive", "sdrive", "ehybrid", "etron", "powershift", "selfcharging", "twinpower",
                 "bluemotion", "proace", "crossback", "sportback", "sportstourer", "stepway", "turbojet", "mcpherson",
                 "airbump", "airflow", "mild", "hfline", "instyle", "intouch", "skyline", "superb", "gtline",
                 "jcw", "ecojet", "tjet", "mhybrid", "hybrid4", "mokka", "tgdi", "turbomax", "maxitrack"}
_NUOVO_PAROLE = {"nuova", "nuovo", "new", "nouvelle", "nouveau", "neue", "neuer"}
_GENERICI_MODELLO = {"van", "furgone", "furgoni", "cabinato", "cassonato", "pickup", "autocarro", "combi", "bus",
                     "minibus", "camion", "telaio", "chassis", "veicolo", "vettura", "auto", "lcv", "vu", "vc"}
_SINONIMI = {"ibrida": "hybrid", "ibrido": "hybrid", "hybrid": "hybrid",
             "elettrica": "elettrica", "elettrico": "elettrica", "electric": "elettrica"}
# parole tagliate a fine descrizione dal gestionale (la cella ha un numero massimo di caratteri)
_TAGLIATE = {"manua": "Manuale", "automa": "Automatico", "automat": "Automatico", "autom": "Automatico",
             "die": "Diesel", "dies": "Diesel", "diese": "Diesel", "benz": "Benzina", "benzi": "Benzina",
             "benzin": "Benzina", "hybri": "Hybrid", "ehybri": "e-Hybrid", "elettri": "Elettrica"}
_ACCENTI = {"a": "à", "e": "è", "i": "ì", "o": "ò", "u": "ù", "A": "À", "E": "È", "I": "Ì", "O": "Ò", "U": "Ù"}


def accenti(testo):
    """«DOBLO'» → «DOBLÒ», «PERCHE'» → «PERCHÈ»: l'apostrofo dopo una vocale a fine parola è un accento."""
    return re.sub(r"([AEIOUaeiou])'(?=\s|$|[),;/])", lambda m: _ACCENTI[m[1]], testo or "")


def _dividi_attaccate(w):
    """Una parola scritta attaccata alla successiva diventa due (o più): «Icon1.2» → «Icon 1.2», «LastratoL2h2» →
    «Lastrato L2h2», «Hybrid110cv» → «Hybrid 110cv», «DoblòVan» → «Doblò Van», «1.2110» → «1.2 110»."""
    if chiave(w) in _NON_DIVIDERE:
        return [w]
    t = w
    t = re.sub(r"(?i)^(plug-?in)(?=[A-Za-z])", r"\1 ", t)                                   # Plug-InAltitude
    t = re.sub(r"(?<=[^\W\d_]{3})(?=\d[.,]\d(?!\d{3,}))", " ", t)                          # Icon1.2, Summit1.2
    t = re.sub(r"(?<=[^\W\d_]{3})(?=\d{2,3}(?:cv|kw|hp)\b)", " ", t, flags=re.I)           # Hybrid110cv
    t = re.sub(r"(?<=[^\W\d_]{3})(?=[LH]\d)", " ", t)                                      # LastratoL2h2
    t = re.sub(r"^(\d[.,]\d)(\d{2,3}(?:cv)?)$", r"\1 \2", t, flags=re.I)                   # 1.2110, 1.2145cv
    t = re.sub(r"(?<=\d[.,]\d)(?=[^\W\d_]{3,})", " ", t)                                      # 1.0TSI, 1.0HYBRID
    # una minuscola seguita da una parola con l'iniziale maiuscola: «AvengerSummit», «EdizioneLuna»
    t = re.sub(r"(?<=[^\W\d_]{3})(?<=[a-zà-ÿ])(?=[A-ZÀ-Þ][a-zà-ÿ]{2})", " ", t)
    return t.split()


def descrizione_pulita(testo, marca="", modello=""):
    """La descrizione del veicolo del gestionale prima dell'allestimento in ordine fisso: spazi tra le parole
    attaccate, senza marca, modello, «Nuova»/«New», anni e parole ripetute, con l'ultima parola tagliata
    completata. «Nuova Avenger E-Hybrid Nuova Jeep Avenger Summit 1.2 110cv Dct E-Hybri» → «E-Hybrid Summit 1.2
    110cv Dct»."""
    testo = accenti(" ".join((testo or "").split()))
    testo = re.sub(r"\(\s*0\s*mm\s*\)|\b0mm\b", " ", testo, flags=re.I)  # «Version 0mm» del gestionale
    testo = re.sub(r"\b(?:19|20)\d{2}\s*/\s*(?:19|20)\d{2}\b", " ", testo)  # «2025/2026»
    pezzi = []
    for w in re.split(r"\s+|(?<=\w)/(?=[A-Za-z])", testo):
        w = w.strip(" -·")
        if w:
            pezzi += _dividi_attaccate(w)
    # ultima parola tagliata dal gestionale
    if pezzi:
        ultima = pezzi[-1]
        m = re.fullmatch(r"(\d{2,3})c", ultima, flags=re.I)
        if m:
            pezzi[-1] = m[1] + "cv"
        elif ultima.count("(") > ultima.count(")"):
            pezzi.pop()
        elif chiave(ultima) in _TAGLIATE and len(pezzi) > 1:
            pezzi[-1] = _TAGLIATE[chiave(ultima)]
    # marca e modello ovunque (anche più parole: «Grande Panda»), «Nuova», anni, «Version Jlx», «Stock»
    nomi = [n for n in {chiave(marca), chiave(modello), chiave(accenti(modello))} if n]
    # 24/12/2026 sera: marca o modello attaccati alla parola dopo («POLOPOLO», «TIGUANLIFE», «PANDA1.0HYBRID»)
    staccati = []
    for w in pezzi:
        k = chiave(w)
        for n in sorted(nomi, key=len, reverse=True):
            if len(n) >= 3 and k.startswith(n) and len(k) - len(n) >= 2 and w[:len(n)].isalnum() \
                    and chiave(w[:len(n)]) == n and chiave(w) not in _NON_DIVIDERE \
                    and (w.isupper() or not w[len(n)].islower()):
                staccati += [w[:len(n)]] + _dividi_attaccate(w[len(n):])
                break
        else:
            staccati.append(w)
    pezzi = staccati
    uscita, i = [], 0
    while i < len(pezzi):
        tolto = False
        for lung in (3, 2, 1):
            if i + lung <= len(pezzi) and chiave("".join(pezzi[i:i + lung])) in nomi:
                i += lung
                tolto = True
                break
        if tolto:
            continue
        w = pezzi[i]
        k = chiave(w)
        if k in _NUOVO_PAROLE or _ANNO.match(k) or k in ("stock", "version"):
            i += 1
            continue
        if k in ("version", "versione") and i + 1 < len(pezzi) and len(chiave(pezzi[i + 1])) <= 3:
            i += 2  # «Version Jlx»: codice interno del gestionale
            continue
        uscita.append(w)
        i += 1
    # parole ripetute (anche Ibrida/Hybrid, Elettrica/Electric): resta la prima
    visti, finale = set(), []
    for w in uscita:
        k = chiave(w)
        k = _SINONIMI.get(k, k)
        if k in visti:
            continue
        visti.add(k)
        finale.append(w)
    return " ".join(finale)


def senza_carburante(parole):
    """(parole che restano, parole del carburante) dalle parole avanzate dal Modello: «Grande Panda Hybrid» di una
    versione a benzina non deve dare «Hybrid» nell'allestimento; il carburante serve solo per l'alimentazione."""
    resto, carburante = [], []
    for p in parole or []:
        (carburante if _carburante_parola(p) else resto).append(p)
    return resto, carburante


def _carburante_parola(p):
    k = chiave(p)
    return bool(k) and (k in _CARBURANTI or k.endswith("kwh") and k[:-3].replace(".", "").isdigit())


_CARBURANTI = {
    "hybrid": "ibrida", "ibrida": "ibrida", "ibrido": "ibrida", "hev": "ibrida", "mhev": "ibrida", "fhev": "ibrida",
    "ehybrid": "ibrida", "mhybrid": "ibrida", "selfcharging": "ibrida", "hybrid4": "plugin",
    "phev": "plugin", "plugin": "plugin", "pluginhybrid": "plugin",
    "bev": "elettrica", "elettrica": "elettrica", "elettrico": "elettrica", "electric": "elettrica", "ev": "elettrica",
    "diesel": "diesel", "gasolio": "diesel", "multijet": "diesel", "mjet": "diesel", "bluehdi": "diesel",
    "hdi": "diesel", "tdi": "diesel", "crdi": "diesel", "dci": "diesel", "jtd": "diesel", "jtdm": "diesel",
    "ecoblue": "diesel", "d4d": "diesel",
    "benzina": "benzina", "petrol": "benzina", "gasoline": "benzina",
    "gpl": "gpl", "lpg": "gpl", "bifuel": "gpl", "metano": "metano", "cng": "metano",
}


def alimentazione_dal_testo(testo):
    """L'alimentazione scritta nella descrizione, o "" se non dice niente; None se dice due cose che non vanno
    insieme (es. diesel e benzina). Ibrida = hybrid, ibrida, mhev, hev, phev; bev = elettrica; diesel e i motori
    diesel (MultiJet, BlueHDi, TDI…); benzina."""
    t = accenti(testo or "")
    t = re.sub(r"(?i)plug[\s-]*in", " plugin ", t)
    tipi = set()
    for w in re.split(r"[\s/()\[\],;+·-]+", t):
        if _carburante_parola(w):
            k = chiave(w)
            tipi.add("elettrica" if k.endswith("kwh") else _CARBURANTI[k])
    if not tipi:
        return ""
    if "plugin" in tipi:
        tipi.discard("elettrica")  # «Plug-in Hybrid … 12kWh»
        tipi.discard("ibrida")
        return "Ibrida plug-in" if tipi <= {"plugin", "benzina"} else None
    if "ibrida" in tipi:
        tipi.discard("ibrida")
        if not tipi or tipi == {"benzina"}:
            return "Ibrida benzina"
        return "Ibrida diesel" if tipi == {"diesel"} else None
    if len(tipi) > 1:
        return None
    return {"elettrica": "Elettrica", "diesel": "Diesel", "benzina": "Benzina", "gpl": "GPL",
            "metano": "Metano"}[tipi.pop()]


def alimentazione_unita(colonna, descrizione, modello="", commerciale=False):
    """(alimentazione, None) se è sicura, oppure ("", [scelte possibili]) se colonna e descrizione non vanno
    d'accordo. La descrizione precisa la colonna (colonna Benzina + «Hybrid» = Ibrida benzina), il Modello vale
    solo se la descrizione non dice niente, i furgoni senza indicazioni sono diesel."""
    dal_testo = alimentazione_dal_testo(descrizione)
    if dal_testo == "" and modello and not colonna:  # il Modello solo se colonna e descrizione non dicono niente
        dal_testo = alimentazione_dal_testo(modello) or ""
    if dal_testo is None:
        return "", [x for x in (colonna,) if x]
    if colonna and dal_testo and colonna != dal_testo:
        coppie = {("Benzina", "Ibrida benzina"): "Ibrida benzina", ("Diesel", "Ibrida diesel"): "Ibrida diesel",
                  ("Diesel", "Ibrida benzina"): "Ibrida diesel", ("Benzina", "Ibrida plug-in"): "Ibrida plug-in",
                  ("Ibrida benzina", "Ibrida plug-in"): "Ibrida plug-in", ("Ibrida benzina", "Benzina"): "Ibrida benzina",
                  ("Ibrida plug-in", "Ibrida benzina"): "Ibrida plug-in", ("Ibrida diesel", "Diesel"): "Ibrida diesel",
                  ("Ibrida plug-in", "Benzina"): "Ibrida plug-in", ("Ibrida diesel", "Ibrida benzina"): "Ibrida diesel"}
        if (colonna, dal_testo) in coppie:
            return coppie[(colonna, dal_testo)], None
        return "", [colonna, dal_testo]
    scelta = colonna or dal_testo
    if not scelta and commerciale:
        return "Diesel", None  # richiesta dell'utente: i furgoni, se non è indicato diversamente, sono diesel
    return scelta or "", None


# targhe italiane: AA000AA dal 1994; prima la sigla della provincia con 6 cifre o lettere (TV 123456, PN 062360)
_PROVINCE = set(("AG AL AN AO AP AQ AR AT AV BA BG BI BL BN BO BR BS BT BZ CA CB CE CH CL CN CO CR CS CT CZ EN FC FE "
                 "FG FI FM FO FR GE GO GR IM IS KR LC LE LI LO LT LU MB MC ME MI MN MO MS MT NA NO NU OR PA PC PD PE "
                 "PG PI PN PO PR PS PT PU PV PZ RA RC RE RG RI RM RN RO SA SI SO SP SR SS SU SV TA TE TN TO TP TR TS "
                 "TV UD VA VB VC VE VI VR VT VV ROMA").split())


def targa_italiana(testo):
    """La targa scritta pulita se ha il formato italiano, altrimenti "" (richiesta dell'utente: se ci sono caratteri
    che non rispettano il formato non si scrive niente). Spazi e trattini si tolgono."""
    t = re.sub(r"[\s\-.]", "", (testo or "").upper())
    if not t:
        return ""
    if re.fullmatch(r"[A-HJ-NPR-TV-Z]{2}\d{3}[A-HJ-NPR-TV-Z]{2}", t):  # dal 1994 (niente I, O, Q, U)
        return t
    m = re.fullmatch(r"(ROMA|[A-Z]{2})([0-9A-Z]{6})", t)  # prima del 1994: provincia + 6 tra cifre e lettere
    if m and m[1] in _PROVINCE and sum(c.isdigit() for c in m[2]) >= 4:
        return t
    return ""


def codice_e_colore(testo):
    """(codice del costruttore, nome del colore) da come lo scrive il gestionale: «549 - BIANCO PASTELLO» → ("549",
    "BIANCO PASTELLO"); «411 - 411» → ("411", ""); «BLU - RAW DENIM METALLIC» → ("", "BLU RAW DENIM METALLIC");
    «BIANCO - BIANCO» → ("", "BIANCO"); «533 - (Descr. colore carrozzeria: 533)» → ("533", "")."""
    t = " ".join((testo or "").split())
    m = re.match(r"^(.+?)\s+-\s+(.*)$", t)
    if not m:
        if re.fullmatch(r"[-\s]*", t):
            return "", ""
        m2 = re.match(r"^(\d{2,4})\s+(\D.*)$", t)  # «549 BIANCO PASTELLO»
        if m2:
            return m2[1], m2[2]
        if " " not in t and _CODICE_COLORE.match(t.upper()):  # «314», «P0PR»: solo il codice
            return t.upper(), ""
        return "", t
    sx, dx = m[1].strip(), m[2].strip()
    sx_colore = not any(c.isdigit() for c in sx) and any(_base_colore(w) for w in sx.split())
    segnaposto = (not chiave(dx) or chiave(dx) == chiave(sx) or re.search(r"descr\.?\s*colore", dx, re.I)
                  or re.fullmatch(r"[-\s.]*", dx))
    if segnaposto:
        return ("", sx) if sx_colore else (sx, "")
    if sx_colore:
        return ("", f"{sx} {dx}") if not any(_base_colore(w) for w in re.split(r"[\s-]+", dx)) else ("", dx)
    return sx, dx


_CODICE_COLORE = re.compile(r"^(?:\d{2,4}|(?=.*\d)(?=.*[A-Z])[A-Z0-9]+)$")  # 549, P0PR, B0NBLANC


def colore_senza_codici(testo):
    """Il colore già scritto senza i codici rimasti in mezzo («Bianco 549 pastello» → «Bianco pastello»)."""
    parole = (testo or "").split()
    tenute = [w for w in parole if not _CODICE_COLORE.match(w.upper().strip(".,()"))]
    return " ".join(tenute) if tenute else (testo or "")


def marca_da_modello(testo):
    """La marca di un modello che ne ha una sola («500» → Fiat, «Avenger» → Jeep), o "" se non si sa o se più
    marche hanno quel nome."""
    from .models import Veicolo, db
    noti = {}
    for ma, elenco in MODELLI_BASE.items():
        for mo in elenco.split(", "):
            noti.setdefault(chiave(mo), set()).add(ma)
    for km, modelli in catalogo()["modelli"].items():
        ma = catalogo()["marche"].get(km, km)
        for kmo in modelli:
            noti.setdefault(kmo, set()).add(ma)
    with db.session.no_autoflush:
        q = (db.session.query(Veicolo.marca, Veicolo.modello).filter(Veicolo.modello != "", Veicolo.marca != "")
             .execution_options(tutte_le_organizzazioni=True).distinct())
        for ma, mo in q:
            if marca_base(ma):
                noti.setdefault(chiave(mo), set()).add(marca_base(ma))
    unici = {k: next(iter(v)) for k, v in noti.items() if len({chiave(x) for x in v}) == 1}
    nome, _ = _miglior_nome(accenti(testo), {k: k for k in unici})
    return unici[nome] if nome else ""


def marca_codice(testo):
    """True se nella colonna Marca c'è un codice del gestionale («00», «57», «2793», «FA») invece del nome."""
    t = (testo or "").strip()
    if not t:
        return False
    if marca_base(t):
        return False
    return not re.search(r"[A-Za-z]{3}", t)


def modello_generico(testo):
    """True se nel Modello c'è solo il tipo di carrozzeria («VAN», «FURGONE»): il modello vero non si sa."""
    parole = [chiave(p) for p in _parole(testo)]
    return bool(parole) and all(p in _GENERICI_MODELLO for p in parole)


def colore_senza_codici_o_vuoto(testo):
    """Come colore_senza_codici, ma "" se nel testo ci sono solo codici («B0MP0B B0NBLANC ICYB» resta "": ICYB?)."""
    parole = (testo or "").split()
    tenute = [w for w in parole if not _CODICE_COLORE.match(w.upper().strip(".,()"))]
    if not tenute or (len(tenute) < len(parole) and not any(_base_colore(w) or len(chiave(w)) >= 5 for w in tenute)):
        return ""
    return " ".join(tenute)
