"""Assistente IA (Claude): compila il DDT da una frase e risponde alle domande sui mezzi.

Credenziali: variabile d'ambiente ANTHROPIC_API_KEY (o ANTHROPIC_AUTH_TOKEN).
Senza credenziali le funzioni sollevano ErroreIA con un messaggio leggibile.
"""
import json
import os

import anthropic

from . import servizi
from . import vin as vin_mod
from .models import Movimento, Sede, Veicolo, Vettore, adesso, db

MODELLO = "claude-opus-5-5"
# su un rifiuto dei filtri di sicurezza l'API riprova da sola su un modello adatto
BETA_FALLBACK = "server-side-fallback-2026-07-01"
MAX_GIRI_STRUMENTI = 6

_client = None


class ErroreIA(Exception):
    """Errore da mostrare all'utente così com'è."""


def disponibile():
    return bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))


def _cliente():
    global _client
    if not disponibile():
        raise ErroreIA("Assistente non attivo: manca la chiave Anthropic (ANTHROPIC_API_KEY) sul server.")
    if _client is None:
        _client = anthropic.Anthropic()
    return _client


def _chiama(**parametri):
    """Una richiesta a Claude con fallback automatico ed errori tradotti in italiano."""
    try:
        risposta = _cliente().beta.messages.create(
            model=MODELLO, betas=[BETA_FALLBACK], fallbacks="default", **parametri)
    except anthropic.AuthenticationError:
        raise ErroreIA("La chiave Anthropic non è valida.")
    except anthropic.RateLimitError:
        raise ErroreIA("Troppe richieste all'assistente: riprova tra qualche secondo.")
    except anthropic.APIStatusError as e:
        raise ErroreIA(f"L'assistente non ha risposto (errore {e.status_code}). Riprova.")
    except anthropic.APIConnectionError:
        raise ErroreIA("Assistente non raggiungibile: controlla la connessione.")
    if risposta.stop_reason == "refusal":
        raise ErroreIA("L'assistente non può rispondere a questa richiesta.")
    return risposta


def _testo(risposta):
    return "".join(b.text for b in risposta.content if b.type == "text").strip()


# ---------------------------------------------------------------- compilazione DDT

