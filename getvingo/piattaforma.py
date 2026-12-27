"""Console Getvingo (ex Pannello Getvingo; console completa dal 02/12/2026, richiesta dell'utente).

Il gestore della piattaforma governa tutte le concessionarie clienti: una pagina per ogni concessionaria (riepilogo,
account, funzioni e mansioni, prezzo e pagamenti, utilizzo, assistenza, note), più panoramica, analisi e previsioni,
incassi, nuovi clienti per zona, piani pronti, comunicazioni ai clienti, stato del sistema, registro e sicurezza.

Non vede i dati dei clienti (auto, DDT, persone): solo numeri per concessionaria (scelta dell'utente). Entra nel
loro portale solo col loro consenso o con una richiesta approvata da un loro amministratore.

Chi è gestore: le email in GETVINGO_GESTORI (variabile su Render), che devono anche avere un account. L'account
dedicato della console sta nell'organizzazione interna "Getvingo (console)" (`Organizzazione.piattaforma`) e vede solo
la console.
"""
import io
import json
from datetime import date, datetime, timedelta
from functools import wraps

from sqlalchemy import func
from flask import (Blueprint, Response, abort, current_app, flash, g, redirect, render_template, request, session,
                   url_for)

from . import accessi, anagrafica, console, funzioni, migrazioni, posta, prezzi, servizi, totp, vendite
from .auth import gestore, login_richiesto, nuova_sessione
from .models import (AccessoSupporto, AzioneGestore, Azienda, Comunicazione, Fattura, NotaCliente, Organizzazione, Pagamento,
                     Movimento, Piano, Prospect, RichiestaAccesso, Sede, Tag, Utente, adesso, assistenza_aperta, db)

bp = Blueprint("piattaforma", __name__, url_prefix="/piattaforma")


def solo_gestore(view):
    @wraps(view)
    @login_richiesto
    def wrapper(*args, **kwargs):
        if not gestore(g.utente):
            abort(404)  # per gli altri la pagina non esiste
        # 03/12/2026 sera: ogni collaboratore vede solo le aree della sua mansione (console.MANSIONI_CONSOLE)
        ok, area = console.puo_pagina(g.utente, request.endpoint, request.method)
        if not ok:
            nome = console.MANSIONI_CONSOLE[console.mansione(g.utente)][0]
            flash(f"Con la mansione {nome} non puoi {'modificare qui' if request.method == 'POST' else 'aprire questa pagina'}: "
                  "chiedi al titolare di Getvingo.", "errore")
            return redirect(url_for("piattaforma.indice"))
        return view(*args, **kwargs)
    return wrapper


def _organizzazione(org_id):
    org = db.session.get(Organizzazione, org_id)
    if org is None or org.piattaforma:
        abort(404)
    return org


def _euro(testo):
    """"1.250,50" / "1250.5" / "1250" → centesimi (None se vuoto)."""
    t = (testo or "").strip().replace("€", "").replace(" ", "")
    if not t:
        return None
    if "," in t:
        t = t.replace(".", "").replace(",", ".")
    try:
        return round(float(t) * 100)
    except ValueError:
        raise servizi.Vietato(f"Importo non valido: {testo}")


def _intero(testo):
    t = (testo or "").strip()
    if not t:
        return None
    try:
        return max(0, int(t))
    except ValueError:
        raise servizi.Vietato(f"Numero non valido: {testo}")


def _data(testo):
    t = (testo or "").strip()
    if not t:
        return None
    try:
        return date.fromisoformat(t)
    except ValueError:
        raise servizi.Vietato(f"Data non valida: {testo}")


def _chi():
    return g.utente.nome or g.utente.email


