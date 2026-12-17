"""17/12/2026, demo nuove idee (richiesta dell'utente con la proposta grafica "Nuova proposta qr code" v1 e v2):

- **Cornice VIN** accanto all'adesivo NFC: adesivo 160×70 sul parabrezza attorno alla targhetta del costruttore, con
  impronta del veicolo, VIN stampato, QR firmato (seriale + VIN con la chiave del server) e seriale.
  **Primo abbinamento** = foto con targhetta, VIN stampato, firma e seriale libero tutti a posto (manca qualcosa: non si
  chiude); **lettura veloce** = QR (o foto) di un adesivo già certificato. Ogni lettura salva ora, posizione e foto di
  prova e vale come un tocco: posizione dell'auto, Conta lo stock e poi gli stessi passi del tocco NFC.
  Contro le copie: firma con la chiave segreta, seriale unico (visto in due posti lontani = avviso), foto sempre salvata.
- **Scansione del DDT d'ingresso**: foto o PDF del DDT del trasportatore → l'assistente legge i telai → tabella da
  controllare → i veicoli nuovi entrano in stock nella sede scelta → si stampano subito le etichette.
- **Etichetta per le chiavi** (bindella 60×30): QR che apre la scheda corta del veicolo con dov'è e Trova l'auto.
  Si apre solo con l'accesso (scelta dell'utente: chiavi perse = nessun estraneo vede dov'è l'auto).

Stampa in PDF per stampanti di etichette (una per pagina, a misura) o su foglio A4 (`etichette.py`).
Le rotte stanno sul blueprint delle idee: valgono solo nella Demo nuove idee e con l'idea accesa.
"""
import base64
import hashlib
import hmac
import os
import io
import re
import secrets
import time
import uuid
from datetime import timedelta

from flask import (abort, current_app, flash, g, jsonify, redirect, render_template, request, send_file,
                   send_from_directory, session, url_for)

from . import ia, marchi, servizi, uniforma
from . import vin as vin_mod
from .idee import TAG_FASE, bp
from .models import CorniceVin, Evento, IngressoDdt, LetturaCornice, Sede, Veicolo, adesso, db

ALFABETO = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"  # niente 0/O, 1/I: si leggono a occhio senza dubbi
RE_SERIALE = re.compile(r"GV-[0-9A-Z]{4}-[0-9A-Z]{2}")
DUE_POSTI_M = 1000  # stesso seriale letto a più di 1 km…
DUE_POSTI_MIN = 30  # …entro mezz'ora: avviso di possibile copia
MAX_RIGHE_DDT = 60


# ---------------------------------------------------------------- firme, link e seriali

def _firma(testo, n):
    d = hmac.new(current_app.secret_key.encode() if isinstance(current_app.secret_key, str) else current_app.secret_key,
                 testo.encode(), hashlib.sha256).digest()
    return base64.b32encode(d).decode("ascii").rstrip("=")[:n]


def firma_cornice(c):
    return _firma(f"cornice|{c.seriale}|{c.vin}", 10)


def token_bindella(v):
    return f"{v.id}-{_firma(f'bindella|{v.id}|{v.vin}', 8)}"


def _base():
    from .admin import _base_adesivi
    return _base_adesivi()[0]


def link_cornice(c):
    return _base() + url_for("idee.cornice_link", seriale=c.seriale, f=firma_cornice(c))


def link_bindella(v):
    return _base() + url_for("idee.bindella", token=token_bindella(v))


def nuovo_seriale():
    for _ in range(50):
        s = "GV-" + "".join(secrets.choice(ALFABETO) for _ in range(4)) + "-" + "".join(secrets.choice(ALFABETO) for _ in range(2))
        if not CorniceVin.query.filter_by(seriale=s).execution_options(tutte_le_organizzazioni=True).first():
            return s
    raise RuntimeError("Nessun seriale libero")


def cornice_attiva(v):
    return (CorniceVin.query.filter(CorniceVin.veicolo_id == v.id, CorniceVin.stato != "annullata")
            .order_by(CorniceVin.id.desc()).first())


@bp.app_template_global("cornice_di")
def cornice_di(v):
    """La Cornice VIN del veicolo da mostrare al posto dell'adesivo NFC (solo nella demo nuove idee)."""
    from .console import idea
    return cornice_attiva(v) if v is not None and v.id and idea("cornice") else None


def crea_cornice(v):
    c = CorniceVin(seriale=nuovo_seriale(), veicolo_id=v.id, vin=v.vin, creata_da_id=g.utente.id)
    db.session.add(c)
    return c


def assicura_cornice(v):
    """La cornice da usare per il veicolo: quella attiva, o una nuova se il telaio è cambiato o non c'è."""
    c = cornice_attiva(v)
    if c is not None and c.vin != v.vin:  # telaio corretto dopo la stampa: la vecchia non vale più
        c.stato, c.annullata_at, c.annullata_motivo = "annullata", adesso(), "Telaio del veicolo corretto"
        c = None
    return c or crea_cornice(v)


def _ids(valore):
    return [int(x) for x in re.findall(r"\d+", valore or "")][:200]


# ---------------------------------------------------------------- registro delle cornici

