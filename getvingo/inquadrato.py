"""Prima si inquadra l'adesivo, poi si agisce (28/12/2026, richiesta di Enrico; per tutti i dealer dallo stesso giorno).

È lo stesso percorso previsto per l'NFC: ogni azione sul posto (DDT, arrivo, preparazione, consegna, danno) parte dal QR
del veicolo o, se non si legge, dal codice scritto sull'adesivo. Il telaio serve al primo abbinamento e a cercare, non ad
agire. Un'etichetta libera porta alla foto del telaio e, se il veicolo non è già caricato, ai dati da completare.
L'ufficio può predisporre un DDT da ritirare senza inquadrare: l'adesivo lo inquadra chi ritira.
Il controllo è sul server per partenze, arrivi, fine lavori del partner e consegne: richiedi(v)."""
import os
import time

from flask import current_app, flash, g, redirect, session, url_for

VALIDITA_S = 15 * 60  # come la posizione del tocco (routes.VALIDITA_TOCCO_S)
VALIDITA_MULTIPLO_S = 2 * 3600  # come la bozza del DDT multiplo (routes.DURATA_BOZZA)


class ServeAdesivo(Exception):
    """Prima del DDT va inquadrato l'adesivo di questo veicolo: si va alla pagina che lo chiede."""
    def __init__(self, veicolo_id):
        super().__init__("Serve l'adesivo")
        self.veicolo_id = veicolo_id


def obbligatorio():
    """Per tutti. GETVINGO_ADESIVO_OBBLIGATORIO=0 su Render lo spegne subito, senza ripubblicare, se qualcuno resta bloccato."""
    return bool(g.get("utente") is not None and current_app.config["ADESIVO_OBBLIGATORIO"])


def senza_etichette():
    """Demo Getvingo e demo dei clienti: chi le prova non ha un adesivo vero da inquadrare, quindi può simularlo."""
    o = g.utente.organizzazione
    return bool(o.demo_getvingo or o.demo_scade)


def lettura(tag, come):
    """Come si è arrivati al veicolo ("adesivo" o "telaio"): vale per la schermata della posizione che segue."""
    session["lettura"] = {"tag": tag.codice, "come": come, "at": time.time()}


def conferma(tag, v):
    """La posizione è salvata: se si è arrivati dall'adesivo il veicolo può partire. Un link /t/ aperto senza passare
    dal QR vale solo per gli adesivi fisici di prima, che hanno proprio quel link."""
    l = session.pop("lettura", None) or {}
    if v is None:  # etichetta libera: vale quando viene abbinata
        return
    if l.get("tag") == tag.codice and time.time() - l.get("at", 0) <= VALIDITA_S:
        buona = l["come"] == "adesivo"
    else:
        buona = tag.origine not in ("digitale", "stampato") or current_app.config["DEMO"]
    if buona:
        segna(v)


def segna(v):
    ora = time.time()
    letti = {k: at for k, at in (session.get("adesivi_letti") or {}).items() if ora - at <= VALIDITA_MULTIPLO_S}
    letti[str(v.id)] = int(ora)
    session["adesivi_letti"] = letti


def usato(*veicoli):
    """Il veicolo è partito: per il prossimo DDT l'adesivo si inquadra di nuovo."""
    letti = dict(session.get("adesivi_letti") or {})
    for v in veicoli:
        letti.pop(str(v.id), None)
    session["adesivi_letti"] = letti


def manca(v, entro=VALIDITA_S):
    return obbligatorio() and time.time() - (session.get("adesivi_letti") or {}).get(str(v.id), 0) > entro


def manca_all_arrivo(d):
    """I veicoli di un DDT arrivano insieme: basta un adesivo. Il partner non può mettere etichette: se nessun veicolo ne
    ha una (partito prima di questa regola) conferma senza."""
    veicoli = [m.veicolo for m in d.movimenti or [d.movimento]]
    if not g.utente.interno and not any(v.codice_adesivo for v in veicoli):
        return False
    return all(manca(v) for v in veicoli)


def richiedi(v):
    if manca(v):
        raise ServeAdesivo(v.id)


def init_app(app):
    app.config.setdefault("ADESIVO_OBBLIGATORIO", os.environ.get("GETVINGO_ADESIVO_OBBLIGATORIO") != "0")
    app.jinja_env.globals["adesivo_prima"] = obbligatorio
    app.jinja_env.globals["serve_adesivo"] = manca
    app.jinja_env.globals["serve_adesivo_arrivo"] = manca_all_arrivo

    @app.errorhandler(ServeAdesivo)
    def _serve(e):
        from .models import db
        db.session.rollback()
        flash("Per procedere inquadra prima l'adesivo di questo veicolo.", "errore")
        return redirect(url_for("abbinamento.inquadra", veicolo_id=e.veicolo_id))