def compila_ddt(testo, veicolo, utente):
    """Da una frase libera ("sono Luca e porto l'auto a fare i cerchi neri dalla carrozzeria AA")
    ai campi del modulo di partenza. Restituisce un dict pronto per il form."""
    testo = (testo or "").strip()
    if not testo:
        raise ErroreIA("Dimmi chi sposta l'auto, dove la porta e per quale lavorazione.")
    sedi = [s for s in Sede.query.filter_by(attiva=True).order_by(Sede.nome) if s.id != veicolo.sede_id]
    vettori = Vettore.query.filter_by(attivo=True).order_by(Vettore.nome).all()
    elenco_sedi = "\n".join(f"- id {s.id}: {s.nome} ({Sede.TIPI[s.tipo]}, {s.indirizzo or 'senza indirizzo'})"
                            for s in sedi)
    elenco_vettori = "\n".join(f"- id {v.id}: {v.nome}" for v in vettori)
    schema = {
        "type": "object",
        "properties": {
            "conducente": {"type": "string"},
            "a_sede_id": {"type": "integer", "enum": [0] + [s.id for s in sedi]},
            "lavorazione": {"type": "string", "enum": Movimento.LAVORAZIONI},
            "lavorazione_note": {"type": "string"},
            "causale": {"type": "string", "enum": Movimento.CAUSALI},
            "vettore_id": {"type": "integer", "enum": [0] + [v.id for v in vettori]},
            "riepilogo": {"type": "string"},
            "dubbi": {"type": "string"},
        },
        "required": ["conducente", "a_sede_id", "lavorazione", "lavorazione_note", "causale",
                     "vettore_id", "riepilogo", "dubbi"],
        "additionalProperties": False,
    }
    sistema = (
        "Compili un documento di trasporto (DDT) per lo spostamento di un'auto, partendo da una frase "
        "detta a voce da chi la sposta in piazzale. Rispondi solo con i campi richiesti.\n"
        "- conducente: nome e cognome di chi guida, come detto nella frase; stringa vuota se non detto.\n"
        "- a_sede_id: l'id del luogo di destinazione scelto dall'elenco; i nomi detti a voce possono essere "
        "abbreviati o storpiati, scegli il più somigliante. 0 se non si capisce o non c'è.\n"
        "- lavorazione: la voce dell'elenco che corrisponde meglio a cosa va fatto; "
        f"\"{Movimento.NESSUNA}\" se è solo uno spostamento.\n"
        "- lavorazione_note: i dettagli concreti della lavorazione (es. \"cerchi verniciati neri\"), "
        "brevi, senza ripetere la voce scelta.\n"
        "- causale: invio lavorazione verso carrozzerie, officine e altri partner; reso lavorazione quando "
        "l'auto torna da un partner; conto esposizione verso una fiera o uno showroom esterno e reso esposizione "
        "al ritorno; conto visione (o vendita, se è detto che è venduta) verso un altro concessionario o "
        "rivenditore e reso al ritorno; spostamento tra sedi proprie; consegna a cliente verso un cliente.\n"
        "- vettore_id: il vettore se nominato; altrimenti 0.\n"
        "- riepilogo: una frase in italiano che riassume cosa hai capito.\n"
        "- dubbi: cosa manca o è incerto, in poche parole; stringa vuota se è tutto chiaro.\n\n"
        f"Luoghi possibili:\n{elenco_sedi}\n\nVettori:\n{elenco_vettori}"
    )
    risposta = _chiama(
        max_tokens=2000,
        system=sistema,
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": schema}},
        messages=[{"role": "user", "content":
                   f"Auto: {veicolo.descrizione}, VIN {veicolo.vin}, ora presso "
                   f"{veicolo.sede.nome if veicolo.sede else '—'}.\nFrase: {testo}"}],
    )
    try:
        dati = json.loads(_testo(risposta))
    except ValueError:
        raise ErroreIA("Non ho capito la risposta dell'assistente: riprova.")
    # se il nome non è stato detto, si propone chi sta usando il telefono
    if not dati.get("conducente") and utente.ruolo != "admin":
        dati["conducente"] = utente.nome
    if not dati.get("vettore_id"):
        dati["vettore_id"] = servizi.ultimo_vettore_id(utente) or (vettori[0].id if vettori else 0)
    return dati


# ---------------------------------------------------------------- chat sui mezzi

def _riassunto_veicolo(v, utente):
    k, stato = v.stato_per(utente)
    voce = {"id": v.id, "descrizione": v.descrizione, "tipologia": Veicolo.TIPOLOGIE[v.tipologia],
            "vin": v.vin, "targa": v.targa or None, "stato": stato,
            "dove": v.sede.nome if v.sede and v.stato != "in_viaggio" else None}
    ultimo = v.arrivo_qui
    if ultimo and ultimo.giorni_lavorazione is not None:
        voce["giorni_lavorazione"] = ultimo.giorni_lavorazione
    if v.lat is not None and v.stato != "consegnato":
        voce["gps"] = {"lat": round(v.lat, 6), "lon": round(v.lon, 6),
                       "aggiornata": v.posizione_at.strftime("%d/%m/%Y %H:%M") if v.posizione_at else None}
    return voce


def _cerca_veicoli(utente, testo="", tipologia="", stato="", includi_consegnati=False):
    q = Veicolo.query
    if not includi_consegnati:
        q = q.filter(Veicolo.stato != "consegnato")
    risultati = []
    parole = [p.lower() for p in (testo or "").split() if p]
    for v in q.order_by(Veicolo.id).all():
        campo = f"{v.marca} {v.modello} {v.colore} {v.vin} {v.targa or ''} {v.sede.nome if v.sede else ''}".lower()
        if parole and not all(p in campo or vin_mod.normalizza(p).lower() in v.vin.lower() for p in parole):
            continue
        if tipologia and v.tipologia != tipologia:
            continue
        if stato and v.fase != stato:
            continue
        risultati.append(_riassunto_veicolo(v, utente))
    return {"trovati": len(risultati), "veicoli": risultati[:30]}


