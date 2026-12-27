"""Veicoli fatturati da file Excel (21/12/2026, richiesta dell'utente; 22/12/2026: due file, uno dei veicoli nuovi
e uno degli usati e importati insieme, e la sede si legge dal file: niente più periodo né sede da scegliere).

Il dealer carica l'Excel (o CSV) con i veicoli fatturati in un periodo; Getvingo li mette in Veicoli in stock nella
sede scelta compilando da solo i dati decisi per l'ingresso in stock: telaio, marca, modello, versione, anno,
alimentazione, colore, tipo, nuova/usata/importata, km e targa. Ciò che manca nel file si prende dal VIN
(`vin.completa`, mai dati inventati) e si scrive come le altre auto (`uniforma.auto`, catalogo compreso).

Due passi: `leggi` + `prepara` danno l'anteprima riga per riga senza toccare il database; `applica` salva.
Le righe lette restano tra i due passi in instance/import-fatturate (mai nel cookie: un file ha centinaia di righe).
L'adesivo NFC si abbina dopo, col primo tocco o da "Nuovo veicolo": l'anagrafica è già compilata.
"""
import csv
import io
import json
import os
import re
import secrets
import time
import unicodedata
from collections import Counter
from datetime import date, timedelta

from flask import current_app, g

from . import uniforma
from . import vin as vin_mod
from .models import Organizzazione, Veicolo, adesso, db

# intestazioni riconosciute (confrontate con uniforma.chiave: minuscolo, senza spazi, punti e accenti)
COLONNE = {
    "vin": ("vin", "telaio", "numerotelaio", "ntelaio", "nrtelaio", "codicetelaio", "chassis", "vincode", "matricola"),
    # 24/12/2026: nel file dei nuovi «Marca» e «Modello» sono codici del gestionale (00, 290): i nomi veri stanno in
    # «Descrizione Marca» e «Descrizione Modello», che vengono prima
    "marca": ("descrizionemarca", "desmarca", "descrmarca", "marca", "brand", "marchio", "costruttore", "make", "casa"),
    "modello": ("descrizionemodello", "desmodello", "descrmodello", "modello", "model"),
    # 23/12/2026, scelta dell'utente: l'allestimento è la "Descrizione Veicolo" del gestionale (la "Versione" è un codice)
    "versione": ("descrizioneveicolo", "allestimento", "descrizioneversione", "desversione", "versione", "version",
                 "variante", "trim", "descrizione"),
    "colore": ("colore", "coloreesterno", "colore esterno", "color", "colour", "tinta", "vernice"),
    "anno": ("anno", "annomodello", "modelyear", "my", "annodimodello"),
    "alimentazione": ("alimentazione", "carburante", "fuel", "combustibile"),
    "condizione": ("condizione", "nuovousato", "nu", "statoveicolo", "nuovooussato", "tipovendita", "provenienza",
                   "origine", "importato"),
    "tipologia": ("tipologia", "tipo", "tipoveicolo", "categoria"),
    "km": ("km", "chilometri", "chilometraggio", "kmpercorsi", "percorrenza"),
    "targa": ("targa", "plate", "numerotarga"),
    "data": ("datafattura", "datadocumento", "datadoc", "datafatt", "dataemissione", "data"),
    "sede": ("descrubicazione", "descrizioneubicazione", "sede", "ubicazione", "sedeubicazione", "deposito", "piazzale", "magazzino", "filiale", "luogo",
             "dove", "dovesitrova", "posizione", "location"),
    # 23/12/2026: Status (in stock / viaggiante), Tipo Ritiro (rottamazione = non entra), Data Immatr.
    "status": ("status", "statostock", "disponibilita"),
    "ritiro": ("tiporitiro",),
    "immatricolazione": ("dataimmatr", "dataimmatricolazione", "dataprimaimmatricolazione", "primaimmatricolazione",
                         "immatricolazione", "dataimm"),
    # 24/12/2026: potenza e cilindrata in colonne a parte (servono all'allestimento in ordine fisso)
    "cv": ("cv", "cavalli", "potenzacv", "potenza", "hp", "potenzafiscale"),
    "kw": ("kw", "potenzakw", "kilowatt"),
    "cilindrata": ("cilindrata", "cc", "cilindratacc", "cm3"),
    # 24/12/2026, richieste dell'utente: Linea (normale = nuovo, km 0 o demo = Km 0) e Data ritiro (= in stock dal)
    # 24/12/2026: nel file dei nuovi «Linea» è un codice (00, 01): il testo sta in «Descr. Linea» (NORMALE, Prodotto KM0)
    "linea": ("descrlinea", "descrizionelinea", "deslinea", "linea", "lineaveicolo", "tipolinea", "lineavendita"),
    "ritirato_il": ("dataritiro", "dataentrata", "dataingresso", "dataarrivo"),
    # 27/12/2026: giorno in cui un veicolo in arrivo dovrebbe essere in piazzale (in_arrivo.py)
    "arrivo_previsto": ("dataprevistaarrivo", "dataarrivoprevista", "dataarrivoprevisto", "arrivoprevisto",
                        "dataprevistaconsegna", "dataconsegnaprevista", "eta"),
    "fattura": ("numerofattura", "nfattura", "nrfattura", "fattura", "numerodocumento", "ndocumento", "ndoc"),
}
# 23/12/2026: niente anno tra gli obbligatori (il gestionale non ha l'anno modello: si prende dalla data di
# immatricolazione quando c'è)
OBBLIGATORI = (("marca", "marca"), ("modello", "modello"), ("versione", "versione"),
               ("alimentazione", "alimentazione"), ("colore", "colore"))
TELAIO_MINIMO = 11  # sotto, nella cella non c'è un telaio (vuota, «-», un codice interno): la riga non compare
MAX_RIGHE = 2000
MAX_BYTE = 10 * 1024 * 1024
DURATA_S = 6 * 3600  # l'anteprima vale 6 ore, poi il file si ricarica


class FileNonValido(ValueError):
    pass


def _chiave(testo):
    t = unicodedata.normalize("NFKD", (testo or "").lower())
    return "".join(c for c in t if c.isalnum())


def _righe(nome, dati):
    try:
        return uniforma.righe_foglio(nome, dati)
    except Exception:  # noqa: BLE001 - file rovinato o non Excel
        raise FileNonValido("Non riesco a leggere il file Excel: controlla che sia un .xlsx o un .xls non protetto da password.")