def init_app(app):
    """L'account della console vede solo la console; un account della console senza più l'email tra i gestori
    non entra da nessuna parte."""
    @app.before_request
    def nomi_pacchetti():
        """15/12/2026 (segnalazione dell'utente: "continuo a vedere In tutti i pacchetti (Piazzale, Dealer e Gruppo)"):
        se all'avvio la pulizia non è riuscita, si rifà alla prima pagina della console finché restano nomi vecchi."""
        if not request.path.startswith("/piattaforma"):
            return
        if not app.config.get("_percorso_migrato"):  # 15/12/2026: dealer già attivi col vecchio avvio
            try:
                if console.migra_percorso():
                    app.logger.warning("Percorso del dealer: dealer già attivi segnati come attivati")
                db.session.commit()
                app.config["_percorso_migrato"] = True
            except Exception:  # noqa: BLE001
                app.logger.exception("Percorso del dealer: migrazione non riuscita")
                db.session.rollback()
        if app.config.get("_pacchetti_puliti"):
            return
        from . import vendite
        try:
            if not any(vendite.nome_vecchio(p.nome) for p in Piano.query.all()):
                app.config["_pacchetti_puliti"] = True
                return
            n = vendite.pulisci_nomi_vecchi()
            db.session.commit()
            app.logger.warning("Nomi vecchi dei pacchetti tolti alla prima pagina della console (%s)", n)
            app.config["_pacchetti_puliti"] = True
        except Exception:  # noqa: BLE001 — la pagina si apre lo stesso; l'errore resta nel registro
            app.logger.exception("Nomi vecchi dei pacchetti non tolti")
            db.session.rollback()

    @app.before_request
    def solo_console():
        """02/12/2026, scelta dell'utente: chi è gestore entra sempre nella console Getvingo. La vista da
        concessionaria (la propria, o una di prova) si apre dalla console ("Prova e demo") e si chiude tornando
        alla console. Toccare un adesivo apre da solo la vista concessionaria."""
        u = g.get("utente")
        if u is None or g.get("gestore_originale") is not None or u.supporto:
            return None
        ep = request.endpoint or ""
        if ep == "static" or ep.startswith("auth."):
            return None
        if (app.config["CONSOLE_2FA_OBBLIGATORIA"] and gestore(u) and not u.totp_attivo
                and ep not in ("piattaforma.sicurezza", "main.logo_marca")):
            # la console apre tutti i dealer: senza il secondo passaggio si vede solo la pagina per attivarlo
            if request.method == "GET":
                flash("Prima di continuare attiva la verifica in due passaggi: protegge i dati di tutti i dealer.", "errore")
            return redirect(url_for("piattaforma.sicurezza"))
        if u.organizzazione.piattaforma:
            if not gestore(u):
                session.clear()
                flash("Questo account non è più tra i gestori di Getvingo.", "errore")
                return redirect(url_for("auth.login"))
            if not ep.startswith("piattaforma."):
                return redirect(url_for("piattaforma.indice"))
            return None
        if not gestore(u):
            return None
        if ep.startswith("piattaforma."):
            return None
        if ep in ("main.tap", "main.tap_unico", "main.abbina", "main.abbina_esistente"):
            session["vista_concessionaria"] = True  # un adesivo toccato: si lavora da concessionaria
            return None
        if ep in ("main.logo_marca", "main.foto", "auth.privacy") or ep.startswith("main.api") or request.path.startswith("/api/"):
            return None
        if not session.get("vista_concessionaria"):
            return redirect(url_for("piattaforma.indice"))
        return None

    def console_attiva():
        u = g.get("utente")
        if u is None or g.get("gestore_originale") is not None:
            return False
        if u.organizzazione.piattaforma:
            return True
        return bool(gestore(u) and (not session.get("vista_concessionaria") or (request.endpoint or "").startswith("piattaforma.")))

    def vista_concessionaria():
        """Il gestore sta guardando la propria concessionaria (barra "Torna alla console")."""
        u = g.get("utente")
        return bool(u is not None and g.get("gestore_originale") is None and not u.organizzazione.piattaforma
                    and session.get("vista_concessionaria") and gestore(u))

    def concessionarie_prova():
        """Per la barra laterale della console (03/12/2026): la Demo GETVINGO e le demo temporanee ancora valide."""
        u = g.get("utente")
        if u is None:
            return []
        # 03/12/2026 sera, richiesta dell'utente: nella barra solo la Demo GETVINGO; dal 15/12/2026 anche la demo
        # "come i dealer"
        return [o for o in (console.demo_getvingo(), console.demo_dealer()) if o is not None]

    app.jinja_env.globals["vista_concessionaria"] = vista_concessionaria
    app.jinja_env.globals["id_demo_dealer"] = console.id_demo_dealer
    # 03/12/2026 sera: la barra della console mostra solo le aree della mansione di chi la usa
    app.jinja_env.globals["puo_console"] = lambda area: console.puo(g.get("utente"), area)
    app.jinja_env.globals["mansione_console"] = lambda: console.MANSIONI_CONSOLE.get(console.mansione(g.get("utente")) or "", ("", "", ()))[0]
    app.jinja_env.globals["concessionarie_prova"] = concessionarie_prova

    def beta():
        """23/12/2026, richiesta di Enrico: le funzioni nuove si provano solo nella Beta (la demo Getvingo per le prove,
        console → Demo Getvingo → Beta). Nei modelli: {% if beta() %}…nuovo…{% else %}…come oggi…{% endif %}."""
        u = g.get("utente")
        return bool(u is not None and console.e_beta(u.organizzazione))

    def utenze_demo_qui():
        """Per la barra in alto quando il gestore è dentro una demo di Getvingo: le utenze tra cui passare."""
        u = g.get("utente")
        if g.get("gestore_originale") is None or u is None or not u.organizzazione.demo_getvingo or u.organizzazione.demo_scade:
            return []
        return utenze_demo(u.organizzazione)

    def chiedi_in_barra():
        """BETA 23/12/2026: "Chiedi a Getvingo" in fondo alla barra, per il personale, col pacchetto Max (o Tutto acceso)."""
        u = g.get("utente")
        if not beta() or not u.interno or console_attiva():
            return False
        piano = (u.organizzazione.piano or "").lower()
        return not piano or piano.startswith("max")

    app.jinja_env.globals["beta"] = beta
    app.jinja_env.globals["chiedi_in_barra"] = chiedi_in_barra
    app.jinja_env.globals["utenze_demo_qui"] = utenze_demo_qui

    def avvisi_cliente():
        """Per il portale delle concessionarie: comunicazioni di Getvingo, richieste di accesso, limiti superati."""
        u = g.get("utente")
        if u is None or u.organizzazione.piattaforma:
            return {}
        org = u.organizzazione
        ora = adesso()
        comunicazioni = []
        for c in Comunicazione.query.filter(Comunicazione.dal <= ora).order_by(Comunicazione.dal.desc()).limit(20):
            if c.al and c.al < ora:
                continue
            if c.solo_admin and u.ruolo != "admin":
                continue
            if c.clienti:
                try:
                    if org.id not in json.loads(c.clienti):
                        continue
                except ValueError:
                    continue
            comunicazioni.append(c)
        out = {"comunicazioni": comunicazioni[:3]}
        if u.ruolo == "admin" and not u.supporto:
            out["richiesta"] = RichiestaAccesso.query.filter_by(cliente_id=org.id, stato="attesa") \
                .order_by(RichiestaAccesso.chiesta_at.desc()).first()
            limiti = []
            if org.limite_auto:
                from .models import Veicolo
                n = Veicolo.query.filter(Veicolo.in_stock).count()
                if n > org.limite_auto:
                    limiti.append(f"{n} veicoli in stock su {org.limite_auto} previsti")
            if org.limite_utenti:
                n = Utente.query.filter_by(attivo=True, supporto=False, eliminato=False).count()
                if n > org.limite_utenti:
                    limiti.append(f"{n} account su {org.limite_utenti} previsti")
            out["limiti"] = limiti
        return out

    app.jinja_env.globals["menu_console"] = menu_console
    app.jinja_env.globals["nuovo_console"] = nuovo_console
    app.jinja_env.globals["sottomenu_voci"] = sottomenu_voci
    app.jinja_env.globals["console_solo_pc"] = console_solo_pc
    app.jinja_env.globals["SCHEDE_SOLO_PC"] = SCHEDE_SOLO_PC
    from . import periodo as periodo_mod
    app.jinja_env.globals["periodi_scelte"] = periodo_mod.SCELTE
    app.jinja_env.globals["console_attiva"] = console_attiva
    app.jinja_env.globals["avvisi_cliente"] = avvisi_cliente
    app.jinja_env.filters["euro"] = lambda cent: "—" if cent is None else (
        f"€ {cent / 100:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".").replace(",00", ""))
    app.jinja_env.filters["mese_anno"] = lambda d: f"{MESI_INTERI[d.month - 1].capitalize()} {d.year}"


# ================================================================ MENU DELLA CONSOLE (08/12/2026)
# Richiesta dell'utente: sezioni per fase del dealer (Proposte, Onboarding, In prova, Attivi e a rischio, Sospesi),
# Incassi, la Demo separata dalle Impostazioni, sottomenu in alto nelle pagine. Una sola definizione per barra
# laterale, menu in alto e menu da telefono (prima tre copie scritte a mano in base.html).

SEZIONE_DI = {
    "indice": "panoramica",
    "prospect": "proposte", "vendita": "proposte", "analisi_proposta": "proposte", "report_dealer": "proposte",
    "clienti": "dealer", "cliente": "dealer", "nuova": "dealer",
    "comunicazioni": "comunicazioni", "incassi": "incassi", "piani": "pacchetti", "piano": "pacchetti", "piano_nuovo": "pacchetti",
    "analisi": "analisi", "mappa": "analisi",
    "prova_demo": "demo", "demo_clienti": "demo_clienti",
    "profilo": "impostazioni", "sicurezza": "impostazioni", "team": "impostazioni", "glossario": "impostazioni",
    "tipologie": "impostazioni", "sistema": "impostazioni", "registro": "impostazioni",
}

# 12/12/2026, richiesta dell'utente: dal telefono la dashboard amministratore ha solo il necessario (dealer, account,
# proposte, rate, profilo). Queste pagine dal telefono dicono "si usa dal computer" e spariscono dai menu.
# 13/12/2026, richiesta dell'utente: dal telefono tornano Analisi e la Demo Getvingo (non le demo dei clienti né i test)
CONSOLE_SOLO_PC = {"nuova", "mappa", "analisi_proposta", "report_dealer", "piani", "piano", "piano_nuovo",
                   "demo_clienti", "comunicazioni", "sistema", "registro", "glossario", "team", "tipologie",
                   "stock_fee_csv", "incassi_csv"}
SCHEDE_SOLO_PC = {"prezzo", "rete", "funzioni", "adesivi"}  # schede del dealer che dal telefono non compaiono


def console_solo_pc(endpoint, scheda=None):
    ep = (endpoint or "").split(".")[-1]
    if not (endpoint or "").startswith("piattaforma."):
        return False
    if ep == "incassi" and request.args.get("scheda") == "fee":
        return True
    if ep == "prova_demo" and request.args.get("scheda") == "test":
        return True
    return ep in CONSOLE_SOLO_PC


# sezione → [(chiave, nome, endpoint, parametri)]: i sottomenu in alto nelle pagine
SOTTOMENU = {
    # 14/12/2026, rifacimento fase 2 (menu approvato): le fasi del dealer sono un segmentato dentro "Dealer"
    # 16/12/2026, richiesta dell'utente: in Dealer solo quelli davvero attivi; avvio e prova stanno nella bacheca di
    # Nuovi clienti (prima comparivano in tutte e due). Sospesi resta qui: sono ex clienti, non trattative.
    "dealer": [("attivi", "Attivi e a rischio", "clienti", {"fase": "attivi"}),
               ("sospesi", "Sospesi", "clienti", {"fase": "sospesi"})],
    "proposte": [("trattative", "Trattative", "prospect", {}),
                 ("analisi", "Analisi per proposta", "analisi_proposta", {})],
    "incassi": [("rate", "Rate e pagamenti", "incassi", {}),
                ("fee", "Stock per la fee", "incassi", {"scheda": "fee"}),
                ("pacchetti", "Pacchetti e prezzi", "piani", {})],
    "analisi": [("analisi", "Analisi e previsioni", "analisi", {}),
                ("mappa", "Mappa della rete", "mappa", {})],
    # 15/12/2026, richiesta dell'utente: tre demo, versione attuale · demo di prova · onboarding dei clienti
    # 18/12/2026 sera: tolte le nuove idee e la proposta Nuovo aspetto; la Demo Getvingo resta come demo di prova
    # 23/12/2026, richiesta di Enrico: demo per i clienti divise per sempre da quelle di Getvingo (voce a parte nella
    # barra); qui solo le demo di Getvingo: la versione pubblicata per tutti e la Beta delle funzioni nuove
    "demo": [("dealer", "Versione attuale", "prova_demo", {"scheda": "dealer"}),
             ("getvingo", "Beta · funzioni nuove", "prova_demo", {}),
             ("test", "Dealer di test", "prova_demo", {"scheda": "test"})],
    "impostazioni": [("profilo", "Il mio profilo", "profilo", {}), ("sicurezza", "Sicurezza", "sicurezza", {}),
                     ("team", "Team Getvingo", "team", {}), ("tipologie", "Ruoli e permessi", "tipologie", {}),
                     ("glossario", "Glossario", "glossario", {}),
                     ("sistema", "Stato del sistema", "sistema", {}), ("registro", "Registro", "registro", {})],
}


def sottomenu_voci(sezione):
    """[(chiave, nome, url, numero)] del sottomenu, solo le pagine permesse a chi guarda."""
    u = g.get("utente")
    conta = console.conta_fasi() if sezione == "dealer" else {}
    if sezione == "demo":
        conta = {"test": len(console.concessionarie_test()) or None}
    out = []
    for chiave, nome, ep, par in SOTTOMENU.get(sezione, []):
        if not console.puo_pagina(u, "piattaforma." + ep)[0]:
            continue
        pc = ep in CONSOLE_SOLO_PC or (ep == "incassi" and par.get("scheda") == "fee") or \
            (ep == "prova_demo" and par.get("scheda") == "test")
        out.append((chiave, nome, url_for("piattaforma." + ep, **par), conta.get(chiave), pc))
    return out


def nuovo_console():
    """14/12/2026, rifacimento fase 2: le azioni di creazione della console in un solo pulsante "+ Nuovo".
    16/12/2026, richiesta dell'utente ("rendili più utili"): in gruppi, con due parole su cosa fa ogni voce, e dentro
    la pagina di un dealer anche le azioni per quel dealer. [(gruppo, [(nome, url, icona, sotto)])], solo il permesso."""
    u = g.get("utente")
    gruppi = []
    org_id = (request.view_args or {}).get("org_id") if request.endpoint and request.endpoint.startswith("piattaforma.") else None
    org = db.session.get(Organizzazione, org_id) if org_id else None
    if org is not None and not org.piattaforma and console.puo(u, "dealer"):
        qui = [("Account", url_for("piattaforma.cliente", org_id=org.id, scheda="utenze", nuovo="backoffice"), "utente",
                "una persona del dealer o di un partner"),
               ("Partner lavorazioni", url_for("piattaforma.partner", org_id=org.id), "chiave", "carrozzeria, officina…"),
               ("Nota", url_for("piattaforma.cliente", org_id=org.id, scheda="note") + "#nuova-nota", "chat", "chiamata, richiesta, problema")]
        if console.puo(u, "incassi"):
            qui.insert(1, ("Pagamento", url_for("piattaforma.cliente", org_id=org.id, scheda="prezzo") + "#nuovo-pagamento", "doc",
                           "una rata a mano"))
        gruppi.append((f"Per {org.nome}", qui))
    clienti = []
    if console.puo(u, "acquisizione"):
        clienti.append(("Contatto", url_for("piattaforma.prospect", nuovo=1), "bandiera", "un dealer da chiamare"))
        clienti.append(("Analisi per proposta", url_for("piattaforma.analisi_proposta"), "barre", "quanto gli fa risparmiare"))
    if console.puo(u, "dealer"):
        clienti.append(("Dealer", url_for("piattaforma.nuova"), "sede", "ha già firmato: crea il portale"))
    if clienti:
        gruppi.append(("Clienti", clienti))
    altro = []
    if console.puo(u, "comunicazioni"):
        altro.append(("Comunicazione", url_for("piattaforma.comunicazioni", _anchor="nuova"), "chat", "avviso in cima al portale"))
    if console.puo(u, "pacchetti"):
        altro.append(("Pacchetto", url_for("piattaforma.piano_nuovo"), "simili", "prezzo, limiti e funzioni"))
    if console.puo_pagina(u, "piattaforma.tipologie")[0]:
        altro.append(("Ruolo", url_for("piattaforma.tipologie", _anchor="nuovo-ruolo"), "utente", "con i suoi permessi"))
    if altro:
        gruppi.append(("Getvingo", altro))
    return gruppi


def menu_console():
    """[(titolo del gruppo o None, [voce])]: voce = dict(nome, url, icona, attiva, conta, rischio, entra)."""
    u = g.get("utente")
    ep = (request.endpoint or "").split(".")[-1]
    sezione = SEZIONE_DI.get(ep)
    fase = g.get("fase_console") if sezione == "dealer" else None
    puo = lambda area: console.puo(u, area)  # noqa: E731
    conta = console.conta_fasi() if puo("dealer") else {}

    def voce(nome, endpoint, icona, attiva, numero=None, rischio=None, **par):
        return {"nome": nome, "url": url_for("piattaforma." + endpoint, **par), "icona": icona, "attiva": attiva,
                "conta": numero or None, "rischio": rischio or None, "pc": endpoint in CONSOLE_SOLO_PC}

    # 14/12/2026, rifacimento fase 2 (menu approvato dall'utente): da 15 voci in 7 gruppi a 6 voci + Demo e Impostazioni
    # in fondo. Le fasi del dealer sono il segmentato in cima a Dealer (SOTTOMENU["dealer"]), Pacchetti e prezzi una
    # scheda di Ricavi; "Nuovo dealer", "Nuovo ruolo"… stanno nel pulsante "+ Nuovo" (nuovo_console). Indirizzi invariati.
    voci = [voce("Panoramica", "indice", "home", sezione == "panoramica")]
    in_corso = sezione == "dealer" and fase in ("onboarding", "prova")  # dealer in avvio o in prova: Nuovi clienti
    if puo("acquisizione"):
        voci.append(voce("Nuovi clienti", "prospect", "bandiera", sezione == "proposte" or in_corso,
                         sum(conta.get(k) or 0 for k in ("proposte", "onboarding", "prova"))))
    if puo("dealer"):
        voci.append(voce("Dealer", "clienti", "sede", sezione == "dealer" and not in_corso, conta.get("attivi"),
                         conta.get("rischio"), fase="attivi"))
    if puo("comunicazioni"):
        voci.append(voce("Comunicazioni", "comunicazioni", "chat", sezione == "comunicazioni"))
    if puo("incassi"):
        voci.append(voce("Ricavi", "incassi", "doc", sezione in ("incassi", "pacchetti")))
    elif puo("pacchetti"):
        voci.append(voce("Ricavi", "piani", "doc", sezione == "pacchetti"))
    if puo("analisi"):
        voci.append(voce("Analisi", "analisi", "barre", sezione == "analisi"))
    elif puo("dealer"):
        voci.append(voce("Mappa della rete", "mappa", "pin", sezione == "analisi"))
    gruppi = [(None, voci)]
    fondo = []
    if puo("demo"):
        fondo.append(voce("Demo Getvingo", "prova_demo", "auto", sezione == "demo"))
    if puo("acquisizione"):
        fondo.append(voce("Demo per i clienti", "demo_clienti", "utente", sezione == "demo_clienti",
                          numero=len(console.demo_temporanee()[0])))
    fondo.append(voce("Impostazioni", "profilo", "gestione", sezione == "impostazioni"))
    gruppi.append(("", fondo))
    return [(t, v) for t, v in gruppi if v]


# ================================================================ PANORAMICA

def _filtri_stat(endpoint, **fissi):
    """03/12/2026: filtri dei dealer per le statistiche (dimensione, zona, sedi e piazzali, tipo, pacchetto).
    Li attiva per la richiesta e prepara quello che serve alla barra dei filtri e al selettore del periodo."""
    f, profili, totale = console.applica_filtri(request.args)
    attivi = {k: v for k, v in f.items() if v}
    per_args = {k: request.args[k] for k in ("periodo", "dal", "al") if request.args.get(k)}
    quanti = len(g.filtro_dealer) if g.get("filtro_dealer") is not None else totale
    return {"filtri": f, "opz": console.opzioni_filtri(profili), "quanti": quanti, "totale_dealer": totale,
            "togli": url_for(endpoint, **fissi, **per_args), "base_periodo": url_for(endpoint, **fissi, **attivi),
            "profili": profili, "nascosti": {k: v for k, v in request.args.items() if k not in f}}


@bp.route("/")
@solo_gestore
def indice():
    """03/12/2026, richiesta dell'utente: i numeri di Getvingo (dealer, canoni, incassi) separati dai numeri dei dealer
    (veicoli gestiti ora, tempo e denaro risparmiati), tutti sul periodo di riferimento scelto.
    03/12/2026, ridisegno (più chiara): in cima un solo elenco "Da fare" (richieste di accesso, pagamenti scaduti o in
    scadenza, dealer a rischio, trattative con un passo vicino); poi quattro numeri per i soldi, quattro per l'uso dei
    dealer, e la tabella dei dealer dal peggiore. I grafici vuoti non si mostrano."""
    from . import periodo as periodo_mod
    per = periodo_mod.leggi(request.args, predefinito="mese")
    if console.sposta_dealer_getvingo():
        db.session.commit()
    fs = _filtri_stat("piattaforma.indice")
    elenco = console.clienti()
    n = console.numeri()                       # salute e tabella: ultimi 30 giorni
    np = console.numeri(per["dal"], per["al"])  # numeri del periodo scelto
    passi = console.avvio()
    insoluti = console.pagamenti_aperti()
    righe = []
    for o in elenco:
        s = console.salute(o, n.get(o.id, {}), passi.get(o.id, {}), insoluti.get(o.id))
        righe.append({"o": o, "n": n.get(o.id, {}), "salute": s, "stato": console.stato_cliente(o),
                      "avvio": console.percento_avvio(passi.get(o.id, {}))})
    attivi = [r for r in righe if r["stato"][0] == "attiva"]
    mrr = sum(r["o"].canone_mese_cent for r in righe if r["o"].attiva)
    oggi = adesso().date()
    ids = {o.id for o in elenco}
    incassato = sum(p.importo_cent for p in Pagamento.query.filter(Pagamento.pagato_il >= per["dal"].date(),
                                                                    Pagamento.pagato_il < per["al"].date() + timedelta(days=1))
                    if p.cliente_id in ids)
    fatturato = sum(p.importo_cent for p in Pagamento.query.filter(Pagamento.scadenza >= per["dal"].date(),
                                                                    Pagamento.scadenza < per["al"].date() + timedelta(days=1))
                    if p.cliente_id in ids)
    scaduto = sum(v[1] for k, v in insoluti.items() if k in ids)
    uso = console.uso_periodo(per["dal"], per["al"], ids)
    variabile = sum(console.costo(o, *uso.get(o.id, (0, 0))) - o.canone_netto_cent for o in elenco if o.attiva)
    stock_medio = round(sum(a for a, _ in uso.values()), 1)
    nuovi = sum(1 for o in elenco if o.creata_at and per["dal"] <= o.creata_at < per["al"])
    da_seguire = sorted([r for r in righe if r["salute"][0] < 75 or r["salute"][3]], key=lambda r: r["salute"][0])
    richieste = RichiestaAccesso.query.filter_by(stato="attesa").order_by(RichiestaAccesso.chiesta_at.desc()).all()
    scadenze = Pagamento.query.filter(Pagamento.pagato_il.is_(None), Pagamento.scadenza <= oggi + timedelta(days=10)) \
        .order_by(Pagamento.scadenza).limit(8).all()
    prossimi = Prospect.query.filter(Prospect.fase.notin_(("vinta", "persa")), Prospect.prossimo_il.isnot(None),
                                     Prospect.prossimo_il <= oggi + timedelta(days=7)) \
        .order_by(Prospect.prossimo_il).limit(6).all()
    totali = {k: sum(r["n"].get(k, 0) for r in righe) for k in ("auto", "utenti")}
    for k in ("ddt_30", "utenti_30", "tocchi_30", "km_30"):
        totali[k] = sum(np.get(o.id, {}).get(k, 0) for o in elenco)
    totali["stock_medio"] = stock_medio
    totali["nfc"] = sum(b for _, b in uso.values())
    serie, etichette = console.serie_totali_periodo(per["dal"], per["al"])
    serie = {k: v for k, v in serie.items() if any(v)}   # un grafico tutto a zero non dice nulla
    serie_getvingo = {k: serie[k] for k in ("Incassato (€)", "Nuovi dealer") if k in serie}
    serie_dealer = dict(list((k, v) for k, v in serie.items() if k not in ("Incassato (€)", "Nuovi dealer"))[:2])
    # "Da fare": una riga per cosa, la più urgente in alto (classe: rossa = in ritardo, arancio = presto)
    da_fare = []
    for r in richieste:
        da_fare.append({"icona": "chiave", "classe": "arancio", "titolo": "Richiesta di accesso in attesa",
                        "sotto": f"{r.chiesta_at:%d/%m %H:%M} · {r.motivo or 'senza motivo'}",
                        "link": url_for("piattaforma.cliente", org_id=r.cliente_id, scheda="assistenza")})
    for p in scadenze:
        if p.cliente_id not in ids:
            continue
        ritardo = p.stato == "scaduto"
        importo = current_app.jinja_env.filters["euro"](p.importo_cent)
        da_fare.append({"icona": "doc", "classe": "rossa" if ritardo else "", "titolo":
                        f"{'Sollecita' if ritardo else 'In scadenza'}: {p.cliente.nome} · {importo}",
                        "sotto": f"{'Scaduto' if ritardo else 'Scade'} il {p.scadenza:%d/%m} · {p.descrizione}",
                        "link": url_for("piattaforma.cliente", org_id=p.cliente_id, scheda="prezzo")})
    chiamare = [r for r in da_seguire if r["salute"][0] < 50
                or any(m.startswith(("Prova in scadenza", "Oltre il limite")) for m in r["salute"][3])]
    for r in chiamare[:3]:   # i tre peggiori uno per uno, gli altri in una riga sola
        da_fare.append({"icona": "attenzione", "classe": "rossa" if r["salute"][0] < 50 else "arancio",
                        "titolo": f"Chiama {r['o'].nome}", "sotto": " · ".join(r["salute"][3][:2]) or "Usa poco Getvingo",
                        "link": url_for("piattaforma.cliente", org_id=r["o"].id)})
    if len(chiamare) > 3:
        da_fare.append({"icona": "attenzione", "classe": "arancio", "titolo": f"Altri {len(chiamare) - 3} dealer da seguire",
                        "sotto": ", ".join(r["o"].nome for r in chiamare[3:6]) + (" e altri" if len(chiamare) > 6 else ""),
                        "link": url_for("piattaforma.clienti", fase="attivi", rischio=1)})
    for t in prossimi:
        da_fare.append({"icona": "bandiera", "classe": "rossa" if t.prossimo_il < oggi else ("arancio" if t.dal_sito else ""),
                        "titolo": (f"Richiesta di demo dal sito · {t.nome}" if t.dal_sito and t.fase == "da_contattare"
                                   else f"{t.prossimo_passo or 'Prossimo passo'} · {t.nome}"),
                        "sotto": ("In ritardo dal " if t.prossimo_il < oggi else "Entro il ") + f"{t.prossimo_il:%d/%m}",
                        "link": url_for("piattaforma.vendita", pid=t.id)})
    # 05/12/2026, analisi della console con l'utente: in "Da fare" anche le cose che oggi si scoprono solo aprendo
    # altre pagine (rate del mese scorso da creare, dati per fatturare, demo dei clienti che scadono, archivio DDT)
    da_fare += _da_fare_altro([r["o"] for r in righe], oggi)
    # Incassi in arrivo nei prossimi 30 giorni (rate non pagate che scadono da oggi a +30)
    # 06/12/2026, richiesta dell'utente: per ogni dealer lo stock di oggi e la media del mese (base della fee), i veicoli
    # con l'adesivo, le funzioni del pacchetto usate davvero, quanto rende; poi occasioni, scadenze e dealer nuovi
    fee, mese_dal, mese_prec = console.stock_per_fee(elenco)
    usate = console.funzioni_usate(elenco, adesso() - timedelta(days=30))
    ip = console.ipotesi()
    for r in righe:
        nn = r["n"]
        r["fee"] = fee.get(r["o"].id, {})
        r["funzioni"] = usate.get(r["o"].id, (0, 0, []))
        r["adesivo"] = round(100 * nn.get("auto_tag", 0) / nn["auto"]) if nn.get("auto") else None
        r["rende"] = console.rende(nn, r["o"].canone_mese_cent, ip)
    occasioni = console.occasioni(elenco, n, fee) if console.puo(g.utente, "acquisizione") else []
    scadenze_dealer = console.scadenze(elenco)
    nuovi_dealer = console.dealer_nuovi(elenco, passi)
    in_arrivo = sum(p.importo_cent for p in Pagamento.query.filter(Pagamento.pagato_il.is_(None), Pagamento.scadenza >= oggi,
                                                                    Pagamento.scadenza <= oggi + timedelta(days=30))
                    if p.cliente_id in ids)
    return render_template("console/panoramica.html", righe=righe, n_attivi=len(attivi), in_arrivo=in_arrivo,
                           n_seguire=sum(1 for r in righe if 50 <= r["salute"][0] < 75),
                           n_prova=sum(1 for r in righe if r["stato"][0] == "prova"),
                           n_sospesi=sum(1 for r in righe if r["stato"][0] == "sospesa"),
                           mrr=mrr, incassato=incassato, fatturato=fatturato, scaduto=scaduto, variabile=variabile,
                           nuovi=nuovi, da_fare=da_fare, n_rischio=sum(1 for r in righe if r["salute"][0] < 50),
                           richieste=richieste, scadenze=scadenze, prossimi=prossimi, totali=totali,
                           serie_getvingo=serie_getvingo, serie_dealer=serie_dealer, mesi=etichette, per=per,
                           rispar=console.risparmio(totali["ddt_30"], totali["tocchi_30"]),
                           senza_2fa=not g.utente.totp_attivo, fs=fs, mese_dal=mese_dal, mese_prec=mese_prec,
                           occasioni=occasioni, scadenze_dealer=scadenze_dealer, nuovi_dealer=nuovi_dealer,
                           rende_minimo=console.RENDE_MINIMO, adesivo_minimo=console.ADESIVO_MINIMO_PCT)


MESI_INTERI = ["gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio", "agosto", "settembre",
               "ottobre", "novembre", "dicembre"]


def _da_fare_altro(elenco, oggi):
    """Righe di "Da fare" che non riguardano un dealer in difficoltà ma qualcosa da sistemare."""
    righe = []
    # 1) rate del mese scorso non ancora create (dal giorno 1 del mese dopo)
    a, m = (oggi.year, oggi.month - 1) if oggi.month > 1 else (oggi.year - 1, 12)
    periodo = f"{a}-{m:02d}"
    gia = {p.cliente_id for p in Pagamento.query.filter_by(periodo=periodo)}
    senza = [o for o in elenco if o.attiva and o.id not in gia and o.ha_prezzo
             and not (o.prova_fino and o.prova_fino >= date(a, m, 1))]
    if senza and console.puo(g.utente, "incassi"):
        righe.append({"icona": "doc", "classe": "arancio",
                      "titolo": f"Crea le rate di {MESI_INTERI[m - 1]} {a}",
                      "sotto": f"{len(senza)} dealer senza rata: " + ", ".join(o.nome for o in senza[:3])
                               + (" e altri" if len(senza) > 3 else ""),
                      "link": url_for("piattaforma.incassi")})
    # 2) dealer attivi senza i dati per fargli fattura
    aziende = {az.org_id: az for az in console._tutte(Azienda.query).all()}
    mancanti = [o for o in elenco if o.attiva and dati_mancanti(o, aziende.get(o.id))]
    if mancanti:
        righe.append({"icona": "doc", "classe": "",
                      "titolo": ("Dati per fatturare da completare: " + mancanti[0].nome) if len(mancanti) == 1
                                else f"{len(mancanti)} dealer senza i dati per fatturare",
                      "sotto": ", ".join(o.nome for o in mancanti[:3]) + (" e altri" if len(mancanti) > 3 else ""),
                      "link": url_for("piattaforma.cliente", org_id=mancanti[0].id, scheda="account") + "#fatturazione"})
    # 3) demo dei possibili clienti che scadono oggi o domani
    if console.puo(g.utente, "acquisizione"):
        for o in console.demo_temporanee()[0]:
            if (o.demo_scade - oggi).days <= 1:
                righe.append({"icona": "auto", "classe": "arancio",
                              "titolo": f"Demo di {o.nome} " + ("scade oggi" if o.demo_scade == oggi else "scade domani"),
                              "sotto": "Prorogala se la trattativa è ancora aperta",
                              "link": url_for("piattaforma.demo_clienti")})
    # 4) DDT dei dealer senza copia in archivio (l'unico servizio che tocca i documenti dei clienti)
    if console.puo(g.utente, "impostazioni"):
        for nome, ok, _, *nota in console.stato_sistema()["controlli"]:
            if nome == "Archivio PDF dei DDT" and not ok:
                righe.append({"icona": "attenzione", "classe": "rossa", "titolo": "Archivio dei DDT da controllare",
                              "sotto": (nota[0] if nota else "").replace(": premi Archivia ora", ""),
                              "link": url_for("piattaforma.sistema"),
                              "azione": ("Archivia ora", url_for("piattaforma.sistema_archivia_ddt"))})
    return righe


# ================================================================ CONCESSIONARIE

@bp.route("/clienti")
@solo_gestore
def clienti():
    """08/12/2026, richiesta dell'utente: i dealer per fase del ciclo (Onboarding, In prova, Attivi e a rischio,
    Sospesi; console.fase_dealer). Ogni fase mostra quello che serve lì: cosa manca all'avvio, quando scade la prova,
    la salute, da quando è sospeso. I vecchi indirizzi con ?filtro= portano alla fase giusta."""
    q = (request.args.get("q") or "").strip().lower()
    vecchio = {"attiva": "attivi", "prova": "prova", "sospesa": "sospesi", "rischio": "attivi"}
    filtro = request.args.get("filtro", "")
    fase = request.args.get("fase") or vecchio.get(filtro) or "attivi"
    if fase not in console.NOMI_FASE and fase != "tutti":
        fase = "attivi"
    if fase in ("onboarding", "prova") and console.puo(g.utente, "acquisizione"):
        return redirect(url_for("piattaforma.prospect"))  # 16/12/2026: avvio e prova stanno nella bacheca
    solo_rischio = False  # 12/12/2026: attivi e a rischio sempre insieme, in due sezioni
    tipo = request.args.get("tipo") or (filtro if filtro in ("concessionaria", "rivenditore") else "")
    if console.sposta_dealer_getvingo():
        db.session.commit()
    g.fase_console = fase
    province = {a.org_id: a.provincia for a in console._tutte(Azienda.query)}
    righe = []
    for r in console.righe_dealer():
        o = r["o"]
        if fase != "tutti" and r["fase"] != fase:
            continue
        if tipo and (o.tipo_cliente or "concessionaria") != tipo:
            continue
        if q and q not in o.nome.lower() and q not in (province.get(o.id) or "").lower():
            continue
        righe.append(dict(r, provincia=province.get(o.id, ""),
                          mancano=[nome for k, nome, _ in console.PASSI_AVVIO if not r["passi"].get(k)]))
    if fase == "attivi":  # i più a rischio in cima
        righe.sort(key=lambda r: (r["salute"][0], r["o"].nome.lower()))
    da_creare = []
    if fase in ("onboarding", "tutti") and console.puo(g.utente, "acquisizione"):
        da_creare = Prospect.query.filter(Prospect.fase == "vinta", Prospect.cliente_id.is_(None)) \
            .order_by(Prospect.aggiornato_at.desc()).all()
    return render_template("console/clienti.html", righe=righe, q=q, fase=fase, tipo=tipo, solo_rischio=solo_rischio,
                           conta=console.conta_fasi(), da_creare=da_creare, oggi=adesso().date(),
                           nome_fase=console.NOMI_FASE.get(fase, "Tutti i dealer"))


# 12/12/2026, richiesta dell'utente: schede in ordine di priorità e di uso, nomi corti e barra larga quanto serve
# 12/12/2026 sera, richiesta dell'utente: "Account" riguarda la concessionaria (dati, contratto e limiti, pacchetto,
# azienda e fatturazione, rete); le persone stanno a parte in "Utenze". La vecchia scheda Rete è dentro Account.
SCHEDE = [("riepilogo", "Riepilogo", "home"), ("account", "Account", "sede"), ("utenze", "Utenze", "utente"),
          ("funzioni", "Funzioni", "gestione"), ("adesivi", "Adesivi QR", "qr"),
          ("prezzo", "Prezzo", "doc"), ("analisi", "Analisi", "cronometro"), ("assistenza", "Assistenza", "chiave"),
          ("note", "Note", "chat")]  # 12/12/2026: la Rete sta dentro Account


@bp.route("/api/cerca")
@solo_gestore
def api_cerca():
    """14/12/2026, rifacimento fase 2: ricerca ⌘K della console. I dealer (nome, comune, provincia) e le trattative,
    al massimo 8 per gruppo; le pagine e le azioni le aggiunge il browser dalla barra laterale."""
    from .models import Prospect
    q = (request.args.get("q") or "").strip().lower()
    vuoto = {"dealer": [], "schede": [], "account": [], "partner": [], "proposte": [], "pacchetti": []}
    if len(q) < 2:
        return vuoto
    u = g.utente
    out = vuoto
    # 16/12/2026, richiesta dell'utente ("rendi il nuovo cerca più utile"): dealer anche per comune, provincia, P. IVA
    # e marchi; con uno o due dealer trovati anche le loro schede; account e partner di tutti i dealer; pacchetti
    if console.puo(u, "dealer"):
        elenco = console.clienti(prova=False)
        aziende = {a.org_id: a for a in console._tutte(Azienda.query.filter(Azienda.org_id.in_([o.id for o in elenco] or [0])))}
        for o in elenco:
            a = aziende.get(o.id)
            testo = " ".join(x for x in (o.nome, o.marchi_mandato or "", a.comune if a else "", a.provincia if a else "",
                                         a.piva if a else "", f"n. {o.numero}" if o.numero else "") if x).lower()
            if q in testo:
                dove = ", ".join(x for x in ((a.comune if a else ""), (a.provincia if a else "")) if x)
                out["dealer"].append({"url": url_for("piattaforma.cliente", org_id=o.id), "titolo": o.nome,
                                      "sotto": " · ".join(x for x in ("Dealer" + (f" n. {o.numero}" if o.numero else ""), dove, o.piano or "") if x)})
            if len(out["dealer"]) >= 8:
                break
        if 0 < len(out["dealer"]) <= 2:
            for d in out["dealer"]:
                oid = int(d["url"].rstrip("/").split("/")[-1])
                for k, nome, _ in SCHEDE:
                    if k != "riepilogo":
                        out["schede"].append({"url": url_for("piattaforma.cliente", org_id=oid, scheda=k), "titolo": f"{d['titolo']} · {nome}", "sotto": "Scheda del dealer"})
        ids = [o.id for o in elenco]
        nomi = {o.id: o.nome for o in elenco}
        for x in console._tutte(Utente.query.filter(Utente.org_id.in_(ids or [0]), Utente.supporto.isnot(True), Utente.eliminato.isnot(True),
                                                    db.or_(Utente.nome.ilike(f"%{q}%"), Utente.email.ilike(f"%{q}%")))).limit(6):
            out["account"].append({"url": url_for("piattaforma.utente_modifica", org_id=x.org_id, utente_id=x.id), "titolo": x.nome,
                                   "sotto": f"{funzioni.nome_ruolo(x.tipo, db.session.get(Organizzazione, x.org_id))} · {nomi.get(x.org_id, '')} · {x.email}"})
        for x in console._tutte(Sede.query.filter(Sede.org_id.in_(ids or [0]), Sede.tipo.in_(TIPI_PARTNER), Sede.nome.ilike(f"%{q}%"))).limit(6):
            out["partner"].append({"url": url_for("piattaforma.cliente", org_id=x.org_id, scheda="utenze") + "#ecosistema", "titolo": x.nome,
                                   "sotto": " · ".join(v for v in (Sede.TIPI.get(x.tipo, x.tipo), x.comune or "", f"partner di {nomi.get(x.org_id, '')}") if v)})
    if console.puo(u, "acquisizione"):
        for p in Prospect.query.filter(db.or_(Prospect.nome.ilike(f"%{q}%"), Prospect.comune.ilike(f"%{q}%"),
                                              Prospect.contatto.ilike(f"%{q}%"))).order_by(Prospect.aggiornato_at.desc()).limit(8):
            out["proposte"].append({"url": url_for("piattaforma.vendita", pid=p.id), "titolo": p.nome,
                                    "sotto": "Trattativa · " + Prospect.FASI.get(p.fase, p.fase) + (f" · {p.comune}" if p.comune else "")})
    if console.puo(u, "pacchetti"):
        for x in Piano.query.filter(Piano.nome.ilike(f"%{q}%")).limit(4):
            out["pacchetti"].append({"url": url_for("piattaforma.piano", pid=x.id), "titolo": x.nome, "sotto": "Pacchetto"})
    return out


@bp.route("/cliente/<int:org_id>")
@solo_gestore
def cliente(org_id):
    org = _organizzazione(org_id)
    if org.numero is None and org.numerabile and migrazioni.numera_dealer():  # es. un dealer di test diventato vero
        db.session.commit()
    scheda = request.args.get("scheda", "riepilogo")
    scheda = "analisi" if scheda == "utilizzo" else scheda
    scheda = "account" if scheda == "rete" else scheda  # 12/12/2026: la rete sta in Account
    if scheda == "account" and request.args.get("nuovo"):  # indirizzi di prima per "Nuovo account"
        scheda = "utenze"
    if scheda not in dict((s[0], s) for s in SCHEDE):
        scheda = "riepilogo"
    n = console.numeri().get(org.id, {})
    passi = console.avvio({org.id}).get(org.id, {})
    insoluti = console.pagamenti_aperti().get(org.id)
    ctx = dict(org=org, scheda=scheda, schede=SCHEDE, n=n, passi=passi, passi_avvio=console.PASSI_AVVIO,
               salute=console.salute(org, n, passi, insoluti), stato=console.stato_cliente(org),
               avvio=console.percento_avvio(passi), insoluti=insoluti,
               azienda=console._tutte(Azienda.query.filter_by(org_id=org.id)).first(),
               rispar=console.risparmio(n.get("ddt_30", 0), n.get("tocchi_30", 0)), aperta=assistenza_aperta(org))
    ctx["manca_fatt"] = dati_mancanti(org, ctx["azienda"])
    # 08/12/2026: la fase del dealer accende la sua voce nella barra; lo stock per la fee anche nella sua scheda
    riga = next((r for r in console.righe_dealer() if r["o"].id == org.id), None)
    g.fase_console = riga["fase"] if riga else None
    ctx["fase"] = riga["fase"] if riga else None
    # 09/12/2026 (caso Autosile): in Onboarding si dice subito quale passo dell'avvio lo tiene lì
    ctx["mancano"] = [nome for k, nome, _ in console.PASSI_AVVIO if not passi.get(k)] if ctx["fase"] == "onboarding" else []
    # 15/12/2026: percorso del dealer (Conosci → Attivo)
    trattativa = Prospect.query.filter_by(cliente_id=org.id).order_by(Prospect.id.desc()).first()
    ctx.update(percorso=console.percorso(trattativa, org, ctx["avvio"]), chi_avvio=console.CHI_AVVIO,
               da_attivare=console.da_attivare(org), trattativa=trattativa,
               giorni_prova=(org.prova_fino - adesso().date()).days if org.prova_fino else None,
               admin_in_attesa=console._tutte(Utente.query.filter_by(org_id=org.id, ruolo="admin", supporto=False,
                                                                       eliminato=False, invito_in_attesa=True)).first())
    if scheda == "riepilogo":
        # 16/12/2026, richiesta dell'utente: più dati utili nel riepilogo e la salute spiegata voce per voce
        dal30 = adesso() - timedelta(days=30)
        canone = console.canone_mese(org)
        ctx.update(controlli=console.controlli_salute(org, n, passi, insoluti), soglie=console.SOGLIE_SALUTE,
                   usate=console.funzioni_usate([org], dal30).get(org.id), rende_v=console.rende(n, canone),
                   canone_stima=canone,
                   prossima_rata=Pagamento.query.filter(Pagamento.cliente_id == org.id, Pagamento.pagato_il.is_(None))
                   .order_by(Pagamento.scadenza).first(),
                   ultime_note=NotaCliente.query.filter_by(cliente_id=org.id).order_by(NotaCliente.at.desc()).limit(3).all(),
                   n_adesivi=console.con_org(org.id, lambda: Tag.query.count()),
                   n_sedi=console.con_org(org.id, lambda: Sede.query.filter(Sede.tipo == "propria", Sede.attiva.is_(True)).count()),
                   prossima=next(((k, nome) for k, nome, _ in console.PASSI_AVVIO if not passi.get(k)), None))
    if scheda in ("riepilogo", "prezzo") and not org.prova and console.puo(g.utente, "incassi"):
        fee, ctx["mese_dal"], ctx["mese_prec"] = console.stock_per_fee([org])
        ctx["fee"] = fee[org.id]
    if scheda in ("riepilogo", "utenze"):
        ctx["utenti"] = console._tutte(Utente.query.filter_by(org_id=org.id, supporto=False, eliminato=False)
                                       .order_by(Utente.ruolo != "admin", Utente.ruolo, Utente.nome)).all()
        ctx["mansioni"] = funzioni.mansioni(org)
    if scheda == "utenze":
        attivi = funzioni.ruoli_attivi(org)
        mm = ctx["mansioni"]
        # 12/12/2026: account divisi per tipologia (mansione); comprese = quelle del pacchetto o con account.
        # 12/12/2026 notte: anche le tipologie in più; dipendenti della concessionaria e partner lavorazioni separati
        tutte = [(k, attivi is None or mm[k]["base"] in attivi, [u for u in ctx["utenti"] if u.tipo == k]) for k in mm]
        ctx["tipologie"] = [t for t in tutte if mm[t[0]]["base"] != "fornitore"]
        ctx["tipologie_partner"] = [t for t in tutte if mm[t[0]]["base"] == "fornitore"]
        ctx["fuori"] = [t for t in tutte if not t[1] and not t[2] and not mm[t[0]]["extra"]]
        ctx["nuovo_ruolo"] = request.args.get("nuovo", "")
        ctx["partner_scelto"] = request.args.get("partner", type=int)
        per_partner = {}
        for u in ctx["utenti"]:
            if u.ruolo == "fornitore" and u.sede_id:
                per_partner.setdefault(u.sede_id, []).append(u)
        ctx["partner_account"] = [(s, per_partner.get(s.id, [])) for s in _partner_lavorazioni(org)]
        ctx.update(descr_ruoli=funzioni.DESCR_RUOLI, mezzi=Movimento.MEZZI, posta_attiva=posta.configurata())
        fornitore_ok = attivi is None or "fornitore" in attivi
        ctx.update(scelta=_mansioni_scelta(org), partner=_partner_del_dealer(org), fornitore_ok=fornitore_ok,
                   scelta_partner={k: v["nome"] for k, v in mm.items() if v["base"] == "fornitore"} if fornitore_ok else {},
                   sedi_proprie=_sedi_proprie(org),
                   basi_nuove={r: funzioni.nome_ruolo(r, org) for r in Utente.RUOLI
                               if r != "admin" and (attivi is None or r in attivi)},
                   basi_fuori=[funzioni.nome_ruolo(r, org) for r in Utente.RUOLI
                               if r != "admin" and attivi is not None and r not in attivi],
                   globali_spente={k: v for k, v in funzioni.tipologie_globali().items() if k not in mm},
                   tipologie_globali_n=len(funzioni.tipologie_globali()),
                   conta_ruoli={k: funzioni.posti_mansione(org, k)[0] for k in mm})
    if scheda == "adesivi":
        ctx.update(console.con_org(org.id, _stato_etichette))
    if scheda == "funzioni":
        aree = []
        for chiave, area, nome, descrizione, icona, _ in funzioni.CATALOGO:
            if not aree or aree[-1][0] != area:
                aree.append((area, []))
            aree[-1][1].append(dict(chiave=chiave, nome=nome, descrizione=descrizione, icona=icona))
        conta = {}
        for u in console._tutte(Utente.query.filter_by(org_id=org.id, attivo=True, supporto=False, eliminato=False)):
            conta[u.tipo] = conta.get(u.tipo, 0) + 1
        ctx.update(aree=aree, stato_f=funzioni.stato(org), storia=funzioni.storia(org), nomi=funzioni.NOMI,
                   mansioni=funzioni.mansioni(org), conta_ruoli=conta, catalogo=funzioni.CATALOGO,
                   totale=len(funzioni.CHIAVI), piani=Piano.query.order_by(Piano.ordine, Piano.id).all(),
                   attivi=funzioni.ruoli_attivi(org))
        # 12/12/2026, richiesta dell'utente: la scheda è divisa per mansione ("" = tutto il dealer)
        mansione = request.args.get("mansione", "")
        mansione = mansione if mansione in ctx["mansioni"] else ""
        ctx["mansione"] = mansione
        piani_f, primo = funzioni.pacchetti_delle_funzioni()
        ctx["suo_pacchetto"] = funzioni.pacchetto_del_dealer(org, piani_f)
        ctx["pacchetto_di"] = primo
        if mansione:
            ctx["gruppi"], _ = funzioni.attivita_per_mansione(org, mansione)
            ctx["m"] = ctx["mansioni"][mansione]
            ctx["compresa"] = ctx["attivi"] is None or ctx["m"]["base"] in ctx["attivi"]
            # 18/12/2026: pagine del menu da computer e pagina d'ingresso della mansione
            ctx["pagine_admin"] = ctx["m"]["base"] == "admin"
            ctx["pagine_m"] = [] if ctx["m"]["base"] in ("admin", "fornitore") else funzioni.pagine_per_console(org, mansione)
    if scheda == "prezzo":
        sedi_n = max(1, console.con_org(org.id, lambda: Sede.query.filter(Sede.tipo == "propria", Sede.attiva.is_(True),
                                                                          Sede.sede_legale.isnot(True)).count()))
        ctx.update(pagamenti=Pagamento.query.filter_by(cliente_id=org.id).order_by(Pagamento.scadenza.desc()).all(),
                   piani=Piano.query.order_by(Piano.ordine, Piano.canone_cent).all(), metodi=Pagamento.METODI, oggi=adesso().date(),
                   fatture=Fattura.query.filter_by(cliente_id=org.id).order_by(Fattura.data.desc(), Fattura.id.desc()).all(),
                   sedi_n=sedi_n, mese=console.mese_corrente(org), metodi_pagamento=METODI_PAGAMENTO)
    if scheda == "account":
        ctx.update(rete=console.rete(org), piani=Piano.query.order_by(Piano.ordine, Piano.canone_cent).all(),
                   metodi_pagamento=METODI_PAGAMENTO)
    if scheda == "analisi":
        from . import analisi as analisi_mod, dashboard, periodo as periodo_mod, statistiche
        per = periodo_mod.leggi(request.args)
        np = console.numeri(per["dal"], per["al"]).get(org.id, {})
        serie, etichette = console.serie_cliente_periodo(org.id, per["dal"], per["al"])
        mia = g.org_id
        g.org_id = org.id  # i calcoli e il disegno della pagina leggono i dati della concessionaria
        try:
            s = statistiche.calcola(dal=per["dal"], al=per["al"])
            s["persone"] = None  # mai il dettaglio per persona (scelta dell'utente, privacy)
            ctx.update(serie=serie, mesi=etichette, ipotesi=console.ipotesi(), per=per, np=np,
                       rispar_p=console.risparmio(np.get("ddt_30", 0), np.get("tocchi_30", 0)),
                       a=analisi_mod.calcola(dal=per["dal"], al=per["al"]), s=s, fornitori_30=dashboard.fornitori_30(),
                       periodi=analisi_mod.PERIODI, durata=analisi_mod.durata,
                       base_periodo=url_for("piattaforma.cliente", org_id=org.id, scheda="analisi"))
            return render_template("console/cliente.html", **ctx)
        finally:
            g.org_id = mia
    if scheda == "assistenza":
        ctx.update(richieste=RichiestaAccesso.query.filter_by(cliente_id=org.id)
                   .order_by(RichiestaAccesso.chiesta_at.desc()).limit(20).all(),
                   ingressi=console._tutte(AccessoSupporto.query.filter_by(org_id=org.id)
                                           .order_by(AccessoSupporto.at.desc()).limit(30)).all())
    if scheda == "note":
        ctx.update(note=NotaCliente.query.filter_by(cliente_id=org.id).order_by(NotaCliente.at.desc()).all(),
                   tipi=NotaCliente.TIPI,
                   azioni=AzioneGestore.query.filter_by(cliente_id=org.id).order_by(AzioneGestore.at.desc()).limit(40).all())
    return render_template("console/cliente.html", **ctx)


@bp.route("/cliente/<int:org_id>/dati", methods=["POST"])
@solo_gestore
def cliente_dati(org_id):
    org = _organizzazione(org_id)
    try:
        nome = (request.form.get("nome") or "").strip()
        if nome:
            org.nome = nome[:200]
        org.contratto_dal = _data(request.form.get("contratto_dal"))
        org.prova_fino = _data(request.form.get("prova_fino"))
        org.prova_giorni = _intero(request.form.get("prova_giorni"))
        org.limite_auto = _intero(request.form.get("limite_auto"))
        org.limite_utenti = _intero(request.form.get("limite_utenti"))
        org.limite_adesivi = _intero(request.form.get("limite_adesivi"))
        if request.form.get("tipo_cliente") in Organizzazione.TIPI_CLIENTE:
            org.tipo_cliente = request.form["tipo_cliente"]
        org.marchi_mandato = (request.form.get("marchi_mandato") or "").strip()[:300] if org.tipo_cliente == "concessionaria" else ""
    except servizi.Vietato as e:
        flash(str(e), "errore")
        return redirect(url_for("piattaforma.cliente", org_id=org.id, scheda="account"))
    console.registra("Dati del contratto e limiti aggiornati", org.id)
    db.session.commit()
    flash("Dati salvati.", "ok")
    return redirect(url_for("piattaforma.cliente", org_id=org.id, scheda="account"))


@bp.route("/cliente/<int:org_id>/formazione", methods=["POST"])
@solo_gestore
def cliente_formazione(org_id):
    """15/12/2026: l'unico passo dell'avvio che non si spunta da solo."""
    org = _organizzazione(org_id)
    fatta = not console.dati_dealer(org).get("formazione_il")
    console.segna_formazione(org, fatta)
    console.registra("Formazione fatta" if fatta else "Formazione segnata da fare", org.id)
    db.session.commit()
    flash("Formazione segnata come fatta." if fatta else "Formazione segnata da fare.", "ok")
    return redirect(url_for("piattaforma.cliente", org_id=org.id) + "#percorso")


@bp.route("/cliente/<int:org_id>/attiva", methods=["POST"])
@solo_gestore
def cliente_attiva(org_id):
    """15/12/2026, richiesta dell'utente: ultimo passo del percorso. Controlla i dati per fatturare, segna il dealer
    attivo (da questo mese si fattura) e crea la rata dell'attivazione una tantum, se c'è."""
    org = _organizzazione(org_id)
    if org.attivato_at:
        return redirect(url_for("piattaforma.cliente", org_id=org.id))
    manca = dati_mancanti(org, console._tutte(Azienda.query.filter_by(org_id=org.id)).first())
    if manca:
        flash("Per attivarlo mancano: " + ", ".join(manca) + ".", "errore")
        return redirect(url_for("piattaforma.cliente", org_id=org.id, scheda="account") + "#fatturazione")
    oggi = adesso().date()
    org.attivato_at = adesso()
    if org.prova_fino and org.prova_fino >= oggi:
        org.prova_fino = oggi - timedelta(days=1)  # attivato prima della fine della prova: la prova finisce qui
    testo = f"{org.nome} attivato"
    if org.attivazione_cent and not Pagamento.query.filter_by(cliente_id=org.id, descrizione="Attivazione").first():
        db.session.add(Pagamento(cliente_id=org.id, descrizione="Attivazione", importo_cent=org.attivazione_cent,
                                 scadenza=oggi + timedelta(days=org.fatt_giorni or 30)))
        testo += f" · rata dell'attivazione {org.attivazione_cent / 100:.2f} €".replace(".", ",")
    console.registra(testo, org.id)
    db.session.commit()
    flash(f"{org.nome} è attivo: da questo mese si fattura." + (" Creata la rata dell'attivazione." if "rata" in testo else ""), "ok")
    return redirect(url_for("piattaforma.cliente", org_id=org.id) + "#percorso")


def _iban_valido(iban):
    """IBAN con il controllo mod 97 (per l'Italia 27 caratteri)."""
    import re as _re
    if not _re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]{10,30}", iban):
        return False
    numero = "".join(str(int(c, 36)) for c in iban[4:] + iban[:4])
    return int(numero) % 97 == 1


