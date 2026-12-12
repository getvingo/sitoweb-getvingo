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


def del_dealer(chiave, org_id=None):
    """La funzione è accesa per il dealer (non per la persona): per le regole automatiche, es. la preparazione
    che parte da sola al rientro da un partner (12/12/2026: Autosile senza preparazione)."""
    from flask import has_app_context
    if not has_app_context():
        return True
    org_id = org_id or g.get("org_id")
    cache = g.setdefault("_funzioni_dealer", {})
    if org_id not in cache:
        org = db.session.get(Organizzazione, org_id) if org_id else None
        cache[org_id] = None if org is None else stato(org)
    st = cache[org_id]
    return True if st is None else st.get(chiave, True)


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
    g.pop("_funzioni_dealer", None)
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
            ruoli[ruolo] = {**ruoli.get(ruolo, {}), "nome": nome, "max": massimo, "spente": spente}  # tiene i permessi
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


# ---------------------------------------------------------------- autorizzazioni per mansione (12/12/2026)
# Richiesta dell'utente: dalla dashboard amministratore, per ogni dealer, le autorizzazioni di ogni singola attività
# divise per mansione e per pacchetto. Di base valgono quelle di Utente.PERMESSI; il gestore le cambia dealer per
# dealer (salvate in "ruoli"[ruolo]["permessi"] = {azione: bool}, solo le diverse da quelle di base).
# (chiave, nome, descrizione, funzione da cui dipende o None = compresa in tutti i pacchetti)
AUTORIZZAZIONI = [
    ("predisporre", "Predisporre DDT da ritirare", "Prepara un DDT che un'altra persona prende in carico.", None),
    ("modificare_ddt", "Modificare i DDT di altri", "Anche dopo l'arrivo; il proprio, prima dell'arrivo, lo corregge sempre chi l'ha emesso.", None),
    ("modificare_auto", "Modificare i dati dell'auto", "Anagrafica: telaio, marca, modello, versione, colore, targa.", None),
    ("note_interne", "Scrivere le note interne", "Cliente, venditore, venduta il. Gli altri le leggono soltanto.", None),
    ("consegnare", "Consegnare al cliente", "Sede di consegna, targa e \"consegnata\".", None),
    ("ddt_multiplo", "Creare un DDT multiplo", "Un solo DDT per più auto che partono insieme.", "ddt_multiplo"),
    ("fornitori", "Sollecitare i partner", "Solleciti e fine prevista delle lavorazioni esterne.", "lavorazioni"),
    ("risolvere_danni", "Verificare i danni riparati", "Segna il danno come risolto con la foto della riparazione.", "danni"),
    ("orario_preparazione", "Fissare l'orario della preparazione", "Giorno e ora entro cui l'auto deve essere pronta.", "preparazione"),
    ("fissare_consegne", "Fissare le consegne", "Appuntamenti nel calendario delle consegne al cliente.", "consegne"),
    ("statistiche", "Vedere le statistiche", "Senza la sezione Persone, che resta all'amministratore.", "statistiche"),
]
NOMI_AUT = {a[0]: a[1] for a in AUTORIZZAZIONI}


# 12/12/2026: cosa fa ogni tipologia, in una riga (modulo "Aggiungi account" della dashboard amministratore)
DESCR_RUOLI = {
    "admin": "Tutto, compresa la Gestione del portale del dealer.",
    "backoffice": "Ufficio: DDT, ritiri, lavorazioni dei partner, dati delle auto.",
    "venditore": "Le sue vetture e quelle libere da vendere, note e consegne.",
    "consegne": "Sposta le auto con il DDT, ritiri e consegne al cliente.",
    "preparatore": "Prepara le auto per la consegna e verifica i danni.",
    "resp_commerciale": "Coordina vendite e consegne, vede le statistiche.",
    "fornitore": "Persona di un partner: vede solo le auto che ha da lui.",
}


