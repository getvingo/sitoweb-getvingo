from collections import Counter
import csv
import io
import re
import secrets

from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, url_for
from sqlalchemy.exc import IntegrityError

from . import accessi, anagrafica, funzioni, posta, servizi, uniforma
from . import vin as vin_mod
from .auth import ruolo_richiesto
from datetime import datetime, timedelta

from .models import AccessoSupporto, RichiestaAccesso, Azienda, CatalogoAuto, GiornoChiuso, InvitoLink, Sede, Tag, Utente, Veicolo, Vettore, adesso, db

bp = Blueprint("admin", __name__, url_prefix="/admin")



def _testo(campo):
    return request.form.get(campo, "").strip()


def _conta_parole(n, uno, tanti):
    return f"{n} {uno if n == 1 else tanti}"


@bp.route("/")
@ruolo_richiesto("admin")
def indice():
    """13/12/2026 sera, richiesta dell'utente: Gestione · Operatività ridisegnata. Ogni voce mostra a colpo d'occhio
    com'è messa (quanti luoghi, cosa manca, adesivi liberi, auto da uniformare)."""
    luoghi = [x for x in Sede.query.all() if not x.eliminata and x.attiva]
    proprie = [x for x in luoghi if x.tipo == "propria"]
    esterne = [x for x in luoghi if x.tipo != "propria"]
    tag = Tag.query.all()
    vettori = Vettore.query.filter_by(attivo=True).all()
    stato = {
        "sedi": {"n": len(proprie), "testo": _conta_parole(sum(1 for x in proprie if not x.e_piazzale), "sede", "sedi") + " · "
                 + _conta_parole(sum(1 for x in proprie if x.e_piazzale), "piazzale", "piazzali"),
                 "manca": sum(1 for x in proprie if x.lat is None or not x.cap)},
        "esterne": {"n": len(esterne), "testo": _conta_parole(sum(1 for x in esterne if x.esterna), "partner", "partner") + " · "
                    + _conta_parole(sum(1 for x in esterne if not x.esterna), "cliente o esposizione", "clienti ed esposizioni"),
                    "manca": sum(1 for x in esterne if x.lat is None or not x.cap or (x.societa and not x.e_secondaria_partner
                                                                                    and (not x.piva or not x.codice_fiscale)))},
        "vettori": {"n": len(vettori), "testo": f"{len(vettori)} {'attivo' if len(vettori) == 1 else 'attivi'}",
                    "manca": sum(1 for v in vettori if not v.proprio and (not v.piva or not v.comune))},
        "tag": {"n": len(tag), "testo": f"{sum(1 for t in tag if t.veicolo_id)} su un'auto · "
                f"{sum(1 for t in tag if not t.veicolo_id and not t.trasferito_at and not t.ultimo_veicolo_id and not t.primo_abbinamento_at)} liberi",
                "manca": 0},
    }
    # 14/12/2026, richiesta dell'utente "migliora menu gestione": ogni voce ha lo stesso tipo di scheda con il suo stato
    az = Azienda.query.first()
    stato["azienda"] = {"n": None, "testo": (az.ragione_sociale if az else "Da compilare"),
                        "manca": 0 if az and az.piva and az.cap and az.firma else 1}
    persone = [u for u in Utente.query.filter_by(attivo=True) if not u.eliminato and not u.supporto]
    interni = sum(1 for u in persone if u.ruolo != "fornitore")
    attesa = sum(1 for u in persone if u.invito_in_attesa)
    stato["utenti"] = {"n": len(persone), "testo": _conta_parole(interni, "dipendente", "dipendenti") + " · "
                       + _conta_parole(len(persone) - interni, "account partner", "account partner")
                       + (f" · {attesa} {'invito' if attesa == 1 else 'inviti'} in attesa" if attesa else ""), "manca": 0}
    org = g.utente.organizzazione
    stato["assistenza"] = {"n": None, "testo": "Accesso consentito" if org.assistenza_consentita else "Accesso non consentito",
                           "manca": 0}
    chiusi = GiornoChiuso.query.filter(GiornoChiuso.data >= adesso().date()).count()
    stato["chiusure"] = {"n": None, "testo": _conta_parole(chiusi, "giorno di chiusura in arrivo", "giorni di chiusura in arrivo")
                         if chiusi else "Nessun giorno di chiusura in arrivo", "manca": 0}
    da_fare = sum(v["manca"] for v in stato.values())
    return render_template("admin/indice.html", stato=stato, da_fare=da_fare)


@bp.route("/marchi", methods=["GET", "POST"])
@ruolo_richiesto("admin")
def marchi_auto():
    """Loghi delle marche presenti: si vede da dove arriva ciascuno e si carica il file ufficiale della casa."""
    from . import marchi
    if request.method == "POST":
        marca = _testo("marca")
        if request.form.get("azione") == "rimuovi":
            marchi.rimuovi_ufficiale(marca)
            flash(f"{marca}: tolto il file caricato.", "ok")
        else:
            file = request.files.get("file")
            try:
                if not file or not file.filename:
                    raise ValueError("Scegli il file del logo.")
                marchi.salva_ufficiale(marca, file.read(), file.filename)
                flash(f"{marca}: logo ufficiale caricato.", "ok")
            except ValueError as e:
                flash(str(e), "errore")
        if request.form.get("torna") == "catalogo":
            return redirect(url_for("admin.catalogo") + "#loghi")
        return redirect(url_for("admin.marchi_auto"))
    elenco = []
    for marca in sorted({v.marca.strip() for v in Veicolo.query if v.marca and v.marca.strip()}, key=str.lower):
        fonte, indirizzo = marchi.trova(marca)
        elenco.append({"marca": marca, "url": indirizzo, "fonte": fonte,
                       "nome_fonte": marchi.NOMI_FONTE.get(fonte, "Nessun logo · si vedono le iniziali"),
                       "ufficiale": fonte in ("caricato", "sito")})
    return render_template("admin/marchi.html", elenco=elenco)


@bp.route("/azienda", methods=["GET", "POST"])
@ruolo_richiesto("admin")
def azienda():
    """Dati aziendali: ragione sociale, indirizzo, P. IVA e firma del mittente sui DDT; da qui anche
    giorni di chiusura e loghi delle marche (impostazioni della concessionaria)."""
    from . import post_vendita
    a = Azienda.query.first() or Azienda(ragione_sociale="")
    if request.method == "POST":
        org = g.utente.organizzazione
        try:
            sigla = servizi.sigla_valida(_testo("sigla") or org.sigla or servizi.genera_sigla(org.nome), org.id)
        except servizi.Vietato as e:
            sigla = None
            flash(str(e), "errore")
        errore = None
        if sigla:
            try:
                if not _testo("ragione_sociale"):
                    raise servizi.Vietato("La ragione sociale è obbligatoria.")
                a.ragione_sociale = _testo("ragione_sociale")
                a.email_ddt = _email_ddt()
                a.invia_copie_ddt = request.form.get("invia_copie_ddt") == "1"
                anagrafica.leggi_fiscali(a)
                anagrafica.leggi_indirizzo(a)
                if "pv_telefono" in request.form:
                    post_vendita.salva(org, request.form)
            except servizi.Vietato as e:
                errore = str(e)
        if errore:
            db.session.rollback()
            flash(errore, "errore")
        elif sigla:
            firma = servizi.firma_valida(request.form.get("firma"))
            if firma:
                a.firma = firma
            timbro = servizi.timbro_valido(request.form.get("timbro"))
            if timbro:
                a.timbro = timbro
            org.sigla = sigla
            db.session.add(a)
            servizi.allinea_vettore_proprio(a)
            servizi.allinea_sede_legale(a)
            db.session.commit()
            flash("Dati aziendali salvati: compaiono sui prossimi DDT (quelli già emessi non cambiano). "
                  "La sede legale è anche tra le Sedi e piazzali.", "ok")
            return redirect(url_for("admin.azienda"))
    oggi = adesso().date()
    chiusure = GiornoChiuso.query.filter(GiornoChiuso.data >= oggi).order_by(GiornoChiuso.data).all()
    marche = {v.marca.strip().lower() for v in Veicolo.query if v.marca and v.marca.strip()}
    org = g.utente.organizzazione
    return render_template("admin/azienda.html", a=a, pv=post_vendita.contatti(org), chiusure=chiusure, n_marche=len(marche),
                           sigla=org.sigla or servizi.genera_sigla(org.nome),
                           adesivi=Tag.query.count())


