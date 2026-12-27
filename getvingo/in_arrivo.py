"""Veicoli "In arrivo" (27/12/2026, scelte di Enrico; solo nella Beta): assegnati dalla casa madre al dealer e non ancora
in piazzale. Sono i veicoli con `attesa = "arrivo"`: stanno in una lista loro, mai nello stock, e non contano per la fee.

La sede prevista è `sede_id`, il giorno previsto `arrivo_previsto_il`: si leggono dal file del gestionale o si scrivono
nella lista. Finché non arrivano si possono vendere (venditore, cliente, note), ma niente DDT, preparazione, danni o
consegna. Entrano in stock quando qualcuno, tranne il Venditore, li inquadra in piazzale (servizi.localizza).
Proposta e scelte: output/proposta-veicoli-in-arrivo-v1.txt."""
from datetime import date

from flask import Blueprint, abort, flash, g, has_request_context, redirect, render_template, request, url_for

from .auth import login_richiesto
from .models import Organizzazione, Sede, Veicolo, adesso, db

bp = Blueprint("arrivi", __name__)

ANCORA_NO = "Il veicolo non è ancora arrivato: prima va inquadrato in piazzale."


def accesa(org_id=None):
    """La lista esiste solo nella Beta (console.e_beta). Il risultato si ricorda per la durata della richiesta."""
    from . import console
    org_id = org_id or g.get("org_id")
    if not org_id:
        return False
    ricordo = g.setdefault("_in_arrivo_beta", {})
    if org_id not in ricordo:
        ricordo[org_id] = console.e_beta(db.session.get(Organizzazione, org_id))
    return ricordo[org_id]


def atteso(v):
    """Il veicolo è nella lista "In arrivo": non è ancora in piazzale."""
    return v.attesa == "arrivo" and v.stato != "consegnato" and accesa(v.org_id)


def tutti():
    return Veicolo.query.filter(Veicolo.attesa == "arrivo", Veicolo.stato != "consegnato")


def in_ritardo(v):
    return v.arrivo_previsto_il is not None and v.arrivo_previsto_il < adesso().date()


def elenco():
    """Prima chi arriva prima (e chi doveva già arrivare), in fondo chi non ha ancora un giorno."""
    return sorted(tutti(), key=lambda v: (v.arrivo_previsto_il or date.max, v.marca or "", v.modello or "", v.id))


# --- dal file del gestionale (fatturate.py) -----------------------------------------------------------------------

def dal_file(r, sedi):
    """(sede prevista o None, giorno previsto o None) scritti nella riga del file."""
    from . import fatturate
    testo = (r.get("sede") or "").strip()
    sede = (fatturate.piazzale_da_indirizzo(testo, sedi) or fatturate.sede_di(testo, sedi)) if testo else None
    return sede, fatturate.data_di(r.get("arrivo_previsto"))


def aggiorna_dal_file(righe, sedi):
    """Un file nuovo aggiorna sede e giorno dei veicoli già in lista; quelli che il file dei nuovi non ha più si
    segnano da verificare, mai cancellati. Un dato che nel file manca lascia quello scritto a mano.
    Ritorna (aggiornati, spariti)."""
    from . import vin as vin_mod
    per_vin = {vin_mod.normalizza(r.get("vin")): r for r in righe}
    con_nuovi = any(r.get("_file") == "nuovi" for r in righe)
    aggiornati = spariti = 0
    for v in tutti():
        r = per_vin.get(v.vin)
        if r is None:
            if con_nuovi and not v.arrivo_da_verificare:
                v.arrivo_da_verificare = True
                spariti += 1
            continue
        sede, giorno = dal_file(r, sedi)
        prima = (v.sede_id, v.arrivo_previsto_il, bool(v.arrivo_da_verificare))
        if sede is not None:
            v.sede, v.sede_id = sede, sede.id
        v.arrivo_previsto_il = giorno or v.arrivo_previsto_il
        v.arrivo_da_verificare = False
        aggiornati += prima != (v.sede_id, v.arrivo_previsto_il, False)
    return aggiornati, spariti


# --- arrivo -------------------------------------------------------------------------------------------------------

def arrivato(v):
    """Chiamata da servizi.localizza quando il veicolo entra in stock."""
    v.arrivo_da_verificare = False
    if has_request_context():
        flash(f"{v.descrizione} è arrivato: ora è in stock a {v.sede.nome}. Se ha danni da trasporto, segnalali subito "
              "con una foto.", "ok")


# --- Da fare ------------------------------------------------------------------------------------------------------