def permessi_di_base(ruolo):
    from .models import Utente
    return {a[0]: ruolo == "admin" or ruolo in Utente.PERMESSI.get(a[0], ()) for a in AUTORIZZAZIONI}


def permessi(org, ruolo):
    """{azione: può?} della mansione per questo dealer (base + modifiche del gestore)."""
    if ruolo == "admin":
        return {a[0]: True for a in AUTORIZZAZIONI}
    salvati = _leggi(org).get("ruoli", {}).get(ruolo, {}).get("permessi", {})
    out = permessi_di_base(ruolo)
    out.update({k: bool(v) for k, v in salvati.items() if k in out})
    return out


def puo(utente, azione):
    """Usata da Utente.puo: l'amministratore può tutto, le altre mansioni come deciso per il loro dealer."""
    if utente.ruolo == "admin":
        return True
    from flask import has_app_context
    from .models import Utente
    org = utente.organizzazione
    if org is None or not has_app_context():
        return utente.ruolo in Utente.PERMESSI.get(azione, ())
    chiave = (org.id, utente.ruolo)
    cache = g.setdefault("_permessi", {})
    if chiave not in cache:
        perm = permessi(org, utente.ruolo)
        st = stato(org)
        spente = set(mansioni(org).get(utente.ruolo, {}).get("spente", []))
        for k, _, _, funzione in AUTORIZZAZIONI:  # funzione spenta = autorizzazione che non vale
            if funzione is not None and (not st.get(funzione, True) or funzione in spente):
                perm[k] = False
        cache[chiave] = perm
    return cache[chiave].get(azione, False)


def imposta_permessi(org, ruolo, nuovi, chi):
    """nuovi = {azione: bool} per una mansione; salva solo ciò che è diverso dalla base. Ritorna i cambi."""
    if ruolo == "admin" or ruolo not in _ruoli_noti():
        return []
    dati = _leggi(org)
    prima = permessi(org, ruolo)
    base = permessi_di_base(ruolo)
    r = dati.setdefault("ruoli", {}).setdefault(ruolo, {})
    salvati = {k: v for k, v in r.get("permessi", {}).items() if k in base}
    cambi = []
    for k, v in nuovi.items():
        if k in prima and prima[k] != bool(v):
            cambi.append((k, bool(v)))
            if bool(v) == base[k]:
                salvati.pop(k, None)
            else:
                salvati[k] = bool(v)
    if cambi:
        r["permessi"] = salvati
        dati["storia"].append({"quando": adesso().strftime("%d/%m/%Y %H:%M"), "chi": chi,
                               "funzione": "permessi:" + ruolo, "accesa": all(v for _, v in cambi),
                               "testo": f"{nome_ruolo(ruolo, org)}: " + ", ".join(
                                   f"{NOMI_AUT[k].lower()} {'sì' if v else 'no'}" for k, v in cambi)})
        dati["storia"] = dati["storia"][-STORIA_MAX:]
        org.funzioni = json.dumps(dati, ensure_ascii=False)
        g.pop("_permessi", None)
    return cambi


def imposta_funzione_mansione(org, ruolo, chiave, accesa_per_lei, chi):
    """Accende o spegne una funzione per una sola mansione del dealer. Ritorna True se è cambiato qualcosa."""
    m = mansioni(org).get(ruolo)
    if m is None or chiave not in CHIAVI:
        return False
    spente = set(m["spente"])
    if accesa_per_lei:
        spente.discard(chiave)
    else:
        spente.add(chiave)
    return imposta_mansioni(org, {ruolo: {"nome": m["nome"], "max": m["max"], "spente": sorted(spente)}}, chi) > 0


def _ruoli_noti():
    from .models import Utente
    return Utente.RUOLI