@bp.route("/cornici")
def cornici():
    vista = request.args.get("vista", "da_applicare")
    base = CorniceVin.query.order_by(CorniceVin.id.desc())
    elenchi = {"da_applicare": base.filter(CorniceVin.stato == "stampata"),
               "certificate": base.filter(CorniceVin.stato == "certificata"),
               "avvisi": base.filter(CorniceVin.avvisi > 0),
               "annullate": base.filter(CorniceVin.stato == "annullata")}
    if vista not in elenchi:
        vista = "da_applicare"
    conti = {k: q.count() for k, q in elenchi.items()}
    con = {c.veicolo_id for c in CorniceVin.query.filter(CorniceVin.stato != "annullata")}
    senza = [v for v in Veicolo.query.filter(Veicolo.stato != "consegnato").order_by(Veicolo.creato_at.desc()).all()
             if v.id not in con]
    letture = LetturaCornice.query.order_by(LetturaCornice.id.desc()).limit(8).all()
    return render_template("idee/cornici.html", vista=vista, elenco=elenchi[vista].limit(200).all(), conti=conti,
                           senza=senza, letture=letture, STATI=CorniceVin.STATI)


@bp.route("/cornici/crea", methods=["POST"])
def cornici_crea():
    veicoli = Veicolo.query.filter(Veicolo.id.in_(_ids(",".join(request.form.getlist("v"))))).all()
    if not veicoli:
        flash("Scegli almeno un veicolo.", "errore")
        return redirect(url_for("idee.cornici"))
    for v in veicoli:
        assicura_cornice(v)
    db.session.commit()
    return redirect(url_for("idee.etichette", v=",".join(str(v.id) for v in veicoli)))


@bp.route("/cornici/<int:cornice_id>/annulla", methods=["POST"])
def cornice_annulla(cornice_id):
    """Adesivo rovinato o parabrezza nuovo: il vecchio seriale si annulla e se ne stampa uno nuovo (da riabbinare)."""
    c = CorniceVin.query.filter_by(id=cornice_id).first_or_404()
    if c.stato != "annullata":
        c.stato, c.annullata_at = "annullata", adesso()
        c.annullata_motivo = (request.form.get("motivo") or "Adesivo rovinato o parabrezza nuovo").strip()[:200]
    nuova = None
    if request.form.get("nuova") and c.veicolo and c.veicolo.stato != "consegnato":
        nuova = assicura_cornice(c.veicolo)
    db.session.commit()
    if nuova is not None:
        flash(f"Seriale {c.seriale} annullato. Stampa la nuova Cornice {nuova.seriale} e rifai il primo abbinamento.", "ok")
        return redirect(url_for("idee.etichette", v=c.veicolo_id))
    flash(f"Seriale {c.seriale} annullato: se qualcuno lo legge, Getvingo lo rifiuta.", "ok")
    return redirect(url_for("idee.cornici", vista="annullate"))


# ---------------------------------------------------------------- stampa

@bp.route("/etichette")
def etichette():
    veicoli = Veicolo.query.filter(Veicolo.id.in_(_ids(request.args.get("v")))).order_by(Veicolo.id).all()
    righe = [{"v": v, "c": cornice_attiva(v)} for v in veicoli]
    return render_template("idee/etichette.html", righe=righe, ids=",".join(str(v.id) for v in veicoli),
                           cosa=request.args.get("cosa", "entrambe"), formato=request.args.get("formato", "misura"),
                           token_bindella=token_bindella)


@bp.route("/etichette.pdf")
def etichette_pdf():
    from . import etichette as E
    cosa = request.args.get("cosa", "entrambe")
    formato = "a4" if request.args.get("formato") == "a4" else "misura"
    veicoli = Veicolo.query.filter(Veicolo.id.in_(_ids(request.args.get("v")))).order_by(Veicolo.id).all()
    if not veicoli:
        abort(404)
    cornici_pdf, bindelle = [], []
    for v in veicoli:
        c = None
        if cosa in ("cornice", "entrambe"):
            c = assicura_cornice(v)
            db.session.flush()
            c.stampata_at = c.stampata_at or adesso()
            cornici_pdf.append((c, v, link_cornice(c)))
        if cosa in ("bindella", "entrambe"):
            c = c or cornice_attiva(v)
            bindelle.append((v, link_bindella(v), c.seriale if c else ""))
    db.session.commit()
    buf = E.pdf(cornici_pdf, bindelle, formato)
    nome = f"etichette-{cosa}-{formato}-{adesso():%Y%m%d-%H%M}.pdf"
    return send_file(buf, mimetype="application/pdf", download_name=nome)


# ---------------------------------------------------------------- lettura della Cornice VIN

def _da_link(testo):
    """Seriale e firma dal link del QR (…/nuove-idee/cv/GV-XXXX-XX?f=…)."""
    from urllib.parse import parse_qs, urlparse
    m = re.search(r"/cv/(GV-[0-9A-Z]{4}-[0-9A-Z]{2})", testo or "", re.IGNORECASE)
    if not m:
        return "", ""
    firma = (parse_qs(urlparse(testo).query).get("f") or [""])[0]
    return m.group(1).upper(), firma.upper()


