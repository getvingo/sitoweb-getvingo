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
    ("file", "Analisi", "Generazione file",
     "Scarica in Excel i veicoli, i DDT e le auto consegnate del periodo.", "carica",
     ("main.esporta",)),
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


# ---------------------------------------------------------------- mansioni (02/12/2026)
# Per ogni concessionaria il gestore può rinominare una mansione (es. "Piazzalista" al posto di "Consegne"),
# fissare quanti account può avere e spegnere funzioni solo per lei. Salvato in "ruoli" dello stesso JSON.

def mansioni(org):
    """{ruolo: {"nome", "nome_base", "max", "spente"}} per tutte le mansioni (interne + partner)."""
    from .models import Utente
    salvate = _leggi(org).get("ruoli", {})
    out = {}
    globali = nomi_globali()
    for ruolo in Utente.RUOLI:
        base = globali.get(ruolo, Utente.RUOLI[ruolo])
        r = salvate.get(ruolo, {})
        out[ruolo] = {"nome": (r.get("nome") or "").strip() or base, "nome_base": base,
                      "max": r.get("max"), "spente": [k for k in r.get("spente", []) if k in CHIAVI]}
    return out


def imposta_mansioni(org, nuove, chi):
    """nuove = {ruolo: {"nome", "max", "spente"}}; annota i cambi nella storia. Ritorna quanti cambi."""
    dati = _leggi(org)
    prima = mansioni(org)
    ruoli = dati.setdefault("ruoli", {})
    cambi = 0
    for ruolo, v in nuove.items():
        if ruolo not in prima:
            continue
        nome = (v.get("nome") or "").strip()[:40]
        nome = "" if nome == prima[ruolo]["nome_base"] else nome
        massimo = v.get("max")
        spente = sorted(k for k in v.get("spente", []) if k in CHIAVI)
        vecchio = prima[ruolo]
        if (nome or vecchio["nome_base"]) != vecchio["nome"] or massimo != vecchio["max"] or spente != sorted(vecchio["spente"]):
            ruoli[ruolo] = {"nome": nome, "max": massimo, "spente": spente}
            cambi += 1
            dati["storia"].append({"quando": adesso().strftime("%d/%m/%Y %H:%M"), "chi": chi,
                                   "funzione": "mansione:" + ruolo, "accesa": True,
                                   "testo": f"Mansione {nome or vecchio['nome_base']}: "
                                            f"{'max ' + str(massimo) + ' account' if massimo else 'account illimitati'}"
                                            f"{', spente: ' + ', '.join(NOMI[k] for k in spente) if spente else ''}"})
    if cambi:
        dati["storia"] = dati["storia"][-STORIA_MAX:]
        org.funzioni = json.dumps(dati, ensure_ascii=False)
    return cambi


def nomi_globali():
    """Nomi delle mansioni validi per tutto il portale (console → Glossario); mancanti = quelli di Getvingo."""
    from .models import Organizzazione, Utente
    if "_nomi_globali" not in g:
        org = Organizzazione.query.filter_by(piattaforma=True).execution_options(tutte_le_organizzazioni=True).first()
        try:
            salvati = json.loads(org.impostazioni or "{}").get("nomi_ruoli", {}) if org else {}
        except ValueError:
            salvati = {}
        g._nomi_globali = {k: (salvati.get(k) or "").strip() or v for k, v in Utente.RUOLI.items()}
    return g._nomi_globali


def nome_ruolo(ruolo, org=None):
    """Nome della mansione: quello scelto per la concessionaria, altrimenti quello del portale (Glossario)."""
    from .models import Utente
    if org is None:
        utente = g.get("utente")
        org = utente.organizzazione if utente is not None else None
    globali = nomi_globali()
    if org is None or org.piattaforma:
        return globali.get(ruolo, Utente.RUOLI.get(ruolo, ruolo))
    if "_mansioni" not in g or g._mansioni[0] != org.id:
        g._mansioni = (org.id, mansioni(org))
    m = g._mansioni[1].get(ruolo, {})
    return m.get("nome") if m.get("nome") and m.get("nome") != m.get("nome_base") else globali.get(ruolo, ruolo)


