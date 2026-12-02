"""Funzioni per concessionaria (02/12/2026, richiesta dell'utente): dal Pannello Getvingo il gestore accende e
spegne ogni funzione per ogni concessionaria, secondo le richieste di ognuna.

- Il catalogo sta qui sotto (`CATALOGO`): chiave, area, nome, cosa fa, pagine e azioni che la compongono.
- Di base sono **tutte accese** (i clienti di prima non perdono niente); si salva solo ciò che è cambiato,
  in `Organizzazione.funzioni` (testo JSON: {"stato": {chiave: bool}, "storia": [...]}).
- Funzione spenta: le sue voci spariscono da menu e pagine (`funzione('chiave')` nei modelli) e le sue
  pagine e azioni rispondono "Funzione non attiva" (controllo unico prima di ogni richiesta, `init_app`).
"""
import json

from flask import flash, g, redirect, render_template, request, url_for

from .models import Organizzazione, adesso, db

# (chiave, area, nome, descrizione, icona, endpoint)
CATALOGO = [
    ("lavorazioni", "Operatività", "Lavorazioni esterne",
     "Pagina Lavorazioni con avanzamento dei partner e solleciti per i ritardi.", "chiave",
     ("main.lavorazioni", "main.sollecito_pagina", "main.sollecito")),
    ("preparazione", "Operatività", "Preparazione per la consegna",
     "Pagina Preparazioni, \"Metti in preparazione\" e orari a slot.", "brilla",
     ("main.preparazione", "main.avvia_preparazione", "main.scadenza_preparazione")),
    ("consegne", "Operatività", "Calendario consegne",
     "Appuntamenti di consegna al cliente finale nella pagina Consegne.", "bandiera",
     ("main.consegne", "main.appuntamento_consegna")),
    ("danni", "Operatività", "Danni",
     "Segnalazione dei danni con foto, pagina Danni e verifica della riparazione.", "attenzione",
     ("main.danni", "main.nuovo_danno", "main.danno", "main.risolvi_danno")),
    ("ddt_multiplo", "Documenti", "DDT multiplo",
     "Un solo DDT per più auto che partono insieme.", "doc",
     ("main.ddt_multiplo", "main.ddt_multiplo_raccolta", "main.api_ddt_multiplo")),
    ("trasferimento", "Documenti", "Trasferimento ad altro dealer",
     "Passa un'auto a un'altra concessionaria Getvingo con il suo adesivo.", "camion",
     ("main.trasferisci_veicolo", "main.cerca_dealer")),
    ("trova_auto", "Piazzale", "Trova l'auto",
     "Freccia e distanza per raggiungere l'auto in piazzale dal telefono.", "pin",
     ("main.trova",)),
    ("calendario", "Piazzale", "Calendario completo",
     "Mese a griglia con preparazioni e fine lavori.", "orologio",
     ("main.calendario_completo",)),
    ("statistiche", "Analisi", "Statistiche",
     "Movimentazioni, stock, consegne, tempi delle fasi e fornitori.", "cronometro",
     ("main.analisi",)),
    ("assistente_ia", "Strumenti", "Assistente IA",
     "Dettatura del DDT e chat sui mezzi (serve la chiave Anthropic).", "mic",
     ("main.assistente_ddt", "main.assistente_chat")),
    ("import_gestionale", "Strumenti", "Import dal gestionale",
     "Caricamento delle anagrafiche delle auto da file CSV.", "carica",
     ("admin.importa",)),
    ("catalogo", "Strumenti", "Catalogo e uniforma dati",
     "Catalogo delle vetture, loghi dal catalogo e correzione dei dati già caricati.", "archivio",
     ("admin.catalogo", "admin.catalogo_loghi", "admin.uniforma_auto")),
    ("adesivi_telefono", "Strumenti", "Scrivi adesivi dal telefono",
     "Scrittura degli adesivi NFC da Android e link da scrivere con iPhone.", "nfc",
     ("admin.scrivi_adesivi", "admin.registra_adesivo", "admin.adesivi_iphone")),
    ("strumenti_test", "Strumenti", "Strumenti per i test",
     "Vedi il portale come…, firme facoltative, vetture di prova e Svuota.", "gestione",
     ("admin.vedi_come", "admin.firme_facoltative", "admin.carica_prova", "admin.svuota")),
]
CHIAVI = [c[0] for c in CATALOGO]
NOMI = {c[0]: c[2] for c in CATALOGO}
_PER_ENDPOINT = {ep: c[0] for c in CATALOGO for ep in c[5]}
STORIA_MAX = 40


def _leggi(org):
    try:
        dati = json.loads(org.funzioni or "{}")
    except (TypeError, ValueError):
        dati = {}
    if not isinstance(dati, dict):
        dati = {}
    dati.setdefault("stato", {})
    dati.setdefault("storia", [])
    return dati


def stato(org):
    """{chiave: acceso?} per tutte le funzioni del catalogo (quelle mai toccate sono accese)."""
    salvato = _leggi(org)["stato"]
    return {k: bool(salvato.get(k, True)) for k in CHIAVI}


def storia(org):
    return list(reversed(_leggi(org)["storia"]))


def attive(org):
    return sum(stato(org).values())


def imposta(org, nuovo, chi):
    """Salva lo stato nuovo ({chiave: bool}) e annota ogni cambio nella storia. Ritorna i cambi fatti."""
    dati = _leggi(org)
    prima = stato(org)
    cambi = []
    for k, acceso in nuovo.items():
        if k in prima and prima[k] != bool(acceso):
            dati["stato"][k] = bool(acceso)
            cambi.append((k, bool(acceso)))
            dati["storia"].append({"quando": adesso().strftime("%d/%m/%Y %H:%M"), "chi": chi,
                                   "funzione": k, "accesa": bool(acceso)})
    dati["storia"] = dati["storia"][-STORIA_MAX:]
    if cambi:
        org.funzioni = json.dumps(dati, ensure_ascii=False)
    return cambi


def accesa(chiave):
    """Per la concessionaria di chi sta usando il portale (senza utente: tutto acceso)."""
    if "_funzioni" not in g:
        utente = g.get("utente")
        g._funzioni = stato(utente.organizzazione) if utente is not None else None
    return True if g._funzioni is None else g._funzioni.get(chiave, True)


def init_app(app):
    app.jinja_env.globals["funzione"] = accesa

    @app.before_request
    def blocca_funzioni_spente():
        chiave = _PER_ENDPOINT.get(request.endpoint or "")
        if chiave is None or g.get("utente") is None or accesa(chiave):
            return None
        messaggio = (f"Per {g.utente.organizzazione.nome} questa funzione è spenta: "
                     "per attivarla scrivi all'assistenza Getvingo.")
        if request.path.startswith("/api/") or request.is_json:
            return {"errore": messaggio}, 403
        if request.method == "POST":
            flash(messaggio, "errore")
            return redirect(request.referrer or url_for("main.home"))
        return render_template("funzione_spenta.html", nome=NOMI[chiave], messaggio=messaggio), 403


def org_o_404(org_id):
    org = db.session.get(Organizzazione, org_id)
    if org is None:
        from flask import abort
        abort(404)
    return org