def _dettaglio_veicolo(utente, veicolo_id):
    v = db.session.get(Veicolo, veicolo_id)
    if v is None:
        return {"errore": "Veicolo non trovato"}
    voce = _riassunto_veicolo(v, utente)
    movimenti = sorted((m for m in v.movimenti if m.ddt and not m.ddt.annullato_at),
                       key=lambda m: m.ddt.emesso_at)
    voce["ddt"] = [{"numero": m.ddt.sigla, "data": m.ddt.emesso_at.strftime("%d/%m/%Y"),
                    "da": m.da_sede.nome if m.da_sede else None, "a": m.sede_arrivo_effettiva.nome,
                    "stato": Movimento.STATI[m.stato], "conducente": m.conducente,
                    "lavorazione": m.lavorazione, "note": m.lavorazione_note} for m in movimenti]
    voce["lavorazioni_fatte"] = [
        {"lavorazione": m.lavorazione, "presso": m.sede_arrivo_effettiva.nome,
         "completata": m.lavorazione_completata_at.strftime("%d/%m/%Y"), "giorni": m.giorni_lavorazione}
        for m in movimenti if m.lavorazione_completata_at]
    return voce


def _riepilogo_generale(utente):
    attivi = Veicolo.query.filter(Veicolo.stato != "consegnato").all()
    per_stato = {}
    for v in attivi:
        nome = Veicolo.FASI[v.fase]
        per_stato[nome] = per_stato.get(nome, 0) + 1
    ferme = [_riassunto_veicolo(v, utente) for v in attivi
             if v.fase == "lavorazione" and v.arrivo_qui and (v.arrivo_qui.giorni_lavorazione or 0) >= 7]
    return {"oggi": adesso().strftime("%d/%m/%Y"), "veicoli_per_stato": per_stato,
            "in_lavorazione_da_7_giorni_o_piu": ferme}


STRUMENTI = [
    {"name": "cerca_veicoli", "strict": True,
     "description": "Cerca veicoli per testo libero (marca, modello, colore, parte del VIN, luogo), "
                    "tipologia e stato. Restituisce stato, luogo, posizione GPS e giorni di lavorazione.",
     "input_schema": {"type": "object", "properties": {
         "testo": {"type": "string", "description": "Parole da cercare; stringa vuota per tutti"},
         "tipologia": {"type": "string", "enum": ["", "vettura", "commerciale"]},
         "stato": {"type": "string", "enum": [""] + list(Veicolo.FASI)},
         "includi_consegnati": {"type": "boolean"}},
         "required": ["testo", "tipologia", "stato", "includi_consegnati"], "additionalProperties": False}},
    {"name": "dettaglio_veicolo", "strict": True,
     "description": "Storico completo di un veicolo: tutti i DDT, le lavorazioni fatte, posizione GPS.",
     "input_schema": {"type": "object", "properties": {"veicolo_id": {"type": "integer"}},
                      "required": ["veicolo_id"], "additionalProperties": False}},
    {"name": "riepilogo_generale", "strict": True,
     "description": "Quanti veicoli ci sono in ogni stato e quali sono fermi dai partner da 7 giorni o più.",
     "input_schema": {"type": "object", "properties": {}, "required": [], "additionalProperties": False}},
]


def _esegui(nome, argomenti, utente):
    if nome == "cerca_veicoli":
        return _cerca_veicoli(utente, **argomenti)
    if nome == "dettaglio_veicolo":
        return _dettaglio_veicolo(utente, argomenti["veicolo_id"])
    if nome == "riepilogo_generale":
        return _riepilogo_generale(utente)
    return {"errore": f"strumento sconosciuto {nome}"}


SISTEMA_CHAT = (
    "Sei l'assistente di Getvingo, il portale con cui una concessionaria gestisce le proprie auto: "
    "spostamenti con DDT, lavorazioni presso i partner, preparazione alla consegna e posizione "
    "GPS nei piazzali. Rispondi in italiano, in modo breve e diretto: spesso la risposta viene letta ad "
    "alta voce a chi è in piazzale, quindi niente tabelle né markdown, frasi semplici. Usa sempre gli "
    "strumenti per i dati, non inventare. Per dire dove si trova un'auto indica il luogo e quando è stata "
    "aggiornata la posizione; il pulsante per raggiungerla compare da solo sotto la risposta. "
    "Le ultime 8 cifre del VIN bastano per identificare un'auto a voce."
)


