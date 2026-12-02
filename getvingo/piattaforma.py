"""Pannello Getvingo: il gestore della piattaforma crea le concessionarie clienti, invita il loro primo
amministratore e le sospende o riattiva. Non vede né tocca i loro dati (auto, DDT, danni): solo quanti sono.

Chi è gestore: le email in GETVINGO_GESTORI (variabile su Render), che devono anche avere un account.
"""
from functools import wraps

from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, session, url_for
from sqlalchemy import func

from . import accessi, anagrafica, funzioni, posta, servizi
from .auth import gestore, login_richiesto
from .models import AccessoSupporto, Azienda, Ddt, Organizzazione, Utente, Veicolo, adesso, db

bp = Blueprint("piattaforma", __name__, url_prefix="/piattaforma")


def solo_gestore(view):
    @wraps(view)
    @login_richiesto
    def wrapper(*args, **kwargs):
        if not gestore(g.utente):
            abort(404)  # per gli altri la pagina non esiste
        return view(*args, **kwargs)
    return wrapper


def _conta(modello, *filtri):
    """Conteggi per organizzazione, su tutte le organizzazioni (solo numeri, nessun dato)."""
    q = db.session.query(modello.org_id, func.count(modello.id)).filter(*filtri).group_by(modello.org_id)
    return dict(q.execution_options(tutte_le_organizzazioni=True).all())


@bp.route("/")
@solo_gestore
def indice():
    org = Organizzazione.query.order_by(Organizzazione.nome).all()
    utenti = _conta(Utente, Utente.attivo.is_(True), Utente.supporto.is_(False), Utente.eliminato.is_(False))
    auto = _conta(Veicolo, Veicolo.stato != "consegnato")
    ddt = _conta(Ddt)
    ultimo = dict(db.session.query(Utente.org_id, func.max(Utente.ultimo_accesso_at))
                  .filter(Utente.supporto.is_(False)).group_by(Utente.org_id)
                  .execution_options(tutte_le_organizzazioni=True).all())
    admin = {}
    for u in Utente.query.filter_by(ruolo="admin", supporto=False).order_by(Utente.id) \
            .execution_options(tutte_le_organizzazioni=True):
        admin.setdefault(u.org_id, []).append(u)
    attive = {o.id: funzioni.attive(o) for o in org}
    return render_template("piattaforma/indice.html", organizzazioni=org, utenti=utenti, auto=auto, ddt=ddt,
                           ultimo=ultimo, admin=admin, attive=attive, totale_funzioni=len(funzioni.CHIAVI))


# ---------------------------------------------------------------- funzioni per concessionaria (02/12/2026)

@bp.route("/funzioni")
@solo_gestore
def funzioni_pagina():
    """Interruttori di ogni funzione, una concessionaria alla volta (elenco a sinistra)."""
    elenco = Organizzazione.query.order_by(Organizzazione.nome).all()
    if not elenco:
        abort(404)
    scelta = request.args.get("org", type=int)
    org = next((o for o in elenco if o.id == scelta), elenco[0])
    aree = []
    for chiave, area, nome, descrizione, icona, _ in funzioni.CATALOGO:
        if not aree or aree[-1][0] != area:
            aree.append((area, []))
        aree[-1][1].append(dict(chiave=chiave, nome=nome, descrizione=descrizione, icona=icona))
    return render_template("piattaforma/funzioni.html", elenco=elenco, org=org, aree=aree,
                           stato=funzioni.stato(org), storia=funzioni.storia(org), nomi=funzioni.NOMI,
                           attive={o.id: funzioni.attive(o) for o in elenco}, totale=len(funzioni.CHIAVI))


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
    cambi = funzioni.imposta(org, nuovo, g.utente.nome or g.utente.email)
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
    return redirect(url_for("piattaforma.funzioni_pagina", org=org.id))