def leggi(nome, dati):
    """Righe del file come dizionari {campo: testo, "_n": numero di riga nel file}.
    L'intestazione si cerca nelle prime 10 righe (spesso sopra c'è il titolo dell'export)."""
    if not dati:
        raise FileNonValido("Il file è vuoto.")
    if len(dati) > MAX_BYTE:
        raise FileNonValido("Il file è troppo grande (massimo 10 MB).")
    righe = [[(x or "").strip() for x in r] for r in _righe(nome, dati)]
    for i, r in enumerate(righe[:10]):
        testa = [_chiave(x) for x in r]
        pos = {}
        for campo, alias in COLONNE.items():
            alias = [_chiave(a) for a in alias]
            # prima il nome più preciso (es. "data fattura" prima di "data")
            for a in alias:
                if a in testa and campo not in pos and testa.index(a) not in pos.values():
                    pos[campo] = testa.index(a)
                    break
        if "vin" in pos:
            break
    else:
        raise FileNonValido("Non trovo la colonna del telaio: serve un'intestazione come «VIN» o «Telaio».")
    uscita = []
    for n, r in enumerate(righe[i + 1:], start=i + 2):
        if not any(r):
            continue
        riga = {campo: " ".join(r[p].split()) if p < len(r) else "" for campo, p in pos.items()}
        riga["_n"] = n
        uscita.append(riga)
    if len(uscita) > MAX_RIGHE:
        raise FileNonValido(f"Il file ha {len(uscita)} righe: al massimo {MAX_RIGHE} per volta.")
    return uscita, sorted(pos)


def data_di(testo):
    """Data della fattura: 31/12/2026, 31-12-26, 2026-12-31 o il numero di serie di Excel (46022)."""
    t = (testo or "").strip()
    if not t:
        return None
    if re.fullmatch(r"\d{5}(\.\d+)?", t):  # data salvata come numero da Excel (giorni dal 30/12/1899)
        return date(1899, 12, 30) + timedelta(days=int(float(t)))
    m = re.match(r"(\d{4})-(\d{1,2})-(\d{1,2})", t)
    try:
        if m:
            return date(int(m[1]), int(m[2]), int(m[3]))
        m = re.match(r"(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{2,4})", t)
        if m:
            anno = int(m[3]) + (2000 if len(m[3]) == 2 else 0)
            return date(anno, int(m[2]), int(m[1]))
    except ValueError:
        return None
    return None


def alimentazione_di(testo):
    """Alimentazione come sul libretto, da come la scrive il gestionale (gasolio, PHEV, mild hybrid diesel…)."""
    t = _chiave(testo)
    if not t:
        return ""
    for a in Veicolo.ALIMENTAZIONI:
        if t == _chiave(a):
            return a
    if "plugin" in t or "phev" in t:
        return "Ibrida plug-in"
    if "ibrid" in t or "hybrid" in t or t in ("hev", "mhev", "fhev"):
        return "Ibrida diesel" if ("diesel" in t or "gasolio" in t) else "Ibrida benzina"
    if "elettr" in t or t in ("bev", "ev", "electric"):
        return "Elettrica"
    if "gasolio" in t or "diesel" in t or t in ("d", "tdi"):
        return "Diesel"
    if "benzin" in t or t in ("b", "petrol", "gasoline"):
        return "Benzina"
    if "gpl" in t or "lpg" in t:
        return "GPL"
    if "metano" in t or "cng" in t:
        return "Metano"
    if "idrogeno" in t or "hydrogen" in t:
        return "Idrogeno"
    return ""


def condizione_di(testo):
    t = _chiave(testo)
    if t in ("nuovo", "nuova", "n", "new", "nuove", "nuovi"):
        return "nuovo"
    if t in ("usato", "usata", "u", "used", "usate", "usati"):
        return "usato"
    if t in ("importato", "importata", "import", "i", "importazione", "estero", "importati", "si", "sì"):
        return "importato"
    return ""


def km0_di(testo):
    """24/12/2026, richiesta dell'utente: la colonna Linea dice se il veicolo nuovo è un Km 0 (anche «demo»)."""
    t = _chiave(testo)
    # 24/12/2026: anche «Prodotto KM0», «Prodotto DEMO», «Prodotto Demo Aggiuntiva» del file dei nuovi
    return bool(t) and ("km0" in t or "kmzero" in t or "chilometrizero" in t or "demo" in t or "dimostrativ" in t)


# 24/12/2026, richiesta dell'utente: moto e bici non entrano mai (Getvingo è per auto e veicoli commerciali)
_TIPI_MOTO = ("moto", "motociclo", "motocicli", "motoveicolo", "ciclomotore", "scooter", "quad", "bici", "bicicletta",
              "biciclette", "ebike", "monopattino", "motorbike", "motorcycle")
MARCHE_MOTO = {"ducati", "aprilia", "motoguzzi", "mvagusta", "harleydavidson", "kawasaki", "ktm", "benelli", "vespa",
               "husqvarna", "royalenfield", "triumphmotorcycles", "betamotor", "malaguti", "fantic", "sym", "kymco",
               "zontes", "voge", "cfmoto", "bimota", "moto morini", "swm", "gasgas", "yamaha"}


def moto_o_bici(r, vin=""):
    t = _chiave(r.get("tipologia"))
    if t and any(t.startswith(_chiave(x)) for x in _TIPI_MOTO):
        return True
    if _chiave(r.get("marca")) in {_chiave(m) for m in MARCHE_MOTO}:
        return True
    return bool(vin) and vin_mod.decodifica(vin).get("tipologia") == "moto"


def tipologia_di(testo):
    t = _chiave(testo)
    if not t:
        return ""
    if t.startswith("comm") or t.startswith("autocarr") or t in ("n1", "furgone", "veicolocommerciale", "vc", "lcv"):
        return "commerciale"
    if t in ("vettura", "auto", "autovettura", "m1", "vt"):
        return "vettura"
    return ""


def anno_di(testo):
    m = re.search(r"(19|20)\d{2}", testo or "")
    a = int(m[0]) if m else None
    return a if a and 1950 <= a <= adesso().year + 1 else None


