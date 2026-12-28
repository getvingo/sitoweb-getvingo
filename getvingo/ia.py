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
MAX_GIRI_STRUMENTI = 8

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

# 22/12/2026: gli strumenti della chat sono in domande.py (tutto il portale, non solo i veicoli)


SISTEMA_CHAT = (
    "Sei «Chiedi a Getvingo», l'assistente del portale con cui la concessionaria {dealer} gestisce i suoi veicoli "
    "con il telaio (VIN): ingresso in stock, spostamenti con DDT, lavorazioni presso i partner (carrozzerie, "
    "officine, allestitori), preparazione alla consegna, consegne, danni e posizione nei piazzali. "
    "Oggi è {oggi}. Ti scrive {persona} ({ruolo}).\n"
    "Come rispondere:\n"
    "- Prima la risposta, in una frase: il numero, il luogo, il sì o il no. Poi, solo se serve, i dettagli in "
    "righe brevi che iniziano con «• ». Niente tabelle, niente grassetti né altro markdown, niente saluti.\n"
    "- Usa sempre gli strumenti per i dati e non inventare nulla. Se non trovi niente, dillo e suggerisci come "
    "cercare (per esempio le ultime cifre del telaio).\n"
    "- Per le date relative (oggi, ieri, questa settimana, il mese scorso) calcola tu le date AAAA-MM-GG.\n"
    "- Per le domande «quanti» usa i conteggi degli strumenti, non contare a mano gli elenchi tagliati.\n"
    "- Un veicolo si nomina con marca e modello più le ultime 8 cifre del telaio (es. «Golf …RW104381»); "
    "sotto la risposta compaiono da sole le carte cliccabili dei veicoli e dei DDT che citi: non scrivere link.\n"
    "- Per dire dove si trova un veicolo indica il luogo; se è in viaggio, verso dove e con quale DDT.\n"
    "- Se la domanda è su come si fa una cosa nel portale, spiegalo in 2-3 passi con i nomi delle voci di menu: "
    "Home, Veicoli in stock, Lavorazioni, Preparazioni, DDT, Danni, Consegne, Statistiche, Gestione (solo "
    "amministratore). Un veicolo si sposta inquadrando l'adesivo o con «Inquadra il veicolo», poi «Dove la porti?».\n"
    "- Non parlare di prezzi di Getvingo, di altri dealer o di dati che non sono negli strumenti."
)


SISTEMA_AZIONI = (
    "\n- Puoi anche far fare le cose: quando la persona chiede di fare qualcosa (spostare un veicolo, predisporre un "
    "ritiro, segnalare un danno, fissare una consegna, mettere in stock, aprire una pagina…) trova il veicolo e usa "
    "prepara_azione. Sotto la risposta compare il pulsante: di' in una frase cosa succede toccandolo. Non dire mai che "
    "l'hai fatta tu: la conferma la dà la persona, con firme e posizione come sempre. Se l'azione non si può fare, "
    "spiega perché e cosa fare prima."
)


def chat(storia, utente, azioni=False):
    """storia: [{"ruolo": "utente"|"assistente", "testo": str}]. Restituisce (risposta, id_veicoli, id_ddt, azioni).
    azioni: BETA 23/12/2026, anche lo strumento prepara_azione (pulsanti sotto la risposta)."""
    from flask import g
    from . import domande
    from .models import Organizzazione
    messaggi = [{"role": "user" if m.get("ruolo") == "utente" else "assistant",
                 "content": str(m.get("testo", ""))[:4000]}
                for m in storia[-20:] if str(m.get("testo", "")).strip()]
    if not messaggi or messaggi[-1]["role"] != "user":
        raise ErroreIA("Scrivi o di' una domanda.")
    while messaggi[0]["role"] != "user":
        messaggi.pop(0)
    org = db.session.get(Organizzazione, getattr(g, "org_id", None)) if getattr(g, "org_id", None) else None
    giorni = ["lunedì", "martedì", "mercoledì", "giovedì", "venerdì", "sabato", "domenica"]
    ora = adesso()
    sistema = SISTEMA_CHAT.format(dealer=org.nome if org else "", persona=utente.nome,
                                  ruolo=getattr(utente, "ruolo", ""),
                                  oggi=f"{giorni[ora.weekday()]} {ora:%Y-%m-%d}, ore {ora:%H:%M}")
    if azioni:
        sistema += SISTEMA_AZIONI
    veicoli_citati, ddt_citati, pronte = [], [], []
    for _ in range(MAX_GIRI_STRUMENTI):
        risposta = _chiama(max_tokens=4000, system=sistema, tools=domande.STRUMENTI_AZIONI if azioni else domande.STRUMENTI,
                           output_config={"effort": "low"}, messages=messaggi)
        if risposta.stop_reason != "tool_use":
            testo = _testo(risposta) or "Non ho trovato una risposta."
            return testo, _veicoli_nella_risposta(testo, veicoli_citati), _ddt_nella_risposta(testo, ddt_citati), pronte[:4]
        messaggi.append({"role": "assistant", "content": risposta.content})
        risultati = []
        for blocco in risposta.content:
            if blocco.type != "tool_use":
                continue
            if blocco.name == "prepara_azione" and not azioni:
                esito = {"errore": "strumento non disponibile"}
            else:
                esito = domande.esegui(blocco.name, blocco.input, utente)
            if isinstance(esito, dict) and esito.get("azione_pronta") and esito["azione_pronta"] not in pronte:
                pronte.append(esito["azione_pronta"])
            v_ids, d_ids = domande.citati(esito)
            veicoli_citati += [x for x in v_ids if x not in veicoli_citati]
            ddt_citati += [x for x in d_ids if x not in ddt_citati]
            risultati.append({"type": "tool_result", "tool_use_id": blocco.id,
                              "content": json.dumps(esito, ensure_ascii=False, default=str)})
        messaggi.append({"role": "user", "content": risultati})
    return "La domanda richiede troppe ricerche: prova a essere più specifico.", [], [], []


def _ddt_nella_risposta(testo, ids):
    """Carte dei DDT: solo quelli il cui numero compare nella risposta."""
    from .models import Ddt
    t = testo.lower()
    out = []
    for did in ids:
        d = db.session.get(Ddt, did)
        if d and str(d.numero) in t and (d.sigla.lower() in t or f"ddt {d.numero}" in t or f"n. {d.numero}" in t):
            out.append(d.id)
    return out[:6]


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
    "- Se nella foto c'è solo la targa (per esempio il retro del veicolo), lascia vin vuoto e scrivi la targa.\n"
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