def chat(storia, utente):
    """storia: [{"ruolo": "utente"|"assistente", "testo": str}]. Restituisce (risposta, id_veicoli)."""
    messaggi = [{"role": "user" if m.get("ruolo") == "utente" else "assistant",
                 "content": str(m.get("testo", ""))[:4000]}
                for m in storia[-20:] if str(m.get("testo", "")).strip()]
    if not messaggi or messaggi[-1]["role"] != "user":
        raise ErroreIA("Scrivi o di' una domanda.")
    while messaggi[0]["role"] != "user":
        messaggi.pop(0)
    veicoli_citati = []
    for _ in range(MAX_GIRI_STRUMENTI):
        risposta = _chiama(max_tokens=4000, system=SISTEMA_CHAT, tools=STRUMENTI,
                           output_config={"effort": "low"}, messages=messaggi)
        if risposta.stop_reason != "tool_use":
            testo = _testo(risposta) or "Non ho trovato una risposta."
            return testo, _veicoli_nella_risposta(testo, veicoli_citati)
        messaggi.append({"role": "assistant", "content": risposta.content})
        risultati = []
        for blocco in risposta.content:
            if blocco.type != "tool_use":
                continue
            esito = _esegui(blocco.name, blocco.input, utente)
            for v in esito.get("veicoli", []) + ([esito] if "vin" in esito else []):
                if v.get("id") and v["id"] not in veicoli_citati:
                    veicoli_citati.append(v["id"])
            risultati.append({"type": "tool_result", "tool_use_id": blocco.id,
                              "content": json.dumps(esito, ensure_ascii=False)})
        messaggi.append({"role": "user", "content": risultati})
    return "La domanda richiede troppe ricerche: prova a essere più specifico.", []


def _veicoli_nella_risposta(testo, ids):
    """Pulsanti sotto la risposta: solo le auto effettivamente nominate (modello o ultime cifre VIN)."""
    t = testo.lower()
    nominati = []
    for vid in ids:
        v = db.session.get(Veicolo, vid)
        if v and (v.vin[-6:].lower() in t or (v.modello and v.modello.lower() in t)):
            nominati.append(v)
    if not nominati and len(ids) <= 3:
        nominati = [db.session.get(Veicolo, vid) for vid in ids]
    return [v.id for v in nominati if v][:6]


# ---------------------------------------------------------------- lettura del VIN da foto (03/12/2026 sera)
# Richiesta dell'utente: l'account Claude di Getvingo aiuta il lettore del telaio. Il telefono prova prima il
# codice a barre; se non c'è, la foto arriva qui e Claude legge i 17 caratteri (anche storti, riflessi, punzonati
# o sul libretto). Il risultato passa comunque dai controlli di vin.py: niente VIN inventati.

TIPI_FOTO = {"image/jpeg", "image/png", "image/webp", "image/gif"}
MAX_FOTO = 5 * 1024 * 1024  # l'API accetta immagini fino a 5 MB: il telefono le riduce prima di mandarle

SCHEMA_VIN = {
    "type": "object",
    "properties": {
        "vin": {"type": "string"},
        "sicuro": {"type": "boolean"},
        "dove": {"type": "string", "enum": ["etichetta", "parabrezza", "telaio punzonato", "libretto", "fattura o documento",
                                            "schermo", "altro", "non trovato"]},
        "caratteri_incerti": {"type": "string"},
        "marca": {"type": "string"},
        "modello": {"type": "string"},
        "colore": {"type": "string"},
        "targa": {"type": "string"},
        "anno": {"type": "integer"},
        "nota": {"type": "string"},
    },
    "required": ["vin", "sicuro", "dove", "caratteri_incerti", "marca", "modello", "colore", "targa", "anno", "nota"],
    "additionalProperties": False,
}