@bp.route("/chiusure", methods=["GET", "POST"])
@ruolo_richiesto("admin")
def chiusure():
    """Giorni chiusi oltre alle feste nazionali (patrono, ferie, ponti): il calendario delle
    preparazioni li salta."""
    if request.method == "POST":
        try:
            dal = datetime.strptime(request.form.get("dal", ""), "%Y-%m-%d").date()
            al = datetime.strptime(request.form.get("al") or request.form.get("dal", ""), "%Y-%m-%d").date()
        except ValueError:
            flash("Indica il giorno.", "errore")
            return redirect(url_for("admin.chiusure"))
        if al < dal or (al - dal).days > 60:
            flash("Il periodo va da un giorno a un altro successivo, al massimo 60 giorni.", "errore")
            return redirect(url_for("admin.chiusure"))
        gia = {gc.data for gc in GiornoChiuso.query.filter(GiornoChiuso.data >= dal, GiornoChiuso.data <= al)}
        nuovi = [dal + timedelta(days=n) for n in range((al - dal).days + 1)]
        db.session.add_all(GiornoChiuso(data=d, motivo=_testo("motivo")[:120]) for d in nuovi if d not in gia)
        db.session.commit()
        flash(f"{len(nuovi)} {'giorno chiuso' if len(nuovi) == 1 else 'giorni chiusi'} nel calendario.", "ok")
        return redirect(url_for("admin.chiusure"))
    oggi = adesso().date()
    feste = []
    for n in range(366):
        giorno = oggi + timedelta(days=n)
        nome = servizi.festivita(giorno)
        if nome:
            feste.append((giorno, nome))
    chiusi = GiornoChiuso.query.filter(GiornoChiuso.data >= oggi).order_by(GiornoChiuso.data).all()
    return render_template("admin/chiusure.html", chiusi=chiusi, feste=feste)


@bp.route("/chiusure/<int:chiuso_id>/elimina", methods=["POST"])
@ruolo_richiesto("admin")
def elimina_chiusura(chiuso_id):
    gc = db.get_or_404(GiornoChiuso, chiuso_id)
    db.session.delete(gc)
    db.session.commit()
    flash(f"{gc.data:%d/%m/%Y} di nuovo lavorativo.", "ok")
    return redirect(url_for("admin.chiusure"))


GRUPPI_LUOGHI = {
    "proprie": ("Sedi e piazzali", "I luoghi della concessionaria: sede legale, sedi e piazzali dove stanno le auto.",
                ("propria",)),
    "esterne": ("Destinazioni esterne", "Partner lavorazioni, allestitori, altri concessionari, esposizioni e clienti: dove le auto vanno e da dove tornano.",
                ("carrozzeria", "officina", "allestitore", "altro", "concessionario", "rivenditore", "esposizione", "cliente")),
}
SEZIONI_ESTERNE = [("Partner lavorazioni", ("carrozzeria", "officina", "altro")),
                   ("Allestitori (veicoli commerciali)", ("allestitore",)),
                   ("Concessionari", ("concessionario",)), ("Rivenditori", ("rivenditore",)),
                   ("Esposizioni", ("esposizione",)), ("Clienti", ("cliente",))]


def _luogo_dal_modulo(s):
    """Nome, tipo, indirizzo verificato sulla mappa e dati fiscali (obbligatori per le società,
    solo codice fiscale per i clienti, nessuno per le sedi della concessionaria)."""
    if not _testo("nome"):
        raise servizi.Vietato("Il nome è obbligatorio.")
    tipo = request.form.get("tipo") if request.form.get("tipo") in Sede.TIPI else (s.tipo or "altro")
    if s.sede_legale:
        tipo = "propria"  # la sede legale resta della concessionaria
    elif tipo != "propria" and request.form.get("struttura") == "principale":
        s.sede_rif_id = None  # 13/12/2026 sera: scelta "Nuova destinazione", non più sede secondaria
    elif tipo != "propria" and request.form.get("principale_id", type=int):
        # 13/12/2026 sera: la sede secondaria prende il tipo del suo partner (nel modulo se ne chiedono solo nome e indirizzo)
        rif = next((x for x in partner_principali(esclusa=s) if x.id == request.form.get("principale_id", type=int)), None)
        if rif is not None:
            tipo = rif.tipo
    s.nome, s.tipo = _testo("nome"), tipo
    anagrafica.leggi_indirizzo(s)
    if tipo in ("propria", "esposizione"):  # 22/11/2026: posti auto (Home: vetture su posti)
        posti = request.form.get("posti", "").strip()
        s.posti = int(posti) if posti.isdigit() and 0 < int(posti) <= 100000 else None
    if tipo == "propria":
        s.piva = s.codice_fiscale = ""
        _sede_o_piazzale(s)
    else:
        principale = _sede_partner(s, tipo)
        # la sede secondaria di un partner: dati fiscali facoltativi, se mancano valgono quelli della principale
        anagrafica.leggi_fiscali(s, obbligatori=principale is None, solo_cf=tipo == "cliente")


def partner_principali(esclusa=None):
    """Partner lavorazioni che possono avere sedi secondarie: quelli che non sono già una sede secondaria."""
    return [x for x in Sede.query.filter(Sede.tipo.in_(Sede.FORNITORI), Sede.eliminata.isnot(True),
                                         Sede.sede_rif_id.is_(None)).order_by(Sede.nome)
            if esclusa is None or x.id != esclusa.id]


def _sede_partner(s, tipo):
    """13/12/2026, richiesta dell'utente: sede principale o secondaria di un partner lavorazioni (Sede.sede_rif)."""
    if tipo not in Sede.FORNITORI:
        s.sede_rif_id = None
        return None
    if request.form.get("struttura") == "principale":
        s.sede_rif_id = None
        return None
    if "principale_id" not in request.form:
        return s.sede_rif if s.e_secondaria_partner else None
    rif = next((x for x in partner_principali(esclusa=s) if x.id == request.form.get("principale_id", type=int)), None)
    if rif is not None and s.id is not None and s.secondarie:
        raise servizi.Vietato(f"{s.nome} ha già sedi secondarie: non può diventare a sua volta una sede secondaria.")
    s.sede_rif_id = rif.id if rif else None
    return rif


def sedi_principali(esclusa=None):
    """Sede legale e sedi secondarie (non i piazzali): a una di queste appartiene ogni piazzale."""
    elenco = [x for x in Sede.query.filter(Sede.tipo == "propria", Sede.eliminata.isnot(True)).order_by(Sede.nome)
              if not x.e_piazzale and (esclusa is None or x.id != esclusa.id)]
    elenco.sort(key=lambda x: (not x.sede_legale, x.nome))
    return elenco


def _sede_o_piazzale(s):
    """03/12/2026, richiesta dell'utente: ogni sede della concessionaria è la sede legale, una sede secondaria o un
    piazzale di una sede. Un piazzale allo stesso indirizzo della sua sede prende il nome della sede."""
    if s.sede_legale:
        s.luogo, s.sede_rif_id = None, None
        return
    luogo = request.form.get("luogo")
    if luogo not in ("sede", "piazzale"):
        return  # moduli di prima: resta com'era
    s.luogo = luogo
    if luogo == "sede":
        s.sede_rif_id = None
        return
    from . import console
    principali = sedi_principali(esclusa=s)
    rif = next((x for x in principali if x.id == request.form.get("sede_rif", type=int)), None)
    vicina = next((x for x in principali if console.stesso_posto(s, x)), None)
    if rif is None:
        rif = vicina or next((x for x in principali if x.sede_legale), None)
    s.sede_rif_id = rif.id if rif else None
    if vicina is not None and rif is vicina:
        s.nome = vicina.nome