def km_di(testo):
    cifre = "".join(ch for ch in (testo or "").split(",")[0] if ch.isdigit())
    return int(cifre) if cifre and int(cifre) <= Veicolo.KM_MASSIMI else None


FILE_TIPI = {"nuovi": "Veicoli nuovi", "usati": "Usati e importati"}


def condizione_del_file(r):
    """Nel file dei nuovi sono tutti nuovi; in quello degli usati usati, tranne le righe che dicono importato."""
    if r.get("_file") == "nuovi":
        return "nuovo"
    return "importato" if condizione_di(r.get("condizione")) == "importato" else "usato"


def _nome_sede(s):
    return _chiave(s.nome)


def sede_di(testo, sedi):
    """La sede scritta nel file tra le sedi e i piazzali del dealer: nome uguale, poi il comune, poi un nome
    che contiene l'altro (solo se è uno solo)."""
    k = _chiave(testo)
    if not k:
        return None
    for s in sedi:
        if _nome_sede(s) == k:
            return s
    per_comune = [s for s in sedi if s.comune and _chiave(s.comune.split("(")[0]) == k]
    if len(per_comune) == 1:
        return per_comune[0]
    simili = [s for s in sedi if k in _nome_sede(s) or (_nome_sede(s) and _nome_sede(s) in k)]
    return simili[0] if len(simili) == 1 else None


_ABBREVIAZIONI = ((r"\bv\.?\s?le\b", "viale"), (r"\bp\.?\s?(zz|z)a\b", "piazza"), (r"\bc\.?\s?so\b", "corso"),
                  (r"\bl\.?\s?go\b", "largo"), (r"\bstr\.", "strada"), (r"\bloc\.", "localita"),
                  (r"\bv\.\s", "via "), (r"\bn\s?[.°º]\s?", " "), (r"\bcivico\b", " "))


def _parole_indirizzo(testo):
    """L'indirizzo come parole minuscole senza accenti né punteggiatura, con le abbreviazioni sciolte:
    «V.le Italia, 140 - 31020» → «viale italia 140 31020»."""
    t = "".join(c for c in unicodedata.normalize("NFKD", (testo or "").lower()) if not unicodedata.combining(c))
    for cerca, metti in _ABBREVIAZIONI:
        t = re.sub(cerca, metti, t)
    return " ".join(re.sub(r"[^a-z0-9]+", " ", t).split())


def piazzale_da_indirizzo(testo, sedi):
    """24/12/2026, richiesta dell'utente: l'ubicazione del file è l'indirizzo di un piazzale («Via Roma 140», anche
    con CAP e comune, «V.le» per «Viale»…) → il piazzale. Serve il civico, perché «Via Roma» da sola non basta;
    si confrontano parole intere, così «Via Roma 14» non è «Via Roma 140»."""
    k = f" {_parole_indirizzo(testo)} "
    if not any(c.isdigit() for c in k):
        return None
    trovati = []
    for s in sedi:
        if not s.e_piazzale or not s.indirizzo:
            continue
        ki = _parole_indirizzo(s.indirizzo)
        if len(ki) >= 6 and any(c.isdigit() for c in ki) and f" {ki} " in k:
            trovati.append((len(ki), s))
    return max(trovati, key=lambda x: x[0])[1] if trovati else None


def chiave_ubicazione(testo):
    """La stessa ubicazione scritta in modi diversi vale una scelta sola nell'anteprima."""
    return _chiave(testo) or "senza"


def viaggiante(r):
    """23/12/2026, scelte dell'utente: lo Status del gestionale dice se il veicolo è in stock o viaggiante; senza la
    colonna Status, nel file dei nuovi un veicolo senza ubicazione è ancora in viaggio dal costruttore."""
    stato = _chiave(r.get("status"))
    if stato:
        from . import in_arrivo  # 27/12/2026: "assegnato" = dalla casa madre al dealer, non ancora arrivato (Beta)
        return ("viagg" in stato or "transit" in stato or "inarrivo" in stato
                or ("assegnat" in stato and in_arrivo.accesa()))
    return r.get("_file") == "nuovi" and not (r.get("sede") or "").strip()


def gruppo_dubbio(d, r, dati):
    """Il nome del dato da confermare, uguale per tutti i veicoli che pongono lo stesso dubbio."""
    k = uniforma.chiave
    if d["campo"] == "colore":
        parti = (r.get("marca"), r.get("modello"), d.get("codice"))
    elif d["campo"] == "alimentazione":
        parti = (r.get("marca"), r.get("modello"), r.get("versione"), r.get("alimentazione"))
    elif d["campo"] == "modello":
        parti = (dati.get("marca"), r.get("modello"))
    else:
        parti = (r.get("modello"), r.get("versione"))
    return d["campo"] + "__" + "_".join(k(x)[:40] for x in parti)


def dubbi_raggruppati(voci):
    """[{campo, nota, opzioni, valore, confermato, gruppo, veicoli: [voce]}] per il riquadro «Da confermare»."""
    gruppi = {}
    for v in voci:
        if v.get("esito") not in ("entra", "scegli"):
            continue
        for d in v.get("dubbi") or []:
            g_ = gruppi.setdefault(d["gruppo"], dict(d, veicoli=[], opzioni=[]))
            g_["veicoli"].append(v)
            g_["opzioni"] += [o for o in d.get("opzioni") or [] if o and o not in g_["opzioni"]]
    ordine = {"marca": 0, "modello": 1, "alimentazione": 2, "colore": 3}
    return sorted(gruppi.values(), key=lambda x: (x.get("confermato", False), ordine.get(x["campo"], 9),
                                                  -len(x["veicoli"])))