def veicolo_dal_qr(link):
    """Il veicolo di una Cornice VIN certificata dal link del suo QR, con la firma giusta: (veicolo, errore).
    Per il giro di Conta lo stock; una firma sbagliata conta come avviso sulla cornice."""
    seriale, firma = _da_link(link)
    c = CorniceVin.query.filter_by(seriale=seriale).first() if seriale else None
    if c is None:
        return None, "Cornice VIN non registrata da questo dealer."
    if not hmac.compare_digest(firma, firma_cornice(c)):
        c.avvisi += 1
        db.session.commit()
        return None, f"QR di {c.seriale} non valido: possibile copia."
    if c.stato == "annullata":
        return None, f"{c.seriale} è annullata: stampane una nuova."
    if c.stato != "certificata":
        return None, f"{c.seriale} non è ancora abbinata: fai prima il primo abbinamento con la foto."
    v = Veicolo.query.filter_by(id=c.veicolo_id).first()
    return (v, "") if v is not None else (None, "Veicolo non trovato.")


def _per_il_partner(c):
    """Il partner legge solo Cornici già certificate di veicoli che sono da lui o gli stanno arrivando."""
    if g.utente.interno:
        return True
    from .routes import _tocco_aggiorna_posizione
    return c is not None and c.stato == "certificata" and c.veicolo is not None and _tocco_aggiorna_posizione(c.veicolo)


@bp.route("/leggi")
def leggi():
    return render_template("idee/leggi.html", c=None, firma="", ia_attiva=ia.disponibile())


@bp.route("/cv/<seriale>")
def cornice_link(seriale):
    """Il QR aperto con la fotocamera del telefono: si controlla subito la firma, poi la pagina chiede la posizione
    (e la foto, obbligatoria al primo abbinamento)."""
    c = CorniceVin.query.filter_by(seriale=seriale.upper()).first()
    firma = (request.args.get("f") or "").upper()
    if c is None:
        altra = CorniceVin.query.filter_by(seriale=seriale.upper()).execution_options(tutte_le_organizzazioni=True).first()
        abort(404, "Cornice VIN di un altro dealer." if altra else "Cornice VIN non registrata in Getvingo.")
    if not _per_il_partner(c):
        abort(404, "Questo veicolo non è da te.")
    return render_template("idee/leggi.html", c=c, firma=firma, firma_ok=hmac.compare_digest(firma, firma_cornice(c)),
                           ia_attiva=ia.disponibile(), STATI=CorniceVin.STATI)


def _salva_foto(dati):
    from .routes import TIPI_FOTO
    estensione = next((e for firma, e in TIPI_FOTO.items() if dati.startswith(firma)), None)
    if estensione is None or len(dati) > 12 * 1024 * 1024:
        return ""
    nome = f"cornice-{uuid.uuid4().hex}.{estensione}"
    with open(os.path.join(current_app.config["FOTO_DIR"], nome), "wb") as uscita:
        uscita.write(dati)
    return nome


def _controllo(chiave, nome, esito, dettaglio=""):
    return {"chiave": chiave, "nome": nome, "esito": esito, "dettaglio": dettaglio}


def _uguali(a, b):
    return sum(1 for x, y in zip(a or "", b or "") if x == y)


def _sede_vicina(lat, lon):
    sedi = [s for s in Sede.query.filter_by(attiva=True).all() if s.lat is not None]
    if lat is None or not sedi:
        return None
    s = min(sedi, key=lambda s: servizi.distanza_m(lat, lon, s.lat, s.lon))
    return s if servizi.distanza_m(lat, lon, s.lat, s.lon) <= 500 else None