METODI_PAGAMENTO = ["Bonifico", "RID/SEPA", "Carta", "Stripe"]


@bp.route("/cliente/<int:org_id>/fatturazione", methods=["POST"])
@solo_gestore
def cliente_fatturazione(org_id):
    """03/12/2026, richiesta dell'utente: per ogni dealer tutti i dati per identificarlo e per i pagamenti.
    Ragione sociale, P. IVA e C.F. stanno nei Dati aziendali del dealer (sono anche il mittente dei DDT): qui si
    possono completare; indirizzo e posizione della sede legale li cambia solo il dealer (verificati sulla mappa)."""
    import re as _re
    org = _organizzazione(org_id)
    f = request.form
    try:
        az = console._tutte(Azienda.query.filter_by(org_id=org.id)).first()
        ragione = (f.get("ragione_sociale") or "").strip()
        piva = (f.get("piva") or "").replace(" ", "").upper()
        cf = (f.get("codice_fiscale") or "").replace(" ", "").upper()
        if piva and not anagrafica.piva_valida(piva):
            raise servizi.Vietato("Partita IVA non valida (11 cifre con la cifra di controllo).")
        if cf and not anagrafica.cf_valido(cf):
            raise servizi.Vietato("Codice fiscale non valido.")
        if az is not None:
            if ragione:
                az.ragione_sociale = ragione[:200]
            az.piva, az.codice_fiscale = piva or az.piva, cf or az.codice_fiscale
        sdi = (f.get("fatt_sdi") or "").strip().upper()
        if sdi and not _re.fullmatch(r"[A-Z0-9]{6,7}", sdi):
            raise servizi.Vietato("Il codice destinatario SDI ha 7 caratteri (6 per la pubblica amministrazione).")
        iban = (f.get("fatt_iban") or "").replace(" ", "").upper()
        if iban and not _iban_valido(iban):
            raise servizi.Vietato("IBAN non valido: controlla i caratteri.")
        for campo in ("fatt_pec", "fatt_email"):
            v = (f.get(campo) or "").strip()
            if v and not _re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", v):
                raise servizi.Vietato(f"Indirizzo email non valido: {v}")
        org.fatt_sdi, org.fatt_iban = sdi, iban
        org.fatt_pec = (f.get("fatt_pec") or "").strip()[:200]
        org.fatt_email = (f.get("fatt_email") or "").strip()[:200]
        org.fatt_referente = (f.get("fatt_referente") or "").strip()[:120]
        org.fatt_telefono = (f.get("fatt_telefono") or "").strip()[:40]
        org.fatt_intestatario = (f.get("fatt_intestatario") or "").strip()[:200]
        org.fatt_metodo = f.get("fatt_metodo") if f.get("fatt_metodo") in METODI_PAGAMENTO else ""
        giorni = _intero(f.get("fatt_giorni"))
        org.fatt_giorni = min(giorni, 120) if giorni else None
        org.fatt_note = (f.get("fatt_note") or "").strip()[:1000]
    except servizi.Vietato as e:
        db.session.rollback()
        flash(str(e), "errore")
        return redirect(url_for("piattaforma.cliente", org_id=org.id, scheda="account") + "#fatturazione")
    console.registra("Dati per identificazione e fatturazione aggiornati", org.id)
    db.session.commit()
    flash("Dati per la fatturazione salvati.", "ok")
    return redirect(url_for("piattaforma.cliente", org_id=org.id, scheda="account") + "#fatturazione")


def dati_mancanti(org, az):
    """Cosa manca per identificare il dealer e fargli fattura."""
    manca = []
    if az is None or not az.ragione_sociale:
        manca.append("ragione sociale")
    if az is None or not az.piva:
        manca.append("P. IVA")
    if az is None or not az.codice_fiscale:
        manca.append("codice fiscale")
    if az is None or not (az.indirizzo and az.comune and az.cap):
        manca.append("indirizzo della sede legale")
    if not (org.fatt_sdi or org.fatt_pec):
        manca.append("codice SDI o PEC")
    if not org.fatt_email:
        manca.append("email dell'amministrazione")
    if not org.fatt_metodo:
        manca.append("metodo di pagamento")
    if org.fatt_metodo == "RID/SEPA" and not org.fatt_iban:
        manca.append("IBAN per l'addebito")
    return manca


# ---------------------------------------------------------------- nuova, sospendi, inviti

@bp.route("/nuova", methods=["GET", "POST"])
@solo_gestore
def nuova():
    g.fase_console = "onboarding"  # 08/12/2026: un dealer nuovo comincia dall'onboarding
    piani = Piano.query.order_by(Piano.ordine, Piano.id).all()
    if request.method == "POST":
        f = {k: request.form.get(k, "").strip() for k in ("ragione_sociale", "nome", "email")}
        dati = Azienda(ragione_sociale=f["ragione_sociale"])  # solo per leggere e controllare il modulo
        try:
            if not all(f.values()):
                raise servizi.Vietato("Servono ragione sociale, nome ed email dell'amministratore.")
            anagrafica.leggi_fiscali(dati)
            anagrafica.leggi_indirizzo(dati)
            prova = _intero(request.form.get("prova_giorni"))
        except servizi.Vietato as e:
            flash(str(e), "errore")
            return render_template("piattaforma/nuova.html", f=f, dati=dati, piani=piani)
        mia = g.org_id
        try:
            org = servizi.crea_organizzazione(f["ragione_sociale"], f["email"], accessi.password_provvisoria(),
                                              admin_nome=f["nome"])
        except servizi.Vietato as e:
            db.session.rollback()
            g.org_id = mia
            flash(str(e), "errore")
            return render_template("piattaforma/nuova.html", f=f, dati=dati, piani=piani)
        # crea_organizzazione attiva la nuova: i dati aggiunti qui sotto vanno a lei
        azienda = Azienda.query.first()
        for campo in ("piva", "codice_fiscale", "indirizzo", "cap", "comune", "provincia", "stato", "lat", "lon"):
            setattr(azienda, campo, getattr(dati, campo))
        servizi.allinea_vettore_proprio(azienda)
        servizi.allinea_sede_legale(azienda)
        admin = Utente.query.filter_by(email=f["email"].lower()).first()
        admin.invito_in_attesa = True
        org.contratto_dal = adesso().date()
        if request.form.get("tipo_cliente") in Organizzazione.TIPI_CLIENTE:
            org.tipo_cliente = request.form["tipo_cliente"]
        org.marchi_mandato = (request.form.get("marchi_mandato") or "").strip()[:300] if org.tipo_cliente == "concessionaria" else ""
        org.prova_giorni = prova or None  # 15/12/2026: la prova parte da sola a avvio finito
        piano = db.session.get(Piano, request.form.get("piano_id", type=int) or 0)
        if piano:
            _applica_piano(org, piano)
        g.org_id = mia
        # 15/12/2026: anche il dealer creato da qui ha la sua trattativa (vinta), così il percorso è uno solo
        db.session.add(Prospect(nome=org.nome, fase="vinta", cliente_id=org.id, piano_id=piano.id if piano else None,
                                tipo_cliente=org.tipo_cliente, provincia=(azienda.provincia or "").upper()[:4],
                                comune=azienda.comune or "", aggiornato_at=adesso()))
        migrazioni.numera_dealer()  # 13/12/2026: il numero progressivo subito
        console.registra(f"Nuovo dealer {org.nome}" + (f" · pacchetto {piano.nome}" if piano else ""), org.id)
        db.session.commit()
        link, inviata, errore = accessi.invia_invito(admin, invitato_da="Getvingo")
        return render_template("admin/invito.html", u=admin, scopo="invito", link=link, inviata=inviata,
                               errore=errore, torna=url_for("piattaforma.cliente", org_id=org.id), durata_ore=168)
    return render_template("piattaforma/nuova.html", f={}, dati=None, piani=piani)


@bp.route("/<int:org_id>/stato", methods=["POST"])
@solo_gestore
def cambia_stato(org_id):
    org = _organizzazione(org_id)
    if org.id == g.utente.org_id:
        flash("Non puoi sospendere l'azienda con cui sei collegato.", "errore")
    else:
        org.attiva = not org.attiva
        console.registra("Accesso riattivato" if org.attiva else "Accesso sospeso", org.id)
        db.session.commit()
        flash(f"{org.nome}: {'accesso riattivato' if org.attiva else 'accesso sospeso, nessuno dei suoi utenti può entrare'}.",
              "ok")
    return redirect(request.referrer or url_for("piattaforma.cliente", org_id=org.id))