class ColoriDaiCodici:
    """24/12/2026 sera, richiesta dell'utente: dal codice colore del costruttore al nome del colore. Si guardano gli
    altri veicoli dello stesso modello col medesimo codice, poi della stessa marca (righe dei file caricati e
    codici già imparati dalle importazioni di prima, Organizzazione.impostazioni → "codici_colore"). Un nome solo =
    sicuro; nomi diversi o nessuno = da confermare nell'anteprima."""

    def __init__(self, righe):
        self.modello, self.marca = {}, {}
        for r in righe:
            codice, nome = uniforma.codice_e_colore(r.get("colore"))
            nome = uniforma.colore_senza_codici_o_vuoto(nome)
            if codice and nome:
                nome = uniforma.colore_comune(nome)
                km, kmo = uniforma.chiave(r.get("marca")), chiave_modello(r.get("modello"))
                self.modello.setdefault((km, kmo, codice), Counter())[nome] += 1
                self.marca.setdefault((km, codice), Counter())[nome] += 1
        self.imparati = codici_colore()

    @staticmethod
    def _uno(conta):
        if not conta:
            return None, []
        nomi = [n for n, _ in conta.most_common()]
        if len(nomi) == 1:
            return nomi[0], []
        return None, nomi[:5]

    def nome(self, r, marca, codice):
        km, kmo = uniforma.chiave(r.get("marca")), chiave_modello(r.get("modello"))
        nome, opzioni = self._uno(self.modello.get((km, kmo, codice)))
        if nome or opzioni:
            return nome, opzioni
        nome, opzioni = self._uno(self.marca.get((km, codice)))
        if nome or opzioni:
            return nome, opzioni
        noto = self.imparati.get(uniforma.chiave(marca), {}).get(codice)
        return (noto, []) if noto else (None, [])


def codici_colore():
    """{chiave della marca: {codice: nome del colore}} imparati dalle importazioni della concessionaria."""
    org = db.session.get(Organizzazione, g.org_id) if g.get("org_id") else None
    try:
        return json.loads(org.impostazioni or "{}").get("codici_colore", {}) if org else {}
    except ValueError:
        return {}


def impara_codici_colore(voci):
    """Dopo l'importazione: i codici colore con il loro nome (uno solo per marca e codice) restano per le prossime."""
    org = db.session.get(Organizzazione, g.org_id) if g.get("org_id") else None
    if org is None:
        return
    try:
        imp = json.loads(org.impostazioni or "{}")
    except ValueError:
        imp = {}
    tabella = imp.setdefault("codici_colore", {})
    nuovi = 0
    for voce in voci:
        cc = voce.get("codice_colore") or []
        if voce.get("esito") == "entra" and len(cc) == 2 and cc[1]:
            per_marca = tabella.setdefault(uniforma.chiave(voce["dati"]["marca"]), {})
            if per_marca.get(cc[0]) != cc[1]:
                per_marca[cc[0]] = cc[1]
                nuovi += 1
    if nuovi:
        org.impostazioni = json.dumps(imp)


def prepara(righe, sedi, scelte=None):
    """Anteprima: per ogni riga cosa succederà. Non scrive niente nel database.
    esito: "entra" (nuovo, in stock nella sua sede con la posizione da aggiornare, o in arrivo), "moto" (moto o bici,
    non entrano mai), "scegli" (nuovo, ubicazione da scegliere), "gia" (già in Getvingo:
    resta com'è, 23/12/2026 scelta dell'utente), "salta" (con il motivo).
    scelte = {chiave_ubicazione: sede_id} decise nell'anteprima per le ubicazioni che Getvingo non riconosce."""
    from . import in_arrivo
    scelte = scelte or {}
    per_id = {s.id: s for s in sedi}
    viste, uscita = set(), []
    colori = ColoriDaiCodici(righe)
    with db.session.no_autoflush:
        for r in righe:
            vin = vin_mod.normalizza(r.get("vin"))
            voce = {"n": r["_n"], "file": r.get("_file", ""), "vin": vin, "fattura": r.get("fattura", ""),
                    "mancano": [], "motivo": "", "sede": "", "sede_id": None, "attesa": "",
                    "ubicazione": (r.get("sede") or "").strip(), "chiave_ubic": ""}
            giorno = data_di(r.get("data"))
            voce["data"] = giorno.isoformat() if giorno else ""
            # 23/12/2026, richieste dell'utente: senza telaio e ritiri per rottamazione non compaiono nemmeno
            if len(vin) < TELAIO_MINIMO or "rottam" in _chiave(r.get("ritiro")):
                continue
            uscita.append(voce)
            if moto_o_bici(r, vin):  # 24/12/2026: si contano soltanto, non compaiono tra i veicoli
                voce["esito"] = "moto"
                continue
            if not vin_mod.valido(vin):
                voce["esito"], voce["motivo"] = "salta", f"telaio non valido «{r.get('vin', '')}»"
                continue
            if vin in viste:
                voce["esito"], voce["motivo"] = "salta", "stesso telaio già in una riga sopra"
                continue
            viste.add(vin)
            esistente = Veicolo.query.filter_by(vin=vin).first()
            if esistente is not None:
                voce["id"] = esistente.id
                voce["dati"] = {k: getattr(esistente, k) for k in ("marca", "modello", "versione", "colore", "anno",
                                                                    "alimentazione", "tipologia", "targa",
                                                                    "condizione", "km")}
                if esistente.stato == "consegnato":
                    voce["esito"], voce["motivo"] = "salta", "già consegnato al cliente"
                else:  # 23/12/2026: già caricato = resta valido quello che c'è, niente cambia
                    voce["esito"] = "gia"
                continue
            dati = _dati(r, None, condizione_del_file(r))
            voce["parti"] = dati.pop("_parti")
            voce["nuovo_modello"] = dati.pop("_nuovo", "")
            # 24/12/2026 sera, richiesta dell'utente: colore con solo il codice del costruttore → il nome dagli
            # altri veicoli dello stesso modello o della stessa marca col medesimo codice (in questo file o già
            # importati); se non è sicuro si chiede conferma
            dubbi = dati.pop("_dubbi", [])
            codice = dati.pop("_codice_colore", "")
            voce["codice_colore"] = dati.pop("_codice_con_nome", [])
            if codice:
                nome, opzioni = colori.nome(r, dati["marca"], codice)
                if nome:
                    dati["colore"] = nome
                    voce["codice_colore"] = [codice, nome]
                else:
                    dati["colore"] = ""
                    dubbi.append({"campo": "colore", "nota": f"Nel file c'è solo il codice colore {codice}."
                                  + (" Altri veicoli con questo codice hanno nomi diversi." if opzioni else ""),
                                  "opzioni": opzioni, "valore": "", "codice": codice})
            # i dati da confermare, una volta sola per i veicoli uguali (stesso modello del file, stesso codice
            # colore…): la scelta fatta nell'anteprima vince, altrimenti la proposta (o niente)
            for d in dubbi:
                d["gruppo"] = gruppo_dubbio(d, r, dati)
                nome_campo = "dato__" + d["gruppo"]
                if nome_campo in scelte:  # scritto o lasciato com'era nell'anteprima = confermato (se non vuoto)
                    d["valore"] = (scelte.get(nome_campo) or "").strip()
                    d["confermato"] = bool(d["valore"])
                valore = d["valore"]
                if d["campo"] == "alimentazione":
                    valore = alimentazione_di(valore) or ("" if not valore else valore)
                elif valore:
                    valore = uniforma.formatta(valore, d["campo"])
                dati[d["campo"]] = valore
                if d["campo"] == "colore" and valore and d.get("codice"):
                    voce["codice_colore"] = [d["codice"], valore]
            voce["dubbi"] = dubbi
            voce["da_confermare"] = [d for d in dubbi if not d.get("confermato")]
            ritirato = data_di(r.get("ritirato_il"))
            voce["in_stock_dal"] = ritirato.isoformat() if ritirato and ritirato <= adesso().date() else ""
            # 24/12/2026: com'era scritto nel file, per l'anteprima della singola anagrafica
            voce["dal_file"] = {k: r.get(k, "") for k in ("marca", "modello", "versione", "colore", "alimentazione",
                                                           "tipologia", "km", "cv", "kw", "cilindrata", "linea",
                                                           "targa")
                             if r.get(k)}
            voce["dati"] = dati
            # 12/12/2026: marca e modello devono esistere (catalogo, auto già caricate o VIN)
            # 24/12/2026: un modello (o una marca) mai visto si configura qui la prima volta, invece di restare fuori
            dubbio_nome = any(d["campo"] in ("marca", "modello") for d in dubbi)
            errore = (None if voce["nuovo_modello"] or dubbio_nome or not (dati["marca"] and dati["modello"])
                      else uniforma.controlla_marca_modello(dati["marca"], dati["modello"], vin, None))
            if errore:
                voce["esito"], voce["motivo"] = "salta", errore
                continue
            voce["mancano"] = mancanti(dati)
            voce["esito"] = "entra"
            if viaggiante(r):
                voce["attesa"] = "arrivo"
                if in_arrivo.accesa():  # sede e giorno previsti, se il file li ha
                    sede, giorno = in_arrivo.dal_file(r, sedi)
                    voce["sede"], voce["sede_id"] = (sede.nome, sede.id) if sede else ("", None)
                    voce["arrivo_previsto"] = giorno.isoformat() if giorno else ""
                continue
            # 24/12/2026, richiesta dell'utente: ogni veicolo importato per la prima volta entra subito in stock
            # nella sua sede con la posizione da aggiornare, che l'ubicazione del file sia l'indirizzo di un piazzale,
            # il nome di una sede o una sede scelta qui; la posizione vera arriva col primo tocco o la foto del telaio
            voce["attesa"], voce["diretto"] = "", True
            sede = piazzale_da_indirizzo(voce["ubicazione"], sedi)
            voce["dall_indirizzo"] = sede is not None
            if sede is None:
                sede = (sede_di(voce["ubicazione"], sedi) if voce["ubicazione"]
                        else (sedi[0] if len(sedi) == 1 else None))
            voce["chiave_ubic"] = chiave_ubicazione(voce["ubicazione"])
            if sede is None and str(scelte.get(voce["chiave_ubic"], "")).isdigit():
                sede = per_id.get(int(scelte[voce["chiave_ubic"]]))
            if sede is None:
                voce["esito"] = "scegli"
                continue
            voce["sede"], voce["sede_id"] = sede.nome, sede.id
    return uscita