@bp.route("/leggi", methods=["POST"])
def leggi_invia():
    """Foto e/o QR della Cornice VIN con la posizione → controlli, lettura salvata, poi si prosegue come un tocco."""
    from .routes import _posizione_simulata, _tocco_aggiorna_posizione
    qr = request.form.get("qr", "")
    seriale, firma = _da_link(qr)
    file = request.files.get("foto")
    foto = file.read() if file and file.filename else b""
    tipo = (file.mimetype or "").lower() if file else ""
    letto, nota_ia = None, ""
    if foto and ia.disponibile():
        try:
            letto = ia.leggi_cornice(foto, tipo)
            nota_ia = letto["nota"]
        except ia.ErroreIA as e:
            nota_ia = str(e)
    if not seriale and letto and RE_SERIALE.fullmatch(letto["seriale"] or ""):
        seriale = letto["seriale"]
    c = CorniceVin.query.filter_by(seriale=seriale).first() if seriale else None
    if c is not None and not _per_il_partner(c):
        return jsonify(ok=False, errore="Questo veicolo non è da te: la Cornice la legge chi lo ha in carico."), 403
    lat, lon, acc = (request.form.get(k, type=float) for k in ("lat", "lon", "acc"))
    if not servizi.posizione_esatta(acc):
        lat = lon = acc = None
        if current_app.config["DEMO"] and c is not None:
            lat, lon = _posizione_simulata(c.veicolo)
    nome_foto = _salva_foto(foto) if foto else ""
    controlli = []
    lettura = LetturaCornice(cornice_id=c.id if c else None, veicolo_id=c.veicolo_id if c else None, utente_id=g.utente.id,
                             foto=nome_foto, lat=lat, lon=lon, precisione=round(acc) if acc is not None else None)

    if c is None:
        dettaglio = ("Seriale " + seriale + " non registrato da questo dealer") if seriale else (
            "Non leggo il QR né il seriale: inquadra tutto l'adesivo" if foto else "Scatta la foto dell'adesivo")
        controlli.append(_controllo("cornice", "Cornice Getvingo trovata", "no", nota_ia or dettaglio))
        lettura.tipo, lettura.ok = "rifiutata", False
    elif c.stato == "annullata":
        controlli.append(_controllo("cornice", "Cornice Getvingo trovata", "no",
                                    f"Seriale {c.seriale} annullato il {c.annullata_at:%d/%m/%Y}: {c.annullata_motivo}"))
        c.avvisi += 1
        lettura.tipo, lettura.ok = "rifiutata", False
    else:
        v = c.veicolo
        firma_ok = bool(firma) and hmac.compare_digest(firma, firma_cornice(c))
        stampato_ok = bool(letto) and letto["vin_stampato"] == c.vin
        targhetta = letto["vin_targhetta"] if letto and vin_mod.valido(letto["vin_targhetta"]) else ""
        if firma and not firma_ok:
            c.avvisi += 1
        if c.stato == "stampata":
            lettura.tipo = "primo"
            ultime8 = re.sub(r"[^0-9A-Z]", "", (request.form.get("ultime8") or "").upper())
            # 1 targhetta letta (dall'assistente o, senza, le ultime 8 scritte da chi è davanti all'auto)
            if targhetta:
                controlli.append(_controllo("targhetta", "Targhetta letta", "ok", targhetta))
            elif len(ultime8) == 8:
                controlli.append(_controllo("targhetta", "Targhetta letta", "ok", f"…{ultime8} scritte a mano guardando la targhetta"))
            else:
                controlli.append(_controllo("targhetta", "Targhetta letta", "no",
                                            nota_ia or "Non si legge: avvicinati, togli i riflessi, oppure scrivi le ultime 8 cifre"))
            # 2 VIN stampato uguale alla targhetta
            if targhetta:
                n = _uguali(targhetta, c.vin)
                controlli.append(_controllo("uguali", "VIN stampato uguale alla targhetta", "ok" if n == 17 else "no",
                                            f"{n} caratteri su 17" + ("" if n == 17 else f" · stampato {c.vin}")))
            elif len(ultime8) == 8:
                ok8 = ultime8 == c.vin[-8:]
                controlli.append(_controllo("uguali", "VIN stampato uguale alla targhetta", "ok" if ok8 else "no",
                                            "ultime 8 cifre uguali" if ok8 else f"sulla targhetta …{ultime8}, stampato …{c.vin[-8:]}"))
            else:
                controlli.append(_controllo("uguali", "VIN stampato uguale alla targhetta", "no", "manca la targhetta"))
            # 3 impronta firmata Getvingo
            if firma_ok:
                controlli.append(_controllo("firma", "Impronta firmata Getvingo", "ok", "QR generato con la chiave sul server"))
            elif stampato_ok:
                controlli.append(_controllo("firma", "Impronta firmata Getvingo", "ok", "Seriale e VIN stampato come nel registro"))
            else:
                controlli.append(_controllo("firma", "Impronta firmata Getvingo", "no",
                                            "QR non valido: adesivo non stampato da Getvingo" if firma else "QR non letto"))
            # 4 seriale libero
            controlli.append(_controllo("libero", f"Seriale {c.seriale} libero", "ok", "Mai abbinato prima"))
            if letto and not letto["integro"]:
                controlli.append(_controllo("integro", "Adesivo integro", "no", "Rovinato: annullalo e stampane uno nuovo"))
            if not nome_foto:
                controlli.append(_controllo("foto", "Foto completa salvata come prova", "no", "Al primo abbinamento serve la foto"))
            if lat is None:
                controlli.append(_controllo("posizione", "Ora e posizione registrate", "no",
                                            f"Serve la posizione esatta (entro {servizi.PRECISIONE_MAX_M} m)"))
            lettura.ok = all(x["esito"] == "ok" for x in controlli)
            if lettura.ok:
                c.stato, c.certificata_at, c.certificata_da_id = "certificata", adesso(), g.utente.id
                c.certificata_come = "foto" if targhetta else "a_mano"
        else:
            lettura.tipo = "veloce"
            controlli.append(_controllo("abbinato", "Seriale abbinato a questa auto", "ok",
                                        f"{c.seriale} · dal {c.certificata_at:%d/%m}" if c.certificata_at else c.seriale))
            if firma_ok or stampato_ok:
                controlli.append(_controllo("valido", "VIN stampato e impronta validi", "ok", c.vin))
            else:
                controlli.append(_controllo("valido", "VIN stampato e impronta validi", "no",
                                            "QR non valido: possibile copia" if firma else "QR non letto e VIN stampato illeggibile"))
            if targhetta:
                n = _uguali(targhetta, c.vin)
                controlli.append(_controllo("targhetta", "Targhetta uguale al VIN", "ok" if n == 17 else "no",
                                            "confrontata nella foto" if n == 17 else f"sulla targhetta {targhetta}: adesivo sull'auto sbagliata?"))
                if n != 17:
                    c.avvisi += 1
            else:
                controlli.append(_controllo("targhetta", "Targhetta non leggibile", "salta",
                                            "Non serve: foto comunque salvata" if nome_foto else "Non serve per la lettura veloce"))
            # stesso seriale in due posti lontani in poco tempo
            prima = (LetturaCornice.query.filter(LetturaCornice.cornice_id == c.id, LetturaCornice.lat.isnot(None),
                                                 LetturaCornice.at >= adesso() - timedelta(minutes=DUE_POSTI_MIN))
                     .order_by(LetturaCornice.id.desc()).first())
            if prima is not None and lat is not None and servizi.distanza_m(lat, lon, prima.lat, prima.lon) > DUE_POSTI_M:
                km = servizi.distanza_m(lat, lon, prima.lat, prima.lon) / 1000
                controlli.append(_controllo("due_posti", "Seriale visto in due posti", "avviso",
                                            f"letto anche a {km:.1f} km alle {prima.at:%H:%M}: controlla che non sia una copia"))
                c.avvisi += 1
            if lat is None:
                controlli.append(_controllo("posizione", "Ora e posizione registrate", "no",
                                            f"Serve la posizione esatta (entro {servizi.PRECISIONE_MAX_M} m): riprova all'aperto"))
            lettura.ok = all(x["esito"] in ("ok", "salta", "avviso") for x in controlli)
        if lat is not None:
            s = _sede_vicina(lat, lon)
            controlli.append(_controllo("posizione", "Ora e posizione registrate", "ok",
                                        f"{s.nome + ' · ' if s else ''}{adesso():%H:%M}" + (f" · ±{round(acc)} m" if acc else "")))
        if lettura.ok and lat is not None and _tocco_aggiorna_posizione(v):
            servizi.registra_evento(v, "tocco", g.utente, lat, lon, precisione=acc)
        if lettura.ok:
            session["posizione_tocco"] = {"lat": lat, "lon": lon, "at": time.time()}
            session["ultimo_tocco"] = {"veicolo": v.id, "at": time.time()}
    lettura.controlli = controlli
    db.session.add(lettura)
    db.session.commit()
    if lettura.ok and lettura.tipo == "veloce" and request.form.get("subito"):
        # dal lettore del QR: come dopo il tocco dell'adesivo, subito a cosa fare con il veicolo
        return jsonify(ok=True, url=url_for("idee.lettura_continua", lettura_id=lettura.id))
    return jsonify(ok=lettura.ok, url=url_for("idee.lettura", lettura_id=lettura.id))