@bp.route("/sedi", methods=["GET", "POST"])
@ruolo_richiesto("admin")
def sedi():
    gruppo = request.values.get("gruppo") if request.values.get("gruppo") in GRUPPI_LUOGHI else "proprie"
    titolo, descrizione, tipi_gruppo = GRUPPI_LUOGHI[gruppo]
    if request.method == "POST":
        nuova = Sede(tipo=tipi_gruppo[0])
        try:
            _luogo_dal_modulo(nuova)
        except servizi.Vietato as e:
            flash(str(e), "errore")
            return render_template("admin/sedi.html", gruppo=gruppo, titolo=titolo, descrizione=descrizione,
                                   tipi={k: Sede.TIPI[k] for k in tipi_gruppo}, sezioni=_sezioni(gruppo),
                                   nuova=nuova, aperto=True, principali=sedi_principali(),
                                   partner_principali=partner_principali())
        db.session.add(nuova)
        db.session.commit()
        flash(f"{nuova.nome} aggiunto, con la sua posizione sulla mappa.", "ok")
        return redirect(url_for("admin.sedi", gruppo=gruppo))
    # 13/12/2026: "+ Aggiungi una sede secondaria" dalla scheda del partner apre il modulo già scelto
    rif = db.session.get(Sede, request.args.get("secondaria_di", type=int) or 0)
    nuova = Sede(tipo=rif.tipo, sede_rif_id=rif.id) if rif is not None and rif.esterna and gruppo == "esterne" else None
    return render_template("admin/sedi.html", gruppo=gruppo, titolo=titolo, descrizione=descrizione,
                           tipi={k: Sede.TIPI[k] for k in tipi_gruppo}, sezioni=_sezioni(gruppo), nuova=nuova,
                           aperto=nuova is not None, principali=sedi_principali(), partner_principali=partner_principali())


@bp.route("/destinazioni")
@ruolo_richiesto("admin")
def sedi_esterne():
    return redirect(url_for("admin.sedi", gruppo="esterne"))


def _sezioni(gruppo):
    tutte = [x for x in Sede.query.order_by(Sede.nome) if not x.eliminata]
    if gruppo == "proprie":
        return [("", [x for x in tutte if x.tipo == "propria"])]
    return [(t, [x for x in tutte if x.tipo in tipi]) for t, tipi in SEZIONI_ESTERNE]


@bp.route("/sedi/<int:sede_id>", methods=["GET", "POST"])
@ruolo_richiesto("admin")
def sede(sede_id):
    s = db.get_or_404(Sede, sede_id)
    gruppo = "proprie" if s.tipo == "propria" else "esterne"
    if request.method == "POST":
        try:
            _luogo_dal_modulo(s)
        except servizi.Vietato as e:
            db.session.rollback()
            flash(str(e), "errore")
            return redirect(url_for("admin.sede", sede_id=s.id))
        firma = servizi.firma_valida(request.form.get("firma"))
        if firma and s.tipo != "propria":
            s.firma = firma
        timbro = servizi.timbro_valido(request.form.get("timbro"))
        if timbro and s.tipo != "propria":
            s.timbro = timbro
        if s.tipo != "propria":
            try:
                s.email_ddt = _email_ddt()
            except servizi.Vietato as e:
                db.session.rollback()
                flash(str(e), "errore")
                return redirect(url_for("admin.sede", sede_id=s.id))
        db.session.commit()
        flash("Luogo aggiornato. I DDT già emessi restano con i dati di quando sono stati emessi.", "ok")
        return redirect(url_for("admin.sedi", gruppo="proprie" if s.tipo == "propria" else "esterne"))
    tipi = {k: Sede.TIPI[k] for k in GRUPPI_LUOGHI[gruppo][2]}
    return render_template("admin/sede.html", s=s, tipi=tipi, gruppo=gruppo, principali=sedi_principali(esclusa=s),
                           partner_principali=partner_principali(esclusa=s),
                           ddt_collegati=servizi.ddt_collegati(s) if s.tipo != "propria" else None)


@bp.route("/sedi/<int:sede_id>/elimina", methods=["POST"])
@ruolo_richiesto("admin")
def elimina_sede(sede_id):
    """Destinazione esterna (fornitore, cliente…) senza DDT collegati: l'amministratore la elimina."""
    s = db.get_or_404(Sede, sede_id)
    try:
        if s.tipo == "propria":
            raise servizi.Vietato("Le sedi della concessionaria non si eliminano: si disattivano.")
        if servizi.ddt_collegati(s):
            raise servizi.Vietato(f"{s.nome} ha DDT collegati: non si può eliminare, solo disattivare.")
        nome = s.nome
        servizi.elimina_fornitore(s, g.utente)
        db.session.commit()
    except servizi.Vietato as e:
        db.session.rollback()
        flash(str(e), "errore")
        return redirect(url_for("admin.sede", sede_id=sede_id))
    flash(f"{nome} eliminato, con i suoi account.", "ok")
    return redirect(url_for("admin.sedi", gruppo="esterne"))


def _email_ddt():
    """Email (facoltativa) a cui mandare la copia del DDT firmato."""
    email = (request.form.get("email_ddt") or "").strip().lower()[:200]
    if email and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[a-z]{2,}", email):
        raise servizi.Vietato(f"L'email per i DDT “{email}” non sembra valida.")
    return email


@bp.route("/vettori", methods=["GET", "POST"])
@ruolo_richiesto("admin")
def vettori():
    nuovo = None
    if request.method == "POST":
        nuovo = Vettore(nome=_testo("nome"))
        try:
            if not nuovo.nome:
                raise servizi.Vietato("Il nome del vettore è obbligatorio.")
            anagrafica.leggi_fiscali(nuovo)
            anagrafica.leggi_indirizzo(nuovo)
            nuovo.firma = servizi.firma_valida(request.form.get("firma"))
        except servizi.Vietato as e:
            flash(str(e), "errore")
        else:
            db.session.add(nuovo)
            db.session.commit()
            flash("Vettore aggiunto.", "ok")
            return redirect(url_for("admin.vettori"))
    servizi.vettore_proprio()
    db.session.commit()
    return render_template("admin/vettori.html", vettori=Vettore.query.order_by(Vettore.proprio.desc(), Vettore.nome).all(),
                           nuovo=nuovo)


@bp.route("/attiva/<tipo>/<int:oggetto_id>", methods=["POST"])
@ruolo_richiesto("admin")
def attiva(tipo, oggetto_id):
    """Attiva/disattiva sedi e vettori (non si cancellano: sono nei DDT emessi)."""
    modello, campo, pagina = {"sede": (Sede, "attiva", "admin.sedi"),
                              "vettore": (Vettore, "attivo", "admin.vettori")}[tipo]
    oggetto = db.get_or_404(modello, oggetto_id)
    setattr(oggetto, campo, not getattr(oggetto, campo))
    db.session.commit()
    if tipo == "sede":
        return redirect(url_for(pagina, gruppo="proprie" if oggetto.tipo == "propria" else "esterne"))
    return redirect(url_for(pagina))


