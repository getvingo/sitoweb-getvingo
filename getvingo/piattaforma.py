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
import csv
import io
import json
from datetime import date, datetime, timedelta
from functools import wraps

from flask import (Blueprint, Response, abort, current_app, flash, g, redirect, render_template, request, session,
                   url_for)

from . import accessi, anagrafica, console, funzioni, posta, servizi, totp
from .auth import gestore, login_richiesto
from .models import (AccessoSupporto, AzioneGestore, Azienda, Comunicazione, NotaCliente, Organizzazione, Pagamento,
                     Piano, Prospect, RichiestaAccesso, Utente, adesso, assistenza_aperta, db)

bp = Blueprint("piattaforma", __name__, url_prefix="/piattaforma")


def solo_gestore(view):
    @wraps(view)
    @login_richiesto
    def wrapper(*args, **kwargs):
        if not gestore(g.utente):
            abort(404)  # per gli altri la pagina non esiste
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
    def solo_console():
        u = g.get("utente")
        if u is None or not u.organizzazione.piattaforma or g.get("gestore_originale") is not None:
            return None
        ep = request.endpoint or ""
        if ep == "static" or ep.startswith("auth."):
            return None
        if not gestore(u):
            session.clear()
            flash("Questo account non è più tra i gestori di Getvingo.", "errore")
            return redirect(url_for("auth.login"))
        if not ep.startswith("piattaforma."):
            return redirect(url_for("piattaforma.indice"))
        return None

    def console_attiva():
        u = g.get("utente")
        if u is None or g.get("gestore_originale") is not None:
            return False
        return bool(u.organizzazione.piattaforma or (gestore(u) and (request.endpoint or "").startswith("piattaforma.")))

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
                n = Veicolo.query.filter(Veicolo.stato != "consegnato").count()
                if n > org.limite_auto:
                    limiti.append(f"{n} veicoli in stock su {org.limite_auto} previsti")
            if org.limite_utenti:
                n = Utente.query.filter_by(attivo=True, supporto=False, eliminato=False).count()
                if n > org.limite_utenti:
                    limiti.append(f"{n} account su {org.limite_utenti} previsti")
            out["limiti"] = limiti
        return out

    app.jinja_env.globals["console_attiva"] = console_attiva
    app.jinja_env.globals["avvisi_cliente"] = avvisi_cliente
    app.jinja_env.filters["euro"] = lambda cent: "—" if cent is None else (
        f"€ {cent / 100:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".").replace(",00", ""))


# ================================================================ PANORAMICA

@bp.route("/")
@solo_gestore
def indice():
    elenco = console.clienti()
    n = console.numeri()
    passi = console.avvio()
    insoluti = console.pagamenti_aperti()
    righe = []
    for o in elenco:
        s = console.salute(o, n.get(o.id, {}), passi.get(o.id, {}), insoluti.get(o.id))
        righe.append({"o": o, "n": n.get(o.id, {}), "salute": s, "stato": console.stato_cliente(o),
                      "avvio": console.percento_avvio(passi.get(o.id, {}))})
    attivi = [r for r in righe if r["stato"][0] == "attiva"]
    mrr = sum(r["o"].canone_netto_cent for r in righe if r["o"].attiva)
    oggi = adesso().date()
    mese = oggi.replace(day=1)
    incassato = sum(p.importo_cent for p in Pagamento.query.filter(Pagamento.pagato_il >= mese))
    scaduto = sum(v[1] for v in insoluti.values())
    da_seguire = sorted([r for r in righe if r["salute"][0] < 75 or r["salute"][3]], key=lambda r: r["salute"][0])
    richieste = RichiestaAccesso.query.filter_by(stato="attesa").order_by(RichiestaAccesso.chiesta_at.desc()).all()
    scadenze = Pagamento.query.filter(Pagamento.pagato_il.is_(None), Pagamento.scadenza <= oggi + timedelta(days=10)) \
        .order_by(Pagamento.scadenza).limit(8).all()
    prossimi = Prospect.query.filter(Prospect.fase.notin_(("vinta", "persa")), Prospect.prossimo_il.isnot(None),
                                     Prospect.prossimo_il <= oggi + timedelta(days=7)) \
        .order_by(Prospect.prossimo_il).limit(6).all()
    totali = {k: sum(r["n"].get(k, 0) for r in righe) for k in ("auto", "ddt_30", "utenti", "utenti_30", "tocchi_30")}
    serie = console.serie_totali()
    return render_template("console/panoramica.html", righe=righe, n_attivi=len(attivi),
                           n_prova=sum(1 for r in righe if r["stato"][0] == "prova"),
                           n_sospesi=sum(1 for r in righe if r["stato"][0] == "sospesa"),
                           mrr=mrr, incassato=incassato, scaduto=scaduto, da_seguire=da_seguire[:8],
                           richieste=richieste, scadenze=scadenze, prossimi=prossimi, totali=totali,
                           serie=serie, mesi=console.etichette_mesi(),
                           rispar=console.risparmio(totali["ddt_30"], totali["tocchi_30"]),
                           senza_2fa=not g.utente.totp_attivo)


# ================================================================ CONCESSIONARIE

@bp.route("/clienti")
@solo_gestore
def clienti():
    q = (request.args.get("q") or "").strip().lower()
    filtro = request.args.get("filtro", "")
    n = console.numeri()
    passi = console.avvio()
    insoluti = console.pagamenti_aperti()
    province = {a.org_id: a.provincia for a in console._tutte(Azienda.query)}
    righe = []
    for o in console.clienti():
        if q and q not in o.nome.lower() and q not in (province.get(o.id) or "").lower():
            continue
        s = console.salute(o, n.get(o.id, {}), passi.get(o.id, {}), insoluti.get(o.id))
        st = console.stato_cliente(o)
        if filtro in ("attiva", "prova", "sospesa") and st[0] != filtro:
            continue
        if filtro == "rischio" and s[0] >= 50:
            continue
        righe.append({"o": o, "n": n.get(o.id, {}), "salute": s, "stato": st, "provincia": province.get(o.id, ""),
                      "avvio": console.percento_avvio(passi.get(o.id, {})), "insoluti": insoluti.get(o.id)})
    return render_template("console/clienti.html", righe=righe, q=q, filtro=filtro)


SCHEDE = [("riepilogo", "Riepilogo", "home"), ("account", "Account", "utente"), ("funzioni", "Funzioni e mansioni", "gestione"),
          ("prezzo", "Prezzo e pagamenti", "doc"), ("utilizzo", "Utilizzo", "cronometro"),
          ("assistenza", "Assistenza", "chiave"), ("note", "Note", "chat")]


@bp.route("/cliente/<int:org_id>")
@solo_gestore
def cliente(org_id):
    org = _organizzazione(org_id)
    scheda = request.args.get("scheda", "riepilogo")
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
    if scheda in ("riepilogo", "account"):
        ctx["utenti"] = console._tutte(Utente.query.filter_by(org_id=org.id, supporto=False, eliminato=False)
                                       .order_by(Utente.ruolo != "admin", Utente.ruolo, Utente.nome)).all()
        ctx["mansioni"] = funzioni.mansioni(org)
    if scheda == "funzioni":
        aree = []
        for chiave, area, nome, descrizione, icona, _ in funzioni.CATALOGO:
            if not aree or aree[-1][0] != area:
                aree.append((area, []))
            aree[-1][1].append(dict(chiave=chiave, nome=nome, descrizione=descrizione, icona=icona))
        conta = {}
        for u in console._tutte(Utente.query.filter_by(org_id=org.id, attivo=True, supporto=False, eliminato=False)):
            conta[u.ruolo] = conta.get(u.ruolo, 0) + 1
        ctx.update(aree=aree, stato_f=funzioni.stato(org), storia=funzioni.storia(org), nomi=funzioni.NOMI,
                   mansioni=funzioni.mansioni(org), conta_ruoli=conta, catalogo=funzioni.CATALOGO,
                   totale=len(funzioni.CHIAVI), piani=Piano.query.order_by(Piano.canone_cent).all())
    if scheda == "prezzo":
        ctx.update(pagamenti=Pagamento.query.filter_by(cliente_id=org.id).order_by(Pagamento.scadenza.desc()).all(),
                   piani=Piano.query.order_by(Piano.canone_cent).all(), metodi=Pagamento.METODI, oggi=adesso().date())
    if scheda == "utilizzo":
        ctx.update(serie=console.serie_cliente(org.id), mesi=console.etichette_mesi(), ipotesi=console.ipotesi())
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
        org.limite_auto = _intero(request.form.get("limite_auto"))
        org.limite_utenti = _intero(request.form.get("limite_utenti"))
    except servizi.Vietato as e:
        flash(str(e), "errore")
        return redirect(url_for("piattaforma.cliente", org_id=org.id))
    console.registra("Dati del contratto e limiti aggiornati", org.id)
    db.session.commit()
    flash("Dati salvati.", "ok")
    return redirect(url_for("piattaforma.cliente", org_id=org.id))


# ---------------------------------------------------------------- nuova, sospendi, inviti

@bp.route("/nuova", methods=["GET", "POST"])
@solo_gestore
def nuova():
    piani = Piano.query.order_by(Piano.canone_cent).all()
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
        if prova:
            org.prova_fino = adesso().date() + timedelta(days=prova)
        piano = db.session.get(Piano, request.form.get("piano_id", type=int) or 0)
        if piano:
            _applica_piano(org, piano)
        g.org_id = mia
        console.registra(f"Nuova concessionaria {org.nome}" + (f" · piano {piano.nome}" if piano else ""), org.id)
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
                           torna=url_for("piattaforma.cliente", org_id=org_id, scheda="account"),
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
    return redirect(url_for("piattaforma.cliente", org_id=org.id, scheda="account"))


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
    if cambi:
        console.registra(f"Mansioni aggiornate ({cambi})", org.id)
    db.session.commit()
    flash(f"Mansioni di {org.nome} salvate." if cambi else "Nessun cambiamento.", "ok")
    return redirect(url_for("piattaforma.cliente", org_id=org.id, scheda="funzioni") + "#mansioni")


# ---------------------------------------------------------------- prezzo, piani, pagamenti

def _applica_piano(org, piano):
    org.piano = piano.nome
    org.canone_cent = piano.canone_cent
    org.attivazione_cent = piano.attivazione_cent
    org.limite_auto = piano.limite_auto
    org.limite_utenti = piano.limite_utenti
    try:
        stato = json.loads(piano.funzioni or "{}")
    except ValueError:
        stato = {}
    funzioni.imposta(org, {k: bool(stato.get(k, True)) for k in funzioni.CHIAVI}, f"Piano {piano.nome}")


@bp.route("/<int:org_id>/prezzo", methods=["POST"])
@solo_gestore
def prezzo_salva(org_id):
    org = _organizzazione(org_id)
    piano = db.session.get(Piano, request.form.get("piano_id", type=int) or 0)
    if request.form.get("azione") == "piano" and piano:
        _applica_piano(org, piano)
        console.registra(f"Applicato il piano {piano.nome} ({piano.canone_cent / 100:.2f} €/mese)", org.id)
        db.session.add(NotaCliente(cliente_id=org.id, autore=_chi(), tipo="piano", testo=f"Applicato il piano {piano.nome}."))
        db.session.commit()
        flash(f"{org.nome}: piano {piano.nome} applicato (prezzo, limiti e funzioni).", "ok")
        return redirect(url_for("piattaforma.cliente", org_id=org.id, scheda="prezzo"))
    try:
        org.canone_cent = _euro(request.form.get("canone"))
        org.sconto_pct = min(100, _intero(request.form.get("sconto")) or 0) or None
        org.attivazione_cent = _euro(request.form.get("attivazione"))
        org.prezzo_note = (request.form.get("prezzo_note") or "").strip()
        org.stripe_cliente = (request.form.get("stripe_cliente") or "").strip() or None
    except servizi.Vietato as e:
        flash(str(e), "errore")
        return redirect(url_for("piattaforma.cliente", org_id=org.id, scheda="prezzo"))
    if org.piano and not org.piano.endswith("(su misura)"):
        org.piano += " (su misura)"
    org.piano = org.piano or "Su misura"
    console.registra(f"Prezzo: canone {org.canone_netto_cent / 100:.2f} €/mese netto", org.id)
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
    if not posta.configurata():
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
        return redirect(url_for("main.home"))
    if not assistenza_aperta(org):
        flash(f"{org.nome} non ha consentito l'assistenza: mandagli una richiesta di accesso da questa pagina.", "errore")
        return redirect(url_for("piattaforma.cliente", org_id=org.id, scheda="assistenza"))
    gestore_id, gestore_ph, gestore_email = g.utente.id, g.utente.password_hash[-16:], g.utente.email
    supporto = _utente_supporto(org)
    supporto.ultimo_accesso_at = adesso()
    db.session.add(AccessoSupporto(org_id=org.id, gestore=gestore_email))
    console.registra("Ingresso per assistenza", org.id)
    db.session.commit()
    _avvisa_amministratori(org, gestore_email)
    current_app.logger.warning("Gestore %s entra in %s (n. %s) come Supporto Getvingo",
                               g.utente.email, org.nome, org.id)
    session.clear()
    session.permanent = True
    session.update(uid=supporto.id, gestore_uid=gestore_id, gestore_ph=gestore_ph)
    flash(f"Sei dentro {org.nome} come Supporto Getvingo: vedi e modifichi tutto.", "ok")
    return redirect(url_for("main.home"))


@bp.route("/torna", methods=["POST"])
def torna():
    """Dalla concessionaria cliente si torna alla console, con il proprio account di gestore."""
    orig = g.get("gestore_originale")
    if orig is None:
        return redirect(url_for("main.home"))
    cliente_id = g.utente.org_id if g.get("utente") else None
    session.clear()
    session.permanent = True
    session.update(uid=orig.id, ph=orig.password_hash[-16:])
    if cliente_id:
        return redirect(url_for("piattaforma.cliente", org_id=cliente_id, scheda="assistenza"))
    return redirect(url_for("piattaforma.indice"))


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
        return redirect(url_for("piattaforma.analisi") + "#ipotesi")
    ip = console.ipotesi()
    n = console.numeri()
    province = {a.org_id: (a.provincia or "—") for a in console._tutte(Azienda.query)}
    righe = []
    for o in console.clienti():
        x = n.get(o.id, {})
        r = console.risparmio(x.get("ddt_30", 0), x.get("tocchi_30", 0), ip)
        auto = x.get("auto", 0)
        righe.append({"o": o, "n": x, "rispar": r, "provincia": province.get(o.id, "—"),
                      "ddt_auto": round(x.get("ddt_30", 0) / auto, 2) if auto else 0,
                      "euro_auto": round(o.canone_netto_cent / 100 / auto, 2) if auto and o.canone_netto_cent else None,
                      "roi": round(r["euro"] / (o.canone_netto_cent / 100), 1) if o.canone_netto_cent else None})
    zone = {}
    for r in righe:
        z = zone.setdefault(r["provincia"], {"clienti": 0, "auto": 0, "ddt": 0, "prospect": 0, "valore": 0,
                                             "concorrenti": {}, "mrr": 0})
        z["clienti"] += 1 if r["o"].attiva else 0
        z["auto"] += r["n"].get("auto", 0)
        z["ddt"] += r["n"].get("ddt_30", 0)
        z["mrr"] += r["o"].canone_netto_cent if r["o"].attiva else 0
    for p in Prospect.query.filter(Prospect.fase.notin_(("vinta", "persa"))):
        z = zone.setdefault((p.provincia or "—").upper(), {"clienti": 0, "auto": 0, "ddt": 0, "prospect": 0, "valore": 0,
                                                            "concorrenti": {}, "mrr": 0})
        z["prospect"] += 1
        z["valore"] += p.valore_cent or 0
        if p.concorrente:
            z["concorrenti"][p.concorrente] = z["concorrenti"].get(p.concorrente, 0) + 1
    tot = {"clienti": sum(1 for r in righe if r["o"].attiva), "auto": sum(r["n"].get("auto", 0) for r in righe),
           "ddt": sum(r["n"].get("ddt_30", 0) for r in righe), "ore": round(sum(r["rispar"]["ore"] for r in righe), 1),
           "euro": sum(r["rispar"]["euro"] for r in righe),
           "mrr": sum(r["o"].canone_netto_cent for r in righe if r["o"].attiva)}
    tot["arpu"] = round(tot["mrr"] / tot["clienti"]) if tot["clienti"] else 0
    serie = console.serie_totali()
    serie["Incassato (€)"] = [round(c / 100) for c in console.incassi_mensili()]
    return render_template("console/analisi.html", righe=sorted(righe, key=lambda r: -r["n"].get("ddt_30", 0)),
                           zone=sorted(zone.items(), key=lambda z: (-z[1]["clienti"], -z[1]["prospect"])),
                           tot=tot, ip=ip, etichette=console.ETICHETTE_IPOTESI, serie=serie,
                           mesi=console.etichette_mesi(), previsioni=console.previsioni())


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
    filtro = request.args.get("filtro", "aperti")
    q = Pagamento.query
    if filtro == "aperti":
        q = q.filter(Pagamento.pagato_il.is_(None))
    elif filtro == "scaduti":
        q = q.filter(Pagamento.pagato_il.is_(None), Pagamento.scadenza < oggi)
    elif filtro == "pagati":
        q = q.filter(Pagamento.pagato_il.isnot(None))
    pagamenti = q.order_by(Pagamento.scadenza.desc()).limit(500).all()
    tutti = Pagamento.query.all()
    tot = {"aperto": sum(p.importo_cent for p in tutti if not p.pagato_il),
           "scaduto": sum(p.importo_cent for p in tutti if not p.pagato_il and p.scadenza < oggi),
           "mese": sum(p.importo_cent for p in tutti if p.pagato_il and p.pagato_il >= oggi.replace(day=1)),
           "anno": sum(p.importo_cent for p in tutti if p.pagato_il and p.pagato_il.year == oggi.year)}
    return render_template("console/incassi.html", pagamenti=pagamenti, filtro=filtro, tot=tot, oggi=oggi,
                           mese_prossimo=(oggi.replace(day=28) + timedelta(days=5)).strftime("%Y-%m"),
                           mese_ora=oggi.strftime("%Y-%m"), metodi=Pagamento.METODI,
                           mrr=sum(o.canone_netto_cent for o in console.clienti(tutti=False)))


@bp.route("/incassi.csv")
@solo_gestore
def incassi_csv():
    """Per il commercialista: tutti i pagamenti, separati da punto e virgola (si apre con Excel)."""
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(["Cliente", "Periodo", "Descrizione", "Importo", "Scadenza", "Pagato il", "Metodo", "Fattura", "Note"])
    for p in Pagamento.query.order_by(Pagamento.scadenza):
        w.writerow([p.cliente.nome, p.periodo or "", p.descrizione, f"{p.importo_cent / 100:.2f}".replace(".", ","),
                    p.scadenza.strftime("%d/%m/%Y"), p.pagato_il.strftime("%d/%m/%Y") if p.pagato_il else "",
                    p.metodo, p.fattura, p.note])
    return Response("﻿" + buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename=getvingo-incassi-{adesso():%Y%m%d}.csv"})


# ================================================================ NUOVI CLIENTI (prospect)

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
        return redirect(url_for("piattaforma.prospect", fase=request.args.get("fase", "")))
    fase = request.args.get("fase", "")
    provincia = (request.args.get("provincia") or "").upper()
    q = Prospect.query
    if fase in Prospect.FASI:
        q = q.filter_by(fase=fase)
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
    modifica = db.session.get(Prospect, request.args.get("modifica", type=int) or 0)
    return render_template("console/prospect.html", elenco=elenco, fasi=Prospect.FASI, conta=conta, fase=fase,
                           provincia=provincia, province=province, pesato=round(pesato), modifica=modifica,
                           concorrenti=sorted(concorrenti.items(), key=lambda x: -x[1]), oggi=adesso().date())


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
            console.registra(f"Piano eliminato: {p.nome}")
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
            p.funzioni = json.dumps({k: request.form.get("f_" + k) == "1" for k in funzioni.CHIAVI})
        except servizi.Vietato as e:
            flash(str(e), "errore")
            return redirect(url_for("piattaforma.piani"))
        if not pid:
            db.session.add(p)
        console.registra(f"Piano {'aggiornato' if pid else 'creato'}: {p.nome}")
        db.session.commit()
        flash(f"Piano {p.nome} salvato. Ai clienti si applica dalla loro scheda Prezzo e pagamenti.", "ok")
        return redirect(url_for("piattaforma.piani"))
    elenco = Piano.query.order_by(Piano.canone_cent).all()
    usati = {}
    for o in console.clienti():
        base = (o.piano or "").replace(" (su misura)", "")
        usati[base] = usati.get(base, 0) + 1
    stati = {p.id: json.loads(p.funzioni or "{}") for p in elenco}
    return render_template("console/piani.html", elenco=elenco, catalogo=funzioni.CATALOGO, stati=stati, usati=usati,
                           modifica=db.session.get(Piano, request.args.get("modifica", type=int) or 0))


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