@bp.route("/lettura/<int:lettura_id>")
def lettura(lettura_id):
    x = LetturaCornice.query.filter_by(id=lettura_id).first_or_404()
    if not g.utente.interno and x.utente_id != g.utente.id:
        abort(404)
    return render_template("idee/lettura.html", x=x, c=x.cornice, v=x.veicolo, TAG_FASE=TAG_FASE, FASI=Veicolo.FASI)


@bp.route("/lettura/<int:lettura_id>/continua")
def lettura_continua(lettura_id):
    """Dopo una lettura riuscita si prosegue come dopo il tocco NFC (arrivo, Dove la porti?, passo di preparazione…)."""
    from .routes import prosegui_dal_tocco
    x = LetturaCornice.query.filter_by(id=lettura_id, utente_id=g.utente.id).first_or_404()
    if not x.ok or x.veicolo is None:
        return redirect(url_for("idee.lettura", lettura_id=x.id))
    return prosegui_dal_tocco(x.veicolo)


@bp.route("/lettura/<int:lettura_id>/foto")
def lettura_foto(lettura_id):
    x = LetturaCornice.query.filter_by(id=lettura_id).first_or_404()
    if not g.utente.interno and x.utente_id != g.utente.id:
        abort(404)
    if not x.foto:
        abort(404)
    return send_from_directory(current_app.config["FOTO_DIR"], x.foto, max_age=86400)


# ---------------------------------------------------------------- etichetta per le chiavi (bindella)

@bp.route("/k/<token>")
def bindella(token):
    m = re.fullmatch(r"(\d+)-([A-Z2-7]{8})", token or "")
    v = Veicolo.query.filter_by(id=int(m.group(1))).first() if m else None
    if v is None or not hmac.compare_digest(m.group(2), token_bindella(v).split("-", 1)[1]):
        abort(404, "Etichetta non valida o di un altro dealer.")
    tocco = (Evento.query.filter(Evento.veicolo_id == v.id, Evento.lat.isnot(None))
             .order_by(Evento.at.desc()).first())
    prep = v.preparazione_attiva
    lat, lon = (v.lat, v.lon) if v.lat is not None else ((v.sede.lat, v.sede.lon) if v.sede and v.sede.lat is not None else (None, None))
    return render_template("idee/bindella.html", v=v, c=cornice_attiva(v), tocco=tocco, prep=prep, lat=lat, lon=lon,
                           TAG_FASE=TAG_FASE, FASI=Veicolo.FASI)


# ---------------------------------------------------------------- scansione del DDT d'ingresso