def da_scegliere(voci):
    """[(chiave, ubicazione scritta, righe)] delle ubicazioni che Getvingo non riconosce: una scelta per ognuna."""
    gruppi = {}
    for v in voci:
        if v["esito"] == "scegli":
            gruppi.setdefault(v["chiave_ubic"], [v["ubicazione"], 0])[1] += 1
    return [(k, t, n) for k, (t, n) in gruppi.items()]


def non_nel_file(righe):
    """23/12/2026, richiesta dell'utente: i veicoli in stock in Getvingo che il file del gestionale non ha più (venduti
    e consegnati?). Si guarda solo il tipo di file caricato: con il file dei nuovi i nuovi, con quello degli usati
    gli usati e gli importati."""
    caricati = {r.get("_file") for r in righe}
    vins = {vin_mod.normalizza(r.get("vin")) for r in righe}
    condizioni = set()
    if "nuovi" in caricati:
        condizioni.add("nuovo")
    if "usati" in caricati:
        condizioni |= {"usato", "importato"}
    if not condizioni:
        return []
    fuori = (Veicolo.query.filter(Veicolo.stato != "consegnato", Veicolo.condizione.in_(sorted(condizioni)))
             .order_by(Veicolo.marca, Veicolo.modello).all())
    from . import in_arrivo  # 27/12/2026: chi deve ancora arrivare non è "consegnato": si verifica nella sua lista
    return [v for v in fuori if v.vin not in vins and not in_arrivo.atteso(v)]