@bp.route("/<int:org_id>/invito/<int:utente_id>", methods=["POST"])
@solo_gestore
def rimanda_invito(org_id, utente_id):
    """Rimanda il link a un account del cliente (invito se non è mai entrato, altrimenti nuova password)."""
    _organizzazione(org_id)
    u = console._tutte(Utente.query.filter_by(id=utente_id, org_id=org_id, supporto=False)).first_or_404()
    if u.invito_in_attesa:
        link, inviata, errore = accessi.invia_invito(u, invitato_da="Getvingo")
        scopo = "invito"
    else:
        scopo, inviata, errore = "recupero", False, None
        link = accessi.crea_link(u, "recupero")
        if posta.configurata():
            try:
                accessi.invia_recupero(u)
                inviata = True
            except posta.ErrorePosta as e:
                errore = str(e)
    console.registra(f"{'Invito' if scopo == 'invito' else 'Link nuova password'} per {u.email}", org_id)
    db.session.commit()
    return render_template("admin/invito.html", u=u, scopo=scopo, link=link, inviata=inviata, errore=errore,
                           torna=url_for("piattaforma.cliente", org_id=org_id, scheda="utenze"),
                           durata_ore=accessi.DURATA[scopo] // 3600)


@bp.route("/<int:org_id>/utente/<int:utente_id>/attivo", methods=["POST"])
@solo_gestore
def utente_attivo(org_id, utente_id):
    org = _organizzazione(org_id)
    u = console._tutte(Utente.query.filter_by(id=utente_id, org_id=org_id, supporto=False)).first_or_404()
    if u.ruolo == "admin" and u.attivo and console._tutte(Utente.query.filter_by(
            org_id=org_id, ruolo="admin", attivo=True, supporto=False)).count() <= 1:
        flash("È l'ultimo amministratore attivo: non si può disattivare.", "errore")
    else:
        u.attivo = not u.attivo
        console.registra(f"Account {u.email} {'riattivato' if u.attivo else 'disattivato'}", org.id)
        db.session.commit()
        flash(f"{u.nome}: account {'riattivato' if u.attivo else 'disattivato'}.", "ok")
    return redirect(url_for("piattaforma.cliente", org_id=org.id, scheda="utenze"))


# 12/12/2026, richiesta dell'utente: dalla dashboard amministratore si aggiungono e si modificano gli account del dealer

def _partner_del_dealer(org):
    return [s for s in console._tutte(Sede.query.filter_by(org_id=org.id).order_by(Sede.nome))
            if s.esterna and not s.eliminata]


def _mansioni_scelta(org):
    """Tipologie dei dipendenti che il dealer può avere (comprese nel pacchetto, anche quelle in più) con il nome."""
    attivi = funzioni.ruoli_attivi(org)
    return {k: v["nome"] for k, v in funzioni.mansioni(org).items()
            if v["base"] in Utente.RUOLI_INTERNI and (attivi is None or v["base"] in attivi)}


def _sedi_proprie(org):
    """Sedi e piazzali della concessionaria (per la sede di lavoro degli account)."""
    return [s for s in console._tutte(Sede.query.filter_by(org_id=org.id, tipo="propria").order_by(Sede.nome))
            if s.attiva is not False and not s.eliminata]


def _posti_console(org, ruolo, escluso_id=None):
    """Il messaggio di funzioni.controlla_posti, scritto per chi usa la dashboard amministratore."""
    attivi = funzioni.ruoli_attivi(org)
    nome = funzioni.nome_ruolo(ruolo, org)
    if attivi is not None and funzioni.base_di(ruolo, org) not in attivi:
        return f"La mansione {nome} non è compresa nel pacchetto di {org.nome}: accendila nella scheda Funzioni."
    massimo = funzioni.mansioni(org).get(ruolo, {}).get("max")
    return (f"{org.nome} ha già {massimo} account con la mansione {nome}, il massimo previsto: "
            "alzalo nella scheda Funzioni o disattivane uno.")


def _admin_attivi(org_id, escluso_id=None):
    q = Utente.query.filter_by(org_id=org_id, ruolo="admin", attivo=True, supporto=False, eliminato=False)
    if escluso_id:
        q = q.filter(Utente.id != escluso_id)
    return console._tutte(q).count()


@bp.route("/<int:org_id>/utente/nuovo", methods=["POST"])
@solo_gestore
def utente_nuovo(org_id):
    """12/12/2026: un solo "Aggiungi account" per tutte le tipologie. 12/12/2026 notte, richieste dell'utente: due
    strade distinte, **dipendente della concessionaria** (nome, cognome, email, mansione a parole, sede di lavoro,
    tipologia, modo abituale di trasporto) e **partner lavorazioni** (partner, nome, cognome, email, mansione);
    niente più telefono. Invito per email o solo link, con messaggio personale."""
    org = _organizzazione(org_id)
    torna = url_for("piattaforma.cliente", org_id=org.id, scheda="utenze")
    f = request.form
    nome = " ".join(x for x in ((f.get("nome") or "").strip(), (f.get("cognome") or "").strip()) if x)[:120]
    email = (f.get("email") or "").strip().lower()[:200]
    qualifica = (f.get("qualifica") or "").strip()[:80]
    partner = f.get("tipo_account") == "partner"
    chiave = f.get("ruolo_partner" if partner else "ruolo") or ("fornitore" if partner else "")
    sede_id = sede_lavoro_id = None
    if not nome or "@" not in email:
        flash("Nome ed email sono obbligatori.", "errore")
        return redirect(torna)
    if partner:
        sede = next((s for s in _partner_del_dealer(org) if s.id == f.get("sede_id", type=int)), None)
        if sede is None:
            flash("Scegli il partner lavorazioni per cui lavora.", "errore")
            return redirect(torna)
        if funzioni.base_di(chiave, org) != "fornitore":
            flash("Scegli la tipologia del partner.", "errore")
            return redirect(torna)
        sede_id = sede.id
    else:
        if chiave not in _mansioni_scelta(org):
            flash("Scegli la tipologia.", "errore")
            return redirect(torna)
        sede_l = next((s for s in _sedi_proprie(org) if s.id == f.get("sede_lavoro_id", type=int)), None)
        sede_lavoro_id = sede_l.id if sede_l else None
    if console._tutte(Utente.query.filter_by(email=email)).first():
        flash("Email già registrata su Getvingo.", "errore")
        return redirect(torna)
    if funzioni.controlla_posti(org, chiave):
        flash(_posti_console(org, chiave), "errore")
        return redirect(torna)
    u = accessi.nuovo_utente_invitato(nome, email, funzioni.base_di(chiave, org), sede_id)
    u.imposta_nome((f.get("nome") or "").strip(), (f.get("cognome") or "").strip())
    u.org_id = org.id
    u.invito_in_attesa = True
    funzioni.applica_tipologia(u, chiave, org)
    u.qualifica, u.sede_lavoro_id = qualifica, sede_lavoro_id
    if not partner and f.get("mezzo") in Movimento.MEZZI:
        u.mezzo = f["mezzo"]
    console.registra(f"Nuovo account {email} ({funzioni.nome_ruolo(chiave, org)})", org.id)
    db.session.commit()
    link, inviata, errore = accessi.invia_invito(u, invitato_da="Getvingo", messaggio=(f.get("messaggio") or "").strip()[:400],
                                                 solo_link=f.get("invio") == "link")
    return render_template("admin/invito.html", u=u, scopo="invito", link=link, inviata=inviata, errore=errore,
                           torna=torna, durata_ore=accessi.DURATA["invito"] // 3600)


@bp.route("/<int:org_id>/utente/<int:utente_id>", methods=["GET", "POST"])
@solo_gestore
def utente_modifica(org_id, utente_id):
    org = _organizzazione(org_id)
    u = console._tutte(Utente.query.filter_by(id=utente_id, org_id=org_id, supporto=False, eliminato=False)).first_or_404()
    torna = url_for("piattaforma.cliente", org_id=org.id, scheda="utenze")
    tipo_u = u.tipo
    mm = funzioni.mansioni(org)
    if u.ruolo == "fornitore":
        scelta = {k: v["nome"] for k, v in mm.items() if v["base"] == "fornitore"}
    else:
        scelta = _mansioni_scelta(org)
        if tipo_u not in scelta:  # la sua tipologia resta tra le scelte
            scelta[tipo_u] = funzioni.nome_ruolo(tipo_u, org)
    partner = _partner_del_dealer(org)
    if request.method == "POST" and request.form.get("azione") == "sposta":
        gruppo = request.form.get("gruppo", "")
        sede = next((s for s in partner if f"p{s.id}" == gruppo), None)
        try:
            if gruppo != "dealer" and sede is None:
                raise servizi.Vietato("Scegli dove spostare l'account.")
            testo = servizi.sposta_account(u, org, sede, request.form.get("tipologia", ""))
        except servizi.Vietato as e:
            db.session.rollback()
            flash(str(e), "errore")
            return redirect(url_for("piattaforma.utente_modifica", org_id=org.id, utente_id=u.id) + "#sposta")
        console.registra(f"Account {u.email}: {testo}", org.id)
        db.session.commit()
        flash(f"{u.nome}: {testo}.", "ok")
        return redirect(url_for("piattaforma.utente_modifica", org_id=org.id, utente_id=u.id))
    if request.method == "POST":
        cognome = request.form.get("cognome")
        nome = " ".join(x for x in ((request.form.get("nome") or "").strip(), (cognome or "").strip()) if x)[:120]
        email = (request.form.get("email") or "").strip().lower()[:200]
        ruolo = request.form.get("ruolo") or tipo_u
        attivo = request.form.get("attivo") == "1"
        errore = None
        if not nome or "@" not in email:
            errore = "Nome ed email sono obbligatori."
        elif console._tutte(Utente.query.filter(Utente.email == email, Utente.id != u.id)).first():
            errore = "Email già usata da un altro account."
        elif ruolo not in scelta:
            errore = "Scegli una tipologia compresa nel pacchetto del dealer."
        elif u.ruolo == "admin" and (ruolo != "admin" or not attivo) and _admin_attivi(org.id, u.id) == 0:
            errore = "È l'unico amministratore attivo del dealer: prima nominane un altro."
        elif ruolo != tipo_u:
            errore = _posti_console(org, ruolo, u.id) if funzioni.controlla_posti(org, ruolo, escluso_id=u.id) else None
        if errore:
            flash(errore, "errore")
            return redirect(url_for("piattaforma.utente_modifica", org_id=org.id, utente_id=u.id))
        cambi = []
        if (nome, email) != (u.nome, u.email):
            cambi.append(f"dati {u.email} → {email}" if email != u.email else f"nome {nome}")
        if ruolo != tipo_u:
            cambi.append(f"tipologia {funzioni.nome_ruolo(tipo_u, org)} → {funzioni.nome_ruolo(ruolo, org)}")
        if u.ruolo == "fornitore":
            sede = next((s for s in partner if s.id == request.form.get("sede_id", type=int)), None)
            if sede is not None and sede.id != u.sede_id:
                cambi.append(f"partner {sede.nome}")
                u.sede_id = sede.id
        if attivo != bool(u.attivo):
            cambi.append("riattivato" if attivo else "disattivato")
        mezzo = request.form.get("mezzo", u.mezzo or "")
        mezzo = mezzo if mezzo in Movimento.MEZZI else ""
        qualifica = (request.form.get("qualifica", u.qualifica or "") or "").strip()[:80]
        sede_l = next((x for x in _sedi_proprie(org) if x.id == request.form.get("sede_lavoro_id", type=int)), None)
        sede_lavoro_id = sede_l.id if sede_l and u.ruolo != "fornitore" else None
        if (qualifica, mezzo, sede_lavoro_id) != (u.qualifica or "", u.mezzo or "", u.sede_lavoro_id):
            cambi.append("mansione, sede e trasporto")
        u.qualifica, u.mezzo, u.sede_lavoro_id = qualifica, mezzo, sede_lavoro_id
        if cognome is not None and (cognome or "").strip() != (u.cognome or "") and nome == u.nome:
            cambi.append("cognome")
        u.imposta_nome((request.form.get("nome") or "").strip(), cognome)
        u.email, u.attivo = email, attivo
        funzioni.applica_tipologia(u, ruolo, org)
        g.pop("_permessi", None)
        if cambi:
            console.registra(f"Account {u.email}: " + ", ".join(cambi), org.id)
        db.session.commit()
        flash(f"{u.nome}: account salvato." if cambi else "Nessun cambiamento.", "ok")
        return redirect(torna)
    gruppi, _ = funzioni.attivita_per_account(org, u)
    n_misura = sum(1 for _, voci, _ in gruppi for r in voci if r.get("su_misura"))
    return render_template("console/account.html", org=org, u=u, tipo_u=tipo_u, scelta=scelta, partner=partner,
                           n_misura=n_misura,
                           mezzi=Movimento.MEZZI, sedi_proprie=_sedi_proprie(org),
                           schede=SCHEDE, scheda="utenze", gruppi=gruppi, m=mm[tipo_u],
                           colleghi=funzioni.posti_mansione(org, tipo_u)[0],
                           sposta_dip=_mansioni_scelta(org),
                           sposta_partner={k: v["nome"] for k, v in mm.items() if v["base"] == "fornitore"})


# ---------------------------------------------------------------- funzioni e mansioni

@bp.route("/funzioni")
@solo_gestore
def funzioni_pagina():
    """Prima era una pagina a sé: ora è la scheda "Funzioni e mansioni" di ogni concessionaria."""
    org_id = request.args.get("org", type=int)
    if org_id is None:
        primo = next(iter(console.clienti()), None)
        if primo is None:
            return redirect(url_for("piattaforma.indice"))
        org_id = primo.id
    return redirect(url_for("piattaforma.cliente", org_id=org_id, scheda="funzioni"))


@bp.route("/<int:org_id>/funzioni", methods=["POST"])
@solo_gestore
def funzioni_salva(org_id):
    """Un interruttore (chiave + attiva, dalla pagina senza ricaricare) o tutto il modulo insieme."""
    org = _organizzazione(org_id)
    tutte = request.form.get("tutte")
    if tutte in ("accendi", "spegni"):
        nuovo = {k: tutte == "accendi" for k in funzioni.CHIAVI}
    elif request.form.get("chiave"):
        chiave = request.form["chiave"]
        if chiave not in funzioni.CHIAVI:
            abort(400)
        nuovo = {chiave: request.form.get("attiva") == "1"}
    else:
        nuovo = {k: request.form.get("f_" + k) == "1" for k in funzioni.CHIAVI}
    cambi = funzioni.imposta(org, nuovo, _chi())
    if cambi:
        org.piano = org.piano if not org.piano or org.piano.endswith("(su misura)") else org.piano + " (su misura)"
        console.registra("Funzioni: " + ", ".join(f"{funzioni.NOMI[k]} {'accesa' if a else 'spenta'}" for k, a in cambi), org.id)
    db.session.commit()
    current_app.logger.warning("Gestore %s cambia le funzioni di %s: %s", g.utente.email, org.nome, cambi)
    if request.headers.get("X-Richiesta") == "fetch":
        return {"ok": True, "attive": funzioni.attive(org), "totale": len(funzioni.CHIAVI),
                "cambi": [{"funzione": funzioni.NOMI[k], "accesa": a} for k, a in cambi]}
    if cambi:
        testo = ", ".join(f"{funzioni.NOMI[k]} · {'accesa' if a else 'spenta'}" for k, a in cambi[:3])
        if len(cambi) > 3:
            testo += f" e altre {len(cambi) - 3}"
        flash(f"{org.nome}: {testo}.", "ok")
    return redirect(url_for("piattaforma.cliente", org_id=org.id, scheda="funzioni"))


@bp.route("/<int:org_id>/mansioni", methods=["POST"])
@solo_gestore
def mansioni_salva(org_id):
    org = _organizzazione(org_id)
    nuove = {}
    try:
        for ruolo in Utente.RUOLI:
            nuove[ruolo] = {"nome": request.form.get(f"nome_{ruolo}", ""),
                            "max": _intero(request.form.get(f"max_{ruolo}")) or None,
                            "spente": [k for k in funzioni.CHIAVI if request.form.get(f"spenta_{ruolo}_{k}") == "1"]}
    except servizi.Vietato as e:
        flash(str(e), "errore")
        return redirect(url_for("piattaforma.cliente", org_id=org.id, scheda="funzioni"))
    cambi = funzioni.imposta_mansioni(org, nuove, _chi())
    comprese = [r for r in Utente.RUOLI if r == "admin" or request.form.get(f"compresa_{r}") == "1"]
    if funzioni.imposta_ruoli_attivi(org, None if len(comprese) == len(Utente.RUOLI) else comprese, _chi()):
        cambi += 1
    if cambi:
        console.registra(f"Mansioni aggiornate ({cambi})", org.id)
    db.session.commit()
    flash(f"Mansioni di {org.nome} salvate." if cambi else "Nessun cambiamento.", "ok")
    return redirect(url_for("piattaforma.cliente", org_id=org.id, scheda="funzioni") + "#mansioni")


@bp.route("/<int:org_id>/tipologia/<ruolo>", methods=["POST"])
@solo_gestore
def tipologia(org_id, ruolo):
    """12/12/2026, richiesta dell'utente: nella scheda Account si aggiungono, tolgono e rinominano le tipologie di
    utenza del dealer. Rinominare cambia solo il nome che vede il dealer: per Getvingo resta la stessa mansione
    (Utente.ruolo non cambia), quindi le statistiche tengono insieme le stesse tipologie su tutti i dealer."""
    org = _organizzazione(org_id)
    tutte = funzioni.mansioni(org)
    if ruolo not in tutte:
        abort(404)
    torna = url_for("piattaforma.cliente", org_id=org.id, scheda="utenze")
    azione = request.form.get("azione")
    m = tutte[ruolo]
    vecchio = m["nome"]
    if m["extra"] and azione == "rinomina":
        if funzioni.rinomina_tipologia(org, ruolo, request.form.get("nome", ""), _chi()):
            nuovo_nome = funzioni.mansioni(org)[ruolo]["nome"]
            console.registra(f"Tipologia «{vecchio}» → «{nuovo_nome}»", org.id)
            flash(f"{vecchio} ora si chiama {nuovo_nome}: permessi e pagina iniziale non cambiano.", "ok")
    elif m["extra"] and azione == "togli":
        n = funzioni.posti_mansione(org, ruolo)[0]
        if n:
            flash(f"{vecchio} ha ancora {n} account attiv{'o' if n == 1 else 'i'}: cambia loro tipologia o "
                  "disattivali, poi togli la tipologia.", "errore")
            return redirect(torna + f"#tipo-{ruolo}")
        funzioni.togli_tipologia(org, ruolo, _chi())
        console.registra(f"Tipologia {vecchio} tolta", org.id)
        flash(f"{vecchio}: tolta.", "ok")
        db.session.commit()
        return redirect(torna)
    elif m["extra"]:
        abort(400)
    elif azione == "rinomina":
        if funzioni.imposta_mansioni(org, {ruolo: {"nome": request.form.get("nome", ""), "max": m["max"],
                                                   "spente": m["spente"]}}, _chi()):
            nuovo_nome = funzioni.mansioni(org)[ruolo]["nome"]
            console.registra(f"Tipologia {m['nome_base']}: «{vecchio}» → «{nuovo_nome}»", org.id)
            flash(f"{vecchio} ora si chiama {nuovo_nome} per {org.nome}: permessi e pagina iniziale non cambiano.", "ok")
    elif azione in ("togli", "aggiungi") and ruolo != "admin":
        attivi = funzioni.ruoli_attivi(org)
        comprese = set(Utente.RUOLI) if attivi is None else set(attivi)
        if azione == "togli":
            n = funzioni.posti_mansione(org, ruolo)[0]
            if n:
                flash(f"{vecchio} ha ancora {n} account attiv{'o' if n == 1 else 'i'}: cambia loro mansione o "
                      "disattivali, poi togli la tipologia.", "errore")
                return redirect(torna + f"#tipo-{ruolo}")
            comprese.discard(ruolo)
        else:
            comprese.add(ruolo)
        if funzioni.imposta_ruoli_attivi(org, None if comprese >= set(Utente.RUOLI) else sorted(comprese), _chi()):
            console.registra(f"Tipologia {vecchio} {'tolta' if azione == 'togli' else 'aggiunta'}", org.id)
            flash(f"{vecchio}: {'tolta, il dealer non può più creare questi account' if azione == 'togli' else 'aggiunta'}.", "ok")
    else:
        abort(400)
    db.session.commit()
    return redirect(torna + f"#tipo-{ruolo}")


# 12/12/2026, richiesta dell'utente: dalla dashboard amministratore si creano i partner lavorazioni del dealer e se ne
# cambiano tutte le impostazioni (nome, tipo, indirizzo verificato, dati fiscali, email dei DDT, attivo), con i suoi account.
TIPI_PARTNER = ("carrozzeria", "officina", "allestitore", "altro")


def _partner_lavorazioni(org):
    return [s for s in _partner_del_dealer(org) if s.tipo in TIPI_PARTNER]


@bp.route("/<int:org_id>/partner/nuovo", methods=["GET", "POST"])
@bp.route("/<int:org_id>/partner/<int:sede_id>", methods=["GET", "POST"])
@solo_gestore
def partner(org_id, sede_id=None):
    from .admin import _email_ddt, _luogo_dal_modulo
    org = _organizzazione(org_id)
    s = console._tutte(Sede.query.filter_by(id=sede_id, org_id=org.id)).first_or_404() if sede_id else \
        Sede(org_id=org.id, tipo="carrozzeria")
    if sede_id and s.tipo not in TIPI_PARTNER:
        abort(404)
    if request.method == "POST":
        if request.form.get("azione") == "attiva" and sede_id:
            s.attiva = not s.attiva
            console.registra(f"Partner {s.nome} {'riattivato' if s.attiva else 'disattivato'}", org.id)
            db.session.commit()
            flash(f"{s.nome} {'riattivato' if s.attiva else 'disattivato'}.", "ok")
            return redirect(url_for("piattaforma.partner", org_id=org.id, sede_id=s.id))
        try:
            if request.form.get("tipo") not in TIPI_PARTNER:
                raise servizi.Vietato("Scegli il tipo di partner.")
            _luogo_dal_modulo(s)
            s.email_ddt = _email_ddt()
            doppio = console._tutte(Sede.query.filter(Sede.org_id == org.id, Sede.nome == s.nome,
                                                      Sede.id != (s.id or 0), Sede.eliminata.isnot(True))).first()
            if doppio:
                raise servizi.Vietato(f"{org.nome} ha già un luogo che si chiama {s.nome}.")
        except servizi.Vietato as e:
            db.session.rollback()
            flash(str(e), "errore")
            if not sede_id:
                return render_template("console/partner.html", org=org, s=s, nuovo=True, tipi=TIPI_PARTNER,
                                       account=[], sede_tipi=Sede.TIPI)
            return redirect(url_for("piattaforma.partner", org_id=org.id, sede_id=s.id))
        if not sede_id:
            s.org_id = org.id
            db.session.add(s)
        console.registra(f"Partner lavorazioni {'aggiornato' if sede_id else 'creato'}: {s.nome}", org.id)
        db.session.commit()
        flash(f"{s.nome} salvato." if sede_id else f"{s.nome} creato. Ora puoi aggiungere i suoi account.", "ok")
        return redirect(url_for("piattaforma.partner", org_id=org.id, sede_id=s.id))
    account = console._tutte(Utente.query.filter_by(org_id=org.id, sede_id=s.id, supporto=False, eliminato=False)
                             .order_by(Utente.nome)).all() if sede_id else []
    return render_template("console/partner.html", org=org, s=s, nuovo=not sede_id, tipi=TIPI_PARTNER,
                           account=account, sede_tipi=Sede.TIPI, mansioni=funzioni.mansioni(org))


@bp.route("/<int:org_id>/tipologia-nuova", methods=["POST"])
@solo_gestore
def tipologia_nuova(org_id):
    """12/12/2026 notte, richiesta dell'utente: una tipologia di account in più per il dealer (es. due Preparatore:
    "Lavaggio" e "Preparazione elettronica"), con le sue autorizzazioni; per Getvingo conta come la sua base."""
    org = _organizzazione(org_id)
    torna = url_for("piattaforma.cliente", org_id=org.id, scheda="utenze")
    base, nome = request.form.get("base"), (request.form.get("nome") or "").strip()
    if base not in Utente.RUOLI or base == "admin" or not nome:
        flash("Scrivi il nome e scegli su quale tipologia di Getvingo si basa.", "errore")
        return redirect(torna + "#nuova-tipologia")
    attivi = funzioni.ruoli_attivi(org)
    if attivi is not None and base not in attivi:
        flash(f"{funzioni.nome_ruolo(base, org)} non è compresa nel pacchetto di {org.nome}: una tipologia basata su "
              "questa non si potrebbe dare a nessun account. Rimettila da «Rimetti una tipologia di Getvingo» o cambia "
              "pacchetto.", "errore")
        return redirect(torna + "#nuova-tipologia")
    if any(v["nome"].lower() == nome.lower() for v in funzioni.mansioni(org).values()):
        flash(f"{org.nome} ha già una tipologia «{nome}».", "errore")
        return redirect(torna + "#nuova-tipologia")
    chiave = funzioni.crea_tipologia(org, base, nome, _chi())
    console.registra(f"Nuova tipologia {nome} (come {funzioni.nome_ruolo(base, org)})", org.id)
    db.session.commit()
    flash(f"Tipologia {nome} creata: parte con le stesse autorizzazioni di {funzioni.nome_ruolo(base, org)}, "
          "cambiale da «Cosa può fare».", "ok")
    return redirect(torna + f"#tipo-{chiave}")


@bp.route("/tipologie", methods=["GET", "POST"])
@solo_gestore
def tipologie():
    """12/12/2026, richiesta dell'utente: tipologie di account nuove valide per tutti i dealer; l'attivazione la decide
    il gestore dealer per dealer (scheda Utenze → Tipologie di Getvingo)."""
    if request.method == "POST":
        if request.form.get("azione") == "togli":
            chiave = request.form.get("chiave", "")
            voce = funzioni.tipologie_globali().get(chiave)
            if voce and funzioni.togli_globale(chiave):
                console.registra(f"Tipologia di Getvingo {voce['nome']} tolta dall'elenco")
                db.session.commit()
                flash(f"{voce['nome']} tolta dall'elenco: i dealer che l'hanno accesa la tengono.", "ok")
            return redirect(url_for("piattaforma.tipologie"))
        if request.form.get("azione") == "modifica":  # 13/12/2026: nome e permessi di una tipologia di Getvingo
            chiave = request.form.get("chiave", "")
            voce = funzioni.tipologie_globali().get(chiave)
            if voce is None:
                abort(404)
            scelti = ({a[0]: request.form.get(f"perm_{a[0]}") == "1" for a in funzioni.AUTORIZZAZIONI}
                      if request.form.get("con_permessi") and voce["base"] != "fornitore" else None)
            aggiornati = funzioni.modifica_globale(chiave, request.form.get("nome"), scelti,
                                                   request.form.get("applica") == "1", g.utente.nome,
                                                   spente=_sezioni_spente() if voce["base"] != "fornitore" else None)
            console.registra(f"Tipologia di Getvingo {voce['nome']}: nome e permessi aggiornati"
                             + (f" anche per {len(aggiornati)} dealer" if aggiornati else ""))
            db.session.commit()
            flash(f"Tipologia salvata" + (f": permessi aggiornati anche per {', '.join(o.nome for o in aggiornati)}."
                                          if aggiornati else "."), "ok")
            return redirect(url_for("piattaforma.tipologie"))
        base, nome = request.form.get("base"), (request.form.get("nome") or "").strip()
        if request.form.get("chi") == "partner":  # 13/12/2026 sera: ruolo nuovo per le persone dei partner
            base = "fornitore"
        if base not in Utente.RUOLI or base == "admin" or not nome:
            flash("Scrivi il nome del ruolo e scegli la sua pagina iniziale.", "errore")
            return redirect(url_for("piattaforma.tipologie"))
        nomi = {v["nome"].lower() for v in funzioni.tipologie_globali().values()} | \
            {n.lower() for n in Utente.RUOLI.values()}
        if nome.lower() in nomi:
            flash(f"Esiste già una tipologia «{nome}».", "errore")
            return redirect(url_for("piattaforma.tipologie"))
        funzioni.crea_globale(base, nome, {a[0]: request.form.get(f"perm_{a[0]}") == "1"
                                           for a in funzioni.AUTORIZZAZIONI}
                              if base != "fornitore" and request.form.get("con_permessi") else None,
                              spente=_sezioni_spente() if base != "fornitore" else None)
        console.registra(f"Nuovo ruolo {nome} (pagina iniziale: {Utente.RUOLI[base]})")
        db.session.commit()
        flash(f"Ruolo {nome} creato. Accendilo per i dealer che lo usano dalla loro scheda Utenze.", "ok")
        return redirect(url_for("piattaforma.tipologie"))
    voci = funzioni.tipologie_globali()
    dealer = console.clienti()
    accesa = {k: [o for o in dealer if k in funzioni.extra(o)] for k in voci}
    return render_template("console/tipologie.html", voci=voci, accesa=accesa, base=Utente.RUOLI,
                           sezioni=[(k, funzioni.NOMI[k]) for k in funzioni.SEZIONI_RUOLO],
                           pagine_iniziali=funzioni.PAGINE_INIZIALI,
                           basi={r: n for r, n in Utente.RUOLI.items() if r != "admin"},
                           autorizzazioni=funzioni.AUTORIZZAZIONI,
                           permessi={k: funzioni.permessi_globale(k) for k in voci},
                           di_base={r: funzioni.permessi_di_base(r) for r in Utente.RUOLI},
                           # 14/12/2026, richiesta dell'utente: in Ruoli e permessi anche i ruoli di Getvingo, con tutto
                           # quello che possono e non possono fare
                           standard=[(r, Utente.RUOLI[r], funzioni.DESCR_RUOLI.get(r, "")) for r in
                                     ("admin", "backoffice", "venditore", "consegne", "preparatore", "resp_commerciale",
                                      "fornitore")],
                           sempre=SEMPRE_RUOLO, limiti=LIMITI_RUOLO)


# cosa vale per ogni ruolo, oltre alle autorizzazioni (testi della pagina Ruoli e permessi)
SEMPRE_RUOLO = ["Vedere i veicoli in stock e dove sono", "Toccare l'adesivo NFC", "Spostare i veicoli con il DDT",
                "Confermare gli arrivi", "Segnalare i danni"]
LIMITI_RUOLO = {
    "admin": {"puo": ["Entrare in Gestione: utenti, luoghi, vettori, adesivi", "Annullare, correggere ed eliminare"],
              "non": []},
    "venditore": {"sempre": ["Vedere i veicoli in stock e la mappa", "Prendere un veicolo libero («È mia»)",
                             "Segnalare i danni"],
                  "puo": [], "non": ["Vedere movimentazioni, DDT, lavorazioni e preparazioni", "Spostare i veicoli con il DDT"]},
    "fornitore": {"sempre": ["Vedere i veicoli che sono da lui o in arrivo da lui", "Toccare l'adesivo NFC",
                             "Confermare gli arrivi", "Confermare la fine dei lavori e preparare il DDT di rientro",
                             "Segnalare i danni"],
                  "puo": [], "non": ["Vedere lo stock della concessionaria", "Vedere le statistiche"]},
}


def _sezioni_spente():
    """13/12/2026 sera: sezioni del portale che il ruolo nuovo NON vede (spunte tolte). None se il modulo non le ha."""
    if not request.form.get("con_sezioni"):
        return None
    return [k for k in funzioni.SEZIONI_RUOLO if request.form.get(f"sez_{k}") != "1"]


@bp.route("/<int:org_id>/tipologia-globale", methods=["POST"])
@solo_gestore
def tipologia_globale(org_id):
    """Accende per il dealer una tipologia di Getvingo (per spegnerla: «Togli la tipologia» come le altre)."""
    org = _organizzazione(org_id)
    chiave = request.form.get("chiave", "")
    voce = funzioni.tipologie_globali().get(chiave)
    if voce is None:
        abort(404)
    attivi = funzioni.ruoli_attivi(org)
    if attivi is not None and voce["base"] not in attivi:
        flash(f"{voce['nome']} si basa su {funzioni.nome_ruolo(voce['base'], org)}, che non è nel pacchetto di "
              f"{org.nome}: prima rimetti quella tipologia o cambia pacchetto.", "errore")
        return redirect(url_for("piattaforma.cliente", org_id=org.id, scheda="utenze") + "#tipologie-getvingo")
    if funzioni.attiva_globale(org, chiave, _chi()):
        console.registra(f"Tipologia di Getvingo {voce['nome']} accesa", org.id)
        db.session.commit()
        flash(f"{voce['nome']} accesa per {org.nome}.", "ok")
    return redirect(url_for("piattaforma.cliente", org_id=org.id, scheda="utenze") + f"#tipo-{chiave}")


@bp.route("/<int:org_id>/mansione/<ruolo>/voce", methods=["POST"])
@solo_gestore
def mansione_voce(org_id, ruolo):
    """12/12/2026: un interruttore della mansione (funzione o autorizzazione), salvato subito."""
    org = _organizzazione(org_id)
    base = funzioni.base_di(ruolo, org)
    if base is None:
        abort(404)
    tipo, chiave, attiva = request.form.get("tipo"), request.form.get("chiave"), request.form.get("attiva") == "1"
    nome_m = funzioni.nome_ruolo(ruolo, org)
    if tipo == "funzione" and chiave in funzioni.CHIAVI:
        cambiato = funzioni.imposta_funzione_mansione(org, ruolo, chiave, attiva, _chi())
        voce = funzioni.NOMI[chiave]
    elif tipo == "autorizzazione" and chiave in {a[0] for a in funzioni.autorizzazioni_di(base)} and \
            (base in Utente.RUOLI_INTERNI or base == "fornitore") and base != "admin":
        cambiato = bool(funzioni.imposta_permessi(org, ruolo, {chiave: attiva}, _chi()))
        voce = funzioni.NOMI_AUT[chiave]
    elif tipo in ("pagina", "ingresso") and base in ("admin", "fornitore"):
        abort(400)  # 18/12/2026: l'amministratore non si limita, i partner hanno il loro menu
    elif tipo == "pagina" and chiave in funzioni.CHIAVI_PAGINE and chiave not in funzioni.PAGINE_FISSE:
        # 18/12/2026, richiesta dell'utente: pagina mostrata o nascosta nel menu da computer della mansione
        cambiato = funzioni.imposta_pagina_mansione(org, ruolo, chiave, attiva, _chi())
        voce = f"pagina {funzioni.NOMI_PAGINE[chiave]} nel menu"
    elif tipo == "ingresso" and chiave in funzioni.CHIAVI_PAGINE:
        attiva = True  # si sceglie un ingresso, non si spegne
        cambiato = funzioni.imposta_ingresso_mansione(org, ruolo, chiave, _chi())
        voce = f"si entra da {funzioni.NOMI_PAGINE[chiave]}"
    else:
        abort(400)
    if cambiato:
        console.registra(f"{nome_m}: {voce} {'sì' if attiva else 'no'}", org.id)
    db.session.commit()
    if request.headers.get("X-Richiesta") == "fetch":
        return {"ok": True, "cambiato": cambiato}
    flash(f"{nome_m} · {voce}: {'sì' if attiva else 'no'}.", "ok")
    return redirect(url_for("piattaforma.cliente", org_id=org.id, scheda="funzioni", mansione=ruolo))


@bp.route("/<int:org_id>/utente/<int:utente_id>/voce", methods=["POST"])
@solo_gestore
def utente_voce(org_id, utente_id):
    """16/12/2026, richiesta dell'utente: una funzione o un'autorizzazione accesa o spenta solo per questo account.
    azione=ripristina → torna come la sua tipologia."""
    org = _organizzazione(org_id)
    u = console._tutte(Utente.query.filter_by(id=utente_id, org_id=org.id)).first_or_404()
    if request.form.get("azione") == "ripristina":
        n = funzioni.togli_su_misura(org, u, _chi())
        if n:
            console.registra(f"Account {u.email}: di nuovo come la sua tipologia", org.id)
        db.session.commit()
        flash(f"{u.nome}: di nuovo come la sua tipologia." if n else "Era già come la sua tipologia.", "ok")
        return redirect(url_for("piattaforma.utente_modifica", org_id=org.id, utente_id=u.id) + "#cosa-puo")
    if request.form.get("azione") in ("tutte_si", "tutte_no") and u.ruolo != "admin":
        # 16/12/2026, richiesta dell'utente: un pulsante per accendere o spegnere tutto per questo account
        accesa = request.form["azione"] == "tutte_si"
        gruppi, _ = funzioni.attivita_per_account(org, u)
        n = sum(funzioni.imposta_su_misura(org, u, r["tipo"], r["chiave"], accesa, _chi())
                for _, voci, _ in gruppi for r in voci if not r.get("fissa") and not (r["tipo"] == "funzione" and r["bloccata"]))
        if n:
            console.registra(f"Account {u.email}: tutto {'acceso' if accesa else 'spento'}", org.id)
        db.session.commit()
        flash(f"{u.nome}: {'tutto acceso' if accesa else 'tutto spento'} ({n} voci cambiate).", "ok")
        return redirect(url_for("piattaforma.utente_modifica", org_id=org.id, utente_id=u.id) + "#cosa-puo")
    tipo, chiave, attiva = request.form.get("tipo"), request.form.get("chiave"), request.form.get("attiva") == "1"
    if u.ruolo == "admin" or tipo not in ("funzione", "autorizzazione") or \
            (tipo == "autorizzazione" and u.ruolo not in Utente.RUOLI_INTERNI and u.ruolo != "fornitore"):
        abort(400)
    cambiato = funzioni.imposta_su_misura(org, u, tipo, chiave, attiva, _chi())
    voce = funzioni.NOMI.get(chiave) or funzioni.NOMI_AUT.get(chiave) or chiave
    if cambiato:
        console.registra(f"Account {u.email}: {voce} {'sì' if attiva else 'no'}", org.id)
    db.session.commit()
    if request.headers.get("X-Richiesta") == "fetch":
        return {"ok": True, "cambiato": cambiato}
    flash(f"{u.nome} · {voce}: {'sì' if attiva else 'no'}.", "ok")
    return redirect(url_for("piattaforma.utente_modifica", org_id=org.id, utente_id=u.id) + "#cosa-puo")


@bp.route("/<int:org_id>/mansione/<ruolo>", methods=["POST"])
@solo_gestore
def mansione_salva(org_id, ruolo):
    """12/12/2026: nome, account massimi e "compresa nel pacchetto" di una mansione del dealer."""
    org = _organizzazione(org_id)
    if ruolo not in funzioni.mansioni(org):
        abort(404)
    torna = url_for("piattaforma.cliente", org_id=org.id, scheda="funzioni", mansione=ruolo)
    try:
        massimo = _intero(request.form.get("max")) or None
    except servizi.Vietato as e:
        flash(str(e), "errore")
        return redirect(torna)
    m = funzioni.mansioni(org)[ruolo]
    cambi = funzioni.imposta_mansioni(org, {ruolo: {"nome": m["nome"] if m["extra"] else request.form.get("nome", ""),
                                                    "max": massimo, "spente": m["spente"]}}, _chi())
    if m["extra"] and request.form.get("nome") and funzioni.rinomina_tipologia(org, ruolo, request.form["nome"], _chi()):
        cambi += 1
    if ruolo != "admin" and not m["extra"]:
        attivi = funzioni.ruoli_attivi(org)
        comprese = set(Utente.RUOLI) if attivi is None else set(attivi)
        if request.form.get("compresa") == "1":
            comprese.add(ruolo)
        else:
            comprese.discard(ruolo)
        tutte = comprese >= set(Utente.RUOLI)
        if funzioni.imposta_ruoli_attivi(org, None if tutte else sorted(comprese), _chi()):
            cambi += 1
    if cambi:
        console.registra(f"Mansione {funzioni.nome_ruolo(ruolo, org)} aggiornata", org.id)
    db.session.commit()
    flash(f"Mansione {funzioni.nome_ruolo(ruolo, org)} salvata." if cambi else "Nessun cambiamento.", "ok")
    return redirect(torna)


# ---------------------------------------------------------------- prezzo, piani, pagamenti

def _ingressi_stimati(org):
    """Ingressi al mese da comprendere nel fisso: media degli ultimi mesi del dealer; se è nuovo, la stima della sua
    trattativa (nuove + usate acquistate + permute); altrimenti dallo stock (minimo del pacchetto compreso)."""
    from . import vendite
    n = console.ingressi_suggeriti([org]).get(org.id)
    if n:
        return n
    t = Prospect.query.filter_by(cliente_id=org.id).first()
    if t is not None and (t.auto_stimate or t.analisi):
        return max(1, vendite.ingressi_stimati(t))
    return vendite.ingressi_da_stock(max(console.stock_oggi().get(org.id, 0), org.auto_minime or 0))


def _testo_prezzo(org):
    """Il prezzo del dealer in una riga, per il registro."""
    if org.fasce_prezzo:
        return "fee al mese " + ", ".join(f"fino a {a} veicoli {c / 100:.2f} €" for a, c in org.fasce_prezzo)
    return (f"{(org.per_auto_cent or 0) / 100:.2f} € per veicolo in stock (minimo {org.auto_minime or 0}), "
            f"{(org.per_nfc_cent or 0) / 100:.2f} € per ingresso, {org.ingressi_compresi or 0} ingressi compresi")


def _applica_piano(org, piano):
    """Prezzo (calcolato sulle sedi del cliente), limiti, adesivi, mansioni comprese e funzioni del pacchetto."""
    from . import vendite
    sedi = max(1, console.con_org(org.id, lambda: Sede.query.filter(Sede.tipo == "propria", Sede.attiva.is_(True),
                                                                    Sede.sede_legale.isnot(True)).count()))
    org.piano = piano.nome
    org.canone_cent = piano.canone_cent
    org.per_auto_cent, org.per_nfc_cent = piano.per_auto_cent, piano.per_nfc_cent
    org.auto_minime, org.fasce = piano.auto_minime, piano.fasce
    org.attivazione_cent = piano.attivazione_cent
    if org.fasce:  # 27/12/2026: fee a fasce, gli ingressi non contano
        org.ingressi_compresi = None
    elif not org.ingressi_compresi:  # 08/12/2026: il fisso mensile = ingressi compresi × prezzo per ingresso
        org.ingressi_compresi = _ingressi_stimati(org)
    org.limite_auto = piano.limite_auto
    org.limite_utenti = piano.limite_utenti
    org.limite_adesivi = piano.adesivi_inclusi
    try:
        stato = json.loads(piano.funzioni or "{}")
    except ValueError:
        stato = {}
    funzioni.imposta(org, {k: bool(stato.get(k, True)) for k in funzioni.CHIAVI}, f"Piano {piano.nome}")
    funzioni.imposta_ruoli_attivi(org, vendite.ruoli_piano(piano), f"Piano {piano.nome}")
    # 03/12/2026: account massimi per mansione del pacchetto (es. 10 Partner lavorazioni nel Piazzale)
    massimi = vendite.massimi_piano(piano)
    if massimi:
        attuali = funzioni.mansioni(org)
        funzioni.imposta_mansioni(org, {r: {"nome": attuali[r]["nome"], "max": m, "spente": attuali[r]["spente"]}
                                        for r, m in massimi.items() if r in attuali}, f"Piano {piano.nome}")


@bp.route("/<int:org_id>/prezzo", methods=["POST"])
@solo_gestore
def prezzo_salva(org_id):
    org = _organizzazione(org_id)
    piano = db.session.get(Piano, request.form.get("piano_id", type=int) or 0)
    if request.form.get("azione") == "piano" and piano:
        _applica_piano(org, piano)
        console.registra(f"Applicato il pacchetto {piano.nome} ({_testo_prezzo(org)}, "
                         f"attivazione {(piano.attivazione_cent or 0) / 100:.2f} €)", org.id)
        db.session.add(NotaCliente(cliente_id=org.id, autore=_chi(), tipo="piano", testo=f"Applicato il pacchetto {piano.nome}."))
        db.session.commit()
        flash(f"{org.nome}: pacchetto {piano.nome} applicato (prezzo, limiti e funzioni).", "ok")
        return redirect(url_for("piattaforma.cliente", org_id=org.id, scheda="prezzo"))
    if request.form.get("azione") == "cancella":  # 16/12/2026, richiesta dell'utente: cancellare il prezzo del dealer
        prima = org.piano or "su misura"
        org.piano = None
        org.canone_cent = org.per_auto_cent = org.per_nfc_cent = org.attivazione_cent = None
        org.auto_minime = org.sconto_pct = org.ingressi_compresi = org.fasce = None
        org.prezzo_note = ""
        console.registra(f"Prezzo cancellato (era {prima})", org.id)
        db.session.add(NotaCliente(cliente_id=org.id, autore=_chi(), tipo="piano", testo=f"Prezzo cancellato (era {prima})."))
        db.session.commit()
        flash(f"{org.nome}: prezzo cancellato. Pagamenti e fatture restano.", "ok")
        return redirect(url_for("piattaforma.cliente", org_id=org.id, scheda="prezzo"))
    if request.form.get("azione") == "stima":  # 08/12/2026: ingressi compresi dalla stima degli ultimi mesi
        prima, org.ingressi_compresi = org.ingressi_compresi, _ingressi_stimati(org)
        console.registra(f"Ingressi compresi: {prima or 0} → {org.ingressi_compresi} al mese (stima)", org.id)
        db.session.commit()
        flash(f"Ingressi compresi nel fisso: {org.ingressi_compresi} al mese.", "ok")
        return redirect(url_for("piattaforma.cliente", org_id=org.id, scheda="prezzo"))
    prezzo_prima = (org.canone_cent, org.per_auto_cent, org.per_nfc_cent, org.auto_minime, org.sconto_pct, org.attivazione_cent, org.fasce)
    try:
        org.canone_cent = _euro(request.form.get("canone"))
        org.per_auto_cent = _euro(request.form.get("per_auto"))
        org.per_nfc_cent = _euro(request.form.get("per_nfc"))
        if "ingressi_compresi" in request.form:
            org.ingressi_compresi = _intero(request.form.get("ingressi_compresi"))
        org.auto_minime = _intero(request.form.get("auto_minime"))
        org.sconto_pct = min(100, _intero(request.form.get("sconto")) or 0) or None
        org.attivazione_cent = _euro(request.form.get("attivazione"))
        org.fasce = prezzi.dal_modulo(request.form, _euro, _intero, servizi.Vietato)
        if org.fasce:
            org.per_auto_cent = org.per_nfc_cent = org.auto_minime = org.ingressi_compresi = None
        org.prezzo_note = (request.form.get("prezzo_note") or "").strip()
        org.stripe_cliente = (request.form.get("stripe_cliente") or "").strip() or None
    except servizi.Vietato as e:
        db.session.rollback()
        flash(str(e), "errore")
        return redirect(url_for("piattaforma.cliente", org_id=org.id, scheda="prezzo"))
    # gli ingressi compresi sono una stima del dealer, non un prezzo: cambiarli non rende il pacchetto "su misura"
    if (org.canone_cent, org.per_auto_cent, org.per_nfc_cent, org.auto_minime, org.sconto_pct, org.attivazione_cent, org.fasce) != prezzo_prima:
        if org.piano and not org.piano.endswith("(su misura)"):
            org.piano += " (su misura)"
        org.piano = org.piano or "Su misura"
    console.registra(f"Prezzo: {_testo_prezzo(org)}, "
                     f"fisso {org.canone_netto_cent / 100:.2f} €/mese, attivazione {(org.attivazione_cent or 0) / 100:.2f} €", org.id)
    db.session.commit()
    flash("Prezzo salvato.", "ok")
    return redirect(url_for("piattaforma.cliente", org_id=org.id, scheda="prezzo"))


@bp.route("/<int:org_id>/pagamento", methods=["POST"])
@solo_gestore
def pagamento_nuovo(org_id):
    org = _organizzazione(org_id)
    try:
        importo = _euro(request.form.get("importo"))
        scadenza = _data(request.form.get("scadenza"))
        if not importo or not scadenza:
            raise servizi.Vietato("Servono importo e scadenza.")
        p = Pagamento(cliente_id=org.id, importo_cent=importo, scadenza=scadenza,
                      descrizione=(request.form.get("descrizione") or "").strip()[:200],
                      periodo=(request.form.get("periodo") or "").strip()[:7] or None,
                      fattura=(request.form.get("fattura") or "").strip()[:40])
        pagato = _data(request.form.get("pagato_il"))
        if pagato:
            p.pagato_il, p.metodo = pagato, (request.form.get("metodo") or "")[:20]
    except servizi.Vietato as e:
        flash(str(e), "errore")
        return redirect(url_for("piattaforma.cliente", org_id=org.id, scheda="prezzo"))
    db.session.add(p)
    console.registra(f"Pagamento aggiunto: {p.descrizione or 'senza descrizione'} {importo / 100:.2f} €", org.id)
    db.session.commit()
    flash("Pagamento aggiunto.", "ok")
    return redirect(url_for("piattaforma.cliente", org_id=org.id, scheda="prezzo"))


@bp.route("/pagamento/<int:pid>", methods=["POST"])
@solo_gestore
def pagamento_aggiorna(pid):
    p = db.session.get(Pagamento, pid) or abort(404)
    azione = request.form.get("azione")
    if azione == "pagato":
        p.pagato_il = _data(request.form.get("pagato_il")) or adesso().date()
        p.metodo = (request.form.get("metodo") or p.metodo or "")[:20]
        console.registra(f"Pagamento segnato come pagato: {p.descrizione} {p.importo_cent / 100:.2f} €", p.cliente_id)
    elif azione == "non_pagato":
        p.pagato_il = None
        console.registra(f"Pagamento riaperto: {p.descrizione}", p.cliente_id)
    elif azione == "elimina":
        console.registra(f"Pagamento eliminato: {p.descrizione} {p.importo_cent / 100:.2f} €", p.cliente_id)
        db.session.delete(p)
    db.session.commit()
    return redirect(request.referrer or url_for("piattaforma.incassi"))


# ---------------------------------------------------------------- assistenza a distanza

@bp.route("/<int:org_id>/richiesta", methods=["POST"])
@solo_gestore
def richiesta_accesso(org_id):
    """Chiede a un amministratore del cliente di aprire l'accesso per qualche ora."""
    org = _organizzazione(org_id)
    if RichiestaAccesso.query.filter_by(cliente_id=org.id, stato="attesa").first():
        flash("C'è già una richiesta in attesa di risposta.", "errore")
        return redirect(url_for("piattaforma.cliente", org_id=org.id, scheda="assistenza"))
    ore = request.form.get("ore", type=int) or 24
    r = RichiestaAccesso(cliente_id=org.id, chiesta_da=g.utente.email, ore=min(max(ore, 1), 168),
                         motivo=(request.form.get("motivo") or "").strip()[:500])
    db.session.add(r)
    console.registra(f"Richiesta di accesso per {r.ore} ore", org.id)
    db.session.commit()
    if posta.configurata():
        for a in console._tutte(Utente.query.filter_by(org_id=org.id, ruolo="admin", attivo=True, supporto=False)):
            try:
                posta.invia(a.email, "Getvingo chiede di entrare per assistenza", "richiesta_accesso", utente=a,
                            azienda=org.nome, motivo=r.motivo, ore=r.ore)
            except Exception:  # noqa: BLE001 — la richiesta resta visibile nel portale anche senza email
                pass
    flash(f"Richiesta mandata: gli amministratori di {org.nome} la vedono in cima al portale e la approvano con un tocco.",
          "ok")
    return redirect(url_for("piattaforma.cliente", org_id=org.id, scheda="assistenza"))


@bp.route("/richiesta/<int:rid>/annulla", methods=["POST"])
@solo_gestore
def richiesta_annulla(rid):
    r = db.session.get(RichiestaAccesso, rid) or abort(404)
    if r.stato in ("attesa", "approvata"):
        r.stato = "annullata"
        r.scade_at = min(r.scade_at, adesso()) if r.scade_at else None
        console.registra("Richiesta di accesso annullata / accesso chiuso", r.cliente_id)
        db.session.commit()
    return redirect(url_for("piattaforma.cliente", org_id=r.cliente_id, scheda="assistenza"))


# ---------------------------------------------------------------- note

@bp.route("/<int:org_id>/nota", methods=["POST"])
@solo_gestore
def nota(org_id):
    org = _organizzazione(org_id)
    testo = (request.form.get("testo") or "").strip()
    if testo:
        tipo = request.form.get("tipo") if request.form.get("tipo") in NotaCliente.TIPI else "nota"
        db.session.add(NotaCliente(cliente_id=org.id, autore=_chi(), tipo=tipo, testo=testo[:4000]))
        db.session.commit()
    return redirect(url_for("piattaforma.cliente", org_id=org.id, scheda="note"))


# ---------------------------------------------------------------- ingresso per assistenza

def _utente_supporto(org):
    """L'utente "Supporto Getvingo" della concessionaria (amministratore), creato al primo ingresso.
    Ha una password casuale che nessuno conosce: si usa solo entrando dalla console."""
    u = Utente.query.filter_by(org_id=org.id, supporto=True) \
        .execution_options(tutte_le_organizzazioni=True).first()
    if u is None:
        u = Utente(org_id=org.id, nome="Supporto Getvingo", email=f"supporto-{org.id}@getvingo.com",
                   ruolo="admin", supporto=True)
        u.imposta_password(accessi.password_provvisoria())
        db.session.add(u)
    u.attivo, u.ruolo, u.invito_in_attesa = True, "admin", False
    return u


def _avvisa_amministratori(org, gestore_email):
    """Email agli amministratori del cliente a ogni ingresso dell'assistenza (se la posta è attiva)."""
    if not posta.configurata() or org.prova:  # 03/12/2026: niente email per demo e concessionarie di test
        return
    for a in Utente.query.filter_by(org_id=org.id, ruolo="admin", attivo=True, supporto=False) \
            .execution_options(tutte_le_organizzazioni=True):
        try:
            posta.invia(a.email, "Getvingo: accesso dell'assistenza", "accesso_supporto", utente=a,
                        azienda=org.nome, gestore=gestore_email, quando=adesso())
        except posta.ErrorePosta:
            pass


@bp.route("/<int:org_id>/entra", methods=["POST"])
@solo_gestore
def entra(org_id):
    """Il gestore entra nella concessionaria come suo amministratore ("Supporto Getvingo"):
    vede e modifica tutto, e ogni azione resta firmata Supporto Getvingo."""
    org = _organizzazione(org_id)
    if org.id == g.utente.org_id:
        session["vista_concessionaria"] = True  # la propria concessionaria: si apre la vista da concessionario
        return redirect(url_for("main.home"))
    if not assistenza_aperta(org):
        flash(f"{org.nome} non ha consentito l'assistenza: mandagli una richiesta di accesso da questa pagina.", "errore")
        return redirect(url_for("piattaforma.cliente", org_id=org.id, scheda="assistenza"))
    _entra_come_supporto(org)
    flash(f"Sei dentro {org.nome} come Supporto Getvingo: vedi e modifichi tutto.", "ok")
    return redirect(url_for("main.home"))


def _entra_come_supporto(org, utente=None, gestore_u=None):
    """utente: 23/12/2026, nelle demo di Getvingo anche l'utenza di prova di una mansione (prova_come);
    gestore_u: il gestore vero quando si cambia utenza da dentro la demo."""
    gestore_u = gestore_u or g.utente
    gestore_id, gestore_ph, gestore_email = gestore_u.id, gestore_u.password_hash[-16:], gestore_u.email
    supporto = utente or _utente_supporto(org)
    supporto.ultimo_accesso_at = adesso()
    db.session.add(AccessoSupporto(org_id=org.id, gestore=gestore_email))
    console.registra("Ingresso per assistenza" if utente is None else f"Ingresso nella demo come {supporto.nome}", org.id)
    db.session.commit()
    if utente is None:
        _avvisa_amministratori(org, gestore_email)
    current_app.logger.warning("Gestore %s entra in %s (id %s) come %s", gestore_email, org.nome, org.id, supporto.nome)
    nuova_sessione(uid=supporto.id, gestore_uid=gestore_id, gestore_ph=gestore_ph)


@bp.route("/torna", methods=["POST"])
def torna():
    """Dalla concessionaria cliente si torna alla console, con il proprio account di gestore."""
    orig = g.get("gestore_originale")
    if orig is None:
        return redirect(url_for("main.home"))
    cliente_id = g.utente.org_id if g.get("utente") else None
    nuova_sessione(uid=orig.id, ph=orig.password_hash[-16:])
    if cliente_id:
        org = db.session.get(Organizzazione, cliente_id)
        if org is not None and org.prova:  # torna da dove si era partiti: demo, demo di un cliente o test
            if org.demo_getvingo and not org.demo_scade:  # 23/12/2026: alla scheda della sua demo
                return redirect(url_for("piattaforma.prova_demo", scheda="dealer" if org.id == console.id_demo_dealer() else None))
            return redirect(url_for("piattaforma.demo_clienti" if org.demo_scade else "piattaforma.prova_demo", scheda=None if org.demo_scade else "test"))
        return redirect(url_for("piattaforma.cliente", org_id=cliente_id, scheda="assistenza"))
    return redirect(url_for("piattaforma.indice"))


# ================================================================ PROVA E DEMO (02/12/2026)

@bp.route("/vista/esci")
@solo_gestore
def vista_esci():
    """Chiude la vista da concessionaria e torna alla console."""
    session.pop("vista_concessionaria", None)
    return redirect(url_for("piattaforma.indice"))


@bp.route("/prova")
@solo_gestore
def prova_demo():
    """03/12/2026 sera, richiesta dell'utente: qui c'è solo la Demo GETVINGO, la concessionaria con cui provare nuove
    funzioni e visualizzazioni senza entrare in un cliente vero (fuori da ogni statistica). Le demo con i dati di un
    possibile cliente stanno in Acquisizione → Demo per i clienti; le concessionarie di test in Impostazioni."""
    demo = console.demo_getvingo()
    console.sposta_dealer_getvingo()
    scheda = request.args.get("scheda") if request.args.get("scheda") in ("test", "dealer") else ""
    dealer = console.demo_dealer()
    db.session.commit()
    return render_template("console/prova.html", demo=demo, n=console.numeri(), test=console.concessionarie_test(),
                           con_prova=_ha_veicoli_di_prova(demo) if demo else False,
                           scheda=scheda, dealer=dealer, piani=Piano.query.order_by(Piano.canone_cent, Piano.id).all(),
                           utenze_beta=utenze_demo(demo) if demo else [], utenze_dealer=utenze_demo(dealer) if dealer else [])


def _demo_scelta():
    """La demo su cui agire nei moduli della pagina Demo: quella per le prove o quella "come i dealer"."""
    return console.demo_dealer() if request.form.get("quale") == "dealer" else console.demo_getvingo()


def _pacchetto_demo_dealer(org, piano):
    """15/12/2026: la demo "come i dealer" vede quello che vede un dealer col pacchetto scelto: funzioni, mansioni e
    limiti del pacchetto, firme obbligatorie e niente strumenti per i test (come un cliente vero)."""
    _applica_piano(org, piano)
    org.firme_facoltative = False
    funzioni.imposta(org, {"strumenti_test": False}, "Demo come i dealer")


@bp.route("/prova/dealer/nuova", methods=["POST"])
@solo_gestore
def prova_dealer_nuova():
    """15/12/2026, richiesta dell'utente: seconda demo con lo stato attuale del portale come lo vede un dealer, accanto
    alla Demo GETVINGO dove si provano le funzioni nuove. Nasce piena di veicoli in ogni stato."""
    from . import prova
    import secrets as _s
    if console.demo_dealer() is not None:
        db.session.commit()
        flash("La demo come i dealer esiste già.", "errore")
        return redirect(url_for("piattaforma.prova_demo", scheda="dealer"))
    piano = db.session.get(Piano, request.form.get("piano_id", type=int) or 0)
    mia = g.org_id
    try:
        org = servizi.crea_organizzazione(console.NOME_DEMO_DEALER, f"admin-{_s.token_hex(4)}@{prova.DOMINIO}",
                                          accessi.password_provvisoria(), admin_nome="Amministratore (demo)")
    except servizi.Vietato as e:
        db.session.rollback()
        g.org_id = mia
        flash(str(e), "errore")
        return redirect(url_for("piattaforma.prova_demo", scheda="dealer"))
    org.prova, org.demo_getvingo, org.firme_facoltative, org.contratto_dal = True, True, False, adesso().date()
    g.org_id = mia
    console.segna_demo_dealer(org)
    db.session.commit()
    org_id, n = org.id, 0
    g.org_id = org_id
    admin = Utente.query.filter_by(ruolo="admin").first()
    try:
        n = prova.carica(admin)
        db.session.commit()
    except Exception as e:  # noqa: BLE001 — la demo resta, senza veicoli
        db.session.rollback()
        current_app.logger.exception("Veicoli di prova non caricati in %s", org_id)
        flash(f"Demo creata, veicoli di prova non caricati: {e}", "errore")
    g.org_id = mia
    org = db.session.get(Organizzazione, org_id)
    if piano:
        _pacchetto_demo_dealer(org, piano)
    console.registra("Creata la demo come i dealer" + (f" ({piano.nome})" if piano else "") + (f" con {n} veicoli" if n else ""), org.id)
    db.session.commit()
    flash("Demo come i dealer creata" + (f" col pacchetto {piano.nome}" if piano else "") + ".", "ok")
    return redirect(url_for("piattaforma.prova_demo", scheda="dealer"))


@bp.route("/prova/dealer/pacchetto", methods=["POST"])
@solo_gestore
def prova_dealer_pacchetto():
    """Cambia il pacchetto di una delle due demo, per vedere cosa vede un dealer Start, Pro o Max.
    23/12/2026, richiesta di Enrico: anche nella Beta (quale=beta), che tiene firme facoltative e strumenti per i test
    e ha in più "Tutto acceso" (piano_id=tutto: ogni funzione e ogni mansione, nessun limite)."""
    beta = request.form.get("quale") == "beta"
    org = console.demo_getvingo() if beta else console.demo_dealer()
    if org is None:
        abort(404)
    nome = "Beta" if beta else "Versione attuale"
    if beta and request.form.get("piano_id") == "tutto":
        org.piano = None
        org.limite_auto = org.limite_utenti = org.limite_adesivi = None
        funzioni.imposta(org, {k: True for k in funzioni.CHIAVI}, "Beta: tutto acceso")
        funzioni.imposta_ruoli_attivi(org, None, "Beta: tutto acceso")
        console.registra("Beta: tutto acceso", org.id)
        db.session.commit()
        flash("Beta con tutto acceso: ogni funzione e ogni mansione, senza limiti.", "ok")
        return redirect(url_for("piattaforma.prova_demo"))
    piano = db.session.get(Piano, request.form.get("piano_id", type=int) or 0)
    if piano is None:
        abort(404)
    if beta:
        _applica_piano(org, piano)
        funzioni.imposta(org, {"strumenti_test": True}, "Beta")
    else:
        _pacchetto_demo_dealer(org, piano)
    console.registra(f"{nome}: pacchetto {piano.nome}", org.id)
    db.session.commit()
    flash(f"{nome} ora ha il pacchetto {piano.nome}: vede quello che vede un dealer {piano.nome}.", "ok")
    return redirect(url_for("piattaforma.prova_demo", scheda=None if beta else "dealer"))


# 23/12/2026, richiesta di Enrico: in tutte e due le demo di Getvingo una vista per ogni tipologia di utenza, ciascuna
# con la sua utenza di prova (admin.utente_di_prova: "vedi-<ruolo>-<demo>@prova.getvingo.invalid")
RUOLI_DEMO = ("admin", "backoffice", "venditore", "consegne", "preparatore", "resp_commerciale", "fornitore")


def utenze_demo(org):
    """[(ruolo, nome, compresa nel pacchetto, utenza già creata)] per la pagina Demo."""
    from .admin import email_di_prova
    attivi = funzioni.ruoli_attivi(org)
    esistenti = {u.email for u in Utente.query.filter(Utente.org_id == org.id, Utente.email.like("vedi-%"))
                 .execution_options(tutte_le_organizzazioni=True)}
    return [(r, funzioni.nome_ruolo(r, org), attivi is None or r in attivi,
             email_di_prova(r, org.id) in esistenti) for r in RUOLI_DEMO]


@bp.route("/prova/come", methods=["POST"])
def prova_come():
    """Entra in una demo di Getvingo con l'utenza di prova di una mansione. Dalla console (gestore, quale=dealer|beta)
    o da dentro la demo (barra in alto, si cambia utenza senza tornare alla console)."""
    from .admin import utente_di_prova
    if g.get("utente") is None:
        abort(404)
    dentro = g.get("gestore_originale")
    gestore_u = dentro or (g.utente if gestore(g.utente) else None)
    if gestore_u is None:
        abort(404)
    if dentro is not None:
        org = g.utente.organizzazione
    else:
        if not console.puo_pagina(g.utente, "piattaforma.prova_demo", "POST")[0]:
            abort(403)
        org = console.demo_dealer() if request.form.get("quale") == "dealer" else console.demo_getvingo()
    ruolo = request.form.get("ruolo")
    if org is None or not org.demo_getvingo or org.demo_scade or ruolo not in RUOLI_DEMO:
        abort(404)
    attivi = funzioni.ruoli_attivi(org)
    torna = url_for("piattaforma.prova_demo", scheda="dealer" if org.id == console.id_demo_dealer() else None)
    if attivi is not None and ruolo not in attivi:
        flash(f"La mansione non è compresa nel pacchetto {org.piano or ''} della demo.", "errore")
        return redirect(request.referrer or torna)
    mia = g.org_id
    g.org_id = org.id
    u = utente_di_prova(ruolo)
    g.org_id = mia
    _entra_come_supporto(org, utente=u, gestore_u=gestore_u)
    flash(f"Sei dentro {org.nome} come {u.nome}: vedi quello che vede questa mansione.", "ok")
    return redirect(url_for("main.home"))


@bp.route("/prova/ripristina", methods=["POST"])
@solo_gestore
def prova_ripristina():
    """Riporta la Demo GETVINGO come appena creata: toglie veicoli, DDT e adesivi (copia di sicurezza in
    instance/svuotamenti) e ricarica le vetture di prova in ogni stato."""
    demo = _demo_scelta()
    if demo is None:
        abort(404)
    come_dealer = demo.id == console.id_demo_dealer()
    _svuota_demo(demo)
    n = _carica_prova_demo(demo, come_dealer)
    nome = "Demo come i dealer" if come_dealer else "Demo GETVINGO"
    console.registra(f"{nome} ripristinata con {n} vetture", demo.id)
    db.session.commit()
    if n:
        flash(f"{nome} ripristinata: {n} veicoli in ogni stato, DDT ripartiti dal n. 1.", "ok")
    return redirect(url_for("piattaforma.prova_demo", **({"scheda": "dealer"} if come_dealer else {})))


def _svuota_demo(demo):
    """Via veicoli, DDT, adesivi e ciò che è legato ai veicoli (copia di sicurezza in instance/svuotamenti)."""
    import os
    from . import svuota as svuota_mod
    cartella = os.path.join(current_app.instance_path, "svuotamenti")
    os.makedirs(cartella, exist_ok=True)
    svuota_mod.esporta(demo.id, os.path.join(cartella, adesso().strftime(f"org{demo.id}-%Y%m%d-%H%M%S.json")))
    svuota_mod.svuota(demo.id)


def _carica_prova_demo(demo, come_dealer=False):
    """Carica i veicoli di prova nella demo (una trentina in ogni stato). Ritorna quanti, 0 se non riesce."""
    from . import prova
    mia, demo_id = g.org_id, demo.id
    g.org_id = demo_id
    n = 0
    # 15/12/2026: la demo come i dealer ha un pacchetto (es. Start senza preparazioni) che bloccherebbe i veicoli di
    # prova: si ricaricano con tutto acceso e poi torna il pacchetto com'era
    org_demo = db.session.get(Organizzazione, demo_id)
    funzioni_pacchetto = org_demo.funzioni if come_dealer else None
    if come_dealer:
        org_demo.funzioni = None
        g.pop("_funzioni_dealer", None)
    try:
        admin = Utente.query.filter_by(ruolo="admin", supporto=False, eliminato=False).first()
        if admin is None:  # tolto da uno svuotamento di prima: ne nasce uno nuovo
            import secrets as _s
            admin = Utente(nome="Amministratore (demo)", email=f"admin-{_s.token_hex(4)}@{prova.DOMINIO}", ruolo="admin")
            admin.imposta_password(accessi.password_provvisoria())
            db.session.add(admin)
            db.session.flush()
        n = prova.carica(admin)
        if come_dealer:
            db.session.get(Organizzazione, demo_id).funzioni = funzioni_pacchetto
            g.pop("_funzioni_dealer", None)
        db.session.commit()
    except Exception as e:  # noqa: BLE001 — la demo resta com'era, si riprova
        db.session.rollback()
        current_app.logger.exception("Vetture di prova non caricate nella demo %s", demo_id)
        flash(f"Veicoli di prova non caricati: {e}", "errore")
    g.org_id = mia
    return n


def _ha_veicoli_di_prova(demo):
    from . import prova
    mia = g.org_id
    g.org_id = demo.id
    try:
        return prova.gia_caricate()
    finally:
        g.org_id = mia


@bp.route("/prova/veicoli", methods=["POST"])
@solo_gestore
def prova_veicoli():
    """18/12/2026, richiesta dell'utente: nella Demo Getvingo si aggiungono e si tolgono i veicoli di prova, per
    provarla sia vuota sia piena. Togli = demo vuota (tutti i veicoli, DDT, adesivi; restano persone, sedi,
    partner veri e impostazioni); Aggiungi = la trentina di veicoli in ogni stato, se non ci sono già."""
    demo = console.demo_getvingo()
    if demo is None:
        abort(404)
    if request.form.get("azione") == "togli":
        _svuota_demo(demo)
        console.registra("Demo Getvingo svuotata: niente veicoli", demo.id)
        db.session.commit()
        flash("Demo Getvingo vuota: niente veicoli, DDT né adesivi. I DDT ripartono dal n. 1.", "ok")
    elif _ha_veicoli_di_prova(demo):
        flash("I veicoli di prova ci sono già.", "errore")
    else:
        n = _carica_prova_demo(demo)
        if n:
            console.registra(f"Demo Getvingo: aggiunti {n} veicoli di prova", demo.id)
            db.session.commit()
            flash(f"Aggiunti {n} veicoli di prova in ogni stato, con DDT, lavorazioni, preparazioni, danni e consegne.", "ok")
    return redirect(url_for("piattaforma.prova_demo") + "#veicoli-prova")


@bp.route("/vendite/demo")
@solo_gestore
def demo_clienti():
    """03/12/2026 sera, richiesta dell'utente: le demo con i dati di un possibile cliente fanno parte dell'acquisizione
    (si creano dalla trattativa → 2 Demo con i suoi dati)."""
    attive, scadute = console.demo_temporanee()
    trattative = {p.demo_id: p for p in Prospect.query.filter(Prospect.demo_id.isnot(None))}
    return render_template("console/demo_clienti.html", attive=attive, scadute=scadute, n=console.numeri(),
                           trattative=trattative, giorni_demo=console.GIORNI_DEMO_TEMPORANEA)


@bp.route("/prova/nuova", methods=["POST"])
@solo_gestore
def prova_nuova():
    """Crea la Demo GETVINGO (una sola), già piena di vetture in ogni stato (la simulazione della demo)."""
    from . import prova
    import secrets as _s
    if console.demo_getvingo() is not None:
        db.session.commit()
        flash("La Demo GETVINGO esiste già.", "errore")
        return redirect(url_for("piattaforma.prova_demo"))
    mia = g.org_id
    try:
        org = servizi.crea_organizzazione(console.NOME_DEMO, f"admin-{_s.token_hex(4)}@{prova.DOMINIO}",
                                          accessi.password_provvisoria(), admin_nome="Amministratore (demo)")
    except servizi.Vietato as e:
        db.session.rollback()
        g.org_id = mia
        flash(str(e), "errore")
        return redirect(url_for("piattaforma.prova_demo"))
    org.prova, org.demo_getvingo, org.firme_facoltative, org.contratto_dal = True, True, True, adesso().date()
    db.session.commit()  # demo da subito, anche se le vetture non si caricano
    org_id, n = org.id, 0
    admin = Utente.query.filter_by(ruolo="admin").first()
    try:
        n = prova.carica(admin)
        db.session.commit()
    except Exception as e:  # noqa: BLE001 — la demo resta, senza vetture
        db.session.rollback()
        current_app.logger.exception("Vetture di prova non caricate in %s", org_id)
        flash(f"Demo creata, veicoli di prova non caricati: {e}", "errore")
    org = db.session.get(Organizzazione, org_id)
    g.org_id = mia
    console.registra("Creata la Demo GETVINGO" + (f" con {n} vetture" if n else ""), org.id)
    db.session.commit()
    flash(f"{org.nome} pronta{f' con {n} veicoli in ogni stato' if n else ''}: aprila da qui.", "ok")
    return redirect(url_for("piattaforma.prova_demo"))


@bp.route("/<int:org_id>/proroga-demo", methods=["POST"])
@solo_gestore
def proroga_demo(org_id):
    """Demo temporanea con i dati del cliente: altri giorni da oggi."""
    org = _organizzazione(org_id)
    if not org.prova or org.demo_getvingo:
        abort(404)
    org.demo_scade = adesso().date() + timedelta(days=console.GIORNI_DEMO_TEMPORANEA)
    console.registra(f"Demo temporanea prorogata al {org.demo_scade:%d/%m/%Y}", org.id)
    db.session.commit()
    flash(f"{org.nome}: demo valida fino al {org.demo_scade:%d/%m/%Y}.", "ok")
    return redirect(request.referrer or url_for("piattaforma.demo_clienti"))


def _stato_etichette():
    """Quante etichette servono al dealer attivo e i fogli già generati, un gruppo per ogni stampa."""
    from . import adesivi_digitali
    stampate = Tag.query.filter(Tag.origine == adesivi_digitali.STAMPATO).order_by(Tag.id).all()
    gruppi = {}
    for t in stampate:
        # le stampe fatte prima del 27/12/2026 hanno un orario diverso per ogni etichetta: si uniscono per minuto
        gruppi.setdefault(t.preparato_at and t.preparato_at.replace(second=0, microsecond=0), []).append(t)
    fogli = [{"at": at, "tags": tt, "libere": sum(1 for t in tt if adesivi_digitali.libera(t))} for at, tt in gruppi.items()]
    fogli.sort(key=lambda x: x["at"] or datetime.min, reverse=True)
    return {"servono": adesivi_digitali.quante_servono(), "fogli": fogli, "massimo": adesivi_digitali.MAX_ETICHETTE,
            "libere": sum(x["libere"] for x in fogli), "stampate": len(stampate)}


def _pdf_etichette(org, tags):
    from . import adesivi_digitali
    nome = f"etichette-{tags[0].codice}{'-e-altre' if len(tags) > 1 else ''}.pdf"
    return Response(console.con_org(org.id, adesivi_digitali.pdf, tags), mimetype="application/pdf",
                    headers={"Content-Disposition": f"inline; filename={nome}"})


@bp.route("/<int:org_id>/adesivi/genera", methods=["POST"])
@solo_gestore
def genera_etichette(org_id):
    """27/12/2026, scelta di Enrico: le etichette col QR le genera solo Getvingo, dalla scheda del dealer. Nascono
    libere (codice, QR e impronta) e diventano di un veicolo in piazzale, inquadrando il QR e poi il telaio."""
    from . import adesivi_digitali
    org = _organizzazione(org_id)
    quante = request.form.get("quante", type=int)
    if not quante or not 1 <= quante <= adesivi_digitali.MAX_ETICHETTE:
        flash(f"Scrivi quante etichette servono, da 1 a {adesivi_digitali.MAX_ETICHETTE}.", "errore")
        return redirect(url_for("piattaforma.cliente", org_id=org.id, scheda="adesivi"))

    def crea():
        # chi le ha generate resta nel registro della console: nel portale del dealer non compaiono persone di Getvingo
        tags = adesivi_digitali.crea_etichette_libere(quante)
        ora = adesso()
        for t in tags:
            t.preparato_at = ora  # stessa ora per tutto il foglio: così la stampa resta un gruppo
        db.session.flush()
        return tags
    tags = console.con_org(org.id, crea)
    console.registra(f"Generate {len(tags)} etichette QR ({tags[0].codice} – {tags[-1].codice})", org.id)
    risposta = _pdf_etichette(org, tags)  # prima di salvare: la chiave degli adesivi nasce con la prima stampa
    db.session.commit()
    return risposta


@bp.route("/<int:org_id>/adesivi/ristampa", methods=["POST"])
@solo_gestore
def ristampa_etichette(org_id):
    """Di nuovo le stesse etichette, mai codici nuovi: un foglio intero (dal/al) o una sola rovinata (codice)."""
    from . import adesivi_digitali
    org = _organizzazione(org_id)
    dal, al = request.form.get("dal", type=int), request.form.get("al", type=int)
    codice = (request.form.get("codice") or "").strip().upper()

    def cerca():
        q = Tag.query.filter(Tag.origine == adesivi_digitali.STAMPATO, Tag.sostituito_da.is_(None),
                             Tag.trasferito_at.is_(None))
        if codice:
            return q.filter(Tag.codice == (adesivi_digitali.separa(codice)[0] or codice)).all()
        if dal and al:
            return q.filter(Tag.id >= dal, Tag.id <= al).order_by(Tag.id).limit(adesivi_digitali.MAX_ETICHETTE).all()
        return []
    tags = console.con_org(org.id, cerca)
    if not tags:
        flash("Nessuna etichetta stampata con questo codice: controllalo, per esempio "
              f"{org.sigla or 'SIGLA'}-0042.", "errore")
        return redirect(url_for("piattaforma.cliente", org_id=org.id, scheda="adesivi"))
    console.registra(f"Ristampate {len(tags)} etichette QR ({tags[0].codice}{' – ' + tags[-1].codice if len(tags) > 1 else ''})", org.id)
    risposta = _pdf_etichette(org, tags)
    db.session.commit()
    return risposta


@bp.route("/<int:org_id>/segna-prova", methods=["POST"])
@solo_gestore
def segna_prova(org_id):
    """03/12/2026: un dealer vero non si segna più di prova (l'unica demo è la Demo GETVINGO): si può solo riportare
    tra i clienti veri una vecchia concessionaria di prova."""
    org = _organizzazione(org_id)
    if not org.prova or org.demo_getvingo:
        flash("Le demo si fanno solo con la Demo GETVINGO o con una demo temporanea con i dati del cliente.", "errore")
        return redirect(request.referrer or url_for("piattaforma.prova_demo"))
    org.prova, org.demo_scade = False, None
    console.registra("Tolta dalle concessionarie di prova", org.id)
    db.session.commit()
    flash(f"{org.nome}: torna tra i clienti veri (conta in incassi e analisi).", "ok")
    return redirect(request.referrer or url_for("piattaforma.prova_demo"))


# ================================================================ ANALISI E PREVISIONI

@bp.route("/analisi", methods=["GET", "POST"])
@solo_gestore
def analisi():
    if request.method == "POST":
        try:
            console.salva_ipotesi({k: request.form.get(k, "").replace(",", ".") for k in console.IPOTESI_BASE})
        except ValueError:
            flash("Le ipotesi devono essere numeri.", "errore")
            return redirect(url_for("piattaforma.analisi"))
        console.registra("Ipotesi delle analisi aggiornate")
        db.session.commit()
        flash("Ipotesi salvate: i risparmi stimati sono ricalcolati.", "ok")
        return redirect(url_for("piattaforma.analisi", **{k: v for k, v in request.args.items()}) + "#ipotesi")
    from . import periodo as periodo_mod
    per = periodo_mod.leggi(request.args, predefinito="mese")  # 03/12/2026: periodo di riferimento in tutte le analisi
    fs = _filtri_stat("piattaforma.analisi")
    ip = console.ipotesi()
    n = console.numeri(per["dal"], per["al"])
    province = {a.org_id: (a.provincia or "—") for a in console._tutte(Azienda.query)}
    righe = []
    for o in console.clienti():
        x = n.get(o.id, {})
        r = console.risparmio(x.get("ddt_30", 0), x.get("tocchi_30", 0), ip)
        auto = x.get("auto", 0)
        righe.append({"o": o, "n": x, "rispar": r, "provincia": province.get(o.id, "—"),
                      "ddt_auto": round(x.get("ddt_30", 0) / auto, 2) if auto else 0,
                      "euro_auto": round(o.canone_mese_cent / 100 / auto, 2) if auto and o.canone_mese_cent else None,
                      "roi": round(r["euro"] / (o.canone_mese_cent / 100), 1) if o.canone_mese_cent else None})
    zone = {}
    for r in righe:
        z = zone.setdefault(r["provincia"], {"clienti": 0, "auto": 0, "ddt": 0, "prospect": 0, "valore": 0,
                                             "concorrenti": {}, "mrr": 0})
        z["clienti"] += 1 if r["o"].attiva else 0
        z["auto"] += r["n"].get("auto", 0)
        z["ddt"] += r["n"].get("ddt_30", 0)
        z["mrr"] += r["o"].canone_mese_cent if r["o"].attiva else 0
    tot = {"clienti": sum(1 for r in righe if r["o"].attiva), "auto": sum(r["n"].get("auto", 0) for r in righe),
           "ddt": sum(r["n"].get("ddt_30", 0) for r in righe), "ore": round(sum(r["rispar"]["ore"] for r in righe), 1),
           "euro": sum(r["rispar"]["euro"] for r in righe),
           "mrr": sum(r["o"].canone_mese_cent for r in righe if r["o"].attiva)}
    tot["arpu"] = round(tot["mrr"] / tot["clienti"]) if tot["clienti"] else 0
    per_tipo = {}
    for r in righe:
        t = per_tipo.setdefault(r["o"].tipo_cliente or "concessionaria", {"n": 0, "auto": 0, "ddt": 0, "mrr": 0, "euro": 0, "nuove": 0})
        t["n"] += 1
        t["auto"] += r["n"].get("auto", 0)
        t["ddt"] += r["n"].get("ddt_30", 0)
        t["mrr"] += r["o"].canone_mese_cent if r["o"].attiva else 0
        t["euro"] += r["rispar"]["euro"]
    serie, etichette = console.serie_totali_periodo(per["dal"], per["al"])
    # 03/12/2026: statistiche generali su tutti i dealer clienti (filtrati): il dealer medio e come sono distribuiti
    medio = {}
    if righe:
        k = len(righe)
        somma = lambda chiave: sum(r["n"].get(chiave, 0) for r in righe)  # noqa: E731
        tot_auto = somma("auto")
        medio = {"dealer": k, "auto": round(tot_auto / k, 1), "ddt": round(somma("ddt_30") / k, 1),
                 "tocchi": round(somma("tocchi_30") / k, 1), "account": round(somma("utenti") / k, 1),
                 "partner": round(somma("partner") / k, 1), "km": round(somma("km_30") / k),
                 "prep": round(somma("prep_30") / k, 1), "ore": round(tot["ore"] / k, 1), "euro": round(tot["euro"] / k),
                 "luoghi": round(sum(fs["profili"][r["o"].id]["luoghi"] for r in righe if r["o"].id in fs["profili"]) / k, 1),
                 "ddt_per_auto": round(somma("ddt_30") / tot_auto, 2) if tot_auto else 0,
                 "danni_100": round(100 * somma("danni_30") / somma("ddt_30"), 1) if somma("ddt_30") else 0}
    ids = {r["o"].id for r in righe}
    distribuzione = []
    for titolo, campo, voci in (("Per dimensione", "dim", [(x[0], x[1]) for x in console.DIMENSIONI]),
                                ("Per zona", "area", [(a, a) for a in list(console.AREE) + ["Non indicata"]]),
                                ("Per sedi e piazzali", "fascia_luoghi", [(x[0], x[1]) for x in console.LUOGHI]),
                                ("Per pacchetto", "pacchetto", sorted({(p["pacchetto"], p["pacchetto"]) for p in fs["profili"].values()}))):
        conta = [(nome, sum(1 for i in ids if fs["profili"].get(i, {}).get(campo) == chiave)) for chiave, nome in voci]
        distribuzione.append((titolo, [c for c in conta if c[1]]))
    return render_template("console/analisi.html", per=per, fs=fs, medio=medio, distribuzione=distribuzione, righe=sorted(righe, key=lambda r: -r["n"].get("ddt_30", 0)),
                           zone=sorted(zone.items(), key=lambda z: (-z[1]["clienti"], -z[1]["auto"])),
                           tot=tot, ip=ip, etichette=console.ETICHETTE_IPOTESI, serie=serie, per_tipo=per_tipo,
                           tipi=Organizzazione.TIPI_CLIENTE,
                           mesi=etichette, previsioni=console.previsioni())


# ================================================================ INCASSI

@bp.route("/incassi", methods=["GET", "POST"])
@solo_gestore
def incassi():
    oggi = adesso().date()
    if request.method == "POST":
        try:
            anno, mese = (int(x) for x in request.form.get("mese", "").split("-"))
            if not 1 <= mese <= 12:
                raise ValueError
        except ValueError:
            flash("Scegli il mese.", "errore")
            return redirect(url_for("piattaforma.incassi"))
        n = console.crea_rate(anno, mese)
        console.registra(f"Create {n} rate del canone di {mese:02d}/{anno}")
        db.session.commit()
        flash(f"Create {n} rate del canone di {console.NOMI_MESI[mese - 1]} {anno}." if n
              else "Nessuna rata da creare: ci sono già, o i clienti non hanno un canone o sono in prova.", "ok")
        return redirect(url_for("piattaforma.incassi"))
    if request.args.get("scheda") == "fee":
        # 08/12/2026, richiesta dell'utente: lo stock per la fee anche nella sezione dei pagamenti
        elenco = console.clienti()
        fee, mese_dal, mese_prec = console.stock_per_fee(elenco)
        righe = [{"o": o, "fee": fee[o.id]} for o in elenco]
        tot_fee = {"corso": sum(r["fee"]["importo"] or 0 for r in righe),
                   "scorso": sum(r["fee"]["importo_scorso"] or 0 for r in righe),
                   "oggi": sum(r["fee"]["oggi"] for r in righe),
                   "senza_prezzo": [r["o"] for r in righe if r["fee"]["importo"] is None and r["o"].attiva]}
        return render_template("console/incassi_fee.html", righe=righe, mese_dal=mese_dal, mese_prec=mese_prec,
                               tot=tot_fee)
    filtro = request.args.get("filtro", "aperti")
    fs = _filtri_stat("piattaforma.incassi", filtro=filtro)
    solo = g.get("filtro_dealer")
    q = Pagamento.query
    if solo is not None:
        q = q.filter(Pagamento.cliente_id.in_(solo or [0]))
    if filtro == "aperti":
        q = q.filter(Pagamento.pagato_il.is_(None))
    elif filtro == "scaduti":
        q = q.filter(Pagamento.pagato_il.is_(None), Pagamento.scadenza < oggi)
    elif filtro == "pagati":
        q = q.filter(Pagamento.pagato_il.isnot(None))
    from . import periodo as periodo_mod
    per = periodo_mod.leggi(request.args, predefinito="12m")  # 03/12/2026: periodo di riferimento
    dal, al = per["dal"].date(), per["al"].date() + timedelta(days=1)
    q = q.filter(Pagamento.scadenza >= dal, Pagamento.scadenza < al) if filtro != "scaduti" else q
    pagamenti = q.order_by(Pagamento.scadenza.desc()).limit(500).all()
    tutti = [p for p in Pagamento.query.all() if solo is None or p.cliente_id in solo]
    tot = {"aperto": sum(p.importo_cent for p in tutti if not p.pagato_il),
           "scaduto": sum(p.importo_cent for p in tutti if not p.pagato_il and p.scadenza < oggi),
           "mese": sum(p.importo_cent for p in tutti if p.pagato_il and dal <= p.pagato_il < al),
           "anno": sum(p.importo_cent for p in tutti if dal <= p.scadenza < al)}
    return render_template("console/incassi.html", pagamenti=pagamenti, filtro=filtro, tot=tot, oggi=oggi, per=per,
                           mese_prossimo=(oggi.replace(day=28) + timedelta(days=5)).strftime("%Y-%m"),
                           mese_ora=oggi.strftime("%Y-%m"), metodi=Pagamento.METODI,
                           mrr=sum(o.canone_mese_cent for o in console.clienti(tutti=False)), fs=fs)


@bp.route("/<int:org_id>/autorizzazioni.<formato>")
@solo_gestore
def autorizzazioni_file(org_id, formato):
    """12/12/2026, richiesta dell'utente: per ogni dealer un file con il riepilogo delle autorizzazioni, account per
    account: cosa può fare e cosa non può fare (PDF da stampare o file per Excel)."""
    from . import riepilogo_aut
    if formato not in ("pdf", "csv"):
        abort(404)
    org = _organizzazione(org_id)
    utenti = console._tutte(Utente.query.filter_by(org_id=org.id, supporto=False, eliminato=False)).all()
    nome = f"getvingo-autorizzazioni-{(org.sigla or org.id)}-{adesso():%Y%m%d}".lower()
    if formato == "csv":
        return Response(riepilogo_aut.csv_riepilogo(org, utenti), mimetype="text/csv",
                        headers={"Content-Disposition": f"attachment; filename={nome}.csv"})
    return Response(riepilogo_aut.pdf_riepilogo(org, utenti, org.piano), mimetype="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="{nome}.pdf"'})


@bp.route("/stock-fee.csv")
@solo_gestore
def stock_fee_csv():
    """06/12/2026, richiesta dell'utente: per ogni dealer i veicoli in stock e la media del mese, per calcolare la fee.
    Mese in corso finora e mese scorso intero, con il minimo del contratto e l'importo calcolato col suo prezzo."""
    elenco = console.clienti()
    fee, dal, prima = console.stock_per_fee(elenco)
    eu = lambda c: "" if c is None else f"{c / 100:.2f}".replace(".", ",")
    num = lambda x: f"{x:g}".replace(".", ",")
    buf = io.StringIO()
    w = servizi.scrittore_csv(buf)
    m_c, m_s = f"{MESI_INTERI[dal.month - 1]} {dal.year}", f"{MESI_INTERI[prima.month - 1]} {prima.year}"
    w.writerow(["Dealer", "Pacchetto", "Veicoli in stock oggi", "Minimo del contratto",
                "Ingressi compresi al mese", f"Media {m_c} (finora)", f"Da fatturare {m_c}", f"Ingressi {m_c}",
                f"Importo {m_c} (finora)", f"Media {m_s}", f"Da fatturare {m_s}", f"Ingressi {m_s}",
                f"Ingressi in più {m_s}", f"Importo {m_s}"])
    for o in elenco:
        f = fee[o.id]
        w.writerow([o.nome, o.piano or "", f["oggi"], f["minimo"] or "", f["compresi"] or "", num(f["media"]),
                    num(f["fatturati"]), f["ingressi"], eu(f["importo"]), num(f["media_scorso"]),
                    num(f["fatturati_scorso"]), f["ingressi_scorso"], f["oltre_scorso"], eu(f["importo_scorso"])])
    return Response("\ufeff" + buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename=getvingo-stock-fee-{adesso():%Y%m%d}.csv"})


@bp.route("/incassi.csv")
@solo_gestore
def incassi_csv():
    """Per il commercialista: tutti i pagamenti, separati da punto e virgola (si apre con Excel)."""
    buf = io.StringIO()
    w = servizi.scrittore_csv(buf)
    w.writerow(["Cliente", "Periodo", "Descrizione", "Importo", "Scadenza", "Pagato il", "Metodo", "Fattura", "Note"])
    for p in Pagamento.query.order_by(Pagamento.scadenza):
        w.writerow([p.cliente.nome, p.periodo or "", p.descrizione, f"{p.importo_cent / 100:.2f}".replace(".", ","),
                    p.scadenza.strftime("%d/%m/%Y"), p.pagato_il.strftime("%d/%m/%Y") if p.pagato_il else "",
                    p.metodo, p.fattura, p.note])
    return Response("﻿" + buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename=getvingo-incassi-{adesso():%Y%m%d}.csv"})


# ================================================================ NUOVI CLIENTI (prospect)

COLONNE_BACHECA = (
    ("contatto", "Contatto", "Da chiamare e già sentiti"),
    ("demo", "Demo", "Gli fai vedere Getvingo coi suoi dati"),
    ("offerta", "Offerta", "Pacchetto proposto, aspetti la firma"),
    ("avvio", "Avvio", "Ha firmato: configura il portale"),
    ("prova", "Prova", "Lo usa: a fine prova lo attivi"),
)


def _bacheca(trattative):
    """Le colonne della bacheca dei nuovi clienti: [(chiave, nome, aiuto, [carte])]. Ogni carta: nome, sotto, url,
    tempo (es. "da 3 giorni"), ritardo, azione = (testo, url, campi POST o None), p (trattativa) o o (dealer)."""
    oggi = adesso().date()
    carte = {k: [] for k, *_ in COLONNE_BACHECA}

    def da_quanto(quando):
        if not quando:
            return ""
        giorni = (oggi - (quando.date() if hasattr(quando, "date") else quando)).days
        return "oggi" if giorni <= 0 else ("ieri" if giorni == 1 else f"da {giorni} giorni")
    for p in sorted(trattative, key=lambda x: (x.prossimo_il is None, x.prossimo_il or oggi, x.nome)):
        if p.fase in ("persa",) or (p.fase == "vinta" and p.cliente_id):
            continue
        url = url_for("piattaforma.vendita", pid=p.id)
        sotto = " · ".join(x for x in ((p.comune or "") + (f" ({p.provincia})" if p.provincia else ""),
                                        f"~{p.auto_stimate} veicoli" if p.auto_stimate else "", p.marchi or "") if x.strip())
        c = dict(nome=p.nome, sotto=sotto, url=url, p=p, tempo=da_quanto(p.aggiornato_at),
                 prossimo=p.prossimo_il, passo=p.prossimo_passo or "", ritardo=bool(p.prossimo_il and p.prossimo_il < oggi))
        if p.fase == "da_contattare":
            c["azione"] = ("Segna sentito", url_for("piattaforma.vendita_stato", pid=p.id), {"fase": "contattata"})
            carte["contatto"].append(c)
        elif p.fase == "contattata":
            c["azione"] = ("Prepara la demo", url, {"azione": "demo"})
            carte["contatto"].append(c)
        elif p.fase == "demo":
            c["azione"] = ("Fai l'offerta", url_for("piattaforma.vendita", pid=p.id, fase="proposta"), None)
            carte["demo"].append(c)
        elif p.fase == "offerta":
            c["azione"] = ("Ha firmato", url_for("piattaforma.vendita", pid=p.id, fase="firma"), None)
            carte["offerta"].append(c)
        else:  # vinta senza dealer
            c["azione"] = ("Crea il dealer", url_for("piattaforma.vendita", pid=p.id, fase="firma"), None)
            carte["avvio"].append(c)
    prossimo = {k: nome for k, nome, _ in console.PASSI_AVVIO}
    for r in console.righe_dealer():
        o = r["o"]
        if r["fase"] not in ("onboarding", "prova"):
            continue
        url = url_for("piattaforma.cliente", org_id=o.id)
        c = dict(nome=o.nome, sotto=o.piano or "nessun pacchetto", url=url, o=o, tempo=da_quanto(o.creata_at))
        if r["fase"] == "onboarding":
            manca = next((prossimo[k] for k in prossimo if not r["passi"].get(k)), "")
            c.update(avvio=r["avvio"], passo=f"Prossimo: {manca}" if manca else "",
                     azione=("Segui l'avvio", url + "#percorso", None))
            carte["avvio"].append(c)
        else:
            fine = o.prova_fino
            finita = console.da_attivare(o)
            c.update(passo=("Prova finita" if finita else (f"Prova fino al {fine:%d/%m}" if fine else "In prova")),
                     ritardo=finita, azione=("Attiva il dealer" if finita else "Apri", url + ("#percorso" if finita else ""), None))
            carte["prova"].append(c)
    return [(k, nome, aiuto, carte[k]) for k, nome, aiuto in COLONNE_BACHECA]


@bp.route("/nuovi-clienti", methods=["GET", "POST"])
@solo_gestore
def prospect():
    if request.method == "POST":
        pid = request.form.get("id", type=int)
        p = db.session.get(Prospect, pid) if pid else Prospect()
        if pid and p is None:
            abort(404)
        if request.form.get("azione") == "elimina" and pid:
            console.registra(f"Nuovo cliente eliminato: {p.nome}")
            db.session.delete(p)
            db.session.commit()
            return redirect(url_for("piattaforma.prospect"))
        try:
            p.nome = (request.form.get("nome") or "").strip()[:200]
            if not p.nome:
                raise servizi.Vietato("Serve il nome della concessionaria.")
            p.comune = (request.form.get("comune") or "").strip()[:120]
            p.provincia = (request.form.get("provincia") or "").strip().upper()[:4]
            p.marchi = (request.form.get("marchi") or "").strip()[:200]
            p.auto_stimate = _intero(request.form.get("auto_stimate"))
            p.sedi = _intero(request.form.get("sedi"))
            p.concorrente = (request.form.get("concorrente") or "").strip()[:120]
            p.fase = request.form.get("fase") if request.form.get("fase") in Prospect.FASI else "da_contattare"
            p.valore_cent = _euro(request.form.get("valore"))
            p.contatto = (request.form.get("contatto") or "").strip()[:200]
            p.prossimo_passo = (request.form.get("prossimo_passo") or "").strip()[:200]
            p.prossimo_il = _data(request.form.get("prossimo_il"))
            p.note = (request.form.get("note") or "").strip()[:4000]
        except servizi.Vietato as e:
            flash(str(e), "errore")
            return redirect(url_for("piattaforma.prospect"))
        p.aggiornato_at = adesso()
        if not pid:
            db.session.add(p)
        console.registra(f"Nuovo cliente {'aggiornato' if pid else 'aggiunto'}: {p.nome} ({Prospect.FASI[p.fase]})")
        db.session.commit()
        flash(f"{p.nome} salvato.", "ok")
        if not pid:  # appena aggiunto: si apre la sua scheda commerciale dalla qualifica
            return redirect(url_for("piattaforma.vendita", pid=p.id))
        return redirect(url_for("piattaforma.prospect", fase=request.args.get("fase", "")))
    fase = request.args.get("fase", "")
    provincia = (request.args.get("provincia") or "").upper()
    q = Prospect.query
    if fase in Prospect.FASI:
        q = q.filter_by(fase=fase)
    elif fase != "tutte":  # 09/12/2026: di base solo le trattative aperte; vinte e chiuse con i loro filtri
        q = q.filter(Prospect.fase.in_(Prospect.APERTE))
    if provincia:
        q = q.filter_by(provincia=provincia)
    elenco = q.order_by(Prospect.prossimo_il.is_(None), Prospect.prossimo_il, Prospect.nome).all()
    tutti = Prospect.query.all()
    conta = {k: sum(1 for p in tutti if p.fase == k) for k in Prospect.FASI}
    pesato = sum((p.valore_cent or 0) * Prospect.PROBABILITA[p.fase] / 100 for p in tutti if p.fase not in ("vinta", "persa"))
    province = sorted({p.provincia for p in tutti if p.provincia})
    concorrenti = {}
    for p in tutti:
        if p.concorrente:
            concorrenti[p.concorrente] = concorrenti.get(p.concorrente, 0) + 1
    # 03/12/2026: le zone delle trattative stanno qui, separate dalle analisi dei dealer già clienti
    clienti_zona = {}
    for a in console._tutte(Azienda.query.filter(Azienda.org_id.in_([o.id for o in console.clienti()] or [0]))):
        k = (a.provincia or "—").upper()
        clienti_zona[k] = clienti_zona.get(k, 0) + 1
    zone = {}
    for p in tutti:
        if p.fase in ("vinta", "persa"):
            continue
        z = zone.setdefault((p.provincia or "—").upper(), {"n": 0, "valore": 0, "concorrenti": {}, "clienti": 0})
        z["n"] += 1
        z["valore"] += p.valore_cent or 0
        if p.concorrente:
            z["concorrenti"][p.concorrente] = z["concorrenti"].get(p.concorrente, 0) + 1
    for k, z in zone.items():
        z["clienti"] = clienti_zona.get(k, 0)
    prossimi = sorted([p for p in tutti if p.fase not in ("vinta", "persa") and p.prossimo_il],
                      key=lambda p: p.prossimo_il)[:8]
    modifica = db.session.get(Prospect, request.args.get("modifica", type=int) or 0)
    apri_nuovo = bool(request.args.get("nuovo"))
    # 16/12/2026, richiesta dell'utente ("gestione completamente diversa di offerta, demo e onboarding, più chiara e
    # snella"): di base una bacheca dalla prima telefonata al dealer attivo, una colonna per passo e su ogni carta la
    # sola cosa da fare adesso. Gli elenchi (Chiuse, Clienti, Tutte, per provincia) restano coi filtri.
    colonne = _bacheca(tutti) if not fase and not provincia else None
    return render_template("console/prospect.html", elenco=elenco, fasi=Prospect.FASI, conta=conta, fase=fase,
                           colonne=colonne, attivi_n=console.conta_fasi().get("attivi", 0), apri_nuovo=apri_nuovo,
                           aperte=Prospect.APERTE, motivi=Prospect.MOTIVI_CHIUSURA,
                           zone=sorted(zone.items(), key=lambda z: -z[1]["n"]), prossimi=prossimi,
                           provincia=provincia, province=province, pesato=round(pesato), modifica=modifica,
                           concorrenti=sorted(concorrenti.items(), key=lambda x: -x[1]), oggi=adesso().date(),
                           demo_attive=len(console.demo_temporanee()[0]))


# ================================================================ PIANI

@bp.route("/piani", methods=["GET", "POST"])
@solo_gestore
def piani():
    if request.method == "POST":
        pid = request.form.get("id", type=int)
        p = db.session.get(Piano, pid) if pid else Piano()
        if pid and p is None:
            abort(404)
        if request.form.get("azione") == "elimina" and pid:
            console.registra(f"Pacchetto eliminato: {p.nome}")
            db.session.delete(p)
            db.session.commit()
            return redirect(url_for("piattaforma.piani"))
        try:
            p.nome = (request.form.get("nome") or "").strip()[:60]
            if not p.nome:
                raise servizi.Vietato("Serve il nome del piano.")
            doppio = Piano.query.filter(Piano.nome == p.nome, Piano.id != (pid or 0)).first()
            if doppio:
                raise servizi.Vietato("C'è già un piano con questo nome.")
            p.descrizione = (request.form.get("descrizione") or "").strip()[:300]
            p.canone_cent = _euro(request.form.get("canone")) or 0
            p.attivazione_cent = _euro(request.form.get("attivazione")) or 0
            p.limite_auto = _intero(request.form.get("limite_auto"))
            p.limite_utenti = _intero(request.form.get("limite_utenti"))
            p.per_auto_cent = _euro(request.form.get("per_auto"))
            p.per_nfc_cent = _euro(request.form.get("per_nfc"))
            p.auto_minime = _intero(request.form.get("auto_minime"))
            p.fasce = prezzi.dal_modulo(request.form, _euro, _intero, servizi.Vietato)
            if p.fasce:
                p.per_auto_cent = p.per_nfc_cent = p.auto_minime = None
            p.per_sede_cent = None  # 03/12/2026: il prezzo non dipende dalle sedi; il pacchetto dice quante ne comprende
            p.sedi_incluse = _intero(request.form.get("sedi_incluse"))
            p.adesivi_inclusi = _intero(request.form.get("adesivi_inclusi"))
            p.destinato = request.form.get("destinato") if request.form.get("destinato") in ("tutti", "concessionaria", "rivenditore") else "tutti"
            ruoli = [r for r in Utente.RUOLI if r != "admin" and request.form.get("r_" + r) == "1"]
            massimi = {r: _intero(request.form.get("max_" + r)) for r in ruoli}
            p.ruoli = vendite.salva_ruoli(None if len(ruoli) == len(Utente.RUOLI) - 1 else ruoli, massimi)
            p.funzioni = json.dumps({k: request.form.get("f_" + k) == "1" for k in funzioni.CHIAVI})
        except servizi.Vietato as e:
            db.session.rollback()
            flash(str(e), "errore")
            return redirect(url_for("piattaforma.piano", pid=pid) if pid else url_for("piattaforma.piano_nuovo"))
        if not pid:
            db.session.add(p)
        console.registra(f"Pacchetto {'aggiornato' if pid else 'creato'}: {p.nome}")
        db.session.commit()
        flash(f"Pacchetto {p.nome} salvato. Ai dealer si applica dalla loro scheda Prezzo.", "ok")
        return redirect(url_for("piattaforma.piano", pid=p.id))
    if vendite.aggiorna_pacchetti():
        console.registra("Pacchetti aggiornati: fee mensile a fasce di stock (27/12/2026)")
        db.session.commit()
        flash("Pacchetti aggiornati: fee mensile fissa a fasce di stock. I dealer che hanno già un prezzo non cambiano: "
              "si modificano dalla loro scheda Prezzo.", "ok")
    if request.args.get("proposti") == "1" or not Piano.query.first():
        n = vendite.crea_pacchetti(sovrascrivi=request.args.get("proposti") == "1")
        if n:
            console.registra(f"Pacchetti proposti {'ripristinati' if request.args.get('proposti') else 'creati'} ({n})")
            db.session.commit()
            flash(f"Pacchetti proposti pronti: {', '.join(p[1] for p in vendite.PACCHETTI)}. Prezzi e contenuti sono una proposta: cambiali qui.", "ok")
        if request.args.get("proposti"):
            return redirect(url_for("piattaforma.piani"))
    if request.args.get("modifica", type=int):  # indirizzi vecchi: la modifica sta nella pagina del pacchetto
        return redirect(url_for("piattaforma.piano", pid=request.args.get("modifica", type=int)))
    return render_template("console/piani.html", **_dati_pacchetti(), auto_per_sede=vendite.AUTO_PER_SEDE,
                           tipo_prezzo=vendite.TIPO_PREZZO)


def _dati_pacchetti():
    elenco = Piano.query.order_by(Piano.ordine, Piano.canone_cent).all()
    usati = {}
    for o in console.clienti():
        base = (o.piano or "").replace(" (su misura)", "")
        usati[base] = usati.get(base, 0) + 1
    stati = {p.id: json.loads(p.funzioni or "{}") for p in elenco}
    return dict(elenco=elenco, catalogo=funzioni.CATALOGO, stati=stati, usati=usati,
                righe=vendite.funzioni_ordinate(elenco, stati), sempre=vendite.SEMPRE,
                massimi={p.id: vendite.massimi_piano(p) for p in elenco}, stime={p.id: vendite.stima_mensile(p) for p in elenco},
                ruoli={p.id: vendite.ruoli_piano(p) for p in elenco}, nomi_ruoli={k: funzioni.nome_ruolo(k) for k in Utente.RUOLI})


@bp.route("/piani/<int:pid>")
@solo_gestore
def piano(pid):
    """09/12/2026, richiesta dell'utente: ogni pacchetto ha la sua pagina con la sua modifica (prima un modulo a lato
    dell'elenco, che mandava Max da solo sulla riga sotto)."""
    p = db.session.get(Piano, pid) or abort(404)
    return render_template("console/piano.html", p=p, **_dati_pacchetti())


@bp.route("/piani/nuovo")
@solo_gestore
def piano_nuovo():
    return render_template("console/piano.html", p=None, **_dati_pacchetti())


# ================================================================ COMUNICAZIONI

@bp.route("/comunicazioni", methods=["GET", "POST"])
@solo_gestore
def comunicazioni():
    if request.method == "POST":
        if request.form.get("azione") == "chiudi":
            c = db.session.get(Comunicazione, request.form.get("id", type=int) or 0) or abort(404)
            c.al = adesso()
            console.registra(f"Comunicazione chiusa: {c.titolo}")
            db.session.commit()
            return redirect(url_for("piattaforma.comunicazioni"))
        titolo = (request.form.get("titolo") or "").strip()
        if not titolo:
            flash("Serve un titolo.", "errore")
            return redirect(url_for("piattaforma.comunicazioni"))
        try:
            dal = datetime.fromisoformat(request.form["dal"]) if request.form.get("dal") else adesso()
            al = datetime.fromisoformat(request.form["al"]) if request.form.get("al") else None
        except ValueError:
            flash("Date non valide.", "errore")
            return redirect(url_for("piattaforma.comunicazioni"))
        scelti = [int(x) for x in request.form.getlist("clienti") if x.isdigit()]
        c = Comunicazione(titolo=titolo[:120], testo=(request.form.get("testo") or "").strip()[:600],
                          tipo=request.form.get("tipo") if request.form.get("tipo") in Comunicazione.TIPI else "novita",
                          dal=dal, al=al, solo_admin=request.form.get("solo_admin") == "1",
                          clienti=json.dumps(scelti) if scelti else None, creato_da=g.utente.email)
        db.session.add(c)
        console.registra(f"Comunicazione pubblicata: {c.titolo}")
        db.session.commit()
        flash("Comunicazione pubblicata: compare in cima al portale dei clienti scelti.", "ok")
        return redirect(url_for("piattaforma.comunicazioni"))
    elenco = Comunicazione.query.order_by(Comunicazione.dal.desc()).limit(50).all()
    nomi = {o.id: o.nome for o in console.clienti()}
    return render_template("console/comunicazioni.html", elenco=elenco, clienti=console.clienti(), nomi=nomi,
                           tipi=Comunicazione.TIPI, ora=adesso(), json=json)


# ================================================================ STATO DEL SISTEMA, REGISTRO, SICUREZZA

@bp.route("/sistema")
@solo_gestore
def sistema():
    return render_template("console/sistema.html", s=console.stato_sistema())


@bp.route("/sistema/archivia-ddt", methods=["POST"])
@solo_gestore
def sistema_archivia_ddt():
    """08/12/2026: recupera subito le copie PDF mancanti (come flask archivia-ddt), senza aprire la Shell di Render."""
    from . import archivio
    try:
        nuovi, dove, falliti = archivio.archivia_tutti(con_errori=True)
    except Exception as e:  # noqa: BLE001 — storage non raggiungibile: si riprova
        db.session.rollback()
        current_app.logger.exception("Recupero dell'archivio DDT non riuscito")
        flash(f"Archivio non raggiungibile: {e}", "errore")
        return redirect(url_for("piattaforma.sistema"))
    console.registra(f"Archivio DDT: {nuovi} copie recuperate" + (f", {len(falliti)} non riuscite" if falliti else ""))
    db.session.commit()
    if falliti:
        flash(f"Copie archiviate: {nuovi}. Non riuscite: {len(falliti)} (DDT {', '.join(falliti[:10])}): il problema è "
              "nel registro degli errori in Stato del sistema.", "errore")
    else:
        flash(f"Copie dei DDT archiviate: {nuovi} ({dove})." if nuovi else "Tutti i DDT hanno già la copia in archivio.", "ok")
    torna = request.form.get("torna") or ""
    return redirect(torna if torna.startswith("/") and not torna.startswith("//") else url_for("piattaforma.sistema"))


@bp.route("/registro")
@solo_gestore
def registro():
    cliente_id = request.args.get("cliente", type=int)
    q = AzioneGestore.query
    if cliente_id:
        q = q.filter_by(cliente_id=cliente_id)
    azioni = q.order_by(AzioneGestore.at.desc()).limit(300).all()
    ingressi = console._tutte(AccessoSupporto.query.order_by(AccessoSupporto.at.desc()).limit(100)).all()
    nomi = {o.id: o.nome for o in console.clienti()}
    return render_template("console/registro.html", azioni=azioni, ingressi=ingressi, nomi=nomi, cliente_id=cliente_id)


@bp.route("/sicurezza", methods=["GET", "POST"])
@solo_gestore
def sicurezza():
    u = g.utente
    if request.method == "POST":
        azione = request.form.get("azione")
        if azione == "prepara":
            u.totp_segreto, u.totp_attivo = totp.nuovo_segreto(), False
            db.session.commit()
        elif azione == "conferma":
            if totp.verifica(u.totp_segreto, request.form.get("codice")):
                u.totp_attivo = True
                console.registra("Verifica in due passaggi attivata")
                db.session.commit()
                flash("Verifica in due passaggi attiva: dal prossimo accesso ti chiediamo il codice dell'app.", "ok")
            else:
                flash("Codice non corretto: controlla che l'ora del telefono sia giusta e riprova.", "errore")
        elif azione == "spegni":
            if totp.verifica(u.totp_segreto, request.form.get("codice")):
                u.totp_attivo, u.totp_segreto = False, None
                console.registra("Verifica in due passaggi spenta")
                db.session.commit()
                flash("Verifica in due passaggi spenta.", "ok")
            else:
                flash("Per spegnerla serve un codice valido dell'app.", "errore")
        elif azione == "account_console":
            return _crea_account_console(request.form.get("email", ""))
        return redirect(url_for("piattaforma.sicurezza"))
    elenco = current_app.config.get("GESTORI")
    if elenco is None:
        import os
        elenco = os.environ.get("GETVINGO_GESTORI", "")
    emails = [e.strip().lower() for e in elenco.split(",") if e.strip()]
    account = {e: console._tutte(Utente.query.filter_by(email=e)).first() for e in emails}
    return render_template("console/sicurezza.html", u=u, emails=emails, account=account,
                           link=totp.link_app(u.totp_segreto, u.email) if u.totp_segreto else None,
                           chiave=totp.a_gruppi(u.totp_segreto) if u.totp_segreto else None)


def _crea_account_console(email):
    """Account dedicato della console (organizzazione interna Getvingo), con invito per scegliere la password."""
    email = (email or "").strip().lower()
    if not email or not gestore(Utente(email=email, attivo=True)):
        flash("Prima aggiungi questa email a GETVINGO_GESTORI su Render.", "errore")
        return redirect(url_for("piattaforma.sicurezza"))
    if console._tutte(Utente.query.filter_by(email=email)).first():
        flash("Esiste già un account con questa email.", "errore")
        return redirect(url_for("piattaforma.sicurezza"))
    mia = g.org_id
    org = console.piattaforma_org()
    g.org_id = org.id
    u = Utente(org_id=org.id, nome="Getvingo", email=email, ruolo="admin", invito_in_attesa=True)
    u.imposta_password(accessi.password_provvisoria())
    db.session.add(u)
    console.registra(f"Creato l'account della console {email}")
    db.session.commit()
    link, inviata, errore = accessi.invia_invito(u, invitato_da="Getvingo")
    g.org_id = mia
    return render_template("admin/invito.html", u=u, scopo="invito", link=link, inviata=inviata, errore=errore,
                           torna=url_for("piattaforma.sicurezza"), durata_ore=168)


# ================================================================ TEAM GETVINGO E PROFILO (03/12/2026 sera)

def _gestori_env():
    elenco = current_app.config.get("GESTORI")
    if elenco is None:
        import os
        elenco = os.environ.get("GETVINGO_GESTORI", "")
    return [e.strip().lower() for e in elenco.split(",") if e.strip()]


def _membro(uid):
    """Un collaboratore del team (account dell'organizzazione interna di Getvingo)."""
    u = console._tutte(Utente.query.filter_by(id=uid)).first()
    if u is None or not u.organizzazione.piattaforma or u.eliminato:
        abort(404)
    return u


@bp.route("/team")
@solo_gestore
def team():
    """Richiesta dell'utente: utenze secondarie per i collaboratori, ognuno con la sua mansione nella console."""
    org = console.piattaforma_org()
    db.session.commit()
    env = _gestori_env()
    membri = console._tutte(Utente.query.filter_by(org_id=org.id, eliminato=False, supporto=False)
                            .order_by(Utente.attivo.desc(), Utente.nome)).all()
    gia = {u.email.lower() for u in membri}
    # i titolari storici con l'account in una concessionaria (email in GETVINGO_GESTORI)
    altri = [u for u in console._tutte(Utente.query.filter(func.lower(Utente.email).in_(env))).all()
             if u.email.lower() not in gia]
    return render_template("console/team.html", membri=membri, altri=altri, env=set(env),
                           mansioni=console.MANSIONI_CONSOLE, aree=_NOMI_AREE)


_NOMI_AREE = {"dealer": "Dealer", "incassi": "Incassi", "analisi": "Analisi", "acquisizione": "Acquisizione",
              "pacchetti": "Pacchetti", "demo": "Demo", "comunicazioni": "Comunicazioni",
              "impostazioni": "Impostazioni", "team": "Team"}


@bp.route("/team/nuovo", methods=["POST"])
@solo_gestore
def team_nuovo():
    nome = " ".join(x for x in ((request.form.get("nome") or "").strip(), (request.form.get("cognome") or "").strip()) if x)
    email = (request.form.get("email") or "").strip().lower()
    mansione = request.form.get("mansione", "")
    if not nome or "@" not in email or mansione not in console.MANSIONI_CONSOLE:
        flash("Scrivi nome, email e scegli la mansione.", "errore")
        return redirect(url_for("piattaforma.team"))
    if console._tutte(Utente.query.filter(func.lower(Utente.email) == email)).first():
        flash("Esiste già un account con questa email.", "errore")
        return redirect(url_for("piattaforma.team"))
    mia = g.org_id
    org = console.piattaforma_org()
    g.org_id = org.id
    u = Utente(org_id=org.id, nome=nome, email=email, ruolo="admin", mansione_console=mansione, invito_in_attesa=True)
    u.imposta_nome((request.form.get("nome") or "").strip(), request.form.get("cognome"))
    u.imposta_password(accessi.password_provvisoria())
    db.session.add(u)
    console.registra(f"Team Getvingo: aggiunto {nome} ({email}) come {console.MANSIONI_CONSOLE[mansione][0]}")
    db.session.commit()
    link, inviata, errore = accessi.invia_invito(u, invitato_da=g.utente.nome)
    g.org_id = mia
    return render_template("admin/invito.html", u=u, scopo="invito", link=link, inviata=inviata, errore=errore,
                           torna=url_for("piattaforma.team"), durata_ore=168)


@bp.route("/team/<int:uid>", methods=["POST"])
@solo_gestore
def team_modifica(uid):
    u = _membro(uid)
    if u.id == g.utente.id:
        flash("La tua mansione e il tuo accesso li cambia un altro titolare.", "errore")
        return redirect(url_for("piattaforma.team"))
    if u.email.lower() in _gestori_env():
        flash(f"{u.nome} è titolare da Render (GETVINGO_GESTORI): si cambia da lì.", "errore")
        return redirect(url_for("piattaforma.team"))
    azione = request.form.get("azione")
    if azione == "mansione" and request.form.get("mansione") in console.MANSIONI_CONSOLE:
        u.mansione_console = request.form["mansione"]
        console.registra(f"Team Getvingo: {u.nome} ora è {console.MANSIONI_CONSOLE[u.mansione_console][0]}")
        flash(f"{u.nome}: mansione {console.MANSIONI_CONSOLE[u.mansione_console][0]}.", "ok")
    elif azione == "attivo":
        u.attivo = not u.attivo
        console.registra(f"Team Getvingo: {u.nome} {'riattivato' if u.attivo else 'disattivato'}")
        flash(f"{u.nome}: {'può di nuovo entrare' if u.attivo else 'non entra più nella console'}.", "ok")
    elif azione == "elimina":
        u.eliminato, u.attivo = True, False
        console.registra(f"Team Getvingo: eliminato {u.nome} ({u.email})")
        flash(f"{u.nome} tolto dal team.", "ok")
    db.session.commit()
    return redirect(url_for("piattaforma.team"))


@bp.route("/team/<int:uid>/invito", methods=["POST"])
@solo_gestore
def team_invito(uid):
    u = _membro(uid)
    link, inviata, errore = accessi.invia_invito(u, invitato_da=g.utente.nome)
    return render_template("admin/invito.html", u=u, scopo="invito", link=link, inviata=inviata, errore=errore,
                           torna=url_for("piattaforma.team"), durata_ore=168)


@bp.route("/profilo", methods=["GET", "POST"])
@solo_gestore
def profilo():
    """Il profilo di chi usa la console: nome, mansione e cosa può fare, tema, password, verifica in due passaggi."""
    u = g.utente
    if request.method == "POST":
        nome = (request.form.get("nome") or "").strip()
        if nome:
            u.imposta_nome(nome, request.form.get("cognome"))
            db.session.commit()
            flash("Nome salvato.", "ok")
        return redirect(url_for("piattaforma.profilo"))
    m = console.mansione(u)
    return render_template("console/profilo.html", u=u, mansione=console.MANSIONI_CONSOLE[m],
                           aree=[_NOMI_AREE[a] for a in console.MANSIONI_CONSOLE[m][2]])


# ================================================================ FATTURE (02/12/2026)

ESTENSIONI_FATTURA = (".pdf", ".xml", ".p7m", ".png", ".jpg", ".jpeg")


def _cartella_fatture():
    import os
    d = os.path.join(current_app.instance_path, "fatture")
    os.makedirs(d, exist_ok=True)
    return d


@bp.route("/<int:org_id>/fattura", methods=["POST"])
@solo_gestore
def fattura_carica(org_id):
    """Carica la fattura (PDF, XML della fattura elettronica, immagine) per un cliente, legata o no a un pagamento."""
    import os
    org = _organizzazione(org_id)
    f = request.files.get("file")
    nome = (f.filename or "") if f else ""
    if not f or not nome.lower().endswith(ESTENSIONI_FATTURA):
        flash("Scegli il file della fattura: PDF, XML della fattura elettronica (anche .p7m) o una foto.", "errore")
        return redirect(url_for("piattaforma.cliente", org_id=org.id, scheda="prezzo") + "#fatture")
    dati = f.read()
    if len(dati) > 15 * 1024 * 1024:
        flash("File troppo grande (massimo 15 MB).", "errore")
        return redirect(url_for("piattaforma.cliente", org_id=org.id, scheda="prezzo") + "#fatture")
    import secrets as _s
    est = os.path.splitext(nome)[1].lower()
    rel = f"{org.id}/{adesso():%Y%m%d}-{_s.token_hex(6)}{est}"
    os.makedirs(os.path.join(_cartella_fatture(), str(org.id)), exist_ok=True)
    with open(os.path.join(_cartella_fatture(), rel), "wb") as out:
        out.write(dati)
    try:
        fa = Fattura(cliente_id=org.id, file=rel, nome_file=nome[:200], numero=(request.form.get("numero") or "").strip()[:40],
                     data=_data(request.form.get("data")) or adesso().date(), importo_cent=_euro(request.form.get("importo")),
                     descrizione=(request.form.get("descrizione") or "").strip()[:200], caricata_da=g.utente.email)
    except servizi.Vietato as e:
        flash(str(e), "errore")
        return redirect(url_for("piattaforma.cliente", org_id=org.id, scheda="prezzo") + "#fatture")
    pid = request.form.get("pagamento_id", type=int)
    if pid and db.session.get(Pagamento, pid) and db.session.get(Pagamento, pid).cliente_id == org.id:
        fa.pagamento_id = pid
        pag = db.session.get(Pagamento, pid)
        if fa.numero and not pag.fattura:
            pag.fattura = fa.numero
    db.session.add(fa)
    console.registra(f"Fattura caricata {fa.numero or nome}", org.id)
    db.session.commit()
    flash("Fattura caricata.", "ok")
    return redirect(url_for("piattaforma.cliente", org_id=org.id, scheda="prezzo") + "#fatture")


@bp.route("/fattura/<int:fid>")
@solo_gestore
def fattura_scarica(fid):
    from flask import send_from_directory
    fa = db.session.get(Fattura, fid) or abort(404)
    return send_from_directory(_cartella_fatture(), fa.file, as_attachment=request.args.get("scarica") == "1",
                               download_name=fa.nome_file or None)


@bp.route("/fattura/<int:fid>/elimina", methods=["POST"])
@solo_gestore
def fattura_elimina(fid):
    import os
    fa = db.session.get(Fattura, fid) or abort(404)
    cliente_id = fa.cliente_id
    try:
        os.remove(os.path.join(_cartella_fatture(), fa.file))
    except OSError:
        pass
    console.registra(f"Fattura eliminata {fa.numero or fa.nome_file}", cliente_id)
    db.session.delete(fa)
    db.session.commit()
    return redirect(request.referrer or url_for("piattaforma.cliente", org_id=cliente_id, scheda="prezzo"))


# ================================================================ MAPPA E PARTNER (02/12/2026)

@bp.route("/mappa")
@solo_gestore
def mappa():
    dati = console.mappa_generale(con_prova=request.args.get("prova") == "1")
    return render_template("console/mappa.html", dati=dati, con_prova=request.args.get("prova") == "1")


# ================================================================ GLOSSARIO (02/12/2026)

@bp.route("/glossario", methods=["GET", "POST"])
@solo_gestore
def glossario():
    if request.method == "POST":
        if request.form.get("azione") == "proposta":
            nomi = dict(console.NOMI_PROPOSTI)
        else:
            nomi = {r: request.form.get("nome_" + r, "") for r in Utente.RUOLI}
        console.salva_nomi_ruoli(nomi)
        console.registra("Nomi delle mansioni aggiornati per tutto il portale")
        db.session.commit()
        flash("Nomi delle mansioni salvati: valgono in tutto il portale, tranne dove un dealer ha i suoi.", "ok")
        return redirect(url_for("piattaforma.glossario"))
    g.pop("_nomi_globali", None)
    return render_template("console/glossario.html", glossario=console.GLOSSARIO, proposti=console.NOMI_PROPOSTI,
                           attuali=funzioni.nomi_globali(), base=Utente.RUOLI)


# ================================================================ VENDITE E ONBOARDING (02/12/2026)

# 15/12/2026, richiesta dell'utente (percorso lineare): 4 passi della trattativa, poi la scheda del dealer.
# Valore e Statistiche sono dentro Proponi; Onboarding è diventato Firma (l'avvio si segue nella scheda del dealer).
FASI_VENDITA = [("qualifica", "Conosci"), ("demo", "Mostra"), ("proposta", "Proponi"), ("firma", "Firma")]
FASI_VECCHIE = {"valore": "proposta", "statistiche": "proposta", "onboarding": "firma"}
VISTA_PERCORSO = {"qualifica": "conosci", "demo": "mostra", "proposta": "proponi", "firma": "firma"}


@bp.route("/vendite/analisi", methods=["GET", "POST"])
@solo_gestore
def analisi_proposta():
    """03/12/2026, richiesta dell'utente: sezione di Vendite per analizzare un dealer a cui fare la proposta
    commerciale: si inseriscono i suoi dati (nuovo o di una trattativa già aperta) e sotto compaiono subito le
    statistiche dettagliate. I dati restano nella trattativa (Prospect)."""
    if request.method == "POST":
        pid = request.form.get("pid", type=int)
        p = db.session.get(Prospect, pid) if pid else None
        if p is None:
            nome = (request.form.get("nome") or "").strip()[:200]
            if not nome:
                flash("Scrivi il nome del dealer.", "errore")
                return redirect(url_for("piattaforma.analisi_proposta"))
            p = Prospect(nome=nome, fase="contattata")
            db.session.add(p)
        elif request.form.get("nome"):
            p.nome = request.form["nome"].strip()[:200] or p.nome
        for campo in ("comune", "marchi", "concorrente"):
            setattr(p, campo, (request.form.get(campo) or "").strip()[:200])
        p.provincia = (request.form.get("provincia") or "").strip().upper()[:4]
        p.tipo_cliente = request.form.get("tipo_cliente") if request.form.get("tipo_cliente") in Organizzazione.TIPI_CLIENTE else "concessionaria"
        for campo in ("sedi", "auto_stimate", "movimentazioni_mese", "ricerche_giorno", "partner_n", "persone_n"):
            setattr(p, campo, _intero(request.form.get(campo)))
        # 03/12/2026: dati per gli argomenti della trattativa (vuoto = valore proposto)
        dati = {}
        for k, *_ in vendite.DATI_ANALISI:
            testo = (request.form.get("a_" + k) or "").strip().replace(".", "").replace(",", ".")
            try:
                dati[k] = max(0.0, float(testo)) if testo else None
            except ValueError:
                dati[k] = None
        p.analisi = json.dumps({k: v for k, v in dati.items() if v is not None})
        if p.fase == "da_contattare":
            p.fase = "contattata"
        p.aggiornato_at = adesso()
        db.session.flush()
        console.registra(f"Analisi per proposta: {p.nome}")
        db.session.commit()
        return redirect(url_for("piattaforma.analisi_proposta", pid=p.id) + "#risultati")
    p = db.session.get(Prospect, request.args.get("pid", type=int) or 0)
    aperte = Prospect.query.filter(Prospect.fase.notin_(("vinta", "persa"))).order_by(Prospect.nome).all()
    st = None
    if p is not None:
        piani = Piano.query.order_by(Piano.ordine, Piano.canone_cent).all()
        st = vendite.statistiche_proposta(p, piani)
    salvati = json.loads(p.analisi or "{}") if p is not None and p.analisi else {}
    return render_template("console/analisi_proposta.html", p=p, st=st, ricerche_proposte=vendite.ricerche_giorno, domande=vendite.DOMANDE, aperte=aperte, tipi=Organizzazione.TIPI_CLIENTE,
                           dati_def=vendite.DATI_ANALISI, salvati=salvati,
                           proposti=vendite.dati_analisi(Prospect(), console.ipotesi())[0] if p is None else
                           {k: v for k, v in vendite.dati_analisi(Prospect(nome=p.nome, auto_stimate=p.auto_stimate,
                                                                           movimentazioni_mese=p.movimentazioni_mese,
                                                                           persone_n=p.persone_n), console.ipotesi())[0].items()})


@bp.route("/vendite/<int:pid>/report")
@solo_gestore
def report_dealer(pid):
    """03/12/2026, richiesta dell'utente: report da generare per ogni dealer da acquisire, con il tempo risparmiato
    attività per attività e quanto vale in denaro. Pagina pulita da stampare o salvare in PDF e lasciare al dealer."""
    p = db.session.get(Prospect, pid) or abort(404)
    piani = Piano.query.order_by(Piano.ordine, Piano.canone_cent).all()
    st = vendite.statistiche_proposta(p, piani)
    console.registra(f"Report generato per {p.nome}")
    db.session.commit()
    return render_template("console/report_dealer.html", p=p, st=st, oggi=adesso(), autore=g.utente.nome)


@bp.route("/vendite/<int:pid>", methods=["GET", "POST"])
@solo_gestore
def vendita(pid):
    """Scheda commerciale di un dealer da acquisire: qualifica, demo con i suoi dati, valore, proposta, onboarding."""
    from . import vendite
    p = db.session.get(Prospect, pid) or abort(404)
    # 16/12/2026: senza ?fase= si apre il passo da fare adesso (la pagina mostra i 4 passi uno sotto l'altro)
    fase = request.args.get("fase") or ("firma" if p.cliente_id or p.fase in ("offerta", "vinta") else
                                        "proposta" if p.fase == "demo" or p.demo_id else
                                        "demo" if p.fase == "contattata" and (p.auto_stimate or p.sedi_nomi or p.marchi) else "qualifica")
    fase = FASI_VECCHIE.get(fase, fase)
    fase = fase if fase in dict(FASI_VENDITA) else "qualifica"
    if request.method == "POST":
        azione = request.form.get("azione")
        try:
            if azione == "qualifica":
                for campo in ("comune", "marchi", "concorrente", "contatto", "prossimo_passo"):
                    setattr(p, campo, (request.form.get(campo) or "").strip()[:200])
                p.provincia = (request.form.get("provincia") or "").strip().upper()[:4]
                p.tipo_cliente = request.form.get("tipo_cliente") if request.form.get("tipo_cliente") in Organizzazione.TIPI_CLIENTE else "concessionaria"
                p.sedi_nomi = (request.form.get("sedi_nomi") or "").strip()[:2000]
                p.sedi = len([r for r in p.sedi_nomi.splitlines() if r.strip()]) or _intero(request.form.get("sedi"))
                for campo in ("auto_stimate", "movimentazioni_mese", "ricerche_giorno", "partner_n", "persone_n"):
                    setattr(p, campo, _intero(request.form.get(campo)))
                p.problemi = (request.form.get("problemi") or "").strip()[:4000]
                p.prossimo_il = _data(request.form.get("prossimo_il"))
                if p.fase == "da_contattare":
                    p.fase = "contattata"
                flash("Qualifica salvata: ora puoi creare la demo con i suoi dati.", "ok")
                fase = "demo"
            elif azione == "demo":
                org, n = vendite.crea_demo(p, _chi())
                if p.fase in ("da_contattare", "contattata"):
                    p.fase = "demo"
                flash(f"Demo pronta: {org.nome}{f' con {n} veicoli dei suoi marchi' if n else ''}. Aprila e mostrala.", "ok")
                fase = "demo"
            elif azione == "proposta":
                piano = db.session.get(Piano, request.form.get("piano_id", type=int) or 0)
                p.piano_id = piano.id if piano else None
                if piano:
                    p.valore_cent = piano.prezzo_per(p.auto_stimate or 0, vendite.ingressi_stimati(p))
                p.fase = "offerta" if p.fase not in ("vinta", "persa") else p.fase
                flash("Proposta salvata: quando ha deciso, passa a Firma.", "ok")
                fase = "proposta"
            elif azione == "onboarding":
                stato = json.loads(p.onboarding or "{}")
                k = request.form.get("passo")
                if k in dict((x[0], x) for x in vendite.PASSI_ONBOARDING):
                    if k in stato:
                        stato.pop(k)
                    else:
                        stato[k] = adesso().strftime("%d/%m/%Y")
                p.onboarding = json.dumps(stato)
                fase = "firma"
            elif azione == "persa":
                p.fase = "persa"
                p.note = ((p.note or "") + f"\nPersa il {adesso():%d/%m/%Y}: {(request.form.get('motivo') or '').strip()}").strip()
                fase = "proposta"
        except servizi.Vietato as e:
            db.session.rollback()
            flash(str(e), "errore")
        p.aggiornato_at = adesso()
        console.registra(f"Vendita {p.nome}: {azione}")
        db.session.commit()
        return redirect(url_for("piattaforma.vendita", pid=p.id, fase=fase))
    piani = Piano.query.order_by(Piano.ordine, Piano.canone_cent).all()
    consigliato = vendite.consiglia(p.tipo_cliente, p.sedi, p.auto_stimate)
    scelto = db.session.get(Piano, p.piano_id) if p.piano_id else consigliato
    ip = console.ipotesi()
    nfc_mese = vendite.ingressi_stimati(p)
    val = vendite.valore(p.movimentazioni_mese, vendite.ricerche_giorno(p), ip,
                         scelto.prezzo_per(p.auto_stimate or 0, nfc_mese) if scelto else 0)
    demo = db.session.get(Organizzazione, p.demo_id) if p.demo_id else None
    cliente = db.session.get(Organizzazione, p.cliente_id) if p.cliente_id else None
    passi_cliente = console.avvio({cliente.id}).get(cliente.id, {}) if cliente else {}
    percorso = console.percorso(p, cliente, console.percento_avvio(passi_cliente) if cliente else None)
    return render_template("console/vendita.html", p=p, fase=fase, fasi=FASI_VENDITA, piani=piani, consigliato=consigliato,
                           aperte=Prospect.APERTE, motivi=Prospect.MOTIVI_CHIUSURA,
                           scelto=scelto, val=val, ip=ip, ricerche_proposte=vendite.ricerche_giorno(p), domande=vendite.DOMANDE, demo=demo, cliente=cliente, tipi=Organizzazione.TIPI_CLIENTE,
                           passi=vendite.PASSI_ONBOARDING, fatti=json.loads(p.onboarding or "{}"),
                           passi_avvio=console.PASSI_AVVIO, passi_cliente=passi_cliente, fasi_trattativa=Prospect.FASI,
                           tipo_prezzo=vendite.TIPO_PREZZO, ruoli_piano={x.id: vendite.ruoli_piano(x) for x in piani}, nfc_mese=nfc_mese,
                           nomi_ruoli={k: funzioni.nome_ruolo(k) for k in Utente.RUOLI},
                           stati_piano={x.id: json.loads(x.funzioni or "{}") for x in piani}, catalogo=funzioni.CATALOGO,
                           st=vendite.statistiche_proposta(p, piani, ip) if fase == "proposta" else None,
                           percorso=percorso, vista=VISTA_PERCORSO[fase])


@bp.route("/vendite/<int:pid>/stato", methods=["POST"])
@solo_gestore
def vendita_stato(pid):
    """09/12/2026, richiesta dell'utente: lo stato della trattativa si cambia dalla sua riga in Proposte e dalla scheda;
    se non è più recuperabile si chiude con il motivo (e si può riaprire)."""
    p = db.session.get(Prospect, pid) or abort(404)
    azione = request.form.get("azione")
    if azione == "chiudi":
        motivo = request.form.get("motivo")
        if motivo not in Prospect.MOTIVI_CHIUSURA:
            flash("Scegli perché la chiudi: serve per capire cosa migliorare.", "errore")
        else:
            p.fase, p.chiusa_motivo, p.chiusa_at = "persa", motivo, adesso()
            p.chiusa_nota = (request.form.get("nota") or "").strip()[:300]
            console.registra(f"Trattativa chiusa: {p.nome} ({Prospect.MOTIVI_CHIUSURA[motivo]})")
            flash(f"Trattativa con {p.nome} chiusa: {Prospect.MOTIVI_CHIUSURA[motivo].lower()}. La trovi in Chiuse.", "ok")
    elif azione == "riapri" and p.fase == "persa":
        p.fase, p.chiusa_motivo, p.chiusa_at, p.chiusa_nota = "contattata", None, None, ""
        console.registra(f"Trattativa riaperta: {p.nome}")
        flash(f"Trattativa con {p.nome} riaperta come Contattata.", "ok")
    elif request.form.get("fase") in Prospect.APERTE:
        p.fase = request.form.get("fase")
        console.registra(f"Trattativa {p.nome}: {Prospect.FASI[p.fase]}")
        flash(f"{p.nome}: {Prospect.FASI[p.fase]}.", "ok")
    p.aggiornato_at = adesso()
    db.session.commit()
    torna = request.form.get("torna") or ""
    return redirect(torna if torna.startswith("/") and not torna.startswith("//") else url_for("piattaforma.vendita", pid=p.id))


@bp.route("/vendite/<int:pid>/elimina", methods=["POST"])
@solo_gestore
def vendita_elimina(pid):
    """03/12/2026, richiesta dell'utente: la ✕ elimina la trattativa (dopo la conferma). Il dealer cliente nato da
    lei e la demo con i suoi dati restano."""
    p = db.session.get(Prospect, pid) or abort(404)
    nome = p.nome
    console.registra(f"Trattativa eliminata: {nome} ({Prospect.FASI.get(p.fase, p.fase)})")
    db.session.delete(p)
    db.session.commit()
    flash(f"Trattativa con {nome} eliminata.", "ok")
    return redirect(url_for("piattaforma.prospect", fase=request.args.get("fase", "")))


@bp.route("/vendite/<int:pid>/cliente", methods=["POST"])
@solo_gestore
def vendita_cliente(pid):
    """Il dealer ha firmato: nasce la concessionaria vera (dati, pacchetto, invito all'amministratore)."""
    p = db.session.get(Prospect, pid) or abort(404)
    if p.cliente_id:
        return redirect(url_for("piattaforma.cliente", org_id=p.cliente_id))
    email = (request.form.get("email") or "").strip().lower()
    nome_admin = (request.form.get("nome") or "").strip()
    if not email or not nome_admin:
        flash("Servono nome ed email dell'amministratore del dealer.", "errore")
        return redirect(url_for("piattaforma.vendita", pid=p.id, fase="firma"))
    mia = g.org_id
    try:
        org = servizi.crea_organizzazione(p.nome, email, accessi.password_provvisoria(), admin_nome=nome_admin)
    except servizi.Vietato as e:
        db.session.rollback()
        g.org_id = mia
        flash(str(e), "errore")
        return redirect(url_for("piattaforma.vendita", pid=p.id, fase="firma"))
    org.tipo_cliente, org.marchi_mandato = p.tipo_cliente or "concessionaria", p.marchi or ""
    org.contratto_dal = adesso().date()
    migrazioni.numera_dealer()
    az = Azienda.query.first()
    az.comune, az.provincia = p.comune or "", (p.provincia or "").upper()
    for n in [r.strip() for r in (p.sedi_nomi or "").splitlines() if r.strip()][:10]:
        db.session.add(Sede(nome=n, tipo="propria", comune=p.comune or "", provincia=(p.provincia or "").upper()))
    admin = Utente.query.filter_by(email=email).first()
    admin.invito_in_attesa = True
    db.session.flush()
    piano = db.session.get(Piano, request.form.get("piano_id", type=int) or p.piano_id or 0)
    if piano:
        _applica_piano(org, piano)
        p.piano_id = piano.id
    # 15/12/2026: la prova parte da sola quando l'avvio è finito, coi giorni scelti qui
    org.prova_giorni = _intero(request.form.get("prova_giorni"))
    g.org_id = mia
    p.cliente_id, p.fase = org.id, "vinta"
    stato = json.loads(p.onboarding or "{}")
    stato.setdefault("contratto", adesso().strftime("%d/%m/%Y"))
    p.onboarding = json.dumps(stato)
    console.registra(f"{p.nome} diventa cliente" + (f" · pacchetto {piano.nome}" if piano else ""), org.id)
    db.session.commit()
    link, inviata, errore = accessi.invia_invito(admin, invitato_da="Getvingo")
    return render_template("admin/invito.html", u=admin, scopo="invito", link=link, inviata=inviata, errore=errore,
                           torna=url_for("piattaforma.cliente", org_id=org.id) + "#percorso", durata_ore=168)