def _righe_da_vin(vins):
    righe = []
    for testo in vins:
        vin = vin_mod.normalizza(testo)
        if not vin:
            continue
        d = vin_mod.decodifica(vin)
        righe.append({"vin": vin, "sicuro": True, "marca": d.get("marca") or "", "modello": d.get("modello") or "",
                      "versione": "", "colore": "", "alimentazione": d.get("alimentazione") or "",
                      "condizione": "nuovo", "km": "", "includi": True})
    return righe[:MAX_RIGHE_DDT]


def _sedi_proprie():
    return Sede.query.filter_by(tipo="propria", attiva=True).order_by(Sede.nome).all()


def _sede_scelta():
    sid = request.form.get("sede_id", type=int)
    s = Sede.query.filter_by(id=sid, tipo="propria").first() if sid else None
    return s.id if s else None


@bp.route("/ingresso")
def ingresso():
    storico = IngressoDdt.query.order_by(IngressoDdt.id.desc()).limit(8).all()
    return render_template("idee/ingresso.html", sedi=_sedi_proprie(), storico=storico, ia_attiva=ia.disponibile(),
                           sede_id=getattr(getattr(g.utente, "sede_lavoro", None), "id", None))


# ---- 18/12/2026, richiesta dell'utente: DDT d'ingresso anche senza assistente IA ("si, con foto o pdf").
# PDF col testo: lo legge il server (pypdf). Foto: il testo lo legge il telefono (OCR Tesseract, come il lettore del
# VIN) e arriva qui come "testo". Dai testi si tengono solo i telai validi: 17 caratteri, costruttore noto o cifra di
# controllo giusta; marca e alimentazione dal VIN, il resto si completa nella tabella di controllo.
RE_NUMERO_DDT = re.compile(r"(?:D\.?D\.?T\.?|DOCUMENTO DI TRASPORTO|BOLLA)[^\n]{0,25}?N(?:UM(?:ERO)?|R)?[°º.:]*\s*([A-Z0-9][A-Z0-9/\-]{0,19})")


def testo_dei_pdf(parti):
    """Testo delle pagine dei PDF. Ritorna (testo, quanti PDF senza testo: scansioni fatte come immagine)."""
    from pypdf import PdfReader
    pezzi, senza = [], 0
    for dati, tipo in parti:
        if tipo != "application/pdf":
            continue
        try:
            t = "\n".join((pag.extract_text() or "") for pag in PdfReader(io.BytesIO(dati)).pages[:20])
        except Exception:  # noqa: BLE001 — PDF rovinato o protetto: come se non avesse testo
            t = ""
        if len(re.sub(r"\s", "", t)) < 20:
            senza += 1
        pezzi.append(t)
    return "\n".join(pezzi), senza


def _vin_credibile(vin):
    if not vin_mod.valido(vin):
        return None
    if vin_mod.controllo_obbligatorio(vin) and not vin_mod.controllo_ok(vin):
        return vin_mod.correggi_ocr(vin)
    if vin_mod.controllo_ok(vin) or vin_mod.marca_da_vin(vin):
        return vin
    return None


def telai_dal_testo(testo):
    """Telai trovati in un testo (PDF o OCR), nell'ordine, senza doppioni. Anche spezzati in 2–4 pezzi sulla riga."""
    trovati = []
    for riga in (testo or "").upper().splitlines():
        pezzi = [p for p in re.split(r"[\s|;,:]+", riga) if p]
        pezzi = [re.sub(r"[^A-Z0-9]", "", p) for p in pezzi]
        for i in range(len(pezzi)):
            for n in (1, 2, 3, 4):
                cand = "".join(pezzi[i:i + n])
                if len(cand) > 17:
                    break
                if len(cand) == 17:
                    vin = _vin_credibile(vin_mod.normalizza(cand))
                    if vin and vin not in trovati:
                        trovati.append(vin)
                    break
    return trovati


def _ingresso_senza_ia(parti, testo_ocr):
    testo_pdf, scansioni = testo_dei_pdf(parti)
    testo = testo_pdf + "\n" + (testo_ocr or "")
    vins = telai_dal_testo(testo)[:MAX_RIGHE_DDT]
    m = RE_NUMERO_DDT.search(testo.upper())
    nota = "Letto senza assistente: controlla i telai e completa modello, versione e colore."
    if scansioni:
        nota += f" {scansioni} PDF erano scansioni senza testo: per quelli fotografa le pagine."
    return {"veicoli": [{"vin": v, "sicuro": vin_mod.controllo_ok(v)} for v in vins], "mittente": "",
            "numero": m.group(1) if m else "", "data": "", "nota": nota, "scansioni": scansioni}