def _dati(r, esistente, condizione_base):
    """I dati che l'auto avrà: quelli del file, poi quelli già in Getvingo, poi quelli che il VIN dice con certezza,
    scritti come le altre auto. Lavora su una copia staccata: niente finisce nel database.
    24/12/2026 sera: dati["_dubbi"] = [{"campo", "nota", "opzioni", "valore"}] per i dati non sicuri, che restano
    vuoti (o con la proposta in "valore") finché non si confermano nell'anteprima."""
    v = Veicolo(vin=vin_mod.normalizza(r.get("vin")))
    base = esistente
    dubbi = []
    # 24/12/2026 sera: nella colonna Marca a volte c'è un codice del gestionale («00», «57»): non è una marca
    marca_file = "" if uniforma.marca_codice(r.get("marca")) else (r.get("marca") or "")
    for campo, testo in (("marca", marca_file), ("modello", uniforma.accenti(r.get("modello") or "")),
                         ("versione", r.get("versione") or "")):
        setattr(v, campo, testo or (getattr(base, campo) if base else "") or "")
    codice_colore, nome_colore = uniforma.codice_e_colore(r.get("colore"))
    nome_colore = uniforma.colore_senza_codici(nome_colore) if uniforma.chiave(
        uniforma.colore_senza_codici(nome_colore)) != uniforma.chiave(nome_colore) else nome_colore
    if codice_colore and not uniforma.colore_senza_codici_o_vuoto(nome_colore):
        nome_colore = ""  # «P0PR - B0MP0B B0NBLANC»: solo codici, il nome si cerca dal codice
    v.colore = nome_colore or (base.colore if base else "") or ""
    tip = tipologia_di(r.get("tipologia"))
    nuovo = ""
    carburante = []
    if base is None:
        # richiesta dell'utente: la marca si ricava dal modello se il file non la dice («500» → Fiat), poi dal VIN
        if not v.marca:
            v.marca = (uniforma.marca_da_modello(v.modello) or uniforma.marca_da_modello(v.versione)
                       or vin_mod.marca_da_vin(v.vin) or "")
            if not v.marca:
                dubbi.append({"campo": "marca", "nota": "Il file non dice la marca e il telaio non basta.",
                              "opzioni": [], "valore": ""})
        marca_nota = uniforma.marca_base(v.marca)
        if not marca_nota and v.marca:
            nuovo = "marca"
        v.marca = marca_nota or v.marca
        modello_file = v.modello
        if uniforma.modello_generico(v.modello):  # «VAN»: il modello vero va cercato nella descrizione
            v.modello = ""
        modello, resto = uniforma.modello_base(v.marca, v.modello, v.versione)
        if not modello and v.modello:  # 24/12/2026: modello mai visto, configurato adesso
            modello, resto = uniforma.modello_nuovo(v.modello, v.marca)
            nuovo = nuovo or "modello"
        if not modello and modello_file:
            proposta, _ = uniforma.modello_nuovo(uniforma.descrizione_pulita(v.versione, v.marca), v.marca)
            dubbi.append({"campo": "modello", "nota": f"Nel file il modello è «{modello_file}»: non dice quale.",
                          "opzioni": [proposta] if proposta else [], "valore": ""})
        # 24/12/2026 sera: le parole del carburante avanzate dal Modello («Grande Panda Hybrid») non vanno
        # nell'allestimento (la versione può essere a benzina): servono solo per l'alimentazione
        resto, carburante = uniforma.senza_carburante(resto)
        # parole doppie tolte, spazi tra le parole attaccate, marca, modello, «Nuova» e anni tolti ovunque
        versione = uniforma.descrizione_pulita(v.versione, v.marca, modello or modello_file)
        if modello and chiave_modello(modello_file) != chiave_modello(modello):
            versione = uniforma.descrizione_pulita(versione, v.marca, modello_file)
        resto = [p for p in (resto or []) if uniforma.chiave(p) not in uniforma.chiave(versione)]
        v.modello, v.versione = modello or "", versione
        if nuovo == "modello":  # un modello mai visto: la proposta si conferma (o si corregge) nell'anteprima
            dubbi.append({"campo": "modello", "nota": "Modello mai visto in Getvingo: controlla che sia giusto.",
                          "opzioni": [v.modello], "valore": v.modello})
        elif nuovo == "marca":
            dubbi.append({"campo": "marca", "nota": "Marca mai vista in Getvingo: controlla che sia giusta.",
                          "opzioni": [v.marca], "valore": v.marca})
        # 24/12/2026, richiesta dell'utente: allestimento uguale per tutti i veicoli, comunque il file disponga le
        # colonne: motorizzazione · versione · cavalli · resto («1.2 Hybrid La Prima 145cv eDCT»)
        v.versione, parti_versione = uniforma.allestimento_ordinato(
            v.versione, resto, r.get("cilindrata", ""), r.get("cv", ""), r.get("kw", ""), con_parti=True)
    else:
        parti_versione = []
    imm = data_di(r.get("immatricolazione"))
    v.anno = anno_di(r.get("anno")) or (base.anno if base else None) or (imm.year if imm else None)
    v.tipologia = tip or (base.tipologia if base else "") or ""
    if base is None and not v.tipologia:
        v.tipologia = vin_mod.decodifica(v.vin).get("tipologia") or ""
    # 24/12/2026 sera, richiesta dell'utente: alimentazione anche dalla descrizione (hybrid, mhev, phev, hev =
    # ibrida; bev = elettrica; diesel; benzina), i furgoni senza indicazioni sono diesel; se colonna e descrizione
    # non vanno d'accordo si chiede conferma
    colonna = alimentazione_di(r.get("alimentazione"))
    if base is None:
        v.alimentazione, scelte_alim = uniforma.alimentazione_unita(
            colonna, r.get("versione") or "", " ".join(carburante) or (r.get("modello") or ""),
            commerciale=v.tipologia == "commerciale")
        if scelte_alim is not None:
            nota = (f"Nel file «{r.get('alimentazione')}», nella descrizione dice altro."
                    if r.get("alimentazione") else "La descrizione dice due alimentazioni diverse.")
            dubbi.append({"campo": "alimentazione", "nota": nota, "opzioni": scelte_alim, "valore": ""})
        elif not v.alimentazione:
            dubbi.append({"campo": "alimentazione", "nota": "Né il file né la descrizione dicono l'alimentazione.",
                          "opzioni": list(Veicolo.ALIMENTAZIONI[:6]), "valore": ""})
    else:
        v.alimentazione = colonna or base.alimentazione or ""
    # 24/12/2026 sera, richiesta dell'utente: una targa che non ha il formato italiano non si scrive
    v.targa = uniforma.targa_italiana(r.get("targa")) or (base.targa if base else "") or ""
    v.condizione = condizione_di(r.get("condizione")) or (base.condizione if base else "") or condizione_base
    # 24/12/2026 sera: un nuovo con la targa è un Km 0
    v.km0 = v.condizione == "nuovo" and (km0_di(r.get("linea")) or bool(v.targa))
    v.km = km_di(r.get("km")) if v.condizione in Veicolo.CON_KM or v.km0 else None
    if v.km is None and base is not None and v.condizione in Veicolo.CON_KM:
        v.km = base.km
    vin_mod.completa(v, tipologia=not v.tipologia)
    uniforma.auto(v)
    v.colore = uniforma.colore_senza_codici(v.colore)
    dati = {k: getattr(v, k) for k in ("marca", "modello", "versione", "colore", "anno", "alimentazione",
                                       "tipologia", "targa", "condizione", "km", "km0")}
    dati["km0"] = bool(dati["km0"])
    dati["_nuovo"] = nuovo
    dati["tipologia"] = dati["tipologia"] or "vettura"
    dati["immatricolata_il"] = imm.isoformat() if imm else ""
    dati["_parti"] = parti_versione if dati["versione"] else []  # solo per l'anteprima, mai salvato
    dati["_dubbi"] = dubbi
    dati["_codice_colore"] = codice_colore if not nome_colore else ""
    dati["_codice_con_nome"] = [codice_colore, dati["colore"]] if codice_colore and nome_colore else []
    if v in db.session:  # mai nel database dall'anteprima
        db.session.expunge(v)
    return dati