@bp.route("/nuova", methods=["GET", "POST"])
@solo_gestore
def nuova():
    if request.method == "POST":
        f = {k: request.form.get(k, "").strip() for k in ("ragione_sociale", "nome", "email")}
        dati = Azienda(ragione_sociale=f["ragione_sociale"])  # solo per leggere e controllare il modulo
        try:
            if not all(f.values()):
                raise servizi.Vietato("Servono ragione sociale, nome ed email dell'amministratore.")
            anagrafica.leggi_fiscali(dati)
            anagrafica.leggi_indirizzo(dati)
        except servizi.Vietato as e:
            flash(str(e), "errore")
            return render_template("piattaforma/nuova.html", f=f, dati=dati)
        mia = g.org_id
        try:
            org = servizi.crea_organizzazione(f["ragione_sociale"], f["email"], accessi.password_provvisoria(),
                                              admin_nome=f["nome"])
        except servizi.Vietato as e:
            db.session.rollback()
            g.org_id = mia
            flash(str(e), "errore")
            return render_template("piattaforma/nuova.html", f=f, dati=dati)
        # crea_organizzazione attiva la nuova: i dati aggiunti qui sotto vanno a lei
        azienda = Azienda.query.first()
        for campo in ("piva", "codice_fiscale", "indirizzo", "cap", "comune", "provincia", "stato", "lat", "lon"):
            setattr(azienda, campo, getattr(dati, campo))
        servizi.allinea_vettore_proprio(azienda)
        servizi.allinea_sede_legale(azienda)
        admin = Utente.query.filter_by(email=f["email"].lower()).first()
        admin.invito_in_attesa = True
        db.session.commit()
        link, inviata, errore = accessi.invia_invito(admin, invitato_da="Getvingo")
        g.org_id = mia  # si torna alla propria organizzazione
        return render_template("admin/invito.html", u=admin, scopo="invito", link=link, inviata=inviata,
                               errore=errore, torna=url_for("piattaforma.indice"), durata_ore=168)
    return render_template("piattaforma/nuova.html", f={}, dati=None)


def _organizzazione(org_id):
    org = db.session.get(Organizzazione, org_id)
    if org is None:
        abort(404)
    return org


@bp.route("/<int:org_id>/stato", methods=["POST"])
@solo_gestore
def cambia_stato(org_id):
    org = _organizzazione(org_id)
    if org.id == g.utente.org_id:
        flash("Non puoi sospendere l'azienda con cui sei collegato.", "errore")
    else:
        org.attiva = not org.attiva
        db.session.commit()
        flash(f"{org.nome}: {'accesso riattivato' if org.attiva else 'accesso sospeso, nessuno dei suoi utenti può entrare'}.",
              "ok")
    return redirect(url_for("piattaforma.indice"))


@bp.route("/<int:org_id>/invito/<int:utente_id>", methods=["POST"])
@solo_gestore
def rimanda_invito(org_id, utente_id):
    """Rimanda il link all'amministratore di un cliente (invito se non è mai entrato, altrimenti nuova password)."""
    _organizzazione(org_id)
    u = Utente.query.filter_by(id=utente_id, org_id=org_id, ruolo="admin", supporto=False) \
        .execution_options(tutte_le_organizzazioni=True).first_or_404()
    if u.invito_in_attesa:
        link, inviata, errore = accessi.invia_invito(u, invitato_da="Getvingo")
        scopo = "invito"
    else:
        scopo, inviata, errore = "recupero", False, None
        link = accessi.crea_link(u, "recupero")
        from . import posta
        if posta.configurata():
            try:
                accessi.invia_recupero(u)
                inviata = True
            except posta.ErrorePosta as e:
                errore = str(e)
    return render_template("admin/invito.html", u=u, scopo=scopo, link=link, inviata=inviata, errore=errore,
                           torna=url_for("piattaforma.indice"), durata_ore=accessi.DURATA[scopo] // 3600)


# ---------------------------------------------------------------- utenza master: entrare in un cliente

def _utente_supporto(org):
    """L'utente "Supporto Getvingo" della concessionaria (amministratore), creato al primo ingresso.
    Ha una password casuale che nessuno conosce: si usa solo entrando dal Pannello."""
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
    if not org.assistenza_consentita:
        flash(f"{org.nome} non ha consentito l'assistenza Getvingo: può attivarla il suo amministratore "
              "in Gestione → Assistenza Getvingo.", "errore")
        return redirect(url_for("piattaforma.indice"))
    gestore_id, gestore_ph, gestore_email = g.utente.id, g.utente.password_hash[-16:], g.utente.email
    supporto = _utente_supporto(org)
    supporto.ultimo_accesso_at = adesso()
    db.session.add(AccessoSupporto(org_id=org.id, gestore=gestore_email))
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
    """Dalla concessionaria cliente si torna al Pannello, con il proprio account di gestore."""
    orig = g.get("gestore_originale")
    if orig is None:
        return redirect(url_for("main.home"))
    session.clear()
    session.permanent = True
    session.update(uid=orig.id, ph=orig.password_hash[-16:])
    return redirect(url_for("piattaforma.indice"))