@bp.route("/ingresso/leggi", methods=["POST"])
def ingresso_leggi():
    parti = []
    for f in request.files.getlist("file")[:10]:
        if f and f.filename:
            parti.append((f.read(), (f.mimetype or "").lower()))
    testo_ocr = (request.form.get("testo") or "")[:200000]
    if not ia.disponibile() or request.form.get("senza_ia"):
        letto = _ingresso_senza_ia(parti, testo_ocr)
        if not letto["veicoli"]:
            if letto["scansioni"]:
                errore = "Il PDF è una scansione senza testo: fotografa le pagine con la tabella dei veicoli."
            else:
                errore = ("Non trovo telai validi. Fotografa la pagina dritta, intera e ben illuminata, "
                          "oppure scrivi o incolla i telai qui sotto.")
            return jsonify(ok=False, errore=errore), 400
        return _salva_ingresso(parti, letto, origine="pdf" if any(t == "application/pdf" for _, t in parti) else "foto")
    try:
        letto = ia.leggi_ddt_ingresso(parti)
    except ia.ErroreIA as e:
        return jsonify(ok=False, errore=str(e)), 400
    righe = []
    for x in letto["veicoli"][:MAX_RIGHE_DDT]:
        vin = vin_mod.normalizza(x.get("vin"))
        d = vin_mod.decodifica(vin) if vin_mod.valido(vin) else {}
        righe.append({"vin": vin, "sicuro": bool(x.get("sicuro")), "marca": x.get("marca") or d.get("marca") or "",
                      "modello": x.get("modello") or d.get("modello") or "", "versione": x.get("versione") or "",
                      "colore": x.get("colore") or "", "alimentazione": x.get("alimentazione") or d.get("alimentazione") or "",
                      "condizione": "nuovo", "km": "", "includi": True})
    if not righe:
        return jsonify(ok=False, errore=letto["nota"] or "Nel documento non trovo telai: controlla che si legga la tabella dei veicoli."), 400
    pdf = any(t == "application/pdf" for _, t in parti)
    return _salva_ingresso(parti, letto, righe=righe, origine="pdf" if pdf else "foto")


def _salva_ingresso(parti, letto, righe=None, origine="foto"):
    if righe is None:
        righe = _righe_da_vin([x["vin"] for x in letto["veicoli"]])
        sicuri = {x["vin"]: x["sicuro"] for x in letto["veicoli"]}
        for r in righe:
            r["sicuro"] = sicuri.get(r["vin"], True)
    x = IngressoDdt(utente_id=g.utente.id, sede_id=_sede_scelta(), origine=origine,
                    mittente=letto["mittente"], numero=letto["numero"], data_documento=letto["data"], righe=righe,
                    nota=letto["nota"])
    db.session.add(x)
    db.session.commit()
    return jsonify(ok=True, url=url_for("idee.ingresso_scheda", ingresso_id=x.id))


@bp.route("/ingresso/a-mano", methods=["POST"])
def ingresso_a_mano():
    righe = _righe_da_vin(re.split(r"[\s,;]+", request.form.get("telai", "")))
    if not righe:
        flash("Scrivi almeno un telaio (uno per riga).", "errore")
        return redirect(url_for("idee.ingresso"))
    x = IngressoDdt(utente_id=g.utente.id, sede_id=_sede_scelta(), origine="a_mano", righe=righe,
                    numero=(request.form.get("numero") or "").strip()[:60], mittente=(request.form.get("mittente") or "").strip()[:200])
    db.session.add(x)
    db.session.commit()
    return redirect(url_for("idee.ingresso_scheda", ingresso_id=x.id))


ESEMPIO = (("ZFA", "Fiat", "500", "Hybrid 1.0 70 CV Dolcevita", "Bianco gelato", "Ibrida benzina"),
           ("ZFA", "Fiat", "Panda", "1.0 Hybrid City Life", "Rosso amore", "Ibrida benzina"),
           ("VF1", "Renault", "Clio", "TCe 90 Evolution", "Grigio titanio", "Benzina"),
           ("TMB", "Skoda", "Fabia", "1.0 TSI Selection", "Blu race", "Benzina"),
           ("WVW", "Volkswagen", "Polo", "1.0 TSI Life", "Nero profondo", "Benzina"))


@bp.route("/ingresso/esempio", methods=["POST"])
def ingresso_esempio():
    """Solo nella demo: un DDT di esempio con telai inventati (segnato "esempio") per provare il giro senza documento."""
    righe = []
    for wmi, marca, modello, versione, colore, alim in ESEMPIO:
        while True:
            vin = wmi + "".join(secrets.choice("ABCDEFGHJKLMNPRSTUVWXYZ0123456789") for _ in range(6)) + \
                  secrets.choice("RSTV") + "".join(secrets.choice("0123456789") for _ in range(7))
            if vin_mod.valido(vin) and not Veicolo.query.filter_by(vin=vin).first():
                break
        righe.append({"vin": vin, "sicuro": True, "marca": marca, "modello": modello, "versione": versione, "colore": colore,
                      "alimentazione": alim, "condizione": "nuovo", "km": "", "includi": True})
    x = IngressoDdt(utente_id=g.utente.id, sede_id=_sede_scelta(), origine="esempio", righe=righe,
                    mittente="Trasporti di esempio S.r.l.", numero=f"ES-{adesso():%m%d}", data_documento=f"{adesso():%d/%m/%Y}",
                    nota="DDT di esempio con telai inventati: serve solo per provare la demo.")
    db.session.add(x)
    db.session.commit()
    return redirect(url_for("idee.ingresso_scheda", ingresso_id=x.id))