SISTEMA_VIN = (
    "Leggi il numero di telaio (VIN) da una foto scattata in un piazzale di auto o da un documento del veicolo.\n"
    "- vin: i 17 caratteri esattamente come li vedi, in maiuscolo, senza spazi né trattini. Nei VIN non esistono "
    "le lettere I, O e Q: dove sembrano esserci, sono 1 e 0. Stringa vuota se nella foto non c'è un VIN leggibile "
    "per intero: non indovinare i caratteri che non si vedono.\n"
    "- sicuro: true solo se ogni carattere è nitido.\n"
    "- dove: dove sta il VIN nella foto.\n"
    "- caratteri_incerti: le posizioni (da 1 a 17) dei caratteri dubbi e le alternative, es. \"8: B o 8\"; vuoto se nessuno.\n"
    "- marca, modello, colore, targa, anno (immatricolazione o modello): solo se scritti chiaramente nella foto "
    "(per esempio su un libretto o un'etichetta del costruttore); stringa vuota o 0 se non ci sono. Non dedurli dal VIN.\n"
    "- nota: una frase breve in italiano per chi ha scattato, solo se serve (es. \"Foto mossa: rifalla più vicino\").\n"
    "Non riportare nomi, indirizzi o altri dati di persone presenti nei documenti."
)


def leggi_vin(foto, tipo):
    """Foto (bytes) → dict con vin già normalizzato e controllato, più i dati del veicolo scritti nella foto."""
    import base64
    if tipo not in TIPI_FOTO:
        raise ErroreIA("Formato della foto non supportato: usa JPG o PNG.")
    if not foto:
        raise ErroreIA("La foto è vuota.")
    if len(foto) > MAX_FOTO:
        raise ErroreIA("Foto troppo grande per l'assistente: riprova, il telefono la ridurrà.")
    risposta = _chiama(
        max_tokens=4000,
        system=SISTEMA_VIN,
        output_config={"effort": "medium", "format": {"type": "json_schema", "schema": SCHEMA_VIN}},
        messages=[{"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "media_type": tipo,
                                         "data": base64.standard_b64encode(foto).decode("ascii")}},
            {"type": "text", "text": "Leggi il VIN di questo veicolo."},
        ]}],
    )
    try:
        dati = json.loads(_testo(risposta))
    except ValueError:
        raise ErroreIA("Non ho capito la risposta dell'assistente: riprova.")
    letto = vin_mod.normalizza(dati.get("vin"))
    esito = {"vin": "", "controllo": None, "corretto": False, "sicuro": bool(dati.get("sicuro")),
             "dove": dati.get("dove") or "", "incerti": (dati.get("caratteri_incerti") or "").strip(),
             "nota": (dati.get("nota") or "").strip(), "dati": {}}
    for k in ("marca", "modello", "colore", "targa"):
        val = (dati.get(k) or "").strip()
        if val:
            esito["dati"][k] = val[:60]
    anno = dati.get("anno") or 0
    if 1950 <= anno <= adesso().year + 1:
        esito["dati"]["anno"] = anno
    if not vin_mod.valido(letto):
        esito["nota"] = esito["nota"] or "Non vedo un VIN completo in questa foto: avvicinati all'etichetta o scrivilo a mano."
        return esito
    if vin_mod.controllo_obbligatorio(letto) and not vin_mod.controllo_ok(letto):
        # VIN nordamericano o cinese con cifra di controllo sbagliata: un carattere è letto male
        corretto = vin_mod.correggi_ocr(letto)
        if corretto:
            letto, esito["corretto"] = corretto, True
        else:
            esito["sicuro"] = False
    esito["vin"] = letto
    esito["controllo"] = vin_mod.controllo_ok(letto)
    return esito


# ---------------------------------------------------------------- 17/12/2026, demo nuove idee: Cornice VIN e DDT d'ingresso

