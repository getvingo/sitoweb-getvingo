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
    # 26/12/2026: prima era «Calendario completo» in Piazzale e non si trovava; ora sta sotto la preparazione
    ("calendario", "Operatività", "Calendario di lavorazioni e preparazioni",
     "Elenco o calendario in Lavorazioni e Preparazioni, più il calendario in Panoramica. Le preparazioni ci sono solo "
     "con «Preparazione per la consegna» accesa.", "orologio",
     ("main.calendario_completo",)),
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
     "Passa un veicolo a un altro dealer Getvingo, che lo accetta e tiene lo stesso adesivo.", "camion",
     ("main.trasferisci_veicolo", "main.trasferimenti", "main.decidi_trasferimento")),
    ("trova_auto", "Piazzale", "Trova l'auto",
     "Freccia e distanza per raggiungere l'auto in piazzale dal telefono.", "pin",
     ("main.trova",)),
    ("statistiche", "Analisi", "Statistiche",
     "Movimentazioni, stock, consegne, tempi delle fasi e partner.", "cronometro",
     ("main.analisi",)),
    ("file", "Analisi", "Generazione file",
     "Scarica in Excel i veicoli, i DDT e le auto consegnate del periodo.", "carica",
     ("main.esporta",)),
    ("assistente_ia", "Strumenti", "Assistente IA",
     "Dettatura del DDT e chat sui mezzi (serve la chiave Anthropic).", "mic",
     ("main.assistente_ddt", "main.assistente_chat")),
    ("import_gestionale", "Strumenti", "Import dal gestionale",
     "Caricamento delle anagrafiche delle auto da file CSV (i veicoli fatturati da Excel sono in tutti i pacchetti).", "carica",
     ("admin.importa",)),
    ("catalogo", "Strumenti", "Catalogo e uniforma dati",
     "Catalogo dei veicoli, loghi dal catalogo e correzione dei dati già caricati.", "archivio",
     ("admin.catalogo", "admin.catalogo_loghi", "admin.uniforma_auto")),
    ("adesivi_telefono", "Strumenti", "Scrivi adesivi dal telefono",
     "Scrittura degli adesivi NFC da Android e link da scrivere con iPhone.", "nfc",
     ("admin.scrivi_adesivi", "admin.registra_adesivo", "admin.adesivi_iphone")),
    ("strumenti_test", "Strumenti", "Strumenti per i test",
     "Vedi il portale come…, firme facoltative, veicoli di prova e Svuota.", "gestione",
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
    """{tipologia: {"nome", "nome_base", "base", "extra", "max", "spente"}} per tutte le tipologie del dealer: quelle
    di Getvingo (interne + partner) e quelle in più create dal gestore (12/12/2026 notte), subito dopo la loro base."""
    from .models import Utente
    salvate = _leggi(org).get("ruoli", {})
    piu = extra(org)
    out = {}
    globali = nomi_globali()
    for chiave in ordine_tipologie(org):
        base_r = piu[chiave]["base"] if chiave in piu else chiave
        base = globali.get(base_r, Utente.RUOLI[base_r])
        r = salvate.get(chiave, {})
        nome = piu[chiave]["nome"] if chiave in piu else (r.get("nome") or "").strip() or base
        out[chiave] = {"nome": nome, "nome_base": base, "base": base_r, "extra": chiave in piu,
                       "max": r.get("max"), "spente": [k for k in r.get("spente", []) if k in CHIAVI]}
    return out


# ---------------------------------------------------------------- tipologie in più (12/12/2026 notte)
# Richiesta dell'utente: per ogni dealer si creano tipologie di account in più, ognuna con le sue autorizzazioni
# (es. due Preparatore: "Lavaggio" e "Preparazione elettronica"). Ognuna poggia su una tipologia di Getvingo (base):
# Utente.ruolo resta la base (statistiche uguali per tutti i dealer), Utente.tipologia è la chiave della tipologia in
# più ("t1", "t2"…). Salvate in "extra" = {chiave: {"nome", "base"}}; nome, massimo, funzioni spente e autorizzazioni
# come le altre in "ruoli"[chiave].

def extra(org):
    """{chiave: {"nome", "base"}} delle tipologie in più del dealer."""
    from .models import Utente
    salvate = _leggi(org).get("extra", {}) if org is not None else {}
    return {k: v for k, v in salvate.items() if isinstance(v, dict) and v.get("base") in Utente.RUOLI
            and v.get("base") != "admin" and (v.get("nome") or "").strip()}


def ordine_tipologie(org):
    """Chiavi di tutte le tipologie: prima quelle di Getvingo, poi i ruoli nuovi. 13/12/2026 sera, richiesta
    dell'utente: un ruolo nuovo è un ruolo a sé, non una "sottocategoria" messa sotto la sua base; i ruoli dei
    partner restano in fondo, dopo il Partner lavorazioni."""
    from .models import Utente
    piu = extra(org)
    interni = [r for r in Utente.RUOLI if r != "fornitore"]
    return (interni + [k for k, v in piu.items() if v["base"] != "fornitore"]
            + ["fornitore"] + [k for k, v in piu.items() if v["base"] == "fornitore"])


# 13/12/2026 sera, richiesta dell'utente: ruoli nuovi "a piacimento", con cosa possono e non possono fare. Oltre alle
# autorizzazioni, le sezioni del portale che il ruolo vede (le altre si spengono solo per lui, come in «Cosa può fare»)
SEZIONI_RUOLO = ["lavorazioni", "preparazione", "consegne", "danni", "ddt_multiplo", "trasferimento", "trova_auto",
                 "calendario", "statistiche", "file", "assistente_ia"]
# pagina iniziale e menu di un ruolo nuovo: per Getvingo è la sua tipologia di base (statistiche uguali per tutti)
PAGINE_INIZIALI = {"backoffice": "Ufficio: DDT, ritiri, lavorazioni e dati delle auto",
                   "consegne": "Spostamenti: tocca l'adesivo, ritiri e consegne",
                   "preparatore": "Preparazione delle auto per la consegna",
                   "venditore": "Vendite: i suoi veicoli e quelli liberi",
                   "resp_commerciale": "Coordinamento di vendite e consegne"}


def base_di(chiave, org=None):
    """La tipologia di Getvingo su cui poggia (per quelle di Getvingo, se stessa); None se non esiste."""
    from .models import Utente
    if chiave in Utente.RUOLI:
        return chiave
    return extra(org).get(chiave, {}).get("base")


def chiave_di(utente):
    """La tipologia dell'account: quella in più se c'è ancora, altrimenti la sua tipologia di Getvingo."""
    t = getattr(utente, "tipologia", None)
    if t and utente.organizzazione is not None and t in extra(utente.organizzazione):
        return t
    return utente.ruolo


def applica_tipologia(utente, chiave, org):
    """Mette all'account la tipologia scelta: ruolo = la base, tipologia = la chiave se è una in più."""
    base = base_di(chiave, org)
    if base is None:
        raise ValueError(chiave)
    utente.ruolo = base
    utente.tipologia = "" if chiave == base else chiave


def crea_tipologia(org, base, nome, chi):
    """Nuova tipologia in più per il dealer. Ritorna la chiave."""
    from .models import Utente
    nome = (nome or "").strip()[:40]
    if base not in Utente.RUOLI or base == "admin" or not nome:
        raise ValueError("base o nome")
    dati = _leggi(org)
    piu = dati.setdefault("extra", {})
    n = 1 + max([int(k[1:]) for k in piu if k.startswith("t") and k[1:].isdigit()] or [0])
    chiave = f"t{n}"
    piu[chiave] = {"nome": nome, "base": base}
    dati["storia"].append({"quando": adesso().strftime("%d/%m/%Y %H:%M"), "chi": chi, "funzione": "tipologia:" + chiave,
                           "accesa": True, "testo": f"Nuovo ruolo {nome} (pagina iniziale come {nome_ruolo(base, org)})"})
    dati["storia"] = dati["storia"][-STORIA_MAX:]
    org.funzioni = json.dumps(dati, ensure_ascii=False)
    g.pop("_mansioni", None)
    return chiave


def tipologie_globali():
    """12/12/2026, richiesta dell'utente: tipologie di account create dalla console per tutti i dealer; ogni dealer
    le ha solo se il gestore le accende (scheda Utenze). {"g1": {"nome", "base"}} nelle impostazioni della console."""
    from . import console
    from .models import Utente
    _, dati = console.impostazioni()
    voci = dati.get("tipologie_globali", {})
    return {k: v for k, v in voci.items() if isinstance(v, dict) and v.get("base") in Utente.RUOLI
            and v.get("base") != "admin" and (v.get("nome") or "").strip()}


def crea_globale(base, nome, permessi_scelti=None, spente=None):
    """13/12/2026, richiesta dell'utente: ogni tipologia di Getvingo ha anche i suoi permessi (permessi_scelti =
    {azione: bool}); valgono per ogni dealer che la accende (copiati in attiva_globale)."""
    from . import console
    from .models import Utente
    nome = (nome or "").strip()[:40]
    if base not in Utente.RUOLI or base == "admin" or not nome:
        raise ValueError("base o nome")
    org, dati = console.impostazioni()
    voci = dati.setdefault("tipologie_globali", {})
    n = 1 + max([int(k[1:]) for k in voci if k[1:].isdigit()] or [0])
    chiave = f"g{n}"
    voci[chiave] = {"nome": nome, "base": base}
    if permessi_scelti is not None:
        voci[chiave]["permessi"] = _solo_diversi(base, permessi_scelti)
    if spente is not None:
        voci[chiave]["spente"] = sorted(k for k in spente if k in SEZIONI_RUOLO)
    org.impostazioni = json.dumps(dati, ensure_ascii=False)
    return chiave


def _solo_diversi(base, scelti):
    """Dei permessi scelti si salvano solo quelli diversi dalla tipologia di base."""
    di_base = permessi_di_base(base)
    return {k: bool(v) for k, v in scelti.items() if k in di_base and bool(v) != di_base[k]}


def permessi_globale(chiave):
    """{azione: può?} di una tipologia di Getvingo: quelli della base più le sue differenze."""
    voce = tipologie_globali().get(chiave)
    if voce is None:
        return {}
    out = permessi_di_base(voce["base"])
    out.update({k: bool(v) for k, v in (voce.get("permessi") or {}).items() if k in out})
    return out


def modifica_globale(chiave, nome=None, permessi_scelti=None, applica_ai_dealer=False, chi="", spente=None):
    """Rinomina e/o cambia i permessi di una tipologia di Getvingo. Con applica_ai_dealer i dealer che l'hanno già
    accesa prendono i permessi nuovi (altrimenti tengono i loro). Ritorna i dealer aggiornati."""
    from . import console
    from .models import Organizzazione
    org, dati = console.impostazioni()
    voce = dati.get("tipologie_globali", {}).get(chiave)
    if voce is None:
        raise ValueError(chiave)
    nome = (nome or "").strip()[:40]
    if nome:
        voce["nome"] = nome
    if permessi_scelti is not None:
        voce["permessi"] = _solo_diversi(voce["base"], permessi_scelti)
    if spente is not None:
        voce["spente"] = sorted(k for k in spente if k in SEZIONI_RUOLO)
    org.impostazioni = json.dumps(dati, ensure_ascii=False)
    aggiornati = []
    if applica_ai_dealer and (permessi_scelti is not None or spente is not None):
        for o in Organizzazione.query.filter(Organizzazione.piattaforma.isnot(True)):
            if chiave in extra(o):
                if permessi_scelti is not None:
                    imposta_permessi(o, chiave, permessi_globale(chiave), chi)
                if spente is not None:
                    m = mansioni(o).get(chiave)
                    if m is not None:
                        altre = [k for k in m["spente"] if k not in SEZIONI_RUOLO]
                        imposta_mansioni(o, {chiave: {"nome": m["nome"], "max": m["max"], "spente": sorted(altre + voce["spente"])}}, chi)
                aggiornati.append(o)
    return aggiornati


def togli_globale(chiave):
    """Toglie la tipologia dall'elenco di Getvingo: i dealer che l'hanno già accesa la tengono."""
    from . import console
    org, dati = console.impostazioni()
    if dati.get("tipologie_globali", {}).pop(chiave, None) is None:
        return False
    org.impostazioni = json.dumps(dati, ensure_ascii=False)
    return True


def attiva_globale(org, chiave, chi):
    """Accende per il dealer una tipologia di Getvingo: la copia tra le sue tipologie in più con la stessa chiave."""
    voce = tipologie_globali().get(chiave)
    if voce is None:
        raise ValueError(chiave)
    dati = _leggi(org)
    piu = dati.setdefault("extra", {})
    if chiave in piu:
        return False
    piu[chiave] = {"nome": voce["nome"], "base": voce["base"], "globale": True}
    if voce.get("permessi"):  # 13/12/2026: i permessi decisi per la tipologia di Getvingo
        dati.setdefault("ruoli", {}).setdefault(chiave, {})["permessi"] = dict(voce["permessi"])
    if voce.get("spente"):  # 13/12/2026 sera: le sezioni che il ruolo non vede
        dati.setdefault("ruoli", {}).setdefault(chiave, {})["spente"] = list(voce["spente"])
    dati["storia"].append({"quando": adesso().strftime("%d/%m/%Y %H:%M"), "chi": chi, "funzione": "tipologia:" + chiave,
                           "accesa": True, "testo": f"Tipologia di Getvingo {voce['nome']} accesa"})
    dati["storia"] = dati["storia"][-STORIA_MAX:]
    org.funzioni = json.dumps(dati, ensure_ascii=False)
    g.pop("_mansioni", None)
    return True


def rinomina_tipologia(org, chiave, nome, chi):
    dati = _leggi(org)
    nome = (nome or "").strip()[:40]
    voce = dati.get("extra", {}).get(chiave)
    if not voce or not nome or nome == voce.get("nome"):
        return False
    voce["nome"] = nome
    org.funzioni = json.dumps(dati, ensure_ascii=False)
    g.pop("_mansioni", None)
    return True


def togli_tipologia(org, chiave, chi):
    """Toglie una tipologia in più (senza account attivi): gli account disattivati tornano alla base."""
    from .models import Utente
    dati = _leggi(org)
    voce = dati.get("extra", {}).pop(chiave, None)
    if voce is None:
        return False
    dati.get("ruoli", {}).pop(chiave, None)
    for u in Utente.query.filter_by(org_id=org.id, tipologia=chiave).execution_options(tutte_le_organizzazioni=True):
        u.tipologia = ""
    dati["storia"].append({"quando": adesso().strftime("%d/%m/%Y %H:%M"), "chi": chi, "funzione": "tipologia:" + chiave,
                           "accesa": False, "testo": f"Tipologia {voce.get('nome')} tolta"})
    dati["storia"] = dati["storia"][-STORIA_MAX:]
    org.funzioni = json.dumps(dati, ensure_ascii=False)
    g.pop("_mansioni", None)
    g.pop("_permessi", None)
    return True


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
    return m.get("nome") or globali.get(ruolo, ruolo)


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


def _account_della(org, chiave):
    """Account attivi della tipologia (le tipologie di Getvingo senza quelli passati a una tipologia in più)."""
    from .models import Utente
    q = Utente.query.filter_by(org_id=org.id, attivo=True, supporto=False, eliminato=False) \
        .execution_options(tutte_le_organizzazioni=True)
    piu = extra(org)
    if chiave in piu:
        return q.filter(Utente.tipologia == chiave)
    q = q.filter(Utente.ruolo == chiave)
    if piu:
        q = q.filter(db.or_(Utente.tipologia.is_(None), Utente.tipologia.notin_(list(piu))))
    return q


def posti_mansione(org, ruolo):
    """(account attivi con quella tipologia, massimo o None)."""
    n = _account_della(org, ruolo).count()
    m = mansioni(org)
    return n, m[ruolo]["max"] if ruolo in m else None


def controlla_posti(org, ruolo, escluso_id=None):
    """Errore (testo) se la mansione ha già tutti gli account previsti, altrimenti None."""
    from .models import Utente
    attivi = ruoli_attivi(org)
    if attivi is not None and base_di(ruolo, org) not in attivi:
        return (f"La mansione {nome_ruolo(ruolo, org)} non è compresa nel vostro pacchetto Getvingo: "
                "per aggiungerla chiedete a Getvingo di passare a un pacchetto superiore.")
    massimo = mansioni(org).get(ruolo, {}).get("max")
    if not massimo:
        return None
    q = _account_della(org, ruolo)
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
            dealer = dict(st)
            for k in mansioni(utente.organizzazione).get(chiave_di(utente), {}).get("spente", []):
                st[k] = False
            # 16/12/2026: le scelte fatte per il singolo account vincono sulla tipologia (mai su ciò che è spento
            # per tutto il dealer)
            for k, v in su_misura(utente.organizzazione, utente.id).get("funzioni", {}).items():
                if k in st:
                    st[k] = bool(v) and dealer.get(k, True)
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

    init_pagine(app)  # 18/12/2026: pagine diverse per ogni mansione dal computer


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
# 16/12/2026, richiesta dell'utente ("nei partner lavorazioni non vedo come attivare o disattivare tutto, per esempio la
# presa in carico dei DDT assegnati e partire"): cosa può fare una persona di un partner. Di base tutto sì.
AUTORIZZAZIONI_PARTNER = [
    ("prendere_in_carico", "Prendere in carico i DDT assegnati e partire", "Il ritiro preparato per lui: firma, scorre e parte con il veicolo.", None),
    ("emettere_ddt", "Far partire un veicolo con un DDT nuovo", "Dal tocco dell'adesivo o da Nuovo DDT, verso un altro luogo; anche il rientro fatto sul posto.", None),
    # 17/12/2026, richiesta dell'utente: un partner manda il veicolo a un altro partner della rete del dealer
    ("ddt_verso_partner", "Mandare un veicolo a un altro partner del dealer",
     "Con un DDT nuovo verso un'altra carrozzeria, officina o allestitore della rete. Spento: il partner riporta "
     "i veicoli solo alle sedi del dealer.", None),
    ("ricevere", "Confermare l'arrivo dei veicoli", "Chiude il DDT quando il veicolo arriva da lui.", None),
    ("fine_lavori", "Segnare i lavori finiti", "E preparare il DDT di rientro verso il dealer.", "lavorazioni"),
    ("rispondere_solleciti", "Rispondere ai solleciti", "Motivo del ritardo e nuova fine prevista.", "lavorazioni"),
    ("segnalare_danni", "Segnalare danni", "Con foto e zona del veicolo.", "danni"),
]
NOMI_AUT = {a[0]: a[1] for a in AUTORIZZAZIONI + AUTORIZZAZIONI_PARTNER}
CHIAVI_PARTNER = {a[0] for a in AUTORIZZAZIONI_PARTNER}
# autorizzazioni dei partner spente finché il gestore non le accende (le altre sono accese di base)
PARTNER_SPENTE_DI_BASE = {"ddt_verso_partner"}


def autorizzazioni_di(base):
    """Le autorizzazioni che valgono per una tipologia: quelle del partner o quelle dei dipendenti."""
    return AUTORIZZAZIONI_PARTNER if base == "fornitore" else AUTORIZZAZIONI


# 12/12/2026: cosa fa ogni tipologia, in una riga (modulo "Aggiungi account" della dashboard amministratore)
DESCR_RUOLI = {
    "admin": "Tutto, compresa la Gestione del portale del dealer.",
    "backoffice": "Ufficio: DDT, ritiri, lavorazioni dei partner, dati delle auto.",
    "venditore": "I suoi veicoli e quelli liberi da vendere, note e consegne.",
    "consegne": "Sposta le auto con il DDT, ritiri e consegne al cliente.",
    "preparatore": "Prepara le auto per la consegna e verifica i danni.",
    "resp_commerciale": "Coordina vendite e consegne, vede le statistiche.",
    "fornitore": "Persona di un partner: vede solo le auto che ha da lui.",
}


def permessi_di_base(ruolo):
    from .models import Utente
    if ruolo == "fornitore":
        return {a[0]: a[0] not in PARTNER_SPENTE_DI_BASE for a in AUTORIZZAZIONI_PARTNER}
    return {a[0]: ruolo == "admin" or ruolo in Utente.PERMESSI.get(a[0], ()) for a in AUTORIZZAZIONI}


def permessi(org, ruolo):
    """{azione: può?} della tipologia per questo dealer (base + modifiche del gestore)."""
    base = base_di(ruolo, org) or ruolo
    if base == "admin":
        return {a[0]: True for a in AUTORIZZAZIONI}
    salvati = _leggi(org).get("ruoli", {}).get(ruolo, {}).get("permessi", {})
    out = permessi_di_base(base)
    out.update({k: bool(v) for k, v in salvati.items() if k in out})
    return out


def puo(utente, azione):
    """Usata da Utente.puo: l'amministratore può tutto, le altre mansioni come deciso per il loro dealer."""
    if utente.ruolo == "admin":
        return True
    from flask import has_app_context
    from .models import Utente
    org = utente.organizzazione
    if azione in CHIAVI_PARTNER and utente.ruolo != "fornitore":
        return False
    if org is None or not has_app_context():
        return (utente.ruolo == "fornitore" and azione not in PARTNER_SPENTE_DI_BASE) if azione in CHIAVI_PARTNER else utente.ruolo in Utente.PERMESSI.get(azione, ())
    tipo = chiave_di(utente)
    mio = su_misura(org, utente.id)
    chiave = (org.id, tipo, utente.id if mio else None)
    cache = g.setdefault("_permessi", {})
    if chiave not in cache:
        perm = permessi(org, tipo)
        st = stato(org)
        spente = set(mansioni(org).get(tipo, {}).get("spente", []))
        for k, v in mio.get("permessi", {}).items():
            if k in perm:
                perm[k] = bool(v)
        for k, v in mio.get("funzioni", {}).items():
            if v:
                spente.discard(k)
            else:
                spente.add(k)
        for k, _, _, funzione in autorizzazioni_di(base_di(tipo, org) or utente.ruolo):  # funzione spenta = autorizzazione che non vale
            if funzione is not None and (not st.get(funzione, True) or funzione in spente):
                perm[k] = False
        cache[chiave] = perm
    return cache[chiave].get(azione, False)


def imposta_permessi(org, ruolo, nuovi, chi):
    """nuovi = {azione: bool} per una mansione; salva solo ciò che è diverso dalla base. Ritorna i cambi."""
    if base_di(ruolo, org) in (None, "admin"):
        return []
    dati = _leggi(org)
    prima = permessi(org, ruolo)
    base = permessi_di_base(base_di(ruolo, org))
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


# ---------------------------------------------------------------- su misura per un account (16/12/2026)
# Richiesta dell'utente: "attivare e disattivare tutte le funzioni per singolo account". Le differenze dalla tipologia
# si salvano nel JSON del dealer: funzioni → utenti → {"<id>": {"funzioni": {k: bool}, "permessi": {k: bool}}}.

def su_misura(org, utente_id):
    return _leggi(org).get("utenti", {}).get(str(utente_id), {})


def imposta_su_misura(org, utente, tipo, chiave, accesa_per_lui, chi):
    """Accende o spegne una voce solo per questo account. Se torna uguale alla tipologia la differenza si toglie.
    Ritorna True se è cambiato qualcosa."""
    ruolo = chiave_di(utente)
    if tipo == "funzione":
        if chiave not in CHIAVI:
            return False
        della_tipologia = stato(org).get(chiave, True) and chiave not in mansioni(org).get(ruolo, {}).get("spente", [])
        campo = "funzioni"
    else:
        if chiave not in permessi(org, ruolo):
            return False
        della_tipologia = permessi(org, ruolo).get(chiave, False)
        campo = "permessi"
    dati = _leggi(org)
    mio = dati.setdefault("utenti", {}).setdefault(str(utente.id), {})
    voci = mio.setdefault(campo, {})
    prima = voci.get(chiave, della_tipologia)
    if bool(accesa_per_lui) == della_tipologia:
        voci.pop(chiave, None)
    else:
        voci[chiave] = bool(accesa_per_lui)
    if not voci:
        mio.pop(campo, None)
    if not mio:
        dati["utenti"].pop(str(utente.id), None)
    if prima == bool(accesa_per_lui):
        return False
    nome = NOMI.get(chiave) or NOMI_AUT.get(chiave)
    dati["storia"].append({"quando": adesso().strftime("%d/%m/%Y %H:%M"), "chi": chi, "funzione": "account:" + str(utente.id),
                           "accesa": bool(accesa_per_lui), "testo": f"{utente.nome}: {nome.lower()} {'sì' if accesa_per_lui else 'no'}"})
    dati["storia"] = dati["storia"][-STORIA_MAX:]
    org.funzioni = json.dumps(dati, ensure_ascii=False)
    g.pop("_permessi", None)
    g.pop("_funzioni", None)
    return True


def togli_su_misura(org, utente, chi):
    """Torna come la sua tipologia. Ritorna quante voci erano su misura."""
    dati = _leggi(org)
    mio = dati.get("utenti", {}).pop(str(utente.id), None) or {}
    n = sum(len(v) for v in mio.values())
    if n:
        dati["storia"].append({"quando": adesso().strftime("%d/%m/%Y %H:%M"), "chi": chi, "funzione": "account:" + str(utente.id),
                               "accesa": True, "testo": f"{utente.nome}: di nuovo come la sua tipologia"})
        dati["storia"] = dati["storia"][-STORIA_MAX:]
        org.funzioni = json.dumps(dati, ensure_ascii=False)
        g.pop("_permessi", None)
    return n


def attivita_per_account(org, utente):
    """Come attivita_per_mansione, con le scelte del singolo account: ogni riga ha anche "tipologia" (com'è per la
    sua tipologia) e "su_misura" (diversa dalla tipologia)."""
    gruppi, suo = attivita_per_mansione(org, chiave_di(utente))
    mio = su_misura(org, utente.id)
    for _, voci, _ in gruppi:
        for r in voci:
            r["tipologia"] = r["attiva"]
            campo = "funzioni" if r["tipo"] == "funzione" else "permessi"
            if r["chiave"] in mio.get(campo, {}) and not r.get("fissa"):
                r["attiva"] = bool(mio[campo][r["chiave"]]) and not (r["tipo"] == "funzione" and r["bloccata"])
                r["su_misura"] = r["attiva"] != r["tipologia"]
    return gruppi, suo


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
    base = base_di(ruolo, org) or ruolo
    con_aut = base in Utente.RUOLI_INTERNI or base == "fornitore"
    perm = permessi(org, ruolo) if con_aut else {}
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
    if con_aut:
        for chiave, nome, descr, funzione in autorizzazioni_di(base):
            spenta = funzione is not None and (not st[funzione] or funzione in m["spente"])
            righe.append(dict(tipo="autorizzazione", chiave=chiave, nome=nome, descrizione=descr, icona="chiave",
                              attiva=perm.get(chiave, False) and not spenta, bloccata=spenta, fissa=base == "admin",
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


# ---------------------------------------------------------------- pagine diverse per ogni mansione (18/12/2026)
# Richiesta dell'utente: dal computer ogni mansione entra nella sua pagina e ha nel menu laterale le sue voci per prime;
# le altre restano dopo, sotto "Altro" (nessuno perde niente). Il gestore (console → Funzioni → una mansione) può
# NASCONDERE pagine a una mansione, dealer per dealer, e cambiarle la pagina d'ingresso. Solo navigazione: i permessi
# restano in puo(). Telefono, amministratore e partner come prima. Salvato in "ruoli"[ruolo]["pagine"] =
# {"ingresso": chiave, "nascoste": [chiavi]}, solo le differenze dalla tabella di base.

# (chiave, nome, endpoint dell'elenco, icona, endpoint che accendono la voce): come la barra laterale di base.html
PAGINE = [
    ("home", "Home", "main.home", "home", ("main.home", "main.calendario_completo")),
    ("stock", "Veicoli in stock", "main.piazzale", "auto",
     ("main.piazzale", "main.situazione_piazzale", "main.cerca", "main.veicolo", "main.nuova_auto",
      "main.modifica_auto")),
    ("lavorazioni", "Lavorazioni", "main.lavorazioni", "chiave", ("main.lavorazioni",)),
    ("preparazione", "Preparazioni", "main.preparazione", "brilla", ("main.preparazione",)),
    ("ddt", "DDT", "main.archivio_ddt", "doc",
     ("main.archivio_ddt", "main.ddt_dettaglio", "main.ddt_anteprima", "main.ddt_pdf", "main.ddt_copia_archivio",
      "main.ddt_modifica", "main.ddt_annulla", "main.ddt_arrivo", "main.ddt_presa_in_carico", "main.ddt_rinnova",
      "main.ddt_lavorazione", "main.ddt_lavorazione_completata", "main.ddt_multiplo", "main.ddt_multiplo_raccolta",
      "main.ddt_nuovo")),
    ("danni", "Danni", "main.danni", "attenzione", ("main.danni", "main.nuovo_danno", "main.danno")),
    ("consegne", "Consegne", "main.consegne", "bandiera", ("main.consegne",)),
    ("statistiche", "Statistiche", "main.analisi", "cronometro", ("main.analisi",)),
]
CHIAVI_PAGINE = [p[0] for p in PAGINE]
NOMI_PAGINE = {p[0]: p[1] for p in PAGINE}
_PAGINA = {p[0]: p for p in PAGINE}
_PAGINA_DI_ELENCO = {p[2]: p[0] for p in PAGINE}
# la funzione (CATALOGO) e l'autorizzazione che servono per vedere la voce, come le condizioni di base.html
PAGINA_FUNZIONE = {"lavorazioni": "lavorazioni", "preparazione": "preparazione", "danni": "danni",
                   "consegne": "consegne", "statistiche": "statistiche"}
PAGINA_PERMESSO = {"consegne": "fissare_consegne", "statistiche": "statistiche"}
PAGINE_FISSE = {"home"}  # la Panoramica serve al telefono: non si nasconde, può solo non essere l'ingresso
MENU_DI_BASE = {
    "backoffice": {"ingresso": "home", "ordine": ["home", "ddt", "lavorazioni", "stock", "danni"]},
    "venditore": {"ingresso": "home", "ordine": ["home", "stock", "ddt"]},  # 18/12: home = "I miei veicoli", in cima
    "consegne": {"ingresso": "ddt", "ordine": ["ddt", "preparazione", "stock"]},
    "preparatore": {"ingresso": "preparazione", "ordine": ["preparazione", "danni", "stock"]},
    "resp_commerciale": {"ingresso": "home", "ordine": ["home", "statistiche", "stock", "preparazione"]},
    "admin": {"ingresso": "home", "ordine": list(CHIAVI_PAGINE)},
}
COOKIE_SCHERMO = "getvingo-schermo"  # "pc" da 1024 px in su, "tel" sotto (lo scrive base.html)


def da_computer():
    """La richiesta viene da uno schermo da computer (cookie scritto da base.html). Senza cookie: no, come prima."""
    return request.cookies.get(COOKIE_SCHERMO) == "pc"


def _base_pagine(org, ruolo):
    base = base_di(ruolo, org) or ruolo
    return base, MENU_DI_BASE.get(base)


def ordine_mansione(org, ruolo):
    """Le chiavi delle pagine della mansione nell'ordine della tabella di base (le tipologie in più: della loro base)."""
    _, di_base = _base_pagine(org, ruolo)
    return list(di_base["ordine"]) if di_base else []


def pagine_mansione(org, ruolo):
    """{"ingresso": chiave, "nascoste": [chiavi]} della mansione per il dealer: tabella di base + scelte del gestore.
    L'amministratore (e i partner) non hanno mai pagine nascoste."""
    base, di_base = _base_pagine(org, ruolo)
    if di_base is None or base == "admin":
        return {"ingresso": "home", "nascoste": []}
    salvate = _leggi(org).get("ruoli", {}).get(ruolo, {}).get("pagine", {}) if org is not None else {}
    salvate = salvate if isinstance(salvate, dict) else {}
    nascoste = [k for k in CHIAVI_PAGINE if k in (salvate.get("nascoste") or []) and k not in PAGINE_FISSE]
    ingresso = salvate.get("ingresso") if salvate.get("ingresso") in CHIAVI_PAGINE else di_base["ingresso"]
    if ingresso in nascoste:  # l'ingresso non può essere nascosto
        ingresso = "home"
    return {"ingresso": ingresso, "nascoste": nascoste}


def _salva_pagine(org, ruolo, ingresso, nascoste, chi, testo):
    """Salva solo le differenze dalla tabella di base, senza toccare nome, massimo, spente e permessi."""
    _, di_base = _base_pagine(org, ruolo)
    dati = _leggi(org)
    r = dati.setdefault("ruoli", {}).setdefault(ruolo, {})
    pagine = {}
    if ingresso != di_base["ingresso"]:
        pagine["ingresso"] = ingresso
    if nascoste:
        pagine["nascoste"] = [k for k in CHIAVI_PAGINE if k in nascoste]
    if pagine:
        r["pagine"] = pagine
    else:
        r.pop("pagine", None)
    if not r:
        dati["ruoli"].pop(ruolo, None)
    dati["storia"].append({"quando": adesso().strftime("%d/%m/%Y %H:%M"), "chi": chi, "funzione": "pagine:" + ruolo,
                           "accesa": True, "testo": f"{nome_ruolo(ruolo, org)}: {testo}"})
    dati["storia"] = dati["storia"][-STORIA_MAX:]
    org.funzioni = json.dumps(dati, ensure_ascii=False)
    g.pop("_menu_pc", None)


def _si_limita(org, ruolo):
    base, di_base = _base_pagine(org, ruolo)
    return di_base is not None and base != "admin"


def imposta_pagina_mansione(org, ruolo, chiave, visibile, chi):
    """Mostra o nasconde una pagina dal menu da computer della mansione. Nascondere l'ingresso lo riporta alla
    Panoramica. Ritorna True se è cambiato qualcosa."""
    if not _si_limita(org, ruolo) or chiave not in CHIAVI_PAGINE or chiave in PAGINE_FISSE:
        return False
    ora = pagine_mansione(org, ruolo)
    nascoste = set(ora["nascoste"])
    if visibile == (chiave not in nascoste):
        return False
    ingresso = ora["ingresso"]
    if visibile:
        nascoste.discard(chiave)
        testo = f"{NOMI_PAGINE[chiave]} di nuovo nel menu"
    else:
        nascoste.add(chiave)
        testo = f"{NOMI_PAGINE[chiave]} nascosta dal menu"
        if ingresso == chiave:
            ingresso = "home"
            testo += ", si entra dalla Home"
    _salva_pagine(org, ruolo, ingresso, nascoste, chi, testo)
    return True


def imposta_ingresso_mansione(org, ruolo, chiave, chi):
    """Sceglie la pagina d'ingresso da computer della mansione (una nascosta torna visibile). True se cambiato."""
    if not _si_limita(org, ruolo) or chiave not in CHIAVI_PAGINE:
        return False
    ora = pagine_mansione(org, ruolo)
    if ora["ingresso"] == chiave and chiave not in ora["nascoste"]:
        return False
    nascoste = [k for k in ora["nascoste"] if k != chiave]
    _salva_pagine(org, ruolo, chiave, nascoste, chi, f"si entra da {NOMI_PAGINE[chiave]}")
    return True


def _non_per_lei(chiave, base, funzione_ok, permesso_ok):
    """Perché la pagina comunque non si vede (funzione spenta, autorizzazione, pagine vietate al venditore) o None."""
    f = PAGINA_FUNZIONE.get(chiave)
    if f is not None and not funzione_ok(f):
        return f"{NOMI[f]} spenta"
    p = PAGINA_PERMESSO.get(chiave)
    if base == "venditore" and chiave == "consegne":
        p = None  # come in base.html: il venditore vede le sue consegne anche senza fissarle
    if p is not None and not permesso_ok(p):
        return f"senza l'autorizzazione «{NOMI_AUT[p]}»"
    if base == "venditore":
        from .routes import PAGINE_NON_VENDITORE
        if _PAGINA[chiave][2].split(".")[-1] in PAGINE_NON_VENDITORE:
            return "non disponibile per il venditore"
    return None


def _menu_utente(utente):
    """(base, ingresso effettivo, [voci]) del menu da computer o None (partner, console, senza utente). Una volta per
    richiesta."""
    if utente is None or not utente.interno or utente.organizzazione is None or utente.organizzazione.piattaforma:
        return None
    cache = g.get("_menu_pc")
    if cache is not None and cache[0] == utente.id:
        return cache[1]
    org = utente.organizzazione
    tipo = chiave_di(utente)
    base = "admin" if utente.ruolo == "admin" else (base_di(tipo, org) or utente.ruolo)
    if base == "admin":
        scelte, ordine = {"ingresso": "home", "nascoste": []}, list(CHIAVI_PAGINE)
    else:
        scelte, ordine = pagine_mansione(org, tipo), ordine_mansione(org, tipo)
    visibili = [k for k in CHIAVI_PAGINE if k not in scelte["nascoste"]
                and _non_per_lei(k, base, accesa, utente.puo) is None]
    ingresso = scelte["ingresso"] if scelte["ingresso"] in visibili else "home"
    prime = [k for k in ordine if k in visibili]
    altre = [] if base == "admin" else [k for k in visibili if k not in prime]
    voci = []
    for k in prime + altre:
        _, nome, ep, icona, attivi = _PAGINA[k]
        if k == "home":
            nome = "I miei veicoli" if base == "venditore" else nome
            url = url_for(ep, panoramica=1) if ingresso != "home" else url_for(ep)
        else:
            url = url_for(ep)
        voci.append({"chiave": k, "nome": nome, "url": url, "icona": icona, "attivi": attivi, "altro": k in altre})
    out = (base, ingresso, voci, set(scelte["nascoste"]))
    g._menu_pc = (utente.id, out)
    return out


def menu_pc(utente):
    """Voci del menu laterale da computer per la persona: prima quelle della sua mansione ("altro": False), poi le
    altre visibili ("altro": True). Amministratore: tutte nell'ordine di sempre. Partner o console: None."""
    m = _menu_utente(utente)
    return None if m is None else m[2]


def ingresso_pc(utente):
    """Indirizzo della pagina d'ingresso da computer (la Panoramica se l'ingresso scelto non si può vedere)."""
    m = _menu_utente(utente)
    return url_for("main.home") if m is None else url_for(_PAGINA[m[1]][2])


def deve_entrare_altrove(utente):
    """Da routes.home: True se da computer la persona va portata alla sua pagina d'ingresso."""
    if utente is None or utente.ruolo == "admin" or not da_computer() or request.args.get("panoramica") == "1":
        return False
    m = _menu_utente(utente)
    return m is not None and m[1] != "home"


def pagine_per_console(org, ruolo):
    """Righe della scheda Funzioni → mansione: [{"chiave","nome","visibile","ingresso","spenta","fissa","motivo"}]
    nell'ordine della mansione, poi le altre."""
    base = base_di(ruolo, org) or ruolo
    scelte = pagine_mansione(org, ruolo)
    st = stato(org)
    spente = set(mansioni(org).get(ruolo, {}).get("spente", []))
    perm = permessi(org, ruolo) if base != "fornitore" else {}
    ordine = ordine_mansione(org, ruolo)
    righe = []
    for k in ordine + [k for k in CHIAVI_PAGINE if k not in ordine]:
        motivo = _non_per_lei(k, base, lambda f: st.get(f, True) and f not in spente, lambda p: perm.get(p, False))
        righe.append({"chiave": k, "nome": "I miei veicoli" if base == "venditore" and k == "home" else NOMI_PAGINE[k], "visibile": k not in scelte["nascoste"],
                      "ingresso": scelte["ingresso"] == k, "spenta": motivo is not None, "fissa": k in PAGINE_FISSE,
                      "motivo": motivo or "", "sua": k in ordine})
    return righe


def init_pagine(app):
    """Menu e ingresso da computer nei modelli; pagine nascoste riportano all'ingresso (solo l'elenco)."""
    app.jinja_env.globals["menu_pc"] = lambda: menu_pc(g.get("utente"))
    app.jinja_env.globals["ingresso_pc"] = lambda: ingresso_pc(g.get("utente"))

    @app.before_request
    def pagine_nascoste():
        chiave = _PAGINA_DI_ELENCO.get(request.endpoint or "")
        utente = g.get("utente")
        if chiave is None or chiave in PAGINE_FISSE or request.method != "GET" or utente is None \
                or utente.ruolo == "admin" or not da_computer():
            return None
        m = _menu_utente(utente)
        if m is None or chiave not in m[3]:
            return None
        flash("Questa pagina non è nel tuo menu.", "ok")
        return redirect(ingresso_pc(utente))