def _stato_righe(righe):
    """Per ogni riga: VIN valido, doppione nell'elenco, veicolo già presente (in stock o consegnato)."""
    visti = set()
    for r in righe:
        vin = r.get("vin") or ""
        r["valido"] = vin_mod.valido(vin)
        d = vin_mod.decodifica(vin) if r["valido"] else {}
        r["avviso"] = (d.get("avvisi") or [""])[0] if r["valido"] else ("Servono 17 caratteri, senza I, O e Q" if vin else "")
        r["doppio"] = vin in visti
        visti.add(vin)
        ex = Veicolo.query.filter_by(vin=vin).first() if r["valido"] else None
        r["esistente"] = ex
    return righe


@bp.route("/ingresso/<int:ingresso_id>")
def ingresso_scheda(ingresso_id):
    x = IngressoDdt.query.filter_by(id=ingresso_id).first_or_404()
    veicoli = Veicolo.query.filter(Veicolo.id.in_(x.veicoli or [])).all() if x.confermato_at else []
    return render_template("idee/ingresso_scheda.html", x=x, righe=_stato_righe([dict(r) for r in x.righe or []]),
                           sedi=_sedi_proprie(), veicoli=veicoli, CONDIZIONI=Veicolo.CONDIZIONI,
                           ALIMENTAZIONI=Veicolo.ALIMENTAZIONI, ids=",".join(str(i) for i in x.veicoli or []))


@bp.route("/ingresso/<int:ingresso_id>/conferma", methods=["POST"])
def ingresso_conferma(ingresso_id):
    x = IngressoDdt.query.filter_by(id=ingresso_id).first_or_404()
    if x.confermato_at:
        return redirect(url_for("idee.ingresso_scheda", ingresso_id=x.id))
    f = request.form
    righe = []
    for k in range(f.get("n", 0, type=int)):
        r = {c: " ".join((f.get(f"{c}_{k}") or "").split())[:120]
             for c in ("vin", "marca", "modello", "versione", "colore", "alimentazione", "condizione", "km")}
        r["vin"] = vin_mod.normalizza(r["vin"])
        r["includi"] = bool(f.get(f"includi_{k}"))
        r["sicuro"] = True
        righe.append(r)
    x.righe, x.sede_id = righe, _sede_scelta() or x.sede_id
    errori = []
    if not x.sede_id:
        errori.append("Scegli in quale sede o piazzale sono arrivati.")
    scelte = [r for r in righe if r["includi"]]
    if not scelte:
        errori.append("Scegli almeno un veicolo.")
    visti = set()
    for n, r in enumerate(righe, 1):
        if not r["includi"]:
            continue
        if not vin_mod.valido(r["vin"]):
            errori.append(f"Riga {n}: telaio non valido.")
            continue
        if r["vin"] in visti:
            errori.append(f"Riga {n}: telaio ripetuto.")
        visti.add(r["vin"])
        ex = Veicolo.query.filter_by(vin=r["vin"]).first()
        if ex is not None:
            if ex.stato == "consegnato":
                errori.append(f"Riga {n}: {ex.descrizione} è tra i consegnati: riaprilo dalla sua scheda o togli la spunta.")
            continue
        if not (r["marca"] or vin_mod.marca_da_vin(r["vin"])) or not r["modello"]:
            errori.append(f"Riga {n}: servono marca e modello.")
        if r["condizione"] not in Veicolo.CONDIZIONI:
            errori.append(f"Riga {n}: scegli nuovo, usato o importato.")
        elif r["condizione"] in Veicolo.CON_KM and not re.sub(r"\D", "", r["km"]):
            errori.append(f"Riga {n}: per usati e importati servono i km.")
    if errori:
        db.session.commit()  # le correzioni restano salvate
        for e in errori[:6]:
            flash(e, "errore")
        return redirect(url_for("idee.ingresso_scheda", ingresso_id=x.id))
    ids, nuovi, marche = [], 0, set()
    for r in scelte:
        v = Veicolo.query.filter_by(vin=r["vin"]).first()
        if v is None:
            v = Veicolo(vin=r["vin"], marca=r["marca"], modello=r["modello"], versione=r["versione"], colore=r["colore"],
                        alimentazione=r["alimentazione"] if r["alimentazione"] in Veicolo.ALIMENTAZIONI else "",
                        condizione=r["condizione"], stato="in_sede", sede_id=x.sede_id,
                        note_interne=f"Entrata con il DDT {x.numero or 'del trasportatore'}"
                                     f"{' di ' + x.mittente if x.mittente else ''} (scansione del {adesso():%d/%m/%Y}).")
            if r["condizione"] in Veicolo.CON_KM:
                v.km = int(re.sub(r"\D", "", r["km"]))
            vin_mod.completa(v)
            uniforma.auto(v)
            db.session.add(v)
            db.session.flush()
            nuovi += 1
            marche.add(v.marca)
        ids.append(v.id)
        assicura_cornice(v)
    x.veicoli, x.confermato_at = ids, adesso()
    db.session.commit()
    for m in marche:
        try:
            marchi.assicura(m)
        except Exception:  # noqa: BLE001 — il logo si può caricare dopo
            pass
    gia = len(ids) - nuovi
    flash(f"{nuovi} veicoli entrati in stock" + (f", {gia} già presenti" if gia else "") + ": stampa le etichette.", "ok")
    return redirect(url_for("idee.etichette", v=",".join(str(i) for i in ids)))