def da_fare(aggiungi):
    url = url_for("arrivi.lista")
    for v in tutti():
        if v.arrivo_da_verificare:
            aggiungi("arrivo", "oggi", "Non più nel file", v, "Era in arrivo, ma l'ultimo file del gestionale non lo ha più",
                     url, ("Apri In arrivo", url), ruoli=("backoffice",))
        elif in_ritardo(v):
            aggiungi("arrivo", "adesso", "Non ancora arrivato", v, f"Doveva arrivare il {v.arrivo_previsto_il:%d/%m}"
                     + (f" a {v.sede.nome}" if v.sede else ""), url, ("Apri In arrivo", url), ruoli=("backoffice",))


def spiega(x):
    """I testi della schermata di una voce di "Da fare" (routes._spiega)."""
    v = x["v"]
    fatti = [("Sede prevista", v.sede.nome if v.sede else "da indicare"),
             ("Arrivo previsto", f"{v.arrivo_previsto_il:%d/%m/%Y}" if v.arrivo_previsto_il else "da indicare"),
             ("Venditore", v.venditore.nome if v.venditore else "—"), ("Cliente", v.cliente_nome or "—")]
    if x["etichetta"] == "Non più nel file":
        passi = ["Controlla nel gestionale perché il veicolo non c'è più.",
                 "Se deve ancora arrivare, premi Resta in arrivo nella lista.",
                 "Se non arriverà, l'amministratore lo elimina dalla sua scheda."]
    else:
        passi = ["Se è già in piazzale, inquadra l'etichetta e poi il telaio: entra in stock.",
                 "Se è in ritardo, scrivi il nuovo giorno nella lista In arrivo."]
    return {"fatti": fatti, "passi": passi,
            "perche": "Finché non viene inquadrato in piazzale non è in stock e non si può spostare né preparare."}


# --- pagina -------------------------------------------------------------------------------------------------------

def _controlla(scrive=False):
    if not g.utente.interno or not accesa():
        abort(404)
    if scrive and not g.utente.puo("modificare_auto"):
        abort(403, "Sede e giorno di arrivo li scrivono backoffice, responsabile commerciale e amministratore.")


@bp.route("/in-arrivo")
@login_richiesto
def lista():
    _controlla()
    veicoli = elenco()
    filtro = request.args.get("mostra", "")
    scelte = {"ritardo": in_ritardo, "senza-giorno": lambda v: v.arrivo_previsto_il is None,
              "verificare": lambda v: bool(v.arrivo_da_verificare), "miei": lambda v: v.venditore_id == g.utente.id}
    conta = {k: sum(1 for v in veicoli if f(v)) for k, f in scelte.items()}
    return render_template("in_arrivo.html", veicoli=[v for v in veicoli if scelte[filtro](v)] if filtro in scelte else veicoli,
                           totale=len(veicoli), conta=conta, filtro=filtro if filtro in scelte else "",
                           in_ritardo=in_ritardo, sedi=Sede.query.filter_by(tipo="propria", attiva=True).order_by(Sede.nome).all(),
                           scrive=g.utente.puo("modificare_auto"))


@bp.route("/in-arrivo", methods=["POST"])
@login_richiesto
def aggiorna():
    """Sede e giorno previsti per i veicoli spuntati; con "resta" quelli non più nel file rimangono in lista."""
    _controlla(scrive=True)
    torna = redirect(url_for("arrivi.lista", mostra=request.form.get("mostra") or None))
    ids = [int(x) for x in request.form.getlist("veicolo") if x.isdigit()]
    if (uno := request.form.get("resta", "")).isdigit():
        ids = [int(uno)]
    scelti = tutti().filter(Veicolo.id.in_(ids)).all() if ids else []
    if not scelti:
        flash("Scegli almeno un veicolo.", "errore")
        return torna
    if uno:
        scelti[0].arrivo_da_verificare = False
        db.session.commit()
        flash(f"{scelti[0].descrizione} resta in arrivo.", "ok")
        return torna
    sede_id, testo = request.form.get("sede_id", type=int), request.form.get("giorno", "").strip()
    sede = Sede.query.filter_by(id=sede_id, tipo="propria", attiva=True).first() if sede_id else None
    try:
        giorno = date.fromisoformat(testo) if testo else None
    except ValueError:
        giorno = None
    if sede is None and giorno is None:
        flash("Scegli la sede, il giorno o tutti e due.", "errore")
        return torna
    for v in scelti:
        if sede is not None:
            v.sede, v.sede_id = sede, sede.id
        if giorno is not None:
            v.arrivo_previsto_il = giorno
    db.session.commit()
    flash(f"{len(scelti)} {'veicolo aggiornato' if len(scelti) == 1 else 'veicoli aggiornati'}.", "ok")
    return torna