def ruoli_attivi(org):
    """Mansioni comprese nel pacchetto del cliente (l'amministratore c'è sempre). None = tutte."""
    lista = _leggi(org).get("ruoli_attivi")
    return None if lista is None else set(lista) | {"admin"}


def imposta_ruoli_attivi(org, lista, chi):
    from .models import Utente
    dati = _leggi(org)
    nuovi = None if lista is None else sorted(set(lista) & set(Utente.RUOLI) - {"admin"})
    if dati.get("ruoli_attivi") != nuovi:
        dati["ruoli_attivi"] = nuovi
        dati["storia"].append({"quando": adesso().strftime("%d/%m/%Y %H:%M"), "chi": chi, "funzione": "ruoli", "accesa": True,
                               "testo": "Mansioni comprese: " + (", ".join(nome_ruolo(r, org) for r in nuovi) if nuovi is not None else "tutte")})
        dati["storia"] = dati["storia"][-STORIA_MAX:]
        org.funzioni = json.dumps(dati, ensure_ascii=False)
        return True
    return False


def posti_mansione(org, ruolo):
    """(account attivi con quella mansione, massimo o None)."""
    from .models import Utente
    n = Utente.query.filter_by(org_id=org.id, ruolo=ruolo, attivo=True, supporto=False, eliminato=False) \
        .execution_options(tutte_le_organizzazioni=True).count()
    return n, mansioni(org)[ruolo]["max"] if ruolo in mansioni(org) else None


def controlla_posti(org, ruolo, escluso_id=None):
    """Errore (testo) se la mansione ha già tutti gli account previsti, altrimenti None."""
    from .models import Utente
    attivi = ruoli_attivi(org)
    if attivi is not None and ruolo not in attivi:
        return (f"La mansione {nome_ruolo(ruolo, org)} non è compresa nel vostro pacchetto Getvingo: "
                "per aggiungerla chiedete a Getvingo di passare a un pacchetto superiore.")
    massimo = mansioni(org).get(ruolo, {}).get("max")
    if not massimo:
        return None
    q = Utente.query.filter_by(org_id=org.id, ruolo=ruolo, attivo=True, supporto=False, eliminato=False) \
        .execution_options(tutte_le_organizzazioni=True)
    if escluso_id:
        q = q.filter(Utente.id != escluso_id)
    if q.count() >= massimo:
        return (f"Avete già {massimo} account con la mansione {nome_ruolo(ruolo, org)}: è il numero previsto dal "
                "vostro contratto. Disattivane uno o chiedi a Getvingo di aumentarli.")
    return None


def accesa(chiave):
    """Per la concessionaria e la mansione di chi sta usando il portale (senza utente: tutto acceso)."""
    if "_funzioni" not in g:
        utente = g.get("utente")
        if utente is None or utente.organizzazione.piattaforma:
            g._funzioni = None
        else:
            st = stato(utente.organizzazione)
            for k in mansioni(utente.organizzazione).get(utente.ruolo, {}).get("spente", []):
                st[k] = False
            g._funzioni = st
    return True if g._funzioni is None else g._funzioni.get(chiave, True)


def init_app(app):
    app.jinja_env.globals["funzione"] = accesa
    app.jinja_env.globals["nome_ruolo"] = nome_ruolo

    @app.before_request
    def blocca_funzioni_spente():
        chiave = _PER_ENDPOINT.get(request.endpoint or "")
        if chiave is None or g.get("utente") is None or accesa(chiave):
            return None
        messaggio = (f"Per {g.utente.organizzazione.nome} questa funzione è spenta"
                     f"{'' if stato(g.utente.organizzazione).get(chiave, True) is False else ' per la tua mansione'}: "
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
