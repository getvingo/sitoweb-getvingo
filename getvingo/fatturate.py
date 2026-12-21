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
from datetime import date, timedelta

from flask import current_app, g

from . import uniforma
from . import vin as vin_mod
from .models import Veicolo, adesso, db

# intestazioni riconosciute (confrontate con uniforma.chiave: minuscolo, senza spazi, punti e accenti)
COLONNE = {
    "vin": ("vin", "telaio", "numerotelaio", "ntelaio", "nrtelaio", "codicetelaio", "chassis", "vincode", "matricola"),
    "marca": ("marca", "brand", "marchio", "costruttore", "make", "casa"),
    "modello": ("modello", "model", "descrizionemodello", "desmodello"),
    "versione": ("versione", "allestimento", "version", "variante", "trim", "descrizioneversione", "desversione",
                 "descrizione", "descrizioneveicolo"),
    "colore": ("colore", "coloreesterno", "colore esterno", "color", "colour", "tinta", "vernice"),
    "anno": ("anno", "annomodello", "modelyear", "my", "annodimodello"),
    "alimentazione": ("alimentazione", "carburante", "fuel", "combustibile"),
    "condizione": ("condizione", "nuovousato", "nu", "statoveicolo", "nuovooussato", "tipovendita", "provenienza",
                   "origine", "importato"),
    "tipologia": ("tipologia", "tipo", "tipoveicolo", "categoria"),
    "km": ("km", "chilometri", "chilometraggio", "kmpercorsi", "percorrenza"),
    "targa": ("targa", "plate", "numerotarga"),
    "data": ("datafattura", "datadocumento", "datadoc", "datafatt", "dataemissione", "data"),
    "sede": ("sede", "ubicazione", "sedeubicazione", "deposito", "piazzale", "magazzino", "filiale", "luogo",
             "dove", "dovesitrova", "posizione", "location"),
    "fattura": ("numerofattura", "nfattura", "nrfattura", "fattura", "numerodocumento", "ndocumento", "ndoc"),
}
OBBLIGATORI = (("marca", "marca"), ("modello", "modello"), ("versione", "versione"), ("anno", "anno"),
               ("alimentazione", "alimentazione"), ("colore", "colore"))
MAX_RIGHE = 2000
MAX_BYTE = 10 * 1024 * 1024
DURATA_S = 6 * 3600  # l'anteprima vale 6 ore, poi il file si ricarica


class FileNonValido(ValueError):
    pass


def _chiave(testo):
    t = unicodedata.normalize("NFKD", (testo or "").lower())
    return "".join(c for c in t if c.isalnum())


def _righe(nome, dati):
    if (nome or "").lower().endswith(".xls") and dati[:2] != b"PK":
        raise FileNonValido("Il file è nel vecchio formato .xls: da Excel salvalo come .xlsx (File → Salva con nome) e "
                            "ricaricalo.")
    if (nome or "").lower().endswith((".xlsx", ".xlsm")) or dati[:2] == b"PK":
        try:
            return uniforma._righe_xlsx(dati)
        except Exception:  # noqa: BLE001 - file rovinato o non Excel
            raise FileNonValido("Non riesco a leggere il file Excel: controlla che sia un .xlsx.")
    testo = dati.decode("utf-8-sig", errors="replace")
    if "\ufffd" in testo:
        testo = dati.decode("cp1252", errors="replace")  # CSV salvato da Excel per Windows
    prima = next((r for r in testo.splitlines() if r.strip()), "")
    sep = max(";,\t", key=prima.count) if prima else ";"
    return list(csv.reader(io.StringIO(testo), delimiter=sep))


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


def tipologia_di(testo):
    t = _chiave(testo)
    if not t:
        return ""
    if t.startswith("comm") or t in ("n1", "furgone", "veicolocommerciale", "vc", "lcv"):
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