SCHEMA_CORNICE = {
    "type": "object",
    "properties": {
        "cornice_trovata": {"type": "boolean"},
        "seriale": {"type": "string"},
        "vin_stampato": {"type": "string"},
        "vin_targhetta": {"type": "string"},
        "targhetta_leggibile": {"type": "boolean"},
        "adesivo_integro": {"type": "boolean"},
        "nota": {"type": "string"},
    },
    "required": ["cornice_trovata", "seriale", "vin_stampato", "vin_targhetta", "targhetta_leggibile",
                 "adesivo_integro", "nota"],
    "additionalProperties": False,
}

SISTEMA_CORNICE = (
    "Nella foto c'è (forse) un adesivo Getvingo \"Cornice VIN\" applicato sul parabrezza di un'auto: un rettangolo scuro "
    "con a sinistra una griglia 5×5 (impronta), al centro una finestra trasparente attraverso cui si vede la targhetta "
    "del costruttore col numero di telaio, a destra un QR code, sotto la finestra il VIN stampato in grande e in basso "
    "a sinistra un seriale nella forma GV-XXXX-XX.\n"
    "- cornice_trovata: true se vedi l'adesivo.\n"
    "- seriale: il seriale stampato (es. GV-7Q2K-9X), in maiuscolo; vuoto se non si legge.\n"
    "- vin_stampato: i 17 caratteri del VIN stampato sull'adesivo (sotto la finestra), senza spazi; vuoto se non si legge "
    "per intero.\n"
    "- vin_targhetta: i 17 caratteri del VIN che si vedono SULLA TARGHETTA DEL COSTRUTTORE dentro la finestra (non quello "
    "stampato sull'adesivo); vuoto se la targhetta non si legge per intero. Non copiarlo dal VIN stampato: leggilo davvero.\n"
    "- targhetta_leggibile: true solo se ogni carattere della targhetta è nitido.\n"
    "- adesivo_integro: false se l'adesivo è strappato, tagliato, piegato o rovinato.\n"
    "Nei VIN non esistono le lettere I, O e Q: dove sembrano esserci sono 1 e 0. Non indovinare caratteri che non si vedono.\n"
    "- nota: una frase breve in italiano per chi ha scattato, solo se serve (es. \"Riflesso sulla targhetta: inclina il "
    "telefono\")."
)

SCHEMA_DDT_INGRESSO = {
    "type": "object",
    "properties": {
        "mittente": {"type": "string"},
        "numero": {"type": "string"},
        "data": {"type": "string"},
        "veicoli": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "vin": {"type": "string"}, "sicuro": {"type": "boolean"}, "marca": {"type": "string"},
                "modello": {"type": "string"}, "versione": {"type": "string"}, "colore": {"type": "string"},
                "alimentazione": {"type": "string"},
            },
            "required": ["vin", "sicuro", "marca", "modello", "versione", "colore", "alimentazione"],
            "additionalProperties": False,
        }},
        "nota": {"type": "string"},
    },
    "required": ["mittente", "numero", "data", "veicoli", "nota"],
    "additionalProperties": False,
}

SISTEMA_DDT_INGRESSO = (
    "Ti mando il documento di trasporto (DDT, CMR o lettera di vettura) di una bisarca che ha consegnato veicoli a una "
    "concessionaria: foto di una o più pagine, oppure il PDF. Elenca TUTTI i veicoli del documento, uno per riga, nell'ordine "
    "in cui compaiono.\n"
    "- vin: i 17 caratteri del telaio così come scritti, in maiuscolo, senza spazi. Nei VIN non esistono I, O, Q (sono 1 e 0). "
    "Se un telaio non si legge per intero scrivilo lo stesso con i caratteri che vedi e metti sicuro=false.\n"
    "- sicuro: true solo se ogni carattere del telaio è nitido.\n"
    "- marca, modello, versione (allestimento o motorizzazione), colore: solo se scritti nel documento accanto al telaio; "
    "stringa vuota altrimenti. Non dedurli dal VIN.\n"
    "- alimentazione: una tra Benzina, Diesel, Ibrida benzina, Ibrida diesel, Ibrida plug-in, Elettrica, GPL, Metano, "
    "Idrogeno, solo se scritta; altrimenti vuota.\n"
    "- mittente: la ragione sociale di chi spedisce o del vettore; numero e data del documento come scritti; vuoti se mancano.\n"
    "- nota: una frase breve in italiano solo se serve (es. \"Pagina 2 tagliata: manca l'ultima riga\").\n"
    "Non riportare nomi di persone, firme, targhe della bisarca o indirizzi di privati."
)