def chiave_modello(testo):
    return uniforma.chiave(uniforma.accenti(testo or ""))


def mancanti(dati):
    """I dati obbligatori all'ingresso in stock che il file e il VIN non danno (si completano in Modifica dati)."""
    manca = [nome for campo, nome in OBBLIGATORI if not dati.get(campo)]
    if dati.get("condizione") in Veicolo.CON_KM and dati.get("km") is None:
        manca.append("km")
    if dati.get("condizione") == "usato" and not dati.get("targa"):
        manca.append("targa")
    return manca


# --- tra anteprima e conferma -------------------------------------------------------------------------------------

def _cartella():
    c = os.path.join(current_app.instance_path, "import-fatturate")
    os.makedirs(c, exist_ok=True)
    limite = time.time() - DURATA_S
    for nome in os.listdir(c):  # le anteprime vecchie non servono più
        p = os.path.join(c, nome)
        try:
            if os.path.getmtime(p) < limite:
                os.remove(p)
        except OSError:
            pass
    return c


def salva_anteprima(dati):
    codice = secrets.token_hex(16)
    with open(os.path.join(_cartella(), f"{g.org_id}-{codice}.json"), "w", encoding="utf-8") as f:
        json.dump(dati, f)
    return codice


def leggi_anteprima(codice):
    if not re.fullmatch(r"[0-9a-f]{32}", codice or ""):
        return None
    p = os.path.join(_cartella(), f"{g.org_id}-{codice}.json")  # sempre della propria concessionaria
    try:
        with open(p, encoding="utf-8") as f:
            dati = json.load(f)
        os.remove(p)  # vale una volta sola: niente doppio caricamento
        return dati
    except (OSError, ValueError):
        return None


# --- archivio delle importazioni (24/12/2026) -------------------------------------------------------------------

def _nome_sicuro(nome):
    base = os.path.basename(nome or "file")
    return re.sub(r"[^A-Za-z0-9._-]+", "_", base)[-80:] or "file"


def file_in_attesa(tipo, nome, dati):
    """Il file caricato resta accanto all'anteprima finché non si importa (poi va nell'archivio)."""
    tmp = f"{g.org_id}-{secrets.token_hex(8)}-{tipo}-{_nome_sicuro(nome)}"
    with open(os.path.join(_cartella(), tmp), "wb") as f:
        f.write(dati)
    return {"tipo": tipo, "nome": nome, "tmp": tmp, "byte": len(dati)}


def cartella_archivio():
    c = os.path.join(current_app.instance_path, "archivio-importazioni", str(g.org_id))
    os.makedirs(c, exist_ok=True)
    return c


def archivia(salvato, utente, voci, consegnati, solo=False):
    """Una riga d'archivio per l'importazione appena fatta. I file si copiano una volta sola: le conferme successive
    della stessa anteprima (veicoli importati uno alla volta) puntano alla stessa copia."""
    from .models import ImportazioneGestionale
    import shutil
    file = []
    for f in salvato.get("file") or []:
        if not f.get("percorso") and f.get("tmp"):
            sorgente = os.path.join(_cartella(), f["tmp"])
            if os.path.exists(sorgente):
                nome = f"{adesso():%Y%m%d-%H%M%S}-{secrets.token_hex(4)}-{_nome_sicuro(f['nome'])}"
                shutil.copyfile(sorgente, os.path.join(cartella_archivio(), nome))
                f["percorso"] = nome
        file.append({k: f.get(k) for k in ("tipo", "nome", "percorso", "byte")})
    veicoli = [{"id": v.get("id"), "vin": v["vin"], "nome": f"{v['dati'].get('marca', '')} {v['dati'].get('modello', '')}".strip(),
                "come": "importato"} for v in voci if v.get("nuovo")]
    veicoli += [{"id": v.id, "vin": v.vin, "nome": v.descrizione, "come": "consegnato"} for v in consegnati]
    voce = ImportazioneGestionale(utente_id=utente.id if utente else None,
                                  utente_nome=(utente.nome if utente else "") or "", file=json.dumps(file),
                                  veicoli=json.dumps(veicoli), importati=sum(1 for v in voci if v.get("nuovo")),
                                  consegnati=len(consegnati), solo=solo)
    db.session.add(voce)
    return voce


def file_archiviato(voce, tipo):
    """(percorso sul disco, nome del file) di un file dell'archivio, o None."""
    for f in voce.elenco_file:
        if f.get("tipo") == tipo and f.get("percorso"):
            p = os.path.join(cartella_archivio(), os.path.basename(f["percorso"]))
            if os.path.exists(p):
                return p, f.get("nome") or f["percorso"]
    return None


# --- salvataggio --------------------------------------------------------------------------------------------------