def prepara(righe, sedi):
    """Anteprima: per ogni riga cosa succederà. Non scrive niente nel database.
    esito: "entra" (nuovo in stock), "completa" (già in Getvingo senza sede: entra in stock), "aggiorna" (già in stock:
    si riempiono solo i dati vuoti), "salta" (con il motivo)."""
    viste, uscita = set(), []
    with db.session.no_autoflush:
        for r in righe:
            vin = vin_mod.normalizza(r.get("vin"))
            voce = {"n": r["_n"], "file": r.get("_file", ""), "vin": vin, "fattura": r.get("fattura", ""),
                    "mancano": [], "motivo": "", "sede": "", "sede_id": None}
            giorno = data_di(r.get("data"))
            voce["data"] = giorno.isoformat() if giorno else ""
            uscita.append(voce)
            if not vin and not any(v for k, v in r.items() if k not in ("_n", "vin")):
                voce["esito"], voce["motivo"] = "salta", "riga vuota"
                continue
            if not vin_mod.valido(vin):
                voce["esito"], voce["motivo"] = "salta", f"telaio non valido «{r.get('vin', '')}»"
                continue
            if vin in viste:
                voce["esito"], voce["motivo"] = "salta", "stesso telaio già in una riga sopra"
                continue
            viste.add(vin)
            esistente = Veicolo.query.filter_by(vin=vin).first()
            if esistente is not None and esistente.stato == "consegnato":
                voce["esito"], voce["motivo"] = "salta", "già consegnato al cliente"
                continue
            dati = _dati(r, esistente, condizione_del_file(r))
            voce["dati"] = dati
            if esistente is None:
                voce["esito"] = "entra"
            elif esistente.sede_id is None and esistente.tag is None:
                voce["esito"] = "completa"
            else:
                voce["esito"] = "aggiorna"
            # 12/12/2026: marca e modello devono esistere (catalogo, auto già caricate o VIN)
            errore = uniforma.controlla_marca_modello(dati["marca"], dati["modello"], vin,
                                                      esistente.id if esistente else None)
            if errore and voce["esito"] != "aggiorna":
                voce["esito"], voce["motivo"] = "salta", errore
                continue
            if voce["esito"] != "aggiorna":  # dove si trova: dal file (con una sola sede non serve scriverlo)
                sede = sede_di(r.get("sede"), sedi) if r.get("sede") else (sedi[0] if len(sedi) == 1 else None)
                if sede is None:
                    nomi = ", ".join(s.nome for s in sedi)
                    voce["esito"], voce["motivo"] = "salta", (
                        f"sede «{r['sede']}» non trovata (le tue: {nomi})" if r.get("sede")
                        else f"il file non dice la sede (colonna Sede: {nomi})")
                    continue
                voce["sede"], voce["sede_id"] = sede.nome, sede.id
            voce["mancano"] = mancanti(dati)
    return uscita


def _dati(r, esistente, condizione_base):
    """I dati che l'auto avrà: quelli del file, poi quelli già in Getvingo, poi quelli che il VIN dice con certezza,
    scritti come le altre auto. Lavora su una copia staccata: niente finisce nel database."""
    v = Veicolo(vin=vin_mod.normalizza(r.get("vin")))
    base = esistente
    for campo in ("marca", "modello", "versione", "colore"):
        setattr(v, campo, (r.get(campo) or "") or (getattr(base, campo) if base else "") or "")
    v.anno = anno_di(r.get("anno")) or (base.anno if base else None)
    v.alimentazione = alimentazione_di(r.get("alimentazione")) or (base.alimentazione if base else "") or ""
    tip = tipologia_di(r.get("tipologia"))
    v.tipologia = tip or (base.tipologia if base else "") or ""
    v.targa = "".join(ch for ch in (r.get("targa") or "").upper() if ch.isalnum())[:12] or (base.targa if base else "") or ""
    v.condizione = condizione_di(r.get("condizione")) or (base.condizione if base else "") or condizione_base
    v.km = km_di(r.get("km")) if v.condizione in Veicolo.CON_KM else None
    if v.km is None and base is not None and v.condizione in Veicolo.CON_KM:
        v.km = base.km
    vin_mod.completa(v, tipologia=not v.tipologia)
    uniforma.auto(v)
    dati = {k: getattr(v, k) for k in ("marca", "modello", "versione", "colore", "anno", "alimentazione",
                                       "tipologia", "targa", "condizione", "km")}
    dati["tipologia"] = dati["tipologia"] or "vettura"
    if v in db.session:  # mai nel database dall'anteprima
        db.session.expunge(v)
    return dati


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


# --- salvataggio --------------------------------------------------------------------------------------------------

def applica(righe, sedi, utente):
    """Mette in stock le righe dell'anteprima, ricontrollate da capo (nel frattempo qualcuno può aver caricato
    un'auto). Ritorna (voci, conteggi)."""
    from . import adesivi_digitali, servizi
    voci = prepara(righe, sedi)
    conta = {"entra": 0, "completa": 0, "aggiorna": 0, "salta": 0}
    for voce in voci:
        conta[voce["esito"]] += 1
        if voce["esito"] == "salta":
            continue
        d = voce["dati"]
        v = Veicolo.query.filter_by(vin=voce["vin"]).first()
        if v is None:
            v = Veicolo(vin=voce["vin"])
            db.session.add(v)
        if voce["esito"] == "aggiorna":  # già in stock: solo i dati che mancano, niente cambia di posto
            for k, val in d.items():
                if val not in (None, "") and getattr(v, k) in (None, ""):
                    setattr(v, k, val)
            continue
        for k, val in d.items():
            setattr(v, k, val)
        v.stato, v.consegnato_at, v.sede_id = "in_sede", None, voce["sede_id"]
        v.creato_at = adesso()  # ingresso in stock = oggi (conta per la fee del mese, come gli altri ingressi)
        servizi.registra_evento(v, "fatturata", utente, None, None)
        adesivi_digitali.assegna(v, utente)  # 21/12/2026: NFC digitale, il codice adesivo subito
        voce["nuovo"] = True
    db.session.flush()
    for voce in voci:
        if voce.get("nuovo"):
            voce["id"] = Veicolo.query.filter_by(vin=voce["vin"]).first().id
    return voci, conta