@bp.route("/assistenza", methods=["GET", "POST"])
@ruolo_richiesto("admin")
def assistenza():
    """Il cliente decide se il gestore Getvingo può entrare per assistenza e vede ogni suo ingresso."""
    org = g.utente.organizzazione
    if request.method == "POST" and request.form.get("richiesta"):
        # 02/12/2026: risposta alla richiesta di accesso mandata dalla console Getvingo
        r = RichiestaAccesso.query.filter_by(id=request.form.get("richiesta", type=int), cliente_id=org.id).first_or_404()
        if g.utente.supporto:
            flash("La richiesta la approva solo un amministratore della concessionaria.", "errore")
        elif r.stato == "attesa" and request.form.get("risposta") == "approva":
            r.stato, r.decisa_at, r.decisa_da = "approvata", adesso(), g.utente.nome
            r.scade_at = adesso() + timedelta(hours=r.ore or 24)
            db.session.commit()
            flash(f"Accesso dell'assistenza Getvingo approvato fino a {r.scade_at:%d/%m alle %H:%M}.", "ok")
        elif r.stato == "attesa" and request.form.get("risposta") == "rifiuta":
            r.stato, r.decisa_at, r.decisa_da = "rifiutata", adesso(), g.utente.nome
            db.session.commit()
            flash("Richiesta rifiutata: l'assistenza Getvingo non entra.", "ok")
        elif r.stato == "approvata" and request.form.get("risposta") == "chiudi":
            r.stato, r.scade_at = "annullata", adesso()
            db.session.commit()
            flash("Accesso dell'assistenza chiuso.", "ok")
        return redirect(request.form.get("torna") or url_for("admin.assistenza"))
    if request.method == "POST":
        if g.utente.supporto:
            flash("Il consenso all'assistenza lo decide solo un amministratore della concessionaria.", "errore")
        else:
            org.assistenza_consentita = request.form.get("consenti") == "1"
            org.assistenza_cambiata_at = adesso()
            db.session.commit()
            flash("Assistenza Getvingo consentita: potrà entrare finché non la togli." if org.assistenza_consentita
                  else "Assistenza Getvingo non consentita: da ora non può entrare.", "ok")
        return redirect(url_for("admin.assistenza"))
    accessi_supporto = AccessoSupporto.query.order_by(AccessoSupporto.at.desc()).limit(100).all()
    richieste = RichiestaAccesso.query.filter_by(cliente_id=org.id).order_by(RichiestaAccesso.chiesta_at.desc()).limit(20).all()
    return render_template("admin/assistenza.html", org=org, accessi_supporto=accessi_supporto, richieste=richieste)


@bp.route("/utenti")
@ruolo_richiesto("admin")
def utenti():
    return redirect(url_for("admin.aziende"))


# ---------------------------------------------------------------- aziende = gruppi di utenti
# Ogni azienda ha i suoi dati e una sola firma, condivisi da tutti i suoi utenti:
# la concessionaria (admin, ufficio, autisti) e ogni fornitore esterno.

RUOLI_INTERNI = {k: Utente.RUOLI[k] for k in Utente.RUOLI_INTERNI}


def _ruoli_interni():
    """Le mansioni con il nome scelto per questa concessionaria (02/12/2026)."""
    org = g.utente.organizzazione
    attivi = funzioni.ruoli_attivi(org)
    # 12/12/2026 notte: anche le tipologie in più create da Getvingo per il dealer
    return {k: v["nome"] for k, v in funzioni.mansioni(org).items()
            if v["base"] in Utente.RUOLI_INTERNI and (attivi is None or v["base"] in attivi)}


def _nome_intero():
    """Nome e cognome dei moduli divisi (12/12/2026) uniti nel nome intero."""
    return " ".join(x for x in (_testo("nome"), _testo("cognome")) if x)


def _crea_utente(ruolo, sede_id=None):
    """Nuovo utente del gruppo. Senza password riceve l'invito per sceglierla da sé (consigliato):
    ritorna la pagina con l'esito dell'invito; altrimenti None (si torna al gruppo)."""
    email = _testo("email").lower()
    password = request.form.get("password", "")
    if not (_testo("nome") and email):
        flash("Nome ed email sono obbligatori.", "errore")
        return None
    problema = accessi.controlla_password(password, email=email, nome=_nome_intero()) if password else None
    if problema:
        flash(problema + " Oppure lasciala vuota e mandiamo l'invito.", "errore")
        return None
    if Utente.query.filter_by(email=email).execution_options(tutte_le_organizzazioni=True).first():
        flash("Email già registrata.", "errore")
        return None
    pieno = funzioni.controlla_posti(g.utente.organizzazione, ruolo)  # 02/12/2026: account per mansione da contratto
    if pieno:
        flash(pieno, "errore")
        return None
    chiave, ruolo = ruolo, funzioni.base_di(ruolo, g.utente.organizzazione) or ruolo
    if password:
        u = Utente(email=email, ruolo=ruolo, sede_id=sede_id)
        u.imposta_nome(_testo("nome"), request.form.get("cognome"))
        funzioni.applica_tipologia(u, chiave, g.utente.organizzazione)
        u.imposta_password(password)
        db.session.add(u)
        db.session.commit()
        flash(f"{u.nome} aggiunto: comunicagli tu la password, potrà cambiarla dal suo menu.", "ok")
        return None
    u = accessi.nuovo_utente_invitato(_nome_intero(), email, ruolo, sede_id)
    u.imposta_nome(_testo("nome"), request.form.get("cognome"))
    funzioni.applica_tipologia(u, chiave, g.utente.organizzazione)
    u.invito_in_attesa = True
    db.session.commit()
    return _esito_link(u, "invito")


def _inviti_link(sede_id=None):
    """22/12/2026: link d'invito ancora validi del gruppo (concessionaria se sede_id è None, altrimenti quel partner)."""
    q = InvitoLink.query.filter(InvitoLink.usato_at.is_(None), InvitoLink.annullato_at.is_(None),
                                InvitoLink.scade_at > adesso())
    q = q.filter(InvitoLink.sede_id == sede_id) if sede_id else q.filter(InvitoLink.sede_id.is_(None))
    return q.order_by(InvitoLink.creato_at.desc()).all()


def _azione_invito_link(ruolo, sede_id=None):
    """Crea o annulla un link d'invito dal gruppo. Ritorna la pagina col link appena creato, oppure None."""
    org = g.utente.organizzazione
    if request.form.get("azione") == "annulla_link":
        inv = InvitoLink.query.filter_by(id=request.form.get("invito_id", type=int), sede_id=sede_id).first()
        if inv and inv.valido:
            inv.annullato_at = adesso()
            db.session.commit()
            flash("Link d'invito annullato: non si può più usare.", "ok")
        return None
    pieno = funzioni.controlla_posti(org, ruolo)
    if pieno:
        flash(pieno, "errore")
        return None
    inv = accessi.crea_invito_link(org, ruolo, sede_id, _testo("nota"), g.utente.nome)
    db.session.commit()
    torna = url_for("admin.gruppo_fornitore", sede_id=sede_id) if sede_id else url_for("admin.gruppo_concessionaria")
    return render_template("admin/invito_link.html", inv=inv, link=accessi.link_invito(inv), torna=torna,
                           giorni=accessi.GIORNI_INVITO_LINK)