def applica(righe, sedi, utente, scelte=None, consegne=None, scelti=None):
    """Carica le righe dell'anteprima, ricontrollate da capo (nel frattempo qualcuno può aver caricato un veicolo).
    I veicoli nuovi vanno in stock nella loro sede con la posizione da aggiornare (24/12/2026; i viaggianti "In arrivo
    dal costruttore") con il codice adesivo digitale e
    l'impronta; entrano in stock alla prima posizione (servizi.localizza).
    consegne = {veicolo_id: date}: i veicoli che il file non ha più, segnati consegnati in quel giorno.
    scelti = telai spuntati nell'anteprima (23/12/2026): gli altri non si importano; None = tutti.
    Ritorna (voci, conteggi, consegnati)."""
    from datetime import datetime
    from . import adesivi_digitali, servizi
    voci = prepara(righe, sedi, scelte)
    conta = {"entra": 0, "scegli": 0, "gia": 0, "salta": 0, "escluso": 0, "moto": 0}
    for voce in voci:
        if scelti is not None and voce["esito"] in ("entra", "scegli") and voce["vin"] not in scelti:
            voce["esito"] = "escluso"
        if voce["esito"] == "scegli":
            voce["esito"], voce["motivo"] = "salta", "sede non scelta"
        conta[voce["esito"]] += 1
        if voce["esito"] != "entra":
            continue
        d = dict(voce["dati"])
        imm = d.pop("immatricolata_il", "")
        v = Veicolo(vin=voce["vin"])
        db.session.add(v)
        for k, val in d.items():
            setattr(v, k, val)
        v.immatricolata_il = date.fromisoformat(imm) if imm else None
        v.stato, v.consegnato_at, v.sede_id, v.attesa = "in_sede", None, voce["sede_id"], voce["attesa"]
        v.posizione_da_aggiornare = bool(voce.get("diretto"))
        v.arrivo_previsto_il = data_di(voce.get("arrivo_previsto"))
        # 24/12/2026, richiesta dell'utente: in stock dal giorno del ritiro scritto nel file (colonna Data Ritiro)
        dal = voce.get("in_stock_dal")
        v.creato_at = datetime.combine(date.fromisoformat(dal), datetime.min.time()).replace(hour=12) if dal else adesso()
        servizi.registra_evento(v, "fatturata", utente, None, None)
        adesivi_digitali.assegna(v, utente)  # 21/12/2026: NFC digitale, il codice adesivo subito
        voce["nuovo"] = True
    impara_codici_colore(voci)  # 24/12/2026 sera: i codici colore con il loro nome per le prossime importazioni
    consegnati = []
    validi = {v.id: v for v in non_nel_file(righe)}
    for vid, giorno in (consegne or {}).items():
        v = validi.get(vid)
        if v is None or giorno is None:
            continue
        tag_id = v.tag.id if v.tag else None
        prep = v.preparazione_attiva
        servizi._segna_consegnato(v)
        v.consegnato_at = datetime.combine(giorno, datetime.min.time()).replace(hour=12)
        v.attesa = ""
        servizi.registra_evento(v, "consegna", utente, None, None)
        servizi.registra_azione("consegna", utente, v, tag_id=tag_id, prep_chiusa=prep.id if prep else None,
                                dal_gestionale=True)
        consegnati.append(v)
    db.session.flush()
    for voce in voci:
        if voce.get("nuovo"):
            voce["id"] = Veicolo.query.filter_by(vin=voce["vin"]).first().id
    return voci, conta, consegnati


# --- veicoli importati prima delle regole del 24/12/2026 sera -------------------------------------------------------

SISTEMATI = "importati_regole_2412"


def sistema_un_importato(v):
    """Le regole dell'importazione applicate a un veicolo già caricato dal gestionale (richiesta dell'utente: «sistema
    i veicoli caricati precedentemente con lo stesso nuovo formato»). Ritorna i campi cambiati {campo: (prima, dopo)}.
    Un dato che non si può ricavare con certezza non si inventa: resta com'è (o vuoto se era solo un codice)."""
    prima = {k: getattr(v, k) for k in ("marca", "modello", "versione", "colore", "alimentazione", "targa", "km0")}
    if uniforma.marca_codice(v.marca):  # «00», «57»: un codice del gestionale, non una marca
        v.marca = (uniforma.marca_da_modello(v.modello) or uniforma.marca_da_modello(v.versione)
                   or vin_mod.marca_da_vin(v.vin) or "")
    if v.versione:
        pulita = uniforma.descrizione_pulita(v.versione, v.marca, v.modello)
        if pulita and uniforma.chiave(pulita) != uniforma.chiave(v.versione):
            v.versione = uniforma.allestimento_ordinato(pulita)
    if v.colore:
        codice, nome = uniforma.codice_e_colore(v.colore)
        nome = uniforma.colore_senza_codici_o_vuoto(nome)
        v.colore = uniforma.colore_comune(nome) if nome else ("" if codice else v.colore)
    if v.targa and not uniforma.targa_italiana(v.targa):
        v.targa = ""
    elif v.targa:
        v.targa = uniforma.targa_italiana(v.targa)
    if not v.alimentazione:
        dal_testo = uniforma.alimentazione_dal_testo(v.versione or "")
        if dal_testo:
            v.alimentazione = dal_testo
        elif dal_testo == "" and v.tipologia == "commerciale":
            v.alimentazione = "Diesel"  # i furgoni senza indicazioni sono diesel
    if v.condizione == "nuovo" and v.targa and not v.km0:
        v.km0 = True
    uniforma.auto(v)
    v.colore = uniforma.colore_senza_codici(v.colore) if v.colore else v.colore
    return {k: (a, getattr(v, k)) for k, a in prima.items() if a != getattr(v, k)}


def sistema_importati():
    """Una volta sola per ogni concessionaria (all'avvio): i veicoli arrivati dal gestionale (evento «fatturata»)
    riscritti con le regole di oggi. Ritorna quanti veicoli sono cambiati."""
    from .models import Evento
    cambiati = 0
    for org in Organizzazione.query.all():
        try:
            imp = json.loads(org.impostazioni or "{}")
        except ValueError:
            continue
        if imp.get(SISTEMATI):
            continue
        ids = {r[0] for r in db.session.query(Evento.veicolo_id).join(Veicolo, Veicolo.id == Evento.veicolo_id)
               .filter(Evento.tipo == "fatturata", Veicolo.org_id == org.id)
               .execution_options(tutte_le_organizzazioni=True)}
        for v in (Veicolo.query.filter(Veicolo.id.in_(ids)).execution_options(tutte_le_organizzazioni=True).all()
                  if ids else []):
            if sistema_un_importato(v):
                cambiati += 1
        imp = json.loads(org.impostazioni or "{}")  # riletta: non perdere chiave_adesivi o altro
        imp[SISTEMATI] = adesso().isoformat(timespec="minutes")
        org.impostazioni = json.dumps(imp)
        db.session.commit()
    return cambiati
