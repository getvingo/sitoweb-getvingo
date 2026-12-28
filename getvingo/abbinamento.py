"""Scegliere il veicolo quando si abbina un'etichetta QR (28/12/2026, richiesta di Enrico; per ora solo nella Beta).

Chi ha appena inquadrato un'etichetta libera vede i veicoli già in Getvingo che aspettano un QR: quelli in arrivo
(assegnati dalla casa madre e non ancora consegnati al dealer) e quelli in stock senza etichetta. Ne sceglie uno, i dati
sono già compilati, controlla il telaio e abbina. La foto del telaio resta la strada più sicura e viene prima.
L'abbinamento vero lo fa sempre main.abbina_esistente, con gli stessi controlli."""
from datetime import date

from flask import Blueprint, abort, g, redirect, render_template, request, url_for
from sqlalchemy import or_

from . import adesivi_digitali, console, in_arrivo, inquadrato, marchi, servizi
from . import vin as vin_mod
from .models import Organizzazione, Tag, Veicolo, db
from .routes import login_richiesto, solo_interni

bp = Blueprint("abbinamento", __name__)

QUANTI = 12  # per gruppo: gli altri si trovano scrivendo


def senza_etichetta():
    """I veicoli non consegnati che non hanno un adesivo vero (nessuno, o solo il codice interno)."""
    return (Veicolo.query.outerjoin(Tag, Tag.veicolo_id == Veicolo.id)
            .filter(Veicolo.stato != "consegnato", or_(Veicolo.trasferita_a.is_(None), Veicolo.trasferita_a == ""),
                    or_(Tag.id.is_(None), Tag.origine == adesivi_digitali.ORIGINE)))


def _cerca(query, testo):
    """Ogni parola scritta deve esserci: telaio (anche solo le ultime cifre), targa, marca, modello o colore."""
    for parola in testo.split()[:5]:
        pezzo = f"%{parola}%"
        query = query.filter(or_(Veicolo.vin.ilike(f"%{vin_mod.normalizza(parola)}%"), Veicolo.targa.ilike(pezzo),
                                 Veicolo.marca.ilike(pezzo), Veicolo.modello.ilike(pezzo), Veicolo.colore.ilike(pezzo)))
    return query


def _voce(v, arrivo):
    if arrivo:
        dove = " · ".join(x for x in (f"previsto il {v.arrivo_previsto_il:%d/%m}" if v.arrivo_previsto_il else "",
                                      v.sede.nome if v.sede else "") if x) or "giorno da indicare"
    else:
        dove = v.sede.nome if v.sede else "da localizzare"
    return {"vin": v.vin, "nome": v.descrizione, "marca": v.marca or "", "logo": marchi.url(v.marca) if v.marca else None,
            "targa": v.targa or "", "colore": v.colore or "", "dove": dove}


@bp.route("/api/abbina/<codice>/veicoli")
@solo_interni
def veicoli(codice):
    if not console.e_beta(db.session.get(Organizzazione, g.org_id)):
        abort(404)
    if g.utente.venditore:
        abort(403)
    if not adesivi_digitali.libera(Tag.query.filter_by(codice=codice).first_or_404()):
        abort(404)
    base = _cerca(senza_etichetta(), (request.args.get("q") or "").strip()[:60])
    if in_arrivo.accesa():
        arrivo = sorted(base.filter(Veicolo.attesa == "arrivo"), key=lambda v: (v.arrivo_previsto_il or date.max, v.id))
        stock = base.filter(or_(Veicolo.attesa.is_(None), Veicolo.attesa != "arrivo"))
    else:
        arrivo, stock = [], base
    return {"arrivo": [_voce(v, True) for v in arrivo[:QUANTI]], "arrivo_totale": len(arrivo),
            "stock": [_voce(v, False) for v in stock.order_by(Veicolo.creato_at.desc(), Veicolo.id.desc()).limit(QUANTI)],
            "stock_totale": stock.count()}


@bp.route("/veicolo/<int:veicolo_id>/inquadra", methods=["GET", "POST"])
@login_richiesto
def inquadra(veicolo_id):
    """Prima di ogni azione sul posto (inquadrato.py): il QR di questo veicolo o il codice scritto sull'adesivo, poi la
    posizione e le azioni. Un'etichetta ancora libera segue il primo abbinamento di sempre: foto del telaio, poi i dati."""
    v = db.get_or_404(Veicolo, veicolo_id)
    m = v.movimento_aperto
    if not servizi.puo_vedere_veicolo(v, g.utente) and not (m and m.ddt and servizi.puo_vedere(m.ddt, g.utente)):
        abort(403)
    if not inquadrato.obbligatorio():
        abort(404)
    errore = None
    if request.method == "POST":
        tag = adesivi_digitali.verifica((request.form.get("codice") or "").strip())
        if tag is None or tag.org_id != g.org_id:
            errore = "Codice non riconosciuto: scrivilo tutto, con i 6 caratteri finali."
        elif tag.veicolo_id != v.id and not adesivi_digitali.libera(tag):
            errore = "Questo adesivo è di un altro veicolo: controlla il telaio."
        elif tag.veicolo_id != v.id and not g.utente.interno:
            errore = "Questa etichetta è nuova: la abbina la concessionaria."
        else:
            return redirect(url_for("main.adesivo_stampato", testo=adesivi_digitali.codice_completo(tag)))
    simula = adesivi_digitali.codice_completo(v.tag) if inquadrato.senza_etichette() and v.tag is not None else None
    return render_template("inquadra_adesivo.html", v=v, errore=errore, simula=simula)