def _esito_link(u, scopo):
    """Manda il link (invito o nuova password) e mostra cosa è successo, con il link da copiare
    se l'email non è partita o non è configurata."""
    errore = None
    if scopo == "invito":
        link, inviata, errore = accessi.invia_invito(u, invitato_da=g.utente.nome)
    else:
        link, inviata = accessi.crea_link(u, "recupero"), False
        if posta.configurata():
            try:
                accessi.invia_recupero(u)
                inviata = True
            except posta.ErrorePosta as e:
                errore = str(e)
    torna = url_for("admin.gruppo_fornitore", sede_id=u.sede_id) if u.ruolo == "fornitore" and u.sede_id \
        else url_for("admin.gruppo_concessionaria")
    return render_template("admin/invito.html", u=u, scopo=scopo, link=link, inviata=inviata, errore=errore,
                           torna=torna, durata_ore=accessi.DURATA[scopo] // 3600)


@bp.route("/aziende")
@ruolo_richiesto("admin")
def aziende():
    fornitori = [s for s in Sede.query.order_by(Sede.nome) if s.esterna and not s.eliminata]
    return render_template("admin/aziende.html", azienda=Azienda.query.first(), fornitori=fornitori,
                           interni=[u for u in Utente.query.all() if u.interno and not u.supporto and not u.eliminato])


@bp.route("/aziende/concessionaria", methods=["GET", "POST"])
@ruolo_richiesto("admin")
def gruppo_concessionaria():
    a = Azienda.query.first() or Azienda(ragione_sociale="")
    if request.method == "POST":
        if request.form.get("azione") == "utente":
            ruolo = request.form.get("ruolo") if request.form.get("ruolo") in _ruoli_interni() else "backoffice"
            esito = _crea_utente(ruolo)
            if esito is not None:
                return esito
        elif request.form.get("azione") in ("invito_link", "annulla_link"):
            ruolo = request.form.get("ruolo") if request.form.get("ruolo") in _ruoli_interni() else "backoffice"
            esito = _azione_invito_link(ruolo)
            if esito is not None:
                return esito
        else:
            a.ragione_sociale, a.indirizzo, a.piva = _testo("ragione_sociale"), _testo("indirizzo"), _testo("piva")
            firma = servizi.firma_valida(request.form.get("firma"))
            if firma:
                a.firma = firma
            timbro = servizi.timbro_valido(request.form.get("timbro"))
            if timbro:
                a.timbro = timbro
            db.session.add(a)
            db.session.commit()
            flash("Dati e firma della concessionaria salvati: valgono per tutti i suoi utenti.", "ok")
        return redirect(url_for("admin.gruppo_concessionaria"))
    utenti = sorted((u for u in Utente.query.all() if u.interno and not u.eliminato), key=lambda u: (u.supporto, u.nome))
    return render_template("admin/gruppo.html", tipo="concessionaria", nome=a.ragione_sociale or "Concessionaria",
                           dati=a, utenti=utenti, ruoli=_ruoli_interni(), inviti=_inviti_link())


@bp.route("/aziende/fornitore/<int:sede_id>", methods=["GET", "POST"])
@ruolo_richiesto("admin")
def gruppo_fornitore(sede_id):
    sede = db.get_or_404(Sede, sede_id)
    if not sede.esterna:
        return redirect(url_for("admin.gruppo_concessionaria"))
    if request.method == "POST" and request.form.get("azione") == "elimina_fornitore":
        nome = sede.nome
        try:
            del_tutto = servizi.elimina_fornitore(sede, g.utente)
            db.session.commit()
        except servizi.Vietato as e:
            db.session.rollback()
            flash(str(e), "errore")
            return redirect(url_for("admin.gruppo_fornitore", sede_id=sede.id))
        flash(f"{nome} eliminato con i suoi account." + ("" if del_tutto else
              " Resta solo sui DDT già emessi."), "ok")
        return redirect(url_for("admin.aziende"))
    if request.method == "POST":
        if request.form.get("azione") == "utente":
            esito = _crea_utente("fornitore", sede.id)
            if esito is not None:
                return esito
        elif request.form.get("azione") in ("invito_link", "annulla_link"):
            esito = _azione_invito_link("fornitore", sede.id)
            if esito is not None:
                return esito
        else:
            try:
                sede.nome = _testo("ragione_sociale") or sede.nome
                anagrafica.leggi_fiscali(sede)
                anagrafica.leggi_indirizzo(sede)
            except servizi.Vietato as e:
                db.session.rollback()
                flash(str(e), "errore")
                return redirect(url_for("admin.gruppo_fornitore", sede_id=sede.id))
            firma = servizi.firma_valida(request.form.get("firma"))
            if firma:
                sede.firma = firma
            timbro = servizi.timbro_valido(request.form.get("timbro"))
            if timbro:
                sede.timbro = timbro
            db.session.commit()
            flash(f"Dati e firma di {sede.nome} salvati: valgono per tutti i suoi utenti.", "ok")
        return redirect(url_for("admin.gruppo_fornitore", sede_id=sede.id))
    return render_template("admin/gruppo.html", tipo="fornitore", nome=sede.nome, dati=sede,
                           utenti=sorted((u for u in sede.utenti if not u.eliminato), key=lambda u: u.nome),
                           ruoli={"fornitore": funzioni.nome_ruolo("fornitore")}, inviti=_inviti_link(sede.id))


@bp.route("/utenti/<int:utente_id>", methods=["GET", "POST"])
@ruolo_richiesto("admin")
def utente(utente_id):
    u = db.get_or_404(Utente, utente_id)
    if u.eliminato:
        return redirect(url_for("admin.aziende"))
    if u.supporto:  # l'accesso del gestore Getvingo non si modifica né si usa dalla concessionaria
        flash("“Supporto Getvingo” è l'accesso del gestore della piattaforma: non si modifica da qui.", "errore")
        return redirect(url_for("admin.gruppo_concessionaria"))
    torna = url_for("admin.gruppo_fornitore", sede_id=u.sede_id) if u.ruolo == "fornitore" and u.sede_id \
        else url_for("admin.gruppo_concessionaria")
    if request.method == "POST" and request.form.get("azione") == "genera_password":
        if u.id == g.utente.id or not u.attivo:
            flash("Per il tuo account usa Cambia password; un account disattivato va prima riattivato.", "errore")
            return redirect(url_for("admin.utente", utente_id=u.id))
        nuova = accessi.password_generata()  # leggibile a voce e con le regole di sicurezza (22/12/2026)
        u.imposta_password(nuova)
        u.invito_in_attesa = False
        db.session.commit()  # gli altri dispositivi di quell'account si scollegano (impronta cambiata)
        return render_template("admin/password_generata.html", u=u, password=nuova, torna=torna)
    if request.method == "POST" and request.form.get("azione") == "elimina":
        nome = u.nome
        try:
            del_tutto = servizi.elimina_utente(u, g.utente)
            db.session.commit()
        except servizi.Vietato as e:
            db.session.rollback()
            flash(str(e), "errore")
            return redirect(url_for("admin.utente", utente_id=u.id))
        flash(f"Account di {nome} eliminato." + ("" if del_tutto else
              " Il nome resta sui DDT e nella cronologia già registrati; l'email torna libera."), "ok")
        return redirect(torna)
    if request.method == "POST" and request.form.get("azione") == "sposta":
        org = g.utente.organizzazione
        gruppo = request.form.get("gruppo", "")
        sede = next((s for s in Sede.query.order_by(Sede.nome) if s.esterna and f"p{s.id}" == gruppo), None)
        try:
            if u.id == g.utente.id:
                raise servizi.Vietato("Il tuo account non lo sposti da qui.")
            if gruppo != "dealer" and sede is None:
                raise servizi.Vietato("Scegli dove spostare l'account.")
            testo = servizi.sposta_account(u, org, sede, request.form.get("tipologia", ""))
            db.session.commit()
        except servizi.Vietato as e:
            db.session.rollback()
            flash(str(e), "errore")
            return redirect(url_for("admin.utente", utente_id=u.id) + "#sposta")
        flash(f"{u.nome}: {testo}.", "ok")
        return redirect(url_for("admin.utente", utente_id=u.id))
    if request.method == "POST" and request.form.get("azione") == "link":
        if not u.attivo:
            flash("L'account è disattivato: riattivalo prima di mandare il link.", "errore")
            return redirect(url_for("admin.utente", utente_id=u.id))
        return _esito_link(u, "invito" if u.invito_in_attesa else "recupero")
    if request.method == "POST":
        email = _testo("email").lower()
        if not _testo("nome") or not email:
            flash("Nome ed email sono obbligatori.", "errore")
        elif Utente.query.filter(Utente.email == email, Utente.id != u.id) \
                .execution_options(tutte_le_organizzazioni=True).first():
            flash("Email già usata da un altro utente.", "errore")
        elif request.form.get("password") and accessi.controlla_password(request.form["password"], email=email,
                                                                         nome=_testo("nome") + " " + _testo("cognome")):
            flash(accessi.controlla_password(request.form["password"], email=email,
                                             nome=_testo("nome") + " " + _testo("cognome")), "errore")
        else:
            u.email = email
            u.imposta_nome(_testo("nome"), request.form.get("cognome"))
            nuovo_ruolo = request.form.get("ruolo")
            scelte = _ruoli_interni()
            pieno = (funzioni.controlla_posti(g.utente.organizzazione, nuovo_ruolo, escluso_id=u.id)
                     if nuovo_ruolo in scelte and nuovo_ruolo != u.tipo else None)
            if pieno:
                flash(pieno, "errore")
            elif u.ruolo != "fornitore" and nuovo_ruolo in scelte and u.id != g.utente.id:
                funzioni.applica_tipologia(u, nuovo_ruolo, g.utente.organizzazione)
            if u.ruolo == "fornitore" and request.form.get("sede_id", type=int):
                nuova = db.session.get(Sede, request.form.get("sede_id", type=int))
                if nuova is not None and nuova.esterna:
                    u.sede = nuova
            if u.id != g.utente.id:
                u.attivo = request.form.get("attivo") == "1"
            if request.form.get("password"):
                u.imposta_password(request.form["password"])
                u.invito_in_attesa = False
            db.session.commit()
            flash("Utente aggiornato.", "ok")
            return redirect(torna)
    mm = funzioni.mansioni(g.utente.organizzazione)
    return render_template("admin/utente.html", u=u, ruoli=_ruoli_interni(), torna=torna, posta_attiva=posta.configurata(),
                           fornitori=[s for s in Sede.query.order_by(Sede.nome) if s.esterna],
                           tipi_partner={k: v["nome"] for k, v in mm.items() if v["base"] == "fornitore"})


@bp.route("/vettori/<int:vettore_id>", methods=["GET", "POST"])
@ruolo_richiesto("admin")
def vettore(vettore_id):
    vt = db.get_or_404(Vettore, vettore_id)
    if vt.proprio:  # segue i Dati aziendali: si cambia da lì
        return redirect(url_for("admin.azienda"))
    if request.method == "POST":
        try:
            if not _testo("nome"):
                raise servizi.Vietato("Il nome è obbligatorio.")
            vt.nome = _testo("nome")
            anagrafica.leggi_fiscali(vt)
            anagrafica.leggi_indirizzo(vt)
            vt.firma = servizi.firma_valida(request.form.get("firma")) or vt.firma
        except servizi.Vietato as e:
            db.session.rollback()
            flash(str(e), "errore")
            return redirect(url_for("admin.vettore", vettore_id=vt.id))
        vt.attivo = request.form.get("attivo") == "1"
        db.session.commit()
        flash("Vettore aggiornato. I DDT già emessi restano con i dati di quando sono stati emessi.", "ok")
        return redirect(url_for("admin.vettori"))
    return render_template("admin/vettore.html", vt=vt)


def _base_adesivi():
    """Indirizzo del portale da scrivere sugli adesivi (sempre HTTPS fuori dal computer locale)."""
    host = request.host.split(":")[0]
    locale = host in ("127.0.0.1", "localhost") or host.startswith(("192.168.", "10."))
    # 24/11/2026: online sempre l'indirizzo ufficiale (getvingo.com), anche aprendo da getvingo.onrender.com.
    # 09/12/2026: BASE_URL non vale più qui (su Render è sempre getvingo.onrender.com e passava davanti al sito)
    base = (request.url_root if locale else current_app.config["SITO_URL"]).rstrip("/")
    if not locale and base.startswith("http://"):
        base = "https://" + base[len("http://"):]
    return base, locale


@bp.route("/tag")
@ruolo_richiesto("admin")
def tag():
    """Adesivi NFC (21/11/2026): registro di ogni adesivo della concessionaria (come è nato, chi l'ha registrato,
    primo abbinamento, dove si trova). 09/12/2026: un solo modo di preparare gli adesivi, Scrivi adesivi da Android."""
    base, locale = _base_adesivi()  # sugli adesivi serve sempre HTTPS (il GPS del browser funziona solo così)
    tutti = Tag.query.all()
    tutti.sort(key=lambda t: (len(t.codice), t.codice), reverse=True)
    def vista_di(t):
        if t.trasferito_at:
            return "trasferiti"
        if t.sostituito_da:  # 24/12/2026 sera: codice digitale sostituito da un'etichetta stampata
            return "sostituiti"
        if t.origine == "stampato" and not t.veicolo_id and t.mai_usato:
            return "etichette"
        if t.veicolo_id:
            return "auto"
        if t.ultimo_veicolo_id:
            return "consegnate"
        # 14/12/2026 (caso AUTOS-0005): abbinato una volta ma la sua auto non c'è più = auto eliminata. Prima si
        # leggeva "Su un'auto consegnata" e non si capiva dove fosse finita
        return "eliminate" if t.primo_abbinamento_at else "liberi"
    conta = Counter(vista_di(t) for t in tutti)
    vista = request.args.get("vista", "")
    righe = [t for t in tutti if not vista or vista_di(t) == vista]
    ultime = {t.id: db.session.get(Veicolo, t.ultimo_veicolo_id) for t in righe if t.ultimo_veicolo_id and not t.veicolo_id}
    # auto eliminata: se lo stesso telaio è stato ricaricato con un altro adesivo, si porta lì
    rifatte = {t.id: Veicolo.query.filter_by(vin=t.primo_vin).first() for t in righe
               if vista_di(t) == "eliminate" and t.primo_vin}
    return render_template("admin/tag.html", base=base, link_locale=locale and not current_app.config["BASE_URL"],
                           righe=righe, conta=conta, totale=len(tutti), vista=vista, vista_di=vista_di, ultime=ultime, rifatte=rifatte,
                           sigla=g.utente.organizzazione.sigla)


@bp.route("/adesivi/scrivi")
@ruolo_richiesto("admin")
def scrivi_adesivi():
    """Scrivi gli adesivi dal telefono (25/11/2026, richiesta dell'utente: TagWriter con UID mirror funzionava male).
    Da Android con Chrome (Web NFC) il telefono legge il numero di serie del chip e ci scrive il link unico
    già completo (<sito>/t?uid=<numero di serie>): niente UID mirror, nessun link da caricare a mano,
    vanno bene tutti gli adesivi NFC scrivibili. Scritti così funzionano poi da ogni telefono, iPhone compresi."""
    base, locale = _base_adesivi()
    recenti = (Tag.query.filter_by(origine="scritto").order_by(Tag.preparato_at.desc()).limit(10).all())
    return render_template("admin/scrivi_adesivi.html", base=base, link_locale=locale and not current_app.config["BASE_URL"],
                           recenti=recenti)


@bp.route("/adesivi/iphone", methods=["GET", "POST"])
@ruolo_richiesto("admin")
def adesivi_iphone():
    """09/12/2026, codifica definitiva (scelta dell'utente): non si generano più link /t/<codice> da scrivere con
    un'app su iPhone. Gli adesivi già scritti così restano validi; la pagina porta al registro."""
    flash("Gli adesivi si preparano solo da un telefono Android con Chrome: Scrivi adesivi.", "ok")
    return redirect(url_for("admin.tag"))


@bp.route("/adesivi/registra", methods=["POST"])
@ruolo_richiesto("admin")
def registra_adesivo():
    """Dopo la scrittura dal telefono: l'adesivo entra nel registro col prossimo codice (SIGLA-000N).
    Un numero di serie già registrato da questa concessionaria tiene il suo codice."""
    from .routes import pulisci_uid
    uid = pulisci_uid(request.form.get("uid"))
    if not uid:
        return {"errore": "Numero di serie non valido."}, 400
    tag = Tag.query.filter_by(uid=uid).execution_options(tutte_le_organizzazioni=True).first()
    if tag is not None and tag.org_id != g.org_id:
        return {"errore": "Questo adesivo è registrato da un'altra concessionaria."}, 409
    nuovo = tag is None
    if nuovo:
        try:
            tag = servizi.primo_adesivo_libero(uid, "scritto", g.utente)
        except servizi.Vietato as e:
            return {"errore": str(e)}, 409
        try:
            db.session.commit()
        except IntegrityError:  # stesso adesivo registrato nello stesso istante
            db.session.rollback()
            tag, nuovo = Tag.query.filter_by(uid=uid).first_or_404(), False
    return {"codice": tag.codice, "nuovo": nuovo, "uid": uid,
            "stato": "su un'auto" if tag.veicolo_id else ("già usato" if not tag.mai_usato else "libero")}


@bp.route("/uniforma", methods=["GET", "POST"])
@ruolo_richiesto("admin")
def uniforma_auto():
    """Correzione una tantum delle auto già presenti con le regole di scrittura (uniforma.py):
    prima l'elenco di cosa cambierebbe, poi si applica con un pulsante."""
    if request.method == "POST":
        n = uniforma.applica()
        db.session.commit()
        flash(f"{n} {'correzione applicata' if n == 1 else 'correzioni applicate'}: le auto ora sono scritte tutte "
              "allo stesso modo." if n else "Niente da correggere.", "ok")
        return redirect(url_for("admin.uniforma_auto"))
    return render_template("admin/uniforma.html", elenco=uniforma.proposte())


@bp.route("/componenti")
@ruolo_richiesto("admin")
def componenti():
    """14/12/2026, rifacimento Liquid Glass fase 1: catalogo dei componenti del design system (token, vetro, pulsanti,
    campi, interruttori, segmentati, elenchi, badge, avvisi, stati vuoti, notifiche, fogli) per controllarli a colpo
    d'occhio in chiaro e in scuro. Solo amministratore; nessun dato, nessuna azione vera."""
    return render_template("admin/componenti.html")


@bp.route("/catalogo", methods=["GET", "POST"])
@ruolo_richiesto("admin")
def catalogo():
    """Catalogo delle vetture (15/11/2026): file CSV o Excel con marca, modello e versione scritti come li vuole
    la concessionaria. Ogni caricamento sostituisce il precedente. È la base per correggere i dati delle auto
    al salvataggio e per le opzioni proposte quando si carica un'auto (uniforma.da_catalogo / opzioni_catalogo)."""
    if request.method == "POST":
        if request.form.get("azione") == "svuota":
            n = CatalogoAuto.query.delete()
            db.session.commit()
            uniforma.svuota_cache_catalogo()
            flash(f"Catalogo svuotato ({n} voci tolte)." if n else "Il catalogo era già vuoto.", "ok")
            return redirect(url_for("admin.catalogo"))
        file = request.files.get("file")
        if not file or not file.filename:
            flash("Scegli un file CSV o Excel (.xlsx o .xls).", "errore")
            return redirect(url_for("admin.catalogo"))
        try:
            voci, scartate = uniforma.leggi_file_catalogo(file.filename, file.read())
        except Exception:
            current_app.logger.exception("catalogo: file non leggibile")
            voci, scartate = [], []
        if not voci:
            flash("Nel file non ho trovato voci con marca e modello: controlla le colonne (marca, modello, versione).",
                  "errore")
            return redirect(url_for("admin.catalogo"))
        CatalogoAuto.query.delete()
        db.session.add_all(CatalogoAuto(marca=m, modello=mo, versione=ve) for m, mo, ve in voci)
        db.session.commit()
        uniforma.svuota_cache_catalogo()
        c = uniforma.catalogo()
        flash(f"Catalogo caricato: {len(c['marche'])} marche, {sum(len(x) for x in c['modelli'].values())} modelli, "
              f"{sum(len(x) for x in c['versioni'].values())} versioni.", "ok")
        if scartate:
            flash(f"Righe senza marca o modello, saltate: {', '.join(map(str, scartate[:30]))}"
                  f"{'…' if len(scartate) > 30 else ''}", "errore")
        return redirect(url_for("admin.catalogo"))
    voci = CatalogoAuto.query.order_by(CatalogoAuto.id).all()
    if request.args.get("scarica"):
        out = io.StringIO()
        w = csv.writer(out, delimiter=";")
        w.writerow(["marca", "modello", "versione"])
        w.writerows((v.marca, v.modello, v.versione or "") for v in voci)
        return current_app.response_class("\ufeff" + out.getvalue(), mimetype="text/csv", headers={
            "Content-Disposition": "attachment; filename=catalogo-vetture.csv"})
    albero = {}
    for v in voci:
        albero.setdefault(v.marca, {}).setdefault(v.modello, [])
        if v.versione:
            albero[v.marca][v.modello].append(v.versione)
    n_correzioni = sum(1 for _, campo, *_ in uniforma.proposte() if campo != "colore") if voci else 0
    from . import marchi
    loghi = {}
    marche_loghi = list(albero) or sorted({v.marca.strip() for v in Veicolo.query.with_entities(Veicolo.marca)
                                           if v.marca and v.marca.strip()}, key=str.lower)
    for marca in marche_loghi:
        fonte, indirizzo = marchi.trova(marca)
        loghi[marca] = {"url": indirizzo, "fonte": fonte, "ufficiale": fonte in ("caricato", "sito"),
                        "nome_fonte": marchi.NOMI_FONTE.get(fonte, "Nessun logo · si vedono le iniziali")}
    return render_template("admin/catalogo.html", albero=albero, n_voci=len(voci), n_correzioni=n_correzioni,
                           loghi=loghi)


@bp.route("/catalogo/loghi", methods=["POST"])
@ruolo_richiesto("admin")
def catalogo_loghi():
    """Loghi aggiornati di più marche insieme: ogni file va alla marca del suo nome (volkswagen.svg → Volkswagen),
    cercata tra le marche del catalogo e quelle in stock, senza badare a maiuscole, spazi e trattini."""
    import os
    from . import marchi
    marche = {uniforma.chiave(m): m for m in uniforma.catalogo()["marche"].values()}
    for v in Veicolo.query.with_entities(Veicolo.marca).distinct():
        if v.marca and v.marca.strip():
            marche.setdefault(uniforma.chiave(v.marca), v.marca.strip())
    caricati, senza_marca, errori = [], [], []
    for file in request.files.getlist("loghi"):
        if not file or not file.filename:
            continue
        nome = os.path.splitext(os.path.basename(file.filename))[0]
        k = uniforma.chiave(re.sub(r"(?i)[-_ ]*(logo|marchio|brand)[-_ ]*", " ", nome))
        marca = marche.get(k) or marche.get(uniforma.chiave(nome)) or uniforma.da_catalogo("marca", nome)
        if not marca and uniforma.MARCHE.get(nome.lower().replace("_", " ").replace("-", " ")):
            marca = uniforma.MARCHE[nome.lower().replace("_", " ").replace("-", " ")]
        if not marca:
            senza_marca.append(file.filename)
            continue
        try:
            marchi.salva_ufficiale(marca, file.read(), file.filename)
            caricati.append(marca)
        except ValueError as e:
            errori.append(f"{file.filename}: {e}")
    if caricati:
        flash(f"Loghi caricati: {', '.join(caricati)}.", "ok")
    if senza_marca:
        flash("Non ho capito la marca di: " + ", ".join(senza_marca) + ". Chiama il file col nome della marca "
              "(es. volkswagen.svg) o caricalo dal pulsante accanto alla marca.", "errore")
    for e in errori:
        flash(e, "errore")
    if not (caricati or senza_marca or errori):
        flash("Scegli uno o più file di logo.", "errore")
    return redirect(url_for("admin.catalogo") + "#loghi")


@bp.route("/import", methods=["GET", "POST"])
@ruolo_richiesto("admin")
def importa():
    """Import veicoli da export CSV del gestionale (primo passo di integrazione DMS).
    Colonne: vin, marca, modello, colore (separatore ; o ,)."""
    if request.method == "POST":
        file = request.files.get("file")
        if not file or not file.filename:
            flash("Seleziona un file CSV o Excel.", "errore")
            return redirect(url_for("admin.importa"))
        try:  # 23/12/2026: anche Excel (.xlsx, .xls), non solo CSV
            tabella = [r for r in uniforma.righe_foglio(file.filename, file.read()) if any((x or "").strip() for x in r)]
        except Exception:  # noqa: BLE001
            current_app.logger.exception("import: file non leggibile")
            tabella = []
        if not tabella:
            flash("Non riesco a leggere il file: usa un CSV o un Excel (.xlsx, .xls) con le colonne vin, marca, modello.", "errore")
            return redirect(url_for("admin.importa"))
        testa = tabella[0]
        righe = [dict(zip(testa, r)) for r in tabella[1:]]
        nuovi = aggiornati = 0
        scartati = []
        for n, riga in enumerate(righe, start=2):
            riga = {(k or "").strip().lower(): (v or "").strip() for k, v in riga.items()}
            vin = vin_mod.normalizza(riga.get("vin") or riga.get("telaio"))
            if not vin_mod.valido(vin):
                scartati.append(n)
                continue
            veicolo = Veicolo.query.filter_by(vin=vin).first()
            nuovo = veicolo is None
            if veicolo is None:
                veicolo = Veicolo(vin=vin)
                db.session.add(veicolo)
                nuovi += 1
            else:
                aggiornati += 1
            for campo in ("marca", "modello", "versione", "colore"):
                if riga.get(campo):
                    setattr(veicolo, campo, riga[campo])
            alim = (riga.get("alimentazione") or riga.get("carburante") or "").strip().lower()
            for a in Veicolo.ALIMENTAZIONI:  # colonna facoltativa, scritta come si vuole: "benzina", "ELETTRICA"
                if alim == a.lower():
                    veicolo.alimentazione = a
            vin_mod.completa(veicolo, tipologia=nuovo and not (riga.get("tipologia") or riga.get("tipo")))  # dal VIN ciò che manca
            uniforma.auto(veicolo)
            cond = (riga.get("condizione") or riga.get("nuovo/usato") or riga.get("stato") or "").strip().lower()
            if cond in ("nuovo", "nuova", "n"):
                veicolo.condizione = "nuovo"
            elif cond in ("usato", "usata", "u"):
                veicolo.condizione = "usato"
            elif cond in ("importato", "importata", "import", "i"):
                veicolo.condizione = "importato"
            km = "".join(ch for ch in (riga.get("km") or riga.get("chilometri") or "") if ch.isdigit())
            if km and int(km) <= Veicolo.KM_MASSIMI:  # 23/11/2026: colonna facoltativa dei km
                veicolo.km = int(km)
            tipo = (riga.get("tipologia") or riga.get("tipo") or "").lower()
            if tipo.startswith("comm") or tipo in ("n1", "furgone", "veicolo commerciale"):
                veicolo.tipologia = "commerciale"
            elif tipo:
                veicolo.tipologia = "vettura"
        db.session.commit()
        from . import marchi
        for marca in {r.marca for r in Veicolo.query.with_entities(Veicolo.marca).distinct() if r.marca}:
            marchi.assicura(marca)  # loghi delle marche nuove
        flash(f"Import completato: {nuovi} nuovi, {aggiornati} aggiornati.", "ok")
        if scartati:
            flash(f"Righe con VIN non valido, saltate: {', '.join(map(str, scartati[:30]))}", "errore")
        return redirect(url_for("admin.importa"))
    return render_template("admin/import.html")


def email_di_prova(ruolo, org_id):
    return f"vedi-{ruolo}-{org_id}@prova.getvingo.invalid"


def utente_di_prova(ruolo):
    """L'utenza di prova di una mansione nella concessionaria attiva (g.org_id): una sola per mansione, creata la
    prima volta, "(prova)", senza password nota. La usano "Vedi il portale come…" di Gestione e, dal 23/12/2026,
    le due demo di Getvingo dalla console (piattaforma.prova_come), anche per l'amministratore."""
    import secrets
    from .models import Sede
    email = email_di_prova(ruolo, g.org_id)
    u = Utente.query.filter_by(email=email).first()
    if u is None:
        sede = None
        if ruolo == "fornitore":  # il partner lavora per un fornitore: il primo che c'è, o uno di prova
            sede = next((s for s in Sede.query.filter_by(attiva=True).order_by(Sede.id) if s.esterna), None)
            if sede is None:
                sede = Sede(nome="Carrozzeria (prova)", tipo="carrozzeria", indirizzo="Via di prova", comune="Treviso",
                            provincia="TV", piva="00000000000", codice_fiscale="00000000000", lat=45.70, lon=12.21)
                db.session.add(sede)
        u = Utente(nome=f"{Utente.RUOLI[ruolo]} (prova)", email=email, ruolo=ruolo, sede=sede)
        u.imposta_password(secrets.token_urlsafe(32))
        db.session.add(u)
        db.session.flush()
    elif not u.attivo:
        u.attivo = True
    return u


@bp.route("/vedi-come/<ruolo>", methods=["POST"])
@ruolo_richiesto("admin")
def vedi_come(ruolo):
    """Vedi il portale come una mansione (22/11/2026): entra con un utente di prova di quella mansione (creato la
    prima volta, "(prova)", senza password nota); la barra in alto riporta all'amministratore."""
    from flask import session
    if ruolo not in Utente.RUOLI or ruolo == "admin":
        abort(404)
    u = utente_di_prova(ruolo)
    db.session.commit()
    admin = g.utente
    session.clear()
    session.permanent = True
    session.update(uid=u.id, ph=u.password_hash[-16:], vedi_admin=admin.id, vedi_admin_ph=admin.password_hash[-16:])
    return redirect(url_for("main.home"))


@bp.route("/firme-facoltative", methods=["POST"])
@ruolo_richiesto("admin")
def firme_facoltative():
    """Interruttore per i test (22/11/2026): firme col dito e timbro e sigla del vettore non obbligatorie."""
    from .models import Organizzazione
    org = db.session.get(Organizzazione, g.org_id)
    org.firme_facoltative = request.form.get("attive") == "1"
    db.session.commit()
    flash("Firme facoltative ACCESE: si parte e si chiude anche senza firmare. Ricordati di spegnerle dopo i test."
          if org.firme_facoltative else "Firme di nuovo obbligatorie, come nell'uso reale.", "ok")
    return redirect(url_for("admin.indice") + "#test")


@bp.route("/prova", methods=["POST"])
@ruolo_richiesto("admin")
def carica_prova():
    """Carica vetture di prova (22/11/2026, prova.carica): la simulazione della demo nella concessionaria, senza
    cancellare niente. Si tolgono con "Svuota per un nuovo test"."""
    from . import prova
    try:
        n = prova.carica(g.utente)
        db.session.commit()
    except prova.GiaCaricate as e:
        db.session.rollback()
        flash(str(e), "errore")
        return redirect(url_for("admin.indice"))
    except servizi.Vietato as e:
        db.session.rollback()
        flash(f"Veicoli di prova non caricati: {e}", "errore")
        return redirect(url_for("admin.indice"))
    flash(f"Veicoli di prova caricati: {n} in carico in tutti gli stati, con DDT, lavorazioni, preparazioni, danni e "
          "consegne. Partner, luoghi e vettore di prova hanno \"(prova)\" nel nome. Le togli con Svuota per un nuovo test.", "ok")
    return redirect(url_for("main.home", mie=0))


@bp.route("/svuota", methods=["GET", "POST"])
@ruolo_richiesto("admin")
def svuota():
    """Svuota la concessionaria per ripartire con un test (22/11/2026, richiesta dell'utente; stesso lavoro di
    `flask svuota-stock`, getvingo/svuota.py): auto, DDT e adesivi via, copia di sicurezza in instance/.
    Si conferma scrivendo SVUOTA."""
    import os
    from . import svuota as svuota_mod
    if request.method == "POST":
        if _testo("conferma").upper() != "SVUOTA":
            flash("Niente cancellato: per confermare scrivi SVUOTA.", "errore")
            return redirect(url_for("admin.svuota"))
        cartella = os.path.join(current_app.instance_path, "svuotamenti")
        os.makedirs(cartella, exist_ok=True)
        svuota_mod.esporta(g.org_id, os.path.join(cartella, datetime.now().strftime(f"org{g.org_id}-%Y%m%d-%H%M%S.json")))
        tolte = svuota_mod.svuota(g.org_id)
        current_app.logger.warning("Svuotamento della concessionaria %s da %s: %s", g.org_id, g.utente.email, tolte)
        flash(f"Portale svuotato: tolte {tolte['veicolo']} auto, {tolte['ddt']} DDT e {tolte['tag']} adesivi. "
              "I DDT ripartono dal n. 1 e gli adesivi dal 0001.", "ok")
        return redirect(url_for("admin.indice"))
    return render_template("admin/svuota.html", n=svuota_mod.conta(g.org_id))