def pacchetti_delle_funzioni():
    """[(Piano, {funzioni accese})] in ordine e {funzione: nome del primo pacchetto che la comprende}."""
    from .models import Piano
    piani = []
    for p in Piano.query.order_by(Piano.ordine, Piano.id):
        try:
            st = json.loads(p.funzioni or "{}")
        except ValueError:
            st = {}
        piani.append((p, {k for k in CHIAVI if st.get(k, True)}))
    primo = {}
    for k in CHIAVI:
        primo[k] = next((p.nome for p, accese in piani if k in accese), None)
    return piani, primo


def pacchetto_del_dealer(org, piani):
    """Il pacchetto del dealer ("Pro (su misura)" → Pro), o None."""
    nome = (org.piano or "").replace("(su misura)", "").strip()
    return next((p for p, _ in piani if p.nome == nome), None)


def attivita_per_mansione(org, ruolo):
    """Attività della mansione divise per pacchetto: [(titolo, [righe])]. Ogni riga: tipo (funzione/autorizzazione),
    chiave, nome, descrizione, attiva per la mansione, bloccata (spenta per tutto il dealer), oltre (non nel pacchetto
    del dealer), pacchetto."""
    from .models import Utente
    piani, primo = pacchetti_delle_funzioni()
    suo = pacchetto_del_dealer(org, piani)
    ordine = {p.nome: i for i, (p, _) in enumerate(piani)}
    livello_suo = ordine.get(suo.nome) if suo else None
    st = stato(org)
    m = mansioni(org).get(ruolo, {"spente": []})
    perm = permessi(org, ruolo) if ruolo in Utente.RUOLI_INTERNI else {}
    in_tutti = [k for k in CHIAVI if piani and all(k in acc for _, acc in piani)]

    def gruppo_di(funzione):
        if funzione is None or funzione in in_tutti or not piani:  # senza pacchetti creati: niente gruppi
            return "tutti"
        return primo.get(funzione) or "fuori"

    righe = []
    for chiave, area, nome, descr, icona, _ in CATALOGO:
        righe.append(dict(tipo="funzione", chiave=chiave, nome=nome, descrizione=descr, icona=icona,
                          attiva=st[chiave] and chiave not in m["spente"], bloccata=not st[chiave],
                          gruppo=gruppo_di(chiave)))
    if ruolo in Utente.RUOLI_INTERNI:
        for chiave, nome, descr, funzione in AUTORIZZAZIONI:
            spenta = funzione is not None and (not st[funzione] or funzione in m["spente"])
            righe.append(dict(tipo="autorizzazione", chiave=chiave, nome=nome, descrizione=descr, icona="chiave",
                              attiva=perm.get(chiave, False) and not spenta, bloccata=spenta, fissa=ruolo == "admin",
                              funzione=NOMI.get(funzione), gruppo=gruppo_di(funzione)))
    # 12/12/2026, richiesta dell'utente ("attenzione ai nomi dei pacchetti"): il gruppo dice in quali pacchetti c'è,
    # con i nomi veri (es. "Pro e Max", "Solo Max"), non "Dal pacchetto Pro" che sembrava solo Pro
    nomi = [p.nome for p, _ in piani]

    def in_quali(i):
        resto = nomi[i:]
        return "Solo " + resto[0] if len(resto) == 1 else ", ".join(resto[:-1]) + " e " + resto[-1]
    titoli = [("tutti", "In tutti i pacchetti" + (f" ({', '.join(nomi[:-1])} e {nomi[-1]})" if len(nomi) > 1 else ""))] + \
             [(n, in_quali(i)) for i, n in enumerate(nomi)] + [("fuori", "In nessun pacchetto")]
    out = []
    for g_chiave, titolo in titoli:
        voci = [r for r in righe if r["gruppo"] == g_chiave]
        if not voci:
            continue
        oltre = (livello_suo is not None and g_chiave in ordine and ordine[g_chiave] > livello_suo) or g_chiave == "fuori"
        for r in voci:
            r["oltre"] = oltre or (g_chiave == "fuori")
        out.append((titolo, voci, oltre))
    return out, suo