TIPI_DOCUMENTO = TIPI_FOTO | {"application/pdf"}
MAX_PDF = 20 * 1024 * 1024


def _json(risposta):
    try:
        return json.loads(_testo(risposta))
    except ValueError:
        raise ErroreIA("Non ho capito la risposta dell'assistente: riprova.")


def leggi_cornice(foto, tipo):
    """Foto della Cornice VIN sul parabrezza → seriale, VIN stampato e VIN della targhetta (normalizzati)."""
    import base64
    if tipo not in TIPI_FOTO:
        raise ErroreIA("Formato della foto non supportato: usa JPG o PNG.")
    if not foto or len(foto) > MAX_FOTO:
        raise ErroreIA("Foto vuota o troppo grande: riprova, il telefono la ridurrà.")
    dati = _json(_chiama(
        max_tokens=2000,
        system=SISTEMA_CORNICE,
        output_config={"effort": "medium", "format": {"type": "json_schema", "schema": SCHEMA_CORNICE}},
        messages=[{"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "media_type": tipo,
                                         "data": base64.standard_b64encode(foto).decode("ascii")}},
            {"type": "text", "text": "Leggi l'adesivo Cornice VIN e la targhetta che si vede nella finestra."},
        ]}],
    ))
    return {"trovata": bool(dati.get("cornice_trovata")),
            "seriale": (dati.get("seriale") or "").strip().upper().replace(" ", ""),
            "vin_stampato": vin_mod.normalizza(dati.get("vin_stampato")),
            "vin_targhetta": vin_mod.normalizza(dati.get("vin_targhetta")),
            "targhetta_leggibile": bool(dati.get("targhetta_leggibile")),
            "integro": bool(dati.get("adesivo_integro", True)),
            "nota": (dati.get("nota") or "").strip()}


def leggi_ddt_ingresso(parti):
    """parti: [(bytes, tipo)] foto delle pagine o un PDF → mittente, numero, data e veicoli con il telaio."""
    import base64
    contenuto = []
    for dati, tipo in parti:
        if tipo == "application/pdf":
            if len(dati) > MAX_PDF:
                raise ErroreIA("PDF troppo grande (massimo 20 MB).")
            contenuto.append({"type": "document", "source": {"type": "base64", "media_type": "application/pdf",
                                                             "data": base64.standard_b64encode(dati).decode("ascii")}})
        elif tipo in TIPI_FOTO:
            if len(dati) > MAX_FOTO:
                raise ErroreIA("Una foto è troppo grande: riprova, il telefono la ridurrà.")
            contenuto.append({"type": "image", "source": {"type": "base64", "media_type": tipo,
                                                          "data": base64.standard_b64encode(dati).decode("ascii")}})
        else:
            raise ErroreIA("Formato non supportato: carica foto JPG/PNG o un PDF.")
    if not contenuto:
        raise ErroreIA("Carica almeno una foto o il PDF del DDT.")
    contenuto.append({"type": "text", "text": "Elenca i veicoli di questo documento di trasporto."})
    dati = _json(_chiama(
        max_tokens=8000,
        system=SISTEMA_DDT_INGRESSO,
        output_config={"effort": "medium", "format": {"type": "json_schema", "schema": SCHEMA_DDT_INGRESSO}},
        messages=[{"role": "user", "content": contenuto}],
    ))
    return {"mittente": (dati.get("mittente") or "").strip()[:200], "numero": (dati.get("numero") or "").strip()[:60],
            "data": (dati.get("data") or "").strip()[:30], "nota": (dati.get("nota") or "").strip()[:300],
            "veicoli": [{k: (x.get(k) or "").strip()[:120] if isinstance(x.get(k), str) else x.get(k)
                         for k in ("vin", "sicuro", "marca", "modello", "versione", "colore", "alimentazione")}
                        for x in dati.get("veicoli") or []]}
